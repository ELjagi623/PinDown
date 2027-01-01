"use strict";
/* The devices that help: those that were added, and the sheet "Add a device". The guide for a phone on the cable is in walk.js. */
let pairing = 0, cable = null, way = 0, inside = "";        // inside: a page behind one of the three
let knownAs = "", before = null, digits = false, linked = "", codeOf = "";

function drawKnown(p) {
  settings.adb = p.adb;
  put($("#known-note"), p.known.length ? "" : t("none_yet"));
  $("#air-line").hidden = p.air === null;
  $("#air-switch").checked = !!p.air;
  fillKnown($("#known"), p.known);
}
function fillKnown(list, known) {
  list.replaceChildren(...known.map((d) => {
    const li = deviceLine({ ...d, color: d.here ? d.color : -1 }, t(d.note));
    const b = document.createElement("button");
    if (d.network) {
      b.className = "text"; b.textContent = t("confirm"); b.onclick = () => askNetwork(d);
      li.append(b);
    }
    if (!d.own) return li;
    b.className = "icon"; b.innerHTML = icon("close"); b.title = t(d.kind === "net" ? "network_withdraw" : "remove_device"); b.setAttribute("aria-label", b.title);
    b.onclick = async () => { await api.forget(d.id); drawKnown(await api.pairing()); if ($("#pair").open) followPairing(); };
    li.append(b);
    return li;
  }));
}
setInterval(async () => {                               // devices come and go while the settings are open
  if (!$("#settings").open || $("#pair").open) return;
  const p = await api.pairing(), now = JSON.stringify([p.known, p.air, p.adb, lang]);
  if (now !== knownAs) { knownAs = now; drawKnown(p); }
}, 2000);
$("#air-switch").onchange = (e) => api.set_air(e.target.checked);

/* Another connection of this computer, in a network of its own: only the user knows whether that is a mobile network. */
let asked = "";
function askNetwork(d) {
  asked = d.network;
  put($("#network p"), t("network_text", { device: called(d), name: d.title }));
  $("#network").showModal();
}
$("#network-yes").onclick = async () => {
  const good = await api.confirm_network(asked);
  closeSheet($("#network"));
  if (!good) toast(t("network_changed"));
  if ($("#settings").open) drawKnown(await api.pairing());
};

/* What PinDown is special for is said in the main window as long as nobody has been added. "Add a device" at the foot of
   the side bar is always there. */
function drawAlone() {
  const alone = settings.helpers !== "off" && now.devices.length === 1 && !(now.absent || []).length;
  $("#special").hidden = !alone || tasks.length > 0;
}

/* ---------- the sheet ---------- */
$("#devices").onclick = (e) => {
  const id = e.target.closest("[data-id]")?.dataset.id, d = (now.absent || []).find((x) => x.id === id && x.network);
  if (id === "none") openPair(); else if (d) askNetwork(d);
};
$("#devices").onkeydown = (e) => { if (["Enter", " "].includes(e.key)) { e.preventDefault(); e.stopPropagation(); e.target.click(); } };
for (const b of $$("#add-device, #add-other, #special-add")) b.onclick = () => openPair();
function openPair() {
  before = null; way = 0; inside = ""; linked = "";
  $("#pair").showModal();
  showPage($("[name=system]:checked"));
}
$("#qr-next").onclick = () => { way++; startPairing(); };
const tab = () => $("[name=system]:checked").value;
const shownWay = () => inside || tab();
function goInside(page) {
  inside = page;
  turnTo($("#pair"), shownWay());
  $("#pair-tabs").hidden = ["walk", "compare", "result"].includes(page);
  startPairing();
}
for (const b of $$("#pair .back")) b.onclick = () => goInside(b.dataset.to);
$("#use-manual").onclick = () => goInside("manual");
$("#use-app").onclick = () => goInside("app");
$("#use-usb").onclick = () => startWalk("usb");
$("#use-cable").onclick = () => startWalk("cable");

/* A clear end: who is connected now, and what that is good for. */
function showResult(name, words) {
  put($("[data-page=result] h2"), t("result", { name }));
  put($("[data-page=result] > p"), t(words));
  goInside("result");
  $("#result-close").focus({ focusVisible: false });
}
$("#add-more").onclick = () => goInside("");
$("#result-close").onclick = () => closeSheet($("#pair"));

async function startPairing() {
  clearTimeout(pairing);
  const page = shownWay();
  $("#pair-tabs").hidden = ["walk", "compare", "result"].includes(page);
  if (page !== "compare") digits = false;
  if (page !== "compare") api.nearby_end({ computer: "lan", app: "lan", android: "air", manual: "air" }[page] || "");
  if (page === "web") {
    const j = await api.join(way);
    if (shownWay() !== "web" || !$("#pair").open) { api.join_end(); return; }
    $("#qr").innerHTML = j.svg || "";
    $("#qr").hidden = !j.svg;
    $("#qr-next").hidden = !(j.ways > 1);
    put($("#qr-note"), j.svg ? t("scan") : t(j.note || "unavailable"));
  } else if (page !== "result") await api.join_end();
  if (page === "android" && !$("#app-link svg")) $("#app-link").innerHTML = await api.phone_app();
  followPairing();
}
/* Computers and Android phones are paired in the same way: whoever is there, then the digits that both show. */
async function followNearby(kind) {
  const n = await api.nearby(kind), p = n.pairing, phone = kind === "air";
  if (shownWay() === "app") {
    const svg = await api.app_code();
    if (svg !== codeOf) { codeOf = svg; $("#app-qr").innerHTML = svg; }
    put($("#app-note"), t(svg ? "ios_app_scan" : n.note || "searching"));
    return;
  }
  if (p?.state === "done") return showResult(p.name, phone ? "result_phone" : "result_computer");
  if (p && ["busy", "code", "wait"].includes(p.state)) {
    digits = true;
    put($("#pair-name"), p.name || t("pair_busy"));
    put($("#digits"), p.code ? p.code.slice(0, 3) + " " + p.code.slice(3) : "");
    put($("#pair-note"), p.state === "code" ? t("pair_compare", { name: p.name }) : p.state === "wait" ? t("pair_wait", { name: p.name }) : "");
    $("#pair-yes").disabled = p.state !== "code";
    if (inside !== "compare") goInside("compare");
    return;
  }
  if (digits) {
    digits = false;
    if (p?.note) toast(t(p.note));
    goInside("");
    return;
  }
  const list = $(phone ? "#phones" : "#nearby"), old = $("#pair").offsetHeight;
  list.replaceChildren(...n.found.map((c) => {
    const li = document.createElement("li"), name = document.createElement("span"), b = document.createElement("button");
    name.textContent = c.name; b.textContent = t("pair_do");
    b.onclick = () => ask(c.address, kind);
    li.append(name, b);
    return li;
  }));
  const none = n.long && !n.found.length;
  if (phone) {
    put($("#phones-note"), n.note ? t(n.note) : n.found.length ? "" : t(none ? "air_apart" : "searching"));
    put($("#code"), n.code || "");
  } else {
    put($("#nearby-note"), n.note ? t(n.note) : n.found.length ? "" : t(none ? "peer_apart" : "peer_open"));
    put($("#my-name"), n.name ? t("peer_name", { name: n.name }) + (n.address ? comma() + n.address : "") : "");
  }
  grow(old);
}
function grow(old) {
  const d = $("#pair");
  if (old !== d.offsetHeight && !calm.matches) d.animate([{ height: old + "px" }, { height: d.offsetHeight + "px" }], { duration: 320, easing: "cubic-bezier(.32, .72, 0, 1)" });
}
const kindOf = () => tab() === "android" ? "air" : "lan";
async function ask(address, kind) {
  if (!await api.pair_ask(address, kind)) { toast(t("bad_address")); return; }
  digits = true;
  followPairing();
}
for (const f of $$(".address")) f.onsubmit = (e) => { e.preventDefault(); const a = $("input", f).value.trim(); if (a) ask(a, f.dataset.way); };
$("#pair-yes").onclick = async () => { await api.pair_answer(true, kindOf()); followPairing(); };
$("#pair-no").onclick = async () => { await api.pair_answer(false, kindOf()); followPairing(); };

let round = 0;                                          // only the newest one goes on
async function followPairing() {
  clearTimeout(pairing);
  if (!$("#pair").open) return;
  const mine = ++round, page = shownWay();
  if (["computer", "app", "android", "manual", "compare"].includes(page)) await followNearby(kindOf());
  if (mine !== round || page !== shownWay()) return;    // it went to another page, which follows by itself
  const p = await api.pairing(page === "walk" ? walk.kind : page);
  if (mine !== round || !$("#pair").open) return;
  settings.adb = p.adb;
  if (p.joining?.note && page === "web") {
    put($("#qr-note"), $("#qr svg") ? text[lang][p.joining.note] ? t(p.joining.note) : t("scan") : $("#qr-note").textContent);
    const id = p.joining.devices.at(-1);
    if (p.joining.note === "connected" && id && id !== linked) {
      linked = id;
      return showResult(p.known.find((d) => d.id === id)?.name || t("phone"), "ios_here_note");
    }
  }
  $("#use-cable").hidden = !p.ios;
  cable = p.cable.find((c) => c.note !== "phone_unauthorized") || p.cable[0];
  put($("#usb-note"), cable ? called({ name: cable.name }) + comma() + t(cable.note) : t("use_usb_note"));
  const usb = $("#use-usb"), first = !!cable && !cable.app;      // a phone at the cable that is not set up yet: that way comes first
  if (first !== (usb.parentElement.id === "usb-first")) {
    const old = $("#pair").offsetHeight;
    $(first ? "#usb-first" : "#android-gos").append(usb);
    $("#usb-first").hidden = !first;
    grow(old);
  }
  for (const box of $$("#pair .mine")) {
    const own = p.known.filter((d) => d.own && d.kind === box.dataset.kind), was = JSON.stringify([own, lang]);
    if (box.dataset.was === was) continue;
    const old = $("#pair").offsetHeight;
    box.dataset.was = was;
    box.hidden = !own.length;
    fillKnown($("ul", box), own);
    grow(old);
  }
  if (page === "walk") followWalk(p);
  drawKnown(p);
  clearTimeout(pairing);
  pairing = setTimeout(followPairing, digits ? 400 : 1200);
}
function endPairing() { clearTimeout(pairing); round++; api.join_end(); api.nearby_end(); }
