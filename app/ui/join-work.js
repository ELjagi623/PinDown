"use strict";
{                               // a block of its own: Safari refuses names that the browser uses itself
/* The part of the page that works: talks to the computer and fetches. Runs beside the page so that drawing stays smooth.
   Only features of Safari 15 and later. Browsers offer their own cryptography only to https pages, so SHA-256 is here. */

/* ---- SHA-256 and HMAC */
const K = new Int32Array(64), START = new Int32Array(8), W = new Int32Array(64);
{
  let n = 0;
  for (let p = 2; n < 64; p++) {
    let prime = true;
    for (let d = 2; d * d <= p; d++) if (p % d === 0) { prime = false; break; }
    if (!prime) continue;
    const part = (x) => ((x - Math.floor(x)) * 4294967296) | 0;
    if (n < 8) START[n] = part(Math.sqrt(p));
    K[n++] = part(Math.cbrt(p));
  }
}
function block(h, d, at) {
  let i, a = h[0], b = h[1], c = h[2], e = h[4], f = h[5], g = h[6], k = h[7], j = h[3];
  for (i = 0; i < 16; i++, at += 4) W[i] = d[at] << 24 | d[at + 1] << 16 | d[at + 2] << 8 | d[at + 3];
  for (; i < 64; i++) {
    const x = W[i - 15], y = W[i - 2];
    W[i] = W[i - 16] + W[i - 7] + ((x >>> 7 | x << 25) ^ (x >>> 18 | x << 14) ^ x >>> 3) + ((y >>> 17 | y << 15) ^ (y >>> 19 | y << 13) ^ y >>> 10);
  }
  for (i = 0; i < 64; i++) {
    const t = (k + ((e >>> 6 | e << 26) ^ (e >>> 11 | e << 21) ^ (e >>> 25 | e << 7)) + (e & f ^ ~e & g) + K[i] + W[i]) | 0;
    const u = (((a >>> 2 | a << 30) ^ (a >>> 13 | a << 19) ^ (a >>> 22 | a << 10)) + (a & b ^ a & c ^ b & c)) | 0;
    k = g; g = f; f = e; e = (j + t) | 0; j = c; c = b; b = a; a = (t + u) | 0;
  }
  h[0] += a; h[1] += b; h[2] += c; h[3] += j; h[4] += e; h[5] += f; h[6] += g; h[7] += k;
}
class Sha {
  constructor(state = START, size = 0) { this.h = new Int32Array(state); this.size = size; this.rest = new Uint8Array(64); this.n = 0; }
  add(d) {
    let i = 0;
    this.size += d.length;
    if (this.n) {
      while (this.n < 64 && i < d.length) this.rest[this.n++] = d[i++];
      if (this.n < 64) return this;
      block(this.h, this.rest, 0);
      this.n = 0;
    }
    for (; i + 64 <= d.length; i += 64) block(this.h, d, i);
    while (i < d.length) this.rest[this.n++] = d[i++];
    return this;
  }
  end() {
    const bits = this.size * 8, tail = new Uint8Array(this.n < 56 ? 64 : 128), v = new DataView(tail.buffer), out = new Uint8Array(32);
    tail.set(this.rest.subarray(0, this.n));
    tail[this.n] = 128;
    v.setUint32(tail.length - 8, Math.floor(bits / 4294967296));
    v.setUint32(tail.length - 4, bits >>> 0);
    for (let i = 0; i < tail.length; i += 64) block(this.h, tail, i);
    for (let i = 0; i < 8; i++) new DataView(out.buffer).setInt32(i * 4, this.h[i]);
    return out;
  }
}
const bytes = (s) => new TextEncoder().encode(s);
const ready = (key) => [0x36, 0x5c].map((v) => new Sha().add(Uint8Array.from({ length: 64 }, (_, i) => (key[i] || 0) ^ v)).h);
const mac = ([inner, outer], ...parts) => {
  const s = new Sha(inner, 64);
  for (const p of parts) s.add(p);
  return new Sha(outer, 64).add(s.end()).end();
};
const count = (...n) => { const v = new DataView(new ArrayBuffer(8 * n.length)); n.forEach((x, i) => v.setUint32(i * 8 + 4, x)); return new Uint8Array(v.buffer); };
const equal = (a, b) => { let d = a.length ^ b.length; for (let i = 0; i < a.length; i++) d |= a[i] ^ b[i]; return !d; };
const join = (...parts) => {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) { out.set(p, at); at += p.length; }
  return out;
};
function cipher(key, number, data) {
  const out = new Uint8Array(data);
  for (let i = 0; i * 32 < out.length; i++) {
    const pad = mac(key, count(number, i));
    for (let j = 0; j < 32 && i * 32 + j < out.length; j++) out[i * 32 + j] ^= pad[j];
  }
  return out;
}

/* ---- the connection to the computer */
const PART = 4 << 20, WINDOW = 3 << 20, FULL = 2 << 20;         // bytes asked for at once, unread by the computer, waiting in the socket
let about, codes = [], socket = null, link = null, jobs = new Map();
let state = "connect", tries = 0, timer = 0, heard = 0, total = 0, seen = [], news = {};
let willing = false, asked = 0, asking = false, until = 0, left = 0, spent = 0, before = 0, same = null, turn = 0;

const tell = (what) => postMessage(what);
const set = (s) => { state = s; report(); };
function report() {
  const now = Date.now();
  while (seen.length > 1 && now - seen[0][0] > 3000) seen.shift();
  const speed = seen.length > 1 ? seen.slice(1).reduce((n, s) => n + s[1], 0) / Math.max(now - seen[0][0], 500) * 1000 : 0;
  tell({ do: "state", state, same, speed: jobs.size ? speed : 0, busy: jobs.size > 0, total, ...news });
}

function connect() {
  clearTimeout(timer);
  if (!codes.length) return set("expired");
  const code = codes[0], key = ready(new Sha().add(bytes("PinDown web " + code)).end());
  const ws = socket = new WebSocket("ws://" + location.host + "/link");
  const hello = join(bytes("PDW1"), mac(key, bytes("id")).subarray(0, 8), crypto.getRandomValues(new Uint8Array(16)));
  let mine = null;
  ws.binaryType = "arraybuffer";
  timer = setTimeout(() => lost(ws), 6000);
  ws.onopen = () => ws.send(hello);
  ws.onclose = (e) => {
    if (e.code === 4001 && ws === socket) { codes.shift(); tries = 0; if (!codes.length) { socket = null; return set("expired"); } }
    lost(ws);
  };
  ws.onmessage = (e) => {
    if (ws !== socket) return;
    const d = new Uint8Array(e.data);
    if (!mine) {
      const base = ready(mac(key, hello, d.subarray(0, 16)));
      if (d.length !== 32 || !equal(mac(base, bytes("here")).subarray(0, 16), d.subarray(16))) return lost(ws);      // not our computer
      const k = (w) => ready(mac(base, bytes(w)));
      mine = link = { ws, code, up: k("up"), upCheck: k("up check"), down: k("down"), downCheck: k("down check"), sent: 0, got: 0 };
      clearTimeout(timer);
      heard = Date.now();
      info();
      return;
    }
    const body = d.subarray(0, -16);
    if (d.length < 17 || !equal(mac(mine.downCheck, count(mine.got), body).subarray(0, 16), d.subarray(-16))) return lost(ws);
    heard = Date.now();
    obey(JSON.parse(new TextDecoder().decode(cipher(mine.down, mine.got++, body.subarray(1)))));
  };
}

function lost(ws) {
  if (ws !== socket) return;
  socket = link = null;
  clearTimeout(timer);
  stopAll();                    // no connection to the computer: perhaps no longer in its Wi-Fi, so fetch nothing
  until = left = 0; same = null; asking = false;
  try { ws.close(); } catch (e) { /* it is closed */ }
  if (state !== "bye") state = "away";
  report();
  timer = setTimeout(connect, state === "bye" ? 5000 : Math.min(500 * ++tries, 4000));
}

function send(kind, ...parts) {
  if (!link || link.ws.readyState !== 1) return false;
  const body = join(bytes(kind), ...parts);
  link.ws.send(join(body, mac(link.upCheck, count(link.sent), body).subarray(0, 16)));
  link.sent++;
  return true;
}
const say = (what) => link && send("J", cipher(link.up, link.sent, bytes(JSON.stringify(what))));
const info = () => say({ do: "info", name: about.name, agent: about.agent, simple: about.simple, ready: willing });

function obey(m) {
  if (m.do === "own") { codes = [m.code]; link.code = m.code; tell({ do: "own", code: m.code }); }
  else if (m.do === "welcome") { tries = 0; news = {}; link.ask4 = m.ask4; link.ask6 = m.ask6; set("here"); check(); }
  else if (m.do === "line") proof(m);
  else if (m.do === "fetch") work(m);
  else if (m.do === "stop") { const j = jobs.get(m.n); if (j) j.stop(); }
  else if (m.do === "more") { const j = jobs.get(m.n); if (j) { j.taken = m.to; j.go(); } }
  else if (m.do === "pong") news = { site: m.site, fraction: m.fraction, left: m.left };
  else if (m.do === "bye") state = "bye";
}

/* ---- the same line as the computer? Nothing is fetched without a recent yes. */
async function ask(url) {
  const c = new AbortController(), t = setTimeout(() => c.abort(), 4000);
  try {
    const r = await fetch(url, { signal: c.signal, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer" });
    return r.ok ? (await r.text()).slice(0, 2000) : "";
  } catch (e) { return ""; } finally { clearTimeout(t); }
}
async function check() {
  if (!link || !link.ask4 || asking || !willing) return;
  asking = true;
  asked = Date.now();
  before = spent;
  const l = link, at = l.ask4[turn++ % l.ask4.length];          // another service each time, for a new connection
  const [v4, ...v6] = await Promise.all([at, ...l.ask6].map(ask));
  if (l !== link) return;
  if (!say({ do: "line", at, v4, v6: v6.find((a) => a) || "" })) asking = false;
}
function proof(m) {
  asking = false;
  same = m.same === true ? true : m.same === false ? false : "unknown";
  if (same === true) { until = asked + m.seconds * 1000; left = m.bytes - (spent - before); for (const j of jobs.values()) j.go(); }
  else { until = left = 0; stopAll(); }
  report();
}
const allowed = () => willing && link && left > 0 && Date.now() < until;
/* Ask again in good time, so that fast devices don't have to wait. */
const renew = () => { if (left < 12 << 20 && Date.now() - asked > 1000) check(); };
/* The network may just have changed: the old proof is worth nothing. */
function doubt() { until = left = 0; stopAll(); asking = false; check(); }

/* ---- fetching */
function stopAll() { for (const j of [...jobs.values()]) j.stop(); }

/* Browsers go on receiving what a page has asked for, even while it isn't reading. So everything is asked for in small
   parts, and each part is taken off the limit before it is asked for. */
async function work({ n, url, lo, hi }) {
  const abort = new AbortController();
  let wake = null, over = false, why = "cut", sent = 0, tag = null, size = null;
  const job = { taken: 0, go: () => { if (wake) { wake(); wake = null; } }, stop: () => { over = true; abort.abort(); job.go(); } };
  const mine = link, pause = (ms) => new Promise((r) => { wake = r; setTimeout(r, ms); }), number = new Uint8Array(4);
  if (!willing || Date.now() >= until) { say({ do: "end", n, why: "network" }); return; }
  new DataView(number.buffer).setUint32(0, n);
  jobs.set(n, job);
  if (jobs.size === 1) seen = [[Date.now(), 0]];
  try {
    for (let at = lo; at <= hi;) {
      while (!over && (!allowed() || sent - job.taken > WINDOW || mine.ws.bufferedAmount > FULL)) {
        renew();
        await pause(allowed() ? 40 : 100);
      }
      if (over || mine !== link) throw 0;
      const end = Math.min(at + PART - 1, hi), want = end - at + 1;
      left -= want;
      spent += want;
      renew();
      let r, got = 0;
      try {
        r = await fetch(url, { headers: { Range: `bytes=${at}-${end}` }, signal: abort.signal, mode: "cors", credentials: "omit",
          referrerPolicy: "no-referrer", cache: about.apple ? "default" : "no-store" });       // Safari never keeps parts of files
      } catch (e) { if (at === lo && !over) why = "refused"; throw e; }
      const length = r.headers.get("Content-Length"), range = r.headers.get("Content-Range"), etag = r.headers.get("ETag");
      const whole = range && (/^bytes (\d+)-(\d+)\/(\d+)$/.exec(range) || []);
      const fine = r.status === 206 && (length === null || +length === want) && (!whole || +whole[1] === at && +whole[2] === end);
      if (mine !== link || over) throw 0;
      if (at === lo) {
        tag = etag;
        size = whole && whole[3];
        say({ do: "head", n, code: fine || r.status !== 206 ? r.status : 0, range: whole ? `bytes ${lo}-${hi}/${size}` : null, etag });
      }
      if (!fine || etag !== tag || (whole && whole[3]) !== size) throw 0;         // the last two: another version of the file
      const reader = r.body.getReader();
      while (got < want) {
        const { value, done } = await reader.read();
        if (done || over || mine !== link) throw 0;
        total += value.length;
        seen.push([Date.now(), value.length]);
        for (let i = 0; i < value.length && got < want; i += 262144) {
          const part = value.subarray(i, Math.min(i + 262144, i + want - got));
          send("D", number, part);
          got += part.length;
          sent += part.length;
        }
      }
      at = end + 1;
    }
  } catch (e) { /* told below */ }
  over = true;
  abort.abort();
  if (jobs.get(n) === job) jobs.delete(n);
  if (mine === link) say({ do: "end", n, why });
}

/* ---- the clock */
setInterval(() => {
  const now = Date.now();
  if (link && now - heard > 9000) return lost(socket);
  if (link && now - asked > (same === true ? 10000 : 5000)) { if (now - asked > 12000) asking = false; check(); }
  if (jobs.size && now > until) stopAll();
  if (link) say({ do: "ping" });
}, 2500);
setInterval(report, 250);

onmessage = ({ data: m }) => {
  if (m.do === "start") { about = m; codes = m.codes; willing = m.willing; connect(); }
  if (m.do === "willing") { willing = m.willing; if (!willing) { until = left = 0; stopAll(); } if (link) { info(); check(); } }
  if (m.do === "doubt") doubt();
  if (m.do === "back") {                        // the page was asleep: its connection is probably dead
    if (link && Date.now() - heard > 4000) lost(socket);
    if (!link && socket === null) { tries = 0; clearTimeout(timer); connect(); }
    else doubt();
  }
};
}
