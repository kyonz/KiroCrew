// The organization's branding on the portal's elements: the ghost mascot switch
// and the accent colour, both from `GET /api/v1/info`.
//
// `accent_color` becomes the dashboard's accent family, derived by the
// dashboard's own code (`brand-accent.js`, a byte-for-byte copy of
// website/src/whiteLabel/brandAccentCore.js), per mode, and lands in one
// stylesheet every element adopts after the theme. It sets only the private
// `--_brand-*` names theme.css reads between a host's tokens and the stock
// accent, so a host's `--accent` (or `--kc-accent`) still wins over the brand.

import { deriveBrandAccent } from './brand-accent.js';

const HEX = /^#[0-9a-fA-F]{6}$/;

/** The painted brand accent; empty until a colour arrives. */
export const brandSheet = new CSSStyleSheet();
let painted = '';
let mascot = true;
let accent = '';

function block(family) {
  return Object.entries(family)
    .map(([name, value]) => `--_brand-${name.slice(2)}: ${value};`)
    .join(' ');
}

/** The sheet text that paints *color*, or `''` for anything that is not `#rrggbb`. */
export function brandAccentCss(color) {
  const light = deriveBrandAccent(color, 'light');
  const dark = deriveBrandAccent(color, 'dark');
  if (!light || !dark) return '';
  return `:host { ${block(light)} }\n@media (prefers-color-scheme: dark) { :host { ${block(dark)} } }\n`;
}

function paintBrandAccent(color) {
  const text = brandAccentCss(color);
  if (text === painted) return;
  painted = text;
  brandSheet.replaceSync(text);
}

/**
 * Take the mascot switch and the accent from GET /api/v1/info. With `mascot`
 * off every surface draws its plain mark instead of a ghost; with an
 * `accent_color` every element takes its accent family, and the Crew faces sit
 * on that colour rather than on the seeded palette, the way the dashboard draws
 * them with `hueTile` off.
 */
export function applyBranding(info) {
  if (!info) return;
  const nextMascot = info.mascot !== false;
  const nextAccent = typeof info.accent_color === 'string' && HEX.test(info.accent_color) ? info.accent_color : '';
  paintBrandAccent(nextAccent);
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

/** The organization's `#rrggbb` accent as configured, or `''`. */
export function brandAccent() {
  return accent;
}
