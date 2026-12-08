"use strict";

const {
  createNavigationGuard,
  createRedirectGuard,
  openExternalSafely,
} = require("./external-scheme");

/**
 * A window inside the desktop app that shows a Crew a Private Shared Crews
 * server hosts, from the dashboard's `privateCrewAPI.open(url)`.
 *
 * The URL is the one the gateway's `POST /api/private-servers/{id}/open`
 * answered: the Crew's one-time sign-in link on the server's Crew domain
 * (`https://<endpoint>.<crew domain>/_kiro/relay/redeem?ticket=…`, `http` on a
 * loopback dev server), or this computer's relay origin for it
 * (`http://kcr-<sid>.localhost:<port>/`). Opening it here instead of in the
 * system browser keeps the person in the app, as a relay Crew's window does.
 *
 * What the window may show is the link's own Crew domain and nothing wider
 * (`privateCrewScope`): the same scheme and port, and a host that is one label
 * under the link host's parent, so a switch from inside the Crew (its relay's
 * hand-off page) lands on another Crew of the same server and stays here. A
 * top-level navigation or redirect anywhere else is refused; a window the page
 * opens on the scope opens here, and one on any other web address goes to the
 * system browser, as a link does from a relay Crew's window (the portal's
 * "All Crews" page, a link in a chat). The page gets no preload, its own
 * in-memory session per Crew domain (nothing it stores reaches the dashboard's
 * session or survives a quit), and no permission, so it holds nothing more
 * than the system browser would.
 *
 * One window per Crew: opening a Crew a window already shows focuses that
 * window. Log lines never carry the link, which holds a one-time ticket.
 */

// An https link may sit on any port; an http one only on a loopback name.
function isLoopbackHost(hostname) {
  const host = hostname.replace(/^\[|\]$/g, "").toLowerCase();
  return host === "localhost" || host.endsWith(".localhost") || host === "::1"
    || /^127(?:\.\d{1,3}){3}$/.test(host);
}

/**
 * The Crew domain a link may move within, or null for a link this window does
 * not open: `{ origin, protocol, port, parent }`. The parent is the link host
 * minus its first label, and must itself hold a dot unless it is `localhost`,
 * so an https link never scopes a whole public suffix.
 */
function privateCrewScope(rawUrl) {
  let url;
  try {
    url = new URL(rawUrl);
  } catch {
    return null;
  }
  if (url.username || url.password) return null;
  if (url.protocol !== "https:" && !(url.protocol === "http:" && isLoopbackHost(url.hostname))) return null;
  const host = url.hostname.toLowerCase();
  const dot = host.indexOf(".");
  if (dot <= 0) return null;
  const parent = host.slice(dot + 1);
  if (parent !== "localhost" && !parent.includes(".")) return null;
  return { origin: url.origin, protocol: url.protocol, port: url.port, parent };
}

/** Whether `rawUrl` is a Crew of the same domain as `scope`. */
function inPrivateCrewScope(scope, rawUrl) {
  let url;
  try {
    url = new URL(rawUrl);
  } catch {
    return false;
  }
  if (!scope || url.username || url.password) return false;
  if (url.protocol !== scope.protocol || url.port !== scope.port) return false;
  const host = url.hostname.toLowerCase();
  const dot = host.indexOf(".");
  return dot > 0 && host.slice(dot + 1) === scope.parent;
}

// A session name: the Crew domain, reduced to the characters a partition takes.
function partitionFor(scope) {
  return `private-crew-${scope.parent.replace(/[^a-z0-9.-]/g, "_")}`; // in memory: no "persist:"
}

// origin -> window, for each Crew a window shows.
const openWindows = new Map();

function say(deps, message) {
  try {
    if (deps.log) deps.log(`private crew: ${message}`);
  } catch {
    /* a diagnostic is never load-bearing */
  }
}

// The window showing `origin` now, wherever it has moved since it opened.
function windowShowing(origin) {
  for (const [, win] of openWindows) {
    if (win.isDestroyed()) continue;
    let current = "";
    try { current = new URL(win.webContents.getURL()).origin; } catch { /* not loaded yet */ }
    if (current === origin) return win;
  }
  const opened = openWindows.get(origin);
  return opened && !opened.isDestroyed() ? opened : null;
}

/**
 * Open `rawUrl` in a window of its own. Answers `{ ok: true }`, or
 * `{ ok: false, error: "INVALID_URL" }` for a link outside what this window
 * opens. Never throws.
 */
function openPrivateCrewWindow(rawUrl, deps) {
  const scope = privateCrewScope(rawUrl);
  if (!scope) {
    say(deps, "refused a link outside a Crew domain");
    return { ok: false, error: "INVALID_URL" };
  }
  try {
    const existing = windowShowing(scope.origin);
    if (existing) {
      if (existing.isMinimized()) existing.restore();
      existing.show();
      existing.focus();
      say(deps, "focused an open window");
      return { ok: true };
    }
    const partition = partitionFor(scope);
    const ses = deps.session.fromPartition(partition);
    ses.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
    ses.setPermissionCheckHandler(() => false);
    const webPreferences = { partition, sandbox: true, contextIsolation: true, nodeIntegration: false, webviewTag: false };
    const win = new deps.BrowserWindow({ width: 1200, height: 820, show: true, title: deps.title || "Kiro Crew", webPreferences });
    const log = (m) => say(deps, m);
    const arm = (contents) => {
      // `classifyNavigation` reads an exact origin; this window admits its Crew
      // domain, so the guards ask with the target's own origin when it is in scope.
      const getAppOrigin = () => scope.origin;
      const guard = createNavigationGuard({ getAppOrigin, log });
      const redirect = createRedirectGuard({ getAppOrigin, log });
      contents.on("will-navigate", (event, url) => {
        if (inPrivateCrewScope(scope, url)) return;
        guard(event, url);
      });
      contents.on("will-redirect", (details) => {
        if (details && inPrivateCrewScope(scope, details.url)) return;
        redirect(details);
      });
      contents.setWindowOpenHandler(({ url }) => {
        if (inPrivateCrewScope(scope, url)) {
          openPrivateCrewWindow(url, deps);
        } else if (/^https?:/i.test(String(url))) {
          openExternalSafely(deps.shell.openExternal, url, log);
        } else {
          log("denied a window open");
        }
        return { action: "deny" };
      });
      // The page's beforeunload never holds the window open.
      contents.on("will-prevent-unload", (event) => event.preventDefault());
    };
    arm(win.webContents);
    openWindows.set(scope.origin, win);
    win.once("closed", () => {
      for (const [key, value] of openWindows) if (value === win) openWindows.delete(key);
    });
    Promise.resolve(win.webContents.loadURL(rawUrl)).catch(() => say(deps, "first load failed"));
    say(deps, "window opened");
    return { ok: true };
  } catch {
    say(deps, "window could not open");
    return { ok: false, error: "UNAVAILABLE" };
  }
}

/**
 * Register `private-crew:open`, gated like `relay-crew:open`: only the local
 * dashboard may ask, because a connection window pointed at a remote gateway
 * shares the preload. Never rejects.
 */
function registerPrivateCrewOpen({ ipcMain, assertLocalDashboard, deps }) {
  ipcMain.handle("private-crew:open", async (event, url) => {
    if (typeof url !== "string" || !privateCrewScope(url)) return { ok: false, error: "INVALID_URL" };
    try {
      await assertLocalDashboard(event, "private-crew:open");
    } catch {
      return { ok: false, error: "UNAVAILABLE" };
    }
    return openPrivateCrewWindow(url, deps);
  });
}

module.exports = {
  inPrivateCrewScope,
  openPrivateCrewWindow,
  privateCrewScope,
  registerPrivateCrewOpen,
  _openWindows: openWindows,
};
