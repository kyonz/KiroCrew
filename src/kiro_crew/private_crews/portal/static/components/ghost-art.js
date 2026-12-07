// The Kiro ghost, shared by every portal surface that draws it: the mascot's
// art, whether the server's branding keeps it on, and the dashboard's motion
// numbers. The art is the dashboard's own: the path data below is
// website/src/components/KiroGhost.tsx (the Electron boot splash's ghost), and
// the files under ../assets are copies of website/src/assets, byte for byte.
// The timings and easings are the dashboard's too (tailwind-theme.css,
// OnboardingChapterShell's FloatingGhost, WelcomeView), so a ghost moves here
// the way it moves there.

import { h } from './base.js';

const SVG_NS = 'http://www.w3.org/2000/svg';

/** KiroGhost.tsx's viewBox and its three paths: body, left eye, right eye. */
export const GHOST_VIEWBOX = '255 110 745 980';
export const GHOST_BODY = 'M398.554 818.914C316.315 1001.03 491.477 1046.74 620.672 940.156C658.687 1059.66 801.052 970.473 852.234 877.795C964.787 673.567 919.318 465.357 907.64 422.374C827.637 129.443 427.623 128.946 358.8 423.865C342.651 475.544 342.402 534.18 333.458 595.051C328.986 625.86 325.507 645.488 313.83 677.785C306.873 696.424 297.68 712.819 282.773 740.645C259.915 783.881 269.604 867.113 387.87 823.883L399.051 818.914H398.554Z';
export const GHOST_EYES = [
  'M636.123 549.353C603.328 549.353 598.359 510.097 598.359 486.742C598.359 465.623 602.086 448.977 609.293 438.293C615.504 428.852 624.697 424.131 636.123 424.131C647.555 424.131 657.492 428.852 664.447 438.541C672.398 449.474 676.623 466.12 676.623 486.742C676.623 525.998 661.471 549.353 636.375 549.353H636.123Z',
  'M771.24 549.353C738.445 549.353 733.477 510.097 733.477 486.742C733.477 465.623 737.203 448.977 744.41 438.293C750.621 428.852 759.814 424.131 771.24 424.131C782.672 424.131 792.609 428.852 799.564 438.541C807.516 449.474 811.74 466.12 811.74 486.742C811.74 525.998 796.588 549.353 771.492 549.353H771.24Z',
];

/** The dashboard's easings: framer-motion's named curves and the Tailwind theme's. */
export const EASE = {
  out: 'cubic-bezier(0, 0, 0.58, 1)',
  in: 'cubic-bezier(0.42, 0, 1, 1)',
  inOut: 'cubic-bezier(0.42, 0, 0.58, 1)',
  // `animate-rise`, `animate-scale-in` and the slide-ins (tailwind-theme.css).
  rise: 'cubic-bezier(.16, 1, .3, 1)',
};

/**
 * FloatingGhost's entrance, `{type: 'spring', bounce: 0.45, duration: 0.45}`, as
 * a CSS `linear()` curve: framer-motion's own spring generator sampled every
 * 20 ms over its 450 ms run (website/node_modules/motion-dom `spring`).
 */
export const SPRING_POP = 'linear(0 0%, 0.112 4.4%, 0.3563 8.9%, 0.625 13.3%, 0.8525 17.8%, 1.0104 22.2%, 1.097 26.7%, 1.1258 31.1%, 1.1163 35.6%, 1.0872 40%, 1.053 44.4%, 1.023 48.9%, 1.0015 53.3%, 0.9891 57.8%, 0.9843 62.2%, 0.9849 66.7%, 0.9883 71.1%, 0.9926 75.6%, 0.9965 80%, 0.9994 84.4%, 1.0012 88.9%, 1.0019 93.3%, 1.002 97.8%, 1 100%)';

/** The URL of a file under ../assets, wherever this module was loaded from. */
export function asset(path) {
  return new URL(`../assets/${path}`, import.meta.url).href;
}

export function reducedMotion() {
  return Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
}

// -- branding ----------------------------------------------------------------

let mascot = true;
let accent = '';

/**
 * Take the mascot switch and the accent from GET /api/v1/info. With `mascot`
 * off every surface draws its plain mark instead of a ghost; with an
 * `accent_color` the Crew faces sit on that colour rather than on the seeded
 * palette, the way the dashboard draws them with `hueTile` off.
 */
export function applyBranding(info) {
  if (!info) return;
  const nextMascot = info.mascot !== false;
  const nextAccent = typeof info.accent_color === 'string' && /^#[0-9a-fA-F]{6}$/.test(info.accent_color) ? info.accent_color : '';
  if (nextMascot === mascot && nextAccent === accent) return;
  mascot = nextMascot;
  accent = nextAccent;
  // Every element re-renders on this event (KcElement), so a switch made in
  // Settings reaches the screens already open.
  document.dispatchEvent(new CustomEvent('kc-strings-changed'));
}

export function mascotOn() {
  return mascot;
}

export function brandAccent() {
  return accent;
}

// -- art ------------------------------------------------------------------------

/** The Kiro ghost as an inline SVG: white body, black eyes in one `.g-eyes` group. */
export function kiroGhost({ className = 'kiro-ghost' } = {}) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', GHOST_VIEWBOX);
  svg.setAttribute('fill', 'none');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', className);
  const body = document.createElementNS(SVG_NS, 'path');
  body.setAttribute('d', GHOST_BODY);
  body.setAttribute('fill', '#ffffff');
  const eyes = document.createElementNS(SVG_NS, 'g');
  eyes.setAttribute('class', 'g-eyes');
  for (const d of GHOST_EYES) {
    const eye = document.createElementNS(SVG_NS, 'path');
    eye.setAttribute('d', d);
    eye.setAttribute('fill', '#000000');
    eyes.append(eye);
  }
  svg.append(body, eyes);
  return svg;
}

/**
 * One of OnboardingChapterShell's FloatingGhosts: fades in and springs up from
 * 0.72 after `delay` seconds, then bobs 5px either way on a 3.8 s easeInOut
 * loop. `rotate` turns it to face into the panel. The dashboard turns its
 * ghost twice over (a Tailwind `rotate-*` class and framer-motion's own
 * `rotate`), so it is turned twice here too: the CSS `rotate` on the outside,
 * a transform on the art. Still under reduced motion.
 */
export function floatingGhost({ className = '', delay = 0, rotate = 0 } = {}) {
  const art = h('div', { class: 'turn' }, kiroGhost());
  art.style.transform = `rotate(${rotate}deg)`;
  const el = h('div', { class: ['float-ghost', className], attrs: { 'aria-hidden': 'true' } }, art);
  el.style.rotate = `${rotate}deg`;
  if (reducedMotion()) return el;
  el.style.animationDelay = `${delay}s`;
  el.classList.add('bobbing');
  const at = delay * 1000;
  el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 350, delay: at, easing: EASE.inOut, fill: 'backwards' });
  el.animate([{ scale: 0.72 }, { scale: 1 }], { duration: 450, delay: at, easing: SPRING_POP, fill: 'backwards' });
  return el;
}

/**
 * The dashboard's `animate-rise` entrance on `el` (8 px up and in, 0.35 s), held
 * invisible through a 60 ms-per-step stagger like its Settings cards. Skipped
 * under reduced motion, where the dashboard zeroes the stagger too.
 */
export function riseIn(el, index = 0) {
  if (reducedMotion() || typeof el.animate !== 'function') return;
  el.animate(
    [{ opacity: 0, transform: 'translateY(8px)' }, { opacity: 1, transform: 'translateY(0)' }],
    { duration: 350, delay: Math.min(index, 8) * 60, easing: EASE.rise, fill: 'backwards' },
  );
}

/** The ghost-pose files (website/src/assets/ghost-poses), in design-system order. */
export const GHOST_POSES = ['pose-1', 'pose-2', 'pose-3', 'pose-4', 'pose-5', 'pose-6', 'pose-7', 'pose-8'];

/**
 * The art at the top of an empty state: a floating ghost pose while the mascot
 * is on (WelcomeView's treatment: `animate-float` and a large drop shadow),
 * else the plain icon tile the portal always drew.
 */
export function emptyArt(iconNode, pose = 'pose-2') {
  if (!mascot) return h('div', { class: 'empty-icon' }, iconNode);
  return h(
    'div',
    { class: 'empty-ghost', part: 'empty-ghost', attrs: { 'aria-hidden': 'true', 'data-pose': pose } },
    h('img', { src: asset(`ghost-poses/${GHOST_POSES.includes(pose) ? pose : 'pose-2'}.svg`), alt: '', draggable: false }),
  );
}
