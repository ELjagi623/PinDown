"use strict";
/* The small window that stays above the browser and shows, one step at a time, how to load the extension.
   The pictures are of the Chinese pages; `ring`: the place to click, in percent of the picture (left, top, width, height). */
const RINGS = {
  edge: [[15.4, 11.8, 37, 12.6], [8.75, 75.1, 49.2, 11.7], [27.2, 55.8, 30.4, 12.4]],
  chrome: [[23.6, 12.4, 45.6, 13.2], [75.3, 30.1, 23.4, 10.5], [4.1, 45.5, 33.5, 14.2]],
};
const SLOW = 30000;                                     // ms until a hint appears
let all = [], path = "", now = null, step = 0, opened = false, failed = false, since = 0, over = false;
let folder = false;                                     // load the folder, although the store has the extension
const byStore = () => !!now.store && !folder;           // one click, see guide.STORE

/* Words that differ between the browsers: "guide_2_chrome" instead of "guide_2". */
const own = (key) => { const values = { b: now.short, mode: t("guide_mode_" + now.id) }, k = `${key}_${now.id}`; return t(text[lang][k] ? k : key, values); };

function copy(value) {
  const box = document.createElement("textarea");
  box.value = value;
  document.body.append(box);
  box.select();
  api.own_copy(value);
  document.execCommand("copy");
  box.remove();
}

function draw() {
  $("#step").hidden = over;
  $("#done").hidden = !over;
  $("#which").hidden = over || all.length < 2;
  if (over) return;
  const store = byStore();
  $("#progress").hidden = store;
  $("#store-drawn").hidden = !store;
  $("#by-folder").hidden = !now.store;
  $("#folder").hidden = store;
  put($("#by-folder"), t(folder ? "guide_by_store" : "guide_by_folder"));
  if (store) return drawStore();
  $$("#progress i").forEach((i, n) => i.classList.toggle("on", n <= step));
  $("#progress").setAttribute("aria-valuenow", step + 1);
  const rings = $$("em"), last = step === 3;
  $("#picture").hidden = last;
  $("#picker-drawn").hidden = !last;
  if (!last) {
    $("#picture").src = `guide/${now.id}-${step + 1}.webp`;
    ["left", "top", "width", "height"].forEach((side, n) => { rings[0].style[side] = RINGS[now.id][step][n] + "%"; });
  } else {
    $("#picker-drawn .field b").textContent = path;
    $$("#picker-drawn b").forEach((b, n) => around(rings[n], b));
  }
  rings[1].hidden = !last;
  for (const r of rings) { r.style.animation = "none"; void r.offsetWidth; r.style.animation = ""; }      // once more for each step
  put($("#step h2"), own(`guide_${step + 1}`));
  put($("#what"), step || !opened ? own(`guide_${step + 1}_text`) : own(failed ? "guide_1_by_hand" : "guide_1_opened"));
  $("#copy").hidden = step === 1 || step === 2;
  put($("#copy span"), last ? path : now.address);
  put($("#copy button"), t("guide_copy"));
  $("#hint").hidden = true;
  $("#back").hidden = step === 0;
  $("#next").hidden = last;
  put($("#next"), step === 0 && !opened ? own("guide_open") : t("guide_next"));
  $("#wait").hidden = !last;
  put($("#wait span"), own("guide_wait"));
}
/* A ring around something that is drawn. */
function around(ring, part) {
  const f = $("figure").getBoundingClientRect(), r = part.getBoundingClientRect();
  Object.assign(ring.style, { left: r.left - f.left - 5 + "px", top: r.top - f.top - 5 + "px", width: r.width + 8 + "px", height: r.height + 8 + "px" });
}
function drawStore() {
  const rings = $$("em");
  $("#picture").hidden = $("#picker-drawn").hidden = rings[1].hidden = true;
  around(rings[0], $("#store-drawn b"));
  rings[0].style.animation = "none"; void rings[0].offsetWidth; rings[0].style.animation = "";
  put($("#step h2"), own("guide_store"));
  put($("#what"), own(!opened ? "guide_store_text" : failed ? "guide_1_by_hand" : "guide_store_opened"));
  $("#copy").hidden = !failed;
  put($("#copy span"), now.store);
  put($("#copy button"), t("guide_copy"));
  $("#hint").hidden = $("#back").hidden = true;
  $("#next").hidden = opened && !failed;
  put($("#next"), t("guide_store_open"));
  $("#wait").hidden = !opened || failed;
  put($("#wait span"), own("guide_wait"));
}
function go(to) {
  step = to;
  since = Date.now();
  if (step === 2) copy(path);                           // the words of this step say so
  draw();
}
$("#next").onclick = async () => {
  if (byStore()) {
    failed = !await api.guide_start(now.id, true);
    opened = true;
    since = Date.now();
    if (failed) copy(now.store);
    return draw();
  }
  if (step || opened) return go(step + 1);
  copy(now.address);
  failed = !await api.guide_start(now.id);
  opened = true;
  draw();
};
$("#back").onclick = () => { if (step === 1) opened = false; go(step - 1); };
$("#by-folder").onclick = () => { folder = !folder; opened = failed = false; go(0); };
$("#copy button").onclick = () => {
  copy(byStore() ? now.store : step ? path : now.address);
  put($("#copy button"), t("guide_copied"));
  setTimeout(() => put($("#copy button"), t("guide_copy")), 1500);
};
$("#folder").onclick = () => api.guide_folder();
$("#close").onclick = () => api.guide_close();
$("#ask").onchange = (e) => api.set("ask_browser", e.target.checked ? "on" : "off");

function choose(b) {
  now = b;
  opened = failed = over = folder = false;
  $(`#which input[value=${b.id}]`).checked = true;
  go(0);
}
/* From the start: also when the window is asked for again. */
async function begin() {
  const b = await api.boot(), g = await api.guide_browsers();
  ({ text, system } = b);
  lang = document.documentElement.lang = b.settings.language;
  all = g.browsers;
  path = g.path;
  for (const e of $$("[data-text]")) e.textContent = t(e.dataset.text);
  $("#ask").checked = g.ask_browser === "on";
  $("#which").replaceChildren(...all.map((b) => {
    const label = document.createElement("label"), input = document.createElement("input"), span = document.createElement("span");
    Object.assign(input, { type: "radio", name: "browser", value: b.id, onchange: () => choose(b) });
    if (b.icon) span.append(Object.assign(new Image(), { src: b.icon, alt: "" }));
    span.append(b.name);
    label.append(input, span);
    return label;
  }));
  choose(all[0]);
}
window.begin = begin;

function finish(id) {
  now = all.find((b) => b.id === id) || now;
  now.connected = true;
  over = true;
  draw();
  $("#done .both img").src = now.icon;
  $("#done .both img").hidden = !now.icon;
  put($("#done h2"), own("guide_done"));
  put($("#done > p"), own(byStore() ? "guide_done_store" : "guide_done_text"));
  const next = all.find((b) => !b.connected && b.here);
  $("#other").hidden = !next;
  if (next) {
    put($("#other"), t("guide_other", { b: next.short }));
    $("#other").onclick = async () => { await api.guide_again(); choose(next); };
  }
  $("#close").focus({ focusVisible: false });
}
async function watch() {
  if (now && !over) {
    const id = await api.guide_done(now.id);
    if (id) finish(id);
    else if ((byStore() ? opened && !failed : step === 3) && Date.now() - since > SLOW && $("#hint").hidden) { put($("#hint span"), own("guide_slow")); $("#hint").hidden = false; }
  }
  setTimeout(watch, 700);
}
whenReady(async () => { api = window.pywebview.api; await begin(); watch(); });
