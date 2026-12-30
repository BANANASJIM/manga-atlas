// Frontend tunables and endpoint paths. Server-side settings live in config.py.

export const PAGE_SIZE = 48;
export const RESTORE_MAX = 480; // most items refetched to restore a deep scroll
export const CACHE_MAX = 8; // browse results kept for back/forward
export const CACHE_TTL_MS = 5 * 60_000;
export const SUGGEST_DELAY_MS = 90;
export const STATUS_POLL_MS = 30_000;
export const STATUS_WAIT_MS = 1500; // the work page renders without status after this
export const SCROLL_AHEAD_PX = 800; // start loading the next page this far before the end
export const FLASH_MS = 1500; // how long a one-off button message stays

export const SCORE_STEPS = [6, 7, 8];
export const FACET_VISIBLE = 8; // chips per facet group before 更多
export const USER_TAGS_VISIBLE = 8;
export const SOURCE_TAGS_VISIBLE = 8;
export const RELATION_VISIBLE = 6;
export const ALIAS_SEARCH_MAX = 4;
export const RELAX_MAX = 6; // conditions tried for the zero-result hint
export const RELAX_SHOW = 3;
export const PEOPLE_MAX = 300; // remembered author names
export const ORGANIZE_VISIBLE = 12; // 整理书架: entry titles per category before 更多

// Tag groups from the vocabulary, in panel order; region and status have their own facets.
export const DEFAULT_TAG_GROUP = 'tag'; // tags in no vocabulary group, and chips of unknown groups
// Tag sources beside Bangumi (labels in words.js), in work-page row order; the tags only a source
// gives form a facet group named after it.
export const TAG_SOURCES = ['jawiki', 'yurimiru'];
export const TAG_GROUPS = ['genre', 'audience', 'format', 'origin', DEFAULT_TAG_GROUP, ...TAG_SOURCES];
export const FACET_SKIP_GROUPS = ['region', 'status'];

export const SORTS = ['rank', 'heat', 'score', 'date', 'updated', 'fav', 'random'];
export const TEXT_SORT = 'rel';
export const DEFAULT_SORT = 'rank';
export const LIST_SEP = ',';
export const TINTS = 6; // placeholder cover tints: --tint-0 … --tint-5 in app.css

export const WRITE_HEADERS = { 'X-Atlas': '1' };

export const API = {
  search: '/api/search',
  rankings: '/api/rankings',
  suggest: '/api/suggest',
  status: '/api/status',
  checkMany: '/api/check',
  organize: '/api/organize',
  favorites: '/api/favorites',
  history: '/api/history',
  historyItem: (mangaId) => `/api/history/${mangaId}`,
  updates: '/api/updates',
  updatesRefresh: '/api/updates/refresh',
  updatesStatus: '/api/updates/status',
  work: (id) => `/api/work/${id}`,
  check: (id) => `/api/work/${id}/check`,
  favorite: (id) => `/api/favorites/${id}`,
  cover: (id) => `/cover/${id}`,
  readerManga: (mangaId, workId) =>
    `/api/reader/manga/${mangaId}${workId != null ? `?work=${encodeURIComponent(workId)}` : ''}`,
  readerRefresh: (mangaId, workId) =>
    `/api/reader/manga/${mangaId}/refresh${workId != null ? `?work=${encodeURIComponent(workId)}` : ''}`,
  readerPages: (chapterId, workId) =>
    `/api/reader/chapter/${chapterId}/pages${workId != null ? `?work=${encodeURIComponent(workId)}` : ''}`,
  readerProgress: (chapterId) => `/api/reader/chapter/${chapterId}/progress`,
  readerLibrary: (mangaId) => `/api/reader/manga/${mangaId}/library`,
  readerBatch: '/api/reader/chapters/batch',
  readerDownload: '/api/reader/chapters/download',
  readerSearch: '/api/reader/search',
  readerBind: '/api/reader/bind',
};

export const NEW_TAB = { target: '_blank', rel: 'noopener' }; // attributes of a link out of the app

export const READER_PREFS_KEY = 'manga-atlas.reader';
export const READER_GESTURES = {
  zoom: 2,
  doubleTapMs: 300,
  doubleTapRadius: 32,
  tapSlop: 18,
  swipeMin: 48,
  swipeRatio: 1.4,
  edgeFraction: 0.3,
};
export const PROGRESS_SAVE_MS = 700;
export const READER_HIDE_SCROLL_PX = 24;
export const PRELOAD_AHEAD = 3;
export const PULL_NEXT_TOUCH_PX = 72;
export const PULL_NEXT_WHEEL_PX = 260;
export const PULL_NEXT_WHEEL_GRACE_MS = 320;
export const PULL_NEXT_WHEEL_GAP_MS = 160;
export const PULL_NEXT_WHEEL_STEP_MAX = 120;
export const PULL_NEXT_WHEEL_ABSORB_MAX_MS = 700;
export const PULL_NEXT_RESET_MS = 900;
export const PULL_BOTTOM_SLOP_PX = 48;
export const PULL_TRUE_BOTTOM_PX = 4;
export const PULL_ARM_ZONE_PX = 240;
export const PULL_LOCK_PX = 10;
export const PULL_BACKTRACK_PX = 6;
export const PULL_HORIZONTAL_SLOP_PX = 48;
export const PULL_HORIZONTAL_RATIO = 1.25;
export const PULL_VISUAL_MAX_PX = 44;
export const PULL_NEXT_TOUCH_GUARD_MS = 350;
export const PULL_CLICK_SUPPRESS_MS = 400;
export const UPDATES_POLL_MS = 2000;
export const FAVORITE_STATUSES = ['reading', 'plan', 'done', 'hold'];

export const LINKS = {
  bgmSubject: (id) => `https://bgm.tv/subject/${id}`,
  read: (mangaId, workId) =>
    `/read/${mangaId}${workId != null ? `?work=${encodeURIComponent(workId)}` : ''}`,
  readChapter: (mangaId, chapterId, workId) =>
    `/read/${mangaId}/${chapterId}${workId != null ? `?work=${encodeURIComponent(workId)}` : ''}`,
  suwayomiRead: (id) => `/api/read/${id}`,
  suwayomiSearch: (base, q) => `${base}/sources/all/search?query=${encodeURIComponent(q)}`,
  suwayomiCategory: (base, id) => `${base}/library?tab=${id}`, // that category's tab of the library
};
