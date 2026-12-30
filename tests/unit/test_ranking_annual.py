from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime

import httpx
import pytest
from tests.atlas_support import Atlas

from manga_atlas import cli
from manga_atlas.config import Settings
from manga_atlas.query import ranking_annual as annual
from manga_atlas.query.db import open_catalog
from manga_atlas.query.ranking_refresh import _Titles
from manga_atlas.query.rankings import current_boards


@pytest.fixture
def catalogue(settings: Settings) -> _Titles:
    atlas = Atlas(settings.data_dir)
    for wid in range(1, 11):
        atlas.work(wid, name=f"テスト漫画{wid}")
    atlas.con.execute("UPDATE work SET region='日本'")
    atlas.save()
    return _Titles(open_catalog(settings).con)


def test_refresh_next_edition_preserves_ties_and_source_isolation(
    settings: Settings, catalogue: _Titles, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Clock(datetime):
        @staticmethod
        def now(tz: object) -> object:
            return datetime(2027, 12, 20)

    calls: list[str] = []
    top = [1, 2, 3, 4, 5, 6, 7, 7, 9, 10]
    titles = "".join(
        f"<p>{n}位『<strong>テスト漫画{i}</strong>』</p>" for i, n in enumerate(top, 1)
    )
    html = f"<h3>2028年 オンナ編 ランキング</h3>{titles}<h3>2027年 オトコ編 ランキング</h3>"

    def fetch(client: httpx.Client, url: str, **_: object) -> httpx.Response:
        calls.append(url)
        if url == settings.ranking_konomanga_url:
            return httpx.Response(200, text=html, request=httpx.Request("GET", url))
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(annual, "datetime", Clock)
    monkeypatch.setattr(httpx.Client, "get", fetch)
    monkeypatch.setattr(cli, "load", lambda: replace(settings, source_interval_s=0))
    assert cli.main(["refresh-rankings", "--only", "annual"]) == 1
    assert calls.count(settings.ranking_konomanga_url) == 1
    boards = current_boards(settings)
    assert "konomanga-2027-women" in boards
    assert [entry.position for entry in boards["konomanga-2028-women"].entries] == top
    path = settings.data_dir / "rankings" / "rankings-annual-konomanga-2028-women.json"
    previous = path.read_bytes()
    html = html.replace("テスト漫画1<", "未收录<")
    cli.main(["refresh-rankings", "--only", "annual"])
    assert path.read_bytes() == previous


def test_annual_rejects_gaps_duplicates_and_low_coverage(
    settings: Settings, catalogue: _Titles
) -> None:
    old = current_boards(settings)["konomanga-2027-men"]
    rows = [annual._Row(i, f"テスト漫画{i}") for i in range(1, 11)]
    for broken in (
        rows[:3],
        [*rows[:-1], rows[0]],
        [*rows[:-1], annual._Row(11, "別冊")],
        [annual._Row(i, f"別冊{i}") for i in range(1, 11)],
    ):
        edition = annual._Edition(2028, "test", "https://example.org", broken)
        with pytest.raises(ValueError):
            annual._new_board(
                settings, catalogue, "konomanga-men", old, edition, date(2027, 12, 20)
            )
    # A previous edition with a tie at cutoff (11 entries) must not block a normal 10-entry year.
    tied_old = old.model_copy(update={"entries": [*old.entries, old.entries[-1]]})
    next_edition = annual._Edition(2028, "test", "https://example.org", rows)
    board = annual._new_board(
        settings, catalogue, "konomanga-men", tied_old, next_edition, date(2027, 12, 20)
    )
    assert len(board.entries) == 10


def test_prize_index_handles_announcement_year_and_rank_badges() -> None:
    def block(year: int, heading: str, badge: str) -> str:
        return (
            f'<div class="common_title blue">第72回({year}年){heading}</div>'
            '<li><div class="each_table clearfix">'
            f'{badge}<p class="title_name"><a href="/">テスト漫画</a></p></div></li>'
            '<div class="common_title blue">previous</div>'
        )

    url = "https://example.org/"
    shogakukan = annual._cmoa(block(2026, "受賞作品", ""), url, "shogakukan")
    assert shogakukan.year == 2027 and shogakukan.rows[0].rank == 0
    kodansha = annual._cmoa(
        block(2027, "受賞作品", '<div class="each_prize blue">少年部門</div>'), url, "kodansha"
    )
    assert kodansha.rows[0].note == "少年部门"
    badge = '<div class="rank_num"><img alt="大賞"></div>'
    assert annual._cmoa(block(2027, "のマンガ大賞", badge), url, "manga-taisho").rows[0].rank == 1
    with pytest.raises(ValueError):
        annual._cmoa(block(2027, "のおすすめコミック", ""), url, "booksellers")


def test_tsugi_reads_actual_ranks_from_nominees() -> None:
    data = {
        "category": "web",
        "data": {
            "details": {"date": "2027-09-16T00:00:00.000Z"},
            "entries": [
                {"rank": 2, "title": "A"},
                {"rank": None, "title": "B"},
                {"rank": 1, "title": "C"},
            ],
        },
    }
    page = json.dumps({"props": {"pageProps": data}})
    html = f'<script id="__NEXT_DATA__" type="application/json">{page}</script>'
    chart = annual._tsugi(html, "https://example.org", "web")
    assert chart.published == date(2027, 9, 16)
    assert [r.title for r in chart.rows] == ["C", "A"]
    with pytest.raises(ValueError):
        annual._tsugi(html, "https://example.org", "comics")


def test_note_requires_final_newcomer_chart_on_publisher_site() -> None:
    url = "https://example.org/rss"
    feed = """<rss><channel><item><title>みんなが語ったマンガランキング2027を発表</title>
        <pubDate>Thu, 23 Dec 2027 11:00:00 +0900</pubDate>
        <link>https://example.org/n/n123abc</link></item></channel></rss>"""
    article = (
        '<img alt="2027年 最終発表 みんなが語ったマンガランキング '
        '新作。1位 甲、乙、2位 丙。note調べ">'
    )
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text=article))
    ) as client:
        fetch = annual._Fetch(client, 0)
        assert annual._note("<rss/>", url, fetch) is None
        chart = annual._note(feed, url, fetch)
        assert chart and [r.title for r in chart.rows] == ["甲、乙", "丙"]
        with pytest.raises(ValueError):
            annual._note(feed.replace("example.org", "other.org"), url, fetch)


def test_tezuka_parses_latest_edition_skips_org_special_and_matches_variants(
    settings: Settings, catalogue: _Titles
) -> None:
    html = """
    <h2>第31回（2027年）</h2>
    <table class="table">
      <tr><th>マンガ大賞</th><td>『テスト漫画1』作者A</td></tr>
      <tr><th>新生賞</th><td>『テスト漫画2』作者B</td></tr>
      <tr><th>短編賞</th><td>『テスト漫画3』作者C</td></tr>
      <tr><th>特別賞</th><td>某記念館（顕彰活動に対して）</td></tr>
    </table>
    <a href="https://www.asahi.com/special/tezukaosamu-culturalprize/2027/">特集</a>
    <h2>第30回（2026年）</h2>
    <table class="table"><tr><th>マンガ大賞</th><td>『旧作』</td></tr></table>
    """
    url = settings.ranking_tezuka_url
    edition = annual._tezuka(html, url)
    assert edition.year == 2027
    assert edition.source == "朝日新闻社 · 第 31 届"
    assert edition.url == "https://www.asahi.com/special/tezukaosamu-culturalprize/2027/"
    assert edition.rows == [
        annual._Row(0, "テスト漫画1", "漫画大赏"),
        annual._Row(0, "テスト漫画2", "新生赏"),
        annual._Row(0, "テスト漫画3", "短篇赏"),
    ]
    old = current_boards(settings)["tezuka-2026"]
    board = annual._new_board(settings, catalogue, "tezuka", old, edition, date(2027, 5, 1))
    assert board.id == "tezuka-2027"
    assert [(e.id, e.position, e.note) for e in board.entries] == [
        (1, 0, "漫画大赏"),
        (2, 0, "新生赏"),
        (3, 0, "短篇赏"),
    ]
    with pytest.raises(ValueError):
        annual._tezuka(html.replace("『テスト漫画1』", "無題"), url)
    short = edition._replace(rows=edition.rows[:2])
    with pytest.raises(ValueError):
        annual._new_board(settings, catalogue, "tezuka", old, short, date(2027, 5, 1))


def test_yome_selects_highest_year_strips_footnotes_and_preserves_ties(
    settings: Settings, catalogue: _Titles
) -> None:
    ranks = [1, 2, 3, 4, 5, 6, 7, 8, 8, 10]
    rows_html = "".join(
        f"<tr><td>{pos}位</td><td>テスト漫画{i}<sup>[注 {i}]</sup></td><td>作者</td></tr>"
        for i, pos in enumerate(ranks, 1)
    )
    html = (
        '<div id="mw-content-text">'
        "<h3>『THE BEST MANGA 2027 このマンガを読め!』（フリースタイル70特集）ベストテン</h3>"
        '<table class="wikitable"><tr><td>1位</td><td>旧作</td></tr></table>'
        "<h3>『THE BEST MANGA 2028 このマンガを読め!』（フリースタイル74特集）ベストテン</h3>"
        f'<table class="wikitable"><tr><th>順位</th><th>作品名</th></tr>{rows_html}</table>'
        "</div>"
    )
    edition = annual._yome(html, settings.ranking_yome_url)
    assert edition.year == 2028
    assert edition.source == "《FREESTYLE》Vol.74 · 日文维基"
    assert [(r.rank, r.title) for r in edition.rows] == [
        (pos, f"テスト漫画{i}") for i, pos in enumerate(ranks, 1)
    ]
    old = current_boards(settings)["konomanga-yome-2027"]
    board = annual._new_board(
        settings, catalogue, "konomanga-yome", old, edition, date(2027, 12, 26)
    )
    assert board.id == "konomanga-yome-2028"
    assert [e.position for e in board.entries] == ranks
    assert [e.id for e in board.entries] == list(range(1, 11))
    with pytest.raises(ValueError):
        annual._yome('<div id="mw-content-text"></div>', settings.ranking_yome_url)


def test_jca_parses_latest_edition_skips_cartoons_and_career_awards(
    settings: Settings, catalogue: _Titles
) -> None:
    html = """
    <h3>歴代受賞者（日本漫画家協会賞および文部科学大臣賞）</h3>
    <p><strong>第56回（2027年度）</strong><br>
    <strong>大賞</strong><br>
    コミック部門「テスト漫画1」作者A<br>
    カーツーン部門「一コマ風刺」作者B<br>
    萬画部門<br>「テスト漫画2」作者C<br>
    <strong><strong>まんが王国とっとり賞</strong></strong><br>
    「テスト漫画3」作者D<br>
    <strong>文部科学大臣賞</strong><br>
    「巨匠 全作品」巨匠</p>
    <hr class="cp_hr02">
    <p><strong>第55回（2026年度）</strong><br><strong>大賞</strong><br>コミック部門「旧作」</p>
    """
    edition = annual._jca(html, settings.ranking_jca_url)
    assert edition.year == 2027
    assert edition.source == "日本漫画家协会 · 第 56 届"
    assert edition.rows == [
        annual._Row(0, "テスト漫画1", "大赏 · 漫画部门"),
        annual._Row(0, "テスト漫画2", "大赏 · 万画部门"),
        annual._Row(0, "テスト漫画3", "漫画王国鸟取赏"),
    ]
    old = current_boards(settings)["mangakakyokai-2026"]
    board = annual._new_board(settings, catalogue, "mangakakyokai", old, edition, date(2027, 4, 20))
    assert board.id == "mangakakyokai-2027"
    assert [(e.id, e.position, e.note) for e in board.entries] == [
        (1, 0, "大赏 · 漫画部门"),
        (2, 0, "大赏 · 万画部门"),
        (3, 0, "漫画王国鸟取赏"),
    ]
    short = edition._replace(rows=edition.rows[:1])
    with pytest.raises(ValueError):
        annual._new_board(settings, catalogue, "mangakakyokai", old, short, date(2027, 4, 20))
    with pytest.raises(ValueError):
        annual._jca("<html></html>", settings.ranking_jca_url)
