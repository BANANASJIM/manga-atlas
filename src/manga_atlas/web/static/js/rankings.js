// Board selection belongs in the URL. Published charts preserve their original order.

import * as api from './api.js';
import { badge, cover, favMark, scoreLabel } from './cards.js';
import { extLink, h, icon, plainClick, swap } from './dom.js';
import { here, navigate } from './router.js';
import { FLASH_MS } from './settings.js';
import { shell } from './shell.js';
import { browseURL, emptyState } from './state.js';
import { W } from './words.js';

const R = W.rankings;
const boardURL = (board, genre) => `/rankings?${new URLSearchParams(genre ? { board, genre } : { board })}`;

function sourceLink(url, label) {
  return /^https:\/\//i.test(url) ? extLink(url, 'rank-source', label, { rel: 'noopener noreferrer' }) : null;
}

function shareButton() {
  const label = h('span', { role: 'status' }, R.share);
  async function share() {
    const url = location.href;
    try {
      if (navigator.share) return await navigator.share({ url, title: document.title });
      await navigator.clipboard.writeText(url);
      label.textContent = R.copied;
      setTimeout(() => { label.textContent = R.share; }, FLASH_MS);
    } catch (err) {
      if (err.name !== 'AbortError') window.prompt(R.link, url);
    }
  }
  return h('button.link-btn', { type: 'button', onclick: share, 'aria-label': R.share }, icon('share'), label);
}

function groupNav(boards, current) {
  return h(
    'nav.rank-groups',
    { 'aria-label': R.category },
    Object.entries(R.groups).map(([group, label]) => {
      const active = group === current.group;
      const board = active ? current : boards.find((b) => b.group === group);
      if (!board) return null;
      const href = active ? here() : boardURL(board.id);
      return h('a', { href, 'data-link': '', 'aria-current': active && 'page' }, label);
    }),
  );
}

function choices(label, options, asGenres = false) {
  return h(
    'div.rank-choices',
    { class: asGenres && 'rank-genres' },
    h(
      'nav',
      { 'aria-label': label },
      h('h3', null, label),
      options.map(({ title, href }) =>
        h('a', { href, 'data-link': '', 'aria-current': href === here() && 'page' }, title),
      ),
    ),
    h(
      'label.rank-picker',
      null,
      h('span.grow', { 'aria-hidden': 'true' }, options.find((o) => o.href === here())?.title),
      icon('right'),
      h(
        'select',
        { 'aria-label': label, onchange: (e) => navigate(e.target.value) },
        options.map(({ title, href }) => h('option', { value: href, selected: href === here() }, title)),
      ),
    ),
  );
}

function selectors({ boards, genres }, current, genre) {
  const siblings = boards.filter((b) => b.group === current.group);
  const byGenre = ['dynamic', 'combined'].includes(current.group) && genres.length;
  if (siblings.length < 2 && !byGenre) return null;
  return h(
    'aside.rank-selectors',
    null,
    siblings.length > 1 && choices(R.choose, siblings.map((b) => ({ title: b.title, href: boardURL(b.id, genre) }))),
    byGenre ? choices(W.groups.genre, ['', ...genres].map((g) => ({
      title: g || R.genres, href: boardURL(current.id, g),
    })), true) : null,
  );
}

function sources(item) {
  if (!item.evidence?.length) return null;
  return h(
    'ul.rank-evidence',
    { 'aria-label': R.sources(item.source_count) },
    item.evidence.map((e) => h(
      'li',
      null,
      h('a.grow', { href: boardURL(e.board), 'data-link': '' }, e.title,
        e.position > 0 && h('b', null, R.place(e.position))),
      sourceLink(e.source_url, R.original),
    )),
  );
}

// Local catalogue excerpts only. Skip kana and Hangul rather than guessing a translation.
function excerpt(summary) {
  const text = (summary || '').trim().replace(/\s+/g, ' ');
  if (!/\p{Script=Han}/u.test(text) || /[\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u.test(text)) return '';
  return text.match(/^[^。！？]*[。！？]?/u)?.[0] || '';
}

function rankItem(item, board, genres) {
  const { id, title, position, score, votes } = item;
  const known = id != null;
  const href = known ? `/work/${id}` : browseURL({ ...emptyState(), q: title });
  const tags = (item.tags || []).map((t) => t.name).filter((name) => genres.includes(name));
  const teaser = (board.id === 'discoveries' || board.group === 'indie') && excerpt(item.summary);
  const meta = [W.authors((item.authors || []).map((a) => a.name)), item.year, item.status]
    .filter(Boolean).join(` ${W.sep} `);
  const link = h(
    'a.rank-work',
    { href, 'data-link': '' },
    h(
      'div.rank-art',
      null,
      cover(item),
      item.source_count > 0 && h('span.rank-count', null, R.sources(item.source_count)),
      position > 0 && h('span.rank-number', { 'data-position': position, 'aria-label': R.rank(position) }, position),
    ),
    h(
      'div.rank-copy',
      null,
      h('h3', null, favMark(item), title),
      item.name && item.name !== title ? h('span.rank-original', null, item.name) : null,
      meta && h('span', null, meta),
      known ? h(
        'span.rank-rating',
        null,
        score ? [h('strong', { title: W.work.source }, scoreLabel(score)), W.work.votes(votes)] : W.work.noScore,
        board.id === 'discoveries' && item.collects != null && h('span', null, R.collects(item.collects)),
        badge(item.readable),
      ) : h('span.rank-missing', null, icon('search'), R.missing),
      board.group === 'combined' && tags.length > 0 && h('span.rank-tags', null, tags.join(` ${W.sep} `)),
      teaser && h('p.rank-note.rank-teaser', { title: W.work.source }, teaser),
      item.note && item.note !== teaser && h(teaser ? 'span' : 'p.rank-note', null, item.note),
    ),
  );
  if (known) link.addEventListener('click', (e) => {
    if (!plainClick(e)) return;
    e.preventDefault();
    navigate(href, { state: { boardURL: here(), boardTitle: board.title } });
  });
  return h('li.rank-item', null, link, sources(item), sourceLink(item.source_url, R.source));
}

function results(data, board, genre) {
  const { items } = data;
  const { title, source, source_url, updated, description } = board;
  return h(
    'section.rank-results',
    null,
    h('h2', null, title, genre && h('span', null, genre)),
    h(
      'div.rank-meta',
      null,
      sourceLink(source_url, source || R.source) || source,
      updated && h('time', { datetime: updated }, W.work.updated(updated)),
      W.total(items.length),
    ),
    description && h('p.rank-desc', null, description),
    items.length
      ? h('ul.rank-list', null, items.map((item) => rankItem(item, board, data.genres)))
      : h('div.empty', { role: 'status' }, h('p.empty-title', null, R.empty),
          genre && h('a.btn', { href: boardURL(board.id), 'data-link': '' }, R.genres)),
  );
}

export function renderRankings(root, loc, hstate) {
  const ctrl = new AbortController();
  shell.setQuery('');
  shell.setSwitches(null);
  shell.setActiveTab('rankings');
  shell.setReaderMode(false);
  document.title = `${R.title} · ${W.brand}`;
  load(true, new URLSearchParams(loc.search));
  return { cleanup: () => ctrl.abort() };

  async function load(restoreScroll = false, initialParams = null) {
    const params = initialParams || new URLSearchParams(location.search);
    const genre = params.get('genre') || '';
    // Keep the category links usable while switching, even on a slow phone connection.
    const nav = root.querySelector('.rank-groups');
    swap(root, h('section.rankings', null, h('header.hub-head', null, h('h1', null, R.title)), nav,
      h('div.empty', { role: 'status' }, W.loading)));
    let data;
    try {
      data = await api.rankings(params, ctrl.signal);
    } catch (err) {
      if (ctrl.signal.aborted) return;
      const invalid = err.status === 422;
      swap(root, h('div.empty', { role: 'alert' },
        h('p.empty-title', null, invalid ? R.invalid : W.failed),
        invalid ? h('a.btn', { href: '/rankings', 'data-link': '' }, R.reset)
          : h('button.btn', { type: 'button', onclick: () => load(false) }, W.retry)));
      return;
    }
    if (ctrl.signal.aborted) return;
    const board = data.boards.find((b) => b.id === data.selected);
    const linkedIds = [...new Set(data.items.map((x) => x.id).filter((id) => id != null))];
    const pickRandom = () => {
      if (!linkedIds.length) return;
      const pick = linkedIds[Math.floor(Math.random() * linkedIds.length)];
      navigate(`/work/${pick}`, {
        state: { boardURL: here(), boardTitle: board.title, boardIds: linkedIds },
      });
    };
    const nextState = restoreScroll ? hstate : { ...(history.state || {}), scrollY: 0 };
    history.replaceState(nextState, '', boardURL(board.id, genre));
    document.title = [genre, board.title, W.brand].filter(Boolean).join(` ${W.sep} `);
    swap(root, h(
      'section.rankings',
      null,
      h('header.hub-head', null,
        h('h1.grow', null, R.title),
        linkedIds.length > 0 && h('button.link-btn.rank-lucky', { type: 'button', onclick: pickRandom }, icon('dice'), R.lucky),
        h('button.link-btn', { type: 'button', onclick: () => load(false) }, icon('refresh'), R.refresh),
        shareButton(),
      ),
      groupNav(data.boards, board),
      h('div.rank-layout', null, selectors(data, board, genre), results(data, board, genre)),
    ));
    // On short screens the active genre may be below the scrollable sidebar's fold.
    const sidebar = root.querySelector('.rank-selectors');
    const active = sidebar?.querySelector('.rank-genres [aria-current]') || sidebar?.querySelector('[aria-current]');
    if (active) sidebar.scrollTop = Math.max(0, active.offsetTop + active.offsetHeight - sidebar.clientHeight);
    window.scrollTo(0, restoreScroll ? (hstate.scrollY ?? 0) : 0);
  }
}
