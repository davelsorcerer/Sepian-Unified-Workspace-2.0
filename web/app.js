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
  baseUrl: "",          // current resting body frame
  baseTurn: 0,          // chat turn counter for base swaps
  baseTurnPicked: 0,    // last turn whose base was picked
  basePreloaded: new Set(),
  teleportPreloaded: new Set(),
  teleportTimer: null,
  baseTimer: null,      // idle-only body swap timer
  lastHead: null,
  blinkOn: false,
  blinkStarted: false,
  animKey: null,
  animIdx: 0,
  animHold: false,
  faceRatio: 1380 / 752,
  cameraActive: false,
  cameraStarting: false,
  cameraClosing: false,
  responsibilities: null,
  respAutoShown: false,
  dreamJournal: null,
  dreamPollTimer: null,
};

/* Continuous microphone mode for the device viewing the page.
   The phone records one utterance at a time (a complete WebM/Ogg/MP4 clip),
   posts it to the same /api/voice path as Talk, and pauses while Sepian's
   reply audio is playing so the microphone does not hear the speaker. */
const phone = {
  active: false,
  stream: null,
  ctx: null,
  analyser: null,
  source: null,
  recorder: null,
  chunks: [],
  recording: false,
  discard: false,
  mime: "",
  speechSince: 0,
  silenceSince: 0,
  noiseFloor: 0.01,
  monitorTimer: null,
  maxTimer: null,
  queue: [],
  busy: false,
  hold: false,
  holdToken: 0,
  restartTimer: null,
};

const REDUCE_MOTION = !!(window.matchMedia
  && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

const TAG_CLASS = {
  ai: "ai", user: "user", system: "system",
  thinking: "thinking", internal: "internal", terminal: "terminal",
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

function formatWhen(ts) {
  const seconds = Number(ts);
  if (!Number.isFinite(seconds) || seconds <= 0) return "";
  const date = new Date(seconds * 1000);
  if (Number.isNaN(date.getTime())) return "";
  const opts = { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" };
  if (date.getFullYear() !== new Date().getFullYear()) opts.year = "numeric";
  return new Intl.DateTimeFormat(undefined, opts).format(date);
}

function timeNode(ts) {
  const seconds = Number(ts);
  const label = formatWhen(ts);
  if (!label) return null;
  const date = new Date(seconds * 1000);
  return el("time", {
    class: "msg-when",
    datetime: date.toISOString(),
    title: date.toLocaleString(),
    text: label,
  });
}

function buildItem(item) {
  const li = el("li", {
    class: "msg " + (TAG_CLASS[item.tag] || "system"),
    dataset: { id: String(item.id) },
  });
  const head = el("div", { class: "msg-head" },
    el("span", { class: "who", text: item.sender || "" }),
    timeNode(item.ts));
  const body = el("p", { class: "msg-body", text: item.text || "" });
  li.append(head, body);
  if (item.img) {
    const img = el("img", {
      class: "thumb" + (item.img_large ? " generated" : ""),
      src: item.img,
      alt: item.img_large ? "Image generated by Sepian" : "Image attached to this message",
    });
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
  const mood = h.anim ? (isBaseAnimHead(h)
    ? ` holding a ${h.anim} pose`
    : ` doing a ${h.anim} animation`)
    : h.mood ? ` with a ${h.mood} expression` : "";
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

/* A room switch plays the teleport frames once: A, B, A for one second
   each. The frames are full-canvas art, so this covers the stage while the
   new room settles in underneath. */
const TELEPORT_STEP_MS = 1000;

function playRoomTeleport() {
  const overlay = $("#face-teleport");
  if (view.teleportTimer) {
    clearTimeout(view.teleportTimer);
    view.teleportTimer = null;
  }
  if (overlay) {
    overlay.classList.remove("on");
    overlay.removeAttribute("src");
  }
  if (!overlay || REDUCE_MOTION ||
      document.body.classList.contains("no-motion")) return;
  const frames = (view.face && Array.isArray(view.face.teleport))
    ? view.face.teleport.filter(Boolean) : [];
  if (frames.length < 2) return;
  const sequence = [frames[0], frames[1], frames[0]];
  let index = 0;
  const show = () => {
    if (index >= sequence.length) {
      overlay.classList.remove("on");
      overlay.removeAttribute("src");
      view.teleportTimer = null;
      return;
    }
    overlay.src = sequence[index];
    overlay.classList.add("on");
    index += 1;
    view.teleportTimer = setTimeout(show, TELEPORT_STEP_MS);
  };
  show();
}

document.addEventListener("sepian:roomchange", playRoomTeleport);

function baseChoices() {
  const face = view.face;
  if (!face) return [];
  const choices = Array.isArray(face.base_variants)
    ? face.base_variants.filter(Boolean) : [];
  if (choices.length) return choices;
  return face.base && face.base.center ? [face.base.center] : [];
}

/* A base combo is a held body pose, not an overlay. While one is active,
   keep the random resting-body swaps from changing what is underneath it. */
function isBaseAnimHead(h) {
  const face = view.face;
  if (!h || !face || !h.anim) return false;
  const key = String(h.anim).toLowerCase();
  const frames = (face.anims || {})[key] || [];
  const baseAnims = Array.isArray(face.base_anims) ? face.base_anims : [];
  return frames.length > 0 && baseAnims.includes(key);
}

function activeBaseAnim() {
  return isBaseAnimHead(view.lastHead);
}

/* Pick a different resting body. A turn pick guarantees at least one
   change per turn; the idle timer adds occasional changes between turns. */
function pickBase() {
  if (activeBaseAnim()) return false;
  const choices = baseChoices();
  if (!choices.length) return false;
  let pool = choices;
  if (choices.length > 1 && view.baseUrl) {
    const different = choices.filter((url) => url !== view.baseUrl);
    if (different.length) pool = different;
  }
  const next = pool[Math.floor(Math.random() * pool.length)];
  if (!next) return false;
  view.baseUrl = next;
  if (view.lastHead) applyHead(view.lastHead);
  else setLayer("face-base", next);
  restartBaseSwap();
  return true;
}

function noteChatTurn(item) {
  if (!item) return;
  if (item.tag === "user") {
    view.baseTurn += 1;
    if (pickBase()) view.baseTurnPicked = view.baseTurn;
  } else if (item.tag === "ai") {
    if (view.baseTurn === 0) view.baseTurn = 1;
    if (view.baseTurnPicked !== view.baseTurn && pickBase()) {
      view.baseTurnPicked = view.baseTurn;
    }
  }
}

/* Every 30–60 seconds, while the face is idle and not speaking, change
   bodies. A turn pick restarts this timer, so changes do not double up. */
function scheduleBaseSwap() {
  if (view.baseTimer) return;
  view.baseTimer = setTimeout(() => {
    view.baseTimer = null;
    const h = view.lastHead;
    const state = String((h && h.state) || "").toUpperCase();
    if (view.face && h && !h.speaking && state === "IDLE" &&
        !document.hidden && !activeBaseAnim()) {
      pickBase();
    }
    scheduleBaseSwap();
  }, 30000 + Math.random() * 30000);
}

function restartBaseSwap() {
  if (view.baseTimer) {
    clearTimeout(view.baseTimer);
    view.baseTimer = null;
  }
  scheduleBaseSwap();
}

function setFace(face) {
  if (!face || !face.base || !face.base.center) return;
  view.face = face;
  const choices = baseChoices();
  for (const url of choices) {
    if (view.basePreloaded.has(url)) continue;
    view.basePreloaded.add(url);
    const preload = new Image();
    preload.src = url;
  }
  for (const url of (Array.isArray(face.teleport) ? face.teleport : [])) {
    if (!url || view.teleportPreloaded.has(url)) continue;
    view.teleportPreloaded.add(url);
    const preload = new Image();
    preload.src = url;
  }
  if (!view.baseUrl || !choices.includes(view.baseUrl)) {
    view.baseUrl = face.base.center;
  }
  /* A user item can arrive before the first state snapshot. Pick then,
     now that the body choices are known, instead of losing that turn. */
  if (view.baseTurn > view.baseTurnPicked && pickBase()) {
    view.baseTurnPicked = view.baseTurn;
  }
  const stack = $("#face-stack");
  if (stack) {
    const size = Array.isArray(face.size) ? face.size : [1380, 752];
    const width = Number(size[0]) || 1380;
    const height = Number(size[1]) || 752;
    stack.hidden = false;
    stack.style.setProperty("--face-w", String(width));
    stack.style.setProperty("--face-h", String(height));
    view.faceRatio = width / height;
  }
  setLayer("face-base", view.baseUrl || face.base.center);
  fitFullHead();
  scheduleBlink();
  scheduleBaseSwap();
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

/* Folder animations (sepianfacemood/wave) step one frame at a time. A
   combo folder swaps or overlays the base body; an ordinary folder is an
   overlay. A clip here plays once when that animation starts. */
const ANIM_SOUNDS = { laugh: "/static/audio/laugh-edge.mp3" };

setInterval(() => {
  if (!view.animKey || !view.face || !view.lastHead) return;
  const frames = (view.face.anims || {})[view.animKey] || [];
  if (frames.length < 2) return;
  if (view.animHold && view.animIdx >= frames.length - 1) return;
  view.animIdx = (view.animIdx + 1) % frames.length;
  applyHead(view.lastHead);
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

  /* A base combo (wave/shrug) replaces the body itself; a combo with a
     named base paints that base and treats its frames as overlays. A
     normal folder is an overlay. `still` hides the shared face, but a
     named-base still combo still needs its overlay frames. Keep the frame
     counter on the key so a new mood starts at frame one. */
  const key = String(h.anim || h.mood || "").toLowerCase();
  const frames = key ? (face.anims || {})[key] || [] : [];
  const baseAnims = Array.isArray(face.base_anims) ? face.base_anims : [];
  const isBaseAnim = frames.length > 0 && baseAnims.includes(key);
  /* A "still" base combo already contains the whole expression (for
     example, shocked with his hands over his mouth), so the shared face
     overlays would paint a second mouth or eyes on top of it. */
  const stillCombos = Array.isArray(face.combo_stills)
    ? face.combo_stills : [];
  const freezeFace = isBaseAnim && stillCombos.includes(key);
  /* Pointing poses move the face sideways. Shift the shared mouth layer by
     the combo's source-pixel offset so the viseme stays on that face. */
  const visemeOffsets = (face.combo_viseme_offsets &&
    typeof face.combo_viseme_offsets === "object")
    ? face.combo_viseme_offsets : {};
  const visemeOffset = isBaseAnim && !freezeFace
    ? visemeOffsets[key] : null;
  const visemeLayer = $("#face-viseme");
  if (visemeLayer) {
    if (Array.isArray(visemeOffset) && visemeOffset.length >= 2) {
      const size = Array.isArray(face.size) ? face.size : [1024, 1536];
      const width = Number(size[0]) || 1024;
      const height = Number(size[1]) || 1536;
      visemeLayer.style.transform =
        `translate(${100 * Number(visemeOffset[0]) / width}%, ` +
        `${100 * Number(visemeOffset[1]) / height}%)`;
    } else {
      visemeLayer.style.transform = "";
    }
  }
  const comboBases = (face.combo_bases && typeof face.combo_bases === "object")
    ? face.combo_bases : {};
  const comboBase = isBaseAnim ? (comboBases[key] || "") : "";
  let baseUrl = variant === "center"
    ? (view.baseUrl || face.base.center)
    : (face.base[variant] || view.baseUrl || face.base.center);
  if (frames.length) {
    if (view.animKey !== key) {
      if (view.animKey) stopAnimationAudio();
      view.animKey = key;
      view.animIdx = 0;
      if (ANIM_SOUNDS[key]) playAnimationAudio(ANIM_SOUNDS[key]);
    }
    view.animHold = (Array.isArray(face.combo_once)
      ? face.combo_once : []).includes(key);
    if (isBaseAnim) {
      baseUrl = comboBase || frames[view.animIdx % frames.length] || baseUrl;
    }
  } else {
    if (view.animKey) stopAnimationAudio();
    view.animKey = null;
    view.animHold = false;
    setLayer("face-anim", "");
  }
  setLayer("face-base", baseUrl);
  const headGaze = freezeFace ? "" : ((face.head || {})[gaze] || "");
  /* The far-zone turn frames already contain their own eyes and mouth, so
     they paint above the centered blink/viseme art on #face-head. Keeping
     them on #face-gaze would leave a second mouth on the turned face. */
  setLayer("face-gaze",
    (!freezeFace && !headGaze) ? ((face.gaze || {})[gaze] || "") : "");
  setLayer("face-head", headGaze);

  const speaking = !!h.speaking;
  const blinking = !freezeFace && !!view.blinkOn && !speaking;
  setLayer("face-blink", blinking ? face.blink : "");

  /* The resting portrait uses the dedicated closed mouth; a live viseme
     replaces it while speaking. Keep the live viseme separate so moods
     are still allowed to cover the resting mouth. */
  const visemes = face.visemes || {};
  const closedMouth = visemes.M || "";
  const liveViseme = !freezeFace && speaking && h.viseme
    ? (visemes[String(h.viseme).toUpperCase()] || "") : "";
  const visemeUrl = freezeFace
    ? "" : (liveViseme || (!speaking ? closedMouth : ""));
  setLayer("face-viseme", visemeUrl);

  /* Head-turn overlays while a blocking tool runs. */
  setLayer("face-turn",
    (h.tool_wait && !freezeFace) ? (face.turn || {})["1"] : "");

  const moodKey = String(h.mood || "").toLowerCase();
  const moodUrl = (face.moods || {})[moodKey];
  setLayer("face-mood",
    (moodUrl && !liveViseme && !isBaseAnim && !freezeFace) ? moodUrl : "");

  if (frames.length && (!isBaseAnim || comboBase) &&
      (!freezeFace || comboBase)) {
    setLayer("face-anim", frames[view.animIdx % frames.length]);
  } else {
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

/* Animation audio has its own player so a spoken reply cannot replace the
   laugh halfway through. If the browser blocks autoplay, retry on the next
   real user gesture while that animation is still active. */
let animationAudio = null;
let pendingAnimationSound = "";

function playAnimationAudio(url) {
  if (!url || !$("#opt-speak").checked) return;
  try {
    if (!animationAudio) {
      animationAudio = new Audio();
      animationAudio.preload = "auto";
    }
    animationAudio.pause();
    animationAudio.currentTime = 0;
    animationAudio.src = url;
    const started = animationAudio.play();
    if (started && typeof started.catch === "function") {
      started.catch(() => { pendingAnimationSound = url; });
    }
  } catch (e) {
    pendingAnimationSound = url;
  }
}

function stopAnimationAudio() {
  try {
    if (animationAudio) {
      animationAudio.pause();
      animationAudio.currentTime = 0;
    }
  } catch (e) { /* ignore */ }
}

function retryPendingAnimationSound() {
  const url = pendingAnimationSound;
  pendingAnimationSound = "";
  if (url && view.animKey && ANIM_SOUNDS[view.animKey] === url) {
    playAnimationAudio(url);
  }
}

for (const gesture of ["pointerdown", "keydown", "touchstart"]) {
  document.addEventListener(gesture, retryPendingAnimationSound,
                            { passive: true });
}

function phoneHoldForReply() {
  if (!phone.active) return;
  phone.holdToken += 1;
  phone.hold = true;
  clearTimeout(phone.restartTimer);
  if (phone.recording) stopPhoneUtterance(true);
  setPhoneUI(true, "Phone conversation paused while Sepian speaks…");
}

function phoneReleaseReply() {
  if (!phone.active) return;
  const token = phone.holdToken;
  clearTimeout(phone.restartTimer);
  const tryRelease = () => {
    if (!phone.active || phone.holdToken !== token) return;
    // Keep the microphone closed until the last reply sound has finished.
    if (hostAudio && !hostAudio.paused && !hostAudio.ended) {
      phone.restartTimer = setTimeout(tryRelease, 500);
      return;
    }
    if ("speechSynthesis" in window && window.speechSynthesis.speaking) {
      phone.restartTimer = setTimeout(tryRelease, 750);
      return;
    }
    phone.hold = false;
    setPhoneUI(true, "Phone conversation on — listening.");
    drainPhoneQueue();
  };
  phone.restartTimer = setTimeout(tryRelease, 450);
}

function playHostAudio(url) {
  if (!$("#opt-speak").checked) return;
  phoneHoldForReply();
  try {
    if (!hostAudio) hostAudio = new Audio();
    hostAudio.pause();
    hostAudio.onended = phoneReleaseReply;
    hostAudio.onerror = phoneReleaseReply;
    hostAudio.src = url;
    const started = hostAudio.play();
    if (started && typeof started.catch === "function") {
      started.catch(() => {
        phoneReleaseReply();
        toast("Tap the page once so the browser allows sound, then replies "
              + "play here too.");
      });
    }
  } catch (e) {
    phoneReleaseReply();
    /* sound is never an error path */
  }
}

function stopHostAudio() {
  try {
    if (hostAudio) { hostAudio.pause(); hostAudio.currentTime = 0; }
  } catch (e) { /* ignore */ }
  phoneReleaseReply();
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
    phoneHoldForReply();
    const utter = new SpeechSynthesisUtterance(text.slice(0, 4000));
    utter.lang = "en-GB";
    utter.onend = phoneReleaseReply;
    utter.onerror = phoneReleaseReply;
    window.speechSynthesis.speak(utter);
  } catch (e) {
    phoneReleaseReply();
    /* speech is a luxury, never an error path */
  }
}

/* ------------------------------------------------------------------ */
/* menus                                                               */
/* ------------------------------------------------------------------ */

const MENUS = [
  ["btn-sys", "menu-sys"],
  ["btn-vis", "menu-vis"],
  ["btn-life", "menu-life"],
  ["btn-soc", "menu-soc"],
  ["btn-adm", "menu-adm"],
  ["btn-inst", "menu-inst"],
  ["btn-menu", "menu-main"],
  ["btn-qs", "menu-qs"],
  ["btn-detector", "menu-detector"],
  ["btn-video", "menu-video"],
  ["btn-mood", "menu-mood"],
];

function closeMenus(except) {
  for (const [btnId, menuId] of MENUS) {
    const btn = $("#" + btnId), menu = $("#" + menuId);
    if (!btn || !menu) continue;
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
  if (!btn || !menu) continue;
  btn.addEventListener("click", (event) => {
    event.stopPropagation();
    if (menu.hidden) {
      openMenu(btn, menu);
      if (menuId === "menu-inst") refreshInstances();
    } else closeMenus();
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

function renderInstances(result) {
  const list = $("#inst-list");
  const status = $("#inst-status");
  if (!list || !status) return;
  list.textContent = "";
  const rows = Array.isArray(result && result.instances) ? result.instances : [];
  if (!rows.length) {
    status.textContent = "No Layer Cam or Sepian instances are running.";
    return;
  }
  status.textContent = `${rows.length} running — close an instance below.`;
  for (const inst of rows) {
    const row = el("div", { class: "instance-row", role: "none" });
    const info = el("div", { class: "instance-info" });
    info.append(el("span", { class: "instance-name", text: inst.program || "Unknown" }));
    info.append(el("span", {
      class: "instance-meta",
      text: `PID ${inst.pid}${inst.current ? " · this session" : ""}`,
    }));
    row.append(info);
    if (inst.can_close) {
      const close = el("button", {
        class: "btn small instance-close",
        type: "button",
        "aria-label": `Close ${inst.program || "instance"} (PID ${inst.pid})`,
      }, "Close");
      close.addEventListener("click", (event) => {
        event.stopPropagation();
        closeInstance(inst);
      });
      row.append(close);
    } else {
      row.append(el("span", { class: "instance-current", text: "Current" }));
    }
    list.append(row);
  }
}

async function refreshInstances() {
  const list = $("#inst-list");
  const status = $("#inst-status");
  if (!list || !status) return;
  status.textContent = "Checking running instances…";
  try {
    const data = await api("/api/action", {
      method: "POST",
      body: { name: "instances" },
    });
    const result = data && data.result;
    if (!data || data.ok === false || !result || result.ok === false) {
      throw new Error((result && result.error) || "Could not list running instances");
    }
    renderInstances(result);
  } catch (e) {
    list.textContent = "";
    status.textContent = `Could not list instances: ${e.message}`;
  }
}

async function closeInstance(inst) {
  if (!inst || !inst.can_close) return;
  const label = inst.program || "instance";
  if (!window.confirm(`Close ${label} (PID ${inst.pid})?`)) return;
  const status = $("#inst-status");
  if (status) status.textContent = `Closing ${label} (PID ${inst.pid})…`;
  try {
    const data = await api("/api/action", {
      method: "POST",
      body: { name: "close_instance", pid: inst.pid, start_time: inst.start_time },
    });
    const result = data && data.result;
    if (!data || data.ok === false || (result && result.ok === false)) {
      throw new Error((result && result.error) || "Could not close that instance");
    }
    toast(result.message || `Closing ${label}.`);
    setTimeout(refreshInstances, 500);
  } catch (e) {
    if (status) status.textContent = `Could not close ${label}: ${e.message}`;
    toast(`Could not close ${label}: ${e.message}`, true);
  }
}

const instRefresh = $("#inst-refresh");
if (instRefresh) {
  instRefresh.addEventListener("click", (event) => {
    event.stopPropagation();
    refreshInstances();
  });
}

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
  // The toolbar must show what is actually armed, not just the Barge Mode
  // preference.  The master barge-in setting is the other half of the gate.
  const bargeIn = f.barge_in_enabled !== false;
  const bargeOn = !!f.barge_mode && bargeIn;
  barge.setAttribute("aria-pressed", bargeOn ? "true" : "false");
  barge.textContent = "Barge: " + (bargeOn ? "On" : "Off");
  barge.disabled = !bargeIn;
  barge.title = bargeIn
    ? "Stop a spoken reply by saying the wake word."
    : "Barge-in is disabled in Settings; enable Barge-in there first.";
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

/* ---- camera preview ---- */

function openCameraView() {
  const dlg = $("#dlg-camera");
  if (!dlg) return;
  if (!dlg.open && $$("dialog[open]").length) return;  // another modal first
  const img = $("#camera-stream");
  if (img && !img.getAttribute("src")) {
    img.src = "/api/camera/stream?ts=" + Date.now();
  }
  if (!dlg.open) {
    try { dlg.showModal(); } catch (e) { return; }
  }
  $("#camera-note").textContent = "Live from the USB camera. Closing this "
    + "dialog stops the preview and releases the camera.";
}

function closeCameraView() {
  const img = $("#camera-stream");
  if (img) img.removeAttribute("src");
  const dlg = $("#dlg-camera");
  if (dlg && dlg.open) dlg.close();
}

function syncCameraPreview(active) {
  view.cameraActive = !!active;
  if (active) {
    if (!view.cameraClosing) openCameraView();
  } else if (!view.cameraClosing) {
    closeCameraView();
  }
}

async function startCameraPreview() {
  if (view.cameraStarting) return;
  view.cameraStarting = true;
  try {
    const res = await api("/api/camera/start", { method: "POST", body: {} });
    if (res && res.preview_active) {
      view.cameraActive = true;
      openCameraView();
    } else {
      toast((res && res.error) || "Camera preview could not start.", true);
    }
  } catch (e) {
    toast(`Camera preview failed: ${e.message}`, true);
  } finally {
    view.cameraStarting = false;
  }
}

async function stopCameraPreview() {
  if (view.cameraClosing) return;
  view.cameraClosing = true;
  view.cameraActive = false;
  closeCameraView();
  try {
    await api("/api/camera/stop", { method: "POST", body: {} });
  } catch (e) {
    toast(`Could not stop camera preview: ${e.message}`, true);
  } finally {
    view.cameraClosing = false;
  }
}

async function pollCameraStatus() {
  if (document.hidden) return;
  try {
    const data = await api("/api/camera/status", { quiet: true });
    if (data && data.ok) syncCameraPreview(!!data.active);
  } catch (e) { /* server restarting; try again on the next tick */ }
}

$("#btn-camera").addEventListener("click", () => {
  if (cameraDialogOpen()) return;
  if (view.cameraActive) openCameraView();
  else startCameraPreview();
});
$("#camera-stop").addEventListener("click", () => stopCameraPreview());
$("#dlg-camera").addEventListener("cancel", (event) => {
  event.preventDefault();
  stopCameraPreview();
});
$("#camera-stream").addEventListener("error", () => {
  if (view.cameraActive && !view.cameraClosing) {
    toast("Camera preview stream ended. Check the USB camera and try again.", true);
  }
});

function cameraDialogOpen() {
  const dlg = $("#dlg-camera");
  return !!(dlg && dlg.open);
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
    desktop_input: "Sepian wants to control the desktop's mouse or keyboard.",
    homo_coder: "Sepian wants to open a file in HoMo Coder.",
    homo_vision: "Sepian wants to play media in HoMo Vision.",
    homo_tunes: "Sepian wants to play a song in HoMo Tunes.",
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
    if (a.kind === "desktop_input") {
      if (a.cmd) parts.push(`action: ${a.cmd}`);
      return parts.join("   |   ");
    }

    if (a.kind === "homo_tunes") {
      const track = a.track || {};
      const label = [track.title, track.artist].filter(Boolean).join(" — ");
      if (label) parts.push(`track: ${label}`);
      if (track.preview) parts.push("30-second iTunes preview");
      if (a.rationale) parts.push(`reason: ${a.rationale}`);
      return parts.join("   |   ");
    }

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

/* ---- responsibilities ---- */

function renderResponsibilityFields(tasks) {
  const box = $("#resp-fields");
  box.textContent = "";
  for (let i = 0; i < 10; i += 1) {
    const id = "resp-field-" + i;
    const input = el("input", {
      type: "text", id, name: id, maxlength: "240",
      placeholder: "Empty", autocomplete: "off",
    });
    input.value = (tasks && tasks[i]) || "";
    box.append(el("label", { class: "resp-field", for: id },
      el("span", { class: "num", text: String(i + 1) }), input));
  }
}

function openResponsibilities() {
  api("/api/responsibilities")
    .then((data) => {
      renderResponsibilityFields((data && data.tasks) || []);
      $("#resp-status").textContent = "";
      showDialog("dlg-responsibilities");
      const first = $("#resp-field-0");
      if (first) first.focus();
    })
    .catch((e) => toast(`Could not load responsibilities: ${e.message}`, true));
}

function saveResponsibilities(event) {
  event.preventDefault();
  const tasks = [];
  for (let i = 0; i < 10; i += 1) {
    const node = $("#resp-field-" + i);
    tasks.push(node ? node.value : "");
  }
  api("/api/responsibilities", { method: "POST", body: { action: "save", tasks } })
    .then((data) => {
      if (data && data.ok === false) { toast(data.error || "Save failed", true); return; }
      view.responsibilities = data || null;
      view.respAutoShown = false;
      closeDialog("dlg-responsibilities");
      toast(data && data.count
        ? `Saved ${data.count} responsibilit${data.count === 1 ? "y" : "ies"}. Adam has them now.`
        : "Responsibilities saved.");
    })
    .catch((e) => toast(`Save failed: ${e.message}`, true));
}

function renderResponsibilityReminder(data) {
  const box = $("#resp-rem-list");
  box.textContent = "";
  for (const item of (data && data.active) || []) {
    const id = "resp-rem-" + item.number;
    const input = el("input", { type: "checkbox", id, value: String(item.number) });
    box.append(el("label", { class: "resp-rem-row", for: id }, input,
      el("span", { text: `${item.number}. ${item.task}` })));
  }
  $("#resp-rem-count").textContent = data && data.count
    ? `${data.count} task${data.count === 1 ? "" : "s"} filled in.`
    : "No responsibilities are filled in.";
  $("#resp-rem-status").textContent = "";
}

function openResponsibilityReminder(data, automatic = false) {
  if (!data || !data.count) return;
  view.responsibilities = data;
  if (automatic) view.respAutoShown = true;
  renderResponsibilityReminder(data);
  showDialog("dlg-resp-reminder");
  const first = $("#resp-rem-list input");
  if (first) first.focus();
}

function completeResponsibilities() {
  const indices = $$("#resp-rem-list input:checked")
    .map((node) => Number(node.value));
  if (!indices.length) {
    $("#resp-rem-status").textContent = "Tick at least one responsibility first.";
    return;
  }
  api("/api/responsibilities", { method: "POST", body: { action: "done", indices } })
    .then((data) => {
      if (data && data.ok === false) {
        $("#resp-rem-status").textContent = data.error || "Could not mark those done.";
        return;
      }
      view.responsibilities = data || null;
      view.respAutoShown = false;
      closeDialog("dlg-resp-reminder");
      toast(`Marked ${indices.length} responsibilit${indices.length === 1 ? "y" : "ies"} done.`);
    })
    .catch((e) => toast(`Could not mark done: ${e.message}`, true));
}

function waitResponsibilities() {
  api("/api/responsibilities", { method: "POST", body: { action: "wait" } })
    .then((data) => {
      if (data && data.ok === false) { toast(data.error || "Could not wait", true); return; }
      view.responsibilities = data || null;
      view.respAutoShown = false;
      closeDialog("dlg-resp-reminder");
      toast("I'll remind you again in an hour.");
    })
    .catch((e) => toast(`Could not wait: ${e.message}`, true));
}

function pollResponsibilities() {
  if (document.hidden) return;
  api("/api/responsibilities", { quiet: true })
    .then((data) => {
      view.responsibilities = data || null;
      if (!data || !data.due || !data.count) {
        view.respAutoShown = false;
        return;
      }
      if (view.respAutoShown) return;
      if ($$("dialog[open]").length) return;
      openResponsibilityReminder(data, true);
    })
    .catch(() => { /* server restarting; the next poll will retry */ });
}

$("#btn-responsibilities").addEventListener("click", openResponsibilities);
$("#resp-form").addEventListener("submit", saveResponsibilities);
$("#resp-cancel").addEventListener("click", () => closeDialog("dlg-responsibilities"));
$("#resp-done").addEventListener("click", completeResponsibilities);
$("#resp-wait").addEventListener("click", waitResponsibilities);
$("#resp-edit").addEventListener("click", () => {
  closeDialog("dlg-resp-reminder");
  openResponsibilities();
});

/* ---- dream journal ---- */

function updateDreamBadge(data) {
  const btn = $("#btn-dreams");
  if (!btn) return;
  const count = Number(data && data.pending) || 0;
  btn.textContent = `Dreams: ${count}`;
  btn.dataset.count = count ? "alert" : "none";
  btn.title = count
    ? `${count} ignored ambient turn${count === 1 ? "" : "s"} waiting. Dream now also includes today's conversation.`
    : "No ignored ambient turns are waiting. Dream now uses today's whole conversation.";
}

function dreamPendingText(data) {
  const count = Number(data && data.pending) || 0;
  if (count) {
    return `${count} ignored ambient turn${count === 1 ? "" : "s"} waiting. Dream now includes today's conversation and these ambient turns.`;
  }
  return "No ignored ambient turns are waiting. Dream now uses today's whole conversation.";
}

const DREAM_STAGES = {
  dreaming: "Weaving the dream…",
  painting: "Painting the dream…",
  reflecting: "Reflecting on the image…",
  notebook: "Updating the notebook…",
  saving: "Saving the dream…",
};

function dreamStageLabel(data) {
  const stage = data && data.dream_stage;
  return DREAM_STAGES[stage] || "Dreaming…";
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
  const reflection = $("#dream-reflection");
  const reflectionWrap = $("#dream-reflection-wrap");
  if (reflection && reflectionWrap) {
    const body = last && last.reflection;
    reflection.textContent = body || "";
    reflectionWrap.hidden = !body;
  }
  const image = $("#dream-image");
  if (image) {
    const art = last && last.image;
    if (art && (art.image_path || art.path)) {
      const version = encodeURIComponent((last && last.ts) || String(Date.now()));
      image.src = `/api/dream_journal/image?v=${version}`;
      image.hidden = false;
    } else {
      image.removeAttribute("src");
      image.hidden = true;
    }
  }
  const error = data && data.dream_error;
  const errorNode = $("#dream-error");
  if (errorNode) {
    errorNode.textContent = error || "";
    errorNode.hidden = !error;
  }
  const dreaming = !!(data && data.dreaming);
  const count = Number(data && data.pending) || 0;
  const button = $("#dream-now");
  if (button) {
    button.disabled = dreaming;
    button.textContent = dreaming ? "Dreaming…" : "Dream now";
    button.title = "Dream from today's conversation and ignored ambient turns";
  }
  const all = $("#dream-all");
  if (all) {
    all.disabled = dreaming || count === 0;
    all.textContent = dreaming ? "Dreaming…" : "Dream all";
  }
}

function renderDreamJournal(data, message) {
  view.dreamJournal = data || null;
  const count = Number(data && data.pending) || 0;
  $("#dream-pending").textContent = dreamPendingText(data);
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

function startDream(action, startingLabel) {
  const now = $("#dream-now");
  const all = $("#dream-all");
  const trigger = action === "dream_all" ? all : now;
  if (trigger && trigger.disabled) return;
  const status = $("#dream-status");
  status.textContent = startingLabel;
  status.dataset.active = "1";
  api("/api/dream_journal", { method: "POST", body: { action } })
    .then((data) => {
      if (!data || data.ok === false) {
        status.textContent = (data && data.error) || "Could not start a dream.";
        delete status.dataset.active;
        updateDreamResult(data || {});
        return;
      }
      renderDreamJournal(data, data.message || startingLabel);
      scheduleDreamPoll();
    })
    .catch((e) => {
      status.textContent = `Could not start a dream: ${e.message}`;
      delete status.dataset.active;
    });
}

function dreamNow() {
  startDream("dream", "Dreaming…");
}

function dreamAll() {
  startDream("dream_all", "Dreaming through the journal…");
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
        $("#dream-pending").textContent = dreamPendingText(data);
        updateDreamResult(data);
        const status = $("#dream-status");
        if (data.dreaming) {
          status.textContent = dreamStageLabel(data);
          status.dataset.active = "1";
        } else if (status.dataset.active === "1") {
          status.textContent = data.dream_error || "Dream ready.";
          delete status.dataset.active;
        }
      }
      if (data.dreaming) scheduleDreamPoll();
    })
    .catch(() => { /* server restarting; the next poll will retry */ });
}

$("#btn-dreams").addEventListener("click", openDreamJournal);
$("#dream-form").addEventListener("submit", saveDreamJournal);
$("#dream-now").addEventListener("click", dreamNow);
$("#dream-all").addEventListener("click", dreamAll);
$("#dream-prune").addEventListener("click", pruneDreamJournal);
$("#dream-image").addEventListener("error", (event) => {
  event.currentTarget.hidden = true;
});
$("#dream-close").addEventListener("click", () => closeDialog("dlg-dream-journal"));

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
  $("#opt-contrast").checked = saved.contrast !== false;
  if (saved.motion === false) $("#opt-motion").checked = false;
  applyPrefs();
}

for (const id of ["opt-speak", "opt-large", "opt-contrast", "opt-motion"]) {
  $("#" + id).addEventListener("change", applyPrefs);
}

/* ------------------------------------------------------------------ */
/* HoMo Browser launcher                                               */
/* ------------------------------------------------------------------ */

const HOMO_LAUNCHES = [
  ["#btn-homo", "/homo", "homo-browser", "popup=yes,width=1380,height=900"],
  ["#btn-coder", "/coder", "homo-coder", "popup=yes,width=1380,height=900"],
  ["#btn-vision", "/vision", "homo-vision", "popup=yes,width=1440,height=920"],
  ["#btn-tunes", "/tunes", "homo-tunes", "popup=yes,width=1320,height=880"],
  ["#btn-file-roller", "/files", "homo-file-roller", "popup=yes,width=1280,height=860"],
  ["#btn-memory", "/memory", "homo-memory", "popup=yes,width=1120,height=880"],
];

for (const [selector, path, windowName, features] of HOMO_LAUNCHES) {
  const button = $(selector);
  if (!button) continue;
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    closeMenus();
    /* A named window keeps repeated launches on the same HoMo instance. */
    const opened = window.open(path, windowName, features);
    if (opened) {
      opened.focus();
      return;
    }
    /* A popup blocker must not make the button look dead. */
    window.location.assign(path);
  });
}

/* ------------------------------------------------------------------ */
/* HoMo Coder embedded panel                                          */
/* ------------------------------------------------------------------ */

const coderPanel = $("#coder-panel");
const coderFrame = $("#coder-frame");
const coderCurrent = $("#coder-current");
const coderFullBtn = $("#coder-full");
const coderState = { ready: false, pending: "" };

function coderPost(message) {
  if (!coderFrame || !coderFrame.contentWindow) return false;
  try {
    coderFrame.contentWindow.postMessage(message, window.location.origin);
    return true;
  } catch (error) {
    return false;
  }
}

function coderOpen(path) {
  const value = String(path || "").trim();
  if (!value) return;
  if (coderPanel && coderPanel.scrollIntoView) {
    coderPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  if (coderCurrent) {
    coderCurrent.textContent = value.split("/").pop() || value;
    coderCurrent.title = value;
  }
  coderState.pending = value;
  if (coderState.ready && coderPost({ type: "homo-coder-open", path: value })) {
    coderState.pending = "";
  }
}

function coderReady() {
  if (!coderFrame) return;
  try {
    const doc = coderFrame.contentDocument;
    if (!doc || doc.readyState !== "complete" || !doc.querySelector("#code")) {
      return;
    }
  } catch (error) {
    return;
  }
  coderState.ready = true;
  if (coderState.pending) {
    const path = coderState.pending;
    coderState.pending = "";
    coderPost({ type: "homo-coder-open", path });
  }
}

if (coderFrame) {
  coderFrame.addEventListener("load", coderReady);
  try {
    if (coderFrame.contentDocument
        && coderFrame.contentDocument.readyState === "complete") {
      coderReady();
    }
  } catch (error) {
    /* The frame is same-origin; this is just a best-effort early check. */
  }
}

window.addEventListener("message", (event) => {
  if (!coderFrame || event.source !== coderFrame.contentWindow) return;
  if (event.origin !== window.location.origin) return;
  const data = event.data || {};
  if (data.type === "homo-coder-ready") {
    coderReady();
  } else if (data.type === "homo-coder-state" && coderCurrent) {
    const path = String(data.path || "");
    coderCurrent.textContent = (data.dirty ? "* " : "")
      + (path ? path.split("/").pop() : "No file open");
    coderCurrent.title = path;
  }
});

const coderFiles = $("#coder-files");
if (coderFiles) {
  coderFiles.addEventListener("click", () => {
    if (!coderState.ready) coderReady();
    coderPost({ type: "homo-coder-focus-files" });
    if (!coderState.ready && coderFrame) coderFrame.focus();
  });
}

const coderOpenWindow = $("#coder-open-window");
if (coderOpenWindow) {
  coderOpenWindow.addEventListener("click", () => {
    const opened = window.open(
      "/coder", "homo-coder", "popup=yes,width=1380,height=900");
    if (opened) opened.focus();
    else window.location.assign("/coder");
  });
}

function setCoderFull(on) {
  if (on && document.body.classList.contains("head-full")) setHeadFull(false);
  document.body.classList.toggle("coder-full", on);
  if (coderFullBtn) {
    coderFullBtn.setAttribute("aria-pressed", on ? "true" : "false");
    coderFullBtn.textContent = on ? "Exit full screen" : "Full screen";
  }
  try {
    if (on && coderPanel && coderPanel.requestFullscreen) {
      const started = coderPanel.requestFullscreen();
      if (started && typeof started.catch === "function") started.catch(() => {});
    } else if (!on && document.fullscreenElement && document.exitFullscreen) {
      const done = document.exitFullscreen();
      if (done && typeof done.catch === "function") done.catch(() => {});
    }
  } catch (error) {
    /* The page-level class still fills the available area. */
  }
}

if (coderFullBtn) {
  coderFullBtn.addEventListener("click", () => {
    setCoderFull(!document.body.classList.contains("coder-full"));
  });
}

/* ------------------------------------------------------------------ */
/* HoMo Vision embedded panel                                         */
/* ------------------------------------------------------------------ */

const visionPanel = $("#vision-panel");
const visionFrame = $("#vision-frame");
const visionCurrent = $("#vision-current");
const visionState = { ready: false, pending: "", path: "" };

function visionPost(message) {
  if (!visionFrame || !visionFrame.contentWindow) return false;
  try {
    visionFrame.contentWindow.postMessage(message, window.location.origin);
    return true;
  } catch (error) {
    return false;
  }
}

function visionOpen(path) {
  const value = String(path || "").trim();
  if (!value) return;
  if (visionPanel) {
    visionPanel.hidden = false;
    if (visionPanel.scrollIntoView) {
      visionPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }
  visionState.path = value;
  if (visionCurrent) {
    visionCurrent.textContent = value.split("/").pop() || value;
    visionCurrent.title = value;
  }
  visionState.pending = value;
  if (visionState.ready && visionPost({ type: "homo-vision-open", path: value })) {
    visionState.pending = "";
  }
}

function visionReady() {
  visionState.ready = true;
  if (visionState.pending) {
    const path = visionState.pending;
    visionState.pending = "";
    visionPost({ type: "homo-vision-open", path });
  }
}

if (visionFrame) {
  visionFrame.addEventListener("load", () => {
    if (visionState.pending) {
      setTimeout(() => {
        if (visionState.pending && visionPost({
          type: "homo-vision-open", path: visionState.pending,
        })) {
          visionState.pending = "";
        }
      }, 120);
    }
  });
}

window.addEventListener("message", (event) => {
  if (!visionFrame || event.source !== visionFrame.contentWindow) return;
  if (event.origin !== window.location.origin) return;
  const data = event.data || {};
  if (data.type === "homo-vision-ready") {
    visionReady();
  } else if (data.type === "homo-vision-state" && visionCurrent) {
    const path = String(data.path || "");
    visionState.path = path;
    visionCurrent.textContent = path ? (path.split("/").pop() || path) : "No media open";
    visionCurrent.title = path;
  }
});

const visionClose = $("#vision-close");
if (visionClose) {
  visionClose.addEventListener("click", () => {
    if (visionPanel) visionPanel.hidden = true;
    visionPost({ type: "homo-vision-stop" });
    visionState.pending = "";
    visionState.path = "";
    if (visionCurrent) {
      visionCurrent.textContent = "No media open";
      visionCurrent.title = "";
    }
  });
}

const visionOpenWindow = $("#vision-open-window");
if (visionOpenWindow) {
  visionOpenWindow.addEventListener("click", () => {
    const path = visionState.path ? "?path=" + encodeURIComponent(visionState.path) : "";
    const opened = window.open(
      "/vision" + path, "homo-vision", "popup=yes,width=1440,height=920");
    if (opened) opened.focus();
    else window.location.assign("/vision" + path);
  });
}

/* ------------------------------------------------------------------ */
/* HoMo Tunes embedded panel                                          */
/* ------------------------------------------------------------------ */

const tunesPanel = $("#tunes-panel");
const tunesFrame = $("#tunes-frame");
const tunesCurrent = $("#tunes-current");
const tunesState = { ready: false, pending: null, track: null };

function tunesPost(message) {
  if (!tunesFrame || !tunesFrame.contentWindow) return false;
  try {
    tunesFrame.contentWindow.postMessage(message, window.location.origin);
    return true;
  } catch (error) {
    return false;
  }
}

function tunesLabel(track) {
  if (!track) return "Nothing playing";
  return [track.title, track.artist].filter(Boolean).join(" — ")
    || "Nothing playing";
}

function tunesOpen(track) {
  const value = track && typeof track === "object" ? track : null;
  if (!value || !value.id) return;
  if (tunesPanel) {
    tunesPanel.hidden = false;
    if (tunesPanel.scrollIntoView) {
      tunesPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }
  tunesState.track = value;
  tunesState.pending = value;
  if (tunesCurrent) {
    tunesCurrent.textContent = tunesLabel(value);
    tunesCurrent.title = tunesLabel(value);
  }
  if (tunesState.ready
      && tunesPost({ type: "homo-tunes-open", track: value })) {
    tunesState.pending = null;
  }
}

function tunesReady() {
  tunesState.ready = true;
  if (tunesState.pending) {
    const track = tunesState.pending;
    tunesState.pending = null;
    tunesPost({ type: "homo-tunes-open", track });
  }
}

if (tunesFrame) {
  tunesFrame.addEventListener("load", () => {
    if (tunesState.pending) {
      setTimeout(() => {
        if (tunesState.pending && tunesPost({
          type: "homo-tunes-open", track: tunesState.pending,
        })) {
          tunesState.pending = null;
        }
      }, 120);
    }
  });
}

window.addEventListener("message", (event) => {
  if (!tunesFrame || event.source !== tunesFrame.contentWindow) return;
  if (event.origin !== window.location.origin) return;
  const data = event.data || {};
  if (data.type === "homo-tunes-ready") {
    tunesReady();
  } else if (data.type === "homo-tunes-state") {
    const title = String(data.title || "");
    if (tunesCurrent) {
      tunesCurrent.textContent = title
        ? [title, data.artist].filter(Boolean).join(" — ")
        : "Nothing playing";
      tunesCurrent.title = tunesCurrent.textContent;
    }
  }
});

const tunesClose = $("#tunes-close");
if (tunesClose) {
  tunesClose.addEventListener("click", () => {
    if (tunesPanel) tunesPanel.hidden = true;
    tunesPost({ type: "homo-tunes-stop" });
    tunesState.pending = null;
    tunesState.track = null;
    if (tunesCurrent) {
      tunesCurrent.textContent = "Nothing playing";
      tunesCurrent.title = "";
    }
  });
}

const tunesOpenWindow = $("#tunes-open-window");
if (tunesOpenWindow) {
  tunesOpenWindow.addEventListener("click", () => {
    const opened = window.open(
      "/tunes", "homo-tunes", "popup=yes,width=1320,height=880");
    if (opened) opened.focus();
    else window.location.assign("/tunes");
  });
}

/* ------------------------------------------------------------------ */
/* fullscreen head                                                     */
/* ------------------------------------------------------------------ */

const fullBtn = $("#btn-full");

function fitFullHead() {
  const stack = $("#face-stack");
  if (!stack) return;
  if (!document.body.classList.contains("head-full")) {
    stack.style.removeProperty("width");
    stack.style.removeProperty("height");
    return;
  }
  const ratio = view.faceRatio || (1380 / 752);
  const available = Math.max(240, window.innerHeight - 108);
  const width = Math.min(window.innerWidth, available * ratio);
  stack.style.width = `${Math.round(width)}px`;
  stack.style.height = `${Math.round(width / ratio)}px`;
}

/* The body class is the source of truth: it works on browsers that refuse
   element fullscreen (iOS Safari), where the head still fills the tab. */
function setHeadFull(on) {
  if (on && document.body.classList.contains("coder-full")) setCoderFull(false);
  document.body.classList.toggle("head-full", on);
  fullBtn.setAttribute("aria-pressed", on ? "true" : "false");
  fullBtn.textContent = on ? "Exit fullscreen" : "Fullscreen";
  fitFullHead();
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
  if (!document.fullscreenElement) {
    if (document.body.classList.contains("head-full")) setHeadFull(false);
    if (document.body.classList.contains("coder-full")) setCoderFull(false);
  }
});
window.addEventListener("resize", fitFullHead);

/* ------------------------------------------------------------------ */
/* voice input from this device                                        */
/* ------------------------------------------------------------------ */

const talkBtn = $("#btn-talk");
const phoneBtn = $("#btn-phone");

function setRecUI(state, text) {
  view.recording = state === "recording";
  talkBtn.setAttribute("aria-pressed", view.recording ? "true" : "false");
  talkBtn.classList.toggle("recording", view.recording);
  talkBtn.textContent = state === "recording" ? "Stop and send"
    : state === "busy" ? "Transcribing…" : "Talk";
  talkBtn.disabled = state === "busy" || phone.active;
  if (!phone.active) $("#rec-status").textContent = text || "";
}

function setPhoneUI(on, text) {
  if (!phoneBtn) return;
  phoneBtn.setAttribute("aria-pressed", on ? "true" : "false");
  phoneBtn.textContent = on ? "Conversation: On" : "Conversation";
  talkBtn.disabled = on || view.recording;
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
  if (!(window.AudioContext || window.webkitAudioContext)) {
    return "This browser cannot inspect microphone levels (Web Audio is "
      + "missing), which continuous conversation mode needs.";
  }
  return null;
}

/* Prefer Opus in WebM (Chrome/Android). Safari and some embedded browsers
   only record MP4/AAC; the host decodes either format with ffmpeg. */
function phoneMime() {
  const types = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/ogg;codecs=opus",
    "audio/mp4",
  ];
  return types.find((type) => MediaRecorder.isTypeSupported(type)) || "";
}

function stopPhoneUtterance(discard) {
  const p = phone;
  clearTimeout(p.maxTimer);
  if (discard) p.discard = true;
  const recorder = p.recorder;
  if (recorder && recorder.state !== "inactive") {
    recorder.stop();
  } else {
    p.recording = false;
    p.recorder = null;
  }
}

function finishPhoneUtterance(mime, recorder, chunks) {
  const p = phone;
  // A stop can race a quick restart. Never let the old recorder finish the
  // new session's utterance.
  if (p.recorder && p.recorder !== recorder) return;
  p.recording = false;
  p.recorder = null;
  clearTimeout(p.maxTimer);
  if (p.chunks === chunks) p.chunks = [];
  const parts = chunks || [];
  const discard = p.discard || !p.active || p.hold;
  p.discard = false;
  if (discard) {
    if (p.active && !p.hold) {
      setPhoneUI(true, "Phone conversation on — listening.");
    }
    return;
  }
  const blob = new Blob(parts, { type: mime || p.mime || "audio/webm" });
  if (blob.size < 1200) {
    if (p.active && !p.hold) {
      setPhoneUI(true, "Phone conversation on — listening.");
    }
    return;
  }
  p.queue.push(blob);
  if (p.queue.length > 3) p.queue.shift();
  drainPhoneQueue();
}

function startPhoneUtterance() {
  const p = phone;
  if (!p.active || p.hold || p.recording || !p.stream) return;
  try {
    const recorder = new MediaRecorder(
      p.stream, p.mime ? { mimeType: p.mime } : undefined);
    const chunks = [];
    p.recorder = recorder;
    p.chunks = chunks;
    p.recording = true;
    p.discard = false;
    p.silenceSince = 0;
    recorder.ondataavailable = (event) => {
      if (event.data && event.data.size) chunks.push(event.data);
    };
    recorder.onstop = () => {
      finishPhoneUtterance(
        recorder.mimeType || p.mime || "audio/webm", recorder, chunks);
    };
    recorder.onerror = () => {
      p.discard = true;
      stopPhoneUtterance(true);
    };
    recorder.start();
    clearTimeout(p.maxTimer);
    p.maxTimer = setTimeout(() => stopPhoneUtterance(false), 15000);
    setPhoneUI(true, "Phone conversation: heard you…");
  } catch (e) {
    report(`phone conversation recorder failed: ${e.name}: ${e.message}`);
    toast(`Phone microphone could not start: ${e.message}`, true);
    stopPhoneConversation();
  }
}

async function drainPhoneQueue() {
  const p = phone;
  if (!p.active || p.busy || p.hold || !p.queue.length) return;
  p.busy = true;
  const blob = p.queue.shift();
  let retry = false;
  try {
    const res = await api("/api/voice?mode=conversation", {
      method: "POST",
      body: blob,
      headers: { "Content-Type": blob.type || "audio/webm" },
    });
    if (res && res.ok === false) {
      const msg = String(res.error || "");
      if (/reply is still running/i.test(msg) && p.queue.length < 2) {
        p.queue.unshift(blob);
        retry = true;
      } else if (msg && !/nothing was recognised|recording was silent|no speech/i.test(msg)) {
        report(`phone conversation: ${msg}`);
      }
    } else if (res && res.text && !p.hold) {
      setPhoneUI(true, `Phone conversation — heard: “${res.text.slice(0, 80)}”`);
    }
  } catch (e) {
    if (/reply is still running/i.test(String(e.message || "")) && p.queue.length < 2) {
      p.queue.unshift(blob);
      retry = true;
    } else {
      report(`phone conversation upload failed: ${e.message}`);
    }
  } finally {
    p.busy = false;
    if (retry && p.active) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      if (p.active) drainPhoneQueue();
    } else if (p.active && !p.hold) {
      setPhoneUI(true, "Phone conversation on — listening.");
      drainPhoneQueue();
    }
  }
}

function phoneMonitor() {
  const p = phone;
  if (!p.active || !p.analyser) return;
  try {
    const samples = new Uint8Array(p.analyser.fftSize);
    p.analyser.getByteTimeDomainData(samples);
    let sum = 0;
    for (let i = 0; i < samples.length; i += 1) {
      const value = (samples[i] - 128) / 128;
      sum += value * value;
    }
    const rms = Math.sqrt(sum / samples.length);
    const now = performance.now();
    if (p.hold) {
      p.speechSince = 0;
      p.silenceSince = 0;
    } else {
      const threshold = Math.max(0.018, p.noiseFloor * 2.5);
      const voiced = rms > (p.recording ? threshold * 0.65 : threshold);
      if (!p.recording && !voiced) {
        p.noiseFloor = p.noiseFloor * 0.97 + rms * 0.03;
      }
      if (p.recording) {
        if (voiced) {
          p.silenceSince = 0;
        } else if (!p.silenceSince) {
          p.silenceSince = now;
        } else if (now - p.silenceSince >= 900) {
          stopPhoneUtterance(false);
        }
      } else if (voiced) {
        if (!p.speechSince) p.speechSince = now;
        if (now - p.speechSince >= 120) {
          p.speechSince = 0;
          startPhoneUtterance();
        }
      } else {
        p.speechSince = 0;
      }
    }
  } catch (e) {
    report(`phone conversation monitor failed: ${e.message}`);
    stopPhoneConversation();
    return;
  }
  p.monitorTimer = setTimeout(phoneMonitor, 80);
}

async function startPhoneConversation() {
  if (phone.active) return;
  const blocked = micProblem();
  if (blocked) {
    setPhoneUI(false, blocked);
    report(`phone conversation unavailable: ${blocked}`);
    toast(blocked, true);
    return;
  }
  if (view.recording) cancelRecording();
  if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  setPhoneUI(false, "Asking for the microphone…");
  if (phoneBtn) phoneBtn.disabled = true;
  try {
    // Create and resume the analyser inside the click. Waiting for the
    // permission prompt first can lose the user gesture on Android Chrome,
    // leaving a suspended context that always reports silence.
    const Ctx = window.AudioContext || window.webkitAudioContext;
    const ctx = new Ctx();
    phone.ctx = ctx;
    await ctx.resume();
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    // Some Android builds suspend the context while the permission sheet is
    // open; resume again now that the stream is actually available.
    await ctx.resume();
    const source = ctx.createMediaStreamSource(stream);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 2048;
    analyser.smoothingTimeConstant = 0.2;
    source.connect(analyser);
    phone.stream = stream;
    phone.ctx = ctx;
    phone.source = source;
    phone.analyser = analyser;
    phone.mime = phoneMime();
    phone.active = true;
    phone.recording = false;
    phone.recorder = null;
    phone.chunks = [];
    phone.queue = [];
    phone.busy = false;
    phone.hold = false;
    phone.holdToken = 0;
    phone.speechSince = 0;
    phone.silenceSince = 0;
    phone.noiseFloor = 0.01;
    setPhoneUI(true, "Phone conversation on — say Adam when you want a reply.");
    report(`phone conversation: microphone open (${phone.mime || "browser default"})`);
    phoneMonitor();
  } catch (e) {
    if (phone.stream) {
      phone.stream.getTracks().forEach((track) => track.stop());
    }
    if (phone.ctx) {
      try { phone.ctx.close(); } catch (err) { /* ignore */ }
    }
    phone.stream = null;
    phone.ctx = null;
    phone.analyser = null;
    phone.source = null;
    const why = e.name === "NotAllowedError"
      ? "Microphone permission was denied for this site. Allow it in the "
        + "browser's site settings, then try Conversation again."
      : e.name === "NotFoundError"
      ? "This device reports no microphone."
      : `Microphone unavailable: ${e.message}`;
    setPhoneUI(false, why);
    report(`phone conversation failed: ${e.name}: ${e.message}`);
    toast(why, true);
  } finally {
    if (phoneBtn) phoneBtn.disabled = false;
  }
}

function stopPhoneConversation() {
  const wasActive = phone.active;
  phone.active = false;
  phone.hold = true;
  clearTimeout(phone.monitorTimer);
  clearTimeout(phone.maxTimer);
  clearTimeout(phone.restartTimer);
  if (phone.recording) stopPhoneUtterance(true);
  if (phone.stream) {
    phone.stream.getTracks().forEach((track) => track.stop());
  }
  if (phone.ctx) {
    try { phone.ctx.close(); } catch (e) { /* ignore */ }
  }
  phone.stream = null;
  phone.ctx = null;
  phone.analyser = null;
  phone.source = null;
  phone.recorder = null;
  phone.recording = false;
  phone.chunks = [];
  phone.queue = [];
  phone.busy = false;
  if (wasActive) {
    setPhoneUI(false, "Phone conversation off.");
    report("phone conversation: stopped");
  } else {
    setPhoneUI(false, "");
  }
}

async function startRecording() {
  if (phone.active) {
    toast("Phone conversation is on. Turn it off before using Talk.", true);
    return;
  }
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
if (phoneBtn) {
  phoneBtn.addEventListener("click", () => {
    if (phone.active) stopPhoneConversation();
    else startPhoneConversation();
  });
}
view.recording = false;

/* ------------------------------------------------------------------ */
/* keyboard                                                            */
/* ------------------------------------------------------------------ */

document.addEventListener("keydown", (event) => {
  const anyDialog = $$("dialog[open]").length > 0;
  if (event.key === "Escape" && !anyDialog) {
    /* Esc leaves the fullscreen panel first; a second press interrupts. */
    if (document.body.classList.contains("coder-full")) {
      setCoderFull(false);
      return;
    }
    if (document.body.classList.contains("head-full")) {
      setHeadFull(false);
      return;
    }
    if (phone.active) stopPhoneConversation();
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
      noteChatTurn(event.item);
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
    case "open_coder":
      coderOpen(event.path);
      if (event.path) {
        toast(`Opening ${String(event.path).split("/").pop() || "file"} in HoMo Coder.`);
      }
      break;
    case "open_vision":
      visionOpen(event.path);
      if (event.path) {
        toast(`Opening ${String(event.path).split("/").pop() || "media"} in HoMo Vision.`);
      }
      break;
    case "open_tunes":
      tunesOpen(event.track);
      if (event.track) {
        toast(`Opening ${tunesLabel(event.track)} in HoMo Tunes.`);
      }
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

/* ------------------------------------------------------------------ */
/* boot                                                                */
/* ------------------------------------------------------------------ */

loadPrefs();
pollCameraStatus();
setInterval(pollCameraStatus, 1500);
pollResponsibilities();
setInterval(pollResponsibilities, 30000);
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
