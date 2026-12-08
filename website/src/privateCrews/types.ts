/**
 * Wire shapes of the Private Shared Crews server's REST API (`/api/v1`), as
 * `docs/system-specs/modules/private-crews.md` § 5 describes them and
 * `/api/v1/openapi.json` publishes them. Only the fields the portal reads are
 * typed; the server may send more.
 */

export type CrewState = 'stopped' | 'provisioning' | 'starting' | 'running' | 'draining' | 'stopping' | 'failed'
export type CrewAccess = 'owner' | 'teammate' | 'admin'
export type MemberRole = 'member' | 'admin'
export type MemberStatus = 'active' | 'disabled'

export interface ProviderInfo { id: string; name: string }

/** `GET /api/v1/info`: public branding and how to sign in. */
export interface ServerInfo {
  api_version: number
  product_name: string
  accent_color: string | null
  logo_url: string | null
  short_name: string | null
  lock_theme: boolean
  hidden_surfaces: string[]
  support_url: string | null
  show_powered_by: boolean
  mascot: boolean
  public_url: string
  providers: ProviderInfo[]
  dev_login: boolean
  local_login: boolean
  setup_required: boolean
  hosted_ui: boolean
}

export interface Member {
  id: string
  email: string
  name: string
  role: MemberRole
  status: MemberStatus
  provider: string
  groups: string[]
  created_at?: number
  last_seen_at?: number | null
}

export interface Me { member: Member; csrf: string }

export interface Person { id: string; name: string; email: string }

export interface Crew {
  id: string
  endpoint_id: string
  name: string
  owner_id: string
  owner: Person | null
  profile_id: string
  run_as: string
  run_as_label: string
  desired: string
  state: CrewState
  state_detail: string
  connected: boolean
  /** Wanted running and being restarted: draining, then stopped and started again. */
  restarting?: boolean
  url: string
  access: CrewAccess
  can_open?: boolean
  /** A share names the viewer or their group; for an admin apart from `access`. */
  shared_with_you?: boolean
  share_count?: number
  look: { pose: string; bg: string }
  created_at: number
  updated_at: number
  last_activity_at: number | null
}

/** A grant of a Crew; `member` names the person a member grant points at. An `email` grant waits for that address's first sign-in. */
export interface Share { id: string; grantee_type: 'member' | 'email' | 'group'; grantee: string; label: string; created_at: number; member?: Person }

export interface Directory { members: Person[]; groups: string[] }

export interface Profile { id: string; name: string; backend: string; default?: boolean }

/** One choice of who a Crew runs as. `harnesses` are the agent harnesses (config ids,
 *  `kiro` for Kiro CLI) a service account's keys sign in; empty for `owner`. */
export interface RunAsChoice { value: string; mode: 'owner' | 'service'; name: string; description: string; harnesses: string[] }
export interface KiroKey { set: boolean; hint: string | null; updated_at: number | null }
/** A variable a service account may carry to sign agent harnesses in, and which. */
export interface HarnessCredential { env: string; harnesses: string[] }
/** `GET /api/v1/run-as`: what the caller may run a Crew on, and the default for a new one. */
export interface RunAsChoices { default: string; choices: RunAsChoice[]; kiro_key: KiroKey; harness_credentials: HarnessCredential[] }

/** One kind of the owner's own credential a teammate's agent could reach once the Crew is shared. */
export interface CrewCredential { id: string; harness?: string }
/** `GET /api/v1/crews/{id}/credentials`: labels, never values. */
export interface CrewCredentials { credentials: CrewCredential[]; reported_at: number | null }

export interface ApiToken { id: string; name: string; created_at: number; expires_at: number | null; last_used_at: number | null }

export interface Runner {
  id: string
  name: string
  labels: string[]
  capacity: number
  status: string
  info: Record<string, unknown>
  created_at: number
  last_seen_at: number | null
  load: number
  online: boolean
}

export interface RegistrationToken { token: string; command: string; expires_at: number }

export interface AuditEntry {
  id: number
  at: number
  actor: string | null
  actor_label?: string
  action: string
  target: string | null
  detail: Record<string, unknown> | null
}

export interface SettingsSectionInfo {
  id: string
  kind: 'config' | 'records'
  component: string
  secret_paths: string[]
  source?: 'saved' | 'file' | 'default'
  file_sets?: boolean
  updated_at?: number | null
}

export interface SettingsList { sections: SettingsSectionInfo[]; bootstrap: Record<string, unknown> }

export interface StoredSecret { name: string; hint: string | null; updated_at: number }

/** A settings section's document: a plain JSON object the editors change in place. */
export type SettingsDoc = Record<string, unknown>

export interface SettingsView {
  section: SettingsSectionInfo
  settings: SettingsDoc
  source: 'saved' | 'file' | 'default'
  file_sets: boolean
  updated_at: number | null
  updated_by: string | null
  secrets: Record<string, StoredSecret>
  urls?: { oidc_redirect_uri?: string; saml_acs_url?: string; saml_metadata_url?: string }
}

export interface LocalAccount {
  member_id: string
  username: string
  email: string
  has_password: boolean
  created_at: number
  password_set_at: number | null
  member: Member | null
}

export interface PasswordLink { link: string; expires_at: number }

export interface SetupState { required: boolean; code_required: boolean; password_min_length: number }
