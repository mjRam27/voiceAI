// Welcome page: an orb that "speaks", then a five-step guide with Skip.
(function () {
  const orb = new VoiceOrb(document.getElementById("heroOrb"), document.getElementById("heroNotes"));
  // Make the orb talk in short phrases so the page feels alive.
  let speaking = false;
  setInterval(() => { speaking = !speaking; orb.setMode(speaking ? "speaking" : "listening"); }, 2600);
  const bins = new Uint8Array(128);
  (function loop() {
    const t = performance.now() / 1000;
    const level = speaking ? 0.5 + 0.35 * Math.abs(Math.sin(t * 8) * Math.sin(t * 3.1)) : 0.04;
    for (let i = 0; i < bins.length; i++) bins[i] = Math.max(0, 210 * level * Math.abs(Math.sin(i * 0.37 + t * 7)) - i);
    orb.setLevels(speaking ? level : 0, 0, bins);
    requestAnimationFrame(loop);
  })();

  const KEY = "mva.welcome.seen";
  try { if (localStorage.getItem(KEY)) document.getElementById("welcomeBack").hidden = false; } catch (_) {}
  const remember = () => { try { localStorage.setItem(KEY, "1"); } catch (_) {} };
  for (const id of ["skipTop", "skipGuide"]) document.getElementById(id).addEventListener("click", remember);

  const guide = document.getElementById("guide");
  const hero = document.getElementById("hero");
  const slides = [...document.querySelectorAll(".slide")];
  const dots = document.getElementById("dots");
  const prev = document.getElementById("prev"), next = document.getElementById("next");
  let step = 0, flowTimer = null;

  slides.forEach((_, i) => {
    const li = document.createElement("li");
    li.title = `Step ${i + 1}`;
    li.addEventListener("click", () => show(i));
    dots.appendChild(li);
  });

  function show(i) {
    step = Math.max(0, Math.min(slides.length - 1, i));
    slides.forEach((s, k) => s.classList.toggle("on", k === step));
    [...dots.children].forEach((d, k) => d.classList.toggle("on", k <= step));
    prev.disabled = step === 0;
    next.textContent = step === slides.length - 1 ? "Start the demo →" : "Next →";
    clearInterval(flowTimer);
    if (slides[step].querySelector("#flowviz")) animateFlow();
    if (step === slides.length - 1) remember();
  }

  function animateFlow() {
    const nodes = [...document.querySelectorAll("#flowviz .node")];
    let k = 0;
    const tick = () => { nodes.forEach((n, j) => n.classList.toggle("lit", j <= k)); k = (k + 1) % (nodes.length + 2); };
    tick();
    flowTimer = setInterval(tick, 700);
  }

  document.getElementById("startGuide").addEventListener("click", () => {
    hero.hidden = true;
    guide.hidden = false;
    show(0);
  });
  prev.addEventListener("click", () => show(step - 1));
  next.addEventListener("click", () => (step === slides.length - 1 ? (location.href = "/app") : show(step + 1)));
  document.addEventListener("keydown", (e) => {
    if (guide.hidden) return;
    if (e.key === "ArrowRight") next.click();
    if (e.key === "ArrowLeft") prev.click();
    if (e.key === "Escape") location.href = "/app";
  });
})();
