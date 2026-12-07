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
import { KcAdminMembers } from './components/admin-members.js';
import { KcAdminRunners } from './components/admin-runners.js';
import { KcAuditLog } from './components/audit-log.js';
import { KcSignIn } from './components/sign-in.js';

export { ApiClient, ApiError, client, configure } from './api.js';
export { setStrings, setProductName, t } from './strings.js';
export { KcElement } from './components/base.js';
export { KcStatus, KcCrewCard, KcCrewList, KcCrewCreate, KcShareDialog, KcTokenList, KcAdminMembers, KcAdminRunners, KcAuditLog, KcSignIn };

export const elements = {
  'kc-status': KcStatus,
  'kc-crew-card': KcCrewCard,
  'kc-crew-list': KcCrewList,
  'kc-crew-create': KcCrewCreate,
  'kc-share-dialog': KcShareDialog,
  'kc-token-list': KcTokenList,
  'kc-admin-members': KcAdminMembers,
  'kc-admin-runners': KcAdminRunners,
  'kc-audit-log': KcAuditLog,
  'kc-sign-in': KcSignIn,
};

await loadTheme();
for (const [name, ctor] of Object.entries(elements)) define(name, ctor);
