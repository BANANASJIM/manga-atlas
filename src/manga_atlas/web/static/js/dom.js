// DOM helpers. Text always goes in as text nodes, never as HTML.

import { NEW_TAB } from './settings.js';
import { W } from './words.js';

const PROPS = new Set(['value', 'checked', 'disabled', 'hidden']);

// h('a.card.row', {href, onclick}, child, [children], 'text')
export function h(tag, attrs, ...children) {
  const [name, ...classes] = tag.split('.');
  const el = document.createElement(name || 'div');
  if (classes.length) el.className = classes.join(' ');
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value == null || value === false) continue;
    if (key === 'class') el.classList.add(...String(value).split(' ').filter(Boolean));
    else if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2), value);
    else if (PROPS.has(key)) el[key] = value;
    else el.setAttribute(key, value === true ? '' : String(value));
  }
  append(el, children);
  return el;
}

// A link out of the app: opens in a new tab, its label ends in ↗; `attrs` add to the link's own.
export function extLink(href, cls, text, attrs) {
  return h(`a.${cls}`, { href, ...NEW_TAB, ...attrs }, W.outbound(text));
}

// A click that is the page's own business: the main button, no modifier key.
export const plainClick = (e) => e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey);

// Replaces a page's content and makes it interactive again (main.js marks it inert while loading).
export function swap(root, ...nodes) {
  fill(root, ...nodes);
  root.inert = false;
}

// Replaces el's children; null and false are skipped, as in h().
export function fill(el, ...children) {
  el.replaceChildren();
  return append(el, children);
}

export function append(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child == null || child === false) continue;
    el.append(child instanceof Node ? child : String(child));
  }
  return el;
}

// Static, trusted path data for the few icons the UI needs.
const ICONS = {
  podium: '<path d="M2 13.5V8h4V3h4v7h4v3.5zM6 8v5M10 10v3"/>',
  share: '<path d="M5.2 7H3v6.5h10V7h-2.2M8 10V2m-3 3 3-3 3 3"/>',
  search: '<circle cx="7" cy="7" r="4.6"/><path d="M10.5 10.5 14 14"/>',
  grid: '<rect x="2.5" y="2.5" width="4.5" height="4.5" rx="1"/><rect x="9" y="2.5" width="4.5" height="4.5" rx="1"/><rect x="2.5" y="9" width="4.5" height="4.5" rx="1"/><rect x="9" y="9" width="4.5" height="4.5" rx="1"/>',
  list: '<path d="M2.5 4h11M2.5 8h11M2.5 12h11"/>',
  left: '<path d="M10 3.5 5.5 8l4.5 4.5"/>',
  right: '<path d="M6 3.5 10.5 8 6 12.5"/>',
  refresh: '<path d="M13 8a5 5 0 1 1-1.6-3.7"/><path d="M13 2.8v2.7h-2.7"/>',
  compass: '<circle cx="8" cy="8" r="5.5"/><path d="m10.4 5.6-1.4 3.4-3.4 1.4 1.4-3.4z"/>',
  star: '<path d="m8 2.2 1.8 3.6 4 .6-2.9 2.8.7 4-3.6-1.9-3.6 1.9.7-4-2.9-2.8 4-.6z"/>',
  clock: '<circle cx="8" cy="8" r="5.5"/><path d="M8 4.8V8l2.4 1.6"/>',
  filter: '<path d="M2.5 3.5h11l-4.2 5v4l-2.6-1.3V8.5z"/>',
  book: '<path d="M2.5 3.5h4.2A1.8 1.8 0 0 1 8 4.4a1.8 1.8 0 0 1 1.3-.9h4.2v9H9.3a1.6 1.6 0 0 0-1.3.7 1.6 1.6 0 0 0-1.3-.7H2.5z"/><path d="M8 4.4v8.8"/>',
  settings: '<circle cx="8" cy="8" r="2.2"/><path d="M8 2.2v1.6M8 12.2v1.6M2.2 8h1.6M12.2 8h1.6M3.9 3.9l1.1 1.1M11 11l1.1 1.1M12.1 3.9 11 5M5 11l-1.1 1.1"/>',
  trash: '<path d="M3.5 4.5h9M6 4.5V3h4v1.5M4.8 4.5l.6 8.5h5.2l.6-8.5"/>',
  close: '<path d="M4 4l8 8M12 4l-8 8"/>',
  bookmark: '<path d="M4.2 2.8h7.6v10.8L8 10.8l-3.8 2.8z"/>',
  bell: '<path d="M8 2.4a3.6 3.6 0 0 0-3.6 3.6v2.3L3 10.6h10l-1.4-2.3V6A3.6 3.6 0 0 0 8 2.4z"/><path d="M6.6 12.2a1.5 1.5 0 0 0 2.8 0"/>',
  download: '<path d="M8 2.6v7.2M5.2 7.2 8 10l2.8-2.8M3 12.6h10"/>',
  checkAll: '<path d="M2.2 8.2 5 11l5.5-6M7.6 11l6.2-6"/>',
  swap: '<path d="M3 5.5h9.5m-2.5-2.5 2.5 2.5-2.5 2.5M13 10.5H3.5M6 8l-2.5 2.5L6 13"/>',
  adjust: '<path d="M2 5h2m4 0h6M2 11h6m4 0h2"/><circle cx="6" cy="5" r="1.7"/><circle cx="10" cy="11" r="1.7"/>',
  locate: '<circle cx="8" cy="8" r="4.5"/><circle cx="8" cy="8" r="1"/><path d="M8 1v2M8 13v2M1 8h2M13 8h2"/>',
  order: '<path d="M4.5 13V3m-2.2 2.2L4.5 3l2.2 2.2M11.5 3v10m-2.2-2.2 2.2 2.2 2.2-2.2"/>',
  vertical: '<rect x="3.5" y="1.5" width="9" height="5" rx="1"/><rect x="3.5" y="9.5" width="9" height="5" rx="1"/>',
  rtl: '<rect x="1.5" y="2" width="13" height="12" rx="1.5"/><path d="M11 8H5m2.5-2.5L5 8l2.5 2.5"/>',
  ltr: '<rect x="1.5" y="2" width="13" height="12" rx="1.5"/><path d="M5 8h6m-2.5-2.5L11 8l-2.5 2.5"/>',
  spread: '<rect x="1.5" y="2" width="13" height="12" rx="1.5"/><path d="M8 2v12"/>',
  dice: '<rect x="2.2" y="2.2" width="11.6" height="11.6" rx="2.2"/><circle cx="5.5" cy="5.5" r=".9" fill="currentColor" stroke="none"/><circle cx="10.5" cy="5.5" r=".9" fill="currentColor" stroke="none"/><circle cx="8" cy="8" r=".9" fill="currentColor" stroke="none"/><circle cx="5.5" cy="10.5" r=".9" fill="currentColor" stroke="none"/><circle cx="10.5" cy="10.5" r=".9" fill="currentColor" stroke="none"/>',
};

export function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 16 16');
  svg.setAttribute('class', `icon icon-${name}`);
  svg.setAttribute('aria-hidden', 'true');
  svg.innerHTML = ICONS[name];
  return svg;
}

// Shows the first `visible` children of `container`; a toggle reveals the rest.
export function collapse(container, visible, wrap) {
  const items = [...container.children];
  if (items.length <= visible) return container;
  items.slice(visible).forEach((el) => el.classList.add('extra'));
  container.classList.add('collapsed');
  const button = h('button.more', { type: 'button', 'aria-expanded': 'false' }, W.more);
  button.addEventListener('click', () => {
    const open = container.classList.toggle('collapsed') === false;
    button.textContent = open ? W.less : W.more;
    button.setAttribute('aria-expanded', String(open));
  });
  container.append(wrap ? h(wrap, { class: 'more-wrap' }, button) : button);
  return container;
}

export function interleave(nodes, separator) {
  return nodes.flatMap((node, i) => (i ? [separator(), node] : [node]));
}
