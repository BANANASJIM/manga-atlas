// Reading history page (/history): merged local + Suwayomi history with one-tap resume.

import * as api from './api.js';
import { cover } from './cards.js';
import { h, icon, swap } from './dom.js';
import { LINKS } from './settings.js';
import { shell } from './shell.js';
import { relTime, W } from './words.js';

export function renderHistory(root) {
  const ctrl = new AbortController();
  shell.setQuery('');
  shell.setSwitches(null);
  shell.setActiveTab('history');
  shell.setReaderMode(false);
  document.title = `${W.history.title} · ${W.brand}`;

  load();

  return {
    cleanup() {
      ctrl.abort();
    },
  };

  async function load() {
    let data;
    try {
      data = await api.history(ctrl.signal);
    } catch {
      if (!ctrl.signal.aborted) drawError();
      return;
    }
    if (ctrl.signal.aborted) return;
    draw(data.items || []);
    window.scrollTo(0, 0);
  }

  function drawError() {
    swap(
      root,
      h(
        'div.empty',
        null,
        h('p.empty-title', null, W.failed),
        h('button.btn', { type: 'button', onclick: load }, W.retry),
      ),
    );
  }

  function draw(items) {
    const clearBtn = items.length
      ? h('button.link-btn.hub-clear', { type: 'button', onclick: clearAll }, W.history.clear)
      : null;

    if (!items.length) {
      swap(
        root,
        h(
          'section.hub',
          null,
          h('header.hub-head', null, h('h1', null, W.history.title)),
          h(
            'div.empty',
            null,
            h('p.empty-title', null, W.history.empty),
            h('p.empty-sub', null, W.history.emptyHint),
            h('a.btn.primary', { href: '/', 'data-link': '' }, W.history.toBrowse),
          ),
        ),
      );
      return;
    }

    swap(
      root,
      h(
        'section.hub',
        null,
        h('header.hub-head', null, h('h1', null, W.history.title), h('span.grow'), clearBtn),
        h('ul.hub-list', null, items.map(historyItem)),
      ),
    );
    window.scrollTo(0, 0);
  }

  function historyItem(it) {
    const readHref = LINKS.readChapter(it.manga_id, it.chapter_id, it.work_id);
    const pageInfo = it.is_read
      ? W.history.finished
      : W.history.pageAt(it.page, it.page_count);
    const prog = [it.chapter_name, pageInfo].filter(Boolean).join(` ${W.sep} `);
    const meta = [it.source_name, relTime(it.read_at)].filter(Boolean).join(` ${W.sep} `);

    const li = h(
      'li.hub-card',
      { 'data-manga-id': it.manga_id },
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
            h(
              'span.hub-title',
              null,
              it.favorite ? [h('span.fav-mark', null, W.fav.mark.on), ' '] : null,
              it.title,
            ),
          ),
          prog ? h('span.hub-prog', null, prog) : null,
          meta ? h('span.hub-meta', null, meta) : null,
        ),
      ),
      h(
        'div.hub-actions',
        null,
        h('a.btn.primary.hub-read', { href: readHref, 'data-link': '' }, W.history.continueRead),
        it.work_id
          ? h('a.btn.hub-work', { href: `/work/${it.work_id}`, 'data-link': '' }, W.history.workLink)
          : null,
        h(
          'button.icon-btn.hub-del',
          {
            type: 'button',
            title: W.history.remove,
            'aria-label': W.history.remove,
            onclick: () => removeOne(it.manga_id, li),
          },
          icon('trash'),
        ),
      ),
    );
    return li;
  }

  async function removeOne(mangaId, li) {
    li.classList.add('removing');
    try {
      await api.deleteHistory(mangaId);
      load();
    } catch {
      li.classList.remove('removing');
    }
  }

  async function clearAll() {
    if (!window.confirm(W.history.confirmClear)) return;
    try {
      await api.deleteHistory(null);
      load();
    } catch {
      // Keep current list on failure.
    }
  }
}
