"""Ranking snapshots, vote cutoffs and tag policy."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from tests.atlas_support import Atlas

from manga_atlas.build.schema import Status
from manga_atlas.config import Settings
from manga_atlas.query import rankings
from manga_atlas.query.db import open_catalog


def test_packaged_snapshots() -> None:
    boards = rankings.load_boards(rankings._DATA)
    assert boards
    for board in boards.values():
        assert all(e.title.strip() for e in board.entries)


def test_current_boards_preserves_first_seen_series_order(settings: Settings) -> None:
    # Trailing archived editions (e.g. konomanga-2026-men) must not demote flagship series.
    boards = rankings.current_boards(settings)
    ranking_ids = [b.id for b in boards.values() if b.group == "ranking"]
    assert ranking_ids[0] == "konomanga-2027-men"
    assert ranking_ids[1] == "konomanga-2026-men"
    assert ranking_ids[2] == "konomanga-2027-women"
    awards_ids = [b.id for b in boards.values() if b.group == "awards"]
    assert awards_ids.index("tezuka-2026") < awards_ids.index("anan-2026")


@pytest.mark.parametrize("url", ["http://example.org", "javascript:alert(1)", "//example.org"])
def test_snapshot_links_must_be_https(url: str) -> None:
    with pytest.raises(ValueError, match="source_url"):
        rankings.Entry(id=None, title="未收录", position=1, source_url=url)


def test_board_order_and_unique_ids(tmp_path: Path) -> None:
    def write(suffix: str, board_id: str) -> None:
        board = dict(
            id=board_id,
            title="漫画奖",
            group="awards",
            description="入选",
            source="测试",
            source_url="",
            updated="2024-02-29",
            entries=[dict(title="甲", id=None, position=0)],
        )
        (tmp_path / f"rankings{suffix}.json").write_text(json.dumps([board]))

    write("-b", "last")
    write("", "main")
    write("-a", "other")
    assert list(rankings.load_boards(tmp_path)) == ["main", "other", "last"]
    write("-c", "main")
    rankings.load_boards.cache_clear()
    with pytest.raises(ValueError, match="duplicate"):
        rankings.load_boards(tmp_path)


def test_local_charts(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rankings, "_DATA", settings.data_dir)
    atlas = Atlas(settings.data_dir)
    atlas.con.execute("INSERT INTO meta VALUES ('dump_id','dump-2025-01-25.210341Z')")
    atlas.con.execute("INSERT INTO meta VALUES ('built_at','2026-12-25T15:08:09Z')")
    atlas.tag(1, "推理")
    atlas.tag(2, "自选")
    for wid, year, score, votes, region, status in [
        (1, 2023, 8, 20, "日本", Status.ONGOING),
        (2, 2024, 8, 25, "日本", Status.COMPLETED),
        (3, 2025, 9, 19, "日本", Status.COMPLETED),
        (4, 2022, 9, 35, "日本", Status.COMPLETED),
        (5, 2025, 10, 30, "韩国", Status.ONGOING),
    ]:
        atlas.work(wid, collects=wid)
        atlas.con.execute(
            "UPDATE work SET year=?,score=?,votes=?,region=?,status=? WHERE id=?",
            (year, score, votes, region, status, wid),
        )
    atlas.tagged(1, 1, 2)
    atlas.tagged(2, 1, 1)
    atlas.tagged(4, 1, 0, official=True)
    atlas.save()
    h = open_catalog(settings)
    settings = replace(settings, ranking_recent_years=3, ranking_genres=("自选", "推理", "无"))
    default = rankings.rankings(h, settings, "", "")
    assert default["selected"] == "recent"
    assert default["genres"] == ["自选", "推理"]
    assert [r["id"] for r in default["items"]] == [2, 1]
    assert all(b["updated"] == "2025-01-25" for b in default["boards"])

    def ids(board: str, genre: str = "") -> list[int]:
        return [r["id"] for r in rankings.rankings(h, settings, board, genre)["items"]]

    assert ids("acclaimed") == [4, 2, 1]
    assert ids("completed") == [4, 2]
    assert ids("popular") == [4, 3, 2, 1]
    assert ids("acclaimed", "推理") == [4, 1]
    assert ids("recent", "自选") == []
    settings = replace(settings, ranking_min_votes=19, ranking_limit=1)
    assert ids("recent") == [3]
    assert ids("recent", "推理") == [1]
