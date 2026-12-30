import asyncio
import json
from collections.abc import Callable, Coroutine
from typing import Any

import httpx
import pytest

from manga_atlas.suwayomi import (
    GraphQLError,
    MangaGone,
    MangaState,
    SourceFailure,
    SourceTimeout,
    SuwayomiClient,
    SuwayomiUnavailable,
    manga_url,
)

Handler = Callable[[dict[str, Any]], httpx.Response]


def client(handler: Handler) -> SuwayomiClient:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/graphql"
        return handler(json.loads(request.content))

    return SuwayomiClient(
        "http://suwayomi.test/",
        timeout=1,
        source_timeout=1,
        empty_markers=("漫画结果为空",),
        dead_markers=("漫畫未找到",),
        no_chapters_markers=("No chapters found",),
        transport=httpx.MockTransport(respond),
    )


def data(payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"data": payload})


def error(message: str) -> httpx.Response:
    return httpx.Response(200, json={"errors": [{"message": message}], "data": None})


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def test_search_parses_results_in_order() -> None:
    def handler(body: dict[str, Any]) -> httpx.Response:
        assert body["variables"]["input"] == {
            "source": "42",
            "type": "SEARCH",
            "page": 1,
            "query": "乒乓",
        }
        mangas = [
            {
                "id": 7,
                "title": "乒乓",
                "author": "松本大洋",
                "artist": None,
                "sourceId": "42",
            },
            {
                "id": 8,
                "title": "乒乓告白",
                "author": None,
                "artist": None,
                "sourceId": "42",
            },
        ]
        return data({"fetchSourceManga": {"mangas": mangas}})

    found = run(client(handler).search("42", "乒乓"))
    assert [(m.id, m.title, m.creators) for m in found] == [
        (7, "乒乓", "松本大洋"),
        (8, "乒乓告白", None),
    ]


def test_search_empty_marker_means_no_hits() -> None:
    assert run(client(lambda _: error("漫画结果为空")).search("1", "x")) == []


def test_search_errors_are_source_failures() -> None:
    msg = "Exception while fetching data (/fetchSourceManga) : Connect timed out\r\n\r\njava.io..."
    with pytest.raises(SourceFailure, match=r"^Connect timed out$"):
        run(client(lambda _: error(msg)).search("1", "x"))


def test_details_dead_entry_and_fields() -> None:
    def handler(body: dict[str, Any]) -> httpx.Response:
        assert body["variables"]["input"] == {"id": 5, "fetchManga": True, "fetchChapters": True}
        manga = {
            "id": 5,
            "title": "t",
            "author": "a",
            "artist": "b",
            "sourceId": "1",
        }
        return data({"fetchMangaAndChapters": {"manga": manga}})

    assert run(client(handler).manga(5)).creators == "a, b"
    with pytest.raises(MangaGone):
        run(client(lambda _: error("漫畫未找到!")).manga(5))


def test_unreachable_and_timeouts() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def make(transport: Callable[[httpx.Request], httpx.Response]) -> SuwayomiClient:
        return SuwayomiClient(
            "http://x", timeout=1, source_timeout=1, transport=httpx.MockTransport(transport)
        )

    with pytest.raises(SuwayomiUnavailable):
        run(make(refuse).search("1", "q"))
    with pytest.raises(SourceTimeout):
        run(make(slow).search("1", "q"))
    with pytest.raises(SuwayomiUnavailable):  # Suwayomi's own database being slow is not a source
        run(make(slow).library())
    with pytest.raises(SuwayomiUnavailable):
        run(client(lambda _: httpx.Response(502, text="bad gateway")).ping())
    with pytest.raises(SourceTimeout):
        run(make(slow).fetch_chapters(1))
    with pytest.raises(SuwayomiUnavailable):
        run(make(refuse).fetch_chapters(1))
    with pytest.raises(SuwayomiUnavailable):
        run(make(slow).manga_state(1))


def test_manga_state_reads_suwayomis_own_database() -> None:
    def handler(body: dict[str, Any]) -> httpx.Response:
        assert body["query"].startswith("query ")  # no mutation: nothing is fetched
        assert body["variables"] == {"id": 9}
        manga = {"sourceId": "42", "initialized": True, "chapters": {"totalCount": 0}}
        return data({"manga": manga})

    assert run(client(handler).manga_state(9)) == MangaState("42", True, 0)
    with pytest.raises(GraphQLError):  # an id Suwayomi does not know
        run(client(lambda _: error("manga not found")).manga_state(9))


def test_fetch_chapters_counts_them_and_waits_for_the_source() -> None:
    read_timeouts: list[float] = []

    def respond(request: httpx.Request) -> httpx.Response:
        read_timeouts.append(request.extensions["timeout"]["read"])
        body = json.loads(request.content)
        if "FetchChapters" in body["query"]:
            assert body["variables"] == {"input": {"mangaId": 5}}
            return data({"fetchChapters": {"chapters": [{"id": 1}, {"id": 2}, {"id": 3}]}})
        manga = {"sourceId": "42", "initialized": True, "chapters": {"totalCount": 0}}
        return data({"manga": manga})

    c = SuwayomiClient(
        "http://x", timeout=1, source_timeout=7, transport=httpx.MockTransport(respond)
    )
    assert run(c.manga_state(5)).chapter_count == 0
    assert run(c.fetch_chapters(5)) == 3
    assert read_timeouts == [1, 7]  # the database answers quickly; the source gets longer


def test_fetch_chapters_errors_are_the_entrys_source() -> None:
    msg = "Exception while fetching data (/fetchChapters) : Connect timed out\r\n\r\njava.io..."
    with pytest.raises(SourceFailure, match=r"^Connect timed out$"):
        run(client(lambda _: error(msg)).fetch_chapters(5))
    with pytest.raises(MangaGone):  # the entry's page is gone: the source itself is fine
        run(client(lambda _: error("漫畫未找到!")).fetch_chapters(5))


def test_no_chapters_listed_is_an_answer_not_a_failure() -> None:
    msg = "Exception while fetching data (/fetchChapters) : No chapters found\r\n\r\njava..."
    assert run(client(lambda _: error(msg)).fetch_chapters(5)) == 0


def test_details_of_an_entry_without_chapters_are_asked_alone() -> None:
    asked: list[bool] = []
    path = "/fetchMangaAndChapters"

    def handler(body: dict[str, Any]) -> httpx.Response:
        with_chapters = body["variables"]["input"]["fetchChapters"]
        asked.append(with_chapters)
        if with_chapters:
            return error(f"Exception while fetching data ({path}) : No chapters found")
        manga = {"id": 5, "title": "t", "author": "a", "sourceId": "1"}
        return data({"fetchMangaAndChapters": {"manga": manga}})

    assert run(client(handler).manga(5)).creators == "a"
    assert asked == [True, False]


def test_manga_url_is_where_the_web_ui_shows_an_entry() -> None:
    assert manga_url("http://suwayomi.test:4567", 12) == "http://suwayomi.test:4567/manga/12"
    assert manga_url("http://suwayomi.test:4567//", 12) == "http://suwayomi.test:4567/manga/12"


def test_library_and_categories() -> None:
    def handler(body: dict[str, Any]) -> httpx.Response:
        if "Library" in body["query"]:
            node = {"id": 3, "title": "魔男伊奇", "author": "西修", "artist": None, "sourceId": "9",
                    "categories": {"nodes": [{"id": 2}]}}  # fmt: skip
            return data({"mangas": {"nodes": [node]}})
        return data(
            {"categories": {"nodes": [{"id": 0, "name": "Default"}, {"id": 2, "name": "百合"}]}}
        )

    c = client(handler)
    [entry] = run(c.library())
    assert (entry.id, entry.title, entry.source_id, entry.category_ids) == (
        3,
        "魔男伊奇",
        "9",
        (2,),
    )
    assert [cat.name for cat in run(c.categories())] == ["Default", "百合"]


def test_category_writes_only_add() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(body: dict[str, Any]) -> httpx.Response:
        bodies.append(body)
        if "createCategory" in body["query"]:
            return data(
                {
                    "createCategory": {
                        "category": {"id": 4, "name": body["variables"]["input"]["name"]}
                    }
                }
            )
        return data({"updateMangasCategories": {"mangas": []}})

    c = client(handler)
    assert run(c.create_category("恐怖")).id == 4
    run(c.add_to_category(4, [9, 8, 9]))
    run(c.add_to_category(4, []))  # nothing to do: no request
    assert len(bodies) == 2
    assert bodies[1]["variables"]["input"] == {"ids": [8, 9], "patch": {"addToCategories": [4]}}


def test_source_exists_and_ping() -> None:
    def handler(body: dict[str, Any]) -> httpx.Response:
        if "Source" in body["query"]:
            return (
                data({"source": {"id": "1"}}) if body["variables"]["id"] == "1" else error("null")
            )
        return data({"aboutServer": {"version": "v2.4"}})

    c = client(handler)
    assert run(c.source_exists("1")) and not run(c.source_exists("2"))
    assert run(c.ping()) == "v2.4"


def test_reader_queries_mutations_and_scoped_images() -> None:
    ch_node = {
        "id": 91,
        "mangaId": 7,
        "name": "第1话",
        "chapterNumber": 1.0,
        "sourceOrder": 1,
        "uploadDate": "1784217600000",
        "isRead": False,
        "lastPageRead": 3,
        "lastReadAt": "1795222412",
        "pageCount": 20,
        "isBookmarked": False,
        "scanlator": None,
    }
    calls: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/manga/7/thumbnail":
            return httpx.Response(
                200, content=b"\xff\xd8\xff", headers={"content-type": "image/jpg"}
            )
        if request.url.path == "/api/v1/manga/7/chapter/1/page/0":
            return httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"})
        if request.url.path == "/api/v1/manga/9/thumbnail":
            return httpx.Response(404)
        if request.url.path == "/api/v1/manga/8/thumbnail":
            return httpx.Response(
                200, content=b"<svg onload=alert(1)/>", headers={"content-type": "image/svg+xml"}
            )
        if request.url.path == "/api/v1/manga/10/thumbnail":
            return httpx.Response(
                200, content=b"<html>bad</html>", headers={"content-type": "image/png"}
            )
        if request.url.path == "/api/v1/manga/11/thumbnail":
            return httpx.Response(302, headers={"location": "https://evil.test"})
        body = json.loads(request.content)
        calls.append(body)
        q = body["query"]
        if "ChapterSource" in q:
            return data({"chapter": {"manga": {"sourceId": "z1"}}})
        if "MangaChapters" in q:
            return data(
                {
                    "manga": {
                        "id": 7,
                        "title": "终将成为你",
                        "author": "仲谷鳰",
                        "artist": None,
                        "sourceId": "z1",
                        "inLibrary": True,
                        "initialized": True,
                        "thumbnailUrl": "/api/v1/manga/7/thumbnail",
                    },
                    "chapters": {"nodes": [ch_node]},
                }
            )
        if "FetchChapterPages" in q:
            return data(
                {
                    "fetchChapterPages": {
                        "chapter": ch_node,
                        "pages": [
                            "/api/v1/manga/7/chapter/1/page/0",
                            "/api/graphql",  # rejected by PAGE_PATH_RE
                        ],
                    }
                }
            )
        if "UpdateChapter" in q:
            return data({"updateChapter": {"chapter": {"id": 91}}})
        if "UpdateManga" in q:
            return data({"updateManga": {"manga": {"id": 7, "inLibrary": False}}})
        if "RecentChapters" in q:
            return data(
                {
                    "chapters": {
                        "nodes": [
                            ch_node
                            | {
                                "manga": {
                                    "id": 7,
                                    "title": "终将成为你",
                                    "sourceId": "z1",
                                    "thumbnailUrl": "/api/v1/manga/7/thumbnail",
                                    "inLibrary": True,
                                }
                            }
                        ]
                    }
                }
            )
        if "RecentUpdates" in q:
            return data(
                {
                    "chapters": {
                        "nodes": [
                            ch_node
                            | {
                                "isDownloaded": True,
                                "fetchedAt": "1795222412",
                                "manga": {
                                    "id": 7,
                                    "title": "终将成为你",
                                    "sourceId": "z1",
                                    "thumbnailUrl": "/api/v1/manga/7/thumbnail",
                                    "inLibrary": True,
                                },
                            }
                        ]
                    }
                }
            )
        if "UpdateChapters" in q:
            return data({"updateChapters": {"chapters": [{"id": 91}]}})
        if "EnqueueDownloads" in q:
            return data({"enqueueChapterDownloads": {"downloadStatus": {"state": "STARTED"}}})
        if "UpdateLibrary" in q:
            return data(
                {
                    "updateLibrary": {
                        "updateStatus": {
                            "jobsInfo": {"isRunning": True, "finishedJobs": 1, "totalJobs": 4}
                        }
                    }
                }
            )
        if "LibraryUpdateStatus" in q:
            return data(
                {
                    "libraryUpdateStatus": {
                        "jobsInfo": {"isRunning": False, "finishedJobs": 4, "totalJobs": 4}
                    }
                }
            )
        raise AssertionError(f"unexpected query: {q}")

    c = SuwayomiClient(
        "http://suwayomi.test",
        timeout=1,
        source_timeout=2,
        transport=httpx.MockTransport(respond),
    )
    assert run(c.chapter_source(91)) == "z1"
    rm = run(c.manga_chapters(7))
    assert rm.title == "终将成为你" and rm.in_library is True and len(rm.chapters) == 1
    assert rm.chapters[0].last_page_read == 3

    cp = run(c.fetch_chapter_pages(91))
    assert cp.pages == ("/api/v1/manga/7/chapter/1/page/0",)

    run(c.update_chapter(91, last_page_read=5, is_read=True))
    assert calls[-1]["variables"]["input"] == {
        "id": 91,
        "patch": {"lastPageRead": 5, "isRead": True},
    }
    run(c.batch_update_chapters([92, 91, 91], is_read=True, is_bookmarked=False))
    assert calls[-1]["variables"]["input"] == {
        "ids": [91, 92],
        "patch": {"isRead": True, "isBookmarked": False},
    }
    run(c.enqueue_downloads([91, 92, 91]))
    assert calls[-1]["variables"]["input"] == {"ids": [91, 92]}
    run(c.set_in_library(7, False))
    assert calls[-1]["variables"]["input"] == {"id": 7, "patch": {"inLibrary": False}}

    recent = run(c.recent_chapters(10))
    assert len(recent) == 1 and recent[0].manga_id == 7

    updates = run(c.recent_updates(10))
    assert len(updates) == 1 and updates[0].chapter.is_downloaded is True
    trig = run(c.trigger_library_update())
    assert (trig.is_running, trig.finished, trig.total) == (True, 1, 4)
    st = run(c.library_update_status())
    assert (st.is_running, st.finished, st.total) == (False, 4, 4)

    assert run(c.fetch_image("/api/v1/manga/7/thumbnail")) == (b"\xff\xd8\xff", "image/jpeg")
    assert run(c.fetch_image("/api/v1/manga/7/chapter/1/page/0")) == (b"\x89PNG", "image/png")
    with pytest.raises(MangaGone):
        run(c.fetch_image("/api/v1/manga/9/thumbnail"))
    for bad_img in (
        "/api/v1/manga/8/thumbnail",
        "/api/v1/manga/10/thumbnail",
        "/api/v1/manga/11/thumbnail",
    ):
        with pytest.raises(SourceFailure):
            run(c.fetch_image(bad_img))
    for bad in (
        "/api/graphql",
        "/api/v1/manga/7/../settings",
        "/api/v1/manga/7/thumbnail\n",
        "https://evil.test/x.jpg",
    ):
        with pytest.raises(ValueError, match="unsupported"):
            run(c.fetch_image(bad))


def test_latest_uploads_only_reads_cached_chapters() -> None:
    def handler(body: dict[str, Any]) -> httpx.Response:
        assert body["query"].startswith("query LatestUploads") and "fetchedAt" in body["query"]
        assert "latestUploadedChapter" in body["query"] and "inLibrary" not in body["query"]
        assert body["variables"] == {"ids": [1, 2, 3, 4]}
        return data(
            {
                "mangas": {
                    "nodes": [
                        {"id": 1, "sourceId": "s", "latestUploadedChapter": None},
                        {"id": 2, "sourceId": "s", "latestUploadedChapter": {"uploadDate": "0"}},
                        {
                            "id": 3,
                            "sourceId": "s",
                            "latestUploadedChapter": {
                                "uploadDate": "1723334422110",
                                "fetchedAt": "1723334424",
                                "name": "Chapter",
                            },
                        },
                        {
                            "id": 4,
                            "sourceId": "s",
                            "latestUploadedChapter": {"fetchedAt": "1777777777777"},
                        },
                    ]
                }
            }
        )

    [upload] = run(client(handler).latest_uploads(range(1, 5)))
    assert (upload.manga_id, upload.source_id) == (3, "s")
    assert upload.fetched_at == 1723334424
    assert (upload.upload_date, upload.name) == (1723334422110, "Chapter")
    assert run(client(handler).latest_uploads([])) == []
    with pytest.raises(SuwayomiUnavailable):
        run(client(lambda _: data({"mangas": None})).latest_uploads([1]))
