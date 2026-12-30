import json
from dataclasses import replace
from datetime import date

import httpx
import pytest
from tests.atlas_support import Atlas

from manga_atlas import cli
from manga_atlas.build.schema import Role
from manga_atlas.config import Settings
from manga_atlas.query.rankings import current_boards


def _posts(*topics: str, stamp: str = "2030-02-01T08:00:00") -> bytes:
    cards = "".join(
        f'<li class="card top" data-rank="{n}" data-url="https://x.com/m/status/{n}" '
        f'data-name="{name}" data-likes="1042" data-reposts="22" data-bookmarks="5">'
        f'<details class="note"><p>{topic}</p><p class="note-review">「無関係」</p></details></li>'
        for n, (name, topic) in enumerate((s.split("|") for s in topics), 1)
    )
    return (
        f'<p class="updated-at"><time datetime="{stamp}+09:00"></time></p><ol>{cards}</ol>'
    ).encode()


def _sales(*books: str, day: str = "2030年2月4日") -> bytes:
    rows = "".join(
        f'<tr><td>{n}位</td><td><a href="/buy">{book}</a></td><td>(画)作者甲</td>'
        f"<td>出版社</td><td>2030年1月</td><td>{20_000 - n:,}部</td></tr>"
        for n, book in enumerate(books, 1)
    )
    return (
        f'<p class="rank-title__top2">{day}付</p>'
        '<p class="rank-title__top1">（2030年1月21日～2030年1月27日）</p>'
        f'<table class="ranking-table"><tr><th>順位</th></tr>{rows}</table>'
    ).encode("cp932")


def _comic_days_page(
    *items: tuple[str, str],
    suspense: tuple[tuple[str, str], ...] | None = None,
    stamp: str = "2030-02-01T19:00:00Z",
    span: int = 7,
) -> bytes:
    def to_edges(rows: tuple[tuple[str, str], ...]) -> list[dict[str, object]]:
        return [
            {"node": {"title": title, "firstEpisode": {"permalink": link}}} for title, link in rows
        ]

    genres: list[dict[str, object]] = []
    if suspense is not None:
        genres.append({"name": "サスペンス", "series": {"edges": to_edges(suspense)}})
    else:
        genres.append({"name": "サスペンス", "series": {"edges": to_edges(items)}})
    payload = {
        "props": {
            "pageProps": {
                "data": {
                    "all": {
                        "aggregatedAt": stamp,
                        "aggregationSpan": span,
                        "series": {"edges": to_edges(items)},
                    },
                    "genres": genres,
                }
            }
        }
    }
    return f'<script id="__NEXT_DATA__">{json.dumps(payload)}</script>'.encode()


@pytest.fixture
def pages(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    atlas = Atlas(settings.data_dir)
    for wid, name in enumerate(
        [
            "海の探偵",
            "星の旅人",
            "星の旅人",
            "アニメ",
            "空色物語",
            "図書館物語",
            "イラスト",
            "空の旅 —特別編—",
        ],
        1,
    ):
        atlas.work(wid, name=name)
    atlas.con.execute("UPDATE work SET region=CASE WHEN id=5 THEN '中国' ELSE '日本' END")
    atlas.person(1, "作者甲")
    atlas.credit(3, 1, Role.ARTIST)
    atlas.save()
    content: dict[str, bytes] = {}

    def get(client: httpx.Client, url: str) -> httpx.Response:
        if url not in content:
            raise httpx.ConnectError("offline")
        return httpx.Response(200, request=httpx.Request("GET", url), content=content[url])

    monkeypatch.setattr(
        cli, "load", lambda: replace(settings, ranking_oricon_limit=3, ranking_comic_days_limit=3)
    )
    monkeypatch.setattr(httpx.Client, "get", get)
    monkeypatch.setattr("manga_atlas.query.ranking_community.refresh_community", lambda *_: 0)
    monkeypatch.setattr("manga_atlas.query.ranking_annual.refresh_annual", lambda *_: 0)
    monkeypatch.setattr("manga_atlas.query.ranking_indie.refresh_indie", lambda *_: 0)
    return content


def test_x_preserves_positions_skips_ambiguity_and_only_updates_new_editions(
    settings: Settings, pages: dict[str, bytes]
) -> None:
    path = settings.data_dir / "rankings" / "rankings-hot.json"
    pages[settings.ranking_x_url] = _posts(
        "a|「アニメ」",
        "a|「星の旅人」",
        "a|「海の探偵」",
        "a|「空色物語」",
        "海の探偵公式|新企画",
        "図書館物語【公式】|新刊",
        "a|「イラスト」",
        "a|「海の探偵」と「図書館物語」",
    )
    command = ["refresh-rankings", "--only", "x"]
    assert cli.main(command) == 0
    first = path.read_bytes()
    board = current_boards(settings)["x-japan"]
    assert [(e.id, e.position) for e in board.entries] == [(1, 3), (6, 6)]
    assert board.entries[0].source_url == "https://x.com/m/status/3"
    assert board.entries[0].note == "1,042 赞 · 22 转帖"
    for when in ("2030-02-01T08:00:00", "2030-01-31T18:00:00"):
        pages[settings.ranking_x_url] = _posts("a|「海の探偵」", stamp=when)
        assert cli.main(command) == 0
        assert path.read_bytes() == first
    pages[settings.ranking_x_url] = _posts("a|「海の探偵」", stamp="2030-02-01T18:00:00")
    assert cli.main(command) == 0
    assert current_boards(settings)["x-japan"].source_url.endswith("2030-02-01-pm/")


def test_x_checks_post_count_before_filtering_and_keeps_previous_file(
    settings: Settings, pages: dict[str, bytes]
) -> None:
    command = ["refresh-rankings", "--only", "x"]
    label = "<dt>載せた投稿</dt>"
    pages[settings.ranking_x_url] = (
        _posts("a|「海の探偵」", "a|「星の旅人」", "a|「海の探偵」")
        + (label + "<dd>3件</dd>").encode()
    )
    assert cli.main(command) == 0
    assert len(current_boards(settings)["x-japan"].entries) == 1
    path = settings.data_dir / "rankings" / "rankings-hot.json"
    previous = path.read_bytes()
    partial = _posts("a|「図書館物語」", stamp="2030-02-02T08:00:00")
    for count in ("<dd>3件</dd>", "<dd>不明件</dd>", ""):
        pages[settings.ranking_x_url] = partial + (label + count).encode()
        assert cli.main(command) == 1
        assert path.read_bytes() == previous


def test_sales_and_x_fail_independently(settings: Settings, pages: dict[str, bytes]) -> None:
    pages[settings.ranking_oricon_url] = _sales("星の旅人 3", "不明 5", "星の旅人 II")
    assert cli.main(["refresh-rankings"]) == 1  # X offline
    board = current_boards(settings)["oricon-weekly"]
    assert [e.id for e in board.entries] == [3, None, 3]
    assert board.entries[0].note == "第 3 卷 · 本周约售 19,999 册"
    assert board.entries[1].title == "不明"
    assert "II" in board.entries[2].note
    path = settings.data_dir / "rankings" / "rankings-sales.json"
    previous = path.read_bytes()
    pages[settings.ranking_oricon_url] = _sales("不明 1", "不明 2", "不明 3")
    assert cli.main(["refresh-rankings", "--only", "oricon"]) == 0
    assert previous == path.read_bytes()
    pages[settings.ranking_oricon_url] = _sales("星の旅人 4")
    pages[settings.ranking_x_url] = _posts("a|『海の探偵』")
    assert cli.main(["refresh-rankings"]) == 1
    assert previous == path.read_bytes()
    assert current_boards(settings)["x-japan"].entries[0].id == 1


def test_empty_or_invalid_sources_keep_files(settings: Settings, pages: dict[str, bytes]) -> None:
    valid = _posts("a|「海の探偵」")
    for body in (b"", _posts("a|「星の旅人」"), valid.replace(b"x.com", b"other.org")):
        pages[settings.ranking_x_url] = body
        assert cli.main(["refresh-rankings", "--only", "x"]) == 1
    assert not (settings.data_dir / "rankings").exists()


def test_cli_groups_and_partial_failure(
    pages: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def community(*args: object) -> int:
        calls.append("community")
        return 0

    def annual(*args: object) -> int:
        calls.append("annual")
        return 1

    def indie(*args: object) -> int:
        calls.append("indie")
        return 0

    monkeypatch.setattr("manga_atlas.query.ranking_community.refresh_community", community)
    monkeypatch.setattr("manga_atlas.query.ranking_annual.refresh_annual", annual)
    monkeypatch.setattr("manga_atlas.query.ranking_indie.refresh_indie", indie)
    assert cli.main(["refresh-rankings", "--only", "indie"]) == 0
    assert calls == ["indie"]
    assert cli.main(["refresh-rankings", "--only", "community"]) == 0
    assert calls == ["indie", "community"]
    assert cli.main(["refresh-rankings"]) == 1
    assert calls == ["indie", "community", "community", "annual", "indie"]


def test_comic_days_parses_next_data_normalizes_titles_and_guards_links(
    settings: Settings, pages: dict[str, bytes]
) -> None:
    path = settings.data_dir / "rankings" / "rankings-comic-days.json"
    suspense_path = settings.data_dir / "rankings" / "rankings-comic-days-suspense.json"
    command = ["refresh-rankings", "--only", "comic-days"]
    pages[settings.ranking_comic_days_url] = _comic_days_page(
        ("海の探偵", "https://comic-days.com/episode/1"),
        ("空の旅 −特別編−", "https://other.example/episode/2"),
        ("星の旅人", "https://comic-days.com/episode/3"),
        ("図書館物語", "https://comic-days.com/episode/4"),
        suspense=(
            ("図書館物語", "https://comic-days.com/episode/4"),
            ("海の探偵", "https://comic-days.com/episode/1"),
            ("未収録", "https://comic-days.com/episode/9"),
        ),
    )
    assert cli.main(command) == 0
    first = path.read_bytes()
    first_suspense = suspense_path.read_bytes()
    boards = current_boards(settings)
    board = boards["comic-days-weekly"]
    assert board.updated == date(2030, 2, 2)
    assert [(e.id, e.title, e.position, e.source_url) for e in board.entries] == [
        (1, "海の探偵", 1, "https://comic-days.com/episode/1"),
        (8, "空の旅 —特別編—", 2, ""),
        (None, "星の旅人", 3, "https://comic-days.com/episode/3"),
    ]
    susp = boards["comic-days-suspense"]
    assert susp.source_url == settings.ranking_comic_days_suspense_url
    assert [e.id for e in susp.entries] == [6, 1, None]
    for stamp in ("2030-02-01T20:00:00Z", "2030-01-31T19:00:00Z"):
        pages[settings.ranking_comic_days_url] = _comic_days_page(
            ("図書館物語", "https://comic-days.com/episode/4"),
            ("海の探偵", "https://comic-days.com/episode/1"),
            ("未収録", "https://comic-days.com/episode/9"),
            stamp=stamp,
        )
        assert cli.main(command) == 0
        assert path.read_bytes() == first
        assert suspense_path.read_bytes() == first_suspense
    for broken in (
        b"<html></html>",
        _comic_days_page(("海の探偵", ""), stamp="2030-02-02T19:00:00Z"),
        _comic_days_page(
            ("海の探偵", ""), ("海の探偵", ""), ("図書館物語", ""), stamp="2030-02-02T19:00:00Z"
        ),
        _comic_days_page(
            ("未収録1", ""), ("未収録2", ""), ("未収録3", ""), stamp="2030-02-02T19:00:00Z"
        ),
    ):
        pages[settings.ranking_comic_days_url] = broken
        assert cli.main(command) == 1
        assert path.read_bytes() == first
    # Suspense failure must not block weekly update on a newer date.
    pages[settings.ranking_comic_days_url] = _comic_days_page(
        ("図書館物語", "https://comic-days.com/episode/4"),
        ("海の探偵", "https://comic-days.com/episode/1"),
        ("未収録", "https://comic-days.com/episode/9"),
        suspense=(),
        stamp="2030-02-03T19:00:00Z",
    )
    assert cli.main(command) == 1
    assert current_boards(settings)["comic-days-weekly"].updated == date(2030, 2, 4)
    assert suspense_path.read_bytes() == first_suspense


def test_sale_fullwidth_credits_posts_first_paragraph_and_safe_redirects(
    settings: Settings,
) -> None:
    from manga_atlas.query.db import open_catalog
    from manga_atlas.query.ranking_refresh import _get, _Posts, _Titles

    atlas = Atlas(settings.data_dir)
    atlas.work(1, name="星の旅人")
    atlas.con.execute("UPDATE work SET region='日本'")
    atlas.person(1, "作者甲")
    atlas.credit(1, 1, Role.ARTIST)
    atlas.save()
    titles = _Titles(open_catalog(settings).con)
    assert titles.sale("星の旅人", "（原作）別名／（構成）作者甲") == 1

    parser = _Posts()
    parser.feed('<li class="card"><details class="note"><p>第一段</p><p>第二段</p></details></li>')
    assert parser.cards[0]["topic"] == "第一段"

    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://site.example/start":
            return httpx.Response(302, headers={"Location": "https://www.site.example/final"})
        if url == "https://www.site.example/final":
            return httpx.Response(200, text="ok")
        if url == "https://site.example/offsite":
            return httpx.Response(302, headers={"Location": "https://evil.example/x"})
        if url == "https://site.example/downgrade":
            return httpx.Response(302, headers={"Location": "http://site.example/x"})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert _get(client, "https://site.example/start").text == "ok"
        with pytest.raises(ValueError, match="disallowed redirect"):
            _get(client, "https://site.example/offsite")
        with pytest.raises(ValueError, match="disallowed redirect"):
            _get(client, "https://site.example/downgrade")
