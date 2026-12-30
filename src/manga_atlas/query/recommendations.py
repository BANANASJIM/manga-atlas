"""Cross-reference current published charts without combining unrelated vote scales."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from manga_atlas.build.schema import counted
from manga_atlas.config import Settings
from manga_atlas.query.db import Handle
from manga_atlas.query.search import items
from manga_atlas.text import key

if TYPE_CHECKING:
    from manga_atlas.query.rankings import Board, Entry

COMBINED = ("consensus", "discoveries")
_YEAR = re.compile(r"(?<=-)\d{4}(?=-|$)")


def series(board: Board) -> str:
    """Year-independent slot, retaining divisions such as Web vs print."""
    return _YEAR.sub("YEAR", board.id, count=1)


def _edition(board: Board) -> tuple[str, int]:
    match = _YEAR.search(board.id)
    if match and board.group != "indie":
        return board.id[: match.start() - 1], int(match[0])
    return board.id, 0


def latest_boards(boards: Iterable[Board]) -> list[Board]:
    """A new award year supersedes all divisions of the preceding edition."""
    latest: dict[str, int] = {}
    charts = [b for b in boards if b.group in {"awards", "ranking", "social", "indie"}]
    for board in charts:
        family, year = _edition(board)
        latest[family] = max(latest.get(family, 0), year)
    return [b for b in charts if _edition(b) in latest.items()]


def _publisher(board: Board) -> str:
    # Annual awards are identified by their original series, even if two different
    # awards release results through the same press portal or change media partners.
    family, year = _edition(board)
    if year:
        return family
    host = urlsplit(board.source_url).hostname
    return host.removeprefix("www.").rstrip(".") if host else key(board.source)


def combined_charts(boards: list[Board], settings: Settings) -> list[dict[str, str]]:
    if not boards:
        return []
    rules = []
    minimum = settings.ranking_min_sources
    if len({_publisher(b) for b in boards}) >= minimum:
        rules.append(
            (
                "consensus",
                "多榜入选",
                f"至少 {minimum} 个来源收录，同榜各部门只计一次。按来源数、相对名次、口碑排序。",
            )
        )
    if any(b.group == "indie" for b in boards):
        rules.append(
            (
                "discoveries",
                "独立站挖宝",
                f"独立站推荐、未登上当前主流榜单。近 {settings.ranking_recent_years} 年出版优先，"
                "同组先看来源多、Bangumi 收藏人数少的作品。",
            )
        )
    return [
        {
            "id": board_id,
            "title": title,
            "group": "combined",
            "source": "MangaAtlas",
            "source_url": "",
            "updated": max(b.updated for b in boards).isoformat(),
            "description": f"{rule}仅统计各榜最新一期已收录作品。",
        }
        for board_id, title, rule in rules
    ]


def catalogue_names(
    h: Handle, settings: Settings, boards: Iterable[Board], tag: int | None = None
) -> dict[int, set[str]]:
    """Require an included catalogue ID and an exact title or alias, also on the original chart."""
    ids = {entry.id for board in boards for entry in board.entries if entry.id}
    args = {"ids": json.dumps(list(ids)), "minimum": settings.tag_min_votes, "tag": tag}
    condition = ""
    if tag is not None:
        condition = (
            " AND w.id IN (SELECT work_id FROM work_tag WHERE tag_id = :tag"
            f" AND {counted(':minimum')})"
        )
    names: dict[int, set[str]] = defaultdict(set)
    for wid, title, original, chinese, alias in h.con.execute(
        "SELECT w.id, w.title, w.name, w.name_cn, a.alias FROM work w"
        " LEFT JOIN work_alias a ON a.work_id = w.id"
        " WHERE w.id IN (SELECT value FROM json_each(:ids))" + condition,
        args,
    ):
        names[wid].update(key(t) for t in (title, original, chinese, alias) if t)
    return names


@dataclass(frozen=True)
class _Vote:
    board: Board
    entry: Entry
    weight: Fraction

    def evidence(self) -> dict[str, Any]:
        return {
            "board": self.board.id,
            "title": self.board.title,
            "position": self.entry.position,
            "source_url": self.entry.source_url or self.board.source_url,
        }


def recommend(
    h: Handle,
    settings: Settings,
    boards: list[Board],
    board_id: str,
    tag: int | None,
    year: int,
) -> list[dict[str, Any]]:
    names = catalogue_names(h, settings, boards, tag)
    votes: dict[int, dict[str, _Vote]] = defaultdict(dict)
    mainstream = set()
    for board in boards:
        publisher = _publisher(board)
        last = max(e.position for e in board.entries)
        for entry in board.entries:
            wid = entry.id
            if wid is None or wid not in names or key(entry.title) not in names[wid]:
                continue
            if board.group != "indie":
                mainstream.add(wid)
            # No bonus for unranked selections. Count a split chart or repeated work once.
            rank = entry.position
            weight = Fraction(last + 1 - rank, last) if rank else Fraction(0)
            old = votes[wid].get(publisher)
            if old is None or weight > old.weight:
                votes[wid][publisher] = _Vote(board, entry, weight)

    if board_id == "discoveries":
        ids = [wid for wid in votes if wid not in mainstream]
    else:
        ids = [
            wid
            for wid, by_source in votes.items()
            if len(by_source) >= settings.ranking_min_sources
        ]
    rows = items(h, settings, ids)
    for row in rows:
        sources = sorted(votes[row["id"]].values(), key=lambda v: -v.weight)
        evidence = [v.evidence() for v in sources]
        # Prefer a synopsis over raw weekly sales and social interaction counts.
        note = next(
            (
                v.entry.note
                for v in sources
                if v.entry.note and (v.board.group in {"awards", "indie"} or _edition(v.board)[1])
            ),
            "",
        )
        row.update(
            position=0, note=note, source_url="", evidence=evidence, source_count=len(sources)
        )
    # Stable second pass leaves the same reputation tie-breaker in both charts.
    rows.sort(key=lambda r: (-(r["score"] or 0), -(r["votes"] or 0), r["id"]))
    if board_id == "discoveries":
        first = year - settings.ranking_recent_years + 1
        rows.sort(
            key=lambda r: (
                not first <= (r["year"] or 0) <= year,
                -r["source_count"],
                r["collects"],
            )
        )
    else:
        rows.sort(
            key=lambda r: (
                -r["source_count"],
                -sum(v.weight for v in votes[r["id"]].values()),
            )
        )
    return rows
