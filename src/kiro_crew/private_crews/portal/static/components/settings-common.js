// What every settings section page shares: loading and saving its document,
// the "where this comes from" line, the Save / Revert bar, and form fields that
// edit a plain object in place (text, number, switch, list, secret, env).
//
// A section element extends `SettingsSection`, sets `static section = '<id>'`
// and implements `form()` (the nodes that edit `this.doc`). Saving sends the
// whole document; the server validates it with the same reader server.json
// uses and answers the saved view, or a message naming the field.

import { KcElement, button, confirmDialog, errorMessage, h, iconButton, timeEl, withBusy } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';

let fieldCounter = 0;
function fieldId() {
  fieldCounter += 1;
  return `kc-f-${fieldCounter}`;
}

export const settingsStyles = `
  .section-head { display: flex; align-items: flex-start; justify-content: space-between; gap: var(--_s4); margin-bottom: var(--_s5); flex-wrap: wrap; }
  .section-head h2 { font-size: 1.25em; }
  .section-head p { color: var(--_muted); margin-top: var(--_s1); max-width: 64ch; }
  .source { display: flex; align-items: center; gap: var(--_s2); color: var(--_muted); font-size: 0.86em; }
  .stack { display: grid; gap: var(--_s5); }
  .card { padding: var(--_s5); display: grid; gap: var(--_s4); }
  .card > h3 { font-size: 1em; }
  .card > .hint:first-of-type { margin-top: calc(var(--_s3) * -1); }
  .grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: var(--_s4); }
  .grid2 > .field { align-content: start; }
  fieldset { border: 0; padding: 0; margin: 0; min-width: 0; }
  .switch-row { display: flex; align-items: flex-start; justify-content: space-between; gap: var(--_s4); }
  .switch-row .text { display: grid; gap: 2px; }
  .switch { position: relative; flex: none; width: 40px; height: 22px; border-radius: 999px; border: 1px solid var(--_border-strong); background: var(--_surface-2); cursor: pointer; padding: 0; transition: background-color .15s, border-color .15s; }
  .switch::after { content: ""; position: absolute; top: 2px; left: 2px; width: 16px; height: 16px; border-radius: 50%; background: var(--_surface); box-shadow: var(--_shadow-sm); transition: transform .15s; }
  .switch[aria-checked="true"] { background: var(--_accent); border-color: transparent; }
  .switch[aria-checked="true"]::after { transform: translateX(18px); }
  .savebar { position: sticky; bottom: 0; display: flex; align-items: center; justify-content: flex-end; gap: var(--_s3); padding: var(--_s3) 0; margin-top: var(--_s5); background: linear-gradient(transparent, var(--_bg) 30%); }
  .savebar .grow { flex: 1; color: var(--_muted); font-size: 0.9em; }
  .secret { display: flex; align-items: center; gap: var(--_s2); flex-wrap: wrap; }
  .secret .stored { display: inline-flex; align-items: center; gap: var(--_s2); height: 36px; padding: 0 var(--_s3); border-radius: var(--_radius-sm); background: var(--_surface-2); border: 1px dashed var(--_border-strong); font-family: var(--_font-mono); font-size: 0.9em; color: var(--_fg-strong); }
  .secret .input { flex: 1; min-width: 200px; }
  .env-row { display: grid; grid-template-columns: minmax(120px, 1fr) minmax(160px, 2fr) auto auto; gap: var(--_s2); align-items: center; }
  .env-rows { display: grid; gap: var(--_s2); }
  .check { display: inline-flex; align-items: center; gap: var(--_s2); font-size: 0.9em; color: var(--_fg); white-space: nowrap; }
  .copyline { display: flex; align-items: center; gap: var(--_s2); }
  .copyline code { flex: 1; min-width: 0; overflow-wrap: anywhere; padding: 6px var(--_s3); border-radius: var(--_radius-sm); background: var(--_surface-2); border: 1px solid var(--_border); }
  .skeleton.block { height: 140px; border-radius: var(--_radius-lg); }
  .dialog-foot .grow { flex: 1; }
  textarea.input { height: auto; min-height: 120px; padding: var(--_s2) var(--_s3); font-family: var(--_font-mono); font-size: 0.88em; line-height: 1.5; resize: vertical; }
`;

// -- fields --------------------------------------------------------------------

/** A labelled control; `control` gets the label's id wiring. */
export function field(label, control, { hint = '', error = '' } = {}) {
  const id = control.id || fieldId();
  control.id = id;
  const hintId = hint ? `${id}-hint` : '';
  if (hintId) control.setAttribute('aria-describedby', hintId);
  return h(
    'div',
    { class: 'field' },
    h('label', { class: 'label', attrs: { for: id }, text: label }),
    control,
    hint ? h('span', { class: 'hint', id: hintId, text: hint }) : null,
    error ? h('span', { class: 'error-text', text: error }) : null,
  );
}

/** A text input bound to `obj[key]`; an empty value removes the key. */
export function textInput(obj, key, { placeholder = '', type = 'text', onInput, attrs = {} } = {}) {
  return h('input', {
    class: 'input',
    type,
    value: obj[key] === undefined || obj[key] === null ? '' : String(obj[key]),
    attrs: { placeholder, spellcheck: 'false', autocomplete: 'off', ...attrs },
    on: {
      input: (event) => {
        const value = event.target.value;
        if (value.trim() === '') delete obj[key];
        else obj[key] = value;
        if (onInput) onInput(value);
      },
    },
  });
}

/** A whole-number input bound to `obj[key]`; empty removes it (the default applies). */
export function numberInput(obj, key, { min, max, placeholder = '' } = {}) {
  return h('input', {
    class: 'input',
    type: 'number',
    value: obj[key] === undefined ? '' : String(obj[key]),
    attrs: { min, max, step: '1', placeholder, inputmode: 'numeric' },
    on: {
      input: (event) => {
        const raw = event.target.value.trim();
        if (raw === '') delete obj[key];
        else obj[key] = Number.parseInt(raw, 10);
      },
    },
  });
}

/** A switch (role=switch, Space/Enter toggle) bound to `obj[key]` with a default. */
export function switchRow(obj, key, label, hint, defaultValue = false, onChange) {
  const id = fieldId();
  const control = h('button', {
    type: 'button',
    class: 'switch',
    part: 'switch',
    id,
    attrs: { role: 'switch', 'aria-checked': String(obj[key] ?? defaultValue), 'aria-labelledby': `${id}-label`, 'aria-describedby': hint ? `${id}-hint` : undefined },
  });
  control.addEventListener('click', () => {
    const next = !(obj[key] ?? defaultValue);
    obj[key] = next;
    control.setAttribute('aria-checked', String(next));
    if (onChange) onChange(next);
  });
  return h(
    'div',
    { class: 'switch-row' },
    h('div', { class: 'text' }, h('span', { class: 'label', id: `${id}-label`, text: label }), hint ? h('span', { class: 'hint', id: `${id}-hint`, text: hint }) : null),
    control,
  );
}

/** A list of strings edited as comma- or line-separated text. */
export function listInput(obj, key, { placeholder = '', lower = false } = {}) {
  const value = Array.isArray(obj[key]) ? obj[key].join(', ') : '';
  return h('input', {
    class: 'input',
    value,
    attrs: { placeholder, spellcheck: 'false', autocomplete: 'off' },
    on: {
      input: (event) => {
        const items = event.target.value
          .split(/[,\n]/)
          .map((item) => (lower ? item.trim().toLowerCase() : item.trim()))
          .filter(Boolean);
        if (items.length) obj[key] = items;
        else delete obj[key];
      },
    },
  });
}

/**
 * A write-only secret bound to `obj[key]`. A stored secret shows as
 * "set ••••abcd" with Replace and Remove; a reference (env:/file:) shows as
 * text. Typing a new value makes it `{set: value}`, which the server seals.
 */
export function secretInput(obj, key, secrets, label) {
  const box = h('div', { class: 'secret', part: 'secret' });
  const current = obj[key];
  const stored = typeof current === 'string' && current.startsWith('vault:') ? secrets[current.slice(6)] : null;
  const showStored = () => {
    const hint = stored && stored.hint ? `••••${stored.hint}` : '••••';
    box.replaceChildren(
      h('span', { class: 'stored', part: 'secret-stored' }, icon('lock'), h('span', { text: t('settings.secret_set', { hint }) })),
      button(t('settings.secret_replace'), { size: 'sm', onClick: () => showInput(true) }),
      iconButton('trash', t('settings.secret_remove', { name: label }), {
        size: 'sm',
        onClick: () => {
          delete obj[key];
          showInput(false);
        },
      }),
    );
  };
  const showInput = (focus) => {
    const reference = typeof obj[key] === 'string' && !obj[key].startsWith('vault:') ? obj[key] : '';
    const input = h('input', {
      class: 'input',
      type: 'password',
      value: reference,
      attrs: { placeholder: t('settings.secret_placeholder'), autocomplete: 'new-password', spellcheck: 'false', 'aria-label': label },
      on: {
        input: (event) => {
          const value = event.target.value.trim();
          if (!value) delete obj[key];
          else if (/^(env:|file:\/)/.test(value)) obj[key] = value;
          else obj[key] = { set: value };
        },
      },
    });
    box.replaceChildren(input);
    if (focus) input.focus();
  };
  if (stored || (typeof current === 'string' && current.startsWith('vault:'))) showStored();
  else showInput(false);
  return box;
}

/** Environment variables: name, value, and whether the value is a stored secret. */
export function envEditor(obj, key, secrets) {
  const rows = h('div', { class: 'env-rows' });
  const entries = Object.entries(obj[key] || {});
  const sync = () => {
    const out = {};
    for (const row of rows.children) {
      const name = row.querySelector('.env-name').value.trim();
      if (name) out[name] = row._value();
    }
    if (Object.keys(out).length) obj[key] = out;
    else delete obj[key];
  };
  const addRow = (name = '', value = '') => {
    const isStored = typeof value === 'string' && value.startsWith('vault:');
    let secret = isStored || (value && typeof value === 'object');
    const nameInput = h('input', { class: 'input env-name', value: name, attrs: { placeholder: t('settings.env_name'), 'aria-label': t('settings.env_name'), spellcheck: 'false' }, on: { input: sync } });
    let current = value;
    const valueInput = h('input', {
      class: 'input',
      type: secret ? 'password' : 'text',
      value: isStored ? '' : typeof value === 'string' ? value : '',
      attrs: { placeholder: isStored ? t('settings.secret_set', { hint: secrets[value.slice(6)] && secrets[value.slice(6)].hint ? `••••${secrets[value.slice(6)].hint}` : '••••' }) : t('settings.env_value'), 'aria-label': t('settings.env_value'), spellcheck: 'false', autocomplete: 'off' },
      on: {
        input: (event) => {
          const text = event.target.value;
          current = secret && text && !/^(env:|file:\/)/.test(text) ? { set: text } : text;
          sync();
        },
      },
    });
    const toggle = h('input', { type: 'checkbox', checked: secret, attrs: { 'aria-label': t('settings.env_secret') } });
    toggle.addEventListener('change', () => {
      secret = toggle.checked;
      valueInput.type = secret ? 'password' : 'text';
      const text = valueInput.value;
      if (text) current = secret && !/^(env:|file:\/)/.test(text) ? { set: text } : text;
      sync();
    });
    const row = h(
      'div',
      { class: 'env-row', part: 'env-row' },
      nameInput,
      valueInput,
      h('label', { class: 'check' }, toggle, h('span', { text: t('settings.env_secret') })),
      iconButton('trash', t('settings.env_remove'), {
        size: 'sm',
        onClick: () => {
          row.remove();
          sync();
        },
      }),
    );
    row._value = () => current;
    rows.append(row);
    return nameInput;
  };
  for (const [name, value] of entries) addRow(name, value);
  return h(
    'div',
    { class: 'stack', attrs: { role: 'group', 'aria-label': t('settings.env') } },
    rows,
    h('div', null, button(t('settings.env_add'), { size: 'sm', iconName: 'plus', onClick: () => addRow().focus() })),
  );
}

/** Text with a copy button, for an address to register somewhere else. */
export function copyLine(text, label, onCopy) {
  return h(
    'div',
    { class: 'copyline' },
    h('code', { text }),
    iconButton('copy', label, { size: 'sm', onClick: () => onCopy(text) }),
  );
}

// -- the section element -----------------------------------------------------

export class SettingsSection extends KcElement {
  static section = '';
  static styles = settingsStyles;

  constructor() {
    super();
    this.view = null;
    this.doc = null;
    this.error = null;
  }

  get sectionId() {
    return this.getAttribute('section') || this.constructor.section;
  }

  get secrets() {
    return (this.view && this.view.secrets) || {};
  }

  async load() {
    try {
      this.view = await this.api.getSettings(this.sectionId);
      this.doc = structuredClone(this.view.settings || {});
      this.error = null;
      await this.loaded();
    } catch (err) {
      this.error = err;
      if (err.status === 401) this.fail(err, 'load');
    }
    this.render();
  }

  /** More to fetch once the section is in; optional. */
  async loaded() {}

  /** The section's title and one line on what it holds. */
  heading() {
    return { title: t(`settings.${this.sectionId}.title`), body: t(`settings.${this.sectionId}.body`) };
  }

  /** The nodes that edit `this.doc`. */
  form() {
    return [];
  }

  sourceLine() {
    const view = this.view;
    const text = view.source === 'saved'
      ? t('settings.source_saved')
      : view.source === 'file'
        ? t('settings.source_file')
        : t('settings.source_default');
    return h(
      'div',
      { class: 'source', part: 'source' },
      h('span', { class: ['pill', view.source === 'saved' ? 'tone-ok' : view.source === 'file' ? 'tone-info' : 'tone-neutral'] }, h('span', { class: 'dot' }), h('span', { text })),
      view.updated_at ? h('span', null, t('settings.saved_when'), ' ', timeEl(view.updated_at)) : null,
    );
  }

  render() {
    const { title, body } = this.heading();
    const head = h(
      'header',
      { class: 'section-head', part: 'section-header' },
      h('div', null, h('h2', { part: 'title', text: title }), h('p', { part: 'subtitle', text: body })),
      this.view ? this.sourceLine() : null,
    );
    if (this.error && !this.view) {
      this.paint(head, h('div', { class: 'banner', attrs: { role: 'alert' } }, icon('alert'), h('p', { class: 'grow', text: errorMessage(this.error) }), button(t('common.retry'), { size: 'sm', onClick: () => this.load() })));
      return;
    }
    if (!this.view) {
      this.paint(head, h('div', { class: 'skeleton block', attrs: { 'aria-busy': 'true' } }));
      return;
    }
    const notes = [];
    if (this.view.source === 'saved' && this.view.file_sets) {
      notes.push(h('div', { class: 'banner info', part: 'file-note' }, icon('info'), h('p', { class: 'grow', text: t('settings.file_also_sets') })));
    }
    this.paint(head, h('div', { class: 'stack' }, notes, this.form()), this.saveBar());
  }

  saveBar() {
    const save = button(t('common.save'), { kind: 'primary', part: 'save-button', attrs: { 'data-focus-key': 'save' } });
    save.addEventListener('click', () => this.save(save));
    const revert = this.view.source === 'saved' && this.view.file_sets !== undefined
      ? button(this.view.file_sets ? t('settings.revert_file') : t('settings.revert_default'), { kind: 'ghost', part: 'revert-button' })
      : null;
    if (revert) revert.addEventListener('click', () => this.revert(revert));
    return h('div', { class: 'savebar', part: 'savebar' }, h('span', { class: 'grow', text: t('settings.applies_now') }), revert, save);
  }

  /** The document to send; a section may tidy `this.doc` first. */
  outgoing() {
    return this.doc;
  }

  async save(control) {
    if (!this.emit('kc-settings-save', { section: this.sectionId, settings: this.outgoing() }, { cancelable: true })) return;
    try {
      this.view = await withBusy(control, this.api.saveSettings(this.sectionId, this.outgoing()), t('settings.saving'));
      this.doc = structuredClone(this.view.settings || {});
      await this.loaded();
      this.notify(t('settings.saved'));
      this.emit('kc-settings-saved', { section: this.sectionId });
      this.render();
    } catch (err) {
      this.fail(err, 'save');
    }
  }

  async revert(control) {
    const sure = await confirmDialog(this.shadowRoot, {
      title: t('settings.revert_title'),
      body: this.view.file_sets ? t('settings.revert_body_file') : t('settings.revert_body_default'),
      confirmLabel: t('settings.revert_confirm'),
      danger: true,
    });
    if (!sure) return;
    try {
      this.view = await withBusy(control, this.api.revertSettings(this.sectionId));
      this.doc = structuredClone(this.view.settings || {});
      await this.loaded();
      this.notify(t('settings.reverted'));
      this.emit('kc-settings-saved', { section: this.sectionId });
      this.render();
    } catch (err) {
      this.fail(err, 'revert');
    }
  }
}
