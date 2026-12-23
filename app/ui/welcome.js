"use strict";
/* The main window's part in connecting a browser: the question at the first start, and what the settings say.
   The steps themselves have a small window of their own, see guide.js. */
function drawBrowsers() {
  const names = { edge: "Microsoft Edge", chrome: "Google Chrome" };
  const all = settings.browsers.split(",").filter((b) => names[b]).map((b) => names[b]);
  put($("#extension-note"), all.length ? t("connected_to", { names: all.join(lang === "zh" ? "、" : ", ") }) : t(settings.browser_seen === "on" ? "connected" : "not_connected"));
  put($("#welcome-language"), lang === "zh" ? "English" : "中文");
}
/* Called by the program when the extension of another browser has called. */
window.browsersChanged = async () => { Object.assign(settings, (await api.boot()).settings); drawBrowsers(); if ($("#welcome").open) closeSheet($("#welcome")); };

let wanted = false;                                     // the user said yes
async function welcome() {
  const first = await api.guide_first();
  if (!first) return;
  $("#welcome-browsers").replaceChildren(...first.browsers.filter(Boolean).map((src) => Object.assign(new Image(), { src, alt: "" })));
  $("#welcome .link").hidden = !$("#welcome-browsers").firstChild;
  $("#welcome").showModal();
}
/* However it was closed: it does not come back. */
function welcomed() {
  api.set("startup_told", "on");                        // the choice about it was in the sheet
  if (wanted) api.guide_open();
  else { api.guide_answered(); if (settings.browser_seen !== "on") toast(t("guide_later")); }
  wanted = false;
}
$("#welcome-yes").onclick = () => { wanted = true; closeSheet($("#welcome")); };
$("#welcome-language").onclick = () => $(`[name=language][value=${lang === "zh" ? "en" : "zh"}]`).click();
$("#connect-browser").onclick = () => { closeSheet($("#settings")); api.guide_open(); };
