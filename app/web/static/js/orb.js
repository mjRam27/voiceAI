// The voice orb: a canvas blob that breathes when idle, swirls while thinking,
// and deforms with the real audio level when the agent (violet/cyan) or the
// user (green) is speaking. While the agent talks, it emits floating notes.

class AudioMeter {
  constructor(ctx, mediaStreamTrack) {
    this.source = ctx.createMediaStreamSource(new MediaStream([mediaStreamTrack]));
    this.analyser = ctx.createAnalyser();
    this.analyser.fftSize = 256;
    this.analyser.smoothingTimeConstant = 0.6;
    this.source.connect(this.analyser);
    this.time = new Uint8Array(this.analyser.fftSize);
    this.freq = new Uint8Array(this.analyser.frequencyBinCount);
  }
  level() {
    this.analyser.getByteTimeDomainData(this.time);
    let sum = 0;
    for (const v of this.time) { const d = (v - 128) / 128; sum += d * d; }
    return Math.min(1, Math.sqrt(sum / this.time.length) * 3.2);
  }
  bins() { this.analyser.getByteFrequencyData(this.freq); return this.freq; }
  disconnect() { try { this.source.disconnect(); } catch (_) {} }
}

class VoiceOrb {
  constructor(canvas, notesEl) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.notesEl = notesEl;
    this.mode = "idle";           // idle | listening | thinking | speaking
    this.agent = 0; this.user = 0; // smoothed levels 0..1
    this.target = { agent: 0, user: 0 };
    this.bins = null;
    this.t = 0;
    this.lastNote = 0;
    this.reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
    new ResizeObserver(() => this.resize()).observe(canvas);
    this.resize();
    requestAnimationFrame((ts) => this.frame(ts));
  }

  resize() {
    const dpr = window.devicePixelRatio || 1;
    const r = this.canvas.getBoundingClientRect();
    this.canvas.width = Math.max(1, r.width * dpr);
    this.canvas.height = Math.max(1, r.height * dpr);
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.w = r.width; this.h = r.height;
  }

  setMode(mode) { this.mode = mode; }
  setLevels(agent, user, bins) { this.target.agent = agent; this.target.user = user; this.bins = bins; }

  frame(ts) {
    this.t = ts / 1000;
    this.agent += (this.target.agent - this.agent) * 0.28;
    this.user += (this.target.user - this.user) * 0.28;
    this.draw();
    if (this.mode === "speaking") this.maybeNote(ts);
    requestAnimationFrame((t) => this.frame(t));
  }

  palette() {
    switch (this.mode) {
      case "speaking": return ["#b3a8ff", "#8b7bff", "#3fd0e0"];
      case "listening": return this.user > 0.05 ? ["#9cf5d6", "#35d6a3", "#1c8f8f"] : ["#9ab3c9", "#4d6a8a", "#2a3a5c"];
      case "thinking": return ["#c9b8ff", "#7a68ff", "#3a2f8f"];
      default: return ["#6f7a96", "#3d4763", "#232a3d"];
    }
  }

  draw() {
    const { ctx, w, h, t } = this;
    if (!w || !h || w < 12 || h < 12) return;  // not laid out yet (or hidden)
    const cx = w / 2, cy = h / 2;
    const base = Math.min(w, h) * 0.27;
    const energy = this.mode === "speaking" ? this.agent
      : this.mode === "listening" ? this.user * 0.9
      : this.mode === "thinking" ? 0.12 : 0.04;
    const [c0, c1, c2] = this.palette();
    ctx.clearRect(0, 0, w, h);

    // halo
    // keep the halo inside the canvas so its edge never shows as a square
    const haloR = Math.min(base * (1.75 + energy * 0.4), Math.min(w, h) / 2 - 1);
    const halo = ctx.createRadialGradient(cx, cy, base * 0.6, cx, cy, haloR);
    halo.addColorStop(0, hexA(c1, 0.28 + energy * 0.25));
    halo.addColorStop(1, hexA(c1, 0));
    ctx.fillStyle = halo;
    ctx.fillRect(0, 0, w, h);

    // frequency ring
    if (this.bins && (this.mode === "speaking" || (this.mode === "listening" && this.user > 0.04))) {
      const n = 72, ringR = base * 1.32;
      ctx.lineCap = "round";
      ctx.lineWidth = Math.max(2, base * 0.02);
      for (let i = 0; i < n; i++) {
        const v = this.bins[Math.floor((i < n / 2 ? i : n - i) * (this.bins.length * 0.7) / (n / 2))] / 255;
        const a = (i / n) * Math.PI * 2 - Math.PI / 2;
        const len = base * (0.04 + v * 0.38);
        ctx.strokeStyle = hexA(i % 2 ? c2 : c1, 0.35 + v * 0.6);
        ctx.beginPath();
        ctx.moveTo(cx + Math.cos(a) * ringR, cy + Math.sin(a) * ringR);
        ctx.lineTo(cx + Math.cos(a) * (ringR + len), cy + Math.sin(a) * (ringR + len));
        ctx.stroke();
      }
    }

    // blob
    const pts = 120, speed = this.reduced ? 0.2 : 1;
    ctx.beginPath();
    for (let i = 0; i <= pts; i++) {
      const a = (i / pts) * Math.PI * 2;
      const wobble = 0.5 * Math.sin(3 * a + t * 2.1 * speed) + 0.3 * Math.sin(5 * a - t * 1.7 * speed)
        + 0.2 * Math.sin(7 * a + t * 3.3 * speed);
      const breathe = 1 + 0.035 * Math.sin(t * 1.3 * speed);
      const r = base * breathe + base * (0.04 + energy * 0.42) * wobble;
      const x = cx + Math.cos(a) * r, y = cy + Math.sin(a) * r;
      i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
    }
    ctx.closePath();
    const swirl = this.mode === "thinking" ? t * 1.6 : t * 0.3;
    const gx = cx + Math.cos(swirl) * base * 0.35, gy = cy + Math.sin(swirl) * base * 0.35;
    const fill = ctx.createRadialGradient(gx - base * 0.2, gy - base * 0.3, base * 0.05, cx, cy, base * 1.25);
    fill.addColorStop(0, c0);
    fill.addColorStop(0.45, c1);
    fill.addColorStop(1, c2);
    ctx.shadowColor = hexA(c1, 0.8);
    ctx.shadowBlur = base * (0.25 + energy * 0.5);
    ctx.fillStyle = fill;
    ctx.fill();
    ctx.shadowBlur = 0;

    // glossy highlight
    const hl = ctx.createRadialGradient(cx - base * 0.3, cy - base * 0.38, 0, cx - base * 0.3, cy - base * 0.38, base * 0.6);
    hl.addColorStop(0, "rgba(255,255,255,0.35)");
    hl.addColorStop(1, "rgba(255,255,255,0)");
    ctx.fillStyle = hl;
    ctx.fill();

    // thinking: orbiting dots
    if (this.mode === "thinking") {
      for (let i = 0; i < 3; i++) {
        const a = t * 2.4 + (i * Math.PI * 2) / 3;
        ctx.fillStyle = hexA("#ffffff", 0.75);
        ctx.beginPath();
        ctx.arc(cx + Math.cos(a) * base * 1.3, cy + Math.sin(a) * base * 1.3, base * 0.035, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }

  maybeNote(ts) {
    if (this.reduced || this.agent < 0.1) return;
    const gap = 520 - this.agent * 380;
    if (ts - this.lastNote < gap) return;
    this.lastNote = ts;
    const el = document.createElement("span");
    el.className = "note" + (Math.random() < 0.5 ? " alt" : "");
    el.textContent = ["♪", "♫", "♩", "♬"][Math.floor(Math.random() * 4)];
    const a = -Math.PI / 2 + (Math.random() - 0.5) * Math.PI * 1.1;  // mostly upwards
    const dist = this.w * (0.38 + Math.random() * 0.2);
    el.style.setProperty("--dx", `${Math.cos(a) * dist}px`);
    el.style.setProperty("--dy", `${Math.sin(a) * dist}px`);
    el.style.setProperty("--rot", `${(Math.random() - 0.5) * 50}deg`);
    el.style.fontSize = `${16 + this.agent * 18}px`;
    this.notesEl.appendChild(el);
    setTimeout(() => el.remove(), 2700);
  }
}

function hexA(hex, alpha) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`;
}

window.AudioMeter = AudioMeter;
window.VoiceOrb = VoiceOrb;
