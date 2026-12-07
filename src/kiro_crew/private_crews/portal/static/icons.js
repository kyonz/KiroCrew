// Inline line icons, built with DOM APIs (no icon font, no CDN, no markup
// strings). 24-unit grid, 1.75 stroke, `currentColor`, so an icon takes the
// color and size of the text around it.

const SVG_NS = 'http://www.w3.org/2000/svg';

// Each icon is a list of [element, attributes] pairs.
const SHAPES = {
  plus: [['path', { d: 'M12 5v14M5 12h14' }]],
  play: [['path', { d: 'M7 5.5v13a1 1 0 0 0 1.5.86l10.5-6.5a1 1 0 0 0 0-1.72L8.5 4.64A1 1 0 0 0 7 5.5Z' }]],
  stop: [['rect', { x: '6', y: '6', width: '12', height: '12', rx: '2' }]],
  external: [['path', { d: 'M14 4h6v6M20 4l-9 9M18 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4' }]],
  share: [
    ['circle', { cx: '18', cy: '5', r: '2.5' }],
    ['circle', { cx: '6', cy: '12', r: '2.5' }],
    ['circle', { cx: '18', cy: '19', r: '2.5' }],
    ['path', { d: 'm8.2 13.2 7.6 4.6M15.8 6.2l-7.6 4.6' }],
  ],
  users: [
    ['path', { d: 'M16 20v-1.5a3.5 3.5 0 0 0-3.5-3.5h-5A3.5 3.5 0 0 0 4 18.5V20' }],
    ['circle', { cx: '10', cy: '8', r: '3.5' }],
    ['path', { d: 'M20 20v-1.5a3.5 3.5 0 0 0-2.5-3.35M15 4.65a3.5 3.5 0 0 1 0 6.7' }],
  ],
  user: [
    ['circle', { cx: '12', cy: '8', r: '4' }],
    ['path', { d: 'M4.5 20a7.5 7.5 0 0 1 15 0' }],
  ],
  trash: [['path', { d: 'M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2' }]],
  more: [
    ['circle', { cx: '5', cy: '12', r: '1.25' }],
    ['circle', { cx: '12', cy: '12', r: '1.25' }],
    ['circle', { cx: '19', cy: '12', r: '1.25' }],
  ],
  copy: [
    ['rect', { x: '9', y: '9', width: '11', height: '11', rx: '2' }],
    ['path', { d: 'M5 15a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h9a1 1 0 0 1 1 1' }],
  ],
  check: [['path', { d: 'm5 12.5 4.5 4.5L19 7.5' }]],
  key: [
    ['circle', { cx: '8', cy: '15', r: '4' }],
    ['path', { d: 'm10.85 12.15 8.65-8.65M17 6l2.5 2.5M14.5 8.5 16.5 10.5' }],
  ],
  shield: [['path', { d: 'M12 3 5 6v5c0 4.5 3 8.3 7 10 4-1.7 7-5.5 7-10V6l-7-3Z' }]],
  server: [
    ['rect', { x: '3.5', y: '4', width: '17', height: '7', rx: '2' }],
    ['rect', { x: '3.5', y: '13', width: '17', height: '7', rx: '2' }],
    ['path', { d: 'M7.5 7.5h.01M7.5 16.5h.01' }],
  ],
  scroll: [['path', { d: 'M8 21h10a2 2 0 0 0 2-2V5a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v14a2 2 0 0 1-2 2h4ZM10 8h6M10 12h6M10 16h3' }]],
  logout: [['path', { d: 'M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3M10 17l5-5-5-5M15 12H4' }]],
  search: [
    ['circle', { cx: '11', cy: '11', r: '6.5' }],
    ['path', { d: 'm20 20-4.2-4.2' }],
  ],
  x: [['path', { d: 'M6 6l12 12M18 6 6 18' }]],
  refresh: [['path', { d: 'M20 11a8 8 0 0 0-14.6-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.6 4.5L20 16M20 20v-4h-4' }]],
  alert: [
    ['path', { d: 'M12 3.5 2.5 20h19L12 3.5Z' }],
    ['path', { d: 'M12 10v4.5M12 17.5h.01' }],
  ],
  terminal: [
    ['rect', { x: '3', y: '4', width: '18', height: '16', rx: '2' }],
    ['path', { d: 'm7 9 3 3-3 3M13 15h4' }],
  ],
  pencil: [['path', { d: 'M4 20h4L19 9a2.8 2.8 0 0 0-4-4L4 16v4ZM13.5 6.5l4 4' }]],
  link: [['path', { d: 'M10 14a4.5 4.5 0 0 0 6.4 0l3-3a4.5 4.5 0 0 0-6.4-6.4l-1 1M14 10a4.5 4.5 0 0 0-6.4 0l-3 3a4.5 4.5 0 0 0 6.4 6.4l1-1' }]],
  menu: [['path', { d: 'M4 7h16M4 12h16M4 17h16' }]],
  crew: [
    ['rect', { x: '4', y: '4', width: '16', height: '16', rx: '4' }],
    ['path', { d: 'M9 10v1M15 10v1M9 15.5c1.8 1.3 4.2 1.3 6 0' }],
  ],
  info: [
    ['circle', { cx: '12', cy: '12', r: '9' }],
    ['path', { d: 'M12 11v5M12 8h.01' }],
  ],
  lock: [
    ['rect', { x: '5', y: '11', width: '14', height: '9', rx: '2' }],
    ['path', { d: 'M8 11V8a4 4 0 0 1 8 0v3' }],
  ],
  chevronDown: [['path', { d: 'm6 9 6 6 6-6' }]],
  sliders: [
    ['path', { d: 'M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1' }],
    ['circle', { cx: '15', cy: '6', r: '2' }],
    ['circle', { cx: '9', cy: '12', r: '2' }],
    ['circle', { cx: '17', cy: '18', r: '2' }],
  ],
  image: [
    ['rect', { x: '3.5', y: '4.5', width: '17', height: '15', rx: '2' }],
    ['circle', { cx: '9', cy: '10', r: '1.75' }],
    ['path', { d: 'm20.5 16-4.5-4.5-8.5 8' }],
  ],
  gauge: [['path', { d: 'M4.2 17a8.5 8.5 0 1 1 15.6 0M12 14l3.5-4.5M12 14h.01' }]],
};

/** An `<svg>` for `name`, decorative (aria-hidden) unless `label` is given. */
export function icon(name, { size = 16, label = '' } = {}) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', String(size));
  svg.setAttribute('height', String(size));
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.75');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('part', 'icon');
  if (label) {
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', label);
  } else {
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
  }
  for (const [tag, attrs] of SHAPES[name] || []) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    svg.appendChild(node);
  }
  return svg;
}

export const iconNames = Object.keys(SHAPES);
