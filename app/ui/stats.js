"use strict";
/* The totals in Settings > General, see stats.py. */
let statsNow = null, statsSure = 0;                     // what was read last; the timer of "Confirm reset"
function drawStats() {
  if (!statsNow) return;
  put($("#stats-reset"), t(statsSure ? "stats_reset_confirm" : "stats_reset"));
  const columns = [statsNow.month, statsNow.last, statsNow.all];
  const rows = [["stats_bytes", (c) => size(c.bytes)]];
  // What never happened is not listed: no time saved, no share of other devices.
  if (statsNow.all.saved) rows.push(["stats_saved", (c) => c.saved ? gained(c.saved) : "—"]);
  if (statsNow.all.other) rows.push(["stats_other", (c) => !c.bytes ? "—" : c.other && c.other / c.bytes < .01 ? "<1%" : Math.round(c.other / c.bytes * 100) + "%"]);
  const cell = (tag, words) => { const c = document.createElement(tag); c.textContent = words; return c; };
  const line = (cells) => { const r = document.createElement("tr"); r.append(...cells); return r; };
  $("#stats table").replaceChildren(line([cell("td", ""), ...["stats_month", "stats_last", "stats_all"].map((k) => cell("th", t(k)))]),
    ...rows.map(([name, value]) => line([cell("th", t(name)), ...columns.map((c) => cell("td", value(c)))])));
}
const askStats = async (what = "totals") => { statsNow = await api[what](); drawStats(); };
const unsure = () => { clearTimeout(statsSure); statsSure = 0; };
$("#open-settings").addEventListener("click", () => { unsure(); askStats(); });
for (const r of $$("[name=language]")) r.addEventListener("change", drawStats);
$("#stats-reset").onclick = () => {                     // pressed twice, so that nothing is lost by accident
  const sure = statsSure;
  unsure();
  if (sure) return askStats("totals_reset");
  statsSure = setTimeout(() => { statsSure = 0; drawStats(); }, 4000);
  drawStats();
};
