"""Work page similar-works recommendations: IDF weighting, exclusions, dedup, shared_tags."""

from __future__ import annotations

from pathlib import Path

from tests.atlas_support import Atlas

from manga_atlas.build.schema import Role, TagSource
from manga_atlas.config import Settings
from manga_atlas.query.db import open_catalog
from manga_atlas.query.work import work

REL_PREQUEL = 1005
REL_SEQUEL = 1006


def _relate(atlas: Atlas, src: int, dst: int, rel: int = REL_SEQUEL) -> None:
    atlas.con.execute("INSERT INTO relation VALUES (?, ?, ?)", (src, rel, dst))


def test_similar_ranks_informative_tags_above_broad_tags(tmp_path: Path) -> None:
    atlas = Atlas(tmp_path)
    atlas.tag(1, "轮回", "tag")
    atlas.tag(2, "校园", "genre")
    for wid in range(1, 8):
        atlas.work(wid)
    # Work 1 has rare "轮回" (df=2) and broad "校园" (df=6)
    atlas.tagged(1, 1, 20)
    atlas.tagged(1, 2, 20)
    atlas.tagged(2, 1, 20)  # shares rare tag
    for wid in range(3, 8):
        atlas.tagged(wid, 2, 20)  # only shares broad tag
    atlas.save()

    settings = Settings(data_dir=tmp_path)
    detail = work(open_catalog(settings), settings, 1)

    assert detail is not None
    sim = detail["similar"]
    assert sim[0]["id"] == 2
    assert sim[0]["shared_tags"] == ["轮回"]
    assert all(item["id"] != 1 for item in sim)


def test_similar_excludes_self_and_bidirectional_relations(tmp_path: Path) -> None:
    atlas = Atlas(tmp_path)
    atlas.tag(1, "悬疑", "genre")
    atlas.tag(2, "推理", "genre")
    for wid in (1, 2, 3, 4):
        atlas.work(wid)
        atlas.tagged(wid, 1, 15)
        atlas.tagged(wid, 2, 15)
    atlas.work(99)  # background work so doc_freq < total_works
    _relate(atlas, 1, 2, REL_SEQUEL)  # outgoing relation
    _relate(atlas, 3, 1, REL_PREQUEL)  # incoming relation
    atlas.save()

    settings = Settings(data_dir=tmp_path)
    detail = work(open_catalog(settings), settings, 1)

    assert detail is not None
    assert [item["id"] for item in detail["similar"]] == [4]


def test_similar_dedups_related_sequels_and_caps_creator(tmp_path: Path) -> None:
    atlas = Atlas(tmp_path)
    atlas.tag(1, "智斗", "tag")
    atlas.tag(2, "赌博", "tag")
    atlas.person(10, "同一作者")
    for wid in range(1, 7):
        atlas.work(wid)
        atlas.tagged(wid, 1, 30 if wid in (1, 2) else 15)
        atlas.tagged(wid, 2, 30 if wid in (1, 2) else 15)
    atlas.work(99)  # background work so doc_freq < total_works
    # Candidates 2 and 3 are sequels of each other -> only the stronger one (2) survives.
    _relate(atlas, 2, 3, REL_SEQUEL)
    # Candidates 4, 5, 6 share creator 10 -> at most 2 survive.
    for wid in (4, 5, 6):
        atlas.credit(wid, 10, Role.AUTHOR)
    atlas.save()

    settings = Settings(data_dir=tmp_path)
    detail = work(open_catalog(settings), settings, 1)

    assert detail is not None
    ids = [item["id"] for item in detail["similar"]]
    assert 2 in ids
    assert 3 not in ids
    assert sum(1 for wid in (4, 5, 6) if wid in ids) == 2


def test_similar_prefers_chinese_tags_over_jawiki_in_shared_tags(tmp_path: Path) -> None:
    atlas = Atlas(tmp_path)
    atlas.tag(1, "ループもの", "jawiki")
    atlas.tag(2, "悬疑", "genre")
    atlas.tag(3, "轮回", "tag")
    atlas.tag(4, "智斗", "tag")
    for wid in (1, 2, 3, 4):
        atlas.work(wid)
    atlas.work(99)  # background work so doc_freq < total_works
    # Work 1 & 2 share all four; jawiki tag has lowest df (2) while Chinese tags have df 2..4.
    atlas.tagged(1, 1, 0, src=TagSource.JAWIKI)
    atlas.tagged(2, 1, 0, src=TagSource.JAWIKI)
    for tid in (2, 3, 4):
        atlas.tagged(1, tid, 10)
        atlas.tagged(2, tid, 10)
    atlas.tagged(3, 2, 10)
    atlas.tagged(4, 2, 10)
    atlas.tagged(3, 3, 10)
    atlas.save()

    settings = Settings(data_dir=tmp_path)
    detail = work(open_catalog(settings), settings, 1)

    assert detail is not None
    top = next(item for item in detail["similar"] if item["id"] == 2)
    assert top["shared_tags"] == ["智斗", "轮回", "悬疑"]
    assert "ループもの" not in top["shared_tags"]


def test_similar_respects_limit_zero_and_handles_no_tags(tmp_path: Path) -> None:
    atlas = Atlas(tmp_path)
    atlas.tag(1, "日本", "region")
    atlas.tag(2, "悬疑", "genre")
    for wid in (1, 2, 3):
        atlas.work(wid)
    atlas.tagged(1, 1, 10, official=True)
    atlas.tagged(2, 1, 10, official=True)
    atlas.tagged(2, 2, 10)
    atlas.tagged(3, 2, 10)
    atlas.save()

    # Work 1 only has skipped group 'region' -> empty similar list.
    settings = Settings(data_dir=tmp_path)
    h = open_catalog(settings)
    d1 = work(h, settings, 1)
    assert d1 is not None and d1["similar"] == []

    # Work 2 normally matches 3, but similar_limit=0 disables recommendations.
    d2_off = work(h, Settings(data_dir=tmp_path, similar_limit=0), 2)
    assert d2_off is not None and d2_off["similar"] == []
    d2_on = work(h, settings, 2)
    assert d2_on is not None and [item["id"] for item in d2_on["similar"]] == [3]


def test_similar_ignores_universal_tags_on_small_catalogue(tmp_path: Path) -> None:
    atlas = Atlas(tmp_path)
    atlas.tag(1, "漫画", "tag")
    for wid in (1, 2, 3):
        atlas.work(wid)
        atlas.tagged(wid, 1, 10)
    atlas.save()

    settings = Settings(data_dir=tmp_path)
    detail = work(open_catalog(settings), settings, 1)
    assert detail is not None and detail["similar"] == []
