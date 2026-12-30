"""Async GraphQL and image client: the only code that talks to Suwayomi.

Searching is fetchSourceManga (Suwayomi caches what it returns; we never add to the library unless
the user asks). Details and reader calls fetch chapters/pages and sync reading progress. Category
writes happen only when organize "apply" runs. Image reads are restricted to manga thumbnails and
chapter page paths.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

GRAPHQL_PATH = "/api/graphql"
_FETCH_PREFIX = re.compile(r"^Exception while fetching data \([^)]*\) : ")
PAGE_PATH_RE = re.compile(r"\A/api/v1/manga/([0-9]+)/chapter/([0-9]+)/page/([0-9]+)\Z")
IMAGE_PATH_RE = re.compile(r"\A/api/v1/manga/[0-9]+/(?:thumbnail|chapter/[0-9]+/page/[0-9]+)\Z")
SAFE_IMAGE_TYPES = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/gif",
        "image/avif",
        "image/bmp",
        "image/jxl",
    }
)

_MANGA_FIELDS = "id title author artist sourceId"
_CHAPTER_FIELDS = (
    "id mangaId name chapterNumber sourceOrder uploadDate fetchedAt isRead lastPageRead lastReadAt"
    " pageCount isBookmarked isDownloaded scanlator"
)
_SEARCH = (
    "mutation Search($input: FetchSourceMangaInput!) {"
    f" fetchSourceManga(input: $input) {{ mangas {{ {_MANGA_FIELDS} }} }} }}"
)
_DETAILS = (
    "mutation Details($input: FetchMangaAndChaptersInput!) {"
    f" fetchMangaAndChapters(input: $input) {{ manga {{ {_MANGA_FIELDS} }} }} }}"
)
_MANGA_STATE = (
    "query MangaState($id: Int!) {"
    " manga(id: $id) { sourceId initialized chapters { totalCount } } }"
)
_CHAPTER_SOURCE = "query ChapterSource($id: Int!) { chapter(id: $id) { manga { sourceId } } }"
_MANGA_CHAPTERS = (
    "query MangaChapters($id: Int!) {"
    f" manga(id: $id) {{ {_MANGA_FIELDS} inLibrary initialized thumbnailUrl }}"
    " chapters(condition: {mangaId: $id}, orderBy: SOURCE_ORDER, orderByType: ASC) {"
    f" nodes {{ {_CHAPTER_FIELDS} }} }} }}"
)
_FETCH_CHAPTERS = (
    "mutation FetchChapters($input: FetchChaptersInput!) {"
    " fetchChapters(input: $input) { chapters { id } } }"
)
_FETCH_PAGES = (
    "mutation FetchChapterPages($input: FetchChapterPagesInput!) {"
    f" fetchChapterPages(input: $input) {{ chapter {{ {_CHAPTER_FIELDS} }} pages }} }}"
)
_UPDATE_CHAPTER = (
    "mutation UpdateChapter($input: UpdateChapterInput!) {"
    " updateChapter(input: $input) { chapter { id } } }"
)
_UPDATE_CHAPTERS = (
    "mutation UpdateChapters($input: UpdateChaptersInput!) {"
    " updateChapters(input: $input) { chapters { id } } }"
)
_ENQUEUE_DOWNLOADS = (
    "mutation EnqueueDownloads($input: EnqueueChapterDownloadsInput!) {"
    " enqueueChapterDownloads(input: $input) { downloadStatus { state } } }"
)
_UPDATE_MANGA = (
    "mutation UpdateManga($input: UpdateMangaInput!) {"
    " updateManga(input: $input) { manga { id inLibrary } } }"
)
_RECENT_CHAPTERS = (
    "query RecentChapters($first: Int!) {"
    ' chapters(orderBy: LAST_READ_AT, orderByType: DESC, filter: {lastReadAt: {greaterThan: "0"}},'
    f" first: $first) {{ nodes {{ {_CHAPTER_FIELDS}"
    " manga { id title sourceId thumbnailUrl inLibrary } } } }"
)
_LATEST_UPLOADS = (
    "query LatestUploads($ids: [Int!]!) { mangas(filter: {id: {in: $ids}}) {"
    " nodes { id sourceId latestUploadedChapter { uploadDate fetchedAt name } } } }"
)
_RECENT_UPDATES = (
    "query RecentUpdates($first: Int!) {"
    " chapters(filter: {inLibrary: {equalTo: true}}, orderBy: UPLOAD_DATE, orderByType: DESC,"
    f" first: $first) {{ nodes {{ {_CHAPTER_FIELDS}"
    " manga { id title sourceId thumbnailUrl inLibrary } } } }"
)
_UPDATE_STATUS_FIELDS = "jobsInfo { isRunning finishedJobs totalJobs }"
_TRIGGER_LIBRARY_UPDATE = (
    "mutation UpdateLibrary { updateLibrary(input: {})"
    f" {{ updateStatus {{ {_UPDATE_STATUS_FIELDS} }} }} }}"
)
_LIBRARY_UPDATE_STATUS = (
    f"query LibraryUpdateStatus {{ libraryUpdateStatus {{ {_UPDATE_STATUS_FIELDS} }} }}"
)
_LIBRARY = (
    "query Library { mangas(condition: {inLibrary: true}) { nodes {"
    " id title author artist sourceId unreadCount thumbnailUrl"
    " categories { nodes { id } }"
    " lastReadChapter { id name lastPageRead pageCount lastReadAt isRead } } } }"
)
_CATEGORIES = "query Categories { categories { nodes { id name } } }"
_CREATE_CATEGORY = (
    "mutation CreateCategory($input: CreateCategoryInput!) {"
    " createCategory(input: $input) { category { id name } } }"
)
_ADD_TO_CATEGORY = (
    "mutation AddToCategory($input: UpdateMangasCategoriesInput!) {"
    " updateMangasCategories(input: $input) { mangas { id } } }"
)
_SOURCE = "query Source($id: LongString!) { source(id: $id) { id } }"
_PING = "query Ping { aboutServer { version } }"


class SuwayomiError(Exception):
    """Base for everything this client raises."""


class SuwayomiUnavailable(SuwayomiError):
    """Suwayomi itself did not answer usefully (not running, refused, broken reply)."""


class GraphQLError(SuwayomiError):
    """Suwayomi answered a call that never reaches a source with an error."""


class SourceFailure(SuwayomiError):
    """A source behind Suwayomi failed; counts toward that source's breaker."""


class SourceTimeout(SourceFailure):
    """No answer from the source in time."""


class MangaGone(SuwayomiError):
    """The source still lists the entry in search, but its page is gone."""


@dataclass(frozen=True)
class SourceManga:
    id: int
    title: str
    author: str | None
    artist: str | None
    source_id: str

    @property
    def creators(self) -> str | None:
        names = [n for n in (self.author, self.artist) if n]
        return ", ".join(dict.fromkeys(names)) or None


@dataclass(frozen=True)
class MangaState:
    """What Suwayomi's own database holds about an entry."""

    source_id: str
    initialized: bool
    chapter_count: int


@dataclass(frozen=True)
class Chapter:
    id: int
    manga_id: int
    name: str
    chapter_number: float
    source_order: int
    upload_date: int
    is_read: bool
    last_page_read: int
    last_read_at: int
    page_count: int
    is_bookmarked: bool = False
    scanlator: str | None = None
    is_downloaded: bool = False
    fetched_at: int = 0


@dataclass(frozen=True)
class MangaUpload:
    manga_id: int
    source_id: str
    upload_date: int
    name: str
    fetched_at: int = 0


@dataclass(frozen=True)
class LibraryUpdateStatus:
    is_running: bool
    finished: int = 0
    total: int = 0


@dataclass(frozen=True)
class ReaderManga:
    id: int
    title: str
    author: str | None
    artist: str | None
    source_id: str
    in_library: bool
    initialized: bool
    thumbnail_url: str
    chapters: tuple[Chapter, ...]

    @property
    def creators(self) -> str | None:
        names = [n for n in (self.author, self.artist) if n]
        return ", ".join(dict.fromkeys(names)) or None


@dataclass(frozen=True)
class ChapterPages:
    chapter: Chapter
    pages: tuple[str, ...]


@dataclass(frozen=True)
class RecentRead:
    chapter: Chapter
    manga_id: int
    manga_title: str
    source_id: str
    in_library: bool
    thumbnail_url: str


@dataclass(frozen=True)
class LibraryManga:
    id: int
    title: str
    author: str | None
    artist: str | None
    source_id: str
    category_ids: tuple[int, ...]
    unread_count: int = 0
    thumbnail_url: str = ""
    last_read_chapter_id: int | None = None
    last_read_chapter_name: str = ""
    last_read_page: int = 0
    last_read_page_count: int = 0
    last_read_at: int = 0
    last_read_is_read: bool = False

    @property
    def creators(self) -> str | None:
        names = [n for n in (self.author, self.artist) if n]
        return ", ".join(dict.fromkeys(names)) or None


@dataclass(frozen=True)
class Category:
    id: int
    name: str


class SourceAPI(Protocol):
    """The calls that reach a manga site (search, details, chapter lists)."""

    async def search(self, source_id: str, query: str) -> list[SourceManga]: ...

    async def manga(self, manga_id: int) -> SourceManga: ...

    async def fetch_chapters(self, manga_id: int) -> int: ...


class SuwayomiAPI(SourceAPI, Protocol):
    """Everything the app asks of Suwayomi; tests substitute a fake."""

    async def library(self) -> list[LibraryManga]: ...

    async def categories(self) -> list[Category]: ...

    async def create_category(self, name: str) -> Category: ...

    async def add_to_category(self, category_id: int, manga_ids: Iterable[int]) -> None: ...

    async def manga_state(self, manga_id: int) -> MangaState: ...

    async def chapter_source(self, chapter_id: int) -> str: ...

    async def manga_chapters(self, manga_id: int) -> ReaderManga: ...

    async def fetch_chapter_pages(self, chapter_id: int) -> ChapterPages: ...

    async def update_chapter(
        self,
        chapter_id: int,
        *,
        last_page_read: int | None = None,
        is_read: bool | None = None,
        is_bookmarked: bool | None = None,
    ) -> None: ...

    async def batch_update_chapters(
        self,
        chapter_ids: Iterable[int],
        *,
        is_read: bool | None = None,
        is_bookmarked: bool | None = None,
    ) -> None: ...

    async def enqueue_downloads(self, chapter_ids: Iterable[int]) -> None: ...

    async def set_in_library(self, manga_id: int, in_library: bool) -> None: ...

    async def recent_chapters(self, limit: int = 50) -> list[RecentRead]: ...

    async def latest_uploads(self, manga_ids: Iterable[int]) -> list[MangaUpload]: ...

    async def recent_updates(self, limit: int = 100) -> list[RecentRead]: ...

    async def trigger_library_update(self) -> LibraryUpdateStatus: ...

    async def library_update_status(self) -> LibraryUpdateStatus: ...

    async def fetch_image(
        self, path: str, *, timeout: float | None = None
    ) -> tuple[bytes, str]: ...

    async def source_exists(self, source_id: str) -> bool: ...

    async def ping(self) -> str: ...

    async def aclose(self) -> None: ...


def _as_int(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = -1.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _chapter(d: dict[str, Any]) -> Chapter:
    return Chapter(
        id=int(d["id"]),
        manga_id=int(d["mangaId"]),
        name=str(d.get("name") or ""),
        chapter_number=_as_float(d.get("chapterNumber"), -1.0),
        source_order=_as_int(d.get("sourceOrder"), 0),
        upload_date=_as_int(d.get("uploadDate"), 0),
        is_read=bool(d.get("isRead")),
        last_page_read=_as_int(d.get("lastPageRead"), 0),
        last_read_at=_as_int(d.get("lastReadAt"), 0),
        page_count=_as_int(d.get("pageCount"), -1),
        is_bookmarked=bool(d.get("isBookmarked")),
        scanlator=d.get("scanlator") or None,
        is_downloaded=bool(d.get("isDownloaded")),
        fetched_at=_as_int(d.get("fetchedAt"), 0),
    )


def _update_status(d: dict[str, Any]) -> LibraryUpdateStatus:
    jobs = d.get("jobsInfo") or {}
    return LibraryUpdateStatus(
        is_running=bool(jobs.get("isRunning")),
        finished=_as_int(jobs.get("finishedJobs"), 0),
        total=_as_int(jobs.get("totalJobs"), 0),
    )


def _manga(d: dict[str, Any]) -> SourceManga:
    return SourceManga(
        id=int(d["id"]),
        title=d.get("title") or "",
        author=d.get("author") or None,
        artist=d.get("artist") or None,
        source_id=str(d.get("sourceId") or ""),
    )


def manga_url(base_url: str, manga_id: int) -> str:
    """Where Suwayomi's own web UI shows one entry."""
    return f"{base_url.rstrip('/')}/manga/{manga_id}"


def _first_line(message: str) -> str:
    line = (message.strip().splitlines() or [""])[0]
    return _FETCH_PREFIX.sub("", line).strip()


class SuwayomiClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float,
        source_timeout: float,
        empty_markers: Iterable[str] = (),
        dead_markers: Iterable[str] = (),
        no_chapters_markers: Iterable[str] = (),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._source_timeout = source_timeout
        self._empty = tuple(empty_markers)
        self._dead = tuple(dead_markers)
        self._no_chapters = tuple(no_chapters_markers)
        self._http = httpx.AsyncClient(base_url=self.base_url, timeout=timeout, transport=transport)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _call(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
        *,
        reaches_source: bool = False,
    ) -> dict[str, Any]:
        """POST one GraphQL request; returns `data`, raises GraphQLError on `errors`."""
        payload = {"query": query, "variables": variables or {}}
        kwargs: dict[str, Any] = {"json": payload}
        if reaches_source:
            kwargs["timeout"] = self._source_timeout
        try:
            response = await self._http.post(GRAPHQL_PATH, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise SuwayomiUnavailable(f"cannot connect to {self.base_url}") from e
        except httpx.TimeoutException as e:
            if reaches_source:
                raise SourceTimeout("timed out") from e
            raise SuwayomiUnavailable("Suwayomi timed out") from e
        except httpx.HTTPError as e:
            raise SuwayomiUnavailable(f"{type(e).__name__}: {e}") from e
        try:
            body = response.json()
        except ValueError as e:
            raise SuwayomiUnavailable(f"HTTP {response.status_code}, not JSON") from e
        if not isinstance(body, dict):
            raise SuwayomiUnavailable(f"HTTP {response.status_code}, unexpected reply")
        errors = body.get("errors")
        if errors:
            message = (
                errors[0].get("message", "") if isinstance(errors[0], dict) else str(errors[0])
            )
            raise GraphQLError(_first_line(str(message)) or "unknown error")
        data = body.get("data")
        if response.status_code >= 400 or not isinstance(data, dict):
            raise SuwayomiUnavailable(f"HTTP {response.status_code}")
        return data

    # ---- sources (each call reaches a manga site; the caller paces them)

    async def search(self, source_id: str, query: str) -> list[SourceManga]:
        """First page of a source's search results, in the source's order."""
        variables = {"input": {"source": source_id, "type": "SEARCH", "page": 1, "query": query}}
        try:
            data = await self._call(_SEARCH, variables, reaches_source=True)
        except GraphQLError as e:
            if any(marker in str(e) for marker in self._empty):
                return []
            raise SourceFailure(str(e)) from e
        return [_manga(m) for m in data["fetchSourceManga"]["mangas"]]

    async def manga(self, manga_id: int) -> SourceManga:
        """Fresh details of one entry (author, artist), with its chapter list: Suwayomi's web UI
        fetches chapters itself only for entries never fetched, so details alone open empty."""
        try:
            return await self._details(manga_id, chapters=True)
        except GraphQLError as e:
            if not self._no_chapters_listed(e):
                raise self._entry_error(e) from e
        try:  # the source lists the entry without chapters: ask for its details alone
            return await self._details(manga_id, chapters=False)
        except GraphQLError as e:
            raise self._entry_error(e) from e

    async def _details(self, manga_id: int, *, chapters: bool) -> SourceManga:
        variables = {"input": {"id": manga_id, "fetchManga": True, "fetchChapters": chapters}}
        data = await self._call(_DETAILS, variables, reaches_source=True)
        return _manga(data["fetchMangaAndChapters"]["manga"])

    async def fetch_chapters(self, manga_id: int) -> int:
        """Have Suwayomi fetch an entry's chapter list from its source; returns how many."""
        variables = {"input": {"mangaId": manga_id}}
        try:
            data = await self._call(_FETCH_CHAPTERS, variables, reaches_source=True)
        except GraphQLError as e:
            if self._no_chapters_listed(e):
                return 0
            raise self._entry_error(e) from e
        return len(data["fetchChapters"]["chapters"])

    def _entry_error(self, e: GraphQLError) -> SourceFailure | MangaGone:
        """A source's error about one entry: its page is gone, or the source failed."""
        if any(marker in str(e) for marker in self._dead):
            return MangaGone(str(e))
        return SourceFailure(str(e))

    def _no_chapters_listed(self, e: GraphQLError) -> bool:
        """The source says the entry has no chapters (Suwayomi reports that as an error)."""
        return any(marker in str(e) for marker in self._no_chapters)

    # ---- Suwayomi's own database (no source traffic)

    async def manga_state(self, manga_id: int) -> MangaState:
        """Whether Suwayomi has initialized an entry, and how many chapters it holds."""
        data = await self._call(_MANGA_STATE, {"id": manga_id})
        m = data.get("manga")
        if not isinstance(m, dict):
            raise MangaGone(f"manga {manga_id} not found")
        return MangaState(
            source_id=str(m["sourceId"]),
            initialized=bool(m["initialized"]),
            chapter_count=int(m["chapters"]["totalCount"]),
        )

    async def chapter_source(self, chapter_id: int) -> str:
        """Resolve a chapter's Suwayomi source id from Suwayomi's own database."""
        data = await self._call(_CHAPTER_SOURCE, {"id": chapter_id})
        ch = data.get("chapter")
        manga = ch.get("manga") if isinstance(ch, dict) else None
        if not isinstance(manga, dict) or not manga.get("sourceId"):
            raise MangaGone(f"chapter {chapter_id} not found")
        return str(manga["sourceId"])

    async def manga_chapters(self, manga_id: int) -> ReaderManga:
        """Manga metadata and cached chapter list from Suwayomi's own database."""
        data = await self._call(_MANGA_CHAPTERS, {"id": manga_id})
        m = data.get("manga")
        if not isinstance(m, dict):
            raise MangaGone(f"manga {manga_id} not found")
        chapters = tuple(_chapter(node) for node in data["chapters"]["nodes"])
        return ReaderManga(
            id=int(m["id"]),
            title=m.get("title") or "",
            author=m.get("author") or None,
            artist=m.get("artist") or None,
            source_id=str(m.get("sourceId") or ""),
            in_library=bool(m.get("inLibrary")),
            initialized=bool(m.get("initialized")),
            thumbnail_url=str(m.get("thumbnailUrl") or ""),
            chapters=chapters,
        )

    async def fetch_chapter_pages(self, chapter_id: int) -> ChapterPages:
        """Ask Suwayomi for a chapter's page paths (reaches the source on cache miss)."""
        variables = {"input": {"chapterId": chapter_id}}
        try:
            data = await self._call(_FETCH_PAGES, variables, reaches_source=True)
        except GraphQLError as e:
            raise self._entry_error(e) from e
        payload = data["fetchChapterPages"]
        pages = tuple(
            str(p)
            for p in payload.get("pages") or ()
            if isinstance(p, str) and PAGE_PATH_RE.match(p)
        )
        return ChapterPages(chapter=_chapter(payload["chapter"]), pages=pages)

    async def update_chapter(
        self,
        chapter_id: int,
        *,
        last_page_read: int | None = None,
        is_read: bool | None = None,
        is_bookmarked: bool | None = None,
    ) -> None:
        patch: dict[str, Any] = {}
        if last_page_read is not None:
            patch["lastPageRead"] = last_page_read
        if is_read is not None:
            patch["isRead"] = is_read
        if is_bookmarked is not None:
            patch["isBookmarked"] = is_bookmarked
        if patch:
            await self._call(_UPDATE_CHAPTER, {"input": {"id": chapter_id, "patch": patch}})

    async def batch_update_chapters(
        self,
        chapter_ids: Iterable[int],
        *,
        is_read: bool | None = None,
        is_bookmarked: bool | None = None,
    ) -> None:
        ids = sorted({int(cid) for cid in chapter_ids})
        patch: dict[str, Any] = {}
        if is_read is not None:
            patch["isRead"] = is_read
        if is_bookmarked is not None:
            patch["isBookmarked"] = is_bookmarked
        if ids and patch:
            await self._call(_UPDATE_CHAPTERS, {"input": {"ids": ids, "patch": patch}})

    async def enqueue_downloads(self, chapter_ids: Iterable[int]) -> None:
        ids = list(dict.fromkeys(int(cid) for cid in chapter_ids))
        if ids:
            await self._call(_ENQUEUE_DOWNLOADS, {"input": {"ids": ids}})

    async def set_in_library(self, manga_id: int, in_library: bool) -> None:
        await self._call(
            _UPDATE_MANGA, {"input": {"id": manga_id, "patch": {"inLibrary": in_library}}}
        )

    def _parse_recent(self, nodes: list[dict[str, Any]]) -> list[RecentRead]:
        out: list[RecentRead] = []
        for node in nodes:
            m = node.get("manga") or {}
            if not m or m.get("id") is None:
                continue
            out.append(
                RecentRead(
                    chapter=_chapter(node),
                    manga_id=int(m["id"]),
                    manga_title=str(m.get("title") or ""),
                    source_id=str(m.get("sourceId") or ""),
                    in_library=bool(m.get("inLibrary")),
                    thumbnail_url=str(m.get("thumbnailUrl") or ""),
                )
            )
        return out

    async def recent_chapters(self, limit: int = 50) -> list[RecentRead]:
        data = await self._call(_RECENT_CHAPTERS, {"first": limit})
        return self._parse_recent(data["chapters"]["nodes"])

    async def latest_uploads(self, manga_ids: Iterable[int]) -> list[MangaUpload]:
        """One cached chapter per mapped manga, including titles outside the library."""
        ids = list(manga_ids)
        if not ids:
            return []
        data = await self._call(_LATEST_UPLOADS, {"ids": ids})
        uploads = []
        try:
            for manga in data["mangas"]["nodes"]:
                chapter = manga.get("latestUploadedChapter") or {}
                uploaded = _as_int(chapter.get("uploadDate"))
                if uploaded > 0:
                    uploads.append(
                        MangaUpload(
                            int(manga["id"]),
                            str(manga["sourceId"]),
                            uploaded,
                            str(chapter.get("name") or ""),
                            _as_int(chapter.get("fetchedAt")),
                        )
                    )
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as e:
            raise SuwayomiUnavailable("invalid latest chapter reply") from e
        return uploads

    async def recent_updates(self, limit: int = 100) -> list[RecentRead]:
        data = await self._call(_RECENT_UPDATES, {"first": limit})
        return self._parse_recent(data["chapters"]["nodes"])

    async def trigger_library_update(self) -> LibraryUpdateStatus:
        data = await self._call(_TRIGGER_LIBRARY_UPDATE)
        return _update_status(data["updateLibrary"]["updateStatus"])

    async def library_update_status(self) -> LibraryUpdateStatus:
        data = await self._call(_LIBRARY_UPDATE_STATUS)
        return _update_status(data["libraryUpdateStatus"])

    async def fetch_image(self, path: str, *, timeout: float | None = None) -> tuple[bytes, str]:
        """Fetch one manga thumbnail or chapter page raster image from Suwayomi."""
        if not IMAGE_PATH_RE.fullmatch(path):
            raise ValueError(f"unsupported Suwayomi image path: {path}")
        try:
            response = await self._http.get(path, timeout=timeout or self._source_timeout)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise SuwayomiUnavailable(f"cannot connect to {self.base_url}") from e
        except httpx.TimeoutException as e:
            raise SourceTimeout("image timed out") from e
        except httpx.HTTPError as e:
            raise SuwayomiUnavailable(f"{type(e).__name__}: {e}") from e
        if response.status_code == 404:
            raise MangaGone("image not found")
        if response.status_code != 200:
            raise SourceFailure(f"HTTP {response.status_code}")
        ctype = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype == "image/jpg":
            ctype = "image/jpeg"
        if ctype not in SAFE_IMAGE_TYPES:
            raise SourceFailure(f"unsupported image type: {ctype or 'none'}")
        head = response.content[:32].lstrip()
        if not head or head.startswith(b"<"):
            raise SourceFailure("invalid raster image payload")
        return response.content, ctype

    async def library(self) -> list[LibraryManga]:
        data = await self._call(_LIBRARY)
        out: list[LibraryManga] = []
        for m in data["mangas"]["nodes"]:
            last = m.get("lastReadChapter") or {}
            out.append(
                LibraryManga(
                    id=int(m["id"]),
                    title=m.get("title") or "",
                    author=m.get("author") or None,
                    artist=m.get("artist") or None,
                    source_id=str(m.get("sourceId") or ""),
                    category_ids=tuple(int(c["id"]) for c in m["categories"]["nodes"]),
                    unread_count=_as_int(m.get("unreadCount"), 0),
                    thumbnail_url=str(m.get("thumbnailUrl") or ""),
                    last_read_chapter_id=_as_int(last.get("id"))
                    if last.get("id") is not None
                    else None,
                    last_read_chapter_name=str(last.get("name") or ""),
                    last_read_page=_as_int(last.get("lastPageRead"), 0),
                    last_read_page_count=_as_int(last.get("pageCount"), 0),
                    last_read_at=_as_int(last.get("lastReadAt"), 0),
                    last_read_is_read=bool(last.get("isRead")),
                )
            )
        return out

    async def categories(self) -> list[Category]:
        data = await self._call(_CATEGORIES)
        return [Category(int(c["id"]), c["name"]) for c in data["categories"]["nodes"]]

    async def create_category(self, name: str) -> Category:
        data = await self._call(_CREATE_CATEGORY, {"input": {"name": name}})
        c = data["createCategory"]["category"]
        return Category(int(c["id"]), c["name"])

    async def add_to_category(self, category_id: int, manga_ids: Iterable[int]) -> None:
        """Add entries to a category, keeping every category they already have."""
        ids = sorted(set(manga_ids))
        if ids:
            patch = {"addToCategories": [category_id]}
            await self._call(_ADD_TO_CATEGORY, {"input": {"ids": ids, "patch": patch}})

    async def source_exists(self, source_id: str) -> bool:
        try:
            await self._call(_SOURCE, {"id": source_id})
        except GraphQLError:
            return False
        return True

    async def ping(self) -> str:
        """Suwayomi's version; raises SuwayomiUnavailable when it is not answering."""
        data = await self._call(_PING)
        return str(data["aboutServer"]["version"])
