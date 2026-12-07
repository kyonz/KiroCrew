// Every user-facing string the portal shows, in one catalog so a host can
// relabel or translate it. `{name}` placeholders are filled by t(); `{product}`
// is always the product name from GET /api/v1/info (or a host's override).
//
//   import { setStrings } from '/portal/strings.js';
//   setStrings({ 'crews.title': 'Workspaces', 'crew.open': 'Launch' });

const catalog = {
  'product.default': 'Kiro Crew',
  'locale': 'en',

  'common.cancel': 'Cancel',
  'common.close': 'Close',
  'common.save': 'Save',
  'common.copy': 'Copy',
  'common.copied': 'Copied',
  'common.remove': 'Remove',
  'common.retry': 'Try again',
  'common.loading': 'Loading…',
  'common.search': 'Search',
  'common.never': 'Never',
  'common.none': 'None',
  'common.you': 'You',
  'common.unknown': 'Unknown',
  'common.more_actions': 'More actions',
  'common.load_more': 'Load more',
  'common.refresh': 'Refresh',

  'nav.label': 'Main',
  'nav.workspace': 'Workspace',
  'nav.crews': 'Crews',
  'nav.tokens': 'API tokens',
  'nav.admin': 'Administration',
  'nav.members': 'Members',
  'nav.runners': 'Runners',
  'nav.audit': 'Audit log',
  'nav.sign_out': 'Sign out',
  'nav.menu': 'Menu',
  'nav.signed_in_as': 'Signed in as {name}',
  'nav.support': 'Help and support',
  'brand.powered_by': 'Powered by Kiro Crew',

  'signin.title': 'Sign in to {product}',
  'signin.subtitle': 'Use your organization account to reach your Crews.',
  'signin.with': 'Continue with {provider}',
  'signin.none': 'No sign-in provider is configured. Ask your administrator to add one.',
  'signin.dev_title': 'Development sign-in',
  'signin.dev_hint': 'For a server on loopback only. Anyone can sign in as any name.',
  'signin.email': 'Email',
  'signin.name': 'Display name',
  'signin.dev_submit': 'Sign in',
  'signin.or': 'or',
  'signin.footer': 'Your session stays on this server.',
  'signin.support': 'Get help signing in',

  'crews.title': 'Crews',
  'crews.subtitle': 'Your agents, running in sandboxes your organization controls.',
  'crews.new': 'New Crew',
  'crews.mine': 'Your Crews',
  'crews.shared': 'Shared with you',
  'crews.filter': 'Filter Crews',
  'crews.empty_title': 'No Crews yet',
  'crews.empty_body': 'Create a personal Crew for yourself, or a team Crew to share with people and groups.',
  'crews.shared_empty': 'Nothing is shared with you yet.',
  'crews.no_match': 'No Crew matches “{query}”.',
  'crews.load_failed': 'Your Crews could not be loaded.',
  'crews.count': '{count} Crews',

  'crew.kind.personal': 'Personal',
  'crew.kind.team': 'Team',
  'crew.state.stopped': 'Stopped',
  'crew.state.provisioning': 'Provisioning',
  'crew.state.starting': 'Starting',
  'crew.state.running': 'Running',
  'crew.state.stopping': 'Stopping',
  'crew.state.failed': 'Failed',
  'crew.connected': 'Connected',
  'crew.not_connected': 'Waiting for connection',
  'crew.owned_by': 'Owned by {name}',
  'crew.owned_by_you': 'Owned by you',
  'crew.access.admin': 'Admin access',
  'crew.last_active': 'Active {when}',
  'crew.never_active': 'Not used yet',
  'crew.shared_with': 'Shared with {count}',
  'crew.not_shared': 'Not shared',
  'crew.profile': 'Profile: {name}',
  'crew.open': 'Open',
  'crew.opening': 'Opening…',
  'crew.start': 'Start',
  'crew.stop': 'Stop',
  'crew.share': 'Share',
  'crew.rename': 'Rename',
  'crew.copy_link': 'Copy link',
  'crew.delete': 'Delete',
  'crew.actions': 'Actions for {name}',
  'crew.delete_title': 'Delete {name}?',
  'crew.delete_body': 'The Crew, its sandbox and its storage are removed for everyone it is shared with. This cannot be undone.',
  'crew.delete_confirm': 'Delete Crew',
  'crew.rename_title': 'Rename Crew',
  'crew.started': '{name} is starting.',
  'crew.stopped': '{name} is stopping.',
  'crew.deleted': '{name} was deleted.',
  'crew.renamed': 'Renamed to {name}.',
  'crew.popup_blocked': 'Your browser blocked the new tab, so the Crew opens here.',

  'create.title': 'New Crew',
  'create.subtitle': 'A Crew is one agent with its own sandbox and storage.',
  'create.name': 'Name',
  'create.name_placeholder': 'e.g. Payments refactor',
  'create.kind': 'Who it is for',
  'create.personal_title': 'Personal',
  'create.personal_body': 'Only you can open it.',
  'create.team_title': 'Team',
  'create.team_body': 'Share it with people and groups; everyone works in it together.',
  'create.profile': 'Sandbox profile',
  'create.profile_default': '{name} (default)',
  'create.submit': 'Create Crew',
  'create.creating': 'Creating…',
  'create.created': '{name} was created.',
  'create.name_required': 'Give the Crew a name.',

  'share.title': 'Share {name}',
  'share.subtitle': 'Everyone you add works in this Crew as a teammate.',
  'share.add_label': 'Add people or groups',
  'share.add_placeholder': 'Name, email or group',
  'share.add': 'Add',
  'share.adding': 'Adding…',
  'share.people': 'People with access',
  'share.owner': 'Owner',
  'share.group': 'Group',
  'share.member': 'Person',
  'share.email': 'Invite {email}',
  'share.empty': 'Not shared with anyone yet.',
  'share.remove': 'Remove {name}',
  'share.added': 'Shared with {name}.',
  'share.removed': '{name} no longer has access.',
  'share.no_results': 'No one matches. Type a full email address to share with it.',
  'share.link_title': 'Link to a session',
  'share.link_hint': 'Paste a session path from the Crew (for example /chat/abc) to send people straight to it. Leave it empty to link the Crew.',
  'share.link_path': 'Session path',
  'share.link_copy': 'Copy link',
  'share.link_copied': 'Link copied.',
  'share.personal': 'Personal Crews are never shared. Create a team Crew to work with others.',

  'tokens.title': 'API tokens',
  'tokens.subtitle': 'Tokens let a program act as you: the CLI, scripts and machine viewers. Send one as Authorization: Bearer <token>.',
  'tokens.new': 'New token',
  'tokens.name': 'Token name',
  'tokens.name_placeholder': 'e.g. Laptop CLI',
  'tokens.create': 'Create token',
  'tokens.name_required': 'Give the token a name.',
  'tokens.created_title': 'Copy your new token',
  'tokens.created_body': 'This is the only time it is shown. Store it somewhere safe.',
  'tokens.done': 'Done',
  'tokens.col_name': 'Name',
  'tokens.col_created': 'Created',
  'tokens.col_last_used': 'Last used',
  'tokens.col_expires': 'Expires',
  'tokens.revoke': 'Revoke',
  'tokens.revoke_title': 'Revoke {name}?',
  'tokens.revoke_body': 'Programs using this token stop working at once.',
  'tokens.revoked': '{name} was revoked.',
  'tokens.empty_title': 'No API tokens',
  'tokens.empty_body': 'Create one to use the API from a script or the CLI.',

  'members.title': 'Members',
  'members.subtitle': 'Everyone who has signed in. Disabling a member ends their sessions and tokens at once.',
  'members.filter': 'Filter members',
  'members.col_member': 'Member',
  'members.col_provider': 'Provider',
  'members.col_groups': 'Groups',
  'members.col_role': 'Role',
  'members.col_status': 'Status',
  'members.col_last_seen': 'Last seen',
  'members.role.member': 'Member',
  'members.role.admin': 'Admin',
  'members.status.active': 'Active',
  'members.status.disabled': 'Disabled',
  'members.disable': 'Disable',
  'members.enable': 'Enable',
  'members.role_label': 'Role for {name}',
  'members.updated': '{name} was updated.',
  'members.disable_title': 'Disable {name}?',
  'members.disable_body': 'Their sessions, viewer links and API tokens stop working at once. Their Crews are kept.',
  'members.empty': 'No members match.',

  'runners.title': 'Runners',
  'runners.subtitle': 'Machines your organization runs to host Crews. A runner registers once with a one-time token, then picks up work.',
  'runners.register': 'Register runner',
  'runners.labels': 'Labels',
  'runners.labels_hint': 'Comma-separated. A profile sends Crews only to runners carrying all of its labels.',
  'runners.labels_placeholder': 'e.g. gpu, eu-west',
  'runners.create_token': 'Create registration token',
  'runners.command_title': 'Run this on the new machine',
  'runners.command_body': 'The registration token works once and expires {when}.',
  'runners.col_runner': 'Runner',
  'runners.col_labels': 'Labels',
  'runners.col_status': 'Status',
  'runners.col_load': 'Crews',
  'runners.col_last_seen': 'Last seen',
  'runners.online': 'Online',
  'runners.offline': 'Offline',
  'runners.load': '{count} of {capacity}',
  'runners.remove': 'Remove',
  'runners.remove_title': 'Remove {name}?',
  'runners.remove_body': 'The runner’s token stops working. Crews running on it are stopped and start elsewhere next time.',
  'runners.removed': '{name} was removed.',
  'runners.empty_title': 'No runners registered',
  'runners.empty_body': 'Register a machine to run Crews on hardware you manage. Kubernetes and E2B profiles need no runner.',

  'audit.title': 'Audit log',
  'audit.subtitle': 'Every decision that changes access, with who made it.',
  'audit.col_time': 'Time',
  'audit.col_actor': 'Actor',
  'audit.col_action': 'Action',
  'audit.col_target': 'Target',
  'audit.col_detail': 'Detail',
  'audit.empty': 'Nothing has been recorded yet.',
  'audit.end': 'You reached the first entry.',

  'open.title': 'Opening {name}…',
  'open.title_generic': 'Opening your Crew…',
  'open.starting': 'Starting the Crew. This can take a minute the first time.',
  'open.failed': 'The Crew could not be opened.',
  'open.back': 'Back to Crews',

  'notfound.title': 'Page not found',
  'notfound.body': 'There is nothing at this address.',

  'admin.forbidden': 'Only administrators can see this page.',

  'error.generic': 'Something went wrong. Try again.',
  'error.network': 'The server could not be reached.',
  'error.unauthorized': 'Your session ended. Sign in again.',
  'error.forbidden': 'You do not have access to that.',
  'error.not_found': 'That no longer exists.',
  'error.dismiss': 'Dismiss',

  'time.just_now': 'just now',
};

/** Replace or add catalog entries. Unknown keys are kept, so a host can add its own. */
export function setStrings(overrides) {
  for (const [key, value] of Object.entries(overrides || {})) {
    if (typeof value === 'string') catalog[key] = value;
  }
  document.dispatchEvent(new CustomEvent('kc-strings-changed'));
}

let productName = '';

/** The product name `{product}` resolves to; set from GET /api/v1/info. */
export function setProductName(name) {
  productName = typeof name === 'string' ? name.trim() : '';
}

export function product() {
  return productName || catalog['product.default'];
}

/** The catalog entry for `key` with `{name}` placeholders filled from `vars`. */
export function t(key, vars) {
  const template = Object.prototype.hasOwnProperty.call(catalog, key) ? catalog[key] : key;
  return template.replace(/\{(\w+)\}/g, (whole, name) => {
    if (name === 'product') return product();
    if (vars && Object.prototype.hasOwnProperty.call(vars, name)) return String(vars[name]);
    return whole;
  });
}

export function locale() {
  return catalog.locale || undefined;
}
