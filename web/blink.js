/* Blink Cameras — the camera list, snapshots, clips and arm/disarm.
   State comes from /api/blink/state (Sepian's BlinkCamPlugin); images come
   from /api/blink/image, which Blink sends as the newest still from each
   camera. Polling pauses while the window is hidden. */
"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const POLL_MS = 20000;

const els = {
  conn: $("#conn-pill"),
  connText: $("#conn-text"),
  refresh: $("#btn-refresh"),
  arm: $("#btn-arm"),
  disarm: $("#btn-disarm"),
  setup: $("#setup"),
  connectForm: $("#connect-form"),
  email: $("#blink-email"),
  password: $("#blink-password"),
  codeRow: $("#code-row"),
  code: $("#blink-code"),
  connect: $("#btn-connect"),
  connectNote: $("#connect-note"),
  setupHint: $("#setup-hint"),
  notice: $("#notice"),
  noticeText: $("#notice-text"),
  grid: $("#cameras"),
  head: $(".workspace-head"),
  empty: $("#empty"),
  camerasNote: $("#cameras-note"),
  statusText: $("#status-text"),
  statusRight: $("#status-right"),
  toasts: $("#toasts"),
  liveDialog: $("#live-dialog"),
  liveImg: $("#live-img"),
  liveNote: $("#live-note"),
  liveStop: $("#live-stop"),
  liveTitle: $("#live-title"),
};

const state = {
  data: null,
  busy: false,
  timer: 0,
  needsCode: false,
  paused: false,
};

/* ------------------------------------------------------------------ */
/* Helpers                                                             */
/* ------------------------------------------------------------------ */

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

function toast(message, isError = false) {
  if (!message) return;
  const node = el("div", { class: "toast" + (isError ? " error" : ""), text: message });
  els.toasts.append(node);
  setTimeout(() => node.remove(), isError ? 7000 : 4000);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    headers: {
      "Accept": "application/json",
      "Content-Type": "application/json",
    },
    ...options,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null;
  }
  if (!response.ok) {
    const message = (data && data.error)
      || (response.status === 401
        ? "Your Sepian session expired — reload Sepian."
        : `Blink request failed (HTTP ${response.status}).`);
    throw new Error(message);
  }
  return data || {};
}

function ago(seconds) {
  if (!seconds) return "";
  const delta = Date.now() / 1000 - Number(seconds);
  if (!Number.isFinite(delta) || delta < 0) return "";
  if (delta < 90) return "just now";
  if (delta < 3600) return `${Math.round(delta / 60)} min ago`;
  if (delta < 86400) return `${Math.round(delta / 3600)} h ago`;
  return `${Math.round(delta / 86400)} d ago`;
}

function timeOf(seconds) {
  if (!seconds) return "";
  return new Date(Number(seconds) * 1000).toLocaleTimeString([], {
    hour: "2-digit", minute: "2-digit",
  });
}

/* ------------------------------------------------------------------ */
/* Rendering                                                           */
/* ------------------------------------------------------------------ */

function setConnection(data) {
  const connected = !!data.connected;
  const waiting = !!data.needs_code;
  const configured = !!(data.setup && (data.setup.has_token
    || data.setup.has_username || data.setup.has_password));
  els.conn.dataset.state = connected ? "online"
    : waiting ? "waiting"
    : configured ? "offline" : "offline";
  els.connText.textContent = connected ? "Connected"
    : waiting ? "Waiting for code"
    : configured ? "Not connected" : "Not set up";

  els.refresh.disabled = !connected;
  els.arm.disabled = !connected;
  els.disarm.disabled = !connected;

  const needsSetup = !connected;
  els.setup.hidden = !needsSetup;
  if (els.head) els.head.hidden = needsSetup;
  els.empty.hidden = connected || needsSetup;
  els.camerasNote.textContent = connected
    ? `${(data.cameras || []).length} camera${(data.cameras || []).length === 1 ? "" : "s"} on this account`
    : "";
}

function setNotice(data) {
  const message = data && data.error ? String(data.error) : "";
  /* While the setup card is up it carries the message itself; the banner is
     for problems that happen once cameras are already on screen. */
  const show = !!message && !state.needsCode && !!data.connected;
  els.notice.hidden = !show;
  els.notice.classList.toggle("bad", show);
  els.noticeText.textContent = message;
}

function setupHint(data) {
  const setup = data.setup || {};
  const bits = [];
  if (!setup.blinkpy) {
    bits.push(`blinkpy is not installed${setup.blinkpy_error ? ` (${setup.blinkpy_error})` : ""}. Run ./venv/bin/pip install blinkpy, then restart Sepian.`);
  }
  if (setup.has_token) {
    bits.push("A saved Blink token was found but could not be used — press Connect Blink to sign in again.");
  } else if (!setup.has_username) {
    bits.push("Tip: you can also set BLINK_EMAIL and BLINK_PASSWORD and restart Sepian instead of typing them here.");
  }
  els.setupHint.textContent = bits.join(" ");
  els.setupHint.hidden = bits.length === 0;
}

function fact(label, value, low = false) {
  return el("li", {},
    el("span", { text: label }),
    el("b", { class: low ? "low" : "", text: value }));
}

function batteryText(camera) {
  const battery = camera.battery;
  if (battery === null || battery === undefined || battery === "") return "";
  if (typeof battery === "number") return `${battery}%`;
  const text = String(battery);
  return /%$/.test(text) ? text : text;
}

function renderCamera(camera, data) {
  const card = el("article", { class: "camera-card", "data-camera": camera.name });
  const shot = el("div", { class: "camera-shot" });

  const badge = el("span", {
    class: "camera-badge" + (camera.motion ? " motion"
      : !camera.online ? " offline"
      : camera.armed ? " armed" : ""),
    text: camera.motion ? "Motion" : !camera.online ? "Offline"
      : camera.armed ? "Armed" : "Disarmed",
  });
  shot.append(badge);

  if (camera.image) {
    const src = `/api/blink/image?camera=${encodeURIComponent(camera.name)}`
      + `&t=${Math.round((data.updated_at || Date.now() / 1000) * 1000)}`;
    /* Listeners first: a cached 404/undecodable still fires before src is set
       would have a handler attached, which used to leave broken alt text. */
    const img = el("img", {
      alt: `Latest still from ${camera.name}`,
      width: "640",
      height: "400",
    });
    img.addEventListener("error", () => {
      img.remove();
      if (!shot.querySelector(".no-shot")) {
        shot.append(el("div", { class: "no-shot", text: "No picture yet — press Snapshot." }));
      }
    });
    img.addEventListener("load", () => shot.classList.add("has-image"));
    img.src = src;
    shot.append(img);
  } else {
    shot.append(el("div", {
      class: "no-shot",
      text: "No picture yet — press Snapshot.",
    }));
  }

  const body = el("div", { class: "camera-body" });
  const title = el("h3", {}, el("span", { text: camera.name }),
    camera.type ? el("small", { text: camera.type }) : null);

  const facts = el("ul", { class: "facts" });
  const battery = batteryText(camera);
  if (battery) {
    const low = /low|dead/i.test(battery);
    facts.append(fact("Battery", battery, low));
  }
  if (camera.temperature_c !== null && camera.temperature_c !== undefined) {
    facts.append(fact("Temp", `${camera.temperature_c}°C`));
  }
  const motion = ago(camera.last_motion);
  facts.append(fact("Motion", camera.motion ? "now" : (motion || "none yet")));
  if (camera.wifi !== null && camera.wifi !== undefined) {
    facts.append(fact("Wi-Fi", String(camera.wifi)));
  }
  if (!camera.online) facts.append(fact("Status", "offline", true));

  const actions = el("div", { class: "camera-actions" });
  const live = el("button", { type: "button", "data-act": "live", text: "Live",
    title: `Live view from ${camera.name}` });
  live.addEventListener("click", () => openLive(camera.name));
  const snap = el("button", { type: "button", "data-act": "snap", text: "Snapshot" });
  snap.addEventListener("click", () => act("snapshot", camera.name, "Snapshot saved."));
  const clip = el("button", { type: "button", "data-act": "clip", text: "Clip" });
  clip.addEventListener("click", () => act("clip", camera.name, "Clip saved."));
  const armBtn = el("button", {
    type: "button",
    "data-act": "arm",
    text: camera.armed ? "Disarm" : "Arm",
    title: camera.armed ? `Disarm ${camera.name}` : `Arm ${camera.name}`,
  });
  armBtn.addEventListener("click", () => act("arm", camera.name, null, { armed: !camera.armed }));
  actions.append(live, snap, clip, armBtn);

  body.append(title, facts, actions);
  card.append(shot, body);
  return card;
}

function render(data) {
  state.data = data;
  state.needsCode = !!(data && data.needs_code);
  setConnection(data || {});
  setNotice(data || {});
  setupHint(data || {});

  if (state.needsCode) {
    els.codeRow.hidden = false;
    els.connectNote.textContent = "Enter the code Blink just sent you.";
    els.connectNote.classList.remove("bad");
    els.code.focus();
  } else if (!data.connected) {
    els.connectNote.textContent = data.error || "";
    els.connectNote.classList.toggle("bad", !!data.error);
  }

  els.grid.textContent = "";
  const cameras = (data.cameras || []).slice().sort((a, b) => a.name.localeCompare(b.name));
  for (const camera of cameras) els.grid.append(renderCamera(camera, data));
  els.empty.hidden = cameras.length > 0 || !data.connected || state.needsCode;

  const armedCount = cameras.filter((camera) => camera.armed).length;
  els.statusRight.textContent = data.connected
    ? `${armedCount}/${cameras.length} armed · synced ${timeOf(data.updated_at)}`
    : "";
  els.statusText.textContent = data.connected
    ? (cameras.some((camera) => camera.motion) ? "Motion detected" : "Watching")
    : (data.error || "Not connected");
}

/* ------------------------------------------------------------------ */
/* Actions                                                             */
/* ------------------------------------------------------------------ */

async function load(options = {}) {
  if (state.busy) return;
  state.busy = true;
  els.statusText.textContent = "Refreshing…";
  try {
    const url = options.refresh ? "/api/blink/refresh" : "/api/blink/state";
    const data = options.refresh
      ? await api("/api/blink/refresh", { method: "POST", body: {} })
      : await api(url);
    render(data);
    if (options.toast) toast(options.toast);
  } catch (error) {
    els.statusText.textContent = error.message;
    toast(error.message, true);
  } finally {
    state.busy = false;
    schedule();
  }
}

function schedule() {
  clearTimeout(state.timer);
  if (state.paused) return;
  state.timer = setTimeout(() => {
    if (document.hidden) {
      schedule();
      return;
    }
    load();
  }, POLL_MS);
}

async function act(action, camera, doneMessage, extra = {}) {
  const buttons = els.grid.querySelectorAll("button");
  buttons.forEach((button) => { button.disabled = true; });
  els.statusText.textContent = action === "snapshot" ? `Taking a snapshot from ${camera}…`
    : action === "clip" ? `Recording a clip from ${camera}…`
    : `${extra.armed ? "Arming" : "Disarming"} ${camera}…`;
  try {
    const data = await api(`/api/blink/${action}`, {
      method: "POST",
      body: { camera, ...extra },
    });
    if (data.ok === false) throw new Error(data.error || "Blink refused that.");
    render(data.cameras ? data : await api("/api/blink/state"));
    toast(doneMessage || "Done.");
    if (data.path) els.statusText.textContent = `Saved to ${data.path}`;
  } catch (error) {
    toast(error.message, true);
    els.statusText.textContent = error.message;
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
    schedule();
  }
}

/* ------------------------------------------------------------------ */
/* Live view                                                           */
/* ------------------------------------------------------------------ */

/* The relay lives in the dialog, outside the camera grid, so the 20 s poll
   and any re-render cannot pull the <img> out from under the stream. */
async function openLive(camera) {
  els.liveTitle.textContent = `${camera} — live`;
  els.liveNote.textContent = "Asking Blink for a live view…";
  els.liveImg.removeAttribute("src");
  if (!els.liveDialog.open) els.liveDialog.showModal();
  state.paused = true;
  clearTimeout(state.timer);
  try {
    const data = await api("/api/blink/live/start", {
      method: "POST",
      body: { camera },
    });
    if (data.ok === false) throw new Error(data.error || "Blink would not open a live view.");
    els.liveImg.src = `/api/blink/live?t=${Date.now()}`;
    els.liveNote.textContent = "Live through Blink's cloud. Closing this window stops the stream.";
  } catch (error) {
    els.liveNote.textContent = error.message;
    toast(error.message, true);
    els.liveDialog.close();
  }
}

async function stopLive() {
  els.liveImg.removeAttribute("src");
  try {
    await api("/api/blink/live/stop", { method: "POST", body: {} });
  } catch (error) {
    /* the session is already gone; nothing left to stop */
  }
}

/* ------------------------------------------------------------------ */
/* Events                                                              */
/* ------------------------------------------------------------------ */

els.refresh.addEventListener("click", () => load({ refresh: true, toast: "Camera list refreshed." }));
els.liveStop.addEventListener("click", () => els.liveDialog.close());
els.liveDialog.addEventListener("close", async () => {
  els.liveImg.removeAttribute("src");
  els.liveNote.textContent = "";
  await stopLive();
  state.paused = false;
  load();
});
els.arm.addEventListener("click", () => act("arm", "", "All cameras armed.", { armed: true }));
els.disarm.addEventListener("click", () => act("arm", "", "All cameras disarmed.", { armed: false }));

els.connectForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const email = els.email.value.trim();
  const password = els.password.value;
  const code = els.code.value.trim();
  if (!code) {
    if (!email) { els.email.focus(); return; }
    if (!password && !state.data?.setup?.has_token) { els.password.focus(); return; }
  }
  els.connect.disabled = true;
  els.connectNote.classList.remove("bad");
  els.connectNote.textContent = code
    ? "Checking the code…"
    : "Signing in to Blink…";
  try {
    const data = await api("/api/blink/connect", {
      method: "POST",
      body: { email, password, code },
    });
    els.password.value = "";
    if (data.ok === false) throw new Error(data.error || "Blink refused the sign-in.");
    if (data.needs_code) {
      els.codeRow.hidden = false;
      els.code.value = "";
      els.code.focus();
      els.connectNote.textContent = "Enter the two-factor code Blink sent you.";
      render(data);
      return;
    }
    els.code.value = "";
    els.codeRow.hidden = true;
    render(data);
    toast("Connected to Blink.");
    load({ refresh: true });
  } catch (error) {
    els.connectNote.textContent = error.message;
    els.connectNote.classList.add("bad");
    toast(error.message, true);
  } finally {
    els.connect.disabled = false;
    schedule();
  }
});

document.addEventListener("keydown", (event) => {
  const typing = /^(input|textarea|select)$/i.test(event.target.tagName || "");
  if (typing) return;
  if (event.key === "r" && !event.ctrlKey && !event.metaKey) {
    event.preventDefault();
    load({ refresh: true });
  }
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) load();
});

/* ------------------------------------------------------------------ */
/* Boot                                                                */
/* ------------------------------------------------------------------ */

load();
