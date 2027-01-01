"use strict";
/* Netdisks, see the folder netdisk: the sheet with the files, the page in the settings, and the entry in the side bar. */
const PAN_ROW = 44;                     // the height of a file, see pan.css
/* key: the netdisk; url "": the user's own files; path: the folders that lead here; picked: what is chosen in this folder. */
const pan = { key: "", url: "", code: "", path: [], items: null, picked: new Set(), keep: null, cache: new Map(), seq: 0, folder: null, retry: null };
let panAll = [], panLang = "", panSigning = "", panRun = 0;

const panFind = (key) => panAll.find((p) => p.key === key);
const panName = (key) => panFind(key)?.name || "";
async function panAccounts() {
  const r = await api.pan_list();
  if (r?.error) toast(problem(r.error)); else panAll = r;
  panLang = lang;                       // the names come in the language of the program
}

/* ---------- the sheet ---------- */
/* `share`: {key, url, code} of a link somebody shared; without it, the user's own files. */
async function openPan(share) {
  const d = $("#pan"), n = ++pan.seq;
  Object.assign(pan, { key: share?.key || "", url: share?.url || "", code: share?.code || "", path: [], items: null, keep: null, folder: null });
  pan.picked.clear(); pan.cache.clear();
  $("#pan-link").value = pan.url;
  $("#pan-pwd").value = pan.code;
  panFields();
  panView("loading");
  panPlace();
  if (d.classList.contains("leaving")) { clearTimeout(d.leaving); d.classList.remove("leaving"); }
  if (!d.open) d.showModal();
  d.focus();
  await panAccounts();
  if (n !== pan.seq) return;
  panChoices();
  panLoad();
}
window.openPan = openPan;

/* The netdisks to choose from, those that are signed in first. */
function panChoices() {
  $("#pan-choose").replaceChildren(...[...panAll].sort((a, b) => b.signed - a.signed).map((p) => {
    const li = document.createElement("li");
    li.innerHTML = '<button type="button" class="quiet"><span></span><small></small></button>';
    $("span", li).textContent = p.name;
    $("small", li).textContent = p.signed ? p.account || t("pan_signed") : t("pan_signed_out");
    $("button", li).onclick = () => { pan.key = p.key; panMine(); };
    return li;
  }));
}
function panFields() {
  const link = !!$("#pan-link").value.trim();
  $("#pan-go").hidden = !link;
  $("#pan-paste").hidden = link;
  $("#pan-clear").hidden = !link && !pan.url;
}
const panPlace = () => put($("#pan-folder"), pan.folder || settings.folder + (settings.sort === "on" ? comma() + t("by_type") : ""));

/* What stands in the middle: the netdisks to choose from, the files, or why there are none. */
function panView(view, error) {
  const choose = view === "choose";
  $("#pan-choose").hidden = !choose;
  $("#pan-files").hidden = view !== "list";
  $("#pan-state").hidden = choose || view === "list";
  $("#pan-take").hidden = view !== "list";
  $("#pan-back").hidden = choose;
  put($("#pan-title"), (!choose && panName(pan.key)) || t("pan"));
  if (choose || view === "list") return;
  const b = $("#pan-state button"), check = error?.key === "pan_verify", signIn = view === "login" || check;
  $("#pan-state .mark").hidden = !["loading", "waiting"].includes(view);
  put($("#pan-state p"), view === "loading" ? t("pan_loading") : view === "waiting" ? t("pan_wait") : view === "error" ? problem(error) : view === "login" ? t("pan_login") : "");
  b.hidden = !["login", "error"].includes(view);
  put(b, view === "login" ? t("sign_in") : signIn ? t("pan_verify_do") : t("retry"));
  b.onclick = signIn ? () => panSignIn(pan.key, check) : () => pan.retry();
}
function panFail(error) {
  pan.items = null;
  if (error.key === "pan_login") {                      // it has ended: what the list says about it may be old
    panView("login");
    panAccounts().then(panChoices);
    return;
  }
  if (error.key === "pan_code") pan.retry = () => panSubmit($("#pan-link").value);      // with the code as it is now typed
  panView("error", error);
  if (error.key === "pan_code") $("#pan-pwd").focus();
}

/* The folder that `pan.path` leads to. What was read once is shown at once. */
async function panLoad() {
  const n = ++pan.seq, here = pan.path.at(-1)?.ref ?? null, at = JSON.stringify(here);
  pan.items = null;
  pan.picked.clear();
  pan.retry = panLoad;
  panFields();
  if (!pan.url && !pan.key) { panChoices(); return panView("choose"); }
  if (panSigning && panSigning === pan.key) return panView("waiting");
  if (!pan.url && !panFind(pan.key)?.signed) return panView("login");
  let items = pan.cache.get(at);
  if (!items) {
    panView("loading");
    const r = await api.pan_files(pan.key, pan.url, pan.code, here);
    if (n !== pan.seq) return;
    if (r.error) return panFail(r.error);
    pan.cache.set(at, items = r.items);
  }
  pan.items = items;
  if (pan.keep) pan.picked = new Set(items.filter((x) => pan.keep.has(x.id)));      // what was chosen before signing in
  pan.keep = null;
  panView("list");
  panPath();
  $("#pan-scroll").hidden = !items.length;
  $("#pan-none").hidden = !!items.length;
  $("#pan-copy").hidden = !pan.url;             // a shared file may have to be saved into one's own netdisk first
  panRows(true);
  panCount();
}
/* A link was pasted or typed. */
async function panSubmit(text = $("#pan-link").value) {
  if (!text.trim()) return;
  const n = ++pan.seq;
  pan.retry = () => panSubmit(text);
  panView("loading");
  const r = await api.pan_open(text);
  if (n !== pan.seq) return;
  if (r.error) return panFail(r.error);
  Object.assign(pan, { key: r.key, url: r.url, code: $("#pan-pwd").value.trim() || r.code || "", path: [], keep: null });
  pan.cache.clear();
  $("#pan-link").value = pan.url;
  $("#pan-pwd").value = pan.code;
  panChoices();
  panLoad();
}
function panMine() {
  Object.assign(pan, { url: "", code: "", path: [], keep: null });
  pan.cache.clear();
  $("#pan-link").value = $("#pan-pwd").value = "";
  panLoad();
}

/* The way here, with the top and the last two folders when there are many. */
function panPath() {
  const all = [{ name: t(pan.url ? "pan_share" : "pan_mine") }, ...pan.path].map((f, i) => ({ name: f.name, i }));
  const shown = all.length > 3 ? [all[0], { name: "…", i: all.length - 3 }, ...all.slice(-2)] : all;
  $("#pan-path").replaceChildren(...shown.flatMap(({ name, i }, n) => {
    const here = i === all.length - 1, e = document.createElement(here ? "b" : "button");
    e.textContent = e.title = name;
    if (!here) { e.type = "button"; e.className = "text"; e.onclick = () => { pan.path.length = i; panLoad(); }; }
    return n ? [Object.assign(document.createElement("i"), { innerHTML: icon("next") }), e] : [e];
  }));
}
/* Only the files that can be seen are on the page, so that a folder with thousands of them is as quick as any. */
function panRows(fresh) {
  const box = $("#pan-scroll"), list = $("ul", box), items = pan.items || [];
  if (fresh) { list.replaceChildren(); list.style.height = items.length * PAN_ROW + "px"; box.scrollTop = 0; }
  const first = Math.max(0, Math.floor(box.scrollTop / PAN_ROW) - 6), last = Math.min(items.length, Math.ceil((box.scrollTop + box.clientHeight) / PAN_ROW) + 6);
  const there = new Set();
  for (const li of [...list.children]) if (li.dataset.n < first || li.dataset.n >= last) li.remove(); else there.add(+li.dataset.n);
  for (let n = first; n < last; n++) {
    if (there.has(n)) continue;
    const x = items[n], li = document.createElement("li");
    li.dataset.n = n;
    li.style.top = n * PAN_ROW + "px";
    li.innerHTML = `<input type="checkbox"><button type="button">${icon(x.folder ? "folder" : "other")}<span></span><small></small>${x.folder ? icon("next") : ""}</button>`;
    li.classList.toggle("dir", !!x.folder);
    $("input", li).checked = pan.picked.has(x);
    $("input", li).setAttribute("aria-label", x.name);
    $("button", li).title = $("span", li).textContent = x.name;
    $("small", li).textContent = x.folder ? "" : size(x.size);
    list.insertBefore(li, list.children[n - first] || null);
  }
}
function panCount() {
  const all = pan.items || [], some = all.filter((x) => pan.picked.has(x)), total = some.reduce((n, x) => n + Math.max(x.size, 0), 0);
  const unknown = !total || some.some((x) => x.folder && !(x.size > 0));              // what a folder holds is not always said
  put($("#pan-count"), !some.length ? t("pan_count", { n: all.length }) : unknown ? t("chosen", { n: some.length }) : t("selected", { n: some.length, size: size(total) }));
  const box = $("#pan-all");
  box.checked = all.length > 0 && some.length === all.length;
  box.indeterminate = some.length > 0 && some.length < all.length;
  box.disabled = !all.length;
  $("#pan-take").disabled = !some.length;
}
function panPick(li, on) {
  const x = pan.items[li.dataset.n];
  if (on) pan.picked.add(x); else pan.picked.delete(x);
  $("input", li).checked = on;
  panCount();
}
$("#pan-scroll ul").onchange = (e) => panPick(e.target.closest("li"), e.target.checked);
$("#pan-scroll ul").onclick = (e) => {
  const li = e.target.closest("li");
  if (!li || e.target.closest("input")) return;
  const x = pan.items[li.dataset.n];
  if (x.folder) { pan.path.push({ name: x.name, ref: x.ref }); panLoad(); }
  else panPick(li, !pan.picked.has(x));
};
$("#pan-all").onchange = (e) => {
  pan.picked = new Set(e.target.checked ? pan.items : []);
  for (const b of $$("#pan-scroll input")) b.checked = e.target.checked;
  panCount();
};
$("#pan-scroll").onscroll = () => panRows();
new ResizeObserver(() => panRows()).observe($("#pan-scroll"));

$("#pan-back").onclick = () => { pan.key = ""; panMine(); };
$("#pan-form").onsubmit = (e) => { e.preventDefault(); panSubmit(); };
$("#pan-link").oninput = () => {
  if (pan.url && $("#pan-pwd").value === pan.code) $("#pan-pwd").value = "";        // that code belongs to the link before
  panFields();
};
$("#pan-link").onpaste = (e) => {                       // the whole text, which may hold the code as well
  const words = e.clipboardData.getData("text/plain").trim();
  if (!words) return;
  e.preventDefault();
  $("#pan-link").value = words.replace(/\s+/g, " ");
  $("#pan-pwd").value = "";
  panFields();
  panSubmit(words);
};
$("#pan-paste").onclick = async () => {
  const words = (await api.pan_clipboard()).trim();
  if (!words) return;
  $("#pan-link").value = words.replace(/\s+/g, " ");
  $("#pan-pwd").value = "";
  panFields();
  panSubmit(words);
};
$("#pan-clear").onclick = panMine;
$("#pan-change").onclick = async () => {
  const p = await api.pick_folder(pan.folder || settings.folder);
  if (p) { pan.folder = p; panPlace(); }
};
$("#pan-take").onclick = async () => {
  const b = $("#pan-take"), some = pan.items.filter((x) => pan.picked.has(x));
  if (!some.length) return;
  b.disabled = true;
  put(b, t("pan_adding"));
  const n = pan.seq, r = await api.pan_download(pan.key, pan.url, pan.code, some.map((x) => x.ref), pan.folder);
  put(b, t("download"));
  b.disabled = false;
  if (n !== pan.seq) return added(r);                   // something else is shown by now
  if (["pan_login", "pan_verify"].includes(r.error?.key)) {        // a share can be seen without signing in, but not downloaded
    pan.keep = new Set(some.map((x) => x.id));
    pan.retry = panLoad;
    return panFail(r.error);
  }
  added(r);
  if (!r.error) closeSheet($("#pan"));
};

/* ---------- signing in ---------- */
/* The site's own page opens in a window; PinDown only waits until it is closed or the user is signed in. `check`: the site
   wants to see that a person is there. */
async function panSignIn(key, check) {
  const mine = ++panRun;
  panSigning = key;
  if ($("#pan").open && pan.key === key) { pan.seq++; panView("waiting"); }
  if ($("#settings").open) drawPanAccounts();
  const r = await api.pan_login(key, !!check);
  if (r?.error) toast(problem(r.error));
  else for (;;) {
    await new Promise((go) => setTimeout(go, 1000));
    const s = await api.pan_login_state();
    if (mine !== panRun) return;
    if (s.error) toast(problem(s.error));
    if (s.done || s.key !== key) break;
  }
  if (mine !== panRun) return;
  panSigning = "";
  await panAccounts();
  if ($("#settings").open) drawPanAccounts();
  if ($("#pan").open && pan.key === key) {
    pan.cache.clear();
    panChoices();
    panLoad();              // also without a sign-in: a share may be seen without one
  }
}

/* ---------- the page in the settings ---------- */
async function drawPanAccounts() {
  await panAccounts();
  $("#pan-accounts").replaceChildren(...panAll.map((p) => {
    const li = document.createElement("li"), waiting = panSigning === p.key;
    li.className = "line";
    li.innerHTML = '<div class="grow"><span></span><small></small></div><button type="button" class="text"></button>';
    $("span", li).textContent = p.name;
    $("small", li).textContent = p.signed ? p.account || t("pan_signed") : t("pan_signed_out");
    const b = $("button", li);
    b.textContent = t(waiting ? "pan_wait" : p.signed ? "sign_out" : "sign_in");
    b.disabled = waiting;
    b.setAttribute("aria-label", `${b.textContent} ${p.name}`);
    b.onclick = p.signed ? async () => { await act(api.pan_logout(p.key)); pan.cache.clear(); drawPanAccounts(); } : () => panSignIn(p.key);
    return li;
  }));
}

/* ---------- the entry in the side bar ---------- */
const navPlain = buildNav;                              // see more.js, which builds the side bar anew when it differs
buildNav = () => {
  navPlain();
  if ($("#open-pan")) return;
  const b = document.createElement("button");
  b.id = "open-pan";
  b.innerHTML = icon("cloud") + "<span></span>";
  $("span", b).textContent = b.title = t("pan");
  $('nav [data-view="finished"]').after(b);
};
