"""Integration tests for the built-in reader, reading history and unified favorites API."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.suwayomi_support import FakeSuwayomi, Work, make_atlas

from manga_atlas.availability import state
from manga_atlas.config import Settings, Source
from manga_atlas.suwayomi import (
    Chapter,
    ChapterPages,
    LibraryManga,
    MangaState,
    ReaderManga,
    RecentRead,
)
from manga_atlas.web.app import create_app

HEADERS = {"X-Atlas": "1"}
WORKS = [
    Work(101, "やがて君になる", "终将成为你", authors=("仲谷鳰",), collects=900),
    Work(102, "安達としまむら", "安达与岛村", authors=("入间人间",), collects=700),
]


def _ch(
    cid: int,
    mid: int,
    order: int,
    name: str,
    *,
    is_read: bool = False,
    last_page: int = 0,
    last_read_at: int = 0,
    pages: int = 20,
) -> Chapter:
    return Chapter(
        id=cid,
        manga_id=mid,
        name=name,
        chapter_number=float(order),
        source_order=order,
        upload_date=1784217600000,
        is_read=is_read,
        last_page_read=last_page,
        last_read_at=last_read_at,
        page_count=pages,
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    base = Settings(data_dir=tmp_path)
    return replace(
        base,
        sources=(Source("z1", "中一"), Source("z2", "中二")),
        source_interval_s=0.0,
        source_timeout_s=1.0,
    )


@pytest.fixture
def fake() -> FakeSuwayomi:
    f = FakeSuwayomi()
    c1 = _ch(1001, 51, 1, "第1话", is_read=True, last_page=19, last_read_at=1795220000, pages=20)
    c2 = _ch(1002, 51, 2, "第2话", is_read=False, last_page=4, last_read_at=1795221000, pages=24)
    c3 = _ch(1003, 51, 3, "第3话", is_read=False, last_page=0, last_read_at=0, pages=22)
    f.reader_mangas[51] = ReaderManga(
        id=51,
        title="终将成为你",
        author="仲谷鳰",
        artist=None,
        source_id="z1",
        in_library=False,
        initialized=True,
        thumbnail_url="/api/v1/manga/51/thumbnail",
        chapters=(c1, c2, c3),
    )
    f.states[51] = MangaState("z1", True, 3)
    f.fetches[51] = 3
    f.chapter_pages[1002] = ChapterPages(
        chapter=c2,
        pages=(
            "/api/v1/manga/51/chapter/2/page/0",
            "/api/v1/manga/51/chapter/2/page/1",
            "/api/graphql",  # invalid path must not leak
        ),
    )
    f.images["/api/v1/manga/51/chapter/2/page/0"] = (b"PAGE0", "image/jpeg")
    f.images["/api/v1/manga/51/thumbnail"] = (b"THUMB", "image/png")
    return f


@pytest.fixture
def client(settings: Settings, fake: FakeSuwayomi) -> Iterator[TestClient]:
    make_atlas(settings.atlas_db, WORKS)
    app = create_app(settings)
    app.state.suwayomi_client_factory = lambda _settings: fake
    with TestClient(app, base_url=f"http://{settings.host}:{settings.port}") as c:
        yield c


def test_reader_manga_pages_and_image_proxy(client: TestClient, fake: FakeSuwayomi) -> None:
    r = client.get("/api/reader/manga/51?work=101")
    assert r.status_code == 200
    body = r.json()
    assert body["manga"]["source_name"] == "中一"
    assert body["work"]["id"] == 101
    assert body["resume_chapter_id"] == 1002
    assert len(body["chapters"]) == 3

    p = client.post("/api/reader/chapter/1002/pages", json={"manga_id": 51}, headers=HEADERS)
    assert p.status_code == 200
    pdata = p.json()
    assert pdata["pages"] == [
        "/api/reader/manga/51/chapter/2/page/0",
        "/api/reader/manga/51/chapter/2/page/1",
    ]
    assert (pdata["prev_chapter_id"], pdata["next_chapter_id"]) == (1001, 1003)

    img = client.get("/api/reader/manga/51/chapter/2/page/0")
    assert img.status_code == 200
    assert img.content == b"PAGE0"
    assert img.headers["content-type"] == "image/jpeg"
    assert img.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in img.headers["content-security-policy"]
    assert "max-age=86400" in img.headers["cache-control"]

    thumb = client.get("/api/reader/manga/51/thumbnail")
    assert thumb.status_code == 200 and thumb.content == b"THUMB"
    assert client.get("/api/reader/manga/51/chapter/2/page/99").status_code == 404
    assert client.get("/api/reader/manga/999").status_code == 404

    ref = client.post("/api/reader/manga/51/refresh?work=101", headers=HEADERS)
    assert ref.status_code == 200 and len(fake.of("fetch_chapters")) == 1


def test_pages_gate_applies_without_manga_id_and_opens_breaker(
    client: TestClient, settings: Settings, fake: FakeSuwayomi
) -> None:
    from manga_atlas.suwayomi import SourceFailure

    fake.chapter_pages[1002] = SourceFailure("upstream error")
    for _ in range(settings.breaker_failures):
        assert client.post("/api/reader/chapter/1002/pages", headers=HEADERS).status_code == 502
    cooled = client.post("/api/reader/chapter/1002/pages", headers=HEADERS)
    assert cooled.status_code == 503
    assert "冷却中" in cooled.json()["error"]


def test_history_chapter_switch_dismiss_guard_and_resume_timestamp(
    client: TestClient, settings: Settings, fake: FakeSuwayomi
) -> None:
    assert client.delete("/api/history/0", headers=HEADERS).status_code == 422

    # Record chapter 2 (numbered, 24 pages), then switch to unnumbered extra (no page count).
    client.put(
        "/api/reader/chapter/1002/progress",
        json={
            "manga_id": 51,
            "page": 5,
            "page_count": 24,
            "is_read": False,
            "work_id": 101,
            "chapter_name": "第2话",
            "chapter_number": 2.0,
        },
        headers=HEADERS,
    )
    extra = client.put(
        "/api/reader/chapter/1003/progress",
        json={
            "manga_id": 51,
            "page": 1,
            "page_count": 0,
            "is_read": False,
            "chapter_name": "番外",
            "chapter_number": None,
        },
        headers=HEADERS,
    ).json()["progress"]
    assert extra["chapter_number"] is None
    assert extra["page_count"] == 0
    assert extra["work_id"] == 101  # preserved across chapter switches

    # When Suwayomi has a newer read timestamp than local history, resume follows Suwayomi.
    with state.connect(settings) as con:
        con.execute("UPDATE history SET read_at = '2020-01-01T00:00:00Z' WHERE manga_id = 51")
    res = client.get("/api/reader/manga/51").json()
    assert res["resume_chapter_id"] == 1002


def test_favorites_skips_missing_catalog_work_and_older_state_db(
    client: TestClient, settings: Settings, fake: FakeSuwayomi
) -> None:
    import sqlite3

    # Simulate an older state.db without history/history_dismissed and a dropped work id.
    settings.state_db.unlink(missing_ok=True)
    con = sqlite3.connect(settings.state_db)
    con.executescript(
        "CREATE TABLE availability(work_id INTEGER, source_id TEXT, state TEXT,"
        " manga_id INTEGER, title TEXT, author_match INTEGER, checked_at TEXT, via TEXT,"
        " PRIMARY KEY(work_id, source_id)) WITHOUT ROWID;"
        "CREATE TABLE library(manga_id INTEGER PRIMARY KEY, source_id TEXT, title TEXT,"
        " work_id INTEGER, synced_at TEXT);"
        "CREATE TABLE favorite(work_id INTEGER PRIMARY KEY, added_at TEXT NOT NULL);"
        "INSERT INTO favorite VALUES (999999, '2026-01-01T00:00:00Z');"
        "INSERT INTO favorite VALUES (101, '2026-01-02T00:00:00Z');"
    )
    con.commit()
    con.close()

    work_row = client.get("/api/work/101").json()
    assert work_row["progress"] is None
    assert work_row["favorite_status"] == "plan"
    assert client.get("/api/history").json()["items"] == []
    hub = client.get("/api/favorites")
    assert hub.status_code == 200
    assert [it["id"] for it in hub.json()["favorites"]] == [101]
    assert hub.json()["favorites"][0]["status"] == "plan"


def test_progress_sync_history_merge_and_dismiss(
    client: TestClient, settings: Settings, fake: FakeSuwayomi
) -> None:
    suwa_ch = _ch(2001, 77, 1, "第1话", last_page=6, last_read_at=1700000000, pages=30)
    fake.recent = [
        RecentRead(
            chapter=suwa_ch,
            manga_id=77,
            manga_title="外站漫画",
            source_id="z2",
            in_library=True,
            thumbnail_url="/api/v1/manga/77/thumbnail",
        )
    ]

    saved = client.put(
        "/api/reader/chapter/1002/progress",
        json={
            "manga_id": 51,
            "page": 9,
            "page_count": 24,
            "is_read": False,
            "work_id": 101,
            "source_id": "z1",
            "title": "终将成为你",
            "chapter_name": "第2话",
            "chapter_number": 2.0,
        },
        headers=HEADERS,
    )
    assert saved.status_code == 200
    assert saved.json()["synced"] is True
    assert fake.updated_chapters == [(1002, {"lastPageRead": 9, "isRead": False})]

    # Work detail exposes the latest reading progress for '继续阅读'.
    work_detail = client.get("/api/work/101").json()
    assert work_detail["progress"]["chapter_id"] == 1002
    assert work_detail["progress"]["page"] == 9

    # History merges local + Suwayomi, newest first.
    hist = client.get("/api/history").json()["items"]
    assert [it["manga_id"] for it in hist] == [51, 77]
    assert hist[0]["work_id"] == 101 and hist[0]["cover"] == "/cover/101"
    assert hist[1]["work_id"] is None and hist[1]["cover"] == "/api/reader/manga/77/thumbnail"

    # Dismissing a Suwayomi-sourced item hides it until read again later.
    assert client.delete("/api/history/77", headers=HEADERS).status_code == 204
    assert [it["manga_id"] for it in client.get("/api/history").json()["items"]] == [51]

    # Clear all history removes everything.
    assert client.delete("/api/history", headers=HEADERS).status_code == 204
    assert client.get("/api/history").json()["items"] == []

    # Local progress still saves even when Suwayomi is unreachable.
    fake.down = True
    offline = client.put(
        "/api/reader/chapter/1003/progress",
        json={
            "manga_id": 51,
            "page": 2,
            "page_count": 22,
            "is_read": False,
            "work_id": 101,
            "source_id": "z1",
            "title": "终将成为你",
            "chapter_name": "第3话",
        },
        headers=HEADERS,
    )
    assert offline.status_code == 200 and offline.json()["synced"] is False
    assert [it["manga_id"] for it in client.get("/api/history").json()["items"]] == [51]


def test_library_toggle_and_unified_favorites_hub(
    client: TestClient, settings: Settings, fake: FakeSuwayomi
) -> None:
    assert client.put("/api/favorites/101", headers=HEADERS).status_code == 204
    with state.connect(settings) as con:
        con.execute(
            "INSERT INTO availability VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (101, "z1", "yes", 51, "终将成为你", 1, state.to_text(state.utc_now()), "title"),
        )
    fake.items = [
        LibraryManga(
            id=88,
            title="书架漫画",
            author="作者A",
            artist=None,
            source_id="z2",
            category_ids=(0,),
            unread_count=12,
            last_read_chapter_id=3001,
            last_read_chapter_name="第5话",
            last_read_page=7,
            last_read_page_count=20,
            last_read_at=1795222000,
        )
    ]

    toggled = client.put("/api/reader/manga/51/library", json={"in_library": True}, headers=HEADERS)
    assert toggled.status_code == 200 and toggled.json() == {"manga_id": 51, "in_library": True}
    assert fake.library_toggles == [(51, True)]

    hub = client.get("/api/favorites").json()
    assert len(hub["favorites"]) == 1
    assert hub["favorites"][0]["id"] == 101
    assert hub["favorites"][0]["status"] == "plan"
    assert hub["favorites"][0]["best_manga"]["manga_id"] == 51
    assert len(hub["library"]) == 1
    assert hub["library"][0]["manga_id"] == 88
    assert hub["library"][0]["unread_count"] == 12
    assert hub["library"][0]["progress"]["chapter_id"] == 3001

    # Update favorite tracking status without touching added_at, reject invalid status.
    assert (
        client.put("/api/favorites/101", json={"status": "reading"}, headers=HEADERS).status_code
        == 204
    )
    assert client.get("/api/work/101").json()["favorite_status"] == "reading"
    assert client.get("/api/favorites").json()["favorites"][0]["status"] == "reading"
    assert (
        client.put("/api/favorites/101", json={"status": "bogus"}, headers=HEADERS).status_code
        == 422
    )
    assert client.delete("/api/favorites/101", headers=HEADERS).status_code == 204
    assert client.get("/api/work/101").json()["favorite_status"] is None


def test_updates_batch_download_source_search_and_bind(
    client: TestClient, settings: Settings, fake: FakeSuwayomi
) -> None:
    from tests.suwayomi_support import manga

    from manga_atlas.suwayomi import LibraryUpdateStatus

    ch_new = _ch(1003, 51, 3, "第3话", is_read=False, last_page=0, pages=22)
    fake.updates = [
        RecentRead(
            chapter=ch_new,
            manga_id=51,
            manga_title="终将成为你",
            source_id="z1",
            in_library=True,
            thumbnail_url="/api/v1/manga/51/thumbnail",
        )
    ]
    fake.update_status = LibraryUpdateStatus(is_running=True, finished=1, total=3)

    # All new write endpoints enforce X-Atlas: 1.
    assert client.post("/api/updates/refresh").status_code == 403
    assert (
        client.put(
            "/api/reader/chapters/batch", json={"chapter_ids": [1001], "is_read": True}
        ).status_code
        == 403
    )
    assert (
        client.post("/api/reader/chapters/download", json={"chapter_ids": [1001]}).status_code
        == 403
    )
    assert client.post("/api/reader/search", json={"query": "终将成为你"}).status_code == 403
    assert (
        client.put(
            "/api/reader/bind",
            json={"work_id": 101, "source_id": "z2", "manga_id": 62, "title": "终将成为你"},
        ).status_code
        == 403
    )

    up = client.get("/api/updates")
    assert up.status_code == 200
    assert up.json()["items"][0]["chapter_id"] == 1003
    assert up.json()["status"] == {"is_running": True, "finished": 1, "total": 3}

    ref = client.post("/api/updates/refresh", headers=HEADERS)
    assert ref.status_code == 200 and ref.json()["status"] == {
        "is_running": True,
        "finished": 1,
        "total": 3,
    }
    assert client.get("/api/updates/status").json()["status"] == {
        "is_running": True,
        "finished": 1,
        "total": 3,
    }

    # Batch mark read & bookmark + validation (including config-driven max limits).
    b = client.put(
        "/api/reader/chapters/batch",
        json={"chapter_ids": [1001, 1002], "is_read": True, "is_bookmarked": True},
        headers=HEADERS,
    )
    assert b.status_code == 200 and b.json() == {"ok": True, "count": 2}
    assert fake.batch_updates == [([1001, 1002], {"isRead": True, "isBookmarked": True})]
    assert (
        client.put(
            "/api/reader/chapters/batch",
            json={"chapter_ids": [0], "is_read": True},
            headers=HEADERS,
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/api/reader/chapters/batch", json={"chapter_ids": [1001]}, headers=HEADERS
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/api/reader/chapters/batch",
            json={"chapter_ids": list(range(1, settings.reader_batch_max + 2)), "is_read": True},
            headers=HEADERS,
        ).status_code
        == 422
    )

    # Enqueue chapter downloads.
    dl = client.post(
        "/api/reader/chapters/download", json={"chapter_ids": [1002, 1003, 1002]}, headers=HEADERS
    )
    assert dl.status_code == 200 and dl.json() == {"ok": True, "queued": 2}
    assert fake.downloads == [[1002, 1003]]
    assert (
        client.post(
            "/api/reader/chapters/download",
            json={"chapter_ids": list(range(1, settings.reader_download_max + 2))},
            headers=HEADERS,
        ).status_code
        == 422
    )

    # In-app source search and manual bind -> surfaces as alt_sources on reader manga.
    fake.searches[("z2", "终将成为你")] = [manga(62, "终将成为你", source="z2", author="仲谷鳰")]
    sr = client.post(
        "/api/reader/search", json={"query": "终将成为你", "source_id": "z2"}, headers=HEADERS
    )
    assert sr.status_code == 200
    assert sr.json()["results"][0]["manga_id"] == 62

    bound = client.put(
        "/api/reader/bind",
        json={"work_id": 101, "source_id": "z2", "manga_id": 62, "title": "终将成为你"},
        headers=HEADERS,
    )
    assert bound.status_code == 200
    rm = client.get("/api/reader/manga/51?work=101").json()
    assert rm["alt_sources"] == [
        {
            "source_id": "z2",
            "source_name": "中二",
            "manga_id": 62,
            "state": "yes",
            "title": "终将成为你",
        }
    ]


def test_manual_bind_survives_recheck_alt_sources_ttl_resume_and_search_breaker(
    client: TestClient, settings: Settings, fake: FakeSuwayomi
) -> None:
    import json

    from manga_atlas.suwayomi import SourceFailure

    # 1. Manual binding on a zh source survives a subsequent non-forced /api/work/101/check
    #    even when live source search would return no hits.
    assert (
        client.put(
            "/api/reader/bind",
            json={"work_id": 101, "source_id": "z1", "manga_id": 51, "title": "终将成为你"},
            headers=HEADERS,
        ).status_code
        == 200
    )
    stream = client.post("/api/work/101/check", json={"force": False}, headers=HEADERS)
    assert stream.status_code == 200
    lines = [json.loads(line) for line in stream.text.splitlines() if line.strip()]
    z1_row = next(r for r in lines if r["source"] == "z1")
    assert z1_row["state"] == "yes" and z1_row["manga_id"] == 51
    assert not any(c.arg.startswith("z1:") for c in fake.of("search"))

    # 2. Stale non-manual availability rows are excluded from alt_sources, while manual rows stay.
    with state.connect(settings) as con:
        con.execute(
            "INSERT OR REPLACE INTO availability VALUES (?, ?, 'yes', ?, ?, 1, ?, 'title')",
            (101, "z2", 62, "过期结果", "2020-01-01T00:00:00Z"),
        )
    assert client.get("/api/reader/manga/51?work=101").json()["alt_sources"] == []

    with state.connect(settings) as con:
        con.execute(
            "UPDATE availability SET via = 'manual' WHERE work_id = 101 AND source_id = 'z2'"
        )
    alts = client.get("/api/reader/manga/51?work=101").json()["alt_sources"]
    assert [a["manga_id"] for a in alts] == [62]

    # 3. Batch mark-read advances resume_chapter_id past multiple read chapters even when local
    #    history still has is_read=False on an earlier chapter.
    client.put(
        "/api/reader/chapter/1001/progress",
        json={"manga_id": 51, "page": 3, "page_count": 20, "is_read": False, "work_id": 101},
        headers=HEADERS,
    )
    assert (
        client.put(
            "/api/reader/chapters/batch",
            json={"chapter_ids": [1001, 1002], "is_read": True},
            headers=HEADERS,
        ).status_code
        == 200
    )
    assert client.get("/api/reader/manga/51?work=101").json()["resume_chapter_id"] == 1003

    # 4. In-app source search uses the per-source circuit breaker.
    fake.searches[("z2", "boom")] = SourceFailure("upstream down")
    for _ in range(settings.breaker_failures):
        resp = client.post(
            "/api/reader/search", json={"query": "boom", "source_id": "z2"}, headers=HEADERS
        )
        assert resp.status_code == 200 and resp.json()["errors"]
    calls_before = len(fake.of("search"))
    cooled = client.post(
        "/api/reader/search", json={"query": "boom", "source_id": "z2"}, headers=HEADERS
    ).json()
    assert len(fake.of("search")) == calls_before
    assert cooled["errors"] and "冷却中" in cooled["errors"][0]["error"]
