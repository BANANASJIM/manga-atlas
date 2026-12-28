// Favorites & Suwayomi shelf page (/favorites): one-stop hub to resume reading.

import * as api from './api.js';
import { badge, cover, metaLine } from './cards.js';
import { h, icon, swap } from './dom.js';
import { LINKS } from './settings.js';
import { shell } from './shell.js';
import { setFavorite } from './store.js';
import { relTime, shortDate, W } from './words.js';

function progressText(p) {
  if (!p) return '';
  const parts = [];
  if (p.chapter_name) parts.push(p.chapter_name);
  if (p.is_read) parts.push(W.history.finished);
  else if (p.page_count > 0 || p.page > 0) parts.push(W.history.pageAt(p.page, p.page_count));
  if (p.read_at) parts.push(relTime(p.read_at));
  return parts.join(` ${W.sep} `);
}

export function renderFavorites(root) {
  const ctrl = new AbortController();
  shell.setQuery('');
  shell.setSwitches(null);
  shell.setActiveTab('favorites');
  shell.setReaderMode(false);
  document.title = `${W.favorites.title} · ${W.brand}`;

  load();

  return {
    cleanup() {
      ctrl.abort();
    },
  };

  async function load() {
    let data;
    try {
      data = await api.favorites(ctrl.signal);
    } catch {
      if (!ctrl.signal.aborted) drawError();
      return;
    }
    if (ctrl.signal.aborted) return;
    draw(data.favorites || [], data.library || []);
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

  function draw(favs, shelf) {
    if (!favs.length && !shelf.length) {
      swap(
        root,
        h(
          'section.hub',
          null,
          h('header.hub-head', null, h('h1', null, W.favorites.title)),
          h(
            'div.empty',
            null,
            h('p.empty-title', null, W.favorites.empty),
            h('p.empty-sub', null, W.favorites.emptyHint),
            h('a.btn.primary', { href: '/', 'data-link': '' }, W.favorites.toBrowse),
          ),
        ),
      );
      return;
    }

    const sections = [];
    if (favs.length) {
      sections.push(
        h(
          'section.hub-sec',
          { 'aria-label': W.favorites.myFavs },
          h(
            'div.hub-sec-head',
            null,
            h('h2', null, W.favorites.myFavs, h('span.n', null, favs.length)),
            h('a.link-btn', { href: '/?fav=1&sort=fav', 'data-link': '' }, W.favorites.browseFavs),
          ),
          h('ul.hub-list', null, favs.map(favItem)),
        ),
      );
    }
    if (shelf.length) {
      sections.push(
        h(
          'section.hub-sec',
          { 'aria-label': W.favorites.shelf },
          h('div.hub-sec-head', null, h('h2', null, W.favorites.shelf, h('span.n', null, shelf.length))),
          h('ul.hub-list', null, shelf.map(shelfItem)),
        ),
      );
    }

    swap(
      root,
      h(
        'section.hub',
        null,
        h('header.hub-head', null, h('h1', null, W.favorites.title)),
        sections,
      ),
    );
  }

  function favItem(it) {
    const p = it.progress;
    const readHref = p
      ? LINKS.readChapter(p.manga_id, p.chapter_id, it.id)
      : it.best_manga
        ? LINKS.read(it.best_manga.manga_id, it.id)
        : null;
    const readLabel = p ? W.favorites.continueRead : W.favorites.readNow;
    const meta = [metaLine(it), it.added_at ? W.favorites.added(shortDate(it.added_at)) : '']
      .filter(Boolean)
      .join(` ${W.sep} `);

    const li = h(
      'li.hub-card',
      { 'data-id': it.id },
      h(
        'a.hub-main',
        { href: `/work/${it.id}`, 'data-link': '' },
        cover(it, 'small'),
        h(
          'div.hub-body',
          null,
          h('div.hub-title-row', null, h('span.hub-title', null, it.title), badge(it.readable)),
          meta ? h('span.hub-meta', null, meta) : null,
          p ? h('span.hub-prog', null, progressText(p)) : null,
        ),
      ),
      h(
        'div.hub-actions',
        null,
        readHref ? h('a.btn.primary.hub-read', { href: readHref, 'data-link': '' }, readLabel) : null,
        h(
          'button.icon-btn.hub-del',
          {
            type: 'button',
            title: W.favorites.unfav,
            'aria-label': W.favorites.unfav,
            onclick: () => unfav(it.id, li),
          },
          icon('close'),
        ),
      ),
    );
    return li;
  }

  function shelfItem(s) {
    const p = s.progress;
    const readHref = p?.chapter_id
      ? LINKS.readChapter(s.manga_id, p.chapter_id, s.work_id)
      : LINKS.read(s.manga_id, s.work_id);
    const meta = [s.source_name, s.author, s.unread_count ? W.favorites.unread(s.unread_count) : '']
      .filter(Boolean)
      .join(` ${W.sep} `);

    return h(
      'li.hub-card',
      { 'data-manga-id': s.manga_id },
      h(
        'a.hub-main',
        { href: LINKS.read(s.manga_id, s.work_id), 'data-link': '' },
        cover({ id: s.work_id || s.manga_id, title: s.title, cover: s.cover }, 'small'),
        h(
          'div.hub-body',
          null,
          h('div.hub-title-row', null, h('span.hub-title', null, s.title)),
          meta ? h('span.hub-meta', null, meta) : null,
          p ? h('span.hub-prog', null, progressText(p)) : null,
        ),
      ),
      h(
        'div.hub-actions',
        null,
        h(
          'a.btn.primary.hub-read',
          { href: readHref, 'data-link': '' },
          p?.chapter_id ? W.favorites.continueRead : W.favorites.readNow,
        ),
        s.work_id
          ? h('a.btn.hub-work', { href: `/work/${s.work_id}`, 'data-link': '' }, W.favorites.workLink)
          : null,
      ),
    );
  }

  async function unfav(workId, li) {
    li.classList.add('removing');
    try {
      await api.favorite(workId, false);
      setFavorite(workId, false);
      load();
    } catch {
      li.classList.remove('removing');
    }
  }
}
