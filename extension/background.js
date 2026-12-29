// Hands the browser's downloads to PinDown. If PinDown is closed, says no, or cannot get the file,
// the browser simply downloads it as always.
importScripts("common.js");

// The store adds update_url to the copies it installs.
const FROM_STORE = "update_url" in chrome.runtime.getManifest();

async function cookiesFor(urls, storeId) {
  const all = new Map();
  for (const url of urls) {
    for (const c of await chrome.cookies.getAll({ url, ...(storeId && { storeId }) }).catch(() => [])) {
      all.set([c.domain, c.path, c.name].join("\n"), {
        name: c.name, value: c.value, domain: c.domain, path: c.path, secure: c.secure, hostOnly: c.hostOnly,
      });
    }
  }
  return [...all.values()];
}

/** Private windows have cookies of their own. */
async function storeOf(tab) {
  if (!tab?.incognito) return undefined;
  return (await chrome.cookies.getAllCookieStores()).find((s) => s.tabIds.includes(tab.id))?.id;
}

/** Said of everything that comes from a private window, so that PinDown can keep it apart; of other things nothing is said. */
const privately = (tab) => tab?.incognito ? { private: true } : {};

async function send(url, more, tab) {
  const finalUrl = more.finalUrl || url;
  const cookies = await cookiesFor(new Set([url, finalUrl]), await storeOf(tab));
  const answer = await ask("download", { agent: navigator.userAgent, cookies, ...more, url, finalUrl, ...privately(tab) });
  if (answer?.take && cookies.length && !tab?.incognito) await remember([url, finalUrl], finalUrl);
  if (answer?.take) await chrome.storage.session.remove("waiting");
  return answer;
}

// ---- asked for while PinDown was closed
// The pop-up offers it once PinDown runs. Only what was picked by hand: what the browser downloads by itself, it has already.

async function keep(url, more, tab) {
  if (tab && !tab.incognito && !await findPort()) await chrome.storage.session.set({ waiting: { url, more, tab: tab.id, when: Date.now() } });
}

async function again() {
  const { waiting: w } = await chrome.storage.session.get("waiting");
  return w ? send(w.url, w.more, await chrome.tabs.get(w.tab).catch(() => undefined)) : null;
}

// ---- two copies
// The one from Microsoft Edge Add-ons and the one from PinDown's folder may both be installed. Then only the store's works:
// the other takes no download and shows no menu and no button on videos. PinDown names the store's copy in its answers.

async function aside() {
  const { store, aside: before } = await chrome.storage.local.get(["store", "aside"]);
  const now = !!store && store !== chrome.runtime.id && !!await chrome.runtime.sendMessage(store, { do: "here" }).catch(() => false);
  if (now !== !!before) {
    await chrome.storage.local.set({ aside: now });
    await menus(now);
  }
  return now;
}

chrome.runtime.onMessageExternal.addListener((m, sender, reply) => {
  if (m?.do === "here" && sender.id === FOLDER) reply(true);        // the folder's copy asks the store's
  else if (m?.do === "look") aside();                               // the store's copy has just arrived
});

let building = Promise.resolve();               // one after the other: two at once would both make the same entries
function menus(none) {
  return building = building.then(async () => {
    await readWords();
    await chrome.contextMenus.removeAll();
    if (none) return;
    chrome.contextMenus.create({ id: "link", title: word("menu"), contexts: ["link", "image", "video", "audio"] });
    chrome.contextMenus.create({ id: "chosen", title: word("menu_chosen"), contexts: ["selection"] });
    chrome.contextMenus.create({ id: "all", title: word("menu_all"), contexts: ["page"] });
    chrome.contextMenus.create({ id: "grab", title: word("menu_grab"), contexts: ["page"] });
  }).catch(() => {});
}

// ---- language: what was chosen in the pop-up, else PinDown's, else the browser's

async function speak() {
  const { language, appLanguage } = await chrome.storage.local.get(["language", "appLanguage"]);
  const lang = language || appLanguage || (chrome.i18n.getUILanguage().startsWith("zh") ? "zh" : "en");
  const r = await fetch(chrome.runtime.getURL(`_locales/${lang === "zh" ? "zh_CN" : "en"}/messages.json`));
  await chrome.storage.local.set({ lang, words: await r.json() });
}
chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local") return;
  if (changes.language || changes.appLanguage) speak().catch(() => {});
  if (changes.words) chrome.storage.local.get("aside").then((s) => menus(s.aside));
});

// ---- a site wants to see the cookies again
// PinDown never saves them, so after a restart it lacks those for what is not finished. They are given only for addresses that
// went from here to PinDown before; of these, nothing but a checksum is kept.

const KEEP = 14 * 864e5;
let memory = Promise.resolve();

async function mark(url) {
  const sum = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(url.split("#")[0]));
  return [...new Uint8Array(sum)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function remember(urls, last) {
  return memory = memory.then(async () => {
    const { sent = {} } = await chrome.storage.local.get("sent"), when = Date.now();
    for (const url of urls) sent[await mark(url)] = { when, last: last && new URL(last).origin + "/" };
    const newest = Object.entries(sent).filter(([, s]) => when - s.when < KEEP).sort((a, b) => b[1].when - a[1].when).slice(0, 1000);
    await chrome.storage.local.set({ sent: Object.fromEntries(newest) });
    if (!await chrome.alarms.get("wanted")) await chrome.alarms.create("wanted", { periodInMinutes: 1 });
  }).catch(() => {});
}

async function visit() {
  const { sent = {} } = await chrome.storage.local.get("sent"), late = Object.values(sent).every((s) => Date.now() - s.when > KEEP);
  const r = late ? {} : await ask("wanted", {}, 3);
  if (!r) return;                                     // PinDown is closed
  if (!r.signed) {                                    // nothing is left that could need them
    await chrome.alarms.clear("wanted");
    await chrome.storage.local.remove("sent");
    return;
  }
  for (const w of r.wanted) {
    const known = sent[await mark(w.link)];
    if (known) await ask("visit", { id: w.id, agent: navigator.userAgent, cookies: await cookiesFor(new Set([w.link, known.last || w.link])) }, 5);
  }
}

// ---- downloads the browser starts

async function offer(item) {
  const url = item.finalUrl || item.url;
  if (!/^https?:/i.test(url) || item.incognito || item.byExtensionId || await aside()) return false;
  const { leave, force } = await chrome.storage.session.get(["leave", "force"]), wanted = Date.now() - force < 10000;
  if (Date.now() - leave < 10000) {                    // clicked with Alt: this one stays with the browser
    await chrome.storage.session.remove("leave");
    return false;
  }
  const name = (item.filename || "").split(/[\\/]/).pop();
  const r = await rules(), size = Math.max(item.fileSize, item.totalBytes, 0);
  if (wanted) await chrome.storage.session.remove("force");        // clicked with Insert: PinDown takes it, whatever the rules say
  else if (!allowed(r, [site(item.referrer || item.url), site(url)]) || (size && size < r.small * 1e6 && !/\.torrent$/i.test(name))) return false;
  const answer = await send(item.url, { finalUrl: item.finalUrl, name, size, referrer: item.referrer, ...(wanted && { chosen: true }) });
  return !!answer?.take;
}

// The browser waits with the name (and "Save as") until suggest() is called, but keeps downloading meanwhile.
chrome.downloads.onDeterminingFilename.addListener((item, suggest) => {
  offer(item).catch(() => false).then(async (taken) => {
    if (taken) {
      await chrome.downloads.cancel(item.id).catch(() => {});
      chrome.downloads.erase({ id: item.id });
    }
    suggest();
  });
  return true;
});

chrome.runtime.onInstalled.addListener(async () => {
  await speak().catch(() => {});                // also after an update, which may bring new words
  await menus((await chrome.storage.local.get("aside")).aside);
  ask("ping", {}, 3).then(aside);
  if (FROM_STORE) chrome.runtime.sendMessage(FOLDER, { do: "look" }).catch(() => {});
  const { skip } = await rules();
  if (skip.length) chrome.storage.local.set({ skip: [...new Set(skip.map(bare))] });
  // Pages that are already open get the button without being loaded again.
  for (const tab of await chrome.tabs.query({ url: ["http://*/*", "https://*/*"], discarded: false })) {
    chrome.scripting.executeScript({ target: { tabId: tab.id, allFrames: true }, files: ["common.js", "media.js"] }).catch(() => {});
  }
});
chrome.runtime.onStartup.addListener(() => { renew(); visit(); });

// PinDown brings a newer extension along when it is updated. The files are in place then and only have to be loaded again.
// A copy from the store is updated by the store, and by nothing else.
async function renew() {
  if (FROM_STORE) return;
  const now = chrome.runtime.getManifest().version, newest = (await ask("ping", {}, 3))?.extension;
  await aside();
  if (!/^\d+(\.\d+){1,3}$/.test(newest || "") || newest.localeCompare(now, "en", { numeric: true }) <= 0) return;
  const { renewed } = await chrome.storage.local.get("renewed");
  if (renewed === newest) return;                     // tried already: this extension was loaded from another folder
  await chrome.storage.local.set({ renewed: newest });
  chrome.runtime.reload();
}
if (!FROM_STORE) chrome.alarms.create("renew", { delayInMinutes: 1, periodInMinutes: 30 });
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "renew") renew(); if (a.name === "wanted") visit(); });

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const url = info.linkUrl || info.srcUrl, page = info.frameUrl || info.pageUrl || tab?.url || "";
  let answer;
  if (info.menuItemId === "grab") {
    if (!/^https?:/i.test(page)) return;
    answer = await ask("grab", { url: page, agent: navigator.userAgent, cookies: await cookiesFor([page], await storeOf(tab)), ...privately(tab) });
  } else if (info.menuItemId !== "link") {
    const urls = await linksIn(tab, info.menuItemId === "chosen", info.frameId || 0);
    if (!urls.length) return;
    answer = await ask("links", { items: urls.map((u) => ({ url: u })), referrer: page, agent: navigator.userAgent, cookies: await cookiesFor(new Set(urls.slice(0, 50)), await storeOf(tab)), ...privately(tab) });
  } else {
    if (!/^(https?|magnet|thunder|flashget|qqdl):/i.test(url)) return;
    const more = { referrer: info.pageUrl || tab?.url || "", chosen: true };
    answer = await send(unwrap(url), more, tab);
    if (!answer) keep(unwrap(url), more, tab);
  }
  if (answer || !tab) return;
  chrome.action.setBadgeText({ text: "!", tabId: tab.id });           // PinDown is not open
  setTimeout(() => badge(tab.id), 5000);
});

/** The links in the selection, or all of the page. PinDown shows them with their sizes, and the user chooses there. */
async function linksIn(tab, chosen, frame) {
  const r = await chrome.scripting.executeScript({ target: { tabId: tab.id, frameIds: [frame] }, args: [chosen], func: (chosen) => {
    const some = getSelection(), found = new Set();
    for (const a of document.links) {
      if (!/^(https?|magnet|ed2k|thunder|flashget|qqdl):/i.test(a.href) || chosen && !(some.rangeCount && some.containsNode(a, true))) continue;
      const url = a.href.split("#")[0];
      if (url !== location.href.split("#")[0]) found.add(/^http/i.test(url) ? url : a.href);
    }
    // Addresses that are only written there count as well.
    if (chosen) for (const m of String(some).matchAll(/(?:https?|ftp):\/\/[^\s"'<>，。；、]+|magnet:\?[^\s"'<>]+|(?:thunder|flashget|qqdl):\/\/[\w+/=%&-]+/gi)) found.add(m[0].replace(/[.,;)]+$/, ""));
    return [...found];
  } }).catch(() => []);
  const urls = (r[0]?.result || []).filter((u) => !YOUTUBE.test(site(unwrap(u))));
  // Of a whole page only what looks like a file: the menus of a site are links too.
  const page = /(\/|\.(html?|php|aspx?|jsp|do|cgi))$/i, file = (u) => { try { const p = new URL(u); return !/^http/.test(p.protocol) || /\.[a-z0-9]{1,8}$/i.test(p.pathname) && !page.test(p.pathname) || /\/download\b/i.test(p.pathname); } catch { return false; } };
  return [...new Set((chosen ? urls : urls.filter(file)).map(unwrap))].slice(0, 500);
}

// ---- video and audio on pages: tell the page what its players load; media.js there does the rest

const header = (d, name) => d.responseHeaders?.find((h) => h.name.toLowerCase() === name)?.value || "";

chrome.webRequest.onResponseStarted.addListener((d) => {
  if (d.tabId < 0) return;
  if (d.type === "main_frame") {
    if (d.documentLifecycle !== "prerender") changeCounts(d.tabId, () => ({}));
    return;
  }
  if (d.statusCode !== 200 && d.statusCode !== 206) return;
  let u;
  try { u = new URL(d.url); } catch { return; }
  if (YOUTUBE.test(u.hostname)) return;
  const type = header(d, "content-type").toLowerCase();
  const kind = /mpegurl/.test(type) || /\.m3u8$/i.test(u.pathname) ? "hls"
    : /dash\+xml/.test(type) || /\.mpd$/i.test(u.pathname) ? "dash" : "file";
  const size = Number(/\/(\d+)$/.exec(header(d, "content-range"))?.[1] || (d.statusCode === 200 && header(d, "content-length")) || 0);
  // Some players load picture and sound as two whole files, piece by piece, by a script.
  const pieces = d.statusCode === 206 && d.type !== "media" && size > 2e5 && (/^(video|audio)\/mp4/.test(type) || /\.(m4s|mp4|m4a|m4v)$/i.test(u.pathname));
  if (pieces) {
    chrome.tabs.sendMessage(d.tabId, { media: { url: d.url, kind: "track", size, type } }, d.documentId ? { documentId: d.documentId } : { frameId: d.frameId }).catch(() => {});
    return;
  }
  if (kind === "file") {
    if (/mp2t|iso\.segment/.test(type) || /\.(ts|m4s|m4f|cmf[vat]|aac)$/i.test(u.pathname)) return;      // pieces of a stream
    // Players that load by script load pieces, except for whole, large files.
    if (d.type !== "media" && !(d.statusCode === 200 && size > 8e6 && /^(video|audio)\//.test(type))) return;
  }
  chrome.tabs.sendMessage(d.tabId, { media: { url: d.url, kind, size, type } },
    d.documentId ? { documentId: d.documentId } : { frameId: d.frameId }).catch(() => {});
}, { urls: ["http://*/*", "https://*/*"], types: ["main_frame", "media", "xmlhttprequest", "other"] }, ["responseHeaders"]);

// How many each frame of a tab has. The browser puts the background to sleep at any time, so this lies in its session storage.
let turn = Promise.resolve();
function changeCounts(tabId, change) {
  turn = turn.then(async () => {
    const key = "count" + tabId, old = (await chrome.storage.session.get(key))[key];
    const now = change(old || {});
    if (Object.keys(now).length) await chrome.storage.session.set({ [key]: now });
    else if (old) await chrome.storage.session.remove(key);
    if (old || Object.keys(now).length) await badge(tabId);
  }).catch(() => {});
}

async function badge(tabId) {
  const key = "count" + tabId, counts = (await chrome.storage.session.get(key))[key] || {};
  const n = Object.values(counts).reduce((a, b) => a + b, 0);
  try {                                                               // the tab may be gone
    await chrome.action.setBadgeBackgroundColor({ color: "#0071e3", tabId });
    await chrome.action.setBadgeTextColor({ color: "#ffffff", tabId });
    await chrome.action.setBadgeText({ text: n ? String(n) : "", tabId });
  } catch { /* closed */ }
}

chrome.tabs.onRemoved.addListener((tabId) => {
  turn = turn.then(() => chrome.storage.session.remove("count" + tabId)).catch(() => {});
});

/** The text of a playlist, for pages that may not read it themselves. Nothing else is handed out. */
async function playlist(url) {
  if (!/^https?:/i.test(url)) return "";
  const r = await fetch(url, { credentials: "include", cache: "force-cache", signal: AbortSignal.timeout(8000) });
  if (!r.ok || Number(r.headers.get("content-length")) > 4e6) return "";
  const text = await r.text();
  return /^\s*#EXTM3U/.test(text) || /^\s*(<\?xml|<!--|<MPD)/.test(text) && /<MPD\b/.test(text) ? text : "";
}

// ---- several files at once

/** Lists of a Canvas course link to a page about the file. The address of that page says which file it is. */
async function follow(url) {
  try {
    const r = await fetch(url, { credentials: "include", signal: AbortSignal.timeout(10000) });
    r.body?.cancel();
    const m = /^(.*\/files\/\d+)(?:[/?#]|$)/.exec(r.url);
    return m && m[1] + "/download?download_frd=1";
  } catch { return null; }
}

async function batch(items, referrer, tab) {
  let taken = 0;
  const found = [];
  for (const i of items) {
    if (!/^https?:/i.test(i.url)) continue;
    if (i.media) {
      const answer = await send(i.url, { name: i.name, referrer: i.page || referrer, media: true, chosen: true }, tab);
      if (!answer) return null;
      taken += answer.take ? 1 : 0;
      continue;
    }
    const url = i.follow ? await follow(i.url) : i.url;
    if (url) found.push({ url, name: i.name });
  }
  const storeId = await storeOf(tab);
  for (let i = 0; i < found.length; i += 100) {
    const some = found.slice(i, i + 100);
    const cookies = await cookiesFor(new Set(some.map((f) => f.url)), storeId);
    const answer = await ask("batch", { items: some, referrer, agent: navigator.userAgent, cookies, ...privately(tab) });
    if (!answer) return taken ? { taken } : null;
    if (answer.taken && cookies.length && !tab?.incognito) await remember(some.map((f) => f.url));
    taken += answer.taken || 0;
  }
  return { taken };
}

// ---- messages from media.js and the pop-up

chrome.runtime.onMessage.addListener((m, sender, reply) => {
  const answer = (promise) => { promise.then(reply, () => reply(null)); return true; };
  const tab = sender.tab;
  if (m.do === "count" && tab) {
    changeCounts(tab.id, (all) => {
      const now = m.fresh ? {} : { ...all };
      if (m.n) now[sender.documentId] = m.n; else delete now[sender.documentId];
      return now;
    });
  } else if (m.do === "leave" && tab) {
    chrome.storage.session.set({ [m.force ? "force" : "leave"]: Date.now() });
  } else if (m.do === "magnet" && tab) {
    const url = unwrap(m.url);                         // what nobody can read, and ed2k, stays with the browser
    if (!/^(magnet:|https?:|ftps?:)/i.test(url)) return;
    return answer(rules().then((r) => !allowed(r, [site(tab.url || ""), site(sender.url || "")]) ? null
      : /^magnet:/i.test(url) ? ask("download", { url, ...privately(tab) }, 15) : send(url, { referrer: sender.url || "", chosen: true }, tab)));
  } else if (m.do === "font") {
    return answer(fetch("fonts/Inter.woff2").then((r) => r.arrayBuffer()).then((b) => {
      let s = "";
      for (const x of new Uint8Array(b)) s += String.fromCharCode(x);
      return btoa(s);
    }));
  } else if (m.do === "playlist") {
    return answer(playlist(m.url));
  } else if (m.do === "media" && tab && /^https?:/i.test(m.url)) {
    const title = m.name || fileName(tab.title || "", tab.url);       // a player in a frame often has no title
    const more = { name: title && title + m.ext, height: m.height || 0, referrer: sender.url, media: true, chosen: true };
    return answer(send(m.url, more, tab).then((r) => { if (!r) keep(m.url, more, tab); return r; }));
  } else if (m.do === "batch" && !sender.url?.startsWith("http")) {
    return answer(chrome.tabs.get(m.tab).then((t) => batch(m.items, m.referrer, t)));
  } else if (m.do === "waiting" && !sender.url?.startsWith("http")) {
    return answer(again());
  } else if (m.do === "aside" && !sender.url?.startsWith("http")) {
    return answer(aside());
  }
});
