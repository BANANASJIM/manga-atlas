# Configuration

**English** | [简体中文](configuration.zh-CN.md)

MangaAtlas runs without a config file. To change something, create
`~/.config/manga-atlas/config.toml` (`$XDG_CONFIG_HOME` is respected) and set only what you change.
Every field of `Settings` in [`src/manga_atlas/config.py`](../src/manga_atlas/config.py) can be
set there, and that file is the reference for names, defaults and what each one does. An unknown
key is an error, and a list replaces the default list rather than adding to it.

[`config.example.toml`](../config.example.toml) is a starting point.

## Common settings

| Setting | What it does |
| --- | --- |
| `port`, `host` | Where the web app listens (`127.0.0.1:4568`). Defaults to loopback because there is no authentication. |
| `allowed_hosts` | Extra `Host` header entries accepted alongside loopback (for trusted home LAN access, e.g. `["192.0.2.10"]`). |
| `ssl_certfile`, `ssl_keyfile` | Optional TLS certificate and key paths (must be set together) for locally signed HTTPS (e.g. `mkcert`; include `127.0.0.1` in the certificate SANs so local `warm` verifies cleanly). |
| `suwayomi_url` | Your Suwayomi server (`http://127.0.0.1:4567`). Keep it bound to loopback even when serving MangaAtlas on a home LAN. |
| `data_dir` | Where the catalogue, caches and `state.db` live. |
| `sources` | Which Suwayomi sources to check, in order (below). |
| `jawiki_enabled`, `wikidata_zh_enabled`, `yurimiru_enabled` | Turn the extra tag and title sources off; the first build is much faster without Japanese Wikipedia and ゆりみる. |
| `source_interval_s`, `source_timeout_s` | The pause between two requests to one source, and how long to wait for one. |
| `cache_hit_ttl_days`, `cache_miss_ttl_days` | How long a found or not-found answer is trusted. |

## Rankings

Open `/rankings` to see the local charts. An external list shows its original positions, date and
source. The X list is a selection of manga-related posts from [いまバズ](https://imabazu.com/anime/).
It keeps the highest post per matched work, so positions may have gaps. The
[Oricon](https://www.oricon.co.jp/rank/obc/w/) chart ranks individual volumes.

The Bangumi charts use the installed catalogue. Set `ranking_genres`, `ranking_limit`,
`ranking_min_votes` and `ranking_recent_years` to adjust the genre choices, maximum list length,
score threshold in votes and publication window. Discovery's `?sort=updated` uses the newest
chapter upload date known to local Suwayomi for each matched work. Unknowns come last. This sort
does not refresh manga sources. The default cache lasts 60 seconds (`search_uploads_ttl_s`).

The combined chart requires at least two distinct sources (`ranking_min_sources`). Only the most
recent edition of each award contributes, and its divisions count as one source. Source count
comes first, then relative placement and Bangumi ratings. Unranked picks count toward coverage.
The independent discovery chart highlights works absent from the current mainstream charts,
favoring recent and less widely collected manga. Both charts offer genre filters and links to
the original lists.

After building the catalogue, run `manga-atlas refresh-rankings` to check external sources.
The optional `manga-atlas-rankings.timer` does this on Wednesday mornings. Each source updates
independently. The app reads valid snapshots in `data_dir/rankings/` on the next request. A network
or format error leaves the last good snapshot in place. Reloading the page reads local data.

Use `--only x`, `--only oricon`, `--only comic-days`, `--only community`, `--only indie` or
`--only annual` to refresh a single group. Weekly sources include X posts, Oricon sales and
[Comic DAYS](https://comic-days.com/ranking) (general and suspense); community genre polls come
from [みんなのランキング](https://ranking.net/). Independent selections include themed reading
lists from [次に読む漫画](https://www.thenextmanga.com/), first-volume reviews from
[マンガ一巻読破](https://happysad.jugem.jp/), weekly picks from
[みんなのブック](https://minnanobook.com/picks), monthly volumes from
[漫画ユートピア](https://manga-utopia.com/topics), annual editor BEST5 picks from
[Real Sound Book](https://realsound.jp/book/) and theme guides from
[マンガペディア](https://mangapedia.com/gd/). Award sites, historical lists and announcements
supply new annual editions. Old edition links remain valid. The dated editorial selections are
separate from the combined ranking.

Some sources substitute the fetch time for missing upload dates. The latest-chapter sort skips
timestamps in the same second as the fetch and checks other matched sources. This can exclude
a genuine upload fetched in that second.

```sh
systemctl --user list-timers manga-atlas-rankings.timer
journalctl --user -u manga-atlas-rankings.service -n 40
```

## Sources

Each entry of `sources` is a table:

```toml
[[sources]]
id = "5161357527629843269"   # the Suwayomi source id
name = "Shonen Jump+"        # shown on the work page
lang = "ja"                  # "ja": search by the original title; "zh" (the default): Chinese
enabled = true               # false keeps the entry but never asks the source
lists_authors = false        # true if its search results name authors
```

The defaults are the publishers' own Japanese sites. Setting `sources` replaces that list, so list
every source you want; `config.example.toml` lists the defaults and shows where a Chinese source goes.

To find a source's id, ask your Suwayomi server for the sources you have installed:

```sh
curl -s http://127.0.0.1:4567/api/graphql -H 'Content-Type: application/json' \
  -d '{"query": "{ sources { nodes { id name lang } } }"}'
```

Use `ja` or `zh` for `lang`. Any other value gets Chinese searches but not the rest of the Chinese
handling: asking Chinese sources first on 检查本页, other translations, and `lists_authors`.

`lists_authors` matters only for Chinese sources: when a source's search results carry authors,
MangaAtlas can tell a work listed under another translation from the author's other works, and
then searches that title on the other Chinese sources too.

## Running from a clone as a service

The units in `deploy/` run `~/.local/bin/manga-atlas`, which `uv tool install .` puts there. To run
a development copy instead, point the units at its virtual environment:

```sh
systemctl --user edit manga-atlas.service
# [Service]
# ExecStart=
# ExecStart=/path/to/manga-atlas/.venv/bin/manga-atlas serve
```

Use `build` for `manga-atlas-build.service` and `refresh-rankings` for `manga-atlas-rankings.service`.
