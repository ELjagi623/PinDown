"use strict";
/* The illustrated guide for a phone on the cable, one step at a time. "usb": Android, "cable": iPhone and iPad.
   The pictures are drawn here and show what to look for; they do not claim to be the screen of a certain phone. */
const BRANDS = ["xiaomi", "huawei", "oppo", "vivo", "samsung", "other"];
const STEPS = { usb: ["version", "debug", "allow", "app"], cable: ["apple", "trust", "inspector", "wifi", "page"] };
const DONE_AS = { apple: "app" };                       // as ios.py calls it
const PATIENT = 25000;                                  // ms until a hint appears
const walk = { kind: "usb", at: 0, brand: "", since: 0, done: 0, drawn: "", busy: false, stay: false };       // stay: the user went back to look again

const path = (key) => t(key).split(" > ");
const esc = (s) => s.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
const grey = (...widths) => widths.map((w) => `<div class="r"><i style="width:${w}%"></i></div>`).join("");
const row = (words, end = "") => `<div class="r it"><span>${esc(words)}</span>${end}<em></em></div>`;
const toggle = '<b class="on"></b>';
const screen = (title, body, kind = "") => `<div class="phone ${kind}"><p class="t">${kind === "apple" ? "‹" : "←"}<span>${esc(title)}</span></p>${body}</div>`;
const question = (title, body, no, yes, kind = "") => `<div class="phone ${kind} asks"><div class="under">${grey(50, 70, 40, 60, 55, 70)}</div>
  <div class="q"><p>${esc(title)}</p>${body}<div class="a"><span>${esc(no)}</span><span class="it">${esc(yes)}<em></em></span></div></div></div>`;
const PLANE = '<svg viewBox="0 0 24 24"><path fill="currentColor" stroke-width=".8" d="M21.7 12c0-.85-.85-1.5-2-1.5h-4.5L10.1 3.7H8.6l2 6.8H6.1L4.2 8H3l.95 4L3 16h1.2l1.9-2.5h4.5l-2 6.8h1.5l5.1-6.8h4.5c1.15 0 2-.65 2-1.5z"/></svg>';
const WIFI = '<svg viewBox="0 0 24 24"><path stroke-width="2.8" d="M2.95 10.35a12.8 12.8 0 0 1 18.1 0M6.6 14a7.65 7.65 0 0 1 10.8 0"/><path fill="currentColor" stroke-width=".7" d="M12 19.4l-2.9-2.9a4.1 4.1 0 0 1 5.8 0z"/></svg>';

const PICTURE = {
  version: () => { const p = path("usb_version_" + walk.brand); return screen(p.at(-2) || t("settings"), grey(52, 40) + row(p.at(-1), '<b class="times">7×</b>') + grey(60, 45, 55)); },
  debug: () => screen(path("usb_options_" + walk.brand).at(-1), grey(48) + row(t("usb_debugging"), toggle) + (walk.brand === "xiaomi" ? row(t("usb_install"), toggle) : grey(62)) + grey(45, 58, 40)),
  allow: () => question(t("usb_ask"), `<i></i><i></i><p class="c"><b>${icon("check")}</b>${esc(t("usb_ask_always"))}</p>`, t("cancel"), t("usb_ask_yes")),
  app: () => `<div class="phone"><p class="t"></p><div class="home">${"<i></i>".repeat(4)}<img src="icon.png" alt="">${"<i></i>".repeat(7)}</div></div>`,
  apple: () => `<div class="pc"><p class="t"><span>${esc(t("ios_apple_app"))}</span></p><div>${grey(60, 45)}</div><div class="v"><s></s><i></i><i></i></div></div>`,
  trust: () => question(t("ios_ask"), "<i></i><i></i>", t("ios_ask_no"), t("ios_ask_yes"), "apple"),
  inspector: () => screen(t("ios_advanced"), grey(48, 60) + row(t("ios_inspector_name"), toggle) + grey(52, 40, 58), "apple"),
  wifi: () => `<div class="phone apple center"><div class="cc"><span class="plane">${PLANE}</span><i></i><span class="wifi">${WIFI}</span><i></i></div><div class="cc two"><i></i><i></i></div><div class="wide"></div></div>`,
};

const WORDS = {
  version: () => ({ head: "usb_1", text: "usb_1_text", values: { v: path("usb_version_" + walk.brand).at(-1) }, path: path("usb_version_" + walk.brand), more: "usb_search_version" }),
  debug: () => ({ head: "usb_2", text: walk.brand === "xiaomi" ? "usb_2_text_xiaomi" : "usb_2_text", path: path("usb_options_" + walk.brand),
    more: ["huawei", "samsung"].includes(walk.brand) ? "usb_2_more_" + walk.brand : "usb_search_options" }),
  allow: () => ({ head: "usb_3", text: "usb_3_text", wait: "usb_wait" }),
  app: () => ({ head: "usb_4", text: "usb_4_text", more: walk.brand === "xiaomi" || walk.brand === "oppo" || walk.brand === "vivo" ? "usb_4_more" : "" }),
  apple: () => ({ head: "ios_1", text: "ios_1_text", button: "ios_store", wait: "ios_wait" }),
  trust: () => ({ head: "ios_2", text: "ios_2_text", wait: "ios_wait" }),
  inspector: () => ({ head: "ios_3", text: "ios_3_text", path: path("ios_3_path"), more: "ios_3_more", wait: "ios_wait" }),
  wifi: () => ({ head: "ios_4", text: "ios_4_text" }),
  page: () => ({ head: "ios_5", text: "ios_5_text", wait: "ios_wait" }),
};

function startWalk(kind) {
  Object.assign(walk, { kind, at: 0, since: Date.now(), done: 0, drawn: "", busy: false, stay: false });
  // A phone that is there already begins where it stands.
  if (kind === "usb" && cable) walk.at = cable.note === "phone_unauthorized" ? 2 : 3;
  drawWalk();
  goInside("walk");
  if (kind === "usb") api.install_adb();                // Google's tool; the steps on the phone take longer than that
}
function moveTo(step) { walk.at = step; walk.since = Date.now(); drawWalk(); $("#walk-hint").textContent = ""; }

function drawWalk() {
  const steps = STEPS[walk.kind], choose = walk.kind === "usb" && walk.at < 2 && !walk.brand, step = steps[walk.at];
  $("#brands").hidden = !choose;
  $("#walk").hidden = choose;
  const mark = [walk.kind, walk.at, walk.brand, lang].join();
  if (mark === walk.drawn) return;
  walk.drawn = mark;
  const old = $("#pair").offsetHeight;
  $("#brands div").replaceChildren(...BRANDS.map((b) => {
    const e = document.createElement("button");
    e.className = "quiet"; e.textContent = t("brand_" + b);
    e.onclick = () => { walk.brand = b; moveTo(walk.at); };
    return e;
  }));
  if (choose) return grow(old);
  $("#walk .progress").innerHTML = steps.map((_, i) => `<i class="${i <= walk.at ? "on" : ""}"></i>`).join("");
  $("#walk .progress").setAttribute("aria-valuemax", steps.length);
  $("#walk .progress").setAttribute("aria-valuenow", walk.at + 1);
  const w = WORDS[step](), figure = $("#walk figure");
  figure.innerHTML = step === "page" ? '<div class="small-qr"></div>' : PICTURE[step]() + `<figcaption>${esc(t("drawing"))}</figcaption>`;
  if (step === "page") api.cable_code().then((svg) => { if ($(".small-qr", figure)) $(".small-qr", figure).innerHTML = svg; });
  put($("#walk h2"), t(w.head));
  put($("#walk-text"), t(w.text, w.values));
  $("#walk-path").replaceChildren(...(w.path ? [t(walk.kind === "cable" ? "ios_settings" : "settings"), ...w.path] : []).map((p) => { const li = document.createElement("li"); li.textContent = p; return li; }));
  put($("#walk-more"), w.more ? t(w.more) : "");
  $("#walk-do").hidden = !w.button;
  if (w.button) put($("#walk-do"), t(w.button));
  $("#walk-back").hidden = walk.at === 0 && walk.kind === "cable";
  $("#walk-next").hidden = !!w.wait;
  put($("#walk-next"), t(step === "app" ? "put_app" : "guide_next"));
  $("#walk-wait").hidden = !w.wait;
  if (w.wait) put($("#walk-wait span"), t(w.wait));
  grow(old);
}
$("#walk-back").onclick = () => {
  if (walk.kind === "usb" && walk.at === 0) { walk.brand = ""; drawWalk(); }
  else { walk.stay = true; moveTo(walk.at - 1); }
};
$("#walk-next").onclick = async (e) => {
  if (STEPS[walk.kind][walk.at] !== "app") { walk.stay = false; return moveTo(walk.at + 1); }
  if (!cable || walk.busy) return;
  walk.busy = e.target.disabled = true;
  put($("#walk-hint"), t("usb_installing"));
  const name = called({ name: cable.name }), r = await api.put_app(cable.serial);
  walk.busy = e.target.disabled = false;
  if (walk.kind !== "usb" || shownWay() !== "walk") return;
  put($("#walk-hint"), "");
  if (r.error) { put($("#walk-hint"), problem(r.error)); return; }
  showResult(name, "result_usb");
};
$("#walk-do").onclick = () => api.open_store();

/* Every second: what has been done meanwhile? */
function followWalk(p) {
  const steps = STEPS[walk.kind], waited = Date.now() - walk.since > PATIENT;
  let note = "", hint = "";
  if (walk.kind === "usb") {
    note = p.fetching ? t("adb_loading") : "";
    if (cable && walk.at < 2 && !walk.stay) moveTo(2);
    if (cable && cable.note !== "phone_unauthorized" && walk.at === 2) {
      if (cable.app && cable.note === "phone_ready") return showResult(called({ name: cable.name }), "result_usb");
      moveTo(3);
    }
    if (!cable && walk.at === 3 && !walk.busy) moveTo(2);
    if (walk.at === 2) {
      if (p.fetch_error && !p.adb) hint = t("adb_failed");
      else if (cable) hint = t("usb_locked");
      else if (waited && p.adb) hint = t("usb_slow");
    } else if (walk.at === 3 && !walk.busy) {
      if (cable.note !== "phone_ready") note = t(cable.note);
      if (cable.app) return cable.note === "phone_ready" ? showResult(called({ name: cable.name }), "result_usb") : put($("#walk-note"), note);
      hint = $("#walk-hint").textContent;                       // what went wrong stays
    }
    if (p.fetch_error && !p.adb && walk.at === 2 && !p.fetching && Date.now() - (walk.asked || 0) > 20000) { walk.asked = Date.now(); api.install_adb(); }
  } else if (p.ios) {
    const name = p.ios.name, next = steps.findIndex((s) => !p.ios.done.includes(DONE_AS[s] || s));
    if (name) return showResult(name, "ios_here_note");
    if (p.ios.done.length > walk.done) walk.stay = false;
    walk.done = p.ios.done.length;
    if (!walk.stay && next > walk.at) moveTo(next);
    if (p.ios.note === "ios_mobile" && walk.at === 4) moveTo(3);        // it is seen only once the page is open
    note = ["searching", "ios_away", "ios_network", "ios_again"].includes(p.ios.note) ? t(p.ios.note) : "";
    if (waited && steps[walk.at] === "apple") hint = t("ios_1_slow");
    else if (waited && steps[walk.at] === "trust") hint = t("ios_2_slow");
    else if (p.ios.note === "ios_mobile" && walk.at === 3) hint = t("ios_mobile");
  }
  put($("#walk-note"), note);
  put($("#walk-hint"), hint);
}
