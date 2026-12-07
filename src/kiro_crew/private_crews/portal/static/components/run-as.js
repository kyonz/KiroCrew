// Whose Kiro account a Crew runs on: the "Runs on" picker the New Crew dialog and
// the change dialog share, the line a Crew card shows, and the change dialog.
//
// A Crew runs on its owner (`owner`: the owner's stored Kiro API key, or the
// sign-in they make inside the Crew) or on a service account (`service:<id>`)
// an administrator set up. The choices come from GET /api/v1/run-as; the server
// enforces who may choose what, so the picker only spares people a refusal.

import { button, confirmDialog, errorMessage, h, modal, withBusy } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';

export const runAsStyles = `
  .run-as-note { display: flex; gap: var(--_s2); align-items: flex-start; color: var(--_muted); font-size: 0.86em; line-height: 1.45; }
  .run-as-note .icon { width: 14px; height: 14px; margin-top: 2px; color: var(--_accent-text); }
`;

export function isOwnerRunAs(value) {
  return !value || value === 'owner';
}

/** The card's "Runs on …" text for `crew`. */
export function runAsText(crew) {
  if (!isOwnerRunAs(crew.run_as)) return t('runas.card', { name: crew.run_as_label || crew.run_as.slice(8) });
  if (crew.access === 'owner') return t('runas.card_you');
  const owner = crew.run_as_label || (crew.owner && (crew.owner.name || crew.owner.email)) || '';
  return owner ? t('runas.card_owner', { name: owner }) : t('runas.card_you');
}

/** What one choice means, in a sentence, for a Crew of `kind`. */
function explain(choice, { kind, kiroKey, ownedByCaller, ownerName }) {
  if (choice.mode !== 'owner') return choice.description || t('runas.service_body');
  if (!ownedByCaller) return t('runas.owner_only', { name: ownerName || t('common.unknown') });
  const who = kind === 'team' ? t('runas.owner_team') : t('runas.owner_personal');
  if (kind === 'team') return `${who} ${t('runas.owner_team_sign_in')}`;
  const key = kiroKey && kiroKey.set ? t('runas.owner_with_key', { hint: kiroKey.hint ? `••••${kiroKey.hint}` : '••••' }) : t('runas.owner_no_key');
  return `${who} ${key}`;
}

/**
 * The "Runs on" field: a select of the choices for `kind` and a line saying what
 * the selected one means. `options` from GET /api/v1/run-as. Returns
 * `{ node, value(), setKind(kind) }`. `current` is a value to keep selectable
 * even when the caller could not choose it now (the Crew's present setting).
 */
export function runAsPicker(options, { kind = 'personal', selected = '', current = '', ownedByCaller = true, ownerName = '' } = {}) {
  const select = h('select', { class: 'select', part: 'select run-as-select', name: 'run_as' });
  const note = h('p', { class: 'run-as-note', part: 'run-as-note', attrs: { 'aria-live': 'polite' } });
  const noteId = `kc-runas-${Math.random().toString(36).slice(2, 10)}`;
  note.id = noteId;
  select.setAttribute('aria-describedby', noteId);
  let choices = [];
  let activeKind = kind;

  const draw = (want) => {
    const entry = (options.kinds && options.kinds[activeKind]) || { choices: [], default: '' };
    choices = (entry.choices || []).filter((choice) => choice.mode !== 'owner' || ownedByCaller);
    if (current && !choices.some((c) => c.value === current)) {
      choices.unshift(isOwnerRunAs(current) ? { value: 'owner', mode: 'owner', name: ownerName } : { value: current, mode: 'service', name: current.slice(8) });
    }
    if (!choices.length) {
      select.replaceChildren(h('option', { value: '', text: t('runas.none') }));
      select.disabled = true;
      note.replaceChildren();
      return;
    }
    select.disabled = false;
    const pick = choices.some((c) => c.value === want) ? want : choices.some((c) => c.value === entry.default) ? entry.default : choices[0].value;
    select.replaceChildren(
      ...choices.map((choice) => {
        const name = choice.mode === 'owner' ? (ownedByCaller ? t('runas.owner_choice') : t('runas.owner_choice_named', { name: ownerName || t('common.unknown') })) : choice.name;
        return h('option', { value: choice.value, selected: choice.value === pick, text: choice.value === entry.default ? t('runas.default', { name }) : name });
      }),
    );
    select.value = pick;
    explainSelected();
  };
  const explainSelected = () => {
    const choice = choices.find((c) => c.value === select.value);
    if (!choice) return note.replaceChildren();
    note.replaceChildren(icon(choice.mode === 'owner' ? 'user' : 'key'), h('span', { text: explain(choice, { kind: activeKind, kiroKey: options.kiro_key, ownedByCaller, ownerName }) }));
  };
  select.addEventListener('change', explainSelected);
  draw(selected);

  const node = h('div', { class: 'field', part: 'run-as-field' }, h('label', { class: 'label', text: t('runas.label'), attrs: { for: `${noteId}-select` } }), select, note);
  select.id = `${noteId}-select`;
  return {
    node,
    value: () => select.value,
    setKind(next) {
      activeKind = next;
      draw(select.value);
    },
  };
}

/**
 * Change what `el.crew` runs on. Saves through PATCH, then, when the sandbox is
 * already up, offers the restart that applies it. Calls `onChanged(crew)`.
 */
export async function changeRunAs(el, crew, onChanged) {
  if (!el.emit('kc-crew-run-as', { crew }, { cancelable: true })) return;
  let options;
  try {
    options = await el.api.runAsChoices();
  } catch (err) {
    el.fail(err, 'run-as');
    return;
  }
  const ownedByCaller = crew.access === 'owner';
  const ownerName = (crew.owner && (crew.owner.name || crew.owner.email)) || '';
  const picker = runAsPicker(options, { kind: crew.kind, selected: crew.run_as || 'owner', current: crew.run_as || 'owner', ownedByCaller, ownerName });
  const error = h('p', { class: 'error-text', attrs: { role: 'alert' }, hidden: true });
  const save = button(t('common.save'), { kind: 'primary', type: 'submit', part: 'submit-button' });
  const cancel = button(t('common.cancel'), { part: 'cancel-button' });
  const handle = modal(el.shadowRoot, {
    title: t('runas.change_title', { name: crew.name }),
    subtitle: t('runas.change_body'),
    body: [picker.node, error],
    footer: [cancel, save],
    part: 'dialog run-as-dialog',
    onSubmit: async () => {
      const value = picker.value();
      if (!value || value === (crew.run_as || 'owner')) return handle.close();
      try {
        const answer = await withBusy(save, el.api.setCrewRunAs(crew.id, value));
        handle.close();
        onChanged(answer.crew);
        el.notify(t('runas.changed', { name: crew.name }));
        el.emit('kc-crew-run-as-changed', { crew: answer.crew, restart_needed: answer.restart_needed });
        if (answer.restart_needed) await offerRestart(el, answer.crew, onChanged);
      } catch (err) {
        error.textContent = errorMessage(err);
        error.hidden = false;
      }
    },
  });
  cancel.addEventListener('click', () => handle.close());
  picker.node.querySelector('select').focus();
}

async function offerRestart(el, crew, onChanged) {
  const sure = await confirmDialog(el.shadowRoot, {
    title: t('runas.restart_title', { name: crew.name }),
    body: t('runas.restart_body'),
    confirmLabel: t('runas.restart'),
  });
  if (!sure || !el.emit('kc-crew-restart', { crew }, { cancelable: true })) return;
  try {
    onChanged(await el.api.restartCrew(crew.id));
    el.notify(t('runas.restarting', { name: crew.name }));
  } catch (err) {
    el.fail(err, 'restart');
  }
}
