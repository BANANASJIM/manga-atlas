// Updates feed (/updates): recent library chapters grouped by day + one-tap library refresh.

import * as api from './api.js';
import { cover } from './cards.js';
import { fill, h, icon, swap } from './dom.js';
import { clearPrefetch } from './reader.js';
import { LINKS, UPDATES_POLL_MS } from './settings.js';
import { shell } from './shell.js';
import { shortDate, W } from './words.js';

function dayKey(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function dayLabel(iso) {
  const key = dayKey(iso);
  if (!key) return W.updates.unknownDate;
  const d = new Date(iso);
  const now = new Date();
  const today = dayKey(now.toISOString());
  const y = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  const yesterday = dayKey(y.toISOString());
  if (key === today) return W.updates.today;
  if (key === yesterday) return W.updates.yesterday;
  return d.getFullYear() === now.getFullYear() ? shortDate(d) : key;
}

export function renderUpdates(root) {
  const ctrl = new AbortController();
  let items = [];
  let status = { is_running: false, finished: 0, total: 0 };
  let starting = false;
  let refreshError = '';
  let unreadOnly = false;
  let pollTimer = null;
  const els = {};

  shell.setQuery('');
  shell.setSwitches(null);
  shell.setActiveTab('updates');
  shell.setReaderMode(false);
  document.title = `${W.updates.title} · ${W.brand}`;

  load(true);

  return {
    cleanup() {
      clearTimeout(pollTimer);
      ctrl.abort();
    },
  };

  async function load(scrollTop = false) {
    clearTimeout(pollTimer);
    let data;
    try {
      data = await api.updates(ctrl.signal);
    } catch (err) {
      if (!ctrl.signal.aborted) drawError(err);
      return;
    }
    if (ctrl.signal.aborted) return;
    items = data.items || [];
    status = data.status || status;
    refreshError = '';
    draw();
    if (scrollTop) window.scrollTo(0, 0);
    if (status.is_running) schedulePoll();
  }

  function paintRefreshButton() {
    if (!els.refreshBtn) return;
    const busy = starting || Boolean(status.is_running);
    els.refreshBtn.disabled = busy;
    els.refreshBtn.classList.toggle('running', busy);
    fill(
      els.refreshBtn,
      icon('refresh'),
      busy ? W.updates.refreshing(status.finished, status.total) : W.updates.refresh,
    );
    if (els.errBox) {
      els.errBox.hidden = !refreshError;
      if (refreshError) els.errBox.textContent = refreshError;
    }
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      if (ctrl.signal.aborted) return;
      try {
        const res = await api.updatesStatus(ctrl.signal);
        if (ctrl.signal.aborted) return;
        const wasRunning = status.is_running;
        status = res.status || status;
        if (status.is_running) {
          paintRefreshButton();
          schedulePoll();
        } else if (wasRunning) {
          load();
        } else {
          paintRefreshButton();
        }
      } catch (err) {
        if (ctrl.signal.aborted) return;
        status = { ...status, is_running: false };
        refreshError = err?.detail || W.failed;
        paintRefreshButton();
      }
    }, UPDATES_POLL_MS);
  }

  async function triggerRefresh() {
    if (starting || status.is_running) return;
    starting = true;
    refreshError = '';
    paintRefreshButton();
    try {
      const res = await api.refreshUpdates(ctrl.signal);
      if (ctrl.signal.aborted) return;
      starting = false;
      status = res.status || { is_running: false, finished: 0, total: 0 };
      paintRefreshButton();
      if (status.is_running) schedulePoll();
      else load();
    } catch (err) {
      if (ctrl.signal.aborted) return;
      starting = false;
      status = { ...status, is_running: false };
      refreshError = err?.status === 503 ? W.reader.suwayomiDown : err?.detail || W.failed;
      paintRefreshButton();
    }
  }

  function drawError(err) {
    const msg = err?.status === 503 ? W.reader.suwayomiDown : err?.detail || W.failed;
    swap(
      root,
      h(
        'div.empty',
        null,
        h('p.empty-title', null, msg),
        h('button.btn', { type: 'button', onclick: () => load(true) }, W.retry),
      ),
    );
  }

  function draw() {
    els.refreshBtn = h('button.btn.primary', { type: 'button', onclick: triggerRefresh });
    els.errBox = h('div.ch-err', { role: 'status', hidden: !refreshError }, refreshError);
    paintRefreshButton();

    const unreadBtn = h(
      `button.chip${unreadOnly ? '.inc' : ''}`,
      {
        type: 'button',
        'aria-pressed': String(unreadOnly),
        onclick: () => {
          unreadOnly = !unreadOnly;
          draw();
        },
      },
      W.updates.unreadOnly,
    );

    const visible = unreadOnly ? items.filter((it) => !it.is_read) : items;
    if (!visible.length) {
      swap(
        root,
        h(
          'section.hub',
          null,
          h('header.hub-head', null, h('h1', null, W.updates.title), h('span.grow'), unreadBtn, els.refreshBtn),
          els.errBox,
          h(
            'div.empty',
            null,
            h('p.empty-title', null, unreadOnly && items.length ? W.updates.emptyUnread : W.updates.empty),
            !items.length ? h('p.empty-sub', null, W.updates.emptyHint) : null,
            !items.length ? h('a.btn.primary', { href: '/', 'data-link': '' }, W.updates.toBrowse) : null,
          ),
        ),
      );
      return;
    }

    const groups = new Map();
    for (const it of visible) {
      const k = dayKey(it.upload_date) || 'unknown';
      if (!groups.has(k)) groups.set(k, { label: dayLabel(it.upload_date), list: [] });
      groups.get(k).list.push(it);
    }

    swap(
      root,
      h(
        'section.hub',
        null,
        h('header.hub-head', null, h('h1', null, W.updates.title), h('span.grow'), unreadBtn, els.refreshBtn),
        els.errBox,
        [...groups.values()].map(({ label, list }) =>
          h(
            'section.hub-sec',
            { 'aria-label': label },
            h('div.hub-sec-head', null, h('h2', null, label, h('span.n', null, list.length))),
            h('ul.hub-list', null, list.map(updateItem)),
          ),
        ),
      ),
    );
  }

  function updateItem(it) {
    const readHref = LINKS.readChapter(it.manga_id, it.chapter_id, it.work_id);
    const meta = [it.source_name, it.is_downloaded ? W.updates.downloaded : '', it.is_read ? W.updates.read : '']
      .filter(Boolean)
      .join(` ${W.sep} `);

    const markBtn = !it.is_read
      ? h(
          'button.btn.hub-mark',
          {
            type: 'button',
            onclick: async () => {
              markBtn.disabled = true;
              try {
                await api.batchChapters([it.chapter_id], { is_read: true });
                if (ctrl.signal.aborted) return;
                clearPrefetch();
                const live = items.find((x) => x.chapter_id === it.chapter_id);
                if (live) live.is_read = true;
                draw();
              } catch {
                if (!ctrl.signal.aborted) markBtn.disabled = false;
              }
            },
          },
          W.updates.markRead,
        )
      : null;

    return h(
      `li.hub-card${it.is_read ? '.is-read' : '.is-unread'}`,
      { 'data-chapter-id': it.chapter_id },
      h(
        'a.hub-main',
        { href: readHref, 'data-link': '' },
        cover({ id: it.work_id || it.manga_id, title: it.title, cover: it.cover }, 'small'),
        h(
          'div.hub-body',
          null,
          h(
            'div.hub-title-row',
            null,
            !it.is_read ? h('i.unread-dot', { 'aria-hidden': 'true' }) : null,
            h('span.hub-title', null, it.title),
          ),
          h('span.hub-prog', null, it.chapter_name),
          meta ? h('span.hub-meta', null, meta) : null,
        ),
      ),
      h(
        'div.hub-actions',
        null,
        h('a.btn.primary.hub-read', { href: readHref, 'data-link': '' }, W.favorites.readNow),
        markBtn,
        it.work_id
          ? h('a.btn.hub-work', { href: `/work/${it.work_id}`, 'data-link': '' }, W.updates.workLink)
          : null,
      ),
    );
  }
}
