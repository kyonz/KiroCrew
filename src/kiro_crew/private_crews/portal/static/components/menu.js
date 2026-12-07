// An actions menu: an icon button that opens a popover list of items, with
// arrow-key navigation and light dismiss (the Popover API's top layer, so a
// card's overflow never clips it).

import { h, iconButton } from './base.js';
import { icon } from '../icons.js';

export const menuStyles = `
.menu { position: fixed; inset: auto; margin: 0; min-width: 184px; padding: 4px; border: 1px solid var(--_border); border-radius: var(--_radius); background: var(--_surface); color: var(--_fg); box-shadow: var(--_shadow-lg); font: inherit; }
.menu:not(:popover-open) { display: none; }
.menu-item { display: flex; align-items: center; gap: var(--_s2); width: 100%; height: 34px; padding: 0 var(--_s3); border: 0; border-radius: var(--_radius-sm); background: transparent; color: var(--_fg-strong); font: inherit; text-align: left; cursor: pointer; }
.menu-item:hover, .menu-item:focus-visible { background: var(--_surface-hover); outline: none; }
.menu-item .icon { color: var(--_muted); }
.menu-item.danger, .menu-item.danger .icon { color: var(--_danger); }
.menu-sep { height: 1px; margin: 4px 0; background: var(--_border); }
`;

let menuCount = 0;

/**
 * `[trigger, popover]` for `items` (`{label, icon, onSelect, danger, part}`, or
 * `'-'` for a separator). Put both in the same shadow root.
 */
export function actionsMenu(label, items, { part = 'menu' } = {}) {
  const id = `kc-menu-${++menuCount}`;
  const trigger = iconButton('more', label, { part: 'menu-button', attrs: { 'aria-haspopup': 'menu', 'aria-expanded': 'false', 'aria-controls': id } });
  const menu = h('div', { id, class: 'menu', part, attrs: { role: 'menu', popover: 'auto', 'aria-label': label } });
  for (const item of items) {
    if (!item) continue;
    if (item === '-') {
      menu.append(h('div', { class: 'menu-sep', attrs: { role: 'separator' } }));
      continue;
    }
    menu.append(
      h(
        'button',
        {
          type: 'button',
          class: ['menu-item', item.danger && 'danger'],
          part: item.part ? `menu-item ${item.part}` : 'menu-item',
          attrs: { role: 'menuitem', tabindex: '-1' },
          on: {
            click: () => {
              menu.hidePopover();
              item.onSelect();
            },
          },
        },
        item.icon ? icon(item.icon) : null,
        h('span', { text: item.label }),
      ),
    );
  }
  const entries = () => [...menu.querySelectorAll('.menu-item')];
  const place = () => {
    const box = trigger.getBoundingClientRect();
    const width = menu.offsetWidth;
    const height = menu.offsetHeight;
    let left = box.right - width;
    if (left < 8) left = Math.min(box.left, window.innerWidth - width - 8);
    let top = box.bottom + 4;
    if (top + height > window.innerHeight - 8) top = Math.max(8, box.top - height - 4);
    menu.style.left = `${Math.max(8, left)}px`;
    menu.style.top = `${top}px`;
  };
  trigger.addEventListener('click', () => {
    if (menu.matches(':popover-open')) menu.hidePopover();
    else menu.showPopover();
  });
  trigger.addEventListener('keydown', (event) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      menu.showPopover();
      const list = entries();
      (event.key === 'ArrowDown' ? list[0] : list[list.length - 1])?.focus();
    }
  });
  menu.addEventListener('toggle', (event) => {
    const open = event.newState === 'open';
    trigger.setAttribute('aria-expanded', String(open));
    if (open) {
      place();
      entries()[0]?.focus();
    } else if (menu.contains(menu.getRootNode().activeElement)) {
      trigger.focus();
    }
  });
  menu.addEventListener('keydown', (event) => {
    const list = entries();
    const index = list.indexOf(menu.getRootNode().activeElement);
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      list[(index + 1) % list.length].focus();
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      list[(index - 1 + list.length) % list.length].focus();
    } else if (event.key === 'Home') {
      event.preventDefault();
      list[0].focus();
    } else if (event.key === 'End') {
      event.preventDefault();
      list[list.length - 1].focus();
    } else if (event.key === 'Tab') {
      menu.hidePopover();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      menu.hidePopover();
      trigger.focus();
    }
  });
  return [trigger, menu];
}
