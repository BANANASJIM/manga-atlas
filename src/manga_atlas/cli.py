"""Command line: build / serve / warm / refresh-rankings."""

from __future__ import annotations

import argparse

from manga_atlas.build import add_arguments as add_build_arguments
from manga_atlas.config import load


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="manga-atlas")
    sub = parser.add_subparsers(dest="cmd", required=True)
    build = sub.add_parser("build", help="download the latest Bangumi archive and rebuild atlas.db")
    add_build_arguments(build)
    sub.add_parser("serve", help="serve the web UI")
    warm = sub.add_parser("warm", help="pre-check popular works through the running app")
    warm.add_argument("--top", type=int, default=200)
    refresh = sub.add_parser(
        "refresh-rankings",
        help="refresh annual, community, indie, weekly and X rankings",
    )
    refresh.add_argument(
        "--only",
        choices=("x", "oricon", "comic-days", "community", "annual", "indie"),
        help="refresh just one source",
    )
    args = parser.parse_args(argv)
    settings = load()

    if args.cmd == "refresh-rankings":
        from manga_atlas.query.ranking_refresh import refresh_rankings

        return refresh_rankings(settings, args.only)
    if args.cmd == "serve":
        import uvicorn

        from manga_atlas.web.app import create_app

        uvicorn.run(
            create_app(settings),
            host=settings.host,
            port=settings.port,
            ssl_certfile=str(settings.ssl_certfile) if settings.ssl_certfile else None,
            ssl_keyfile=str(settings.ssl_keyfile) if settings.ssl_keyfile else None,
        )
        return 0
    if args.cmd == "build":
        from manga_atlas.build import run

        return run(settings, dump=args.dump, force=args.force)
    from manga_atlas.availability import warm as run_warm

    return run_warm(settings, top=args.top)
