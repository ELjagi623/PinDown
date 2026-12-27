"use strict";
/* Checksums that the user pastes: the field for a new download, and the sheet "Verify file". See checksum.py. */
const kindName = (value) => ({ md5: "MD5", sha1: "SHA-1", sha256: "SHA-256", sha512: "SHA-512" })[String(value).split(":")[0]] || "";
const differs = (x) => x.check === "mismatch" ? t("checksum_differs") : "";
const checked = (x) => differs(x) || t("checksum_matches", { kind: kindName(x.checksum) });

/* A field that grows with what is pasted into it; Enter alone does not start a new line. */
const fitSum = (el) => { el.style.height = ""; if (el.value) el.style.height = Math.min(el.scrollHeight, 100) + "px"; };
function sumField(el, changed, enter) {
  el.oninput = () => { fitSum(el); changed(); };
  el.onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); enter(); } };
}

/* ---------- a new download ---------- */
function sumError(e) { const s = $("#sum-error"); s.hidden = !e; put(s, problem(e)); }
/* Only for a single file; torrents and videos in parts have nothing to compare. */
function drawSum() {
  $("#sum-line").hidden = !(check.state === "ok" && !check.all && !check.torrent && !check.stream && !relink && pickedFiles().length === 1);
}
function resetSum() { $("#sum").value = ""; $("#sum").style.height = ""; sumError(null); $("#sum-line").hidden = true; }
/* What the new download gets: "" for none, null if what is in the field cannot be used. */
async function takeSum(picks) {
  if ($("#sum-line").hidden || !$("#sum").value.trim()) return "";
  const file = check.files[picks[0]];
  const r = await api.checksum_read($("#sum").value, [file.name, check.files.length > 1 ? "" : $("#name").value.trim()]);
  sumError(r.error);
  if (r.error) $("#sum").focus();
  return r.error ? null : r.value;
}
sumField($("#sum"), () => sumError(null), () => $("#take").click());

/* ---------- a finished download ---------- */
let verify = null;                  // {id, again, ask}: the sheet that is open
const verifyItem = (x) => ifThere([x.id], "verify", () => openVerify(x.id));

function saidVerify(kind, words = "", note = "") {
  const s = $("#verify-said");
  s.hidden = !words;
  s.dataset.kind = kind;
  put($("b", s), words);
  put($("span", s), note);
}
function drawVerify({ check: result = "", kind = "", sum = "", busy = null, error = null } = {}) {
  if (error) saidVerify("bad", problem(error));
  else if (result === "mismatch") saidVerify("bad", t("checksum_differs"), verify.again ? t("checksum_differs_note") : "");
  else if (result === "ok") saidVerify("good", t("checksum_matches", { kind: kindName(kind) }));
  else saidVerify("");
  $("#verify-busy").hidden = busy === null;
  put($("#verify-busy b"), busy === null ? "" : Math.floor(busy * 100) + "%");
  $("#verify-busy i").style.width = (busy || 0) * 100 + "%";
  $("#verify-file").hidden = !sum;
  put($("#verify-file code"), sum);
  $("#verify-go").disabled = busy !== null;
  $("#verify-again").hidden = !(result === "mismatch" && verify.again);
  $("#verify-again").disabled = busy !== null;
  put($("#verify [data-close]"), t(sum || result ? "done" : "cancel"));
}
async function openVerify(id) {
  const info = await api.checksum_info(id);
  if (info.error) { toast(problem(info.error)); return; }
  verify = { id, again: info.again, ask: 0 };
  const field = $("#verify-sum"), d = $("#verify");
  field.value = info.value;
  put($("#verify-name"), info.name);
  $("#verify-name").title = info.name;
  drawVerify({ check: info.check, kind: byId(id)?.checksum });
  if (d.classList.contains("leaving")) { clearTimeout(d.leaving); d.classList.remove("leaving"); }
  if (!d.open) d.showModal();
  fitSum(field);                                    // it can only be measured once it is there
  field.focus();
}
/* The sheet leaves, or another value is there: what runs is of no use any more. */
function stopVerify() {
  if (!verify) return;
  if (verify.ask > 0) api.checksum_stop();
  if (verify.fetch) api.fetch_stop(verify.fetch);
  verify.ask = verify.fetch = 0;
}
async function runVerify() {
  const mine = verify;
  if (!mine || mine.ask || $("#verify-go").disabled) return;
  mine.ask = -1;                                    // being asked for
  const r = await api.checksum_start(mine.id, $("#verify-sum").value);
  if (verify !== mine || mine.ask !== -1) { if (r.ask) api.checksum_stop(); return; }
  if (r.error) { mine.ask = 0; drawVerify({ error: r.error }); return; }
  mine.ask = r.ask;
  drawVerify({ busy: 0 });
  while (verify === mine && mine.ask === r.ask) {
    const s = await api.checksum_state(r.ask);
    if (verify !== mine || mine.ask !== r.ask) return;
    if (s.sha256 || s.error) {
      mine.ask = 0;
      rev = 0;                                      // the list shows it
      drawVerify(s.error ? { error: s.error } : { sum: s.sha256, kind: s.kind, check: s.match === null ? "" : s.match ? "ok" : "mismatch" });
      return;
    }
    drawVerify({ busy: s.total ? s.done / s.total : 0 });
    await new Promise((done) => setTimeout(done, 150));
  }
}
sumField($("#verify-sum"), () => { stopVerify(); drawVerify(); }, runVerify);
$("#verify-go").onclick = runVerify;
$("#verify-copy").onclick = () => {
  const box = document.createElement("textarea"), value = $("#verify-file code").textContent;
  box.value = value;
  $("#verify").append(box);
  box.select();
  api.own_copy(value);
  document.execCommand("copy");
  box.remove();
  toast(t("checksum_copied"));
};
/* The new file takes the place of this one only when it is complete. */
$("#verify-again").onclick = async () => {
  const mine = verify, button = $("#verify-again");
  stopVerify();
  button.disabled = $("#verify-go").disabled = true;
  saidVerify("", t("check_link"));
  const r = await api.fetch_again(mine.id, mine.fetch = ++goneAsk, true);
  if (verify !== mine || !$("#verify").open) return;
  mine.fetch = 0;
  if (r.error) { drawVerify({ error: r.error, check: "mismatch" }); return; }
  closeSheet($("#verify"));
  if (r.id) added(r);
};
