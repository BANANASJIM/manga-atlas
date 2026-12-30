"""App factory: request guards, API routers and the static UI."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from ipaddress import ip_address
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope

from manga_atlas.availability.api import router as availability_router
from manga_atlas.config import Settings, load
from manga_atlas.favorites.api import router as favorites_router
from manga_atlas.library.api import router as library_router
from manga_atlas.query.api import router as query_router
from manga_atlas.reader.api import router as reader_router

STATIC_DIR = Path(__file__).parent / "static"
WRITE_HEADER = "x-atlas"
SAFE_METHODS = frozenset({"GET", "HEAD"})
API_PREFIX = "/api/"
DATA_PREFIXES = (API_PREFIX, "/cover/")  # not pages; a cover may be fetched from Bangumi


class _NoCacheStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        res = await super().get_response(path, scope)
        res.headers.setdefault("Cache-Control", "no-cache")
        return res


def _static_version(directory: Path) -> str:
    latest = 0
    for item in directory.rglob("*"):
        if item.is_file():
            latest = max(latest, item.stat().st_mtime_ns)
    return format(latest // 1_000_000, "x")


def _page_navigation(request: Request) -> bool:
    """The user following a link from another site to a UI page (a click, not a script)."""
    headers = request.headers
    return (
        headers.get("sec-fetch-mode") == "navigate"
        and headers.get("sec-fetch-dest", "document") == "document"
        and headers.get("sec-fetch-user") == "?1"
        and not request.url.path.startswith(DATA_PREFIXES)
    )


def _bare_ipv6(host: str) -> bool:
    try:
        return ip_address(host).version == 6
    except ValueError:
        return False


def _format_host_port(host: str, port: int) -> str:
    bare = host.strip("[]")
    return f"[{bare}]:{port}" if _bare_ipv6(bare) else f"{bare}:{port}"


def _has_port(host: str) -> bool:
    if host.startswith("["):
        return "]:" in host
    if _bare_ipv6(host):
        return False
    return ":" in host


def _allowed_hosts(settings: Settings) -> set[str]:
    default_port = settings.port in (80, 443)
    hosts = {f"127.0.0.1:{settings.port}", f"localhost:{settings.port}"}
    if default_port:
        hosts.update({"127.0.0.1", "localhost"})
    if settings.host not in ("0.0.0.0", "::", ""):
        h = settings.host.strip().lower()
        hosts.add(_format_host_port(h, settings.port))
        if default_port:
            hosts.add(f"[{h}]" if _bare_ipv6(h) else h)
    for raw in settings.allowed_hosts:
        entry = raw.strip().lower()
        if not entry:
            continue
        if _has_port(entry):
            hosts.add(entry)
        else:
            bare = entry.strip("[]")
            hosts.add(f"[{bare}]" if _bare_ipv6(bare) else bare)
            hosts.add(_format_host_port(bare, settings.port))
    return hosts


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load()
    app = FastAPI(title="MangaAtlas", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    allowed_hosts = _allowed_hosts(settings)

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Host check blocks DNS rebinding; the custom header forces a CORS preflight,
        # which we never answer, so other sites cannot trigger writes.
        if (request.headers.get("host") or "").lower() not in allowed_hosts:
            return JSONResponse({"error": "bad host"}, status_code=421)
        # Other sites may offer links to pages, but not embed, fetch or redirect: an <img> of
        # /cover/ would fetch from Bangumi on their behalf, a scripted redirect to a work page
        # would start a check.
        if request.headers.get("sec-fetch-site") == "cross-site" and not _page_navigation(request):
            return JSONResponse({"error": "cross-site request"}, status_code=403)
        if request.method not in SAFE_METHODS and request.headers.get(WRITE_HEADER) != "1":
            return JSONResponse({"error": "missing X-Atlas header"}, status_code=403)
        return await call_next(request)

    app.include_router(query_router)
    app.include_router(availability_router)
    app.include_router(library_router)
    app.include_router(favorites_router)
    app.include_router(reader_router)

    if STATIC_DIR.is_dir():
        static_files = _NoCacheStaticFiles(directory=STATIC_DIR)

        @app.api_route(
            "/static/v/{ver}/{asset:path}",
            methods=["GET", "HEAD"],
            include_in_schema=False,
        )
        async def versioned_static(ver: str, asset: str, request: Request) -> Response:
            return await static_files.get_response(asset, request.scope)

        app.mount("/static", static_files, name="static")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> Response:
        index = STATIC_DIR / "index.html"
        if f"/{path}".startswith(API_PREFIX) or not index.exists():
            raise HTTPException(status_code=404)
        ver = _static_version(STATIC_DIR)
        html = (
            index.read_text("utf-8")
            .replace('href="/static/app.css"', f'href="/static/v/{ver}/app.css"', 1)
            .replace('src="/static/js/main.js"', f'src="/static/v/{ver}/js/main.js"', 1)
        )
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    return app
