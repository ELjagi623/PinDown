// Shared by the background, the pop-up and the button on videos. `var`, because it may be put into a page twice.
var PORTS = [47321, 47322, 47323];
// The copy that PinDown brings along, loaded from a folder. The one from Microsoft Edge Add-ons has another address.
var FOLDER = "hcbdglgebpmkckjffjfjdfbififnhjkj";

function post(port, action, data, seconds) {
  return fetch(`http://127.0.0.1:${port}/${action}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
    credentials: "omit", cache: "no-store", signal: AbortSignal.timeout(seconds * 1000),
  });
}

/** Which port PinDown listens on. All are tried at once: Windows needs two seconds to say that nobody is there. */
async function findPort() {
  const port = await Promise.any(PORTS.map(async (p) => {
    const r = await post(p, "ping", {}, 4);
    if ((await r.json()).app !== "PinDown") throw new Error();
    return p;
  })).catch(() => 0);
  await chrome.storage.session.set({ port });
  return port;
}

/** Ask PinDown. null: it is not open, or did not answer in time. */
async function ask(action, data = {}, seconds = 28) {
  const { port } = await chrome.storage.session.get("port");
  for (const known of port ? [port, 0] : [0]) {
    const p = known || await findPort();
    if (!p) return null;
    try {
      const r = await post(p, action, data, seconds);
      if (r.ok) {
        const answer = await r.json();
        if (action === "ping" && typeof answer.store === "string") await chrome.storage.local.set({ store: answer.store });
        if (action === "ping") await heard(answer);
        return answer;
      }
      if (r.status === 500) return null;               // it tried and failed: asking again could take the file twice
    } catch (e) {
      if (e.name === "TimeoutError") return null;      // PinDown is there but busy: do not ask twice
    }
  }
  return null;
}

// ---- words
// chrome.i18n only knows the browser's language. Another one is chosen in the pop-up or follows PinDown's, see speak() in
// background.js; its words are kept in storage, where every part of the extension finds them.

var WORDS = globalThis.WORDS || {};
function word(key, value) {
  const found = WORDS[key]?.message;
  return found === undefined ? chrome.i18n.getMessage(key, value) : found.replace("$1", () => value ?? "");
}
async function readWords() { WORDS = (await chrome.storage.local.get("words")).words || {}; }
/** PinDown says its language with each ping. */
async function heard({ language }) {
  if (language !== "zh" && language !== "en") return;
  const { appLanguage } = await chrome.storage.local.get("appLanguage");
  if (appLanguage !== language) await chrome.storage.local.set({ appLanguage: language });
}

// ---- rules

var RULES = { on: true, mode: "except", skip: [], only: [], small: 0, button: true, quiet: [], aside: false };      // aside: see background.js
function rules() { return chrome.storage.local.get(RULES); }

function bare(host) { return host.toLowerCase().replace(/^www\./, ""); }
function site(url) { try { return bare(new URL(url).hostname); } catch { return ""; } }
/** A listed site includes the sites below it: example.com also means files.example.com. */
function covers(list, host) {
  return !!host && list.map(bare).some((h) => h.includes("*") ? new RegExp("^" + h.split("*").map((p) => p.replace(/[.+?^${}()|[\]\\]/g, "\\$&")).join(".*") + "$").test(host)
    : host === h || host.endsWith("." + h));
}
/** hosts: the page, and where the file lies. */
function allowed(r, hosts) {
  return r.on && (r.mode === "only" ? hosts.some((h) => covers(r.only, h)) : !hosts.some((h) => covers(r.skip, h)));
}

/** What is inside a link of Xunlei, FlashGet or QQ Xuanfeng, as links.unwrap in PinDown does it. Others come back as they are. */
var WRAPPED = /^(thunder|flashget|qqdl):\/\//i;
function unwrap(link) {
  let s = link;
  for (let i = 0; i < 3 && WRAPPED.test(s); i++) {
    try {
      let code = decodeURIComponent(s.replace(WRAPPED, "")).split("&")[0].replace(/\s/g, "").replace(/-/g, "+").replace(/_/g, "/");
      if (/=\/$/.test(code) || code.endsWith("/") && code.length % 4 === 1) code = code.slice(0, -1);
      const raw = Uint8Array.from(atob(code.replace(/=+$/, "")), (c) => c.charCodeAt());
      try { s = new TextDecoder("utf-8", { fatal: true }).decode(raw); } catch { s = new TextDecoder("gb18030").decode(raw); }
    } catch { return link; }
    s = s.trim().replace(/^AA([^]*)ZZ$/i, "$1").replace(/^\[FLASHGET\]([^]*?)(\[FLASHGET\])?$/i, "$1").trim();
  }
  return /^((https?|ftps?):\/\/|magnet:\?|ed2k:)/i.test(s) ? s : link;
}

// Extension stores do not allow extensions that download from YouTube.
var YOUTUBE = /(^|\.)(youtube\.com|youtube-nocookie\.com|youtu\.be|googlevideo\.com)$/i;

// ---- names

/** A page title as a file name: without message counters, the name of the site, and signs Windows does not allow. */
function fileName(title, page = "", siteName = "") {
  const plain = (s) => s.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
  const names = [plain(siteName), ...site(page).split(".").slice(0, -1).map(plain)].filter((n) => n.length > 2);
  let s = title.replace(/\s+/g, " ").replace(/^\(\d+\+?\)\s*/, "").trim();
  for (;;) {
    const m = /^(.+)(?:\s[-–—·•:]\s|\s?[|_]\s?)(.+)$/u.exec(s), last = m && plain(m[2]);
    if (!m || !names.some((n) => n === last || last.length > 3 && n.startsWith(last) || last.startsWith(n) && last.length < n.length + 6)) break;
    s = m[1].trim();
  }
  return s.replace(/[\\/:*?"<>|\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").slice(0, 120).replace(/[. ]+$/, "").trim();
}
