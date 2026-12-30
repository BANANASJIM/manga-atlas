"""Work page: everything the catalogue knows about one work, plus cached availability."""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from typing import Any

from manga_atlas.availability import state as app_state
from manga_atlas.build.schema import (
    CREATOR_ROLES,
    RELATION_LABELS,
    ROLE_LABELS,
    STATUS_LABELS,
    SUBJECT_TYPE_LABELS,
    Kind,
    Role,
    Status,
    TagSource,
    counted,
)
from manga_atlas.config import Settings
from manga_atlas.query.db import Handle
from manga_atlas.query.search import FRESH_RANK, READABLE, enabled_sources, favorite_ids, items

BOOK = 1  # subject type of every work
_SIMILAR_SKIP_GROUPS = frozenset({"region", "status", "origin", "format"})
_CREATORS = ", ".join(str(int(r)) for r in sorted(CREATOR_ROLES))
_FIELDS = (
    "id", "kind", "title", "name", "name_cn", "date", "year", "status", "region",
    "region_inferred", "score", "votes", "rank", "collects", "vols",
)  # fmt: skip


def work(h: Handle, settings: Settings, work_id: int) -> dict[str, Any] | None:
    con = h.con
    row = con.execute(f"SELECT {', '.join(_FIELDS)} FROM work WHERE id = ?", (work_id,)).fetchone()
    if row is None:
        return None
    out: dict[str, Any] = dict(zip(_FIELDS, row, strict=True))
    out["kind"] = Kind(out["kind"]).name.lower()
    out["status"] = STATUS_LABELS.get(Status(out["status"]))
    out["region_inferred"] = bool(out["region_inferred"])
    out["cover"] = f"/cover/{work_id}"
    shown = {out["title"], out["name"], out["name_cn"]}
    out["aliases"] = [
        a
        for (a,) in con.execute("SELECT alias FROM work_alias WHERE work_id = ?", (work_id,))
        if a not in shown
    ]
    summary = con.execute("SELECT summary FROM work_text WHERE work_id = ?", (work_id,)).fetchone()
    out["summary"] = summary[0] if summary else ""
    out["people"] = [
        {
            "id": pid,
            "name": name,
            "name_cn": name_cn,
            "role": ROLE_LABELS[Role(role)],
            "creator": Role(role) in CREATOR_ROLES,  # false: a publisher or magazine
            "linked": pid > 0,  # has a Bangumi person page; else a name from the infobox
        }
        for pid, name, name_cn, role in con.execute(
            "SELECT p.id, p.name, p.name_cn, wp.role FROM work_person wp"
            " JOIN person p ON p.id = wp.person_id WHERE wp.work_id = ?"
            " ORDER BY wp.role, p.id < 0, abs(p.id)",
            (work_id,),
        )
    ]
    out["tags"] = [
        {
            "name": name,
            "grp": grp,
            "votes": votes,
            "official": bool(official),
            "weak": not count,  # too few votes: not among the work's tags in search
            "sources": [s.key for s in TagSource(src)],
        }
        for name, grp, votes, official, src, count in con.execute(
            f"SELECT t.name, t.grp, wt.votes, wt.official, wt.src, {counted('?', 'wt')}"
            " FROM work_tag wt JOIN tag t ON t.id = wt.tag_id WHERE wt.work_id = ?"
            " ORDER BY wt.official DESC, wt.votes DESC, t.id",
            (settings.tag_min_votes, work_id),
        )
    ]
    out["pages"] = [  # where the tags of each other source come from
        {"source": TagSource(src).key, "title": title, "url": url}
        for src, title, url in con.execute(
            "SELECT src, title, url FROM work_page WHERE work_id = ? ORDER BY src", (work_id,)
        )
    ]
    out["relations"] = [
        {
            "relation": RELATION_LABELS.get(rel, str(rel)),
            "id": target,
            "title": title or other_cn or other_name,
            "year": year,
            "type": SUBJECT_TYPE_LABELS.get(BOOK if title else kind, ""),
            "in_catalog": title is not None,
        }
        for rel, target, title, year, kind, other_name, other_cn in con.execute(
            "SELECT r.rel, r.target_id, w.title, w.year, t.type, t.name, t.name_cn"
            " FROM relation r LEFT JOIN work w ON w.id = r.target_id"
            " LEFT JOIN target t ON t.id = r.target_id WHERE r.work_id = ?"
            " ORDER BY r.rel, w.title IS NULL, r.target_id",
            (work_id,),
        )
    ]
    out["availability"], out["readable"] = _availability(h, settings, work_id)
    out["favorite"] = work_id in favorite_ids(h, [work_id])
    out["favorite_status"] = _favorite_status(h, work_id) if out["favorite"] else None
    out["progress"] = _progress(h, work_id)
    out["similar"] = _similar(h, settings, work_id, out["region"])
    return out


def _similar(
    h: Handle, settings: Settings, work_id: int, region: str | None
) -> list[dict[str, Any]]:
    """Works sharing the most informative tags, excluding direct relations and repeated sequels."""
    if settings.similar_limit < 1:
        return []
    con = h.con
    cat = h.catalog
    total_works = cat.works
    if total_works < 2:
        return []
    df = cat.tag_counts(con, settings.tag_min_votes)
    tag_rows = con.execute(
        f"SELECT wt.tag_id, t.name, t.grp, wt.votes, wt.official"
        f" FROM work_tag wt JOIN tag t ON t.id = wt.tag_id"
        f" WHERE wt.work_id = ? AND {counted('?', 'wt')}",
        (work_id, settings.tag_min_votes),
    ).fetchall()
    q_weights: dict[int, float] = {}
    q_info: dict[int, tuple[str, str, float]] = {}
    for tid, name, grp, votes, official in tag_rows:
        if grp in _SIMILAR_SKIP_GROUPS:
            continue
        doc_freq = df.get(tid, 0)
        if (
            doc_freq < 2
            or doc_freq >= total_works
            or (total_works >= 100 and doc_freq > total_works * 0.45)
        ):
            continue
        idf = math.log((total_works + 1) / (doc_freq + 1))
        tf = 1.0 + 0.35 * math.log1p(votes if votes > 0 else (4 if official else 2))
        q_weights[tid] = idf * tf * (0.45 if grp == "audience" else 1.0)
        q_info[tid] = (name, grp, idf)
    if not q_weights:
        return []
    top_tids = sorted(q_weights, key=lambda t: (-q_weights[t], t))[: settings.similar_tag_max]
    q_weights = {t: q_weights[t] for t in top_tids}

    excluded = {work_id}
    for (tid,) in con.execute("SELECT target_id FROM relation WHERE work_id = ?", (work_id,)):
        excluded.add(tid)
    for (wid,) in con.execute("SELECT work_id FROM relation WHERE target_id = ?", (work_id,)):
        excluded.add(wid)

    cand_tags: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    for wid, tid, votes, official in con.execute(
        "SELECT work_id, tag_id, votes, official FROM work_tag"
        f" WHERE tag_id IN (SELECT value FROM json_each(?)) AND {counted('?')}",
        (json.dumps(top_tids), settings.tag_min_votes),
    ):
        if wid not in excluded:
            cand_tags[wid].append((tid, votes, official))

    min_shared = 2 if len(top_tids) >= 3 else 1
    scored: list[tuple[float, int, int, list[tuple[int, int, int]]]] = []
    for wid, hits in cand_tags.items():
        if len(hits) < min_shared:
            continue
        raw = sum(
            q_weights[tid]
            * (1.0 + 0.25 * math.log1p(votes if votes > 0 else (4 if official else 2)))
            for tid, votes, official in hits
        )
        scored.append((raw, len(hits), wid, hits))
    if not scored and min_shared > 1:
        for wid, hits in cand_tags.items():
            raw = sum(
                q_weights[tid]
                * (1.0 + 0.25 * math.log1p(votes if votes > 0 else (4 if official else 2)))
                for tid, votes, official in hits
            )
            scored.append((raw, len(hits), wid, hits))
    if not scored:
        return []
    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    pool = scored[: settings.similar_pool_max]
    pool_ids = [x[2] for x in pool]
    pool_json = json.dumps(pool_ids)

    meta = {
        r[0]: r[1:]
        for r in con.execute(
            "SELECT id, region, score, votes FROM work"
            " WHERE id IN (SELECT value FROM json_each(?))",
            (pool_json,),
        )
    }
    tcounts = dict(
        con.execute(
            "SELECT work_id, count(*) FROM work_tag"
            f" WHERE work_id IN (SELECT value FROM json_each(?)) AND {counted('?')}"
            " GROUP BY work_id",
            (pool_json, settings.tag_min_votes),
        )
    )
    creators: dict[int, set[int]] = defaultdict(set)
    for wid, pid in con.execute(
        "SELECT work_id, person_id FROM work_person"
        f" WHERE work_id IN (SELECT value FROM json_each(?)) AND role IN ({_CREATORS})",
        (pool_json,),
    ):
        creators[wid].add(pid)
    pool_set = set(pool_ids)
    neighbors: dict[int, set[int]] = defaultdict(set)
    for wid, tid in con.execute(
        "SELECT work_id, target_id FROM relation WHERE work_id IN (SELECT value FROM json_each(?))",
        (pool_json,),
    ):
        if tid in pool_set:
            neighbors[wid].add(tid)
            neighbors[tid].add(wid)

    ranked: list[tuple[float, int, list[str]]] = []
    for raw, _, wid, hits in pool:
        if wid not in meta:
            continue
        reg, sc, vts = meta[wid]
        norm = raw / math.sqrt(max(tcounts.get(wid, 1), 3))
        if region and reg == region:
            norm *= 1.15
        if sc is not None and vts >= settings.score_min_votes:
            norm *= 0.72 + 0.06 * max(min(sc, 9.0), 4.0)
        else:
            norm *= 1.10
        shared = [
            q_info[tid][0]
            for tid, _, _ in sorted(
                hits,
                key=lambda item: (q_info[item[0]][1] == "jawiki", -q_info[item[0]][2], item[0]),
            )[:3]
        ]
        ranked.append((norm, wid, shared))
    ranked.sort(key=lambda x: (-x[0], x[1]))

    picked_ids: list[int] = []
    shared_map: dict[int, list[str]] = {}
    author_seen: Counter[int] = Counter()
    blocked: set[int] = set()
    for _, wid, shared in ranked:
        if wid in blocked:
            continue
        if any(author_seen[pid] >= 2 for pid in creators[wid]):
            continue
        picked_ids.append(wid)
        shared_map[wid] = shared
        blocked.update(neighbors[wid])
        for pid in creators[wid]:
            author_seen[pid] += 1
        if len(picked_ids) == settings.similar_limit:
            break
    return [
        dict(card, shared_tags=shared_map[card["id"]]) for card in items(h, settings, picked_ids)
    ]


def _favorite_status(h: Handle, work_id: int) -> str:
    if not h.state:
        return app_state.DEFAULT_FAVORITE_STATUS
    has_table = h.con.execute(
        "SELECT 1 FROM st.sqlite_master WHERE type = 'table' AND name = 'favorite_status'"
    ).fetchone()
    if has_table is None:
        return app_state.DEFAULT_FAVORITE_STATUS
    row = h.con.execute(
        "SELECT status FROM st.favorite_status WHERE work_id = ?", (work_id,)
    ).fetchone()
    return str(row[0]) if row is not None and row[0] else app_state.DEFAULT_FAVORITE_STATUS


def _progress(h: Handle, work_id: int) -> dict[str, Any] | None:
    if not h.state:
        return None
    has_history = h.con.execute(
        "SELECT 1 FROM st.sqlite_master WHERE type = 'table' AND name = 'history'"
    ).fetchone()
    if has_history is None:
        return None
    row = h.con.execute(
        "SELECT manga_id, source_id, chapter_id, chapter_name, chapter_number,"
        " page, page_count, is_read, read_at"
        " FROM st.history WHERE work_id = ? ORDER BY read_at DESC LIMIT 1",
        (work_id,),
    ).fetchone()
    if row is None:
        return None
    manga_id, source_id, chapter_id, ch_name, ch_num, page, page_count, is_read, read_at = row
    return {
        "manga_id": int(manga_id),
        "source_id": str(source_id or ""),
        "chapter_id": int(chapter_id),
        "chapter_name": str(ch_name or ""),
        "chapter_number": float(ch_num) if ch_num is not None else None,
        "page": int(page or 0),
        "page_count": int(page_count or 0),
        "is_read": bool(is_read),
        "read_at": str(read_at),
    }


def _availability(h: Handle, settings: Settings, work_id: int) -> tuple[list[dict[str, Any]], str]:
    if not h.state:
        return [], READABLE[0]
    order = {s.id: i for i, s in enumerate(settings.sources)}
    rows = h.con.execute(
        f"SELECT source_id, state, manga_id, title, author_match, checked_at, {FRESH_RANK}"
        " FROM st.availability WHERE work_id = :work"
        " AND source_id IN (SELECT value FROM json_each(:sources))",
        {
            "work": work_id,
            "hit": settings.cache_hit_ttl_days,
            "miss": settings.cache_miss_ttl_days,
            "sources": enabled_sources(settings),
        },
    ).fetchall()
    rows.sort(key=lambda r: (order.get(str(r[0]), len(order)), str(r[0])))
    cached = [
        {
            "source": source,
            "state": state,
            "manga_id": manga_id,
            "title": title,
            "author_match": None if author is None else bool(author),
            "checked_at": checked_at,
            "fresh": rank > 0,
        }
        for source, state, manga_id, title, author, checked_at, rank in rows
    ]
    best = max((r[-1] for r in rows), default=0)
    return cached, READABLE[best]
