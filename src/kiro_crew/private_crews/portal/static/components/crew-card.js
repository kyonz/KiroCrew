// <kc-crew-card>: one Crew, with its state and the actions the caller may take.
//
// Set `.crew` to a Crew object from the API, or the `crew-id` attribute to have
// the card fetch it. Every action fires a cancelable `kc-crew-*` event first;
// a host that calls preventDefault() takes the action over.

import { KcElement, absoluteTime, button, confirmDialog, copyText, errorMessage, h, iconButton, initials, modal, relativeTime, safeHttpUrl, toMillis, withBusy } from './base.js';
import { actionsMenu, menuStyles } from './menu.js';
import { statePill, TRANSITIONAL } from './status.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';
import { changeRunAs, isOwnerRunAs, runAsText } from './run-as.js';

/** What `access` lets the caller do with `crew`. */
/** Whether `crew` is shared: with the caller, or (its owner's view) with anyone. */
export function isShared(crew) {
  return Boolean(crew && (crew.shared_with_you || Number(crew.share_count) > 0));
}

export function crewPermissions(crew) {
  const access = crew && crew.access;
  const manage = access === 'owner' || access === 'admin';
  return {
    open: Boolean(access),
    start: Boolean(access),
    stop: manage,
    share: manage,
    rename: manage,
    runAs: manage,
    delete: manage,
  };
}

/**
 * The link that opens `crew` (at `path`) for whoever follows it: the portal's
 * `#/open/<id>` route, which mints that person's own one-time link. A host may
 * rewrite `detail.url` in a `kc-crew-link` listener to point at its own console.
 */
export function crewLink(el, crew, path = '') {
  const base = new URL('/', el.api.baseUrl || location.origin);
  base.hash = `/open/${encodeURIComponent(crew.id)}${path ? `?path=${encodeURIComponent(path)}` : ''}`;
  const detail = { crew, path, url: base.href };
  if (!el.emit('kc-crew-link', detail, { cancelable: true })) return '';
  return detail.url;
}

/**
 * Open `crew` in a new tab through the server's one-time link. The tab is
 * opened before the request so a popup blocker sees the click, and its opener
 * is cut so the Crew's page cannot navigate this one.
 */
export async function openCrew(el, crew, { path = '', busyButton = null, sameTab = false } = {}) {
  if (!el.emit('kc-crew-open', { crew, path }, { cancelable: true })) return null;
  let tab = null;
  if (!sameTab) {
    tab = window.open('about:blank', '_blank');
    if (tab) tab.opener = null;
  }
  try {
    const request = el.api.openCrew(crew.id, path);
    const answer = busyButton ? await withBusy(busyButton, request, t('crew.opening')) : await request;
    const url = safeHttpUrl(answer.url, el.api.baseUrl || undefined);
    if (!url) throw Object.assign(new Error(t('open.failed')), { code: 'bad_url' });
    el.emit('kc-crew-opened', { crew: answer.crew || crew, url });
    if (tab) {
      tab.location.href = url;
    } else if (sameTab) {
      location.replace(url);
    } else {
      el.notify(t('crew.popup_blocked'), 'ok');
      location.assign(url);
    }
    return answer.crew || null;
  } catch (err) {
    if (tab) tab.close();
    throw err;
  }
}

export class KcCrewCard extends KcElement {
  static styles = `
    ${menuStyles}
    :host { display: block; container-type: inline-size; }
    .card { display: flex; flex-direction: column; gap: var(--_s4); height: 100%; padding: var(--_s5); border: 1px solid var(--_border); border-radius: var(--_radius-lg); background: var(--_surface); box-shadow: var(--_shadow-sm); transition: border-color .15s, box-shadow .15s, transform .15s; }
    .card:hover { border-color: var(--_border-strong); box-shadow: var(--_shadow); }
    .head { display: flex; align-items: flex-start; gap: var(--_s3); }
    .titles { flex: 1; min-width: 0; }
    .name { font-size: 1.05em; line-height: 1.35; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .sub { display: flex; align-items: center; gap: 6px; margin-top: 2px; color: var(--_muted); font-size: 0.88em; min-width: 0; }
    .sub span:last-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .sub .icon { width: 13px; height: 13px; }
    .avatar.square { width: 38px; height: 38px; font-size: 0.85em; }
    .avatar.shared { background: color-mix(in srgb, var(--_info) 14%, transparent); color: var(--_info); }
    .status { display: flex; flex-wrap: wrap; gap: 6px; }
    .detail { font-size: 0.88em; color: var(--_muted); padding: var(--_s2) var(--_s3); border-radius: var(--_radius-sm); background: var(--_surface-2); overflow-wrap: anywhere; }
    .detail.failed { color: var(--_danger); background: color-mix(in srgb, var(--_danger) 8%, transparent); }
    .facts { display: flex; flex-wrap: wrap; gap: var(--_s1) var(--_s4); color: var(--_muted); font-size: 0.86em; margin-top: auto; }
    .fact { display: inline-flex; align-items: center; gap: 6px; }
    .fact .icon { width: 14px; height: 14px; }
    .run-as { display: flex; align-items: center; gap: var(--_s2); min-width: 0; color: var(--_muted); font-size: 0.86em; }
    .run-as .icon { width: 14px; height: 14px; flex: none; }
    .run-as .what { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .run-as .link { flex: none; border: 0; padding: 0 2px; background: none; color: var(--_accent-text); font: inherit; font-weight: 500; cursor: pointer; border-radius: var(--_radius-sm); }
    .run-as .link:hover { text-decoration: underline; }
    .actions { display: flex; align-items: center; gap: var(--_s2); padding-top: var(--_s4); border-top: 1px solid var(--_border); }
    .actions .spacer { flex: 1; }
    @container (max-width: 300px) { .actions .btn span { display: none; } }
  `;

  static get observedAttributes() {
    return ['crew-id'];
  }

  constructor() {
    super();
    this._crew = null;
  }

  get crew() {
    return this._crew;
  }

  set crew(value) {
    this._crew = value || null;
    if (this._started) this.render();
  }

  attributeChangedCallback() {
    if (this._started) this.load();
  }

  async load() {
    const id = this.getAttribute('crew-id');
    if (!id || (this._crew && this._crew.id === id)) return;
    try {
      this.crew = await this.api.getCrew(id);
    } catch (err) {
      this.fail(err, 'load');
    }
  }

  /** Adopt `crew` as the latest state and tell listeners. */
  changed(crew) {
    if (!crew || !crew.id) return;
    this.crew = { ...this._crew, ...crew };
    this.emit('kc-crew-changed', { crew: this._crew });
  }

  render() {
    const crew = this._crew;
    if (!crew) {
      this.paint(
        h(
          'article',
          { class: 'card', part: 'card', attrs: { 'aria-busy': 'true' } },
          h('div', { class: 'head' }, h('div', { class: 'skeleton avatar square' }), h('div', { class: 'titles' }, h('div', { class: 'skeleton', attrs: { 'aria-hidden': 'true' } }))),
        ),
      );
      return;
    }
    const can = crewPermissions(crew);
    const state = crew.state || 'stopped';
    const shared = isShared(crew);
    const ownerName = crew.owner ? crew.owner.name || crew.owner.email : '';
    const owner = crew.access === 'owner' ? t('crew.owned_by_you') : ownerName ? t('crew.owned_by', { name: ownerName }) : '';

    const actions = [];
    const openButton = button(t('crew.open'), { kind: 'primary', size: 'sm', iconName: 'external', part: 'open-button', attrs: { 'data-focus-key': 'open' } });
    openButton.addEventListener('click', () => this.open(openButton));
    actions.push(openButton);
    if (state === 'stopped' || state === 'failed') {
      if (can.start) {
        const start = button(t('crew.start'), { size: 'sm', iconName: 'play', part: 'start-button', attrs: { 'data-focus-key': 'start' } });
        start.addEventListener('click', () => this.lifecycle('start', start));
        actions.push(start);
      }
    } else if (can.stop) {
      const stop = button(t('crew.stop'), { size: 'sm', iconName: 'stop', part: 'stop-button', attrs: { 'data-focus-key': 'stop' }, disabled: state === 'stopping' });
      stop.addEventListener('click', () => this.lifecycle('stop', stop));
      actions.push(stop);
    }
    actions.push(h('span', { class: 'spacer' }));
    if (can.share) {
      actions.push(iconButton('share', t('crew.share'), { onClick: () => this.share(), part: 'share-button', attrs: { 'data-focus-key': 'share' } }));
    }
    const [trigger, menu] = actionsMenu(t('crew.actions', { name: crew.name }), [
      can.rename && { label: t('crew.rename'), icon: 'pencil', onSelect: () => this.rename(), part: 'rename' },
      can.runAs && { label: t('runas.change'), icon: 'key', onSelect: () => this.changeRunAs(), part: 'run-as' },
      { label: t('crew.copy_link'), icon: 'link', onSelect: () => this.copyLink(), part: 'copy-link' },
      can.delete && '-',
      can.delete && { label: t('crew.delete'), icon: 'trash', danger: true, onSelect: () => this.destroy(), part: 'delete' },
    ]);
    trigger.dataset.focusKey = 'menu';
    actions.push(trigger, menu);

    const detail = crew.state_detail && (state === 'failed' || TRANSITIONAL.has(state)) ? crew.state_detail : '';
    const activity = toMillis(crew.last_activity_at);
    const facts = [
      h(
        'span',
        { class: 'fact', part: 'fact activity', title: activity ? absoluteTime(activity) : '' },
        icon('refresh'),
        h('span', { text: activity ? t('crew.last_active', { when: relativeTime(activity) }) : t('crew.never_active') }),
      ),
    ];
    if (crew.share_count !== undefined) {
      const count = Number(crew.share_count) || 0;
      facts.push(h('span', { class: 'fact', part: 'fact shares' }, icon(count ? 'users' : 'user'), h('span', { text: count ? t('crew.shared_with', { count }) : t('crew.not_shared') })));
    }
    if (crew.profile_id) {
      facts.push(h('span', { class: 'fact', part: 'fact profile' }, icon('server'), h('span', { text: crew.profile_name || crew.profile_id })));
    }

    this.paint(
      h(
        'article',
        { class: 'card', part: `card state-${state}`, attrs: { 'aria-label': crew.name, 'data-state': state } },
        h(
          'div',
          { class: 'head', part: 'header' },
          this.avatar(crew, state),
          h(
            'div',
            { class: 'titles' },
            h('h3', { class: 'name', part: 'name', text: crew.name, title: crew.name }),
            h(
              'div',
              { class: 'sub', part: 'meta' },
              icon(shared ? 'users' : 'user'),
              owner ? h('span', { text: crew.access === 'admin' && !crew.shared_with_you && crew.owner ? `${owner} · ${t('crew.access.admin')}` : owner }) : null,
            ),
          ),
        ),
        h('div', { class: 'status', part: 'status', attrs: { role: 'status' } }, statePill(state, Boolean(crew.connected), Boolean(crew.restarting))),
        detail ? h('p', { class: ['detail', state === 'failed' && 'failed'], part: 'state-detail', text: detail }) : null,
        this.runAsLine(crew, can),
        h('div', { class: 'facts', part: 'facts' }, facts),
        h('div', { class: 'actions', part: 'actions' }, actions),
      ),
    );
  }

  /**
   * The Crew's ghost face (<kc-crew-avatar>), one element for the card's life so
   * it can see the Crew come up and keep its motion running across re-renders.
   */
  avatar(crew, state) {
    if (!this._avatar) {
      this._avatar = document.createElement('kc-crew-avatar');
      this._avatar.api = this._client;
      this._avatar.setAttribute('part', 'avatar');
      this._avatar.setAttribute('exportparts', 'avatar-tile, initials');
    }
    const el = this._avatar;
    const look = crew.look || {};
    const set = (name, value) => (value ? el.setAttribute(name, value === true ? '' : value) : el.removeAttribute(name));
    set('name', crew.name || '');
    set('pose', look.pose || '');
    set('bg', look.bg || '');
    set('shared', isShared(crew));
    set('celebrate-key', crew.access === 'owner' && crew.owner ? crew.owner.id : '');
    set('connected', Boolean(crew.connected));
    set('state', state);
    if (!this._avatarListening) {
      this._avatarListening = true;
      el.addEventListener('kc-crew-first-running', () => this.notify(t('ghosts.first_crew', { name: this._crew.name })));
    }
    return el;
  }

  /** "Runs on …": whose Kiro account the Crew's agents use, with Change for its managers. */
  runAsLine(crew, can) {
    const text = runAsText(crew);
    return h(
      'div',
      { class: 'run-as', part: 'run-as' },
      icon(isOwnerRunAs(crew.run_as) ? 'user' : 'key'),
      h('span', { class: 'what', text, title: text }),
      can.runAs
        ? h('button', { type: 'button', class: 'link', part: 'run-as-change', text: t('runas.change_short'), attrs: { 'aria-label': t('runas.change'), 'data-focus-key': 'run-as' }, on: { click: () => this.changeRunAs() } })
        : null,
    );
  }

  changeRunAs() {
    changeRunAs(this, this._crew, (crew) => this.changed(crew));
  }

  async open(busyButton) {
    try {
      const crew = await openCrew(this, this._crew, { busyButton });
      if (crew) this.changed(crew);
    } catch (err) {
      this.fail(err, 'open');
    }
  }

  async lifecycle(action, busyButton) {
    const crew = this._crew;
    if (!this.emit(`kc-crew-${action}`, { crew }, { cancelable: true })) return;
    try {
      const call = action === 'start' ? this.api.startCrew(crew.id) : this.api.stopCrew(crew.id);
      const updated = await withBusy(busyButton, call);
      this.changed(updated && updated.id ? updated : { state: action === 'start' ? 'starting' : 'stopping' });
      this.notify(t(action === 'start' ? 'crew.started' : 'crew.stopped', { name: crew.name }));
    } catch (err) {
      this.fail(err, action);
    }
  }

  share() {
    const crew = this._crew;
    if (!this.emit('kc-crew-share', { crew }, { cancelable: true })) return;
    let dialog = this.shadowRoot.querySelector('kc-share-dialog');
    if (!dialog) {
      dialog = document.createElement('kc-share-dialog');
      dialog.dataset.keep = '';
      dialog.api = this._client;
      dialog.addEventListener('kc-share-added', () => this.changed({ share_count: (Number(this._crew.share_count) || 0) + 1 }));
      dialog.addEventListener('kc-share-removed', () => this.changed({ share_count: Math.max(0, (Number(this._crew.share_count) || 0) - 1) }));
    }
    // The dialog lives outside paint()'s reach so a re-render never closes it.
    if (!dialog.isConnected) this.shadowRoot.append(dialog);
    dialog.show(crew);
  }

  async copyLink() {
    const url = crewLink(this, this._crew);
    if (!url) return;
    if (await copyText(url)) this.notify(t('share.link_copied'));
  }

  rename() {
    const crew = this._crew;
    const input = h('input', { class: 'input', part: 'input', value: crew.name, attrs: { autofocus: true, maxlength: '80', required: true } });
    const error = h('p', { class: 'error-text', attrs: { role: 'alert' }, hidden: true });
    const save = button(t('common.save'), { kind: 'primary', type: 'submit', part: 'submit-button' });
    const cancel = button(t('common.cancel'), { part: 'cancel-button' });
    const handle = modal(this.shadowRoot, {
      title: t('crew.rename_title'),
      body: [h('label', { class: 'field' }, h('span', { class: 'label', text: t('create.name') }), input), error],
      footer: [cancel, save],
      part: 'dialog rename-dialog',
      onSubmit: async () => {
        const name = input.value.trim();
        if (!name) {
          error.textContent = t('create.name_required');
          error.hidden = false;
          input.setAttribute('aria-invalid', 'true');
          input.focus();
          return;
        }
        if (name === crew.name) return handle.close();
        if (!this.emit('kc-crew-rename', { crew, name }, { cancelable: true })) return handle.close();
        try {
          const updated = await withBusy(save, this.api.renameCrew(crew.id, name));
          handle.close();
          this.changed(updated && updated.id ? updated : { name });
          this.notify(t('crew.renamed', { name }));
        } catch (err) {
          error.textContent = errorMessage(err);
          error.hidden = false;
        }
      },
    });
    cancel.addEventListener('click', () => handle.close());
    input.select();
  }

  async destroy() {
    const crew = this._crew;
    const sure = await confirmDialog(this.shadowRoot, {
      title: t('crew.delete_title', { name: crew.name }),
      body: t('crew.delete_body'),
      confirmLabel: t('crew.delete_confirm'),
      danger: true,
    });
    if (!sure || !this.emit('kc-crew-delete', { crew }, { cancelable: true })) return;
    try {
      await this.api.deleteCrew(crew.id);
      this.notify(t('crew.deleted', { name: crew.name }));
      this.emit('kc-crew-deleted', { crew });
    } catch (err) {
      this.fail(err, 'delete');
    }
  }
}
