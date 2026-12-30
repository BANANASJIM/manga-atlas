// Built-in manga reader: chapter index (/read/:mangaId) and full-screen viewer (/read/:mangaId/:chapterId).

import * as api from './api.js';
import { cover } from './cards.js';
import { fill, h, icon, swap } from './dom.js';
import { navigate } from './router.js';
import {
  FLASH_MS,
  LINKS,
  PRELOAD_AHEAD,
  PROGRESS_SAVE_MS,
  PULL_ARM_ZONE_PX,
  PULL_BACKTRACK_PX,
  PULL_BOTTOM_SLOP_PX,
  PULL_CLICK_SUPPRESS_MS,
  PULL_HORIZONTAL_RATIO,
  PULL_HORIZONTAL_SLOP_PX,
  PULL_LOCK_PX,
  PULL_NEXT_RESET_MS,
  PULL_NEXT_TOUCH_GUARD_MS,
  PULL_NEXT_TOUCH_PX,
  PULL_NEXT_WHEEL_ABSORB_MAX_MS,
  PULL_NEXT_WHEEL_GAP_MS,
  PULL_NEXT_WHEEL_GRACE_MS,
  PULL_NEXT_WHEEL_PX,
  PULL_NEXT_WHEEL_STEP_MAX,
  PULL_TRUE_BOTTOM_PX,
  PULL_VISUAL_MAX_PX,
  READER_GESTURES,
  READER_HIDE_SCROLL_PX,
  READER_PREFS_KEY,
} from './settings.js';
import { shell } from './shell.js';
import { setFavorite } from './store.js';
import { shortDate, W } from './words.js';

const MODES = ['vertical', 'rtl', 'ltr', 'spread'];
const FITS = ['width', 'height', 'compact'];
const BGS = ['black', 'gray', 'light'];
const PREFETCH_TTL_MS = 60_000;
const PREFETCH_MAX = 4;
const DEFAULT_PREFS = {
  mode: 'vertical',
  fit: 'width',
  bg: 'black',
  brightness: 100,
  coverOffset: true,
  desc: false,
  perManga: {},
};

let progressChain = null;
const pendingProgress = new Map();
const prefetchedChapters = new Map(); // key -> { at, data, promise }
let pendingChapter = null;
let wheelAbsorber = null;

function stopWheelAbsorber() {
  if (!wheelAbsorber) return;
  const { fn, idle, cap, release } = wheelAbsorber;
  wheelAbsorber = null;
  clearTimeout(idle);
  clearTimeout(cap);
  window.removeEventListener('wheel', fn, { capture: true });
  window.removeEventListener('pointerdown', release, { capture: true });
  window.removeEventListener('touchstart', release, { capture: true });
}

function absorbWheelMomentum() {
  stopWheelAbsorber();
  const release = () => stopWheelAbsorber();
  const fn = (e) => {
    if (e.ctrlKey || e.deltaY <= 0) {
      stopWheelAbsorber();
      return;
    }
    e.preventDefault();
    if (wheelAbsorber) {
      clearTimeout(wheelAbsorber.idle);
      wheelAbsorber.idle = setTimeout(release, PULL_NEXT_WHEEL_GAP_MS);
    }
  };
  wheelAbsorber = {
    fn,
    release,
    idle: setTimeout(release, PULL_NEXT_WHEEL_GAP_MS),
    cap: setTimeout(release, PULL_NEXT_WHEEL_ABSORB_MAX_MS),
  };
  window.addEventListener('wheel', fn, { passive: false, capture: true });
  window.addEventListener('pointerdown', release, { passive: true, capture: true });
  window.addEventListener('touchstart', release, { passive: true, capture: true });
}

function prefetchKey(mangaId, chapterId, workId) {
  return `${mangaId}:${chapterId}:${workId ?? ''}`;
}

export function clearPrefetch() {
  prefetchedChapters.clear();
}

function markPrefetchedChapterRead(chapterId) {
  const markRead = (data) => {
    const ch = data.chapters?.find((c) => c.id === chapterId);
    if (ch) ch.is_read = true;
    if (data.chapter?.id === chapterId) data.chapter.is_read = true;
  };
  for (const entry of prefetchedChapters.values()) {
    if (entry.data) markRead(entry.data);
    else entry.promise.then(markRead, () => {});
  }
}

function takePrefetch(key) {
  const entry = prefetchedChapters.get(key);
  if (!entry) return null;
  prefetchedChapters.delete(key);
  return Date.now() - entry.at <= PREFETCH_TTL_MS ? entry : null;
}

function storePrefetch(key, entry) {
  prefetchedChapters.delete(key);
  prefetchedChapters.set(key, entry);
  while (prefetchedChapters.size > PREFETCH_MAX) {
    prefetchedChapters.delete(prefetchedChapters.keys().next().value);
  }
}

function enqueueProgress(fn) {
  const next = (progressChain ? progressChain.then(fn) : fn()).finally(() => {
    if (progressChain === next) progressChain = null;
  });
  progressChain = next;
}

function loadPrefs() {
  try {
    const raw = JSON.parse(localStorage.getItem(READER_PREFS_KEY) || '{}');
    const bright = Number(raw.brightness);
    return {
      mode: MODES.includes(raw.mode) ? raw.mode : DEFAULT_PREFS.mode,
      fit: FITS.includes(raw.fit) ? raw.fit : DEFAULT_PREFS.fit,
      bg: BGS.includes(raw.bg) ? raw.bg : DEFAULT_PREFS.bg,
      brightness: Number.isFinite(bright) ? Math.min(100, Math.max(50, Math.round(bright))) : 100,
      coverOffset: raw.coverOffset !== false,
      desc: Boolean(raw.desc),
      perManga: raw.perManga && typeof raw.perManga === 'object' ? raw.perManga : {},
    };
  } catch {
    return { ...DEFAULT_PREFS, perManga: {} };
  }
}

function savePrefs(prefs) {
  try {
    const entries = Object.entries(prefs.perManga || {});
    const trimmed = entries.length > 200 ? Object.fromEntries(entries.slice(-200)) : prefs.perManga;
    localStorage.setItem(READER_PREFS_KEY, JSON.stringify({ ...prefs, perManga: trimmed }));
  } catch {
    // Ignore storage errors in private mode.
  }
}

function modeFor(prefs, mangaId) {
  const saved = prefs.perManga?.[String(mangaId)];
  return MODES.includes(saved) ? saved : prefs.mode;
}

function setModeFor(prefs, mangaId, mode) {
  prefs.mode = mode;
  prefs.perManga = { ...(prefs.perManga || {}), [String(mangaId)]: mode };
  savePrefs(prefs);
}

function workParam(loc) {
  const raw = new URLSearchParams(loc.search).get('work');
  if (!raw || !/^\d+$/.test(raw)) return null;
  return Number(raw);
}

function matchChapterByNumber(chapters, currentCh) {
  if (!chapters?.length) return null;
  if (currentCh?.chapter_number != null) {
    const exact = chapters.find((c) => c.chapter_number === currentCh.chapter_number);
    if (exact) return exact;
    let best = null;
    let bestDiff = Infinity;
    for (const c of chapters) {
      if (c.chapter_number == null) continue;
      const diff = Math.abs(c.chapter_number - currentCh.chapter_number);
      if (diff < bestDiff) {
        bestDiff = diff;
        best = c;
      }
    }
    if (best) return best;
  }
  const idx = Math.min(chapters.length - 1, Math.max(0, (currentCh?.source_order || 1) - 1));
  return chapters[idx];
}

function nextResumeId(chapters) {
  if (!chapters.length) return null;
  return (chapters.find((c) => !c.is_read) || chapters.at(-1)).id;
}

function centerChapter(row) {
  const list = row.closest('.rd-ch-list');
  if (!list) {
    row.scrollIntoView({ block: 'center' });
    return;
  }
  // Keep the underlying page stationary when navigating the fixed drawer.
  const offset = row.getBoundingClientRect().top - list.getBoundingClientRect().top;
  list.scrollTop += offset - (list.clientHeight - row.offsetHeight) / 2;
}

// Keep the same rows while typing. The chapter index also retains the filter across updates.
function chapterFilter(chapters, list, state, currentId, onClose) {
  const rows = Array.from(list.children);
  const names = chapters.map((ch) => [ch.name, ch.chapter_number, ch.name ? '' : ch.source_order]
    .join(' ').normalize('NFKC').toLowerCase());
  const empty = h('p.ch-no-match', { role: 'status' });
  const input = h('input', {
    type: 'search',
    value: state.query,
    placeholder: W.reader.findChapter,
    'aria-label': W.reader.findChapter,
    onkeydown: (e) => {
      if (e.key !== 'Escape' || e.isComposing) return;
      e.preventDefault();
      e.stopPropagation();
      if (input.value) {
        state.query = input.value = '';
        filter();
      } else if (onClose) onClose();
      else input.blur();
    },
    oninput: () => {
      state.query = input.value;
      filter();
    },
  });
  const bookmarks = h('button.ch-filter-btn', {
    type: 'button',
    title: W.reader.showBookmarks,
    'aria-label': W.reader.showBookmarks,
    onclick: () => {
      state.bookmarks = !state.bookmarks;
      filter();
    },
  }, icon('star'));
  const current = rows[chapters.findIndex((ch) => ch.id === currentId)];
  const locate = current && h('button.ch-filter-btn', {
    type: 'button',
    title: W.reader.jumpCurrent,
    'aria-label': W.reader.jumpCurrent,
    onclick: () => {
      state.query = input.value = '';
      state.bookmarks = false;
      filter();
      centerChapter(current);
    },
  }, icon('locate'));

  function filter() {
    const term = state.query.trim().normalize('NFKC').toLowerCase();
    let matches = 0;
    rows.forEach((row, i) => {
      row.hidden = (state.bookmarks && !chapters[i].is_bookmarked) || !names[i].includes(term);
      if (!row.hidden) matches++;
    });
    bookmarks.setAttribute('aria-pressed', String(state.bookmarks));
    list.hidden = matches === 0;
    empty.hidden = matches > 0;
    empty.textContent = matches ? '' : W.reader.noChapterMatch;
    list.scrollTop = 0;
  }

  filter();
  return [
    h('div.ch-filter', null, h('label.ch-search', null, icon('search'), input), bookmarks, locate),
    empty,
    list,
  ];
}

// ---- Chapter list view (/read/:mangaId) ----

export function renderReaderIndex(root, mangaId, loc) {
  const ctrl = new AbortController();
  const askedWork = workParam(loc);
  const prefs = loadPrefs();
  let data = null;
  let refreshing = false;
  let refreshError = '';
  let cacheNotice = '';
  let cacheTimer = null;
  const filters = { query: '', bookmarks: false };

  shell.setQuery('');
  shell.setSwitches(null);
  shell.setActiveTab('');
  shell.setReaderMode(false);

  load(true);

  return {
    cleanup() {
      clearTimeout(cacheTimer);
      ctrl.abort();
    },
  };

  async function load(autoFetch) {
    refreshError = '';
    swap(root, h('div.empty', null, h('p.empty-title', null, W.reader.loadingChapters)));
    try {
      data = await api.readerManga(mangaId, askedWork, ctrl.signal);
    } catch (err) {
      if (!ctrl.signal.aborted) drawError(err);
      return;
    }
    if (ctrl.signal.aborted) return;
    if (!data.chapters.length && autoFetch) {
      await doRefresh();
      return;
    }
    draw();
    window.scrollTo(0, 0);
  }

  async function doRefresh() {
    if (refreshing) return;
    refreshing = true;
    refreshError = '';
    if (data) draw();
    try {
      data = await api.readerRefresh(mangaId, askedWork, ctrl.signal);
      clearPrefetch();
    } catch (err) {
      refreshing = false;
      if (!ctrl.signal.aborted) {
        if (data) {
          refreshError = err?.status === 503 ? err?.detail || W.reader.suwayomiDown : err?.detail || W.failed;
          draw();
        } else {
          drawError(err);
        }
      }
      return;
    }
    refreshing = false;
    if (!ctrl.signal.aborted) draw();
  }

  function drawError(err) {
    const msg = err?.status === 503 ? err?.detail || W.reader.suwayomiDown : err?.detail || W.failed;
    swap(
      root,
      h(
        'div.empty',
        null,
        h('p.empty-title', null, msg),
        h('button.btn', { type: 'button', onclick: () => load(false) }, W.retry),
      ),
    );
  }

  function draw() {
    const { manga, work, chapters, resume_chapter_id: resumeId, alt_sources: altSources = [] } = data;
    const title = work?.title || manga.title;
    const workId = work?.id ?? askedWork;
    const batchN = data.download_batch || 5;
    const batchMax = data.batch_max || 500;
    document.title = `${title} · ${W.brand}`;

    const resumeCh = chapters.find((c) => c.id === resumeId) || chapters[0] || null;
    const hasProgress = Boolean(data.progress || chapters.some((c) => c.last_read_at || c.is_read));

    const libBtn = h(
      `button.btn${manga.in_library ? '.on' : ''}`,
      {
        type: 'button',
        onclick: async () => {
          const next = !manga.in_library;
          libBtn.disabled = true;
          try {
            await api.toggleLibrary(manga.id, next);
            if (ctrl.signal.aborted) return;
            manga.in_library = next;
            clearPrefetch();
            draw();
          } catch {
            if (!ctrl.signal.aborted) libBtn.disabled = false;
          }
        },
      },
      icon('bookmark'),
      manga.in_library ? W.reader.inLibrary : W.reader.addLibrary,
    );

    const favBtn = work
      ? h(
          `button.btn.fav-toggle${work.favorite ? '.on' : ''}`,
          {
            type: 'button',
            onclick: async () => {
              const next = !work.favorite;
              favBtn.disabled = true;
              try {
                await api.favorite(work.id, next);
                if (ctrl.signal.aborted) return;
                work.favorite = next;
                setFavorite(work.id, next);
                clearPrefetch();
                draw();
              } catch {
                if (!ctrl.signal.aborted) favBtn.disabled = false;
              }
            },
          },
          h('span.mark', { 'aria-hidden': 'true' }, W.fav.mark[work.favorite ? 'on' : 'off']),
          W.fav.label[work.favorite ? 'on' : 'off'],
        )
      : null;

    const refreshBtn = h(
      'button.btn',
      { type: 'button', disabled: refreshing, onclick: doRefresh },
      icon('refresh'),
      refreshing ? W.reader.refreshing : W.reader.refresh,
    );

    const nextUnread = chapters.filter((c) => !c.is_read && !c.is_downloaded).slice(0, batchN);
    const cacheBtn = chapters.length
      ? h(
          'button.btn',
          {
            type: 'button',
            disabled: Boolean(cacheNotice) || !nextUnread.length,
            onclick: async () => {
              const ids = nextUnread.map((c) => c.id);
              if (!ids.length) return;
              cacheBtn.disabled = true;
              try {
                const res = await api.downloadChapters(ids);
                if (ctrl.signal.aborted) return;
                cacheNotice = W.reader.caching(res.queued || ids.length);
                draw();
                clearTimeout(cacheTimer);
                cacheTimer = setTimeout(() => {
                  if (!ctrl.signal.aborted) {
                    cacheNotice = '';
                    draw();
                  }
                }, FLASH_MS * 2);
              } catch {
                if (!ctrl.signal.aborted) cacheBtn.disabled = false;
              }
            },
          },
          icon('download'),
          cacheNotice || (nextUnread.length ? W.reader.cacheNext(nextUnread.length) : W.reader.allCached),
        )
      : null;

    const altSelect = altSources.length
      ? h(
          'select.status-select.alt-source-select',
          {
            'aria-label': W.reader.switchSource,
            onchange: (e) => {
              const targetMid = Number(e.target.value);
              if (targetMid && targetMid !== manga.id) {
                navigate(LINKS.read(targetMid, workId));
              }
            },
          },
          h('option', { value: manga.id, selected: true }, `${W.reader.switchSource}：${manga.source_name}`),
          altSources.map((s) => h('option', { value: s.manga_id }, s.source_name)),
        )
      : null;

    const orderBtn = h(
      'button.link-btn',
      {
        type: 'button',
        onclick: () => {
          prefs.desc = !prefs.desc;
          savePrefs(prefs);
          draw();
        },
      },
      icon('order'),
      prefs.desc ? W.reader.orderDesc : W.reader.orderAsc,
    );

    const firstUnread = chapters.findIndex((ch) => !ch.is_read);
    const rows = chapters.map((ch, i) =>
      chapterRow(ch, manga.id, workId, ch.id === resumeId, chapters, batchMax, i, firstUnread),
    );
    const ordered = prefs.desc ? [...chapters].reverse() : chapters;
    const list = h('ul.ch-list', null, prefs.desc ? rows.reverse() : rows);
    const meta = [manga.source_name, manga.author, chapters.length ? W.reader.chapterCount(chapters.length) : '']
      .filter(Boolean)
      .join(` ${W.sep} `);

    swap(
      root,
      h(
        'article.ch-page',
        null,
        workId
          ? h(
              'nav.work-nav',
              null,
              h('a.back', { href: `/work/${workId}`, 'data-link': '' }, icon('left'), W.reader.backWork),
            )
          : null,
        h(
          'header.ch-hero',
          null,
          cover({ id: workId || manga.id, title, cover: manga.cover }, 'small'),
          h(
            'div.ch-hero-body',
            null,
            h('h1.ch-title', null, title),
            manga.title && manga.title !== title ? h('p.aliases', null, manga.title) : null,
            meta ? h('p.ch-meta', null, meta) : null,
          ),
          h(
            'div.ch-actions',
            null,
            resumeCh
              ? h(
                  'a.btn.primary.ch-start',
                  { href: LINKS.readChapter(manga.id, resumeCh.id, workId), 'data-link': '' },
                  icon('book'),
                  h('span', null, hasProgress ? W.reader.continueRead(resumeCh.name) : W.reader.startRead),
                )
              : null,
            libBtn,
            favBtn,
            cacheBtn,
            refreshBtn,
            altSelect,
          ),
        ),
        refreshError
          ? h(
              'div.ch-err',
              { role: 'status' },
              h('span', null, refreshError),
              h('button.link-btn', { type: 'button', onclick: doRefresh }, W.retry),
            )
          : null,
        h(
          'section.ch-section',
          null,
          h(
            'div.ch-sec-head',
            null,
            h('h2', null, W.reader.chapters, h('span.n', null, chapters.length)),
            orderBtn,
          ),
          ordered.length
            ? chapterFilter(ordered, list, filters, resumeId)
            : h('p.empty-sub', null, W.reader.emptyChapters),
        ),
      ),
    );
  }

  function chapterRow(ch, mid, workId, isResume, ascChapters, batchMax, chIdx, firstUnread) {
    const tag = ch.is_read
      ? h('span.ch-tag.done', null, W.reader.readTag)
      : ch.last_page_read > 0
        ? h('span.ch-tag.reading', null, W.reader.readingTag(ch.last_page_read, ch.page_count))
        : null;
    const sub = [ch.upload_date ? shortDate(ch.upload_date) : '', ch.scanlator, ch.is_downloaded ? W.reader.downloaded : '']
      .filter(Boolean)
      .join(` ${W.sep} `);

    const bmBtn = h(
      `button.ch-act${ch.is_bookmarked ? '.on' : ''}`,
      {
        type: 'button',
        title: ch.is_bookmarked ? W.reader.bookmarked : W.reader.bookmark,
        'aria-label': ch.is_bookmarked ? W.reader.bookmarked : W.reader.bookmark,
        onclick: async (e) => {
          e.preventDefault();
          e.stopPropagation();
          bmBtn.disabled = true;
          const next = !ch.is_bookmarked;
          try {
            await api.batchChapters([ch.id], { is_bookmarked: next });
            if (ctrl.signal.aborted) return;
            ch.is_bookmarked = next;
            clearPrefetch();
            draw();
          } catch {
            if (!ctrl.signal.aborted) bmBtn.disabled = false;
          }
        },
      },
      ch.is_bookmarked ? W.fav.mark.on : W.fav.mark.off,
    );

    const hasUnreadBefore = firstUnread >= 0 && firstUnread <= chIdx;
    const markBtn = h(
      'button.ch-act',
      {
        type: 'button',
        disabled: !hasUnreadBefore,
        title: W.reader.markUpTo,
        'aria-label': W.reader.markUpTo,
        onclick: async (e) => {
          e.preventDefault();
          e.stopPropagation();
          const toMark = ascChapters.slice(0, chIdx + 1).filter((c) => !c.is_read);
          if (!toMark.length) return;
          markBtn.disabled = true;
          try {
            const ids = toMark.map((c) => c.id);
            for (let i = 0; i < ids.length; i += batchMax) {
              await api.batchChapters(ids.slice(i, i + batchMax), { is_read: true });
            }
            if (ctrl.signal.aborted) return;
            for (const c of toMark) c.is_read = true;
            data.resume_chapter_id = nextResumeId(ascChapters);
            clearPrefetch();
            draw();
          } catch {
            if (!ctrl.signal.aborted) markBtn.disabled = false;
          }
        },
      },
      icon('checkAll'),
    );

    return h(
      `li.ch-item${ch.is_read ? '.read' : ''}${isResume ? '.resume' : ''}`,
      { 'data-chapter-id': ch.id },
      h(
        'a.ch-link',
        { href: LINKS.readChapter(mid, ch.id, workId), 'data-link': '' },
        h(
          'span.ch-link-main',
          null,
          h('span.ch-name', null, ch.name || `#${ch.source_order}`),
          sub ? h('span.ch-sub', null, sub) : null,
        ),
        tag,
      ),
      h('div.ch-row-acts', null, bmBtn, markBtn),
    );
  }
}

// ---- Full-screen chapter viewer (/read/:mangaId/:chapterId) ----

export function renderReaderChapter(root, mangaId, chapterId, loc) {
  const ctrl = new AbortController();
  const askedWork = workParam(loc);
  const transition = pendingChapter?.id === chapterId ? pendingChapter : null;
  const forceStart = transition?.fromStart;
  pendingChapter = null;
  const prefs = loadPrefs();
  let mode = modeFor(prefs, mangaId);
  let data = null;
  let pages = [];
  let currentPage = 0;
  let hudVisible = transition?.hudVisible ?? true;
  let hudScrollStart = null;
  let previousScrollY = 0;
  let seeking = false;
  let noticeTimer = null;
  let drawerOpen = false;
  let settingsOpen = false;
  let saveTimer = null;
  let clickTimer = null;
  let lastSavedKey = '';
  let scrollRaf = 0;
  let initialRaf = 0;
  let ready = false;
  let navigating = false;
  let userScrolled = false;
  let verticalPages = [];
  let pageOffset = 0;
  let positionedY = null;
  let pullTouch = null;
  let pullMoveListening = false;
  let scrollGuardUntil = 0;
  let suppressClickUntil = 0;
  let wasAtBottom = false;
  let lastBottomScrollY = null;
  let lastViewportWidth = window.innerWidth;
  let lastViewportHeight = Math.round(window.visualViewport?.height ?? window.innerHeight);
  let wheelPull = 0;
  let bottomSince = 0;
  let lastWheelAt = 0;
  let wheelArmed = false;
  let wheelResetTimer = null;
  let zoomOn = false;
  let panX = 0;
  let panY = 0;
  let nextPrefetched = false;
  const widePages = new Set();
  const preloaded = new Set();
  const els = {};
  // Short panels can expose more pages than the normal preload window.
  const visiblePages = new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      if (isIntersecting && target.isConnected) loadVerticalPage(Number(target.dataset.page));
    }
  });
  // Tabbing through the toolbar must never scroll an unseen chapter ending into view.
  const endButtons = new IntersectionObserver((entries) => {
    for (const entry of entries) entry.target.tabIndex = entry.isIntersecting ? 0 : -1;
  });

  shell.setQuery('');
  shell.setSwitches(null);
  shell.setActiveTab('');
  shell.setReaderMode(true);
  window.scrollTo({ top: 0, left: 0, behavior: 'instant' });

  const zoomedViewport = () => (window.visualViewport?.scale ?? 1) > 1.05;
  const bottomGap = () => {
    const docHeight = document.documentElement.scrollHeight;
    const layoutBottom = window.scrollY + window.innerHeight;
    const vv = window.visualViewport;
    const viewBottom = vv && !zoomedViewport()
      ? Math.max(layoutBottom, vv.pageTop + vv.height)
      : vv
        ? vv.pageTop + vv.height
        : layoutBottom;
    return Math.max(0, docHeight - viewBottom);
  };
  const bottomSlop = () => {
    const pad = els.vertical ? parseFloat(getComputedStyle(els.vertical).paddingBottom) || 0 : 0;
    return Math.max(PULL_BOTTOM_SLOP_PX, Math.round(pad + 18));
  };
  const atBottom = () => bottomGap() <= bottomSlop();
  // A retry or a mode switch can invalidate a previously loaded page.
  const lastPageSettled = () =>
    Boolean(els.stage?.querySelector(`.rd-page[data-page="${pages.length - 1}"].loaded`)) &&
    (mode !== 'spread' || !els.stage.querySelector('.rd-page:not(.loaded)'));
  const canScrollReader = () =>
    mode === 'vertical' && ready && !navigating && !drawerOpen && !settingsOpen && !seeking && !zoomedViewport();
  const canPullNext = () =>
    canScrollReader() && data?.next_chapter_id && currentPage === pages.length - 1 && lastPageSettled();
  const canSelectLast = () =>
    canScrollReader() && currentPage < pages.length - 1 && (positionedY !== null || window.scrollY === 0) && atBottom();
  const guardActive = () => scrollGuardUntil > 0 && Date.now() < scrollGuardUntil && !userScrolled;
  const nextChapterName = () =>
    data?.chapters?.find((c) => c.id === data.next_chapter_id)?.name || '';

  function cancelInitialFrames() {
    if (initialRaf) {
      cancelAnimationFrame(initialRaf);
      initialRaf = 0;
    }
    document.documentElement.style.overflow = '';
    document.body.style.overflow = '';
  }

  function flushVerticalPage() {
    if (mode !== 'vertical' || !ready) return;
    if (scrollRaf) {
      cancelAnimationFrame(scrollRaf);
      scrollRaf = 0;
      updateVerticalPage();
    } else if (positionedY === null && currentPage < pages.length - 1 && atBottom()) {
      updateVerticalPage();
    }
  }

  function shouldArmPullMove() {
    if (!canScrollReader() || !pages.length) return false;
    if (!data?.next_chapter_id && currentPage >= pages.length - 1) return false;
    return bottomGap() <= PULL_ARM_ZONE_PX;
  }

  function syncPullListener() {
    const want = Boolean(pullTouch) || shouldArmPullMove();
    if (want === pullMoveListening) return;
    pullMoveListening = want;
    if (want) {
      window.addEventListener('touchmove', onPullTouchMove, { passive: false });
    } else {
      window.removeEventListener('touchmove', onPullTouchMove);
    }
  }

  function armBottomIfIdle() {
    if (mode !== 'vertical' || !ready || !atBottom()) return;
    const now = Date.now();
    if (!bottomSince) bottomSince = now;
    if (now - lastWheelAt >= PULL_NEXT_WHEEL_GAP_MS) {
      wheelArmed = true;
      bottomSince = Math.min(bottomSince, now - PULL_NEXT_WHEEL_GRACE_MS);
    }
  }

  function setReady(val) {
    ready = val;
    els.root?.classList.toggle('is-ready', val);
    if (val) {
      previousScrollY = window.scrollY;
      lastViewportWidth = window.innerWidth;
      lastViewportHeight = Math.round(window.visualViewport?.height ?? window.innerHeight);
      if (mode === 'vertical' && !guardActive() && window.scrollY > 0 && positionedY === null) {
        updateVerticalPage();
      }
      wasAtBottom = mode === 'vertical' && atBottom();
      lastBottomScrollY = wasAtBottom ? window.scrollY : null;
      if (mode === 'vertical' && pages.length) updateEndVisibility();
      armBottomIfIdle();
      syncPullListener();
      for (const wrap of verticalPages) {
        if (!wrap.firstChild) visiblePages.observe(wrap);
      }
    } else {
      syncPullListener();
    }
  }

  function mountVerticalPosition(killBounce) {
    cancelInitialFrames();
    // Lock the placeholder height for this layout. A toolbar resize otherwise
    // multiplies the viewport delta by every unloaded page above the reader.
    if (verticalPages.length) {
      const height = getComputedStyle(verticalPages[0]).minHeight;
      els.stage.style.setProperty('--rd-placeholder-height', height);
    }
    pageOffset = 0;
    positionedY = null;
    scrollGuardUntil = killBounce && currentPage === 0 ? Date.now() + PULL_NEXT_TOUCH_GUARD_MS : 0;
    setReady(false);
    if (currentPage > 0) {
      jumpToPage(currentPage, false);
    } else if (killBounce) {
      // Flush any lingering compositor fling or rubber-band synchronously without blocking input.
      document.documentElement.style.overflow = 'hidden';
      document.body.style.overflow = 'hidden';
      window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
      void document.documentElement.offsetHeight;
      document.documentElement.style.overflow = '';
      document.body.style.overflow = '';
    } else {
      window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
    }
    initialRaf = requestAnimationFrame(() => {
      initialRaf = 0;
      if (ctrl.signal.aborted || mode !== 'vertical') return;
      if (!userScrolled) {
        if (currentPage > 0) jumpToPage(currentPage, false);
        else if (guardActive() && window.scrollY !== 0) {
          window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
        }
      }
      setReady(true);
    });
  }

  function paintPull(ratio, touchGesture, rawPx = 0) {
    if (els.vertical) {
      const lift = touchGesture && rawPx > 0
        ? Math.min(PULL_VISUAL_MAX_PX, Math.round((rawPx * 0.35) / (1 + rawPx / 320)))
        : 0;
      els.vertical.classList.toggle('pulling', lift > 0);
      els.vertical.style.transform = lift > 0 ? `translateY(${-lift}px)` : '';
    }
    if (!els.pullHint) return;
    const clamped = Math.max(0, Math.min(1, ratio));
    els.pullHint.classList.toggle('active', touchGesture && clamped > 0);
    els.pullHint.classList.toggle('ready', clamped >= 1);
    if (els.pullFill) els.pullFill.style.transform = `scaleX(${clamped.toFixed(3)})`;
    if (els.pullText) {
      const name = nextChapterName();
      if (navigating) els.pullText.textContent = W.reader.pullNextGoing;
      else if (clamped >= 1) {
        els.pullText.textContent = touchGesture ? W.reader.pullNextReady(name) : W.reader.pullNextGoing;
      } else {
        els.pullText.textContent = W.reader.pullNext(name);
      }
    }
  }

  function resetPull() {
    pullTouch = null;
    wheelPull = 0;
    clearTimeout(wheelResetTimer);
    paintPull(0, false);
    syncPullListener();
  }

  const onPageHide = () => flushProgress();
  const onVisibility = () => {
    if (document.visibilityState === 'hidden') onPageHide();
  };
  function trackScrollIntent() {
    if (!canScrollReader()) return;
    scrollGuardUntil = 0;
    userScrolled = true;
    // A passive wheel callback can already see the destination of the first tick.
    if (hudVisible) hudScrollStart ??= previousScrollY;
  }
  const onPointerDownGuard = () => {
    scrollGuardUntil = 0;
  };
  const touchTargetEl = (e) => (e.target instanceof Element ? e.target : e.target?.parentElement);
  const touchY = (t) => (Number.isFinite(t.screenY) && (t.screenY !== 0 || t.clientY === 0) ? t.screenY : t.clientY);
  const onTouchIntent = (e) => {
    if (e.touches.length === 1 && !touchTargetEl(e)?.closest('input,button,a')) {
      scrollGuardUntil = 0;
      trackScrollIntent();
    }
  };
  const onWheel = (e) => {
    if (e.defaultPrevented) return;
    scrollGuardUntil = 0;
    if (!e.ctrlKey) trackScrollIntent();
    const now = Date.now();
    const gap = now - lastWheelAt;
    lastWheelAt = now;
    if (e.ctrlKey) return;
    if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
      if (wheelPull > 0) resetPull();
      return;
    }
    flushVerticalPage();
    if (e.deltaY > 0 && canSelectLast()) {
      // A previous jump was clamped to the bottom. Consume this gesture on the last page.
      jumpToPage(pages.length - 1, true);
      bottomSince = now;
      wheelArmed = false;
      return;
    }
    if (!canPullNext()) return;
    if (e.deltaY <= 0 || !atBottom()) {
      if (wheelPull > 0) {
        wheelPull = 0;
        clearTimeout(wheelResetTimer);
        paintPull(0, false);
      }
      if (!atBottom()) {
        bottomSince = 0;
        wheelArmed = false;
      }
      return;
    }
    if (!bottomSince) bottomSince = now;
    if (!wheelArmed) {
      if (gap >= PULL_NEXT_WHEEL_GAP_MS && now - bottomSince >= PULL_NEXT_WHEEL_GRACE_MS) {
        wheelArmed = true;
      } else {
        // Keep grace window pushed while continuous arrival inertia is still firing.
        if (gap < PULL_NEXT_WHEEL_GAP_MS) bottomSince = now;
        return;
      }
    }
    const unit = e.deltaMode === 1 ? 24 : e.deltaMode === 2 ? 300 : 1;
    wheelPull += Math.min(PULL_NEXT_WHEEL_STEP_MAX, Math.max(0, e.deltaY * unit));
    paintPull(wheelPull / PULL_NEXT_WHEEL_PX, false);
    clearTimeout(wheelResetTimer);
    if (wheelPull >= PULL_NEXT_WHEEL_PX) {
      wheelPull = 0;
      paintPull(1, false);
      absorbWheelMomentum();
      goChapter(data.next_chapter_id, { markCurrentRead: true, fromStart: true });
      return;
    }
    wheelResetTimer = setTimeout(() => {
      wheelPull = 0;
      if (!pullTouch && !navigating) paintPull(0, false);
    }, PULL_NEXT_RESET_MS);
  };
  const onTouchStart = (e) => {
    scrollGuardUntil = 0;
    if (e.touches.length !== 1) {
      if (pullTouch) resetPull();
      return;
    }
    flushVerticalPage();
    const selectLast = canSelectLast();
    if (!selectLast && !canPullNext()) {
      if (pullTouch) resetPull();
      return;
    }
    const targetEl = touchTargetEl(e);
    if (
      targetEl &&
      (targetEl.closest('input, select, header, footer, aside, [role="dialog"], .rd-zoom-tag') ||
        (targetEl.closest('button, a') && !targetEl.closest('.rd-end-nav')))
    ) {
      if (pullTouch) resetPull();
      return;
    }
    if (!atBottom()) {
      if (pullTouch) resetPull();
      return;
    }
    const t = e.touches[0];
    const y = touchY(t);
    pullTouch = {
      id: t.identifier,
      startX: t.clientX,
      startY: y,
      anchorY: y,
      px: 0,
      atTrueBottom: bottomGap() <= PULL_TRUE_BOTTOM_PX,
      locked: false,
      prevented: false,
      selectLast,
    };
    syncPullListener();
  };
  const onPullTouchMove = (e) => {
    if (!pullTouch) return;
    if (e.touches.length !== 1 || !(pullTouch.selectLast ? canSelectLast() : canPullNext())) {
      resetPull();
      return;
    }
    const t = Array.from(e.touches).find((p) => p.identifier === pullTouch.id) || e.touches[0];
    const y = touchY(t);
    const dx = Math.abs(t.clientX - pullTouch.startX);
    const dyFromStart = pullTouch.startY - y;
    // Never fight downward finger motion (scrolling back up into the chapter).
    if (dyFromStart < -PULL_BACKTRACK_PX) {
      resetPull();
      return;
    }
    if (!pullTouch.atTrueBottom) {
      if (bottomGap() > bottomSlop() + PULL_BACKTRACK_PX) {
        resetPull();
        return;
      }
      if (bottomGap() <= PULL_TRUE_BOTTOM_PX) {
        pullTouch.atTrueBottom = true;
        pullTouch.anchorY = y;
        pullTouch.startY = y;
        pullTouch.startX = t.clientX;
      }
      return;
    }
    if (y > pullTouch.anchorY) pullTouch.anchorY = y;
    const px = Math.max(0, pullTouch.anchorY - y);
    if (!pullTouch.locked) {
      if (bottomGap() > PULL_TRUE_BOTTOM_PX + PULL_BACKTRACK_PX) {
        resetPull();
        return;
      }
      if (dx > Math.max(PULL_HORIZONTAL_SLOP_PX, px * PULL_HORIZONTAL_RATIO)) {
        resetPull();
        return;
      }
      if (px >= PULL_LOCK_PX && px >= dx * 1.1) {
        pullTouch.locked = true;
      }
    }
    if (pullTouch.locked) {
      if (e.cancelable) {
        e.preventDefault();
        pullTouch.prevented = true;
      }
      if (px > 0 && dx > Math.max(PULL_HORIZONTAL_SLOP_PX * 1.6, px * PULL_HORIZONTAL_RATIO)) {
        resetPull();
        return;
      }
      pullTouch.px = px;
      if (!pullTouch.selectLast) {
        paintPull(pullTouch.px / PULL_NEXT_TOUCH_PX, true, pullTouch.prevented ? pullTouch.px : 0);
      }
    }
  };
  const onTouchEnd = (e) => {
    if (!pullTouch) return;
    if (e.type === 'touchend' && e.touches.length > 0) {
      resetPull();
      return;
    }
    const { px, locked, selectLast } = pullTouch;
    const reached = e.type === 'touchend' && px >= PULL_NEXT_TOUCH_PX && (locked || atBottom());
    pullTouch = null;
    syncPullListener();
    if (locked) suppressClickUntil = Date.now() + PULL_CLICK_SUPPRESS_MS;
    if (selectLast) {
      paintPull(0, false);
      if (reached && canSelectLast()) {
        userScrolled = true;
        jumpToPage(pages.length - 1, true);
      }
    } else if (reached && canPullNext()) {
      paintPull(1, false);
      goChapter(data.next_chapter_id, { markCurrentRead: true, fromStart: true });
    } else {
      paintPull(0, false);
    }
  };
  const onScroll = () => {
    if (mode !== 'vertical') return;
    if (guardActive()) {
      if (window.scrollY !== 0) window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
      return;
    }
    if (!ready) return;
    previousScrollY = window.scrollY;
    if (hudScrollStart != null && Math.abs(window.scrollY - hudScrollStart) >= READER_HIDE_SCROLL_PX) {
      toggleHud(false);
    }
    const bottom = atBottom();
    wasAtBottom = bottom;
    if (bottom) {
      lastBottomScrollY = window.scrollY;
      const now = Date.now();
      if (!bottomSince) {
        bottomSince = now;
        wheelArmed = now - lastWheelAt >= PULL_NEXT_WHEEL_GAP_MS;
      }
    } else {
      if (lastBottomScrollY !== null && window.scrollY < lastBottomScrollY - 8) {
        lastBottomScrollY = null;
      }
      bottomSince = 0;
      wheelArmed = false;
      if (wheelPull > 0) {
        wheelPull = 0;
        clearTimeout(wheelResetTimer);
        paintPull(0, false);
      }
    }
    syncPullListener();
    if (scrollRaf) return;
    scrollRaf = requestAnimationFrame(() => {
      scrollRaf = 0;
      if (mode === 'vertical' && ready && !ctrl.signal.aborted) {
        updateVerticalPage();
        syncPullListener();
      }
    });
  };

  const onResize = () => {
    const nextWidth = window.innerWidth;
    const nextHeight = Math.round(window.visualViewport?.height ?? window.innerHeight);
    const widthChanged = Math.abs(nextWidth - lastViewportWidth) > 1;
    const heightShrank = nextHeight < lastViewportHeight - 1;
    lastViewportWidth = nextWidth;
    lastViewportHeight = nextHeight;
    if (!ready || !verticalPages.length || zoomedViewport() || pullTouch) {
      syncPullListener();
      return;
    }
    if (
      !widthChanged &&
      heightShrank &&
      positionedY === null &&
      currentPage === pages.length - 1 &&
      (wasAtBottom || (lastBottomScrollY !== null && window.scrollY >= lastBottomScrollY - 8))
    ) {
      // Keep the reader pinned at the chapter end when a mobile browser expands its bottom toolbar.
      window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'instant' });
    } else if (widthChanged || prefs.fit === 'height') {
      const rect = verticalPages[currentPage].getBoundingClientRect();
      const top = pageOffset * (pageOffset < 0 ? rect.height : window.innerHeight);
      window.scrollBy({ top: rect.top - top, behavior: 'instant' });
      positionedY = window.scrollY;
    }
    onScroll();
  };

  window.addEventListener('pagehide', onPageHide);
  document.addEventListener('visibilitychange', onVisibility);
  window.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onResize, { passive: true });
  window.visualViewport?.addEventListener('resize', onResize, { passive: true });
  window.addEventListener('pointerdown', onPointerDownGuard, { passive: true });
  window.addEventListener('wheel', onWheel, { passive: true });
  window.addEventListener('touchstart', onTouchStart, { passive: true });
  window.addEventListener('touchmove', onTouchIntent, { passive: true });
  window.addEventListener('touchend', onTouchEnd, { passive: true });
  window.addEventListener('touchcancel', onTouchEnd, { passive: true });

  load();

  return {
    onKey,
    cleanup() {
      flushProgress();
      visiblePages.disconnect();
      endButtons.disconnect();
      pullTouch = null;
      setReady(false);
      clearTimeout(saveTimer);
      clearTimeout(clickTimer);
      clearTimeout(noticeTimer);
      clearTimeout(wheelResetTimer);
      if (scrollRaf) {
        cancelAnimationFrame(scrollRaf);
        scrollRaf = 0;
      }
      cancelInitialFrames();
      if (pullMoveListening) {
        pullMoveListening = false;
        window.removeEventListener('touchmove', onPullTouchMove);
      }
      window.removeEventListener('pagehide', onPageHide);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onResize);
      window.visualViewport?.removeEventListener('resize', onResize);
      window.removeEventListener('pointerdown', onPointerDownGuard);
      window.removeEventListener('wheel', onWheel);
      window.removeEventListener('touchstart', onTouchStart);
      window.removeEventListener('touchmove', onTouchIntent);
      window.removeEventListener('touchend', onTouchEnd);
      window.removeEventListener('touchcancel', onTouchEnd);
      ctrl.abort();
      shell.setReaderMode(false);
    },
  };

  async function load() {
    // Returning before the previous PUT completes can yield a stale page list.
    const pending = pendingProgress.get(chapterId);
    const cached = takePrefetch(prefetchKey(mangaId, chapterId, askedWork));
    if (!cached?.data) {
      swap(
        root,
        h(
          'div.reader-loading',
          null,
          h('p', null, W.reader.loadingPages),
          h('a.btn', { href: LINKS.read(mangaId, askedWork), 'data-link': '' }, W.reader.backChapters),
        ),
      );
    }
    try {
      if (cached) {
        try {
          data = cached.data || (await cached.promise);
        } catch {
          if (ctrl.signal.aborted) return;
          data = await api.readerPages(chapterId, mangaId, askedWork, ctrl.signal);
        }
      } else {
        data = await api.readerPages(chapterId, mangaId, askedWork, ctrl.signal);
      }
    } catch (err) {
      if (!ctrl.signal.aborted) drawError(err);
      return;
    }
    if (ctrl.signal.aborted) return;
    pages = data.pages || [];
    if (!pages.length) hudVisible = true;
    const ch = data.chapter;
    if (pending) {
      ch.last_page_read = pending.page;
      ch.is_read = pending.is_read;
    }
    const savedPage =
      forceStart || ch.is_read ? 0 : Math.min(Math.max(0, ch.last_page_read || 0), Math.max(0, pages.length - 1));
    currentPage = savedPage;
    setReady(false);
    userScrolled = false;
    nextPrefetched = false;
    zoomOn = false;
    panX = 0;
    panY = 0;
    widePages.clear();
    const title = data.work?.title || data.manga.title;
    document.title = `${ch.name} · ${title} · ${W.brand}`;
    draw();
    if (pages.length) {
      if (mode === 'vertical') {
        mountVerticalPosition(Boolean(transition));
      } else {
        window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
        setReady(true);
      }
      preloadAround(currentPage);
      maybePrefetchNext();
      saveProgressNow(false);
    } else {
      window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
      setReady(true);
    }
  }

  function drawError(err) {
    const msg = err?.status === 503 ? err?.detail || W.reader.suwayomiDown : err?.detail || W.failed;
    swap(
      root,
      h(
        'div.reader-loading',
        null,
        h('p', null, msg),
        h(
          'div.reader-err-actions',
          null,
          h('button.btn.primary', { type: 'button', onclick: load }, W.retry),
          h('a.btn', { href: LINKS.read(mangaId, askedWork), 'data-link': '' }, W.reader.backChapters),
        ),
      ),
    );
  }

  function workId() {
    return data?.work?.id ?? askedWork;
  }

  function goChapter(targetId, { markCurrentRead = false, fromStart = false } = {}) {
    if (!targetId || navigating) return;
    navigating = true;
    clearTimeout(wheelResetTimer);
    if (markCurrentRead && lastPageSettled()) {
      clearTimeout(saveTimer);
      saveProgressNow(true);
    } else {
      flushProgress();
    }
    pendingChapter = { id: targetId, fromStart, hudVisible };
    navigate(LINKS.readChapter(data.manga.id, targetId, workId()));
  }

  // Silently fetch next chapter's page list & first 2 images (decoupled from this chapter's AbortSignal).
  function maybePrefetchNext() {
    if (nextPrefetched || !data?.next_chapter_id || !pages.length) return;
    if (currentPage < pages.length - 3) return;
    nextPrefetched = true;
    const nextId = data.next_chapter_id;
    const wid = workId();
    const key = prefetchKey(data.manga.id, nextId, wid);
    const entry = { at: Date.now(), data: null, promise: null };
    entry.promise = api
      .prefetchPages(nextId, data.manga.id, wid)
      .then((res) => {
        entry.data = res;
        for (const url of (res.pages || []).slice(0, 2)) {
          if (!preloaded.has(url)) {
            preloaded.add(url);
            const img = new Image();
            img.src = url;
          }
        }
        return res;
      })
      .catch((err) => {
        if (prefetchedChapters.get(key) === entry) prefetchedChapters.delete(key);
        throw err;
      });
    storePrefetch(key, entry);
    entry.promise.catch(() => {});
  }

  function computeSpreads() {
    const spreads = [];
    let i = 0;
    while (i < pages.length) {
      if ((i === 0 && prefs.coverOffset) || widePages.has(i) || i + 1 >= pages.length || widePages.has(i + 1)) {
        spreads.push([i]);
        i += 1;
      } else {
        spreads.push([i, i + 1]);
        i += 2;
      }
    }
    return spreads;
  }

  function spreadForPage(idx) {
    const spreads = computeSpreads();
    const sIdx = spreads.findIndex((pair) => pair.includes(idx));
    return { spreads, sIdx: sIdx >= 0 ? sIdx : 0 };
  }

  function applyStageBrightness() {
    if (els.stage) els.stage.style.setProperty('--rd-bright', `${prefs.brightness}%`);
  }

  // Measure painted pixels, excluding object-fit letterboxing. Normalise out any
  // running zoom transition so the pan limits stay fixed throughout the drag.
  function panBounds() {
    const box = els.single.getBoundingClientRect();
    const scale = (READER_GESTURES.zoom * els.single.clientWidth) / box.width;
    const bounds = { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity };
    for (const img of els.single.querySelectorAll('.rd-img')) {
      if (!img.naturalWidth || !img.naturalHeight) continue;
      const r = img.getBoundingClientRect();
      const ratio = img.naturalWidth / img.naturalHeight;
      const x = (r.left + r.width / 2 - box.left - box.width / 2) * scale;
      const y = (r.top + r.height / 2 - box.top - box.height / 2) * scale;
      const w = (Math.min(r.width, r.height * ratio) * scale) / 2;
      const h = (Math.min(r.height, r.width / ratio) * scale) / 2;
      bounds.left = Math.min(bounds.left, x - w);
      bounds.right = Math.max(bounds.right, x + w);
      bounds.top = Math.min(bounds.top, y - h);
      bounds.bottom = Math.max(bounds.bottom, y + h);
    }
    return Number.isFinite(bounds.left) ? bounds : null;
  }

  function clampPan(bounds) {
    if (!bounds) return;
    const clamp = (value, size, start, end) =>
      end - start <= size
        ? -(start + end) / 2
        : Math.min(-size / 2 - start, Math.max(size / 2 - end, value));
    panX = clamp(panX, els.single.clientWidth, bounds.left, bounds.right);
    panY = clamp(panY, els.single.clientHeight, bounds.top, bounds.bottom);
  }

  function syncPagedViewport() {
    if (mode === 'vertical' || !els.single) return;
    // After a native pinch, one-finger panning belongs to the browser too.
    els.single.style.touchAction = zoomedViewport() ? 'auto' : '';
    if (zoomOn && !zoomedViewport()) {
      clampPan(panBounds());
      applyZoom();
    }
  }

  function applyZoom() {
    if (!els.single) return;
    els.single.classList.toggle('zoomed', zoomOn);
    els.single.style.transform = zoomOn ? `translate(${panX}px, ${panY}px) scale(${READER_GESTURES.zoom})` : '';
    if (els.zoomTag) els.zoomTag.hidden = !zoomOn;
  }

  function setZoom(on, clientX, clientY) {
    if (mode === 'vertical' || !els.single) return;
    clearTimeout(clickTimer);
    clickTimer = null;
    if (on) {
      const bounds = panBounds();
      if (!bounds) return;
      zoomOn = true;
      const r = els.stage.getBoundingClientRect();
      panX = (r.left + r.width / 2 - clientX) * (READER_GESTURES.zoom - 1);
      panY = (r.top + r.height / 2 - clientY) * (READER_GESTURES.zoom - 1);
      clampPan(bounds);
    } else {
      zoomOn = false;
      panX = 0;
      panY = 0;
    }
    applyZoom();
  }

  function draw() {
    const { manga, chapter, prev_chapter_id: prevId, next_chapter_id: nextId } = data;
    const title = data.work?.title || manga.title;
    const wid = workId();

    els.root = h(`div.reader.mode-${mode}.fit-${prefs.fit}.bg-${prefs.bg}${hudVisible ? '.hud-open' : ''}`);
    seeking = false;
    els.pageNum = h('span.rd-page-num');
    els.notice = h('div.rd-notice', { role: 'status' });
    els.pill = h('div.rd-pill', { 'aria-hidden': 'true' });
    els.zoomTag = h(
      'button.rd-zoom-tag',
      { type: 'button', hidden: !zoomOn, onclick: () => setZoom(false) },
      W.reader.zoomReset,
    );
    els.slider = h('input.rd-slider', {
      type: 'range',
      min: '1',
      max: String(Math.max(1, pages.length)),
      value: String(currentPage + 1),
      'aria-label': W.reader.progress,
      disabled: pages.length < 2,
      dir: mode === 'rtl' || mode === 'spread' ? 'rtl' : 'ltr',
      onpointerdown: () => {
        clearTimeout(clickTimer);
        clickTimer = null;
      },
      oninput: (e) => {
        clearTimeout(clickTimer);
        clickTimer = null;
        seeking = true;
        els.root.classList.add('seeking');
        paintProgress(Number(e.target.value) - 1);
      },
      onpointercancel: cancelSeek,
      onpointerup: finishSeek,
      onlostpointercapture: finishSeek,
      onblur: cancelSeek,
      onchange: (e) => {
        seeking = false;
        els.root.classList.remove('seeking');
        hudScrollStart = null;
        userScrolled = true;
        setZoom(false);
        const idx = Math.max(0, Math.min(pages.length - 1, Number(e.target.value) - 1));
        jumpToPage(idx, true);
      },
    });

    const libBtn = h(
      `button.rd-btn.rd-library${manga.in_library ? '.on' : ''}`,
      {
        type: 'button',
        title: manga.in_library ? W.reader.inLibrary : W.reader.addLibrary,
        'aria-label': manga.in_library ? W.reader.inLibrary : W.reader.addLibrary,
        'aria-pressed': String(manga.in_library),
        onclick: async () => {
          const next = !manga.in_library;
          libBtn.disabled = true;
          try {
            await api.toggleLibrary(manga.id, next);
            if (ctrl.signal.aborted) return;
            manga.in_library = next;
            clearPrefetch();
            libBtn.classList.toggle('on', next);
            libBtn.title = next ? W.reader.inLibrary : W.reader.addLibrary;
            libBtn.setAttribute('aria-label', libBtn.title);
            libBtn.setAttribute('aria-pressed', String(next));
          } catch {
            if (!ctrl.signal.aborted) notifyReader(W.reader.libraryFailed);
          } finally {
            libBtn.disabled = false;
          }
        },
      },
      icon('bookmark'),
    );

    const clearTap = () => {
      clearTimeout(clickTimer);
      clickTimer = null;
    };
    const topBar = h(
      'header.rd-top',
      { inert: !hudVisible, onpointerdown: clearTap },
      h(
        'a.rd-btn',
        { href: LINKS.read(manga.id, wid), 'data-link': '', title: W.reader.backChapters, 'aria-label': W.reader.backChapters },
        icon('left'),
      ),
      h(
        'div.rd-titles',
        null,
        h('span.rd-manga', null, title),
        h('span.rd-meta', null, h('span.rd-ch', null, chapter.name), h('span.rd-source', null, manga.source_name)),
      ),
      libBtn,
      h(
        'button.rd-btn.rd-contents',
        {
          type: 'button',
          title: W.reader.chapters,
          'aria-haspopup': 'dialog',
          'aria-label': W.reader.chapters,
          onclick: () => showPanel(els.drawer),
        },
        icon('list'),
      ),
      h(
        'button.rd-btn.rd-preferences',
        {
          type: 'button',
          title: W.reader.settings,
          'aria-haspopup': 'dialog',
          'aria-label': W.reader.settings,
          onclick: () => showPanel(els.settings),
        },
        icon('adjust'),
      ),
    );

    const bottomBar = h(
      'footer.rd-bottom',
      { inert: !hudVisible, onpointerdown: clearTap },
      h('div.rd-slider-row', null, els.slider),
      h(
        'div.rd-nav-row',
        null,
        h(
          'button.rd-nav-btn',
          { type: 'button', disabled: !prevId, onclick: () => goChapter(prevId) },
          icon('left'),
          W.reader.prevChapter,
        ),
        els.pageNum,
        h(
          'button.rd-nav-btn',
          { type: 'button', disabled: !nextId, onclick: () => goChapter(nextId, { fromStart: true }) },
          W.reader.nextChapter,
          icon('right'),
        ),
      ),
    );

    if (scrollRaf) {
      cancelAnimationFrame(scrollRaf);
      scrollRaf = 0;
    }
    cancelInitialFrames();
    visiblePages.disconnect();
    verticalPages = [];
    endButtons.disconnect();
    els.stage = h('div.rd-stage');
    els.vertical = null;
    els.pullHint = null;
    els.pullText = null;
    els.pullFill = null;
    pullTouch = null;
    wheelPull = 0;
    bottomSince = 0;
    wheelArmed = false;
    clearTimeout(wheelResetTimer);
    applyStageBrightness();
    if (!pages.length) {
      els.stage.append(h('div.reader-loading', null, h('p', null, W.reader.emptyChapters)));
    } else if (mode === 'vertical') {
      buildVerticalStage(prevId, nextId);
    } else {
      buildPagedStage();
    }

    els.drawer = buildDrawer();
    els.settings = buildSettings();
    els.backdrop = h('div.rd-backdrop', { onclick: () => showPanel(null, false) });
    els.content = h('div.rd-content', null, topBar, els.stage, bottomBar, els.pill, els.zoomTag);
    els.root.append(els.content, els.backdrop, els.drawer, els.settings, els.notice);
    els.root.classList.toggle('is-ready', ready);
    swap(root, els.root);
    showPanel(settingsOpen ? els.settings : drawerOpen ? els.drawer : null);
    updateIndicator();
  }

  function notifyReader(message) {
    clearTimeout(noticeTimer);
    els.notice.textContent = message;
    noticeTimer = setTimeout(() => { els.notice.textContent = ''; }, FLASH_MS);
  }

  function attachImage(wrap, url, idx, attempt = 0) {
    const last = idx === pages.length - 1;
    wrap.classList.remove('loaded');
    const ph = h('span.rd-ph', { 'aria-hidden': 'true' }, String(idx + 1));
    const img = h('img.rd-img', {
      src: url,
      alt: `${idx + 1}`,
      hidden: mode === 'vertical',
      decoding: 'async',
    });
    img.addEventListener('load', () => {
      if (ctrl.signal.aborted || !wrap.isConnected) return;
      // Reveal at a known layout boundary and compensate only the shift
      // the browser didn't already absorb when a previous image grows.
      const anchor = idx < currentPage && verticalPages[currentPage];
      const before = anchor && anchor.getBoundingClientRect().top;
      const pinned = positionedY === window.scrollY;
      img.hidden = false;
      ph.remove();
      wrap.classList.add('loaded');
      if (anchor) {
        const shift = anchor.getBoundingClientRect().top - before;
        if (shift) window.scrollBy({ top: shift, behavior: 'instant' });
        if (pinned) positionedY = window.scrollY;
      }
      if (img.naturalWidth > img.naturalHeight * 1.05 && !widePages.has(idx)) {
        widePages.add(idx);
        if (mode === 'spread') {
          paintPagedView();
          return;
        }
      }
      if (mode === 'vertical' && last) {
        updateEndVisibility();
        if (ready && userScrolled && atBottom()) updateVerticalPage();
        wasAtBottom = atBottom();
        armBottomIfIdle();
        syncPullListener();
      }
      if ((last || mode === 'spread') && reachedEnd()) scheduleSave(false);
    });
    img.addEventListener('error', () => {
      if (ctrl.signal.aborted || !wrap.isConnected) return;
      const reload = () => {
        if (ctrl.signal.aborted || !wrap.isConnected) return;
        const retryUrl = new URL(url, document.baseURI);
        retryUrl.searchParams.set('r', Date.now());
        attachImage(wrap, retryUrl.href, idx, attempt + 1);
      };
      if (attempt < 1) {
        setTimeout(reload, 650);
        return;
      }
      const retry = h(
        'button.btn.rd-retry',
        {
          type: 'button',
          onclick: (e) => {
            e.stopPropagation();
            reload();
          },
        },
        `${W.reader.pageFailed} · ${W.reader.retryPage}`,
      );
      fill(wrap, retry);
    });
    fill(wrap, ph, img);
  }

  function pageNode(idx) {
    const wrap = h('div.rd-page', { 'data-page': idx });
    attachImage(wrap, pages[idx], idx);
    return wrap;
  }

  function loadVerticalPage(idx) {
    const wrap = verticalPages[idx];
    if (!wrap || wrap.firstChild) return;
    visiblePages.unobserve(wrap);
    attachImage(wrap, pages[idx], idx);
  }

  function buildVerticalStage(prevId, nextId) {
    verticalPages = pages.map((_, idx) => h('div.rd-page', { 'data-page': idx }));
    preloadAround(currentPage);
    const nextName = nextChapterName();
    els.pullHint = nextId
      ? h(
          'div.rd-pull-hint',
          null,
          (els.pullText = h('p.rd-pull-text', null, W.reader.pullNext(nextName))),
          h('div.rd-pull-track', null, (els.pullFill = h('div.rd-pull-fill'))),
        )
      : null;
    const list = h(
      'div.rd-vertical',
      {
        onclick: (e) => {
          if (Date.now() < suppressClickUntil || e.target.closest('button, a')) return;
          toggleHud();
        },
      },
      verticalPages,
      h(
        'div.rd-end-nav',
        null,
        (els.endLabel = h('p.rd-end-label', null, W.reader.chapterDone)),
        h(
          'div.rd-end-btns',
          null,
          prevId
            ? h('button.btn', { type: 'button', onclick: () => goChapter(prevId) }, W.reader.prevChapter)
            : null,
          nextId
            ? h(
                'button.btn.primary',
                { type: 'button', onclick: () => goChapter(nextId, { markCurrentRead: true, fromStart: true }) },
                W.reader.nextChapter,
              )
            : h('a.btn', { href: LINKS.read(data.manga.id, workId()), 'data-link': '' }, W.reader.backChapters),
        ),
        els.pullHint,
      ),
    );
    for (const button of list.querySelectorAll('.rd-end-btns .btn')) {
      button.tabIndex = -1;
      endButtons.observe(button);
    }
    list.addEventListener(
      'click',
      (e) => {
        if (Date.now() < suppressClickUntil) {
          e.preventDefault();
          e.stopPropagation();
        }
      },
      true,
    );
    els.vertical = list;
    els.stage.append(list);
  }

  function buildPagedStage() {
    const { doubleTapMs, doubleTapRadius, tapSlop, swipeMin, swipeRatio, edgeFraction } = READER_GESTURES;
    const rtl = mode === 'rtl' || mode === 'spread';
    let pointer = null;
    let lastTap = null;

    function turn(delta) {
      const before = currentPage;
      stepPaged(delta);
      if (currentPage !== before) toggleHud(false);
    }

    function cancelPointer() {
      pointer = null;
      single.classList.remove('dragging');
    }

    // A single pointer stream avoids a second page turn from the compatibility
    // click sent after touchend. A pinch always belongs to the browser.
    const single = h('div.rd-single', {
      ondragstart: (e) => e.preventDefault(),
      onpointerdown: (e) => {
        clearTimeout(clickTimer);
        const prev = lastTap;
        lastTap = null;
        if (!e.isPrimary || e.button !== 0 || zoomedViewport() || e.target.closest('button, a')) {
          cancelPointer();
          return;
        }
        const x = e.clientX;
        const y = e.clientY;
        pointer = {
          id: e.pointerId,
          x,
          y,
          ox: panX,
          oy: panY,
          start: e.timeStamp,
          moved: false,
          bounds: zoomOn ? panBounds() : null,
          double: prev && prev.type === e.pointerType && prev.page === currentPage &&
            e.timeStamp - prev.time <= doubleTapMs && Math.hypot(x - prev.x, y - prev.y) < doubleTapRadius,
        };
        single.setPointerCapture(e.pointerId);
      },
      onpointermove: (e) => {
        if (pointer?.id !== e.pointerId) return;
        const dx = e.clientX - pointer.x;
        const dy = e.clientY - pointer.y;
        if (Math.hypot(dx, dy) >= tapSlop) pointer.moved = true;
        if (!zoomOn) return;
        single.classList.add('dragging');
        panX = pointer.ox + dx;
        panY = pointer.oy + dy;
        clampPan(pointer.bounds);
        applyZoom();
      },
      onpointercancel: cancelPointer,
      onlostpointercapture: cancelPointer,
      onpointerup: (e) => {
        if (pointer?.id !== e.pointerId) return;
        const gesture = pointer;
        cancelPointer();
        if (zoomedViewport()) return;
        const dx = e.clientX - gesture.x;
        const dy = e.clientY - gesture.y;
        if (gesture.moved || Math.hypot(dx, dy) >= tapSlop) {
          if (!zoomOn && e.pointerType === 'touch' && Math.abs(dx) > Math.max(swipeMin, Math.abs(dy) * swipeRatio)) {
            turn((rtl ? dx > 0 : dx < 0) ? 1 : -1);
          }
          return;
        }
        if (e.timeStamp - gesture.start > doubleTapMs) return;
        if (gesture.double) {
          setZoom(!zoomOn, e.clientX, e.clientY);
          return;
        }
        lastTap = { x: e.clientX, y: e.clientY, type: e.pointerType, time: e.timeStamp, page: currentPage };
        // Keep tap zones fixed on the screen as the zoomed page moves.
        const box = els.stage.getBoundingClientRect();
        const fraction = (e.clientX - box.left) / box.width;
        const left = fraction < edgeFraction;
        const right = fraction > 1 - edgeFraction;
        clickTimer = setTimeout(() => {
          const samePage = lastTap?.page === currentPage;
          lastTap = null;
          clickTimer = null;
          if (
            !samePage ||
            !single.isConnected ||
            zoomedViewport() ||
            drawerOpen ||
            settingsOpen ||
            seeking ||
            navigating
          ) return;
          if (!left && !right) toggleHud();
          else if (!zoomOn) turn((rtl ? left : right) ? 1 : -1);
        }, doubleTapMs);
      },
    });
    els.single = single;
    paintPagedView();
    els.stage.append(single);
    syncPagedViewport();
    (window.visualViewport || window).addEventListener('resize', syncPagedViewport, { signal: ctrl.signal });
  }

  function paintPagedView() {
    if (!els.single || !pages.length) return;
    zoomOn = false;
    panX = 0;
    panY = 0;
    applyZoom();
    if (mode === 'spread') {
      const { spreads, sIdx } = spreadForPage(currentPage);
      const pair = spreads[sIdx] || [currentPage];
      const ordered = pair.length === 2 ? [pair[1], pair[0]] : pair;
      els.single.classList.toggle('is-spread', ordered.length === 2);
      fill(els.single, ordered.map(pageNode));
      preloadAround(pair.at(-1));
    } else {
      els.single.classList.remove('is-spread');
      fill(els.single, pageNode(currentPage));
      preloadAround(currentPage);
    }
    maybePrefetchNext();
    updateIndicator();
  }

  function updateVerticalPage() {
    if (mode !== 'vertical' || !els.stage || !pages.length) return;
    // Several short pages can share the same scroll position after a seek or resume.
    if (positionedY !== null) {
      // Late images can shrink the document and clamp the same jump a second time.
      if (atBottom() && window.scrollY < positionedY) positionedY = window.scrollY;
      if (positionedY === window.scrollY) return;
    }
    positionedY = null;
    if (!verticalPages.length) return;
    let picked = currentPage;
    if (window.scrollY <= 2) {
      picked = 0;
    } else if (atBottom()) {
      // A short final panel may never reach the usual reading line.
      picked = pages.length - 1;
    } else {
      const pivot = window.innerHeight * 0.3;
      let bestDist = Infinity;
      for (const node of verticalPages) {
        const r = node.getBoundingClientRect();
        if (r.height <= 0) continue;
        const idx = Number(node.dataset.page);
        if (r.top <= pivot && r.bottom >= pivot) {
          picked = idx;
          bestDist = 0;
          break;
        }
        const dist = r.top > pivot ? r.top - pivot : pivot - r.bottom;
        if (dist < bestDist) {
          bestDist = dist;
          picked = idx;
        }
      }
    }
    const rect = verticalPages[picked].getBoundingClientRect();
    // Preserve the fraction already read, or the position of a visible page top.
    pageOffset = rect.top / (rect.top < 0 && rect.height ? rect.height : window.innerHeight);
    if (picked !== currentPage) {
      currentPage = picked;
      updateIndicator();
      preloadAround(currentPage);
      maybePrefetchNext();
      scheduleSave(false);
    }
  }

  function jumpToPage(idx, saveNow) {
    currentPage = Math.max(0, Math.min(pages.length - 1, idx));
    if (mode === 'vertical') {
      pageOffset = 0;
      if (currentPage === 0) {
        window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
      } else {
        const target = els.stage?.querySelector(`.rd-page[data-page="${currentPage}"]`);
        target?.scrollIntoView({ behavior: 'auto', block: 'start' });
      }
      positionedY = window.scrollY;
      wasAtBottom = atBottom();
      lastBottomScrollY = wasAtBottom ? window.scrollY : null;
      syncPullListener();
    } else {
      paintPagedView();
    }
    updateIndicator();
    preloadAround(currentPage);
    maybePrefetchNext();
    if (saveNow) scheduleSave(false);
  }

  function stepPaged(delta) {
    if (!pages.length) return;
    if (mode === 'spread') {
      const { spreads, sIdx } = spreadForPage(currentPage);
      const nextSpread = sIdx + delta;
      if (nextSpread < 0) {
        if (data.prev_chapter_id) goChapter(data.prev_chapter_id);
        return;
      }
      if (nextSpread >= spreads.length) {
        if (data.next_chapter_id) {
          goChapter(data.next_chapter_id, { markCurrentRead: true, fromStart: true });
        } else {
          toggleHud(true);
        }
        return;
      }
      jumpToPage(spreads[nextSpread][0], true);
      return;
    }
    const next = currentPage + delta;
    if (next < 0) {
      if (data.prev_chapter_id) goChapter(data.prev_chapter_id);
      return;
    }
    if (next >= pages.length) {
      if (data.next_chapter_id) {
        goChapter(data.next_chapter_id, { markCurrentRead: true, fromStart: true });
      } else {
        toggleHud(true);
      }
      return;
    }
    jumpToPage(next, true);
  }

  function preloadAround(idx) {
    if (mode === 'vertical') {
      loadVerticalPage(idx);
      for (let offset = 1; offset <= PRELOAD_AHEAD; offset += 1) {
        loadVerticalPage(idx + offset);
        loadVerticalPage(idx - offset);
      }
      return;
    }
    for (let offset = -1; offset <= PRELOAD_AHEAD; offset += 1) {
      const k = idx + offset;
      const url = pages[k];
      if (!url || preloaded.has(url)) continue;
      preloaded.add(url);
      const img = new Image();
      img.src = url;
    }
  }

  function updateIndicator() {
    if (!seeking) paintProgress(currentPage);
    if (mode === 'vertical' && pages.length) updateEndVisibility();
  }

  function updateEndVisibility() {
    const visibility = currentPage === pages.length - 1 && lastPageSettled() ? '' : 'hidden';
    els.endLabel.style.visibility = visibility;
    if (els.pullHint) els.pullHint.style.visibility = visibility;
  }

  function cancelSeek() {
    if (!seeking) return;
    seeking = false;
    els.root.classList.remove('seeking');
    updateIndicator();
  }

  // Range inputs skip "change" when the thumb returns to its original position.
  function finishSeek(e) {
    const slider = e.currentTarget;
    requestAnimationFrame(() => {
      if (slider.isConnected && !slider.matches(':active')) cancelSeek();
    });
  }

  function paintProgress(idx) {
    let label = W.reader.pageProgress(pages.length ? idx + 1 : 0, pages.length);
    if (mode === 'spread' && pages.length) {
      const { spreads, sIdx } = spreadForPage(idx);
      const pair = spreads[sIdx];
      if (pair.length === 2) label = W.reader.spreadProgress(pair[0] + 1, pair[1] + 1, pages.length);
    }
    els.pageNum.textContent = label;
    els.pill.textContent = label;
    if (!seeking) els.slider.value = String(idx + 1);
    els.slider.setAttribute('aria-valuetext', label);
    paintTrack(els.slider);
  }

  function paintTrack(input) {
    const length = input.max - input.min;
    const percent = length ? (input.value - input.min) * 100 / length : 0;
    input.style.setProperty('--fill', `${percent}%`);
  }

  function toggleHud(force) {
    clearTimeout(clickTimer);
    clickTimer = null;
    hudVisible = typeof force === 'boolean' ? force : !hudVisible;
    hudScrollStart = null;
    els.root?.classList.toggle('hud-open', hudVisible);
    // CSS animates the bars off screen. Release range/button focus immediately.
    for (const bar of els.root.querySelectorAll('.rd-top, .rd-bottom')) bar.inert = !hudVisible;
    if (!hudVisible) {
      cancelSeek();
      if (settingsOpen || drawerOpen) showPanel(null);
    }
  }

  function showPanel(panel, restoreFocus = true) {
    if (!els.root) return;
    clearTimeout(clickTimer);
    clickTimer = null;
    cancelSeek();
    hudScrollStart = null;
    const wasOpen = drawerOpen || settingsOpen;
    const trigger = drawerOpen ? '.rd-contents' : '.rd-preferences';
    drawerOpen = panel === els.drawer;
    settingsOpen = panel === els.settings;
    els.root.classList.toggle('panel-open', Boolean(panel));
    els.content.inert = Boolean(panel);
    els.backdrop.hidden = !panel;
    for (const el of [els.drawer, els.settings]) {
      el.inert = panel !== el;
      el.classList.toggle('open', panel === el);
    }
    if (panel) {
      resetPull();
      panel.focus({ preventScroll: true });
      const current = panel.querySelector('.rd-ch-item.current:not([hidden])');
      if (current) centerChapter(current);
    } else {
      syncPullListener();
      if (wasOpen && hudVisible && restoreFocus) {
        els.content.querySelector(trigger).focus({ preventScroll: true });
      }
    }
  }

  function panelHead(title, count) {
    return h(
      'div.rd-drawer-head',
      null,
      h('h2', null, title, count == null ? null : h('span.n', null, count)),
      h(
        'button.rd-btn.rd-close',
        { type: 'button', 'aria-label': W.close, onclick: () => showPanel(null) },
        icon('close'),
      ),
    );
  }

  function buildDrawer() {
    const ordered = prefs.desc ? [...data.chapters].reverse() : data.chapters;
    const list = h('ul.rd-ch-list', null, ordered.map((ch) => {
      const current = ch.id === data.chapter.id;
      return h(
        `li.rd-ch-item${current ? '.current' : ''}${ch.is_read ? '.read' : ''}`,
        null,
        h(
          'button',
          {
            type: 'button',
            'aria-current': current ? 'page' : null,
            onclick: () => {
              showPanel(null);
              if (!current) goChapter(ch.id);
            },
          },
          h('span.rd-ch-name', null, ch.name || `#${ch.source_order}`),
          ch.is_bookmarked ? icon('star') : null,
          current ? h('span.rd-tag', null, W.reader.currentChapter)
            : ch.is_read ? h('span.rd-tag', null, W.reader.readTag) : null,
        ),
      );
    }));
    return h(
      'aside.rd-drawer',
      { role: 'dialog', tabindex: '-1', 'aria-modal': 'true', 'aria-label': W.reader.chapters },
      panelHead(W.reader.chapters, ordered.length),
      chapterFilter(ordered, list, { query: '', bookmarks: false }, data.chapter.id, () => showPanel(null)),
    );
  }

  function buildSettings() {
    const modeRow = (value) =>
      h(
        `button.rd-opt${mode === value ? '.on' : ''}`,
        {
          type: 'button',
          'aria-pressed': String(mode === value),
          onclick: () => {
            if (mode === value) return;
            setZoom(false);
            mode = value;
            setModeFor(prefs, data.manga.id, value);
            if (mode === 'vertical') {
              userScrolled = false;
              draw();
              mountVerticalPosition(false);
            } else {
              draw();
              window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
              setReady(true);
            }
          },
        },
        icon(value),
        h('span', null, W.reader.modes[value]),
      );

    function appearanceOptions(key, values, labels) {
      return h('div.rd-opts', null, values.map((value) => h(
        `button.rd-opt${prefs[key] === value ? '.on' : ''}`,
        {
          type: 'button',
          [`data-${key}`]: value,
          'aria-pressed': String(prefs[key] === value),
          onclick: ({ currentTarget }) => {
            if (prefs[key] === value) return;
            if (key === 'fit') setZoom(false);
            const anchor = key === 'fit'
              ? els.stage.querySelector(`.rd-vertical .rd-page[data-page="${currentPage}"]`)
              : null;
            const before = anchor?.getBoundingClientRect();
            els.root.classList.replace(`${key}-${prefs[key]}`, `${key}-${value}`);
            prefs[key] = value;
            if (before?.height) {
              const after = anchor.getBoundingClientRect();
              const targetTop = before.top < 0 ? (before.top * after.height) / before.height : before.top;
              const shift = after.top - targetTop;
              window.scrollBy({ top: shift, behavior: 'instant' });
              if (positionedY !== null) positionedY = window.scrollY;
            }
            for (const button of currentTarget.parentElement.children) {
              button.classList.toggle('on', button === currentTarget);
              button.setAttribute('aria-pressed', String(button === currentTarget));
            }
            savePrefs(prefs);
          },
        },
        key === 'bg' ? h('span.rd-swatch', { 'aria-hidden': 'true' }) : null,
        labels[value],
      )));
    }

    const brightVal = h('span.rd-bright-val', null, `${prefs.brightness}%`);
    const brightSlider = h('input.rd-slider', {
      type: 'range',
      min: '50',
      max: '100',
      step: '5',
      value: String(prefs.brightness),
      'aria-label': W.reader.brightLabel,
      oninput: (e) => {
        prefs.brightness = Number(e.target.value);
        paintTrack(e.target);
        brightVal.textContent = `${prefs.brightness}%`;
        applyStageBrightness();
        savePrefs(prefs);
      },
    });

    paintTrack(brightSlider);

    const coverRow =
      mode === 'spread'
        ? h(
            'label.rd-toggle-row',
            null,
            h('input', {
              type: 'checkbox',
              checked: prefs.coverOffset,
              onchange: (e) => {
                prefs.coverOffset = Boolean(e.target.checked);
                savePrefs(prefs);
                paintPagedView();
              },
            }),
            W.reader.coverOffset,
          )
        : null;

    const altSources = data.alt_sources || [];
    const altButtons = [];
    const altRow = altSources.length
      ? h(
          'div.rd-sheet-group',
          null,
          h('span.rd-sheet-label', null, W.reader.switchSource),
          h(
            'div.rd-opts-wrap',
            null,
            altSources.map((s) => {
              const btn = h(
                'button.rd-opt',
                {
                  type: 'button',
                  onclick: async () => {
                    for (const b of altButtons) b.disabled = true;
                    btn.textContent = W.reader.switchingSource;
                    try {
                      let target = await api.readerManga(s.manga_id, workId(), ctrl.signal);
                      if (!target.chapters?.length) {
                        target = await api.readerRefresh(s.manga_id, workId(), ctrl.signal);
                      }
                      if (ctrl.signal.aborted) return;
                      const matched = matchChapterByNumber(target.chapters, data.chapter);
                      clearPrefetch();
                      showPanel(null);
                      flushProgress();
                      if (matched) navigate(LINKS.readChapter(s.manga_id, matched.id, workId()));
                      else navigate(LINKS.read(s.manga_id, workId()));
                    } catch {
                      if (!ctrl.signal.aborted) {
                        for (const b of altButtons) b.disabled = false;
                        btn.textContent = s.source_name;
                        notifyReader(W.reader.switchFailed);
                      }
                    }
                  },
                },
                s.source_name,
              );
              altButtons.push(btn);
              return btn;
            }),
          ),
        )
      : null;

    return h(
      'div.rd-sheet',
      { role: 'dialog', tabindex: '-1', 'aria-modal': 'true', 'aria-label': W.reader.settings },
      panelHead(W.reader.settings),
      h(
        'div.rd-sheet-group',
        null,
        h('span.rd-sheet-label', null, W.reader.modeLabel),
        h('div.rd-opts.cols-4', null, MODES.map(modeRow)),
        coverRow,
      ),
      h(
        'div.rd-sheet-group',
        null,
        h('span.rd-sheet-label', null, W.reader.fitLabel),
        appearanceOptions('fit', FITS, W.reader.fits),
      ),
      h(
        'div.rd-sheet-group',
        null,
        h('span.rd-sheet-label', null, W.reader.bgLabel),
        appearanceOptions('bg', BGS, W.reader.bgs),
      ),
      h(
        'div.rd-sheet-group',
        null,
        h('div.rd-sheet-head', null, h('span.rd-sheet-label', null, W.reader.brightLabel), brightVal),
        brightSlider,
      ),
      altRow,
    );
  }

  function reachedEnd() {
    if (!pages.length) return false;
    if (mode !== 'spread' && currentPage < pages.length - 1) return false;
    return (mode !== 'vertical' || pages.length === 1 || userScrolled) && lastPageSettled();
  }

  function progressBody(forceRead) {
    const ch = data.chapter;
    const isRead = Boolean(forceRead || ch.is_read || reachedEnd());
    return {
      manga_id: data.manga.id,
      page: currentPage,
      page_count: pages.length,
      is_read: isRead,
      work_id: workId(),
      source_id: data.manga.source_id || '',
      title: data.work?.title || data.manga.title || '',
      chapter_name: ch.name || '',
      chapter_number: ch.chapter_number,
    };
  }

  function saveProgressNow(forceRead) {
    if (!data?.chapter || !pages.length) return;
    const chId = data.chapter.id;
    const body = progressBody(forceRead);
    const key = `${chId}:${body.page}:${body.is_read ? 1 : 0}`;
    if (key === lastSavedKey) return;
    lastSavedKey = key;
    if (body.is_read) {
      data.chapter.is_read = true;
      markPrefetchedChapterRead(chId);
    }
    pendingProgress.set(chId, body);
    enqueueProgress(async () => {
      try {
        // SPA navigation and pagehide share the queue, even on a slow connection.
        await api.saveProgress(chId, body, { keepalive: true });
      } catch {
        if (lastSavedKey === key) lastSavedKey = '';
      } finally {
        if (pendingProgress.get(chId) === body) pendingProgress.delete(chId);
      }
    });
  }

  function scheduleSave(forceRead) {
    clearTimeout(saveTimer);
    if (forceRead || reachedEnd()) {
      saveProgressNow(forceRead);
      return;
    }
    saveTimer = setTimeout(() => saveProgressNow(false), PROGRESS_SAVE_MS);
  }

  function flushProgress() {
    clearTimeout(saveTimer);
    saveProgressNow(false);
  }

  function onKey(e) {
    if (!data || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === 'Escape') {
      if (drawerOpen || settingsOpen) {
        showPanel(null);
      } else if (zoomOn) {
        setZoom(false);
      } else {
        toggleHud();
      }
      return;
    }
    if (e.key === 'c' || e.key === 'C' || (drawerOpen && e.key === '/')) {
      e.preventDefault();
      if (e.key !== '/') showPanel(drawerOpen ? null : els.drawer);
      if (drawerOpen) els.drawer.querySelector('input').focus({ preventScroll: true });
      return;
    }
    if (drawerOpen || settingsOpen || e.target === els.slider || seeking) return;
    if (e.key === ' ' && e.target.closest?.('button, a')) return;
    if (e.key === '[') {
      e.preventDefault();
      goChapter(data.prev_chapter_id);
      return;
    }
    if (e.key === ']') {
      e.preventDefault();
      goChapter(data.next_chapter_id, { fromStart: true });
      return;
    }
    if (mode === 'vertical') {
      if (!pages.length || !canScrollReader()) return;
      const forward = ['ArrowDown', 'PageDown', 'End'].includes(e.key) || (e.key === ' ' && !e.shiftKey);
      if (!forward && !['ArrowUp', 'PageUp', 'Home', ' '].includes(e.key)) return;
      // Let the browser scroll normally, including key repeat and Shift+Space.
      trackScrollIntent();
      if (forward && canSelectLast()) jumpToPage(pages.length - 1, true);
      else if (forward && reachedEnd()) scheduleSave(false);
    } else {
      const rtl = mode === 'rtl' || mode === 'spread';
      if (e.key === ' ') {
        e.preventDefault();
        stepPaged(1);
      } else if (e.key === 'ArrowLeft' || e.key === 'a' || e.key === 'A') {
        e.preventDefault();
        stepPaged(rtl ? 1 : -1);
      } else if (e.key === 'ArrowRight' || e.key === 'd' || e.key === 'D') {
        e.preventDefault();
        stepPaged(rtl ? -1 : 1);
      }
    }
  }
}
