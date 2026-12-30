"""Refresh the time-sensitive public charts without changing bundled snapshots."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unicodedata import normalize
from urllib.parse import urljoin, urlsplit

import httpx

from manga_atlas.build.schema import Role
from manga_atlas.config import Settings
from manga_atlas.query.db import CatalogMissing, open_catalog
from manga_atlas.query.rankings import Board, Entry, current_boards

_JST = timezone(timedelta(hours=9))


def _same_site(origin: str, target: str) -> bool:
    a = origin.lower().removeprefix("www.")
    b = target.lower().removeprefix("www.")
    return bool(a) and a == b


def _get(client: httpx.Client, url: str, *, max_redirects: int = 5) -> httpx.Response:
    """GET with bounded same-site redirects and no HTTPS downgrade."""
    origin = urlsplit(url)
    current = url
    for _ in range(max_redirects + 1):
        response = client.get(current)
        if response.status_code in {301, 302, 303, 307, 308}:
            location = response.headers.get("location")
            if not location:
                response.raise_for_status()
            nxt = urljoin(current, location)
            target = urlsplit(nxt)
            if (origin.scheme == "https" and target.scheme != "https") or not _same_site(
                origin.netloc, target.netloc
            ):
                raise ValueError(f"disallowed redirect: {nxt}")
            current = nxt
            continue
        response.raise_for_status()
        return response
    raise ValueError(f"too many redirects: {url}")


def _key(text: str) -> str:
    return "".join(normalize("NFKC", text).casefold().split())


def _loose_key(text: str) -> str:
    return re.sub(r"[「」『』〜~—―－−\-・･]", "", _key(text))


class _Titles:
    """Only original Japanese catalogue titles. Sales can also verify a subtitle by author."""

    def __init__(self, con: sqlite3.Connection):
        self.con = con
        self.original: dict[int, str] = {}
        self.names: dict[str, set[int]] = defaultdict(set)
        self.loose: dict[str, set[int]] = defaultdict(set)
        self.sales: dict[str, set[int]] = defaultdict(set)
        for wid, name in con.execute("SELECT id, name FROM work WHERE region = '日本'"):
            self.original[wid] = name
            self.names[_key(name)].add(wid)
            self.loose[_loose_key(name)].add(wid)
            self.sales[_sales_key(name)].add(wid)
            if sub := re.search("『([^』]+)』$", name):
                self.sales[_sales_key(sub[1])].add(wid)

    def match(self, title: str) -> int | None:
        ids = self.names.get(_key(title), set())
        if len(ids) == 1:
            return next(iter(ids))
        if ids:
            return None
        loose = self.loose.get(_loose_key(title), set())
        return next(iter(loose)) if len(loose) == 1 else None

    def sale(self, title: str, credits: str) -> int | None:
        # Different drawings of the same story may share a title and the original author.
        norm = normalize("NFKC", credits)
        artists = re.findall(r"\((?:画|漫画|作画)\)([^/]+)", norm)
        people = {k for s in (artists or re.split(r"[/,、]|\([^)]*\)", norm)) if (k := _key(s))}
        matches = set()
        for wid in self.sales.get(_sales_key(title), ()):
            rows = self.con.execute(
                "SELECT p.name, a.alias FROM work_person wp JOIN person p ON p.id=wp.person_id"
                " LEFT JOIN person_alias a ON a.person_id=p.id"
                " WHERE wp.work_id=? AND wp.role IN (?, ?)",
                (wid, Role.AUTHOR, Role.ARTIST),
            )
            if any(_key(n) in people for row in rows for n in row if n):
                matches.add(wid)
        return next(iter(matches)) if len(matches) == 1 else None


class _Posts(HTMLParser):
    """The first plain paragraph of each card's note is its short topic."""

    def __init__(self) -> None:
        super().__init__()
        self.cards: list[dict[str, str]] = []
        self.note = self.capture = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        classes = a.get("class", "").split()
        if tag == "li" and "card" in classes:
            self.cards.append(a)
        if tag == "details":
            self.note = "note" in classes
        if (
            tag == "p"
            and self.note
            and not classes
            and self.cards
            and "topic" not in self.cards[-1]
        ):
            self.capture = True
            self.cards[-1]["topic"] = ""

    def handle_data(self, data: str) -> None:
        if self.capture:
            self.cards[-1]["topic"] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "p":
            self.capture = False
        if tag == "details":
            self.note = False


def _hot(html: str, settings: Settings, titles: _Titles, old: Board) -> Board:
    stamp = re.search(r'class="updated-at">\s*<time datetime="([^"]+)"', html)
    if not stamp or "</ol>" not in html:
        raise ValueError("missing X edition or incomplete ranking")
    dt = datetime.fromisoformat(stamp[1])
    if dt.utcoffset() != timedelta(hours=9):
        raise ValueError("expected Japan time")
    edition = f"{dt.date()}-{'am' if dt.hour < 12 else 'pm'}"
    parser = _Posts()
    parser.feed(html)
    parser.close()
    # Compare raw cards, before excluding ambiguous titles and merging repeated series.
    for label in re.finditer(r"<dt\b[^>]*>\s*載せた投稿\s*</dt>", html):
        count = re.match(r"\s*<dd\b[^>]*>\s*(\d+)\s*件\s*</dd>", html[label.end() :])
        if not count or int(count[1]) != len(parser.cards):
            raise ValueError("invalid or incomplete X post count")
    ignore = {_key(t) for t in settings.ranking_x_ignore}
    post = re.compile(re.escape(settings.ranking_x_post_url) + r"\w+/status/[0-9]+", re.ASCII)
    entries: dict[int, Entry] = {}
    for n, card in enumerate(parser.cards, 1):
        url = card["data-url"]
        likes, reposts = int(card["data-likes"]), int(card["data-reposts"])
        if (
            int(card["data-rank"]) != n
            or not card["topic"].strip()
            or not post.fullmatch(url)
            or min(likes, reposts, int(card["data-bookmarks"])) < 0
        ):
            raise ValueError(f"invalid X card {n}")
        name = card["data-name"]
        labels = re.findall(r"[「『]([^「『」』]+)[」』]", card["topic"] + " " + name)
        if "公式" in name:
            labels.append(
                re.sub(r"^(TVアニメ|劇場版|アニメ)", "", name.split("公式")[0]).rstrip("【")
            )
        matches = {
            wid
            for label in labels
            if len(k := _key(label)) >= settings.ranking_x_min_title
            and k not in ignore
            and not k.isdecimal()
            for wid in titles.names.get(k, ())
        }
        if len(matches) == 1:
            wid = matches.pop()
            entries.setdefault(
                wid,
                Entry(
                    id=wid,
                    title=titles.original[wid],
                    position=n,
                    note=f"{likes:,} 赞 · {reposts:,} 转帖",
                    source_url=url,
                ),
            )
    if not entries:
        raise ValueError("no unambiguous manga in X edition")
    return Board(
        id=old.id,
        title=old.title,
        group=old.group,
        source=old.source,
        updated=dt.date(),
        source_url=f"{settings.ranking_x_url.rstrip('/')}/{edition}/",
        description=(
            f"日本时间 {dt.hour} 时，摘自动画与漫画热门帖榜。"
            "按明确作品名匹配，保留每部漫画的最高原帖名次，含改编消息。"
        ),
        entries=list(entries.values()),
    )


def _sales_key(title: str) -> str:
    text = _key(title).removesuffix("@comic")
    return re.sub(r"[〜~]|\([ァ-ヿー]+\)$", "", text)


def _sales(html: str, settings: Settings, titles: _Titles, old: Board) -> Board:
    dates = re.findall(r'class="rank-title__top[12]">([^<]+)</p>', html)
    stamp, start, end = [
        date(int(y), int(m), int(d))
        for y, m, d in re.findall(r"(\d{4})年(\d+)月(\d+)日", " ".join(dates))
    ]
    if end - start != timedelta(days=6) or end >= stamp:
        raise ValueError("invalid Oricon issue dates")
    entries: list[Entry] = []
    previous = None
    for table in re.findall(r'<table class="ranking-table">(.*?)</table>', html, re.S):
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.S):
            if len(entries) == settings.ranking_oricon_limit:
                break
            cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)
            if not cells:
                continue
            rank, book, credits, _, _, sold = [
                unescape(re.sub("<[^>]+>", "", c)).strip() for c in cells
            ]
            position = len(entries) + 1
            if not book or not credits:
                raise ValueError(f"missing title or credits at {position}")
            if rank != f"{position}位" or not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)部", sold):
                raise ValueError(f"invalid Oricon row {position}")
            copies = int(sold[:-1].replace(",", ""))
            if copies < 1 or (previous is not None and copies > previous):
                raise ValueError("invalid sales order")
            previous = copies
            volume = re.search(r"\s+(\d+|[IVX]+)$", book)
            title = book[: volume.start()] if volume else book
            note = f"第 {volume[1]} 卷 · " if volume else ""
            wid = titles.sale(title, credits)
            entries.append(
                Entry(
                    id=wid,
                    title=titles.original[wid] if wid else title,
                    position=position,
                    note=f"{note}本周约售 {copies:,} 册",
                )
            )
    if len(entries) != settings.ranking_oricon_limit:
        raise ValueError("incomplete Oricon chart")
    return Board(
        id=old.id,
        title=old.title,
        group=old.group,
        source=old.source,
        updated=stamp,
        source_url=settings.ranking_oricon_archive.format(date=stamp),
        description=f"{start} 至 {end}，日本实体漫画单行本估算销量前 {len(entries)}，按单卷统计。",
        entries=entries,
    )


def _comic_days(
    html: str, settings: Settings, titles: _Titles, old: Board, genre: str | None = None
) -> Board:
    script = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not script:
        raise ValueError("missing Comic DAYS payload")
    data = json.loads(script[1])["props"]["pageProps"]["data"]
    summary = data["all"]
    aggregated = datetime.fromisoformat(summary["aggregatedAt"]).astimezone(_JST)
    span = int(summary.get("aggregationSpan") or 0)
    if genre is None:
        edges = summary["series"]["edges"]
        source_url = settings.ranking_comic_days_url
        description = (
            "讲谈社旗下青年漫官方平台（Morning / Afternoon / Young Magazine 等）"
            f"近 {span} 日综合热度前 {{n}} 名。"
        )
    else:
        bucket = next((g for g in data["genres"] if g.get("name") == genre), None)
        if bucket is None:
            raise ValueError(f"missing Comic DAYS genre {genre}")
        edges = bucket["series"]["edges"]
        source_url = settings.ranking_comic_days_suspense_url
        description = f"讲谈社 Comic DAYS 悬疑（{genre}）分类近 {span} 日热度前 {{n}} 名。"
    if span < 1 or len(edges) < settings.ranking_comic_days_limit:
        raise ValueError("incomplete Comic DAYS ranking")
    host = urlsplit(settings.ranking_comic_days_url).netloc
    entries: list[Entry] = []
    seen: set[str] = set()
    for pos, edge in enumerate(edges[: settings.ranking_comic_days_limit], 1):
        node = edge["node"]
        title = unescape(str(node.get("title") or "")).strip()
        if not title:
            raise ValueError(f"missing Comic DAYS title at {pos}")
        keyed = _key(title)
        if keyed in seen:
            raise ValueError(f"duplicate Comic DAYS title at {pos}")
        seen.add(keyed)
        permalink = str((node.get("firstEpisode") or {}).get("permalink") or "")
        parsed = urlsplit(permalink)
        link = permalink if parsed.scheme == "https" and parsed.netloc == host else ""
        wid = titles.match(title)
        entries.append(
            Entry(
                id=wid,
                title=titles.original[wid] if wid else title,
                position=pos,
                source_url=link,
            )
        )
    if sum(e.id is not None for e in entries) < len(entries) * settings.ranking_annual_min_match:
        raise ValueError("too few catalogue matches")
    return Board(
        id=old.id,
        title=old.title,
        group=old.group,
        source=old.source,
        updated=aggregated.date(),
        source_url=source_url,
        description=description.format(n=len(entries)),
        entries=entries,
    )


def _comic_days_suspense(html: str, settings: Settings, titles: _Titles, old: Board) -> Board:
    return _comic_days(
        html, settings, titles, old, genre=settings.ranking_comic_days_suspense_genre
    )


def _save(path: Path, board: Board) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temp:
        part = Path(temp) / path.name
        data = json.dumps([board.model_dump(mode="json")], ensure_ascii=False, indent=2)
        part.write_text(data + "\n", encoding="utf-8")
        part.replace(path)


def refresh_rankings(settings: Settings, only: str | None = None) -> int:
    try:
        titles = _Titles(open_catalog(settings).con)
    except (CatalogMissing, sqlite3.Error) as exc:
        print(f"catalogue: {exc}")
        return 1
    failed = False
    pages: dict[str, str] = {}
    with httpx.Client(
        headers={"User-Agent": settings.user_agent}, timeout=settings.download_timeout_s
    ) as client:
        for key, url, board_id, file, parse in (
            ("x", settings.ranking_x_url, "x-japan", "rankings-hot.json", _hot),
            ("oricon", settings.ranking_oricon_url, "oricon-weekly", "rankings-sales.json", _sales),
            (
                "comic-days",
                settings.ranking_comic_days_url,
                "comic-days-weekly",
                "rankings-comic-days.json",
                _comic_days,
            ),
            (
                "comic-days",
                settings.ranking_comic_days_url,
                "comic-days-suspense",
                "rankings-comic-days-suspense.json",
                _comic_days_suspense,
            ),
        ):
            if only and key != only:
                continue
            try:
                if url not in pages:
                    response = _get(client, url)
                    try:
                        pages[url] = response.content.decode("utf-8")
                    except UnicodeDecodeError:
                        if key != "oricon":
                            raise
                        pages[url] = response.content.decode("cp932")
                html = pages[url]
                old = current_boards(settings)[board_id]
                new = parse(html, settings, titles, old)
                evening = (
                    key == "x"
                    and old.source_url.endswith("-am/")
                    and new.source_url.endswith("-pm/")
                )
                if new.updated < old.updated or (new.updated == old.updated and not evening):
                    print(f"{board_id}: unchanged ({old.updated})")
                    continue
                _save(settings.data_dir / "rankings" / file, new)
                print(f"{board_id}: {new.updated}, {len(new.entries)} entries")
            except (
                httpx.HTTPError,
                httpx.InvalidURL,
                sqlite3.Error,
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
            ) as exc:
                print(f"{board_id}: kept previous ranking ({exc})")
                failed = True
        if only in (None, "community"):
            from manga_atlas.query.ranking_community import refresh_community

            failed = bool(refresh_community(settings, client, titles)) or failed
        if only in (None, "annual"):
            from manga_atlas.query.ranking_annual import refresh_annual

            failed = bool(refresh_annual(settings, client, titles)) or failed
        if only in (None, "indie"):
            from manga_atlas.query.ranking_indie import refresh_indie

            failed = bool(refresh_indie(settings, client, titles)) or failed
    return int(failed)
