// <kc-ghost-splash>: the boot splash the portal shell shows over its first load
// in a browser tab, a port of the dashboard's Electron boot screen
// (website/electron/loading.html): ghosts pop in one after another around the
// edges of an accent backdrop, bob and blink, the product name appears, and the
// whole layer fades away. Its numbers are that page's: the ghost layout, the
// 210 ms stagger, the 1.6 s floor, the pop and bob keyframes, the blink loop,
// the leave-and-return churn after 5 s, and the contrast-picked ink.
//
// The shell calls `ready()` once the page under it is ready; the splash then
// holds for its floor, shows the name, fades and removes itself, firing
// `kc-splash-done`. A click or a key ends it early. Under reduced motion every
// ghost shows at once and nothing moves.

import { KcElement, h } from './base.js';
import { kiroGhost, reducedMotion } from './ghost-art.js';
import { t } from '../strings.js';

// edge drives base rotation so heads face into the frame; ax/ay are the ghost's
// centre as a fraction of the viewport.
const GH = [
  { ax: 0.22, ay: 0.015, size: 152, edge: 'top', depth: 1, flip: true },
  { ax: 0.7, ay: 0.02, size: 206, edge: 'top', depth: 1 },
  { ax: 0.012, ay: 0.4, size: 178, edge: 'left', depth: 0.96 },
  { ax: 0.988, ay: 0.58, size: 194, edge: 'right', depth: 1 },
  { ax: 0.3, ay: 0.99, size: 322, edge: 'bottom', depth: 1 },
  { ax: 0.85, ay: 0.19, size: 100, edge: 'free', depth: 0.76, flip: true },
  { ax: 0.13, ay: 0.74, size: 122, edge: 'free', depth: 0.9 },
  { ax: 0.66, ay: 0.78, size: 112, edge: 'free', depth: 0.82, flip: true },
];
const BASE_ROT = { top: 180, left: 90, right: -90, bottom: 0, free: 0 };
const REF_W = 1280;
const REF_H = 860;
const MIN_FLOOR_MS = 1600;
const MIN_GHOSTS = 5;
const STAGGER_MS = 210;
const CHURN_START = 5000;
const CHURN_TICK = [750, 950];
const CHURN_GONE = [1450, 1750];

const rnd = (a, b) => a + Math.random() * (b - a);

function toRgb(hex) {
  let value = hex.replace('#', '');
  if (value.length === 3) value = [...value].map((c) => c + c).join('');
  return [0, 2, 4].map((i) => parseInt(value.slice(i, i + 2), 16));
}

function luminance(rgb) {
  const [r, g, b] = rgb.map((v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

const ratio = (a, b) => (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);

/** loading.html's applyInk: white, unless white fails its WCAG bar on this accent. */
export function inkFor(accent) {
  if (!/^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.test(accent || '')) return { title: '#ffffff', status: '#ffffff', shadow: '0 6px 34px rgba(0,0,0,0.30)' };
  const rgb = toRgb(accent);
  const white = luminance([255, 255, 255]);
  const centre = luminance(rgb.map((v) => Math.round(v * 0.8 + 255 * 0.2)));
  const dark = 'rgb(24,20,38)';
  const titleDark = ratio(white, centre) < 3.0;
  return {
    title: titleDark ? dark : '#ffffff',
    status: ratio(white, luminance(rgb)) < 4.5 ? dark : '#ffffff',
    shadow: titleDark ? '0 2px 12px rgba(0,0,0,0.10)' : '0 6px 34px rgba(0,0,0,0.30)',
  };
}

export class KcGhostSplash extends KcElement {
  static styles = `
    :host { position: fixed; inset: 0; z-index: 1000; display: block; }
    .stage { position: fixed; inset: 0; overflow: hidden; background: radial-gradient(circle at 50% 42%, color-mix(in srgb, var(--_accent) 80%, #ffffff 20%), var(--_accent) 74%); opacity: 1; transition: opacity .5s ease; will-change: opacity; cursor: default; }
    .stage.gone { opacity: 0; }
    .ghost { position: absolute; left: 0; top: 0; opacity: 0; will-change: opacity; }
    .float { width: 100%; height: 100%; animation: bob 3s ease-in-out infinite; }
    @keyframes bob { 0%, 100% { transform: translateY(-4px); } 50% { transform: translateY(4px); } }
    .tilt, .pop { width: 100%; height: 100%; }
    @keyframes popIn { 0% { transform: scale(0); } 55% { transform: scale(1.14); } 78% { transform: scale(0.95); } 100% { transform: scale(1); } }
    .pop.popIn { animation: popIn .46s cubic-bezier(.34, 1.4, .5, 1) both; }
    @keyframes popOut { 0% { transform: scale(1); } 28% { transform: scale(1.16); } 100% { transform: scale(0); } }
    .pop.popOut { animation: popOut .3s cubic-bezier(.5, 0, .8, .2) forwards; }
    .kiro-ghost { width: 100%; height: 100%; display: block; }
    .g-eyes { transform-box: fill-box; transform-origin: center; transition: transform .09s ease; }
    .g-eyes.blink { transform: scaleY(.08); }
    .title { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%) translateY(10px) scale(.96); opacity: 0; z-index: 60; font-size: 66px; font-weight: 600; letter-spacing: -0.01em; color: var(--ink, #fff); text-shadow: var(--title-shadow); transition: opacity .5s ease, transform .55s cubic-bezier(.2, 1, .3, 1); white-space: nowrap; max-width: 92vw; overflow: hidden; text-overflow: ellipsis; }
    .title.show { opacity: 1; transform: translate(-50%, -50%) translateY(0) scale(1); }
    .status { position: absolute; left: 50%; bottom: 6%; transform: translateX(-50%); display: inline-flex; align-items: center; gap: 9px; z-index: 50; background: color-mix(in srgb, var(--_accent) 92%, transparent); padding: 6px 12px; border-radius: 8px; font-size: 14px; font-weight: 600; color: var(--ink-status, #fff); }
    .status .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--ink-status, #fff); animation: pulse 1s ease-in-out infinite; }
    @keyframes pulse { 0%, 100% { opacity: .4; transform: scale(.8); } 50% { opacity: 1; transform: scale(1); } }
    @media (max-width: 600px) { .title { font-size: 40px; } }
    @media (prefers-reduced-motion: reduce) {
      .float, .status .dot { animation: none; }
      .pop.popIn, .pop.popOut { animation-duration: .01s; }
      .stage, .title { transition-duration: .01s; }
    }
  `;

  constructor() {
    super();
    this._ghosts = [];
    this._timers = [];
    this._ready = false;
    this._resolved = false;
    this._finished = false;
    this._shown = 0;
    this._next = 0;
    this._churnOrder = [];
    this._churnPtr = 0;
    this._onResize = () => this.layout();
    this._onSkip = () => this.fadeOut();
  }

  /** The accent the backdrop is painted in, for the ink choice: `#rrggbb` or ''. */
  set accent(value) {
    const ink = inkFor(value);
    this.style.setProperty('--ink', ink.title);
    this.style.setProperty('--ink-status', ink.status);
    this.style.setProperty('--title-shadow', ink.shadow);
  }

  render() {
    this._title = h('div', { class: 'title', part: 'splash-title', text: this.getAttribute('product') || '' });
    this._statusText = h('span', { text: t('ghosts.splash_loading') });
    this._host = h('div', { class: 'ghosts' });
    this._stage = h(
      'div',
      { class: 'stage', part: 'splash', attrs: { role: 'status', 'aria-live': 'polite' } },
      this._host,
      this._title,
      h('div', { class: 'status', part: 'splash-status' }, h('span', { class: 'dot', attrs: { 'aria-hidden': 'true' } }), this._statusText),
    );
    this.paint(this._stage);
  }

  resume() {
    if (this._ghosts.length) return;
    this._startedAt = performance.now();
    this._reduce = reducedMotion();
    this._ghosts = GH.map((cfg) => this.makeGhost(cfg));
    this._churnOrder = [...this._ghosts].sort(() => Math.random() - 0.5);
    window.addEventListener('resize', this._onResize);
    this._stage.addEventListener('click', this._onSkip);
    document.addEventListener('keydown', this._onSkip);
    if (this._reduce) {
      this._ghosts.forEach((g) => this.show(g));
      this._shown = this._ghosts.length;
      this.maybeResolve();
    } else {
      this.later(() => this.peekNext(), 200);
      this.later(() => this.blinkLoop(), 1200);
    }
  }

  pause() {
    window.removeEventListener('resize', this._onResize);
    document.removeEventListener('keydown', this._onSkip);
    for (const id of this._timers) clearTimeout(id);
    this._timers = [];
  }

  later(fn, ms) {
    this._timers.push(setTimeout(fn, ms));
  }

  scale() {
    return Math.max(0.55, Math.min(Math.min(window.innerWidth / REF_W, window.innerHeight / REF_H), 2.4));
  }

  place(g) {
    const s = this.scale();
    const w = g.cfg.size * s;
    const height = w * 1.31;
    g.el.style.width = `${w}px`;
    g.el.style.height = `${height}px`;
    g.el.style.left = `${g.cfg.ax * window.innerWidth - w / 2}px`;
    g.el.style.top = `${g.cfg.ay * window.innerHeight - height / 2}px`;
  }

  layout() {
    for (const g of this._ghosts) this.place(g);
  }

  makeGhost(cfg) {
    const pop = h('div', { class: 'pop' }, kiroGhost());
    const tilt = h('div', { class: 'tilt' }, pop);
    const float = h('div', { class: 'float' }, tilt);
    const el = h('div', { class: 'ghost', attrs: { 'aria-hidden': 'true' } }, float);
    el.style.filter = cfg.depth >= 0.9 ? 'drop-shadow(0 7px 14px rgba(20,8,50,0.32))' : `drop-shadow(0 5px 10px rgba(20,8,50,0.26)) blur(${(1 - cfg.depth) * 2.6}px)`;
    tilt.style.transform = `rotate(${BASE_ROT[cfg.edge] + rnd(-9, 9)}deg)${cfg.flip ? ' scaleX(-1)' : ''}`;
    float.style.animationDuration = `${rnd(2.4, 4.3).toFixed(2)}s`;
    float.style.animationDelay = `${(-rnd(0, 3)).toFixed(2)}s`;
    this._host.append(el);
    const g = { el, cfg, pop, eyes: el.querySelector('.g-eyes'), visible: false };
    this.place(g);
    return g;
  }

  popIn(g) {
    g.pop.classList.remove('popIn', 'popOut');
    void g.pop.offsetWidth;
    g.pop.classList.add('popIn');
  }

  show(g) {
    g.el.style.opacity = String(g.cfg.depth);
    g.visible = true;
    this.popIn(g);
  }

  blink(g) {
    g.eyes.classList.add('blink');
    this.later(() => g.eyes.classList.remove('blink'), 130);
  }

  blinkLoop() {
    if (this._resolved) return;
    const visible = this._ghosts.filter((g) => g.visible);
    if (visible.length) this.blink(visible[Math.floor(Math.random() * visible.length)]);
    this.later(() => this.blinkLoop(), rnd(900, 2400));
  }

  peekNext() {
    if (this._resolved) return;
    if (this._next < this._ghosts.length) {
      this.show(this._ghosts[this._next++]);
      this._shown++;
      this.maybeResolve();
      this.later(() => this.peekNext(), STAGGER_MS);
    } else {
      this.churnLoop();
    }
  }

  churn(g) {
    if (this._resolved) return;
    g.visible = false;
    g.pop.classList.remove('popIn');
    void g.pop.offsetWidth;
    g.pop.classList.add('popOut');
    this.later(() => {
      if (!this._resolved) this.show(g);
    }, rnd(CHURN_GONE[0], CHURN_GONE[1]));
  }

  churnLoop() {
    if (this._resolved) return;
    this.maybeResolve();
    if (this._resolved) return;
    const elapsed = performance.now() - this._startedAt;
    if (elapsed < CHURN_START) {
      this.later(() => this.churnLoop(), CHURN_START - elapsed + 50);
      return;
    }
    for (let tries = 0; tries < this._churnOrder.length; tries++) {
      const g = this._churnOrder[this._churnPtr];
      this._churnPtr = (this._churnPtr + 1) % this._churnOrder.length;
      if (g.visible) {
        this.churn(g);
        break;
      }
    }
    this.later(() => this.churnLoop(), rnd(CHURN_TICK[0], CHURN_TICK[1]));
  }

  /** The page under the splash is ready: hold the floor, show the name, fade. */
  ready() {
    this._ready = true;
    if (this._statusText) this._statusText.textContent = t('ghosts.splash_ready');
    this.maybeResolve();
  }

  maybeResolve() {
    if (this._resolved || !this._ready || this._shown < MIN_GHOSTS) return;
    const elapsed = performance.now() - this._startedAt;
    if (elapsed < MIN_FLOOR_MS) {
      this.later(() => this.maybeResolve(), MIN_FLOOR_MS - elapsed + 20);
      return;
    }
    this._resolved = true;
    this._ghosts.forEach((g) => {
      if (!g.visible && Math.random() < 0.5) this.show(g);
    });
    this.later(() => this._title.classList.add('show'), 220);
    this.later(() => this.fadeOut(), 1350);
  }

  fadeOut() {
    if (this._finished) return;
    this._finished = true;
    this._resolved = true;
    const done = () => {
      if (!this.isConnected) return;
      this.emit('kc-splash-done', {});
      this.remove();
    };
    this._stage.addEventListener('transitionend', done, { once: true });
    this._stage.classList.add('gone');
    setTimeout(done, 700);
  }
}
