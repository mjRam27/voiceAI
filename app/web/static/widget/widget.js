// Manoj's walkthrough agent: a small panel that guides the user through the current website.
// Loaded by the bookmarklet or the Chrome extension. Self-contained: Shadow DOM, no dependencies.
// It sends a text outline of the visible page (labels and text, never field values) and can
// highlight or scroll to elements. It never clicks, types or submits anything.
(function () {
  if (window.__mvaWidget) { window.__mvaWidget.toggle(); return; }
  const cfg = window.__MVA_CONFIG || {};
  const BASE = (cfg.base || "").replace(/\/$/, "");
  const TOKEN = cfg.token || "";
  if (!BASE || !TOKEN) { alert("Walkthrough agent: missing configuration. Create a new shortcut."); return; }

  // ------------------------------------------------------------------ UI
  const host = document.createElement("div");
  host.id = "mva-walkthrough-host";
  host.style.cssText = "position:fixed;right:18px;bottom:18px;z-index:2147483647;";
  const root = host.attachShadow({ mode: "open" });
  root.innerHTML = `
  <style>
    :host, * { box-sizing: border-box; font-family: Inter, system-ui, -apple-system, "Segoe UI", sans-serif; }
    .panel { width: 340px; max-height: 70vh; display: flex; flex-direction: column; background: #12161f; color: #e8ecf3;
      border: 1px solid #2e3648; border-radius: 16px; box-shadow: 0 20px 60px rgba(0,0,0,.45); overflow: hidden; font-size: 14px; }
    .hd { display: flex; align-items: center; gap: 10px; padding: 12px 14px; border-bottom: 1px solid #232a38; }
    .orb { width: 26px; height: 26px; border-radius: 50%; background: radial-gradient(circle at 35% 30%, #c9c0ff, #8b7bff 45%, #1f8fa0);
      box-shadow: 0 0 14px rgba(139,123,255,.7); transition: transform .15s; }
    .orb.talk { animation: pulse .6s ease-in-out infinite alternate; } .orb.listen { box-shadow: 0 0 16px rgba(53,214,163,.9); }
    @keyframes pulse { to { transform: scale(1.18); } }
    .t { flex: 1; } .t b { display: block; font-size: 14px; } .t span { font-size: 12px; color: #a3acbd; }
    .timer { font-family: ui-monospace, monospace; font-size: 12px; color: #a3acbd; }
    button { font: inherit; cursor: pointer; }
    .x { background: none; border: 0; color: #a3acbd; font-size: 16px; padding: 2px 6px; }
    .body { flex: 1; overflow-y: auto; padding: 12px 14px; display: flex; flex-direction: column; gap: 8px; min-height: 120px; }
    .m { max-width: 90%; line-height: 1.45; } .m.user { align-self: flex-end; background: #2a2620; color: #f3e9da; padding: 7px 11px; border-radius: 12px 12px 4px 12px; }
    .m.sys { align-self: center; font-size: 12px; color: #a3acbd; text-align: center; }
    .chips { display: flex; gap: 6px; flex-wrap: wrap; padding: 0 14px 8px; }
    .chips button { border: 1px solid #2e3648; background: #171c27; color: #e8ecf3; border-radius: 999px; padding: 5px 11px; font-size: 12.5px; }
    .ft { display: flex; gap: 6px; padding: 10px 12px; border-top: 1px solid #232a38; }
    .ft input { flex: 1; min-width: 0; background: #0f1219; border: 1px solid #2e3648; color: #e8ecf3; border-radius: 999px; padding: 8px 12px; outline: none; }
    .ft button { border: 1px solid #2e3648; background: #171c27; color: #e8ecf3; border-radius: 999px; padding: 0 12px; }
    .ft .mic.on { border-color: #35d6a3; color: #35d6a3; }
    .go { background: linear-gradient(135deg,#7a68ff,#44c2e3) !important; color: #0a0c11 !important; border: 0 !important; font-weight: 600; }
    .notice { font-size: 12.5px; color: #a3acbd; line-height: 1.5; }
    .notice b { color: #e8ecf3; }
    .hl { position: fixed; pointer-events: none; border: 2.5px solid #f08a4b; border-radius: 8px; box-shadow: 0 0 0 6px rgba(240,138,75,.2);
      transition: all .35s ease; z-index: 2147483646; }
    .hl span { position: absolute; left: -2px; top: -26px; background: #1b1b1b; color: #fff; font-size: 12px; font-weight: 600; padding: 2px 8px; border-radius: 6px; white-space: nowrap; }
    .hidden { display: none !important; }
  </style>
  <div class="hl hidden"><span></span></div>
  <div class="panel">
    <div class="hd"><div class="orb"></div><div class="t"><b>Walkthrough agent</b><span class="st">Ready</span></div>
      <span class="timer"></span><button class="x" title="Close">✕</button></div>
    <div class="body"><div class="m sys notice"><b>Before you start:</b> to guide you, this sends the visible text and
      labels of this page to Manoj's server and an AI model. It never sends what you type into the page, and it can't
      click anything. Don't use it on pages with passwords or private data.</div></div>
    <div class="chips"></div>
    <div class="ft"><input placeholder="Ask about this page…" maxlength="500"><button class="mic" title="Talk">🎙</button>
      <button class="go">Start</button></div>
  </div>`;
  document.documentElement.appendChild(host);

  const $ = (s) => root.querySelector(s);
  const body = $(".body"), chipsEl = $(".chips"), input = $(".ft input"), goBtn = $(".go"), micBtn = $(".mic"), orb = $(".orb");
  const hl = $(".hl");
  let cid = null, stream = null, es = null, ended = false, speaking = false, listening = false, rec = null, micOn = false;
  let deadline = 0, timerI = null, lastActivity = Date.now(), idleSent = false, idleNudgeMs = 10000, hlTarget = null;

  function add(cls, text) {
    const d = document.createElement("div"); d.className = "m " + cls; d.textContent = text;
    body.appendChild(d); body.scrollTop = 1e9; return d;
  }
  function state(text, mode) { $(".st").textContent = text; orb.className = "orb " + (mode || ""); }
  function chips(opts) {
    chipsEl.replaceChildren(...(opts || []).map((o) => { const b = document.createElement("button"); b.textContent = o; b.onclick = () => send(o); return b; }));
  }

  // ------------------------------------------------------------ the page
  const KIND = (el) => {
    const t = el.tagName.toLowerCase(), role = el.getAttribute("role");
    if (/^h[1-3]$/.test(t)) return "heading";
    if (t === "a") return "link";
    if (t === "button" || role === "button" || (t === "input" && /submit|button/.test(el.type))) return "button";
    if (role === "tab") return "tab";
    if (role === "menuitem") return "menu";
    if (t === "select") return "dropdown";
    if (t === "textarea" || t === "input") return "field";
    return t;
  };
  function label(el) {
    if (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT") {
      const byFor = el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      return (el.getAttribute("aria-label") || byFor?.innerText || el.closest("label")?.innerText || el.placeholder || el.name || "field").trim();
    }
    return (el.getAttribute("aria-label") || el.innerText || el.title || "").trim();
  }
  function visible(el) {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none";
  }
  function outline() {
    const sel = "h1,h2,h3,a[href],button,[role=button],[role=tab],[role=menuitem],input:not([type=hidden]):not([type=password]),select,textarea";
    const els = [...document.querySelectorAll(sel)].filter((e) => !host.contains(e) && visible(e)).slice(0, 200);
    const elements = els.map((e, i) => {
      const id = "e" + i; e.setAttribute("data-mva-id", id);
      return { id, kind: KIND(e), text: label(e).replace(/\s+/g, " ").slice(0, 100) };
    }).filter((x) => x.text);
    const main = document.querySelector("main, [role=main], article") || document.body;
    return { url: location.href.split("#")[0].slice(0, 300), title: document.title.slice(0, 200),
      text: (main.innerText || "").replace(/\s+/g, " ").slice(0, 2500), elements };
  }
  function byId(id) { return document.querySelector(`[data-mva-id="${CSS.escape(id)}"]`); }
  function placeHl() {
    if (!hlTarget || !document.contains(hlTarget)) { hl.classList.add("hidden"); return; }
    const r = hlTarget.getBoundingClientRect();
    Object.assign(hl.style, { left: r.left - 4 + "px", top: r.top - 4 + "px", width: r.width + 8 + "px", height: r.height + 8 + "px" });
    hl.classList.remove("hidden");
  }
  window.addEventListener("scroll", placeHl, true); window.addEventListener("resize", placeHl);

  // ------------------------------------------------------------- network
  async function api(path, data) {
    const r = await fetch(BASE + path, { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + TOKEN },
      body: JSON.stringify(data || {}) });
    let j = {}; try { j = await r.json(); } catch (_) {}
    return { ok: r.ok, status: r.status, data: j };
  }

  async function start() {
    goBtn.disabled = true; state("Connecting…");
    const { ok, status, data } = await api("/api/widget/start", { page: outline() });
    goBtn.disabled = false;
    if (!ok) {
      if (status === 402) add("sys", "You've used your free minutes. To get more, email Manoj from the Billing page of the demo.");
      else if (status === 401) add("sys", "This shortcut was revoked. Create a new one on the demo's Shortcut page.");
      else add("sys", data.error || "Couldn't start. Try again in a moment.");
      state("Ready"); return false;
    }
    cid = data.cid; stream = data.stream; idleNudgeMs = (data.idle_nudge_s || 10) * 1000; ended = false;
    deadline = Date.now() + data.limit_s * 1000;
    clearInterval(timerI); timerI = setInterval(tick, 500);
    goBtn.textContent = "End";
    es = new EventSource(`${BASE}/api/widget/events/${encodeURIComponent(cid)}?k=${encodeURIComponent(stream)}`);
    es.onmessage = (m) => onEvent(JSON.parse(m.data));
    return true;
  }

  function tick() {
    const left = Math.max(0, Math.round((deadline - Date.now()) / 1000));
    $(".timer").textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
    if (!ended && !speaking && !idleSent && Date.now() - lastActivity > idleNudgeMs) { idleSent = true; api("/api/widget/idle", { cid }); }
  }

  function onEvent(ev) {
    if (ev.kind === "say") { add("agent", ev.text); speak(ev.text); }
    else if (ev.kind === "ui" && ev.action === "chips") chips(ev.options);
    else if (ev.kind === "ui" && (ev.action === "highlight" || ev.action === "scroll")) {
      const el = byId(ev.id); if (!el) return;
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      if (ev.action === "highlight") { hlTarget = el; hl.querySelector("span").textContent = ev.note || "Here"; setTimeout(placeHl, 350); }
    } else if (ev.kind === "end") { ended = true; finish(ev.message); }
  }

  async function send(text) {
    text = (text || "").trim(); if (!text) return;
    if (!cid && !(await start())) return;
    chips([]); add("user", text); lastActivity = Date.now(); idleSent = false; state("Thinking…");
    const { ok, data } = await api("/api/widget/turn", { cid, text, page: outline() });
    if (!ok && data.error) add("sys", data.error);
  }

  function finish(message) {
    clearInterval(timerI); es?.close(); stopMic();
    cid = null; goBtn.textContent = "Start"; state("Session ended");
    if (message) add("sys", "Session ended.");
    hlTarget = null; placeHl();
  }

  // --------------------------------------------------------------- voice
  const queue = [];
  function speak(text) { if (!window.speechSynthesis) return; queue.push(text); if (!speaking) next(); }
  function next() {
    const t = queue.shift();
    if (!t) { speaking = false; lastActivity = Date.now(); state(micOn ? "Listening" : "Ready", micOn ? "listen" : ""); resumeMic(); return; }
    speaking = true; pauseMic(); state("Speaking", "talk");
    const u = new SpeechSynthesisUtterance(t); u.rate = 1.04; u.onend = u.onerror = next; speechSynthesis.speak(u);
  }
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  function pauseMic() { if (rec && listening) { try { rec.abort(); } catch (_) {} listening = false; } }
  function resumeMic() { if (micOn && rec && !listening && !speaking && !ended) { try { rec.start(); listening = true; } catch (_) {} } }
  function stopMic() { micOn = false; micBtn.classList.remove("on"); pauseMic(); }
  micBtn.onclick = async () => {
    if (!SR) { add("sys", "Voice input needs Chrome or Edge. You can type instead."); return; }
    if (micOn) { stopMic(); return; }
    if (!cid && !(await start())) return;
    if (!rec) {
      rec = new SR(); rec.lang = navigator.language || "en-US"; rec.continuous = true; rec.interimResults = false;
      rec.onresult = (e) => { const r = e.results[e.results.length - 1]; if (r.isFinal) send(r[0].transcript); };
      rec.onend = () => { listening = false; resumeMic(); };
    }
    micOn = true; micBtn.classList.add("on"); resumeMic(); state("Listening", "listen");
  };

  // -------------------------------------------------------------- wiring
  goBtn.onclick = async () => {
    if (cid) { await api("/api/widget/end", { cid }); return; }
    if (await start()) add("sys", "Connected. Ask anything about this page.");
  };
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { const v = input.value; input.value = ""; send(v); } });
  let open = true;
  function toggle() { open = !open; host.style.display = open ? "" : "none"; if (!open) { hlTarget = null; placeHl(); speechSynthesis?.cancel(); } }
  $(".x").onclick = async () => { if (cid) await api("/api/widget/end", { cid }); toggle(); };
  window.__mvaWidget = { toggle };
})();
