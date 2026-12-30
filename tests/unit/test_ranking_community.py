from __future__ import annotations

from dataclasses import replace
from datetime import date

import httpx
import pytest
from tests.atlas_support import Atlas

from manga_atlas import cli
from manga_atlas.config import Settings
from manga_atlas.query.db import open_catalog
from manga_atlas.query.ranking_community import _parse_ranking_net
from manga_atlas.query.ranking_refresh import _Titles
from manga_atlas.query.rankings import current_boards


def _page(
    *rows: tuple[str, int, str, str, str],
    updated: str = "2030/05/01",
    voters: str = "500",
    votes: str = "1,234",
) -> str:
    cards = "".join(
        f'<div class="box p-0" data-item="{item_id}" data-rank="{rank}" id="{item_id}">'
        f'<h3><a href="/items/{item_id}">{title}</a></h3>'
        f"<span>{score} 点</span><span>({evals}人が評価)</span></div>"
        for item_id, rank, title, score, evals in rows
    )
    return (
        f"<div>投票参加者数<span>{voters}</span></div>"
        f"<div>投票数<span>{votes}</span></div>"
        f"<p>最終更新日: {updated}</p>"
        f'<div id="js-ranks">{cards}</div><div class="ranking-ribbon">end</div>'
    )


@pytest.fixture
def catalogue(settings: Settings) -> _Titles:
    atlas = Atlas(settings.data_dir)
    for wid, name in enumerate(["怪奇物語", "食糧人類-Starving-", "深淵の扉"], 1):
        atlas.work(wid, name=name)
    atlas.con.execute("UPDATE work SET region='日本'")
    atlas.save()
    return _Titles(open_catalog(settings).con)


def test_parse_ranking_net_normalizes_titles_preserves_gaps_and_rejects_broken(
    settings: Settings, catalogue: _Titles
) -> None:
    cfg = replace(settings, ranking_community_min=3, ranking_community_limit=3)
    old = current_boards(cfg)["rn-grotesque"]
    url = cfg.ranking_community_url.format(slug="best-grotesque-manga")
    html = _page(
        ("aaa111", 1, "怪奇物語（漫画）", "82.5", "120"),
        ("bbb222", 2, "食糧人類−Starving−", "78.0", "90"),
        ("ccc333", 4, "未収録読切", "70.1", "45"),
        ("ddd444", 5, "深淵の扉", "65.0", "30"),
    )
    board = _parse_ranking_net(html, url, cfg, catalogue, old)
    assert board.updated == date(2030, 5, 1)
    assert "1,234 票（500 人参与）" in board.description
    assert [(e.id, e.title, e.position, e.note, e.source_url) for e in board.entries] == [
        (1, "怪奇物語", 1, "82.5 点 · 120 人评分", "https://ranking.net/items/aaa111"),
        (2, "食糧人類-Starving-", 2, "78.0 点 · 90 人评分", "https://ranking.net/items/bbb222"),
        (None, "未収録読切", 4, "70.1 点 · 45 人评分", "https://ranking.net/items/ccc333"),
    ]
    for bad in (
        html.replace("最終更新日: 2030/05/01", ""),
        _page(("aaa111", 1, "怪奇物語", "80.0", "10")),
        _page(
            ("aaa111", 2, "怪奇物語", "80.0", "10"),
            ("bbb222", 1, "深淵の扉", "79.0", "10"),
            ("ccc333", 3, "未収録", "70.0", "10"),
        ),
        _page(
            ("aaa111", 1, "怪奇物語", "80.0", "10"),
            ("bbb222", 2, "怪奇物語（漫画）", "79.0", "10"),
            ("ccc333", 3, "深淵の扉", "70.0", "10"),
        ),
        _page(
            ("aaa111", 1, "未知1", "80.0", "10"),
            ("bbb222", 2, "未知2", "79.0", "10"),
            ("ccc333", 3, "未知3", "70.0", "10"),
        ),
    ):
        with pytest.raises(ValueError):
            _parse_ranking_net(bad, url, cfg, catalogue, old)


def test_refresh_community_isolates_boards_and_keeps_unchanged(
    settings: Settings, catalogue: _Titles, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = replace(
        settings,
        source_interval_s=0,
        ranking_community_min=3,
        ranking_community_limit=3,
        ranking_community_boards=(
            "rn-grotesque:best-grotesque-manga",
            "rn-horror:best-horror-comics",
        ),
    )
    good = _page(
        ("aaa111", 1, "怪奇物語（漫画）", "82.5", "120"),
        ("bbb222", 2, "深淵の扉", "78.0", "90"),
        ("ccc333", 3, "未収録", "70.0", "40"),
    )

    def fetch(client: httpx.Client, url: str, **_: object) -> httpx.Response:
        if "best-grotesque-manga" in url:
            return httpx.Response(200, text=good, request=httpx.Request("GET", url))
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(cli, "load", lambda: cfg)
    monkeypatch.setattr(httpx.Client, "get", fetch)
    assert cli.main(["refresh-rankings", "--only", "community"]) == 1
    path = cfg.data_dir / "rankings" / "rankings-community-rn-grotesque.json"
    first = path.read_bytes()
    assert current_boards(cfg)["rn-grotesque"].updated == date(2030, 5, 1)
    assert not (cfg.data_dir / "rankings" / "rankings-community-rn-horror.json").exists()
    # Unchanged or older update keeps the saved snapshot verbatim.
    good = good.replace("2030/05/01", "2029/01/01")
    assert cli.main(["refresh-rankings", "--only", "community"]) == 1
    assert path.read_bytes() == first
