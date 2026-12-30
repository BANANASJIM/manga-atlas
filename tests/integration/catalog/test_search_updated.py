"""Recent chapter ordering uses cached uploads across all hits, ahead of pagination."""

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.suwayomi_support import FakeSuwayomi

from manga_atlas.availability import state
from manga_atlas.config import Settings
from manga_atlas.suwayomi import MangaUpload
from manga_atlas.web.app import create_app


class Uploads(FakeSuwayomi):
    async def latest_uploads(self, manga_ids: Iterable[int]) -> list[MangaUpload]:
        ids = list(manga_ids)
        await self._enter("uploads", str(ids))
        return [
            u
            for u in [
                MangaUpload(1, "zh-a", 1_500_000_000_000, "older"),
                MangaUpload(2, "zh-b", 1_700_000_000_001, "latest"),
                MangaUpload(3, "zh-a", 1_700_000_000_000, "same second"),
                MangaUpload(4, "zh-a", 1_600_000_000, "library"),
                MangaUpload(5, "zh-a", 1_550_000_000, "history"),
                MangaUpload(6, "zh-b", 1_800_000_000, "source mismatch"),
                MangaUpload(7, "zh-a", 0, "no date"),
            ]
            if u.manga_id in ids
        ]


@pytest.fixture
def backend(settings: Settings) -> Uploads:
    with state.connect(settings) as con:
        con.executemany(
            "INSERT INTO availability (work_id, source_id, state, manga_id) VALUES (?,?,?,?)",
            [
                (102, "zh-a", "yes", 1),
                (102, "zh-b", "maybe", 2),
                (104, "zh-a", "yes", 3),
                (101, "zh-a", "yes", 6),
                (103, "zh-a", "yes", 7),
                (105, "zh-a", "yes", 8),  # excluded from catalogue
                (101, "zh-off", "yes", 9),
                (103, "zh-b", "no", 10),
                (108, "zh-c", "yes", 11),
                (110, "zh-c", "maybe", 11),  # ambiguous
            ],
        )
        con.execute("INSERT INTO library(manga_id, source_id, work_id) VALUES (4, 'zh-a', 108)")
        con.execute(
            "INSERT INTO history(manga_id, source_id, work_id, chapter_id, page, read_at)"
            " VALUES (5, 'zh-a', 110, 1, 1, '2027-12-01T00:00:00Z')"
        )
    return Uploads()


def make_client(settings: Settings, backend: Uploads) -> TestClient:
    app = create_app(settings)
    app.state.suwayomi_client_factory = lambda _: backend
    return TestClient(app, base_url=f"http://{settings.host}:{settings.port}")


def ids(body: dict[str, Any]) -> list[int]:
    return [item["id"] for item in body["items"]]


def test_all_hits_before_paging_and_filters(settings: Settings, backend: Uploads) -> None:
    with make_client(settings, backend) as client:
        normal = client.get("/api/search?sort=heat").json()
        assert backend.calls == [] and "updated_at" not in normal["items"][0]
        url = "/api/search?sort=updated"
        first = client.get(url + "&limit=2").json()
        rest = client.get(url + "&offset=2").json()
        assert "updates_version" not in normal
        assert first["updates_version"] == rest["updates_version"]
        assert first["updates_available"] is True
        assert first["total"] == rest["total"] == normal["total"] == 9
        assert first["facets"] == normal["facets"]
        assert ids(first) == [102, 104]
        assert first["items"][0]["updated_at"] == "2023-11-14T22:13:20.001Z"
        assert first["items"][0]["chapter_name"] == "latest"
        assert ids(rest)[:2] == [108, 110]
        assert ids(rest)[2:] == [i for i in ids(normal) if i not in {102, 104, 108, 110}]
        assert all(i["updated_at"] is None and not i["chapter_name"] for i in rest["items"][2:])
        assert ids(client.get(url + "&t=校园").json()) == [102, 104, 101]
        assert ids(client.get(url + "&x=恐怖&limit=2").json()) == [102, 108]
        assert [call.arg for call in backend.calls] == ["[1, 2, 3, 4, 5, 6, 7]"]


def test_unavailable_preserves_results_and_unknowns(settings: Settings, backend: Uploads) -> None:
    backend.down = True
    with make_client(settings, backend) as client:
        normal = client.get("/api/search?sort=heat").json()
        body = client.get("/api/search?sort=updated").json()
        assert body["updates_available"] is False
        assert ids(body) == ids(normal)
        assert all(i["updated_at"] is None for i in body["items"])
        assert len(backend.calls) == 1


def test_batching_and_disabled_cache(settings: Settings, backend: Uploads) -> None:
    settings = replace(settings, search_uploads_batch=4, search_uploads_ttl_s=0)
    with make_client(settings, backend) as client:
        for _ in range(2):
            assert client.get("/api/search?sort=updated").json()["updates_available"]
        assert [c.arg for c in backend.calls] == ["[1, 2, 3, 4]", "[5, 6, 7]"] * 2


def test_upload_version_changes_with_mapping_or_outage(
    settings: Settings, backend: Uploads
) -> None:
    with make_client(replace(settings, search_uploads_ttl_s=0), backend) as client:
        url = "/api/search?sort=updated"
        first = client.get(url).json()["updates_version"]
        with state.connect(settings) as con:
            con.execute("DELETE FROM availability WHERE work_id = 104")
        later = client.get(url + "&offset=2").json()["updates_version"]
        backend.down = True
        offline = client.get(url).json()["updates_version"]
        assert len({first, later, offline}) == 3
        assert client.get(url).json()["updates_version"] == offline


def test_no_mapped_entries_no_requests(settings: Settings) -> None:
    backend = Uploads()
    with make_client(settings, backend) as client:
        body = client.get("/api/search?sort=updated").json()
        assert body["total"] == 9
        assert backend.calls == [] and not settings.state_db.exists()
        assert all(row["updated_at"] is None for row in body["items"])


def test_fetch_time_fallback_is_not_an_upload(settings: Settings, backend: Uploads) -> None:
    class WithFetchTimes(Uploads):
        async def latest_uploads(self, manga_ids: Iterable[int]) -> list[MangaUpload]:
            return [
                MangaUpload(1, "zh-a", 1_500_000_000_000, "older real upload"),
                MangaUpload(2, "zh-b", 1_798_542_197_752, "fallback", 1_798_542_197),
                MangaUpload(3, "zh-a", 1_600_000_000, "fallback", 1_600_000_000_900),
                MangaUpload(4, "zh-a", 1_704_067_200_000, "midnight", 1_704_067_201),
            ]

    with make_client(settings, WithFetchTimes()) as client:
        items = client.get("/api/search?sort=updated").json()["items"]
        assert [(i["id"], i["chapter_name"]) for i in items if i["updated_at"]] == [
            (108, "midnight"),
            (102, "older real upload"),
        ]
