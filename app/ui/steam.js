"use strict";
/* Steam downloads through all devices, see steam.py: the line above the list, and the words in the settings. */
let steamNeeds = false;                                 // Steam downloads through PinDown now
let steamAway = false;                                  // the hint was dismissed
const steamWords = (s) => {
  const more = { steam_refused: "steam_usual", steam_failed: "steam_usual", steam_apart: "steam_apart_note" }[s.note];
  return settings.steam !== "on" || !s.note ? t("steam_note") : more ? t(s.note) + (lang === "zh" ? "，" : ". ") + t(more) : t(s.note);
};
function drawSteam(s) {
  $("#steam-line").hidden = !s;
  steamNeeds = !!s && s.needed;
  if (!s) return;
  put($("#steam-note"), steamWords(s));
  const apart = !s.active && s.note === "steam_apart", box = $("#steam > div"), game = s.title !== "Steam";
  if (!apart) steamAway = false;
  $("#steam").hidden = !(s.active || apart && !steamAway);
  if ($("#steam").hidden) return;
  box.toggleAttribute("data-apart", apart);
  $(".bar", box).hidden = apart || !s.size;
  $(".icon", box).hidden = !apart;
  $(".bar i", box).style.transform = `translateX(${(s.size ? s.done / s.size - 1 : 0) * 100}%)`;
  put($(".title", box), apart ? t("steam_apart") : s.title);
  put($(".percent", box), apart || !s.size ? "" : Math.floor(s.done / s.size * 100) + "%");
  put($(".meta", box), (apart ? [t("steam_apart_note")] : [game ? "Steam" : "", s.size ? t("of", { a: size(s.done), b: size(s.size) }) : "", rate(s.speed),
    s.left ? t("left", { t: time(s.left) }) : ""]).filter(Boolean).join("  ·  "));
}
$("#steam .icon").onclick = () => { steamAway = true; $("#steam").hidden = true; };
