/* Sepian launch bar — the thin strip that stays at the top of every Sepian
   page: the clock, Settings, and a Sepian launcher. It keeps a HoMo plugin
   from becoming a dead end, and it stays pinned while the page scrolls.

   Pages whose app already fills the viewport (grid rows of 100vh) add
   data-fit="viewport" to the script tag; the bar then trims that app by its
   own height instead of letting the app slide underneath. */
"use strict";

(function () {
  if (document.getElementById("sepian-launchbar")) return;

  const script = document.currentScript;
  const fit = !!(script && script.dataset.fit === "viewport");
  const isHome = window.location.pathname === "/"
    || window.location.pathname === "/index.html";

  const style = document.createElement("style");
  style.id = "sepian-launchbar-style";
  style.textContent = [
    ":root { --sepian-bar-h: 34px; }",
    ".sepian-bar {",
    "  position: sticky; top: 0; z-index: 95;",
    "  display: flex; align-items: center; gap: 10px;",
    "  height: var(--sepian-bar-h); min-height: var(--sepian-bar-h);",
    "  padding: 0 8px;",
    "  background: rgba(8, 8, 13, 0.96);",
    "  border-bottom: 1px solid rgba(255, 255, 255, 0.09);",
    "  color: #f2eef1;",
    "  font: 12.5px/1 \"Segoe UI\", system-ui, -apple-system, sans-serif;",
    "  letter-spacing: 0.01em;",
    "  box-shadow: 0 1px 10px rgba(0, 0, 0, 0.35);",
    "}",
    ".sepian-bar a { color: inherit; text-decoration: none; }",
    ".sepian-bar .lb-launch {",
    "  display: inline-flex; align-items: center; gap: 7px;",
    "  padding: 4px 11px 4px 6px; border-radius: 999px;",
    "  border: 1px solid rgba(94, 218, 252, 0.42);",
    "  background: linear-gradient(180deg, rgba(94, 218, 252, 0.24), rgba(94, 218, 252, 0.1));",
    "  font-weight: 700;",
    "}",
    ".sepian-bar .lb-launch:hover { background: rgba(94, 218, 252, 0.34); }",
    ".sepian-bar .lb-launch img {",
    "  width: 16px; height: 16px; border-radius: 4px; display: block;",
    "}",
    ".sepian-bar .lb-where {",
    "  min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis;",
    "  color: #a9a5b2; font-weight: 600;",
    "}",
    ".sepian-bar .lb-right {",
    "  margin-left: auto; display: flex; align-items: center; gap: 4px;",
    "}",
    ".sepian-bar .lb-clock {",
    "  display: inline-flex; align-items: baseline; gap: 7px;",
    "  padding: 0 6px; font-variant-numeric: tabular-nums; font-weight: 650;",
    "}",
    ".sepian-bar .lb-date { color: #a9a5b2; font-weight: 500; }",
    ".sepian-bar .lb-settings {",
    "  display: inline-flex; align-items: center; gap: 6px;",
    "  padding: 5px 9px; border-radius: 8px; color: #cfc9d2; font-weight: 600;",
    "}",
    ".sepian-bar .lb-settings:hover { background: rgba(255, 255, 255, 0.08); color: #fff; }",
    ".sepian-bar .lb-settings svg { width: 13px; height: 13px; display: block; }",
    ".sepian-bar a:focus-visible { outline: 2px solid #ffd166; outline-offset: 2px; }",
    "@media (max-width: 720px) { .sepian-bar .lb-date { display: none; } }",
    "@media (max-width: 620px) { .sepian-bar .lb-where { display: none; } }",
    "@media (max-width: 480px) { .sepian-bar .lb-settings span { display: none; } }",
    ".sepian-bar [hidden] { display: none !important; }",
    "@media (prefers-reduced-motion: reduce) { .sepian-bar * { transition: none; } }",
    "body.sepian-bar-fit > .app,",
    "body.sepian-bar-fit > .browser {",
    "  height: calc(100vh - var(--sepian-bar-h));",
    "  height: calc(100dvh - var(--sepian-bar-h));",
    "}",
    "/* The assistant's own full-window panels start below the bar instead of",
    "   vanishing under it. */",
    "body.coder-full .coder-panel,",
    "body.web-full .web-panel { top: var(--sepian-bar-h); }",
  ].join("\n");
  document.head.append(style);

  const bar = document.createElement("nav");
  bar.id = "sepian-launchbar";
  bar.className = "sepian-bar";
  bar.setAttribute("aria-label", "Sepian launch bar");
  bar.innerHTML = [
    '<a class="lb-launch" href="/" title="Launch Sepian">',
    '  <img src="/static/icons/icon-192.png?v=2" alt="">',
    "  <span>Sepian</span>",
    "</a>",
    '<span class="lb-where"></span>',
    '<span class="lb-right">',
    '  <span class="lb-clock">',
    '    <time class="lb-time">--:--</time>',
    '    <span class="lb-date"></span>',
    "  </span>",
    '  <a class="lb-settings" href="/?open=settings" title="Sepian settings">',
    '    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"',
    '         stroke-linecap="round" aria-hidden="true">',
    '      <path d="M2 4.5h12M2 8h12M2 11.5h12"/>',
    '      <circle cx="5.5" cy="4.5" r="1.6" fill="#0a0a10"/>',
    '      <circle cx="10.5" cy="8" r="1.6" fill="#0a0a10"/>',
    '      <circle cx="6.5" cy="11.5" r="1.6" fill="#0a0a10"/>',
    "    </svg>",
    "    <span>Settings</span>",
    "  </a>",
    "</span>",
  ].join("");

  /* The public site has no owner settings page, so no Settings button. */
  const publicSite = window.SEPIAN_MODE === "public"
    || location.hostname === "sepian6.com"
    || location.hostname === "www.sepian6.com";
  if (publicSite) {
    const settings = bar.querySelector(".lb-settings");
    if (settings) settings.remove();
  }
  /* A public app runs inside the main page's full-screen layer, which has
     its own bar and Close button. Do not add a second bar in the frame. */
  if (publicSite && window.top !== window) {
    document.body.classList.add("sepian-bar-page");
    return;
  }

  const where = bar.querySelector(".lb-where");
  const time = bar.querySelector(".lb-time");
  const date = bar.querySelector(".lb-date");

  const label = String(document.title || "").split(/\s+[—|-]\s+/)[0].trim();
  if (isHome || !label) {
    where.hidden = true;
  } else {
    where.textContent = label;
    where.title = document.title;
  }
  /* On Sepian's own page the title already sits at the top of the page, so
     the launch pill only repeats it. Keep the clock and Settings. */
  if (isHome) bar.querySelector(".lb-launch").hidden = true;

  let shown = "";
  function paintClock() {
    const now = new Date();
    const clock = now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    if (clock !== shown) {
      shown = clock;
      time.textContent = clock;
      time.setAttribute("datetime", now.toISOString());
      time.title = now.toLocaleString([], {
        weekday: "long", day: "numeric", month: "long", year: "numeric",
        hour: "2-digit", minute: "2-digit",
      });
      date.textContent = now.toLocaleDateString([], {
        weekday: "short", day: "numeric", month: "short",
      });
    }
  }
  paintClock();
  window.setInterval(paintClock, 1000);
  document.addEventListener("visibilitychange", paintClock);
  window.addEventListener("focus", paintClock);

  document.body.insertBefore(bar, document.body.firstChild);
  document.body.classList.add("sepian-bar-page");
  if (fit) document.body.classList.add("sepian-bar-fit");

  /* ---------------------------------------------------------------- */
  /* back to the Sepian window that is already open                    */
  /* ---------------------------------------------------------------- */

  /* A plugin or HoMo page lives in its own window, so its Sepian button
     used to load a second Sepian into that window and leave the first one
     sitting behind it. Now the button returns to the Sepian window that
     opened this one, and only loads Sepian here when there is none. The
     panels embedded inside Sepian are frames of the home page, which is
     already visible around them, so they keep plain links. */
  const framed = window.top !== window;

  /* Sepian opens every plugin and HoMo window with window.open, so this
     page still has that window as its opener. A page opened from a window
     Sepian started — File Roller from the HoMo browser, say — reaches
     Sepian through one more step, so walk the opener chain. Raising it
     puts Sepian back in front of the window it started, which is the
     window the button is meant to return to. A page Sepian did not open (a
     typed address or a bookmark) has no such chain and keeps the plain
     link: a page is not allowed to bring an unrelated tab to the front. */
  function sepianWindow() {
    let win = null;
    try { win = window.opener; } catch (e) { return null; }
    for (let steps = 0; win && steps < 4; steps += 1) {
      if (win.closed) return null;
      let path = "";
      try { path = win.location.pathname; } catch (e) { return null; }
      if (path === "/" || path === "/index.html") return win;
      try { win = win.opener; } catch (e) { return null; }
    }
    return null;
  }

  function raiseSepian() {
    const sepian = sepianWindow();
    if (!sepian) return false;
    try { sepian.focus(); } catch (e) { return false; }
    return true;
  }

  /* Only links that go to Sepian itself are rerouted; every other link on
     the page keeps its normal behaviour. */
  function sepianHref(link) {
    if (!link || !link.getAttribute) return "";
    const raw = link.getAttribute("href");
    if (!raw) return "";
    if (link.target && link.target !== "_self") return "";
    let url = null;
    try { url = new URL(raw, window.location.href); } catch (e) { return ""; }
    if (url.origin !== window.location.origin) return "";
    if (url.pathname !== "/" && url.pathname !== "/index.html") return "";
    return raw;
  }

  if (!isHome && !framed) {
    document.addEventListener("click", (event) => {
      if (event.defaultPrevented || event.button !== 0) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const node = event.target;
      const link = node && node.closest ? node.closest("a[href]") : null;
      if (!sepianHref(link)) return;
      /* With no open Sepian window the link is left alone and loads Sepian
         here, exactly as it did before. */
      if (raiseSepian()) event.preventDefault();
    });
  }
})();
