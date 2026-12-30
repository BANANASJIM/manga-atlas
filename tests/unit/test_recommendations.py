"""Derived charts use current, distinct sources and only verified catalogue works."""

import json
from dataclasses import replace
from typing import Any

import pytest
from tests.atlas_support import Atlas

from manga_atlas.config import Settings
from manga_atlas.query import rankings
from manga_atlas.query.db import open_catalog


@pytest.fixture
def catalog(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setattr(rankings, "_DATA", settings.data_dir)
    atlas = Atlas(settings.data_dir)
    atlas.con.execute("INSERT INTO meta VALUES ('dump_id','dump-2026-12-12.000000Z')")
    atlas.tag(1, "校园")
    for wid, year, collects in [
        (1, 2026, 100),
        (2, 2025, 50),
        (3, 2022, 300),
        (4, 2021, 10),
        (5, 2023, 50),
    ]:
        atlas.work(wid, collects=collects)
        atlas.con.execute("UPDATE work SET year=?,score=? WHERE id=?", (year, wid + 4, wid))
    atlas.title_alias(1, "别名")
    atlas.tagged(1, 1, 0, official=True)
    atlas.tagged(2, 1, 1)
    atlas.save()
    return settings


def _board(name: str, group: str, ranks: dict[int, int], host: str = "") -> dict[str, Any]:
    return {
        "id": name,
        "group": group,
        "source": name,
        "title": name,
        "description": "月选",
        "source_url": f"https://{host or name + '.example'}/{name}",
        "updated": "2026-12-12",
        "entries": [
            dict(id=wid, title=f"作品{wid}", position=pos, note=name) for wid, pos in ranks.items()
        ],
    }


def test_distinct_sources_and_provenance(catalog: Settings) -> None:
    print_chart = _board("award-2026-print", "awards", {1: 1, 2: 2, 3: 3, 4: 4})
    print_chart["entries"][0].update(title="别名", source_url="https://publisher.example/one")
    independent = _board("blog", "indie", {1: 0, 2: 0, 3: 0, 5: 0}, "www.blog.example")
    independent["entries"].append(dict(id=4, title="不对应", position=0))
    boards = [
        print_chart,
        _board("award-2026-web", "awards", {1: 5, 4: 1}),
        independent,
        _board("repost", "indie", {2: 0, 5: 0}, "blog.example"),
        _board("weekly", "ranking", {3: 100}),
        _board("ours", "picks", {2: 1, 4: 2}),
    ]
    (catalog.data_dir / "rankings.json").write_text(json.dumps(boards))
    h = open_catalog(catalog)
    data = rankings.rankings(h, catalog, "", "")
    assert data["selected"] == "consensus"
    assert [b["id"] for b in data["boards"][:2]] == ["consensus", "discoveries"]
    # A third independent source wins. At equal support the higher relative rank wins.
    assert [(r["id"], r["source_count"]) for r in data["items"]] == [(3, 3), (1, 2), (2, 2)]
    assert all(r["position"] == 0 for r in data["items"])
    one = data["items"][1]
    assert one["note"] == "award-2026-print"
    assert one["evidence"][0] == dict(
        board="award-2026-print",
        title="award-2026-print",
        position=1,
        source_url="https://publisher.example/one",
    )
    assert one["evidence"][1]["position"] == 0
    filtered = rankings.rankings(h, catalog, "consensus", "校园")
    assert [r["id"] for r in filtered["items"]] == [1]
    strict = rankings.rankings(h, replace(catalog, ranking_min_sources=3), "consensus", "")
    assert [r["id"] for r in strict["items"]] == [3]
    assert [r["id"] for r in rankings.rankings(h, catalog, "discoveries", "")["items"]] == [5]


def test_discoveries_recent_then_distinct_sites_then_obscurity(catalog: Settings) -> None:
    boards = [
        _board("one", "indie", {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}),
        _board("two", "indie", {3: 0, 4: 0}),
    ]
    (catalog.data_dir / "rankings.json").write_text(json.dumps(boards))
    h = open_catalog(catalog)
    result = rankings.rankings(h, catalog, "discoveries", "")
    assert [row["id"] for row in result["items"]] == [3, 5, 2, 1, 4]
    assert all(row["position"] == 0 for row in result["items"])
    result = rankings.rankings(h, catalog, "discoveries", "校园")
    assert [row["id"] for row in result["items"]] == [1]


def test_new_annual_editions_preserve_old_urls(catalog: Settings) -> None:
    boards = [
        _board("award-2026-web", "awards", {1: 1}),
        _board("award-2026-print", "awards", {3: 1}),
        _board("blog", "indie", {1: 0, 2: 0, 3: 0}),
    ]
    (catalog.data_dir / "rankings.json").write_text(json.dumps(boards))
    folder = catalog.data_dir / "rankings"
    folder.mkdir()
    for board in [
        _board("award-2027-web", "awards", {2: 1}, "another.example"),
        _board("award-2027-other", "awards", {1: 1}),
        _board("award-2028-web", "social", {1: 1}),
        _board("new-2027-web", "awards", {1: 1}),
    ]:
        (folder / f"rankings-annual-{board['id']}.json").write_text(json.dumps([board]))
    (folder / "rankings-annual-award-2029-web.json").write_text("[]")
    (folder / "rankings-unexpected.json").write_text(
        json.dumps([_board("award-2030-web", "awards", {3: 1})])
    )
    h = open_catalog(catalog)
    assert list(rankings.current_boards(catalog)) == [
        "award-2027-web",
        "award-2026-web",
        "award-2026-print",
        "blog",
    ]
    assert [r["id"] for r in rankings.rankings(h, catalog, "consensus", "")["items"]] == [2]
    old = rankings.rankings(h, catalog, "award-2026-web", "")
    assert old["items"][0]["id"] == 1
