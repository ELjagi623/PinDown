"use strict";
const NAV = ["all", "active", "finished"];
let TYPES = [];                                         // the user may add some, see more.js
let settings, tasks = [], live = {}, rev = 0, view = "all", offer = null, now = { devices: [], note: "searching" };
const icon = (name) => `<svg><use href="#i-${name}"/></svg>`;
const tone = (n) => `var(--d${n < 6 ? n : 1 + (n - 1) % 5})`;                // the colour of a device
const called = (d) => d.name || t(d.kind === "pc" ? "computer" : "phone");
const byId = (id) => tasks.find((x) => x.id === id);

/* ---------- dial: 270 degrees, one piece per device ---------- */
const R = 108, CX = 150, CY = 142, ARC = 1.5 * Math.PI * R;
const LEVELS = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000];   // MB/s at the end of the scale
const dial = { max: 10, shown: 10, roomySince: 0, parts: new Map(), frame: 0, before: 0 };
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const point = (f, r) => { const a = (135 + 270 * f) * Math.PI / 180; return [CX + r * Math.cos(a), CY + r * Math.sin(a)]; };

function drawScale() {
  $("#scale").innerHTML = [0, 1, 2, 3, 4, 5].map((i) => {
    const [x, y] = point(i / 5, R + 27);
    return `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}">${+(dial.max * i / 5).toFixed(1)}</text>`;
  }).join("");
}
const TRACK = (() => { const [a, b] = point(0, R), [c, d] = point(1, R); return `M${a} ${b}A${R} ${R} 0 1 1 ${c} ${d}`; })();
function drawDial() {
  let all = 0;
  for (const p of dial.parts.values()) {
    all += p.now;
    const f = Math.min(all / dial.shown, 1);
    p.arc.style.strokeDasharray = `${f * ARC} 2000`;
    p.arc.style.opacity = f < 0.004 || p.now < 0.02 ? 0 : 1;
  }
  $("#needle").setAttribute("transform", `rotate(${-135 + 270 * Math.min(all / dial.shown, 1)} ${CX} ${CY})`);
  put($("#speed"), all >= 99.95 ? all.toFixed(0) : all.toFixed(1));
  $("#speed").classList.toggle("long", all >= 9.95);          // leaves room for the needle
}
function step(at) {
  const k = calm.matches ? 1 : 1 - Math.exp(-Math.min(at - dial.before, 100) / 320);
  dial.before = at;
  let moving = false;
  for (const p of dial.parts.values()) {
    const gap = p.goal - p.now;
    if (Math.abs(gap) > 0.004) { p.now += gap * k; moving = true; } else p.now = p.goal;
  }
  const zoom = Math.log(dial.max / dial.shown);
  if (Math.abs(zoom) > 0.002) { dial.shown *= Math.exp(zoom * k); moving = true; } else dial.shown = dial.max;
  drawDial();
  dial.frame = moving ? requestAnimationFrame(step) : 0;
}
/* The scale grows at once when the speed needs it, and shrinks only after 8 steady seconds. */
function setDial(devices, fitNow) {
  for (const p of dial.parts.values()) p.goal = 0;
  for (const d of devices) {
    let p = dial.parts.get(d.id);
    if (!p) {
      p = { now: 0, arc: document.createElementNS("http://www.w3.org/2000/svg", "path") };
      p.arc.setAttribute("class", "arc");
      p.arc.setAttribute("d", TRACK);
      p.color = d.color;
      dial.parts = new Map([...dial.parts, [d.id, p]].sort((a, b) => a[1].color - b[1].color));      // as in the list below
      $("#arcs").replaceChildren(...[...dial.parts.values()].map((o) => o.arc).reverse());           // the first lies on top, so its round end covers the next
    }
    p.arc.style.stroke = tone(d.color);
    p.goal = d.speed / 1e6;
  }
  const speed = devices.reduce((n, d) => n + d.speed / 1e6, 0), at = performance.now(), fit = (room) => LEVELS.find((m) => speed <= m * room) || LEVELS.at(-1);
  let max = dial.max;
  if (fitNow || fit(0.92) > max) max = fit(0.92);
  else if (fit(0.75) < max && speed > 0.05) {
    dial.roomySince ||= at;
    if (at - dial.roomySince > 8000) max = fit(0.75);
  } else dial.roomySince = 0;
  if (max !== dial.max) { dial.max = max; dial.roomySince = 0; drawScale(); }
  $("#dial").classList.toggle("still", speed < 0.005);
  if (!dial.frame) { dial.before = at; dial.frame = requestAnimationFrame(step); }
}

/* While nothing is on its way there is nothing to measure: the dial makes room for the devices. */
let tested = null, loaded = -9e9;
function drawSpeed() {
  const s = now.test, own = Object.keys(live).length > 0, running = own || !!now.steam?.active || !!now.source?.active, others = now.devices.length > 1;
  if (running || tasks.some((x) => x.status === "waiting" && !planned(x))) loaded = performance.now();
  let status = "", lines;
  if (s?.stage === "testing") {
    tested = null;
    setDial(now.devices);
    status = t(s.step === "together" ? "test_together" : "test_alone");
    lines = now.devices.map((d) => [d.id, d.color, called(d), d.state === "helping" ? rate(d.speed) : t("standby")]);
  } else if (tested && !running) {
    const { alone, pc, phone } = tested, x = (pc + phone) / Math.max(alone, 1);
    setDial(now.devices.map((d) => ({ ...d, speed: tested.devices[d.id] || 0 })), true);
    status = x >= 1.15 ? t("faster", { x: x > 20 ? "20+" : x.toFixed(1) }) : t("no_gain");
    lines = [["pc", 0, t("test_alone"), rate(alone)], ["together", 1, t("together"), rate(pc + phone)]];
  } else {
    tested = null;
    setDial(now.devices);
    if (now.empty * 1000 > Date.now()) status = t("allowance_used", { t: when(now.empty) });
    if (running && settings.limit !== "0") status = t("limited", { v: settings.limit });
    if (own && others && ["no_gain", "no_ranges", "needs_login", "torrent_alone", "ftp_alone"].includes(now.note)) status = t(now.note);
    const holder = Object.values(live).flatMap((l) => l.near || [])[0];         // a paired computer has the file
    if (holder && !status) status = t("near_from", { name: holder });
    lines = now.devices.map((d) => [d.id, d.color, called(d), d.state === "helping" ? rate(d.speed) : t(d.state === "ready" ? "phone_ready" : "standby")]);
    const away = now.absent || [];                      // added, but not here: the user should not have to wonder
    lines.push(...away.slice(0, Math.max(1, 5 - lines.length)).map((d) => [d.id, -1, called(d), t(d.note)]));
    if (!others && settings.helpers !== "off") {
      const short = /^(phone_|peer_a|peer_off|adb_|searching)/.test(now.note);      // the others are whole sentences
      if (!away.length && short && !["phone_none", "adb_missing", "searching"].includes(now.note)) lines.push(["none", -1, t("other_devices"), t(now.note)]);
      if (!short && own) status = t(now.note);
    }
  }
  const helped = now.serving?.[0];                          // another computer downloads through this one
  if (helped && !running && !status) status = t("serving", { name: helped.name }) + "  " + rate(now.serving.reduce((n, d) => n + d.speed, 0));
  put($("#status"), status);
  drawDevices(lines);
  drawAlone();
  const measured = s?.stage === "testing" || tested, idle = !measured && performance.now() - loaded > 3000;       // not between two files
  $(".speed").classList.toggle("idle", idle);
  $(".speed .head").hidden = !measured && !idle;
  put($(".speed .head b"), t(measured ? "speed_test" : "devices"));
  $("#test").hidden = !measured && !others;
  put($("#test"), t(s?.stage === "testing" ? "stop" : tested ? "done" : "speed_test"));
}
$(".gauge").ontransitionend = () => fadeNav();
/* The side bar fades out where more entries follow below. */
function fadeNav() { const n = $("nav"); n.classList.toggle("more", n.scrollHeight - n.scrollTop - n.clientHeight > 6); }
$("nav").onscroll = fadeNav;
addEventListener("resize", fadeNav);
function drawDevices(lines) {
  const box = $("#devices");
  lines.forEach(([id, color, name, value], i) => {
    let row = box.children[i];
    if (!row) { row = document.createElement("div"); row.innerHTML = "<dt><i></i><span></span></dt><dd></dd>"; box.append(row); }
    if (row.dataset.id !== id) { row.dataset.id = id; $("i", row).innerHTML = icon(/^(pc$|lan:)/.test(id) ? "computer" : id.startsWith("nic:") ? "network" : "phone"); }
    $("i", row).style.setProperty("--tone", color < 0 ? "var(--track)" : tone(color));
    $("i", row).classList.toggle("off", color < 0);
    put($("span", row), name);
    row.title = `${name}  ${value}`;
    put($("dd", row), value);
    $("dd", row).classList.toggle("word", !/\d/.test(value));
    if (id === "none" || value === t("network_confirm")) { row.tabIndex = 0; row.setAttribute("role", "button"); } else { row.removeAttribute("tabindex"); row.removeAttribute("role"); }
  });
  while (box.children.length > lines.length) box.lastChild.remove();
  fadeNav();
  box.classList.toggle("many", lines.length > 4);
}

/* ---------- list ---------- */
const shownIn = {
  all: () => true, active: (x) => x.status !== "finished", finished: (x) => x.status === "finished",
};
const matches = (x, v) => (shownIn[v] || ((y) => v.startsWith("queue:") ? "queue:" + y.queue === v : y.category === v))(x);
const visible = () => {
  const q = $("#search").value.trim().toLowerCase();
  return tasks.filter((x) => matches(x, view) && (!q || (x.title + "\n" + x.note).toLowerCase().includes(q)));
};
function when(seconds) {
  const d = new Date(seconds * 1000), today = new Date(), day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate());
  const ago = Math.round((day(today) - day(d)) / 864e5), loc = lang === "zh" ? "zh-CN" : "en-US";
  if (ago < 2 && ago > -2) return `${t(["tomorrow", "today", "yesterday"][ago + 1])} ${d.toLocaleTimeString(loc, { hour: "2-digit", minute: "2-digit", hour12: false })}`;
  return d.toLocaleDateString(loc, { month: "short", day: "numeric", ...(d.getFullYear() !== today.getFullYear() && { year: "numeric" }) });
}
/* In the order in which they begin, then what is finished, the latest first. */
const inOrder = (all) => [...all.filter((x) => x.status !== "finished").reverse(), ...all.filter((x) => x.status === "finished").sort((a, b) => b.ended - a.ended)];
const brief = (e) => t(text[lang][e.key + "_short"] ? e.key + "_short" : e.key, e.values);      // next to other words
const planned = (x) => x.status === "waiting" && (x.start * 1000 > Date.now() || heldBack(x));       // it waits for the time that was set, or for its queue
const stopped = (x) => ["paused", "error"].includes(x.status);
const saved = (x) => x.status === "finished" && x.saved ? t("saved", { t: gained(x.saved) }) : "";
/** One line; a sentence loses its full stop when something follows. */
const line = (x, ...more) => [...describe(x), ...more].filter(Boolean).map((t, i, all) => i < all.length - 1 ? t.replace(/[。.]$/, "") : t).join("  ·  ");

function describe(x) {
  const l = live[x.id], total = l?.size || x.size, part = total ? t("of", { a: size(l?.done ?? x.done), b: about(total, x.stream) }) : size(l?.done ?? x.done);
  if (x.status === "finished") return [differs(x), size(x.size), when(x.ended), atPlace(x), x.source ? t("from_device", { name: x.source }) : x.unpacked === "" ? t("unpack_failed") : x.missing ? t("parts_missing", { n: x.missing }) : "", x.unsaved ? t(x.unsaved === "partly" ? "subs_partly" : "subs_failed") : "", scanned(x), x.note];
  if (x.status === "error") return [problem(x.error)];
  if (x.status === "paused") return [t("paused"), part];
  if (heldBack(x)) return heldNote(x);
  if (planned(x)) return [t("scheduled"), when(x.start), about(x.size, x.stream)];
  if (x.status === "waiting" || !l) return [t("waiting"), about(x.size, x.stream)];
  if (l.retry && l.stage === "reading") return [brief(l.retry), l.done ? part : ""];
  if (l.stage === "reading") return [t("reading")];
  if (l.stage === "checking" && l.hashed != null) return [t("checking"), Math.floor(l.hashed * 100) + "%"];
  if (l.stage !== "downloading") return [t(l.stage), part];
  if (l.retry) return [brief(l.retry), part];
  if (l.recorded != null) return [t("recording", { t: time(l.recorded, true) }), size(l.done), rate(l.pc)];
  return [l.play ? t("play_preparing") : "", part, rate(l.pc + l.phone), x.limit !== "0" ? t("limited", { v: x.limit }) : "", l.peers != null ? t("torrent_peers", { n: l.peers }) : "", l.left && l.took > 5 ? t("left", { t: time(l.left) }) : ""];
}
/* A download from a netdisk that has stopped for want of the user: the words of the button that helps, see pan.js. */
const panFix = (x) => x.status === "error" && x.link?.startsWith("netdisk://") ? { pan_login: "sign_in", pan_verify: "pan_verify_do" }[x.error?.key] : undefined;
const panMend = (x) => panSignIn(x.link.slice("netdisk://".length).split("/")[0], x.error.key === "pan_verify");
const rows = new Map();
function makeRow(x) {
  const li = document.createElement("li");
  li.tabIndex = -1;
  li.dataset.id = x.id;
  li.innerHTML = `<span class="tile" title="${t("select")}">${typeIcon(x.category)}<i></i></span><div class="grow"><p class="title"></p>
    <div class="bar"><i></i></div><p class="meta"></p></div><b class="percent"></b>
    <button class="text fix" hidden></button><button class="icon main"></button><button class="icon more">${icon("more")}</button>`;
  return li;
}
function updateRow(x) {
  const li = rows.get(x.id), l = live[x.id], done = l?.done ?? x.done, total = l?.size || x.size;
  if (!li) return;
  const f = total ? Math.min(done / total, 1) : 0, action = x.status === "finished" ? "folder" : ["paused", "error"].includes(x.status) || planned(x) ? "play" : "pause";
  li.dataset.status = x.status;
  li.dataset.check = x.check || "";
  put($(".title", li), x.title);
  $(".title", li).title = x.title;
  put($(".meta", li), line(x, saved(x)));
  $(".bar i", li).style.transform = `translateX(${(f - 1) * 100}%)`;
  put($(".percent", li), x.status === "finished" || !total ? "" : Math.floor(f * 100) + "%");
  const fix = $(".fix", li), words = panFix(x);
  fix.hidden = !words;
  if (words) put(fix, t(words));
  const button = $(".main", li);
  if (button.dataset.action !== action) {
    button.dataset.action = action;
    button.innerHTML = icon(action);
  }
  button.title = t({ folder: "show_folder", play: planned(x) ? "start_now" : "resume", pause: l?.recorded != null ? "record_stop" : "pause" }[action]);
  button.setAttribute("aria-label", button.title);
  $(".more", li).setAttribute("aria-label", t("more"));
}
function drawList() {
  if (held) return;                                      // when it is put down
  drawQueue();
  const show = visible(), list = $("#list"), fresh = rows.size > 0, focus = list.contains(document.activeElement) && document.activeElement;
  const keep = new Set(show.map((x) => x.id));
  for (const [id, li] of rows) if (!keep.has(id)) { li.remove(); rows.delete(id); }
  show.forEach((x, i) => {
    let li = rows.get(x.id);
    if (!li) { rows.set(x.id, li = makeRow(x)); if (fresh && Date.now() / 1000 - x.added < 2) li.classList.add("fresh"); }
    if (list.children[i] !== li) list.insertBefore(li, list.children[i] || null);
    updateRow(x);
  });
  if (focus && focus.isConnected && document.activeElement !== focus) focus.focus({ preventScroll: true });       // its row has moved
  for (const id of picked) if (!keep.has(id)) picked.delete(id);
  if (!picked.size) picking = false;
  if (keep.has(coming)) { choose(coming); bringIn(coming); coming = null; }
  mark();
  $("#empty").hidden = show.length > 0;
  $("#empty").classList.toggle("first", !tasks.length);
  put($("#empty p"), t(tasks.length ? "nothing_here" : "empty"));
  for (const b of $$("nav button[data-view]")) {
    const n = tasks.filter((x) => matches(x, b.dataset.view)).length;
    put($("small", b), n ? String(n) : "");
    b.setAttribute("aria-current", b.dataset.view === view);
  }
  $("#clear").hidden = view !== "finished" || !show.length;
  const moving = tasks.some((x) => ["waiting", "running"].includes(x.status) && !planned(x));
  $("#all-toggle").hidden = view === "finished" || !(moving || tasks.some(stopped)) || tasks.filter((x) => x.status !== "finished").length < 2;
  $("#all-toggle").dataset.action = moving ? "pause" : "resume";
  put($("#all-toggle"), t(moving ? "pause_all" : "resume_all"));
}
/* The Tab key stops at one row and its buttons, the chosen one or the first; the arrow keys go to the others. */
function mark() {
  const one = rows.has(chosen) ? chosen : $("#list li")?.dataset.id;
  for (const [key, li] of rows) {
    li.setAttribute("aria-selected", picked.has(key));
    li.tabIndex = key === one ? 0 : -1;
    for (const b of $$("button", li)) b.tabIndex = li.tabIndex;
  }
  const all = pickedTasks(), can = resumable(all);
  $("#list").classList.toggle("many", several());
  $("header").classList.toggle("many", several());
  put($("#heading"), several() ? t("chosen", { n: all.length }) : viewName());
  $("#pick-resume").hidden = !can.length;
  put($("#pick-resume"), t(can.length && planned(can[0]) ? "start_now" : "resume"));
  $("#pick-pause").hidden = !all.some(pausable);
}

/* ---------- which ones are chosen ---------- */
/* `chosen` has the keyboard, `picked` are all that are marked; with Shift everything from `anchor` on. `picking`: the marks
   were set at the left edge of the rows, so they are shown for a single one as well. */
let chosen = null, picked = new Set(), anchor = null, picking = false, coming = null;     // coming: to be chosen as soon as it is in the list
const several = () => picking || picked.size > 1;
const pickedTasks = () => visible().filter((x) => picked.has(x.id));
const pausable = (x) => ["waiting", "running"].includes(x.status);
/* What was planned for later only begins now when nothing else is meant. */
const resumable = (all) => all.some(stopped) ? all.filter(stopped) : all.filter(planned);
const ids = (all) => all.map((x) => x.id);
function choose(id, focus) {
  chosen = anchor = id;
  picked = new Set(id ? [id] : []);
  picking = false;
  mark();
  if (focus) goTo(id);
}
function bringIn(id) {
  const li = rows.get(id), box = $(".list");
  if (li) box.scrollTop = Math.min(li.offsetTop - 8, Math.max(box.scrollTop, li.offsetTop + li.offsetHeight + 8 - box.clientHeight));
}
function goTo(id) { chosen = id; mark(); rows.get(id)?.focus({ preventScroll: true }); bringIn(id); }
function toggle(id, atEdge) {
  if (atEdge && !several()) { picked = new Set([id]); picking = true; }
  else if (!picked.delete(id)) picked.add(id);
  if (!picked.size) picking = false;
  chosen = anchor = id;
  mark();
}
function pickTo(id) {
  const all = ids(visible()), a = Math.max(0, all.indexOf(anchor)), b = all.indexOf(id);
  picked = new Set(all.slice(Math.min(a, b), Math.max(a, b) + 1));
  anchor = all[a]; chosen = id;
  mark();
}
function pickAll() {
  const all = ids(visible());
  if (!all.length) return;
  picked = new Set(all); picking = true;
  if (!picked.has(chosen)) chosen = anchor = all[0];
  mark();
}
$("#pick-resume").onclick = () => api.resume(ids(resumable(pickedTasks())));
$("#pick-pause").onclick = () => api.pause(ids(pickedTasks().filter(pausable)));
$("#pick-remove").onclick = () => takeOff(pickedTasks());
$("#pick-end").onclick = () => choose(null);
$("#pick-more").onclick = (e) => { const r = e.currentTarget.getBoundingClientRect(); openMenu(pickedTasks(), r.right, r.bottom + 4, true); };

/* ---------- their order ---------- */
/* Unfinished downloads begin in the order of the list, and can be dragged to another place in it. */
let held = null, putDown = false;                         // held: what is being dragged
const unfinished = () => visible().filter((x) => x.status !== "finished");
function moveTo(some, other, after) {
  const mine = new Set(ids(tasks.filter((x) => some.includes(x.id) && x.status !== "finished")));       // one may have finished on the way
  const moved = tasks.filter((x) => mine.has(x.id)), rest = tasks.filter((x) => !mine.has(x.id));
  const at = rest.findIndex((x) => x.id === other);
  if (at < 0) return;
  rest.splice(at + (after ? 1 : 0), 0, ...moved);
  tasks = rest;
  drawList();
  api.move(some, other, after);
}
/* One step up or down. */
function shift(step) {
  const all = unfinished(), mine = all.filter((x) => picked.has(x.id)), rest = all.filter((x) => !picked.has(x.id));
  if (!mine.length || !rest.length) return;
  const edge = all.indexOf(step < 0 ? mine[0] : mine.at(-1)), other = step < 0 ? all.slice(0, edge).at(-1) : all[edge + 1];
  if (other) moveTo(ids(mine), other.id, step > 0); else moveTo(ids(mine), (step < 0 ? rest[0] : rest.at(-1)).id, step > 0);
  bringIn(chosen);
}
$("#list").onpointerdown = (e) => {
  const li = e.target.closest("li"), x = li && byId(li.dataset.id);
  if (!x || e.button || e.pointerType === "touch" || e.ctrlKey || e.metaKey || e.shiftKey || e.target.closest("button") || x.status === "finished") return;
  const from = [e.clientX, e.clientY];
  const follow = (m) => {
    if (!held && Math.hypot(m.clientX - from[0], m.clientY - from[1]) > 6 && !lift(x)) end();
    if (held) { held.x = m.clientX; held.y = m.clientY; hover(); }
  };
  const end = () => { removeEventListener("pointermove", follow); removeEventListener("pointerup", drop); removeEventListener("pointercancel", cancel); removeEventListener("blur", cancel); };
  const drop = () => { end(); if (held) letGo(true); };
  const cancel = () => { end(); if (held) letGo(false); };
  addEventListener("pointermove", follow); addEventListener("pointerup", drop); addEventListener("pointercancel", cancel); addEventListener("blur", cancel);
};
function lift(x) {
  if (!byId(x.id) || !rows.has(x.id)) return false;
  if (!picked.has(x.id)) choose(x.id);
  const mine = unfinished().filter((y) => picked.has(y.id)), card = $("#held");
  if (mine.length === unfinished().length) return false;       // nothing to pass
  card.innerHTML = `<span class="tile">${typeIcon(x.category)}</span><p class="title"></p>${mine.length > 1 ? `<b>${mine.length}</b>` : ""}`;
  $("p", card).textContent = x.title;
  card.hidden = $("#gap").hidden = false;
  for (const y of mine) rows.get(y.id)?.classList.add("lifted");
  held = { ids: ids(mine), all: ids(unfinished()).map((id) => rows.get(id)), at: 0, x: 0, y: 0 };
  requestAnimationFrame(roll);
  return true;
}
function hover() {
  const card = $("#held"), box = $(".list"), top = box.getBoundingClientRect().top, all = held.all;
  card.style.left = Math.min(held.x + 12, innerWidth - card.offsetWidth - 8) + "px";
  card.style.top = Math.min(held.y - 12, innerHeight - card.offsetHeight - 8) + "px";
  held.at = all.filter((li) => { const r = li.getBoundingClientRect(); return r.top + r.height / 2 < held.y; }).length;
  const near = all[Math.min(held.at, all.length - 1)].getBoundingClientRect();
  $("#gap").style.top = Math.max(2, (held.at < all.length ? near.top : near.bottom) - top + box.scrollTop) + "px";
}
/* The list moves on when something is held at its edge. */
function roll() {
  if (!held) return;
  const box = $(".list"), r = box.getBoundingClientRect(), before = box.scrollTop;
  const by = held.y < r.top + 36 ? held.y - r.top - 36 : held.y > r.bottom - 36 ? held.y - r.bottom + 36 : 0;
  if (by) box.scrollTop += Math.max(-14, Math.min(14, by / 3));
  if (box.scrollTop !== before) hover();
  requestAnimationFrame(roll);
}
function letGo(here) {
  const { ids: mine, all, at } = held, free = (li) => !mine.includes(li.dataset.id) && (byId(li.dataset.id)?.status || "finished") !== "finished";
  held = null;
  putDown = true;                                         // the click that follows means nothing
  setTimeout(() => { putDown = false; });
  $("#held").hidden = $("#gap").hidden = true;
  for (const li of rows.values()) li.classList.remove("lifted");
  const next = all.slice(at).find(free), last = all.slice(0, at).filter(free).at(-1);
  if (here && (next || last)) moveTo(mine, (next || last).dataset.id, !next); else drawList();
}

/* Nothing is asked while the window is in the background or minimized. The moment it is seen again, everything is. */
let resting = false;
window.seen = () => { if (resting) { resting = false; poll(); } };
document.addEventListener("visibilitychange", () => { if (!document.hidden) seen(); });
window.mayRest = () => !$("#new").open && !$("#pan").open;      // PinDown wants to let this page go: what was typed must stay
async function poll() {
  const s = await api.state(rev);
  if (s.tasks) { tasks = inOrder(s.tasks); rev = s.rev; }
  live = s.live;
  if (now.test?.stage === "testing" && s.test?.stage !== "testing") {
    if (s.test?.result) tested = s.test.result;
    if (s.test?.error) toast(problem(s.test.error));
  }
  if (s.said && "said" in now && s.said.n !== now.said?.n) toast(problem(s.said), null, 7);
  const queues = JSON.stringify(now.queues) !== JSON.stringify(s.queues);
  now = s;
  if (queues && !s.tasks) drawList();
  drawEnding(s.ending);
  drawUpdate(s.update);
  drawMoves(s.sending);
  drawSteam(s.steam);
  drawSource(s.source);
  if (document.activeElement !== $("#when-done")) $("#when-done").value = s.then;
  if (s.tasks) drawList(); else for (const id in live) { const x = byId(id); if (x) updateRow(x); }
  drawSpeed();
  if (JSON.stringify(offer) !== JSON.stringify(s.offer)) { offer = s.offer; drawOffer(); }
  window.ready = true;
  if (document.hidden || s.away) resting = true; else setTimeout(poll, 500);
}

/* The warning before the computer sleeps or shuts down. */
function drawEnding(e) {
  const d = $("#ending");
  if (!e) { if (d.open) closeSheet(d); return; }
  put($("h2", d), t(`ending_${e.what}`));
  put($("p", d), t("ending_note", { n: e.left }));
  if (!d.open) d.showModal();
}
$("#ending-stop").onclick = () => { api.when_done("nothing"); closeSheet($("#ending")); };

let toastTimer = 0;
/* `button`: {text, press} for something that can still be done about it. */
function toast(message, button, seconds = 4) {
  const e = $("#toast"), b = $("button", e);
  put($("span", e), message);
  b.hidden = !button;
  put(b, button?.text || "");
  b.onclick = () => { e.classList.remove("on"); button.press(); };
  clearTimeout(toastTimer);
  if (e.showPopover) { try { e.hidePopover(); } catch {} e.showPopover(); e.offsetHeight; }        // again, so that it is above an open sheet
  e.classList.add("on");
  toastTimer = setTimeout(() => { e.classList.remove("on"); toastTimer = setTimeout(() => e.hidePopover?.(), 400); }, seconds * 1000);
}
/* They are only gone for good after a while. */
let taken = [], takenTimer = 0;
async function takeOff(all) {
  if (!all.length) return;
  const gone = new Set(ids(all)), list = visible(), last = list.findLastIndex((x) => gone.has(x.id)), next = list.slice(last + 1)[0] || list.slice(0, Math.max(last, 0)).findLast((x) => !gone.has(x.id));
  const here = $("#list").contains(document.activeElement) || document.activeElement === document.body || $("header").classList.contains("many");
  if (gone.has(chosen) || several()) { if (next) choose(next.id, here); else choose(null); }          // the keyboard goes on from there
  tasks = tasks.filter((x) => !gone.has(x.id));
  drawList();
  if (!await api.remove([...gone])) return;
  taken.push(...all);
  clearTimeout(takenTimer);
  takenTimer = setTimeout(() => { taken = []; }, 10000);
  toast(taken.length > 1 ? t("removed_many", { n: taken.length }) : t("removed", { name: all[0].title.length > 32 ? all[0].title.slice(0, 30) + "…" : all[0].title }), { text: t("undo"), press: putBack }, 10);
}
async function putBack() {
  const back = taken.splice(0);
  clearTimeout(takenTimer);
  if (!back.length) return;
  $("#toast").classList.remove("on");
  coming = back.at(-1).id;
  await api.undo(ids(back));
}
async function act(promise) {
  const r = await promise;
  if (r?.error) toast(problem(r.error));
}
function mainAction(x) {
  if (x.status === "finished") ifThere([x.id], "show");
  else if (stopped(x) || planned(x)) api.resume(x.id);
  else api.pause(x.id);
}
function openItem(x) { if (x.check === "mismatch" && x.status === "finished") verifyItem(x); else if (x.status === "finished") ifThere([x.id], x.names.length > 1 ? "show" : "open"); else details(x); }

$("#list").onclick = (e) => {
  const li = e.target.closest("li"), x = li && byId(li.dataset.id);
  if (!x || putDown) return;
  const button = e.target.closest("button"), more = e.target.closest(".more");
  if (button) {
    if (!(several() && picked.has(x.id))) choose(x.id);
    if (button.classList.contains("fix")) panMend(x);
    else if (!more) mainAction(x);
    else { const r = more.getBoundingClientRect(); openMenu(pickedTasks(), r.right, r.bottom + 4, true); }
  } else if (e.shiftKey) pickTo(x.id);
  else if (e.ctrlKey || e.metaKey) toggle(x.id);
  else if (e.target.closest(".tile")) toggle(x.id, true);
  else choose(x.id);
};
$("#list").ondblclick = (e) => { const li = e.target.closest("li"); if (li && !e.target.closest("button, .tile") && !several() && !(e.ctrlKey || e.metaKey || e.shiftKey)) openItem(byId(li.dataset.id)); };
$("#list").oncontextmenu = (e) => {
  e.preventDefault();
  const li = e.target.closest("li");
  if (!li || held) return;
  if (!picked.has(li.dataset.id)) choose(li.dataset.id);
  openMenu(pickedTasks(), e.clientX, e.clientY);
};
$(".list").onclick = (e) => { if (!putDown && e.target === $(".list") || !putDown && e.target === $("#list")) choose(null); };

/* ---------- menu ---------- */
/* Each entry: its words, what it does, and perhaps {danger, text, value, more, on}. null: a line. */
function openMenu(all, left, top, alignRight) {
  const items = all.length > 1 ? forSeveral(all) : forOne(all[0], left, top, alignRight), waits = all.filter((x) => x.status !== "finished");
  const at = items.reduce((n, it, i) => it && ["pause", "record_stop", "resume", "start_now"].includes(it[0]) ? i + 1 : n, 0), more = [];
  if (waits.length && waits.every((x) => x.status !== "running") && ids(tasks.slice(0, waits.length)).some((id) => !waits.some((x) => x.id === id))) more.push(["first", () => { bringIn(tasks[0].id); api.first(ids(waits)); }]);
  if (waits.length) {
    const own = new Set(waits.map((x) => x.limit)), rate = own.size === 1 ? waits[0].limit : null;
    more.push(["limit", () => showMenu([...limitsWith(rate).map((v) => ["", () => setLimit(waits, v), { text: limitText(v), on: v === rate }]), ["other_value", async () => { const v = await askLimit(rate); if (v) setLimit(waits, v); }]], left, top, alignRight), { value: rate && rate !== "0" ? limitText(rate) : "", more: true }]);
  }
  items.splice(at, 0, ...more);
  if (at === 0 && more.length) items.splice(more.length, 0, null);
  items.splice(items.lastIndexOf(null), 0, ...moreItems(all, left, top, alignRight));
  showMenu(items, left, top, alignRight);
}
const LIMITS = ["0", "0.5", "1", "2", "5", "10", "20", "50"];
const limitsWith = (v) => !v || LIMITS.includes(v) ? LIMITS : [...LIMITS, v].sort((a, b) => a - b);
const limitText = (v) => v === "0" ? t("unlimited") : v + " MB/s";
function setLimit(all, v) { for (const x of all) x.limit = v; api.limit(ids(all), v); }
function forSeveral(all) {
  const can = resumable(all), items = [];
  if (can.length) items.push([planned(can[0]) ? "start_now" : "resume", () => api.resume(ids(can))]);
  if (all.some(pausable)) items.push(["pause", () => api.pause(ids(all.filter(pausable)))]);
  items.push(null, [all.every((x) => x.status === "finished") ? "remove" : "remove_unfinished", () => takeOff(all)]);
  return items[0] ? items : items.slice(1);
}
function forOne(x, left, top, alignRight) {
  const finished = x.status === "finished", halted = stopped(x), items = [];
  if (finished && x.names.length === 1) items.push(["open", () => ifThere([x.id], "open")]);
  const plays = live[x.id]?.plays || [], play = (n) => act(api.play(x.id, n));
  if (live[x.id]?.play) items.push(["play_stop", () => api.play_stop(x.id)]);
  else if (plays.length === 1) items.push(["play", () => play(plays[0][0])]);
  else if (plays.length) items.push(["play", () => showMenu(plays.map(([n, name]) => ["", () => play(n), { text: name.length > 60 ? "…" + name.slice(-58) : name }]), left, top, alignRight), { more: true }]);
  if (finished) items.push(["show_folder", () => ifThere([x.id], "show")]);
  else if (planned(x)) items.push(["start_now", () => api.resume(x.id)], ["pause", () => api.pause(x.id)]);
  else items.push(halted ? ["resume", () => api.resume(x.id)] : [live[x.id]?.recorded != null ? "record_stop" : "pause", () => api.pause(x.id)]);
  if (finished) items.push(sendItem(x));
  if (finished && x.names.length === 1) items.push(["verify_file", () => verifyItem(x)]);
  items.push(["details", () => details(x)]);
  if (x.link) items.push(["copy_link", () => copyLink(x.link)]);
  if (!finished && x.link) items.push(["other_download", () => otherMenu(x, left, top, alignRight), { more: true }]);
  if (live[x.id]?.retry?.key === "network_login") items.unshift(["open_login", () => api.open_login()], null);
  if (panFix(x)) items.unshift([panFix(x), () => panMend(x)], null);
  if (halted && x.page) items.push(["open_page", () => api.open_page(x.id)]);
  if (halted) items.push(["new_link", () => openNew("", x)]);
  if (finished && x.link) items.push(["again", () => openNew(x.link, null, { place: x.place?.kind })]);
  items.push(null, [finished ? "remove" : "remove_unfinished", () => takeOff([x])]);
  if (finished && settings.windows) items.push(["trash", () => act(api.trash(x.id)), { danger: true }]);
  return items;
}
/* Give a download to another program, see others.py. */
async function otherMenu(x, left, top, alignRight) {
  const r = await api.others_for(x.id);
  if (!r.can) return toast(t("other_not"));
  const items = r.tools.map((o) => ["", () => handOver(x, o.id), { text: o.name }]);
  if (!r.own) items.push(...(items.length ? [null] : []), ["other_add", async () => { if ((await api.pick_program())?.own) handOver(x, "own"); }]);
  showMenu(items, left, top, alignRight);
}
async function handOver(x, program) {
  const r = await api.hand_over(x.id, program);
  toast(r.error ? problem(r.error) : t(r.signed ? "other_signed" : "other_handed", { name: r.name }));
}
function showMenu(items, left, top, alignRight) {
  const menu = $("#menu");
  menu.replaceChildren(...items.map((it) => {
    if (!it) return document.createElement("hr");
    const b = document.createElement("button");
    b.setAttribute("role", "menuitem");
    const { danger, text: words, value, more, on } = it[2] || {};
    b.textContent = words || t(it[0]);
    if (danger) b.className = "danger";
    if (on !== undefined) { b.setAttribute("role", "menuitemradio"); b.setAttribute("aria-checked", on); }
    if (value) { const small = document.createElement("small"); small.textContent = value; b.append(small); }
    if (more || on) b.insertAdjacentHTML("beforeend", icon(more ? "next" : "check"));
    b.onclick = () => { closeMenu(); it[1](); };
    return b;
  }));
  menu.hidden = false;
  const { offsetWidth: w, offsetHeight: h } = menu;
  menu.style.left = Math.max(8, Math.min(alignRight ? left - w : left, innerWidth - w - 8)) + "px";
  menu.style.top = (top + h + 8 > innerHeight ? Math.max(8, top - h - (alignRight ? 40 : 0)) : top) + "px";
  ($("[aria-checked=true]", menu) || $("button", menu)).focus();
}
function closeMenu() { $("#menu").hidden = true; }
document.addEventListener("pointerdown", (e) => { if (!e.target.closest("#menu")) closeMenu(); }, true);
addEventListener("blur", closeMenu);
function copyLink(link) {
  const box = document.createElement("textarea");
  box.value = link;
  document.body.append(box);
  box.select();
  api.own_copy(link);
  document.execCommand("copy");
  box.remove();
  toast(t("link_copied"));
}
function details(x) {
  const l = live[x.id], took = l?.took ?? x.took, brought = l?.brought ?? x.devices ?? {}, by = new Map();
  for (const [id, d] of Object.entries(brought)) {         // a phone that changed its way in the middle is still one phone
    const same = by.get(d.color + d.name);
    if (same) same.bytes += d.bytes; else by.set(d.color + d.name, { id, ...d });
  }
  let parts = [...by.values()].sort((a, b) => a.color - b.color);
  if (!parts.length) parts = [{ kind: "pc", color: 0, bytes: l?.from_pc ?? x.pc }, { kind: "usb", color: 1, bytes: l?.from_phone ?? x.phone }].filter((d) => d.bytes);
  const all = parts.reduce((n, d) => n + d.bytes, 0);
  $("#details h2").textContent = x.title;
  const facts = [["state", line(x)], x.place && ["model_place", atPlace(x)], ["save_to", x.folder], x.check && ["checksum", checked(x)], x.link && ["link_label", x.link],
    l?.connections && ["connections", String(l.connections)],
    took > 1 && all && ["average", rate(all / took) + comma() + time(took, true)],
    (l?.saved || x.saved && x.status === "finished") && ["helpers", t("saved_short", { t: gained(l?.saved || x.saved) })]];
  $("#own-limit").hidden = x.status === "finished";
  $("#own-limit select").replaceChildren(...limitsWith(x.limit).map((v) => new Option(limitText(v), v, false, v === x.limit)));
  $("#own-note input").value = x.note;
  $("#own-note input").onchange = (e) => { x.note = e.target.value.trim(); api.note(x.id, x.note); rev = 0; };
  $("#own-limit select").onchange = (e) => setLimit([x], e.target.value);
  $("#details dl").replaceChildren(...facts.filter(Boolean).flatMap(([k, v]) => {
    const a = document.createElement("dt"), b = document.createElement("dd");
    a.textContent = t(k); b.textContent = v;
    return [a, b];
  }));
  $("#shares").hidden = !all;
  $("#shares div").replaceChildren(...parts.map((d) => {
    const i = document.createElement("i");
    i.style.background = tone(d.color); i.style.flexGrow = d.bytes / all;
    return i;
  }));
  $("#shares ul").replaceChildren(...parts.map((d) => deviceLine(d, size(d.bytes))));
  if (!$("#details").open) $("#details").showModal();
}
function deviceLine(d, note) {
  const li = document.createElement("li");
  li.innerHTML = "<i></i><span></span><small></small>";
  $("i", li).style.background = d.color < 0 ? "var(--track)" : tone(d.color);
  $("span", li).textContent = called(d);
  $("small", li).textContent = note;
  return li;
}

/* ---------- a copied link ---------- */
function drawOffer() {
  const box = $("#offer");
  box.classList.toggle("on", !!offer);
  box.inert = !offer;
  if (!offer) return;
  const share = offer.state === "netdisk";               // a link to a netdisk: its files are read when the user wants them
  if (share && panLang !== lang) panAccounts().then(drawOffer);
  $(".mark", box).dataset.state = share ? "ok" : offer.state;
  put($("span", box), share ? t("pan_found", { name: panName(offer.key) }) : offer.state === "ok" ? offer.title : offer.state === "busy" && !offer.error ? t("check_link") : problem(offer.error));
  put($("small", box), offer.state === "ok" ? contents(offer) : offer.state === "bad" ? offer.link : "");
  put($("#offer-take"), t(share ? "pan_parse" : "download"));
  $("#offer-take").hidden = !share && offer.state !== "ok";
  $("#offer-options").hidden = offer.state !== "ok";
}
$("#offer-close").onclick = () => api.dismiss_offer();
$("#offer-options").onclick = () => { openNew(offer.link); api.dismiss_offer(); };
$("#offer-take").onclick = async () => {
  if (offer.state === "netdisk") { openPan({ key: offer.key, url: offer.link, code: offer.code }); api.dismiss_offer(); return; }
  if (offer.variants) { $("#offer-options").click(); return; }
  added(await api.add(offer.link, null, null, null, null));
  api.dismiss_offer();
};
function added(r) {
  if (r.error) { toast(problem(r.error)); return; }
  if (r.failed) toast(problem(r.failed));
  if (!["all", "active"].includes(view)) view = "all";
  $("#search").value = "";
  coming = r.id;
  rev = 0;
}

/* ---------- new download ---------- */
let check = { link: "" }, typing = 0, folder = null, relink = null, given = null;       // given: a name and a folder that came with the link
const checkable = (v) => /^https?:\/\/[^/\s]+\/\S+$/i.test(v) || /^([\w-]+\.)+[\p{L}]{2,24}(:\d+)?\/\S+$/iu.test(v) || /^(\d{1,3}(\.\d{1,3}){3}|localhost(?=:))(:\d+)?\/\S+$/i.test(v) || /^(thunder|flashget|qqdl|magnet|ed2k|ftps?|netdisk):/i.test(v) || /^(file:|[a-z]:[\\/]|\\\\|\/).*\.torrent$/i.test(v);
function openNew(link = "", replace = null, more = null) {
  relink = replace; given = more;
  resetSum();
  wantPlace(more ? more.place : settings.model_place);
  offerQueues();
  $("#new-title").textContent = t(replace ? "new_link" : "new_download");
  $("#take").textContent = t(replace ? "resume" : "download");
  $("#link").placeholder = t(replace ? "paste_one" : "paste_link");
  $("#open-torrent").hidden = !!replace;
  $("#start").value = "";
  $("#start").onchange();
  useLink(link);
  const d = $("#new");
  if (d.classList.contains("leaving")) { clearTimeout(d.leaving); d.classList.remove("leaving"); }      // a link from the browser comes at any moment
  if (!d.open) d.showModal();
  $("#link").focus();
}
window.openNew = openNew;
const giveUp = (o) => { if (o.state === "busy" && /^(magnet|thunder|flashget|qqdl):/i.test(o.link)) api.look_up_end(o.link); };
function forget() { clearTimeout(typing); for (const o of check.all || [check]) giveUp(o); check = { link: "" }; folder = null; drawCheck(); }
/* The field grows with its lines, one link in each. */
function fitLink() { const e = $("#link"), n = e.value.split("\n").length; e.style.height = Math.min(n, 5) * 22 + 14 + "px"; }
const MOST = 500;                                       // links at once
function some(links) { if (links.length > MOST) toast(t("links_most", { n: MOST })); return links.slice(0, MOST); }
const lines = (value) => [...new Set(value.split("\n").map((v) => v.trim()).filter(Boolean).flatMap(expand))].slice(0, MOST);
function useLink(value) {
  forget();
  $("#link").value = value;
  fitLink();
  requestAnimationFrame(() => { $("#link").scrollLeft = 0; });         // a long link is known by its beginning
  consider(0);
}
/* Look the links up, a moment after the last key. */
function consider(wait) {
  const all = lines($("#link").value), value = all.length > 1 && !relink ? all : all[0];
  if (!value || !(Array.isArray(value) ? value.every(checkable) : checkable(value))) return;
  const go = () => Array.isArray(value) ? inspectAll(value) : inspect(value);
  if (wait) typing = setTimeout(go, wait); else go();
}
/* What is behind a link. Without a network it asks until there is one, as long as `still` says that somebody wants to know. */
async function lookUp(link, still, waiting) {
  for (;;) {
    const r = await api.look_up(link);
    if (!r.wait || !still()) return r.wait ? { error: r.wait } : r;
    waiting(r.wait);
    await new Promise((go) => setTimeout(go, 2500));
    if (!still()) return { error: r.wait };
  }
}
/* Several links: each has its own line in the list, and what can't be downloaded says why. */
function inspectAll(links) {
  const key = links.join("\n");
  if (check.link === key) return check.promise;
  const mine = check = { link: key, state: "busy", all: links.map((link) => ({ link, state: "busy", on: false })) };
  drawCheck();
  let next = 0;
  const work = async () => {
    while (next < links.length && check === mine) {
      const one = mine.all[next++];
      const r = await lookUp(one.link, () => check === mine && $("#new").open, (why) => { mine.wait = one.error = why; drawAll(); });
      mine.wait = null;
      Object.assign(one, r, { state: r.error || r.variants || r.pan ? "bad" : "ok", on: !r.error && !r.variants && !r.pan });
      if (r.variants) one.error = { key: "many_versions" };
      if (r.pan) one.error = { key: "pan_alone" };
      if (check === mine) drawAll();
    }
  };
  return mine.promise = Promise.all([1, 2, 3, 4, 5, 6].map(work)).then(() => { mine.state = "ok"; if (check === mine) drawAll(); });
}
function drawAll() {
  const all = check.all, box = $("#verdict"), ready = check.state === "ok";
  $("#choices").classList.add("on");
  for (const id of ["name", "quality", "sound", "subtitles", "category"]) $(`#${id}-line`).hidden = true;
  $("#listed").hidden = true;
  hidePlaces();
  $("#picker").hidden = false;
  box.dataset.state = $(".mark", box).dataset.state = !ready ? "busy" : all.some((o) => o.state === "ok") ? "ok" : "bad";
  put($("span", box), ready ? t("links", { n: all.length }) : check.wait ? problem(check.wait) : t("check_link"));
  put($("small", box), "");
  if (!folder) $("#new-folder").textContent = settings.folder + (settings.sort === "on" ? comma() + t("by_type") : "");
  const list = $("#picker ul");
  all.forEach((o, i) => {
    let li = list.children[i];
    if (li?.dataset.link !== o.link) {
      li = document.createElement("li");
      li.dataset.link = o.link;
      li.innerHTML = '<label><input type="checkbox"><span></span><small></small></label>';
      $("input", li).value = i;
      if (list.children[i]) list.children[i].replaceWith(li); else list.append(li);
    }
    li.dataset.state = o.state;
    $("input", li).disabled = o.state !== "ok";
    $("input", li).checked = o.on;
    put($("span", li), o.title || o.link);
    put($("small", li), o.state === "ok" ? contents(o) + (o.listed ? comma() + t("listed") : "") : o.state === "bad" ? problem(o.error) : "");
  });
  while (list.children.length > all.length) list.lastChild.remove();
  count();
}
function inspect(value) {
  if (check.link === value && check.state !== "bad") return check.promise;
  const mine = check = { link: value, state: "busy" };
  drawCheck();
  mine.promise = lookUp(value, () => check === mine && $("#new").open, (why) => { mine.wait = why; drawCheck(); }).then((r) => {
    if (r.pan && check === mine && $("#new").open) { toPan(r.pan); return; }
    Object.assign(mine, r, { state: r.error ? "bad" : "ok" });
    if (check === mine) drawCheck();
  });
  return mine.promise;
}
/* A link to a netdisk has a sheet of its own, see pan.js. */
function toPan(share) {
  forget();
  $("#new").close();
  if (offer?.state === "netdisk" && offer.link === share.url) api.dismiss_offer();      // it has been taken up
  openPan(share);
}
function drawCheck() {
  const box = $("#verdict"), ok = check.state === "ok";
  $("#choices").classList.toggle("on", ok && !relink);
  $("#take").disabled = check.state === "busy" || check.state === "bad";
  hidePlaces();
  $("#sign-in").hidden = true;
  if (!check.state) { delete box.dataset.state; return; }
  if (check.all) { drawAll(); return; }
  box.dataset.state = $(".mark", box).dataset.state = check.state;
  put($("span", box), check.state === "busy" ? check.wait ? problem(check.wait) : t(/^magnet:/i.test(check.link) ? "torrent_reading" : "check_link") : ok ? check.title : problem(check.error));
  put($("small", box), ok ? contents(check) : "");
  drawSignIn();
  $("#listed").hidden = !(ok && check.listed);
  put($("#listed"), ok && check.listed ? t(`listed_${check.listed}`) : "");
  if (!ok) return;
  const many = check.files.length > 1;
  $("#picker").hidden = !many;
  $("#name-line").hidden = many;
  $("#category-line").hidden = false;
  $("#name").value = many ? "" : check.files[0].name;
  $("#category").value = check.category;
  const s = check.stream, named = (o) => o.label === "audio" ? t("audio") : o.label;
  $("#quality-line").hidden = !(s?.qualities.length > 1);
  $("#sound-line").hidden = !(s?.languages.length > 1);
  $("#quality").replaceChildren(...(s?.qualities || []).map((q) => new Option(named(q) + (q.size > 0 ? comma() + about(q.size, true) : ""), q.key, false, q.key === s.quality)));
  $("#sound").replaceChildren(...(s?.languages || []).map((l) => { const key = l.key ?? l; return new Option(l.label ?? l, key, false, key === s.language); }));
  offerSubtitles();
  if (given) { if (given.name && !many) $("#name").value = given.name; folder = given.folder || folder; given = null; }
  $("#new-folder").textContent = folder || check.folder;
  const order = check.files.map((f, i) => [f, i]);
  if (check.variants) order.sort(([a], [b]) => /\.gguf$/i.test(b.name) - /\.gguf$/i.test(a.name));
  if (check.torrent) order.sort(([a], [b]) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  $("#picker ul").replaceChildren(...(many ? order : []).map(([f, i]) => {
    const li = document.createElement("li"), label = document.createElement("label"), input = document.createElement("input");
    const name = document.createElement("span"), small = document.createElement("small");
    input.type = "checkbox"; input.value = i; input.checked = !check.variants;
    name.textContent = f.name; small.textContent = size(f.size);
    label.append(input, name, small); li.append(label);
    return li;
  }));
  if (!many) offerPlaces();
  count();
}
const boxes = () => $$("#picker input");
/* The numbers of the chosen files of a single link. */
const pickedFiles = () => check.files.length > 1 ? boxes().filter((b) => b.checked).map((b) => +b.value) : [0];
function count() {
  drawSum();
  if (check.all) {
    const good = check.all.filter((o) => o.state === "ok"), on = good.filter((o) => o.on);
    put($("#picked"), t("selected", { n: on.reduce((n, o) => n + o.count, 0), size: size(on.reduce((n, o) => n + Math.max(o.size, 0), 0)) }));
    put($("#toggle-all"), t(on.length && on.length === good.length ? "none" : "select_all"));
    $("#take").disabled = check.state !== "ok" || !on.length;
    return;
  }
  if (!check.files || check.files.length < 2) return;
  const on = boxes().filter((b) => b.checked).map((b) => check.files[b.value]);
  put($("#picked"), !on.length && check.variants ? t("choose_version") : t("selected", { n: on.length, size: size(on.reduce((n, f) => n + f.size, 0)) }));
  put($("#toggle-all"), t(on.length === check.files.length ? "none" : "select_all"));
  $("#take").disabled = !on.length;
  offerPlaces();
}
const chosenBoxes = () => { if (check.all) boxes().forEach((b, i) => { check.all[i].on = b.checked; }); count(); };
$("#picker ul").onchange = chosenBoxes;
$("#toggle-all").onclick = () => { const all = boxes().filter((b) => !b.disabled), on = all.some((b) => !b.checked); all.forEach((b) => { b.checked = on; }); chosenBoxes(); };
$("#link").oninput = () => {
  forget();
  fitLink();
  consider(700);
};
$("#link").onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#take").click(); } };
$("#link").onpaste = async (e) => {                      // only the links of a longer text, each in its own line
  e.preventDefault();
  const plain = e.clipboardData.getData("text/plain"), found = some(await api.links(plain)), box = $("#link");
  if (!relink && found.length === 1) {                  // a share of a netdisk: its code is in the words around the link
    const share = await api.pan_open(plain);
    if (share && !share.error) { toPan(share); return; }
  }
  const from = relink ? 0 : box.selectionStart, to = relink ? box.value.length : box.selectionEnd;
  let words = found.join("\n") || plain.trim();
  if (found.length && /\S$/.test(box.value.slice(0, from))) words = "\n" + words;         // a second link goes below the first
  if (found.length && /^\S/.test(box.value.slice(to))) words += "\n";
  box.setRangeText(words, from, to, "end");
  forget();
  fitLink();
  consider(0);
};
const startTime = () => $("#start").value === "later" ? $("#start-time").value : null;
$("#start").onchange = () => { const later = $("#start").value === "later"; $("#start-time").hidden = $("#start-note").hidden = !later; if (later) $("#start-time").focus(); };
$("#open-torrent").onclick = async () => { const p = await api.pick_torrents(); if (p) useLink(p); };
$("#paste").onclick = async () => { useLink(some((await api.paste()).split("\n")).join("\n")); $("#link").focus(); };
$("#quality").onchange = () => {
  const name = $("#name"), sound = $("#quality").value === "audio";
  name.value = name.value.replace(/\.(mp4|m4a)$/i, sound ? ".m4a" : ".mp4");
  drawQuality();
  drawSubtitles();
};
const drawQuality = () => put($("#verdict small"), about(check.stream.qualities.find((q) => q.key === $("#quality").value).size, true));
$("#category").onchange = async () => { if (!folder && !chosenPlace()) $("#new-folder").textContent = await api.folder_for($("#category").value, check.link); };
$("#new-change").onclick = async () => { const p = await api.pick_folder($("#new-folder").textContent); if (p) { folder = p; $("#new-folder").textContent = p; } };
$("#link-form").onsubmit = (e) => { e.preventDefault(); $("#take").click(); };
$("#name").onkeydown = (e) => { if (e.key === "Enter") $("#take").click(); };
$("#take").onclick = async () => {
  const all = lines($("#link").value), value = all[0];
  if (!value) { $("#link").focus(); return; }
  clearTimeout(typing);
  if (all.length > 1 && !relink) {
    if (check.link !== all.join("\n") || check.state !== "ok") { inspectAll(all); return; }       // let the user see them first
    added(await api.add_all(check.all.filter((o) => o.on).map((o) => o.link), folder, startTime(), startQueue()));
    closeSheet($("#new"));
    return;
  }
  if (check.state !== "ok") {
    await inspect(value);
    if (check.state === "ok" && check.files.length > 1 && !relink) return;     // let the user choose first
  }
  if (check.state !== "ok") return;
  if (relink) {
    const r = await api.relink(relink.id, value);
    if (r?.error) { toast(problem(r.error)); return; }
  } else {
    const sum = await takeSum(pickedFiles());
    if (sum === null) return;                   // the field says why
    const many = check.files.length > 1, picks = pickedFiles(), place = await takePlace();
    added(await api.add(value, picks, many ? null : $("#name").value.trim(), $("#category").value, place ? null : folder,
      ...(check.stream ? [$("#quality").value || null, $("#sound").value || null] : [null, null]), startTime(), startQueue(), place, sum, takeSubtitles()));
  }
  closeSheet($("#new"));
};
$("#add").onclick = () => openNew(offer?.state === "ok" ? offer.link : "");

/* ---------- sheets: leave the way they came ---------- */
function closeSheet(d) {
  if (!d.open || d.classList.contains("leaving")) return;
  if (d.id === "pair") endPairing();
  if (d.id === "welcome") welcomed();
  if (d.id === "new") for (const o of check.all || [check]) giveUp(o);
  if (d.id === "gone") stopFetch();                     // see gone.js
  if (d.id === "verify") { stopVerify(); verify = null; }      // see checksum.js
  d.classList.add("leaving");
  d.leaving = setTimeout(() => { d.close(); d.classList.remove("leaving"); }, calm.matches ? 0 : 250);
}
for (const b of $$("[data-close]")) b.onclick = () => closeSheet(b.closest("dialog"));
for (const d of $$("dialog")) {
  const outside = (e) => { const r = d.getBoundingClientRect(); return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom; };
  let pressed = false;
  d.onpointerdown = (e) => { pressed = outside(e); };
  d.onclick = (e) => { if (pressed && e.target === d && outside(e)) closeSheet(d); };
  d.oncancel = (e) => { e.preventDefault(); closeSheet(d); };      // Esc
}

/* ---------- settings and words ---------- */
function translate() {
  document.documentElement.lang = lang;
  for (const e of $$("[data-text]")) e.textContent = t(e.dataset.text);
  for (const e of $$("[data-label]")) { e.title = t(e.dataset.label); e.setAttribute("aria-label", e.title); }
  for (const e of $$("[data-hint]")) { e.placeholder = t(e.dataset.hint); e.setAttribute("aria-label", e.placeholder); }
  buildNav();
  drawLimit();
  for (const e of $$("#list .tile")) e.title = t("select");
  $("#folder").textContent = settings.folder;
  $("#helpers-note").textContent = t(`helpers_${settings.helpers}`);
  drawProxy();
  drawBrowsers();
  drawOtherTools();
  drawList(); drawSpeed(); drawOffer();
}
/* Other download programs: what was found, and the one the user has chosen. */
let otherTools = { found: [], own: "" };
function drawOtherTools() {
  const names = [...otherTools.found, ...(otherTools.own ? [otherTools.own] : [])];
  $("#other-note").textContent = names.length ? t("other_found", { names: names.join(lang === "zh" ? "、" : ", ") }) : t("other_none");
  $("#other-pick").textContent = t(otherTools.own ? "other_forget" : "other_add");
}
$("#other-pick").onclick = async () => { otherTools = (await (otherTools.own ? api.forget_program() : api.pick_program())) || otherTools; drawOtherTools(); };
$("#open-settings").onclick = async () => {
  Object.assign(settings, (await api.boot()).settings);
  otherTools = await api.other_tools();
  for (const c of $$("[data-setting]")) c.checked = settings[c.dataset.setting] === "on";
  $("#proxy-address").value = settings.proxy_address;
  $("#zoom").value = now.zoom || settings.zoom;
  translate();
  await drawAdvanced();
  drawPanAccounts();
  drawKnown(await api.pairing());
  $("#settings").showModal();
};
/* Pages of a sheet: the sheet is as high as its highest page, so nothing jumps. */
for (const r of $$("[name=page], [name=system]")) r.onchange = () => showPage(r);
function showPage(r) {
  const d = r.closest("dialog");
  inside = "";
  turnTo(d, r.value);
  if (d.id === "pair") startPairing();
}
function turnTo(d, page) {
  const old = d.offsetHeight;
  for (const p of $$("[data-page]", d)) p.classList.toggle("on", p.dataset.page === page);
  if (d.open && old !== d.offsetHeight && !calm.matches)
    d.animate([{ height: old + "px" }, { height: d.offsetHeight + "px" }], { duration: 320, easing: "cubic-bezier(.32, .72, 0, 1)" });
}
for (const r of $$("[name=language]")) r.onchange = async () => { lang = r.value; api.set("language", lang); translate(); drawPanAccounts(); drawKnown(await api.pairing()); };
for (const r of $$("[name=look]")) r.onchange = () => { settings.look = r.value; api.set("look", r.value); };
$("#zoom").onchange = (e) => zoomTo(e.target.value);
function zoomTo(v) {
  settings.zoom = now.zoom = $("#zoom").value = v;
  api.set("zoom", v);
}
function zoomBy(step) {                     // 0: back to 100 %
  const all = [...$("#zoom").options].map((o) => o.value), i = all.indexOf(now.zoom || settings.zoom);
  const to = step ? all[Math.max(0, Math.min(all.length - 1, i + step))] : "1";
  zoomTo(to);
  toast(Math.round(to * 100) + "%", null, 1.5);
}
let turned = 0;
addEventListener("wheel", (e) => {          // Ctrl and the wheel, or two fingers
  if (!e.ctrlKey) return;
  e.preventDefault();
  turned += e.deltaY;
  if (Math.abs(turned) < 50) return;
  zoomBy(turned < 0 ? 1 : -1);
  turned = 0;
}, { passive: false });
for (const r of $$("[name=at_once]")) r.onchange = () => api.set("at_once", r.value);
for (const r of $$("[name=helpers]")) r.onchange = () => { settings.helpers = r.value; api.set("helpers", r.value); translate(); };
$("#limit").onchange = async (e) => {
  const v = e.target.value === "?" ? await askLimit(settings.limit) : e.target.value;
  if (v) { settings.limit = v; api.set("limit", v); }
  drawLimit();
};
function drawLimit() { $("#limit").replaceChildren(...limitsWith(settings.limit).map((v) => new Option(limitText(v), v, false, v === settings.limit)), new Option(t("other_value"), "?")); }
$("#when-done").onchange = (e) => api.when_done(e.target.value);
for (const c of $$("[data-setting]")) c.onchange = () => { settings[c.dataset.setting] = c.checked ? "on" : "off"; api.set(c.dataset.setting, settings[c.dataset.setting]); };
$("#proxy").onchange = (e) => { settings.proxy = e.target.value; api.set("proxy", settings.proxy); drawProxy(); if (settings.proxy === "own") $("#proxy-address").focus(); };
$("#proxy-address").onchange = async (e) => {
  const v = e.target.value.trim(), r = v ? await api.set_proxy(v) : { address: "" };
  if (r.error) { toast(problem(r.error)); return; }
  if (!v) api.set("proxy_address", "");
  settings.proxy_address = e.target.value = r.address;
};
$("#proxy-address").onkeydown = (e) => { if (e.key === "Enter") e.target.blur(); };
function drawProxy() {
  $("#proxy").value = settings.proxy;
  $("#proxy-line").hidden = $("#without-line").hidden = settings.proxy !== "own";
  put($("#proxy-note"), settings.proxy === "none" ? "" : t("proxy_note"));
}
$("#change-folder").onclick = async () => { const p = await api.pick_folder(settings.folder); if (p) { settings.folder = p; api.set("folder", p); translate(); } };

/* ---------- new versions ---------- */
let news = { state: "" };
function drawUpdate(u) {
  news = u;
  const s = u.state, v = { v: u.state === "available" || s === "ready" ? u.version : u.now };
  put($("#update-note"), s === "loading" ? t("update_loading") + "  " + Math.floor(u.fraction * 100) + "%" : t(`update_${s || "now"}`, v));
  put($("#update-do"), t({ available: "update_get", ready: "update_install" }[s] || "update_check"));
  $("#update-do").disabled = s === "checking" || s === "loading";
  $("#open-settings").toggleAttribute("data-news", s === "available" || s === "ready");
}
$("#update-do").onclick = () => ({ available: api.update_get, ready: api.update_install }[news.state] || api.update_check)();

window.reveal = (id) => { if (!byId(id)) return; view = "all"; $("#search").value = ""; drawList(); choose(id, true); };
window.askToQuit = () => { $("#quit-steam").hidden = !steamNeeds; $("#quit-source").hidden = !now.source?.needed; if (!$("#quit").open) $("#quit").showModal(); };
$("#quit-now").onclick = () => api.quit();

$("nav").onclick = (e) => { const b = e.target.closest("button"); if (b?.id === "open-pan") openPan(); else if (b) { view = b.dataset.view; picking = false; if (picked.size > 1) choose(chosen); $(".list").scrollTop = 0; drawList(); } };
$("#search").oninput = drawList;
$("#clear").onclick = () => takeOff(tasks.filter((x) => x.status === "finished"));
$("#all-toggle").onclick = (e) => e.target.dataset.action === "pause" ? api.pause(null) : api.resume(null);
$("#test").onclick = () => { if (now.test?.stage === "testing") api.stop_test(); else if (tested) { tested = null; drawSpeed(); } else api.test(); };

/* ---------- keyboard, drag and drop ---------- */
addEventListener("keydown", (e) => {
  const key = e.key.toLowerCase(), menu = $("#menu"), ctrl = e.ctrlKey || e.metaKey;
  if (held) { if (key === "escape") letGo(false); e.preventDefault(); return; }
  if (!menu.hidden) {
    const all = $$("button", menu), i = all.indexOf(document.activeElement);
    if (key === "escape") closeMenu();
    else if (key === "arrowdown") all[(i + 1) % all.length].focus();
    else if (key === "arrowup") all[(i - 1 + all.length) % all.length].focus();
    else return;
    e.preventDefault();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && !e.altKey && ["+", "=", "-", "0"].includes(key)) {
    e.preventDefault();
    zoomBy(key === "0" ? 0 : key === "-" ? -1 : 1);
    return;
  }
  if ($("dialog[open]")) return;
  if ((e.ctrlKey || e.metaKey) && key === "z" && taken.length && !e.target.closest("input")) { e.preventDefault(); putBack(); return; }
  if ((e.ctrlKey || e.metaKey) && key === "n") { e.preventDefault(); openNew(); return; }
  if ((e.ctrlKey || e.metaKey) && key === "f") { e.preventDefault(); $("#search").focus(); return; }
  if (e.target.closest("input")) return;
  if ((e.ctrlKey || e.metaKey) && key === "v") { e.preventDefault(); openNew(); $("#paste").click(); return; }
  if (ctrl && key === "a") { e.preventDefault(); pickAll(); return; }
  if (key === "escape" && several()) { choose(chosen); return; }
  const list = visible(), i = list.findIndex((x) => x.id === chosen), x = list[i];
  if (["arrowdown", "arrowup", "home", "end"].includes(key)) {
    e.preventDefault();
    if (e.altKey) { if (key.startsWith("arrow")) shift(key === "arrowdown" ? 1 : -1); return; }
    const next = key === "home" ? list[0] : key === "end" ? list.at(-1) : list[Math.max(0, Math.min(list.length - 1, i < 0 ? 0 : i + (key === "arrowdown" ? 1 : -1)))];
    if (!next) return;
    if (e.shiftKey) { pickTo(next.id); goTo(next.id); }
    else if (ctrl) { if (!several()) picking = picked.size > 0; goTo(next.id); }          // only the keyboard moves on
    else choose(next.id, true);
  } else if (x && !e.target.closest("button")) {
    const all = pickedTasks(), can = resumable(all);
    if (key === " " && ctrl) toggle(x.id);
    else if (key === "enter" && !several()) openItem(x);
    else if (key === "delete" || key === "backspace" && e.metaKey) { if (!e.repeat) takeOff(all.length ? all : [x]); }
    else if (key === " " && several()) { if (all.some((y) => pausable(y) && !planned(y))) api.pause(ids(all.filter(pausable))); else api.resume(ids(can)); }
    else if (key === " " && x.status !== "finished") mainAction(x);
    else return;
    e.preventDefault();
  }
});
addEventListener("dragover", (e) => e.preventDefault());
addEventListener("drop", async (e) => {
  e.preventDefault();
  const list = [...e.dataTransfer.files].find((f) => /\.ef2$/i.test(f.name) && f.size < 20 << 20);
  if (list) { delete document.body.dataset.drop; imported(await api.import_text(list.name, await list.text())); return; }
  const files = [...e.dataTransfer.files].filter((f) => /\.torrent$/i.test(f.name) && f.size < 32 << 20);
  if (files.length) {
    const paths = await Promise.all(files.map(async (f) => {
      const r = new FileReader(), read = new Promise((done) => { r.onloadend = done; });
      r.readAsDataURL(f);
      await read;
      return api.keep_torrent(f.name, (r.result || "").split(",")[1] || "");
    }));
    if (paths.some(Boolean)) openNew(paths.filter(Boolean).join("\n"));
    return;
  }
  if (await dropFiles(e)) return;                        // see send.js
  const found = some(await api.links(e.dataTransfer.getData("text/uri-list").replace(/^#.*$/gm, "") || e.dataTransfer.getData("text/plain")));
  if (found.length) openNew(found.join("\n"));
});

/* PinDown starts with the computer: said once, with the choice beside it. Usually the first sheet does that. */
function sayStartup() {
  if (now.away || document.hidden) { setTimeout(sayStartup, 3000); return; }
  api.set("startup_told", "on");
  if (settings.startup === "on") toast(t("startup_told"), { text: t("turn_off"), press: () => { settings.startup = "off"; api.set("startup", "off"); for (const c of $$("[data-setting=startup]")) c.checked = false; } }, 12);
}

whenReady(async () => {
  api = window.pywebview.api;
  const b = await api.boot();
  text = b.text;
  system = b.system;
  settings = { ...b.settings, adb: b.adb, windows: b.windows };
  lang = settings.language;
  TYPES = b.types;
  $("#start-time").replaceChildren(...Array.from({ length: 48 }, (_, i) => { const v = `${String(i >> 1).padStart(2, "0")}:${i % 2 ? "30" : "00"}`; return new Option(v, v, false, v === "01:00"); }));
  $("#zoom").replaceChildren(...["0.8", "0.9", "1", "1.1", "1.25", "1.5", "1.75", "2"].map((v) => new Option(Math.round(v * 100) + "%", v, false, v === settings.zoom)));
  $(`[name=look][value=${settings.look}]`).checked = true;
  $(`[name=language][value=${lang}]`).checked = true;
  ($(`[name=at_once][value="${settings.at_once}"]`) || $("[name=at_once][value='3']")).checked = true;
  $(`[name=helpers][value=${settings.helpers}]`).checked = true;
  for (const c of $$("[data-setting]")) c.checked = settings[c.dataset.setting] === "on";
  for (const r of $$("[name=page]:checked, [name=system]:checked")) for (const p of $$("[data-page]", r.closest("dialog"))) p.classList.toggle("on", p.dataset.page === r.value);
  $("#ball-line").hidden = !b.windows;
  $("#background-line").hidden = b.system === "linux";
  $("#startup-line").hidden = $("#welcome-startup").hidden = !b.startup;
  $(".track").setAttribute("d", TRACK);
  drawScale(); drawDial(); translate(); poll(); await welcome();
  if (b.startup && settings.startup_told !== "on" && !$("#welcome").open) sayStartup();
});
