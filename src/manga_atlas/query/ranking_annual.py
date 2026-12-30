"""Check Japanese award indexes. Publish only complete, newer editions."""

from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from typing import NamedTuple
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

from manga_atlas.config import Settings
from manga_atlas.query.ranking_refresh import _get, _key, _save, _Titles
from manga_atlas.query.rankings import Board, Entry, current_boards

_JST = timezone(timedelta(hours=9))
_CMOA = {
    "manga-taisho": ("mangataisho", "のマンガ大賞"),
    "booksellers": ("salesclerk", "のおすすめコミック"),
    "shogakukan": ("shogakukan", "受賞作品"),
    "kodansha": ("kodansha", "受賞作品"),
}
_TEZUKA_PRIZES = {
    "マンガ大賞": "漫画大赏",
    "新生賞": "新生赏",
    "短編賞": "短篇赏",
    "特別賞": "特别赏",
}
_RANKED_MIN = {
    "konomanga-men": 10,
    "konomanga-women": 10,
    "konomanga-yome": 10,
    "booksellers": 15,
    "tsugimanga-comics": 20,
    "tsugimanga-web": 20,
    "note-rookies": 10,
}
_JCA_HEADINGS = {
    "大賞": "大赏",
    "まんが王国とっとり賞": "漫画王国鸟取赏",
    "まんが王国・土佐賞": "漫画王国土佐赏",
    "特別賞": "特别赏",
    "文部科学大臣賞": "文部科学大臣赏",
}
_JCA_DIVISIONS = {
    "コミック部門": "大赏 · 漫画部门",
    "萬画部門": "大赏 · 万画部门",
}


class _Row(NamedTuple):
    rank: int
    title: str
    note: str = ""


class _Edition(NamedTuple):
    year: int
    source: str
    url: str
    rows: list[_Row]
    published: date | None = None


def _konomanga(html: str, url: str, group: str) -> _Edition:
    category = {"men": "オトコ", "women": "オンナ"}[group]
    sections = re.split(r"<h[23]\b", html)
    for section in sections:
        if header := re.match(rf"[^>]*>(\d{{4}})年 {category}編 ランキング</h3>", section):
            hits = re.findall(r"同?(\d+)位『<strong>([^<]+)</strong>』", section)
            rows = [_Row(int(n), unescape(title)) for n, title in hits]
            return _Edition(int(header[1]), "ホビヲログ", url, rows)
    raise ValueError("missing annual top ten")


def _tsugi(html: str, url: str, group: str) -> _Edition:
    script = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not script:
        raise ValueError("no results published")
    props = json.loads(script[1])["props"]["pageProps"]
    if props["category"] != group:
        raise ValueError("unexpected award category")
    data = props["data"]
    published = datetime.fromisoformat(data["details"]["date"]).date()
    # The site's JSON lists all nominees in kana order and reports the actual rank separately.
    rows = sorted(_Row(e["rank"], e["title"]) for e in data["entries"] if e["rank"] is not None)
    return _Edition(published.year, "次にくるマンガ大賞", url, rows, published)


def _cmoa(html: str, url: str, family: str) -> _Edition:
    _, heading = _CMOA[family]
    blocks = re.split(r'<div class="common_title [^"]+">', html, maxsplit=2)
    if len(blocks) < 3:
        raise ValueError("missing annual sections")
    section = blocks[1]
    header = re.match(rf"第(\d+)回\((\d{{4}})年\){heading}</div>", section)
    if not header:
        raise ValueError("unexpected annual heading")
    # Shogakukan indexes by award year. Our editions use the following announcement year.
    year = int(header[2]) + int(family == "shogakukan")
    rows = []
    for item in re.findall(r"<li>(.*?)</li>", section, re.S):
        title = re.search(r'<p class="title_name">\s*<a [^>]+>([^<]+)</a>', item)
        if not title:
            raise ValueError("missing title")
        rank, label = 0, ""
        if family == "kodansha":
            category = re.search(r'class="each_prize [^"]+">([^<]+)</div>', item)
            if not category:
                raise ValueError("missing Kodansha category")
            label = {"少年部門": "少年部门", "少女部門": "少女部门", "総合部門": "综合部门"}[
                category[1]
            ]
        elif family != "shogakukan":
            badge = re.search(r'class="rank_num">\s*<img [^>]*alt="(大賞|\d+位)"', item)
            if not badge:
                raise ValueError("missing rank")
            rank = 1 if badge[1] == "大賞" else int(badge[1][:-1])
        rows.append(_Row(rank, unescape(title[1]).removesuffix("（コミック）"), label))
    if len(rows) != section.count('class="each_table '):
        raise ValueError("incomplete award list")
    return _Edition(year, f"コミックシーモア · 第 {header[1]} 届", url, rows)


def _note(feed: str, url: str, get: _Fetch) -> _Edition | None:
    # Only follow links to articles on the publisher's own site, never outbound RSS content.
    for item in ElementTree.fromstring(feed).iter("item"):
        issue = re.search(
            r"みんなが語ったマンガランキング(\d{4})を発表", item.findtext("title", "")
        )
        if not issue:
            continue
        year = int(issue[1])
        published = parsedate_to_datetime(item.findtext("pubDate", "")).astimezone(_JST).date()
        link = item.findtext("link", "")
        article = urlsplit(link)
        if (
            article.scheme != "https"
            or article.netloc != urlsplit(url).netloc
            or not re.fullmatch(r"/n/n[a-z0-9]+", article.path)
            or published.year != year
        ):
            raise ValueError("unexpected note article")
        chart = re.search(
            rf'<img [^>]*alt="{year}年 最終発表 みんなが語ったマンガランキング '
            r'新作。([^"]*?)。note調べ',
            get(link),
            re.S,
        )
        if not chart:
            raise ValueError("missing note newcomer chart")
        parts = re.split(r"、(?=\d+位\s)", chart[1])
        rows = [_Row(int(n), unescape(t)) for n, t in (p.split("位 ", 1) for p in parts)]
        return _Edition(year, "note 编辑部", link, rows, published)
    return None  # The annual announcement drops out of the rolling RSS feed.


class _Fetch:
    """One download per page per refresh, with a pause between requests to the same site."""

    def __init__(self, client: httpx.Client, interval: float):
        self.client = client
        self.interval = interval
        self.pages: dict[str, str] = {}
        self.last: dict[str, float] = {}

    def __call__(self, url: str) -> str:
        if url not in self.pages:
            host = urlsplit(url).netloc
            if host in self.last:
                time.sleep(max(0, self.last[host] + self.interval - time.monotonic()))
            try:
                r = _get(self.client, url)
                self.pages[url] = r.content.decode("utf-8")
            finally:
                self.last[host] = time.monotonic()
        return self.pages[url]


def _tezuka(html: str, url: str) -> _Edition:
    sections = re.split(r"<h2\b[^>]*>", html)
    for section in sections[1:]:
        header = re.match(r"\s*第(\d+)回（(\d{4})年）\s*</h2>", section)
        if not header:
            continue
        table = re.search(r"<table\b[^>]*>(.*?)</table>", section, re.S)
        if not table:
            raise ValueError("missing Tezuka prize table")
        rows: list[_Row] = []
        for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table[1], re.S):
            th = re.search(r"<th\b[^>]*>(.*?)</th>", tr, re.S)
            td = re.search(r"<td\b[^>]*>(.*?)</td>", tr, re.S)
            if not th or not td:
                continue
            raw_prize = re.sub(r"\s+", "", unescape(re.sub("<[^>]+>", "", th[1])))
            label = _TEZUKA_PRIZES.get(raw_prize)
            if not label:
                continue
            cell = unescape(re.sub("<[^>]+>", " ", td[1]))
            works = re.findall(r"『([^』]+)』", cell)
            if not works:
                if label == "特别赏":
                    continue
                raise ValueError(f"missing work title for {raw_prize}")
            for work in works:
                rows.append(_Row(0, re.sub(r"\s+", " ", work).strip(), label))
        year = int(header[2])
        special = re.search(
            rf'href="(https://www\.asahi\.com/special/tezukaosamu-culturalprize/{year}/)"',
            section,
        )
        return _Edition(
            year,
            f"朝日新闻社 · 第 {header[1]} 届",
            special[1] if special else url,
            rows,
        )
    raise ValueError("missing Tezuka annual section")


def _yome(html: str, url: str) -> _Edition:
    body = html.split('id="mw-content-text"', 1)[-1]
    latest: tuple[int, str, str] | None = None
    pattern = re.compile(
        r"『THE BEST MANGA (\d{4}) このマンガを読め[!！]』（([^）]*)）ベストテン"
        r".*?<table\b[^>]*>(.*?)</table>",
        re.S,
    )
    for match in pattern.finditer(body):
        year = int(match[1])
        if latest is None or year > latest[0]:
            latest = year, match[2], match[3]
    if latest is None:
        raise ValueError("missing Kono Manga wo Yome table")
    year, issue, table = latest
    rows: list[_Row] = []
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.S):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.S)
        if len(cells) < 2:
            continue
        rank_text = re.sub(r"\s+", "", unescape(re.sub("<[^>]+>", "", cells[0])))
        rank_m = re.fullmatch(r"(\d+)位", rank_text)
        if not rank_m:
            continue
        clean = re.sub(r"<sup\b[^>]*>.*?</sup>", "", cells[1], flags=re.S)
        title = re.sub(r"\s+", " ", unescape(re.sub("<[^>]+>", "", clean))).strip()
        rows.append(_Row(int(rank_m[1]), title))
    if not rows:
        raise ValueError("empty Kono Manga wo Yome table")
    vol = re.search(r"(\d+)", issue)
    source = f"《FREESTYLE》Vol.{vol[1]} · 日文维基" if vol else "《FREESTYLE》 · 日文维基"
    return _Edition(year, source, url, rows)


def _jca(html: str, url: str) -> _Edition:
    body = html.split("歴代受賞者", 1)[-1]
    for block in re.findall(r"<p\b[^>]*>(.*?)</p>", body, re.S):
        header = re.match(r"\s*<strong>\s*第(\d+)回（(\d{4})年度）\s*</strong>", block)
        if not header:
            continue
        lines = [
            re.sub(r"\s+", " ", unescape(re.sub("<[^>]+>", "", part))).strip()
            for part in re.split(r"<br\s*/?>", block)
        ]
        rows: list[_Row] = []
        current_label = ""
        skip_cartoon = False
        for line in lines[1:]:
            if not line:
                continue
            compact = line.replace(" ", "")
            if compact in _JCA_HEADINGS:
                current_label = _JCA_HEADINGS[compact]
                skip_cartoon = False
                continue
            if line.startswith("カーツーン部門"):
                skip_cartoon = True
                continue
            for prefix, div_label in _JCA_DIVISIONS.items():
                if line.startswith(prefix):
                    current_label = div_label
                    skip_cartoon = False
                    break
            if skip_cartoon or not current_label:
                continue
            for title in re.findall(r"「([^」]+)」", line):
                clean = re.sub(r"\s+", " ", title).strip()
                if not clean or clean.endswith("全作品"):
                    continue
                rows.append(_Row(0, clean, current_label))
        return _Edition(int(header[2]), f"日本漫画家协会 · 第 {header[1]} 届", url, rows)
    raise ValueError("missing JCA annual section")


def _latest(family: str, settings: Settings, get: _Fetch) -> _Edition | None:
    group = family.rsplit("-", 1)[-1]
    if family == "konomanga-yome":
        url = settings.ranking_yome_url
        return _yome(get(url), url)
    if family.startswith("konomanga-"):
        url = settings.ranking_konomanga_url
        return _konomanga(get(url), url, group)
    if family == "tezuka":
        url = settings.ranking_tezuka_url
        return _tezuka(get(url), url)
    if family == "mangakakyokai":
        url = settings.ranking_jca_url
        return _jca(get(url), url)
    if family.startswith("tsugimanga-"):
        url = settings.ranking_tsugi_url.format(category=group)
        return _tsugi(get(url), url, group)
    if family == "note-rookies":
        url = settings.ranking_note_rss
        return _note(get(url), url, get)
    url = settings.ranking_cmoa_url.format(prize=_CMOA[family][0])
    return _cmoa(get(url), url, family)


def _new_board(
    settings: Settings, titles: _Titles, family: str, old: Board, result: _Edition, today: date
) -> Board:
    rows = result.rows
    updated = result.published or today
    if updated > today or result.year > today.year + int(family.startswith("konomanga-")):
        raise ValueError("future edition")
    if family == "kodansha":
        if {row.note for row in rows} != {"少年部门", "少女部门", "综合部门"}:
            raise ValueError("missing Kodansha division")
    elif family == "shogakukan":
        if len(rows) < settings.ranking_shogakukan_min:
            raise ValueError("incomplete Shogakukan results")
    elif family == "tezuka":
        if len(rows) < settings.ranking_tezuka_min:
            raise ValueError("incomplete Tezuka results")
    elif family == "mangakakyokai":
        if len(rows) < settings.ranking_jca_min:
            raise ValueError("incomplete JCA results")
    elif family == "manga-taisho":
        if len(rows) < settings.ranking_taisho_min:
            raise ValueError("incomplete Manga Taisho results")
    elif len(rows) < _RANKED_MIN.get(family, len(old.entries)):
        raise ValueError("incomplete ranking")
    unranked = family in {"kodansha", "shogakukan", "tezuka", "mangakakyokai"}
    entries: list[Entry] = []
    seen: set[str] = set()
    for index, row in enumerate(rows, 1):
        if (
            not unranked
            and row.rank != index
            and not (entries and row.rank == entries[-1].position)
        ):
            raise ValueError("unexpected rank order")
        name = _key(row.title)
        if not name or name in seen:
            raise ValueError("missing or duplicate title")
        seen.add(name)
        wid = titles.match(row.title)
        entries.append(
            Entry(
                id=wid,
                position=row.rank,
                title=titles.original[wid] if wid else row.title.strip(),
                note=row.note,
            )
        )
    if sum(e.id is not None for e in entries) < len(entries) * settings.ranking_annual_min_match:
        raise ValueError("too few catalogue matches")
    kind = "获奖作品，按来源顺序展示，不分名次" if unranked else "作品，保留原榜名次"
    stamp = "公布" if result.published else "核验"
    return Board(
        id=re.sub(r"\d{4}", str(result.year), old.id),
        title=re.sub(r"\d{4}", str(result.year), old.title),
        source=result.source,
        source_url=result.url,
        updated=updated,
        group=old.group,
        description=f"收录 {len(entries)} 部{kind}。日期为{stamp}日。",
        entries=entries,
    )


def refresh_annual(settings: Settings, client: httpx.Client, titles: _Titles) -> int:
    get = _Fetch(client, settings.source_interval_s)
    today = datetime.now(_JST).date()
    failed = False
    latest: dict[str, tuple[int, Board]] = {}
    for board in current_boards(settings).values():
        if issue := re.search(r"-(\d{4})\b", board.id):
            family = board.id.replace(issue[0], "")
            if family not in latest or latest[family][0] < int(issue[1]):
                latest[family] = int(issue[1]), board
    for family in (
        *_CMOA,
        "tezuka",
        "mangakakyokai",
        "tsugimanga-comics",
        "tsugimanga-web",
        "konomanga-men",
        "konomanga-women",
        "konomanga-yome",
        "note-rookies",
    ):
        try:
            year, old = latest[family]
            result = _latest(family, settings, get)
            if result is None or result.year <= year:
                print(f"{family}: unchanged ({year})")
                continue
            board = _new_board(settings, titles, family, old, result, today)
            _save(settings.data_dir / "rankings" / f"rankings-annual-{board.id}.json", board)
            print(f"{board.id}: {len(board.entries)} entries")
        except (
            httpx.HTTPError,
            httpx.InvalidURL,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            ElementTree.ParseError,
        ) as exc:
            print(f"{family}: kept previous edition ({exc})")
            failed = True
    return int(failed)
