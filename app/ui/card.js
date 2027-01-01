"use strict";
/* The small card in the corner: a copied link, a question, the progress of what was started here, or a finished file. */
let card = {}, hideAt = 0, over = false, timer = 0, disk = "";        // disk: the netdisk of a copied share link

const SIGN = {
  done: "M6.5 12.6l3.7 3.7 7.3-8.2", down: "M12 5.8v11.4M7.2 12.8l4.8 4.6 4.8-4.6", bad: "M12 6.6v6.6M12 17.2v.01",
  globe: "M12 4.5a7.5 7.5 0 1 0 0 15 7.5 7.5 0 0 0 0-15zM4.5 12h15M12 4.5c4.4 4.6 4.4 10.4 0 15M12 4.5c-4.4 4.6-4.4 10.4 0 15",
  rest: "M7 12v.01M12 12v.01M17 12v.01",
};
/* orb: colour of the water, how full it is (0..1), the sign on it; a sign without `full` stands in a full orb. */
const LOOK = {
  offer: () => card.state === "netdisk" ? { sign: "down", title: t("pan_found", { name: disk }), left: card.code ? t("pan_code_is", { code: card.code }) : "", first: "pan_parse", second: "" }
    : { sign: "down", title: card.title, left: contents(card), first: "download", second: "options" },
  browser: () => ({ sign: "down", clock: true, title: card.count > 1 ? t("files", { n: card.count }) : card.title, left: card.size ? size(card.size) : t("from_browser"), first: "download", second: "use_browser" }),
  wait: () => ({ full: .5, title: card.title, left: t("check_link"), first: "download", second: "" }),
  browser_keeps: () => ({ sign: "globe", title: card.title, left: t("browser_keeps"), first: "ok", second: "" }),
  progress: () => {
    const l = card.live, f = l && l.size > 0 ? Math.min(l.done / l.size, 1) : null, busy = l && l.stage === "downloading";
    return { full: f === null ? .5 : .1 + .8 * f, title: card.title, left: l?.retry ? problem(l.retry) : !l || l.stage === "reading" ? t("reading") : busy ? rate(l.pc + l.phone) : t(l.stage),
      dots: busy ? helping(l) : [], right: l && l.left && l.took > 5 ? t("left", { t: time(l.left) }) : "", first: "show_window", second: "pause" };
  },
  finished: () => ({ sign: "done", tone: "green", title: card.title, left: t("finished") + comma() + size(card.size), right: card.saved ? t("saved_short", { t: gained(card.saved) }) : "", first: card.count > 1 ? "show_files" : "open", second: card.count > 1 ? "" : "show_folder" }),
  failed: () => ({ sign: "bad", tone: "red", title: card.title, left: problem(card.error), first: "show_window", second: "" }),
  login: () => ({ sign: "globe", title: t("network_login_short"), left: t("network_login_note"), first: "open_login", second: "later" }),
  background: () => ({ sign: "rest", title: t("still_running"), left: t("still_running_note"), first: "ok", second: "quit" }),
};

/* The devices that share the work, as colours: [{color: 0.. or "#rrggbb", speed}], the computer first. */
function helping(l) {
  const all = card.devices || [{ color: 0, speed: l.pc }, { color: 1, speed: l.phone }];
  const busy = all.filter((d, i) => i === 0 || d.speed > 0);
  return busy.length > 1 ? busy.map((d) => typeof d.color === "string" ? d.color : `var(--d${d.color > 5 ? (d.color - 1) % 5 + 1 : d.color})`) : [];
}

/* A long file name is shortened in the middle, so that its type stays readable. */
function name(text) {
  const [head, tail] = $("#title").children, cut = text.length > 22 && /\.\w{1,5}$/.test(text) ? text.length - 9 : text.length;
  put(head, text.slice(0, cut));
  put(tail, text.slice(cut));
}

function draw() {
  const look = (LOOK[card.mode] || LOOK.failed)(), orb = $(".orb"), dots = look.dots || [];
  document.body.dataset.mode = card.mode;
  orb.dataset.tone = look.tone || "";
  orb.toggleAttribute("data-open", look.full !== undefined);
  orb.style.setProperty("--full", look.full ?? 1.15);
  orb.style.setProperty("--tint", dots.length > 1 ? `linear-gradient(100deg in oklab, ${dots.join(", ")})` : "none");
  $(".sign path").setAttribute("d", SIGN[look.sign] || "");
  $(".clock").style.display = look.clock ? "" : "none";
  $(".clock").style.setProperty("--time", (card.seconds || 1) + "s");
  name(look.title || "");
  put($("#left-text"), look.left || "");
  put($("#right-text"), look.right || "");
  const row = $("#dots");
  while (row.children.length > dots.length) row.lastChild.remove();
  while (row.children.length < dots.length) row.append(document.createElement("b"));
  dots.forEach((c, i) => { row.children[i].style.background = c; });
  $("#first").hidden = !look.first;
  if (look.first) put($("#first"), t(look.first));
  $("#second").hidden = !look.second;
  if (look.second) put($("#second"), t(look.second));
  $("#first").disabled = card.mode === "wait";
  drawOthers();
}

/* Other download programs, and the link for any of them: [what to press, its words]. Built anew only when they differ, so
   that a button does not change under the pointer. */
function drawOthers() {
  const all = card.mode === "browser" || card.mode === "offer" ? [...(card.others || []).map((o) => ["other:" + o.id, o.name]),
    ...(card.copy ? [["copy", t("copy_link")]] : [])] : [];
  const row = $("#others"), key = JSON.stringify([lang, all]);
  row.hidden = !all.length;
  if (row.dataset.key === key) return;
  row.dataset.key = key;
  row.classList.toggle("many", all.length > 3);
  put(row.firstElementChild, t("other_use"));
  while (row.children.length > 1) row.lastChild.remove();
  row.append(...all.map(([what, words]) => {
    const b = document.createElement("button");
    b.className = what === "other:own" ? "quiet own" : "quiet";
    b.textContent = b.title = words;
    b.onclick = () => api.card_press(what).then(tick);
    return b;
  }));
}

/* What comes in is new: its parts follow each other in. */
function greet() {
  document.body.classList.remove("fresh");
  void document.body.offsetWidth;
  document.body.classList.add("fresh");
}

async function tick() {
  clearTimeout(timer);
  const now = await api.card();
  if (!now.mode) {                                       // on its way out, or hidden
    if (card.mode) setTimeout(() => { if (!card.mode) document.body.dataset.mode = ""; }, 400);
    card = {};
    return;
  }
  const fresh = now.serial !== card.serial, empty = !card.mode;
  if (fresh && now.state === "netdisk") disk = (await api.pan_list()).find?.((p) => p.key === now.key)?.name || "";
  if (fresh) hideAt = now.seconds ? Date.now() + now.seconds * 1000 : 0;
  card = now;
  lang = card.language;
  document.documentElement.lang = lang;
  draw();
  if (fresh && (empty || card.mode === "finished" || card.mode === "failed")) greet();
  if (hideAt && !over && Date.now() > hideAt) { api.card_close().then(tick); return; }
  timer = setTimeout(tick, 400);
}
window.wake = tick;                                      // called when the card is shown
document.documentElement.onpointerenter = () => { over = true; };
document.documentElement.onpointerleave = () => { over = false; if (hideAt) hideAt = Math.max(hideAt, Date.now() + 2000); };
$("#close").onclick = () => api.card_close().then(tick);
$("#first").onclick = () => api.card_press("first").then(tick);
$("#second").onclick = () => api.card_press("second").then(tick);

whenReady(async () => { api = window.pywebview.api; const b = await api.boot(); text = b.text; system = b.system; tick(); });

/* The warning before the computer sleeps or shuts down, and links that were sent from a phone. */
SIGN.sleep = "M19.2 14.4A7.8 7.8 0 1 1 9.6 4.8a6.2 6.2 0 0 0 9.6 9.6z";
SIGN.off = "M12 3.8v7.4M7.4 6.9a7.2 7.2 0 1 0 9.2 0";
LOOK.ending = () => ({ sign: card.what, title: t(`ending_${card.what}`), left: t("ending_note", { n: card.left }), first: "cancel", second: "" });
SIGN.update = "M12 18V6.600M7 11.400l5-5 5 5";
LOOK.update = () => {
  const u = card.update, v = { v: u.version }, busy = u.state === "loading";
  if (u.state === "failed") return { sign: "bad", tone: "red", title: t("update"), left: t("update_failed"), first: "ok", second: "" };
  if (busy) return { full: .1 + .8 * u.fraction, title: t("update_loading"), left: Math.floor(u.fraction * 100) + "%", first: "", second: "" };
  return { sign: "update", title: t(u.state === "ready" ? "update_ready" : "update_available", v),
    left: u.state === "ready" ? t(u.busy ? "update_note_busy" : "update_note") : t("update_now", { v: u.now }),
    first: u.state === "ready" ? "update_install" : "update_get", second: "later" };
};
LOOK.updated = () => ({ sign: "done", tone: "green", title: t("update_done", { v: card.update.now }), left: "", first: "ok", second: "" });
/* Files between the user's own devices. What has arrived is shown in its folder, never opened from here. */
SIGN.up = "M12 18.2V6.8M7.2 11.200l4.8-4.6 4.8 4.6";
LOOK.received = () => ({ sign: "down", tone: "green", title: card.title, left: t("from_device", { name: card.source }), first: "show_folder", second: "" });
LOOK.sent = () => ({ sign: "done", tone: "green", title: card.title, left: t("send_done", { name: card.source }), first: "ok", second: "" });
LOOK.steam = () => ({ sign: "rest", title: t(card.words), left: t(card.more), first: "ok", second: "" });
const plain = LOOK.progress;
LOOK.progress = () => ({ ...plain(), ...(card.source && { right: t("from_device", { name: card.source }) }) });
