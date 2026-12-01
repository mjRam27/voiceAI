// The live demo page. Voice transport -> orb, chat, chips, timer, agent cursor,
// live browser view and task flow. ?preview replays a sample session offline.
(async function () {
  const $ = (id) => document.getElementById(id);
  const preview = new URLSearchParams(location.search).has("preview");
  const orb = new VoiceOrb($("orb"), $("notes"));
  const flow = new TaskFlow({ steps: $("steps"), draft: $("draft"), pill: $("statusPill"), result: $("resultCard"), wfId: $("wfId") });
  let crm = null, voice = null, audioCtx = null, roomName = null, timerHandle = null, deadline = 0;

  // ---------------------------------------------------------------- tabs
  function stageTab(name) {
    document.querySelectorAll("[data-stage]").forEach((b) => b.classList.toggle("on", b.dataset.stage === name));
    $("crm").hidden = name !== "crm";
    $("live").hidden = name !== "live";
    if (name !== "crm") $("cursor").classList.remove("on");
  }
  function sideTab(name) {
    document.querySelectorAll("[data-side]").forEach((b) => b.classList.toggle("on", b.dataset.side === name));
    document.querySelectorAll("[data-pane]").forEach((p) => (p.hidden = p.dataset.pane !== name));
    if (name === "flow") $("flowBadge").hidden = true;
    if (name === "history") loadHistory();
  }

  // --------------------------------------------------------- history/quota
  const fmtMin = (s) => `${(s / 60).toFixed(1)} min`;
  async function loadHistory() {
    const [acct, hist] = await Promise.all([fetch("/api/account").then((r) => r.json()), fetch("/api/history").then((r) => r.json())]);
    const q = acct.quota;
    $("quotaBox").innerHTML = q.unlimited ? `<b>Unlimited minutes</b> on this account.`
      : `<div><b>${fmtMin(q.remaining_s)}</b> of ${acct.free_minutes} free minutes left</div>
         <div class="qbar"><span style="--w:${Math.min(100, (100 * q.used_s) / Math.max(1, q.limit_s))}%"></span></div>
         <button class="link-btn" data-upgrade>Need more? Upgrade</button>`;
    $("quotaBox").querySelector("[data-upgrade]")?.addEventListener("click", showUpgrade);
    const list = $("histList");
    list.replaceChildren();
    if (!hist.conversations.length) { list.innerHTML = '<li class="muted">No conversations yet.</li>'; return; }
    for (const c of hist.conversations) {
      const li = document.createElement("li");
      const when = new Date(c.started * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
      const label = { voice: "Voice", fallback: "Browser voice", shortcut: "Shortcut" }[c.kind] || c.kind;
      li.innerHTML = `<button class="hist-row"><b></b><span></span><small></small></button><div class="hist-msgs" hidden></div>`;
      li.querySelector("b").textContent = when;
      li.querySelector("span").textContent = `${label} · ${Math.max(1, Math.round(c.seconds / 60))} min${c.reason ? " · " + c.reason.replace("_", " ") : ""}`;
      li.querySelector("small").textContent = c.summary || (c.messages.find((m) => m.role === "user")?.text ?? "No messages");
      const msgs = li.querySelector(".hist-msgs");
      for (const m of c.messages) {
        const p = document.createElement("p");
        p.className = m.role; p.textContent = m.text; msgs.appendChild(p);
      }
      li.querySelector(".hist-row").onclick = () => (msgs.hidden = !msgs.hidden);
      list.appendChild(li);
    }
  }
  $("histDelete").addEventListener("click", async () => {
    if (!confirm("Delete your saved conversations? The agent will no longer remember them.")) return;
    await fetch("/api/history/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    loadHistory();
  });

  async function showUpgrade() {
    const acct = await fetch("/api/account").then((r) => r.json()).catch(() => ({}));
    const to = acct.contact_email || window.APP_CONFIG?.contact_email;
    const link = $("upgradeMail");
    if (to) {
      link.href = `mailto:${to}?subject=${encodeURIComponent("Upgrade request: voice agent demo")}&body=${encodeURIComponent(`Hi Manoj,\n\nI'd like more minutes for the voice agent demo.\nAccount: ${acct.email || ""}\n\nThanks!`)}`;
      link.hidden = false;
    } else link.hidden = true;
    $("upgrade").hidden = false;
  }
  $("upgradeClose").addEventListener("click", () => ($("upgrade").hidden = true));
  document.querySelectorAll("[data-stage]").forEach((b) => b.addEventListener("click", () => stageTab(b.dataset.stage)));
  document.querySelectorAll("[data-side]").forEach((b) => b.addEventListener("click", () => sideTab(b.dataset.side)));

  // ------------------------------------------------------------ sample CRM
  try {
    const r = await fetch("/api/crm");
    if (r.status === 401) { location.href = "/login"; return; }
    crm = new SampleCRM($("crm"), await r.json());
  } catch (e) {
    $("crm").innerHTML = '<div class="crm-loading">Couldn\'t load the sample CRM.</div>';
  }

  // --------------------------------------------------------- agent cursor
  const cursor = $("cursor");
  function pointAt(target) {
    const el = crm?.target(target);
    if (!el || !el.getClientRects().length) return;  // missing, or hidden (e.g. the sidebar on phones)
    stageTab("crm");
    el.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "smooth" });
    setTimeout(() => {
      const fr = $("frame").getBoundingClientRect(), r = el.getBoundingClientRect();
      const x = Math.min(fr.width - 80, Math.max(4, r.left - fr.left + Math.min(r.width * 0.5, 60)));
      const y = Math.min(fr.height - 30, Math.max(4, r.top - fr.top + Math.min(r.height * 0.5, 24)));
      cursor.style.transform = `translate(${x}px, ${y}px)`;
      cursor.classList.add("on");
      document.querySelectorAll(".tour-hl").forEach((n) => n.classList.remove("tour-hl"));
      el.classList.add("tour-hl");
      setTimeout(() => el.classList.remove("tour-hl"), 3500);
    }, 250);
  }

  // ------------------------------------------------------------------ chat
  const bubbles = new Map();
  function say(who, id, text, final = true) {
    let el = bubbles.get(id);
    if (!el) {
      el = document.createElement("div");
      el.className = `msg ${who}`;
      $("chat").appendChild(el);
      bubbles.set(id, el);
    }
    el.textContent = text;
    el.classList.toggle("interim", !final && who === "user");
    if (who === "user") $("chips").replaceChildren();
    $("chat").parentElement.scrollTop = 1e9;
  }
  function system(text) { say("system", "s" + Date.now() + Math.random(), text); }
  function chips(options) {
    const box = $("chips");
    box.replaceChildren();
    for (const o of options || []) {
      const b = document.createElement("button");
      b.textContent = o;
      b.addEventListener("click", () => { box.replaceChildren(); sendText(o); });
      box.appendChild(b);
    }
    $("chat").parentElement.scrollTop = 1e9;
  }

  // ------------------------------------------------------------- timer
  function startTimer(limitSeconds) {
    deadline = Date.now() + limitSeconds * 1000;
    clearInterval(timerHandle);
    $("timer").classList.add("live");
    const tick = () => {
      const left = Math.max(0, Math.round((deadline - Date.now()) / 1000));
      $("timer").textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
      $("timer").classList.toggle("warn", left <= 30);
      if (left <= 0) { clearInterval(timerHandle); setTimeout(() => voice && stop("time"), 9000); }
    };
    tick();
    timerHandle = setInterval(tick, 500);
  }

  // ------------------------------------------------------------ live view
  let lastSeq = 0;
  function showFrame(seq) {
    if (!roomName || seq <= lastSeq) return;
    lastSeq = seq;
    const img = new Image();
    img.onload = () => { $("liveImg").src = img.src; $("liveImg").hidden = false; $("liveEmpty").hidden = true; };
    img.src = `/api/frames/${encodeURIComponent(roomName)}?seq=${seq}`;
  }

  // --------------------------------------------------------- agent events
  const STATE_TEXT = { listening: "<strong>Listening</strong>", thinking: "<strong>Thinking</strong>…", speaking: "<strong>Speaking</strong> · tap the orb to interrupt",
    initializing: "Joining…", idle: "<strong>Listening</strong>" };
  function agentState(s) {
    orb.setMode(s === "idle" ? "listening" : ["listening", "thinking", "speaking"].includes(s) ? s : "idle");
    $("agentState").innerHTML = STATE_TEXT[s] || "";
  }

  function log(text, cls = "", code = "") {
    const li = document.createElement("li"), t = document.createElement("time"), s = document.createElement("span");
    t.textContent = new Date().toLocaleTimeString([], { hour12: false });
    s.textContent = text; if (cls) s.className = cls;
    if (code) { const c = document.createElement("code"); c.textContent = " " + code; s.appendChild(c); }
    li.append(t, s); $("log").prepend(li);
  }
  const metrics = {};
  function metric(name, ms) {
    const labels = { end_of_utterance: "end of speech → turn", transcription: "speech → text", llm_first_token: "LLM first token", tts_first_audio: "TTS first audio" };
    metrics[name] = ms;
    $("metrics").replaceChildren(...Object.entries(metrics).map(([k, v]) => {
      const c = document.createElement("span"); c.className = "chip"; c.textContent = labels[k] || k;
      const b = document.createElement("b"); b.textContent = `${v} ms`; c.appendChild(b); return c;
    }));
  }

  function onEvent(ev) {
    switch (ev.kind) {
      case "ui":
        if (!crm) return;
        if (ev.action === "navigate") { stageTab("crm"); crm.navigate(ev.screen); pointAt(`nav-${ev.screen}`); }
        else if (ev.action === "point") pointAt(ev.target);
        else if (ev.action === "search") { stageTab("crm"); crm.search(ev.query); pointAt("contacts-count"); }
        else if (ev.action === "open") { stageTab("crm"); crm.open(ev.kind, ev.id); }
        else if (ev.action === "open_message") { stageTab("crm"); crm.openMessage(ev.index); pointAt("inbox-message"); }
        else if (ev.action === "draft_reply") { stageTab("crm"); crm.draftReply(ev.index, ev.text); }
        else if (ev.action === "chips") chips(ev.options);
        break;
      case "state": case "step": case "result": {
        flow.handle(ev);
        const st = ev.state?.status;
        if (ev.kind === "state" && st && st !== "collecting" && st !== "ready" && $("flowBadge")) {
          if (document.querySelector('[data-side="flow"]').classList.contains("on") === false) { $("flowBadge").hidden = false; $("flowBadge").textContent = st; }
        }
        if (ev.kind === "state" && ["executing", "saving", "verifying"].includes(st)) { stageTab("live"); $("liveDot").hidden = false; }
        if (ev.kind === "state" && ["completed", "cancelled", "failed"].includes(st)) $("liveDot").hidden = true;
        if (ev.kind === "step" && ev.status === "active") log(`browser: ${ev.step.replaceAll("_", " ")}`);
        if (ev.kind === "result") log(ev.result.say, ev.result.ok ? "ok" : "err");
        break;
      }
      case "frame": showFrame(ev.seq); break;
      case "tool": {
        let args = ""; try { args = Object.entries(JSON.parse(ev.args || "{}")).map(([k, v]) => `${k}=${v}`).join(" "); } catch (_) {}
        log("tool", "", `${ev.name}(${args})`); break;
      }
      case "metric": metric(ev.name, ev.ms); break;
      case "session": if (ev.limit_s) startTimer(ev.limit_s); if (ev.warning) system("About 30 seconds left in this session."); break;
      case "browser":
        if (ev.status === "ready") log("browser: logged in to EspoCRM", "ok");
        else if (ev.status === "error") log(`browser: ${ev.detail}`, "err");
        break;
      case "end": showEnd(ev.reason, ev.message); break;
    }
  }

  // ------------------------------------------------------------- session
  function setLive(on) {
    $("startBtn").textContent = on ? "End" : "Start talking";
    $("startBtn").classList.toggle("live", on);
    $("micBtn").disabled = !on;  // typing is always allowed; it starts a session if needed
  }

  function showMic(muted) {
    $("micBtn").classList.toggle("off", muted);
    $("micBtn").title = muted ? "Turn the microphone on" : "Mute microphone";
  }

  let starting = null;
  async function start(opts = { mic: true }) {
    if (starting) return starting;  // a click and a typed message at the same time start one session
    starting = doStart(opts).finally(() => (starting = null));
    return starting;
  }

  async function doStart(opts) {
    $("overlay").hidden = true;
    document.querySelector(".msg.intro")?.remove();
    $("startBtn").disabled = true;
    $("hint").textContent = ""; $("hint").className = "hint";
    audioCtx = audioCtx || new AudioContext();
    await audioCtx.resume();
    const cfg = window.APP_CONFIG || await fetch("/api/config").then((r) => r.json());
    let candidate = null;
    try {
      if (cfg.voice_ready) {
        candidate = wire(new LiveKitVoice(audioCtx));
        await candidate.start(opts);
      } else throw new VoiceError("Realtime voice isn't configured.", { fallback: true });
    } catch (e) {
      try { await candidate?.stop(); } catch (_) {}
      if (e.upgrade) { $("startBtn").disabled = false; showUpgrade(); return; }
      if (!(e.fallback || e.name === "ConnectionError" || /connect|webrtc|ice/i.test(e.message || ""))) {
        $("startBtn").disabled = false;
        $("hint").textContent = e.message; $("hint").className = "hint err";
        return;
      }
      // Safer fallback: browser speech + the same server-side agent and tools.
      try {
        candidate = wire(new FallbackVoice(audioCtx));
        await candidate.start(opts);
        system("Using your browser's voice: realtime voice isn't available right now.");
      } catch (e2) {
        $("startBtn").disabled = false;
        if (e2.upgrade) { showUpgrade(); return; }
        $("hint").textContent = e2.message; $("hint").className = "hint err";
        return;
      }
    }
    voice = candidate;
    const badge = $("modeBadge");
    badge.hidden = false;
    badge.textContent = voice.mode === "realtime" ? "● Realtime voice" : "● Browser voice (fallback)";
    badge.classList.toggle("fallback", voice.mode !== "realtime");
    $("startBtn").disabled = false;
    setLive(true);
  }

  function wire(v) {
    v.on("status", (s) => {
      if (s.state === "connected") {
        roomName = s.room; lastSeq = 0;
        if ($("chat").children.length) system(`New session · ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`);
        if (s.limit) startTimer(s.limit);
        if (s.note) system(s.note);
        showMic(!!s.muted);
        if (s.muted) system("Microphone is off. Tap 🎙 to talk, or keep typing.");
        log(`session started (${v.mode})`, "ok");
      } else if (s.state === "ended" && voice === v) finish();
    });
    v.on("agentState", (s) => agentState(s.state));
    v.on("audio", (a) => ($("soundBtn").hidden = !a.blocked));
    v.on("transcript", (t) => say(t.who, t.id, t.text, t.final));
    v.on("event", onEvent);
    return v;
  }

  async function stop() {
    const v = voice; voice = null;
    if (v) await v.stop();
    finish();
  }

  function finish() {
    voice = null;
    if (!document.querySelector('[data-pane="history"]').hidden) setTimeout(loadHistory, 1500);
    clearInterval(timerHandle);
    $("timer").classList.remove("live", "warn");
    setLive(false);
    agentState("ended");
    $("agentState").textContent = "Session ended";
    $("liveDot").hidden = true;
  }

  function showEnd(reason, message) {
    const titles = { idle: "Ended after a quiet spell", time_limit: "That's the 6 minutes", user: "Session ended" };
    $("overlayTitle").textContent = titles[reason] || "Session ended";
    $("overlayText").textContent = (message || "") + " Sessions end automatically to keep the demo affordable.";
    setTimeout(() => { $("overlay").hidden = false; }, 2500);
  }

  async function sendText(text) {
    text = text.trim();
    if (!text) return;
    if (!voice) {
      // Typing without a session starts one with the microphone off.
      system("Starting a session…");
      await start({ mic: false });
      if (!voice) return;
    }
    if (voice.mode === "realtime") say("user", "typed" + Date.now(), text);
    try {
      await voice.sendText(text);
    } catch (e) {
      $("hint").textContent = e.message; $("hint").className = "hint err";
    }
  }

  $("startBtn").addEventListener("click", () => (voice ? stop() : start()));
  $("againBtn").addEventListener("click", () => { $("overlay").hidden = true; start(); });
  $("chatForm").addEventListener("submit", (e) => { e.preventDefault(); const v = $("chatInput").value; $("chatInput").value = ""; sendText(v); });
  $("micBtn").addEventListener("click", async () => {
    if (!voice) return;
    await voice.setMuted(!voice.muted);
    showMic(voice.muted);
  });
  $("orbBtn").addEventListener("click", () => voice?.interrupt?.());
  // Any click or keypress counts as permission for the browser to play sound.
  $("soundBtn").addEventListener("click", () => voice?.unlockAudio?.());
  for (const evt of ["pointerdown", "keydown"]) {
    document.addEventListener(evt, () => { if (voice?.unlockAudio && !$("soundBtn").hidden) voice.unlockAudio(); }, true);
  }
  // Free the server-side session (and its browser) as soon as the tab closes.
  window.addEventListener("pagehide", () => {
    if (voice?.mode === "browser" && voice.cid) {
      navigator.sendBeacon?.("/api/fallback/end", new Blob([JSON.stringify({ cid: voice.cid })], { type: "application/json" }));
    } else if (voice) voice.stop();
  });

  (function meter() {
    if (voice) { const l = voice.levels(); orb.setLevels(l.agent, l.user, l.bins); }
    else if (!preview) orb.setLevels(0, 0, null);
    requestAnimationFrame(meter);
  })();

  // Back from connecting Gmail.
  const mailResult = new URLSearchParams(location.search).get("mail");
  if (mailResult && crm) {
    const msg = { connected: "Gmail connected. Your inbox is in Inbox → Your Gmail.", failed: "Connecting Gmail didn't work. Please try again.",
      scopes: "Gmail needs both read and send permission. Please try again and allow both.", unavailable: "Email isn't set up on this server." }[mailResult];
    if (mailResult === "connected") { crm.inboxTab = "gmail"; crm.navigate("inbox"); } else { crm.settingsTab = "email"; crm.navigate("settings"); }
    if (msg) crm.toast(msg);
    history.replaceState(null, "", "/app");
  }

  if (preview) runPreview();

  // ------------------------------------------------------------- preview
  function runPreview() {
    let sim = { a: 0, u: 0 };
    const bins = new Uint8Array(128);
    (function loop() {
      const t = performance.now() / 1000;
      for (let i = 0; i < bins.length; i++) bins[i] = Math.max(0, 200 * Math.max(sim.a, sim.u) * Math.abs(Math.sin(i * 0.37 + t * 7)) - i);
      const lv = (x) => x * (0.55 + 0.45 * Math.abs(Math.sin(t * 9) * Math.sin(t * 3.7)));
      orb.setLevels(lv(sim.a), lv(sim.u), bins);
      requestAnimationFrame(loop);
    })();
    const agent = (text, ms = 2200) => { agentState("speaking"); sim.a = 0.7; say("agent", "p" + Math.random(), text); setTimeout(() => { sim.a = 0; agentState("listening"); }, ms); };
    const user = (text) => { agentState("listening"); sim.u = 0.6; say("user", "u" + Math.random(), text); setTimeout(() => (sim.u = 0), 1200); };
    const ui = (action, extra) => onEvent({ kind: "ui", action, ...extra });
    $("modeBadge").hidden = false; $("modeBadge").textContent = "● Preview (no connection)";
    startTimer(360);
    const steps = [
      [300, () => agent("Hi, I'm Manoj's voice agent. I can show you around this sample CRM, or create a real contact in EspoCRM.")],
      [600, () => ui("chips", { options: ["Show me around", "Create a contact"] })],
      [3200, () => user("Show me around.")],
      [4400, () => { ui("navigate", { screen: "home" }); agent("This is the home screen: an open pipeline, this month's wins, new leads and the win rate.", 2600); }],
      [5200, () => ui("point", { target: "kpi-pipeline" })],
      [7600, () => user("How many contacts do we have?")],
      [8800, () => { ui("navigate", { screen: "contacts" }); ui("point", { target: "contacts-count" }); agent("We have 1,024 contacts. Most are leads, and about a third are customers.", 2600); }],
      [12000, () => { ui("navigate", { screen: "deals" }); agent("Here's the deals board, sorted by stage.", 2000); }],
      [12800, () => ui("point", { target: "stage-Negotiation" })],
      [15000, () => { ui("navigate", { screen: "forecast" }); ui("point", { target: "forecast-expected" }); agent("And this is what the team expects to close this month.", 2200); }],
      [17600, () => ui("chips", { options: ["Open the inbox", "Create a contact"] })],
    ];
    for (const [ms, fn] of steps) setTimeout(fn, ms);
    $("startBtn").disabled = true;
    $("hint").textContent = "Preview: a replay of a sample session (no microphone, no AI calls).";
  }
})();
