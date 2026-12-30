"""Resolve local Suwayomi upload dates for search, without refreshing any source."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Request

from manga_atlas.availability.service import get_service
from manga_atlas.config import Settings
from manga_atlas.query.db import Handle

type MangaMap = dict[tuple[int, str], int]  # (manga id, source id) -> Bangumi id
type Updates = dict[int, tuple[str, str]]  # Bangumi id -> (UTC timestamp, chapter name)


def mapped_manga(h: Handle, settings: Settings) -> MangaMap:
    """Only use unambiguous mappings to catalogue works on enabled sources."""
    if not h.state:
        return {}
    sources = {s.id for s in settings.enabled_sources}
    tables = {name for (name,) in h.con.execute("SELECT name FROM st.sqlite_master")}
    candidates: dict[tuple[int, str], set[int]] = {}
    for table in ("availability", "library", "history"):
        if table not in tables:
            continue
        where = "AND state IN ('yes','maybe')" if table == "availability" else ""
        for mid, sid, wid in h.con.execute(
            f"SELECT m.manga_id, m.source_id, w.id FROM st.{table} m"
            " JOIN work w ON w.id = m.work_id"
            f" WHERE m.manga_id > 0 {where}"
        ):
            if sid in sources:
                candidates.setdefault((mid, sid), set()).add(wid)
    return {pair: next(iter(ids)) for pair, ids in candidates.items() if len(ids) == 1}


def _milliseconds(epoch: int) -> int:
    """Accept seconds or milliseconds as on the reader routes."""
    return epoch if epoch > 10_000_000_000 else epoch * 1000


async def latest_updates(request: Request, mapping: MangaMap) -> Updates | None:
    if not mapping:
        return {}
    service = await get_service(request)
    uploads = await service.latest_uploads(tuple(sorted({mid for mid, _ in mapping})))
    if uploads is None:
        return None
    updates: Updates = {}
    for upload in uploads:
        wid = mapping.get((upload.manga_id, upload.source_id))
        if wid is None or upload.upload_date <= 0:
            continue
        ts = _milliseconds(upload.upload_date)
        # Some sources substitute the fetch time for an absent upload date.
        if upload.fetched_at and ts // 1000 == _milliseconds(upload.fetched_at) // 1000:
            continue
        try:
            moment = datetime.fromtimestamp(ts / 1000, UTC)
        except (ValueError, OverflowError, OSError):
            continue
        stamp = moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        if wid not in updates or stamp > updates[wid][0]:
            updates[wid] = (stamp, upload.name)
    return updates
