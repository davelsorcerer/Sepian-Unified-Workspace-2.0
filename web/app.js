/* Sepian web interface.
   Talks to the Python bridge over one WebSocket for push events and a few
   JSON endpoints for actions. Everything is plain DOM: no framework, no
   build step, and every control is a real button/label/field so a screen
   reader can drive it. */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k === "html") node.innerHTML = v;
    else if (k === "dataset") Object.assign(node.dataset, v);
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : String(v));
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

/* ------------------------------------------------------------------ */
/* small state                                                         */
/* ------------------------------------------------------------------ */

const view = {
  dreamJournal: null,
  dreamPollTimer: null,
  items: new Map(),        // transcript id -> element
  approvals: new Map(),    // approval id -> dto
  currentApproval: null,
  contactsReq: null,
  confirmReq: null,
  flags: {},
  lastStatus: "",
  ws: null,
  retry: 0,
  termReq: 0,
  settings: null,
  face: null,           // art manifest from the server
  lastHead: null,
  blinkOn: false,
  blinkStarted: false,
  animKey: null,
  animIdx: 0,
};

const REDUCE_MOTION = !!(window.matchMedia
  && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

const TAG_CLASS = {
  ai: "ai", user: "user", system: "system",
  thinking: "thinking", terminal: "terminal",
};

/* ------------------------------------------------------------------ */
/* transport                                                           */
/* ------------------------------------------------------------------ */

async function api(path, options = {}) {
  const { quiet = false, ...rest } = options;
  const opts = Object.assign({ headers: {} }, rest);
  if (opts.body !== undefined && typeof opts.body !== "string" && !(opts.body instanceof Blob)) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, opts);
  if (res.status === 401) {
    if (!quiet) {
      toast("Not signed in: reload the address printed by sepian_web.py (it includes ?t=…).", true);
    }
    throw new Error("unauthorized");
  }
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok) {
    const message = (data && (data.error || data.message)) || res.statusText;
    throw new Error(message);
  }
  return data;
}

function action(name, extra = {}) {
  return api("/api/action", { method: "POST", body: Object.assign({ name }, extra) })
    .catch((e) => toast(`${name} failed: ${e.message}`, true));
}

function toast(text, isError = false) {
  if (!text) return;
  const node = el("div", { class: "toast" + (isError ? " error" : ""), text });
  $("#toasts").append(node);
  setTimeout(() => node.remove(), isError ? 9000 : 5000);
}

/* ------------------------------------------------------------------ */
/* transcript                                                          */
/* ------------------------------------------------------------------ */

function buildItem(item) {
  const li = el("li", {
    class: "msg " + (TAG_CLASS[item.tag] || "system"),
    dataset: { id: String(item.id) },
  });
  const head = el("div", { class: "msg-head" }, el("span", { class: "who", text: item.sender || "" }));
  const body = el("p", { class: "msg-body", text: item.text || "" });
  li.append(head, body);
  if (item.img) {
    const img = el("img", { class: "thumb", src: item.img, alt: "Image attached to this message" });
    li.append(img);
  }
  view.items.set(String(item.id), li);
  return li;
}

function upsertItem(item) {
  const key = String(item.id);
  const existing = view.items.get(key);
  if (existing) {
    $(".msg-body", existing).textContent = item.text || "";
    $(".who", existing).textContent = item.sender || "";
    return existing;
  }
  const li = buildItem(item);
  $("#messages").append(li);
  scrollIfNearBottom();
  return li;
}

function appendStream(id, text) {
  const li = view.items.get(String(id));
  if (!li) return;
  const body = $(".msg-body", li);
  body.textContent += text;
  scrollIfNearBottom();
}

function scrollIfNearBottom() {
  const log = $("#log");
  const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 120;
  if (nearBottom) log.scrollTop = log.scrollHeight;
}

function renderTranscript(items) {
  view.items.clear();
  const list = $("#messages");
  list.textContent = "";
  for (const item of items || []) list.append(buildItem(item));
  const log = $("#log");
  log.scrollTop = log.scrollHeight;
}

/* Apply a full snapshot, keeping element identity where it can.
   Used by both the WebSocket and the polling fallback. */
function mergeState(state) {
  if (!state) return;
  applyFlags(state.flags);
  const items = state.transcript || [];
  const list = $("#messages");
  const seen = new Set();
  for (const item of items) {
    const key = String(item.id);
    seen.add(key);
    const existing = view.items.get(key);
    if (!existing) {
      list.append(buildItem(item));
    } else {
      const body = $(".msg-body", existing);
      const text = item.text || "";
      if (body.textContent !== text) body.textContent = text;
    }
  }
  for (const [key, node] of Array.from(view.items.entries())) {
    if (!seen.has(key)) {
      node.remove();
      view.items.delete(key);
    }
  }
  if (state.face) setFace(state.face);
  applyHead(state.head);
  if (state.status) {
    view.lastStatus = state.status;
    /* "listening" is the loop on the computer running Sepian, using that
       machine's microphone. On a phone that reads like this device is
       listening, so say which microphone it means. */
    const spoken = state.status === "listening"
      ? "listening on the computer running Sepian (its microphone, not this "
        + "device's — press Talk to speak here)"
      : state.status;
    $("#status").textContent = "Status: " + spoken;
  }
  if (state.pending) applyPending(state.pending);
  scrollIfNearBottom();
}

/* ------------------------------------------------------------------ */
/* face                                                                */
/* ------------------------------------------------------------------ */

function describeHead(h) {
  const state = (h.state || "IDLE").toLowerCase();
  const gaze = h.gaze || "center";
  const mood = h.mood ? ` with a ${h.mood} expression` : "";
  if (h.speaking) return `Speaking, looking ${gaze}${mood}.`;
  if (state === "thinking") return `Thinking, looking ${gaze}${mood}.`;
  if (state === "listening") {
    return `Listening through the microphone of the computer running Sepian, `
      + `looking ${gaze}${mood}.`;
  }
  return `Idle, looking ${gaze}${mood}.`;
}

/* Show or hide one stacked frame. Every head file is a full 1380x752
   canvas, so a layer is just an <img> at (0,0) — the same result Tk gets
   by compositing the PNGs in PIL. */
function setLayer(id, url) {
  const img = $("#" + id);
  if (!img) return;
  if (!url) {
    img.classList.remove("on");
    return;
  }
  if (img.getAttribute("src") !== url) img.setAttribute("src", url);
  img.classList.add("on");
}

function setFace(face) {
  if (!face || !face.base || !face.base.center) return;
  view.face = face;
  const stack = $("#face-stack");
  if (stack) stack.hidden = false;
  setLayer("face-base", face.base.center);
  scheduleBlink();
}

/* Blink is decoration, so it lives in the page: a random 2.6-5.2s timer
   and a 150ms eyes_closed frame, skipped while speaking and for people
   who asked their system for reduced motion. */
function scheduleBlink() {
  if (view.blinkStarted || REDUCE_MOTION) return;
  view.blinkStarted = true;
  const tick = () => setTimeout(() => {
    const h = view.lastHead;
    if (view.face && h && !h.speaking) {
      view.blinkOn = true;
      applyHead(h);
      setTimeout(() => { view.blinkOn = false; applyHead(view.lastHead || h); }, 150);
    }
    tick();
  }, 2600 + Math.random() * 2600);
  tick();
}

/* Folder animations (sepianfacemood/turn) step one frame at a time. */
setInterval(() => {
  if (!view.animKey || !view.face) return;
  const frames = (view.face.anims || {})[view.animKey] || [];
  if (frames.length < 2) return;
  view.animIdx = (view.animIdx + 1) % frames.length;
  setLayer("face-anim", frames[view.animIdx]);
}, 700);

function applyHeadFacts(h) {
  $("#fact-state").textContent = h.state || "IDLE";
  $("#fact-gaze").textContent = h.gaze || "center";
  $("#fact-mood").textContent = h.mood || "none";
  const description = describeHead(h);
  $("#face-state").textContent = description;
  $("#face-desc").textContent = description;
  const log = $("#log");
  if (log) log.setAttribute("aria-busy", h.speaking ? "true" : "false");
}

function applyHead(h) {
  if (!h) return;
  view.lastHead = h;
  const face = view.face;
  const missing = $("#face-missing");
  if (!face || !face.base || !face.base.center) {
    if (missing) missing.hidden = false;
    applyHeadFacts(h);
    return;
  }
  if (missing) missing.hidden = true;
  const stack = $("#face-stack");
  if (stack) stack.hidden = false;

  const gaze = h.gaze || "center";
  const variant = (gaze === "left" || gaze === "middleleft") ? "left"
                : (gaze === "right" || gaze === "middleright") ? "right"
                : "center";
  setLayer("face-base", face.base[variant] || face.base.center);

  const speaking = !!h.speaking;
  setLayer("face-blink", view.blinkOn && !speaking ? face.blink : "");

  /* Lips win over moods while he talks, exactly like the Tk layer order. */
  let visemeUrl = "";
  if (speaking && h.viseme) {
    visemeUrl = (face.visemes || {})[String(h.viseme).toUpperCase()] || "";
  }
  setLayer("face-viseme", visemeUrl);

  /* Head-turn overlays while a blocking tool runs. */
  setLayer("face-turn", h.tool_wait ? (face.turn || {})["1"] : "");

  const key = String(h.mood || "").toLowerCase();
  const moodUrl = (face.moods || {})[key];
  setLayer("face-mood", moodUrl && !visemeUrl ? moodUrl : "");

  const frames = (face.anims || {})[key];
  if (frames && frames.length) {
    if (view.animKey !== key) {
      view.animKey = key;
      view.animIdx = 0;
    }
    setLayer("face-anim", frames[view.animIdx % frames.length]);
  } else {
    view.animKey = null;
    setLayer("face-anim", "");
  }

  applyHeadFacts(h);
}


/* ------------------------------------------------------------------ */
/* speech (browser side)                                               */
/* ------------------------------------------------------------------ */

/* Reply audio rendered by the host's offline TTS (espeak-ng). Playing it
   here means the sound comes out of the device holding the page, not the
   computer's speakers. */
let hostAudio = null;

function playHostAudio(url) {
  if (!$("#opt-speak").checked) return;
  try {
    if (!hostAudio) hostAudio = new Audio();
    hostAudio.pause();
    hostAudio.src = url;
    const started = hostAudio.play();
    if (started && typeof started.catch === "function") {
      started.catch(() => {
        toast("Tap the page once so the browser allows sound, then replies "
              + "play here too.");
      });
    }
  } catch (e) { /* sound is never an error path */ }
}

function stopHostAudio() {
  try {
    if (hostAudio) { hostAudio.pause(); hostAudio.currentTime = 0; }
  } catch (e) { /* ignore */ }
}

function speak(text) {
  if (!$("#opt-speak").checked || !text) return;
  if (!("speechSynthesis" in window)) return;
  try {
    // Edge often ships without offline voices and blocks the online ones;
    // replies still play through Sepian's own TTS on the host, so say so
    // once instead of appearing broken.
    const voices = window.speechSynthesis.getVoices();
    if (!voices || voices.length === 0) {
      if (!view.warnedNoVoices) {
        view.warnedNoVoices = true;
        toast("This browser has no speech voices installed. Replies still "
              + "play through Sepian's offline TTS on the host.");
      }
      return;
    }
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(text.slice(0, 4000));
    utter.lang = "en-GB";
    window.speechSynthesis.speak(utter);
  } catch (e) { /* speech is a luxury, never an error path */ }
}

/* ------------------------------------------------------------------ */
/* menus                                                               */
/* ------------------------------------------------------------------ */

const MENUS = [
  ["btn-menu", "menu-main"],
  ["btn-qs", "menu-qs"],
  ["btn-detector", "menu-detector"],
  ["btn-video", "menu-video"],
  ["btn-mood", "menu-mood"],
];

function closeMenus(except) {
  for (const [btnId, menuId] of MENUS) {
    const btn = $("#" + btnId), menu = $("#" + menuId);
    if (except && menu === except) continue;
    menu.hidden = true;
    btn.setAttribute("aria-expanded", "false");
  }
}

function openMenu(btn, menu) {
  closeMenus(menu);
  const rect = btn.getBoundingClientRect();
  menu.style.left = Math.min(rect.left, window.innerWidth - menu.offsetWidth - 12) + "px";
  menu.style.top = rect.bottom + 6 + "px";
  menu.hidden = false;
  btn.setAttribute("aria-expanded", "true");
  const first = menu.querySelector("button:not([disabled])");
  if (first) first.focus();
}

for (const [btnId, menuId] of MENUS) {
  const btn = $("#" + btnId), menu = $("#" + menuId);
  btn.addEventListener("click", (event) => {
    event.stopPropagation();
    if (menu.hidden) openMenu(btn, menu); else closeMenus();
  });
  menu.addEventListener("keydown", (event) => {
    const items = Array.from(menu.querySelectorAll("button:not([disabled])"));
    const index = items.indexOf(document.activeElement);
    if (event.key === "ArrowDown") {
      event.preventDefault();
      items[(index + 1) % items.length].focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      items[(index - 1 + items.length) % items.length].focus();
    } else if (event.key === "Escape" || event.key === "Tab") {
      closeMenus();
      btn.focus();
    }
  });
}

document.addEventListener("click", (event) => {
  if (!event.target.closest(".menu") && !event.target.closest(".tb")) closeMenus();
});

/* ------------------------------------------------------------------ */
/* flags / badges                                                      */
/* ------------------------------------------------------------------ */

function applyFlags(flags) {
  if (!flags) return;
  view.flags = Object.assign({}, view.flags, flags);
  const f = view.flags;
  $("#mi-terminal").setAttribute("aria-checked", f.terminal_chat ? "true" : "false");
  $("#mi-dev").setAttribute("aria-checked", f.dev_mode ? "true" : "false");
  $("#mi-detector").setAttribute("aria-checked", f.person_detector ? "true" : "false");
  $("#mi-video-auto").setAttribute("aria-checked", f.video_auto ? "true" : "false");
  for (const modeBtn of $$("[data-mode]", $("#menu-detector"))) {
    modeBtn.setAttribute("aria-checked", modeBtn.dataset.mode === f.person_mode ? "true" : "false");
  }
  const barge = $("#btn-barge");
  barge.setAttribute("aria-pressed", f.barge_mode ? "true" : "false");
  barge.textContent = "Barge: " + (f.barge_mode ? "On" : "Off");
  if (f.wake_word) {
    $("#btn-listen").title = "Turn the microphone listener on or off on the "
      + `computer that runs Sepian (wake word: ${f.wake_word}). It listens `
      + "with that computer's microphone, not this device's.";
  }
}

function applyPending(pending) {
  const btn = $("#btn-pending");
  btn.textContent = pending.label || "Pending: 0";
  btn.dataset.count = (pending.awaiting > 0) ? "alert" : "none";
}

/* ------------------------------------------------------------------ */
/* dialogs                                                             */
/* ------------------------------------------------------------------ */

function showDialog(id) {
  const dlg = $("#" + id);
  if (!dlg) return;
  if (!dlg.open) dlg.showModal();
}

function closeDialog(id) {
  const dlg = $("#" + id);
  if (dlg && dlg.open) dlg.close();
}

/* ---- approvals ---- */

function approvalText(a) {
  if (a.kind === "shell") return "Sepian wants to run a shell command.";
  const map = {
    propose_edit: "Sepian wants to edit a file. Review the diff.",
    propose_new_file: "Sepian wants to create a NEW file. Review the contents.",
    approve_edit: "Final approval: apply this edit?",
    run_test: "Sepian wants to run a test command.",
    snapshot_restore: "Sepian wants to restore files from a snapshot.",
  };
  return map[a.kind] || `Sepian dev approval: ${a.kind}`;
}

function approvalMeta(a) {
  const parts = [];
  if (a.kind === "shell") {
    parts.push(`cwd: ${a.cwd || "(default)"}`);
    parts.push(`timeout: ${a.timeout}s`);
    if (a.reason) parts.push(`reason: ${a.reason}`);
  } else {
    if (a.path) parts.push(`file: ${a.path}`);
    if (a.edit_id) parts.push(`id: ${a.edit_id}`);
    if (a.rationale) parts.push(`reason: ${a.rationale}`);
    if (a.kind === "run_test") {
      if (a.cwd) parts.push(`cwd: ${a.cwd}`);
      parts.push(`timeout: ${a.timeout}s`);
    }
    if (a.snapshot) parts.push(`snapshot: ${a.snapshot}`);
    if (a.files && a.files.length) parts.push(`files: ${a.files.slice(0, 6).join(", ")}`);
  }
  return parts.join("   |   ");
}

function paintCode(node, text) {
  node.textContent = "";
  const lines = String(text || "").split("\n");
  for (const line of lines) {
    const cls = (line.startsWith("+") && !line.startsWith("+++")) ? "add"
      : (line.startsWith("-") && !line.startsWith("---")) ? "rem" : "";
    node.append(el("span", { class: cls, text: line + "\n" }));
  }
}

function showApproval(a) {
  if (!a) return;
  view.approvals.set(a.id, a);
  view.currentApproval = a;
  $("#approval-h").textContent = "Approval needed";
  $("#approval-kind").textContent = approvalText(a);
  $("#approval-meta").textContent = approvalMeta(a);
  paintCode($("#approval-body"), a.kind === "shell" ? a.cmd : (a.body || "(no diff)"));
  const sticky = $("#approval-sticky");
  if (a.kind === "shell" && a.sticky_enabled) {
    sticky.hidden = false;
    sticky.textContent = `Approve + sticky (${a.sticky_seconds}s)`;
  } else {
    sticky.hidden = true;
  }
  $("#approval-note").textContent = a.warn_running_script
    ? "⚠ This edit will modify the running Sepian script. Restart Sepian after applying."
    : (a.kind === "shell" && !a.sticky_enabled
      ? "Sticky approvals are disabled in this installation; this approves one run."
      : "Approvals never expire. Approve or deny whenever you are ready.");
  showDialog("dlg-approval");
}

function decideApproval(decision) {
  const a = view.currentApproval;
  if (!a) return;
  api("/api/approvals", { method: "POST", body: { id: a.id, decision } })
    .then(() => {
      view.approvals.delete(a.id);
      view.currentApproval = null;
      closeDialog("dlg-approval");
      toast(`Decision sent: ${decision}`);
    })
    .catch((e) => toast(`Could not send decision: ${e.message}`, true));
}

$("#approval-approve").addEventListener("click", () => decideApproval("approve"));
$("#approval-sticky").addEventListener("click", () => decideApproval("sticky"));
$("#approval-deny").addEventListener("click", () => decideApproval("deny"));
$("#dlg-approval").addEventListener("close", () => { view.currentApproval = null; });

/* ---- pending approvals ---- */

function renderPending(pending) {
  const dev = $("#pending-dev");
  const shell = $("#pending-shell");
  dev.textContent = "";
  shell.textContent = "";

  if (pending.waiting && pending.waiting.length) {
    const box = el("div", { class: "pending-item" },
      el("header", {}, el("strong", { text: "Awaiting your decision now" })));
    for (const a of pending.waiting) {
      const row = el("div", { class: "row" },
        el("span", { text: approvalText(a) }),
        el("button", {
          class: "btn small primary", type: "button", text: "Open",
          onclick: () => { closeDialog("dlg-pending"); showApproval(a); },
        }));
      box.append(row);
    }
    dev.append(box);
  }

  if (!pending.dev || !pending.dev.length) {
    dev.append(el("p", { class: "hint", text: "(no pending propose_edit items)" }));
  } else {
    for (const entry of pending.dev) {
      const item = el("article", { class: "pending-item" },
        el("header", {},
          el("span", { class: "id", text: `id: ${entry.edit_id || "?"}` }),
          el("span", { text: entry.path || "?" }),
          el("span", { class: "hint", text: `${entry.diff_lines || 0} diff lines` })),
        el("p", { class: "hint", text: entry.rationale || "(no rationale given)" }),
        el("div", { class: "row" },
          el("button", {
            class: "btn small primary", type: "button", text: "Approve and apply",
            onclick: () => decideDev(entry.edit_id, "approve"),
          }),
          el("button", {
            class: "btn small danger", type: "button", text: "Reject",
            onclick: () => decideDev(entry.edit_id, "reject"),
          })));
      if (entry.diff) {
        const pre = el("pre", { class: "code" });
        paintCode(pre, entry.diff);
        item.append(pre);
      }
      dev.append(item);
    }
  }

  const keys = Object.keys(pending.shell || {});
  if (!keys.length) {
    shell.append(el("p", { class: "hint", text: "(no active sticky shell approvals)" }));
  } else {
    for (const key of keys) {
      shell.append(el("div", { class: "pending-item" },
        el("header", {}, el("span", { class: "id", text: key }),
          el("span", { class: "hint", text: `${Math.round(pending.shell[key])}s left` }))));
    }
    shell.append(el("button", {
      class: "btn small danger", type: "button", text: "Revoke all sticky approvals",
      onclick: () => api("/api/pending/shell", { method: "POST", body: { action: "clear" } })
        .then(() => loadPending()).catch((e) => toast(e.message, true)),
    }));
  }
}

function decideDev(editId, decision) {
  api("/api/pending/dev", { method: "POST", body: { edit_id: editId, decision } })
    .then((res) => {
      if (res && res.ok === false) toast(res.error || "failed", true);
      else toast(`${editId}: ${decision}`);
      loadPending();
    })
    .catch((e) => toast(e.message, true));
}

function loadPending() {
  return api("/api/pending")
    .then((data) => renderPending(data.pending || {}))
    .catch((e) => toast(`Could not load pending approvals: ${e.message}`, true));
}

$("#btn-pending").addEventListener("click", () => {
  const pendingOpen = Array.from(view.approvals.values());
  if (pendingOpen.length) showApproval(pendingOpen[pendingOpen.length - 1]);
  else { loadPending(); showDialog("dlg-pending"); }
});
$("#pending-close").addEventListener("click", () => closeDialog("dlg-pending"));

/* ---- settings ---- */

function controlFor(key, value, defaults, selects) {
  const id = "cfg-" + key;
  const def = defaults ? defaults[key] : value;
  const isBool = typeof def === "boolean";
  const isNumber = typeof def === "number";
  const isList = Array.isArray(value) || Array.isArray(def);

  if (selects && selects[key]) {
    const select = el("select", { id, name: key });
    for (const option of selects[key]) {
      const o = el("option", { value: option, text: option });
      if (String(value) === option) o.selected = true;
      select.append(o);
    }
    return select;
  }
  if (isBool) {
    const box = el("input", { type: "checkbox", id, name: key });
    box.checked = !!value;
    return el("label", { class: "check", for: id }, box, " enabled");
  }
  if (isList) {
    const area = el("textarea", { id, name: key, rows: "3" });
    area.value = Array.isArray(value) ? value.join("\n") : String(value || "");
    return area;
  }
  if (isNumber) {
    const step = Number.isInteger(def) ? "1" : "0.01";
    const input = el("input", { type: "number", id, name: key, step });
    input.value = value === undefined || value === null ? "" : value;
    return input;
  }
  const input = el("input", {
    type: "text", id, name: key,
    value: value === undefined || value === null ? "" : String(value),
  });
  return input;
}

function buildSettings(settings) {
  view.settings = settings;
  const box = $("#settings-fields");
  box.textContent = "";
  for (const group of settings.groups || []) {
    const fieldset = el("fieldset", {}, el("legend", { text: group.title }));
    if (group.help) fieldset.append(el("p", { class: "hint", text: group.help }));
    for (const key of group.keys) {
      const value = settings.config[key];
      fieldset.append(el("div", { class: "setting-row" },
        el("label", { for: "cfg-" + key, text: key.replace(/_/g, " ") }),
        controlFor(key, value, settings.defaults, settings.selects)));
    }
    box.append(fieldset);
  }
}

function collectSettings() {
  const out = {};
  for (const node of $$("#settings-fields [name]")) {
    const key = node.name;
    if (node.type === "checkbox") out[key] = node.checked;
    else if (node.tagName === "TEXTAREA") out[key] = node.value.split("\n").map((s) => s.trim()).filter(Boolean);
    else out[key] = node.value;
  }
  return out;
}

function openSettings() {
  api("/api/settings")
    .then((data) => { buildSettings(data.settings || {}); showDialog("dlg-settings"); })
    .catch((e) => toast(`Could not load settings: ${e.message}`, true));
}

$("#settings-save").addEventListener("click", () => {
  api("/api/settings", { method: "POST", body: { config: collectSettings() } })
    .then((res) => {
      if (res.ok === false) { toast(res.error || "Settings rejected", true); return; }
      closeDialog("dlg-settings");
      toast("Settings saved.");
      if (res.settings) buildSettings(res.settings);
    })
    .catch((e) => toast(`Save failed: ${e.message}`, true));
});

/* ---- setup wizard ---- */

function fillSetup(setup) {
  $("#setup-url").value = setup.url || "";
  $("#setup-type").value = setup.server_type || "ollama";
  const mic = $("#setup-mic");
  mic.textContent = "";
  const devices = setup.mic_devices && setup.mic_devices.length ? setup.mic_devices : ["default"];
  for (const name of devices) {
    const option = el("option", { value: name, text: name });
    if (name === setup.mic) option.selected = true;
    mic.append(option);
  }
  $("#setup-reason").textContent = setup.reason
    ? `Sepian couldn't reach the LLM server. Reason: ${setup.reason}`
    : "Sepian couldn't reach the LLM server.";
}

$("#setup-test").addEventListener("click", () => {
  const box = $("#setup-result");
  box.textContent = "Testing…";
  api("/api/setup/test", {
    method: "POST",
    body: { url: $("#setup-url").value.trim(), type: $("#setup-type").value },
  }).then((res) => {
    box.textContent = res.ok ? `OK — ${res.message}` : `Failed — ${res.message}`;
  }).catch((e) => { box.textContent = `Failed — ${e.message}`; });
});

$("#setup-scan").addEventListener("click", () => {
  const box = $("#setup-result");
  box.textContent = "Scanning the local network…";
  api("/api/setup/scan", { method: "POST" })
    .then((res) => {
      box.textContent = res.message || "Scan finished.";
      if (res.found && res.found.length) $("#setup-url").value = res.found[0];
    })
    .catch((e) => { box.textContent = `Scan failed — ${e.message}`; });
});

$("#setup-test-mic").addEventListener("click", () => action("test_mic"));

$("#setup-save").addEventListener("click", () => {
  api("/api/setup/save", {
    method: "POST",
    body: {
      url: $("#setup-url").value.trim(),
      type: $("#setup-type").value,
      mic: $("#setup-mic").value,
    },
  }).then(() => { closeDialog("dlg-setup"); toast("Setup saved."); })
    .catch((e) => toast(e.message, true));
});

$("#setup-skip").addEventListener("click", () => {
  api("/api/setup/skip", { method: "POST" })
    .then(() => closeDialog("dlg-setup"))
    .catch((e) => toast(e.message, true));
});

$("#setup-open-settings").addEventListener("click", () => {
  closeDialog("dlg-setup");
  openSettings();
});

/* ---- boundary ---- */

function applyBoundary(boundary) {
  if (!boundary) return;
  $("#boundary-text").textContent = boundary.text || "";
  if (boundary.flags) applyFlags(boundary.flags);
}

$("#boundary-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const name = $("#boundary-name").value.trim();
  if (!name) return;
  action("whoami", { name }).then(() => {
    $("#boundary-name").value = "";
    api("/api/boundary").then((data) => applyBoundary(data.boundary));
  });
});

$("#boundary-pardon").addEventListener("click", () => {
  action("pardon").then(() => api("/api/boundary").then((data) => applyBoundary(data.boundary)));
});

$("#boundary-close").addEventListener("click", () => closeDialog("dlg-boundary"));

/* ---- contacts / confirm ---- */

function showContacts(payload) {
  view.contactsReq = payload.req;
  const select = $("#contacts-select");
  select.textContent = "";
  const list = payload.contacts || [];
  for (const contact of list) {
    select.append(el("option", { value: contact.name, text: contact.name }));
  }
  $("#contacts-empty").hidden = list.length > 0;
  showDialog("dlg-contacts");
  if (list.length) select.focus();
}

$("#contacts-call").addEventListener("click", () => {
  const index = $("#contacts-select").selectedIndex;
  closeDialog("dlg-contacts");
  if (index < 0) return;
  api("/api/contacts", { method: "POST", body: { req: view.contactsReq, index } })
    .then((res) => { if (res.ok === false) toast(res.error || "pick failed", true); })
    .catch((e) => toast(e.message, true));
});

$("#contacts-cancel").addEventListener("click", () => {
  const req = view.contactsReq;
  closeDialog("dlg-contacts");
  if (req) api("/api/contacts", { method: "POST", body: { req, index: -1 } }).catch(() => {});
});

$("#dlg-contacts").addEventListener("close", () => {
  const req = view.contactsReq;
  view.contactsReq = null;
  if (req) api("/api/contacts", { method: "POST", body: { req, index: -1 } }).catch(() => {});
});

function showConfirmCall(payload) {
  view.confirmReq = payload.req;
  $("#confirm-text").textContent =
    `Video call ${payload.name || "this contact"} now? Camera and microphone will turn on.`;
  showDialog("dlg-confirm");
}

$("#confirm-go").addEventListener("click", () => {
  const req = view.confirmReq;
  view.confirmReq = null;
  closeDialog("dlg-confirm");
  if (req) api("/api/confirm-call", { method: "POST", body: { req, ok: true } }).catch(() => {});
});

$("#confirm-cancel").addEventListener("click", () => {
  const req = view.confirmReq;
  view.confirmReq = null;
  closeDialog("dlg-confirm");
  if (req) api("/api/confirm-call", { method: "POST", body: { req, ok: false } }).catch(() => {});
});

/* ---- terminal ---- */

function termOpen(cmd) {
  $("#term-cmd").textContent = cmd || "terminal";
  $("#term-out").textContent = "";
  $("#terminal-panel").hidden = false;
  $("#term-in").focus();
}

function termAppend(text) {
  if (text === undefined || text === null) return;
  const out = $("#term-out");
  const atBottom = out.scrollHeight - out.scrollTop - out.clientHeight < 60;
  out.textContent += text;
  if (atBottom) out.scrollTop = out.scrollHeight;
}

function termClose(silent) {
  if (!silent) api("/api/terminal/stop", { method: "POST" }).catch(() => {});
  $("#terminal-panel").hidden = true;
}

$("#term-close").addEventListener("click", () => termClose(false));

$("#term-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const input = $("#term-in");
  const text = input.value;
  input.value = "";
  api("/api/terminal/input", { method: "POST", body: { data: text + "\r" } })
    .catch((e) => toast(e.message, true));
});

$("#term-in").addEventListener("keydown", (event) => {
  if (event.key === "c" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    api("/api/terminal/input", { method: "POST", body: { data: "\u0003" } }).catch(() => {});
  }
});

/* ------------------------------------------------------------------ */
/* composer                                                            */
/* ------------------------------------------------------------------ */

const composer = $("#composer");
const messageBox = $("#msg");

composer.addEventListener("submit", (event) => {
  event.preventDefault();
  const text = messageBox.value;
  if (!text.trim()) return;
  messageBox.value = "";
  api("/api/send", { method: "POST", body: { text } })
    .catch((e) => { messageBox.value = text; toast(`Send failed: ${e.message}`, true); });
  messageBox.focus();
});

messageBox.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    composer.requestSubmit();
  }
});

$("#btn-stop").addEventListener("click", () => action("interrupt"));
$("#btn-listen").addEventListener("click", () => {
  action("listen");
  toast("Listening on the computer that runs Sepian — its microphone, not "
        + "this device's. Press Talk to speak from here.");
});
$("#btn-barge").addEventListener("click", () => action("barge"));

/* attachments */
$("#btn-attach").addEventListener("click", () => $("#file-input").click());

$("#file-input").addEventListener("change", async (event) => {
  for (const file of Array.from(event.target.files || [])) {
    try {
      await api("/api/attach?name=" + encodeURIComponent(file.name), {
        method: "POST",
        body: file,
        headers: { "Content-Type": "application/octet-stream" },
      });
    } catch (e) {
      toast(`${file.name}: ${e.message}`, true);
    }
  }
  event.target.value = "";
});

messageBox.addEventListener("paste", async (event) => {
  const items = Array.from((event.clipboardData && event.clipboardData.items) || []);
  const image = items.find((i) => i.type.startsWith("image/"));
  if (!image) return;
  event.preventDefault();
  const blob = image.getAsFile();
  const buffer = await blob.arrayBuffer();
  let binary = "";
  const bytes = new Uint8Array(buffer);
  for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i]);
  api("/api/paste-image", { method: "POST", body: { data: btoa(binary) } })
    .catch((e) => toast(e.message, true));
});

async function clipboardImage() {
  if (!navigator.clipboard || !navigator.clipboard.read) return false;
  try {
    const items = await navigator.clipboard.read();
    for (const item of items) {
      const type = item.types.find((t) => t.startsWith("image/"));
      if (!type) continue;
      const blob = await item.getType(type);
      const buffer = await blob.arrayBuffer();
      let binary = "";
      const bytes = new Uint8Array(buffer);
      for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i]);
      await api("/api/paste-image", { method: "POST", body: { data: btoa(binary) } });
      return true;
    }
  } catch (e) { /* permission denied is fine */ }
  return false;
}

$("#attach-clear").addEventListener("click", () => api("/api/attach/clear", { method: "POST" }));

function applyAttachments(items) {
  const list = $("#attach-list");
  list.textContent = "";
  for (const item of items || []) {
    const label = item.kind === "image"
      ? item.name
      : `${item.name} (${(item.size / 1024).toFixed(1)} KB)${item.truncated ? " — truncated" : ""}`;
    list.append(el("li", { text: label }));
  }
  $("#attachments").hidden = !(items && items.length);
}

/* ------------------------------------------------------------------ */
/* prefs                                                               */
/* ------------------------------------------------------------------ */

function applyPrefs() {
  document.body.classList.toggle("large-text", $("#opt-large").checked);
  document.body.classList.toggle("high-contrast", $("#opt-contrast").checked);
  document.body.classList.toggle("no-motion", !$("#opt-motion").checked);
  try {
    localStorage.setItem("sepian-prefs", JSON.stringify({
      speak: $("#opt-speak").checked,
      large: $("#opt-large").checked,
      contrast: $("#opt-contrast").checked,
      motion: $("#opt-motion").checked,
    }));
  } catch (e) { /* private mode */ }
}

function loadPrefs() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem("sepian-prefs") || "{}"); } catch (e) { saved = {}; }
  /* On by default: the host's own voice clip plays on whatever device holds
     the page, which is the point of the web UI. An explicit untick mutes. */
  $("#opt-speak").checked = saved.speak !== false;
  if (saved.large) $("#opt-large").checked = true;
  if (saved.contrast) $("#opt-contrast").checked = true;
  if (saved.motion === false) $("#opt-motion").checked = false;
  applyPrefs();
}

for (const id of ["opt-speak", "opt-large", "opt-contrast", "opt-motion"]) {
  $("#" + id).addEventListener("change", applyPrefs);
}

/* ------------------------------------------------------------------ */
/* fullscreen head                                                     */
/* ------------------------------------------------------------------ */

const fullBtn = $("#btn-full");

/* The body class is the source of truth: it works on browsers that refuse
   element fullscreen (iOS Safari), where the head still fills the tab. */
function setHeadFull(on) {
  document.body.classList.toggle("head-full", on);
  fullBtn.setAttribute("aria-pressed", on ? "true" : "false");
  fullBtn.textContent = on ? "Exit fullscreen" : "Fullscreen";
  try {
    if (on && document.documentElement.requestFullscreen) {
      const started = document.documentElement.requestFullscreen();
      if (started && typeof started.catch === "function") started.catch(() => {});
    } else if (!on && document.fullscreenElement && document.exitFullscreen) {
      const done = document.exitFullscreen();
      if (done && typeof done.catch === "function") done.catch(() => {});
    }
  } catch (e) { /* the page-level mode still fills the screen */ }
}

fullBtn.addEventListener("click", () => {
  const on = !document.body.classList.contains("head-full");
  setHeadFull(on);
  if (on) {
    toast("Fullscreen head. Talk records from this device; Computer mic is "
          + "the computer's own microphone.");
  }
});

/* Leaving fullscreen with the browser's own key (Esc, F11) mirrors here. */
document.addEventListener("fullscreenchange", () => {
  if (!document.fullscreenElement && document.body.classList.contains("head-full")) {
    setHeadFull(false);
  }
});

/* ------------------------------------------------------------------ */
/* voice input from this device                                        */
/* ------------------------------------------------------------------ */

const talkBtn = $("#btn-talk");

function setRecUI(state, text) {
  view.recording = state === "recording";
  talkBtn.setAttribute("aria-pressed", view.recording ? "true" : "false");
  talkBtn.classList.toggle("recording", view.recording);
  talkBtn.textContent = state === "recording" ? "Stop and send"
    : state === "busy" ? "Transcribing…" : "Talk";
  talkBtn.disabled = state === "busy";
  $("#rec-status").textContent = text || "";
}

/* The server log is the only place a phone-side failure is visible to
   whoever can fix it, so short diagnostics go there too. */
function report(msg) {
  try {
    api("/api/clientlog", { method: "POST", quiet: true,
                            body: { msg: String(msg).slice(0, 300) } })
      .catch(() => {});
  } catch (e) { /* diagnostics must never break the page */ }
}

/* Why the microphone cannot be used here, or null when it can. Each reason
   is different to fix, so they are not lumped into one message. */
function micProblem() {
  if (!window.isSecureContext) {
    return "The microphone needs a trusted page: this one is not a secure "
      + "context, so the browser hides it. Accept the certificate warning "
      + "(Advanced → Proceed) or install the certificate on this device.";
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    return "This browser exposes no microphone API on this page. Open the "
      + "https address printed by sepian_web.py.";
  }
  if (typeof window.MediaRecorder === "undefined") {
    return "This browser cannot record audio (MediaRecorder is missing). "
      + "Chrome or Edge on the same https address works.";
  }
  return null;
}

async function startRecording() {
  const blocked = micProblem();
  if (blocked) {
    setRecUI("idle", blocked);
    report(`talk unavailable: ${blocked}`);
    toast(blocked, true);
    return;
  }
  if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  setRecUI("busy", "Asking for the microphone…");
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    });
    view.recChunks = [];
    view.recStream = stream;
    const types = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus"];
    const mime = types.find((t) => MediaRecorder.isTypeSupported(t)) || "";
    const recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    view.recorder = recorder;
    recorder.ondataavailable = (event) => {
      if (event.data && event.data.size) view.recChunks.push(event.data);
    };
    recorder.onstop = () => finishRecording(recorder.mimeType || "audio/webm");
    recorder.start();
    setRecUI("recording", "Recording — press Talk again to send.");
    report(`talk: recording started (${mime || "browser default"})`);
    view.recTimer = setTimeout(stopRecording, 60000);
  } catch (e) {
    view.recording = false;
    const why = e.name === "NotAllowedError"
      ? "Microphone permission was denied for this site. Allow it in the "
        + "browser's site settings, then press Talk again."
      : e.name === "NotFoundError"
      ? "This device reports no microphone."
      : `Microphone unavailable: ${e.message}`;
    setRecUI("idle", why);
    report(`talk failed: ${e.name}: ${e.message}`);
    toast(why, true);
  }
}

function stopRecording() {
  clearTimeout(view.recTimer);
  const recorder = view.recorder;
  if (recorder && recorder.state !== "inactive") recorder.stop();
}

function cancelRecording() {
  clearTimeout(view.recTimer);
  const recorder = view.recorder;
  view.recDiscard = true;
  if (recorder && recorder.state !== "inactive") recorder.stop();
  else setRecUI("idle", "");
}

function finishRecording(mime) {
  const stream = view.recStream;
  if (stream) stream.getTracks().forEach((track) => track.stop());
  view.recStream = null;
  view.recorder = null;
  const chunks = view.recChunks || [];
  view.recChunks = [];
  const discard = view.recDiscard;
  view.recDiscard = false;
  if (discard) {
    setRecUI("idle", "");
    toast("Recording cancelled.");
    return;
  }
  const blob = new Blob(chunks, { type: mime });
  if (blob.size < 2000) {
    setRecUI("idle", "");
    toast("That recording was too short — hold on a little longer.", true);
    return;
  }
  setRecUI("busy", "Transcribing…");
  report(`talk: sending ${blob.size} bytes as ${mime}`);
  api("/api/voice", {
    method: "POST",
    body: blob,
    headers: { "Content-Type": mime },
  }).then((res) => {
    if (res && res.ok === false) toast(res.error || "Could not transcribe that.", true);
    else if (res && res.text) toast(`Heard: “${res.text}”`);
  }).catch((e) => {
    toast(`Transcription failed: ${e.message}`, true);
  }).finally(() => setRecUI("idle", ""));
}

talkBtn.addEventListener("click", () => {
  if (view.recording) stopRecording();
  else startRecording();
});
view.recording = false;

/* ------------------------------------------------------------------ */
/* keyboard                                                            */
/* ------------------------------------------------------------------ */

document.addEventListener("keydown", (event) => {
  const anyDialog = $$("dialog[open]").length > 0;
  if (event.key === "Escape" && !anyDialog) {
    /* Esc leaves the fullscreen head first; a second press interrupts. */
    if (document.body.classList.contains("head-full")) {
      setHeadFull(false);
      return;
    }
    if (view.recording) cancelRecording();
    stopHostAudio();
    action("interrupt");
  }
  if (event.key === " " && event.ctrlKey && event.shiftKey) {
    event.preventDefault();
    if (!view.pttHeld) { view.pttHeld = true; action("ptt_down"); }
  }
});

document.addEventListener("keyup", (event) => {
  if (event.key === " " && (event.ctrlKey || event.shiftKey) && view.pttHeld) {
    view.pttHeld = false;
    action("ptt_up");
  }
});

/* ------------------------------------------------------------------ */
/* events                                                              */
/* ------------------------------------------------------------------ */

function handle(event) {
  switch (event.type) {
    case "state":
      mergeState(event.state);
      if (event.settings) buildSettings(event.settings);
      for (const approval of event.state.approvals || []) showApproval(approval);
      break;
    case "chat":
      upsertItem(event.item);
      break;
    case "stream":
      appendStream(event.id, event.text);
      break;
    case "clear":
      view.items.clear();
      $("#messages").textContent = "";
      break;
    case "status":
      view.lastStatus = event.text || "";
      $("#status").textContent = "Status: " + view.lastStatus;
      $("#status").dataset.state = view.lastStatus;
      break;
    case "head":
      applyHead(event.head);
      break;
    case "face":
      /* Re-scanned art: forget the old frame counter so a changed
         animation folder restarts from its first frame. */
      view.animKey = null;
      view.animIdx = 0;
      setFace(event.face);
      if (view.lastHead) applyHead(view.lastHead);
      break;
    case "mood":
      for (const key of ["stability", "valence", "arousal", "curiosity", "trust"]) {
        const value = Number((event.mood || {})[key] || 0);
        const bar = $("#mood-" + key);
        if (bar) bar.value = value;
        const out = $("#mood-" + key + "-v");
        if (out) out.value = value.toFixed(2);
      }
      break;
    case "flags":
      applyFlags(event.flags);
      break;
    case "pending":
      applyPending(event);
      break;
    case "pending_dialog":
      renderPending(event.pending || {});
      showDialog("dlg-pending");
      break;
    case "approval":
      showApproval(event.approval);
      break;
    case "approval_done":
      view.approvals.delete(event.id);
      if (view.currentApproval && view.currentApproval.id === event.id) {
        view.currentApproval = null;
        closeDialog("dlg-approval");
      }
      break;
    case "attachments":
      applyAttachments(event.attachments);
      break;
    case "speak":
      if (event.url) playHostAudio(event.url);
      else speak(event.text);
      break;
    case "toast":
      toast(event.text, !!event.error);
      break;
    case "turn":
      view.turn = event.turn;
      if (event.turn && event.turn.active) {
        setConn("A turn is running — Menu → Reset stuck turn if it hangs", "closed");
      }
      break;
    case "open_settings":
      buildSettings(event.settings || {});
      showDialog("dlg-settings");
      break;
    case "settings_saved":
      if (event.settings) buildSettings(event.settings);
      break;
    case "setup":
      if (event.open) { fillSetup(event); showDialog("dlg-setup"); }
      else closeDialog("dlg-setup");
      break;
    case "boundary":
      applyBoundary(event.boundary);
      showDialog("dlg-boundary");
      break;
    case "contacts":
      showContacts(event);
      break;
    case "confirm_call":
      showConfirmCall(event);
      break;
    case "terminal":
      if (event.op === "start") termOpen(event.cmd);
      else if (event.op === "data") termAppend(event.data);
      else if (event.op === "exit") {
        termAppend(`\n[exited with code ${event.code}]\n`);
        toast(`Terminal session ended (code ${event.code}).`);
      }
      break;
    case "need_file":
      if (event.clipboard) clipboardImage().then((ok) => { if (!ok) $("#file-input").click(); });
      else $("#file-input").click();
      break;
    default:
      break;
  }
}

/* ------------------------------------------------------------------ */
/* socket                                                              */
/* ------------------------------------------------------------------ */

function setConn(text, state) {
  const node = $("#conn");
  node.textContent = text;
  node.dataset.state = state || "";
}

/* Some browsers and extensions block WebSockets to localhost (Edge with a
   strict policy is one). Rather than showing "Disconnected" forever, fall
   back to polling the same state endpoint so chat still works. */
let pollTimer = null;

function startPolling() {
  if (pollTimer) return;
  setConn("Live updates: polling (WebSocket unavailable)", "closed");
  pollTimer = setInterval(async () => {
    try {
      const data = await api("/api/state", { quiet: true });
      if (data && data.state) mergeState(data.state);
    } catch (e) { /* server may be restarting; keep trying */ }
  }, 2000);
}

function stopPolling() {
  if (!pollTimer) return;
  clearInterval(pollTimer);
  pollTimer = null;
}

function connect() {
  const scheme = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${scheme}//${location.host}/ws`);
  view.ws = ws;
  setConn("Connecting…", "");
  let opened = false;

  ws.addEventListener("open", () => {
    opened = true;
    view.retry = 0;
    stopPolling();
    setConn("Connected", "open");
  });
  ws.addEventListener("message", (event) => {
    let payload;
    try { payload = JSON.parse(event.data); } catch (e) { return; }
    try { handle(payload); } catch (e) { console.error("event failed", payload, e); }
  });
  ws.addEventListener("close", () => {
    if (!opened) {
      /* A socket that never opened is usually a missing/expired token:
         ask the server whether we are signed in, and show the sign-in
         form instead of retrying forever. */
      api("/api/state", { quiet: true }).catch((e) => {
        if (e.message === "unauthorized") location.replace("/login");
      });
    }
    const delay = Math.min(15000, 500 * 2 ** view.retry);
    view.retry += 1;
    setConn("Disconnected — retrying", "closed");
    if (view.retry >= 2) startPolling();
    setTimeout(connect, delay);
  });
  ws.addEventListener("error", () => setConn("Connection error", "closed"));
}

/* ------------------------------------------------------------------ */
/* wire actions from the menus                                         */
/* ------------------------------------------------------------------ */

for (const node of $$("[data-action]")) {
  node.addEventListener("click", () => {
    closeMenus();
    const name = node.dataset.action;
    action(name).then((res) => {
      /* Only the re-scan reports back anything worth surfacing ("no face
         art found" would otherwise be silent). */
      if (name === "reload_face" && res && res.message) toast(res.message);
    });
  });
}

for (const node of $$("[data-toggle]")) {
  node.addEventListener("click", () => {
    const name = node.dataset.toggle;
    const on = node.getAttribute("aria-checked") !== "true";
    node.setAttribute("aria-checked", on ? "true" : "false");
    closeMenus();
    action(name, { on });
  });
}

for (const node of $$("[data-mode]")) {
  node.addEventListener("click", () => {
    closeMenus();
    action("person_mode", { mode: node.dataset.mode });
  });
}

for (const node of $$("[data-open]")) {
  node.addEventListener("click", () => {
    closeMenus();
    if (node.dataset.open === "settings") openSettings();
  });
}

/* ---- dream journal ---- */

function updateDreamBadge(data) {
  const btn = $("#btn-dreams");
  if (!btn) return;
  const count = Number(data && data.pending) || 0;
  btn.textContent = `Dreams: ${count}`;
  btn.dataset.count = count ? "alert" : "none";
  btn.title = count
    ? `${count} ignored ambient turn${count === 1 ? "" : "s"} waiting to be dreamed.`
    : "No ignored ambient turns are waiting to be dreamed.";
}

function updateDreamResult(data) {
  const last = data && data.last_dream;
  const wrap = $("#dream-last-wrap");
  const text = $("#dream-last");
  if (wrap && text) {
    if (last && last.text) {
      text.textContent = last.text;
      wrap.hidden = false;
    } else {
      text.textContent = "";
      wrap.hidden = true;
    }
  }
  const error = data && data.dream_error;
  const errorNode = $("#dream-error");
  if (errorNode) {
    errorNode.textContent = error || "";
    errorNode.hidden = !error;
  }
  const button = $("#dream-now");
  if (button) {
    const count = Number(data && data.pending) || 0;
    button.disabled = !!(data && data.dreaming) || count === 0;
    button.textContent = data && data.dreaming ? "Dreaming…" : "Dream now";
  }
}

function renderDreamJournal(data, message) {
  view.dreamJournal = data || null;
  const count = Number(data && data.pending) || 0;
  $("#dream-pending").textContent = count
    ? `${count} ignored ambient turn${count === 1 ? "" : "s"} waiting to be dreamed.`
    : "No ignored ambient turns are waiting to be dreamed.";
  const days = Number(data && data.retention_days) || 0;
  $("#dream-retention").value = String(days);
  const detail = [];
  detail.push(days
    ? `Keeping journal days for ${days} day${days === 1 ? "" : "s"}. Older days are removed when you save or prune.`
    : "Keeping every journal day forever.");
  if (data && data.oldest) detail.push(`Oldest kept day: ${data.oldest}.`);
  if (data && data.enabled === false) detail.push("Journaling is currently disabled; these saved turns remain.");
  $("#dream-detail").textContent = detail.join(" ");
  if (message !== undefined) $("#dream-status").textContent = message;
  updateDreamResult(data);
  updateDreamBadge(data);
}

function openDreamJournal() {
  api("/api/dream_journal")
    .then((data) => {
      if (data && data.ok === false) {
        toast(data.error || "Could not load the dream journal", true);
        return;
      }
      renderDreamJournal(data, "");
      showDialog("dlg-dream-journal");
      const field = $("#dream-retention");
      if (field) field.focus();
    })
    .catch((e) => toast(`Could not load the dream journal: ${e.message}`, true));
}

function saveDreamJournal(event) {
  event.preventDefault();
  const raw = $("#dream-retention").value.trim();
  const days = Number(raw);
  if (!raw || !Number.isInteger(days) || days < 0 || days > 3650) {
    $("#dream-status").textContent = "Enter a whole number from 0 to 3650 days.";
    return;
  }
  $("#dream-status").textContent = "Saving…";
  api("/api/dream_journal", {
    method: "POST", body: { action: "save", retention_days: days },
  }).then((data) => {
    if (!data || data.ok === false) {
      $("#dream-status").textContent = (data && data.error) || "Retention was not saved.";
      return;
    }
    renderDreamJournal(data, data.message || "Retention saved.");
    toast(data.message || "Retention saved.");
  }).catch((e) => {
    $("#dream-status").textContent = `Save failed: ${e.message}`;
  });
}

function pruneDreamJournal() {
  $("#dream-status").textContent = "Pruning…";
  api("/api/dream_journal", { method: "POST", body: { action: "prune" } })
    .then((data) => {
      if (!data || data.ok === false) {
        $("#dream-status").textContent = (data && data.error) || "Prune failed.";
        return;
      }
      renderDreamJournal(data, data.message || "Prune finished.");
      toast(data.message || "Prune finished.");
    })
    .catch((e) => { $("#dream-status").textContent = `Prune failed: ${e.message}`; });
}

function scheduleDreamPoll() {
  clearTimeout(view.dreamPollTimer);
  view.dreamPollTimer = setTimeout(pollDreamJournal, 1500);
}

function dreamNow() {
  const button = $("#dream-now");
  if (button && button.disabled) return;
  $("#dream-status").textContent = "Dreaming…";
  api("/api/dream_journal", { method: "POST", body: { action: "dream" } })
    .then((data) => {
      if (!data || data.ok === false) {
        $("#dream-status").textContent = (data && data.error) || "Could not start a dream.";
        updateDreamResult(data || {});
        return;
      }
      renderDreamJournal(data, data.message || "Dreaming…");
      scheduleDreamPoll();
    })
    .catch((e) => { $("#dream-status").textContent = `Could not start a dream: ${e.message}`; });
}

function pollDreamJournal() {
  if (document.hidden) return;
  api("/api/dream_journal", { quiet: true })
    .then((data) => {
      if (!data) return;
      view.dreamJournal = data;
      updateDreamBadge(data);
      const dlg = $("#dlg-dream-journal");
      if (dlg && dlg.open) {
        const count = Number(data.pending) || 0;
        $("#dream-pending").textContent = count
          ? `${count} ignored ambient turn${count === 1 ? "" : "s"} waiting to be dreamed.`
          : "No ignored ambient turns are waiting to be dreamed.";
        updateDreamResult(data);
        const status = $("#dream-status");
        if (data.dreaming) status.textContent = "Dreaming…";
        else if (status.textContent === "Dreaming…") {
          status.textContent = data.dream_error || "Dream ready.";
        }
      }
      if (data.dreaming) scheduleDreamPoll();
    })
    .catch(() => { /* server restarting; the next poll will retry */ });
}

$("#btn-dreams").addEventListener("click", openDreamJournal);
$("#dream-form").addEventListener("submit", saveDreamJournal);
$("#dream-now").addEventListener("click", dreamNow);
$("#dream-prune").addEventListener("click", pruneDreamJournal);
$("#dream-close").addEventListener("click", () => closeDialog("dlg-dream-journal"));

/* ------------------------------------------------------------------ */
/* boot                                                                */
/* ------------------------------------------------------------------ */

loadPrefs();
pollDreamJournal();
setInterval(pollDreamJournal, 30000);
api("/api/state")
  .then((data) => {
    applyFlags(data.state.flags);
    renderTranscript(data.state.transcript);
    applyHead(data.state.head);
    if (data.state.pending) applyPending(data.state.pending);
    if (data.settings) buildSettings(data.settings);
    setConn("Connected", "open");
  })
  .catch((e) => {
    if (e.message === "unauthorized") {
      location.replace("/login");          // sign-in form on the server
      return;
    }
    toast(`Could not load state: ${e.message}`, true);
  });

connect();
