/* Wyze Cameras — the camera list, power and restart, latest events.
   State comes from /api/wyze/state (Sepian's WyzeCamPlugin). Wyze's cloud
   exposes no stills through this API, so cards show the product picture plus
   live state and the newest event. Polling pauses while the window is hidden. */
"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const POLL_MS = 30000;

const els = {
  conn: $("#conn-pill"),
  connText: $("#conn-text"),
  refresh: $("#btn-refresh"),
  setup: $("#setup"),
  connectForm: $("#connect-form"),
  email: $("#wyze-email"),
  password: $("#wyze-password"),
  keyId: $("#wyze-key-id"),
  apiKey: $("#wyze-api-key"),
  totp: $("#wyze-totp"),
  connect: $("#btn-connect"),
  connectNote: $("#connect-note"),
  setupHint: $("#setup-hint"),
  keysState: $("#keys-state"),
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
  voicePanel: $("#voice-panel"),
  volume: $("#speak-volume"),
  volumeValue: $("#speak-volume-value"),
};

const state = {
  data: null, busy: false, timer: 0, submitted: false, paused: false,
  settingBusy: false, volumeBusy: false,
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
    headers: { "Accept": "application/json", "Content-Type": "application/json" },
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
        : `Wyze request failed (HTTP ${response.status}).`);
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
  const configured = !!(data.setup
    && (data.setup.has_token || data.setup.has_api_key || data.setup.has_username));
  els.conn.dataset.state = connected ? "online" : "offline";
  els.connText.textContent = connected ? "Connected"
    : configured ? "Not connected" : "Not set up";

  els.refresh.disabled = !connected;
  els.setup.hidden = connected;
  if (els.head) els.head.hidden = !connected;
  els.empty.hidden = true;  // render() decides once the camera list is known
  els.camerasNote.textContent = connected
    ? `${(data.cameras || []).length} camera${(data.cameras || []).length === 1 ? "" : "s"} on this account`
    : "";
}

function setNotice(data) {
  const message = data && data.error ? String(data.error) : "";
  const show = !!message && !!data.connected;
  els.notice.hidden = !show;
  els.noticeText.textContent = message;
}

function setupHint(data) {
  const setup = data.setup || {};
  const bits = [];
  if (!setup.sdk) {
    bits.push(`wyze-sdk is not installed${setup.sdk_error ? ` (${setup.sdk_error})` : ""}. Run ./venv/bin/pip install wyze-sdk, then restart Sepian.`);
  }
  if (!setup.has_api_key) {
    bits.push("You need an API key and key ID from developer-api-console.wyze.com. "
      + "The API key is the long one; the API ID is the UUID-shaped one.");
  } else if (setup.has_token && !data.connected) {
    bits.push("A saved Wyze token was found but could not be used — sign in again.");
  }
  els.setupHint.textContent = bits.join(" ");
  els.setupHint.hidden = bits.length === 0;

  if (els.keysState) {
    els.keysState.textContent = setup.has_api_key
      ? `Your API key is already saved${setup.key_id_hint ? ` (ID ${setup.key_id_hint})` : ""} — leave the two key boxes blank unless you rotate it.`
      : "Paste both values from the developer console; either box order works.";
  }
}

function glyph() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 48 48");
  svg.setAttribute("class", "art-glyph");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = '<rect x="8" y="14" width="22" height="18" rx="4" fill="none" '
    + 'stroke="currentColor" stroke-width="2.4"/>'
    + '<circle cx="19" cy="23" r="5.5" fill="none" stroke="currentColor" stroke-width="2.4"/>'
    + '<path d="M35 17v11M40 17v11" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>';
  return svg;
}

function spotlightText(value) {
  if (value === "on") return "On";
  if (value === "off") return "Off";
  if (value === "auto") return "Auto";
  return "n/a";
}

function settingSwitch(label, value, onChange) {
  const row = el("label", { class: "setting-row" });
  const input = el("input", { type: "checkbox", class: "setting-switch" });
  input.checked = value === true;
  input.disabled = value !== true && value !== false;
  input.addEventListener("change", () => onChange(input.checked));
  row.append(
    el("span", { class: "setting-name", text: label }),
    el("b", {
      class: "setting-value",
      text: value === true ? "On" : value === false ? "Off" : "n/a",
    }),
    input,
  );
  return row;
}

function renderSettings(camera) {
  const settings = camera.settings || {};
  const box = el("div", { class: "camera-settings" });
  box.append(el("p", { class: "settings-title", text: "Camera settings" }));
  box.append(settingSwitch("Motion detection", settings.motion, (on) => {
    setSetting("motion", camera.name, { on }, `${camera.name} motion ${on ? "on" : "off"}.`);
  }));
  box.append(settingSwitch("Sound detection", settings.sound, (on) => {
    setSetting("sound", camera.name, { on }, `${camera.name} sound ${on ? "on" : "off"}.`);
  }));

  const spotlight = el("div", { class: "setting-row static" });
  spotlight.title = "Wyze's cloud API only reports the spotlight on this camera; use the Wyze app to change it.";
  spotlight.append(
    el("span", { class: "setting-name", text: "Spotlight" }),
    el("b", { class: "setting-value", text: spotlightText(settings.spotlight) }),
    el("small", { class: "setting-note", text: "Wyze app" }),
  );
  box.append(spotlight);
  return box;
}

function renderCamera(camera, data) {
  const card = el("article", { class: "camera-card", "data-camera": camera.name });

  const art = el("div", { class: "camera-art" });
  const badge = el("span", {
    class: "camera-badge" + (!camera.online ? " offline" : camera.on ? " on" : " off"),
    text: !camera.online ? "Offline" : camera.on ? "On" : "Off",
  });
  art.append(badge);
  if (camera.logo) {
    const img = el("img", { alt: camera.model || camera.name });
    img.addEventListener("error", () => {
      img.remove();
      if (!art.querySelector(".art-glyph")) art.append(glyph());
    });
    img.src = camera.logo;
    art.append(img);
  } else {
    art.append(glyph());
  }

  const body = el("div", { class: "camera-body" });
  const title = el("h3", {}, el("span", { text: camera.name }),
    camera.model ? el("small", { text: camera.model }) : null);

  const facts = el("ul", { class: "facts" });
  facts.append(el("li", {}, el("span", { text: "Power" }),
    el("b", { class: !camera.online ? "warn" : "", text: camera.on ? "On" : "Off" })));
  const event = camera.last_event;
  if (event && event.at) {
    const label = [event.kind, ...(event.tags || [])].filter(Boolean).join(" · ");
    facts.append(el("li", {}, el("span", { text: "Last event" }),
      el("b", { text: `${ago(event.at)} (${label})` })));
  } else {
    facts.append(el("li", {}, el("span", { text: "Last event" }),
      el("b", { text: "none in the window" })));
  }
  if (camera.firmware) facts.append(el("li", {}, el("span", { text: "Firmware" }),
    el("b", { text: camera.firmware })));
  if (!camera.online) facts.append(el("li", {}, el("span", { text: "Status" }),
    el("b", { class: "warn", text: "offline" })));

  const actions = el("div", { class: "camera-actions" });
  const power = el("button", {
    type: "button",
    class: camera.on ? "danger" : "",
    text: camera.on ? "Turn off" : "Turn on",
    title: `${camera.on ? "Turn off" : "Turn on"} ${camera.name}`,
  });
  power.addEventListener("click", () => act("power", camera.name, { on: !camera.on }));
  const restart = el("button", {
    type: "button", "data-act": "restart", text: "Restart",
    title: `Restart ${camera.name}`,
  });
  restart.addEventListener("click", () => act("restart", camera.name));
  const live = el("button", {
    type: "button", "data-act": "live", text: "Live",
    title: `Live view from ${camera.name} (needs the Wyze bridge)`,
  });
  live.addEventListener("click", () => openLive(camera.name));
  actions.append(live, power, restart);

  body.append(title, facts, renderSettings(camera), actions);
  card.append(art, body);
  return card;
}

function render(data) {
  state.data = data;
  setConnection(data || {});
  setNotice(data || {});
  setupHint(data || {});

  if (els.voicePanel) {
    els.voicePanel.hidden = !data.connected;
    if (data.connected && !state.volumeBusy) {
      const level = Number.isFinite(Number(data.speak_volume))
        ? Number(data.speak_volume) : 100;
      els.volume.value = String(level);
      els.volumeValue.textContent = `${level}%`;
    }
  }

  /* The setup card already carries the reason (setupHint); the note under
     the button is reserved for what happened on the last submit. */
  if (!data.connected && !state.submitted) {
    els.connectNote.textContent = "";
    els.connectNote.classList.remove("bad");
  }

  els.grid.textContent = "";
  const cameras = (data.cameras || []).slice()
    .sort((a, b) => a.name.localeCompare(b.name));
  for (const camera of cameras) els.grid.append(renderCamera(camera, data));
  els.empty.hidden = cameras.length > 0 || !data.connected;

  const online = cameras.filter((camera) => camera.online).length;
  const on = cameras.filter((camera) => camera.on).length;
  els.statusRight.textContent = data.connected
    ? `${online}/${cameras.length} online · ${on} on · synced ${timeOf(data.updated_at)}`
    : "";
  els.statusText.textContent = data.connected
    ? "Wyze connected"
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
    const data = options.refresh
      ? await api("/api/wyze/refresh", { method: "POST", body: {} })
      : await api("/api/wyze/state");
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

async function act(action, camera, extra = {}) {
  const buttons = els.grid.querySelectorAll("button");
  buttons.forEach((button) => { button.disabled = true; });
  els.statusText.textContent = action === "restart"
    ? `Restarting ${camera}…`
    : `Turning ${extra.on ? "on" : "off"} ${camera}…`;
  try {
    const data = await api(`/api/wyze/${action}`, {
      method: "POST",
      body: { camera, ...extra },
    });
    if (data.ok === false) throw new Error(data.error || "Wyze refused that.");
    render(data.cameras ? data : await api("/api/wyze/state"));
    toast(action === "restart" ? `Restarting ${camera}.`
      : `${camera} turned ${extra.on ? "on" : "off"}.`);
  } catch (error) {
    toast(error.message, true);
    els.statusText.textContent = error.message;
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
    schedule();
  }
}

async function setSetting(action, camera, extra, message) {
  if (state.settingBusy) return;
  state.settingBusy = true;
  els.statusText.textContent = "Saving camera setting…";
  try {
    const data = await api(`/api/wyze/${action}`, {
      method: "POST", body: { camera, ...extra },
    });
    if (data.ok === false) throw new Error(data.error || "Wyze refused that.");
    render(data.cameras ? data : await api("/api/wyze/state"));
    toast(message);
  } catch (error) {
    toast(error.message, true);
    els.statusText.textContent = error.message;
    await load();
  } finally {
    state.settingBusy = false;
    schedule();
  }
}

async function saveVolume(level) {
  if (state.volumeBusy) return;
  state.volumeBusy = true;
  els.volume.disabled = true;
  els.statusText.textContent = "Saving speech volume…";
  try {
    const data = await api("/api/wyze/volume", {
      method: "POST", body: { level: Number(level) },
    });
    if (data.ok === false) throw new Error(data.error || "Wyze refused that.");
    state.volumeBusy = false;
    render(data.cameras ? data : await api("/api/wyze/state"));
    toast(`Adam's Wyze speech volume is ${data.speak_volume ?? level}%.`);
  } catch (error) {
    state.volumeBusy = false;
    toast(error.message, true);
    els.statusText.textContent = error.message;
    await load();
  } finally {
    state.volumeBusy = false;
    els.volume.disabled = false;
    schedule();
  }
}

/* ------------------------------------------------------------------ */
/* Live view (local Wyze bridge)                                       */
/* ------------------------------------------------------------------ */

/* The relay sits in the dialog rather than a card, so polling and re-renders
   cannot pull the <img> out from under the MJPEG stream. */
function openLive(camera) {
  els.liveTitle.textContent = `${camera} — live`;
  els.liveNote.textContent = "Connecting to the Wyze bridge…";
  els.liveImg.removeAttribute("src");
  if (!els.liveDialog.open) els.liveDialog.showModal();
  state.paused = true;
  clearTimeout(state.timer);
  let seen = false;
  els.liveImg.onload = () => {
    if (seen) return;
    seen = true;
    els.liveNote.textContent = "Live from the Wyze bridge. Closing this window stops the stream.";
  };
  els.liveImg.onerror = () => {
    if (seen) return;
    els.liveNote.textContent = "No stream yet — start the bridge with ./wyze_bridge.sh start, then press Live again.";
  };
  els.liveImg.src = `/api/wyze/live?camera=${encodeURIComponent(camera)}&t=${Date.now()}`;
}

function closeLive() {
  els.liveImg.removeAttribute("src");
  els.liveImg.onload = null;
  els.liveImg.onerror = null;
  els.liveNote.textContent = "";
  if (els.liveDialog.open) els.liveDialog.close();
  state.paused = false;
  load();
}

/* ------------------------------------------------------------------ */
/* Events                                                             */
/* ------------------------------------------------------------------ */

els.refresh.addEventListener("click", () => load({ refresh: true, toast: "Camera list refreshed." }));
if (els.volume) {
  els.volume.addEventListener("input", () => {
    els.volumeValue.textContent = `${els.volume.value}%`;
  });
  els.volume.addEventListener("change", () => saveVolume(els.volume.value));
}
els.liveStop.addEventListener("click", closeLive);
els.liveDialog.addEventListener("cancel", (event) => {
  event.preventDefault();
  closeLive();
});

els.connectForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const email = els.email.value.trim();
  const password = els.password.value;
  if (!email) { els.email.focus(); return; }
  els.connect.disabled = true;
  state.submitted = true;
  els.connectNote.classList.remove("bad");
  els.connectNote.textContent = "Signing in to Wyze…";
  try {
    const data = await api("/api/wyze/connect", {
      method: "POST",
      body: {
        email,
        password,
        key_id: els.keyId.value.trim(),
        api_key: els.apiKey.value.trim(),
        totp_key: els.totp.value.trim(),
      },
    });
    els.password.value = "";
    if (data.ok === false) throw new Error(data.error || "Wyze refused the sign-in.");
    render(data);
    toast("Connected to Wyze.");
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
/* Boot                                                               */
/* ------------------------------------------------------------------ */

load();
