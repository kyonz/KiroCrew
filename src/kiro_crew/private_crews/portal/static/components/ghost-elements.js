// The ghost's small elements, each a port of a dashboard component:
//
//   <kc-looking-ghost size>   LookingGhost: the ghost peeking up from an accent
//                             disc, its eyes following the pointer on a spring.
//   <kc-ghost-confetti size>  FirstRunConfetti: that ghost with one short,
//                             fixed-seed burst of confetti.
//   <kc-ghost-loader>         ChatFooter's SwapCarousel: four ghost poses that
//                             cross-fade and trade places, a beat apart.
//
// and `ghostAside()`, OnboardingChapterShell's accent panel with its floating
// ghosts, for the sign-in and first-boot screens. `ghostStyles` is the CSS the
// host of an aside or of an empty-state ghost adopts.

import { KcElement, h } from './base.js';
import { EASE, GHOST_POSES, asset, floatingGhost, kiroGhost, mascotOn, reducedMotion } from './ghost-art.js';

/** The CSS for `ghostAside()`, `floatingGhost()` and the Kiro ghost glyph. */
export const ghostStyles = `
  .kiro-ghost { display: block; width: 100%; height: 100%; overflow: visible; }
  .float-ghost { position: absolute; z-index: 0; pointer-events: none; filter: drop-shadow(0 12px 20px rgba(24, 20, 38, 0.26)); }
  .float-ghost .turn { width: 100%; height: 100%; }
  .float-ghost.bobbing { animation: kc-ghost-bob 3.8s ${EASE.inOut} infinite; }
  @keyframes kc-ghost-bob { 0%, 100% { transform: translateY(-5px); } 50% { transform: translateY(5px); } }
  .aside { position: relative; display: flex; overflow: hidden; background: var(--_accent); color: var(--_accent-fg); }
  .aside .copy { position: relative; z-index: 1; display: flex; flex-direction: column; width: 100%; padding: var(--_s10); }
  .aside .lockup { display: flex; align-items: center; gap: var(--_s3); }
  .aside .lockup .glyph { width: 28px; height: 32px; flex: none; }
  .aside .lockup img { width: 32px; height: 32px; object-fit: contain; border-radius: var(--_radius-sm); }
  .aside .lockup span { font-size: 15px; font-weight: 600; letter-spacing: .025em; }
  .aside .words { margin-top: auto; max-width: 290px; }
  .aside h2 { color: inherit; font-size: clamp(2.2rem, 4vw, 3.5rem); font-weight: 600; line-height: 1.05; letter-spacing: -0.02em; }
  .aside p { margin-top: var(--_s5); max-width: 270px; font-size: 0.93em; line-height: 1.6; color: color-mix(in srgb, var(--_accent-fg) 80%, transparent); }
  .g1 { left: -2rem; top: 24%; width: 5rem; height: 6rem; }
  .g2 { right: -1.25rem; top: 1.25rem; width: 5rem; height: 7rem; }
  .g3 { bottom: -6.5rem; right: -10rem; width: 12rem; height: 16rem; }
  .g4 { top: -5rem; left: 40%; width: 9rem; height: 12rem; }
  @media (min-width: 1024px) { .g1 { width: 6rem; height: 7rem; } .g2 { width: 7rem; height: 9rem; } }
  @media (max-width: 1023px) { .g3, .g4 { display: none; } }
  @media (max-width: 639px) { .g1, .g2 { display: none; } .aside .copy { padding: var(--_s6); } .aside h2 { font-size: 1.6rem; margin-top: var(--_s4); } .aside p { display: none; } }
  .shell { display: flex; width: min(1040px, 100%); min-height: min(640px, calc(100vh - 64px)); overflow: clip; border: 1px solid var(--_border); border-radius: 16px; background: var(--_surface); box-shadow: var(--_shadow-lg); animation: kc-shell-in .35s ${EASE.rise} backwards; }
  .shell > .aside { width: 40%; flex: none; }
  .shell > .card { flex: 1; align-content: center; margin: 0 auto; border: 0; border-radius: 0; box-shadow: none; background: transparent; }
  .shell kc-looking-ghost { justify-self: center; }
  @keyframes kc-shell-in { from { opacity: 0; transform: translateY(8px); } }
  @media (max-width: 639px) { .shell { flex-direction: column; min-height: 0; } .shell > .aside { width: auto; min-height: 160px; } }
`;

/**
 * The accent panel of the sign-in and setup screens: the brand lockup, a
 * headline and a line of copy, and four ghosts floating in from the edges at
 * OnboardingChapterShell's positions and delays. A logo replaces the lockup's
 * ghost; with the mascot off the floating ghosts are left out.
 */
export function ghostAside({ productName, logoUrl = '', headline, body }) {
  const glyph = logoUrl
    ? h('img', { src: logoUrl, alt: '', part: 'logo' })
    : mascotOn()
      ? h('span', { class: 'glyph', part: 'logo' }, kiroGhost())
      : null;
  const ghosts = mascotOn()
    ? [
        floatingGhost({ className: 'g1', delay: 0.15, rotate: 90 }),
        floatingGhost({ className: 'g2', delay: 0.35, rotate: -12 }),
        floatingGhost({ className: 'g3', delay: 0.55 }),
        floatingGhost({ className: 'g4', delay: 0.75, rotate: 180 }),
      ]
    : [];
  return h(
    'aside',
    { class: 'aside', part: 'aside' },
    ghosts,
    h(
      'div',
      { class: 'copy' },
      h('div', { class: 'lockup' }, glyph, h('span', { text: productName })),
      h('div', { class: 'words' }, h('h2', { text: headline }), body ? h('p', { text: body }) : null),
    ),
  );
}

// -- <kc-looking-ghost> ---------------------------------------------------------

// LookingGhost's numbers: how far the eyes move in the mark's own units, the
// pointer distance over which they reach it, and the framer-motion spring.
const EYE_REACH_X = 55;
const EYE_REACH_Y = 40;
const EASE_DISTANCE = 300;
const SPRING = { stiffness: 500, damping: 40, mass: 0.4 };
const MARK_SCALE = 0.095;

/** One axis of a framer-motion spring, stepped at a fixed 240 Hz. */
class SpringAxis {
  constructor() {
    this.x = 0;
    this.v = 0;
    this.target = 0;
  }

  step(seconds) {
    const dt = 1 / 240;
    for (let left = seconds; left > 0; left -= dt) {
      const step = Math.min(dt, left);
      const force = -SPRING.stiffness * (this.x - this.target) - SPRING.damping * this.v;
      this.v += (force / SPRING.mass) * step;
      this.x += this.v * step;
    }
  }

  get resting() {
    return Math.abs(this.x - this.target) < 0.005 && Math.abs(this.v) < 0.01;
  }
}

export class KcLookingGhost extends KcElement {
  static styles = `
    :host { display: inline-block; width: var(--size, 72px); height: var(--size, 72px); flex: none; }
    .disc { position: relative; width: 100%; height: 100%; overflow: hidden; border-radius: 50%; background: var(--_accent); }
    img { position: absolute; inset: 0; width: 100%; height: 100%; user-select: none; }
  `;

  static get observedAttributes() {
    return ['size'];
  }

  constructor() {
    super();
    this._x = new SpringAxis();
    this._y = new SpringAxis();
    this._frame = 0;
    this._last = 0;
    this._onMove = (event) => this.look(event);
  }

  get size() {
    return Number(this.getAttribute('size')) || 72;
  }

  attributeChangedCallback() {
    this.style.setProperty('--size', `${this.size}px`);
  }

  render() {
    this.style.setProperty('--size', `${this.size}px`);
    this._eyes = h('img', { src: asset('onboarding/looking-ghost-eyes.svg'), alt: '', draggable: false, part: 'eyes' });
    this.paint(
      h(
        'div',
        { class: 'disc', part: 'disc', attrs: { 'aria-hidden': 'true' } },
        h('img', { src: asset('onboarding/looking-ghost-body.svg'), alt: '', draggable: false, part: 'body' }),
        this._eyes,
      ),
    );
  }

  resume() {
    // A phone has no pointer to follow, and reduced motion keeps the eyes put.
    const still = reducedMotion() || (window.matchMedia && window.matchMedia('(hover: none)').matches);
    if (!still) window.addEventListener('pointermove', this._onMove);
  }

  pause() {
    window.removeEventListener('pointermove', this._onMove);
    cancelAnimationFrame(this._frame);
    this._frame = 0;
  }

  look(event) {
    const box = this.getBoundingClientRect();
    if (!box.width) return;
    const toPx = (MARK_SCALE * this.size) / 100;
    // The eyes sit right of and below the disc's centre.
    const dx = event.clientX - (box.left + box.width * 0.56);
    const dy = event.clientY - (box.top + box.height * 0.72);
    const d = Math.hypot(dx, dy) || 1;
    const k = Math.min(d / EASE_DISTANCE, 1);
    this._x.target = (dx / d) * EYE_REACH_X * k * toPx;
    this._y.target = (dy / d) * EYE_REACH_Y * k * toPx;
    if (!this._frame) {
      this._last = performance.now();
      this._frame = requestAnimationFrame((now) => this.tick(now));
    }
  }

  tick(now) {
    const seconds = Math.min((now - this._last) / 1000, 0.064);
    this._last = now;
    this._x.step(seconds);
    this._y.step(seconds);
    if (this._eyes) this._eyes.style.translate = `${this._x.x.toFixed(3)}px ${this._y.x.toFixed(3)}px`;
    this._frame = this._x.resting && this._y.resting ? 0 : requestAnimationFrame((next) => this.tick(next));
  }
}

// -- <kc-ghost-confetti> --------------------------------------------------------

const PIECES = 28;
const SEED = 7;
const COLORS = ['var(--_accent)', 'var(--_ok)', 'var(--_warn)', 'var(--_info)', 'var(--_accent-hover)'];

/** Park-Miller, FirstRunConfetti's fixed-seed generator: the same throw every time. */
function seeded(seed) {
  let s = seed;
  return () => {
    s = (s * 16807) % 2147483647;
    return (s - 1) / 2147483646;
  };
}

/** FirstRunConfetti's pieces, drawn in its order from its seed. */
export function confettiPieces() {
  const r = seeded(SEED);
  return Array.from({ length: PIECES }, (_, i) => ({
    i,
    x: (r() - 0.5) * 340,
    up: 70 + r() * 110,
    down: 160 + r() * 160,
    rot: (r() - 0.5) * 720,
    w: 5 + r() * 4,
    h: 8 + r() * 6,
    color: COLORS[i % COLORS.length],
    delay: r() * 0.08,
  }));
}

/**
 * Throw FirstRunConfetti's burst from the centre of `host` (positioned
 * relative): 1.5 s, sideways on easeOut, up for the first 30% on easeOut and
 * down on easeIn while it fades. The pieces leave once the last one lands.
 * Nothing is thrown under reduced motion.
 */
export function burst(host) {
  if (reducedMotion() || typeof host.animate !== 'function') return;
  const layer = h('span', { class: 'confetti', attrs: { 'aria-hidden': 'true' } });
  const runs = [];
  for (const p of confettiPieces()) {
    const piece = h('span', { class: 'piece', attrs: { 'data-confetti-piece': '' } });
    piece.style.width = `${p.w}px`;
    piece.style.height = `${p.h}px`;
    piece.style.marginLeft = `${-p.w / 2}px`;
    piece.style.marginTop = `${-p.h / 2}px`;
    piece.style.background = p.color;
    const across = h('span', { class: 'across' }, piece);
    layer.append(across);
    const timing = { duration: 1500, delay: p.delay * 1000, fill: 'both' };
    runs.push(across.animate([{ translate: '0 0' }, { translate: `${p.x}px 0` }], { ...timing, easing: EASE.out }));
    runs.push(piece.animate([{ rotate: '0deg' }, { rotate: `${p.rot}deg` }], { ...timing, easing: EASE.out }));
    runs.push(
      piece.animate(
        [
          { translate: '0 0', opacity: 1, offset: 0, easing: EASE.out },
          { translate: `0 ${-p.up}px`, opacity: 1, offset: 0.3, easing: EASE.in },
          { translate: `0 ${p.down}px`, opacity: 0, offset: 1 },
        ],
        timing,
      ),
    );
  }
  host.append(layer);
  Promise.all(runs.map((run) => run.finished)).then(() => layer.remove(), () => layer.remove());
}

/** CSS for `burst()`'s pieces; a host that throws confetti adopts it. */
export const confettiStyles = `
  .confetti { position: absolute; left: 50%; top: 50%; width: 0; height: 0; pointer-events: none; z-index: 2; }
  .confetti .across { position: absolute; left: 0; top: 0; }
  .confetti .piece { position: absolute; left: 0; top: 0; display: block; border-radius: 2px; }
`;

export class KcGhostConfetti extends KcElement {
  static styles = `
    :host { display: inline-block; position: relative; }
    .wrap { position: relative; display: block; line-height: 0; }
    ${confettiStyles}
  `;

  render() {
    const ghost = document.createElement('kc-looking-ghost');
    ghost.setAttribute('size', this.getAttribute('size') || '72');
    this._wrap = h('div', { class: 'wrap', part: 'wrap' }, ghost);
    this.paint(this._wrap);
  }

  resume() {
    // Once per showing, like the dashboard's: a re-render does not throw again.
    if (!this._thrown && this._wrap) {
      this._thrown = true;
      burst(this._wrap);
    }
  }
}

// -- <kc-ghost-loader> ----------------------------------------------------------

// SwapCarousel's beat: each slot's two layers trade places once per cycle, and
// a layer is re-sampled only inside the window where it is hidden in every slot.
const CYCLE_MS = 2800;
const SLOTS = 4;
const SWAP_A_MS = 2000;
const SWAP_B_MS = 800;

/** `SLOTS` distinct pose indices that repeat neither of the `avoid` sets. */
export function pickDistinct(total, ...avoid) {
  const n = Math.min(SLOTS, total);
  const same = (x, y) => Boolean(y) && y.length === x.length && x.every((v, i) => v === y[i]);
  for (let attempt = 0; attempt < 12; attempt++) {
    const pool = Array.from({ length: total }, (_, i) => i);
    for (let i = 0; i < n; i++) {
      const j = i + Math.floor(Math.random() * (total - i));
      [pool[i], pool[j]] = [pool[j], pool[i]];
    }
    const next = pool.slice(0, n);
    if (!avoid.some((a) => same(next, a))) return next;
  }
  return Array.from({ length: n }, (_, i) => i);
}

export class KcGhostLoader extends KcElement {
  static styles = `
    :host { display: inline-block; }
    .csb4 { display: flex; gap: 5px; padding: 2px 0; }
    .slot { position: relative; width: var(--slot, 14px); height: var(--slot, 14px); }
    .lyr { position: absolute; inset: 0; display: block; }
    .lyr img { display: block; width: 100%; height: 100%; object-fit: contain; }
    .lyr.a { animation: csb-a 2.8s ease-in-out infinite both; }
    .lyr.b { animation: csb-b 2.8s ease-in-out infinite both; }
    .slot:nth-child(2) .lyr { animation-delay: .25s; }
    .slot:nth-child(3) .lyr { animation-delay: .5s; }
    .slot:nth-child(4) .lyr { animation-delay: .75s; }
    @keyframes csb-a { 0%, 30% { opacity: 1; transform: translateY(0) scale(1); } 38% { opacity: 0; transform: translateY(-3px) scale(.6); } 45%, 82% { opacity: 0; transform: translateY(3px) scale(.6); } 90%, 100% { opacity: 1; transform: translateY(0) scale(1); } }
    @keyframes csb-b { 0%, 30% { opacity: 0; transform: translateY(3px) scale(.6); } 38% { opacity: 0; transform: translateY(3px) scale(.6); } 45% { opacity: 1; transform: translateY(-2px) scale(1); } 55% { opacity: 1; transform: translateY(0) scale(1); } 82% { opacity: 1; transform: translateY(0) scale(1); } 90% { opacity: 0; transform: translateY(-3px) scale(.6); } 100% { opacity: 0; transform: translateY(3px) scale(.6); } }
    @media (prefers-reduced-motion: reduce) { .lyr.a { animation: none; } .lyr.b { animation: none; opacity: 0; } }
  `;

  constructor() {
    super();
    this._a = pickDistinct(GHOST_POSES.length);
    this._b = pickDistinct(GHOST_POSES.length, this._a);
    this._timers = [];
  }

  render() {
    const slot = Number(this.getAttribute('size')) || 14;
    this.style.setProperty('--slot', `${slot}px`);
    const img = (index) => h('img', { src: asset(`ghost-poses/${GHOST_POSES[index]}.svg`), alt: '', draggable: false });
    this._slots = Array.from({ length: SLOTS }, (_, i) =>
      h('div', { class: 'slot' }, h('span', { class: 'lyr a', dataset: { layer: 'a' } }, img(this._a[i])), h('span', { class: 'lyr b', dataset: { layer: 'b' } }, img(this._b[i]))),
    );
    this.paint(h('div', { class: 'csb4', part: 'loader', attrs: { 'aria-hidden': 'true' } }, this._slots));
  }

  swap(layer) {
    if (layer === 'a') this._a = pickDistinct(GHOST_POSES.length, this._a, this._b);
    else this._b = pickDistinct(GHOST_POSES.length, this._b, this._a);
    const set = layer === 'a' ? this._a : this._b;
    // Only the picture changes: the layer that animates stays, so its fade never restarts.
    (this._slots || []).forEach((slot, i) => {
      const image = slot.querySelector(`.lyr.${layer} img`);
      if (image) image.src = asset(`ghost-poses/${GHOST_POSES[set[i]]}.svg`);
    });
  }

  resume() {
    if (reducedMotion() || this._timers.length) return;
    const arm = (layer, wait) => {
      this._timers.push(
        setTimeout(() => {
          this.swap(layer);
          this._timers.push(setInterval(() => this.swap(layer), CYCLE_MS));
        }, wait),
      );
    };
    arm('a', SWAP_A_MS);
    arm('b', SWAP_B_MS);
  }

  pause() {
    for (const id of this._timers) {
      clearTimeout(id);
      clearInterval(id);
    }
    this._timers = [];
  }
}
