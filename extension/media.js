// A small download button on videos and audio players. Runs in every page and frame, and does nothing until something plays.
// Protected media (DRM) and YouTube never get a button.
(() => {
  const alive = () => { try { return !!chrome.runtime?.id; } catch { return false; } };
  if (globalThis.pindown?.alive() || chrome.extension.inIncognitoContext || YOUTUBE.test(location.hostname)) return;

  const t = word;
  readWords().catch(() => {});
  chrome.storage.onChanged.addListener((changes) => { if (changes.words && alive()) readWords(); });
  const top = location.ancestorOrigins?.length ? location.ancestorOrigins[location.ancestorOrigins.length - 1] : location.origin;
  const here = site(top);
  if (YOUTUBE.test(here)) return;
  const say = (message) => alive() ? chrome.runtime.sendMessage(message).catch(() => null) : Promise.resolve(null);

  // ---- what the players of this page load

  const files = new Map();          // address -> {url, size, type, time}
  const streams = new Map();        // address -> {url, kind, time, info}
  const tracks = new Map();         // the same for picture and sound that come as two files; and which of them it is
  const locked = new WeakSet();     // players with protected media
  const inside = new Set();         // players inside web components, which the page does not list
  const videos = document.getElementsByTagName("video"), audios = document.getElementsByTagName("audio");
  let since = 0;                    // when a page that loads no new page last changed its address

  const players = () => [...videos, ...audios, ...[...inside].filter((e) => e.isConnected || !inside.delete(e))];
  const plain = (url) => url.split("#")[0];
  const kindOf = (url) => /\.m3u8($|[?#])/i.test(url) ? "hls" : /\.mpd($|[?#])/i.test(url) ? "dash" : "";

  function note({ url, kind, size, type }) {
    url = plain(url);
    if (kind === "file") files.set(url, { url, size: size || files.get(url)?.size || 0, type, time: Date.now() });
    else if (kind === "track") {                          // one file has many addresses, on several servers
      const path = new URL(url).pathname, key = /\.\w{2,4}$/.test(path) ? path : url.replace(/([?&])(range|bytes|rn|rbuf)=[^&]*/gi, "$1");
      tracks.set(key, { ...tracks.get(key), url, size, time: Date.now() });
    } else if (!streams.has(url)) streams.set(url, { url, kind, time: Date.now() });
    for (const m of [files, streams, tracks]) if (m.size > 80) m.delete(m.keys().next().value);
    recount();
  }

  // ---- playlists: which qualities there are, how long it is, and whether it is protected

  async function read(url) {
    try {
      const r = await fetch(url, { cache: "force-cache", signal: AbortSignal.timeout(8000) });
      const text = r.ok ? await r.text() : "";
      if (/#EXTM3U|<MPD\b/.test(text)) return text;
    } catch { /* this page may not read it; the background may */ }
    return await say({ do: "playlist", url }) || "";
  }

  const attributes = (line) => Object.fromEntries([...line.matchAll(/([A-Z0-9-]+)=("[^"]*"|[^,]*)/g)].map((m) => [m[1], m[2].replace(/^"|"$/g, "")]));
  const full = (url, base) => { try { return plain(new URL(url, base).href); } catch { return ""; } };

  function readHls(text, base) {
    const lines = text.split(/\r?\n/).map((l) => l.trim()), r = { parts: [], options: [], seconds: 0 };
    const sound = {};
    // Plain AES-128 is an open format. Everything else belongs to a protection system.
    r.locked = lines.some((l) => /^#EXT-X-(SESSION-)?KEY:/.test(l) &&
      (/METHOD=SAMPLE-AES/.test(l) || /KEYFORMAT="(?!identity")/.test(l)));
    lines.forEach((l, i) => {
      if (l.startsWith("#EXTINF:")) r.seconds += parseFloat(l.slice(8)) || 0;
      else if (/^#EXT-X-(MEDIA|I-FRAME-STREAM-INF):/.test(l)) {
        const a = attributes(l);
        if (a.URI) r.parts.push(full(a.URI, base));
        if (a.URI && a.TYPE === "AUDIO") sound[a["GROUP-ID"]] = true;
      } else if (l.startsWith("#EXT-X-STREAM-INF:")) {
        const a = attributes(l), next = lines.slice(i + 1).find((x) => x && !x.startsWith("#"));
        if (!next) return;
        const url = full(next, base);
        r.parts.push(url);
        r.options.push({ url, apart: !!sound[a.AUDIO], group: a.AUDIO, rate: +(a["AVERAGE-BANDWIDTH"] || a.BANDWIDTH) || 0, height: +/x(\d+)/i.exec(a.RESOLUTION || "")?.[1] || 0 });
      }
    });
    r.master = r.options.length > 0; r.sound = Object.keys(sound).length > 0;
    // Sound in a list of its own is only complete together with the main list.
    for (const o of r.options) if (o.apart || sound[o.group]) o.url = base;
    r.live = !r.master && !/#EXT-X-ENDLIST|#EXT-X-PLAYLIST-TYPE:\s*VOD/.test(text);
    return r;
  }

  function readDash(text, base) {
    const tag = (s, name) => new RegExp(`\\b${name}="([^"]*)"`).exec(s)?.[1];
    const mpd = /<MPD\b[^>]*>/.exec(text)?.[0] || "", time = /P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?/.exec(tag(mpd, "mediaPresentationDuration") || "") || [];
    const options = [];
    for (const [set] of text.matchAll(/<AdaptationSet\b[\s\S]*?<\/AdaptationSet>/g)) {
      const first = /<AdaptationSet\b[^>]*>/.exec(set)[0];
      for (const [one] of set.matchAll(/<Representation\b[^>]*>/g)) {
        const height = +(tag(one, "height") || tag(first, "height") || 0);
        if (height) options.push({ url: base, height, rate: +tag(one, "bandwidth") || 0 });
      }
    }
    return { parts: [], options, master: options.length > 0, sound: /<AdaptationSet\b[^>]*="audio["/]/.test(text) || /<Representation\b[^>]*="audio\//.test(text), locked: /<(\w+:)?ContentProtection\b/.test(text), live: tag(mpd, "type") === "dynamic",
      seconds: (+time[1] || 0) * 86400 + (+time[2] || 0) * 3600 + (+time[3] || 0) * 60 + (+time[4] || 0) };
  }

  /** Read a playlist once. null: not readable. */
  function look(s) {
    return s.info ??= (async () => {
      const text = await read(s.url);
      if (!text) return null;
      const r = s.kind === "dash" ? readDash(text, s.url) : readHls(text, s.url);
      if (r.master && s.kind === "hls") {               // length and protection stand in the lists below
        const below = await read(r.parts.find((p) => r.options.some((o) => o.url === p)) || r.parts[r.parts.length - 1]);
        const b = below && readHls(below, s.url);
        if (b) Object.assign(r, { seconds: b.seconds, live: b.live, locked: r.locked || b.locked });
      }
      // One entry for each height, the best one.
      const best = new Map();
      for (const o of r.options) if ((best.get(o.height)?.rate ?? -1) < o.rate || !best.has(o.height)) best.set(o.height, o);
      if (best.size > 1) best.delete(0);                // sound only
      r.options = [...best.values()].sort((a, b) => b.height - a.height);
      return r;
    })();
  }

  /** "video", "audio", "locked" or "": says the head of the file. */
  function headOf(track) {
    return track.is ??= (async () => {
      try {
        const r = await fetch(track.url, { headers: { Range: "bytes=0-16383" }, signal: AbortSignal.timeout(8000) });
        const s = r.status === 206 ? new TextDecoder("latin1").decode(await r.arrayBuffer()) : "";
        return !s.includes("moov") ? "" : /pssh|encv|enca/.test(s) ? "locked" : s.includes("vide") ? s.includes("soun") ? "both" : "video" : s.includes("soun") ? "audio" : "";
      } catch { return ""; }
    })();
  }
  /** Picture and sound that this player reads from two files, as one address that PinDown understands. */
  async function pair(el) {
    const all = [...tracks.values()].filter((x) => x.time > since - 3000).sort((a, b) => b.time - a.time).slice(0, 12), kinds = await Promise.all(all.map(headOf));
    if (kinds.includes("locked")) { locked.add(el); return null; }
    const last = (k) => all[kinds.indexOf(k)], video = last("video"), audio = last("audio"), both = last("both");
    if (!video || !audio) return both ? { url: both.url, height: 0, size: both.size, ext: ".mp4" } : null;
    const length = isFinite(el.duration) ? "&length=" + el.duration.toFixed(1) : "";
    return { url: `${video.url}#sound=${encodeURIComponent(audio.url)}${length}`, main: video.url, height: el.videoHeight, size: video.size + audio.size, ext: ".mp4" };
  }

  // ---- what a player offers

  const isAudio = (el) => el.localName === "audio" || !el.videoWidth && el.readyState > 0;
  const small = (audio, size, seconds) => size > 0 && size < (audio ? 3e5 : 1e6) || seconds > 0 && seconds < (audio ? 10 : 3);
  const decoration = (el) => el.muted && el.loop && el.autoplay && !el.controls && !(el.duration >= 30);
  /** Still loading, or it cannot be played at all. One that waits for a click (preload="none") is fine. */
  const empty = (el) => !el.readyState && (el.error || el.networkState !== HTMLMediaElement.NETWORK_IDLE);
  const AD = new Set(["300x250", "336x280", "728x90", "970x250", "970x90", "160x600", "300x600", "320x50", "320x100", "468x60", "250x250", "200x200"]);
  const ad = () => self !== parent && AD.has(`${innerWidth}x${innerHeight}`);

  const extension = (url, type = "", audio = false) => {
    const m = /\.(mp4|m4v|webm|mov|mkv|avi|flv|ogv|mp3|m4a|flac|wav|ogg|opus|aac)$/i.exec(full(url, location.href).split("?")[0]);
    return m ? m[0].toLowerCase() : /webm/.test(type) ? ".webm" : /mpeg/.test(type) ? ".mp3" : /ogg/.test(type) ? ".ogg" : audio ? type.includes("mp4") ? ".m4a" : ".mp3" : ".mp4";
  };

  const fromStream = (s, r) => !r.live && r.sound && r.options.some((o) => o.height) ? [...options(s, r), { ...options(s, r)[0], url: s.url, height: -1, size: 0 }] : options(s, r);
  const options = (s, r) => (r.options.length ? r.options : [{ url: s.url, rate: 0, height: 0 }]).map((o) => (
    { url: o.url, main: s.url, height: o.height, size: o.rate * r.seconds / 8, ext: ".mp4", stream: true, live: r.live }));

  /** Usable playlists, without those that belong to another one. protectedToo: one of them is protected. */
  async function lists(from) {
    const all = [];
    for (const s of from) { const r = await look(s); if (r) all.push({ s, r }); }
    const parts = new Set(all.flatMap(({ r }) => r.parts));
    const mains = all.filter(({ s }) => !parts.has(s.url));
    return { good: mains.filter(({ s, r }) => !r.locked && !(r.live && s.kind === "dash") && (r.live || !(r.seconds && r.seconds < 10))), protectedToo: mains.some(({ r }) => r.locked) };
  }
  const recent = (map) => { const all = [...map.values()], now = all.filter((x) => x.time > since - 3000); return now.length ? now : all; };

  /** [{url, height, size, ext}], the best first, or null for no button. */
  async function offers(el) {
    if (el.mediaKeys || locked.has(el) || el.srcObject instanceof MediaStream || ad() || decoration(el)) return null;
    const src = plain(el.currentSrc || el.src || ""), audio = isAudio(el);
    if (/^https?:/i.test(src)) {
      if (YOUTUBE.test(new URL(src).hostname)) return null;
      const s = streams.get(src) || kindOf(src) && { url: src, kind: kindOf(src) };
      if (s) {
        const { good } = await lists([s]);
        return good.length ? fromStream(good[0].s, good[0].r) : null;
      }
      const known = files.get(src);
      if (empty(el) || small(audio, known?.size, el.duration)) return null;
      const one = (url, height = 0) => ({ url, height, size: files.get(url)?.size || 0, ext: extension(url, files.get(url)?.type, audio) });
      const named = [...el.querySelectorAll("source[src]")].map((e) => one(full(e.src, location.href),
        +/\b(\d{3,4})p?\b/.exec([e.getAttribute("size"), e.getAttribute("res"), e.getAttribute("label"), e.title, e.dataset.res, e.dataset.quality].join(" "))?.[1] || 0));
      const heights = new Set(named.map((n) => n.height));
      if (heights.size > 1 && !heights.has(0) && named.some((n) => n.url === src)) return named.sort((a, b) => b.height - a.height);
      return [one(src)];
    }
    if (!/^blob:/i.test(src) && !el.srcObject) return null;
    // The player is fed by a script. Find the playlist it reads.
    let { good, protectedToo } = await lists(recent(streams));
    if (good.length > 1 || protectedToo) {
      const same = good.filter(({ r }) => r.live ? !isFinite(el.duration) : r.seconds && Math.abs(r.seconds - el.duration) < 2.5);
      if (same.length || protectedToo) good = same;
    }
    if (good.length) { const { s, r } = good[good.length - 1]; return fromStream(s, r); }
    const two = !protectedToo && !streams.size && await pair(el);
    if (two) return small(audio, two.size, el.duration) ? null : [two];
    if (locked.has(el)) return null;
    const file = !protectedToo && recent(files).filter((f) => !small(audio, f.size) && !players().some((p) => plain(p.currentSrc) === f.url)).pop();
    return file && !streams.size ? [{ url: file.url, height: 0, size: file.size, ext: extension(file.url, file.type, audio) }] : null;
  }

  // ---- names

  const DULL = /^((html5 |my )?(video|audio|media)( ?player)?|player|embed(ded)?( player)?|untitled|index|home|iframe|document|视频|播放器|视频播放器)?$/i;
  const siteName = () => document.querySelector('meta[property="og:site_name"]')?.content || "";
  function titleOf(el) {
    const text = (s) => { s = fileName(s || "", location.href, siteName()); return DULL.test(s) || /^https?\b/.test(s) ? "" : s; };
    const own = el && (text(el.title) || text(el.getAttribute("aria-label")) || text(el.closest("figure")?.querySelector("figcaption")?.textContent));
    const many = players().filter((p) => p.getBoundingClientRect().width > 100).length > 1;
    if (el && many) {
      if (own) return own;
      for (let box = el.parentElement; box && box !== document.body; box = box.parentElement) {
        if (box.querySelectorAll("video, audio").length > 1) break;
        const h = text(box.querySelector("h1, h2, h3, h4, h5, [class*=title i]")?.textContent);
        if (h) return h;
      }
    }
    const page = /\.\w{2,4}$/.test(document.title) && !document.head?.childElementCount ? "" : text(document.title);
    return page || own || "";
  }

  /** Everything this frame has, for the badge and for the list of files. */
  async function found() {
    const all = new Map(), used = new Set();
    const add = (o, el) => {
      const key = o.main || o.url;
      if (!all.has(key)) all.set(key, { url: o.url, main: key, size: Math.round(o.size), ext: o.ext, stream: !!o.stream, title: titleOf(el), audio: !!el && isAudio(el) });
    };
    let covered = false;
    for (const el of players()) {
      if (el.mediaKeys || locked.has(el)) covered = true;
      if (/^https?:/i.test(el.currentSrc)) used.add(plain(el.currentSrc));
      const o = await offers(el);
      if (o) add(o[0].url.includes("#sound=") ? { ...o[0], main: o[0].url } : o[0], el);
    }
    if (!covered && !ad()) {
      // Players that are not part of the page, like most music players.
      for (const f of files.values()) {
        const audio = /^audio/.test(f.type);
        if (f.time > since - 3000 && !used.has(f.url) && f.size && !small(audio, f.size)) add({ ...f, ext: extension(f.url, f.type, audio) });
      }
    }
    return [...all.values()];
  }

  let counted = 0, timer = 0;
  function recount(fresh = false, wait = 400) {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!alive()) return;
      const n = off ? 0 : (await found()).length;
      if (n === counted && !fresh) return;
      counted = n;
      say({ do: "count", n, fresh: fresh && self === parent });
    }, wait);
  }

  // ---- the button

  let off = true, quiet = false;      // switched off everywhere; closed on this site
  let aside = false;                  // the copy from the store does it instead, see background.js
  let current = null, offered = null, box = null, hideTimer = 0, busy = false;

  const make = (tag, className = "", ...inside) => { const e = document.createElement(tag); if (className) e.className = className; e.append(...inside); return e; };
  function draw(path, className) {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"), p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("class", className); p.setAttribute("d", path); s.append(p);
    return s;
  }
  const ARROW = "M12 4v11M7 10.3l5 5 5-5M5 19.7h14", CROSS = "M7 7l10 10M17 7 7 17", TICK = "M5.5 12.8l4.4 4.4 8.6-9.7";
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`
    * { box-sizing: border-box; margin: 0; }
    .all { font: 600 12.5px/1 -apple-system, BlinkMacSystemFont, "PinDown Inter", "Segoe UI", "Microsoft YaHei UI", sans-serif; letter-spacing: -.006em; color: #1d1d1f; -webkit-font-smoothing: antialiased; user-select: none; -webkit-user-select: none; cursor: default;
      display: flex; flex-direction: column; align-items: flex-end; gap: 6px; opacity: 0; transform: translateY(-3px); transition: opacity .18s, transform .25s cubic-bezier(.32, .72, 0, 1); }
    .all.in { opacity: 1; transform: none; }
    .pill, .menu { background: #fff; box-shadow: 0 0 0 .5px rgb(0 0 0 / .1), 0 1px 3px rgb(0 0 0 / .1), 0 5px 18px rgb(0 0 0 / .16); }
    .pill { display: flex; align-items: center; height: 30px; border-radius: 15px; overflow: hidden; }
    button { all: unset; box-sizing: border-box; display: flex; align-items: center; transition: background .15s; }
    button:hover { background: #f5f5f7; }
    button:active { background: #ececf0; }
    button:focus-visible { box-shadow: 0 0 0 2px #007aff inset; }
    .get { height: 30px; gap: 5px; padding: 0 12px 0 9px; }
    .shut { justify-content: center; width: 0; height: 30px; opacity: 0; color: #6e6e73; transition: width .22s cubic-bezier(.32, .72, 0, 1), opacity .15s, background .15s; }
    .pill:hover .shut, .shut:focus-visible { width: 28px; opacity: 1; }
    .pill:hover .get { padding-right: 7px; }
    .text { height: 30px; padding: 0 12px; gap: 6px; display: flex; align-items: center; white-space: nowrap; }
    .text button { height: 30px; margin-right: -12px; padding: 0 12px 0 6px; color: #0071e3; }
    svg { flex: none; width: 16px; height: 16px; fill: none; stroke: #0071e3; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    .shut svg { width: 14px; height: 14px; stroke: currentColor; }
    svg.done { stroke: #34c759; stroke-width: 2.4; }
    .turn { flex: none; width: 13px; height: 13px; margin: 1px; border-radius: 50%; border: 1.7px solid #e5e5ea; border-top-color: #6e6e73; animation: turn .8s linear infinite; }
    @keyframes turn { to { transform: rotate(1turn); } }
    .menu { border-radius: 13px; padding: 4px; min-width: 140px; }
    .menu button { width: 100%; height: 30px; padding: 0 10px; gap: 18px; justify-content: space-between; border-radius: 9px; }
    .menu small { font-size: 12px; font-weight: 400; color: #6e6e73; font-variant-numeric: tabular-nums; }
    @media (prefers-reduced-motion: reduce) { .all, .shut { transition: none; } }`);

  const megabytes = (n) => n >= 1e9 ? (n / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(n / 1e6)) + " MB";

  /** Our letters, given to this page once. Pages cannot read files of the extension, and need not. */
  let letters = false;
  async function font() {
    if (letters) return;
    letters = true;
    const text = await say({ do: "font" });
    if (text) document.fonts.add(await new FontFace("PinDown Inter", Uint8Array.from(atob(text), (c) => c.charCodeAt(0)), { weight: "100 900", unicodeRange: "U+20-7E, U+B7" }).load());
  }

  function build() {
    font().catch(() => {});
    const host = document.createElement("pindown-button"), root = host.attachShadow({ mode: "closed" });
    for (const [k, v] of Object.entries({ all: "initial", position: "fixed", inset: "auto", margin: "0", padding: "0", border: "0", background: "none", overflow: "visible", "z-index": "2147483647" })) {
      host.style.setProperty(k, v, "important");
    }
    root.adoptedStyleSheets = [sheet];
    const all = make("div", "all");
    root.append(all);
    // The page must not take a click on the button for a click on its player.
    for (const e of ["click", "dblclick", "mousedown", "mouseup", "pointerdown", "pointerup", "touchstart", "touchend", "keydown", "keyup", "contextmenu"]) {
      root.addEventListener(e, (x) => x.stopPropagation());
    }
    host.popover = "manual";        // on top of everything, also of dialogs
    return { host, root, all };
  }

  function idle() {
    const get = make("button", "get", draw(ARROW, ""), make("span", "", t(offered[0].live ? "button_live" : "button"))), shut = make("button", "shut", draw(CROSS, ""));
    shut.title = t("button_close", here);
    get.onclick = (e) => e.isTrusted && press();
    shut.onclick = (e) => e.isTrusted && close();
    box.all.replaceChildren(make("div", "pill", get, shut));
  }
  function line(text, sign, action) {
    const l = make("div", "text", ...(sign ? [sign] : []), make("span", "", text));
    if (action) l.append(action);
    box.all.replaceChildren(make("div", "pill", l));
  }

  function press() {
    if (busy || !offered) return;
    if (offered.length === 1) return get(offered[0]);
    if (box.all.querySelector(".menu")) return box.all.querySelector(".menu").remove();
    box.all.append(make("div", "menu", ...offered.map((o) => {
      const b = make("button", "", make("span", "", o.height < 0 ? t("sound_only") : o.height + "p"), make("small", "", o.size ? (o.stream ? "≈ " : "") + megabytes(o.size) : ""));
      b.onclick = (e) => e.isTrusted && get(o);
      return b;
    })));
  }

  async function get(o) {
    busy = true;
    const title = titleOf(current), mine = box;
    line(t("sending"), make("i", "turn"));
    const answer = await say({ do: "media", url: o.url, height: o.height, name: title, ext: o.ext });
    if (box !== mine) return;
    line(t(answer?.take ? "sent" : answer ? "not_taken" : "open_first"), answer?.take && draw(TICK, "done"));
    setTimeout(() => { if (box === mine) { busy = false; hide(); } }, answer?.take ? 1800 : 3200);
  }

  async function close() {
    const { quiet: list } = await rules();
    busy = true;
    const undo = make("button", "", t("undo"));
    undo.onclick = async (e) => {
      if (!e.isTrusted) return;
      chrome.storage.local.set({ quiet: (await rules()).quiet.filter((h) => !covers([h], here)) });
      clearTimeout(later); busy = false; hide(true);
    };
    line(t("button_closed"), null, undo);
    chrome.storage.local.set({ quiet: [...new Set([...list, here])] });
    const mine = box, later = setTimeout(() => { if (box === mine) { busy = false; hide(); } }, 4500);
  }

  function place() {
    if (!box || !current) return;
    const r = current.getBoundingClientRect(), w = document.documentElement.clientWidth || innerWidth;
    if (!current.isConnected || !r.width || document.fullscreenElement || r.bottom < 30 || r.top > innerHeight) return hide(true);
    const right = Math.max(w - r.right, 0) + (current.localName === "audio" ? 0 : 12);
    const y = current.localName === "audio" ? r.top >= 38 ? r.top - 36 : r.bottom + 6 : Math.max(r.top, 0) + 12;
    box.host.style.setProperty("right", right + "px", "important");
    box.host.style.setProperty("top", y + "px", "important");
  }

  let follow = 0;
  function show(el, list) {
    clearTimeout(hideTimer);
    offered = list;
    if (current !== el || !box) {
      if (box) hide(true);
      current = el;
      box = build();
      idle();
      document.documentElement.append(box.host);
      try { box.host.showPopover(); } catch { /* lies on top by its z-index */ }
      place();
      follow = setInterval(place, 200);
      requestAnimationFrame(() => box?.all.classList.add("in"));
    }
    if (!busy && !box.all.querySelector(".menu")) hideTimer = setTimeout(hide, 2600);     // the pointer rests: do not cover the picture
  }

  function hide(now = false) {
    clearTimeout(hideTimer);
    if (!box || busy && now !== true) return;
    const old = box;
    clearInterval(follow);
    box = current = offered = null; busy = false;
    old.all.classList.remove("in");
    setTimeout(() => old.host.remove(), now === true ? 0 : 200);
  }

  // ---- where the pointer is

  const within = (r, x, y) => x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;

  /** The player under the pointer. Players lie below their controls, but not below a dialog. */
  function playerAt(x, y) {
    for (const el of players()) {
      const r = el.getBoundingClientRect();
      if (!within(r, x, y) || (el.localName === "audio" ? r.width < 150 || r.height < 24 : r.width < 200 || r.height < 110)) continue;
      let up = document.elementFromPoint(x, y);
      while (up && up !== el && !up.contains(el) && !(el.getRootNode().host && up.contains(el.getRootNode().host))) up = up.parentElement;
      if (up === el) return el;
      const b = up?.getBoundingClientRect();
      if (b && up !== document.documentElement && up !== document.body && b.width * b.height < r.width * r.height * 2.5) return el;
    }
    return null;
  }

  let last = 0, asked = 0;
  async function moved(e) {
    if (off || quiet && !busy || e.timeStamp - last < 90) return;
    last = e.timeStamp;
    const path = e.composedPath();
    if (box && path.includes(box.host)) return clearTimeout(hideTimer);
    for (const root of path) {
      if (root instanceof ShadowRoot && !seen.has(root)) { seen.add(root); root.querySelectorAll("video, audio").forEach((v) => { inside.add(v); }); }
    }
    if (!videos.length && !audios.length && !inside.size || document.fullscreenElement) return;
    if (!alive()) return stop();
    const el = playerAt(e.clientX, e.clientY), n = ++asked;
    if (!el) { if (box && !busy) { clearTimeout(hideTimer); hideTimer = setTimeout(hide, 250); } return; }
    if (busy) return;
    const list = await offers(el);
    if (n === asked && list && !busy && !quiet && !off) show(el, list);
  }
  const seen = new WeakSet();

  function played(e) {
    if (e.target instanceof HTMLMediaElement) recount();
  }
  function protectedFound(e) {
    locked.add(e.target);
    if (current === e.target) hide(true);
    recount();
  }

  const listeners = [
    ["pointermove", moved], ["pointerdown", moved], ["loadedmetadata", played], ["emptied", played], ["encrypted", protectedFound],
    ["fullscreenchange", () => document.fullscreenElement && hide(true)],
  ];
  for (const [name, f] of listeners) document.addEventListener(name, f, { capture: true, passive: true });
  document.documentElement?.addEventListener("pointerleave", () => { if (!busy) hide(); });
  addEventListener("pageshow", (e) => { if (e.persisted) recount(true); });
  globalThis.navigation?.addEventListener("currententrychange", (e) => {
    const from = e.from?.url?.split("#")[0];
    if (!from || from === plain(location.href)) return;
    since = Date.now();
    hide(true);
    recount(false, 1200);
  });

  /** Magnet links belong to PinDown too, and those that other download managers have wrapped. If it is closed or this site is left out, the browser goes on as always. */
  let insert = false;
  const held = (e) => { if (e.key === "Insert") insert = e.type === "keydown"; };
  function clicked(e) {
    if (aside) return;
    if (e.isTrusted && !e.button && insert && alive()) say({ do: "leave", force: true });      // PinDown is to download this one in any case
    if (e.isTrusted && !e.button && e.altKey && alive()) say({ do: "leave" });      // the browser is to download this one
    const link = e.composedPath().find((n) => n instanceof HTMLAnchorElement);
    if (!e.isTrusted || e.button || e.ctrlKey || e.shiftKey || e.altKey || e.metaKey || !/^(magnet|thunder|flashget|qqdl):/i.test(link?.href) || !alive()) return;
    e.preventDefault();
    say({ do: "magnet", url: link.href }).then((r) => { if (!r?.take) location.href = link.href; });
  }
  document.addEventListener("click", clicked, true);
  for (const n of ["keydown", "keyup"]) document.addEventListener(n, held, true);
  addEventListener("blur", () => { insert = false; });

  /** The extension was removed or replaced. */
  function stop() {
    document.removeEventListener("click", clicked, true);
    hide(true);
    off = true;
    for (const [name, f] of listeners) document.removeEventListener(name, f, { capture: true });
  }

  const apply = async () => {
    const r = await rules(), was = off;
    aside = r.aside; off = !r.button || aside; quiet = covers(r.quiet, here);
    if (off || quiet && !busy) hide(true);
    if (was !== off) recount(false, 0);
  };
  chrome.storage.onChanged.addListener((_, area) => { if (area === "local") apply(); });
  chrome.runtime.onMessage.addListener((m) => { if (m.media) note(m.media); });
  apply();

  // The extension came later than the page: catch up on what was loaded before.
  if (document.readyState === "complete") {
    for (const e of performance.getEntriesByType("resource")) if (kindOf(e.name)) note({ url: e.name, kind: kindOf(e.name) });
    recount();
  }

  globalThis.pindown = { alive, found, titleOf, get box() { return box; } };
})();
