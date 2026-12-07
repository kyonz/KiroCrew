// The hosted portal: every element from embed.js plus the <kc-portal> shell and
// its boot splash.

import { define } from './components/base.js';
import { KcPortal } from './components/portal.js';
import { KcGhostSplash } from './components/ghost-splash.js';
import './embed.js';

export * from './embed.js';
export { KcPortal, KcGhostSplash };

define('kc-ghost-splash', KcGhostSplash);
define('kc-portal', KcPortal);
