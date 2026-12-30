"""Personal blogs and editorial features, separate from reviews and news."""

from dataclasses import replace

import httpx
import pytest
from tests.atlas_support import Atlas

from manga_atlas.build.schema import Role
from manga_atlas.config import Settings
from manga_atlas.query import ranking_indie
from manga_atlas.query.rankings import Board, load_boards


@pytest.fixture
def indie(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    atlas = Atlas(settings.data_dir)
    for wid, title in enumerate(["空", "空", "船", "海", "別国"], 1):
        atlas.work(wid, name=title)
    atlas.con.execute("UPDATE work SET region=CASE WHEN id=5 THEN '中国' ELSE '日本' END")
    atlas.person(1, "出版社")
    atlas.credit(2, 1, Role.PUBLISHER)
    atlas.save()
    monkeypatch.setattr(ranking_indie, "current_boards", lambda _: {})
    return replace(
        settings,
        source_interval_s=0,
        ranking_next_rss="https://next.example/feed",
        ranking_next_features=2,
        ranking_ikkan_atom="https://ikkan.example/feed",
        ranking_minna_url="https://minna.example/picks",
        ranking_minna_issues=1,
        ranking_utopia_url="https://utopia.example/topics",
        ranking_utopia_issues=1,
        ranking_realsound_url="https://realsound.example/book/?s=BEST5",
        ranking_realsound_features=1,
        ranking_mangapedia_url="https://mangapedia.example/gd/",
        ranking_mangapedia_features=1,
    )


RSS = """<rss><channel>
<item><category>ニュース</category><title>漫画1選</title></item>
<item><category>おすすめ・◯選</category><title>発表まとめ</title></item>
<item><category>おすすめ・◯選</category><title>漫画4選</title>
<pubDate>Mon, 01 Apr 2024 09:00:00 +0900</pubDate>
<link>https://next.example/recommend</link>
<description><![CDATA[<p>『海』</p><h3>1. 『船』</h3><h3>2. 『空』</h3>
<h3>3. 『別国』</h3><h3>4. 『船』</h3>]]></description></item></channel></rss>"""
ATOM = """<feed xmlns="urn:atom" xmlns:dc="urn:dc">
<entry><dc:subject>その他</dc:subject><title>【オススメ】作者／海</title></entry>
<entry><dc:subject>【オススメ】一巻</dc:subject><title>【オススメ】作者／新作</title>
<issued>2024-04-01T11:27:00+09:00</issued>
<link rel="alternate" href="https://ikkan.example/42"/></entry></feed>"""
WEEK = "https://minna.example/posts/weekly-2024-04-01"
MONTH = "https://utopia.example/topics/april-2024-notable-releases"
RS_POST = "https://realsound.example/book/2024/12/post-100.html"
MP_GUIDE = "https://mangapedia.example/gd/abc123"


@pytest.fixture
def pages(indie: Settings) -> dict[str, str]:
    return {
        indie.ranking_next_rss: RSS,
        indie.ranking_ikkan_atom: ATOM,
        indie.ranking_minna_url: '<a href="/posts/weekly-2024-04-01"></a>'
        '<a href="/posts/weekly-2024-03-25"></a>',
        WEEK: '<time datetime="2024-04-01"><h1>今週の注目マンガ1選</h1>'
        '<section class="mini-pick" data-series="海"></section>',
        indie.ranking_utopia_url: '<article><a href="/topics/april-2024-notable-releases">'
        '<p class="topics-card__date">2024/03/19</p><h3>2024年4月の注目漫画新刊1選！</h3>'
        '</a></article><article><a href="/topics/april-9999-notable-releases">'
        '<p class="topics-card__date">9999/03/19</p><h3>9999年4月の注目漫画新刊1選！</h3>'
        "</a></article>",
        MONTH: "<h1>2024年4月の注目漫画新刊1選！</h1><h3>空 2</h3>"
        '<strong class="topic-manga-card__title">空<span>2巻</span></strong>'
        '<span class="topic-manga-card__meta"><span>出版社</span><time dateTime="2024-04-05">',
        indie.ranking_realsound_url: f'<a href="{RS_POST}">【2024年漫画BEST5】編集者編</a>',
        RS_POST: '{"datePublished":"2024-12-29T10:00:00+09:00"}<p>1位 『船』作者</p>',
        indie.ranking_mangapedia_url: '<a href="/gd/abc123">おすすめ漫画特集5選！</a>',
        MP_GUIDE: "<p>2024/05/18</p><h2>『海』</h2>",
    }


def refresh(settings: Settings, pages: dict[str, str]) -> int:
    def respond(request: httpx.Request) -> httpx.Response:
        page = pages[str(request.url)]
        return httpx.Response(200, text=page) if page else httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        return ranking_indie.refresh_indie(settings, client)


def test_article_selection_and_exact_mapping(indie: Settings, pages: dict[str, str]) -> None:
    assert refresh(indie, pages) == 0
    boards = load_boards(indie.data_dir / "rankings")
    assert len(boards) == 6
    for board in boards.values():
        assert board.group == "indie" and len(board.entries) == 1
        assert board.entries[0].position == 0
        assert board.entries[0].source_url == board.source_url
    assert boards["indie-next"].entries[0].id == 3
    assert boards["indie-ikkan"].entries[0].id is None
    assert boards["indie-ikkan"].entries[0].title == "新作"
    assert boards["indie-minna"].entries[0].id == 4
    assert boards["indie-minna"].source_url == WEEK
    assert boards["indie-utopia"].source_url == MONTH
    assert boards["indie-utopia"].entries[0].id == 2
    assert boards["indie-utopia"].entries[0].note == "2024-04-05 · 第 2 卷"
    assert str(boards["indie-utopia"].updated) == "2024-03-19"
    assert boards["indie-realsound"].entries[0].id == 3
    assert boards["indie-realsound"].entries[0].note == "2024-12-29 · 编辑年度精选 #1"
    assert boards["indie-mangapedia"].entries[0].id == 4
    assert boards["indie-mangapedia"].entries[0].note == "2024-05-18 · おすすめ漫画特集5選"


def test_no_recent_choices_and_partial_failure(
    indie: Settings, pages: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert refresh(indie, pages) == 0
    directory = indie.data_dir / "rankings"
    saved = {path: path.read_bytes() for path in directory.iterdir()}
    boards: dict[str, Board] = load_boards(directory)
    monkeypatch.setattr(ranking_indie, "current_boards", lambda _: boards)
    pages[indie.ranking_next_rss] = (
        "<rss><channel><item><title>ニュース</title></item></channel></rss>"
    )
    pages[indie.ranking_ikkan_atom] = ATOM.replace("2024-04-01", "2023-04-01")
    assert refresh(indie, pages) == 0
    assert all(path.read_bytes() == data for path, data in saved.items())
    pages[indie.ranking_next_rss] = RSS.replace("https://next.example", "https://other.example")
    pages[indie.ranking_ikkan_atom] = ATOM.replace("新作", "船").replace("2024-04-01", "2024-05-01")
    pages[WEEK] = ""
    pages[MONTH] = pages[MONTH].replace("1選", "2選")
    assert refresh(indie, pages) == 1
    changed = [p.name for p, data in saved.items() if p.read_bytes() != data]
    assert changed == ["rankings-indie-ikkan.json"]


def test_bad_feed_format_keeps_previous_files(indie: Settings, pages: dict[str, str]) -> None:
    pages[indie.ranking_next_rss] = RSS.replace("漫画4選", "漫画5選")
    pages[indie.ranking_ikkan_atom] = "<html>"
    assert refresh(indie, pages) == 1
    saved = load_boards(indie.data_dir / "rankings")
    assert set(saved) == {"indie-utopia", "indie-minna", "indie-realsound", "indie-mangapedia"}


def test_missing_second_feature_does_not_pull_in_older_article(
    indie: Settings, pages: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    second = """<item><category>おすすめ・◯選</category><title>漫画1選</title>
        <pubDate>Sun, 31 Mar 2024 09:00:00 +0900</pubDate>
        <link>https://next.example/second</link>
        <description><![CDATA[<h2>1. 『海』</h2>]]></description></item>"""
    older = second.replace("second", "older").replace("31 Mar", "24 Mar")
    feed = RSS.replace("</channel>", second + older + "</channel>")
    pages[indie.ranking_next_rss] = feed
    assert refresh(indie, pages) == 0
    directory = indie.data_dir / "rankings"
    path = directory / "rankings-indie-next.json"
    previous = path.read_bytes()
    boards = load_boards(directory)
    monkeypatch.setattr(ranking_indie, "current_boards", lambda _: boards)
    assert boards["indie-next"].entries[-1].source_url.endswith("/second")
    for damaged in (feed.replace("<h2>1. 『海』</h2>", "<p>...</p>", 1), feed.replace(second, "")):
        pages[indie.ranking_next_rss] = damaged
        assert refresh(indie, pages) == 1
        assert path.read_bytes() == previous
    pages[indie.ranking_next_rss] = feed.replace("01 Apr", "08 Apr")
    assert refresh(indie, pages) == 0
    assert "2024-04-08" in path.read_text()


def test_multi_issue_minna_and_editorial_validation(indie: Settings, pages: dict[str, str]) -> None:
    prior = "https://minna.example/posts/weekly-2024-03-25"
    pages[prior] = (
        '<time datetime="2024-03-25"><h1>今週の注目マンガ1選</h1>'
        '<section class="mini-pick" data-series="船"></section>'
    )
    multi = replace(indie, ranking_minna_issues=2)
    assert refresh(multi, pages) == 0
    boards = load_boards(multi.data_dir / "rankings")
    assert [e.id for e in boards["indie-minna"].entries] == [4, 3]
    pages[RS_POST] = "<p>no date</p>"
    pages[MP_GUIDE] = "<p>2024/05/18</p><h2>无书名</h2>"
    assert refresh(indie, pages) == 1


def test_indie_dedups_by_work_id_matches_latest_url_and_ignores_script_dates(
    indie: Settings, pages: dict[str, str]
) -> None:
    # Loose-key punctuation variants of the same work deduplicate by work_id;
    # non-chronological picks keep board.source_url aligned with board.updated.
    older_post = "https://realsound.example/book/2023/12/post-50.html"
    newer_post = "https://realsound.example/book/2024/12/post-100.html"
    pages[indie.ranking_realsound_url] = (
        f'<a href="{older_post}">【2023年漫画BEST5】旧榜</a>'
        f'<a href="{newer_post}">【2024年漫画BEST5】新榜</a>'
    )
    pages[older_post] = '{"datePublished":"2023-12-20T10:00:00+09:00"}<p>1位 『船〜』</p>'
    pages[newer_post] = '{"datePublished":"2024-12-29T10:00:00+09:00"}<p>1位 『船~』</p>'
    # Asset URL date inside <script> before <h2> must not override the visible article date.
    pages[MP_GUIDE] = (
        '<script>var img="/2019/01/01/banner.png";</script>'
        "<header><time>2024/05/18</time></header><h2>『海』</h2>"
    )
    multi = replace(indie, ranking_realsound_features=2)
    assert refresh(multi, pages) == 0
    boards = load_boards(multi.data_dir / "rankings")
    assert [e.id for e in boards["indie-realsound"].entries] == [3]
    assert str(boards["indie-realsound"].updated) == "2024-12-29"
    assert boards["indie-realsound"].source_url == newer_post
    assert str(boards["indie-mangapedia"].updated) == "2024-05-18"
