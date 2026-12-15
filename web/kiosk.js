/* Echo Show / wall-display mode (?kiosk=1).
 *
 * Silk is the only browser on an Echo Show and it sends an idle page back to
 * the Alexa home screen after about 45 seconds. There is no kiosk launcher to
 * install, so the page has to look busy: a looping silent audio element counts
 * as playback, and restarting it periodically keeps the idle timer from ever
 * firing. Browsers refuse to start audio without a gesture, so the first tap
 * or key press on the page arms it — after that it runs on its own.
 *
 * The second job is staying on Sepian: app.js already reconnects its socket,
 * but if the server is restarted while the page sits there, a failed state
 * fetch is cheaper to detect than a silently dead socket. Two misses in a row
 * reload the page, and a reload keeps the ?kiosk=1 address.
 */
(() => {
  const params = new URLSearchParams(location.search);
  if (params.get("kiosk") !== "1") return;

  document.body.classList.add("kiosk");
  document.title = "Sepian";

  /* 0.5 s of 8 kHz 8-bit silence, built here so nothing has to be shipped. */
  function silentWav() {
    const rate = 8000;
    const samples = Math.round(rate * 0.5);
    const buffer = new ArrayBuffer(44 + samples);
    const view = new DataView(buffer);
    const tag = (offset, text) => {
      for (let i = 0; i < text.length; i += 1) {
        view.setUint8(offset + i, text.charCodeAt(i));
      }
    };
    tag(0, "RIFF");
    view.setUint32(4, 36 + samples, true);
    tag(8, "WAVEfmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, rate, true);
    view.setUint32(28, rate, true);
    view.setUint16(32, 1, true);
    view.setUint16(34, 8, true);
    tag(36, "data");
    view.setUint32(40, samples, true);
    for (let i = 0; i < samples; i += 1) view.setUint8(44 + i, 128);
    return URL.createObjectURL(new Blob([buffer], { type: "audio/wav" }));
  }

  let keep = null;
  let url = null;

  function keepAlive() {
    if (!url) url = silentWav();
    if (!keep) {
      keep = new Audio(url);
      keep.loop = true;
      /* Not muted: Silk ignores muted media, and this is silence anyway. */
      keep.volume = 0.001;
    }
    const started = keep.play();
    if (started && typeof started.catch === "function") started.catch(() => {});
  }

  for (const event of ["pointerdown", "touchstart", "keydown"]) {
    document.addEventListener(event, keepAlive, { once: true, passive: true });
  }
  keepAlive();
  setInterval(keepAlive, 30000);

  /* Wake lock where the browser has it; harmless where it does not. */
  function wake() {
    if (!("wakeLock" in navigator)) return;
    navigator.wakeLock.request("screen").catch(() => {});
  }
  wake();
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    wake();
    keepAlive();
  });

  /* Reload when Sepian stops answering, so the display recovers on its own. */
  let misses = 0;
  setInterval(async () => {
    try {
      const response = await fetch("/api/state", { cache: "no-store" });
      misses = response.ok ? 0 : misses + 1;
    } catch (error) {
      misses += 1;
    }
    if (misses >= 3) location.reload();
  }, 20000);
})();
