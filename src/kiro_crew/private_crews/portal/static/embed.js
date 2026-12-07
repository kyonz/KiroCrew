// Registers every portal element except the app shell, for a host page that
// places pieces of the portal in its own console:
//
//   <script type="module" src="https://crews.example.com/portal/embed.js"></script>
//   <kc-crew-list no-header></kc-crew-list>
//
// The theme is loaded before any element is defined, so none renders unstyled.
// Re-exports the API client, the string catalog and the element classes so a
// host can configure, relabel and extend them from one import.

import { define, loadTheme } from './components/base.js';
import { KcStatus } from './components/status.js';
import { KcCrewCard } from './components/crew-card.js';
import { KcCrewList } from './components/crew-list.js';
import { KcCrewCreate } from './components/crew-create.js';
import { KcShareDialog } from './components/share-dialog.js';
import { KcTokenList } from './components/token-list.js';
import { KcKiroKey } from './components/kiro-key.js';
import { KcAdminMembers } from './components/admin-members.js';
import { KcAdminRunners } from './components/admin-runners.js';
import { KcAuditLog } from './components/audit-log.js';
import { KcSignIn } from './components/sign-in.js';
import { KcSetup } from './components/setup.js';
import { KcSetPassword } from './components/set-password.js';
import { KcAdminSettings } from './components/settings.js';
import { KcSettingsSignIn } from './components/settings-sign-in.js';
import { KcSettingsUsers } from './components/settings-users.js';
import { KcSettingsSandboxes } from './components/settings-sandboxes.js';
import { KcSettingsBranding, KcSettingsJson, KcSettingsLimits } from './components/settings-simple.js';
import { KcSettingsRunAs } from './components/settings-run-as.js';
import { KcCrewAvatar } from './components/crew-avatar.js';
import { KcGhostConfetti, KcGhostLoader, KcLookingGhost } from './components/ghost-elements.js';

export { ApiClient, ApiError, client, configure } from './api.js';
export { setStrings, setProductName, t } from './strings.js';
export { KcElement } from './components/base.js';
export { KcStatus, KcCrewCard, KcCrewList, KcCrewCreate, KcShareDialog, KcTokenList, KcKiroKey, KcAdminMembers, KcAdminRunners, KcAuditLog, KcSignIn };
export { KcCrewAvatar, KcLookingGhost, KcGhostConfetti, KcGhostLoader };
export { KcSetup, KcSetPassword, KcAdminSettings, KcSettingsSignIn, KcSettingsUsers, KcSettingsSandboxes, KcSettingsBranding, KcSettingsLimits, KcSettingsRunAs, KcSettingsJson };

export const elements = {
  'kc-status': KcStatus,
  'kc-crew-card': KcCrewCard,
  'kc-crew-list': KcCrewList,
  'kc-crew-create': KcCrewCreate,
  'kc-share-dialog': KcShareDialog,
  'kc-token-list': KcTokenList,
  'kc-kiro-key': KcKiroKey,
  'kc-admin-members': KcAdminMembers,
  'kc-admin-runners': KcAdminRunners,
  'kc-audit-log': KcAuditLog,
  'kc-sign-in': KcSignIn,
  'kc-setup': KcSetup,
  'kc-set-password': KcSetPassword,
  // Settings: one element per section the server's registry names, and the
  // JSON editor for a section without one. A new section's page is one row here.
  'kc-admin-settings': KcAdminSettings,
  'kc-settings-sign-in': KcSettingsSignIn,
  'kc-settings-users': KcSettingsUsers,
  'kc-settings-sandboxes': KcSettingsSandboxes,
  'kc-settings-branding': KcSettingsBranding,
  'kc-settings-limits': KcSettingsLimits,
  'kc-settings-run-as': KcSettingsRunAs,
  'kc-settings-json': KcSettingsJson,
  // The ghost mascot's pieces (ghost-art.js has the art and the branding switch).
  'kc-crew-avatar': KcCrewAvatar,
  'kc-looking-ghost': KcLookingGhost,
  'kc-ghost-confetti': KcGhostConfetti,
  'kc-ghost-loader': KcGhostLoader,
};

await loadTheme();
for (const [name, ctor] of Object.entries(elements)) define(name, ctor);
