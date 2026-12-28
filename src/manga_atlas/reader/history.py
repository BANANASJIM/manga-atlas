"""Reading history: merges local state.db progress with Suwayomi's read chapters."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from manga_atlas.availability import state
from manga_atlas.config import Settings
from manga_atlas.query.db import CatalogMissing, open_catalog
from manga_atlas.suwayomi import RecentRead, SuwayomiAPI, SuwayomiError

GLOBAL_DISMISS_ID = 0


def epoch_to_iso(ts: int) -> str | None:
    """Convert Unix seconds or milliseconds into state.db UTC ISO text."""
    if ts <= 0:
        return None
    seconds = ts // 1000 if ts > 10_000_000_000 else ts
    return state.to_text(datetime.fromtimestamp(seconds, UTC))


def _open_state_ro(settings: Settings) -> sqlite3.Connection | None:
    if not settings.state_db.exists():
        return None
    try:
        return sqlite3.connect(f"file:{settings.state_db}?mode=ro", uri=True)
    except sqlite3.Error:
        return None


def _has_table(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def source_names(settings: Settings) -> dict[str, str]:
    return {s.id: s.name for s in settings.sources}


def resolve_work_id(settings: Settings, manga_id: int) -> int | None:
    """Best known Bangumi work id for a Suwayomi manga entry, if any."""
    con = _open_state_ro(settings)
    if con is None:
        return None
    try:
        for table, cond in (
            ("history", "manga_id = ? AND work_id IS NOT NULL"),
            ("availability", "manga_id = ? AND state IN ('yes', 'maybe') AND work_id IS NOT NULL"),
            ("library", "manga_id = ? AND work_id IS NOT NULL"),
        ):
            if not _has_table(con, table):
                continue
            row = con.execute(f"SELECT work_id FROM {table} WHERE {cond} LIMIT 1", (manga_id,))
            hit = row.fetchone()
            if hit is not None and hit[0] is not None:
                return int(hit[0])
        return None
    finally:
        con.close()


def manga_work_map(settings: Settings, manga_ids: Iterable[int]) -> dict[int, int]:
    """Batch lookup: Suwayomi manga_id -> Bangumi work_id."""
    ids = sorted({int(mid) for mid in manga_ids})
    if not ids:
        return {}
    con = _open_state_ro(settings)
    if con is None:
        return {}
    mapping: dict[int, int] = {}
    payload = json.dumps(ids)
    try:
        for table, cond in (
            ("library", "work_id IS NOT NULL"),
            ("availability", "state IN ('yes', 'maybe') AND work_id IS NOT NULL"),
            ("history", "work_id IS NOT NULL"),
        ):
            if not _has_table(con, table):
                continue
            rows = con.execute(
                f"SELECT manga_id, work_id FROM {table}"
                f" WHERE manga_id IN (SELECT value FROM json_each(?)) AND {cond}",
                (payload,),
            ).fetchall()
            for mid, wid in rows:
                if mid is not None and wid is not None:
                    mapping[int(mid)] = int(wid)
    finally:
        con.close()
    return mapping


def record_history(
    settings: Settings,
    *,
    manga_id: int,
    chapter_id: int,
    page: int,
    page_count: int = 0,
    is_read: bool = False,
    work_id: int | None = None,
    source_id: str = "",
    title: str = "",
    chapter_name: str = "",
    chapter_number: float | None = None,
    read_at: str | None = None,
) -> dict[str, Any]:
    """Upsert the latest read position for `manga_id` in state.db."""
    when = read_at or state.to_text(state.utc_now())
    resolved_work = work_id if work_id is not None else resolve_work_id(settings, manga_id)
    with state.connect(settings) as con:
        con.execute(
            """
            INSERT INTO history(
              manga_id, work_id, source_id, title, chapter_id, chapter_name,
              chapter_number, page, page_count, is_read, read_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(manga_id) DO UPDATE SET
              work_id = COALESCE(excluded.work_id, history.work_id),
              source_id = CASE WHEN excluded.source_id != ''
                THEN excluded.source_id ELSE history.source_id END,
              title = CASE WHEN excluded.title != ''
                THEN excluded.title ELSE history.title END,
              chapter_id = excluded.chapter_id,
              chapter_name = CASE WHEN excluded.chapter_name != ''
                THEN excluded.chapter_name
                WHEN excluded.chapter_id = history.chapter_id THEN history.chapter_name
                ELSE '' END,
              chapter_number = CASE WHEN excluded.chapter_id = history.chapter_id
                THEN COALESCE(excluded.chapter_number, history.chapter_number)
                ELSE excluded.chapter_number END,
              page = excluded.page,
              page_count = CASE WHEN excluded.page_count > 0 THEN excluded.page_count
                WHEN excluded.chapter_id = history.chapter_id THEN history.page_count
                ELSE 0 END,
              is_read = excluded.is_read,
              read_at = excluded.read_at
            """,
            (
                manga_id,
                resolved_work,
                source_id,
                title,
                chapter_id,
                chapter_name,
                chapter_number,
                max(0, page),
                max(0, page_count),
                int(is_read),
                when,
            ),
        )
        con.execute("DELETE FROM history_dismissed WHERE manga_id = ?", (manga_id,))
        row = con.execute(
            "SELECT manga_id, work_id, source_id, title, chapter_id, chapter_name,"
            " chapter_number, page, page_count, is_read, read_at"
            " FROM history WHERE manga_id = ?",
            (manga_id,),
        ).fetchone()
    return _row_dict(row)


def dismiss_history(settings: Settings, manga_id: int | None = None) -> None:
    """Hide one entry (or all entries) from history until read again later."""
    when = state.to_text(state.utc_now())
    with state.connect(settings) as con:
        if manga_id is None:
            con.execute("DELETE FROM history")
            con.execute(
                "INSERT OR REPLACE INTO history_dismissed(manga_id, dismissed_at) VALUES (?, ?)",
                (GLOBAL_DISMISS_ID, when),
            )
        else:
            con.execute("DELETE FROM history WHERE manga_id = ?", (manga_id,))
            con.execute(
                "INSERT OR REPLACE INTO history_dismissed(manga_id, dismissed_at) VALUES (?, ?)",
                (manga_id, when),
            )


def local_progress_for_manga(settings: Settings, manga_id: int) -> dict[str, Any] | None:
    con = _open_state_ro(settings)
    if con is None:
        return None
    try:
        if not _has_table(con, "history"):
            return None
        row = con.execute(
            "SELECT manga_id, work_id, source_id, title, chapter_id, chapter_name,"
            " chapter_number, page, page_count, is_read, read_at"
            " FROM history WHERE manga_id = ?",
            (manga_id,),
        ).fetchone()
        return _row_dict(row) if row is not None else None
    finally:
        con.close()


def progress_for_works(settings: Settings, work_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """Latest local reading progress for each Bangumi work id."""
    ids = sorted({int(wid) for wid in work_ids})
    if not ids:
        return {}
    con = _open_state_ro(settings)
    if con is None:
        return {}
    try:
        if not _has_table(con, "history"):
            return {}
        rows = con.execute(
            "SELECT manga_id, work_id, source_id, title, chapter_id, chapter_name,"
            " chapter_number, page, page_count, is_read, read_at"
            " FROM history WHERE work_id IN (SELECT value FROM json_each(?))"
            " ORDER BY read_at DESC",
            (json.dumps(ids),),
        ).fetchall()
        out: dict[int, dict[str, Any]] = {}
        for row in rows:
            item = _row_dict(row)
            wid = item["work_id"]
            if wid is not None and wid not in out:
                out[wid] = item
        return out
    finally:
        con.close()


def _row_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        manga_id,
        work_id,
        source_id,
        title,
        chapter_id,
        chapter_name,
        chapter_number,
        page,
        page_count,
        is_read,
        read_at,
    ) = row
    return {
        "manga_id": int(manga_id),
        "work_id": int(work_id) if work_id is not None else None,
        "source_id": str(source_id or ""),
        "title": str(title or ""),
        "chapter_id": int(chapter_id),
        "chapter_name": str(chapter_name or ""),
        "chapter_number": float(chapter_number) if chapter_number is not None else None,
        "page": int(page or 0),
        "page_count": int(page_count or 0),
        "is_read": bool(is_read),
        "read_at": str(read_at),
    }


def _read_local_and_dismissed(
    settings: Settings,
) -> tuple[dict[int, dict[str, Any]], dict[int, str], set[int]]:
    con = _open_state_ro(settings)
    if con is None:
        return {}, {}, set()
    try:
        local: dict[int, dict[str, Any]] = {}
        dismissed: dict[int, str] = {}
        favs: set[int] = set()
        if _has_table(con, "history"):
            for row in con.execute(
                "SELECT manga_id, work_id, source_id, title, chapter_id, chapter_name,"
                " chapter_number, page, page_count, is_read, read_at FROM history"
            ):
                item = _row_dict(row)
                local[item["manga_id"]] = item
        if _has_table(con, "history_dismissed"):
            for mid, when in con.execute("SELECT manga_id, dismissed_at FROM history_dismissed"):
                dismissed[int(mid)] = str(when)
        if _has_table(con, "favorite"):
            favs = {int(wid) for (wid,) in con.execute("SELECT work_id FROM favorite")}
        return local, dismissed, favs
    finally:
        con.close()


def _from_recent(rec: RecentRead) -> dict[str, Any] | None:
    read_at = epoch_to_iso(rec.chapter.last_read_at)
    if read_at is None:
        return None
    return {
        "manga_id": rec.manga_id,
        "work_id": None,
        "source_id": rec.source_id,
        "title": rec.manga_title,
        "chapter_id": rec.chapter.id,
        "chapter_name": rec.chapter.name,
        "chapter_number": rec.chapter.chapter_number if rec.chapter.chapter_number >= 0 else None,
        "page": max(0, rec.chapter.last_page_read),
        "page_count": max(0, rec.chapter.page_count),
        "is_read": rec.chapter.is_read,
        "read_at": read_at,
        "in_library": rec.in_library,
    }


def _catalog_titles(settings: Settings, work_ids: Iterable[int]) -> dict[int, str]:
    ids = sorted({int(wid) for wid in work_ids})
    if not ids:
        return {}
    try:
        h = open_catalog(settings)
    except CatalogMissing:
        return {}
    rows = h.con.execute(
        "SELECT id, title FROM work WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(ids),),
    ).fetchall()
    return {int(wid): str(title) for wid, title in rows}


async def list_history(
    settings: Settings, client: SuwayomiAPI | None, limit: int | None = None
) -> list[dict[str, Any]]:
    """Merged reading history (local state.db + Suwayomi), newest first."""
    cap = limit or settings.reader_history_limit
    merged, dismissed, favs = _read_local_and_dismissed(settings)
    global_cutoff = dismissed.get(GLOBAL_DISMISS_ID, "")

    if client is not None:
        try:
            recent = await client.recent_chapters(limit=min(300, cap * 3))
        except SuwayomiError:
            recent = []
        for rec in recent:
            candidate = _from_recent(rec)
            if candidate is None:
                continue
            mid = candidate["manga_id"]
            cutoff = max(global_cutoff, dismissed.get(mid, ""))
            if cutoff and candidate["read_at"] <= cutoff:
                continue
            existing = merged.get(mid)
            if existing is None:
                merged[mid] = candidate
            elif candidate["read_at"] > existing["read_at"]:
                merged[mid] = candidate | {
                    "work_id": existing.get("work_id"),
                    "title": candidate["title"] or existing.get("title", ""),
                }
            else:
                existing["in_library"] = rec.in_library
                if not existing.get("title") and candidate["title"]:
                    existing["title"] = candidate["title"]

    visible = list(merged.values())
    visible.sort(key=lambda it: (it["read_at"], it["manga_id"]), reverse=True)
    visible = visible[:cap]

    missing_work = [it["manga_id"] for it in visible if it.get("work_id") is None]
    mapped = manga_work_map(settings, missing_work)
    for it in visible:
        if it.get("work_id") is None:
            it["work_id"] = mapped.get(it["manga_id"])

    titles = _catalog_titles(
        settings, [it["work_id"] for it in visible if it["work_id"] is not None]
    )
    names = source_names(settings)

    out: list[dict[str, Any]] = []
    for it in visible:
        wid = it["work_id"]
        in_catalog = wid is not None and wid in titles
        work_title = titles[wid] if in_catalog else ""
        cover = f"/cover/{wid}" if in_catalog else f"/api/reader/manga/{it['manga_id']}/thumbnail"
        out.append(
            {
                "manga_id": it["manga_id"],
                "work_id": wid if in_catalog else None,
                "title": work_title or it["title"] or f"#{it['manga_id']}",
                "manga_title": it["title"],
                "source_id": it["source_id"],
                "source_name": names.get(it["source_id"], it["source_id"]),
                "chapter_id": it["chapter_id"],
                "chapter_name": it["chapter_name"],
                "chapter_number": it["chapter_number"],
                "page": it["page"],
                "page_count": it["page_count"],
                "is_read": it["is_read"],
                "read_at": it["read_at"],
                "cover": cover,
                "favorite": bool(in_catalog and wid in favs),
                "in_library": bool(it.get("in_library", False)),
            }
        )
    return out


def alt_sources_for_work(
    settings: Settings, work_id: int | None, *, exclude_manga_id: int | None = None
) -> list[dict[str, Any]]:
    """Other fresh (or manually bound) readable sources cached for `work_id`."""
    if work_id is None:
        return []
    con = _open_state_ro(settings)
    if con is None:
        return []
    cutoff = state.to_text(state.utc_now() - timedelta(days=settings.cache_hit_ttl_days))
    try:
        if not _has_table(con, "availability"):
            return []
        rows = con.execute(
            "SELECT source_id, state, manga_id, title FROM availability"
            " WHERE work_id = ? AND state IN ('yes', 'maybe') AND manga_id IS NOT NULL"
            "   AND (via = 'manual' OR checked_at >= ?)",
            (work_id, cutoff),
        ).fetchall()
    finally:
        con.close()
    enabled = {s.id for s in settings.enabled_sources}
    order = {s.id: i for i, s in enumerate(settings.sources)}
    names = source_names(settings)
    out: list[dict[str, Any]] = []
    for src, st_name, mid, title in rows:
        sid = str(src)
        if sid not in enabled:
            continue
        if exclude_manga_id is not None and int(mid) == exclude_manga_id:
            continue
        out.append(
            {
                "source_id": sid,
                "source_name": names.get(sid, sid),
                "manga_id": int(mid),
                "state": str(st_name),
                "title": str(title or ""),
            }
        )
    out.sort(key=lambda r: (0 if r["state"] == "yes" else 1, order.get(r["source_id"], len(order))))
    return out


async def list_updates(
    settings: Settings, client: SuwayomiAPI, limit: int | None = None
) -> list[dict[str, Any]]:
    """Recent chapters of Suwayomi library manga, enriched with Bangumi metadata."""
    cap = limit or settings.reader_updates_limit
    raw = await client.recent_updates(limit=cap)
    if not raw:
        return []
    mapped = manga_work_map(settings, [r.manga_id for r in raw])
    titles = _catalog_titles(settings, mapped.values())
    _, _, favs = _read_local_and_dismissed(settings)
    names = source_names(settings)
    out: list[dict[str, Any]] = []
    for rec in raw:
        wid = mapped.get(rec.manga_id)
        work_title = titles.get(wid, "") if wid is not None else ""
        in_cat = bool(work_title) and wid is not None
        ch = rec.chapter
        ts = epoch_to_iso(ch.upload_date)
        out.append(
            {
                "chapter_id": ch.id,
                "chapter_name": ch.name,
                "chapter_number": ch.chapter_number if ch.chapter_number >= 0 else None,
                "manga_id": rec.manga_id,
                "work_id": wid if in_cat else None,
                "title": work_title or rec.manga_title or f"#{rec.manga_id}",
                "manga_title": rec.manga_title,
                "source_id": rec.source_id,
                "source_name": names.get(rec.source_id, rec.source_id),
                "cover": f"/cover/{wid}"
                if in_cat
                else f"/api/reader/manga/{rec.manga_id}/thumbnail",
                "is_read": ch.is_read,
                "is_bookmarked": ch.is_bookmarked,
                "is_downloaded": ch.is_downloaded,
                "last_page_read": max(0, ch.last_page_read),
                "page_count": ch.page_count if ch.page_count >= 0 else 0,
                "upload_date": ts,
                "favorite": bool(in_cat and wid in favs),
            }
        )
    return out
