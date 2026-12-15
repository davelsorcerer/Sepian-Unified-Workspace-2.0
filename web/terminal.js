/* HoMo Terminal — a real shell in a window.
 *
 * The page keeps one WebSocket open to sepian_web.py. The server owns a PTY
 * running the login shell; xterm.js draws exactly what the shell writes, so
 * full-screen programs (vim, htop, less) behave as they do in a terminal
 * window. Input, output and resizes all travel over that socket.
 */
"use strict";

const statusEl = document.getElementById("term-status");
const hostEl = document.getElementById("terminal");
const newBtn = document.getElementById("btn-new");
const clearBtn = document.getElementById("btn-clear");

const CLEAR_SCREEN = "\u001b[H\u001b[2J\u001b[3J";

const theme = {
  background: "#07070d",
  foreground: "#e9e6ef",
  cursor: "#ff315c",
  cursorAccent: "#07070d",
  selectionBackground: "rgba(255, 49, 92, 0.32)",
  black: "#07070d",
  red: "#ff6b81",
  green: "#7ee787",
  yellow: "#ffd166",
  blue: "#7aa2ff",
  magenta: "#c792ea",
  cyan: "#5fd7e6",
  white: "#e9e6ef",
  brightBlack: "#6b6675",
  brightRed: "#ff8fa0",
  brightGreen: "#a6f2ae",
  brightYellow: "#ffe19a",
  brightBlue: "#a3bdff",
  brightMagenta: "#ddb4f5",
  brightCyan: "#9beaf3",
  brightWhite: "#ffffff",
};

/* The fit addon is loaded as a plain script: its UMD build exposes either
   the constructor or an object holding it, depending on the build. */
const FitCtor = window.FitAddon
  ? (window.FitAddon.FitAddon || window.FitAddon)
  : null;
const fit = FitCtor ? new FitCtor() : null;

const term = new Terminal({
  cursorBlink: true,
  fontFamily: '"JetBrains Mono", "DejaVu Sans Mono", Menlo, Consolas, monospace',
  fontSize: 14,
  lineHeight: 1.15,
  scrollback: 5000,
  theme,
});
if (fit) term.loadAddon(fit);
term.open(hostEl);

function fitNow() {
  if (!fit) return;
  try {
    fit.fit();
  } catch (error) {
    /* The host can be 0x0 for a moment while the layout settles. */
  }
}

fitNow();
term.focus();

let socket = null;
let retry = 0;
let closing = false;

function setStatus(text, bad) {
  if (!statusEl) return;
  statusEl.textContent = text;
  statusEl.classList.toggle("is-error", !!bad);
}

function send(message) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  try {
    socket.send(JSON.stringify(message));
  } catch (error) {
    /* The close handler takes over from here. */
  }
}

function sendSize() {
  send({ type: "resize", cols: term.cols, rows: term.rows });
}

function connect() {
  closing = false;
  const scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
  const url = `${scheme}//${window.location.host}/terminal/ws`;
  setStatus(retry ? `Reconnecting (attempt ${retry + 1})…` : "Connecting…");

  let opening = null;
  try {
    opening = new WebSocket(url);
  } catch (error) {
    setStatus("The terminal could not connect.", true);
    return;
  }
  socket = opening;

  opening.addEventListener("open", () => {
    retry = 0;
    fitNow();
    sendSize();
    setStatus("Connected · full shell");
    term.focus();
  });

  opening.addEventListener("message", (event) => {
    let data = null;
    try {
      data = JSON.parse(event.data);
    } catch (error) {
      return;
    }
    if (data.type === "output") {
      term.write(data.data);
    } else if (data.type === "error") {
      setStatus(data.error || "The shell could not start.", true);
    } else if (data.type === "exit") {
      setStatus("Session ended — press New shell to start another.", true);
    }
  });

  opening.addEventListener("close", () => {
    if (socket === opening) socket = null;
    if (closing) return;
    retry = Math.min(retry + 1, 6);
    setStatus("Disconnected — reconnecting…", true);
    window.setTimeout(() => {
      if (!socket) connect();
    }, 400 * retry);
  });

  opening.addEventListener("error", () => {
    try {
      opening.close();
    } catch (error) {
      /* nothing left to close */
    }
  });
}

term.onData((data) => send({ type: "input", data }));
term.onResize(() => sendSize());

function restart() {
  closing = true;
  if (socket) {
    try {
      socket.close();
    } catch (error) {
      /* already gone */
    }
    socket = null;
  }
  term.reset();
  term.write(CLEAR_SCREEN);
  setStatus("Starting a new shell…");
  connect();
}

if (newBtn) newBtn.addEventListener("click", restart);
if (clearBtn) {
  clearBtn.addEventListener("click", () => {
    term.write(CLEAR_SCREEN);
    term.focus();
  });
}

let resizeTimer = 0;
window.addEventListener("resize", () => {
  window.clearTimeout(resizeTimer);
  resizeTimer = window.setTimeout(() => {
    fitNow();
    sendSize();
  }, 120);
});

if (window.ResizeObserver) {
  new ResizeObserver(() => fitNow()).observe(hostEl);
}

window.addEventListener("pagehide", () => {
  closing = true;
  if (socket) {
    try {
      socket.close();
    } catch (error) {
      /* the page is leaving anyway */
    }
  }
});

connect();
