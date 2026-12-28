"""HTTP routes: built-in manga reader, scoped Suwayomi image proxy and reading history."""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from manga_atlas.availability.executor import BreakerOpen
from manga_atlas.availability.service import Service, get_service
from manga_atlas.config import Settings
from manga_atlas.query.db import CatalogMissing, open_catalog
from manga_atlas.query.search import favorite_ids
from manga_atlas.reader.history import (
    dismiss_history,
    epoch_to_iso,
    list_history,
    local_progress_for_manga,
    record_history,
    resolve_work_id,
    source_names,
)
from manga_atlas.suwayomi import (
    PAGE_PATH_RE,
    Chapter,
    GraphQLError,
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
        "scanlator": ch.scanlator,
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
        if not finished:
            return cid
        return chapters[idx + 1].id if idx + 1 < len(chapters) else cid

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
