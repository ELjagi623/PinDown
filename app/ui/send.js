"use strict";
/* Files between the user's own devices: the sheet "Send files", what is on its way, and files dropped on the window. */
let targets = [], sendWhat = [], sendTask = null, arrivals = null;

/* ---------- what is on its way, above the list ---------- */
function drawMoves(s) {
  targets = s.targets;
  if (arrivals !== null && s.arrivals > arrivals && s.last) toast(t("send_received", { name: s.last.name, title: s.last.title.length > 40 ? s.last.title.slice(0, 38) + "…" : s.last.title }));
  arrivals = s.arrivals;
  const box = $("#moves"), had = new Map([...box.children].map((li) => [li.dataset.id, li]));
  s.moves.forEach((m, i) => {
    let li = had.get(m.id);
    if (!li) {
      li = document.createElement("li");
      li.dataset.id = m.id;
      li.innerHTML = `<span class="tile">${icon(m.way === "in" ? "receive" : "send")}</span><div class="grow"><p class="title"></p><div class="bar"><i></i></div><p class="meta"></p></div>
        <button class="text"></button><button class="icon">${icon("close")}</button>`;
      $(".text", li).onclick = () => { api.send_again(li.dataset.id); };
      $(".icon", li).onclick = () => { li.remove(); api.send_cancel(li.dataset.id); };
    }
    had.delete(m.id);
    if (box.children[i] !== li) box.insertBefore(li, box.children[i] || null);
    li.dataset.status = m.status;
    const title = m.count > 1 ? t("files", { n: m.count }) : m.title;
    put($(".title", li), title);
    $(".title", li).title = title;
    $(".bar i", li).style.transform = `translateX(${(m.size ? m.done / m.size - 1 : 0) * 100}%)`;
    const who = t(m.way === "in" ? "from_device" : "send_going", { name: m.name });
    put($(".meta", li), (m.status === "failed" ? [problem(m.error)] : m.status === "sent" ? [t("send_done", { name: m.name }), size(m.size)]
      : m.status === "queued" ? [who, t("waiting"), size(m.size)]
      : m.status === "waiting" ? [t("send_waiting", { name: m.name }), m.done ? t("of", { a: size(m.done), b: size(m.size) }) : size(m.size)]
      : [who, t("of", { a: size(m.done), b: size(m.size) }), m.speed ? rate(m.speed) : "", m.left > 3 ? t("left", { t: time(m.left) }) : ""]).filter(Boolean).join("  ·  "));
    $(".text", li).hidden = !(m.status === "failed" && m.way === "out");
    put($(".text", li), t("send_retry"));
    const b = $(".icon", li);
    b.title = t(["sent", "failed"].includes(m.status) ? "dismiss" : "cancel");
    b.setAttribute("aria-label", b.title);
  });
  for (const li of had.values()) li.remove();
  if ($("#send").open) drawTargets();
}

/* ---------- the menu of a finished download ---------- */
/* With one device, one click does it. */
function sendItem(x) {
  const one = targets.length === 1 && !(targets[0].note === "send_update") && targets[0];
  return ["send_device", () => ifThere([x.id], "send", () => one ? sendNow(one, null, x) : openSend([], x)), false, one && t("send_named", { name: one.name.length > 26 ? one.name.slice(0, 24) + "…" : one.name })];
}
async function sendNow(device, what, task) {
  const r = await (task ? api.send_task(device.id, task.id) : api.send_files(device.id, what.map((f) => f.path)));
  if (r?.error) { toast(problem(r.error)); return false; }
  if (!device.here) toast(t("send_later"));
  return true;
}

/* ---------- the sheet ---------- */
function openSend(what, task = null) {
  sendWhat = what; sendTask = task;
  drawWhat(); drawTargets();
  if (!$("#send").open) $("#send").showModal();
}
function drawWhat() {
  const all = sendTask ? [{ name: sendTask.title, size: sendTask.size }] : sendWhat, few = all.slice(0, all.length > 4 ? 3 : 4);
  $("#send-what").replaceChildren(...few.map((f) => line(f.name, f.size > 0 ? size(f.size) : "")),
    ...(all.length > few.length ? [line(t("files", { n: all.length }), size(all.reduce((n, f) => n + Math.max(f.size, 0), 0)))] : []));
  $("#send-none").hidden = all.length > 0;
  $("#send-pick").hidden = !!sendTask;
  function line(a, b) {
    const li = document.createElement("li"), name = document.createElement("span"), small = document.createElement("small");
    name.textContent = name.title = a; small.textContent = b;
    li.append(name, small);
    return li;
  }
}
let targetsAs = "";
function drawTargets() {
  const some = sendTask || sendWhat.length, key = JSON.stringify([targets, !!some, lang]);
  if (key === targetsAs) return;
  targetsAs = key;
  $("#send-to").hidden = $("#send-add").hidden = false;
  $("#send-to").hidden = !targets.length;
  $("#send-add").hidden = targets.length > 0;
  put($("#send-note"), t(targets.length ? "send_local" : "send_no_device"));
  $("#send-to ul").replaceChildren(...targets.map((d) => {
    const li = document.createElement("li"), words = document.createElement("span"), small = document.createElement("small"), b = document.createElement("button");
    words.textContent = words.title = d.name; small.textContent = t(d.note);
    b.textContent = t("send");
    b.disabled = !some || d.note === "send_update";
    b.setAttribute("aria-label", t("send_named", { name: d.name }));
    b.onclick = async () => { b.disabled = true; if (await sendNow(d, sendWhat, sendTask)) closeSheet($("#send")); else b.disabled = false; };
    li.append(words, small, b);
    return li;
  }));
}
$("#open-send").onclick = () => openSend([]);
$("#send-pick").onclick = async () => { const f = await api.send_pick(); if (f.length) { sendWhat = f; drawWhat(); drawTargets(); } };
$("#send-add").onclick = () => { closeSheet($("#send")); openPair(); };

/* ---------- files dropped on the window ---------- */
const withFiles = (e) => [...e.dataTransfer?.types || []].includes("Files");
let over = 0;
addEventListener("dragover", (e) => {
  if (!withFiles(e)) return;
  e.dataTransfer.dropEffect = "copy";
  const items = [...e.dataTransfer.items || []];
  if (items.length && items.every((i) => i.type === "application/x-bittorrent")) return;     // those are downloaded
  document.body.dataset.drop = t("send_drop_over");
  clearTimeout(over);
  over = setTimeout(() => delete document.body.dataset.drop, 250);          // this event comes all the time, so silence is the end
});
async function dropFiles(e) {
  const files = [...e.dataTransfer.files];
  if (!files.length) return false;
  delete document.body.dataset.drop;
  const names = files.map((f) => f.name);
  window.chrome?.webview?.postMessageWithAdditionalObjects?.("FilesDropped", e.dataTransfer.files);      // the page may not know where they lie
  const found = await api.dropped(names);
  if (!found.length || $("dialog[open]:not(#send)")) return true;
  openSend(found);
  return true;
}
