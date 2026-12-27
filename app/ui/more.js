"use strict";
/* Queues, types, settings of single sites, lists as files, and the walk through a website. All of it is behind the button "More". */
const USUAL = ["programs", "documents", "compressed", "video", "music", "models", "other"];
const typeName = (c) => USUAL.includes(c) ? t(c) : c;
const typeIcon = (c) => icon(USUAL.includes(c) ? c : "other");
const queueOf = (x) => now.queues?.find((q) => q.id === x.queue);
/* Does it wait until its queue is started? */
const heldBack = (x) => { const q = x.status === "waiting" && x.queue && !x.now && queueOf(x); return !!q && (!q.active || q.next * 1000 > Date.now()); };

/* ---------- side bar ---------- */
let navAs = "";
function buildNav() {
  const queues = now.queues || [], key = JSON.stringify([TYPES, queues.map((q) => [q.id, q.name]), lang]);
  if (key === navAs) return;
  navAs = key;
  const entry = (view, name, picture) => {
    const b = document.createElement("button");
    b.dataset.view = view; b.dataset.name = name;
    b.innerHTML = picture + "<span></span><small></small>";
    $("span", b).textContent = b.title = name;
    return b;
  };
  $("nav").replaceChildren(...NAV.map((v) => entry(v, t(v), icon(v))), document.createElement("hr"), ...TYPES.map((v) => entry(v, typeName(v), typeIcon(v))),
    ...(queues.length ? [document.createElement("hr"), ...queues.map((q) => entry("queue:" + q.id, q.name, icon("queue")))] : []));
  if (![...$$("nav button")].some((b) => b.dataset.view === view)) view = "all";
  $("#category").replaceChildren(...TYPES.map((v) => new Option(typeName(v), v)));
  fadeNav();
}
const viewName = () => $$("nav button").find((b) => b.dataset.view === view)?.dataset.name || t("all");
function drawQueue() {
  buildNav();
  const q = view.startsWith("queue:") && now.queues?.find((o) => "queue:" + o.id === view), b = $("#queue-run");
  b.hidden = !q;
  if (q) { put(b, t(q.active ? "queue_stop" : "queue_start")); b.onclick = () => api.queue_do(q.id, q.active ? "stop" : "start"); }
}
/* What follows the name of a download in a queue, or that was looked at by the virus scanner. */
const scanned = (x) => ({ scanning: t("scanning"), threat: t("scan_threat"), failed: t("scan_failed") })[x.scan] || "";
function heldNote(x) {
  const q = queueOf(x);
  return [t("in_queue", { name: q.name }), about(x.size, x.stream)];
}

/* ---------- a question with one line ---------- */
function askFor(title, value = "", hint = "") {
  const d = $("#ask"), input = $("input", d);
  put($("h2", d), title);
  put($("small", d), hint);
  input.value = value;
  d.showModal();
  input.focus();
  const dot = value.lastIndexOf(".");
  input.setSelectionRange(0, dot > 0 && value.length - dot < 8 ? dot : value.length);
  return new Promise((done) => {
    const end = (v) => { done(v); if (d.open) closeSheet(d); };
    $("form", d).onsubmit = (e) => { e.preventDefault(); end(input.value.trim() || null); };
    d.onclose = () => done(null);
  });
}
async function askLimit(now_) {
  const v = await askFor(t("limit"), now_ && now_ !== "0" ? now_ : "", t("limit_hint"));
  if (v === null) return null;
  const n = parseFloat(v.replace(",", "."));
  if (!(n > 0 && n < 9999)) { toast(t("limit_bad")); return null; }
  return String(+n.toFixed(2));
}

/* ---------- the menu of downloads ---------- */
function moreItems(all, left, top, alignRight) {
  const again = (items) => showMenu(items, left, top, alignRight), queues = now.queues || [], items = [];
  const fit = all.filter((x) => x.link && (x.status !== "finished" || !x.torrent)), waits = all.some((x) => x.status !== "finished");
  if (fit.length && (waits || queues.some((q) => q.sync === "on"))) {
    const own = new Set(all.map((x) => x.queue || "")), at = own.size === 1 ? [...own][0] : null, put_ = (q) => api.enqueue(ids(all), q);
    items.push(["queue", () => again([["", () => put_(""), { text: t("no_queue"), on: at === "" }],
      ...queues.filter((q) => waits || q.sync === "on").map((q) => ["", () => put_(q.id), { text: q.name, on: at === q.id }]), null,
      ["queue_new", async () => { const id = await newQueue(); if (id) put_(id); }]]), { value: queues.find((q) => q.id === at)?.name || "", more: true }]);
  }
  const one = all.length === 1 && all[0], finished = all.every((x) => x.status === "finished"), files = [];
  if (one && one.names.length === 1 && !(one.torrent && !finished) && !fixedPlace(one)) files.push(["rename", () => ifThere([one.id], "rename", async () => { const n = await askFor(t("rename"), one.renamed || one.title); if (n) act(api.rename(one.id, n)); })]);
  if (all.every((x) => (!x.torrent || x.status === "finished") && !fixedPlace(x))) files.push(["move_to", () => ifThere(ids(all), "move", () => act(api.move_to(ids(all))))]);
  if (finished) {
    files.push([all.length > 1 ? "copy_files" : "copy_file", () => ifThere(ids(all), "copy", async () => { const r = await api.copy_files(ids(all)); toast(r?.error ? problem(r.error) : t("file_copied")); })]);
    if (one && one.names.length === 1 && settings.windows) files.push(["open_with", () => ifThere([one.id], "open_with", () => act(api.open_with(one.id)))]);
    if (settings.scan !== "off" || settings.windows) files.push(["scan_now", () => api.scan(ids(all))]);
  }
  if (all.some((x) => x.link && !x.torrent)) files.push(["export_links", () => exportList(ids(all))]);
  if (all.length > 1 && finished && settings.windows) files.push(null, ["trash", () => act(api.trash_all(ids(all))), { danger: true }]);
  if (files.length) items.push(["file", () => again(files), { more: true }]);
  return items;
}
async function exportList(some) { const r = await api.export_list(some); if (r.error) toast(problem(r.error)); else if (r.count) toast(t("exported", { n: r.count })); }
function imported(r) {
  if (r.error) toast(problem(r.error));
  else if (r.links) { openNew(r.links.join("\n")); if (r.count > r.links.length) toast(t("links_most", { n: MOST })); }
}
$("#open-more").onclick = (e) => {
  const r = e.currentTarget.getBoundingClientRect();
  showMenu([["grab", () => openGrab()], ["queues", () => openEditor("queues", view.startsWith("queue:") ? view.slice(6) : "")], null,
    ["import_list", async () => imported(await api.import_list())], ["export_list", () => exportList(null)]], r.right, r.bottom + 4, true);
};

/* ---------- one sheet for queues, types and sites ---------- */
/* Each has a list to choose from, and the fields of the chosen one. What is changed counts at once, as in the settings. */
const CLOCK = Array.from({ length: 48 }, (_, i) => `${String(i >> 1).padStart(2, "0")}:${i % 2 ? "30" : "00"}`);
const numbers = (...all) => all.map((n) => [String(n), String(n)]);
const THEN = ["nothing", "sleep", "hibernate", "off", "force", "quit"], thenName = (v) => t({ off: "shut_down", force: "shut_down_force", quit: "quit" }[v] || v);
const EDITORS = {
  queues: {
    title: "queues", add: "queue_new", empty: "queues_none", key: "id", name: (q) => q.name,
    fields: () => [
      ["name", "text", "queue_name"], ["on", "switch", "queue_clock"], ["days", "days", "queue_days", (q) => q.on === "on"],
      ["begin", "select", "queue_begin", (q) => q.on === "on", CLOCK.map((c) => [c, c])],
      ["end", "select", "queue_end", (q) => q.on === "on" || q.sync === "on", [["", t("queue_no_end")], ...CLOCK.map((c) => [c, c])]],
      ["at_once", "select", "at_once", null, numbers(1, 2, 3, 4, 5, 8, 10)], ["tries", "select", "queue_tries", null, numbers(0, 1, 3, 5, 10, 20, 50)],
      ["sync", "switch", "queue_sync", null, null, "queue_sync_note"],
      ["every", "select", "queue_every", (q) => q.sync === "on", [["0", t("queue_once")], ...[["0.5", 30], ["1", 60], ["2", 120], ["4", 240], ["8", 480], ["12", 720]].map(([v, m]) => [v, m < 60 ? t("minutes", { n: m }) : t("hours_only", { n: m / 60 })])]],
      ["then", "select", "queue_then", null, THEN.filter((v) => settings.windows || !["hibernate", "force"].includes(v)).map((v) => [v, thenName(v)])], ["program", "program", "queue_program"]],
    make: async () => { const name = await askFor(t("queue_new"), "", t("queue_name")); return name && api.queue_put("", { name }); },
    save: (q, field) => api.queue_put(q.id, { [field]: q[field] }), remove: (q) => api.queue_do(q.id, "remove"),
    run: (q) => [t(q.active ? "queue_stop" : "queue_start"), () => api.queue_do(q.id, q.active ? "stop" : "start")],
  },
  types: {
    title: "types", add: "type_new", key: "id", name: (k) => typeName(k.id),
    fields: () => [["folder", "folder", "save_to"], ["types", "text", "type_endings", null, "pdf docx"], ["sites", "text", "type_sites", null, "example.com *.edu.cn", "type_sites_note"]],
    make: async (all) => {
      const name = await askFor(t("type_new"), "", t("queue_name"));
      if (!name || [...all, { id: "all" }, { id: "active" }, { id: "finished" }].some((k) => k.id.toLowerCase() === name.toLowerCase() || typeName(k.id) === name)) { if (name) toast(t("name_taken")); return null; }
      await api.types_set([...all, { id: name.slice(0, 30), types: "", sites: "" }]);
      return name.slice(0, 30);
    },
    save: (k, field, all) => api.types_set(all), remove: (k, all) => api.types_set(all.filter((o) => o !== k)), fixed: (k) => USUAL.includes(k.id),
  },
  sites: {
    title: "sites", add: "site_new", empty: "sites_none", key: "site", name: (s) => s.site,
    fields: () => [["site", "text", "site", null, "example.com"], ["user", "text", "user_name"], ["word", "password", "password", (s) => !!s.user, null, "password_note"],
      ["connections", "select", "connections", null, [["0", t("auto")], ...numbers(1, 2, 3, 4, 6, 8, 12, 16, 24, 32)]], ["agent", "text", "user_agent"], ["referer", "text", "referrer"]],
    make: async () => { const v = await askFor(t("site_new"), "", t("site_hint")), site = v && await api.site_put({ site: v }, null, ""); if (v && !site) toast(t("site_bad")); return site; },
    save: async (s, field) => {
      const site = await api.site_put(s, field === "word" ? s.word : null, s.was);
      if (site) { s.site = s.was = site; editing.at = site; } else toast(t("site_bad"));
    },
    remove: (s) => api.site_remove(s.was),
  },
};
let editing = { what: "", at: "", all: [] };
async function openEditor(what, at = "") {
  editing = { what, at, all: [] };
  await fillEditor();
  if (!$("#editor").open) $("#editor").showModal();
}
async function fillEditor() {
  const kind = EDITORS[editing.what], all = (await api.lists())[editing.what], d = $("#editor");
  for (const o of all) o.was = o[kind.key];
  editing.all = all;
  const one = all.find((o) => o[kind.key] === editing.at) || all[0];
  editing.at = one?.[kind.key] || "";
  put($("h2", d), t(kind.title));
  put($("#editor-add"), t(kind.add));
  $("#editor-which").hidden = !one;
  $("#editor-which").setAttribute("aria-label", t(kind.title));
  $("#editor-which").replaceChildren(...all.map((o) => new Option(kind.name(o), o[kind.key], false, o === one)));
  $("#editor-none").hidden = !!one;
  put($("#editor-none"), kind.empty ? t(kind.empty) : "");
  $("#editor-remove").hidden = !one || !!kind.fixed?.(one);
  $("#editor-run").hidden = !one || !kind.run;
  if (one && kind.run) { const [words, press] = kind.run(one); put($("#editor-run"), words); $("#editor-run").onclick = async () => { await press(); await fillEditor(); }; }
  $("#editor-fields").replaceChildren(...(one ? fieldLines(kind.fields(), one, async (field) => { await kind.save(one, field, all); await afterEdit(field); }) : []));
}
async function afterEdit(field) {
  if (editing.what === "types") TYPES = editing.all.map((k) => k.id);
  rev = 0;
  if (["on", "sync", "user", "name", "site", "word"].includes(field)) await fillEditor();
}
$("#editor-which").onchange = (e) => { editing.at = e.target.value; fillEditor(); };
$("#editor-add").onclick = async () => {
  const at = await EDITORS[editing.what].make(editing.all);
  if (at) { editing.at = at; await fillEditor(); await afterEdit(""); }
};
$("#editor-remove").onclick = async () => {
  const kind = EDITORS[editing.what], one = editing.all.find((o) => o[kind.key] === editing.at);
  await kind.remove(one, editing.all);
  editing.at = "";
  await fillEditor();
  await afterEdit("");
};
async function newQueue() { const id = await EDITORS.queues.make(); if (id) await openEditor("queues", id); return id; }

/* Lines with a field each: [key, kind, words, when, options or an example, a note]. `one` holds the values. */
function fieldLines(fields, one, changed) {
  return fields.filter(([, , , when]) => !when || when(one)).map(([key, kind, words, , more, note]) => {
    const row = document.createElement(kind === "folder" || kind === "program" || kind === "days" ? "div" : "label"), left = document.createElement("div"), name = document.createElement("span");
    row.className = "line";
    left.className = "grow";
    name.textContent = t(words);
    left.append(name);
    if (note) left.append(Object.assign(document.createElement("small"), { textContent: t(note) }));
    row.append(left);
    const set = (v) => { one[key] = v; changed(key); };
    if (kind === "switch") {
      const i = Object.assign(document.createElement("input"), { type: "checkbox", checked: one[key] === "on" });
      i.setAttribute("role", "switch");
      i.onchange = () => set(i.checked ? "on" : "off");
      row.append(i);
    } else if (kind === "select") {
      const s = document.createElement("select"), at = String(one[key]);
      s.append(...[...more, ...(more.some(([v]) => v === at) ? [] : [[at, at]])].map(([v, w]) => new Option(w, v, false, v === at)));
      s.onchange = () => set(s.value);
      row.append(s);
    } else if (kind === "days") {
      const box = document.createElement("div");
      box.className = "days";
      for (let d = 1; d < 8; d++) {
        const b = document.createElement("button"), day = new Date(2026, 5, d);           // the first of June 2026 is a Monday
        b.textContent = day.toLocaleDateString(lang === "zh" ? "zh-CN" : "en-US", { weekday: "narrow" });
        b.title = day.toLocaleDateString(lang === "zh" ? "zh-CN" : "en-US", { weekday: "long" });
        b.setAttribute("aria-label", b.title);
        b.setAttribute("aria-pressed", one[key].includes(d));
        b.onclick = () => { const on = !one[key].includes(d); b.setAttribute("aria-pressed", on); set([1, 2, 3, 4, 5, 6, 7].filter((n) => n === d ? on : one[key].includes(n)).join("")); };
        box.append(b);
      }
      row.append(box);
    } else if (kind === "folder" || kind === "program") {
      const small = document.createElement("small"), b = document.createElement("button"), show = () => { small.textContent = one[key] || (kind === "program" ? "" : settings.folder); b.textContent = t(one[key] && kind === "program" ? "clear" : kind === "program" ? "choose" : "change"); };
      b.className = "text"; b.type = "button";
      b.onclick = async () => {
        const p = kind === "program" ? one[key] ? "" : await api.pick_file("program") : await api.pick_folder(one[key]);
        if (p === null || p === undefined) return;
        set(p); show();
      };
      show();
      left.append(small); row.append(b);
    } else {
      const i = Object.assign(document.createElement("input"), { type: kind, value: one[key] || "", placeholder: kind === "password" && one.password ? "••••••••" : more || "", autocomplete: "off", spellcheck: false });
      i.className = "field";
      i.onchange = () => set(i.value.trim());
      i.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); i.blur(); } };
      row.append(i);
    }
    return row;
  });
}

/* ---------- the page "Advanced" of the settings ---------- */
const SCANS = ["off", "defender", "own"];
let defender = false;
async function drawAdvanced() {
  ({ defender } = await api.lists());
  $("#connections").value = settings.connections;
  $("#again").value = settings.again;
  $("#server-time").checked = settings.server_time === "on";
  const [most, hours] = settings.allowance.split("/");
  $("#allowance-most").value = most === "0" ? "" : most;
  $("#allowance-hours").value = hours || "24";
  $("#alert-sound").replaceChildren(new Option(t("off"), "off"), new Option(t("sound_system"), "system"), ...(/^(off|system)$/.test(settings.sound) ? [] : [new Option(settings.sound.split(/[\\/]/).pop(), settings.sound)]), new Option(t("choose_file"), "?"));
  $("#alert-sound").value = settings.sound;
  $("#scan").replaceChildren(...SCANS.filter((v) => v !== "defender" || defender || settings.scan === v).map((v) => new Option(t(v === "off" ? "off" : "scan_" + v), v)));
  $("#scan").value = settings.scan;
  $("#scan-own").hidden = settings.scan !== "own";
  put($("#scan-program"), settings.scan_program);
  $("#scan-arguments").value = settings.scan_arguments;
  $("#proxy-without").value = settings.proxy_without;
  $("#browser-leave").value = settings.browser_leave;
}
const store = (key, value) => { settings[key] = value; return api.set(key, value); };
$("#connections").onchange = (e) => store("connections", e.target.value);
$("#again").onchange = (e) => store("again", e.target.value);
$("#server-time").onchange = (e) => store("server_time", e.target.checked ? "on" : "off");
$("#allowance-most").onchange = $("#allowance-hours").onchange = () => {
  const n = Math.min(Math.round(+$("#allowance-most").value || 0), 9999999);
  $("#allowance-most").value = n > 0 ? n : "";
  store("allowance", n > 0 ? `${n}/${$("#allowance-hours").value}` : "0");
};
$("#alert-sound").onchange = async (e) => {
  let v = e.target.value;
  if (v === "?") v = await api.pick_file("sound") || settings.sound;
  await store("sound", v);
  drawAdvanced();
  api.try_sound();
};
$("#scan").onchange = async (e) => {
  await store("scan", e.target.value);
  if (settings.scan === "own" && !settings.scan_program) $("#scan-pick").click();
  drawAdvanced();
};
$("#scan-pick").onclick = async () => { const p = await api.pick_file("program"); if (p) { await store("scan_program", p); drawAdvanced(); } };
$("#scan-arguments").onchange = (e) => store("scan_arguments", e.target.value.trim() || "[File]");
$("#proxy-without").onchange = (e) => store("proxy_without", e.target.value.trim());
$("#browser-leave").onchange = (e) => store("browser_leave", e.target.value.trim());
/* The public trackers. */
let listed = { list: [] };
async function drawTrackers(text) {
  listed = await api.trackers(text ?? null);
  settings.trackers_own = listed.own ? listed.list.join("\n") : "";
  $("#trackers-on").checked = settings.trackers === "on";
  $("#trackers-rest").hidden = $("#trackers-usual").hidden = settings.trackers !== "on";
  $("#trackers-list").value = listed.list.join("\n");
  $("#trackers-update").checked = settings.trackers_update === "on" && !listed.own;
  $("#trackers-update").disabled = listed.own;
  $("#trackers-usual").disabled = !listed.own;
  put($("#trackers-from"), t(listed.own ? "trackers_own_note" : "trackers_update_note"));
}
$("#edit-trackers").onclick = async () => { await drawTrackers(); $("#trackers").showModal(); };
$("#trackers-on").onchange = async (e) => { await store("trackers", e.target.checked ? "on" : "off"); drawTrackers(); };
$("#trackers-update").onchange = async (e) => { await store("trackers_update", e.target.checked ? "on" : "off"); drawTrackers(); };
$("#trackers-list").onchange = (e) => drawTrackers(e.target.value);
$("#trackers-usual").onclick = () => drawTrackers("");
$("#edit-types").onclick = () => openEditor("types");
$("#edit-sites").onclick = () => openEditor("sites");

/* ---------- in the sheet of a new download ---------- */
const startQueue = () => $("#start").value.startsWith("queue:") ? $("#start").value.slice(6) : "";
function offerQueues() {
  for (const o of $$("#start option[data-queue]")) o.remove();
  $("#start").append(...(now.queues || []).map((q) => { const o = new Option(t("in_queue", { name: q.name }), "queue:" + q.id); o.dataset.queue = ""; return o; }));
}
/* The site wants a name and a password. */
function drawSignIn() {
  const wanted = check.state === "bad" && ["password_missing", "password_wrong"].includes(check.error?.key);
  $("#sign-in").hidden = !wanted;
  if (wanted && check.error.key === "password_missing") put($("#verdict span"), t("sign_in_note"));
  $("#zip-line").hidden = !(check.state === "ok" && check.zip);
}
$("#sign-in").onsubmit = async (e) => {
  e.preventDefault();
  const link = check.link, [name, word, keep] = $$("input", $("#sign-in"));
  if (!name.value) { name.focus(); return; }
  await api.sign_in(link, name.value, word.value, keep.checked);
  word.value = "";
  check = { link: "" };
  inspect(link);
};
$("#zip-show").onclick = async () => {
  const b = $("#zip-show"), link = check.link;
  b.disabled = true;
  const r = await api.zip_contents(link);
  b.disabled = false;
  if (r.error) { toast(problem(r.error)); return; }
  put($("#zip h2"), check.title || "");
  put($("#zip-note"), t("files", { n: r.count }) + comma() + size(r.size) + (r.locked ? comma() + t("zip_locked") : ""));
  $("#zip ul").replaceChildren(...r.files.map((f) => { const li = document.createElement("li"), a = document.createElement("span"), s = document.createElement("small"); a.textContent = f.name; s.textContent = size(f.size); li.append(a, s); return li; }));
  $("#zip").showModal();
};
/* file[001-100].zip stands for a hundred links, as in links.expand. */
function expand(link) {
  let out = [link];
  for (;;) {
    const m = /\[(?:(\d{1,9})-(\d{1,9})|([a-z])-([a-z])|([A-Z])-([A-Z]))(?::(\d{1,4}))?\]/.exec(out[0]);
    if (!m || /^[a-z][a-z0-9+.-]*:\/\/$/i.test(out[0].slice(0, m.index))) return out;
    const step = Math.max(+(m[7] || 1), 1), a = m[1] ? +m[1] : (m[3] || m[5]).charCodeAt(), b = m[1] ? +m[2] : (m[4] || m[6]).charCodeAt(), words = [];
    for (let v = a; (a <= b ? v <= b : v >= b) && words.length <= MOST; v += a <= b ? step : -step) words.push(m[1] ? m[1][0] === "0" ? String(v).padStart(m[1].length, "0") : String(v) : String.fromCharCode(v));
    out = out.flatMap((x) => words.map((w) => x.replace(m[0], () => w))).slice(0, MOST + 1);
  }
}

/* ---------- a walk through a website ---------- */
let visit = { files: [], off: new Set(), timer: 0, on: false, project: {} };
const FILTERS = ["", "pictures", "documents", "compressed", "programs", "video", "music"];
const GRAB = () => [
  ["levels", "select", "grab_levels", null, [["0", t("grab_page_only")], ...numbers(1, 2, 3, 4, 5, 8, 12, 20)], "grab_levels_note"],
  ["filter", "select", "type", null, [...FILTERS.map((v) => [v, t(v || "grab_every_type")]), ["own", t("grab_own_types")]]],
  ["types", "text", "type_endings", (p) => p.filter === "own", "pdf pptx"]];
const GRAB_MORE = () => [
  ["outside", "select", "grab_outside", null, numbers(0, 1, 2)], ["below", "switch", "grab_below"], ["above", "switch", "grab_above"], ["same_site", "switch", "grab_same_site"],
  ["names", "text", "grab_names", null, "*lecture*"], ["without", "text", "grab_without", null, "*thumb* *.gif"],
  ["pages_only", "text", "grab_pages_only", null, "example.com/course/*"], ["pages_without", "text", "grab_pages_without", null, "*/forum/*"],
  ["smallest", "text", "grab_smallest", null, "0.1"], ["largest", "text", "grab_largest", null, "500"]];
const GRAB_TO = () => [
  ["copy", "switch", "grab_copy", null, null, "grab_copy_note"], ["tree", "switch", "grab_tree", (p) => p.copy !== "on"], ["folder", "folder", "save_to"],
  ...(now.queues?.length ? [["queue", "select", "queue", null, [["", t("no_queue")], ...now.queues.map((q) => [q.id, q.name])]]] : [])];
const EMPTY = { name: "", start: "", levels: "1", outside: "0", above: "off", below: "on", same_site: "off", filter: "", types: "", names: "", without: "", smallest: "", largest: "", pages_only: "", pages_without: "", copy: "off", tree: "off", folder: "", queue: "" };
/* As grab.py wants it: the kind of files is only a short way to say which endings. */
const project = () => { const { filter, ...p } = { ...visit.project, start: $("#grab-start").value.trim() }; return { ...p, types: filter === "own" ? p.types : filter }; };
function useProject(p) {
  visit.project = { ...EMPTY, ...p };
  visit.project.filter = FILTERS.includes(visit.project.types) ? visit.project.types : "own";
  $("#grab-start").value = visit.project.start;
  drawGrabOptions();
}
function drawGrabOptions() {
  const redraw = (key) => {
    if (key === "copy" && !visit.on) clearWalk();          // the pages themselves are only kept when that was wanted before
    if (["filter", "copy"].includes(key)) drawGrabOptions();
    drawGrab();
  };
  $("#grab-options").replaceChildren(...fieldLines(GRAB(), visit.project, redraw));
  $("#grab-more-options").replaceChildren(...fieldLines(GRAB_MORE(), visit.project, redraw));
  $("#grab-to").replaceChildren(...fieldLines(GRAB_TO(), visit.project, redraw));
}
function openGrab(start = "") {
  if (!$("#grab").open) {
    if (!visit.on) { clearWalk(); useProject({ start }); }
    $("#grab").showModal();
  } else if (start) useProject({ start });
  drawGrab();
  if (start) $("#grab-form").requestSubmit(); else $("#grab-start").focus();
}
window.openGrab = openGrab;
function clearWalk() { visit.files = []; visit.off = new Set(); visit.state = null; $("#grab-found ul").replaceChildren(); }
$("#grab-form").onsubmit = async (e) => {
  e.preventDefault();
  if (visit.on) { api.grab_stop(); return; }
  if (!$("#grab-start").value.trim()) { $("#grab-start").focus(); return; }
  clearWalk();
  const r = await api.grab_start(project());
  if (r.error) { toast(problem(r.error)); return; }
  visit.on = true;
  followGrab();
};
async function followGrab() {
  const s = await api.grab_state(visit.files.length);
  if (!s) { visit.on = false; return; }
  visit.state = s;
  visit.files = s.done ? s.files : [...visit.files, ...s.files];
  const over = s.done && visit.on;
  if (over) visit.on = false;
  drawGrab();
  if (over) $("#grab-note").scrollIntoView({ block: "start", behavior: calm.matches ? "auto" : "smooth" });
  if (!s.done || s.saver && !s.saver.done) { clearTimeout(visit.timer); visit.timer = setTimeout(followGrab, 500); }
}
function drawGrab() {
  const s = visit.state, all = visit.files, on = all.filter((f) => !visit.off.has(f.url)), copy = visit.project.copy === "on", saver = s?.saver;
  put($("#grab-go"), t(visit.on ? "stop" : "grab_search"));
  $("#grab-options").parentElement.classList.toggle("off", visit.on);
  $("#grab-note").hidden = !s;
  $("#grab-note .mark").dataset.state = visit.on || saver && !saver.done ? "busy" : s?.error || saver?.error ? "bad" : "ok";
  put($("#grab-note span"), !s ? "" : s.error ? problem(s.error) : saver ? saver.error ? problem(saver.error) : saver.done ? t("grab_saved") : t("grab_saving", { a: s.saved || 0, b: s.count })
    : t("grab_state", { pages: s.pages, files: s.count }) + (s.failed ? comma() + t("grab_failed", { n: s.failed }) : ""));
  $("#grab-open").hidden = !(saver?.done && saver.page);
  $("#grab-found").hidden = !all.length || copy;
  const list = $("#grab-found ul"), most = Math.min(all.length, 2000);
  if (visit.on || list.children.length <= most) for (let i = 0; i < most; i++) {
    const f = all[i];
    let li = list.children[i];
    if (li?.dataset.url === f.url) { put($("small", li), f.size > 0 ? size(f.size) : ""); continue; }
    li = document.createElement("li");
    li.dataset.url = f.url;
    li.innerHTML = '<label><input type="checkbox"><span></span><small></small></label>';
    $("input", li).checked = !visit.off.has(f.url);
    $("span", li).textContent = decode(f.name); li.title = f.url;
    $("small", li).textContent = f.size > 0 ? size(f.size) : "";
    if (list.children[i]) list.children[i].replaceWith(li); else list.append(li);
  }
  while (list.children.length > most) list.lastChild.remove();
  put($("#grab-picked"), t("grab_picked", { n: on.length, all: all.length }));
  put($("#grab-all"), t(on.length === all.length ? "none" : "select_all"));
  put($("#grab-take"), t(copy ? "grab_keep" : "download"));
  $("#grab-take").disabled = visit.on || saver && !saver.done || !(copy ? s?.pages : on.length);
}
const decode = (name) => { try { return decodeURIComponent(name); } catch { return name; } };
$("#grab-found ul").onchange = (e) => { const url = e.target.closest("li").dataset.url; if (e.target.checked) visit.off.delete(url); else visit.off.add(url); drawGrab(); };
$("#grab-all").onclick = () => { visit.off = visit.files.some((f) => visit.off.has(f.url)) ? new Set() : new Set(visit.files.map((f) => f.url)); for (const li of $$("#grab-found li")) $("input", li).checked = !visit.off.has(li.dataset.url); drawGrab(); };
$("#grab-take").onclick = async () => {
  if (visit.project.copy === "on") { await api.grab_keep(project()); followGrab(); return; }
  const n = await api.grab_take(visit.files.filter((f) => !visit.off.has(f.url)).map((f) => f.url), project());
  toast(t("grab_taken", { n }));
  closeSheet($("#grab"));
};
$("#grab-open").onclick = () => api.grab_open();
$("#grab-more").onclick = () => { const box = $("#grab-more-options"); box.hidden = !box.hidden; put($("#grab-more"), t(box.hidden ? "more_options" : "fewer_options")); };
$("#grab-projects").onclick = async (e) => {
  const r = e.currentTarget.getBoundingClientRect(), { grabs } = await api.lists(), at = grabs.find((p) => p.name === visit.project.name);
  showMenu([...grabs.map((p) => ["", () => { if (!visit.on) { clearWalk(); useProject(p); drawGrab(); } }, { text: p.name, on: p === at }]), ...(grabs.length ? [null] : []),
    ["grab_save", async () => { const name = await askFor(t("grab_save"), visit.project.name || $("#grab-start").value.replace(/^https?:\/\/(www\.)?/, "").split("/")[0], t("grab_save_note")); if (name) { visit.project.name = name; await api.grab_put(project()); toast(t("grab_kept")); } }],
    ...(at ? [["grab_remove", () => { api.grab_remove(at.name); visit.project.name = ""; }, { danger: true }]] : [])], r.right, r.bottom + 4, true);
};
