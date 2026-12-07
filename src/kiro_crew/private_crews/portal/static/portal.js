// The hosted portal: every element from embed.js plus the <kc-portal> shell.

import { define } from './components/base.js';
import { KcPortal } from './components/portal.js';
import './embed.js';

export * from './embed.js';
export { KcPortal };

define('kc-portal', KcPortal);
