// Right-hand "task flow" panel. It only renders events the agent publishes;
// all decisions are made server-side. User data is inserted as text, never HTML.

const STEPS = [
  { id: "collect", label: "Collect details", hint: "first name, last name, email" },
  { id: "confirm", label: "Confirm with you" },
  { id: "open_contacts", label: "Open Contacts in EspoCRM" },
  { id: "open_form", label: "Open the create form" },
  { id: "fill_form", label: "Fill the form" },
  { id: "review", label: "Final check before Save", hint: "corrections still accepted here" },
  { id: "save", label: "Click Save", hint: "point of no return" },
  { id: "verify", label: "Verify the stored record", hint: "record page · API read · search" },
  { id: "done", label: "Confirmed to you" },
];
const BROWSER_STEPS = ["open_contacts", "open_form", "fill_form", "review", "save", "verify"];
const FIELDS = ["first_name", "last_name", "email"];

class TaskFlow {
  constructor(el, crmUrl) {
    this.el = el;
    this.crmUrl = crmUrl || "";
    this.workflowId = null;
    this.draft = {};
    this.startedAt = {};
    this.renderSteps();
  }

  setCrmUrl(url) { this.crmUrl = url; }

  renderSteps() {
    const ol = this.el.steps;
    ol.replaceChildren();
    for (const s of STEPS) {
      const li = document.createElement("li");
      li.className = "step";
      li.dataset.step = s.id;
      li.dataset.state = "pending";
      li.innerHTML = '<span class="mark"></span><span class="ms"></span><div class="label"></div><div class="meta"></div><div class="detail"></div>';
      li.querySelector(".label").textContent = s.label;
      li.querySelector(".meta").textContent = s.hint || "";
      ol.appendChild(li);
    }
    this.startedAt = {};
  }

  step(id) { return this.el.steps.querySelector(`[data-step="${id}"]`); }

  setStep(id, state, detail, ts) {
    const li = this.step(id);
    if (!li) return;
    const now = ts ? ts * 1000 : Date.now();
    if (state === "active" && li.dataset.state !== "active") this.startedAt[id] = now;
    // Only machine steps get timings; "collect"/"confirm" just measure the human.
    if (BROWSER_STEPS.includes(id) && ["done", "error", "warning"].includes(state) && this.startedAt[id]) {
      li.querySelector(".ms").textContent = `${Math.max(0, Math.round(now - this.startedAt[id]))} ms`;
    }
    li.dataset.state = state;
    li.querySelector(".detail").textContent = detail || "";
  }

  reset(workflowId) {
    this.workflowId = workflowId;
    this.draft = {};
    this.renderSteps();
    this.el.result.hidden = true;
    this.el.wfId.textContent = `workflow ${workflowId}`;
    for (const f of FIELDS) this.renderField(f, null, null);
  }

  handle(msg) {
    if (msg.workflow_id && msg.workflow_id !== this.workflowId) this.reset(msg.workflow_id);
    if (msg.kind === "state") this.onState(msg.state);
    else if (msg.kind === "step") this.onStep(msg);
    else if (msg.kind === "result") this.onResult(msg.result);
  }

  onState(s) {
    this.el.pill.textContent = s.status;
    this.el.pill.dataset.status = s.status;

    // draft fields, with corrections shown as old -> new
    const corrected = {};
    for (const c of s.changes || []) if (c.old) corrected[c.field] = c.old;
    for (const f of FIELDS) {
      const value = s.draft[f];
      const changed = this.draft[f] !== undefined && this.draft[f] !== value;
      this.renderField(f, value, corrected[f] && corrected[f] !== value ? corrected[f] : null, changed);
    }
    this.draft = { ...s.draft };

    const st = s.status;
    const missing = s.missing_fields || [];
    if (st === "collecting") {
      this.setStep("collect", "active", missing.length ? `waiting for: ${missing.map(label).join(", ")}` : "");
      this.setStep("confirm", "pending");
    } else if (st === "ready") {
      this.setStep("collect", "done");
      const dup = (s.duplicates || []).length;
      this.setStep("confirm", dup ? "warning" : "active",
        dup ? "EspoCRM found a similar contact. Create anyway?" : "waiting for your go-ahead");
      if (!dup) for (const b of BROWSER_STEPS) this.setStep(b, "pending");
    } else if (["executing", "saving", "verifying"].includes(st)) {
      this.setStep("collect", "done");
      this.setStep("confirm", "done");
    } else if (st === "completed") {
      for (const b of BROWSER_STEPS) if (this.step(b).dataset.state !== "done") this.setStep(b, "done");
      this.setStep("done", "done", `record ${s.verified_contact_id}`);
    } else if (st === "cancelled") {
      let hit = false;
      for (const step of STEPS) {
        const li = this.step(step.id);
        if (li.dataset.state === "active" || li.dataset.state === "warning") { this.setStep(step.id, "skipped", "cancelled here, before Save"); hit = true; }
        else if (li.dataset.state === "pending") this.setStep(step.id, "skipped");
      }
      if (!hit) this.setStep("collect", "skipped", "cancelled");
      this.showResult("warn", "Cancelled. Nothing was saved to EspoCRM.", []);
    } else if (st === "failed") {
      const active = STEPS.find((x) => this.step(x.id).dataset.state === "active");
      if (active) this.setStep(active.id, "error", s.last_error || "failed");
    }
  }

  onStep(m) {
    if (m.status === "pending") return;
    this.setStep(m.step, m.status, m.detail, m.ts);
  }

  onResult(r) {
    if (r.ok) {
      const checks = ["record page shows the right name and email", "API read-back matches", "found by email search"];
      this.showResult("ok", r.say, checks, r.record_id);
    } else if (r.outcome === "duplicate_found") {
      this.showResult("warn", r.say, []);
    } else if (r.outcome !== "cancelled") {
      this.showResult("bad", r.say, []);
    }
  }

  showResult(kind, text, checks, recordId) {
    const card = this.el.result;
    card.className = `card result ${kind}`;
    card.replaceChildren();
    const h = document.createElement("h3");
    h.textContent = kind === "ok" ? "Verified in EspoCRM" : kind === "warn" ? "Needs your decision" : "Not confirmed";
    if (kind === "warn" && /cancel/i.test(text)) h.textContent = "Cancelled";
    const p = document.createElement("p");
    p.textContent = text;
    card.append(h, p);
    if (checks.length) {
      const ul = document.createElement("ul");
      for (const c of checks) { const li = document.createElement("li"); li.textContent = c; ul.appendChild(li); }
      card.appendChild(ul);
    }
    if (recordId && this.crmUrl) {
      const a = document.createElement("a");
      a.href = `${this.crmUrl.replace(/\/$/, "")}/#Contact/view/${encodeURIComponent(recordId)}`;
      a.target = "_blank"; a.rel = "noopener";
      a.textContent = `Open record ${recordId} ↗`;
      const pa = document.createElement("p"); pa.style.marginTop = "10px"; pa.appendChild(a);
      card.appendChild(pa);
    }
    card.hidden = false;
  }

  renderField(field, value, oldValue, flash) {
    const dd = this.el.draft.querySelector(`[data-field="${field}"] dd`);
    dd.replaceChildren();
    if (oldValue) {
      const old = document.createElement("span");
      old.className = "old";
      old.textContent = oldValue;
      dd.appendChild(old);
    }
    const v = document.createElement("span");
    v.className = "val" + (value ? "" : " missing") + (flash ? " flash" : "");
    v.textContent = value || (this.workflowId ? "needed" : "—");
    dd.appendChild(v);
  }
}

function label(f) { return { first_name: "first name", last_name: "last name", email: "email" }[f] || f; }

window.TaskFlow = TaskFlow;
