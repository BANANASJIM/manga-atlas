"""Fake MangaAtlas backend for browser tests.

Answers with the same shapes as the real API (query/, availability/, library/, favorites/) over
fixture JSON plus generated filler works, and serves the real static UI the way web/app.py does.
"""

from __future__ import annotations

import asyncio
import json
import random
import threading
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field, replace
from html import escape
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles

from manga_atlas.build.schema import CREATOR_ROLES, ROLE_LABELS, TagSource
from manga_atlas.config import Settings
from manga_atlas.library.organize import clean_tags
from manga_atlas.suwayomi import manga_url
from manga_atlas.text import norm
from manga_atlas.web.app import STATIC_DIR, WRITE_HEADER

FIXTURE = Path(__file__).parent / "fixtures" / "catalog.json"
_DEFAULTS = Settings()  # what the real server is set to, unless its config says otherwise
MIN_VOTES = _DEFAULTS.tag_min_votes  # user tags below this are ignored, as in the real catalogue
OFFICIAL_VOTES = 9999
CREATOR_LABELS = frozenset(ROLE_LABELS[r] for r in CREATOR_ROLES)  # the roles that make a creator
RANK = {"yes": 3, "maybe": 2, "no": 1}
READABLE = frozenset({"yes", "maybe"})
SUWAYOMI_PATH = "/suwayomi"  # stands in for the real Suwayomi so "read" tabs load
SUGGEST_LIMIT = 6
HEADER_RELATED = 12
HEADER_AUTHORS = 8
ROW_AUTHORS = _DEFAULTS.item_authors_max  # what a result row carries
ROW_TAGS = _DEFAULTS.item_tags_max
ROW_SUMMARY_CHARS = _DEFAULTS.item_summary_chars
ROLE_CODE = {label: int(role) for role, label in ROLE_LABELS.items()}

# Generated works so the home page needs a second page.
FILLER = 70
CHAPTER_UPDATES = {101: "2026-09-10T12:00:00Z", 102: "2026-10-08T12:00:00Z"}
BOARDS = [
    ("consensus", "多榜入选", "combined"),
    ("discoveries", "独立站挖宝", "combined"),
    ("indie-shelf", "书店通信", "indie"),
    ("books", "日本书店员推荐漫画 2026", "ranking"),
    ("readers", "读者票选 2026", "ranking"),
    ("prize", "年度漫画大赏", "awards"),
    ("posts", "推特热门", "social"),
    ("picks", "编辑部选书", "picks"),
    ("recent", "近年佳作", "dynamic"),
    ("acclaimed", "综合口碑", "dynamic"),
]
FILLER_ID = 1001
FILLER_PERSON = 501
FILLER_HEAD = "星海月风夜花雪梦光雨"
FILLER_TAIL = ("之歌", "物语", "旅人", "回廊", "日和", "彼方", "少女", "骑士", "图书馆", "约定")
FILLER_AUTHORS = ("作者甲", "作者乙", "作者丙", "作者丁", "作者戊")
FILLER_TAGS = ("日常", "搞笑", "热血", "奇幻", "恋爱", "悬疑", "科幻", "治愈")
STATUSES = ("连载中", "已完结", "停载")
AUTHOR_MATCH = {"yes": True, "maybe": None, "no": False}  # unless a check spec says otherwise

COVER_COLORS = (
    ("#3a5c9e", "#a9bde4"),
    ("#9e3a4f", "#e6aab7"),
    ("#2f7a57", "#a6d9bd"),
    ("#8a6a1f", "#e8d396"),
    ("#5d3a9e", "#c0ace8"),
    ("#1f6f8a", "#9dd3e3"),
)

Work = dict[str, Any]


@dataclass
class Catalog:
    sources: list[dict[str, str]]
    tags: dict[str, dict[str, Any]]
    people: dict[int, str]
    works: dict[int, Work]
    built_at: str
    total_works: int
    aliases: dict[str, str] = field(default_factory=dict)  # folded spelling -> tag name
    library: dict[str, Any] = field(default_factory=dict)  # the fixture's Suwayomi library


@dataclass
class Shelf:
    """The Suwayomi library: each entry with the work it maps to (or None) and its categories."""

    entries: list[dict[str, Any]] = field(default_factory=list)
    categories: dict[int, str] = field(default_factory=dict)  # id -> name

    @classmethod
    def load(cls, raw: Mapping[str, Any]) -> Shelf:
        return cls(
            [e | {"categories": list(e["categories"])} for e in raw.get("entries", [])],
            {c["id"]: c["name"] for c in raw.get("categories", [])},
        )


def _filler(i: int) -> Work:
    return {
        "id": FILLER_ID + i,
        "title": FILLER_HEAD[i % len(FILLER_HEAD)] + FILLER_TAIL[i // len(FILLER_HEAD)],
        "name": "",
        "aliases": [],
        "year": 1990 + i % 33,
        "status": STATUSES[i % len(STATUSES)],
        "region": "日本",
        "score": round(6 + (i * 7 % 15) / 10, 1),
        "votes": 50 + i,
        "rank": None,
        "heat": 1000 - i,
        "vols": 1 + i % 9,
        "people": [[FILLER_PERSON + i % len(FILLER_AUTHORS), "作者"]],
        "official": [FILLER_TAGS[i % len(FILLER_TAGS)]],
        "user": {FILLER_TAGS[(i + 3) % len(FILLER_TAGS)]: 2 + i % 7},
        "summary": "",
        "cover": False,
    }


def load_catalog(path: Path = FIXTURE) -> Catalog:
    raw = json.loads(path.read_text("utf-8"))
    people = {p["id"]: p["name"] for p in raw["people"]}
    people.update({FILLER_PERSON + k: name for k, name in enumerate(FILLER_AUTHORS)})
    works = {w["id"]: w for w in raw["works"]}
    for i in range(FILLER):
        w = _filler(i)
        works[w["id"]] = w
    tags = {
        t["name"]: {"id": t["id"], "grp": t["grp"], "official": t["official"]} for t in raw["tags"]
    }
    return Catalog(
        raw["sources"],
        tags,
        people,
        works,
        raw["built_at"],
        raw["catalog_works"],
        raw.get("aliases", {}),
        raw.get("library", {}),
    )


@dataclass(frozen=True)
class Params:
    q: str = ""
    t: tuple[str, ...] = ()
    x: tuple[str, ...] = ()
    a: int | None = None
    year_lo: int | None = None
    year_hi: int | None = None
    st: str = ""
    region: str = ""
    min_score: float = 0.0
    read: bool = False
    fav: bool = False
    sort: str = "rank"
    seed: int | None = None
    offset: int = 0
    limit: int = 48

    @classmethod
    def parse(cls, qp: Mapping[str, str]) -> Params:
        def split(key: str) -> tuple[str, ...]:
            return tuple(v for v in (qp.get(key) or "").split(",") if v)

        lo, _, hi = (qp.get("y") or "").partition("-")
        return cls(
            q=(qp.get("q") or "").strip(),
            t=split("t"),
            x=split("x"),
            a=int(qp["a"]) if qp.get("a") else None,
            year_lo=int(lo) if lo else None,
            year_hi=int(hi) if hi else None,
            st=qp.get("st") or "",
            region=qp.get("region") or "",
            min_score=float(qp.get("min") or 0),
            read=qp.get("read") == "1",
            fav=qp.get("fav") == "1",
            sort=qp.get("sort") or "rank",
            seed=int(qp["seed"]) if qp.get("seed") else None,
            offset=int(qp.get("offset") or 0),
            limit=int(qp.get("limit") or 48),
        )


@dataclass
class Fake:
    catalog: Catalog
    suwayomi_up: bool = True
    step_s: float = 0.05  # delay before each NDJSON line
    status_delay_s: float = 0.0
    search_delay_s: float = 0.0  # before /api/search answers
    updates_available: bool = True
    search_max: int = 200  # longest page /api/search returns, as config.py's search_max_limit
    fail_checks: bool = False  # the check stream itself fails (500)
    check_batch_max: int = 100  # works per /api/check, as config.py's check_batch_max
    advertise_limit: bool = True  # /api/status tells check_batch_max
    checked: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    checks: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    batches: list[list[int]] = field(default_factory=list)
    searches: list[Params] = field(default_factory=list)  # as asked, before the cap
    reads: list[int] = field(default_factory=list)  # entries /api/read sent the reader to
    shelf: Shelf = field(default_factory=Shelf)
    organize_delay_s: float = 0.0  # before /api/organize answers
    organizes: list[dict[str, Any]] = field(default_factory=list)  # /api/organize bodies, as sent
    favorites: dict[int, int] = field(default_factory=dict)  # work id -> when added (a counter)
    favorite_statuses: dict[int, str] = field(
        default_factory=dict
    )  # work id -> reading/plan/done/hold
    fail_favorites: bool = False  # adding or removing a favorite fails (500)
    history: dict[int, dict[str, Any]] = field(default_factory=dict)  # manga_id -> progress entry
    in_library: set[int] = field(default_factory=set)
    chapter_state: dict[int, dict[str, Any]] = field(default_factory=dict)  # chapter_id -> state
    progress_writes: list[dict[str, Any]] = field(default_factory=list)
    downloads: list[list[int]] = field(default_factory=list)
    update_refreshes: int = 0
    update_polls: list[dict[str, Any]] = field(default_factory=list)
    uninit_mangas: set[int] = field(default_factory=set)

    def reset(self) -> None:
        self.suwayomi_up = True
        self.step_s = 0.05
        self.status_delay_s = 0.0
        self.search_delay_s = 0.0
        self.updates_available = True
        self.search_max = Fake.search_max
        self.check_batch_max = Fake.check_batch_max
        self.advertise_limit = True
        self.fail_checks = False
        self.checks.clear()
        self.batches.clear()
        self.searches.clear()
        self.reads.clear()
        self.shelf = Shelf.load(self.catalog.library)
        self.organize_delay_s = 0.0
        self.organizes.clear()
        self.favorites.clear()
        self.favorite_statuses.clear()
        self.fail_favorites = False
        self.history.clear()
        self.in_library = {int(e["manga_id"]) for e in self.shelf.entries}
        self.chapter_state.clear()
        self.progress_writes.clear()
        self.downloads.clear()
        self.update_refreshes = 0
        self.update_polls.clear()
        self.uninit_mangas.clear()
        self.checked = {  # "stale": cached past the TTL, as the real API marks it fresh:false
            wid: [r | {"fresh": False} if w.get("stale") else r for r in self.outcome(w)]
            for wid, w in self.catalog.works.items()
            if w.get("precheck")
        }

    # ---- catalogue ----

    def tags_of(self, w: Work) -> dict[str, tuple[int, bool]]:
        out = {name: (votes, False) for name, votes in w["user"].items() if votes >= MIN_VOTES}
        out.update({name: (OFFICIAL_VOTES, True) for name in w["official"]})
        for page in source_pages(w).values():  # other sources' tags count without votes
            for name in page["tags"]:
                out.setdefault(name, (w["user"].get(name, 0), False))
        return out

    def sources_of(self, w: Work, name: str) -> list[str]:
        """Where the work's tag comes from, as the work API names the sources."""
        out = []
        if name in w["official"] or w["user"].get(name, 0) > 0:
            out.append(TagSource.BANGUMI.key)
        out += [key for key, page in source_pages(w).items() if name in page["tags"]]
        return out

    def authors_of(self, w: Work) -> list[int]:
        return [pid for pid, role in w["people"] if role in CREATOR_LABELS]

    def outcome(self, w: Work) -> list[dict[str, Any]]:
        """One check line per source from the spec [state, manga_id?, title?, author_match?]."""
        spec = w.get("check") or []
        rows = []
        for i, source in enumerate(self.catalog.sources):
            state, *rest = spec[i] if i < len(spec) else ["no"]
            row: dict[str, Any] = {"source": source["id"], "state": state}
            if rest:
                author = rest[2] if len(rest) > 2 else AUTHOR_MATCH[state]
                row.update(manga_id=rest[0], title=rest[1], author_match=author)
            rows.append(row)
        return rows

    def readable(self, wid: int) -> str:
        rows = self.checked.get(wid)
        if rows is None:
            return "unknown"
        states = [r["state"] for r in rows if r["state"] in RANK and r.get("fresh", True)]
        return max(states, key=RANK.__getitem__) if states else "unknown"

    def text_hit(self, w: Work, q: str) -> bool:
        names = [
            w["title"],
            w["name"],
            *w["aliases"],
            *(self.catalog.people[p] for p, _ in w["people"]),
        ]
        return any(q.lower() in n.lower() for n in names if n)

    def matches(self, w: Work, p: Params, ignore_x: str | None = None) -> bool:
        tags = self.tags_of(w)
        year = w["year"]
        checks = (
            not p.q or self.text_hit(w, p.q),
            all(t in tags for t in p.t),
            not any(t in tags for t in p.x if t != ignore_x),
            p.a is None or p.a in {pid for pid, _ in w["people"]},
            p.year_lo is None or (year is not None and year >= p.year_lo),
            p.year_hi is None or (year is not None and year <= p.year_hi),
            not p.st or w["status"] == p.st,
            not p.region or w["region"] == p.region,
            (w["score"] or 0) >= p.min_score,
            not p.read or self.readable(w["id"]) in READABLE,
            not p.fav or w["id"] in self.favorites,
        )
        return all(checks)

    def sort_key(self, p: Params) -> Callable[[Work], Any]:
        def rel(w: Work) -> int:
            title = w["title"].lower()
            q = p.q.lower()
            return 0 if title == q else 1 if title.startswith(q) else 2

        seed = (p.seed & 2147483647) or 1 if p.seed is not None else 1

        def shuffled(w: Work) -> tuple[int, int]:
            mixed = (((w["id"] + seed) & 2147483647) * 2654435761) & 2147483647
            return (mixed * 1597334677) & 2147483647, w["id"]

        keys: dict[str, Callable[[Work], Any]] = {
            "heat": lambda w: -w["heat"],
            "score": lambda w: -(w["score"] or 0),
            "date": lambda w: -(w["year"] or 0),
            "updated": lambda w: (-self.updated_at(w["id"]), w["id"]),
            "rel": lambda w: (rel(w), -w["heat"]),
            # the latest favorite first, then the other works by heat
            "fav": lambda w: (-self.favorites.get(w["id"], 0), -w["heat"]),
            "random": shuffled,
        }
        return keys.get(p.sort, lambda w: (w["rank"] is None, w["rank"] or 0, -w["heat"]))

    def updated_at(self, wid: int) -> int:
        if not self.updates_available or wid not in CHAPTER_UPDATES:
            return 0
        return int(CHAPTER_UPDATES[wid][:10].replace("-", ""))

    def item(self, w: Work) -> dict[str, Any]:
        return {
            "id": w["id"],
            "title": w["title"],
            "name": w["name"],
            "name_cn": w["title"],
            "year": w["year"],
            "status": w["status"],
            "region": w["region"],
            "region_inferred": w.get("region_inferred", False),
            "score": w["score"],
            "votes": w["votes"],
            "rank": w["rank"],
            "collects": w["heat"],
            "vols": w["vols"],
            "cover": f"/cover/{w['id']}",
            "readable": self.readable(w["id"]),
            "favorite": w["id"] in self.favorites,
        }

    def group_of(self, name: str) -> str:
        return str(self.catalog.tags.get(name, {}).get("grp", "tag"))

    def by_tag(self, tag: tuple[str, tuple[int, bool]]) -> tuple[bool, int, int]:
        """Official tags first, then by votes, ties by tag id."""
        name, (votes, official) = tag
        return not official, -votes, int(self.catalog.tags[name]["id"])

    def result(self, w: Work) -> dict[str, Any]:
        """A search result: the item plus what a list row shows, ordered and cut as the server
        does (query/search.py)."""
        creators = sorted((p for p in w["people"] if p[1] in CREATOR_LABELS), key=_by_credit)
        people = {pid: {"id": pid, "name": self.catalog.people[pid]} for pid, _ in creators}
        ranked = sorted(self.tags_of(w).items(), key=self.by_tag)
        return self.item(w) | {
            "authors": list(people.values())[:ROW_AUTHORS],
            "tags": [{"name": n, "grp": self.group_of(n)} for n, _ in ranked[:ROW_TAGS]],
            "summary": w["summary"][:ROW_SUMMARY_CHARS],
        }

    def tag_entry(self, name: str, n: int) -> dict[str, Any]:
        return {"name": name, "grp": self.group_of(name), "n": n}

    def canon(self, spelling: str) -> str:
        """The tag a spelling stands for: the real catalogue folds case, script and synonyms."""
        return self.catalog.aliases.get(spelling.casefold(), spelling)

    def fold(self, spellings: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.canon(s) for s in spellings))

    def named_people(self, p: Params) -> list[dict[str, Any]]:
        """The person the results are limited to, with the role they hold in most of their works
        (the lower code on a tie)."""
        works = self.catalog.works.values()
        held = Counter(role for w in works for pid, role in w["people"] if pid == p.a)
        if p.a is None or p.a not in self.catalog.people or not held:
            return []
        role = max(held, key=lambda r: (held[r], -ROLE_CODE[r]))
        name = self.catalog.people[p.a]
        return [{"id": p.a, "name": name, "role": role, "creator": role in CREATOR_LABELS}]

    def facets(self, hits: list[Work], p: Params, asked: Params) -> dict[str, Any]:
        """`p` names tags as the catalogue knows them, `asked` as the page spelled them."""
        chosen = {*p.t, *p.x}  # selected tags are not listed, as in the real API
        counts = Counter(name for w in hits for name in self.tags_of(w) if name not in chosen)
        removed = {  # how many works each exclusion removes on its own
            name: sum(
                1
                for w in self.catalog.works.values()
                if name in self.tags_of(w) and self.matches(w, p, ignore_x=name)
            )
            for name in p.x
        }

        def values(key: str) -> list[dict[str, Any]]:
            return [
                {"name": k, "n": n}
                for k, n in Counter(w[key] for w in hits if w[key]).most_common()
            ]

        return {
            "tags": [self.tag_entry(name, n) for name, n in counts.most_common()],
            "region": values("region"),
            "status": values("status"),
            "included": [
                {"query": s, "name": self.canon(s), "grp": self.group_of(self.canon(s))}
                for s in dict.fromkeys(asked.t)
                if self.canon(s) in self.catalog.tags
            ],
            "excluded": [
                {"query": s, **self.tag_entry(self.canon(s), removed[self.canon(s)])}
                for s in dict.fromkeys(asked.x)
                if self.canon(s) in self.catalog.tags
            ],
            "people": self.named_people(p),
        }

    def tag_header(self, name: str) -> dict[str, Any]:
        works = [w for w in self.catalog.works.values() if name in self.tags_of(w)]
        related = Counter(t for w in works for t in self.tags_of(w) if t != name)
        authors = Counter(pid for w in works for pid in self.authors_of(w))
        return {
            "tag": self.tag_entry(name, len(works)),
            "related": [self.tag_entry(t, n) for t, n in related.most_common(HEADER_RELATED)],
            "people": [
                {"id": pid, "name": self.catalog.people[pid], "name_cn": "", "n": n}
                for pid, n in authors.most_common(HEADER_AUTHORS)
            ],
        }

    def search(self, asked: Params) -> dict[str, Any]:
        seed = (
            (asked.seed & 2147483647) or 1
            if asked.seed is not None
            else random.randint(1, 2147483647)
        )
        p = replace(
            asked,
            t=self.fold(asked.t),
            x=self.fold(asked.x),
            seed=seed if asked.sort == "random" else asked.seed,
        )
        hits = sorted(
            (w for w in self.catalog.works.values() if self.matches(w, p)), key=self.sort_key(p)
        )
        out: dict[str, Any] = {
            "total": len(hits),
            "items": [self.result(w) for w in hits[p.offset : p.offset + p.limit]],
            "facets": self.facets(hits, p, asked),
        }
        if p.sort == "random":
            out["seed"] = p.seed
        if len(p.t) == 1 and not p.q:
            out["tag_header"] = self.tag_header(p.t[0])
        if p.sort == "updated":
            out["updates_version"] = "current" if self.updates_available else "offline"
            out["updates_available"] = self.updates_available
            for item in out["items"]:
                item["updated_at"] = (
                    CHAPTER_UPDATES.get(item["id"]) if self.updates_available else None
                )
        return out

    def rankings(self, board: str, genre: str) -> dict[str, Any]:
        boards = [
            {
                "id": key,
                "title": title,
                "group": group,
                "updated": "2026-09-16",
                "source": "Bangumi Archive" if group == "dynamic" else "漫画读者协会",
                "source_url": "" if group == "dynamic" else "https://example.org/books",
                "description": "按读者推荐票数排序。" if group == "ranking" else "年度选书。",
            }
            for key, title, group in BOARDS
        ]
        selected = board or boards[0]["id"]
        current = next((b for b in boards if b["id"] == selected), None)
        genres = [n for n, tag in self.catalog.tags.items() if tag["grp"] == "genre"] + ["纪实"]
        if not current or (
            genre and (current["group"] not in {"dynamic", "combined"} or genre not in genres)
        ):
            raise HTTPException(status_code=422)
        if current["group"] in {"dynamic", "combined"}:
            items = (
                []
                if genre == "纪实"
                else self.search(Params(t=(genre,) if genre else (), region="日本"))["items"]
            )
        else:
            items = [
                self.result(self.catalog.works[i]) for i in (101, 202, 203, 204, 201, 205, 102, 103)
            ]
            items.append({"id": None, "title": "还未收录的漫画 & More"})
        for pos, item in enumerate(items, 1):
            item["position"] = pos if current["group"] in {"ranking", "dynamic"} else 0
            item["note"] = item.get("summary", "").split("\n")[0]
            item["source_url"] = "https://example.org/post" if selected == "posts" else ""
            if current["group"] == "combined":
                evidence = [
                    dict(
                        board="indie-shelf",
                        title="书店通信",
                        position=0,
                        source_url="https://example.org/column",
                    )
                ]
                if selected == "consensus":
                    evidence.append(
                        dict(
                            board="books",
                            title="日本书店员推荐漫画 2026",
                            position=pos,
                            source_url="https://example.org/books",
                        )
                    )
                item.update(source_count=len(evidence), evidence=evidence)
        return {"boards": boards, "selected": selected, "genres": genres, "items": items}

    def suggest(self, q: str) -> dict[str, Any]:
        needle = q.lower()
        if not needle:
            return {"tags": [], "works": [], "people": []}
        per_tag = Counter(t for w in self.catalog.works.values() for t in self.tags_of(w))
        tags = sorted(
            (name for name in self.catalog.tags if needle in name.lower()),
            key=lambda name: (name.lower() != needle, -per_tag[name]),
        )
        works = sorted(
            (w for w in self.catalog.works.values() if self.text_hit(w, q) and w["id"] < FILLER_ID),
            key=lambda w: -w["heat"],
        )
        per_person = Counter(pid for w in self.catalog.works.values() for pid, _ in w["people"])
        people = [pid for pid, name in self.catalog.people.items() if needle in name.lower()]
        return {
            "tags": [self.tag_entry(t, per_tag[t]) for t in tags[:SUGGEST_LIMIT]],
            "works": [
                {k: self.item(w)[k] for k in ("id", "title", "name", "year", "cover")}
                for w in works[:SUGGEST_LIMIT]
            ],
            "people": [
                {"id": pid, "name": self.catalog.people[pid], "name_cn": "", "works": n}
                for pid in people[:SUGGEST_LIMIT]
                if (n := per_person[pid])
            ],
        }

    def relation(self, r: dict[str, Any]) -> dict[str, Any]:
        target = self.catalog.works.get(r["id"])
        if target is None:
            return {
                "relation": r["rel"],
                "id": r["id"],
                "title": r["title"],
                "year": None,
                "type": r["type"],
                "in_catalog": False,
            }
        return {
            "relation": r["rel"],
            "id": target["id"],
            "title": target["title"],
            "year": target["year"],
            "type": "书籍",
            "in_catalog": True,
        }

    def detail(self, wid: int) -> dict[str, Any]:
        w = self.catalog.works.get(wid)
        if w is None:
            raise HTTPException(status_code=404)
        return self.item(w) | {
            "kind": "series",
            "aliases": w["aliases"],
            "summary": w["summary"],
            "people": [
                {
                    "id": pid,
                    "name": self.catalog.people[pid],
                    "name_cn": "",
                    "role": role,
                    "creator": role in CREATOR_LABELS,
                    "linked": True,
                }
                for pid, role in w["people"]
            ],
            "tags": [
                {
                    "name": n,
                    "grp": self.group_of(n),
                    "votes": v,
                    "official": off,
                    "weak": False,
                    "sources": self.sources_of(w, n),
                }
                for n, (v, off) in self.tags_of(w).items()
            ],
            "pages": [
                {"source": key, "title": page["title"], "url": page["url"]}
                for key, page in source_pages(w).items()
            ],
            "relations": [self.relation(r) for r in w.get("relations", [])],
            "availability": [
                {"checked_at": self.catalog.built_at, "fresh": True} | r
                for r in self.checked.get(wid, [])
            ],
            "favorite_status": self.favorite_statuses.get(wid, "plan")
            if wid in self.favorites
            else None,
            "progress": next((h for h in self.history.values() if h.get("work_id") == wid), None),
            "similar": self.similar_for(wid),
        }

    def similar_for(self, wid: int, limit: int = 8) -> list[dict[str, Any]]:
        w = self.catalog.works[wid]
        skip = {"region", "status", "origin", "format"}
        my_tags = {n for n in self.tags_of(w) if self.group_of(n) not in skip}
        if not my_tags:
            return []
        excluded = {wid} | {int(r["id"]) for r in w.get("relations", []) if r.get("id") is not None}
        for other in self.catalog.works.values():
            if any(r.get("id") == wid for r in other.get("relations", [])):
                excluded.add(other["id"])
        cands: list[tuple[int, float, int, list[str]]] = []
        for other in self.catalog.works.values():
            oid = other["id"]
            if oid in excluded:
                continue
            shared = sorted(my_tags & set(self.tags_of(other)))
            if shared:
                cands.append((len(shared), float(other["score"] or 0), -oid, shared[:3]))
        cands.sort(reverse=True)
        return [
            self.result(self.catalog.works[-neg_id]) | {"shared_tags": shared}
            for _, _, neg_id, shared in cands[:limit]
        ]

    # ---- built-in reader, history and unified favorites ----

    def _manga_meta(
        self, manga_id: int, requested_work: int | None = None
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        src_names = {s["id"]: s["name"] for s in self.catalog.sources}
        wid = requested_work
        title = f"漫画 #{manga_id}"
        source_id = self.catalog.sources[0]["id"] if self.catalog.sources else ""
        for w in self.catalog.works.values():
            for row in self.outcome(w):
                if row.get("manga_id") == manga_id:
                    wid = wid if wid is not None else w["id"]
                    title = row.get("title") or w["title"]
                    source_id = row["source"]
                    break
        for e in self.shelf.entries:
            if int(e["manga_id"]) == manga_id:
                title = e["title"]
                wid = wid if wid is not None else e.get("work_id")
                break
        w = self.catalog.works.get(wid) if wid is not None else None
        work_info = (
            {
                "id": w["id"],
                "title": w["title"],
                "name": w["name"],
                "cover": f"/cover/{w['id']}",
                "favorite": w["id"] in self.favorites,
            }
            if w is not None
            else None
        )
        cover = work_info["cover"] if work_info else f"/api/reader/manga/{manga_id}/thumbnail"
        return (
            {
                "id": manga_id,
                "title": title,
                "author": None,
                "source_id": source_id,
                "source_name": src_names.get(source_id, source_id),
                "in_library": manga_id in self.in_library,
                "initialized": True,
                "cover": cover,
            },
            work_info,
        )

    def chapters_for(self, manga_id: int) -> list[dict[str, Any]]:
        out = []
        for idx in (1, 2, 3):
            cid = manga_id * 10 + idx
            st = self.chapter_state.get(cid, {})
            out.append(
                {
                    "id": cid,
                    "manga_id": manga_id,
                    "name": f"第{idx}话",
                    "chapter_number": float(idx),
                    "source_order": idx,
                    "upload_date": self.catalog.built_at,
                    "is_read": bool(st.get("is_read", False)),
                    "last_page_read": int(st.get("page", 0)),
                    "last_read_at": st.get("read_at"),
                    "page_count": 3,
                    "is_bookmarked": bool(st.get("is_bookmarked", False)),
                    "is_downloaded": bool(st.get("is_downloaded", False)),
                    "fetched_at": self.catalog.built_at,
                    "scanlator": None,
                }
            )
        return out

    def reader_manga(self, manga_id: int, requested_work: int | None = None) -> dict[str, Any]:
        manga_info, work_info = self._manga_meta(manga_id, requested_work)
        chapters = [] if manga_id in self.uninit_mangas else self.chapters_for(manga_id)
        prog = self.history.get(manga_id)
        resume = chapters[0]["id"] if chapters else None
        if prog and chapters:
            idx = next((i for i, c in enumerate(chapters) if c["id"] == prog["chapter_id"]), 0)
            if prog.get("is_read") or chapters[idx]["is_read"]:
                later = next((c["id"] for c in chapters[idx + 1 :] if not c["is_read"]), None)
                resume = later if later is not None else chapters[-1]["id"]
            else:
                resume = chapters[idx]["id"]
        src_names = {s["id"]: s["name"] for s in self.catalog.sources}
        alt_sources: list[dict[str, Any]] = []
        if work_info is not None:
            for r in self.checked.get(work_info["id"], []):
                if (
                    r.get("state") in READABLE
                    and r.get("manga_id") is not None
                    and int(r["manga_id"]) != manga_id
                ):
                    alt_sources.append(
                        {
                            "source_id": r["source"],
                            "source_name": src_names.get(r["source"], r["source"]),
                            "manga_id": int(r["manga_id"]),
                            "state": r["state"],
                            "title": r.get("title") or work_info["title"],
                        }
                    )
        return {
            "manga": manga_info,
            "work": work_info,
            "chapters": chapters,
            "resume_chapter_id": resume,
            "progress": prog,
            "alt_sources": alt_sources,
            "download_batch": 5,
            "batch_max": 500,
        }

    def reader_pages(
        self, chapter_id: int, manga_id: int | None = None, requested_work: int | None = None
    ) -> dict[str, Any]:
        mid = manga_id if manga_id is not None else chapter_id // 10
        payload = self.reader_manga(mid, requested_work)
        chapters = payload["chapters"]
        idx = next((i for i, c in enumerate(chapters) if c["id"] == chapter_id), 0)
        ch = chapters[idx]
        order = ch["source_order"]
        return {
            **payload,
            "chapter": ch,
            "pages": [f"/api/reader/manga/{mid}/chapter/{order}/page/{p}" for p in range(3)],
            "prev_chapter_id": chapters[idx - 1]["id"] if idx > 0 else None,
            "next_chapter_id": chapters[idx + 1]["id"] if idx + 1 < len(chapters) else None,
        }

    def favorites_hub(self) -> dict[str, Any]:
        ordered = sorted(self.favorites.items(), key=lambda kv: -kv[1])
        src_names = {s["id"]: s["name"] for s in self.catalog.sources}
        favs = []
        for wid, _ in ordered:
            w = self.catalog.works[wid]
            rows = self.checked.get(wid) or []
            best = next(
                (
                    {
                        "manga_id": r["manga_id"],
                        "source": r["source"],
                        "source_name": src_names.get(r["source"], r["source"]),
                        "state": r["state"],
                    }
                    for r in rows
                    if r.get("state") in READABLE and r.get("manga_id") is not None
                ),
                None,
            )
            prog = next((h for h in self.history.values() if h.get("work_id") == wid), None)
            favs.append(
                self.result(w)
                | {
                    "added_at": self.catalog.built_at,
                    "status": self.favorite_statuses.get(wid, "plan"),
                    "best_manga": best,
                    "progress": prog,
                }
            )
        shelf = []
        if self.suwayomi_up:
            for e in self.shelf.entries:
                mid = int(e["manga_id"])
                wid = e.get("work_id")
                shelf.append(
                    {
                        "manga_id": mid,
                        "title": e["title"],
                        "author": None,
                        "source_id": "zh-a",
                        "source_name": src_names.get("zh-a", "中文源甲"),
                        "work_id": wid,
                        "cover": f"/cover/{wid}" if wid else f"/api/reader/manga/{mid}/thumbnail",
                        "unread_count": 3,
                        "progress": self.history.get(mid),
                    }
                )
        return {"favorites": favs, "library": shelf}

    # ---- 整理书架 ----

    def organize(self, tags: list[str], apply: bool) -> dict[str, Any]:
        """As library/organize.py: a category per tag, named as the catalogue names the tag, for
        the entries whose work carries it. Apply makes the missing categories and only adds."""
        shelf = self.shelf
        named = {norm(name): cid for cid, name in shelf.categories.items()}
        held = {e["manga_id"]: tuple(e["categories"]) for e in shelf.entries}  # before applying
        groups: dict[str, dict[str, Any]] = {}
        for tag in clean_tags(tags):
            canon = self.canon(tag)
            known = canon in self.catalog.tags
            name = canon if known else tag
            group = groups.setdefault(
                norm(name),
                {
                    "tag": tag,
                    "name": name,
                    "known": known,
                    "id": named.get(norm(name)),
                    "members": [],
                },
            )
            group["members"] += [
                e
                for e in shelf.entries
                if known
                and e["work_id"] in self.catalog.works
                and canon in self.tags_of(self.catalog.works[e["work_id"]])
                and e not in group["members"]
            ]
        created: list[str] = []
        added = 0
        for group in groups.values() if apply else ():
            if not group["members"]:
                continue
            if group["id"] is None:
                group["id"] = max(shelf.categories, default=0) + 1
                shelf.categories[group["id"]] = group["name"]
                created.append(group["name"])
            todo = [e for e in group["members"] if group["id"] not in e["categories"]]
            for e in todo:
                e["categories"].append(group["id"])
            added += len(todo)

        def member(e: dict[str, Any], cid: int | None) -> dict[str, Any]:
            assigned = cid is not None and (apply or cid in held[e["manga_id"]])
            return {k: e[k] for k in ("manga_id", "title", "work_id")} | {"assigned": assigned}

        return {
            "apply": apply,
            "categories": [
                {
                    "tag": g["tag"],
                    "name": g["name"],
                    "known": g["known"],
                    "category_id": g["id"],
                    "exists": g["id"] is not None and g["name"] not in created,
                    "mangas": [member(e, g["id"]) for e in g["members"]],
                }
                for g in groups.values()
            ],
            "unmapped": [
                {"manga_id": e["manga_id"], "title": e["title"]}
                for e in shelf.entries
                if e["work_id"] is None
            ],
            "created": created,
            "added": added,
        }

    # ---- availability streams ----

    async def check_stream(self, wid: int) -> AsyncIterator[bytes]:
        rows = self.outcome(self.catalog.works[wid])
        cached = {r["source"]: r for r in self.checked.get(wid, []) if r.get("fresh", True)}
        for row in rows:
            await asyncio.sleep(self.step_s)
            down = {"source": row["source"], "state": "down"}
            # Like the real checker, a manual binding or cached verdict needs no Suwayomi.
            prev = cached.get(row["source"])
            if prev and prev.get("via") == "manual":
                yield _line(prev)
            else:
                yield _line(row if self.suwayomi_up else (prev or down))
        if self.suwayomi_up:
            manual = {r["source"]: r for r in self.checked.get(wid, []) if r.get("via") == "manual"}
            merged = [
                manual.get(r["source"], r)
                for r in rows
                if r["state"] != "down" or r["source"] in manual
            ]
            self.checked[wid] = merged

    async def batch_stream(self, ids: list[int]) -> AsyncIterator[bytes]:
        for done, wid in enumerate(ids, 1):
            await asyncio.sleep(self.step_s)
            w = self.catalog.works.get(wid)
            if w is not None and self.suwayomi_up:
                self.checked[wid] = [r for r in self.outcome(w) if r["state"] != "down"]
            yield _line(
                {"id": wid, "readable": self.readable(wid), "done": done, "total": len(ids)}
            )


def source_pages(w: Work) -> dict[str, dict[str, Any]]:
    """The work's page at each other tag source, by source key in TagSource order, with the tags
    it gives the work as the catalogue names them."""
    order = [s.key for s in TagSource]
    pages: dict[str, dict[str, Any]] = w.get("pages") or {}
    return {key: pages[key] for key in sorted(pages, key=order.index)}


def _by_credit(credit: list[Any]) -> tuple[int, bool, int]:
    """The work page's order: by role, linked people (positive ids) before infobox-only names."""
    pid, role = credit
    return ROLE_CODE[role], pid < 0, abs(pid)


def _line(obj: dict[str, Any]) -> bytes:
    return (json.dumps(obj, ensure_ascii=False) + "\n").encode()


def cover_svg(w: Work) -> str:
    dark, light = COVER_COLORS[w["id"] % len(COVER_COLORS)]
    size = min(26, 210 // max(1, len(w["title"])))
    text = 'fill="#fff" text-anchor="middle" font-family="Noto Sans CJK SC, sans-serif"'
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 250 350">'
        '<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{light}"/><stop offset="1" stop-color="{dark}"/>'
        '</linearGradient></defs><rect width="250" height="350" fill="url(#g)"/>'
        '<rect x="14" y="14" width="222" height="322" fill="none" stroke="#fff" '
        'stroke-opacity=".5" stroke-width="2"/>'
        f'<text x="125" y="250" font-size="{size}" font-weight="700" {text}>'
        f"{escape(w['title'])}</text>"
        f'<text x="125" y="282" font-size="13" fill-opacity=".8" {text}>'
        f"{escape(w['name'])}</text></svg>"
    )


def suwayomi_url(request: Request) -> str:
    """Where the fake Suwayomi answers: beside the fake backend itself."""
    return str(request.base_url).rstrip("/") + SUWAYOMI_PATH


def create_app(fake: Fake) -> FastAPI:
    app = FastAPI()
    works = fake.catalog.works

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Any]) -> Response:
        if request.method not in ("GET", "HEAD") and request.headers.get(WRITE_HEADER) != "1":
            return JSONResponse({"error": "missing X-Atlas header"}, status_code=403)
        response: Response = await call_next(request)
        return response

    @app.get("/api/search")
    async def api_search(request: Request) -> dict[str, Any]:
        asked = Params.parse(request.query_params)
        fake.searches.append(asked)
        await asyncio.sleep(fake.search_delay_s)
        return fake.search(replace(asked, limit=min(asked.limit, fake.search_max)))

    @app.get("/api/suggest")
    def api_suggest(q: str = "") -> dict[str, Any]:
        return fake.suggest(q.strip())

    @app.get("/api/rankings")
    def api_rankings(board: str = "", genre: str = "") -> dict[str, Any]:
        return fake.rankings(board, genre)

    @app.get("/api/work/{wid}")
    def api_work(wid: int) -> dict[str, Any]:
        return fake.detail(wid)

    @app.post("/api/work/{wid}/check")
    async def api_check(wid: int, request: Request) -> StreamingResponse:
        if wid not in works:
            raise HTTPException(status_code=404)
        if fake.fail_checks:
            raise HTTPException(status_code=500)
        fake.checks.append((wid, json.loads(await request.body() or b"{}")))
        return StreamingResponse(fake.check_stream(wid), media_type="application/x-ndjson")

    @app.post("/api/check", response_model=None)
    async def api_check_many(request: Request) -> StreamingResponse | JSONResponse:
        ids = [int(i) for i in (await request.json()).get("ids", [])]
        if not ids or len(set(ids)) > fake.check_batch_max:
            return JSONResponse({"error": f"send 1-{fake.check_batch_max} ids"}, status_code=422)
        fake.batches.append(ids)
        return StreamingResponse(fake.batch_stream(ids), media_type="application/x-ndjson")

    @app.get("/api/status")
    async def api_status(request: Request) -> dict[str, Any]:
        await asyncio.sleep(fake.status_delay_s)
        limit = {"check_batch_max": fake.check_batch_max} if fake.advertise_limit else {}
        return limit | {
            "suwayomi_url": suwayomi_url(request),
            "reachable": fake.suwayomi_up,
            "version": "fake" if fake.suwayomi_up else None,
            "sources": [
                {"lang": "zh", **s, "installed": True, "breaker": "closed", "retry_in_s": 0.0}
                for s in fake.catalog.sources
            ],
            "catalog": {
                "built_at": fake.catalog.built_at,
                "works": fake.catalog.total_works,
                "dump_id": "fixture",
            },
        }

    @app.post("/api/organize", response_model=None)
    async def api_organize(request: Request) -> dict[str, Any] | JSONResponse:
        body = await request.json()
        fake.organizes.append(body)
        await asyncio.sleep(fake.organize_delay_s)
        if not clean_tags(body.get("tags") or []):
            return JSONResponse({"error": "no tags"}, status_code=422)
        if not fake.suwayomi_up:  # the real one reads the library first
            return JSONResponse({"error": "Suwayomi unreachable"}, status_code=503)
        return fake.organize(body["tags"], bool(body.get("apply")))

    @app.get("/api/favorites")
    def api_favorites_hub() -> dict[str, Any]:
        return fake.favorites_hub()

    @app.put("/api/favorites/{wid}", status_code=204)
    async def api_favorite(wid: int, request: Request) -> None:
        if wid not in works:
            raise HTTPException(status_code=404)
        if fake.fail_favorites:
            raise HTTPException(status_code=500)
        raw = await request.body()
        body = json.loads(raw) if raw else {}
        fake.favorites.setdefault(wid, max(fake.favorites.values(), default=0) + 1)
        if "status" in body and body["status"] is not None:
            fake.favorite_statuses[wid] = str(body["status"])

    @app.delete("/api/favorites/{wid}", status_code=204)
    def api_unfavorite(wid: int) -> None:
        if fake.fail_favorites:
            raise HTTPException(status_code=500)
        fake.favorites.pop(wid, None)
        fake.favorite_statuses.pop(wid, None)

    @app.get("/api/updates", response_model=None)
    def api_updates() -> dict[str, Any] | JSONResponse:
        if not fake.suwayomi_up:
            return JSONResponse({"error": "Suwayomi unreachable"}, status_code=503)
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        items = []
        for mid in sorted(fake.in_library):
            m, w = fake._manga_meta(mid)
            chs = fake.chapters_for(mid)
            latest = chs[-1]
            items.append(
                {
                    "chapter_id": latest["id"],
                    "chapter_name": latest["name"],
                    "chapter_number": latest["chapter_number"],
                    "manga_id": mid,
                    "work_id": w["id"] if w else None,
                    "title": w["title"] if w else m["title"],
                    "manga_title": m["title"],
                    "source_id": m["source_id"],
                    "source_name": m["source_name"],
                    "cover": m["cover"],
                    "is_read": latest["is_read"],
                    "is_bookmarked": latest["is_bookmarked"],
                    "is_downloaded": latest["is_downloaded"],
                    "last_page_read": latest["last_page_read"],
                    "page_count": latest["page_count"],
                    "upload_date": now,
                    "favorite": bool(w and w["id"] in fake.favorites),
                }
            )
        return {
            "items": items,
            "status": {"is_running": False, "finished": 0, "total": 0},
        }

    @app.post("/api/updates/refresh", response_model=None)
    def api_updates_refresh() -> dict[str, Any] | JSONResponse:
        if not fake.suwayomi_up:
            return JSONResponse({"error": "Suwayomi unreachable"}, status_code=503)
        fake.update_refreshes += 1
        st = (
            fake.update_polls.pop(0)
            if fake.update_polls
            else {"is_running": False, "finished": 1, "total": 1}
        )
        return {"status": st}

    @app.get("/api/updates/status", response_model=None)
    def api_updates_status() -> dict[str, Any] | JSONResponse:
        if not fake.suwayomi_up:
            return JSONResponse({"error": "Suwayomi unreachable"}, status_code=503)
        st = (
            fake.update_polls.pop(0)
            if fake.update_polls
            else {"is_running": False, "finished": 0, "total": 0}
        )
        return {"status": st}

    @app.put("/api/reader/chapters/batch", response_model=None)
    async def api_reader_batch(request: Request) -> dict[str, Any] | JSONResponse:
        if not fake.suwayomi_up:
            return JSONResponse({"error": "Suwayomi unreachable"}, status_code=503)
        body = await request.json()
        ids = [int(i) for i in body.get("chapter_ids", [])]
        for cid in ids:
            st = fake.chapter_state.setdefault(cid, {})
            if "is_read" in body and body["is_read"] is not None:
                st["is_read"] = bool(body["is_read"])
            if "is_bookmarked" in body and body["is_bookmarked"] is not None:
                st["is_bookmarked"] = bool(body["is_bookmarked"])
        return {"ok": True, "count": len(set(ids))}

    @app.post("/api/reader/chapters/download", response_model=None)
    async def api_reader_download(request: Request) -> dict[str, Any] | JSONResponse:
        if not fake.suwayomi_up:
            return JSONResponse({"error": "Suwayomi unreachable"}, status_code=503)
        body = await request.json()
        ids = [int(i) for i in body.get("chapter_ids", [])]
        fake.downloads.append(ids)
        for cid in ids:
            fake.chapter_state.setdefault(cid, {})["is_downloaded"] = True
        return {"ok": True, "queued": len(set(ids))}

    @app.post("/api/reader/search", response_model=None)
    async def api_reader_search(request: Request) -> dict[str, Any] | JSONResponse:
        if not fake.suwayomi_up:
            return JSONResponse({"error": "Suwayomi unreachable"}, status_code=503)
        body = await request.json()
        q = str(body.get("query") or "").strip()
        src = fake.catalog.sources[0]
        return {
            "query": q,
            "results": [
                {
                    "source_id": src["id"],
                    "source_name": src["name"],
                    "manga_id": 7777,
                    "title": f"{q}（手动搜索）",
                    "author": "测试作者",
                    "cover": "/api/reader/manga/7777/thumbnail",
                }
            ],
            "errors": [],
        }

    @app.put("/api/reader/bind", response_model=None)
    async def api_reader_bind(request: Request) -> dict[str, Any] | JSONResponse:
        body = await request.json()
        wid = int(body["work_id"])
        rows = list(fake.checked.get(wid, []))
        rows = [r for r in rows if r.get("source") != body["source_id"]]
        rows.append(
            {
                "source": body["source_id"],
                "state": "yes",
                "manga_id": int(body["manga_id"]),
                "title": body.get("title") or "",
                "author_match": True,
                "fresh": True,
                "via": "manual",
            }
        )
        fake.checked[wid] = rows
        return {
            "ok": True,
            "work_id": wid,
            "source_id": body["source_id"],
            "manga_id": int(body["manga_id"]),
        }

    @app.get("/api/reader/manga/{manga_id}", response_model=None)
    def api_reader_manga(manga_id: int, work: int | None = None) -> dict[str, Any] | JSONResponse:
        if not fake.suwayomi_up:
            return JSONResponse({"error": "Suwayomi unreachable"}, status_code=503)
        return fake.reader_manga(manga_id, work)

    @app.post("/api/reader/manga/{manga_id}/refresh", response_model=None)
    def api_reader_refresh(manga_id: int, work: int | None = None) -> dict[str, Any] | JSONResponse:
        if not fake.suwayomi_up:
            return JSONResponse({"error": "Suwayomi unreachable"}, status_code=503)
        fake.uninit_mangas.discard(manga_id)
        return fake.reader_manga(manga_id, work)

    @app.post("/api/reader/chapter/{chapter_id}/pages", response_model=None)
    async def api_reader_pages(
        chapter_id: int, request: Request, work: int | None = None
    ) -> dict[str, Any] | JSONResponse:
        if not fake.suwayomi_up:
            return JSONResponse({"error": "Suwayomi unreachable"}, status_code=503)
        body = json.loads(await request.body() or b"{}")
        return fake.reader_pages(chapter_id, body.get("manga_id"), work)

    @app.get("/api/reader/manga/{manga_id}/chapter/{ch_idx}/page/{pg_idx}")
    def api_reader_page_img(manga_id: int, ch_idx: int, pg_idx: int) -> Response:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 840">'
            '<rect width="600" height="840" fill="#23262e"/>'
            '<rect x="20" y="20" width="560" height="800" fill="none"'
            ' stroke="#8c3585" stroke-width="4"/>'
            '<text x="300" y="420" fill="#fff" font-size="36" text-anchor="middle">'
            f"M{manga_id} · Ch{ch_idx} · P{pg_idx + 1}</text></svg>"
        )
        return Response(svg, media_type="image/svg+xml")

    @app.get("/api/reader/manga/{manga_id}/thumbnail")
    def api_reader_thumb(manga_id: int) -> Response:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 250 350">'
            '<rect width="250" height="350" fill="#5d3a9e"/>'
            '<text x="125" y="185" fill="#fff" font-size="24" text-anchor="middle">'
            f"#{manga_id}</text></svg>"
        )
        return Response(svg, media_type="image/svg+xml")

    @app.put("/api/reader/chapter/{chapter_id}/progress")
    async def api_reader_progress(chapter_id: int, request: Request) -> dict[str, Any]:
        body = await request.json()
        fake.progress_writes.append({"chapter_id": chapter_id, **body})
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        mid = int(body["manga_id"])
        wid = body.get("work_id")
        manga_info, work_info = fake._manga_meta(mid, wid)
        fake.chapter_state[chapter_id] = {
            "page": int(body.get("page", 0)),
            "is_read": bool(body.get("is_read", False)),
            "read_at": now,
        }
        entry = {
            "manga_id": mid,
            "work_id": work_info["id"] if work_info else None,
            "title": (work_info["title"] if work_info else body.get("title"))
            or manga_info["title"],
            "manga_title": manga_info["title"],
            "source_id": body.get("source_id") or manga_info["source_id"],
            "source_name": manga_info["source_name"],
            "chapter_id": chapter_id,
            "chapter_name": body.get("chapter_name") or f"第{chapter_id % 10}话",
            "chapter_number": body.get("chapter_number"),
            "page": int(body.get("page", 0)),
            "page_count": int(body.get("page_count", 3)),
            "is_read": bool(body.get("is_read", False)),
            "read_at": now,
            "cover": manga_info["cover"],
            "favorite": bool(work_info and work_info["id"] in fake.favorites),
            "in_library": mid in fake.in_library,
        }
        fake.history[mid] = entry
        return {"ok": True, "synced": fake.suwayomi_up, "progress": entry}

    @app.put("/api/reader/manga/{manga_id}/library", response_model=None)
    async def api_reader_library(manga_id: int, request: Request) -> dict[str, Any] | JSONResponse:
        if not fake.suwayomi_up:
            return JSONResponse({"error": "Suwayomi unreachable"}, status_code=503)
        in_lib = bool((await request.json()).get("in_library"))
        if in_lib:
            fake.in_library.add(manga_id)
        else:
            fake.in_library.discard(manga_id)
        return {"manga_id": manga_id, "in_library": in_lib}

    @app.get("/api/history")
    def api_history() -> dict[str, Any]:
        items = sorted(fake.history.values(), key=lambda it: it["read_at"], reverse=True)
        return {"items": items}

    @app.delete("/api/history/{manga_id}", status_code=204)
    def api_history_delete(manga_id: int) -> None:
        fake.history.pop(manga_id, None)

    @app.delete("/api/history", status_code=204)
    def api_history_clear() -> None:
        fake.history.clear()

    @app.get("/api/read/{manga_id}")
    def api_read(manga_id: int, request: Request) -> RedirectResponse:
        fake.reads.append(manga_id)
        return RedirectResponse(manga_url(suwayomi_url(request), manga_id), status_code=302)

    @app.get("/cover/{wid}")
    def cover(wid: int) -> Response:
        w = works.get(wid)
        if w is None or not w.get("cover"):
            raise HTTPException(status_code=404)
        return Response(cover_svg(w), media_type="image/svg+xml")

    @app.get(SUWAYOMI_PATH + "/{path:path}")
    def suwayomi(path: str) -> HTMLResponse:
        return HTMLResponse(f"<!doctype html><title>Suwayomi</title><p>{escape(path)}</p>")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/{path:path}")
    def spa(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(status_code=404)
        return FileResponse(STATIC_DIR / "index.html")

    return app


class LiveServer:
    """Runs an ASGI app with uvicorn on a free port in a background thread."""

    def __init__(self, app: FastAPI) -> None:
        config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="off")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self) -> str:
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started:
            if time.monotonic() > deadline or not self._thread.is_alive():
                raise RuntimeError("fake backend did not start")
            time.sleep(0.01)
        port = self._server.servers[0].sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"

    def __exit__(self, *exc: object) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5)
