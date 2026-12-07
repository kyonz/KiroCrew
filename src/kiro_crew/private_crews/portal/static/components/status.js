// <kc-status state="running" connected>: a Crew's lifecycle state as a pill,
// plus whether the Crew holds its relay connection.

import { KcElement, h } from './base.js';
import { t } from '../strings.js';

export const STATES = ['stopped', 'provisioning', 'starting', 'running', 'draining', 'stopping', 'failed'];
export const TRANSITIONAL = new Set(['provisioning', 'starting', 'draining', 'stopping']);

const TONES = {
  stopped: 'neutral',
  provisioning: 'info',
  starting: 'info',
  running: 'ok',
  draining: 'warn',
  stopping: 'warn',
  failed: 'danger',
};

/**
 * A state pill element, for components that render one inline. A restart
 * (`restarting`, from the API) reads as one step: the drain shows as its own
 * state, then "Restarting" through the stop and the start, until the new Crew
 * is connected.
 */
export function statePill(state, connected, restarting = false) {
  const known = STATES.includes(state) ? state : 'stopped';
  if (restarting && known !== 'draining' && known !== 'failed' && !(known === 'running' && connected)) {
    return [
      h(
        'span',
        { class: ['pill', 'tone-info'], part: 'pill state state-restarting', attrs: { 'data-state': 'restarting' } },
        h('span', { class: ['dot', 'pulse'], attrs: { 'aria-hidden': 'true' } }),
        h('span', { text: t('crew.state.restarting') }),
      ),
    ];
  }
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
