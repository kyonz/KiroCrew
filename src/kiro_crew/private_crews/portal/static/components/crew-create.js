// <kc-crew-create>: the "New Crew" dialog. Renders nothing until shown: call
// `.show()` or set the `open` attribute. Fires `kc-crew-create` (cancelable,
// before the request) and `kc-crew-created` with the new Crew. "Runs on" offers
// what GET /api/v1/run-as lets the caller choose. Every Crew can be shared later.

import { KcElement, button, errorMessage, h, modal, withBusy } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';
import { runAsPicker, runAsStyles } from './run-as.js';

export class KcCrewCreate extends KcElement {
  static styles = `
    ${runAsStyles}
    :host { display: contents; }
  `;

  static get observedAttributes() {
    return ['open'];
  }

  attributeChangedCallback(name, old, value) {
    if (name === 'open' && value !== null && this._started && !this._handle) this.show();
  }

  connectedCallback() {
    super.connectedCallback();
    if (this.hasAttribute('open') && !this._handle) this.show();
  }

  /** Open the dialog. */
  async show() {
    if (this._handle) return;
    const nameInput = h('input', {
      class: 'input',
      part: 'input name-input',
      name: 'name',
      attrs: { autofocus: true, required: true, maxlength: '80', autocomplete: 'off', placeholder: t('create.name_placeholder') },
    });
    const profileSelect = h('select', { class: 'select', part: 'select profile-select', name: 'profile', disabled: true }, h('option', { text: t('common.loading'), value: '' }));
    const profileField = h('label', { class: 'field' }, h('span', { class: 'label', text: t('create.profile') }), profileSelect);
    // Filled once GET /api/v1/run-as answers; without it the server's default applies.
    let runAs = null;
    const runAsSlot = h('div', { part: 'run-as', hidden: true });
    const error = h('p', { class: 'error-text', part: 'error', attrs: { role: 'alert' }, hidden: true });
    const submit = button(t('create.submit'), { kind: 'primary', type: 'submit', part: 'submit-button' });
    const cancel = button(t('common.cancel'), { part: 'cancel-button' });

    const showError = (message) => {
      error.replaceChildren(icon('alert'), h('span', { text: message }));
      error.hidden = false;
    };

    const handle = modal(this.shadowRoot, {
      title: t('create.title'),
      subtitle: t('create.subtitle'),
      part: 'dialog create-dialog',
      body: [
        h('label', { class: 'field' }, h('span', { class: 'label', text: t('create.name') }), nameInput),
        profileField,
        runAsSlot,
        error,
      ],
      footer: [cancel, submit],
      onClose: () => {
        this._handle = null;
        this.removeAttribute('open');
      },
      onSubmit: async () => {
        const name = nameInput.value.trim();
        if (!name) {
          nameInput.setAttribute('aria-invalid', 'true');
          showError(t('create.name_required'));
          nameInput.focus();
          return;
        }
        nameInput.removeAttribute('aria-invalid');
        const request = {
          name,
          profile_id: profileSelect.value || undefined,
          run_as: (runAs && runAs.value()) || undefined,
        };
        if (!this.emit('kc-crew-create', { request }, { cancelable: true })) return handle.close();
        error.hidden = true;
        try {
          const crew = await withBusy(submit, this.api.createCrew(request), t('create.creating'));
          handle.close();
          this.notify(t('create.created', { name: crew.name || name }));
          this.emit('kc-crew-created', { crew });
        } catch (err) {
          showError(errorMessage(err));
        }
      },
    });
    this._handle = handle;
    cancel.addEventListener('click', () => handle.close());

    this.api
      .runAsChoices()
      .then((options) => {
        runAs = runAsPicker(options);
        runAsSlot.replaceChildren(runAs.node);
        runAsSlot.hidden = false;
      })
      .catch(() => {
        // The server applies its default when none is sent.
      });
    try {
      const { profiles, default_profile } = await this.api.profiles();
      if (!profiles.length) {
        profileField.hidden = true;
      } else {
        profileSelect.replaceChildren(
          ...profiles.map((profile) =>
            h('option', {
              value: profile.id,
              selected: profile.id === default_profile,
              text: profile.id === default_profile ? t('create.profile_default', { name: profile.name || profile.id }) : profile.name || profile.id,
            }),
          ),
        );
        profileSelect.disabled = profiles.length < 2;
      }
    } catch {
      // The server picks its default profile when none is sent.
      profileField.hidden = true;
    }
  }

  close() {
    if (this._handle) this._handle.close();
  }
}
