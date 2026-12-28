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
  PULL_BOTTOM_SLOP_PX,
  PULL_EDGE_GUARD_PX,
  PULL_NEXT_RESET_MS,
  PULL_NEXT_TOUCH_PX,
  PULL_NEXT_WHEEL_ABSORB_MAX_MS,
  PULL_NEXT_WHEEL_GAP_MS,
  PULL_NEXT_WHEEL_GRACE_MS,
  PULL_NEXT_WHEEL_PX,
  PULL_NEXT_WHEEL_STEP_MAX,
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
const CLICK_DELAY_MS = 220;
const DEFAULT_PREFS = {
  mode: 'vertical',
  fit: 'width',
  bg: 'black',
  brightness: 100,
  coverOffset: true,
  desc: false,
  perManga: {},
};

let progressChain = Promise.resolve();
const prefetchedChapters = new Map(); // key -> { at, data, promise }
let pendingStartChapterId = null;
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
  for (const entry of prefetchedChapters.values()) {
    const ch = entry.data?.chapters?.find((c) => c.id === chapterId);
    if (ch) ch.is_read = true;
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
  const next = progressChain.catch(() => {}).then(fn);
  progressChain = next.catch(() => {});
  return next;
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
      prefs.desc ? W.reader.orderDesc : W.reader.orderAsc,
    );

    const ordered = prefs.desc ? [...chapters].reverse() : chapters;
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
            h(
              'div.ch-actions',
              null,
              resumeCh
                ? h(
                    'a.btn.primary.ch-start',
                    { href: LINKS.readChapter(manga.id, resumeCh.id, workId), 'data-link': '' },
                    hasProgress ? W.reader.continueRead(resumeCh.name) : W.reader.startRead,
                  )
                : null,
              libBtn,
              favBtn,
              cacheBtn,
              refreshBtn,
              altSelect,
            ),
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
            ? h(
                'ul.ch-list',
                null,
                ordered.map((ch) => chapterRow(ch, manga.id, workId, ch.id === resumeId, chapters, batchMax)),
              )
            : h('p.empty-sub', null, W.reader.emptyChapters),
        ),
      ),
    );
  }

  function chapterRow(ch, mid, workId, isResume, ascChapters, batchMax) {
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

    const chIdx = ascChapters.findIndex((c) => c.id === ch.id);
    const hasUnreadBefore = chIdx >= 0 && ascChapters.slice(0, chIdx + 1).some((c) => !c.is_read);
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
  const forceStart = pendingStartChapterId === chapterId;
  pendingStartChapterId = null;
  const prefs = loadPrefs();
  let mode = modeFor(prefs, mangaId);
  let data = null;
  let pages = [];
  let currentPage = 0;
  let hudVisible = true;
  let drawerOpen = false;
  let settingsOpen = false;
  let saveTimer = null;
  let clickTimer = null;
  let lastSavedKey = '';
  let scrollRaf = 0;
  let initialRaf = 0;
  let initialRaf2 = 0;
  let ready = false;
  let navigating = false;
  let userScrolled = false;
  let initialTargetPage = 0;
  let touchStart = null;
  let pullTouch = null;
  let wheelPull = 0;
  let bottomSince = 0;
  let lastWheelAt = 0;
  let wheelArmed = false;
  let wheelResetTimer = null;
  let lastTap = { t: 0, x: 0, y: 0 };
  let zoomOn = false;
  let zoomOrigin = '50% 50%';
  let panX = 0;
  let panY = 0;
  let drag = null;
  let nextPrefetched = false;
  const widePages = new Set();
  const loadedPages = new Set();
  const preloaded = new Set();
  const els = {};

  shell.setQuery('');
  shell.setSwitches(null);
  shell.setActiveTab('');
  shell.setReaderMode(true);
  window.scrollTo({ top: 0, left: 0, behavior: 'instant' });

  const zoomedViewport = () => (window.visualViewport?.scale ?? 1) > 1.05;
  const atBottom = () => {
    const vv = window.visualViewport;
    const viewBottom = vv ? vv.pageTop + vv.height : window.scrollY + window.innerHeight;
    return viewBottom >= document.documentElement.scrollHeight - PULL_BOTTOM_SLOP_PX;
  };
  const lastPageSettled = () =>
    Boolean(els.stage?.querySelector(`.rd-page[data-page="${pages.length - 1}"].loaded`));
  const canPullNext = () =>
    Boolean(
      mode === 'vertical' &&
        ready &&
        !navigating &&
        data?.next_chapter_id &&
        pages.length &&
        !drawerOpen &&
        !settingsOpen &&
        lastPageSettled() &&
        (currentPage === pages.length - 1 || pages.length === 1),
    );
  const nextChapterName = () =>
    data?.chapters?.find((c) => c.id === data.next_chapter_id)?.name || '';

  function cancelInitialFrames() {
    if (initialRaf) {
      cancelAnimationFrame(initialRaf);
      initialRaf = 0;
    }
    if (initialRaf2) {
      cancelAnimationFrame(initialRaf2);
      initialRaf2 = 0;
    }
    document.documentElement.style.overflow = '';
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
    if (val) armBottomIfIdle();
  }

  function mountVerticalPosition(killBounce) {
    cancelInitialFrames();
    setReady(false);
    if (killBounce) {
      document.documentElement.style.overflow = 'hidden';
      window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
    }
    initialRaf = requestAnimationFrame(() => {
      initialRaf = 0;
      if (ctrl.signal.aborted || mode !== 'vertical') {
        document.documentElement.style.overflow = '';
        return;
      }
      if (killBounce) document.documentElement.style.overflow = '';
      if (!userScrolled) {
        if (currentPage > 0) jumpToPage(currentPage, false);
        else window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
      }
      initialRaf2 = requestAnimationFrame(() => {
        initialRaf2 = 0;
        if (ctrl.signal.aborted || mode !== 'vertical') return;
        if (!userScrolled && currentPage === 0 && window.scrollY !== 0) {
          window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
        }
        setReady(true);
      });
    });
  }

  function paintPull(ratio, touchGesture) {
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
  }

  const onPageHide = () => flushProgress(true);
  const onVisibility = () => {
    if (document.visibilityState === 'hidden') flushProgress(true);
  };
  const onWheel = (e) => {
    if (e.defaultPrevented) return;
    if (ready) userScrolled = true;
    const now = Date.now();
    const gap = now - lastWheelAt;
    lastWheelAt = now;
    if (!canPullNext() || e.ctrlKey || zoomedViewport()) return;
    if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
      if (wheelPull > 0) resetPull();
      return;
    }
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
    if (e.touches.length !== 1 || !canPullNext() || zoomedViewport()) {
      if (pullTouch) resetPull();
      return;
    }
    if (
      e.target instanceof Element &&
      e.target.closest('button, a, input, select, header, footer, aside, [role="dialog"]')
    ) {
      if (pullTouch) resetPull();
      return;
    }
    const t = e.touches[0];
    if (t.clientX < PULL_EDGE_GUARD_PX || t.clientX > window.innerWidth - PULL_EDGE_GUARD_PX) {
      if (pullTouch) resetPull();
      return;
    }
    if (!atBottom()) {
      if (pullTouch) resetPull();
      return;
    }
    pullTouch = { startX: t.clientX, anchorY: t.clientY, px: 0 };
  };
  const onTouchMove = (e) => {
    if (ready) userScrolled = true;
    if (!pullTouch) return;
    if (e.touches.length !== 1 || !canPullNext() || zoomedViewport() || !atBottom()) {
      resetPull();
      return;
    }
    const t = e.touches[0];
    if (t.clientY > pullTouch.anchorY) {
      pullTouch.anchorY = t.clientY;
    }
    const px = Math.max(0, pullTouch.anchorY - t.clientY);
    if (Math.abs(t.clientX - pullTouch.startX) > Math.max(36, px)) {
      resetPull();
      return;
    }
    pullTouch.px = px;
    paintPull(pullTouch.px / PULL_NEXT_TOUCH_PX, true);
  };
  const onTouchEnd = (e) => {
    if (!pullTouch) return;
    const reached =
      e.type === 'touchend' &&
      pullTouch.px >= PULL_NEXT_TOUCH_PX &&
      atBottom() &&
      canPullNext() &&
      !zoomedViewport();
    pullTouch = null;
    if (reached) {
      paintPull(1, false);
      goChapter(data.next_chapter_id, { markCurrentRead: true, fromStart: true });
    } else {
      paintPull(0, false);
    }
  };
  const onScroll = () => {
    if (mode !== 'vertical' || !ready) return;
    if (atBottom()) {
      const now = Date.now();
      if (!bottomSince) {
        bottomSince = now;
        wheelArmed = now - lastWheelAt >= PULL_NEXT_WHEEL_GAP_MS;
      }
    } else {
      bottomSince = 0;
      wheelArmed = false;
      if (wheelPull > 0) {
        wheelPull = 0;
        clearTimeout(wheelResetTimer);
        paintPull(0, false);
      }
    }
    if (scrollRaf) return;
    scrollRaf = requestAnimationFrame(() => {
      scrollRaf = 0;
      if (mode === 'vertical' && ready && !ctrl.signal.aborted) updateVerticalPage();
    });
  };

  window.addEventListener('pagehide', onPageHide);
  document.addEventListener('visibilitychange', onVisibility);
  window.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onScroll, { passive: true });
  window.addEventListener('wheel', onWheel, { passive: true });
  window.addEventListener('touchstart', onTouchStart, { passive: true });
  window.addEventListener('touchmove', onTouchMove, { passive: true });
  window.addEventListener('touchend', onTouchEnd, { passive: true });
  window.addEventListener('touchcancel', onTouchEnd, { passive: true });

  load();

  return {
    onKey,
    cleanup() {
      flushProgress(true);
      setReady(false);
      clearTimeout(saveTimer);
      clearTimeout(clickTimer);
      clearTimeout(wheelResetTimer);
      if (scrollRaf) {
        cancelAnimationFrame(scrollRaf);
        scrollRaf = 0;
      }
      cancelInitialFrames();
      window.removeEventListener('pagehide', onPageHide);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onScroll);
      window.removeEventListener('wheel', onWheel);
      window.removeEventListener('touchstart', onTouchStart);
      window.removeEventListener('touchmove', onTouchMove);
      window.removeEventListener('touchend', onTouchEnd);
      window.removeEventListener('touchcancel', onTouchEnd);
      ctrl.abort();
      shell.setReaderMode(false);
    },
  };

  async function load() {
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
    const ch = data.chapter;
    const savedPage =
      forceStart || ch.is_read ? 0 : Math.min(Math.max(0, ch.last_page_read || 0), Math.max(0, pages.length - 1));
    currentPage = savedPage;
    initialTargetPage = savedPage;
    setReady(false);
    userScrolled = false;
    nextPrefetched = false;
    zoomOn = false;
    panX = 0;
    panY = 0;
    widePages.clear();
    loadedPages.clear();
    const title = data.work?.title || data.manga.title;
    document.title = `${ch.name} · ${title} · ${W.brand}`;
    draw();
    if (pages.length) {
      if (mode === 'vertical') {
        mountVerticalPosition(true);
      } else {
        window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
        setReady(true);
      }
      preloadAround(currentPage);
      maybePrefetchNext();
      saveProgressNow(false, false);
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
    if (markCurrentRead) {
      clearTimeout(saveTimer);
      saveProgressNow(true, false);
      markPrefetchedChapterRead(data.chapter.id);
    } else {
      flushProgress(false);
    }
    pendingStartChapterId = fromStart ? targetId : null;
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

  function clampPan() {
    const maxX = Math.max(120, window.innerWidth * 0.5);
    const maxY = Math.max(160, window.innerHeight * 0.5);
    panX = Math.max(-maxX, Math.min(maxX, panX));
    panY = Math.max(-maxY, Math.min(maxY, panY));
  }

  function applyZoom() {
    if (!els.single) return;
    els.single.classList.toggle('zoomed', zoomOn);
    els.single.style.transformOrigin = zoomOrigin;
    els.single.style.transform = zoomOn ? `translate(${panX}px, ${panY}px) scale(2)` : '';
    if (els.zoomTag) els.zoomTag.hidden = !zoomOn;
  }

  function setZoom(on, clientX, clientY) {
    if (mode === 'vertical' || !els.single) return;
    clearTimeout(clickTimer);
    if (!on) {
      zoomOn = false;
      panX = 0;
      panY = 0;
    } else {
      const r = els.single.getBoundingClientRect();
      const px = Math.min(100, Math.max(0, ((clientX - r.left) / Math.max(1, r.width)) * 100));
      const py = Math.min(100, Math.max(0, ((clientY - r.top) / Math.max(1, r.height)) * 100));
      zoomOrigin = `${px.toFixed(1)}% ${py.toFixed(1)}%`;
      panX = 0;
      panY = 0;
      zoomOn = true;
    }
    applyZoom();
  }

  function draw() {
    const { manga, chapter, prev_chapter_id: prevId, next_chapter_id: nextId } = data;
    const title = data.work?.title || manga.title;
    const wid = workId();

    els.root = h(`div.reader.mode-${mode}.fit-${prefs.fit}.bg-${prefs.bg}${hudVisible ? '.hud-open' : ''}`);
    els.pageNum = h('span.rd-page-num');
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
      'aria-label': W.reader.pageProgress(currentPage + 1, pages.length),
      oninput: (e) => {
        userScrolled = true;
        setZoom(false);
        const idx = Math.max(0, Math.min(pages.length - 1, Number(e.target.value) - 1));
        jumpToPage(idx, true);
      },
    });

    const libBtn = h(
      `button.rd-btn${manga.in_library ? '.on' : ''}`,
      {
        type: 'button',
        title: manga.in_library ? W.reader.inLibrary : W.reader.addLibrary,
        'aria-label': manga.in_library ? W.reader.inLibrary : W.reader.addLibrary,
        onclick: async () => {
          const next = !manga.in_library;
          try {
            await api.toggleLibrary(manga.id, next);
            if (ctrl.signal.aborted) return;
            manga.in_library = next;
            clearPrefetch();
            libBtn.classList.toggle('on', next);
            libBtn.title = next ? W.reader.inLibrary : W.reader.addLibrary;
          } catch {
            // Keep state on failure.
          }
        },
      },
      icon('bookmark'),
    );

    const topBar = h(
      'header.rd-top',
      null,
      h(
        'a.rd-btn',
        { href: LINKS.read(manga.id, wid), 'data-link': '', title: W.reader.backChapters, 'aria-label': W.reader.backChapters },
        icon('left'),
      ),
      h(
        'div.rd-titles',
        null,
        h('span.rd-manga', null, title),
        h('span.rd-ch', null, chapter.name),
      ),
      libBtn,
      h(
        'button.rd-btn',
        {
          type: 'button',
          title: W.reader.chapters,
          'aria-label': W.reader.chapters,
          onclick: () => toggleDrawer(true),
        },
        icon('list'),
      ),
      h(
        'button.rd-btn',
        {
          type: 'button',
          title: W.reader.settings,
          'aria-label': W.reader.settings,
          onclick: () => toggleSettings(!settingsOpen),
        },
        icon('settings'),
      ),
    );

    const bottomBar = h(
      'footer.rd-bottom',
      null,
      h('div.rd-slider-row', null, els.slider, els.pageNum),
      h(
        'div.rd-nav-row',
        null,
        h(
          'button.rd-nav-btn',
          { type: 'button', disabled: !prevId, onclick: () => goChapter(prevId) },
          icon('left'),
          W.reader.prevChapter,
        ),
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
    els.stage = h('div.rd-stage');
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
    els.backdrop = h('div.rd-backdrop', {
      hidden: !drawerOpen && !settingsOpen,
      onclick: () => {
        toggleDrawer(false);
        toggleSettings(false);
      },
    });

    els.root.append(topBar, els.stage, bottomBar, els.pill, els.zoomTag, els.backdrop, els.drawer, els.settings);
    els.root.classList.toggle('is-ready', ready);
    swap(root, els.root);
    updateIndicator();
  }

  function attachImage(wrap, url, idx, eager, attempt = 0) {
    wrap.classList.remove('loaded');
    const ph = h('span.rd-ph', { 'aria-hidden': 'true' }, String(idx + 1));
    const img = h('img.rd-img', {
      src: url,
      alt: `${idx + 1}`,
      loading: eager ? 'eager' : 'lazy',
      decoding: 'async',
    });
    img.addEventListener('load', () => {
      ph.remove();
      wrap.classList.add('loaded');
      loadedPages.add(idx);
      if (img.naturalWidth > img.naturalHeight * 1.05 && !widePages.has(idx)) {
        widePages.add(idx);
        if (mode === 'spread' && wrap.isConnected) paintPagedView();
      } else if (mode === 'spread' && idx === pages.length - 1 && reachedEnd()) {
        scheduleSave(false);
      }
      if (mode === 'vertical' && initialTargetPage > 0 && !userScrolled && idx < initialTargetPage) {
        jumpToPage(initialTargetPage, false);
      }
      if (mode === 'vertical' && idx === pages.length - 1) armBottomIfIdle();
    });
    img.addEventListener('error', () => {
      if (attempt < 1 && !ctrl.signal.aborted) {
        setTimeout(() => {
          if (!ctrl.signal.aborted && wrap.isConnected) {
            const bust = `${url}${url.includes('?') ? '&' : '?'}r=${Date.now()}`;
            attachImage(wrap, bust, idx, true, attempt + 1);
          }
        }, 650);
        return;
      }
      wrap.classList.add('loaded');
      if (mode === 'vertical' && idx === pages.length - 1) armBottomIfIdle();
      const retry = h(
        'button.btn.rd-retry',
        {
          type: 'button',
          onclick: (e) => {
            e.stopPropagation();
            const bust = `${url}${url.includes('?') ? '&' : '?'}r=${Date.now()}`;
            attachImage(wrap, bust, idx, true, 1);
          },
        },
        `${W.reader.pageFailed} · ${W.reader.retryPage}`,
      );
      fill(wrap, retry);
    });
    fill(wrap, ph, img);
  }

  function pageNode(url, idx, eager) {
    const wrap = h('div.rd-page', { 'data-page': idx });
    attachImage(wrap, url, idx, eager);
    return wrap;
  }

  function buildVerticalStage(prevId, nextId) {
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
          if (e.target.closest('button, a')) return;
          toggleHud();
        },
      },
      pages.map((url, idx) => pageNode(url, idx, idx <= currentPage + 2)),
      h(
        'div.rd-end-nav',
        null,
        h('p.rd-end-label', null, W.reader.chapterDone),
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
    els.stage.append(list);
  }

  function buildPagedStage() {
    const isRtl = () => mode === 'rtl' || mode === 'spread';
    els.single = h('div.rd-single', {
      ondblclick: (e) => {
        if (e.target.closest('button, a')) return;
        e.preventDefault();
        clearTimeout(clickTimer);
        setZoom(!zoomOn, e.clientX, e.clientY);
      },
      onclick: (e) => {
        if (e.target.closest('button, a') || zoomedViewport() || zoomOn) return;
        const rect = els.single.getBoundingClientRect();
        const x = (e.clientX - rect.left) / Math.max(1, rect.width);
        clearTimeout(clickTimer);
        clickTimer = setTimeout(() => {
          clickTimer = null;
          if (zoomOn) return;
          if (x < 0.3) stepPaged(isRtl() ? 1 : -1);
          else if (x > 0.7) stepPaged(isRtl() ? -1 : 1);
          else toggleHud();
        }, CLICK_DELAY_MS);
      },
      onpointerdown: (e) => {
        if (!zoomOn || e.pointerType === 'touch' || e.button !== 0) return;
        drag = { x: e.clientX, y: e.clientY, ox: panX, oy: panY };
        els.single.classList.add('dragging');
        els.single.setPointerCapture?.(e.pointerId);
      },
      onpointermove: (e) => {
        if (!drag || !zoomOn) return;
        panX = drag.ox + (e.clientX - drag.x);
        panY = drag.oy + (e.clientY - drag.y);
        clampPan();
        applyZoom();
      },
      onpointerup: () => {
        if (!drag) return;
        drag = null;
        els.single.classList.remove('dragging');
      },
      onpointercancel: () => {
        if (!drag) return;
        drag = null;
        els.single.classList.remove('dragging');
      },
      ontouchstart: (e) => {
        if (e.touches.length !== 1 || zoomedViewport()) {
          touchStart = null;
          return;
        }
        touchStart = { x: e.touches[0].clientX, y: e.touches[0].clientY, ox: panX, oy: panY };
      },
      ontouchmove: (e) => {
        if (!zoomOn || !touchStart || e.touches.length !== 1) return;
        e.preventDefault();
        panX = touchStart.ox + (e.touches[0].clientX - touchStart.x);
        panY = touchStart.oy + (e.touches[0].clientY - touchStart.y);
        clampPan();
        applyZoom();
      },
      ontouchcancel: () => {
        touchStart = null;
      },
      ontouchend: (e) => {
        if (!touchStart || e.touches.length > 0 || e.changedTouches.length !== 1 || zoomedViewport()) {
          touchStart = null;
          return;
        }
        const tx = e.changedTouches[0].clientX;
        const ty = e.changedTouches[0].clientY;
        const dx = tx - touchStart.x;
        const dy = ty - touchStart.y;
        touchStart = null;
        if (Math.abs(dx) < 18 && Math.abs(dy) < 18) {
          const now = Date.now();
          if (now - lastTap.t < 280 && Math.hypot(tx - lastTap.x, ty - lastTap.y) < 32) {
            lastTap = { t: 0, x: 0, y: 0 };
            e.preventDefault();
            clearTimeout(clickTimer);
            setZoom(!zoomOn, tx, ty);
            return;
          }
          lastTap = { t: now, x: tx, y: ty };
          return;
        }
        if (zoomOn) return;
        if (Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.4) {
          clearTimeout(clickTimer);
          const forward = isRtl() ? dx > 0 : dx < 0;
          stepPaged(forward ? 1 : -1);
        }
      },
    });
    paintPagedView();
    els.stage.append(els.single);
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
      fill(els.single, ordered.map((idx) => pageNode(pages[idx], idx, true)));
      preloadAround(pair.at(-1));
    } else {
      els.single.classList.remove('is-spread');
      fill(els.single, pageNode(pages[currentPage], currentPage, true));
      preloadAround(currentPage);
    }
    maybePrefetchNext();
    updateIndicator();
  }

  function updateVerticalPage() {
    if (mode !== 'vertical' || !els.stage || !pages.length) return;
    const nodes = els.stage.querySelectorAll('.rd-page');
    if (!nodes.length) return;
    let picked = currentPage;
    if (window.scrollY <= 2) {
      picked = 0;
    } else {
      const pivot = window.innerHeight * 0.3;
      let bestDist = Infinity;
      for (const node of nodes) {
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
      if (currentPage === 0) {
        window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
      } else {
        const target = els.stage?.querySelector(`.rd-page[data-page="${currentPage}"]`);
        target?.scrollIntoView({ behavior: 'auto', block: 'start' });
      }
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
    let label = '0 / 0';
    if (pages.length) {
      if (mode === 'spread') {
        const { spreads, sIdx } = spreadForPage(currentPage);
        const pair = spreads[sIdx] || [currentPage];
        label =
          pair.length === 2
            ? W.reader.spreadProgress(pair[0] + 1, pair[1] + 1, pages.length)
            : W.reader.pageProgress(pair[0] + 1, pages.length);
      } else {
        label = W.reader.pageProgress(currentPage + 1, pages.length);
      }
    }
    if (els.pageNum) els.pageNum.textContent = label;
    if (els.pill) els.pill.textContent = label;
    if (els.slider) els.slider.value = String(currentPage + 1);
  }

  function toggleHud(force) {
    hudVisible = typeof force === 'boolean' ? force : !hudVisible;
    els.root?.classList.toggle('hud-open', hudVisible);
    if (!hudVisible) {
      toggleDrawer(false);
      toggleSettings(false);
    }
  }

  function toggleDrawer(open) {
    drawerOpen = open;
    if (open) settingsOpen = false;
    els.drawer?.classList.toggle('open', drawerOpen);
    els.settings?.classList.toggle('open', settingsOpen);
    if (els.backdrop) els.backdrop.hidden = !drawerOpen && !settingsOpen;
    if (open) {
      els.drawer?.querySelector('.rd-ch-item.current')?.scrollIntoView({ block: 'center' });
    }
  }

  function toggleSettings(open) {
    settingsOpen = open;
    if (open) drawerOpen = false;
    els.settings?.classList.toggle('open', settingsOpen);
    els.drawer?.classList.toggle('open', drawerOpen);
    if (els.backdrop) els.backdrop.hidden = !drawerOpen && !settingsOpen;
  }

  function buildDrawer() {
    const ordered = prefs.desc ? [...data.chapters].reverse() : data.chapters;
    return h(
      `aside.rd-drawer${drawerOpen ? '.open' : ''}`,
      { 'aria-label': W.reader.chapters },
      h(
        'div.rd-drawer-head',
        null,
        h('h2', null, W.reader.chapters, h('span.n', null, data.chapters.length)),
        h(
          'button.icon-btn',
          { type: 'button', 'aria-label': W.close, onclick: () => toggleDrawer(false) },
          icon('close'),
        ),
      ),
      h(
        'ul.rd-ch-list',
        null,
        ordered.map((ch) =>
          h(
            `li.rd-ch-item${ch.id === data.chapter.id ? '.current' : ''}${ch.is_read ? '.read' : ''}`,
            null,
            h(
              'button',
              {
                type: 'button',
                onclick: () => {
                  toggleDrawer(false);
                  if (ch.id !== data.chapter.id) goChapter(ch.id);
                },
              },
              h('span.rd-ch-name', null, ch.name || `#${ch.source_order}`),
              ch.is_read ? h('span.ch-tag.done', null, W.reader.readTag) : null,
            ),
          ),
        ),
      ),
    );
  }

  function buildSettings() {
    const modeRow = (value, label) =>
      h(
        `button.rd-opt${mode === value ? '.on' : ''}`,
        {
          type: 'button',
          onclick: () => {
            if (mode === value) return;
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
        label,
      );

    const fitButtons = [];
    const fitRow = (value, label) => {
      const btn = h(
        `button.rd-opt${prefs.fit === value ? '.on' : ''}`,
        {
          type: 'button',
          'data-fit': value,
          onclick: () => {
            if (prefs.fit === value) return;
            els.root?.classList.remove(`fit-${prefs.fit}`);
            prefs.fit = value;
            els.root?.classList.add(`fit-${prefs.fit}`);
            for (const b of fitButtons) b.classList.toggle('on', b.dataset.fit === value);
            savePrefs(prefs);
          },
        },
        label,
      );
      fitButtons.push(btn);
      return btn;
    };

    const bgButtons = [];
    const bgRow = (value, label) => {
      const btn = h(
        `button.rd-opt${prefs.bg === value ? '.on' : ''}`,
        {
          type: 'button',
          'data-bg': value,
          onclick: () => {
            if (prefs.bg === value) return;
            els.root?.classList.remove(`bg-${prefs.bg}`);
            prefs.bg = value;
            els.root?.classList.add(`bg-${prefs.bg}`);
            for (const b of bgButtons) b.classList.toggle('on', b.dataset.bg === value);
            savePrefs(prefs);
          },
        },
        label,
      );
      bgButtons.push(btn);
      return btn;
    };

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
        brightVal.textContent = `${prefs.brightness}%`;
        applyStageBrightness();
        savePrefs(prefs);
      },
    });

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
                      toggleSettings(false);
                      flushProgress(false);
                      if (matched) navigate(LINKS.readChapter(s.manga_id, matched.id, workId()));
                      else navigate(LINKS.read(s.manga_id, workId()));
                    } catch {
                      if (!ctrl.signal.aborted) {
                        for (const b of altButtons) b.disabled = false;
                        btn.textContent = s.source_name;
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
      `div.rd-sheet${settingsOpen ? '.open' : ''}`,
      { role: 'dialog', 'aria-label': W.reader.settings },
      h(
        'div.rd-sheet-group',
        null,
        h('span.rd-sheet-label', null, W.reader.modeLabel),
        h(
          'div.rd-opts.cols-4',
          null,
          modeRow('vertical', W.reader.modes.vertical),
          modeRow('rtl', W.reader.modes.rtl),
          modeRow('ltr', W.reader.modes.ltr),
          modeRow('spread', W.reader.modes.spread),
        ),
        coverRow,
      ),
      h(
        'div.rd-sheet-group',
        null,
        h('span.rd-sheet-label', null, W.reader.fitLabel),
        h(
          'div.rd-opts',
          null,
          fitRow('width', W.reader.fits.width),
          fitRow('height', W.reader.fits.height),
          fitRow('compact', W.reader.fits.compact),
        ),
      ),
      h(
        'div.rd-sheet-group',
        null,
        h('span.rd-sheet-label', null, W.reader.bgLabel),
        h(
          'div.rd-opts',
          null,
          bgRow('black', W.reader.bgs.black),
          bgRow('gray', W.reader.bgs.gray),
          bgRow('light', W.reader.bgs.light),
        ),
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
    if (mode === 'spread') {
      const { spreads, sIdx } = spreadForPage(currentPage);
      if (sIdx < spreads.length - 1) return false;
      const pair = spreads[sIdx] || [];
      return pair.length === 1 || loadedPages.has(pages.length - 1);
    }
    if (currentPage < pages.length - 1) return false;
    if (mode !== 'vertical' || pages.length === 1) return true;
    return userScrolled;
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

  function saveProgressNow(forceRead, keepalive) {
    if (!data?.chapter) return;
    const chId = data.chapter.id;
    const body = progressBody(forceRead);
    const key = `${chId}:${body.page}:${body.is_read ? 1 : 0}`;
    if (key === lastSavedKey) return;
    lastSavedKey = key;
    if (body.is_read) data.chapter.is_read = true;
    if (keepalive) {
      api.saveProgress(chId, body, { keepalive: true }).catch(() => {
        if (data?.chapter?.id === chId) lastSavedKey = '';
      });
      return;
    }
    enqueueProgress(() =>
      api.saveProgress(chId, body).catch(() => {
        if (data?.chapter?.id === chId) lastSavedKey = '';
      }),
    );
  }

  function scheduleSave(forceRead) {
    clearTimeout(saveTimer);
    if (forceRead || reachedEnd()) {
      saveProgressNow(forceRead, false);
      return;
    }
    saveTimer = setTimeout(() => saveProgressNow(false, false), PROGRESS_SAVE_MS);
  }

  function flushProgress(keepalive) {
    clearTimeout(saveTimer);
    saveProgressNow(false, keepalive);
  }

  function onKey(e) {
    if (!data || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === 'Escape') {
      if (zoomOn) {
        setZoom(false);
      } else if (drawerOpen || settingsOpen) {
        toggleDrawer(false);
        toggleSettings(false);
      } else {
        toggleHud();
      }
      return;
    }
    if (e.key === 'c' || e.key === 'C') {
      e.preventDefault();
      toggleDrawer(!drawerOpen);
      return;
    }
    if (drawerOpen || settingsOpen) return;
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
    if (mode !== 'vertical') {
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
