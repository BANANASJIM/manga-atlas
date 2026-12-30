"""Settings. Defaults live here; ~/.config/manga-atlas/config.toml may override any field."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from types import UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints


def _xdg(var: str, fallback: str) -> Path:
    value = os.environ.get(var)
    return Path(value) if value else Path.home() / fallback


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    enabled: bool = True
    lang: str = "zh"  # "ja": search by the original (Japanese) name first
    # Its search results name authors, so it can tell when a listing holds the author's other
    # works too; only such a source's titles are searched on the others.
    lists_authors: bool = False


@dataclass(frozen=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 4568
    allowed_hosts: tuple[str, ...] = ()
    ssl_certfile: Path | None = None
    ssl_keyfile: Path | None = None
    suwayomi_url: str = "http://127.0.0.1:4567"
    data_dir: Path = field(
        default_factory=lambda: _xdg("XDG_DATA_HOME", ".local/share") / "manga-atlas"
    )
    user_agent: str = "manga-atlas/0.1 (+https://github.com/BANANASJIM/manga-atlas)"
    archive_repo: str = "bangumi/Archive"

    # Availability: sources are checked in this order. The defaults are publishers' own sites;
    # config.toml may list others (config.example.toml shows how).
    sources: tuple[Source, ...] = (
        Source("5161357527629843269", "Shonen Jump+", lang="ja"),
        Source("5726629019734498294", "Tonari no Young Jump", lang="ja"),
        Source("583369548372015159", "Magazine Pocket", lang="ja"),
        Source("5332604811772266259", "Comic Days", lang="ja"),
        Source("8083066303045184316", "Sunday Web Every", lang="ja"),
        Source("7948822981386785924", "Manga One", lang="ja"),
        Source("8396089563187142394", "KadoComi", lang="ja"),
        Source("697820552173578283", "Manga UP!", lang="ja"),
        Source("3322701627784242064", "Young Jump+", lang="ja"),
        Source("2126618372106431410", "Young Magazine", lang="ja"),
        Source("1467355738916791140", "Gangan Online", lang="ja"),
        Source("2937751339618832603", "Pixiv Comic", lang="ja"),
        Source("1452408892924080686", "Niconico Seiga", lang="ja"),
        Source("3118962894631295374", "Comic Gardo", lang="ja"),
        Source("7341666123577520203", "COMIC FUZ", lang="ja"),
    )
    source_interval_s: float = 1.5
    source_timeout_s: float = 8.0
    breaker_failures: int = 2
    breaker_cooldown_s: float = 600.0
    cache_hit_ttl_days: int = 30
    cache_miss_ttl_days: int = 3
    match_fuzzy_threshold: float = 0.85
    match_short_title_len: int = 4

    # Catalogue build.
    tag_min_votes: int = 2
    standalone_min_collects: int = 10
    r18_user_tags: tuple[str, ...] = ("r18", "成年コミック")
    r18_min_votes: int = 2

    # Catalogue build, search and covers.
    archive_latest_url: str = "https://raw.githubusercontent.com/{repo}/master/aux/latest.json"
    download_timeout_s: float = 60.0
    tag_vocab_min_works: int = 20  # a user tag joins the vocabulary when this many works carry it
    tag_person_noise_share: float = 0.3  # ...unless this share of them are by a same-named person
    source_tag_min_works: int = 2  # a tag only another source gives joins it from this many works
    region_entity_min_works: int = 15  # a publisher/magazine predicts region from this many works
    region_entity_min_share: float = 0.9  # ...when this share of them agree
    score_min_votes: int = 20  # sorting by score puts works with fewer votes last
    search_uploads_batch: int = 500  # mapped manga per local Suwayomi query
    search_uploads_ttl_s: float = 60.0
    search_limit: int = 50
    search_max_limit: int = 200
    item_authors_max: int = 3  # creators a result row names
    item_tags_max: int = 6  # tags a result row lists
    item_summary_chars: int = 160  # leading characters of the summary a result row carries
    suggest_limit: int = 8
    facet_tag_limit: int = 60
    tag_header_tags: int = 16
    tag_header_people: int = 8
    similar_limit: int = 8
    similar_tag_max: int = 16
    similar_pool_max: int = 150
    cover_url: str = "https://api.bgm.tv/v0/subjects/{id}/image?type=common"
    cover_placeholder: str = "/img/no_icon_subject.png"  # where Bangumi sends works without one
    cover_concurrency: int = 4
    cover_timeout_s: float = 10.0
    cover_miss_ttl_s: float = 3600.0

    # Local Japanese manga rankings. The recent window includes the archive year.
    ranking_next_rss: str = "https://www.thenextmanga.com/rss/category/おすすめ・◯選"
    ranking_next_features: int = 6  # most recent numbered manga selections
    ranking_ikkan_atom: str = "https://happysad.jugem.jp/?mode=atom"
    ranking_utopia_url: str = "https://manga-utopia.com/topics"
    ranking_utopia_issues: int = 3  # recent monthly new-release selections
    ranking_minna_url: str = "https://minnanobook.com/picks"
    ranking_minna_issues: int = 6  # recent weekly editorial picks
    ranking_realsound_url: str = "https://realsound.jp/book/?s=BEST5"
    ranking_realsound_features: int = 3  # recent editor annual BEST5 features
    ranking_mangapedia_url: str = "https://mangapedia.com/gd/"
    ranking_mangapedia_features: int = 8  # recent editorial theme guides
    ranking_x_url: str = "https://imabazu.com/anime/"
    ranking_x_post_url: str = "https://x.com/"
    ranking_x_min_title: int = 4
    ranking_x_ignore: tuple[str, ...] = ("アニメ", "マンガ", "イラスト", "新連載", "オリジナル")
    ranking_oricon_url: str = (
        "https://life.oricon.co.jp/rank-manga-apps/special/column/comic-ranking-boys/"
    )
    ranking_oricon_archive: str = "https://www.oricon.co.jp/rank/obc/w/{date}/"
    ranking_oricon_limit: int = 20
    ranking_comic_days_url: str = "https://comic-days.com/ranking"
    ranking_comic_days_limit: int = 20
    ranking_comic_days_suspense_genre: str = "サスペンス"
    ranking_comic_days_suspense_url: str = (
        "https://comic-days.com/ranking?name=%E3%82%B5%E3%82%B9%E3%83%9A%E3%83%B3%E3%82%B9"
    )
    ranking_community_url: str = "https://ranking.net/rankings/{slug}"
    ranking_community_limit: int = 20
    ranking_community_min: int = 10
    # board_id:slug pairs; board_id must match an entry in packaged rankings-social-community.json
    ranking_community_boards: tuple[str, ...] = (
        "rn-grotesque:best-grotesque-manga",
        "rn-utsu:best-utsu-manga",
        "rn-horror:best-horror-comics",
        "rn-suspense:best-suspense-comics",
        "rn-detective:best-detective-manga",
        "rn-mind-game:best-mind-game-manga",
        "rn-time-leap:best-time-leap-manga",
        "rn-deathgame:best-deathgame-manga",
    )
    ranking_konomanga_url: str = "https://www.hobiwo.com/entry/konomanga"
    ranking_yome_url: str = "https://ja.wikipedia.org/wiki/%E3%81%93%E3%81%AE%E3%83%9E%E3%83%B3%E3%82%AC%E3%82%92%E8%AA%AD%E3%82%81!"
    ranking_tezuka_url: str = "https://www.asahi.com/corporate/award/tezuka/12125639"
    ranking_jca_url: str = "https://nihonmangakakyokai.or.jp/about/about07"
    ranking_tsugi_url: str = "https://tsugimanga.jp/winners_announcement/{category}"
    ranking_cmoa_url: str = "https://www.cmoa.jp/special/?page_id={prize}"
    ranking_note_rss: str = "https://note.jp/rss"
    # Minimum catalogue match ratio for refreshed annual, Comic DAYS, and community boards
    ranking_annual_min_match: float = 0.5
    ranking_taisho_min: int = 10
    ranking_shogakukan_min: int = 3
    ranking_tezuka_min: int = 3
    ranking_jca_min: int = 2
    ranking_limit: int = 50
    ranking_min_votes: int = 20
    ranking_min_sources: int = 2  # distinct publishers needed for 多榜入选
    ranking_recent_years: int = 5
    ranking_genres: tuple[str, ...] = (
        "恋爱", "搞笑", "校园", "奇幻", "日常", "百合", "战斗", "悬疑", "异世界", "科幻",
        "治愈", "青春", "热血", "冒险", "剧情", "恐怖", "推理", "运动", "美食", "历史",
        "职场", "音乐", "惊悚", "穿越", "后宫", "转生", "犯罪", "家庭", "魔法", "末世",
        "猎奇", "黑暗", "致郁", "血腥", "智斗", "轮回", "生存", "怪谈",
        "少年", "少女", "青年", "BL", "短篇", "四格",
    )  # fmt: skip

    # Supplementary tag sources beside Bangumi; each keeps its cache in data_dir/<source key>.
    wikidata_sparql_url: str = "https://query.wikidata.org/sparql"  # P5732 links and zh labels
    # Japanese Wikipedia: categories of the article matched by Japanese title.
    jawiki_enabled: bool = True
    jawiki_refresh_days: int = 30  # the build fetches anew when the cache is older
    jawiki_titles_url: str = (
        "https://dumps.wikimedia.org/jawiki/latest/jawiki-latest-all-titles-in-ns0.gz"
    )
    jawiki_site: str = "https://ja.wikipedia.org/"  # the site Wikidata links articles of
    jawiki_api_url: str = "https://ja.wikipedia.org/w/api.php"
    jawiki_article_url: str = "https://ja.wikipedia.org/wiki/{title}"
    jawiki_title_suffixes: tuple[str, ...] = (" (漫画)", " (漫画作品)")  # before the bare title
    jawiki_batch: int = 50  # titles per API request: the most the API takes from a non-bot
    jawiki_interval_s: float = 1.0  # between API requests, which are never concurrent
    jawiki_maxlag_s: int = 5  # the API refuses while its replicas lag more than this...
    jawiki_lag_retries: int = 5  # ...so wait as it asks (also on 429/503), this many times at most
    jawiki_busy_wait_s: float = 10.0  # a 429/503 without Retry-After: this long times the attempt
    jawiki_max_pages: int = 0  # categories of at most this many works, most collected first; 0: all
    # Chinese titles from Wikidata (the zh labels of items with a Bangumi ID), added as aliases.
    wikidata_zh_enabled: bool = True
    wikidata_zh_refresh_days: int = 30
    # ゆりみる: a yuri database's own tags, its manga matched by Japanese title.
    yurimiru_enabled: bool = True
    yurimiru_refresh_days: int = 30
    yurimiru_robots_url: str = "https://www.yurimiru.com/robots.txt"
    yurimiru_sitemap_url: str = "https://www.yurimiru.com/sitemap.xml"
    yurimiru_work_url: str = r"/works/([0-9a-f-]{36})/vol/1$"  # the sitemap's work pages; group: id
    yurimiru_media: tuple[str, ...] = ("漫画", "Web漫画")  # the site's media that are manga
    yurimiru_yuri_sweetness: int = 50  # 百合 also for works at least this sweet (糖度 %)
    yurimiru_interval_s: float = 3.0  # between requests, which are never concurrent
    yurimiru_busy_retries: int = 3  # on 429/503 wait (Retry-After, else busy_wait × attempt)...
    yurimiru_busy_wait_s: float = 30.0  # ...and try again
    yurimiru_redirects: int = 5  # followed at most, each only within the site and robots.txt
    yurimiru_save_every: int = 100  # pages between saves of what a long refresh has fetched
    yurimiru_max_pages: int = 0  # pages per refresh at most, most recently changed first; 0: all

    # Suwayomi access, matching rules, availability and library.
    suwayomi_timeout_s: float = 5.0  # calls that never reach a source (library, categories, ping)
    suwayomi_source_timeout_s: float = 30.0  # after our timeout Suwayomi may still be fetching
    source_empty_markers: tuple[str, ...] = ("漫画结果为空",)  # an error that means "0 hits"
    source_dead_markers: tuple[str, ...] = ("漫畫未找到", "漫画未找到")  # search hit, details gone
    source_no_chapters_markers: tuple[str, ...] = ("No chapters found",)  # an empty chapter list
    match_top_n: int = 5  # only the first N search results are compared
    match_details_max: int = 2  # detail calls per source to confirm an author (work page only)
    match_queries_max: int = 3  # names searched per Chinese source until one finds the work
    # Same work in another edition; matched after normalization, so any script works.
    match_edition_words: tuple[str, ...] = (
        "数码全彩", "全彩版", "彩色版", "全彩", "完全版", "新装版", "新装", "爱藏版", "典藏版",
        "豪华版", "精装版", "重制版", "完整版", "合集", "单行本", "修正版",
        "カラー版", "フルカラー", "合本版", "分冊版", "単話版",
    )  # fmt: skip
    # A trailing "(…)" containing one of these names a different work (side story, art book…).
    match_related_words: tuple[str, ...] = (
        "番外", "外传", "续", "前传", "后传", "公式", "画集", "设定", "同人", "精选", "官方",
        "周边", "学园", "剧场", "短篇", "第", "部", "季", "篇", "话",
        "短編", "編", "アンソロジー", "スピンオフ", "ファンブック",
    )  # fmt: skip
    check_batch_max: int = 100  # works per "检查本页" request
    app_request_timeout_s: float = 300.0  # warm → the app: each request, each progress line
    check_parallel_works: int = 3  # works a page check runs at once (work pages wait behind them)
    library_sync_ttl_s: float = 60.0
    reader_history_limit: int = 100
    reader_updates_limit: int = 100
    reader_download_batch: int = 5
    reader_download_max: int = 50
    reader_batch_max: int = 500
    reader_search_limit: int = 12
    reader_page_timeout_s: float = 20.0

    def __post_init__(self) -> None:
        if self.search_uploads_batch < 1 or self.search_uploads_ttl_s < 0:
            raise ValueError("search_uploads_batch must be positive and search_uploads_ttl_s >= 0")
        if (
            min(
                self.ranking_next_features,
                self.ranking_utopia_issues,
                self.ranking_minna_issues,
                self.ranking_realsound_features,
                self.ranking_mangapedia_features,
            )
            < 1
        ):
            raise ValueError("indie feature and issue counts must be positive")
        if (
            self.ranking_x_min_title < 1
            or min(self.ranking_oricon_limit, self.ranking_comic_days_limit) < 1
            or self.ranking_community_min < 1
            or self.ranking_community_limit < self.ranking_community_min
        ):
            raise ValueError("ranking limits and minimums must be positive and ordered")
        if not 0 < self.ranking_annual_min_match <= 1:
            raise ValueError("ranking_annual_min_match must be in (0, 1]")
        if (
            min(
                self.ranking_taisho_min,
                self.ranking_shogakukan_min,
                self.ranking_tezuka_min,
                self.ranking_jca_min,
            )
            < 1
        ):
            raise ValueError("minimum award sizes must be positive")
        if self.ranking_min_sources < 2:
            raise ValueError("ranking_min_sources must be at least 2")
        if self.ranking_limit < 1 or self.ranking_recent_years < 1 or self.ranking_min_votes < 0:
            raise ValueError("ranking_limit and ranking_recent_years must be positive, votes >= 0")
        if self.similar_limit < 0 or self.similar_tag_max < 1 or self.similar_pool_max < 1:
            raise ValueError("similar_limit must be >= 0, tag/pool limits positive")
        if (self.ssl_certfile is None) != (self.ssl_keyfile is None):
            raise ValueError("ssl_certfile and ssl_keyfile must be set together")

    @property
    def atlas_db(self) -> Path:
        return self.data_dir / "atlas.db"

    @property
    def state_db(self) -> Path:
        return self.data_dir / "state.db"

    @property
    def covers_dir(self) -> Path:
        return self.data_dir / "covers"

    @property
    def dumps_dir(self) -> Path:
        return self.data_dir / "dumps"

    @property
    def build_lock(self) -> Path:
        return self.data_dir / "build.lock"

    def tag_cache(self, key: str) -> Path:
        """Folder where the tag source `key` keeps what it fetched."""
        return self.data_dir / key

    @property
    def enabled_sources(self) -> tuple[Source, ...]:
        return tuple(s for s in self.sources if s.enabled)


def config_path() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "manga-atlas" / "config.toml"


def load(path: Path | None = None) -> Settings:
    """Defaults, overridden by the TOML file when it exists. Unknown keys are an error."""
    path = path or config_path()
    if not path.exists():
        return Settings()
    with path.open("rb") as fh:
        raw: dict[str, Any] = tomllib.load(fh)
    known = {f.name for f in fields(Settings)}
    unknown = set(raw) - known
    if unknown:
        raise ValueError(f"unknown settings in {path}: {sorted(unknown)}")
    kinds = get_type_hints(Settings)
    return Settings(**{key: _coerce(key, kinds[key], value) for key, value in raw.items()})


def _coerce(key: str, kind: Any, value: Any) -> Any:
    """A TOML value as the field's type: lists become tuples (of Source for `sources`)."""
    origin = get_origin(kind)
    if origin in (UnionType, Union):
        if value is None:
            return None
        non_none = [arg for arg in get_args(kind) if arg is not type(None)]
        if len(non_none) == 1:
            return _coerce(key, non_none[0], value)
    if origin is tuple:
        if not isinstance(value, list):
            raise ValueError(f"setting {key} must be a list")
        item = get_args(kind)[0]
        return tuple(Source(**v) if item is Source else v for v in value)
    if kind is Path:
        return Path(value).expanduser()
    return value
