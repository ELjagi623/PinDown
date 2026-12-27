/* The subtitles that are saved beside a video. */
const languageName = (code) => { try { return new Intl.DisplayNames([lang], { type: "language" }).of(code); } catch { return code; } };
function subtitleName(o, all) {
  const name = o.label || languageName(o.key.split(".")[0]);
  const twin = all.some((p) => p !== o && p.label === o.label && p.forced === o.forced && (o.label || p.key.split(".")[0] === o.key.split(".")[0]));
  return name + (o.forced ? comma() + t("subtitles_forced") : "") + (twin ? ` (${o.key})` : "");
}
/* What was chosen last, also if this video writes "en" and the last one "en-US". */
function usualSubtitle(all) {
  const last = settings.subtitles || "", near = (a, b) => a.startsWith(b + "-") || b.startsWith(a + "-");
  return last === "*" || all.some((o) => o.key === last) ? last : all.find((o) => near(o.key, last))?.key || "";
}
function offerSubtitles() {
  const all = check.stream?.subtitles || [], usual = usualSubtitle(all);
  $("#subtitles").replaceChildren(...[["", t("subtitles_none")], ...all.map((o) => [o.key, subtitleName(o, all)]), ...(all.length > 1 || usual === "*" ? [["*", t("subtitles_all")]] : [])]
    .map(([key, name]) => new Option(name, key, false, key === usual)));
  drawSubtitles();
}
function drawSubtitles() { $("#subtitles-line").hidden = !check.stream?.subtitles?.length || $("#quality").value === "audio"; }
/* The choice is remembered when it is used, like the place of a model. */
function takeSubtitles() {
  if ($("#subtitles-line").hidden) return null;
  const v = $("#subtitles").value;
  if (v !== (settings.subtitles || "")) { settings.subtitles = v; api.set("subtitles", v); }
  return v;
}
