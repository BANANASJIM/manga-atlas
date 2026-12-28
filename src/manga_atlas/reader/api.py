"""HTTP routes: built-in manga reader, scoped Suwayomi image proxy and reading history."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from manga_atlas.availability import state
from manga_atlas.availability.executor import BreakerOpen
from manga_atlas.availability.service import Service, get_service
from manga_atlas.config import Settings
from manga_atlas.query.db import CatalogMissing, open_catalog
from manga_atlas.query.search import favorite_ids
from manga_atlas.reader.history import (
    alt_sources_for_work,
    dismiss_history,
    epoch_to_iso,
    list_history,
    list_updates,
    local_progress_for_manga,
    record_history,
    resolve_work_id,
    source_names,
)
from manga_atlas.suwayomi import (
    PAGE_PATH_RE,
    Chapter,
    GraphQLError,
    LibraryUpdateStatus,
    MangaGone,
    ReaderManga,
    SourceFailure,
    SourceTimeout,
    SuwayomiUnavailable,
)

router = APIRouter()
ServiceDep = Annotated[Service, Depends(get_service)]


class PagesRequest(BaseModel):
    manga_id: int | None = None


class ProgressRequest(BaseModel):
    manga_id: int
    page: int = Field(0, ge=0)
    page_count: int = Field(0, ge=0)
    is_read: bool = False
    is_bookmarked: bool | None = None
    work_id: int | None = None
    source_id: str = ""
    title: str = ""
    chapter_name: str = ""
    chapter_number: float | None = None


class LibraryToggleRequest(BaseModel):
    in_library: bool


class BatchChaptersRequest(BaseModel):
    chapter_ids: list[int] = Field(..., min_length=1)
    is_read: bool | None = None
    is_bookmarked: bool | None = None


class DownloadChaptersRequest(BaseModel):
    chapter_ids: list[int] = Field(..., min_length=1)


class SourceSearchRequest(BaseModel):
    query: str
    source_id: str | None = None


class BindSourceRequest(BaseModel):
    work_id: int = Field(..., gt=0)
    source_id: str = Field(..., min_length=1)
    manga_id: int = Field(..., gt=0)
    title: str = ""


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _chapter_json(ch: Chapter) -> dict[str, Any]:
    return {
        "id": ch.id,
        "manga_id": ch.manga_id,
        "name": ch.name,
        "chapter_number": ch.chapter_number if ch.chapter_number >= 0 else None,
        "source_order": ch.source_order,
        "upload_date": epoch_to_iso(ch.upload_date),
        "is_read": ch.is_read,
        "last_page_read": max(0, ch.last_page_read),
        "last_read_at": epoch_to_iso(ch.last_read_at),
        "page_count": ch.page_count if ch.page_count >= 0 else 0,
        "is_bookmarked": ch.is_bookmarked,
        "is_downloaded": ch.is_downloaded,
        "fetched_at": epoch_to_iso(ch.fetched_at),
        "scanlator": ch.scanlator,
    }


def _update_status_json(st: LibraryUpdateStatus) -> dict[str, Any]:
    return {
        "is_running": st.is_running,
        "finished": st.finished,
        "total": st.total,
    }


def _work_summary(settings: Settings, work_id: int | None) -> dict[str, Any] | None:
    if work_id is None:
        return None
    try:
        h = open_catalog(settings)
    except CatalogMissing:
        return None
    row = h.con.execute("SELECT id, title, name FROM work WHERE id = ?", (work_id,)).fetchone()
    if row is None:
        return None
    wid, title, name = row
    return {
        "id": int(wid),
        "title": str(title),
        "name": str(name),
        "cover": f"/cover/{wid}",
        "favorite": int(wid) in favorite_ids(h, [int(wid)]),
    }


def _pick_resume(chapters: Sequence[Chapter], local_progress: dict[str, Any] | None) -> int | None:
    """Pick the chapter '继续阅读' should open: last unfinished, else next unread, else first."""
    if not chapters:
        return None
    index_by_id = {ch.id: i for i, ch in enumerate(chapters)}

    def from_chapter(cid: int, finished: bool) -> int | None:
        idx = index_by_id.get(cid)
        if idx is None:
            return None
        if not (finished or chapters[idx].is_read):
            return cid
        for later in chapters[idx + 1 :]:
            if not later.is_read:
                return later.id
        return chapters[-1].id

    local_at = str(local_progress.get("read_at") or "") if local_progress else ""
    recent = [ch for ch in chapters if ch.last_read_at > 0]
    latest = max(recent, key=lambda ch: (ch.last_read_at, ch.source_order)) if recent else None
    suwa_at = epoch_to_iso(latest.last_read_at) or "" if latest else ""

    candidates: list[tuple[str, int, bool]] = []
    if local_progress is not None:
        candidates.append(
            (local_at, int(local_progress["chapter_id"]), bool(local_progress["is_read"]))
        )
    if latest is not None:
        candidates.append((suwa_at, latest.id, latest.is_read))
    candidates.sort(key=lambda c: c[0], reverse=True)
    for _, cid, finished in candidates:
        picked = from_chapter(cid, finished)
        if picked is not None:
            return picked

    for ch in chapters:
        if not ch.is_read:
            return ch.id
    return chapters[0].id


def _manga_payload(
    settings: Settings, manga: ReaderManga, requested_work: int | None
) -> dict[str, Any]:
    work_id = requested_work if requested_work is not None else resolve_work_id(settings, manga.id)
    work_info = _work_summary(settings, work_id)
    progress = local_progress_for_manga(settings, manga.id)
    names = source_names(settings)
    cover = work_info["cover"] if work_info else f"/api/reader/manga/{manga.id}/thumbnail"
    return {
        "manga": {
            "id": manga.id,
            "title": manga.title,
            "author": manga.creators,
            "source_id": manga.source_id,
            "source_name": names.get(manga.source_id, manga.source_id),
            "in_library": manga.in_library,
            "initialized": manga.initialized,
            "cover": cover,
        },
        "work": work_info,
        "chapters": [_chapter_json(ch) for ch in manga.chapters],
        "resume_chapter_id": _pick_resume(manga.chapters, progress),
        "progress": progress,
        "alt_sources": alt_sources_for_work(
            settings, work_info["id"] if work_info else None, exclude_manga_id=manga.id
        ),
        "download_batch": settings.reader_download_batch,
        "batch_max": settings.reader_batch_max,
    }


def _rewrite_pages(raw_pages: Sequence[str]) -> list[str]:
    urls: list[str] = []
    for path in raw_pages:
        m = PAGE_PATH_RE.match(path)
        if m:
            mid, ch_idx, pg_idx = m.groups()
            urls.append(f"/api/reader/manga/{mid}/chapter/{ch_idx}/page/{pg_idx}")
    return urls


@router.get("/api/reader/manga/{manga_id}", response_model=None)
async def reader_manga(
    manga_id: int, service: ServiceDep, work: int | None = None
) -> dict[str, Any] | JSONResponse:
    try:
        manga = await service.client.manga_chapters(manga_id)
    except SuwayomiUnavailable as e:
        return _error(503, str(e))
    except (GraphQLError, MangaGone) as e:
        return _error(404, str(e))
    return _manga_payload(service.settings, manga, work)


@router.post("/api/reader/manga/{manga_id}/refresh", response_model=None)
async def reader_refresh(
    manga_id: int, service: ServiceDep, work: int | None = None
) -> dict[str, Any] | JSONResponse:
    try:
        current = await service.client.manga_chapters(manga_id)
        gate = service.executor.gate_for(current.source_id)
        async with gate.session() as session:
            await session.request(partial(service.client.fetch_chapters, manga_id))
        updated = await service.client.manga_chapters(manga_id)
    except BreakerOpen as e:
        return _error(503, f"源冷却中，请 {max(1, int(e.retry_in))} 秒后再试")
    except SuwayomiUnavailable as e:
        return _error(503, str(e))
    except (GraphQLError, MangaGone) as e:
        return _error(404, str(e))
    except SourceTimeout as e:
        return _error(504, str(e))
    except SourceFailure as e:
        return _error(502, str(e))
    return _manga_payload(service.settings, updated, work)


@router.post("/api/reader/chapter/{chapter_id}/pages", response_model=None)
async def reader_chapter_pages(
    chapter_id: int,
    service: ServiceDep,
    body: PagesRequest | None = None,
    work: int | None = None,
) -> dict[str, Any] | JSONResponse:
    try:
        source_id = await service.client.chapter_source(chapter_id)
        gate = service.executor.gate_for(source_id)
        async with gate.session() as session:
            fetched = await session.request(partial(service.client.fetch_chapter_pages, chapter_id))
        manga = await service.client.manga_chapters(fetched.chapter.manga_id)
    except BreakerOpen as e:
        return _error(503, f"源冷却中，请 {max(1, int(e.retry_in))} 秒后再试")
    except SuwayomiUnavailable as e:
        return _error(503, str(e))
    except (GraphQLError, MangaGone) as e:
        return _error(404, str(e))
    except SourceTimeout as e:
        return _error(504, str(e))
    except SourceFailure as e:
        return _error(502, str(e))

    idx = next((i for i, ch in enumerate(manga.chapters) if ch.id == fetched.chapter.id), None)
    prev_id = manga.chapters[idx - 1].id if idx is not None and idx > 0 else None
    next_id = (
        manga.chapters[idx + 1].id if idx is not None and idx + 1 < len(manga.chapters) else None
    )
    payload = _manga_payload(service.settings, manga, work)
    return {
        **payload,
        "chapter": _chapter_json(fetched.chapter),
        "pages": _rewrite_pages(fetched.pages),
        "prev_chapter_id": prev_id,
        "next_chapter_id": next_id,
    }


@router.get("/api/reader/manga/{manga_id}/chapter/{chapter_index}/page/{page_index}")
async def reader_page_image(
    manga_id: int, chapter_index: int, page_index: int, service: ServiceDep
) -> Response:
    if manga_id < 0 or chapter_index < 0 or page_index < 0:
        raise HTTPException(status_code=404)
    path = f"/api/v1/manga/{manga_id}/chapter/{chapter_index}/page/{page_index}"
    return await _proxy_image(service, path, timeout=service.settings.reader_page_timeout_s)


@router.get("/api/reader/manga/{manga_id}/thumbnail")
async def reader_thumbnail(manga_id: int, service: ServiceDep) -> Response:
    if manga_id < 0:
        raise HTTPException(status_code=404)
    return await _proxy_image(service, f"/api/v1/manga/{manga_id}/thumbnail", timeout=None)


async def _proxy_image(service: Service, path: str, *, timeout: float | None) -> Response:
    try:
        content, media_type = await service.client.fetch_image(path, timeout=timeout)
    except MangaGone:
        raise HTTPException(status_code=404) from None
    except SourceTimeout:
        raise HTTPException(status_code=504, detail="image timed out") from None
    except SuwayomiUnavailable:
        raise HTTPException(status_code=503, detail="Suwayomi unreachable") from None
    except SourceFailure as e:
        raise HTTPException(status_code=502, detail=str(e)) from None
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@router.put("/api/reader/chapter/{chapter_id}/progress", response_model=None)
async def reader_progress(
    chapter_id: int, body: ProgressRequest, service: ServiceDep
) -> dict[str, Any]:
    synced = True
    try:
        await service.client.update_chapter(
            chapter_id,
            last_page_read=body.page,
            is_read=body.is_read,
            is_bookmarked=body.is_bookmarked,
        )
    except (SuwayomiUnavailable, GraphQLError):
        synced = False
    saved = record_history(
        service.settings,
        manga_id=body.manga_id,
        chapter_id=chapter_id,
        page=body.page,
        page_count=body.page_count,
        is_read=body.is_read,
        work_id=body.work_id,
        source_id=body.source_id,
        title=body.title,
        chapter_name=body.chapter_name,
        chapter_number=body.chapter_number,
    )
    return {"ok": True, "synced": synced, "progress": saved}


@router.put("/api/reader/manga/{manga_id}/library", response_model=None)
async def reader_library_toggle(
    manga_id: int, body: LibraryToggleRequest, service: ServiceDep
) -> dict[str, Any] | JSONResponse:
    try:
        await service.client.set_in_library(manga_id, body.in_library)
    except SuwayomiUnavailable as e:
        return _error(503, str(e))
    except GraphQLError as e:
        return _error(404, str(e))
    return {"manga_id": manga_id, "in_library": body.in_library}


@router.get("/api/history")
async def api_history(service: ServiceDep) -> dict[str, Any]:
    items = await list_history(service.settings, service.client)
    return {"items": items}


@router.delete("/api/history/{manga_id}", status_code=204)
def api_history_delete(manga_id: int, service: ServiceDep) -> None:
    if manga_id <= 0:
        raise HTTPException(status_code=422, detail="invalid manga_id")
    dismiss_history(service.settings, manga_id)


@router.delete("/api/history", status_code=204)
def api_history_clear(service: ServiceDep) -> None:
    dismiss_history(service.settings, None)


@router.get("/api/updates", response_model=None)
async def api_updates(service: ServiceDep) -> dict[str, Any] | JSONResponse:
    try:
        items, status = await asyncio.gather(
            list_updates(service.settings, service.client),
            service.client.library_update_status(),
        )
    except SuwayomiUnavailable as e:
        return _error(503, str(e))
    except GraphQLError as e:
        return _error(502, str(e))
    return {"items": items, "status": _update_status_json(status)}


@router.post("/api/updates/refresh", response_model=None)
async def api_updates_refresh(service: ServiceDep) -> dict[str, Any] | JSONResponse:
    try:
        status = await service.client.trigger_library_update()
    except SuwayomiUnavailable as e:
        return _error(503, str(e))
    except GraphQLError as e:
        return _error(502, str(e))
    return {"status": _update_status_json(status)}


@router.get("/api/updates/status", response_model=None)
async def api_updates_status(service: ServiceDep) -> dict[str, Any] | JSONResponse:
    try:
        status = await service.client.library_update_status()
    except SuwayomiUnavailable as e:
        return _error(503, str(e))
    except GraphQLError as e:
        return _error(502, str(e))
    return {"status": _update_status_json(status)}


@router.put("/api/reader/chapters/batch", response_model=None)
async def reader_batch_chapters(
    body: BatchChaptersRequest, service: ServiceDep
) -> dict[str, Any] | JSONResponse:
    limit = service.settings.reader_batch_max
    if len(body.chapter_ids) > limit:
        return _error(422, f"send 1-{limit} chapter_ids")
    if any(cid <= 0 for cid in body.chapter_ids):
        return _error(422, "chapter_ids must be positive")
    if body.is_read is None and body.is_bookmarked is None:
        return _error(422, "nothing to update")
    try:
        await service.client.batch_update_chapters(
            body.chapter_ids, is_read=body.is_read, is_bookmarked=body.is_bookmarked
        )
    except SuwayomiUnavailable as e:
        return _error(503, str(e))
    except GraphQLError as e:
        return _error(502, str(e))
    return {"ok": True, "count": len(set(body.chapter_ids))}


@router.post("/api/reader/chapters/download", response_model=None)
async def reader_download_chapters(
    body: DownloadChaptersRequest, service: ServiceDep
) -> dict[str, Any] | JSONResponse:
    limit = max(service.settings.reader_download_max, service.settings.reader_download_batch)
    if len(body.chapter_ids) > limit:
        return _error(422, f"send 1-{limit} chapter_ids")
    if any(cid <= 0 for cid in body.chapter_ids):
        return _error(422, "chapter_ids must be positive")
    try:
        await service.client.enqueue_downloads(body.chapter_ids)
    except SuwayomiUnavailable as e:
        return _error(503, str(e))
    except GraphQLError as e:
        return _error(502, str(e))
    return {"ok": True, "queued": len(dict.fromkeys(body.chapter_ids))}


@router.post("/api/reader/search", response_model=None)
async def reader_source_search(
    body: SourceSearchRequest, service: ServiceDep
) -> dict[str, Any] | JSONResponse:
    query = body.query.strip()
    if not query:
        return _error(422, "query is empty")
    enabled = service.settings.enabled_sources
    if body.source_id:
        targets = [s for s in enabled if s.id == body.source_id]
        if not targets:
            return _error(404, "unknown source")
    else:
        targets = list(enabled)
    cap = service.settings.reader_search_limit

    async def ask(
        source_id: str, source_name: str
    ) -> tuple[list[dict[str, Any]], dict[str, str] | None]:
        gate = service.executor.gate_for(source_id)
        try:
            async with gate.session() as session:
                hits = await session.request(partial(service.client.search, source_id, query))
        except BreakerOpen as e:
            return [], {
                "source_id": source_id,
                "source_name": source_name,
                "error": f"冷却中（{max(1, int(e.retry_in))}s）",
            }
        except (SuwayomiUnavailable, SourceFailure, SourceTimeout) as e:
            return [], {"source_id": source_id, "source_name": source_name, "error": str(e)}
        return [
            {
                "source_id": source_id,
                "source_name": source_name,
                "manga_id": m.id,
                "title": m.title,
                "author": m.creators,
                "cover": f"/api/reader/manga/{m.id}/thumbnail",
            }
            for m in hits[:cap]
        ], None

    settled = await asyncio.gather(*(ask(s.id, s.name) for s in targets))
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for hits, err in settled:
        results.extend(hits)
        if err is not None:
            errors.append(err)
    return {"query": query, "results": results, "errors": errors}


@router.put("/api/reader/bind", response_model=None)
def reader_bind_source(
    body: BindSourceRequest, service: ServiceDep
) -> dict[str, Any] | JSONResponse:
    settings = service.settings
    known_sources = {s.id for s in settings.enabled_sources}
    if body.source_id not in known_sources:
        return _error(404, "unknown source")
    try:
        h = open_catalog(settings)
    except CatalogMissing as e:
        return _error(503, str(e))
    if h.con.execute("SELECT 1 FROM work WHERE id = ?", (body.work_id,)).fetchone() is None:
        return _error(404, "no such work")
    now = state.to_text(state.utc_now())
    with state.connect(settings) as con:
        con.execute(
            "INSERT OR REPLACE INTO availability"
            " (work_id, source_id, state, manga_id, title, author_match, checked_at, via)"
            " VALUES (?, ?, 'yes', ?, ?, 1, ?, 'manual')",
            (body.work_id, body.source_id, body.manga_id, body.title, now),
        )
    return {
        "ok": True,
        "work_id": body.work_id,
        "source_id": body.source_id,
        "manga_id": body.manga_id,
    }
