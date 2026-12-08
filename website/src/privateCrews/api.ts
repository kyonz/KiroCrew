/**
 * The Private Shared Crews portal's client for its server's REST API
 * (`/api/v1`, plus the `/auth/*` sign-in routes), on the dashboard's blessed
 * transport (`api/apiTransport`, extension-seams "API methods"): requests go
 * through `apiTransport.request`, so a throttled write is retried and a failed
 * send is journaled like every other request the app makes. The private server
 * has no `X-Session-Key`; a browser authenticates with its session cookie and
 * sends the CSRF value `GET /api/v1/me` answers on every write.
 *
 * Errors are `{"error": {"code", "message"}}` (private-crews.md § 5), surfaced
 * as `PortalApiError` with the server's code, so a screen can branch on it.
 */
import { apiTransport } from '../api/apiTransport'
import type {
  ApiToken, AuditEntry, Crew, CrewCredentials, Directory, KiroKey, LocalAccount, Me, Member, PasswordLink,
  Profile, RegistrationToken, RunAsChoices, Runner, ServerInfo, SettingsDoc, SettingsList, SettingsView,
  SetupState, Share,
} from './types'

const WRITES = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

export class PortalApiError extends Error {
  readonly status: number
  readonly code: string
  /** The error object's other fields, such as the credentials a refused share lists. */
  readonly detail: Record<string, unknown>
  constructor(status: number, code: string, message: string, detail: Record<string, unknown> = {}) {
    super(message || code)
    this.name = 'PortalApiError'
    this.status = status
    this.code = code
    this.detail = detail
  }
}

interface RequestOptions {
  body?: unknown
  query?: Record<string, string | number | undefined | null>
  /** A call made before anyone is signed in (setup, password sign-in): its
   *  `Origin` protects it, and there is no CSRF value to send yet. */
  anonymous?: boolean
  signal?: AbortSignal
}

const enc = (v: string) => encodeURIComponent(v)

export class PrivateCrewsApi {
  private csrf = ''
  private unauthorizedListeners = new Set<() => void>()

  /** Called whenever the server answers 401: the session ended. */
  onUnauthorized(listener: () => void): () => void {
    this.unauthorizedListeners.add(listener)
    return () => { this.unauthorizedListeners.delete(listener) }
  }

  rememberCsrf(value: string | undefined): void {
    this.csrf = value ?? ''
  }

  async request<T>(method: string, path: string, { body, query, anonymous = false, signal }: RequestOptions = {}): Promise<T> {
    let target = path
    if (query) {
      const params = new URLSearchParams()
      for (const [k, v] of Object.entries(query)) if (v !== undefined && v !== null && v !== '') params.set(k, String(v))
      const qs = params.toString()
      if (qs) target += `?${qs}`
    }
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    if (WRITES.has(method) && !anonymous) {
      if (!this.csrf) await this.me()
      if (this.csrf) headers['X-PCS-CSRF'] = this.csrf
    }
    let response: Response
    try {
      response = await apiTransport.request(target, {
        method,
        headers,
        credentials: 'same-origin',
        body: body === undefined ? undefined : JSON.stringify(body),
        signal,
      })
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') throw err
      throw new PortalApiError(0, 'network', '')
    }
    const text = response.status === 204 ? '' : await response.text()
    let payload: unknown = null
    if (text) {
      try { payload = JSON.parse(text) } catch { payload = null }
    }
    if (!response.ok) {
      const error = (payload as { error?: { code?: string; message?: string } & Record<string, unknown> } | null)?.error ?? {}
      if (response.status === 401) {
        this.csrf = ''
        for (const listener of this.unauthorizedListeners) listener()
      }
      throw new PortalApiError(response.status, error.code || `http_${response.status}`, error.message || '', error)
    }
    return (payload ?? {}) as T
  }

  // -- identity -------------------------------------------------------------
  info = () => this.request<ServerInfo>('GET', '/api/v1/info')

  me = async (): Promise<Me> => {
    const answer = await this.request<Me>('GET', '/api/v1/me')
    this.csrf = answer.csrf || ''
    return answer
  }

  /** Where a provider's sign-in starts; a full-page navigation, never a fetch. */
  loginUrl(providerId: string, next?: string): string {
    const params = new URLSearchParams({ provider: providerId })
    if (next) params.set('next', next)
    return `/auth/login?${params}`
  }

  passwordLogin = async (username: string, password: string, next?: string): Promise<Me> => {
    const answer = await this.request<Me>('POST', '/auth/password', { body: { username, password, next }, anonymous: true })
    this.csrf = answer.csrf || ''
    return answer
  }

  devLogin = async (email: string, name: string): Promise<void> => {
    // The dev sign-in takes a form post and answers with a redirect; the
    // session cookie is what matters, so the redirect is not followed.
    const body = new URLSearchParams({ email, name })
    const response = await apiTransport.request('/auth/dev-login', {
      method: 'POST', body, credentials: 'same-origin', redirect: 'manual',
    })
    if (response.status >= 400) throw new PortalApiError(response.status, `http_${response.status}`, '')
  }

  logout = async (): Promise<void> => {
    try { await this.request('POST', '/auth/logout') } finally { this.csrf = '' }
  }

  passwordLink = (token: string) => this.request<{ username: string; name?: string; email: string }>('POST', '/auth/password/link', { body: { token }, anonymous: true })

  setPassword = async (token: string, password: string): Promise<Me> => {
    const answer = await this.request<Me>('POST', '/auth/password/set', { body: { token, password }, anonymous: true })
    this.csrf = answer.csrf || ''
    return answer
  }

  setupState = () => this.request<SetupState>('GET', '/api/v1/setup')

  completeSetup = async (body: { code?: string; username: string; name?: string; email?: string; password: string }): Promise<Me> => {
    const answer = await this.request<Me>('POST', '/api/v1/setup', { body, anonymous: true })
    this.csrf = answer.csrf || ''
    return answer
  }

  // -- Crews ----------------------------------------------------------------
  listCrews = async () => (await this.request<{ crews?: Crew[] }>('GET', '/api/v1/crews')).crews ?? []
  getCrew = async (id: string) => unwrap(await this.request<{ crew?: Crew } & Crew>('GET', `/api/v1/crews/${enc(id)}`))
  createCrew = async (body: { name: string; profile_id?: string; run_as?: string }) =>
    unwrap(await this.request<{ crew?: Crew } & Crew>('POST', '/api/v1/crews', { body }))
  renameCrew = async (id: string, name: string) =>
    unwrap(await this.request<{ crew?: Crew } & Crew>('PATCH', `/api/v1/crews/${enc(id)}`, { body: { name } }))
  setCrewRunAs = async (id: string, runAs: string) => {
    const answer = await this.request<{ crew?: Crew; restart_needed?: boolean } & Crew>('PATCH', `/api/v1/crews/${enc(id)}`, { body: { run_as: runAs } })
    return { crew: unwrap(answer), restartNeeded: Boolean(answer.restart_needed) }
  }
  deleteCrew = (id: string) => this.request<void>('DELETE', `/api/v1/crews/${enc(id)}`)
  startCrew = async (id: string) => unwrap(await this.request<{ crew?: Crew } & Crew>('POST', `/api/v1/crews/${enc(id)}/start`))
  stopCrew = async (id: string) => unwrap(await this.request<{ crew?: Crew } & Crew>('POST', `/api/v1/crews/${enc(id)}/stop`))
  restartCrew = async (id: string) => unwrap(await this.request<{ crew?: Crew } & Crew>('POST', `/api/v1/crews/${enc(id)}/restart`))
  /** `{url}`: the one-time link that signs this browser in to the Crew. */
  openCrew = (id: string, path?: string) =>
    this.request<{ url: string; expires_in: number; crew?: Crew }>('POST', `/api/v1/crews/${enc(id)}/open`, { body: path ? { path } : {} })

  listShares = async (crewId: string) => (await this.request<{ shares?: Share[] }>('GET', `/api/v1/crews/${enc(crewId)}/shares`)).shares ?? []
  /** A Crew holding its owner's own credentials is shared only with `confirmCredentials`;
   *  without it the server answers 409 `personal_credentials_unconfirmed` listing them. */
  addShare = (crewId: string, grantee: { member_id: string } | { email: string } | { group: string }, confirmCredentials = false) =>
    this.request<{ share?: Share }>('POST', `/api/v1/crews/${enc(crewId)}/shares`, {
      body: confirmCredentials ? { ...grantee, confirm_personal_credentials: true } : grantee,
    })
  crewCredentials = async (crewId: string): Promise<CrewCredentials> => {
    const answer = await this.request<Partial<CrewCredentials>>('GET', `/api/v1/crews/${enc(crewId)}/credentials`)
    return { credentials: answer.credentials ?? [], reported_at: answer.reported_at ?? null }
  }
  removeShare = (crewId: string, shareId: string) => this.request<void>('DELETE', `/api/v1/crews/${enc(crewId)}/shares/${enc(shareId)}`)
  directory = async (q: string, signal?: AbortSignal): Promise<Directory> => {
    const answer = await this.request<Partial<Directory>>('GET', '/api/v1/directory', { query: { q }, signal })
    return { members: answer.members ?? [], groups: answer.groups ?? [] }
  }
  profiles = async () => {
    const answer = await this.request<{ profiles?: Profile[]; default_profile?: string }>('GET', '/api/v1/profiles')
    return { profiles: answer.profiles ?? [], defaultProfile: answer.default_profile ?? '' }
  }
  runAsChoices = async (): Promise<RunAsChoices> => {
    const answer = await this.request<Partial<RunAsChoices>>('GET', '/api/v1/run-as')
    return {
      default: answer.default ?? '',
      choices: (answer.choices ?? []).map(c => ({ ...c, harnesses: c.harnesses ?? [] })),
      kiro_key: answer.kiro_key ?? { set: false, hint: null, updated_at: null },
      harness_credentials: answer.harness_credentials ?? [],
    }
  }

  // -- the member's own keys ------------------------------------------------
  kiroKey = () => this.request<KiroKey>('GET', '/api/v1/me/kiro-key')
  setKiroKey = (key: string) => this.request<KiroKey>('PUT', '/api/v1/me/kiro-key', { body: { key } })
  removeKiroKey = () => this.request<void>('DELETE', '/api/v1/me/kiro-key')
  listTokens = async () => (await this.request<{ tokens?: ApiToken[] }>('GET', '/api/v1/tokens')).tokens ?? []
  createToken = (name: string) => this.request<{ token: ApiToken; secret: string }>('POST', '/api/v1/tokens', { body: { name } })
  revokeToken = (id: string) => this.request<void>('DELETE', `/api/v1/tokens/${enc(id)}`)

  // -- administration -------------------------------------------------------
  listMembers = async () => (await this.request<{ members?: Member[] }>('GET', '/api/v1/admin/members')).members ?? []
  updateMember = async (id: string, changes: Partial<Pick<Member, 'role' | 'status'>>) => {
    const answer = await this.request<{ member?: Member } & Member>('PATCH', `/api/v1/admin/members/${enc(id)}`, { body: changes })
    return answer.member ?? answer
  }
  listRunners = async () => (await this.request<{ runners?: Runner[] }>('GET', '/api/v1/admin/runners')).runners ?? []
  createRegistrationToken = (labels: string[], isolation: 'container' | 'process' = 'container') =>
    this.request<RegistrationToken>('POST', '/api/v1/admin/runners/registration-tokens', { body: { ...(labels.length ? { labels } : {}), isolation } })
  removeRunner = (id: string) => this.request<void>('DELETE', `/api/v1/admin/runners/${enc(id)}`)
  audit = async (before?: number | null, limit = 50, filter: { actor?: string; action?: string } = {}) => {
    const query = { before, limit, actor: filter.actor || undefined, action: filter.action || undefined }
    const answer = await this.request<{ entries?: AuditEntry[]; next_before?: number | null; labels?: Record<string, string> }>('GET', '/api/v1/admin/audit', { query })
    return { entries: answer.entries ?? [], nextBefore: answer.next_before ?? null, labels: answer.labels ?? {} }
  }

  settingsSections = () => this.request<SettingsList>('GET', '/api/v1/admin/settings')
  getSettings = (id: string) => this.request<SettingsView>('GET', `/api/v1/admin/settings/${enc(id)}`)
  saveSettings = (id: string, settings: SettingsDoc) => this.request<SettingsView>('PUT', `/api/v1/admin/settings/${enc(id)}`, { body: { settings } })
  revertSettings = (id: string) => this.request<SettingsView>('DELETE', `/api/v1/admin/settings/${enc(id)}`)
  /** Read a provider's discovery or metadata without saving it. */
  testProvider = (provider: SettingsDoc) =>
    this.request<{ ok: boolean; type: string; detail: Record<string, unknown> }>('POST', '/api/v1/admin/settings/sign_in/test', { body: { provider } })
  listAccounts = () => this.request<{ accounts: LocalAccount[]; local_login: boolean }>('GET', '/api/v1/admin/settings/users')
  createAccount = (body: { username: string; name?: string; email?: string; role: string }) =>
    this.request<{ account: LocalAccount } & PasswordLink>('POST', '/api/v1/admin/settings/users', { body })
  resetAccount = (memberId: string) => this.request<PasswordLink>('POST', `/api/v1/admin/settings/users/${enc(memberId)}/reset`)
}

function unwrap(answer: { crew?: Crew } & Crew): Crew {
  return answer.crew ?? answer
}

/** The one client the portal's screens use. */
export const portalApi = new PrivateCrewsApi()
