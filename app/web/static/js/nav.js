// Shared top bar: fills in the user chip, the "Email me" link and the mobile menu.
(async function () {
  const nav = document.querySelector(".nav");
  const toggle = document.querySelector(".menu-toggle");
  toggle?.addEventListener("click", () => nav.classList.toggle("open"));
  for (const a of document.querySelectorAll(".nav a[href]")) {
    if (a.getAttribute("href") === location.pathname) a.setAttribute("aria-current", "page");
  }
  try {
    const [me, cfg] = await Promise.all([fetch("/api/me").then((r) => r.json()), fetch("/api/config").then((r) => r.json())]);
    window.APP_CONFIG = cfg;
    window.APP_USER = me.user;
    const mail = document.getElementById("emailLink");
    if (mail) {
      if (cfg.contact_email) {
        mail.href = `mailto:${cfg.contact_email}?subject=${encodeURIComponent("About your voice agent demo")}`;
      } else mail.hidden = true;
    }
    const slot = document.getElementById("userSlot");
    if (slot && me.user) {
      const initials = (me.user.name || me.user.email).split(/[\s@.]+/).filter(Boolean).slice(0, 2).map((s) => s[0].toUpperCase()).join("");
      slot.innerHTML = '<span class="avatar"></span><span class="who"></span>';
      slot.querySelector(".avatar").textContent = initials;
      slot.querySelector(".who").textContent = me.user.provider === "dev" ? "Local dev" : (me.user.name || me.user.email);
      if (me.user.provider !== "dev") {
        const out = document.createElement("a");
        out.href = "/auth/logout"; out.textContent = "Sign out";
        slot.after(out);
      }
    }
    document.dispatchEvent(new CustomEvent("app:ready", { detail: { me, cfg } }));
  } catch (e) {
    console.warn("config load failed", e);
  }
})();
