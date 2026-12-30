"""Refresh reader-voted Japanese genre charts from ranking.net."""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from html import unescape
from urllib.parse import urlsplit

import httpx

from manga_atlas.build.tagsources.common import Pace
from manga_atlas.config import Settings
from manga_atlas.query.ranking_refresh import _key, _save, _Titles
from manga_atlas.query.rankings import Board, Entry, current_boards

_CARD = re.compile(
    r'<div class="box[^"]*" data-item="([0-9a-f]+)" data-rank="(\d+)"[^>]*>'
    r'(.*?)(?=<div class="box[^"]*" data-item=|<div class="ranking-ribbon|$)',
    re.S,
)
_DISAMBIG = re.compile(r"[（(](?:漫画|マンガ|コミック|コミック版)[)）]$")


def _clean_title(raw: str) -> str:
    return _DISAMBIG.sub("", raw.strip()).strip()


def _parse_ranking_net(
    html: str, url: str, settings: Settings, titles: _Titles, old: Board
) -> Board:
    updated_m = re.search(r"最終更新日:\s*(\d{4})/(\d{2})/(\d{2})", html)
    if not updated_m:
        raise ValueError("missing ranking.net update date")
    updated = date(int(updated_m[1]), int(updated_m[2]), int(updated_m[3]))
    cards = _CARD.findall(html)
    if len(cards) < settings.ranking_community_min:
        raise ValueError("incomplete ranking.net chart")
    parsed = urlsplit(url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    entries: list[Entry] = []
    seen: set[str] = set()
    previous_rank = 0
    for item_id, rank_text, body in cards[: settings.ranking_community_limit]:
        rank = int(rank_text)
        if rank < 1 or rank < previous_rank:
            raise ValueError(f"invalid rank order at {rank}")
        previous_rank = rank
        title_m = re.search(r'<a[^>]+href="/items/[0-9a-f]+"[^>]*>([^<]+)</a>', body)
        if not title_m:
            raise ValueError(f"missing title at rank {rank}")
        raw_title = unescape(title_m[1]).strip()
        cleaned = _clean_title(raw_title)
        keyed = _key(cleaned)
        if not keyed or keyed in seen:
            raise ValueError(f"missing or duplicate title at rank {rank}")
        seen.add(keyed)
        plain = re.sub("<[^>]+>", " ", body)
        score_m = re.search(r"(\d+(?:\.\d+)?)\s*点", plain)
        evals_m = re.search(r"\((\d[\d,]*)人が評価\)", plain)
        parts = []
        if score_m:
            parts.append(f"{score_m[1]} 点")
        if evals_m:
            parts.append(f"{evals_m[1]} 人评分")
        wid = titles.match(cleaned)
        entries.append(
            Entry(
                id=wid,
                title=titles.original[wid] if wid else cleaned,
                position=rank,
                note=" · ".join(parts),
                source_url=f"{base}/items/{item_id}",
            )
        )
    if sum(e.id is not None for e in entries) < len(entries) * settings.ranking_annual_min_match:
        raise ValueError("too few catalogue matches")
    voters_m = re.search(r"投票参加者数<span[^>]*>([\d,]+)</span>", html)
    votes_m = re.search(r"投票数<span[^>]*>([\d,]+)</span>", html)
    lead = old.description.split("。", 1)[0]
    if votes_m and voters_m:
        description = (
            f"{lead}。日本读者投票社区みんなのランキング，共 {votes_m[1]} 票"
            f"（{voters_m[1]} 人参与），取前 {len(entries)} 名。"
        )
    else:
        description = old.description
    return Board(
        id=old.id,
        title=old.title,
        group=old.group,
        source=old.source,
        source_url=url,
        updated=updated,
        description=description,
        entries=entries,
    )


def refresh_community(settings: Settings, client: httpx.Client, titles: _Titles) -> int:
    """Refresh each vertical community chart independently, keeping prior snapshots on failure."""
    pace = Pace(settings.source_interval_s)
    boards = current_boards(settings)
    failed = False
    for spec in settings.ranking_community_boards:
        board_id, sep, slug = spec.partition(":")
        if not sep or not board_id or not slug:
            print(f"{spec}: kept previous ranking (invalid community board spec)")
            failed = True
            continue
        url = settings.ranking_community_url.format(slug=slug)
        try:
            old = boards[board_id]
            pace.wait()
            response = client.get(url, follow_redirects=True)
            response.raise_for_status()
            new = _parse_ranking_net(response.text, url, settings, titles, old)
            if new.updated < old.updated or new == old:
                print(f"{board_id}: unchanged ({old.updated})")
                continue
            _save(settings.data_dir / "rankings" / f"rankings-community-{board_id}.json", new)
            print(f"{board_id}: {new.updated}, {len(new.entries)} entries")
        except (
            httpx.HTTPError,
            httpx.InvalidURL,
            sqlite3.Error,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            print(f"{board_id}: kept previous ranking ({exc})")
            failed = True
    return int(failed)
