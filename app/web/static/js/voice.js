// Two interchangeable voice transports with the same events:
//   status {state, detail} · agentState {state} · transcript {who, id, text, final} · event {kind, ...}
// LiveKitVoice  = realtime WebRTC voice (server-side STT/LLM/TTS).
// FallbackVoice = browser speech recognition + speech synthesis, text over HTTP/SSE.

class Emitter {
  constructor() { this.handlers = {}; }
  on(name, fn) { (this.handlers[name] ||= []).push(fn); return this; }
  emit(name, data) { for (const fn of this.handlers[name] || []) { try { fn(data); } catch (e) { console.error(e); } } }
}

async function postJSON(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  let data = {};
  try { data = await r.json(); } catch (_) {}
  return { ok: r.ok, status: r.status, data };
}

class VoiceError extends Error {
  constructor(message, { fallback = false, upgrade = false } = {}) { super(message); this.fallback = fallback; this.upgrade = upgrade; }
}

// ------------------------------------------------------------------ LiveKit
class LiveKitVoice extends Emitter {
  constructor(audioCtx) { super(); this.audioCtx = audioCtx; this.mode = "realtime"; this.agentMeter = null; this.userMeter = null; this.muted = false; }

  async start({ mic = true } = {}) {
    if (!window.LivekitClient) throw new VoiceError("Realtime voice library failed to load.", { fallback: true });
    const { ok, status, data } = await postJSON("/api/token");
    if (!ok) throw new VoiceError(data.error || `Token error (${status})`, { fallback: status === 503, upgrade: status === 402 });
    this.limit = data.limit_s;
    const { Room, RoomEvent, Track } = LivekitClient;
    const room = (this.room = new Room({ adaptiveStream: true, dynacast: true,
      audioCaptureDefaults: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } }));
    // Browsers only allow sound shortly after a click/keypress. Unlock playback as early as
    // possible, and tell the page if it's still blocked so it can show a "tap for sound" button.
    room.startAudio().catch(() => {});
    room.on(RoomEvent.AudioPlaybackStatusChanged, () => this.emit("audio", { blocked: !room.canPlaybackAudio }));

    room.on(RoomEvent.TrackSubscribed, (track) => {
      if (track.kind !== Track.Kind.Audio) return;
      const el = track.attach(); el.hidden = true; el.autoplay = true; document.body.appendChild(el);
      el.play?.().catch(() => this.emit("audio", { blocked: true }));
      this.audioEls = [...(this.audioEls || []), el];
      this.agentMeter?.disconnect();
      this.agentMeter = new AudioMeter(this.audioCtx, track.mediaStreamTrack);
    });
    room.on(RoomEvent.DataReceived, (payload, _p, _k, topic) => {
      if (topic !== "crm.workflow") return;
      try { this.emit("event", JSON.parse(new TextDecoder().decode(payload))); } catch (e) { console.warn(e); }
    });
    room.on(RoomEvent.ParticipantAttributesChanged, (changed, participant) => {
      if (participant.isAgent && "lk.agent.state" in changed) this.emit("agentState", { state: changed["lk.agent.state"] });
    });
    room.on(RoomEvent.Disconnected, () => this.emit("status", { state: "ended" }));
    room.registerTextStreamHandler("lk.transcription", async (reader, info) => {
      const who = info.identity === room.localParticipant.identity ? "user" : "agent";
      // One utterance can arrive as several streams (interim, then final); they share a segment id.
      const id = reader.info.attributes?.["lk.segment_id"] || reader.info.id;
      let text = "";
      for await (const chunk of reader) { text += chunk; this.emit("transcript", { who, id, text, final: false }); }
      this.emit("transcript", { who, id, text, final: true });
    });

    await room.connect(data.url, data.token);
    this.room_name = data.room;
    await room.startAudio().catch(() => {});
    if (!room.canPlaybackAudio) this.emit("audio", { blocked: true });
    if (mic) await this.enableMic(); else this.muted = true;
    this.emit("status", { state: "connected", room: data.room, limit: data.limit_s, muted: this.muted });
  }

  async enableMic() {
    const { Track } = LivekitClient;
    await this.room.localParticipant.setMicrophoneEnabled(true);
    this.muted = false;
    if (!this.userMeter) {
      const pub = this.room.localParticipant.getTrackPublication(Track.Source.Microphone);
      if (pub?.track) this.userMeter = new AudioMeter(this.audioCtx, pub.track.mediaStreamTrack);
    }
  }

  /** Typed text is only received once the agent is in the room. */
  waitForAgent(timeoutMs = 20000) {
    const room = this.room;
    const present = () => room && [...room.remoteParticipants.values()].some((p) => p.isAgent);
    if (present()) return Promise.resolve(true);
    return new Promise((resolve) => {
      const done = (ok) => { clearTimeout(timer); room.off(LivekitClient.RoomEvent.ParticipantConnected, check); resolve(ok); };
      const check = () => { if (present()) done(true); };
      const timer = setTimeout(() => done(false), timeoutMs);
      room.on(LivekitClient.RoomEvent.ParticipantConnected, check);
    });
  }

  levels() {
    const a = this.agentMeter ? this.agentMeter.level() : 0;
    const u = this.userMeter && !this.muted ? this.userMeter.level() : 0;
    return { agent: a, user: u, bins: (a > u ? this.agentMeter : this.userMeter)?.bins() || null };
  }

  /** Call from a click/keypress: lets the browser play the agent's voice. */
  async unlockAudio() {
    if (!this.room) return;
    await this.room.startAudio().catch(() => {});
    for (const el of this.audioEls || []) await el.play?.().catch(() => {});
    this.emit("audio", { blocked: !this.room.canPlaybackAudio });
  }

  async sendText(text) {
    if (!(await this.waitForAgent())) throw new VoiceError("The agent hasn't joined yet. Try again in a moment.");
    await this.room?.localParticipant.sendText(text, { topic: "lk.chat" });
  }
  async setMuted(m) {
    if (!m) return this.enableMic();
    this.muted = true;
    await this.room?.localParticipant.setMicrophoneEnabled(false);
  }
  async stop() {
    const r = this.room; this.room = null;
    this.agentMeter?.disconnect(); this.userMeter?.disconnect();
    if (r) await r.disconnect();
  }
}

// ----------------------------------------------------------------- Fallback
class FallbackVoice extends Emitter {
  constructor(audioCtx) {
    super();
    this.audioCtx = audioCtx;
    this.mode = "browser";
    this.queue = [];
    this.speaking = false;
    this.muted = false;
    this.listening = false;
    this.lastActivity = Date.now();
    this.idleSent = false;
    this.ended = false;
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    this.SR = SR || null;
  }

  async start({ mic = true } = {}) {
    const { ok, status, data } = await postJSON("/api/fallback/start");
    if (!ok) throw new VoiceError(data.error || "Couldn't start the conversation.", { upgrade: status === 402 });
    Object.assign(this, { cid: data.cid, limit: data.limit_s, idleNudge: data.idle_nudge_s * 1000 });
    this.es = new EventSource(`/api/fallback/events/${encodeURIComponent(this.cid)}?k=${encodeURIComponent(data.stream)}`);
    this.es.onmessage = (m) => this.onServerEvent(JSON.parse(m.data));
    this.es.onerror = () => { if (this.ended) this.es.close(); };
    if (mic) await this.enableMic(); else this.muted = true;
    this.idleTimer = setInterval(() => this.checkIdle(), 1000);
    this.emit("status", { state: "connected", room: this.cid, limit: this.limit, muted: this.muted,
      note: this.SR ? null : "This browser can't do speech recognition, so type your messages instead (Chrome or Edge can do both)." });
    this.emit("agentState", { state: "thinking" });
  }

  async enableMic() {
    this.muted = false;
    if (!this.stream) {
      try {
        this.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
        this.userMeter = new AudioMeter(this.audioCtx, this.stream.getAudioTracks()[0]);
      } catch (_) { /* typing still works */ }
    }
    if (this.SR && !this.rec) this.setupRecognition(); else this.maybeListen();
  }

  waitForAgent() { return Promise.resolve(true); }

  setupRecognition() {
    const rec = (this.rec = new this.SR());
    rec.lang = "en-US"; rec.continuous = true; rec.interimResults = true;
    let interimId = null;
    rec.onresult = (e) => {
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i], text = r[0].transcript.trim();
        if (!text) continue;
        this.lastActivity = Date.now(); this.idleSent = false;
        interimId ||= "u" + Date.now();
        this.emit("transcript", { who: "user", id: interimId, text, final: r.isFinal });
        if (r.isFinal) { const id = interimId; interimId = null; this.send(text, id); }
      }
    };
    rec.onend = () => { this.listening = false; this.maybeListen(); };
    rec.onerror = (e) => { if (e.error === "not-allowed") this.emit("status", { state: "connected", note: "Microphone blocked, so you can type instead." }); };
    this.maybeListen();
  }

  maybeListen() {
    // Don't listen while speaking: the mic would hear the agent's own voice.
    if (!this.rec || this.listening || this.speaking || this.muted || this.ended) return;
    try { this.rec.start(); this.listening = true; this.emit("agentState", { state: "listening" }); } catch (_) {}
  }

  async send(text, id) {
    this.lastActivity = Date.now(); this.idleSent = false;
    this.emit("agentState", { state: "thinking" });
    const { ok, data } = await postJSON("/api/fallback/turn", { cid: this.cid, text });
    if (!ok && data.error) this.emit("transcript", { who: "agent", id: "e" + Date.now(), text: data.error, final: true });
  }

  async sendText(text) { this.emit("transcript", { who: "user", id: "t" + Date.now(), text, final: true }); await this.send(text); }

  onServerEvent(ev) {
    if (ev.kind === "say") {
      this.emit("transcript", { who: "agent", id: "a" + Date.now() + Math.random(), text: ev.text, final: true });
      this.speak(ev.text);
      return;
    }
    this.emit("event", ev);
    if (ev.kind === "end") {
      this.ended = true;  // the server already closed it; stop once the goodbye has been spoken
      if (!this.speaking && !this.queue.length) setTimeout(() => this.stop(), 300);
    }
  }

  speak(text) {
    if (!window.speechSynthesis) return;
    this.queue.push(text);
    if (!this.speaking) this.speakNext();
  }

  speakNext() {
    const text = this.queue.shift();
    if (!text) {
      this.speaking = false; this.lastActivity = Date.now();
      if (this.ended) this.stop(); else this.maybeListen();
      return;
    }
    this.speaking = true;
    if (this.listening) { try { this.rec.abort(); } catch (_) {} this.listening = false; }
    this.emit("agentState", { state: "speaking" });
    const u = new SpeechSynthesisUtterance(text);
    const voice = speechSynthesis.getVoices().find((v) => /en[-_]/i.test(v.lang) && /Google|Natural|Samantha|Aria/i.test(v.name));
    if (voice) u.voice = voice;
    u.rate = 1.04;
    u.onend = u.onerror = () => this.speakNext();
    speechSynthesis.speak(u);
  }

  /** Stop the agent talking (tap the orb). */
  interrupt() { this.queue = []; speechSynthesis.cancel(); this.speaking = false; this.maybeListen(); }

  checkIdle() {
    if (this.ended || this.speaking || this.idleSent) return;
    if (Date.now() - this.lastActivity > this.idleNudge) {
      this.idleSent = true;
      postJSON("/api/fallback/idle", { cid: this.cid });
    }
  }

  levels() {
    const t = performance.now() / 1000;
    const agent = this.speaking ? 0.45 + 0.3 * Math.abs(Math.sin(t * 9) * Math.sin(t * 3.3)) : 0;
    const user = this.userMeter && this.listening ? this.userMeter.level() : 0;
    return { agent, user, bins: this.userMeter?.bins() || null };
  }

  async setMuted(m) {
    if (!m) return this.enableMic();
    this.muted = true;
    if (this.listening) { this.rec?.abort(); this.listening = false; }
  }

  async stop() {
    if (this.stopped) return;
    this.stopped = true;
    clearInterval(this.idleTimer);
    if (!this.ended) { this.ended = true; await postJSON("/api/fallback/end", { cid: this.cid }); }
    try { this.rec?.abort(); } catch (_) {}
    speechSynthesis?.cancel();
    this.es?.close();
    this.stream?.getTracks().forEach((t) => t.stop());
    this.userMeter?.disconnect();
    this.emit("status", { state: "ended" });
  }
}

window.LiveKitVoice = LiveKitVoice;
window.FallbackVoice = FallbackVoice;
window.VoiceError = VoiceError;
