"""Curated snapshots in publication order and local charts over the current catalogue."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from functools import cache
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, TypeAdapter, field_validator

from manga_atlas.build.schema import Status, counted
from manga_atlas.config import Settings
from manga_atlas.query.db import Handle
from manga_atlas.query.recommendations import (
    COMBINED,
    catalogue_names,
    combined_charts,
    latest_boards,
    recommend,
    series,
)
from manga_atlas.query.search import ITEM_FIELDS, items
from manga_atlas.text import key

_DATA = Path(__file__).with_name("data")
_Link = Annotated[str, Field(pattern=r"^(https://[^\s/?#\\]+([/?#][^\s]*)?)?$")]
_DYNAMIC = ("recent", "acclaimed", "completed", "popular")


class RankingQueryError(ValueError):
    """The requested board or genre is not offered."""


class Entry(BaseModel):
    id: int | None = Field(gt=0)
    title: str = Field(min_length=1)
    position: int = Field(ge=0)
    note: str = ""
    source_url: _Link = ""


class Board(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    title: str = Field(min_length=1)
    group: Literal["awards", "ranking", "social", "picks", "indie"]
    source: str = Field(min_length=1)
    source_url: _Link
    updated: date
    description: str = Field(min_length=1)
    entries: list[Entry] = Field(min_length=1)

    @field_validator("source_url")
    @classmethod
    def valid_host(cls, url: str) -> str:
        if url and not urlsplit(url).hostname:
            raise ValueError("source URL requires a hostname")
        return url


@cache
def load_boards(folder: Path) -> dict[str, Board]:
    """Packaged data only. No user input determines the file or the source link."""
    boards = {}
    adapter = TypeAdapter(list[Board])
    paths = folder.glob("rankings*.json")
    for path in sorted(paths, key=lambda p: (p.name != "rankings.json", p.name)):
        for board in adapter.validate_json(path.read_bytes(), strict=True):
            if board.id in boards or board.id in _DYNAMIC or board.id in COMBINED:
                raise ValueError(f"duplicate board id: {board.id}")
            boards[board.id] = board
    return boards


def current_boards(settings: Settings) -> dict[str, Board]:
    """Read atomically replaced snapshots on every request, leaving the package cache intact."""
    boards = load_boards(_DATA).copy()
    # A new annual ID must occupy a known series and division. Releases can change hosts.
    annual = {
        series(b): b.group
        for b in boards.values()
        if series(b) != b.id and b.group in {"awards", "ranking", "social"}
    }
    order: dict[str, int] = {}
    for i, b in enumerate(boards.values()):
        order.setdefault(series(b), i)
    for path in sorted((settings.data_dir / "rankings").glob("rankings*.json")):
        try:
            rows = json.loads(path.read_bytes())
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(rows, list):
            continue
        for row in rows:
            try:
                board = Board.model_validate_json(json.dumps(row), strict=True)
            except (ValueError, RecursionError):
                continue
            original = boards.get(board.id)
            replacement = (
                original and original.group == board.group and board.updated >= original.updated
            )
            new_edition = (
                not original
                and annual.get(series(board)) == board.group
                and path.name == f"rankings-annual-{board.id}.json"
                and board.source_url
            )
            if replacement or new_edition:
                boards[board.id] = board
    # Keep the packaged series order, with latest edition first and all older URLs valid.
    editions = sorted(boards.values(), key=lambda b: b.id, reverse=True)
    return {b.id: b for b in sorted(editions, key=lambda b: order[series(b)])}


def _unlinked(title: str) -> dict[str, Any]:
    return {
        **dict.fromkeys(ITEM_FIELDS),
        "title": title,
        "name": "",
        "name_cn": "",
        "region_inferred": False,
        "cover": None,
        "favorite": False,
        "readable": "unknown",
        "authors": [],
        "tags": [],
        "summary": "",
    }


def _curated(h: Handle, settings: Settings, board: Board) -> list[dict[str, Any]]:
    names = catalogue_names(h, settings, [board])
    cards = {item["id"]: item for item in items(h, settings, list(names))}
    result = []
    for entry in board.entries:
        if entry.id in names and key(entry.title) in names[entry.id]:
            card = cards[entry.id]
        else:
            card = _unlinked(entry.title)
        result.append(
            dict(card, position=entry.position, note=entry.note, source_url=entry.source_url)
        )
    return result


def _snapshot(h: Handle) -> date:
    meta = dict(h.con.execute("SELECT key, value FROM meta"))
    try:
        return date.fromisoformat(meta.get("dump_id", "").removeprefix("dump-").split(".")[0])
    except ValueError:  # Custom zip names carry no date.
        if "built_at" in meta:
            return datetime.fromisoformat(meta["built_at"]).date()
        return datetime.fromtimestamp(h.ident[1] / 1e9, UTC).date()


def _charts(settings: Settings, snapshot: date) -> list[dict[str, str]]:
    first = snapshot.year - settings.ranking_recent_years + 1
    score = f"至少 {settings.ranking_min_votes} 人评分，按评分、评分人数降序"
    rules = [
        ("近年佳作", f"{first}–{snapshot.year} 年出版，{score}"),
        ("综合口碑", score),
        ("已完结", f"已完结，{score}"),
        ("人气榜", "按 Bangumi 累计收藏人数降序"),
    ]
    return [
        {
            "id": board,
            "title": title,
            "group": "dynamic",
            "source": "Bangumi Archive",
            "source_url": "",
            "updated": snapshot.isoformat(),
            "description": f"日漫（含推断）· {rule}，取前 {settings.ranking_limit} 部",
        }
        for board, (title, rule) in zip(_DYNAMIC, rules, strict=True)
    ]


def _ranked(
    h: Handle, settings: Settings, board: str, tag: int | None, year: int
) -> list[dict[str, Any]]:
    conditions = ["region = '日本'"]
    args = {"limit": settings.ranking_limit}
    if board == "popular":
        order = "collects DESC, id"
    else:
        conditions.append("score IS NOT NULL AND votes >= :votes")
        args["votes"] = settings.ranking_min_votes
        order = "score DESC, votes DESC, id"
    if board == "recent":
        conditions.append("year BETWEEN :first AND :last")
        args.update(first=year - settings.ranking_recent_years + 1, last=year)
    if board == "completed":
        conditions.append("status = :completed")
        args["completed"] = Status.COMPLETED
    if tag is not None:
        conditions.append(
            f"id IN (SELECT work_id FROM work_tag WHERE tag_id = :tag AND {counted(':minimum')})"
        )
        args.update(tag=tag, minimum=settings.tag_min_votes)
    rows = h.con.execute(
        f"SELECT id FROM work WHERE {' AND '.join(conditions)} ORDER BY {order} LIMIT :limit", args
    )
    cards = items(h, settings, [wid for (wid,) in rows])
    return [dict(card, position=i, note="", source_url="") for i, card in enumerate(cards, 1)]


def rankings(h: Handle, settings: Settings, board: str, genre: str) -> dict[str, Any]:
    curated = current_boards(settings)
    latest = latest_boards(curated.values())
    combined = combined_charts(latest, settings)
    fallback = next(iter(curated), "recent")
    selected = board or (combined[0]["id"] if combined else fallback)
    genres = {
        name: h.catalog.aliases[key(name)]
        for name in settings.ranking_genres
        if key(name) in h.catalog.aliases
    }
    if genre and (selected not in _DYNAMIC + COMBINED or genre not in genres):
        raise RankingQueryError("genre: select a listed genre on a combined or dynamic board")
    snapshot = _snapshot(h)
    if any(b["id"] == selected for b in combined):
        cards = recommend(h, settings, latest, selected, genres.get(genre), snapshot.year)
        if not board and not genre and not cards:
            selected = fallback
            cards = _curated(h, settings, curated[selected])
    elif selected in curated:
        cards = _curated(h, settings, curated[selected])
    elif selected in _DYNAMIC:
        cards = _ranked(h, settings, selected, genres.get(genre), snapshot.year)
    else:
        raise RankingQueryError("board: unknown ranking")
    boards = [b.model_dump(mode="json", exclude={"entries"}) for b in curated.values()]
    return {
        "boards": combined + boards + _charts(settings, snapshot),
        "selected": selected,
        "genres": list(genres),
        "items": cards,
    }
