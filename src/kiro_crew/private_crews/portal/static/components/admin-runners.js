// <kc-admin-runners>: registered runners and their load, for an admin, with
// "Register runner": a one-time registration token and the ready-to-paste
// command that uses it. Fires `kc-runner-register` (cancelable),
// `kc-registration-token-created` (with `command` and `expires_at`),
// `kc-runner-remove` (cancelable) and `kc-runner-removed`. Attribute: `no-header`.

import { KcElement, button, confirmDialog, copyText, errorMessage, h, iconButton, modal, relativeTime, timeEl, toMillis, withBusy } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';
import { emptyArt } from './ghost-art.js';

const ONLINE_WITHIN_MS = 90 * 1000;
const REFRESH_MS = 15 * 1000;

export function runnerOnline(runner) {
  if (typeof runner.online === 'boolean') return runner.online;
  if (runner.status && runner.status !== 'active' && runner.status !== 'online') return false;
  const seen = toMillis(runner.last_seen_at);
  return Boolean(seen) && Date.now() - seen < ONLINE_WITHIN_MS;
}

function runnerLoad(runner) {
  const info = runner.info || {};
  const count = runner.crew_count ?? runner.load ?? info.crews ?? info.running;
  return typeof count === 'number' ? count : null;
}

export class KcAdminRunners extends KcElement {
  static styles = `
    .runner { display: flex; align-items: center; gap: var(--_s3); min-width: 200px; }
    .runner > div { display: grid; min-width: 0; }
    .runner-icon { display: grid; place-items: center; width: 32px; height: 32px; border-radius: var(--_radius-sm); background: var(--_surface-2); border: 1px solid var(--_border); color: var(--_muted); flex: none; }
    .meter { display: grid; gap: 4px; min-width: 96px; }
    .meter .bar { height: 5px; border-radius: 99px; background: var(--_surface-2); overflow: hidden; box-shadow: inset 0 0 0 1px var(--_border); }
    .meter .fill { display: block; height: 100%; border-radius: 99px; background: var(--_accent); }
    .meter span { font-size: 0.86em; font-variant-numeric: tabular-nums; }
    .skeleton.row { height: 52px; margin: var(--_s2) var(--_s4); }
    .expires { color: var(--_muted); font-size: 0.9em; }
  `;

  constructor() {
    super();
    this._runners = null;
    this._error = null;
    this._timer = 0;
  }

  resume() {
    clearInterval(this._timer);
    this._timer = setInterval(() => {
      if (document.visibilityState === 'visible') this.load();
    }, REFRESH_MS);
  }

  pause() {
    clearInterval(this._timer);
  }

  async load() {
    try {
      this._runners = await this.api.listRunners();
      this._error = null;
    } catch (err) {
      this._error = err;
      if (err.status === 401) this.fail(err, 'load');
    }
    this.render();
  }

  render() {
    const header = h(
      'header',
      { class: 'page-head', part: 'header' },
      h('div', null, h('h1', { part: 'title', text: t('runners.title') }), h('p', { part: 'subtitle', text: t('runners.subtitle') })),
      h('div', { class: 'actions' }, button(t('runners.register'), { kind: 'primary', iconName: 'plus', part: 'register-button', onClick: () => this.register(), attrs: { 'data-focus-key': 'register' } })),
    );
    let content;
    if (this._error && !this._runners) {
      const forbidden = this._error.status === 403;
      content = h(
        'div',
        { class: 'banner', part: 'error', attrs: { role: 'alert' } },
        icon(forbidden ? 'lock' : 'alert'),
        h('p', { class: 'grow', text: forbidden ? t('admin.forbidden') : errorMessage(this._error) }),
        forbidden ? null : button(t('common.retry'), { size: 'sm', onClick: () => this.load() }),
      );
    } else if (!this._runners) {
      content = h('div', { class: 'panel', attrs: { 'aria-busy': 'true' } }, [0, 1, 2].map(() => h('div', { class: 'skeleton row' })));
    } else if (!this._runners.length) {
      content = h(
        'div',
        { class: 'panel empty', part: 'empty' },
        emptyArt(icon('server', { size: 24 }), 'pose-6'),
        h('h2', { text: t('runners.empty_title') }),
        h('p', { text: t('runners.empty_body') }),
        button(t('runners.register'), { kind: 'primary', iconName: 'plus', onClick: () => this.register(), attrs: { 'data-focus-key': 'register-empty' } }),
      );
    } else {
      content = h(
        'div',
        { class: 'panel table-wrap', part: 'table' },
        h(
          'table',
          null,
          h(
            'thead',
            null,
            h(
              'tr',
              null,
              ['runners.col_runner', 'runners.col_labels', 'runners.col_status', 'runners.col_load', 'runners.col_last_seen'].map((key) => h('th', { attrs: { scope: 'col' }, text: t(key) })),
              h('th', { attrs: { scope: 'col' } }, h('span', { class: 'sr-only', text: t('common.more_actions') })),
            ),
          ),
          h('tbody', null, this._runners.map((runner) => this.row(runner))),
        ),
      );
    }
    this.paint(header, content);
  }

  row(runner) {
    const online = runnerOnline(runner);
    const info = runner.info || {};
    const load = runnerLoad(runner);
    const capacity = Number(runner.capacity) || 0;
    const sub = [info.hostname, info.isolation, info.version].filter((part) => typeof part === 'string' && part).join(' · ');
    let loadCell = h('span', { class: 'muted', text: '—' });
    if (load !== null && capacity) {
      const fill = h('span', { class: 'fill' });
      fill.style.width = `${Math.min(100, Math.round((load / capacity) * 100))}%`;
      loadCell = h('div', { class: 'meter', part: 'load' }, h('span', { text: t('runners.load', { count: load, capacity }) }), h('div', { class: 'bar', attrs: { 'aria-hidden': 'true' } }, fill));
    } else if (load !== null) {
      loadCell = h('span', { text: String(load) });
    }
    return h(
      'tr',
      { part: 'row', dataset: { id: runner.id } },
      h(
        'td',
        null,
        h(
          'div',
          { class: 'runner' },
          h('span', { class: 'runner-icon', attrs: { 'aria-hidden': 'true' } }, icon('server')),
          h('div', null, h('span', { class: 'cell-main', text: runner.name || runner.id }), h('span', { class: 'cell-sub mono', text: sub || runner.id })),
        ),
      ),
      h('td', null, h('div', { class: 'chips' }, (runner.labels || []).map((label) => h('span', { class: 'chip', text: label })), (runner.labels || []).length ? null : h('span', { class: 'muted', text: '—' }))),
      h(
        'td',
        null,
        h('span', { class: ['pill', online ? 'tone-ok' : 'tone-neutral'], part: `pill ${online ? 'online' : 'offline'}` }, h('span', { class: 'dot' }), h('span', { text: online ? t('runners.online') : t('runners.offline') })),
      ),
      h('td', null, loadCell),
      h('td', null, timeEl(runner.last_seen_at, t('common.never'))),
      h(
        'td',
        { class: 'actions' },
        button(t('runners.remove'), { size: 'sm', kind: 'ghost', iconName: 'trash', part: 'remove-button', onClick: () => this.remove(runner), attrs: { 'data-focus-key': `remove-${runner.id}` } }),
      ),
    );
  }

  register() {
    const labels = h('input', { class: 'input', part: 'input labels-input', attrs: { autofocus: true, autocomplete: 'off', placeholder: t('runners.labels_placeholder') } });
    const error = h('p', { class: 'error-text', attrs: { role: 'alert' }, hidden: true });
    const submit = button(t('runners.create_token'), { kind: 'primary', type: 'submit', part: 'submit-button' });
    const cancel = button(t('common.cancel'), { part: 'cancel-button' });
    const handle = modal(this.shadowRoot, {
      title: t('runners.register'),
      body: [h('label', { class: 'field' }, h('span', { class: 'label', text: t('runners.labels') }), labels, h('span', { class: 'hint', text: t('runners.labels_hint') })), error],
      footer: [cancel, submit],
      part: 'dialog register-dialog',
      wide: true,
      onSubmit: async () => {
        const list = labels.value
          .split(',')
          .map((label) => label.trim())
          .filter(Boolean);
        if (!this.emit('kc-runner-register', { labels: list }, { cancelable: true })) return handle.close();
        try {
          const answer = await withBusy(submit, this.api.createRegistrationToken(list));
          this.emit('kc-registration-token-created', { command: answer.command, expires_at: answer.expires_at, labels: list });
          this.showCommand(handle, answer);
        } catch (err) {
          error.textContent = errorMessage(err);
          error.hidden = false;
        }
      },
      onClose: () => this.load(),
    });
    cancel.addEventListener('click', () => handle.close());
  }

  showCommand(handle, answer) {
    const command = answer.command || answer.token || '';
    const copy = iconButton('copy', t('common.copy'), { part: 'copy-button' });
    copy.addEventListener('click', async () => {
      if (await copyText(command)) {
        copy.replaceChildren(icon('check'));
        this.notify(t('common.copied'));
      }
    });
    const done = button(t('tokens.done'), { kind: 'primary', part: 'done-button' });
    done.addEventListener('click', () => handle.close());
    handle.dialog.querySelector('.dialog-head h2').textContent = t('runners.command_title');
    handle.body.replaceChildren(
      h('div', { class: 'code', part: 'command' }, icon('terminal'), h('pre', { text: command }), copy),
      h('p', { class: 'expires', text: t('runners.command_body', { when: relativeTime(answer.expires_at, t('common.unknown')) }) }),
    );
    handle.footer.replaceChildren(done);
    copy.focus();
  }

  async remove(runner) {
    const name = runner.name || runner.id;
    const sure = await confirmDialog(this.shadowRoot, { title: t('runners.remove_title', { name }), body: t('runners.remove_body'), confirmLabel: t('runners.remove'), danger: true });
    if (!sure || !this.emit('kc-runner-remove', { runner }, { cancelable: true })) return;
    try {
      await this.api.removeRunner(runner.id);
      this._runners = (this._runners || []).filter((existing) => existing.id !== runner.id);
      this.render();
      this.notify(t('runners.removed', { name }));
      this.emit('kc-runner-removed', { runner });
    } catch (err) {
      this.fail(err, 'remove');
    }
  }
}
