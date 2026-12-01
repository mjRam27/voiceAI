(function () {
  const $ = (id) => document.getElementById(id);
  let token = null;
  const post = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

  fetch("/api/shortcut/status").then((r) => r.json()).then((s) => {
    if (s.active) {
      $("status").textContent = "You have an active shortcut. Create a new one to get the link again (the old one stops working).";
      $("revoke").hidden = false;
      $("create").textContent = "Create a new shortcut";
    }
  });

  $("create").addEventListener("click", async () => {
    const r = await post("/api/shortcut/token");
    const data = await r.json();
    if (!r.ok) { $("status").textContent = data.error || "Couldn't create it."; return; }
    token = data.token;
    $("bookmarklet").href = data.bookmarklet;
    $("useBox").hidden = false;
    $("revoke").hidden = false;
    $("create").textContent = "Create a new shortcut";
    $("status").textContent = "Ready. This link is shown only now, so add it to your browser.";
  });

  $("bookmarklet").addEventListener("click", (e) => {
    e.preventDefault();
    $("status").textContent = "Drag the button to your bookmarks bar, then click it on another website.";
  });

  $("copy").addEventListener("click", async () => {
    await navigator.clipboard.writeText($("bookmarklet").href);
    $("copy").textContent = "Copied";
    setTimeout(() => ($("copy").textContent = "Copy link"), 1500);
  });

  $("ext").addEventListener("click", async () => {
    if (!token) return;
    const r = await post("/api/shortcut/extension", { token });
    if (!r.ok) { $("status").textContent = "Create a shortcut first."; return; }
    const url = URL.createObjectURL(await r.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: "walkthrough-agent.zip" });
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  });

  $("revoke").addEventListener("click", async () => {
    if (!confirm("Turn off your shortcut? The bookmark and extension will stop working.")) return;
    await post("/api/shortcut/revoke");
    token = null;
    $("useBox").hidden = true;
    $("revoke").hidden = true;
    $("status").textContent = "Your shortcut is off.";
  });
})();
