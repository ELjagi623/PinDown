// The scripts of the extension, run by Node with a stand-in for the browser's `chrome` and, for the pop-up, for its page.
// NOT A BROWSER: what the browser itself does (the manifest, permissions, events, the look) is not checked here.
// Started by test_extension_logic.py: node extension_stand.js CASE PORT,PORT,PORT STORE_ID
// "@word" on its output asks the test to do something (start PinDown, ...); a line on its input says that it is done.
"use strict";
const fs = require("fs"), path = require("path"), vm = require("vm"), assert = require("assert"), readline = require("readline");
const [, , which, portList, STORE] = process.argv;
const PORTS = portList.split(",").map(Number), FOLDER = "hcbdglgebpmkckjffjfjdfbififnhjkj";
const root = path.join(__dirname, "..", "extension");
const read = (name) => fs.readFileSync(path.join(root, name), "utf8");
const words = JSON.parse(read("_locales/en/messages.json"));

const lines = readline.createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const tell = async (word) => { console.log("@" + word); await lines.next(); };
const sleep = (ms) => new Promise((f) => setTimeout(f, ms));
async function until(what, seconds = 20) {
  const end = Date.now() + seconds * 1000;
  while (!await what()) {
    assert(Date.now() < end, "nothing happened: " + what);
    await sleep(50);
  }
}

const installed = new Map();                    // ID: the copy

function event() { const all = []; return { all, addListener: (f) => all.push(f) }; }
function area(changed = () => {}) {
  let data = {};
  const copy = (v) => JSON.parse(JSON.stringify(v));
  return {
    async get(k) {
      if (k == null) return copy(data);
      const asked = typeof k === "string" ? [[k]] : Array.isArray(k) ? k.map((x) => [x]) : Object.entries(k);
      return copy(Object.fromEntries(asked.flatMap(([key, usual]) => key in data ? [[key, data[key]]] : usual === undefined ? [] : [[key, usual]])));
    },
    async set(v) {                              // like the browser: only what differs is told
      const changes = {};
      for (const [key, value] of Object.entries(copy(v))) {
        if (JSON.stringify(data[key]) !== JSON.stringify(value)) changes[key] = { newValue: value };
        data[key] = value;
      }
      if (Object.keys(changes).length) queueMicrotask(() => changed(changes));
    },
    async remove(k) { for (const x of [k].flat()) delete data[x]; },
  };
}

function globals(id, chrome) {
  return {
    chrome, console, URL, TextEncoder, TextDecoder, atob, btoa, crypto, AbortSignal, setTimeout, clearTimeout,
    navigator: { userAgent: "Mozilla/5.0 Edg/150.0", platform: "Win32" },
    fetch(url, init) {
      const own = String(url).startsWith(`chrome-extension://${id}/`);      // a file of the extension itself
      if (own) return Promise.resolve({ ok: true, json: async () => JSON.parse(read(new URL(url).pathname.slice(1))) });
      const u = new URL(url);                   // never anything but the ports of this test: a real PinDown may be running
      assert(u.hostname === "127.0.0.1" && PORTS.includes(+u.port), "the test must not ask " + url);
      return fetch(url, { ...init, headers: { ...init.headers, Origin: `chrome-extension://${id}`, "User-Agent": "Mozilla/5.0 Edg/150.0" } });
    },
  };
}
function script(context, name) {
  let code = read(name);
  if (name === "common.js") {
    const swapped = code.replace(/var PORTS = \[[\d, ]+\];/, `var PORTS = [${PORTS}];`);
    assert(swapped !== code, "the ports of the extension were not replaced");
    code = swapped;
  }
  vm.runInContext(code, context, { filename: name });
}

/** A copy of the extension with its background running. */
function install(id, store = false) {
  const it = { id, menus: [], titles: [], alarms: new Map(), reloads: 0, cancelled: [], events: {} };
  const on = (name) => it.events[name] = event();
  it.chrome = {
    runtime: {
      id, getURL: (file) => `chrome-extension://${id}/${file}`, getManifest: () => ({ version: "1.6.0", ...(store && { update_url: "https://edge.example/crx" }) }),
      onInstalled: on("installed"), onStartup: on("startup"), onMessage: on("message"), onMessageExternal: on("external"),
      reload: () => it.reloads++,
      sendMessage(to, message) {
        const other = installed.get(to);
        if (!other) return Promise.reject(new Error("Could not establish connection. Receiving end does not exist."));
        return new Promise((done) => {
          for (const f of other.events.external.all) f(message, { id }, done);
          setTimeout(done, 100);
        });
      },
    },
    storage: { onChanged: on("stored"), local: area((c) => { for (const f of it.events.stored.all) f(c, "local"); }), session: area() },
    contextMenus: { removeAll: async () => { it.menus = []; it.titles = []; }, create: (m) => { it.menus.push(m.id); it.titles.push(m.title); }, onClicked: on("menu") },
    downloads: { onDeterminingFilename: on("download"), cancel: async (n) => it.cancelled.push(n), erase: async () => {} },
    alarms: { create: async (n, how) => it.alarms.set(n, how), get: async (n) => it.alarms.get(n), clear: async (n) => it.alarms.delete(n), onAlarm: on("alarm") },
    cookies: { getAll: async () => [], getAllCookieStores: async () => [] },
    webRequest: { onResponseStarted: on("response") },
    tabs: { onRemoved: on("removed"), query: async () => [], sendMessage: async () => {}, get: async (n) => ({ id: n, incognito: false }) },
    action: { setBadgeText() {}, setBadgeTextColor() {}, setBadgeBackgroundColor() {} },
    i18n: { getMessage: (k) => k, getUILanguage: () => "en-US" }, scripting: { executeScript: async () => [] },
  };
  it.context = vm.createContext(globals(id, it.chrome));
  it.context.importScripts = (name) => script(it.context, name);
  script(it.context, "background.js");
  it.run = (code) => vm.runInContext(code, it.context);
  installed.set(id, it);
  return it;
}

/** A download of the browser, as both copies hear of it. Resolves when each has answered. */
function download(url, more) {
  const item = { id: 5, url, finalUrl: url, filename: "file.zip", fileSize: 2000, totalBytes: 2000, referrer: "", incognito: false, ...more };
  return Promise.all([...installed.values()].flatMap((it) => it.events.download.all.map((f) => new Promise((done) => f({ ...item }, done)))));
}

/** The pop-up of a copy: popup.js on stand-ins for the elements of popup.html. */
function popup(it) {
  const html = read("popup.html"), elements = new Map();
  const hidden = new Set([...html.matchAll(/<\w+\b[^>]*\bid="([\w-]+)"[^>]*\shidden\b/g)].map((m) => "#" + m[1]));
  function element(key) {
    const e = { id: key.slice(1), hidden: hidden.has(key), textContent: "", title: "", className: "", value: "", disabled: false, checked: false, dataset: {}, style: { setProperty() {} },
      children: [], classList: { toggle() {}, add() {}, remove() {} }, append() {}, replaceChildren() {}, remove() {}, select() {} };
    return e;
  }
  const $ = (key) => elements.get(key) || elements.set(key, element(key)).get(key);
  const opened = [];
  const chrome = {
    ...it.chrome,
    i18n: { getMessage: (k, a) => (words[k]?.message || k).replace("$1", a ?? ""), getUILanguage: () => "en-US" },
    runtime: { id: it.id, sendMessage: (message) => new Promise((done) => {
      for (const f of it.events.message.all) f(message, { url: `chrome-extension://${it.id}/popup.html` }, done);
    }) },
    tabs: { query: async () => [{ id: 7, url: "https://example.com/", incognito: false }], update: async (...a) => { opened.push(a); } },
  };
  const context = vm.createContext({ ...globals(it.id, chrome), close() {},
    document: { documentElement: {}, body: {}, querySelector: $, createElement: () => element("#new-one"),
      querySelectorAll: (s) => s === "main" ? ["#home", "#other", "#files", "#rules"].map($) : [] } });
  script(context, "common.js");
  script(context, "popup.js");
  return { $, chrome, opened, html };
}

const CASES = {
  async start() {
    const it = install(FOLDER), p = popup(it);
    await until(() => !p.$("#closed").hidden);
    assert.strictEqual(p.$("#start").textContent, "Start PinDown");
    assert(!p.$("#start").disabled && p.$("#start-failed").hidden && p.$("#now").hidden);
    assert(p.html.includes('href="https://github.com/ELjagi623/PinDown/releases/latest"'));
    p.$("#start").onclick();
    assert.strictEqual(JSON.stringify(p.opened), JSON.stringify([[7, { url: "pindown:" }]]));
    assert(p.$("#start").disabled && p.$("#start").textContent === "Starting" && p.$("#start-failed").hidden);
    const began = Date.now();
    await tell("start");
    await until(() => p.$("#closed").hidden && !p.$("#now").hidden, 10);
    assert.strictEqual(p.$("#state").textContent, "Connected");
    return { seconds: (Date.now() - began) / 1000 };
  },
  async failed() {
    const it = install(FOLDER), p = popup(it);
    await until(() => !p.$("#closed").hidden);
    p.chrome.tabs.update = async () => { throw new Error("not possible"); };
    p.$("#start").onclick();
    await until(() => !p.$("#start-failed").hidden && !p.$("#start").disabled, 5);
  },
  async waiting() {
    const it = install(FOLDER), tab = { id: 7, url: "https://example.com/", incognito: false };
    await it.events.menu.all[0]({ menuItemId: "link", linkUrl: "https://example.com/notes%20one.zip", pageUrl: "https://example.com/" }, tab);
    await until(async () => (await it.chrome.storage.session.get("waiting")).waiting);
    const p = popup(it);
    await until(() => !p.$("#closed").hidden);
    assert(p.$("#waiting").hidden, "offered while PinDown is closed");
    await tell("start");
    await until(() => !p.$("#waiting").hidden);
    const name = p.$("#waiting-name").textContent;
    await p.$("#waiting-get").onclick();
    assert.strictEqual(p.$("#waiting-get").textContent, "Sent to PinDown");
    await until(() => p.$("#waiting").hidden, 5);
    return { name };
  },
  async private() {                             // nothing of a private window is kept
    const it = install(FOLDER);
    await it.events.menu.all[0]({ menuItemId: "link", linkUrl: "https://example.com/a.zip" }, { id: 7, incognito: true });
    await sleep(3500);
    assert(!(await it.chrome.storage.session.get("waiting")).waiting);
  },
  async marked() {                              // what comes from a private window says so, and only that
    const it = install(FOLDER);
    it.chrome.scripting.executeScript = async () => [{ result: ["https://example.com/listed.zip"] }];
    for (const incognito of [true, false]) {
      const tab = { id: incognito ? 8 : 7, url: "https://example.com/", incognito }, page = "https://example.com/";
      const message = (m, sender) => new Promise((done) => { if (!it.events.message.all[0](m, sender, done)) done(); });
      const menu = (menuItemId, more) => it.events.menu.all[0]({ menuItemId, pageUrl: page, ...more }, tab);
      it.chrome.tabs.get = async () => tab;
      await menu("link", { linkUrl: page + "link.zip" });
      await menu("chosen");
      await menu("all");
      await menu("grab");
      await message({ do: "media", url: page + "video.mp4", ext: ".mp4" }, { tab, url: page });
      await message({ do: "batch", tab: tab.id, referrer: page, items: [{ url: page + "one.zip" }, { url: page + "two.mp4", media: true }] }, { url: "popup" });
      await message({ do: "magnet", url: "magnet:?xt=urn:btih:0" }, { tab, url: page });
      await download(page + "by-itself.zip", { incognito });      // the browser's own: taken only outside private windows
      await sleep(300);
    }
    assert(!(await it.chrome.storage.local.get("waiting")).waiting);
  },
  async language() {                            // PinDown's, unless another is chosen in the pop-up
    const it = install(FOLDER);
    await Promise.all(it.events.installed.all.map((f) => f({ reason: "install" })));
    await until(() => it.titles[0] === "Download with PinDown");       // the browser's, while PinDown has not been met
    await tell("start");                        // a PinDown that is set to Chinese
    await it.run("ask('ping', {}, 10)");
    await until(() => it.titles[0] === "使用 PinDown 下载");
    const p = popup(it);
    await until(() => p.$("#state").textContent === "已连接");
    await it.chrome.storage.local.set({ language: "en" });             // what a press on "English" does
    await until(() => it.titles[0] === "Download with PinDown" && p.$("#state").textContent === "Connected");
    await it.run("ask('ping', {}, 10)");        // PinDown's language does not take it back
    await sleep(300);
    assert.strictEqual(it.titles[0], "Download with PinDown");
    await it.chrome.storage.local.set({ language: "" });               // follow PinDown again
    await until(() => it.titles[0] === "使用 PinDown 下载" && p.$("#state").textContent === "已连接");
    assert.strictEqual(it.menus.length, 4);
  },
  async copies() {
    const folder = install(FOLDER), store = install(STORE, true);
    for (const it of [folder, store]) await Promise.all(it.events.installed.all.map((f) => f({ reason: "install" })));
    // A PinDown that does not know the store's copy yet.
    assert(await folder.run("ask('ping', {}, 10)"));
    assert.strictEqual(await store.run("ask('ping', {}, 10)"), null);
    assert.strictEqual(await folder.run("aside()"), false);
    assert.strictEqual(folder.menus.length, 4);
    await tell("store");                        // now it does
    for (const it of [store, folder]) assert(await it.run("ask('ping', {}, 10)"));
    assert.strictEqual(await folder.run("aside()"), true);
    assert.strictEqual(await store.run("aside()"), false);
    assert.strictEqual(folder.menus.length, 0);
    assert.strictEqual(store.menus.length, 4);
    assert.strictEqual((await folder.run("rules()")).aside, true);      // media.js goes by this
    assert(folder.alarms.has("renew") && !store.alarms.has("renew"));
    // PinDown brings a newer extension: the folder's copy loads itself again, the store's is left to the store.
    await store.run("renew()");
    await folder.run("renew()");
    assert.deepStrictEqual([store.reloads, folder.reloads], [0, 1]);
    const p = popup(folder);
    await until(() => !p.$("#other").hidden && p.$("#home").hidden);
    await download("https://example.com/file.zip");
    await sleep(300);
    assert.deepStrictEqual([folder.cancelled, store.cancelled], [[], [5]]);
    // The copy from the store is removed: the folder's takes over again.
    installed.delete(STORE);
    await download("https://example.com/second.zip");
    await sleep(300);
    assert.deepStrictEqual(folder.cancelled, [5]);
    assert.strictEqual(folder.menus.length, 4);
    assert.strictEqual((await folder.run("rules()")).aside, false);
  },
};

CASES[which]().then((r) => { console.log(JSON.stringify(r || {})); process.exit(0); },
  (e) => { console.error(e); process.exit(1); });
