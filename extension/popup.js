const $ = (s) => document.querySelector(s), t = word;

const make = (tag, props = {}, ...inside) => { const e = Object.assign(document.createElement(tag), props); e.append(...inside); return e; };
const amount = (n) => n >= 1e9 ? (n / 1e9).toFixed(1) + " GB" : n >= 1e7 ? Math.round(n / 1e6) + " MB" : n >= 1e5 ? (n / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1e3)) + " KB";

let tab = null, host = "", r = null, open = null, items = [];

function view(id) {
  for (const m of document.querySelectorAll("main")) m.hidden = m.id !== id;
  document.body.className = id === "files" ? "wide" : "";
}
for (const b of document.querySelectorAll(".back")) b.onclick = () => view("home");
$("#to-rules").onclick = () => { drawRules(); view("rules"); };
$("#to-files").onclick = () => { drawKinds(); view("files"); };
$("#devices").onclick = () => ask("show").then(() => close());

// ---- PinDown, the devices that help, downloads

const NOTES = { phone_unauthorized: "phone_unauthorized", phone_no_wifi: "phone_no_wifi", phone_no_curl: "phone_no_curl" };

function drawState(p) {
  open = p?.app === "PinDown";
  $("#state").hidden = false;
  $("#state").className = open ? "on" : "";
  $("#state").textContent = t(open ? "connected" : "closed");
  $("#closed").hidden = open;
  $("#now").hidden = !open;
  drawGet();
  drawStart();
  drawWaiting();
  if (!open) return;

  const others = (p.devices || []).filter((d) => d.kind !== "pc" && d.state !== "none");
  const state = !others.length ? "none" : ["helping", "ready"].find((s) => others.some((d) => d.state === s)) || "standing";
  $("#devices").dataset.state = state;
  $("#devices").title = others.map((d) => d.name).join(", ");
  $("#who").textContent = !others.length ? t("computer") : others.length === 1 ? t("with_one", others[0].name) : t("with_many", String(others.length));
  $("#phones").textContent = p.helpers === "off" ? t("phones_off") : t(state === "none" ? NOTES[p.note] || "others_none" : state);

  const running = p.running || [], list = $("#running");
  running.slice(0, 3).forEach((d, i) => {
    let row = list.children[i];
    if (!row || row.dataset.id !== String(d.id)) {
      const fresh = make("li", {}, make("button", {}, make("span"), make("small"), make("div", { className: "bar" }, make("i"))));
      fresh.dataset.id = d.id;
      fresh.firstChild.onclick = () => ask("show", { id: d.id }).then(() => close());
      if (row) row.replaceWith(fresh); else list.append(fresh);
      row = fresh;
    }
    const known = typeof d.fraction === "number";
    row.querySelector("span").textContent = row.firstChild.title = d.title;
    row.querySelector("small").textContent = amount(d.speed || 0) + "/s";
    row.querySelector(".bar").classList.toggle("open", !known);
    row.querySelector("i").style.transform = known ? `scaleX(${Math.min(1, Math.max(0, d.fraction))})` : "";
  });
  while (list.children.length > Math.min(3, running.length)) list.lastChild.remove();
  if (running.length > 3) list.append(make("li", { className: "more" }, make("small", { textContent: t("more", String(running.length - 3)) })));
}

async function watch() {
  for (;;) {
    drawState(await ask("ping", {}, 4));
    await new Promise((f) => setTimeout(f, open ? 1000 : starting() ? 500 : 2500));
  }
}

// ---- starting PinDown, and what waited for it

const PATIENCE = 12000;                         // ms until the start is taken to have failed
let pressed = 0, resending = false;
const starting = () => !open && Date.now() - pressed < PATIENCE;

function drawStart() {
  $("#start").disabled = starting();
  $("#start").textContent = t(starting() ? "starting" : "start");
  $("#start-failed").hidden = open || !pressed || starting();
}
// The browser asks before it opens a program. The link says nothing: PinDown starts, and no more.
$("#start").onclick = () => {
  pressed = Date.now();
  drawStart();
  chrome.tabs.update(tab.id, { url: "pindown:" }).catch(() => { pressed -= PATIENCE; drawStart(); });
};

function nameOf(w) {
  if (w.more.name) return w.more.name;
  try {
    const u = new URL(w.url), last = u.pathname.split("/").pop();
    return u.searchParams.get("dn") || (u.hostname && decodeURIComponent(last || u.hostname)) || w.url;
  } catch { return w.url; }
}
async function drawWaiting() {
  if (resending) return;
  const { waiting: w } = await chrome.storage.session.get("waiting");
  $("#waiting").hidden = !open || !w || Date.now() - w.when > 6e5;       // ten minutes
  if (w) $("#waiting-name").textContent = $("#waiting-name").title = nameOf(w);
}
$("#waiting-get").onclick = async () => {
  const b = $("#waiting-get");
  resending = b.disabled = true;
  b.textContent = t("sending");
  const answer = await chrome.runtime.sendMessage({ do: "waiting" }).catch(() => null);
  b.textContent = t(answer?.take ? "sent" : answer ? "not_taken" : "open_first");
  b.classList.toggle("done", !!answer?.take);
  setTimeout(() => { resending = b.disabled = false; b.classList.remove("done"); b.textContent = t("menu"); drawWaiting(); }, 1800);
};

// ---- switches

function drawHome() {
  $("#all").checked = r.on;
  $("#site-line").hidden = !host;
  $("#site-text").textContent = t("site", host);
  $("#site").checked = allowed({ ...r, on: true }, [host]);
  $("#site").disabled = !r.on;
}
async function change(values) {
  await chrome.storage.local.set(values);
  r = await rules();
  drawHome();
  drawRules();
}
const listed = () => r.mode === "only" ? "only" : "skip";
const without = (list) => list.filter((h) => !covers([h], host));

$("#all").onchange = (e) => change({ on: e.target.checked });
$("#site").onchange = (e) => {
  const list = without(r[listed()]), put = e.target.checked === (r.mode === "only");
  change({ [listed()]: put ? [...list, host] : list });
};

// ---- rules

function drawRules() {
  $(`[name="mode"][value="${r.mode}"]`).checked = true;
  $("#sites").replaceChildren(...r[listed()].map((h) => {
    const remove = make("button", { className: "icon", title: t("remove"), ariaLabel: t("remove") });
    remove.innerHTML = '<svg viewBox="0 0 24 24"><path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/></svg>';
    remove.onclick = () => change({ [listed()]: r[listed()].filter((x) => x !== h) });
    return make("li", { className: "line" }, make("span", { textContent: h }), remove);
  }));
  $("#new").value = host && !covers(r[listed()], host) ? host : "";
  for (const b of $("#small").children) b.ariaChecked = String(+b.value === r.small);
  $("#videos").checked = r.button;
  // The button can be closed on a page. This is the way back.
  $("#video-site-line").hidden = !r.button || !covers(r.quiet, host) && !$("#video-site").checked;
  $("#video-site-text").textContent = t("videos_site", host);
  $("#video-site").checked = !covers(r.quiet, host);
}
for (const b of document.querySelectorAll('[name="mode"]')) b.onchange = () => change({ mode: b.value });
$("#add").onsubmit = (e) => {
  e.preventDefault();
  const typed = $("#new").value.trim(), h = /^[\w.*-]*\*[\w.*-]*$/.test(typed) && /\w/.test(typed) ? bare(typed) : site(/^https?:/i.test(typed) ? typed : "http://" + typed);
  if (!h) return $("#new").select();
  if (!r[listed()].includes(h)) change({ [listed()]: [...r[listed()], h] });
};
const sizes = [0, 1, 10, 100].map((n) => {
  const b = make("button", { value: n, textContent: n ? `< ${n} MB` : "", role: "radio" });
  b.onclick = () => change({ small: n });
  $("#small").append(b);
  return b;
});
$("#videos").onchange = (e) => change({ button: e.target.checked });
$("#video-site").onchange = (e) => change({ quiet: e.target.checked ? without(r.quiet) : [...r.quiet, host] });

// ---- language: "" follows PinDown

const languages = [["", ""], ["zh", "中文"], ["en", "English"]].map(([value, name]) => {
  const b = make("button", { value, textContent: name, role: "radio" });
  b.onclick = () => chrome.storage.local.set({ language: value });
  $("#language").append(b);
  return b;
});

/** Everything that is written once. What changes is written anew by itself. */
async function translate() {
  await readWords();
  const { lang, language = "" } = await chrome.storage.local.get(["lang", "language"]);
  document.documentElement.lang = lang || chrome.i18n.getUILanguage();
  for (const e of document.querySelectorAll("[data-t]")) e.textContent = t(e.dataset.t);
  for (const b of document.querySelectorAll(".back")) b.title = b.ariaLabel = t("back");
  $("#bypass").textContent = t("bypass", /Mac/.test(navigator.platform) ? "Option" : "Alt");
  $("#to-rules").title = $("#to-rules").ariaLabel = t("rules");
  $("#add button").title = $("#add button").ariaLabel = t("add");
  sizes[0].textContent = t("never");
  languages[0].textContent = t("language_app");
  for (const b of languages) b.ariaChecked = String(b.value === language);
}
chrome.storage.onChanged.addListener(async (changes, area) => {
  if (area !== "local" || !changes.words && !changes.language) return;
  await translate();
  if (!r) return;
  drawHome();
  drawRules();
  if (items.length) drawKinds();
  $("#count").textContent = items.length || t("no_files");
});

// ---- files on this page

const KINDS = ["pdf", "slides", "text", "tables", "video", "audio", "archives", "apps", "images", "other"];
const COLOURS = { pdf: "#e5484d", slides: "#e8730c", text: "#2f7be5", tables: "#259d54", video: "#a550d8", audio: "#e0457b", archives: "#8b7a55", apps: "#5b6ee1", images: "#1f9bb3", other: "#808087" };
let kind = "", sending = false;
const shown = () => items.filter((i) => !kind || i.kind === kind);

async function scan() {
  if (!host) return;
  const frames = await chrome.scripting.executeScript({ target: { tabId: tab.id, allFrames: true }, files: ["scan.js"] }).catch(() => []);
  const all = new Map();
  for (const f of frames) {
    for (const i of f.result || []) {
      if (!i.title) i.title = i.name = (fileName(tab.title || "", tab.url) || host) + "." + i.ext;      // a player in a frame without a title
      if (!all.has(i.key)) all.set(i.key, { ...i, on: i.kind !== "images" });
    }
  }
  items = [...all.values()];
  // Pictures stand last. They are chosen from the start only where there is nothing else.
  items.sort((a, b) => (a.kind === "images") - (b.kind === "images"));
  if (items.every((i) => i.kind === "images")) for (const i of items) i.on = true;
  $("#to-files").disabled = !items.length;
  $("#count").textContent = items.length || t("no_files");
}

function drawKinds() {
  const there = KINDS.filter((k) => items.some((i) => i.kind === k));
  $("#kinds").replaceChildren(...(there.length > 1 ? ["", ...there] : []).map((k) => {
    const b = make("button", { ariaPressed: String(k === kind) }, t("kind_" + (k || "all")), make("small", { textContent: items.filter((i) => !k || i.kind === k).length }));
    b.onclick = () => {
      kind = k;
      if (k && !shown().some((i) => i.on)) for (const i of shown()) i.on = true;
      drawKinds();
    };
    return b;
  }));
  $("#list").replaceChildren(...shown().map((i) => {
    const box = make("input", { type: "checkbox", className: "tick", checked: i.on });
    box.onchange = () => { i.on = box.checked; drawGet(); };
    const tag = make("b", { textContent: (i.ext || "file").slice(0, 5).toUpperCase() });
    tag.style.setProperty("--c", COLOURS[i.kind]);
    return make("li", {}, make("label", { title: i.title }, box, tag, make("span", { textContent: i.title }), make("small", { textContent: i.size ? amount(i.size) : "" })));
  }));
  $("#list").scrollTop = 0;
  drawGet();
}

function drawGet() {
  if (sending) return;
  const all = shown(), n = all.filter((i) => i.on).length, every = $("#every input");
  every.checked = n === all.length && n > 0;
  every.indeterminate = n > 0 && n < all.length;
  $("#get").disabled = !n || !open;
  $("#get").textContent = open === false ? t("open_first") : t("get", String(n));
}
$("#every input").onchange = (e) => { for (const i of shown()) i.on = e.target.checked; drawKinds(); };

$("#get").onclick = async () => {
  const some = shown().filter((i) => i.on), b = $("#get");
  sending = b.disabled = true;
  b.textContent = t("sending");
  // The background does it, because this window closes as soon as something else is clicked.
  const answer = await chrome.runtime.sendMessage({ do: "batch", tab: tab.id, referrer: tab.url, items: some.map(({ url, name, follow, media, page }) => ({ url, name, follow, media, page })) }).catch(() => null);
  const n = answer?.taken || 0;
  b.textContent = n ? t("taken", String(n)) : t(answer ? "not_taken" : "open_first");
  b.classList.toggle("done", !!n);
  setTimeout(() => { sending = false; b.classList.remove("done"); drawGet(); if (n) view("home"); }, n ? 1300 : 2500);
};

(async () => {
  await translate();
  [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  try { if (/^https?:/.test(tab.url)) host = site(tab.url); } catch { /* no address */ }
  r = await rules();
  drawHome();
  $("#count").textContent = host ? "" : t("no_files");
  watch();
  scan();
  chrome.runtime.sendMessage({ do: "aside" }).then((other) => other && view("other")).catch(() => {});
})();
