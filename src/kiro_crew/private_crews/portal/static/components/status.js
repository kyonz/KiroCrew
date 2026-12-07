// <kc-status state="running" connected>: a Crew's lifecycle state as a pill,
// plus whether the Crew holds its relay connection.

import { KcElement, h } from './base.js';
import { t } from '../strings.js';

export const STATES = ['stopped', 'provisioning', 'starting', 'running', 'stopping', 'failed'];
export const TRANSITIONAL = new Set(['provisioning', 'starting', 'stopping']);

const TONES = {
  stopped: 'neutral',
  provisioning: 'info',
  starting: 'info',
  running: 'ok',
  stopping: 'warn',
  failed: 'danger',
};

/** A state pill element, for components that render one inline. */
export function statePill(state, connected) {
  const known = STATES.includes(state) ? state : 'stopped';
  const pills = [
    h(
      'span',
      { class: ['pill', `tone-${TONES[known]}`], part: `pill state state-${known}`, attrs: { 'data-state': known } },
      h('span', { class: ['dot', TRANSITIONAL.has(known) && 'pulse'], attrs: { 'aria-hidden': 'true' } }),
      h('span', { text: t(`crew.state.${known}`) }),
    ),
  ];
  if (known === 'running') {
    pills.push(
      h(
        'span',
        { class: ['pill', 'ring', connected ? 'tone-ok' : 'tone-warn'], part: connected ? 'pill connected' : 'pill not-connected' },
        h('span', { class: ['dot', !connected && 'pulse'], attrs: { 'aria-hidden': 'true' } }),
        h('span', { text: connected ? t('crew.connected') : t('crew.not_connected') }),
      ),
    );
  }
  return pills;
}

export class KcStatus extends KcElement {
  static styles = `
    :host { display: inline-flex; gap: 6px; flex-wrap: wrap; align-items: center; }
  `;

  static get observedAttributes() {
    return ['state', 'connected'];
  }

  attributeChangedCallback() {
    if (this._started) this.render();
  }

  render() {
    this.paint(statePill(this.getAttribute('state') || 'stopped', this.hasAttribute('connected')));
  }
}
