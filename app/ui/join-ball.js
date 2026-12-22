"use strict";
/* The ball on the page for phones: clear glass with water in it, like the ball on the computer's desktop.
     const ball = new WaterBall(canvas);          the canvas fits itself into its parent
     ball.show("off" | "ready" | "helping", { speed: bytes per second, fraction: 0..1 or null });
   Grey-blue and low = nothing happens, blue = waiting, green = helping, with the speed in one colour.
   Needs nothing else, so that it can also be put into a page that no server delivers. */
window.WaterBall = class {
  constructor(canvas) {
    this.canvas = canvas;
    this.pen = canvas.getContext("2d");
    this.still = matchMedia("(prefers-reduced-motion: reduce)");
    this.mode = "off";
    this.news = {};
    Object.assign(this, { level: .16, live: 0, green: 0, power: 0, shown: 0, white: 0, phase: 0, before: 0, side: 0 });
    const step = (at) => { requestAnimationFrame(step); if (!document.hidden) this.draw(at); };
    requestAnimationFrame(step);
  }

  show(mode, news = {}) { this.mode = mode; this.news = news; }

  /* What never moves: the empty glass with its shadow, and the light on top of the water. */
  prepare(side, ratio) {
    const w = Math.round(side * ratio), r = w / 2 * .84;
    this.canvas.width = this.canvas.height = w;
    this.canvas.style.width = this.canvas.style.height = side + "px";
    const layer = (paint) => {
      const c = document.createElement("canvas"), p = c.getContext("2d");
      c.width = c.height = w;
      p.translate(w / 2, w / 2);
      paint(p);
      return c;
    };
    const round = (p, x, y, from, to, stops) => { const g = p.createRadialGradient(x, y, from, x, y, to); for (const [at, color] of stops) g.addColorStop(at, color); return g; };
    const disc = (p, size, fill) => { p.beginPath(); p.arc(0, 0, size, 0, 7); p.fillStyle = fill; p.fill(); };
    this.back = layer((p) => {
      p.save();
      p.shadowColor = "rgba(18,32,60,.17)"; p.shadowBlur = r * .17; p.shadowOffsetY = r * .075;
      disc(p, r * .985, "#fff");
      p.restore();
      disc(p, r, round(p, 0, -r * .1, r * .4, r * 1.06, [[0, "#ffffff"], [.62, "#f8fafd"], [1, "#e3e9f2"]]));
    });
    this.front = layer((p) => {
      disc(p, r, round(p, 0, r * .04, r * .72, r, [[0, "rgba(11,35,80,0)"], [.7, "rgba(11,35,80,.035)"], [1, "rgba(11,35,80,.17)"]]));
      p.save();                                 // a window, reflected at the upper left
      p.rotate(-.72);
      p.scale(1, .42);
      p.translate(0, -r * 1.62);
      disc(p, r * .46, round(p, 0, 0, 0, r * .46, [[0, "rgba(255,255,255,.85)"], [.5, "rgba(255,255,255,.4)"], [1, "rgba(255,255,255,0)"]]));
      p.restore();
      const rim = p.createLinearGradient(0, -r, 0, r);
      rim.addColorStop(0, "rgba(255,255,255,1)"); rim.addColorStop(.45, "rgba(255,255,255,.55)"); rim.addColorStop(1, "rgba(255,255,255,.95)");
      p.strokeStyle = rim; p.lineWidth = r * .03;
      p.beginPath(); p.arc(0, 0, r * .972, 0, 7); p.stroke();
      p.strokeStyle = "rgba(70,90,125,.26)"; p.lineWidth = Math.max(1, r * .007);
      p.beginPath(); p.arc(0, 0, r * .993, 0, 7); p.stroke();
    });
    this.side = side;
    this.ratio = ratio;
    this.r = r;
  }

  water(top, high, turn, colors) {
    const { pen, r } = this, g = pen.createLinearGradient(0, top - high, 0, r);
    pen.beginPath();
    pen.moveTo(-r, r);
    for (let i = 0; i <= 56; i++) {
      const x = i / 56;
      pen.lineTo(-r + 2 * r * x, top + Math.sin(x * 5.2 + turn) * high + Math.sin(x * 9.1 - turn * .7) * high * .35);
    }
    pen.lineTo(r, r);
    colors.forEach((c, i) => g.addColorStop(i / (colors.length - 1), c));
    pen.fillStyle = g;
    pen.fill();
  }

  draw(at) {
    const busy = this.mode === "helping", on = busy || this.mode === "ready", room = this.canvas.parentElement;
    if (!room || !busy && this.green < .01 && at - this.before < 30) return;        // calm water needs fewer pictures
    const ratio = Math.min(devicePixelRatio || 1, 3), most = innerWidth > 700 && innerHeight > 700 ? 480 : 300;
    const side = Math.max(60, Math.min(room.clientWidth, room.clientHeight, most));
    if (side !== this.side || ratio !== this.ratio) this.prepare(side, ratio);
    const dt = Math.min((at - this.before) / 1000, .05), k = 1 - Math.exp(-dt * 3), { pen, r, news } = this, to = (name, goal) => { this[name] += (goal - this[name]) * k; };
    this.before = at;
    to("level", busy ? .36 + .54 * Math.min(news.fraction || 0, 1) : on ? .36 : .16);
    to("live", on ? 1 : 0);
    to("green", busy ? 1 : 0);
    to("power", busy ? 1 : on ? .3 : .1);
    to("shown", busy ? news.speed || 0 : 0);
    to("white", this.level > .7 ? 1 : 0);                                   // only once the water covers the digits completely
    if (!this.still.matches) this.phase += dt * (1 + 2 * this.power);

    const mix = (a, b, f) => a.map((v, i) => v + (b[i] - v) * f), css = (c, a = 1) => `rgba(${c.map(Math.round).join()},${a})`;
    const color = (grey, blue, green) => mix(mix(grey, blue, this.live), green, this.green);
    const light = color([203, 214, 228], [104, 184, 255], [112, 232, 140]), deep = color([171, 187, 208], [0, 113, 227], [28, 176, 78]), glow = color([190, 203, 220], [64, 160, 255], [82, 214, 118]);
    const w = this.canvas.width, top = r * .955 * (1 - 2 * this.level), high = r * (.018 + .034 * this.power);
    pen.setTransform(1, 0, 0, 1, 0, 0);
    pen.clearRect(0, 0, w, w);
    pen.drawImage(this.back, 0, 0);
    pen.translate(w / 2, w / 2);
    pen.save();
    pen.beginPath(); pen.arc(0, 0, r * .955, 0, 7); pen.clip();
    this.water(top - r * .045, high, this.phase * 1.15 + 2, [css(light, .5), css(glow, .5)]);
    this.water(top, high, -this.phase * 1.5, [css(light), css(mix(light, deep, .75)), css(deep)]);
    const g = pen.createRadialGradient(0, r * .95, 0, 0, r * .95, r * .8);  // light gathers at the bottom of the glass
    g.addColorStop(0, css(mix(glow, [255, 255, 255], .25), .6)); g.addColorStop(1, css(glow, 0));
    pen.beginPath(); pen.rect(-r, top + high * 2, 2 * r, 2 * r); pen.fillStyle = g; pen.fill();
    for (let i = 0; i < 6 && this.power > .35; i++) {
      const f = (this.phase * (.1 + .025 * i) + i * .37) % 1, y = r * .9 - f * (r * .9 - top);
      pen.fillStyle = `rgba(255,255,255,${.5 * this.green * Math.min(1, (1 - f) * 4) * Math.min(1, f * 6)})`;
      pen.beginPath(); pen.arc(r * Math.sin(i * 2.4 + this.phase * .3) * .55, y, r * (.012 + .007 * (i % 3)), 0, 7); pen.fill();
    }
    pen.restore();
    pen.setTransform(1, 0, 0, 1, 0, 0);
    pen.drawImage(this.front, 0, 0);
    if (this.green < .02) return;
    pen.translate(w / 2, w / 2);
    pen.globalAlpha = this.green;
    pen.fillStyle = css(mix([16, 62, 38], [255, 255, 255], this.white));
    pen.textAlign = "center";
    const font = (size) => { pen.font = `600 ${size}px -apple-system, "Inter Latin", system-ui, sans-serif`; if ("letterSpacing" in pen) pen.letterSpacing = -.03 * size + "px"; };
    font(r * .54);
    pen.fillText((this.shown / 1e6).toFixed(this.shown > 99.95e6 ? 0 : 1), 0, r * .1);
    font(r * .15);
    pen.fillText("MB/s", 0, r * .34);
    pen.globalAlpha = 1;
  }
};
