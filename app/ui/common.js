"use strict";
/* Shared by the main window and the small card. */
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
let api, text, lang = "en", system = "windows";

/* Some words are different on a Mac: "trash_mac" instead of "trash". */
const t = (key, values = {}) => (text[lang][`${key}_${system}`] || text[lang][key] || key).replace(/\{(\w+)\}/g, (_, k) => values[k] ?? "");
const size = (n) => n < 0 ? "" : n >= 999.5e6 ? (n / 1e9).toFixed(2) + " GB" : n >= 1e6 ? Math.round(n / 1e6) + " MB" : n ? Math.max(1, Math.round(n / 1e3)) + " KB" : "0 MB";
const rate = (n) => (n / 1e6).toFixed(n >= 99.95e6 ? 0 : 1) + " MB/s";
const about = (n, stream) => stream && n > 0 ? t("about", { n: size(n) }) : size(n);      // the size of a video in parts is an estimate
const comma = () => lang === "zh" ? "，" : ", ";
const problem = (e) => e ? t(e.key, e.values) : "";
function time(s, exact) {
  if (exact && s >= 60 && s < 3600) return `${Math.floor(s / 60)} ${t("minute")} ${Math.floor(s % 60)} ${t("second")}`;
  if (s < 60) return `${Math.max(1, Math.round(s))} ${t("second")}`;
  const m = Math.round(s / 60);
  return m < 60 ? `${m} ${t("minute")}` : `${Math.floor(m / 60)} ${t("hour")} ${m % 60} ${t("minute")}`;
}
/* The time that other devices have saved, rounded down. */
function gained(s) {
  const m = Math.floor(s / 60);
  return m < 1 ? t("seconds", { n: Math.floor(s / 10) * 10 }) : m < 60 ? t("minutes", { n: m }) : t("hours", { h: Math.floor(m / 60), n: m % 60 });
}
/* What a link holds, in a few words. */
const contents = (o) => o.note ? o.note : o.live ? t("live") : o.count === 1 ? about(o.size, o.stream) : t("files", { n: o.count }) + (o.variants ? "" : comma() + size(o.size));
const put = (el, value) => { if (el.textContent !== value) el.textContent = value; };

function whenReady(start) {
  if (window.pywebview?.api?.boot) start(); else window.addEventListener("pywebviewready", start, { once: true });
}
