"""Published order, tied places, unknown titles and excluded IDs through the API."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from manga_atlas.config import Settings
from manga_atlas.query import rankings
from manga_atlas.web.app import create_app


def test_static_board(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rankings, "_DATA", settings.data_dir)
    board = {
        "id": "test",
        "title": "读者评选",
        "group": "social",
        "description": "社交平台投票",
        "source": "测试",
        "source_url": "https://example.org",
        "updated": "2025-02-01",
        "entries": [
            {"id": None, "title": "终将成为你", "position": 1},
            {"id": 105, "title": "未收录", "position": 2},  # excluded in the fixture build
            {
                "id": 101,
                "title": "終將成為你",
                "position": 2,
                "note": "并列",
                "source_url": "https://example.org/item",
            },
            {"id": 102, "title": "另一部作品", "position": 0},  # wrong ID
        ],
    }
    (settings.data_dir / "rankings.json").write_text(json.dumps([board]))
    data = client.get("/api/rankings").json()
    assert data["selected"] == "test"
    assert "entries" not in data["boards"][0]
    rows = data["items"]
    assert [(r["id"], r["position"]) for r in rows] == [(None, 1), (None, 2), (101, 2), (None, 0)]
    assert rows[1]["title"] == "未收录" and rows[3]["title"] == "另一部作品"
    assert all(r["cover"] is None and not r["authors"] for r in rows if r["id"] is None)
    assert rows[2]["note"] == "并列" and rows[2]["source_url"] == "https://example.org/item"
    assert rows[2]["authors"] and rows[2]["cover"] == "/cover/101"
    assert not settings.state_db.exists()
    assert client.get("/api/rankings?board=test&genre=校园").status_code == 422


def test_chart_and_bad_queries(client: TestClient) -> None:
    data = client.get("/api/rankings?board=popular&genre=校园").json()
    assert [r["id"] for r in data["items"]] == [101, 104]
    assert [r["position"] for r in data["items"]] == [1, 2]
    assert client.get("/api/rankings?board=../test").status_code == 422
    assert client.get("/api/rankings?board=recent&genre=unknown").status_code == 422
    assert client.get("/api/rankings", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_missing_catalogue(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    client = TestClient(create_app(settings), base_url=f"http://{settings.host}:{settings.port}")
    assert client.get("/api/rankings").status_code == 503


def test_reload_valid_local_snapshots_only(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rankings, "_DATA", settings.data_dir)
    base = dict(
        id="sales",
        title="销量",
        group="ranking",
        description="初版",
        source="测试",
        source_url="https://example.org",
        updated="2025-02-01",
        entries=[dict(id=101, title="终将成为你", position=1)],
    )
    other = dict(base, id="hot", title="话题", group="social")
    (settings.data_dir / "rankings.json").write_text(json.dumps([base, other]))
    folder = settings.data_dir / "rankings"
    assert client.get("/api/rankings").json()["selected"] == "sales"
    assert not folder.exists()
    folder.mkdir()
    path = folder / "rankings-sales.json"
    next_version = dict(
        base,
        description="新版",
        updated="2025-02-08",
        entries=[dict(id=103, title="尸鬼", position=1)],
    )
    path.write_text(
        json.dumps(
            [
                dict(base, id="unknown"),
                dict(other, source_url="javascript:alert(1)", updated="2025-02-02"),
                next_version,
            ]
        )
    )
    broken = folder / "rankings-broken.json"
    broken.write_text("[")
    page = client.get("/api/rankings").json()
    assert [b["id"] for b in page["boards"] if b["group"] != "dynamic"] == ["sales", "hot"]
    assert [b["updated"] for b in page["boards"][:2]] == ["2025-02-08", "2025-02-01"]
    assert page["boards"][0]["description"] == "新版"
    assert page["items"][0]["id"] == 103
    temporary = folder / "swap.tmp"
    temporary.write_text(json.dumps([dict(next_version, updated="2025-02-01")]))
    temporary.replace(path)
    assert client.get("/api/rankings").json()["boards"][0]["description"] == "新版"
    for data in (
        b"not json",
        b"{}",
        b"\x80",
        json.dumps([dict(next_version, updated="2025-01-01")]).encode(),
        json.dumps([dict(next_version, entries=[])]).encode(),
    ):
        path.write_bytes(data)
        page = client.get("/api/rankings").json()
        assert page["boards"][0]["description"] == "初版"
        assert page["items"][0]["id"] == 101
    path.unlink()
    assert client.get("/api/rankings").json()["boards"][0]["updated"] == "2025-02-01"
