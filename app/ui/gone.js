"use strict";
/* A finished download whose files were deleted or moved afterwards: one question, whichever way led to it. It does what was asked
   for when everything is there; else it offers to remove the record or to download again. See gone.py. */
let goneAsk = 0, goneBusy = false;
const folderAnyway = new Set();                 // some of their files are missing, and the user wants the folder all the same
const usually = { open: (some) => act(api.open_file(some[0])), show: (some) => act(api.show_file(some[0])) };

/* `go`, unless files are missing that it needs. */
async function ifThere(some, action, go = () => usually[action](some)) {
  const r = await api.gone(some, action);
  if (!r) { go(); return; }
  const [one] = r.items;
  if (action === "show" && r.items.length === 1 && one.missing < one.count && folderAnyway.has(one.id)) { go(); return; }
  askGone(r.items, action, go);
}

/* `first` is the recommended button, `second` the other one, `also` the lesser ways: each is [words, what it does]. */
function drawGone({ title, name = "", text = "", bad = false, first, second = null, also = [] }) {
  const d = $("#gone"), button = (b, way) => { b.hidden = !way; if (way) { put(b, way[0]); b.onclick = way[1]; } };
  put($("h2", d), title);
  put($("#gone-name"), name);
  $("#gone-name").title = name;
  put($("#gone-text"), text);
  $("#gone-text").classList.toggle("bad", bad);
  $("#gone-name").hidden = !name;
  $("#gone-text").hidden = !text;
  button($("#gone-first"), first);
  button($("#gone-second"), second);
  $("#gone-also").replaceChildren(...also.map((way) => {
    const b = document.createElement("button");
    b.className = "text";
    button(b, way);
    return b;
  }));
  $("#gone-also").hidden = !also.length;
  busyGone("");
  if (d.classList.contains("leaving")) { clearTimeout(d.leaving); d.classList.remove("leaving"); }
  if (!d.open) d.showModal();
  $("#gone-first").focus();
}
function busyGone(words) {
  goneBusy = !!words;
  $("#gone-busy").hidden = !words;
  put($("#gone-busy span"), words);
  for (const b of $$("#gone-first, #gone-second, #gone-also button")) b.disabled = goneBusy;
}
/* The sheet leaves: a check that is under way must not start anything. */
function stopFetch() {
  if (goneBusy) api.fetch_stop(goneAsk);
  goneAsk++;
  goneBusy = false;
}
const asEntries = (items) => items.map((x) => byId(x.id) || x);
function dropRecords(items) { closeSheet($("#gone")); takeOff(asEntries(items)); }        // with "Undo", like every removal

function askGone(items, action, go) {
  stopFetch();                  // a check for an earlier question must not write over this one
  const away = items.filter((x) => x.drive), here = items.filter((x) => !x.drive);
  if (!here.length) {             // perhaps nothing was deleted: the drive is just not there
    drawGone({ title: t("gone_away"), name: items.length > 1 ? t("gone_count", { n: items.length }) : items[0].title,
      text: t("gone_away_text", { drive: items[0].drive }),
      first: [t("send_retry"), () => { closeSheet($("#gone")); ifThere(items.map((x) => x.id), action, go); }],
      second: [t("gone_remove"), () => dropRecords(items)] });
    return;
  }
  const one = items.length === 1 && here[0], some = one && one.missing < one.count, can = here.filter((x) => x.again), words = [];
  if (some) words.push(t("gone_some", { n: one.missing, count: one.count }));
  if (!one) words.push(t("gone_many", { n: here.length }));
  if (one && !one.again) words.push(t("gone_received", { name: one.source }));
  if (!one && can.length < here.length) words.push(t("gone_no_again", { n: here.length - can.length }));
  if (away.length) words.push(t("gone_many_away", { n: away.length }));
  if (one && one.unpacked) words.push(t("gone_unpacked"));
  const remove = [t("gone_remove"), () => dropRecords(here)], fetch = [t(some ? "gone_missing" : "again"), () => fetchGone(can)];
  const folder = some && action === "show" && [t("show_folder"), () => { folderAnyway.add(one.id); closeSheet($("#gone")); go(); }];
  drawGone({ title: t(some ? "gone_title_some" : "gone_title"), name: one ? one.title : "", text: words.join(lang === "zh" ? "" : " "),
    first: can.length ? fetch : remove, second: folder || (can.length ? remove : null), also: folder ? [remove] : [] });
}

/* One after the other; what cannot be had again stays on the list as it was. */
async function fetchGone(items) {
  const ask = ++goneAsk, failed = [];
  let started = null;
  for (const [i, x] of items.entries()) {
    busyGone(t("check_link") + (items.length > 1 ? `  ${i + 1}/${items.length}` : ""));
    const r = await api.fetch_again(x.id, ask);
    if (ask !== goneAsk) return;                // cancelled
    if (r.error) failed.push({ ...x, error: r.error });
    else started ||= r.id;
  }
  busyGone("");
  if (started) added({ id: started });
  if (!failed.length) { closeSheet($("#gone")); return; }
  const [x] = failed, one = failed.length === 1;
  const retry = [t("send_retry"), () => fetchGone(failed)], remove = [t("gone_remove"), () => dropRecords(failed)];
  const page = one && x.page && [t("open_page"), () => { closeSheet($("#gone")); api.open_page(x.id); }];
  const link = one && !x.torrent && [t("new_link"), () => { closeSheet($("#gone")); openNew("", byId(x.id) || x); $("#take").textContent = t("download"); }];
  const signIn = page && x.error.key === "sign_in_again";         // trying again alone would not help
  drawGone({ title: t("gone_failed"), name: one ? x.title : t("gone_count", { n: failed.length }), text: problem(x.error), bad: true,
    first: signIn ? page : retry, second: remove, also: [signIn ? retry : page, link].filter(Boolean) });
}
/* A key that is held down, coming from the list, must not answer. */
$("#gone").onkeydown = (e) => { if (e.repeat && ["Enter", " "].includes(e.key)) e.preventDefault(); };
