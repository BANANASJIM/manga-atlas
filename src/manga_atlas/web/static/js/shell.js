// The page frame from index.html: header, search box, navigation tabs, banner. Copy comes from words.js.

import { fill, h, icon } from './dom.js';
import { W } from './words.js';

const $ = (id) => document.getElementById(id);
const LOOPBACK = new Set(['127.0.0.1', 'localhost', '::1', '[::1]']);

// Whether the browser on this device can reach `url` (a 127.0.0.1 Suwayomi link only works locally).
export function canReachSuwayomi(url) {
  if (!url) return false;
  try {
    const target = new URL(url, location.origin);
    if (LOOPBACK.has(target.hostname) && !LOOPBACK.has(location.hostname)) return false;
    return true;
  } catch {
    return false;
  }
}

export const shell = {
  app: $('app'),
  input: $('q'),
  suggest: $('suggest'),
  suggestList: $('suggest-list'),
  suggestFoot: $('suggest-foot'),
  read: $('read'),
  readWrap: $('read-wrap'),
  fav: $('fav'),
  favWrap: $('fav-wrap'),
  suwa: $('suwa'),
  banner: $('banner'),
  topNav: $('top-nav'),
  tabbar: $('tabbar'),

  setQuery(value) {
    this.input.value = value;
  },

  // The 只看能读 and 只看收藏 switches follow the browse state `s`; null hides them.
  setSwitches(s) {
    this.read.checked = Boolean(s?.read);
    this.fav.checked = Boolean(s?.fav);
    this.readWrap.hidden = !s;
    this.favWrap.hidden = !s;
  },

  setActiveTab(tab) {
    for (const el of document.querySelectorAll('[data-tab]')) {
      const on = el.dataset.tab === tab;
      el.classList.toggle('active', on);
      if (on) el.setAttribute('aria-current', 'page');
      else el.removeAttribute('aria-current');
    }
  },

  setReaderMode(on) {
    document.body.classList.toggle('in-reader', Boolean(on));
  },

  setStatus(st) {
    const reachableUrl = canReachSuwayomi(st.url);
    this.suwa.hidden = !st.url && st.reachable == null;
    if (reachableUrl) {
      this.suwa.href = st.url;
      this.suwa.querySelector('.suwa-name').textContent = W.outbound(W.suwayomi);
    } else {
      this.suwa.removeAttribute('href');
      this.suwa.querySelector('.suwa-name').textContent = W.suwayomi;
    }
    this.suwa.dataset.state = st.reachable === true ? 'ok' : st.reachable === false ? 'down' : 'unknown';
    this.suwa.title = st.reachable === true ? W.suwayomiOk : st.reachable === false ? W.suwayomiDown : '';
    this.banner.hidden = st.reachable !== false;
  },
};

export function initShell() {
  const brand = $('brand');
  brand.setAttribute('aria-label', W.home);
  brand.querySelector('.logo').textContent = W.brand[0];
  brand.querySelector('.brand-name').textContent = W.brand;
  $('search').prepend(icon('search'));
  $('slash').textContent = W.keys.slash;
  shell.input.placeholder = W.searchPlaceholder;
  shell.input.setAttribute('aria-label', W.searchLabel);
  shell.suggestList.setAttribute('aria-label', W.searchLabel);
  shell.readWrap.querySelector('.switch-label').textContent = W.readOnly;
  shell.favWrap.querySelector('.switch-label').textContent = W.favOnly;
  shell.readWrap.title = W.readOnly; // narrow windows hide the labels
  shell.favWrap.title = W.favOnly;
  shell.suwa.querySelector('.suwa-name').textContent = W.outbound(W.suwayomi);
  shell.banner.textContent = W.banner;

  shell.topNav?.setAttribute('aria-label', W.navLabel);
  shell.tabbar?.setAttribute('aria-label', W.tabbarLabel);
  const tabs = [
    ['browse', 'compass', W.nav.browse],
    ['rankings', 'podium', W.nav.rankings],
    ['updates', 'bell', W.nav.updates],
    ['favorites', 'star', W.nav.favorites],
    ['history', 'clock', W.nav.history],
  ];
  for (const [key, iconName, label] of tabs) {
    const top = shell.topNav?.querySelector(`[data-tab="${key}"]`);
    if (top) fill(top, label);
    const bot = shell.tabbar?.querySelector(`[data-tab="${key}"]`);
    if (bot) fill(bot, icon(iconName), h('span', null, label));
  }
}
