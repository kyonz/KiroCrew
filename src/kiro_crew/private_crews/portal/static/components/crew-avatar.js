// <kc-crew-avatar name pose bg state>: a Crew's ghost face, the dashboard's ICON
// avatar tier (website/src/lib/avatarPoses.ts + components/CrewAvatar.tsx +
// crewIconMotion.css) ported as it is: one of the shipped poses over a round
// tile, still while the Crew is stopped and moving as the dashboard moves a
// working crew while it runs.
//
// `pose` and `bg` come from the Crew's `look` (the server seeds them from the
// name exactly as the dashboard does). `state` is the Crew's lifecycle state:
//
//   running               the working motion: sway, bob, squash, blink, glance
//   provisioning/starting the eyes wake (blink and glance) on a fading-in body
//   stopping              the same, fading out
//   failed                the ghost's default error reaction, `shake`, twice
//   stopped               the still frame
//
// `celebrate-key` names whose first running Crew this is: the first time any
// Crew under that key comes up running and connected while the page watches,
// the avatar throws FirstRunConfetti's burst. With the mascot off it draws the
// initials tile the portal always drew.

import { KcElement, h, initials } from './base.js';
import { asset, brandAccent, mascotOn, reducedMotion } from './ghost-art.js';
import { burst, confettiStyles } from './ghost-elements.js';

/** The pose ids (avatarPoses.ts `POSE_IDS`), and the one a junk id falls back to. */
export const POSE_IDS = ['pose-1', 'pose-2', 'pose-3', 'pose-4', 'pose-5', 'pose-6', 'pose-7', 'pose-8', 'pose-9', 'pose-10', 'pose-11'];
const DEFAULT_POSE = 'pose-1';
const DEFAULT_BG = '#9046ff';
const BG_RE = /^#[0-9a-f]{6}$/i;

/** Each pose's eye centre in its 300-unit canvas: where a blink closes to. */
const EYE_CENTERS = {
  'pose-1': [181.9, 115.4],
  'pose-2': [158.8, 108],
  'pose-3': [231.8, 125.7],
  'pose-4': [114.8, 117.4],
  'pose-5': [172.5, 101.4],
  'pose-6': [108.1, 95.5],
  'pose-7': [206.4, 102.5],
  'pose-8': [157.8, 105.1],
  'pose-9': [181, 124.7],
  'pose-10': [102.7, 102.3],
  'pose-11': [198, 100.6],
};

// kiroGhostAvatar.ts: `BODY_MOTION.full` (the one amplitude an icon moves at),
// `SWAY_TEMPO`, `BODY_ORIGINS` and the `kg-look` glance, in its 1200-unit tile.
const MOTION = { fitScale: 0.94, fitDrop: 28, rise: 34, sink: 12, stretch: 0.05, sway: 3.2, secs: 1.6 };
const SWAY_TEMPO = 1.85;
const ORIGINS = { fit: [600, 600], sway: [600, 620], sq: [600, 985] };
const pct = (units) => String(+((units / 1200) * 100).toFixed(4));

/** `iconMotionVars()`: the custom properties the motion CSS below reads. */
export function iconMotionVars() {
  const m = MOTION;
  return {
    '--crew-icon-fit-drop': pct(m.fitDrop),
    '--crew-icon-fit-scale': String(m.fitScale),
    '--crew-icon-rise': pct(-m.rise),
    '--crew-icon-sink': pct(m.sink),
    '--crew-icon-stretch-x': String(1 + m.stretch),
    '--crew-icon-stretch-y': String(1 - m.stretch),
    '--crew-icon-squash-x': String(1 - m.stretch / 2),
    '--crew-icon-squash-y': String(1 + m.stretch),
    '--crew-icon-sway-from': `${-m.sway}deg`,
    '--crew-icon-sway-to': `${m.sway}deg`,
    '--crew-icon-secs': `${m.secs}s`,
    '--crew-icon-sway-secs': `${+(m.secs * SWAY_TEMPO).toFixed(4)}s`,
    '--crew-icon-fit-origin-x': pct(ORIGINS.fit[0]),
    '--crew-icon-fit-origin-y': pct(ORIGINS.fit[1]),
    '--crew-icon-sway-origin-x': pct(ORIGINS.sway[0]),
    '--crew-icon-sway-origin-y': pct(ORIGINS.sway[1]),
    '--crew-icon-sq-origin-x': pct(ORIGINS.sq[0]),
    '--crew-icon-sq-origin-y': pct(ORIGINS.sq[1]),
    '--crew-icon-look-right': pct(30),
    '--crew-icon-look-left': pct(-26),
  };
}

// -- the pose art ---------------------------------------------------------------

const sources = new Map();

/** A pose's SVG text, fetched once per page. */
function poseSource(pose) {
  if (!sources.has(pose)) {
    sources.set(
      pose,
      fetch(asset(`avatar-poses/${pose}.svg`))
        .then((response) => (response.ok ? response.text() : ''))
        .catch(() => ''),
    );
  }
  return sources.get(pose);
}

const RECT_RE = /<rect\b[^>]*\/>/;
const EYE_PATH_RE = /<path\b(?![^>]*\bfill=)[^>]*\/>/g;
const dataUri = (svg) => `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`;

/** `poseBodyDataUri` and `poseEyesDataUri`: the silhouette alone, and the two eyes alone. */
export function poseLayers(svg) {
  const body = svg.replace(RECT_RE, '').replace(EYE_PATH_RE, '');
  const open = (svg.match(/<svg\b[^>]*>/) || ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 300">'])[0];
  const eyes = `${open}${(svg.match(EYE_PATH_RE) || []).join('')}</svg>`;
  return { body: dataUri(body), eyes: dataUri(eyes) };
}

export function resolvePose(pose) {
  return POSE_IDS.includes(pose) ? pose : DEFAULT_POSE;
}

const LIVE = new Set(['provisioning', 'starting', 'draining', 'stopping']);

export class KcCrewAvatar extends KcElement {
  static styles = `
    :host { display: inline-block; position: relative; width: var(--size, 40px); height: var(--size, 40px); flex: none; }
    .tile { position: relative; display: block; width: 100%; height: 100%; overflow: hidden; border-radius: 50%; border: 1px solid var(--_border); }
    .tile span, .tile img { display: block; width: 100%; height: 100%; }
    .tile img { user-select: none; }
    .initials { display: grid; place-items: center; width: 100%; height: 100%; border-radius: var(--_radius); background: var(--_accent-subtle); color: var(--_accent-text); font-weight: 600; font-size: 0.85em; letter-spacing: .02em; }
    .initials.shared { background: color-mix(in srgb, var(--_info) 14%, transparent); color: var(--_info); }
    .eyes-layer { position: absolute; inset: 0; }

    /* crewIconMotion.css, as the dashboard ships it. */
    .motion .look { animation: crew-icon-look 4.4s ease-in-out infinite; }
    .motion .blink { animation: crew-icon-blink 2.6s infinite; transform-origin: calc(var(--crew-icon-eye-x) * 1%) calc(var(--crew-icon-eye-y) * 1%); }
    .motion .fit { transform: translateY(calc(var(--crew-icon-fit-drop) * 1%)) scale(var(--crew-icon-fit-scale)); transform-origin: calc(var(--crew-icon-fit-origin-x) * 1%) calc(var(--crew-icon-fit-origin-y) * 1%); }
    .motion .sway { animation: crew-icon-sway var(--crew-icon-sway-secs) ease-in-out infinite; transform-origin: calc(var(--crew-icon-sway-origin-x) * 1%) calc(var(--crew-icon-sway-origin-y) * 1%); }
    .motion .bob { animation: crew-icon-bob var(--crew-icon-secs) ease-in-out infinite; }
    .motion .sq { position: relative; animation: crew-icon-sq var(--crew-icon-secs) ease-in-out infinite; transform-origin: calc(var(--crew-icon-sq-origin-x) * 1%) calc(var(--crew-icon-sq-origin-y) * 1%); }
    @keyframes crew-icon-sway { 0%, 100% { transform: rotate(var(--crew-icon-sway-from)); } 50% { transform: rotate(var(--crew-icon-sway-to)); } }
    @keyframes crew-icon-bob { 0%, 100% { transform: translateY(calc(var(--crew-icon-sink) * 1%)); } 50% { transform: translateY(calc(var(--crew-icon-rise) * 1%)); } }
    @keyframes crew-icon-sq { 0%, 100% { transform: scale(var(--crew-icon-stretch-x), var(--crew-icon-stretch-y)); } 50% { transform: scale(var(--crew-icon-squash-x), var(--crew-icon-squash-y)); } }
    @keyframes crew-icon-look { 0%, 26%, 100% { transform: translateX(0); } 34%, 50% { transform: translateX(calc(var(--crew-icon-look-right) * 1%)); } 60%, 84% { transform: translateX(calc(var(--crew-icon-look-left) * 1%)); } }
    @keyframes crew-icon-blink { 0%, 80%, 88%, 96%, 100% { transform: scaleY(1); } 84%, 92% { transform: scaleY(0.06); } }

    /* Waking: the eyes move, the body breathes in (or, stopping, out). */
    .waking .look { animation: crew-icon-look 4.4s ease-in-out infinite; }
    .waking .blink { animation: crew-icon-blink 2.6s infinite; transform-origin: calc(var(--crew-icon-eye-x) * 1%) calc(var(--crew-icon-eye-y) * 1%); }
    .waking .body { animation: crew-ghost-wake 2s ease-in-out infinite; }
    @keyframes crew-ghost-wake { 0%, 100% { opacity: .45; } 50% { opacity: 1; } }

    /* The ghost's default error reaction (kiroGhostAvatar.ts \`kg-shake\`), in tile percent. */
    .shake .body-all { animation: crew-ghost-shake 1.4s ease-out 2; }
    @keyframes crew-ghost-shake { 0%, 72%, 100% { transform: translateX(0); } 8% { transform: translateX(-2.5%); } 20% { transform: translateX(2.1667%); } 32% { transform: translateX(-1.5%); } 44% { transform: translateX(1%); } 56% { transform: translateX(-0.5%); } }
    ${confettiStyles}

    @media (prefers-reduced-motion: reduce) {
      .tile span, .tile img { animation: none !important; }
      .motion .fit { transform: none; }
    }
  `;

  static get observedAttributes() {
    return ['name', 'pose', 'bg', 'state', 'connected', 'size', 'shared'];
  }

  constructor() {
    super();
    this._layers = null;
    this._wasUp = undefined;
  }

  attributeChangedCallback(name, before, after) {
    if (!this._started || before === after) return;
    if (name === 'pose') this.load();
    this.render();
  }

  get pose() {
    return resolvePose(this.getAttribute('pose'));
  }

  get tile() {
    // A branded accent stands in for the seeded palette: the dashboard's `hueTile` off.
    const own = this.getAttribute('bg') || '';
    return brandAccent() || (BG_RE.test(own) ? own : DEFAULT_BG);
  }

  load() {
    const pose = this.pose;
    poseSource(pose).then((svg) => {
      if (!svg || pose !== this.pose) return;
      this._layers = { pose, svg, ...poseLayers(svg) };
      this.render();
    });
  }

  render() {
    const size = Number(this.getAttribute('size')) || 40;
    this.style.setProperty('--size', `${size}px`);
    const state = this.getAttribute('state') || 'stopped';
    this.noticeUp(state);
    if (!mascotOn()) {
      this.paint(h('span', { class: ['initials', this.hasAttribute('shared') && 'shared'], part: 'initials', attrs: { 'aria-hidden': 'true' } }, initials(this.getAttribute('name') || '')));
      return;
    }
    const layers = this._layers && this._layers.pose === this.pose ? this._layers : null;
    if (!layers) {
      this.paint(this.tileEl(state, []));
      return;
    }
    if (state === 'running' || LIVE.has(state) || state === 'failed') {
      this.paint(this.tileEl(state, this.moving(layers, state)));
      return;
    }
    // The still frame: the whole pose, its own rect repainted in the tile colour.
    const still = layers.svg.replace(/(<rect\b[^>]*\bfill=")[^"]*(")/, `$1${this.tile}$2`);
    this.paint(this.tileEl(state, [h('img', { src: dataUri(still), alt: '', draggable: false })]));
  }

  tileEl(state, children) {
    const kind = state === 'running' ? 'motion' : LIVE.has(state) ? 'waking' : state === 'failed' ? 'shake' : 'still';
    const tile = h('span', { class: ['tile', kind], part: `avatar-tile ${kind}`, attrs: { 'aria-hidden': 'true', 'data-state': state, 'data-pose': this.pose } }, children);
    tile.style.backgroundColor = this.tile;
    for (const [name, value] of Object.entries(iconMotionVars())) tile.style.setProperty(name, value);
    const [x, y] = EYE_CENTERS[this.pose];
    tile.style.setProperty('--crew-icon-eye-x', String(+((x / 300) * 100).toFixed(4)));
    tile.style.setProperty('--crew-icon-eye-y', String(+((y / 300) * 100).toFixed(4)));
    tile.style.opacity = state === 'stopping' ? '0.85' : '';
    return tile;
  }

  /** CrewAvatar's working icon: the body and eyes inside fit > sway > bob > squash. */
  moving(layers, state) {
    const eyes = h('span', { class: 'eyes-layer' }, h('span', { class: 'look' }, h('span', { class: 'blink' }, h('img', { src: layers.eyes, alt: '', draggable: false }))));
    const body = h('img', { class: 'body', src: layers.body, alt: '', draggable: false });
    if (state !== 'running') return [h('span', { class: 'body-all' }, h('span', { class: 'sq' }, body, eyes))];
    return [h('span', { class: 'fit' }, h('span', { class: 'sway' }, h('span', { class: 'bob' }, h('span', { class: 'sq' }, body, eyes))))];
  }

  /** Watch for this Crew coming up (running and connected) while the page is open. */
  noticeUp(state) {
    const up = state === 'running' && this.hasAttribute('connected');
    const key = this.getAttribute('celebrate-key');
    if (this._wasUp === false && up && key) this.celebrate(key);
    this._wasUp = up;
  }

  celebrate(key) {
    const storageKey = `kc-ghost-first-crew:${key}`;
    try {
      if (localStorage.getItem(storageKey)) return;
      localStorage.setItem(storageKey, '1');
    } catch {
      return;
    }
    if (!mascotOn() || reducedMotion()) return;
    // The burst lives outside paint()'s reach so the re-render it rides along with keeps it.
    const host = h('span', { class: 'burst-host', attrs: { 'data-keep': '' } });
    host.style.position = 'absolute';
    host.style.inset = '0';
    host.style.pointerEvents = 'none';
    this.shadowRoot.append(host);
    burst(host);
    setTimeout(() => host.remove(), 1800);
    this.emit('kc-crew-first-running', { key });
  }
}
