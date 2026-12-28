// Built-in manga reader: chapter index (/read/:mangaId) and full-screen viewer (/read/:mangaId/:chapterId).

import * as api from './api.js';
import { cover } from './cards.js';
import { fill, h, icon, swap } from './dom.js';
import { navigate } from './router.js';
import { LINKS, PRELOAD_AHEAD, PROGRESS_SAVE_MS, READER_PREFS_KEY } from './settings.js';
import { shell } from './shell.js';
import { setFavorite } from './store.js';
import { shortDate, W } from './words.js';

const DEFAULT_PREFS = { mode: 'vertical', fit: 'width', desc: false };
let progressChain = Promise.resolve();

function enqueueProgress(fn) {
  const next = progressChain.catch(() => {}).then(fn);
  progressChain = next.catch(() => {});
  return next;
}

function loadPrefs() {
  try {
    const raw = JSON.parse(localStorage.getItem(READER_PREFS_KEY) || '{}');
    return {
      mode: ['vertical', 'rtl', 'ltr'].includes(raw.mode) ? raw.mode : DEFAULT_PREFS.mode,
      fit: ['width', 'height', 'compact'].includes(raw.fit) ? raw.fit : DEFAULT_PREFS.fit,
      desc: Boolean(raw.desc),
    };
  } catch {
    return { ...DEFAULT_PREFS };
  }
}

function savePrefs(prefs) {
  try {
    localStorage.setItem(READER_PREFS_KEY, JSON.stringify(prefs));
  } catch {
    // Ignore storage errors in private mode.
  }
}

function workParam(loc) {
  const raw = new URLSearchParams(loc.search).get('work');
  if (!raw || !/^\d+$/.test(raw)) return null;
  return Number(raw);
}

// ---- Chapter list view (/read/:mangaId) ----

export function renderReaderIndex(root, mangaId, loc) {
  const ctrl = new AbortController();
  const askedWork = workParam(loc);
  const prefs = loadPrefs();
  let data = null;
  let refreshing = false;
  let refreshError = '';

  shell.setQuery('');
  shell.setSwitches(null);
  shell.setActiveTab('');
  shell.setReaderMode(false);

  load(true);

  return {
    cleanup() {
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
    const { manga, work, chapters, resume_chapter_id: resumeId } = data;
    const title = work?.title || manga.title;
    const workId = work?.id ?? askedWork;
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
              refreshBtn,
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
                ordered.map((ch) => chapterRow(ch, manga.id, workId, ch.id === resumeId)),
              )
            : h('p.empty-sub', null, W.reader.emptyChapters),
        ),
      ),
    );
  }

  function chapterRow(ch, mid, workId, isResume) {
    const tag = ch.is_read
      ? h('span.ch-tag.done', null, W.reader.readTag)
      : ch.last_page_read > 0
        ? h('span.ch-tag.reading', null, W.reader.readingTag(ch.last_page_read, ch.page_count))
        : null;
    const sub = [ch.upload_date ? shortDate(ch.upload_date) : '', ch.scanlator]
      .filter(Boolean)
      .join(` ${W.sep} `);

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
    );
  }
}

// ---- Full-screen chapter viewer (/read/:mangaId/:chapterId) ----

export function renderReaderChapter(root, mangaId, chapterId, loc) {
  const ctrl = new AbortController();
  const askedWork = workParam(loc);
  const prefs = loadPrefs();
  let data = null;
  let pages = [];
  let currentPage = 0;
  let hudVisible = true;
  let drawerOpen = false;
  let settingsOpen = false;
  let saveTimer = null;
  let lastSavedKey = '';
  let scrollRaf = 0;
  let userScrolled = false;
  let initialTargetPage = 0;
  let touchStart = null;
  const preloaded = new Set();
  const els = {};

  shell.setQuery('');
  shell.setSwitches(null);
  shell.setActiveTab('');
  shell.setReaderMode(true);

  const onPageHide = () => flushProgress(true);
  const onVisibility = () => {
    if (document.visibilityState === 'hidden') flushProgress(true);
  };
  const onUserScrollIntent = () => {
    userScrolled = true;
  };
  const onScroll = () => {
    if (prefs.mode !== 'vertical' || scrollRaf) return;
    scrollRaf = requestAnimationFrame(() => {
      scrollRaf = 0;
      updateVerticalPage();
    });
  };

  window.addEventListener('pagehide', onPageHide);
  document.addEventListener('visibilitychange', onVisibility);
  window.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onScroll, { passive: true });
  window.addEventListener('wheel', onUserScrollIntent, { passive: true });
  window.addEventListener('touchmove', onUserScrollIntent, { passive: true });

  load();

  return {
    onKey,
    cleanup() {
      flushProgress(true);
      clearTimeout(saveTimer);
      if (scrollRaf) cancelAnimationFrame(scrollRaf);
      window.removeEventListener('pagehide', onPageHide);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onScroll);
      window.removeEventListener('wheel', onUserScrollIntent);
      window.removeEventListener('touchmove', onUserScrollIntent);
      ctrl.abort();
      shell.setReaderMode(false);
    },
  };

  async function load() {
    swap(
      root,
      h(
        'div.reader-loading',
        null,
        h('p', null, W.reader.loadingPages),
        h('a.btn', { href: LINKS.read(mangaId, askedWork), 'data-link': '' }, W.reader.backChapters),
      ),
    );
    try {
      data = await api.readerPages(chapterId, mangaId, askedWork, ctrl.signal);
    } catch (err) {
      if (!ctrl.signal.aborted) drawError(err);
      return;
    }
    if (ctrl.signal.aborted) return;
    pages = data.pages || [];
    const ch = data.chapter;
    const savedPage = ch.is_read ? 0 : Math.min(Math.max(0, ch.last_page_read || 0), Math.max(0, pages.length - 1));
    currentPage = savedPage;
    initialTargetPage = savedPage;
    userScrolled = false;
    const title = data.work?.title || data.manga.title;
    document.title = `${ch.name} · ${title} · ${W.brand}`;
    draw();
    if (pages.length) {
      if (prefs.mode === 'vertical' && currentPage > 0) {
        requestAnimationFrame(() => jumpToPage(currentPage, false));
      }
      preloadAround(currentPage);
      saveProgressNow(false, false);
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

  function goChapter(targetId) {
    if (!targetId) return;
    flushProgress(false);
    navigate(LINKS.readChapter(data.manga.id, targetId, workId()));
  }

  function draw() {
    const { manga, chapter, prev_chapter_id: prevId, next_chapter_id: nextId } = data;
    const title = data.work?.title || manga.title;
    const wid = workId();

    els.root = h(`div.reader.mode-${prefs.mode}.fit-${prefs.fit}${hudVisible ? '.hud-open' : ''}`);
    els.pageNum = h('span.rd-page-num');
    els.pill = h('div.rd-pill', { 'aria-hidden': 'true' });
    els.slider = h('input.rd-slider', {
      type: 'range',
      min: '1',
      max: String(Math.max(1, pages.length)),
      value: String(currentPage + 1),
      'aria-label': W.reader.pageProgress(currentPage + 1, pages.length),
      oninput: (e) => {
        userScrolled = true;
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
          { type: 'button', disabled: !nextId, onclick: () => goChapter(nextId) },
          W.reader.nextChapter,
          icon('right'),
        ),
      ),
    );

    els.stage = h('div.rd-stage');
    if (!pages.length) {
      els.stage.append(h('div.reader-loading', null, h('p', null, W.reader.emptyChapters)));
    } else if (prefs.mode === 'vertical') {
      buildVerticalStage(prevId, nextId);
    } else {
      buildSingleStage();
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

    els.root.append(topBar, els.stage, bottomBar, els.pill, els.backdrop, els.drawer, els.settings);
    swap(root, els.root);
    updateIndicator();
  }

  function attachImage(wrap, url, idx, eager) {
    wrap.classList.remove('loaded');
    const img = h('img.rd-img', {
      src: url,
      alt: `${idx + 1}`,
      loading: eager ? 'eager' : 'lazy',
      decoding: 'async',
    });
    img.addEventListener('load', () => {
      wrap.classList.add('loaded');
      // Keep mid-chapter vertical resume aligned while earlier images finish loading.
      if (prefs.mode === 'vertical' && initialTargetPage > 0 && !userScrolled && idx < initialTargetPage) {
        jumpToPage(initialTargetPage, false);
      }
    });
    img.addEventListener('error', () => {
      wrap.classList.add('loaded');
      const retry = h(
        'button.btn.rd-retry',
        {
          type: 'button',
          onclick: (e) => {
            e.stopPropagation();
            const bust = `${url}${url.includes('?') ? '&' : '?'}r=${Date.now()}`;
            attachImage(wrap, bust, idx, true);
          },
        },
        `${W.reader.pageFailed} · ${W.reader.retryPage}`,
      );
      fill(wrap, retry);
    });
    fill(wrap, img);
  }

  function pageNode(url, idx, eager) {
    const wrap = h('div.rd-page', { 'data-page': idx });
    attachImage(wrap, url, idx, eager);
    return wrap;
  }

  function buildVerticalStage(prevId, nextId) {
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
            ? h('button.btn.primary', { type: 'button', onclick: () => goChapter(nextId) }, W.reader.nextChapter)
            : h('a.btn', { href: LINKS.read(data.manga.id, workId()), 'data-link': '' }, W.reader.backChapters),
        ),
      ),
    );
    els.stage.append(list);
  }

  function buildSingleStage() {
    const zoomed = () => (window.visualViewport?.scale ?? 1) > 1.05;
    els.single = h('div.rd-single', {
      onclick: (e) => {
        if (e.target.closest('button, a') || zoomed()) return;
        const rect = els.single.getBoundingClientRect();
        const x = (e.clientX - rect.left) / Math.max(1, rect.width);
        if (x < 0.3) stepPage(prefs.mode === 'rtl' ? 1 : -1);
        else if (x > 0.7) stepPage(prefs.mode === 'rtl' ? -1 : 1);
        else toggleHud();
      },
      ontouchstart: (e) => {
        if (e.touches.length !== 1 || zoomed()) {
          touchStart = null;
          return;
        }
        touchStart = { x: e.touches[0].clientX, y: e.touches[0].clientY };
      },
      ontouchcancel: () => {
        touchStart = null;
      },
      ontouchend: (e) => {
        if (!touchStart || e.touches.length > 0 || e.changedTouches.length !== 1 || zoomed()) {
          touchStart = null;
          return;
        }
        const dx = e.changedTouches[0].clientX - touchStart.x;
        const dy = e.changedTouches[0].clientY - touchStart.y;
        touchStart = null;
        if (Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.4) {
          const forward = prefs.mode === 'rtl' ? dx > 0 : dx < 0;
          stepPage(forward ? 1 : -1);
        }
      },
    });
    paintSinglePage();
    els.stage.append(els.single);
  }

  function paintSinglePage() {
    if (!els.single || !pages.length) return;
    fill(els.single, pageNode(pages[currentPage], currentPage, true));
    preloadAround(currentPage);
    updateIndicator();
  }

  // Finds which page overlaps viewport mid-point; handles arbitrarily tall webtoon strips and never
  // jumps ahead to unloaded zero-height images.
  function updateVerticalPage() {
    if (!els.stage || !pages.length) return;
    const nodes = els.stage.querySelectorAll('.rd-page');
    if (!nodes.length) return;
    const pivot = window.innerHeight * 0.45;
    let picked = currentPage;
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
    if (picked !== currentPage) {
      currentPage = picked;
      updateIndicator();
      preloadAround(currentPage);
      scheduleSave(false);
    }
  }

  function jumpToPage(idx, saveNow) {
    currentPage = Math.max(0, Math.min(pages.length - 1, idx));
    if (prefs.mode === 'vertical') {
      const target = els.stage?.querySelector(`.rd-page[data-page="${currentPage}"]`);
      target?.scrollIntoView({ behavior: 'auto', block: 'start' });
    } else {
      paintSinglePage();
    }
    updateIndicator();
    preloadAround(currentPage);
    if (saveNow) scheduleSave(false);
  }

  function stepPage(delta) {
    if (!pages.length) return;
    const next = currentPage + delta;
    if (next < 0) {
      if (data.prev_chapter_id) goChapter(data.prev_chapter_id);
      return;
    }
    if (next >= pages.length) {
      if (data.next_chapter_id) {
        saveProgressNow(true, false);
        goChapter(data.next_chapter_id);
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
    const label = pages.length ? W.reader.pageProgress(currentPage + 1, pages.length) : '0 / 0';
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
        `button.rd-opt${prefs.mode === value ? '.on' : ''}`,
        {
          type: 'button',
          onclick: () => {
            if (prefs.mode === value) return;
            prefs.mode = value;
            savePrefs(prefs);
            draw();
            if (prefs.mode === 'vertical') requestAnimationFrame(() => jumpToPage(currentPage, false));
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

    return h(
      `div.rd-sheet${settingsOpen ? '.open' : ''}`,
      { role: 'dialog', 'aria-label': W.reader.settings },
      h(
        'div.rd-sheet-group',
        null,
        h('span.rd-sheet-label', null, W.reader.modeLabel),
        h(
          'div.rd-opts',
          null,
          modeRow('vertical', W.reader.modes.vertical),
          modeRow('rtl', W.reader.modes.rtl),
          modeRow('ltr', W.reader.modes.ltr),
        ),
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
    );
  }

  function reachedEnd() {
    if (!pages.length) return false;
    if (currentPage < pages.length - 1) return false;
    if (prefs.mode !== 'vertical' || pages.length === 1) return true;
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
      if (drawerOpen || settingsOpen) {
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
      goChapter(data.next_chapter_id);
      return;
    }
    if (prefs.mode !== 'vertical') {
      if (e.key === ' ') {
        e.preventDefault();
        stepPage(1);
      } else if (e.key === 'ArrowLeft' || e.key === 'a' || e.key === 'A') {
        e.preventDefault();
        stepPage(prefs.mode === 'rtl' ? 1 : -1);
      } else if (e.key === 'ArrowRight' || e.key === 'd' || e.key === 'D') {
        e.preventDefault();
        stepPage(prefs.mode === 'rtl' ? -1 : 1);
      }
    }
  }
}
