"use strict";
{                               // a block of its own: Safari refuses names that the browser uses itself
/* What the person sees. The ball is drawn in join-ball.js, the work is done in join-work.js. */
const TEXT = {
  en: {
    connect: ["Connecting", ""],
    ask: ["Turn off mobile data", "PinDown uses Wi-Fi only."],
    ask_plain: ["Multi-device download", "This device downloads parts of the files for the computer."],
    step1: "Turn on Airplane Mode", step2: "Turn on Wi-Fi", go: "Continue", go_plain: "Start",
    ready: ["Standby", "Joins when the computer starts a multi-device download."],
    helping: ["Downloading", ""],
    checking: ["Verifying the network", "The download starts once verification is complete."],
    other: ["Different network", "The download is suspended. Turn off any VPN or iCloud Private Relay."],
    unknown: ["Unable to verify the network", "The download is suspended until verification is complete."],
    mobile: ["Mobile data detected", "Connect to the same Wi-Fi network as the computer."],
    away: ["Connecting to the computer", "Make sure that PinDown is running and both devices are on the same Wi-Fi network."],
    bye: ["PinDown is not running", "Start PinDown on the computer to continue."],
    expired: ["QR code expired", "Scan the new QR code on the computer."],
    old: ["Unsupported browser", "iOS 15 or later is required."],
    inside: ["Open in a browser", "Select Safari or your browser from the menu at the top right."],
    site: "This website supports downloads on the computer only.",
    bright: "Keep the screen on", foot: "Keep this page in the foreground.", left: "{t} left", done: "{n} downloaded", h: "h", m: "min", s: "s", and: " · ",
  },
  zh: {
    connect: ["正在连接", ""],
    ask: ["关闭移动数据", "PinDown 仅使用 Wi-Fi。"],
    ask_plain: ["协同下载", "此设备将协助电脑下载部分文件内容。"],
    step1: "开启飞行模式", step2: "开启 Wi-Fi", go: "继续", go_plain: "开始",
    ready: ["待命", "电脑发起协同下载时自动加入。"],
    helping: ["正在下载", ""],
    checking: ["正在验证网络", "验证通过后开始下载。"],
    other: ["网络不一致", "下载已暂停，请关闭 VPN 或 iCloud 专用代理。"],
    unknown: ["无法验证网络", "验证通过前不会下载任何内容。"],
    mobile: ["检测到移动数据", "请连接与电脑相同的 Wi-Fi。"],
    away: ["正在连接电脑", "请确认 PinDown 正在运行，且两台设备连接同一 Wi-Fi。"],
    bye: ["PinDown 未运行", "请在电脑上启动 PinDown。"],
    expired: ["二维码已过期", "请扫描电脑上的新二维码。"],
    old: ["浏览器不受支持", "需要 iOS 15 或更高版本。"],
    inside: ["请在浏览器中打开", "从右上角菜单中选择 Safari 或其他浏览器。"],
    site: "此网站仅支持电脑下载。",
    bright: "保持屏幕常亮", foot: "请保持此页面在前台显示。", left: "剩余 {t}", done: "已下载 {n}", h: "小时", m: "分钟", s: "秒", and: " · ",
  },
};
const $ = (s) => document.querySelector(s), agent = navigator.userAgent;
const lang = /^zh/i.test(navigator.language) ? "zh" : "en", T = TEXT[lang];
document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";

const ipad = /iPad/.test(agent) || /Macintosh/.test(agent) && navigator.maxTouchPoints > 1;
const apple = ipad || /iPhone|iPod/.test(agent), android = /Android/.test(agent), hand = apple || android;
const name = ipad ? "iPad" : apple ? "iPhone" : android ? "Android" : /Mac/.test(agent) ? "Mac" : /Windows/.test(agent) ? "Windows" : "Browser";
/* Newer browsers may ask a site for part of a file directly, older ones need its permission first. */
const version = +((apple || /^((?!Chrom).)*Safari/.test(agent)) ? (/(?:Version|OS)[\/ ](\d+)/.exec(agent) || [])[1] : 0);
const chrome = +(/Chrom(?:e|ium)\/(\d+)/.exec(agent) || [])[1], firefox = +(/Firefox\/(\d+)/.exec(agent) || [])[1];
const simple = version ? version >= 16 : chrome ? chrome >= 99 : firefox >= 117;

/* ---- what is remembered: the secret of this device (also in the address, for the Home Screen), and the answer about mobile data */
const keep = { get: (s, k) => { try { return s.getItem(k); } catch (e) { return null; } }, set: (s, k, v) => { try { s.setItem(k, v); } catch (e) { /* private browsing */ } } };
const codes = [...new Set([keep.get(localStorage, "code"), location.hash.replace(/^#/, "")])].filter((c) => /^[a-z2-9]{26}$/.test(c || ""));
let willing = keep.get(sessionStorage, "willing") === "yes", now = { state: "connect", speed: 0 }, awaySince = 0, worker = null;

const line = navigator.connection;              // only some Android browsers have it
const mobile = () => !!(line && line.type && !["wifi", "ethernet", "unknown"].includes(line.type));

/* ---- words */
const size = (n) => n >= 999.5e6 ? (n / 1e9).toFixed(2) + " GB" : Math.round(n / 1e6) + " MB";
const time = (s) => s < 60 ? `${Math.max(1, Math.round(s))} ${T.s}` : s < 3600 ? `${Math.round(s / 60)} ${T.m}` : `${Math.floor(s / 3600)} ${T.h} ${Math.round(s % 3600 / 60)} ${T.m}`;
const ball = new window.WaterBall($("#ball"));
let view = "";
function show() {
  const s = now.state;
  const next = !worker ? view || "old" : s === "expired" ? s : mobile() ? "mobile" : s !== "here" ? s : !willing ? (hand ? "ask" : "ask_plain")
    : now.same === false ? "other" : now.same === "unknown" ? "unknown" : now.same !== true ? "checking" : now.busy ? "helping" : "ready";
  const [title, note] = T[next];
  ball.show(next === "helping" || next === "ready" ? next : "off", { speed: now.speed, fraction: now.fraction });
  const live = [now.left ? T.left.replace("{t}", time(now.left)) : "", now.total ? T.done.replace("{n}", size(now.total)) : ""].filter((x) => x).join(T.and);
  const text = next === "helping" ? live : next === "ready" && now.site ? T.site : note;
  const put = () => {
    if ($("#title").textContent !== title) $("#title").textContent = title;
    if ($("#note").textContent !== text) $("#note").textContent = text;
    $("#note").classList.toggle("live", next === "helping");
    $("#steps").hidden = next !== "ask";
    $("#go").hidden = !["ask", "ask_plain"].includes(next);
    $("#go").textContent = next === "ask" ? T.go : T.go_plain;
    const on = ["ready", "helping", "checking"].includes(next);
    $("#bright").hidden = !on || !hand || bright();
    $("#foot").textContent = on || next === "away" ? T.foot : "";
  };
  if (next === view) return put();
  const first = !view;
  view = next;
  if (first) return put();
  $("#words").classList.add("turning");
  setTimeout(() => { $("#words").classList.remove("turning"); if (view === next) put(); }, 230);
}

/* ---- a screen that stays on. The proper way is only open to https pages; playing a silent film works everywhere, after a touch. */
const film = $("#awake");
const bright = () => !film.paused;
function light() {
  try { if (navigator.audioSession) navigator.audioSession.type = "ambient"; } catch (e) { /* then music may pause */ }
  const p = film.play();
  if (p) p.then(show, () => {});
}
film.addEventListener("timeupdate", () => { if (film.currentTime > 20) film.currentTime = 1; });       // a film that loops by itself doesn't count
film.addEventListener("ended", light);
document.addEventListener("click", () => { if (willing && !bright()) light(); });

function agree(yes) {
  willing = yes;
  keep.set(sessionStorage, "willing", yes ? "yes" : "");
  worker.postMessage({ do: "willing", willing: yes && !mobile() });
  if (yes) light(); else film.pause();
  show();
}
$("#go").addEventListener("click", () => agree(true));
$("#bright").textContent = T.bright;
$("#step1").textContent = T.step1;
$("#step2").textContent = T.step2;

/* ---- start */
if (/MicroMessenger|QQ\/|DingTalk|Weibo/i.test(agent)) view = "inside";        // these close or freeze pages when one switches away
else if (window.Worker && window.WebSocket && window.ReadableStream && window.AbortController && (!version || version >= 15)) {
  worker = new Worker("/work.js");
  worker.onmessage = ({ data: m }) => {
    if (m.do === "own") {
      keep.set(localStorage, "code", m.code);
      history.replaceState(null, "", "#" + m.code);
      return;
    }
    now = m;
    if (m.state === "away") {           // gone for a while: mobile data may be on again, so ask once more
      awaySince = awaySince || Date.now();
      if (willing && hand && Date.now() - awaySince > 120000) agree(false);
    } else awaySince = 0;
    show();
  };
  worker.postMessage({ do: "start", codes, name, agent, apple, simple, willing: willing && !mobile() });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    worker.postMessage({ do: "back" });
    if (willing && film.currentTime > 0) light();
  });
  const changed = () => { worker.postMessage({ do: "willing", willing: willing && !mobile() }); worker.postMessage({ do: "doubt" }); show(); };
  addEventListener("online", changed);
  addEventListener("offline", changed);
  if (line && line.addEventListener) line.addEventListener("change", changed);
}
show();
}
