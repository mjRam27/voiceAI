// The sample CRM ("Lumen Analytics"). Renders the server's seeded dataset and lets the
// visitor use it: tick tasks, quick-add records, drag deals between stages, toggle automations.
// Those edits live in this browser tab only (the agent's tools read the original dataset).
// Elements the agent can point at carry data-tour="..." (see TOUR_TARGETS in sample_data.py).

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => "$" + Math.round(n).toLocaleString("en-US");
const kmoney = (n) => "$" + Math.round(n / 1000) + "k";
const initials = (name) => name.split(" ").map((p) => p[0]).slice(0, 2).join("");
const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/;
const PAGE = 50;
const STAGE_PROB = { New: 0.1, Qualified: 0.25, Proposal: 0.5, Negotiation: 0.75, Won: 1 };

/** RFC 4180-ish CSV parser: quoted fields, escaped quotes, commas/newlines inside quotes, ; or , separators. */
function parseCSV(text) {
  text = text.replace(/^﻿/, "");
  const firstLine = text.split(/\r?\n/, 1)[0];
  const sep = (firstLine.match(/;/g) || []).length > (firstLine.match(/,/g) || []).length ? ";" : ",";
  const rows = []; let row = [], field = "", q = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (q) {
      if (ch === '"' && text[i + 1] === '"') { field += '"'; i++; }
      else if (ch === '"') q = false;
      else field += ch;
    } else if (ch === '"') q = true;
    else if (ch === sep) { row.push(field); field = ""; }
    else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(field); field = "";
      if (row.some((c) => c.trim())) rows.push(row);
      row = [];
    } else field += ch;
  }
  row.push(field);
  if (row.some((c) => c.trim())) rows.push(row);
  return rows;
}

/** Guess which contact field a CSV header means. */
function guessField(header) {
  const h = String(header).toLowerCase().replace(/[^a-z]/g, "");
  const map = {
    first_name: ["firstname", "first", "givenname", "forename"], last_name: ["lastname", "last", "surname", "familyname"],
    name: ["name", "fullname", "contactname", "contact"], email: ["email", "emailaddress", "workemail", "mail", "emailid"],
    company: ["company", "organization", "organisation", "account", "companyname", "employer"],
    phone: ["phone", "phonenumber", "mobile", "tel", "telephone", "cell"], title: ["title", "jobtitle", "position", "role"],
    city: ["city", "town", "location"], status: ["status", "stage", "type", "leadstatus"], source: ["source", "leadsource", "channel"],
  };
  for (const [field, names] of Object.entries(map)) if (names.includes(h)) return field;
  return "skip";
}

const NAV = [
  ["home", "Home", "⌂"], ["inbox", "Inbox", "✉"], ["tasks", "Tasks", "☑"],
  ["-", "Sales"], ["contacts", "Contacts", "👤"], ["companies", "Companies", "▦"], ["deals", "Deals", "◫"], ["forecast", "Forecast", "↗"],
  ["-", "Work smarter"], ["automations", "Automations", "⚡"], ["reports", "Reports", "▤"],
];

class SampleCRM {
  constructor(root, data, { onNavigate } = {}) {
    this.root = root;
    this.d = data;
    this.d.tasks.forEach((t, i) => (t.id = `t${i}`));
    this.d.automations.forEach((a, i) => (a.id = `a${i}`));
    this.onNavigate = onNavigate || (() => {});
    this.screen = "home";
    this.query = "";
    this.page = 0;
    this.colors = Object.fromEntries(data.team.map((m) => [m.name, m.color]));
    this.recalc();
    this.root.innerHTML = this.shell();
    this.main = this.root.querySelector(".crm-main");
    this.root.querySelector(".crm-side").addEventListener("click", (e) => {
      const a = e.target.closest("[data-nav]");
      if (a) { e.preventDefault(); this.navigate(a.dataset.nav, true); }
    });
    this.root.querySelector(".crm-search").addEventListener("keydown", (e) => {
      if (e.key === "Enter") this.search(e.target.value);
    });
    this.root.querySelector(".crm-quick").addEventListener("click", () => this.quickAdd("contact"));
    this.navigate("home");
  }

  // ------------------------------------------------------------ derived numbers
  recalc() {
    const D = this.d, open = D.deals.filter((x) => x.stage !== "Won"), won = D.deals.filter((x) => x.stage === "Won");
    D.overview = {
      ...D.overview,
      contacts: D.contacts.length,
      companies: D.companies.length,
      open_pipeline: open.reduce((a, x) => a + x.amount, 0),
      won_this_month: won.reduce((a, x) => a + x.amount, 0),
      won_deals: won.length,
      new_leads: D.contacts.filter((c) => c.status === "New").length,
      due_today: D.tasks.filter((t) => t.due === "Today" && !t.done).length,
    };
    const expected = D.deals.reduce((a, x) => a + x.amount * STAGE_PROB[x.stage], 0);
    const byOwner = {};
    for (const x of D.deals) byOwner[x.owner] = (byOwner[x.owner] || 0) + x.amount * STAGE_PROB[x.stage];
    D.forecast = {
      ...D.forecast, expected, already_won: D.overview.won_this_month, best_case: D.deals.reduce((a, x) => a + x.amount, 0),
      target_pct: Math.round((100 * expected) / D.monthly_target),
      by_owner: Object.entries(byOwner).map(([owner, v]) => ({ owner, expected: v })).sort((a, b) => b.expected - a.expected),
    };
    D.pipeline = D.stages.map((s) => ({ stage: s, count: D.deals.filter((x) => x.stage === s).length,
      amount: D.deals.filter((x) => x.stage === s).reduce((a, x) => a + x.amount, 0) }));
    this.updateBadges();
  }

  updateBadges() {
    if (!this.root.querySelector) return;
    const t = this.root.querySelector('[data-nav="tasks"] .badge');
    if (t) t.textContent = this.d.overview.due_today;
    const i = this.root.querySelector('[data-nav="inbox"] .badge');
    if (i) i.textContent = this.d.inbox.filter((m) => m.unread).length;
  }

  rerender() { this.main.innerHTML = this[`r_${this.screen}`](); this.bind(); }

  toast(text) {
    const t = this.root.querySelector(".crm-toast");
    t.textContent = text;
    t.hidden = false;
    t.classList.remove("show"); void t.offsetWidth; t.classList.add("show");
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => (t.hidden = true), 3200);
  }

  shell() {
    const nav = NAV.map(([id, label, icon]) => id === "-"
      ? `<div class="crm-nav-group">${esc(label)}</div>`
      : `<a href="#" class="crm-nav" data-nav="${id}" data-tour="nav-${id}"><span class="ic">${icon}</span>${esc(label)}${
        id === "inbox" ? `<span class="badge">${this.d.inbox.filter((m) => m.unread).length}</span>` : ""}${
        id === "tasks" ? `<span class="badge">${this.d.overview.due_today}</span>` : ""}</a>`).join("");
    const u = this.d.user;
    return `
      <aside class="crm-side">
        <div class="crm-co"><span class="crm-logo">◐</span>${esc(this.d.company_name)}</div>
        <nav>${nav}</nav>
        <div class="crm-side-foot">
          <a href="#" class="crm-nav" data-nav="settings" data-tour="nav-settings"><span class="ic">⚙</span>Settings</a>
          <div class="crm-me"><span class="av" style="background:${this.colors[u.name] || "#5b5bd6"}">${esc(u.initials)}</span>
            <div><b>${esc(u.name)}</b><small>${esc(u.title)}</small></div></div>
        </div>
      </aside>
      <section class="crm-body">
        <header class="crm-top">
          <input class="crm-search" data-tour="search" placeholder="Search contacts, companies, emails…" aria-label="Search">
          <button class="crm-quick" data-tour="quick-add">＋ Quick add</button>
          <span class="crm-icon">🔔</span><span class="crm-icon">?</span>
          <span class="av sm" style="background:${this.colors[u.name] || "#5b5bd6"}">${esc(u.initials)}</span>
        </header>
        <div class="crm-main"></div>
        <div class="crm-drawer" hidden></div>
        <div class="crm-modal-wrap" hidden></div>
        <div class="crm-toast" role="status" hidden></div>
      </section>`;
  }

  navigate(screen, byUser = false) {
    if (!this[`r_${screen}`]) return;
    this.screen = screen;
    this.closeDrawer();
    for (const a of this.root.querySelectorAll("[data-nav]")) a.classList.toggle("on", a.dataset.nav === screen);
    this.main.innerHTML = this[`r_${screen}`]();
    this.main.scrollTop = 0;
    this.main.classList.remove("enter"); void this.main.offsetWidth; this.main.classList.add("enter");
    this.bind();
    if (byUser) this.onNavigate(screen);
  }

  target(id) { return this.root.querySelector(`[data-tour="${CSS.escape(id)}"]`); }

  search(query) {
    this.query = query; this.page = 0;
    this.root.querySelector(".crm-search").value = query;
    if (this.screen !== "contacts") this.navigate("contacts"); else this.rerender();
  }

  open(kind, id) {
    const pool = { contact: this.d.contacts, company: this.d.companies, deal: this.d.deals }[kind];
    const rec = pool?.find((r) => r.id === id);
    if (!rec) return;
    const drawer = this.root.querySelector(".crm-drawer");
    drawer.innerHTML = this[`d_${kind}`](rec);
    drawer.hidden = false;
    drawer.querySelector(".x").addEventListener("click", () => this.closeDrawer());
    drawer.querySelectorAll("[data-stage-to]").forEach((b) => b.addEventListener("click", () => {
      this.moveDeal(rec.id, b.dataset.stageTo);
      this.open("deal", rec.id);
    }));
  }

  closeDrawer() { const d = this.root.querySelector(".crm-drawer"); if (d) d.hidden = true; }

  /** Agent: open a sample-inbox message (stays on the Inbox). */
  openMessage(index) {
    if (this.screen !== "inbox" || (this.inboxTab || "sample") !== "sample") { this.inboxTab = "sample"; this.navigate("inbox"); }
    this.main.querySelector(`.inbox-item[data-i="${Number(index)}"]`)?.click();
  }

  /** Agent: put a drafted reply in the reply box. The user presses Send. */
  draftReply(index, text) {
    this.openMessage(index);
    const form = this.main.querySelector(".inbox-read .reply");
    const input = form?.querySelector("input");
    if (!input) return;
    input.value = text;
    input.focus();
    form.classList.add("tour-hl");
    setTimeout(() => form.classList.remove("tour-hl"), 3500);
    this.toast("Draft ready. Check it and press Send.");
  }

  // ------------------------------------------------------------- interactions
  bind() {
    const M = this.main;
    M.querySelectorAll("[data-open]").forEach((el) => el.addEventListener("click", (e) => {
      if (e.target.closest("a, .cb")) return;
      const [kind, id] = el.dataset.open.split(":"); this.open(kind, id);
    }));
    M.querySelectorAll("[data-add]").forEach((b) => b.addEventListener("click", () => this.quickAdd(b.dataset.add)));
    M.querySelectorAll('[data-action="import"]').forEach((b) => b.addEventListener("click", () => this.importFlow()));
    M.querySelectorAll('[data-action="soon"]').forEach((b) => b.addEventListener("click", () =>
      this.toast("Not in this demo yet. Ask the agent to create a real contact in EspoCRM.")));
    M.querySelectorAll("[data-settings]").forEach((t) => t.addEventListener("click", () => { this.settingsTab = t.dataset.settings; this.rerender(); }));
    M.querySelectorAll("[data-inbox]").forEach((t) => t.addEventListener("click", () => { this.inboxTab = t.dataset.inbox; this.rerender(); }));
    if (this.screen === "settings") this.fillSettings();
    if (this.screen === "inbox" && this.inboxTab === "gmail") this.loadGmail();
    M.querySelectorAll("[data-pill]").forEach((p) => p.addEventListener("click", () => {
      p.parentElement.querySelectorAll("[data-pill]").forEach((x) => x.classList.toggle("on", x === p));
    }));
    M.querySelectorAll(".cb[data-task]").forEach((cb) => cb.addEventListener("click", (e) => {
      e.stopPropagation();
      const t = this.d.tasks.find((x) => x.id === cb.dataset.task);
      t.done = !t.done;
      this.recalc(); this.rerender();
      this.toast(t.done ? `Done: ${t.title}` : `Reopened: ${t.title}`);
    }));
    M.querySelectorAll(".switch[data-auto]").forEach((sw) => sw.addEventListener("click", () => {
      const a = this.d.automations.find((x) => x.id === sw.dataset.auto);
      a.on = !a.on; sw.classList.toggle("on", a.on);
      this.toast(`${a.name} is ${a.on ? "on" : "off"}.`);
    }));

    // pagination + live filter on contacts
    M.querySelector(".pager")?.addEventListener("click", (e) => {
      const b = e.target.closest("button[data-p]"); if (!b) return;
      this.page = Number(b.dataset.p); this.rerender();
    });
    const filter = M.querySelector(".contacts-filter");
    filter?.addEventListener("input", (e) => {
      this.query = e.target.value; this.page = 0;
      const pos = e.target.selectionStart;
      this.rerender();
      const f = this.main.querySelector(".contacts-filter"); f.focus(); f.setSelectionRange(pos, pos);
    });

    // inbox
    M.querySelectorAll(".inbox-item").forEach((el) => el.addEventListener("click", () => {
      const m = this.d.inbox[Number(el.dataset.i)];
      m.unread = false; this.updateBadges();
      M.querySelectorAll(".inbox-item").forEach((x) => x.classList.toggle("on", x === el));
      el.classList.remove("unread");
      M.querySelector(".inbox-read").innerHTML = this.message(m);
      this.bindReply();
    }));
    this.bindReply();

    // deals: drag and drop between stages
    M.querySelectorAll(".deal[draggable]").forEach((card) => {
      card.addEventListener("dragstart", (e) => {
        e.dataTransfer.setData("text/plain", card.dataset.id); e.dataTransfer.effectAllowed = "move";
        card.classList.add("dragging");
      });
      card.addEventListener("dragend", () => card.classList.remove("dragging"));
    });
    M.querySelectorAll(".col[data-stage]").forEach((col) => {
      col.addEventListener("dragover", (e) => { e.preventDefault(); e.dataTransfer.dropEffect = "move"; col.classList.add("over"); });
      col.addEventListener("dragleave", (e) => { if (!col.contains(e.relatedTarget)) col.classList.remove("over"); });
      col.addEventListener("drop", (e) => {
        e.preventDefault(); col.classList.remove("over");
        const id = e.dataTransfer.getData("text/plain");
        if (id) this.moveDeal(id, col.dataset.stage);
      });
    });
  }

  bindReply() {
    const read = this.main.querySelector(".inbox-read");
    if (!read) return;
    const input = read.querySelector(".reply input");
    read.querySelectorAll(".replies .pill").forEach((p) => p.addEventListener("click", () => { input.value = p.textContent; input.focus(); }));
    read.querySelector(".reply")?.addEventListener("submit", (e) => {
      e.preventDefault();
      if (!input.value.trim()) return this.toast("Write a reply first.");
      this.toast("Reply sent (demo only, nothing leaves this page).");
      input.value = "";
    });
  }

  moveDeal(id, stage) {
    const deal = this.d.deals.find((x) => x.id === id);
    if (!deal || deal.stage === stage) return;
    const from = deal.stage;
    deal.stage = stage;
    this.recalc();
    if (this.screen === "deals" || this.screen === "forecast" || this.screen === "home") this.rerender();
    this.toast(`${deal.company} moved from ${from} to ${stage}.`);
  }

  // ------------------------------------------------------------- quick add
  quickAdd(type = "contact") {
    const wrap = this.root.querySelector(".crm-modal-wrap");
    const companies = this.d.companies.map((c) => `<option value="${esc(c.name)}">`).join("");
    const owners = this.d.team.slice(0, 4).map((m) => `<option>${esc(m.name)}</option>`).join("");
    const forms = {
      contact: `<div class="row2"><label>First name<input name="first" required maxlength="60"></label><label>Last name<input name="last" required maxlength="60"></label></div>
        <label>Email<input name="email" type="email" required maxlength="120"></label>
        <div class="row2"><label>Company<input name="company" list="qa-cos" maxlength="80"></label>
        <label>Status<select name="status"><option>New</option><option>Lead</option><option>Customer</option></select></label></div>`,
      deal: `<label>Company<input name="company" list="qa-cos" required maxlength="80"></label>
        <label>Deal name<input name="label" placeholder="e.g. Annual plan" maxlength="60"></label>
        <div class="row2"><label>Amount ($)<input name="amount" type="number" min="100" step="100" required></label>
        <label>Stage<select name="stage">${this.d.stages.map((s) => `<option>${s}</option>`).join("")}</select></label></div>
        <label>Owner<select name="owner">${owners}</select></label>`,
      task: `<label>Task<input name="title" required maxlength="100"></label>
        <div class="row2"><label>Related to<input name="related" list="qa-cos" maxlength="80"></label>
        <label>Due<select name="due"><option>Today</option><option>Thu</option><option>Fri</option></select></label></div>
        <label>Type<select name="type"><option>Call</option><option>Email</option><option>Meeting</option><option>Document</option></select></label>`,
      company: `<label>Company name<input name="name" required maxlength="80"></label>
        <div class="row2"><label>Industry<input name="industry" maxlength="40" placeholder="e.g. Software"></label>
        <label>Owner<select name="owner">${owners}</select></label></div>`,
    };
    const tabs = ["contact", "deal", "task", "company"].map((t) => `<button type="button" data-qa="${t}" class="${t === type ? "on" : ""}">${t[0].toUpperCase() + t.slice(1)}</button>`).join("");
    wrap.innerHTML = `<form class="crm-modal" novalidate>
        <div class="qa-h"><b>Quick add</b><button type="button" class="x" aria-label="Close">✕</button></div>
        <div class="qa-tabs">${tabs}</div>
        <div class="qa-body">${forms[type]}</div>
        <p class="qa-err" hidden></p>
        <p class="qa-note">Adds to this sample CRM in your browser only. To create a <b>real</b> contact, ask the agent: it'll do it in EspoCRM.</p>
        <div class="qa-f"><button type="button" class="ghost qa-cancel">Cancel</button><button class="primary">Add ${type}</button></div>
        <datalist id="qa-cos">${companies}</datalist>
      </form>`;
    wrap.hidden = false;
    const form = wrap.querySelector("form");
    const close = () => (wrap.hidden = true);
    form.querySelector(".x").onclick = close;
    form.querySelector(".qa-cancel").onclick = close;
    wrap.onclick = (e) => { if (e.target === wrap) close(); };
    form.querySelectorAll("[data-qa]").forEach((b) => (b.onclick = () => this.quickAdd(b.dataset.qa)));
    form.querySelector("input")?.focus();
    form.onsubmit = (e) => {
      e.preventDefault();
      const f = Object.fromEntries(new FormData(form).entries());
      const error = this.addRecord(type, f);
      if (error) { const p = form.querySelector(".qa-err"); p.textContent = error; p.hidden = false; return; }
      close();
    };
  }

  async saveContacts(rows) {
    // Contacts are saved to the user's account on the server (which re-validates them).
    const r = await fetch("/api/crm/contacts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ contacts: rows }) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || "Couldn't save.");
    for (const c of data.contacts) {
      const co = this.d.companies.find((x) => x.name.toLowerCase() === String(c.company).toLowerCase());
      if (co) { c.company_id = co.id; c.owner = co.owner; co.contacts += 1; }
    }
    this.d.contacts.unshift(...data.contacts);
    this.recalc();
    return data;
  }

  addRecord(type, f) {
    const D = this.d, trim = (v) => String(v || "").trim();
    const company = D.companies.find((c) => c.name.toLowerCase() === trim(f.company).toLowerCase());
    if (type === "contact") {
      const first = trim(f.first), last = trim(f.last), email = trim(f.email);
      if (!first || !last) return "First and last name are required.";
      if (!EMAIL_RE.test(email)) return "That email address isn't valid.";
      if (D.contacts.some((c) => c.email.toLowerCase() === email.toLowerCase())) return "A contact with that email already exists.";
      this.saveContacts([{ first_name: first, last_name: last, email, company: company?.name || trim(f.company), status: f.status, source: "Quick add" }])
        .then((res) => {
          if (!res.added) return this.toast(`Not added: ${res.skipped?.[0]?.reason || "invalid"}.`);
          const c = res.contacts[0];
          this.query = ""; this.page = 0; this.navigate("contacts"); this.open("contact", c.id);
          this.toast(`${c.name} saved to your sample CRM.`);
        })
        .catch((e) => this.toast(e.message));
    } else if (type === "deal") {
      const amount = Number(f.amount);
      if (!trim(f.company)) return "Company is required.";
      if (!(amount > 0)) return "Enter an amount.";
      const d = { id: `d${Date.now()}`, name: `${trim(f.company)}: ${trim(f.label) || "New deal"}`, company: trim(f.company), amount,
        stage: f.stage || "New", owner: f.owner || D.user.name, contact: null, close: "—" };
      D.deals.push(d);
      this.recalc(); this.navigate("deals");
      this.toast(`${d.name} added to ${d.stage}.`);
    } else if (type === "task") {
      if (!trim(f.title)) return "Describe the task.";
      D.tasks.unshift({ id: `t${Date.now()}`, title: trim(f.title), related: trim(f.related) || "—", type: f.type || "Call", due: f.due || "Today", done: false });
      this.recalc(); this.navigate("tasks");
      this.toast("Task added.");
    } else if (type === "company") {
      const name = trim(f.name);
      if (!name) return "Company name is required.";
      if (company || D.companies.some((c) => c.name.toLowerCase() === name.toLowerCase())) return "That company already exists.";
      D.companies.unshift({ id: `co${Date.now()}`, name, industry: trim(f.industry) || "—", owner: f.owner || D.user.name,
        domain: "", contacts: 0, open_deals: 0, won: 0, status: "Prospect" });
      this.recalc(); this.navigate("companies");
      this.toast(`${name} added.`);
    }
    return null;
  }

  // ------------------------------------------------------------- CSV import
  importFlow() {
    const wrap = this.root.querySelector(".crm-modal-wrap");
    wrap.innerHTML = `<div class="crm-modal wide">
        <div class="qa-h"><b>Import contacts</b><button type="button" class="x" aria-label="Close">✕</button></div>
        <div class="imp-step">
          <label class="drop"><input type="file" accept=".csv,text/csv" hidden>
            <b>Choose a CSV file</b><span>or drop it here · up to 2,000 rows</span></label>
          <p class="qa-note">Recognised columns: name or first/last name, email, company, phone, title, city, status, source.
            Duplicates and rows without a valid email are skipped. <a href="/static/media/sample_contacts.csv" download>Download a sample CSV</a>.</p>
        </div>
        <p class="qa-err" hidden></p>
      </div>`;
    wrap.hidden = false;
    const close = () => (wrap.hidden = true);
    wrap.querySelector(".x").onclick = close;
    wrap.onclick = (e) => { if (e.target === wrap) close(); };
    const input = wrap.querySelector("input[type=file]");
    const drop = wrap.querySelector(".drop");
    const err = (t) => { const p = wrap.querySelector(".qa-err"); p.textContent = t; p.hidden = !t; };
    const handle = (file) => {
      if (!file) return;
      if (file.size > 2 * 1024 * 1024) return err("That file is over 2 MB.");
      const reader = new FileReader();
      reader.onload = () => {
        const rows = parseCSV(String(reader.result));
        if (rows.length < 2) return err("The file has no data rows.");
        this.importPreview(rows[0], rows.slice(1, 2001));
      };
      reader.readAsText(file);
    };
    input.onchange = () => handle(input.files[0]);
    drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); handle(e.dataTransfer.files[0]); });
  }

  importPreview(header, body) {
    const wrap = this.root.querySelector(".crm-modal-wrap");
    const FIELDS = ["skip", "name", "first_name", "last_name", "email", "company", "phone", "title", "city", "status", "source"];
    const LABEL = { skip: "— skip —", name: "Full name", first_name: "First name", last_name: "Last name", email: "Email", company: "Company",
      phone: "Phone", title: "Title", city: "City", status: "Status", source: "Source" };
    const mapping = header.map(guessField);
    const existing = new Set(this.d.contacts.map((c) => c.email.toLowerCase()));

    const build = () => {
      const seen = new Set(existing), ready = [], skipped = { duplicate: 0, invalid: 0 };
      for (const r of body) {
        const row = {};
        mapping.forEach((f, i) => { if (f !== "skip" && r[i] != null && String(r[i]).trim()) row[f] = String(r[i]).trim(); });
        if (row.name && !(row.first_name && row.last_name)) {
          const [first, ...rest] = row.name.split(/\s+/); row.first_name ||= first; row.last_name ||= rest.join(" ");
        }
        const email = (row.email || "").toLowerCase();
        if (!row.first_name || !row.last_name || !EMAIL_RE.test(email)) { skipped.invalid++; continue; }
        if (seen.has(email)) { skipped.duplicate++; continue; }
        seen.add(email); ready.push(row);
      }
      ready.sort((a, b) => (a.last_name + a.first_name).localeCompare(b.last_name + b.first_name));
      return { ready, skipped };
    };

    let firstRender = true;
    const render = () => {
      const { ready, skipped } = build();
      wrap.innerHTML = `<div class="crm-modal wide" ${firstRender ? "" : 'style="animation:none"'}>
        <div class="qa-h"><b>Import contacts</b><button type="button" class="x" aria-label="Close">✕</button></div>
        <div class="imp-stats"><span><b>${body.length}</b> rows</span><span class="ok"><b>${ready.length}</b> ready</span>
          <span><b>${skipped.duplicate}</b> duplicates</span><span><b>${skipped.invalid}</b> missing name/email</span></div>
        <h4>Match your columns</h4>
        <div class="imp-map">${header.map((h, i) => `<label><span>${esc(h || `Column ${i + 1}`)}</span><select data-col="${i}">${FIELDS.map((f) => `<option value="${f}" ${mapping[i] === f ? "selected" : ""}>${LABEL[f]}</option>`).join("")}</select></label>`).join("")}</div>
        <h4>Preview <span class="muted">sorted by last name</span></h4>
        <div class="table imp-prev"><table><thead><tr><th>Name</th><th>Email</th><th>Company</th><th>Status</th></tr></thead>
          <tbody>${ready.slice(0, 8).map((r) => `<tr><td>${esc(r.first_name)} ${esc(r.last_name)}</td><td>${esc(r.email)}</td><td>${esc(r.company || "—")}</td><td>${esc(r.status || "New")}</td></tr>`).join("")
            || `<tr><td colspan="4" class="empty">Nothing to import with this column mapping.</td></tr>`}</tbody></table></div>
        <p class="qa-err" hidden></p>
        <div class="qa-f"><button type="button" class="ghost qa-back">Choose another file</button><button class="primary qa-go" ${ready.length ? "" : "disabled"}>Import ${ready.length} contacts</button></div>
      </div>`;
      firstRender = false;
      wrap.querySelector(".x").onclick = () => (wrap.hidden = true);
      wrap.querySelector(".qa-back").onclick = () => this.importFlow();
      wrap.querySelectorAll("select[data-col]").forEach((s) => (s.onchange = () => { mapping[Number(s.dataset.col)] = s.value; render(); }));
      wrap.querySelector(".qa-go").onclick = async (e) => {
        e.target.disabled = true; e.target.textContent = "Importing…";
        try {
          const res = await this.saveContacts(ready);
          wrap.hidden = true;
          this.query = ""; this.page = 0; this.navigate("contacts");
          this.toast(`Imported ${res.added} contacts${res.skipped_count ? `, skipped ${res.skipped_count}` : ""}.`);
        } catch (ex) {
          const p = wrap.querySelector(".qa-err"); p.textContent = ex.message; p.hidden = false;
          e.target.disabled = false; e.target.textContent = `Import ${ready.length} contacts`;
        }
      };
    };
    render();
  }

  // ------------------------------------------------------------- settings
  async fillSettings() {
    const slot = this.main.querySelector("[data-settings-body]");
    if (!slot) return;
    const tab = this.settingsTab || "team";
    const json = (u) => fetch(u).then((r) => r.json());
    if (tab === "email") {
      const s = await json("/api/mail/status");
      slot.innerHTML = !s.available
        ? `<div class="box"><h4>Email</h4><p class="muted">Connecting email needs Google sign-in to be set up on this server (Google OAuth keys and SESSION_SECRET).</p></div>`
        : s.connected
          ? `<div class="box" data-tour="settings-email"><h4>Email <span class="tag customer">Connected</span></h4>
              <p>Connected to <b>${esc(s.address)}</b>. Read and reply to your mail from the Inbox. ${s.sends_left_today} sends left today.</p>
              <div class="dr-actions"><a class="primary" href="#" data-go="inbox">Open inbox</a><a class="ghost" href="#" data-disconnect>Disconnect</a></div></div>`
          : `<div class="box" data-tour="settings-email"><h4>Email</h4>
              <p>Connect Gmail to read your inbox here and send mail from the Inbox screen. Only you see your mail, and the voice agent can't read or send it.</p>
              <div class="dr-actions"><a class="primary" href="/auth/gmail/connect">Connect Gmail</a></div>
              <p class="qa-note">Google asks you to allow "read" and "send" access. You can disconnect at any time, which also revokes access.</p></div>`;
      slot.querySelector("[data-go]")?.addEventListener("click", (e) => { e.preventDefault(); this.inboxTab = "gmail"; this.navigate("inbox", true); });
      slot.querySelector("[data-disconnect]")?.addEventListener("click", async (e) => {
        e.preventDefault();
        await fetch("/api/mail/disconnect", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        this.toast("Gmail disconnected."); this.fillSettings();
      });
    } else if (tab === "integrations") {
      const [cfg, mail] = await Promise.all([json("/api/config"), json("/api/mail/status")]);
      const card = (name, desc, state, cls) => `<div class="intg"><b>${name}</b><span>${desc}</span><em class="tag ${cls}">${state}</em></div>`;
      slot.innerHTML = `<div class="box"><h4>Integrations</h4><div class="intg-grid">
        ${card("EspoCRM", "Real contacts are created here by the voice agent", "Connected", "customer")}
        ${card("Gmail", "Read and send mail from the Inbox", mail.connected ? "Connected" : mail.available ? "Not connected" : "Not set up", mail.connected ? "customer" : "")}
        ${card("Realtime voice", "LiveKit + OpenAI speech", cfg.voice_ready ? "Ready" : "Browser voice only", cfg.voice_ready ? "customer" : "new")}
        ${card("Google Calendar", "Book meetings from the CRM", "Coming soon", "")}
        ${card("Slack", "Deal alerts in a channel", "Coming soon", "")}
        ${card("Zapier", "Connect 5,000+ apps", "Coming soon", "")}</div></div>`;
    } else if (tab === "billing") {
      const a = await json("/api/account");
      const q = a.quota, usedMin = (q.used_s / 60).toFixed(1), limitMin = Math.round(q.limit_s / 60);
      const pct = q.unlimited ? 0 : Math.min(100, (100 * q.used_s) / Math.max(1, q.limit_s));
      const mailto = a.contact_email ? `mailto:${a.contact_email}?subject=${encodeURIComponent("Upgrade request: voice agent demo")}&body=${encodeURIComponent(`Hi Manoj,\n\nI'd like more minutes for the voice agent demo.\nAccount: ${a.email}\n\nThanks!`)}` : "";
      slot.innerHTML = `<div class="box" data-tour="settings-billing"><h4>Plan <span class="tag ${q.unlimited ? "customer" : "lead"}">${q.unlimited ? "Unlimited" : `Free · ${a.free_minutes} minutes`}</span></h4>
        ${q.unlimited ? "<p>No limit on this account.</p>" : `<p>${usedMin} of ${limitMin} minutes used · <b>${(q.remaining_s / 60).toFixed(1)} min left</b></p>
        <div class="progress"><span style="--w:${pct}%"></span></div>`}
        <p class="qa-note">Voice, browser-voice and shortcut conversations all count. Typing counts while a session is open.</p>
        ${mailto ? `<div class="dr-actions"><a class="primary" href="${mailto}">Upgrade: email Manoj</a></div>` : ""}</div>`;
      if (a.is_admin) this.fillAdmin(slot);
    }
  }

  /** Admins only: everyone's usage and a form to grant minutes (Cloud Run has no shell for --grant). */
  async fillAdmin(slot) {
    const box = document.createElement("div");
    box.className = "box";
    slot.appendChild(box);
    const render = async (msg = "") => {
      const r = await fetch("/api/admin/usage");
      if (!r.ok) { box.remove(); return; }
      const { users } = await r.json();
      box.innerHTML = `<h4>Admin · users and minutes</h4>
        <form class="grant row2"><label>Email<input name="email" type="email" required></label>
          <label>Extra minutes<input name="minutes" type="number" min="1" max="600" value="30" required></label></form>
        <div class="qa-f" style="margin:-4px 0 10px"><span class="qa-note" style="margin:0 auto 0 0">${esc(msg)}</span><button class="primary" data-grant>Grant minutes</button></div>
        <table class="mini"><thead><tr><th>User</th><th>Used</th><th>Limit</th><th>Conversations</th></tr></thead><tbody>
        ${users.map((u) => `<tr><td>${esc(u.email)}</td><td>${u.used_min} min</td><td>${u.limit_min == null ? "Unlimited" : u.limit_min + " min"}</td><td>${u.conversations}</td></tr>`).join("")
          || `<tr><td colspan="4" class="empty">No users yet.</td></tr>`}</tbody></table>`;
      box.querySelector("[data-grant]").onclick = async () => {
        const f = Object.fromEntries(new FormData(box.querySelector("form")).entries());
        const g = await fetch("/api/admin/grant", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email: f.email, minutes: Number(f.minutes) }) });
        const d = await g.json().catch(() => ({}));
        render(g.ok ? `Granted ${f.minutes} min to ${f.email}.` : (d.error || "Couldn't grant."));
      };
    };
    render();
  }

  // --------------------------------------------------------------- Gmail
  async loadGmail() {
    const box = this.main.querySelector("[data-gmail]");
    if (!box) return;
    const status = await fetch("/api/mail/status").then((r) => r.json());
    if (!status.connected) {
      box.innerHTML = `<div class="box gmail-cta"><h4>Connect your Gmail</h4><p>See your real inbox here, and reply or send mail without leaving the CRM.</p>
        ${status.available ? `<div class="dr-actions"><a class="primary" href="/auth/gmail/connect">Connect Gmail</a></div>` : `<p class="muted">Not set up on this server yet.</p>`}</div>`;
      return;
    }
    box.innerHTML = `<div class="inbox"><div class="inbox-list"><div class="gm-h"><b>${esc(status.address)}</b><button class="primary sm" data-compose>✎ Compose</button></div><div class="gm-list"><p class="empty-note" style="padding:12px">Loading…</p></div></div>
      <div class="inbox-read gm-read"><p class="empty-note">Choose a message.</p></div></div>`;
    box.querySelector("[data-compose]").onclick = () => this.compose(box.querySelector(".gm-read"));
    const r = await fetch("/api/mail/messages"), data = await r.json();
    const list = box.querySelector(".gm-list");
    if (!r.ok) { list.innerHTML = `<p class="qa-err" style="padding:12px">${esc(data.error)}</p>`; return; }
    list.innerHTML = data.messages.map((m) => `<div class="inbox-item ${m.unread ? "unread" : ""}" data-mid="${esc(m.id)}">
        <span class="av xs" style="background:#0284c7">${esc((m.from.replace(/<.*>/, "").trim() || "?")[0])}</span>
        <div><b>${esc(m.from.replace(/<.*>/, "").trim() || m.from)}</b><span>${esc(m.subject)}</span><small>${esc(m.snippet)}</small></div></div>`).join("")
      || `<p class="empty-note" style="padding:12px">Your inbox is empty.</p>`;
    list.querySelectorAll("[data-mid]").forEach((el) => el.addEventListener("click", async () => {
      list.querySelectorAll(".inbox-item").forEach((x) => x.classList.toggle("on", x === el));
      const read = box.querySelector(".gm-read");
      read.innerHTML = `<p class="empty-note">Opening…</p>`;
      const m = await fetch(`/api/mail/messages/${encodeURIComponent(el.dataset.mid)}`).then((x) => x.json());
      read.innerHTML = `<div class="msg-h"><div><b></b><small></small></div></div><div class="msg-b"></div>
        <form class="reply"><input placeholder="Reply…" maxlength="5000"><button class="primary">Send</button></form>`;
      read.querySelector(".msg-h b").textContent = m.subject || "(no subject)";
      read.querySelector(".msg-h small").textContent = `${m.from} · ${m.date}`;
      read.querySelector(".msg-b").textContent = m.body || "";  // plain text only, never HTML
      read.querySelector(".reply").onsubmit = (e) => {
        e.preventDefault();
        const from = (m.from.match(/<([^>]+)>/) || [, m.from])[1];
        this.sendMail({ to: from, subject: m.subject?.startsWith("Re:") ? m.subject : `Re: ${m.subject || ""}`, body: e.target.querySelector("input").value, reply_to: m.id }, e.target);
      };
    }));
  }

  compose(read) {
    read.innerHTML = `<form class="compose"><h4>New message</h4><label>To<input name="to" type="email" multiple required></label>
      <label>Subject<input name="subject" maxlength="200"></label><label>Message<textarea name="body" rows="8" maxlength="10000" required></textarea></label>
      <div class="qa-f"><button class="primary">Send</button></div></form>`;
    read.querySelector("form").onsubmit = (e) => {
      e.preventDefault();
      const f = Object.fromEntries(new FormData(e.target).entries());
      this.sendMail(f, e.target);
    };
  }

  async sendMail(payload, form) {
    if (!String(payload.body || "").trim()) return this.toast("Write a message first.");
    const btn = form.querySelector("button.primary"); btn.disabled = true;
    const r = await fetch("/api/mail/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const data = await r.json().catch(() => ({}));
    btn.disabled = false;
    if (!r.ok) return this.toast(data.error || "Couldn't send.");
    form.reset?.();
    this.toast("Sent from your Gmail.");
  }

  owner(name) { return `<span class="owner"><span class="av xs" style="background:${this.colors[name] || "#888"}">${esc(initials(name))}</span>${esc(name)}</span>`; }
  status(s) { return `<span class="tag ${s.toLowerCase()}">${esc(s)}</span>`; }
  head(title, extra = "", badge = "") {
    return `<div class="crm-h"><h2>${esc(title)}${badge}</h2><div class="crm-h-x">${extra}</div></div>`;
  }
  pills(...labels) { return labels.map((l, i) => `<span class="pill ${i === 0 ? "on" : ""}" data-pill>${esc(l)}</span>`).join(""); }

  // ---------------------------------------------------------------- screens
  r_home() {
    const o = this.d.overview, weeks = this.d.revenue_weeks, max = Math.max(...weeks);
    const due = this.d.tasks.filter((t) => t.due === "Today" && !t.done);
    const recent = this.d.contacts.slice(0, 5);
    const verbs = ["updated", "emailed", "logged a call with", "booked a meeting with", "added"];
    return `${this.head(`Good morning, ${this.d.user.name.split(" ")[0]}`, this.pills("This week", "All teams"))}
      <div class="kpis">
        <div class="kpi" data-tour="kpi-pipeline"><small>Open pipeline</small><b>${money(o.open_pipeline)}</b><em class="up">+8% on last week</em></div>
        <div class="kpi" data-tour="kpi-won"><small>Won this month</small><b>${money(o.won_this_month)}</b><em class="up">${o.won_deals} deals</em></div>
        <div class="kpi" data-tour="kpi-leads"><small>New leads</small><b>${o.new_leads}</b><em>of ${o.contacts.toLocaleString()} contacts</em></div>
        <div class="kpi" data-tour="kpi-winrate"><small>Win rate</small><b>${o.win_rate_pct}%</b><em class="up">+2 points</em></div>
      </div>
      <div class="grid3">
        <div class="box" data-tour="revenue-chart"><h4>Revenue won, last 8 weeks</h4>
          <div class="bars">${weeks.map((w, i) => `<div class="bar ${i === weeks.length - 1 ? "hi" : ""}" style="--h:${(w / max) * 100}%"><span>${kmoney(w)}</span></div>`).join("")}</div></div>
        <div class="box" data-tour="due-today"><h4>Due today <span class="count">${due.length}</span></h4>
          ${due.map((t) => `<div class="task"><span class="cb" data-task="${t.id}" role="checkbox" aria-checked="false" title="Mark done"></span><div>${esc(t.title)}<small>${esc(t.related)}</small></div></div>`).join("")
            || `<p class="empty-note">All done for today 🎉</p>`}</div>
        <div class="box" data-tour="recent-activity"><h4>Recent activity</h4>
          ${recent.map((c, i) => `<div class="act"><span class="av xs" style="background:${this.colors[c.owner]}">${esc(initials(c.owner))}</span><div><b>${esc(c.owner.split(" ")[0])}</b> ${verbs[i]} <b>${esc(c.name)}</b><small>${esc(c.last_contact)}</small></div></div>`).join("")}</div>
      </div>`;
  }

  filtered() {
    const q = this.query.trim().toLowerCase();
    if (!q) return this.d.contacts;
    return this.d.contacts.filter((c) => c.name.toLowerCase().includes(q) || c.company.toLowerCase().includes(q)
      || c.email.toLowerCase().includes(q) || c.city.toLowerCase().includes(q) || c.status.toLowerCase() === q);
  }

  r_contacts() {
    const rows = this.filtered(), pages = Math.max(1, Math.ceil(rows.length / PAGE));
    const slice = rows.slice(this.page * PAGE, this.page * PAGE + PAGE);
    const lo = Math.max(0, Math.min(this.page - 3, pages - 7));
    const pageBtns = [...Array(Math.min(pages, 7)).keys()].map((k) => k + lo).map((p) => `<button data-p="${p}" class="${p === this.page ? "on" : ""}">${p + 1}</button>`).join("")
      + `<span>of ${pages} pages</span>`;
    return `${this.head("Contacts",
      `<input class="contacts-filter" data-tour="contacts-search" placeholder="Filter…" value="${esc(this.query)}">
       <button class="ghost" data-action="import" data-tour="import-button">⇪ Import</button><button class="primary" data-add="contact" data-tour="new-contact">＋ New contact</button>`,
      ` <span class="count" data-tour="contacts-count">${rows.length.toLocaleString()}</span>`)}
      <div class="table" data-tour="contacts-table"><table>
        <thead><tr><th>Name</th><th>Company</th><th>Email</th><th data-tour="owner-column">Owner</th><th>Last contact</th><th data-tour="status-column">Status</th></tr></thead>
        <tbody>${slice.map((c) => `<tr data-open="contact:${c.id}"><td><span class="av xs" style="background:${this.colors[c.owner] || "#888"}">${esc(initials(c.name))}</span>${esc(c.name)}</td>
          <td>${esc(c.company)}</td><td><a href="mailto:${esc(c.email)}" class="mail">${esc(c.email)}</a></td><td>${esc(c.owner)}</td><td>${esc(c.last_contact)}</td><td>${this.status(c.status)}</td></tr>`).join("")
          || `<tr><td colspan="6" class="empty">No contacts match “${esc(this.query)}”.</td></tr>`}</tbody></table></div>
      <div class="pager">${pageBtns}</div>`;
  }

  r_companies() {
    const cos = [...this.d.companies].sort((a, b) => b.contacts - a.contacts);
    return `${this.head("Companies", `<button class="primary" data-add="company">＋ New company</button>`, ` <span class="count" data-tour="companies-count">${cos.length}</span>`)}
      <div class="table" data-tour="companies-table"><table><thead><tr><th>Company</th><th>Industry</th><th>Owner</th><th>Contacts</th><th data-tour="open-deals-column">Open deals</th><th>Won so far</th><th>Status</th></tr></thead>
      <tbody>${cos.map((c) => `<tr data-open="company:${c.id}"><td><span class="sq">${esc(c.name[0])}</span>${esc(c.name)}</td><td>${esc(c.industry)}</td><td>${esc(c.owner)}</td>
        <td>${c.contacts}</td><td>${money(c.open_deals)}</td><td>${money(c.won)}</td><td>${this.status(c.status === "Customer" ? "Customer" : "Prospect")}</td></tr>`).join("")}</tbody></table></div>`;
  }

  r_deals() {
    const cols = this.d.stages.map((s) => {
      const ds = this.d.deals.filter((x) => x.stage === s);
      return `<div class="col" data-stage="${s}" data-tour="stage-${s}"><div class="col-h"><span class="dot s-${s.toLowerCase()}"></span>${s} <small>${ds.length}</small><b>${money(ds.reduce((a, x) => a + x.amount, 0))}</b></div>
        ${ds.map((x) => `<div class="deal ${s === "Won" ? "won" : ""}" draggable="true" data-id="${x.id}" data-open="deal:${x.id}" data-tour="deal-${x.id}"><b>${esc(x.company)}</b><span>${money(x.amount)}</span><small>${esc(x.name.split(": ")[1] || "")}</small>
          <span class="av xs r" style="background:${this.colors[x.owner] || "#888"}">${esc(initials(x.owner))}</span></div>`).join("")}
        <div class="drop-hint">Drop here</div></div>`;
    }).join("");
    return `${this.head("Deals", `${this.pills("Board", "List")}<button class="primary" data-add="deal" data-tour="new-deal">＋ New deal</button>`)}
      <p class="hint-line">Drag a card to another stage, or open a deal and pick a stage.</p>
      <div class="board" data-tour="deals-board">${cols}</div>`;
  }

  r_forecast() {
    const f = this.d.forecast, maxOwner = Math.max(1, ...f.by_owner.map((r) => r.expected));
    return `${this.head("Forecast", this.pills("This month", "Quarter", "Year"))}
      <div class="kpis three">
        <div class="kpi" data-tour="forecast-expected"><small>Expected this month</small><b>${money(f.expected)}</b><em>Each deal weighted by its stage</em></div>
        <div class="kpi" data-tour="forecast-won"><small>Already won</small><b>${money(f.already_won)}</b><em class="up">${this.d.overview.won_deals} deals</em></div>
        <div class="kpi" data-tour="forecast-best"><small>Best case</small><b>${money(f.best_case)}</b><em>If every open deal closes</em></div>
      </div>
      <div class="box" data-tour="forecast-target"><h4>Against the ${money(this.d.monthly_target)} target</h4>
        <div class="progress"><span style="--w:${Math.min(100, f.target_pct)}%"></span></div><small class="muted">${f.target_pct}% of target</small></div>
      <div class="box" data-tour="forecast-owners"><h4>By owner</h4>
        ${f.by_owner.map((r) => `<div class="hbar">${this.owner(r.owner)}<div class="track"><span style="--w:${(r.expected / maxOwner) * 100}%"></span></div><b>${money(r.expected)}</b></div>`).join("")}</div>`;
  }

  r_tasks() {
    const group = (label, tour, items) => `<div class="box" data-tour="${tour}"><h4>${label} <span class="count">${items.length}</span></h4>
      ${items.map((t) => `<div class="task row ${t.done ? "done" : ""}"><span class="cb ${t.done ? "on" : ""}" data-task="${t.id}" role="checkbox" aria-checked="${t.done}" title="${t.done ? "Reopen" : "Mark done"}"></span><div>${esc(t.title)}</div><span class="pill">${esc(t.related)}</span><small>${esc(t.type)}</small><em>${esc(t.due)}</em></div>`).join("")
        || `<p class="empty-note">Nothing here.</p>`}</div>`;
    const T = this.d.tasks;
    return `${this.head("Tasks", `${this.pills("Mine", "My team")}<button class="primary" data-add="task">＋ New task</button>`)}
      ${group("Today", "tasks-today", T.filter((t) => t.due === "Today" && !t.done))}
      ${group("This week", "tasks-week", T.filter((t) => ["Thu", "Fri"].includes(t.due) && !t.done))}
      ${group("Done", "tasks-done", T.filter((t) => t.done))}`;
  }

  message(m) {
    return `<div class="msg-h"><span class="av" style="background:#c2410c">${esc(initials(m.from))}</span><div><b>${esc(m.subject)}</b><small>${esc(m.from)}, ${esc(m.company)}</small></div></div>
      <div class="msg-b">${esc(m.body || m.preview).replace(/\n/g, "<br>")}</div>
      ${m.suggested ? `<div class="replies" data-tour="suggested-replies">${m.suggested.map((s) => `<span class="pill">${esc(s)}</span>`).join("")}</div>` : ""}
      <form class="reply"><input placeholder="Reply to ${esc(m.from.split(" ")[0])}…" maxlength="300"><button class="primary">Send</button></form>`;
  }

  r_inbox() {
    const I = this.d.inbox, tab = this.inboxTab || "sample";
    const tabs = `<span class="pill ${tab === "sample" ? "on" : ""}" data-inbox="sample">Sample inbox</span><span class="pill ${tab === "gmail" ? "on" : ""}" data-inbox="gmail">✉ Your Gmail</span>`;
    if (tab === "gmail") return `${this.head("Inbox", tabs)}<div data-gmail><p class="empty-note">Loading…</p></div>`;
    return `${this.head("Inbox", tabs, ` <span class="count">${I.filter((m) => m.unread).length} unread</span>`)}
      <div class="inbox"><div class="inbox-list" data-tour="inbox-list">
        ${I.map((m, i) => `<div class="inbox-item ${i === 0 ? "on" : ""} ${m.unread ? "unread" : ""}" data-i="${i}"><span class="av xs" style="background:#0284c7">${esc(initials(m.from))}</span>
          <div><b>${esc(m.from)}</b><span>${esc(m.subject)}</span><small>${esc(m.preview)}</small></div><time>${esc(m.time)}</time></div>`).join("")}</div>
        <div class="inbox-read" data-tour="inbox-message">${this.message(I[0])}</div></div>`;
  }

  r_reports() {
    const P = this.d.pipeline, maxP = Math.max(1, ...P.map((p) => p.amount)), M = this.d.revenue_months, maxM = Math.max(...M);
    const months = ["Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    const S = this.d.sources, colors = ["#5b5bd6", "#8d8df0", "#b9b9f7", "#dedefb"];
    let acc = 0;
    const donut = S.map((s, i) => { const from = acc; acc += s.pct; return `${colors[i]} ${from}% ${acc}%`; }).join(",");
    return `${this.head("Reports", `${this.pills("Last 6 months", "This year")}<button class="ghost" data-action="soon">Export</button>`)}
      <div class="grid2">
        <div class="box" data-tour="report-pipeline"><h4>Pipeline by stage</h4>${P.map((p) => `<div class="hbar"><span class="lbl">${p.stage}</span><div class="track"><span class="${p.stage === "Won" ? "ok" : ""}" style="--w:${(p.amount / maxP) * 100}%"></span></div><b>${money(p.amount)}</b></div>`).join("")}</div>
        <div class="box" data-tour="report-revenue"><h4>Revenue won per month</h4><div class="bars">${M.map((m, i) => `<div class="bar ${i === M.length - 1 ? "hi" : ""}" style="--h:${(m / maxM) * 100}%"><span>${kmoney(m)}</span><i>${months[i]}</i></div>`).join("")}</div></div>
        <div class="box" data-tour="report-sources"><h4>Where leads come from</h4><div class="donut-wrap"><div class="donut" style="background:conic-gradient(${donut})"></div>
          <ul>${S.map((s, i) => `<li><span style="background:${colors[i]}"></span>${s.source}<b>${s.pct}%</b></li>`).join("")}</ul></div></div>
        <div class="box" data-tour="report-activity"><h4>Activity this week</h4><table class="mini"><thead><tr><th>Owner</th><th>Calls</th><th>Emails</th><th>Meetings</th><th>Deals moved</th></tr></thead>
          <tbody>${this.d.activity.map((a) => `<tr><td>${this.owner(a.owner)}</td><td>${a.calls}</td><td>${a.emails}</td><td>${a.meetings}</td><td>${a.deals_moved}</td></tr>`).join("")}</tbody></table></div>
      </div>`;
  }

  r_automations() {
    return `${this.head("Automations", `${this.pills("All rules")}<button class="primary" data-tour="new-automation" data-action="soon">＋ New automation</button>`)}
      <div class="box" data-tour="automations-list">${this.d.automations.map((a) => `<div class="rule"><span class="ic">⚡</span><b>${esc(a.name)}</b><span class="muted">${esc(a.rule)}</span><small>${a.runs} runs</small><span class="switch ${a.on ? "on" : ""}" data-auto="${a.id}" role="switch" aria-checked="${a.on}" title="Turn on or off"></span></div>`).join("")}</div>`;
  }

  r_settings() {
    const tab = this.settingsTab || "team";
    const nav = [["team", "Team"], ["pipeline", "Pipeline"], ["email", "Email"], ["integrations", "Integrations"], ["billing", "Billing"]]
      .map(([id, label]) => `<span class="${id === tab ? "on" : ""}" data-settings="${id}">${label}</span>`).join("");
    if (tab === "pipeline") {
      return `${this.head("Settings")}<div class="settings"><nav>${nav}</nav><div><div class="box" data-tour="settings-stages"><h4>Pipeline stages</h4>
        <table class="mini"><thead><tr><th>Stage</th><th>Win probability</th><th>Deals</th><th>Value</th></tr></thead><tbody>
        ${this.d.pipeline.map((p) => `<tr><td><span class="dot s-${p.stage.toLowerCase()}"></span> ${p.stage}</td><td>${Math.round(STAGE_PROB[p.stage] * 100)}%</td><td>${p.count}</td><td>${money(p.amount)}</td></tr>`).join("")}
        </tbody></table><p class="qa-note">The forecast weights each deal by its stage's win probability.</p></div></div></div>`;
    }
    if (tab !== "team") return `${this.head("Settings")}<div class="settings"><nav>${nav}</nav><div data-settings-body><p class="empty-note">Loading…</p></div></div>`;
    return `${this.head("Settings")}
      <div class="settings"><nav>${nav}</nav>
        <div><div class="box" data-tour="settings-team"><h4>Team <span class="count">${this.d.team.length} of 10 seats</span></h4>
          <table class="mini"><thead><tr><th>Name</th><th>Email</th><th>Role</th></tr></thead><tbody>${this.d.team.map((m) => `<tr><td>${this.owner(m.name)}</td><td><a href="mailto:${esc(m.email)}">${esc(m.email)}</a></td><td><span class="tag">${esc(m.role)}</span></td></tr>`).join("")}</tbody></table></div>
        <div class="box" data-tour="settings-stages"><h4>Pipeline stages</h4><div class="stages">${this.d.stages.map((s) => `<span class="pill"><span class="dot s-${s.toLowerCase()}"></span>${s}</span>`).join("")}</div></div></div></div>`;
  }

  // ---------------------------------------------------------------- drawers
  d_contact(c) {
    const deals = this.d.deals.filter((x) => x.company === c.company);
    return `<button class="x" aria-label="Close">✕</button>
      <div class="dr-h"><span class="av lg" style="background:${this.colors[c.owner] || "#888"}">${esc(initials(c.name))}</span><div><h3>${esc(c.name)}</h3><small>${[c.title, c.company].filter((v) => v && v !== "—").map(esc).join(" · ")}</small></div></div>
      <div class="dr-actions"><a class="primary" href="mailto:${esc(c.email)}?subject=${encodeURIComponent("Hello from " + this.d.company_name)}">✉ Send email</a>${c.phone !== "—" ? `<a class="ghost" href="tel:${esc(c.phone.replace(/\s/g, ""))}">☎ Call</a>` : ""}</div>
      <dl><dt>Email</dt><dd><a href="mailto:${esc(c.email)}">${esc(c.email)}</a></dd><dt>Phone</dt><dd>${esc(c.phone)}</dd><dt>City</dt><dd>${esc(c.city)}</dd>
      <dt>Owner</dt><dd>${this.owner(c.owner)}</dd><dt>Status</dt><dd>${this.status(c.status)}</dd><dt>Source</dt><dd>${esc(c.source)}</dd><dt>Last contact</dt><dd>${esc(c.last_contact)}</dd></dl>
      ${deals.length ? `<h4>Deals</h4>${deals.map((x) => `<div class="dr-deal"><b>${esc(x.name)}</b><span>${money(x.amount)} · ${x.stage}</span></div>`).join("")}` : ""}`;
  }

  d_company(c) {
    const people = this.d.contacts.filter((x) => x.company_id === c.id || x.company === c.name).slice(0, 6);
    return `<button class="x" aria-label="Close">✕</button>
      <div class="dr-h"><span class="sq lg">${esc(c.name[0])}</span><div><h3>${esc(c.name)}</h3><small>${esc(c.industry)} · ${c.contacts} contacts</small></div></div>
      <dl><dt>Owner</dt><dd>${this.owner(c.owner)}</dd><dt>Open deals</dt><dd>${money(c.open_deals)}</dd><dt>Won so far</dt><dd>${money(c.won)}</dd></dl>
      <h4>People</h4>${people.map((p) => `<div class="dr-deal"><b>${esc(p.name)}</b><span><a href="mailto:${esc(p.email)}">${esc(p.email)}</a></span></div>`).join("") || `<p class="empty-note">No contacts yet.</p>`}`;
  }

  d_deal(x) {
    return `<button class="x" aria-label="Close">✕</button>
      <div class="dr-h"><span class="sq lg">${esc(x.company[0])}</span><div><h3>${esc(x.name)}</h3><small>Closes ${esc(x.close)}</small></div></div>
      <div class="stagebar">${this.d.stages.map((s) => `<button type="button" data-stage-to="${s}" class="${s === x.stage ? "on" : ""}">${s}</button>`).join("")}</div>
      <dl><dt>Amount</dt><dd>${money(x.amount)}</dd><dt>Owner</dt><dd>${this.owner(x.owner)}</dd><dt>Contact</dt><dd>${esc(x.contact || "—")}</dd><dt>Stage</dt><dd>${esc(x.stage)}</dd></dl>`;
  }
}

window.SampleCRM = SampleCRM;
