"use strict";

const { describe, it, beforeEach } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const {
  inPrivateCrewScope,
  openPrivateCrewWindow,
  privateCrewScope,
  registerPrivateCrewOpen,
  _openWindows,
} = require("../private-crew-window");

const LINK = "https://ab12cd34ef56gh78ij90.crews.acme.example/_kiro/relay/redeem?ticket=t1";
const DEV_LINK = "http://ab12cd34ef56gh78ij90.crews.localhost:8421/_kiro/relay/redeem?ticket=t1";
const RELAY_LINK = "http://kcr-0123456789abcdef.localhost:8484/";

function fakeContents() {
  const listeners = {};
  return {
    url: "",
    listeners,
    openHandler: null,
    loaded: [],
    on(name, fn) { (listeners[name] ||= []).push(fn); },
    setWindowOpenHandler(fn) { this.openHandler = fn; },
    loadURL(url) { this.loaded.push(url); this.url = url; return Promise.resolve(); },
    getURL() { return this.url; },
  };
}

function fakeDeps() {
  const windows = [];
  const external = [];
  const partitions = [];
  class BrowserWindow {
    constructor(opts) {
      this.opts = opts;
      this.webContents = fakeContents();
      this.focused = 0;
      this.destroyed = false;
      this.closedCbs = [];
      windows.push(this);
    }
    isDestroyed() { return this.destroyed; }
    isMinimized() { return false; }
    restore() {}
    show() {}
    focus() { this.focused += 1; }
    once(name, fn) { if (name === "closed") this.closedCbs.push(fn); }
    close() { this.destroyed = true; for (const fn of this.closedCbs) fn(); }
  }
  const permissionAnswers = [];
  const session = {
    fromPartition(name) {
      partitions.push(name);
      return {
        setPermissionRequestHandler(fn) { fn(null, "media", (ok) => permissionAnswers.push(ok)); },
        setPermissionCheckHandler(fn) { permissionAnswers.push(fn()); },
      };
    },
  };
  const shell = { openExternal: (url) => { external.push(url); return Promise.resolve(); } };
  return { deps: { BrowserWindow, session, shell, log: () => {} }, windows, external, partitions, permissionAnswers };
}

function navigate(contents, url) {
  let prevented = false;
  for (const fn of contents.listeners["will-navigate"]) fn({ preventDefault: () => { prevented = true; } }, url);
  return prevented;
}

beforeEach(() => {
  for (const win of [..._openWindows.values()]) win.close();
  _openWindows.clear();
});

describe("privateCrewScope", () => {
  it("scopes an https link and a loopback http one to their Crew domain", () => {
    assert.deepEqual(privateCrewScope(LINK), {
      origin: "https://ab12cd34ef56gh78ij90.crews.acme.example", protocol: "https:", port: "", parent: "crews.acme.example",
    });
    assert.equal(privateCrewScope(DEV_LINK).parent, "crews.localhost");
    assert.equal(privateCrewScope(RELAY_LINK).parent, "localhost");
  });

  it("refuses a link this window does not open", () => {
    for (const bad of [
      "http://crew.acme.example/",           // plain http off loopback
      "https://user:pw@a.crews.acme.example/", // credentials
      "https://example.com/",                // a parent that is a public suffix
      "https://localhost/",                  // no label under a parent
      "file:///etc/passwd",
      "javascript:alert(1)",
      "not a url",
    ]) {
      assert.equal(privateCrewScope(bad), null, bad);
    }
  });

  it("admits the same server's other Crews and nothing wider", () => {
    const scope = privateCrewScope(LINK);
    assert.equal(inPrivateCrewScope(scope, "https://zz99.crews.acme.example/"), true);
    assert.equal(inPrivateCrewScope(scope, "https://crews.acme.example/"), false);
    assert.equal(inPrivateCrewScope(scope, "https://a.b.crews.acme.example/"), false);
    assert.equal(inPrivateCrewScope(scope, "http://zz99.crews.acme.example/"), false);
    assert.equal(inPrivateCrewScope(scope, "https://zz99.crews.acme.example:8443/"), false);
    assert.equal(inPrivateCrewScope(scope, "https://evil.example/"), false);
    assert.equal(inPrivateCrewScope(privateCrewScope(DEV_LINK), "http://other.crews.localhost:8421/"), true);
    assert.equal(inPrivateCrewScope(privateCrewScope(DEV_LINK), "http://other.crews.localhost:9999/"), false);
  });
});

describe("openPrivateCrewWindow", () => {
  it("opens the link in a window of the app, never the system browser", () => {
    const f = fakeDeps();
    assert.deepEqual(openPrivateCrewWindow(LINK, f.deps), { ok: true });
    assert.equal(f.windows.length, 1);
    const prefs = f.windows[0].opts.webPreferences;
    assert.equal(prefs.sandbox, true);
    assert.equal(prefs.contextIsolation, true);
    assert.equal(prefs.nodeIntegration, false);
    assert.equal(prefs.preload, undefined);
    assert.equal(prefs.partition, "private-crew-crews.acme.example");
    assert.ok(!prefs.partition.startsWith("persist:"));
    assert.deepEqual(f.windows[0].webContents.loaded, [LINK]);
    assert.deepEqual(f.external, []);
    assert.deepEqual(f.permissionAnswers, [false, false]);
  });

  it("refuses a link off a Crew domain and opens nothing", () => {
    const f = fakeDeps();
    assert.deepEqual(openPrivateCrewWindow("http://evil.example/", f.deps), { ok: false, error: "INVALID_URL" });
    assert.equal(f.windows.length, 0);
  });

  it("focuses the window already showing that Crew", () => {
    const f = fakeDeps();
    openPrivateCrewWindow(LINK, f.deps);
    openPrivateCrewWindow(LINK.replace("t1", "t2"), f.deps);
    assert.equal(f.windows.length, 1);
    assert.equal(f.windows[0].focused, 1);
    openPrivateCrewWindow(DEV_LINK, f.deps);
    assert.equal(f.windows.length, 2);
  });

  it("follows a switch to another Crew of the server and refuses any other page", () => {
    const f = fakeDeps();
    openPrivateCrewWindow(LINK, f.deps);
    const wc = f.windows[0].webContents;
    assert.equal(navigate(wc, "https://zz99.crews.acme.example/_kiro/relay/redeem?ticket=x"), false);
    assert.equal(navigate(wc, "https://ab12cd34ef56gh78ij90.crews.acme.example/chat"), false);
    assert.equal(navigate(wc, "https://evil.example/"), true);
    assert.equal(navigate(wc, "https://acme.example/crews"), true);
    let redirected = false;
    for (const fn of wc.listeners["will-redirect"]) fn({ isMainFrame: true, url: "https://evil.example/", preventDefault: () => { redirected = true; } });
    assert.equal(redirected, true);
  });

  it("sends a window the page opens elsewhere to the browser and keeps its own Crews in the app", () => {
    const f = fakeDeps();
    openPrivateCrewWindow(LINK, f.deps);
    const wc = f.windows[0].webContents;
    assert.deepEqual(wc.openHandler({ url: "https://acme.example/crews" }), { action: "deny" });
    assert.equal(f.external.length, 1);
    assert.deepEqual(wc.openHandler({ url: "https://zz99.crews.acme.example/" }), { action: "deny" });
    assert.equal(f.windows.length, 2);
    assert.deepEqual(wc.openHandler({ url: "file:///etc/passwd" }), { action: "deny" });
    assert.equal(f.external.length, 1);
  });
});

describe("private-crew:open", () => {
  function register(gate) {
    const handlers = {};
    const f = fakeDeps();
    registerPrivateCrewOpen({ ipcMain: { handle: (ch, fn) => { handlers[ch] = fn; } }, assertLocalDashboard: gate, deps: f.deps });
    return { handler: handlers["private-crew:open"], f };
  }

  it("opens for the local dashboard only", async () => {
    const ok = register(async () => {});
    assert.deepEqual(await ok.handler({}, LINK), { ok: true });
    const refused = register(async () => { throw new Error("no"); });
    assert.deepEqual(await refused.handler({}, LINK), { ok: false, error: "UNAVAILABLE" });
    assert.equal(refused.f.windows.length, 0);
    assert.deepEqual(await ok.handler({}, "https://example.com/"), { ok: false, error: "INVALID_URL" });
  });

  it("is registered by the IPC registrar and listed for packaging", () => {
    const dir = path.join(__dirname, "..");
    assert.match(fs.readFileSync(path.join(dir, "ipc-registrar.js"), "utf8"), /require\("\.\/private-crew-window"\)\.registerPrivateCrewOpen\(/);
    assert.match(fs.readFileSync(path.join(dir, "preload.js"), "utf8"), /exposeInMainWorld\("privateCrewAPI", \{\s*open: \(url\) => ipcRenderer\.invoke\("private-crew:open"/);
    assert.ok(JSON.parse(fs.readFileSync(path.join(dir, "package.json"), "utf8")).build.files.includes("private-crew-window.js"));
  });
});
