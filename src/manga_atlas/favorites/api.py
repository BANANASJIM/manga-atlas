"""HTTP routes: list, add and remove favorites (plus Suwayomi shelf entries)."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from manga_atlas.availability import state
from manga_atlas.availability.service import Service, get_service
from manga_atlas.config import Settings
from manga_atlas.query.api import _catalog, _settings
from manga_atlas.query.db import CatalogMissing, Handle, open_catalog
from manga_atlas.query.search import FRESH_RANK, enabled_sources
from manga_atlas.query.search import items as catalog_items
from manga_atlas.reader.history import (
    _has_table,
    _open_state_ro,
    epoch_to_iso,
    manga_work_map,
    progress_for_works,
    source_names,
)
from manga_atlas.suwayomi import LibraryManga, SuwayomiError

router = APIRouter()
ServiceDep = Annotated[Service, Depends(get_service)]


class FavoriteOptions(BaseModel):
    status: str | None = None


def _best_availability(
    h: Handle, settings: Settings, work_ids: list[int]
) -> dict[int, dict[str, Any]]:
    if not h.state or not work_ids:
        return {}
    order = {s.id: i for i, s in enumerate(settings.sources)}
    names = source_names(settings)
    rows = h.con.execute(
        f"SELECT work_id, source_id, state, manga_id, {FRESH_RANK}"
        " FROM st.availability"
        " WHERE work_id IN (SELECT value FROM json_each(:works))"
        "   AND source_id IN (SELECT value FROM json_each(:sources))"
        "   AND manga_id IS NOT NULL",
        {
            "works": json.dumps(work_ids),
            "hit": settings.cache_hit_ttl_days,
            "miss": settings.cache_miss_ttl_days,
            "sources": enabled_sources(settings),
        },
    ).fetchall()
    best: dict[int, tuple[int, int, dict[str, Any]]] = {}
    for wid, src, st_name, mid, rank in rows:
        if rank < 2:  # not fresh yes/maybe
            continue
        key = (int(rank), -order.get(str(src), len(order)))
        prev = best.get(int(wid))
        if prev is None or key > (prev[0], prev[1]):
            best[int(wid)] = (
                key[0],
                key[1],
                {
                    "manga_id": int(mid),
                    "source": str(src),
                    "source_name": names.get(str(src), str(src)),
                    "state": str(st_name),
                },
            )
    return {wid: info for wid, (_, _, info) in best.items()}


def _shelf_progress(entry: LibraryManga) -> dict[str, Any] | None:
    if entry.last_read_chapter_id is None:
        return None
    return {
        "manga_id": entry.id,
        "chapter_id": entry.last_read_chapter_id,
        "chapter_name": entry.last_read_chapter_name,
        "page": max(0, entry.last_read_page),
        "page_count": max(0, entry.last_read_page_count),
        "is_read": entry.last_read_is_read,
        "read_at": epoch_to_iso(entry.last_read_at),
    }


def _read_favorite_rows(settings: Settings) -> tuple[list[tuple[int, str]], dict[int, str]]:
    con = _open_state_ro(settings)
    if con is None:
        return [], {}
    try:
        if not _has_table(con, "favorite"):
            return [], {}
        rows = [
            (int(wid), str(added))
            for wid, added in con.execute(
                "SELECT work_id, added_at FROM favorite ORDER BY added_at DESC, work_id DESC"
            )
        ]
        statuses: dict[int, str] = {}
        if _has_table(con, "favorite_status"):
            statuses = {
                int(wid): str(st_name)
                for wid, st_name in con.execute("SELECT work_id, status FROM favorite_status")
            }
        return rows, statuses
    finally:
        con.close()


@router.get("/api/favorites")
async def list_favorites(request: Request, service: ServiceDep) -> dict[str, Any]:
    """Bangumi favorites (newest first) enriched with reading progress, plus Suwayomi shelf."""
    settings = _settings(request)
    fav_rows, statuses = _read_favorite_rows(settings)

    try:
        h: Handle | None = open_catalog(settings)
    except CatalogMissing:
        h = None

    favorites_out: list[dict[str, Any]] = []
    if fav_rows and h is not None:
        raw_ids = [wid for wid, _ in fav_rows]
        existing = {
            int(r[0])
            for r in h.con.execute(
                "SELECT id FROM work WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(raw_ids),),
            )
        }
        ids = [wid for wid in raw_ids if wid in existing]
        if ids:
            added_by_id = dict(fav_rows)
            cards = catalog_items(h, settings, ids)
            best = _best_availability(h, settings, ids)
            prog = progress_for_works(settings, ids)
            for card in cards:
                wid = int(card["id"])
                favorites_out.append(
                    {
                        **card,
                        "added_at": added_by_id.get(wid),
                        "status": statuses.get(wid, state.DEFAULT_FAVORITE_STATUS),
                        "best_manga": best.get(wid),
                        "progress": prog.get(wid),
                    }
                )

    shelf_out: list[dict[str, Any]] = []
    try:
        lib = await service.client.library()
    except SuwayomiError:
        lib = []
    if lib:
        names = source_names(settings)
        mapped = manga_work_map(settings, [m.id for m in lib])
        catalog_ids: set[int] = set()
        if h is not None and mapped:
            catalog_ids = {
                int(r[0])
                for r in h.con.execute(
                    "SELECT id FROM work WHERE id IN (SELECT value FROM json_each(?))",
                    (json.dumps(sorted(set(mapped.values()))),),
                )
            }
        for entry in lib:
            mapped_wid = mapped.get(entry.id)
            in_cat = mapped_wid is not None and mapped_wid in catalog_ids
            shelf_out.append(
                {
                    "manga_id": entry.id,
                    "title": entry.title,
                    "author": entry.creators,
                    "source_id": entry.source_id,
                    "source_name": names.get(entry.source_id, entry.source_id),
                    "work_id": mapped_wid if in_cat else None,
                    "cover": f"/cover/{mapped_wid}"
                    if in_cat
                    else f"/api/reader/manga/{entry.id}/thumbnail",
                    "unread_count": entry.unread_count,
                    "progress": _shelf_progress(entry),
                }
            )
    return {"favorites": favorites_out, "library": shelf_out}


@router.put("/api/favorites/{work_id}", status_code=204)
def add(request: Request, work_id: int, options: FavoriteOptions | None = None) -> None:
    """Adding a favorite again keeps the time it was first added; optional status updates it."""
    chosen = options.status if options is not None else None
    if chosen is not None and chosen not in state.FAVORITE_STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"status: one of {', '.join(sorted(state.FAVORITE_STATUSES))}",
        )
    settings = _settings(request)
    h = _catalog(settings)
    if h.con.execute("SELECT 1 FROM work WHERE id = ?", (work_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail="no such work")
    with state.connect(settings) as con:
        con.execute(
            "INSERT OR IGNORE INTO favorite(work_id, added_at) VALUES (?, ?)",
            (work_id, state.to_text(state.utc_now())),
        )
        if chosen is not None:
            con.execute(
                "INSERT INTO favorite_status(work_id, status) VALUES (?, ?)"
                " ON CONFLICT(work_id) DO UPDATE SET status = excluded.status",
                (work_id, chosen),
            )


@router.delete("/api/favorites/{work_id}", status_code=204)
def remove(request: Request, work_id: int) -> None:
    with state.connect(_settings(request)) as con:
        con.execute("DELETE FROM favorite WHERE work_id = ?", (work_id,))
        con.execute("DELETE FROM favorite_status WHERE work_id = ?", (work_id,))
