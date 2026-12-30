"""Japanese manga recommendations. Only explicitly selected works, never news mentions."""

from __future__ import annotations

import re
import sqlite3
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import urljoin, urlsplit

import httpx

from manga_atlas.build.schema import Role
from manga_atlas.build.tagsources.common import Pace
from manga_atlas.config import Settings
from manga_atlas.query.db import CatalogMissing, open_catalog
from manga_atlas.query.ranking_refresh import _get, _key, _sales_key, _save, _Titles
from manga_atlas.query.rankings import Board, Entry, current_boards


@dataclass(frozen=True)
class _Pick:
    day: date
    url: str
    title: str
    publisher: str = ""
    volume_note: str = ""


def _next(settings: Settings, client: httpx.Client) -> list[_Pick]:
    """Hatena RSS includes full posts. Restrict extraction to numbered heading lists."""
    xml = _get(client, settings.ranking_next_rss).content
    picks: list[_Pick] = []
    features = 0
    channel = ET.fromstring(xml).find("channel")
    if channel is None:
        raise ValueError("missing RSS channel")
    for item in channel.findall("item"):
        if "おすすめ・◯選" not in [c.text for c in item.findall("category")]:
            continue
        count = re.search(r"漫画(?:おすすめ)?(\d+)選", item.findtext("title", ""))
        if not count:
            continue
        headings = re.findall(
            r"<h[23]\b[^>]*>(.*?)</h[23]>", item.findtext("description", ""), re.S
        )
        books: list[str] = []
        for heading in headings:
            heading = unescape(re.sub("<[^>]+>", "", heading)).strip()
            match = re.match(r"(\d+)[.．、]\s*『([^』]+)』", heading)
            if match and int(match[1]) == len(books) + 1:
                books.append(match[2])
        # Never replace a damaged recent feature with an older one from the feed.
        if len(books) != int(count[1]) or not books:
            raise ValueError(f"incomplete RSS feature {features + 1}: {len(books)}/{count[1]}")
        day = parsedate_to_datetime(item.findtext("pubDate", "")).date()
        url = item.findtext("link", "")
        picks.extend(_Pick(day, url, title) for title in books)
        features += 1
        if features == settings.ranking_next_features:
            break
    return picks


def _ikkan(settings: Settings, client: httpx.Client) -> list[_Pick]:
    """The mixed Atom feed labels first-volume recommendations explicitly."""
    xml = _get(client, settings.ranking_ikkan_atom).content
    picks: list[_Pick] = []
    feed = ET.fromstring(xml)
    if feed.tag.split("}")[-1] != "feed":
        raise ValueError("missing Atom feed")
    for entry in feed.findall("{*}entry"):
        if entry.findtext("{*}subject") != "【オススメ】一巻":
            continue
        match = re.fullmatch(r"【オススメ】[^／]+／(.+)", entry.findtext("{*}title", ""))
        link = entry.find("{*}link[@rel='alternate']")
        if not match or link is None:
            raise ValueError("missing first-volume title or article link")
        day = date.fromisoformat(entry.findtext("{*}issued", "")[:10])
        title = unescape(match[1]).strip()
        if title and not any(_key(tag) in _key(title) for tag in settings.r18_user_tags):
            picks.append(_Pick(day, link.get("href", ""), title))
    return picks


def _minna(settings: Settings, client: httpx.Client) -> list[_Pick]:
    """Discover the latest weekly issues from the editor's own index."""
    pace = Pace(settings.source_interval_s)
    pace.wait()
    index = _get(client, settings.ranking_minna_url).text
    issues = sorted(
        set(re.findall(r'href="/posts/weekly-(\d{4}-\d{2}-\d{2})"', index)), reverse=True
    )
    if not issues:
        raise ValueError("missing weekly selection links")
    picks: list[_Pick] = []
    for raw_date in issues[: settings.ranking_minna_issues]:
        issue = date.fromisoformat(raw_date)
        url = urljoin(settings.ranking_minna_url, f"/posts/weekly-{issue}")
        pace.wait()
        page = _get(client, url).text
        count = re.search(r"<h1[^>]*>今週の注目マンガ(\d+)選", page)
        books = re.findall(r'<section class="mini-pick" data-series="([^"]+)"', page)
        if not count or len(books) != int(count[1]) or f'<time datetime="{issue}">' not in page:
            raise ValueError("incomplete weekly selection")
        picks.extend(_Pick(issue, url, unescape(title)) for title in books)
    return picks


def _utopia(settings: Settings, client: httpx.Client) -> list[_Pick]:
    """Prefer recent Japanese months, ignoring already published previews for later months."""
    pace = Pace(settings.source_interval_s)
    pace.wait()
    index = _get(client, settings.ranking_utopia_url).text
    today = datetime.now(timezone(timedelta(hours=9))).date()
    issues = []
    seen_slugs: set[str] = set()
    for card in re.findall(r"<article\b[^>]*>(.*?)</article>", index, re.S):
        path = re.search(r'href="(/topics/[a-z]+-\d{4}-notable-releases)"', card)
        posted = re.search(r'class="topics-card__date">(\d{4}/\d{2}/\d{2})<', card)
        heading = re.search(r"<h3>((\d{4})年(\d+)月の注目漫画新刊(\d+)選)", card)
        if path and posted and heading and path[1] not in seen_slugs:
            month = date(int(heading[2]), int(heading[3]), 1)
            if month <= today:
                seen_slugs.add(path[1])
                issues.append((month, posted[1], path[1], heading[1], int(heading[4])))
    if not issues:
        raise ValueError("missing monthly selection")
    picks: list[_Pick] = []
    for _, posted_on, slug, title, count in sorted(issues, reverse=True)[
        : settings.ranking_utopia_issues
    ]:
        published = date.fromisoformat(posted_on.replace("/", "-"))
        url = urljoin(settings.ranking_utopia_url, slug)
        pace.wait()
        page = _get(client, url).text
        rows = re.findall(
            r'<h3>([^<]+)</h3>.*?class="topic-manga-card__title">([^<]+)<span>(\d+)巻</span>'
            r'</strong><span class="topic-manga-card__meta"><span>([^<]+)</span>'
            r'<time dateTime="([^"]+)"',
            page,
            re.S,
        )
        if f"<h1>{title}" not in page or len(rows) != count:
            raise ValueError("incomplete monthly selection")
        for heading_text, series, number, publisher, released in rows:
            # An article heading may keep the series' original punctuation when the card does not.
            original = re.sub(r"(?:\(\d+巻?\)| \d+)$", "", heading_text).strip()
            name = (
                original
                if _key(original).replace("-", "ー") == _key(series).replace("-", "ー")
                else series
            )
            note = f"{date.fromisoformat(released)} · 第 {number} 卷"
            picks.append(_Pick(published, url, unescape(name), unescape(publisher), note))
    return picks


def _realsound(settings: Settings, client: httpx.Client) -> list[_Pick]:
    """Extract numbered annual comic BEST5 selections by Real Sound Book editors and critics."""
    pace = Pace(settings.source_interval_s)
    pace.wait()
    index = _get(client, settings.ranking_realsound_url).text
    host = urlsplit(settings.ranking_realsound_url).netloc
    articles: list[str] = []
    seen_urls: set[str] = set()
    for match in re.finditer(
        r'href="(https://[^"]+/book/\d{4}/\d{2}/post-\d+\.html)"[^>]*>(.*?)</a>', index, re.S
    ):
        url = match[1]
        if url in seen_urls or urlsplit(url).netloc != host:
            continue
        label = re.sub(r"\s+", " ", unescape(re.sub("<[^>]+>", "", match[2]))).strip()
        if "BEST" in label and ("漫画" in label or "コミック" in label):
            seen_urls.add(url)
            articles.append(url)
    if not articles:
        raise ValueError("missing Real Sound BEST5 articles")
    picks: list[_Pick] = []
    for url in articles[: settings.ranking_realsound_features]:
        pace.wait()
        page = _get(client, url).text
        published_m = re.search(r'"datePublished"\s*:\s*"(\d{4}-\d{2}-\d{2})', page)
        if not published_m:
            raise ValueError("missing Real Sound article date")
        day = date.fromisoformat(published_m[1])
        plain = unescape(re.sub("<[^>]+>", "\n", page))
        found = re.findall(r"(?:^|\n)\s*(?:第)?([1-5])位[\s　:：]*『([^』]+)』", plain)
        if not found:
            continue
        for rank, title in found:
            picks.append(
                _Pick(day, url, title.strip(), volume_note=f"{day} · 编辑年度精选 #{rank}")
            )
    if not picks:
        raise ValueError("no Real Sound BEST5 selections")
    return picks


def _mangapedia(settings: Settings, client: httpx.Client) -> list[_Pick]:
    """Extract explicitly curated manga from MangaPedia editorial theme guides."""
    pace = Pace(settings.source_interval_s)
    pace.wait()
    index = _get(client, settings.ranking_mangapedia_url).text
    guides: list[tuple[str, str]] = []
    seen_paths: set[str] = set()
    for path, label in re.findall(r'href="(/gd/[a-z0-9]+)"[^>]*>(.*?)</a>', index, re.S):
        if path in seen_paths:
            continue
        text = re.sub(r"\s+", " ", unescape(re.sub("<[^>]+>", "", label))).strip()
        if len(text) >= 8 and any(mark in text for mark in ("選", "特集", "おすすめ", "オススメ")):
            seen_paths.add(path)
            guides.append((path, text))
    if not guides:
        raise ValueError("missing MangaPedia guides")
    picks: list[_Pick] = []
    for path, guide_title in guides[: settings.ranking_mangapedia_features]:
        url = urljoin(settings.ranking_mangapedia_url, path)
        pace.wait()
        page = _get(client, url).text
        header = re.sub(
            r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>",
            " ",
            page.split("<h2", 1)[0],
            flags=re.S | re.I,
        )
        date_m = re.search(r"\b(20\d{2})/(\d{2})/(\d{2})\b", re.sub("<[^>]+>", " ", header))
        if not date_m:
            raise ValueError("missing MangaPedia guide date")
        day = date(int(date_m[1]), int(date_m[2]), int(date_m[3]))
        short_guide = re.split(r"[！!？?｜|]", guide_title, maxsplit=1)[0].strip()[:26]
        for heading in re.findall(r"<h2\b[^>]*>(.*?)</h2>", page, re.S):
            plain = re.sub(r"\s+", " ", unescape(re.sub("<[^>]+>", "", heading))).strip()
            if m := re.search(r"『([^』]+)』", plain):
                picks.append(_Pick(day, url, m[1].strip(), volume_note=f"{day} · {short_guide}"))
    if not picks:
        raise ValueError("no MangaPedia selections")
    return picks


def _match(titles: _Titles, pick: _Pick) -> int | None:
    wid = titles.match(pick.title)
    if wid is not None:
        return wid
    if pick.publisher:
        # A magazine one-shot may share its title with the later collected series.
        ids = {
            cand
            for cand in titles.sales.get(_sales_key(pick.title), ())
            if titles.con.execute(
                "SELECT 1 FROM work_person wp JOIN person p ON p.id=wp.person_id"
                " WHERE wp.work_id=? AND wp.role=? AND p.name=?",
                (cand, Role.PUBLISHER, pick.publisher),
            ).fetchone()
        }
        return next(iter(ids)) if len(ids) == 1 else None
    return None


def _board(
    titles: _Titles, board_id: str, source: str, feed: str, label: str, picks: list[_Pick]
) -> Board:
    entries: dict[str, Entry] = {}
    dated: list[tuple[date, str]] = []
    for pick in picks:
        day, url, title = pick.day, pick.url, pick.title
        article = urlsplit(url)
        if article.scheme != "https" or article.netloc != urlsplit(feed).netloc:
            raise ValueError("unexpected recommendation URL")
        name = _key(title)
        wid = _match(titles, pick)
        if not wid and board_id != "indie-ikkan":
            continue
        dated.append((day, url))
        dedup_key = f"id:{wid}" if wid is not None else f"t:{name}"
        entries.setdefault(
            dedup_key,
            Entry(
                id=wid,
                title=titles.original[wid] if wid else title,
                position=0,
                note=pick.volume_note or f"{day} · {label}",
                source_url=url,
            ),
        )
    if not entries:
        raise ValueError("no usable recommendations")
    latest = max(day for day, _ in dated)
    latest_url = next(url for day, url in dated if day == latest)
    descriptions = {
        "indie-next": (
            "取博客近期荐书专题中单列介绍的日漫，含多期专题与冷门完结选单，同作只列一次。"
        ),
        "indie-ikkan": "只收录博主标为推荐的首卷书评，按发布日期倒序，新作可能尚未建档。",
        "indie-utopia": "个人运营的漫画新刊站近几月选出的重点新卷。条目日期为日本发售日。",
        "indie-minna": "取编辑部近期多周选出的推荐漫画，覆盖冷门新作，只列能确认的日漫。",
        "indie-realsound": (
            "取 Real Sound Book 漫画编辑与书评人历年年度 BEST5 推荐，偏向冷门佳作与作者新作。"
        ),
        "indie-mangapedia": (
            "取 MANGA PEDIA 编辑部近期多期主题选书专题，跨出版社收录，同作只列一次。"
        ),
    }
    return Board(
        id=board_id,
        group="indie",
        source=source,
        title=f"{source} · {label}",
        updated=latest,
        source_url=latest_url,
        description=descriptions[board_id],
        entries=list(entries.values()),
    )


def refresh_indie(settings: Settings, client: httpx.Client, titles: _Titles | None = None) -> int:
    """Retain each last good snapshot independently if a site is unreachable or changes."""
    if titles is None:
        try:
            titles = _Titles(open_catalog(settings).con)
        except (CatalogMissing, sqlite3.Error) as exc:
            print(f"indie: {exc}")
            return 1
    old = current_boards(settings)
    failed = False
    for key, source, feed, label, parse in (
        ("indie-next", "次に読む漫画", settings.ranking_next_rss, "主题荐书", _next),
        ("indie-ikkan", "マンガ一巻読破", settings.ranking_ikkan_atom, "首卷推荐", _ikkan),
        ("indie-utopia", "漫画ユートピア", settings.ranking_utopia_url, "每月新卷精选", _utopia),
        ("indie-minna", "みんなのブック", settings.ranking_minna_url, "每周编辑推荐", _minna),
        (
            "indie-realsound",
            "Real Sound Book",
            settings.ranking_realsound_url,
            "编辑年度精选",
            _realsound,
        ),
        (
            "indie-mangapedia",
            "マンガペディア",
            settings.ranking_mangapedia_url,
            "编辑部主题选书",
            _mangapedia,
        ),
    ):
        try:
            picks = parse(settings, client)
            if not picks:
                print(f"{key}: unchanged (no recent selections)")
                continue
            board = _board(titles, key, source, feed, label, picks)
            previous = old.get(key)
            if previous and (board.updated < previous.updated or board == previous):
                print(f"{key}: unchanged ({previous.updated})")
                continue
            if (
                key == "indie-next"
                and previous
                and board.updated == previous.updated
                and board.source_url == previous.source_url
            ):
                prior = list(dict.fromkeys(e.source_url for e in previous.entries))
                current = {e.source_url for e in board.entries}
                if not current.issuperset(prior[: settings.ranking_next_features]):
                    raise ValueError("missing article in current RSS edition")
            _save(settings.data_dir / "rankings" / f"rankings-{key}.json", board)
            print(f"{key}: {board.updated}, {len(board.entries)} entries")
        except (
            httpx.HTTPError,
            httpx.InvalidURL,
            ET.ParseError,
            OSError,
            ValueError,
            LookupError,
            OverflowError,
            sqlite3.Error,
        ) as exc:
            print(f"{key}: kept previous ranking ({exc})")
            failed = True
    return int(failed)
