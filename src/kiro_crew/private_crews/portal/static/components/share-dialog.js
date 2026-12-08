// <kc-share-dialog>: who a Crew is shared with, adding people or groups from
// the directory (or by email), removing them, and copying a link that opens the
// Crew, or one session in it, for whoever follows it. When the Crew holds its
// owner's own credentials, the dialog lists them and adds a share only once the
// owner confirms that teammates' agents could reach them.
//
// `.show(crew)` opens it; the `crew-id` attribute plus `open` does the same
// from markup. Fires `kc-share-add` (cancelable), `kc-share-added`,
// `kc-share-remove` (cancelable), `kc-share-removed` and `kc-crew-link`.

import { KcElement, button, copyText, errorMessage, h, iconButton, initials, modal, withBusy } from './base.js';
import { crewLink } from './crew-card.js';
import { credentialLabel, t } from '../strings.js';
import { icon } from '../icons.js';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const CODE_UNCONFIRMED = 'personal_credentials_unconfirmed';

export class KcShareDialog extends KcElement {
  static styles = `
    :host { display: contents; }
    .add { display: flex; gap: var(--_s2); align-items: flex-start; }
    .combo { position: relative; flex: 1; }
    .listbox { position: absolute; z-index: 2; top: calc(100% + 4px); left: 0; right: 0; max-height: 240px; overflow: auto; margin: 0; padding: 4px; list-style: none; border: 1px solid var(--_border); border-radius: var(--_radius); background: var(--_surface); box-shadow: var(--_shadow-lg); }
    .option { display: flex; align-items: center; gap: var(--_s3); padding: 6px var(--_s2); border-radius: var(--_radius-sm); cursor: pointer; }
    .option[aria-selected="true"] { background: var(--_accent-subtle); }
    .option .who { min-width: 0; display: grid; }
    .option .who span:first-child { color: var(--_fg-strong); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .option .who span:last-child { color: var(--_muted); font-size: 0.86em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .listbox .none { padding: var(--_s2) var(--_s3); color: var(--_muted); font-size: 0.9em; }
    .section-title { font-size: 0.82em; font-weight: 600; color: var(--_muted); text-transform: uppercase; letter-spacing: .05em; }
    .people { display: grid; gap: 2px; margin: 0; padding: 0; list-style: none; max-height: 280px; overflow: auto; }
    .person { display: flex; align-items: center; gap: var(--_s3); padding: 6px var(--_s2); border-radius: var(--_radius-sm); }
    .person:hover { background: var(--_surface-2); }
    .person .who { flex: 1; min-width: 0; display: grid; }
    .person .who span:first-child { color: var(--_fg-strong); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .person .who span:last-child { color: var(--_muted); font-size: 0.86em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .avatar.group { background: color-mix(in srgb, var(--_info) 14%, transparent); color: var(--_info); }
    .role { color: var(--_muted); font-size: 0.86em; }
    .link { display: grid; gap: var(--_s2); padding-top: var(--_s4); border-top: 1px solid var(--_border); }
    .link-row { display: flex; gap: var(--_s2); }
    .link-row .input { flex: 1; font-family: var(--_font-mono); font-size: 0.9em; }
    .empty-line { color: var(--_muted); font-size: 0.9em; padding: var(--_s2); }
    .warning { display: grid; gap: var(--_s2); }
    .warning ul { margin: 0; padding-left: 1.2em; display: grid; gap: 2px; }
    .warning .confirm { display: flex; gap: var(--_s2); align-items: flex-start; font-weight: 500; color: var(--_fg-strong); cursor: pointer; }
    .warning .confirm input { margin-top: 3px; }
  `;

  static get observedAttributes() {
    return ['open', 'crew-id'];
  }

  constructor() {
    super();
    this._crew = null;
    this._shares = [];
    this._credentials = [];
    this._confirmed = false;
    this._handle = null;
    this._suggestionsOpen = () => false;
    this._closeSuggestions = () => {};
    // Escape on an open suggestion list closes the list, not the dialog.
    this.shadowRoot.addEventListener(
      'cancel',
      (event) => {
        if (this._suggestionsOpen()) {
          event.preventDefault();
          this._closeSuggestions();
        }
      },
      true,
    );
  }

  attributeChangedCallback(name, old, value) {
    if (name === 'open' && value !== null && this._started && !this._handle) this.showFromAttributes();
  }

  connectedCallback() {
    super.connectedCallback();
    if (this.hasAttribute('open') && !this._handle) this.showFromAttributes();
  }

  async showFromAttributes() {
    const id = this.getAttribute('crew-id');
    if (!id) return;
    try {
      this.show(await this.api.getCrew(id));
    } catch (err) {
      this.removeAttribute('open');
      this.fail(err, 'load');
    }
  }

  get crew() {
    return this._crew;
  }

  /** Open the dialog for `crew` (a Crew object from the API). */
  show(crew) {
    if (this._handle) this._handle.close();
    this._crew = crew;
    this._shares = [];
    this._credentials = [];
    this._confirmed = false;

    this._people = h('ul', { class: 'people', part: 'share-list', attrs: { 'aria-label': t('share.people') } });
    this._error = h('p', { class: 'error-text', part: 'error', attrs: { role: 'alert' }, hidden: true });
    this._warning = h('div', { class: 'banner warn', part: 'credential-warning', attrs: { role: 'region', 'aria-label': t('share.warn_title') }, hidden: true });
    const body = [this._warning, this.buildAdder(), this._error, h('h3', { class: 'section-title', text: t('share.people') }), this._people, this.buildLink()];

    this._handle = modal(this.shadowRoot, {
      title: t('share.title', { name: crew.name }),
      subtitle: t('share.subtitle'),
      body,
      part: 'dialog share-dialog',
      wide: true,
      onClose: () => {
        this._handle = null;
        this.removeAttribute('open');
        if (this._searchAbort) this._searchAbort.abort();
      },
    });
    this.loadShares();
    this.loadCredentials();
  }

  /** What teammates' agents could reach once the Crew is shared; shown above the adder. */
  async loadCredentials() {
    try {
      const { credentials } = await this.api.crewCredentials(this._crew.id);
      this.renderWarning(credentials);
    } catch {
      // A refused share answers the same list, so the warning still appears then.
    }
  }

  renderWarning(credentials) {
    this._credentials = Array.isArray(credentials) ? credentials : [];
    if (!this._credentials.length) {
      this._warning.hidden = true;
      this._warning.replaceChildren();
      return;
    }
    const box = h('input', { type: 'checkbox', part: 'confirm-credentials', checked: this._confirmed, on: { change: (event) => (this._confirmed = event.currentTarget.checked) } });
    this._warning.replaceChildren(
      icon('alert'),
      h(
        'div',
        { class: 'grow warning' },
        h('strong', { text: t('share.warn_title') }),
        h('p', { text: t('share.warn_body') }),
        h('ul', { part: 'credential-list' }, ...this._credentials.map((entry) => h('li', { text: credentialLabel(entry) }))),
        h('label', { class: 'confirm' }, box, h('span', { text: t('share.warn_confirm') })),
      ),
    );
    this._warning.hidden = false;
  }

  close() {
    if (this._handle) this._handle.close();
  }

  async loadShares() {
    this._people.replaceChildren(h('li', { class: 'empty-line', text: t('common.loading') }));
    try {
      this._shares = await this.api.listShares(this._crew.id);
      this.renderPeople();
    } catch (err) {
      this.showError(errorMessage(err));
      this._people.replaceChildren();
    }
  }

  showError(message) {
    this._error.replaceChildren(icon('alert'), h('span', { text: message }));
    this._error.hidden = false;
  }

  renderPeople() {
    const crew = this._crew;
    const rows = [];
    if (crew.owner) {
      rows.push(
        h(
          'li',
          { class: 'person', part: 'share-row owner' },
          h('span', { class: 'avatar sm', attrs: { 'aria-hidden': 'true' } }, initials(crew.owner.name || crew.owner.email)),
          h('span', { class: 'who' }, h('span', { text: crew.owner.name || crew.owner.email }), h('span', { text: crew.owner.email || '' })),
          h('span', { class: 'role', text: t('share.owner') }),
        ),
      );
    }
    for (const share of this._shares) {
      const group = share.grantee_type === 'group';
      const label = share.label || share.grantee;
      rows.push(
        h(
          'li',
          { class: 'person', part: `share-row ${group ? 'group' : 'member'}` },
          h('span', { class: ['avatar', 'sm', group && 'group'], attrs: { 'aria-hidden': 'true' } }, group ? icon('users', { size: 14 }) : initials(label)),
          h('span', { class: 'who' }, h('span', { text: label }), h('span', { text: group ? t('share.group') : EMAIL_RE.test(share.grantee) && share.label !== share.grantee ? share.grantee : t('share.member') })),
          iconButton('x', t('share.remove', { name: label }), { size: 'sm', part: 'remove-share', onClick: (event) => this.remove(share, event.currentTarget) }),
        ),
      );
    }
    if (!this._shares.length) rows.push(h('li', { class: 'empty-line', part: 'share-empty', text: t('share.empty') }));
    this._people.replaceChildren(...rows);
  }

  buildAdder() {
    const listId = `kc-share-list-${Math.random().toString(36).slice(2, 8)}`;
    const input = h('input', {
      class: 'input',
      part: 'input share-input',
      attrs: {
        autofocus: true,
        role: 'combobox',
        'aria-autocomplete': 'list',
        'aria-expanded': 'false',
        'aria-controls': listId,
        'aria-label': t('share.add_label'),
        placeholder: t('share.add_placeholder'),
        autocomplete: 'off',
      },
    });
    const list = h('ul', { id: listId, class: 'listbox', part: 'suggestions', attrs: { role: 'listbox', 'aria-label': t('share.add_label') }, hidden: true });
    const add = button(t('share.add'), { kind: 'primary', part: 'add-share' });
    let options = [];
    let active = -1;
    let timer = 0;

    const closeList = () => {
      list.hidden = true;
      input.setAttribute('aria-expanded', 'false');
      input.removeAttribute('aria-activedescendant');
      active = -1;
    };
    const highlight = (index) => {
      active = index;
      list.querySelectorAll('[role="option"]').forEach((node, i) => node.setAttribute('aria-selected', String(i === index)));
      const node = list.querySelectorAll('[role="option"]')[index];
      if (node) {
        input.setAttribute('aria-activedescendant', node.id);
        node.scrollIntoView({ block: 'nearest' });
      }
    };
    const choose = async (option) => {
      closeList();
      const ok = await this.add(option.grantee, option.label, add);
      if (ok) input.value = '';
      input.focus();
    };
    const renderOptions = (query) => {
      const nodes = options.map((option, i) =>
        h(
          'li',
          {
            id: `${listId}-${i}`,
            class: 'option',
            part: 'suggestion',
            attrs: { role: 'option', 'aria-selected': 'false' },
            on: {
              mousedown: (event) => event.preventDefault(),
              click: () => choose(option),
            },
          },
          h('span', { class: ['avatar', 'sm', option.kind === 'group' && 'group'], attrs: { 'aria-hidden': 'true' } }, option.kind === 'group' ? icon('users', { size: 14 }) : initials(option.label)),
          h('span', { class: 'who' }, h('span', { text: option.label }), h('span', { text: option.sub })),
        ),
      );
      if (!nodes.length && query) nodes.push(h('li', { class: 'none', text: t('share.no_results') }));
      list.replaceChildren(...nodes);
      list.hidden = !nodes.length;
      input.setAttribute('aria-expanded', String(!list.hidden && options.length > 0));
      active = -1;
      if (options.length) highlight(0);
    };
    const search = async (query) => {
      if (this._searchAbort) this._searchAbort.abort();
      const trimmed = query.trim();
      if (!trimmed) {
        options = [];
        closeList();
        return;
      }
      const abort = new AbortController();
      this._searchAbort = abort;
      try {
        const { members, groups } = await this.api.directory(trimmed, { signal: abort.signal });
        const taken = new Set(this._shares.map((share) => `${share.grantee_type}:${share.grantee}`));
        options = [
          ...members
            .filter((member) => !taken.has(`member:${member.id}`) && member.id !== this._crew.owner_id)
            .map((member) => ({ kind: 'member', label: member.name || member.email, sub: member.email || '', grantee: { member_id: member.id } })),
          ...groups.filter((group) => !taken.has(`group:${group}`)).map((group) => ({ kind: 'group', label: group, sub: t('share.group'), grantee: { group } })),
        ];
        if (EMAIL_RE.test(trimmed) && !members.some((member) => (member.email || '').toLowerCase() === trimmed.toLowerCase())) {
          options.push({ kind: 'member', label: t('share.email', { email: trimmed }), sub: t('share.member'), grantee: { email: trimmed } });
        }
        if (input.value.trim() === trimmed) renderOptions(trimmed);
      } catch (err) {
        if (err.name !== 'AbortError') this.showError(errorMessage(err));
      }
    };

    input.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(() => search(input.value), 180);
    });
    input.addEventListener('keydown', (event) => {
      const open = !list.hidden && options.length;
      if (event.key === 'ArrowDown' && open) {
        event.preventDefault();
        highlight((active + 1) % options.length);
      } else if (event.key === 'ArrowUp' && open) {
        event.preventDefault();
        highlight((active - 1 + options.length) % options.length);
      } else if (event.key === 'Enter') {
        event.preventDefault();
        if (open && active >= 0) choose(options[active]);
        else add.click();
      } else if (event.key === 'Escape' && !list.hidden) {
        event.preventDefault();
        event.stopPropagation();
        closeList();
      }
    });
    input.addEventListener('blur', () => setTimeout(closeList, 120));
    add.addEventListener('click', () => {
      const value = input.value.trim();
      if (!list.hidden && active >= 0 && options[active]) return choose(options[active]);
      if (EMAIL_RE.test(value)) return choose({ label: value, grantee: { email: value } });
      if (options.length === 1) return choose(options[0]);
      input.focus();
      search(value);
    });
    this._suggestionsOpen = () => !list.hidden;
    this._closeSuggestions = closeList;

    return h('div', { class: 'field' }, h('span', { class: 'label', text: t('share.add_label') }), h('div', { class: 'add' }, h('div', { class: 'combo' }, input, list), add));
  }

  async add(grantee, label, busyButton) {
    const crew = this._crew;
    if (!this.emit('kc-share-add', { crew, grantee }, { cancelable: true })) return false;
    this._error.hidden = true;
    try {
      const confirmCredentials = this._credentials.length > 0 && this._confirmed;
      const share = await withBusy(busyButton, this.api.addShare(crew.id, grantee, { confirmCredentials }), t('share.adding'));
      if (share && share.id) {
        this._shares = [...this._shares.filter((existing) => existing.id !== share.id), share];
      } else {
        this._shares = await this.api.listShares(crew.id);
      }
      this.renderPeople();
      this.notify(t('share.added', { name: (share && share.label) || label }));
      this.emit('kc-share-added', { crew, share });
      return true;
    } catch (err) {
      if (err && err.code === CODE_UNCONFIRMED) {
        this.renderWarning((err.detail && err.detail.credentials) || this._credentials);
        this.showError(t('share.warn_required'));
        return false;
      }
      this.showError(errorMessage(err));
      return false;
    }
  }

  async remove(share, trigger) {
    const crew = this._crew;
    if (!this.emit('kc-share-remove', { crew, share }, { cancelable: true })) return;
    trigger.disabled = true;
    try {
      await this.api.removeShare(crew.id, share.id);
      this._shares = this._shares.filter((existing) => existing.id !== share.id);
      this.renderPeople();
      this.notify(t('share.removed', { name: share.label || share.grantee }));
      this.emit('kc-share-removed', { crew, share });
    } catch (err) {
      trigger.disabled = false;
      this.showError(errorMessage(err));
    }
  }

  buildLink() {
    const path = h('input', { class: 'input', part: 'input path-input', attrs: { placeholder: '/chat/…', 'aria-label': t('share.link_path'), autocomplete: 'off', spellcheck: 'false' } });
    const copy = button(t('share.link_copy'), { iconName: 'link', part: 'copy-link' });
    copy.addEventListener('click', async () => {
      let value = path.value.trim();
      if (value) {
        // A full Crew URL pasted from the address bar keeps only its path.
        try {
          const parsed = new URL(value);
          value = parsed.pathname + parsed.search + parsed.hash;
        } catch {
          if (!value.startsWith('/')) value = `/${value}`;
        }
      }
      const url = crewLink(this, this._crew, value);
      if (url && (await copyText(url))) {
        this.notify(t('share.link_copied'));
        copy.replaceChildren(icon('check'), h('span', { text: t('common.copied') }));
        setTimeout(() => copy.replaceChildren(icon('link'), h('span', { text: t('share.link_copy') })), 1800);
      }
    });
    return h(
      'div',
      { class: 'link', part: 'link-section' },
      h('h3', { class: 'section-title', text: t('share.link_title') }),
      h('p', { class: 'hint', text: t('share.link_hint') }),
      h('div', { class: 'link-row' }, path, copy),
    );
  }
}
