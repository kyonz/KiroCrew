// <kc-settings-sandboxes>: the sandbox profiles a Crew can run on, and which one
// a new Crew takes. Each profile is edited in a dialog with the fields of its
// backend (a registered runner, Kubernetes, or an E2B-compatible API) and its
// extra environment, whose values can be stored secrets.

import { button, confirmDialog, h, iconButton, modal } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';
import { emptyArt } from './ghost-art.js';
import { SettingsSection, envEditor, field, listInput, numberInput, secretInput, textInput } from './settings-common.js';

const BACKENDS = ['runner', 'kubernetes', 'e2b'];
const ID_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;

export class KcSettingsSandboxes extends SettingsSection {
  static section = 'sandboxes';
  static styles = `${SettingsSection.styles}
    .profiles { display: grid; gap: var(--_s3); }
    .profile { display: flex; align-items: center; gap: var(--_s4); padding: var(--_s4) var(--_s5); }
    .profile .icon-box { display: grid; place-items: center; width: 36px; height: 36px; border-radius: var(--_radius-sm); background: var(--_surface-2); border: 1px solid var(--_border); color: var(--_muted); flex: none; }
    .profile .what { flex: 1; min-width: 0; display: grid; gap: 2px; }
    .profile .what .row { display: flex; align-items: center; gap: var(--_s2); flex-wrap: wrap; }
    .backend-pick { display: grid; grid-template-columns: repeat(3, 1fr); gap: var(--_s2); }
    .backend-pick label { display: grid; gap: 2px; padding: var(--_s3); border: 1px solid var(--_border-strong); border-radius: var(--_radius); cursor: pointer; }
    .backend-pick label:has(input:checked) { border-color: var(--_accent); box-shadow: 0 0 0 3px var(--_accent-subtle); }
    .backend-pick input { position: absolute; opacity: 0; pointer-events: none; }
    .backend-pick label:focus-within { outline: 2px solid var(--_focus); outline-offset: 2px; }
  `;

  form() {
    const doc = this.doc;
    doc.profiles = Array.isArray(doc.profiles) ? doc.profiles : [];
    const list = h('div', { class: 'profiles', part: 'profiles' });
    if (!doc.profiles.length) {
      list.append(h('div', { class: 'panel empty' }, emptyArt(icon('terminal', { size: 24 }), 'pose-8'), h('h3', { text: t('settings.sandboxes.empty_title') }), h('p', { text: t('settings.sandboxes.empty_body') })));
    }
    for (const profile of doc.profiles) list.append(this.profileRow(profile));
    const defaultSelect = h(
      'select',
      {
        class: 'select',
        on: { change: (event) => { if (event.target.value) doc.default_profile = event.target.value; else delete doc.default_profile; } },
      },
      h('option', { value: '', text: t('settings.sandboxes.default_first') }),
      doc.profiles.map((p) => h('option', { value: p.id, selected: doc.default_profile === p.id, text: p.name || p.id })),
    );
    return [
      h(
        'div',
        { class: 'panel card' },
        h('div', { class: 'switch-row' }, h('h3', { text: t('settings.sandboxes.profiles') }), button(t('settings.sandboxes.add'), { size: 'sm', iconName: 'plus', part: 'add-profile', onClick: () => this.edit(null) })),
        list,
      ),
      h('div', { class: 'panel card' }, field(t('settings.sandboxes.default'), defaultSelect, { hint: t('settings.sandboxes.default_hint') })),
    ];
  }

  profileRow(profile) {
    const name = profile.name || profile.id;
    const detail = profile.backend === 'e2b' ? (profile.e2b && profile.e2b.template) || '' : profile.image || '';
    return h(
      'div',
      { class: 'panel profile', part: 'profile' },
      h('span', { class: 'icon-box', attrs: { 'aria-hidden': 'true' } }, icon(profile.backend === 'runner' ? 'server' : 'terminal')),
      h(
        'div',
        { class: 'what' },
        h('div', { class: 'row' }, h('span', { class: 'cell-main', text: name }), h('span', { class: 'pill outline', text: t(`settings.backend.${profile.backend}`) }), this.doc.default_profile === profile.id ? h('span', { class: 'pill tone-accent', text: t('settings.sandboxes.is_default') }) : null),
        h('span', { class: 'cell-sub mono', text: [profile.id, detail].filter(Boolean).join(' · ') }),
      ),
      iconButton('pencil', t('settings.edit_named', { name }), { onClick: () => this.edit(profile) }),
      iconButton('trash', t('settings.remove_named', { name }), { onClick: () => this.remove(profile) }),
    );
  }

  async remove(profile) {
    const name = profile.name || profile.id;
    const sure = await confirmDialog(this.shadowRoot, { title: t('settings.sandboxes.remove_title', { name }), body: t('settings.sandboxes.remove_body'), confirmLabel: t('common.remove'), danger: true });
    if (!sure) return;
    this.doc.profiles = this.doc.profiles.filter((p) => p !== profile);
    if (this.doc.default_profile === profile.id) delete this.doc.default_profile;
    this.render();
  }

  edit(existing) {
    const draft = structuredClone(existing || { backend: 'runner' });
    const body = h('div');
    const drawFields = () => {
      const backend = draft.backend;
      const settings = (draft[backend] = draft[backend] || {});
      for (const other of BACKENDS) if (other !== backend) delete draft[other];
      const backendFields = [];
      if (backend === 'runner') {
        const isolation = h(
          'select',
          { class: 'select', on: { change: (event) => { settings.isolation = event.target.value; } } },
          ['container', 'process'].map((value) => h('option', { value, selected: (settings.isolation || 'container') === value, text: t(`settings.sandboxes.isolation_${value}`) })),
        );
        backendFields.push(field(t('settings.sandboxes.isolation'), isolation), field(t('settings.sandboxes.labels'), listInput(settings, 'labels', { placeholder: 'gpu, eu-west', lower: true }), { hint: t('settings.sandboxes.labels_hint') }));
      } else if (backend === 'kubernetes') {
        backendFields.push(
          h(
            'div',
            { class: 'grid2' },
            field(t('settings.sandboxes.namespace'), textInput(settings, 'namespace', { placeholder: 'kirocrew' })),
            field(t('settings.sandboxes.api_url'), textInput(settings, 'api_url', { placeholder: t('settings.sandboxes.in_cluster') })),
            field(t('settings.sandboxes.kubeconfig'), textInput(settings, 'kubeconfig', { placeholder: '/etc/kube/config' })),
            field(t('settings.sandboxes.context'), textInput(settings, 'context')),
            field(t('settings.sandboxes.storage_class'), textInput(settings, 'storage_class')),
            field(t('settings.sandboxes.image_pull_secret'), textInput(settings, 'image_pull_secret')),
            field(t('settings.sandboxes.max_run'), numberInput(settings, 'max_run_seconds', { min: 0, max: 2592000, placeholder: '0' }), { hint: t('settings.sandboxes.max_run_hint') }),
          ),
        );
      } else {
        backendFields.push(
          h(
            'div',
            { class: 'grid2' },
            field(t('settings.sandboxes.template'), textInput(settings, 'template', { placeholder: 'kiro-crew' })),
            field(t('settings.sandboxes.api_url'), textInput(settings, 'api_url', { placeholder: 'https://api.e2b.dev' })),
            field(t('settings.sandboxes.timeout'), numberInput(settings, 'timeout_seconds', { min: 300, max: 86400, placeholder: '3600' })),
            field(t('settings.sandboxes.domain'), textInput(settings, 'domain', { placeholder: 'e2b.app' })),
          ),
          field(t('settings.sandboxes.api_key'), secretInput(settings, 'api_key', this.secrets, t('settings.sandboxes.api_key')), { hint: t('settings.secret_hint') }),
        );
      }
      // h() drops the null image field and flattens backendFields; replaceChildren
      // would print both as text.
      body.replaceChildren(h('div', { class: 'stack' },
        h(
          'div',
          { class: 'grid2' },
          field(t('settings.field.id'), textInput(draft, 'id', { placeholder: 'standard', attrs: { autofocus: !existing, readonly: existing ? true : undefined } }), { hint: existing ? t('settings.id_fixed') : t('settings.id_hint') }),
          field(t('settings.field.name'), textInput(draft, 'name', { placeholder: t('settings.sandboxes.name_placeholder') })),
        ),
        h('fieldset', { class: 'field', attrs: { role: 'radiogroup' } }, h('legend', { class: 'label', text: t('settings.sandboxes.backend') }), h(
          'div',
          { class: 'backend-pick' },
          BACKENDS.map((value) => h(
            'label',
            null,
            h('input', { type: 'radio', name: 'backend', value, checked: draft.backend === value, on: { change: () => { draft.backend = value; drawFields(); } } }),
            h('span', { class: 'cell-main', text: t(`settings.backend.${value}`) }),
            h('span', { class: 'hint', text: t(`settings.backend.${value}_hint`) }),
          )),
        )),
        backend === 'e2b' ? null : field(t('settings.sandboxes.image'), textInput(draft, 'image', { placeholder: backend === 'runner' ? 'process' : 'ghcr.io/acme/kiro-crew:latest' }), { hint: t('settings.sandboxes.image_hint') }),
        h(
          'div',
          { class: 'grid2' },
          field(t('settings.sandboxes.cpu'), textInput(draft, 'cpu', { placeholder: '2' })),
          field(t('settings.sandboxes.memory'), textInput(draft, 'memory', { placeholder: '4Gi' })),
          field(t('settings.sandboxes.disk'), textInput(draft, 'disk', { placeholder: '20Gi' })),
          field(t('settings.sandboxes.idle'), numberInput(draft, 'idle_stop_minutes', { min: 0, max: 10080, placeholder: '120' }), { hint: t('settings.sandboxes.idle_hint') }),
        ),
        backendFields,
        h('div', { class: 'field' }, h('span', { class: 'label', text: t('settings.env') }), h('span', { class: 'hint', text: t('settings.env_hint') }), envEditor(draft, 'env', this.secrets)),
      ));
    };
    drawFields();
    const done = button(existing ? t('settings.apply') : t('settings.sandboxes.add'), { kind: 'primary', type: 'submit' });
    const cancel = button(t('common.cancel'));
    const handle = modal(this.shadowRoot, {
      title: existing ? t('settings.sandboxes.edit_title', { name: existing.name || existing.id }) : t('settings.sandboxes.add_title'),
      subtitle: t('settings.dialog_hint'),
      body: [body],
      footer: [cancel, done],
      wide: true,
      part: 'profile-dialog',
      onSubmit: () => {
        if (!ID_RE.test(draft.id || '')) {
          this.fail({ status: 400, message: t('settings.id_invalid') }, 'edit');
          return;
        }
        if (!existing && this.doc.profiles.some((p) => p.id === draft.id)) {
          this.fail({ status: 400, message: t('settings.id_taken') }, 'edit');
          return;
        }
        const index = this.doc.profiles.indexOf(existing);
        if (index >= 0) this.doc.profiles[index] = draft;
        else this.doc.profiles.push(draft);
        handle.close();
        this.render();
      },
    });
    cancel.addEventListener('click', () => handle.close());
  }
}
