(function () {
  const $ = (id) => document.getElementById(id);
  const ERRORS = {
    google_state: "The Google sign-in expired. Please try again.",
    google_token: "Google sign-in failed. Please try again.",
    google_email: "Your Google account email isn't verified.",
    not_allowed: "This demo is limited to invited email addresses.",
  };
  const err = new URLSearchParams(location.search).get("error");
  if (err) say(ERRORS[err] || "Sign-in failed.", true);

  function say(text, bad = false) { $("msg").textContent = text; $("msg").className = "msg " + (bad ? "err" : "ok"); }

  fetch("/api/me").then((r) => r.json()).then(({ user, providers }) => {
    if (providers.dev) { $("devNote").hidden = false; return; }
    if (user) { location.href = "/app"; return; }
    $("googleBtn").hidden = !providers.google;
    $("emailBlock").hidden = !providers.email;
    $("orDivider").hidden = !providers.google;
    $("noneNote").hidden = providers.google || providers.email;
  });

  let email = "";
  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    return { ok: r.ok, data: await r.json().catch(() => ({})) };
  }

  async function sendCode() {
    $("sendBtn").disabled = true;
    const { ok, data } = await post("/auth/email/start", { email });
    $("sendBtn").disabled = false;
    if (!ok) return say(data.error || "Couldn't send the code.", true);
    $("emailForm").hidden = true;
    $("codeForm").hidden = false;
    $("code").focus();
    say(`If ${email} can sign in, a code is on its way. It expires in 10 minutes.`);
  }

  $("emailForm").addEventListener("submit", (e) => { e.preventDefault(); email = $("email").value.trim(); sendCode(); });
  $("resend").addEventListener("click", sendCode);
  $("codeForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const { ok, data } = await post("/auth/email/verify", { email, code: $("code").value });
    if (!ok) return say(data.error || "That didn't work.", true);
    location.href = data.next || "/app";
  });
})();
