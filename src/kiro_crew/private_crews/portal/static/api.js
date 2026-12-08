// The one place the portal talks to the Private Shared Crews server. Every
// request is a method here, so a change to the API's shape is one edit.
//
// By default the client talks to the server this module was loaded from, with
// the browser's session cookie (`credentials: 'same-origin'`). A host page that
// embeds the components configures it once:
//
//   import { configure } from 'https://crews.example.com/portal/api.js';
//   configure({ baseUrl: 'https://crews.example.com', credentials: 'include' });
//   configure({ token: 'pcs_pat_…' });            // a member API token instead
//
// The client is an EventTarget: it fires `unauthorized` when the server answers
// 401, so a shell can show sign-in from wherever the request came from.

const CSRF_HEADER = 'X-PCS-CSRF';
const WRITE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

export class ApiError extends Error {
  constructor(status, code, message, detail = {}) {
    super(message || code || `HTTP ${status}`);
    this.name = 'ApiError';
    this.status = status;
    this.code = code || (status ? `http_${status}` : 'network');
    /** The error object's other fields, such as the credentials a share would expose. */
    this.detail = detail;
  }
}

function moduleOrigin() {
  try {
    return new URL(import.meta.url).origin;
  } catch {
    return '';
  }
}

function enc(value) {
  return encodeURIComponent(String(value));
}

export class ApiClient extends EventTarget {
  constructor(options = {}) {
    super();
    this.baseUrl = moduleOrigin();
    this.credentials = 'same-origin';
    this.token = '';
    this.headers = {};
    this.fetchImpl = null;
    this.csrf = '';
    this._me = null;
    this._info = null;
    this.configure(options);
  }

  /** Change where and how the client connects. Unknown keys are ignored. */
  configure({ baseUrl, credentials, token, headers, fetch } = {}) {
    if (typeof baseUrl === 'string') this.baseUrl = baseUrl.replace(/\/+$/, '');
    if (typeof credentials === 'string') this.credentials = credentials;
    if (typeof token === 'string') this.token = token;
    if (headers && typeof headers === 'object') this.headers = { ...headers };
    if (typeof fetch === 'function') this.fetchImpl = fetch;
    this._me = null;
    this._info = null;
    this.csrf = '';
    return this;
  }

  /** An absolute URL on the server for `path` (which starts with `/`). */
  url(path) {
    return `${this.baseUrl}${path}`;
  }

  /**
   * One API call. `anonymous` skips the CSRF value for the calls made before
   * anyone is signed in (setup, password sign-in), which their Origin protects.
   */
  async request(method, path, { body, query, signal, anonymous = false } = {}) {
    let target = this.url(path);
    if (query) {
      const params = new URLSearchParams();
      for (const [key, value] of Object.entries(query)) {
        if (value !== undefined && value !== null && value !== '') params.set(key, String(value));
      }
      const qs = params.toString();
      if (qs) target += `?${qs}`;
    }
    const headers = { Accept: 'application/json', ...this.headers };
    if (this.token) headers.Authorization = `Bearer ${this.token}`;
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (WRITE_METHODS.has(method) && !this.token && !anonymous) {
      if (!this.csrf) await this.me();
      if (this.csrf) headers[CSRF_HEADER] = this.csrf;
    }
    const doFetch = this.fetchImpl || globalThis.fetch.bind(globalThis);
    let response;
    try {
      response = await doFetch(target, {
        method,
        headers,
        credentials: this.credentials,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal,
      });
    } catch (err) {
      if (err && err.name === 'AbortError') throw err;
      throw new ApiError(0, 'network', '');
    }
    let payload = null;
    if (response.status !== 204) {
      const text = await response.text();
      if (text) {
        try {
          payload = JSON.parse(text);
        } catch {
          payload = null;
        }
      }
    }
    if (!response.ok) {
      const error = payload && payload.error ? payload.error : {};
      const failure = new ApiError(response.status, error.code, error.message, error);
      if (response.status === 401) {
        this._me = null;
        this.csrf = '';
        this.dispatchEvent(new CustomEvent('unauthorized', { detail: failure }));
      }
      throw failure;
    }
    return payload || {};
  }

  // -- the server and the signed-in member ---------------------------------

  /** `{product_name, accent_color, logo_url, providers, dev_login, hosted_ui}`, cached. */
  async info({ refresh = false } = {}) {
    if (!this._info || refresh) this._info = this.request('GET', '/api/v1/info');
    try {
      return await this._info;
    } catch (err) {
      this._info = null;
      throw err;
    }
  }

  /** `{member, csrf}`; remembers the CSRF value for every later write. Cached. */
  async me({ refresh = false } = {}) {
    if (!this._me || refresh) {
      this._me = this.request('GET', '/api/v1/me').then((answer) => {
        this.csrf = answer.csrf || '';
        return answer;
      });
    }
    try {
      return await this._me;
    } catch (err) {
      this._me = null;
      throw err;
    }
  }

  loginUrl(providerId, next) {
    const params = new URLSearchParams({ provider: providerId });
    if (next) params.set('next', next);
    return this.url(`/auth/login?${params}`);
  }

  devLoginUrl() {
    return this.url('/auth/dev-login');
  }

  /** Sign in a local account; `{member, csrf}`. */
  async passwordLogin(username, password, next) {
    const answer = await this.request('POST', '/auth/password', { body: { username, password, next }, anonymous: true });
    this._me = null;
    this.csrf = answer.csrf || '';
    return answer;
  }

  /** `{username, email}` for a one-time set-password link, without spending it. */
  async passwordLink(token) {
    return this.request('POST', '/auth/password/link', { body: { token }, anonymous: true });
  }

  /** Spend a set-password link and sign in; `{member, csrf}`. */
  async setPassword(token, password) {
    const answer = await this.request('POST', '/auth/password/set', { body: { token, password }, anonymous: true });
    this._me = null;
    this.csrf = answer.csrf || '';
    return answer;
  }

  async changePassword(currentPassword, newPassword) {
    await this.request('POST', '/api/v1/me/password', { body: { current_password: currentPassword, new_password: newPassword } });
  }

  // -- first boot -------------------------------------------------------------

  /** `{required, code_required, password_min_length}`. */
  async setupState() {
    return this.request('GET', '/api/v1/setup');
  }

  /** Create the first administrator and sign them in; `{member, csrf}`. */
  async completeSetup(body) {
    const answer = await this.request('POST', '/api/v1/setup', { body, anonymous: true });
    this._me = null;
    this._info = null;
    this.csrf = answer.csrf || '';
    return answer;
  }

  async logout() {
    try {
      await this.request('POST', '/auth/logout');
    } finally {
      this._me = null;
      this.csrf = '';
    }
  }

  // -- Crews ------------------------------------------------------------------

  async listCrews() {
    return (await this.request('GET', '/api/v1/crews')).crews || [];
  }

  async getCrew(id) {
    return unwrapCrew(await this.request('GET', `/api/v1/crews/${enc(id)}`));
  }

  async createCrew({ name, profile_id, run_as }) {
    const body = { name };
    if (profile_id) body.profile_id = profile_id;
    if (run_as) body.run_as = run_as;
    return unwrapCrew(await this.request('POST', '/api/v1/crews', { body }));
  }

  async renameCrew(id, name) {
    return unwrapCrew(await this.request('PATCH', `/api/v1/crews/${enc(id)}`, { body: { name } }));
  }

  /** `{crew, restart_needed}`: the change applies at the Crew's next start. */
  async setCrewRunAs(id, runAs) {
    const answer = await this.request('PATCH', `/api/v1/crews/${enc(id)}`, { body: { run_as: runAs } });
    return { crew: unwrapCrew(answer), restart_needed: Boolean(answer.restart_needed) };
  }

  async restartCrew(id) {
    return unwrapCrew(await this.request('POST', `/api/v1/crews/${enc(id)}/restart`));
  }

  /** `{default, choices, kiro_key: {set, hint}}`. */
  async runAsChoices() {
    const answer = await this.request('GET', '/api/v1/run-as');
    return { default: answer.default || '', choices: answer.choices || [], kiro_key: answer.kiro_key || { set: false } };
  }

  // -- the caller's own Kiro API key ------------------------------------------

  /** `{set, hint, updated_at}`; the key itself is never answered back. */
  async kiroKey() {
    return this.request('GET', '/api/v1/me/kiro-key');
  }

  async setKiroKey(key) {
    return this.request('PUT', '/api/v1/me/kiro-key', { body: { key } });
  }

  async removeKiroKey() {
    await this.request('DELETE', '/api/v1/me/kiro-key');
  }

  async deleteCrew(id) {
    await this.request('DELETE', `/api/v1/crews/${enc(id)}`);
  }

  async startCrew(id) {
    return unwrapCrew(await this.request('POST', `/api/v1/crews/${enc(id)}/start`));
  }

  async stopCrew(id) {
    return unwrapCrew(await this.request('POST', `/api/v1/crews/${enc(id)}/stop`));
  }

  /** `{url, crew}`: a one-time link that signs the browser in to the Crew. */
  async openCrew(id, path) {
    const body = path ? { path } : {};
    return this.request('POST', `/api/v1/crews/${enc(id)}/open`, { body });
  }

  // -- shares -----------------------------------------------------------------

  async listShares(crewId) {
    return (await this.request('GET', `/api/v1/crews/${enc(crewId)}/shares`)).shares || [];
  }

  /** `grantee` is `{member_id}`, `{email}` or `{group}`. */
  /**
   * Share the Crew. A Crew holding its owner's own credentials is shared only with
   * `confirmCredentials`; without it the server answers 409
   * `personal_credentials_unconfirmed`, whose `detail.credentials` lists them.
   */
  async addShare(crewId, grantee, { confirmCredentials = false } = {}) {
    const body = confirmCredentials ? { ...grantee, confirm_personal_credentials: true } : grantee;
    const answer = await this.request('POST', `/api/v1/crews/${enc(crewId)}/shares`, { body });
    return answer.share || answer;
  }

  /** `{credentials: [{id, harness?}], reported_at}`: what teammates' agents could reach. */
  async crewCredentials(crewId) {
    const answer = await this.request('GET', `/api/v1/crews/${enc(crewId)}/credentials`);
    return { credentials: answer.credentials || [], reported_at: answer.reported_at || null };
  }

  async removeShare(crewId, shareId) {
    await this.request('DELETE', `/api/v1/crews/${enc(crewId)}/shares/${enc(shareId)}`);
  }

  /** `{members: [{id,name,email}], groups: [string]}`. */
  async directory(q, { signal } = {}) {
    const answer = await this.request('GET', '/api/v1/directory', { query: { q }, signal });
    return { members: answer.members || [], groups: answer.groups || [] };
  }

  /** `{profiles: [{id,name,backend}], default_profile}`. */
  async profiles() {
    const answer = await this.request('GET', '/api/v1/profiles');
    return { profiles: answer.profiles || [], default_profile: answer.default_profile || '' };
  }

  // -- API tokens -------------------------------------------------------------

  async listTokens() {
    return (await this.request('GET', '/api/v1/tokens')).tokens || [];
  }

  /** `{token, secret}`; the secret is shown once. */
  async createToken(name) {
    return this.request('POST', '/api/v1/tokens', { body: { name } });
  }

  async revokeToken(id) {
    await this.request('DELETE', `/api/v1/tokens/${enc(id)}`);
  }

  // -- administration ---------------------------------------------------------

  async listMembers() {
    return (await this.request('GET', '/api/v1/admin/members')).members || [];
  }

  async updateMember(id, changes) {
    const answer = await this.request('PATCH', `/api/v1/admin/members/${enc(id)}`, { body: changes });
    return answer.member || answer;
  }

  async listRunners() {
    return (await this.request('GET', '/api/v1/admin/runners')).runners || [];
  }

  /** `{token, command, expires_at}`. */
  async createRegistrationToken(labels) {
    const body = labels && labels.length ? { labels } : {};
    return this.request('POST', '/api/v1/admin/runners/registration-tokens', { body });
  }

  async removeRunner(id) {
    await this.request('DELETE', `/api/v1/admin/runners/${enc(id)}`);
  }

  // -- settings ---------------------------------------------------------------

  /** `{sections, bootstrap}`: every settings section and the server.json values. */
  async settingsSections() {
    return this.request('GET', '/api/v1/admin/settings');
  }

  /** `{section, settings, source, file_sets, secrets, ...}` for one section. */
  async getSettings(id) {
    return this.request('GET', `/api/v1/admin/settings/${enc(id)}`);
  }

  async saveSettings(id, settings) {
    const answer = await this.request('PUT', `/api/v1/admin/settings/${enc(id)}`, { body: { settings } });
    this._info = null;
    return answer;
  }

  async revertSettings(id) {
    const answer = await this.request('DELETE', `/api/v1/admin/settings/${enc(id)}`);
    this._info = null;
    return answer;
  }

  /** Fetch a provider's discovery or metadata without saving it; `{ok, type, detail}`. */
  async testProvider(provider) {
    return this.request('POST', '/api/v1/admin/settings/sign_in/test', { body: { provider } });
  }

  async listAccounts() {
    return this.request('GET', '/api/v1/admin/settings/users');
  }

  /** `{account, link, expires_at}`: the link sets the new account's password, once. */
  async createAccount(body) {
    return this.request('POST', '/api/v1/admin/settings/users', { body });
  }

  /** `{link, expires_at}`: clears the password and ends the account's sessions. */
  async resetAccount(memberId) {
    return this.request('POST', `/api/v1/admin/settings/users/${enc(memberId)}/reset`);
  }

  /** `{entries, next_before}`; pass `next_before` back as `before` for the next page. */
  async audit({ before, limit } = {}) {
    const answer = await this.request('GET', '/api/v1/admin/audit', { query: { before, limit } });
    return { entries: answer.entries || [], next_before: answer.next_before ?? null };
  }
}

function unwrapCrew(answer) {
  return answer && answer.crew ? answer.crew : answer;
}

/** The shared client every component uses unless it is handed its own. */
export const client = new ApiClient();

export function configure(options) {
  return client.configure(options);
}
