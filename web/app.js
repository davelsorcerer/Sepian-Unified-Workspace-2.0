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
  heardKey: "",          // last message shown above the head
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

/* One chat per connection. The id lives in sessionStorage, so every tab is
   its own conversation with Sepian, and a dropped socket or a reload
   re-attaches to the same one instead of starting over. */
const CHAT_ID = (() => {
  let id = "";
  try { id = sessionStorage.getItem("sepian-chat") || ""; } catch (e) { id = ""; }
  if (!/^[A-Za-z0-9_-]{1,64}$/.test(id)) {
    id = "c" + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
    try { sessionStorage.setItem("sepian-chat", id); } catch (e) { /* private mode */ }
  }
  return id;
})();

function chatQuery() {
  return "?chat=" + encodeURIComponent(CHAT_ID);
}

async function api(path, options = {}) {
  const { quiet = false, ...rest } = options;
  const opts = Object.assign({ headers: {} }, rest);
  if (opts.body !== undefined && typeof opts.body !== "string" && !(opts.body instanceof Blob)) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, opts);
  if (res.status === 401) {
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (data && data.needs_account) {
      /* Sepian now answers only a signed-in account. The server page is the
         sign-in form, so a stale tab follows it there. */
      if (!quiet) location.replace("/account");
      const need = new Error("sign in required");
      need.needsAccount = true;
      throw need;
    }
    if (data && data.needs_password) {
      /* Chat is open, this is not: ask for the password instead of failing. */
      if (!quiet) openUnlock();
      const locked = new Error("locked");
      locked.locked = true;
      throw locked;
    }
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
  return api("/api/action", { method: "POST", body: Object.assign({ name, chat: CHAT_ID }, extra) })
    .catch((e) => { if (!e.locked) toast(`${name} failed: ${e.message}`, true); });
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

function markHeldReply(li) {
  if (!li) return;
  li.classList.add("msg-held");
  li.setAttribute("aria-hidden", "true");
}

function markSilentReply(item, li) {
  if (!item || !item.silent || !li) return;
  li.classList.add("msg-silent");
  li.setAttribute("aria-hidden", "true");
}

function holdReplyItem(item, li) {
  if (!castState.replyHold || !item || item.tag !== "ai") return false;
  markHeldReply(li);
  return true;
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
  holdReplyItem(item, li);
  markSilentReply(item, li);
  return li;
}

function upsertItem(item) {
  const key = String(item.id);
  const existing = view.items.get(key);
  if (existing) {
    $(".msg-body", existing).textContent = item.text || "";
    $(".who", existing).textContent = item.sender || "";
    markSilentReply(item, existing);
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
  // A reply that started streaming just before the show began is still
  // the explanation, so hide that row as soon as the show state arrives.
  if (castState.replyHold && li.classList.contains("ai")) {
    holdReplyItem({ id, tag: "ai" }, li);
  }
  scrollIfNearBottom();
}

function scrollIfNearBottom() {
  const log = $("#log");
  const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 120;
  if (nearBottom) log.scrollTop = log.scrollHeight;
}

/* The newest message from you, shown above Adam's head. The server sends the
   chat item only after it has the message, so the caption is also the sign
   that he heard it. It stays up in the page, the fullscreen head and the
   kiosk display, where the chat panel is out of sight. */
function showHeard(item) {
  const box = $("#heard");
  const text = $("#heard-text");
  const who = $("#heard-who");
  if (!box || !text || !who) return;
  if (!item) {
    if (box.hidden) return;
    box.hidden = true;
    box.removeAttribute("title");
    view.heardKey = "";
    document.body.classList.remove("heard-up");
    fitFullHead();
    return;
  }
  const body = String(item.text || "").trim();
  const key = String(item.id) + "|" + body;
  if (key === view.heardKey) return;
  view.heardKey = key;
  who.textContent = String(item.sender || "You").trim() || "You";
  text.textContent = body || "Image attached";
  if (body) box.title = body;
  else box.removeAttribute("title");
  box.hidden = false;
  /* The kiosk sheet sizes the body from this class: :has() is not on every
     wall display browser, and one owner is easier to follow. */
  document.body.classList.add("heard-up");
  fitFullHead();
}

/* Apply a full snapshot, keeping element identity where it can.
   Used by both the WebSocket and the polling fallback. */
function mergeState(state) {
  if (!state) return;
  applyFlags(state.flags);
  const items = state.transcript || [];
  const list = $("#messages");
  const seen = new Set();
  let heard = null;
  for (const item of items) {
    const key = String(item.id);
    seen.add(key);
    if (item.tag === "user") heard = item;
    const existing = view.items.get(key);
    if (!existing) {
      list.append(buildItem(item));
    } else {
      const body = $(".msg-body", existing);
      const text = item.text || "";
      if (body.textContent !== text) body.textContent = text;
      markSilentReply(item, existing);
    }
  }
  for (const [key, node] of Array.from(view.items.entries())) {
    if (!seen.has(key)) {
      node.remove();
      view.items.delete(key);
    }
  }
  showHeard(heard);
  if (state.face) setFace(state.face);
  applyHead(state.head);
  // A late state snapshot can be the first sign of a new user message.
  releaseIfNewUser();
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
  /* Frame names carry an underscore; a person reading the line gets a
     space instead, so it says "a staff body pose". */
  const animName = String(h.anim || "").replace(/[_-]+/g, " ").trim();
  const mood = animName ? (isBaseAnimHead(h)
    ? ` holding a ${animName} pose`
    : ` doing a ${animName} animation`)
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
  /* The house map draws Adam with its own small copy of the base frame.
     Take it from the manifest, or the fixed "k=base" key is a dead URL. */
  const houseMe = $("#house-me");
  if (houseMe) houseMe.src = face.base.center;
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
const ANIM_SOUNDS = {
  laugh: "/static/audio/laugh-edge.mp3",
  singing: "/static/audio/ta_doot.wav",
};

/* How long each frame of an animation stays up. A fixed slow step made
   two-frame combos such as wave look like a single twitch: they need to move
   fast enough to read as a gesture. Anything unlisted keeps the old pace. */
const ANIM_FRAME_MS = {
  wave: 560, shakehead: 380, laugh: 260, slap: 300, bow: 620,
  happy: 420, excited: 320, uncertain: 900, sarcastic: 700, sad: 1000,
  angry: 480, surprised: 400, stressed: 900, shrug: 900,
};
let animSteppedAt = 0;

setInterval(() => {
  if (!view.animKey || !view.face || !view.lastHead) return;
  const frames = (view.face.anims || {})[view.animKey] || [];
  if (frames.length < 2) return;
  if (view.animHold && view.animIdx >= frames.length - 1) return;
  const step = ANIM_FRAME_MS[view.animKey] || 700;
  const now = Date.now();
  if (now - animSteppedAt < step) return;
  animSteppedAt = now;
  view.animIdx = (view.animIdx + 1) % frames.length;
  applyHead(view.lastHead);
}, 60);

/* ------------------------------------------------------------------ */
/* chalkboard, lesson questions and cartoon mode                       */
/* ------------------------------------------------------------------ */

const boardEl = $("#face-board");
const boardTitleEl = $("#board-title");
const boardLinesEl = $("#board-lines");
const boardResultEl = $("#board-result");
const quizPanel = $("#quiz-panel");
const quizQuestionEl = $("#quiz-question");
const quizRow = $("#quiz-row");
const quizAnswerEl = $("#quiz-answer");
const quizResultEl = $("#quiz-result");
const wideBtn = $("#btn-cartoon");
const wideStateEl = $("#wide-state");

const boardState = {
  title: "", lines: [], visible: false, drawn: "",
};

/* One question waits at a time. The step clock stops while `active` is
   true; the result stays up for a few seconds after the answer. */
const quiz = {
  active: false, question: "", answers: [], correct: "", wrong: "",
  who: "adam", result: "", ok: false, revealed: false,
  showUntil: 0, deadline: 0, focused: false, hideTimer: null, drawn: "",
};

function answerList(raw) {
  if (Array.isArray(raw)) {
    return raw.map((value) => String(value).trim()).filter(Boolean);
  }
  return String(raw || "").split("|")
    .map((value) => value.trim()).filter(Boolean);
}

function normalizeAnswer(value) {
  return String(value || "").toLowerCase()
    .replace(/[^a-z0-9.\- ]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

const NUMBER_WORDS = {
  zero: 0, one: 1, two: 2, three: 3, four: 4, five: 5, six: 6,
  seven: 7, eight: 8, nine: 9, ten: 10, eleven: 11, twelve: 12,
  thirteen: 13, fourteen: 14, fifteen: 15, sixteen: 16,
  seventeen: 17, eighteen: 18, nineteen: 19, twenty: 20,
  thirty: 30, forty: 40, fifty: 50, sixty: 60, seventy: 70,
  eighty: 80, ninety: 90, hundred: 100,
};

function firstNumber(text) {
  const digits = String(text || "").match(/-?\d+(?:\.\d+)?/);
  if (digits) return Number(digits[0]);
  for (const word of Object.keys(NUMBER_WORDS)) {
    if (new RegExp("\\b" + word + "\\b").test(text)) {
      return NUMBER_WORDS[word];
    }
  }
  return null;
}

/* Accept a number in digits or words, and a text answer on its own or
   inside a short sentence. "5", "five" and "it is five" all match "5". */
function answersMatch(value, expected) {
  const given = normalizeAnswer(value);
  if (!given) return false;
  for (const raw of expected || []) {
    const want = normalizeAnswer(raw);
    if (!want) continue;
    if (given === want) return true;
    const safe = want.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    if (new RegExp("(^| )" + safe + "($| )").test(given)) return true;
    const got = firstNumber(given);
    const target = firstNumber(want);
    if (got !== null && target !== null && got === target) return true;
  }
  return false;
}

function renderBoard(force) {
  if (!boardEl) return;
  const holding = quiz.active || quiz.showUntil > performance.now();
  const show = !!boardState.visible || holding;
  const title = boardState.title
    || ((quiz.active || quiz.result) ? "Lesson" : "Chalkboard");
  const question = (holding && quiz.question) ? `Q: ${quiz.question}` : "";
  const result = (holding && quiz.result) ? quiz.result : "";
  const signature = JSON.stringify([show, title, boardState.lines,
    question, result, quiz.ok, quiz.revealed]);
  if (!force && signature === boardState.drawn) return;
  boardState.drawn = signature;
  boardEl.hidden = !show;
  if (!show) {
    boardLinesEl.replaceChildren();
    boardResultEl.hidden = true;
    return;
  }
  boardTitleEl.textContent = title;
  const lines = boardState.lines.map((line) => {
    const item = document.createElement("li");
    item.textContent = line;
    return item;
  });
  if (question) {
    const item = document.createElement("li");
    item.className = "board-question";
    item.textContent = question;
    lines.push(item);
  }
  boardLinesEl.replaceChildren(...lines);
  boardResultEl.hidden = !result;
  boardResultEl.textContent = result;
  boardResultEl.className = "board-result "
    + (quiz.ok ? "correct" : (quiz.revealed ? "reveal" : "wrong"));
}

function renderQuiz(force) {
  if (!quizPanel) return;
  const show = quiz.active || quiz.showUntil > performance.now();
  const signature = JSON.stringify([show, quiz.active, quiz.question,
    quiz.result, quiz.ok, quiz.revealed]);
  if (!force && signature === quiz.drawn) return;
  quiz.drawn = signature;
  quizPanel.hidden = !show;
  // The fullscreen fitter makes room for this bar; a new question changes
  // its height, so refit once the browser has laid it out. The immediate
  // call sees the new height even when the fullscreen transition is still
  // settling; the frame call catches a late layout.
  if (document.body.classList.contains("head-full")) {
    fitFullHead();
    requestAnimationFrame(fitFullHead);
  }
  if (!show) return;
  quizQuestionEl.textContent = quiz.question;
  quizResultEl.textContent = quiz.result;
  quizResultEl.className = "quiz-result "
    + (quiz.result ? (quiz.ok ? "correct"
      : (quiz.revealed ? "reveal" : "wrong")) : "");
  quizRow.hidden = !quiz.active;
  if (!quiz.active) {
    quiz.focused = false;
    return;
  }
  if (!quiz.focused) {
    quiz.focused = true;
    setTimeout(() => {
      if (quiz.active && !quizPanel.hidden) {
        quizAnswerEl.focus({ preventScroll: true });
      }
    }, 50);
  }
}

function applyBoard(raw) {
  const data = raw && typeof raw === "object" ? raw : {};
  const title = String(data.title || "");
  const lines = Array.isArray(data.lines)
    ? data.lines.map((line) => String(line)).slice(0, 12) : [];
  const visible = !!data.visible;
  if (title === boardState.title && visible === boardState.visible
      && lines.length === boardState.lines.length
      && lines.every((line, i) => line === boardState.lines[i])) return;
  boardState.title = title;
  boardState.lines = lines;
  boardState.visible = visible;
  renderBoard();
}

function applyWide(on) {
  const want = !!on;
  const now = document.body.classList.contains("cartoon-wide");
  if (want === now) return;
  document.body.classList.toggle("cartoon-wide", want);
  if (wideBtn) {
    wideBtn.setAttribute("aria-pressed", want ? "true" : "false");
    wideBtn.textContent = want ? "Exit cartoon mode" : "Cartoon mode";
  }
  if (wideStateEl) {
    wideStateEl.textContent = want ? "Cartoon mode: wide stage" : "";
  }
  setTimeout(() => { fitFullHead(); }, 0);
}

function clearQuiz() {
  quiz.active = false;
  quiz.question = "";
  quiz.answers = [];
  quiz.correct = "";
  quiz.wrong = "";
  quiz.who = "adam";
  quiz.result = "";
  quiz.ok = false;
  quiz.revealed = false;
  quiz.showUntil = 0;
  quiz.deadline = 0;
  quiz.focused = false;
  clearTimeout(quiz.hideTimer);
  quiz.hideTimer = null;
  if (quizAnswerEl) quizAnswerEl.value = "";
  renderBoard(true);
  renderQuiz(true);
}

function startQuiz(step) {
  clearQuiz();
  quiz.active = true;
  quiz.question = String(step.ask || "").trim();
  quiz.answers = answerList(step.answer);
  quiz.correct = String(step.correct || "Correct!").trim();
  const answerText = quiz.answers.join(" or ");
  quiz.wrong = String(step.wrong || (answerText
    ? `Not quite. The answer is ${answerText}.`
    : "Not quite. Let me show you.")).trim();
  quiz.who = String(step.who || "adam").toLowerCase();
  const wait = Number(step.wait) || 0;
  quiz.deadline = performance.now()
    + (wait > 0 ? Math.min(120, Math.max(3, wait)) : 90) * 1000;
  quiz.focused = false;
  if (quizAnswerEl) quizAnswerEl.value = "";
  renderBoard(true);
  renderQuiz(true);
}

/* One chef, one cheer. The spoon goes up at once; the words come after
   the answer line has really ended, so the two voices never overlap.
   A new step cancels both. */
function chefCheer(ok, seconds) {
  if (!ok) return false;
  const chef = castState.chars.get("chef");
  if (!chef) return false;
  chef.mode = "lick";
  chef.modeLeft = 3.6;
  chef.feel = "happy";
  clearTimeout(chefCheerTimer);
  const step = castState.step;
  const length = Number(seconds) || 1.5;
  const wait = Math.max(700, length * 1000 + 350);
  const start = performance.now();
  const tick = () => {
    if (!castState.chars.has("chef") || castState.step !== step) {
      chefCheerTimer = null;
      return;
    }
    const waited = performance.now() - start;
    const clipVoice = castAudio && !castAudio.paused && !castAudio.ended;
    const browserVoice = castSpeechActive && !clipVoice;
    // Wait for the estimate, then for the answer clip itself. The caps
    // stop a stalled clip or a silent voice from holding the show.
    const cap = length * 1000 + (browserVoice ? 3000 : 12000);
    if (waited < wait || ((clipVoice || browserVoice) && waited < cap)) {
      const hold = performance.now() + 700;
      if (castState.stepUntil < hold) castState.stepUntil = hold;
      chefCheerTimer = setTimeout(tick, 120);
      return;
    }
    chefCheerTimer = null;
    playCastLine("chef", CHEF_CHEER_SAID, 1.8);
  };
  chefCheerTimer = setTimeout(tick, wait);
  return true;
}

function submitQuizAnswer(value, reveal) {
  if (!quiz.active) return;
  const given = String(value || "").trim();
  const revealNow = !!reveal;
  if (!given && !revealNow) return;
  const ok = !revealNow && answersMatch(given, quiz.answers);
  const answerText = quiz.answers.join(" or ");
  const line = revealNow
    ? (answerText ? `The answer is ${answerText}.` : "Here is the answer.")
    : (ok ? quiz.correct : quiz.wrong);
  const who = quiz.who || "adam";
  quiz.active = false;
  quiz.ok = ok;
  quiz.revealed = revealNow;
  quiz.result = line;
  // A card turns over to show the answer it was hiding.
  if (castState.card) castState.cardRevealed = true;
  quiz.showUntil = performance.now() + 7000;
  quiz.focused = false;
  if (quizAnswerEl) quizAnswerEl.value = "";
  const seconds = Math.max(1.6, Math.min(20, 1.0 + line.length * 0.07));
  // Chef Wardo cheers every right answer while he is on stage, so the
  // step holds long enough for his line after the answer line.
  const cheering = chefCheer(ok, seconds);
  const need = performance.now()
    + (cheering ? seconds + 2.6 : seconds) * 1000;
  if (castState.stepUntil < need) castState.stepUntil = need;
  clearTimeout(quiz.hideTimer);
  quiz.hideTimer = setTimeout(() => {
    quiz.result = "";
    quiz.showUntil = 0;
    renderBoard(true);
    renderQuiz(true);
  }, 7000);
  playCastLine(who, line, seconds);
  renderBoard(true);
  renderQuiz(true);
}

if (quizPanel) {
  quizPanel.addEventListener("submit", (event) => {
    event.preventDefault();
    if (quiz.active) submitQuizAnswer(quizAnswerEl.value);
  });
  const skip = $("#quiz-skip");
  if (skip) {
    skip.addEventListener("click", () => {
      if (quiz.active) submitQuizAnswer("", true);
    });
  }
}

if (wideBtn) {
  wideBtn.addEventListener("click", () => {
    const on = !document.body.classList.contains("cartoon-wide");
    applyWide(on);
    api("/api/wide", { method: "POST", body: { on } })
      .catch((e) => toast(`Cartoon mode failed: ${e.message}`, true));
  });
}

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

/* A show face for Adam comes from his own art: one of the mood pictures,
   or a folder animation for the faces that have none. */
function faceForFeel(feel) {
  const name = String(feel || "").toLowerCase();
  const moods = {
    happy: "happy", sad: "sad", angry: "angry", surprised: "surprised",
    scared: "stressed", wink: "wink", shrug: "shrug",
  };
  const anims = { silly: "sarcastic", thinking: "uncertain" };
  if (moods[name]) return { mood: moods[name], anim: "" };
  if (anims[name]) return { mood: "", anim: anims[name] };
  return null;
}

function applyHead(h) {
  if (!h) return;
  view.lastHead = h;
  applyBoard(h.board);
  applyWide(h.wide);
  const showFace = faceForFeel(castState.adamFeel);
  if (showFace) h = Object.assign({}, h, showFace);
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
  const speaking = !!h.speaking;
  /* A mood that has its own mouth frames holds its still picture while he
     speaks: its folder animation is full-body art with one fixed mouth,
     which would cover the moving one. An explicit tool animation (h.anim)
     still plays, exactly as before. */
  const holdMood = !!(speaking && !h.anim && h.mood &&
    ((face.mood_visemes || {})[String(h.mood).toLowerCase()] || null));
  const key = String((holdMood ? "" : (h.anim || h.mood)) || "")
    .toLowerCase();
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
      /* Start the frame clock now. animSteppedAt keeps the time of the
         last step of ANY animation, so without this the first tick of a
         new one is already overdue and frame one is dropped. A two-frame
         combo such as bow then showed only its last frame: it jumped
         instead of moving. */
      animSteppedAt = Date.now();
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

  const blinking = !freezeFace && !!view.blinkOn && !speaking;
  setLayer("face-blink", blinking ? face.blink : "");

  /* A mood picture is a whole body with its own face. When that mood has
     its own mouth frames, the mood stays up and the mouth frame goes over
     its head, so the expression and the lip sync run together. A mood
     without its own mouths still steps aside for the live viseme. */
  const moodKey = String(h.mood || "").toLowerCase();
  const moodUrl = (face.moods || {})[moodKey];
  const moodMouths = (face.mood_visemes || {})[moodKey] || null;
  const moodShown = !!(moodUrl && !isBaseAnim && !freezeFace);
  const visemes = (moodShown && moodMouths) || face.visemes || {};
  const liveViseme = !freezeFace && speaking && h.viseme
    ? (visemes[String(h.viseme).toUpperCase()] || "") : "";
  /* The resting portrait uses the dedicated closed mouth; a mood picture
     already has a mouth of its own, so it gets no closed mouth on top. */
  const visemeUrl = freezeFace ? ""
    : (liveViseme || ((!speaking && !blinking && !moodShown)
       ? (face.visemes || {}).M || "" : ""));
  setLayer("face-viseme", visemeUrl);

  /* Head-turn overlays while a blocking tool runs. */
  setLayer("face-turn",
    (h.tool_wait && !freezeFace) ? (face.turn || {})["1"] : "");

  setLayer("face-mood",
    (moodShown && (!liveViseme || moodMouths)) ? moodUrl : "");

  if (frames.length && (!isBaseAnim || comboBase) &&
      (!freezeFace || comboBase)) {
    setLayer("face-anim", frames[view.animIdx % frames.length]);
  } else {
    setLayer("face-anim", "");
  }

  /* The kit is a worn set, not a body frame. Each item is one transparent
     layer; the page paints the set over whatever body, mood or animation is
     showing, so a mood cannot undress him. The staff is under the body. */
  const kit = face.kit || {};
  const worn = new Set((h.equipment || []).map((x) => String(x).toLowerCase()));
  setLayer("face-kit-staff", worn.has("staff") ? kit.staff : "");
  setLayer("face-kit-coat", worn.has("coat") ? kit.coat : "");
  setLayer("face-kit-keys", worn.has("keys") ? kit.keys : "");
  setLayer("face-kit-hat", worn.has("hat") ? kit.hat : "");
  /* The head-tilt moods tip the head a few degrees about the neck; the hat
     layer tips the same way, so its brim and crest hole stay on the head. */
  const HAT_TILT = { uncertain: -3, sarcastic: 4, shrug: -1, stressed: -2 };
  const tiltName = (h.mood && HAT_TILT[h.mood] !== undefined) ? h.mood
    : ((h.anim && HAT_TILT[h.anim] !== undefined) ? h.anim : "");
  const hatLayer = document.getElementById("face-kit-hat");
  if (hatLayer) {
    hatLayer.style.transformOrigin = "50% 14.7%";
    hatLayer.style.transform = tiltName
      ? `rotate(${HAT_TILT[tiltName]}deg)` : "";
  }

  applyCartoon(h);
  applyCast(h);
  applyHeadFacts(h);
}


/* ------------------------------------------------------------------ */
/* cartoon stage                                                       */
/* ------------------------------------------------------------------ */

/* Adam's CartoonPlugin sets two stage fields on the head state: `scene`
   names a background and `motion` names a looping body move. The
   background is painted here on a canvas, so a scene ships no picture;
   the motion is the transform cycle in app.css on #face-body. `frames`
   quantises that cycle with steps(), so 1 is smooth and 24 is a
   film-like rate. The page's Motion option and reduced-motion setting
   both stop the stage. */

const MOTION_SECONDS = {
  idle: 4.2, walk: 1.1, run: 0.7, hop: 0.95,
  dance: 1.4, float: 5.0, shake: 0.4, strut: 1.05,
  wave: 1.6, bow: 1.8, spin: 1.2, sit: 2.4, cast: 2.2, bark: 1.1,
};

const cartoon = {
  canvas: null, ctx: null, parts: null, scene: "", motion: "",
  motionSpeed: 1, motionFrames: 24, spriteKey: "",
  speed: 1, time: 0, last: 0, raf: 0,
  width: 0, height: 0, dpr: 1,
  headScene: "", headSpeed: 1,   // the stage's own scene, for after a show
};

function clampRate(value) {
  const rate = Number(value);
  if (!Number.isFinite(rate) || rate <= 0) return 1;
  return Math.min(4, Math.max(0.1, rate));
}

/* A tiny seeded generator: the same scene always gets the same skyline
   and the same star field, so a scene does not reshuffle on every load. */
function seedRandom(seed) {
  let state = (seed >>> 0) || 1;
  return () => {
    state = (state * 1664525 + 1013904223) >>> 0;
    return state / 4294967296;
  };
}

function sceneParts(name) {
  const chars = Array.from(String(name || "sky"));
  const rand = seedRandom(chars.reduce((n, ch) => n + ch.charCodeAt(0), 11));
  const parts = {
    clouds: [], stars: [], flakes: [], drops: [], trees: [],
    bits: [], buildings: [], gulls: [],
  };
  for (let i = 0; i < 8; i += 1) {
    parts.clouds.push({ x: rand(), y: 0.05 + rand() * 0.30,
      s: 0.55 + rand() * 0.9, v: 0.004 + rand() * 0.010 });
  }
  for (let i = 0; i < 90; i += 1) {
    parts.stars.push({ x: rand(), y: rand() * 0.82,
      r: 0.4 + rand() * 1.2, p: rand() * 6.28 });
  }
  for (let i = 0; i < 90; i += 1) {
    parts.flakes.push({ x: rand(), y: rand(), r: 0.8 + rand() * 2.0,
      v: 0.02 + rand() * 0.05, p: rand() * 6.28 });
  }
  for (let i = 0; i < 120; i += 1) {
    parts.drops.push({ x: rand(), y: rand(), v: 0.35 + rand() * 0.55,
      l: 0.02 + rand() * 0.04 });
  }
  for (let i = 0; i < 14; i += 1) {
    parts.trees.push({ x: rand(), h: 0.24 + rand() * 0.34,
      w: 0.02 + rand() * 0.03, v: 0.012 + rand() * 0.03 });
  }
  for (let i = 0; i < 26; i += 1) {
    parts.bits.push({ x: rand(), y: rand(), r: 0.7 + rand() * 2.2,
      v: 0.02 + rand() * 0.07, p: rand() * 6.28 });
  }
  for (let i = 0; i < 16; i += 1) {
    parts.buildings.push({ x: rand(), w: 0.04 + rand() * 0.07,
      h: 0.12 + rand() * 0.34, seed: Math.floor(rand() * 1000),
      far: i % 2 === 0 });
  }
  for (let i = 0; i < 3; i += 1) {
    parts.gulls.push({ x: rand(), y: 0.12 + rand() * 0.14,
      s: 0.6 + rand() * 0.7, v: 0.01 + rand() * 0.02 });
  }
  return parts;
}

function paintSky(c, w, h, stops) {
  const grad = c.createLinearGradient(0, 0, 0, h);
  for (const [at, color] of stops) grad.addColorStop(at, color);
  c.fillStyle = grad;
  c.fillRect(0, 0, w, h);
}

function paintSun(c, x, y, r, core) {
  const glow = c.createRadialGradient(x, y, r * 0.2, x, y, r * 3.4);
  glow.addColorStop(0, "rgba(255, 241, 176, 0.85)");
  glow.addColorStop(1, "rgba(255, 241, 176, 0)");
  c.fillStyle = glow;
  c.beginPath();
  c.arc(x, y, r * 3.4, 0, Math.PI * 2);
  c.fill();
  c.fillStyle = core;
  c.beginPath();
  c.arc(x, y, r, 0, Math.PI * 2);
  c.fill();
}

function paintClouds(c, w, h, t, list, color, alpha) {
  c.save();
  c.globalAlpha = alpha;
  c.fillStyle = color;
  for (const cloud of list) {
    const x = ((((cloud.x + t * cloud.v) % 1.3) + 1.3) % 1.3 - 0.15) * w;
    const y = cloud.y * h;
    const s = Math.max(4, cloud.s * h * 0.055);
    c.beginPath();
    c.arc(x, y, s, 0, Math.PI * 2);
    c.arc(x + s * 1.05, y - s * 0.35, s * 0.72, 0, Math.PI * 2);
    c.arc(x + s * 1.95, y, s * 0.85, 0, Math.PI * 2);
    c.arc(x + s * 0.95, y + s * 0.35, s * 0.75, 0, Math.PI * 2);
    c.fill();
  }
  c.restore();
}

function paintHills(c, w, h, list) {
  for (const [color, base, amp] of list) {
    c.fillStyle = color;
    c.beginPath();
    c.ellipse(w * 0.5, h * (base + amp), w * 0.95, h * amp * 1.8,
      0, Math.PI, 0);
    c.lineTo(w, h);
    c.lineTo(0, h);
    c.closePath();
    c.fill();
  }
}

function paintStars(c, w, h, t, list, alpha) {
  for (const star of list) {
    const twinkle = 0.35 + 0.65 * Math.abs(Math.sin(t * 1.1 + star.p));
    c.globalAlpha = alpha * twinkle;
    c.fillStyle = "#ffffff";
    c.beginPath();
    c.arc(star.x * w, star.y * h, star.r, 0, Math.PI * 2);
    c.fill();
  }
  c.globalAlpha = 1;
}

/* Every scene paints the full frame. Adam covers the middle, so detail
   sits near the top and the bottom and stays readable behind him. */
const SCENE_DRAW = {
  sky(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#4fb0f0"], [0.55, "#a8ddff"], [1, "#eaf7ff"]]);
    paintSun(c, w * 0.80, h * 0.17, h * 0.075, "#fff8cf");
    paintClouds(c, w, h, t, p.clouds, "#ffffff", 0.85);
    paintHills(c, w, h, [["#8fd06b", 0.83, 0.10], ["#5aa63f", 0.90, 0.14]]);
  },

  sunset(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#3d2b63"], [0.34, "#c8577a"],
      [0.62, "#ff9a5a"], [1, "#2a1a33"]]);
    paintSun(c, w * 0.50, h * 0.56, h * 0.11, "#ffe1a1");
    paintClouds(c, w, h, t * 0.6, p.clouds, "#6a3a63", 0.55);
    paintHills(c, w, h, [["#24142e", 0.88, 0.09]]);
  },

  night(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#070a20"], [0.6, "#141c3f"], [1, "#1f2a52"]]);
    paintStars(c, w, h, t, p.stars, 0.95);
    c.fillStyle = "#f6f0d0";
    c.beginPath();
    c.arc(w * 0.78, h * 0.15, h * 0.06, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = "#141c3f";
    c.beginPath();
    c.arc(w * 0.805, h * 0.135, h * 0.05, 0, Math.PI * 2);
    c.fill();
    paintHills(c, w, h, [["#0c1129", 0.86, 0.10]]);
  },

  city(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#1b2a4a"], [0.45, "#4a4a7a"],
      [0.76, "#d8805c"], [1, "#2a2036"]]);
    for (const layer of [1, 0]) {
      for (const block of p.buildings) {
        if ((layer === 1) !== block.far) continue;
        const bw = block.w * w;
        const bh = block.h * h * (layer ? 0.8 : 1);
        const x = block.x * (w - bw);
        c.fillStyle = layer ? "#28314d" : "#171c2e";
        c.fillRect(x, h - bh, bw, bh);
        const cols = Math.max(1, Math.floor(bw / Math.max(6, w * 0.014)));
        const rows = Math.max(2, Math.floor(bh / Math.max(7, h * 0.026)));
        for (let r = 0; r < rows; r += 1) {
          for (let col = 0; col < cols; col += 1) {
            const on = ((block.seed + r * 7 + col * 13) % 7) < 3;
            if (!on) continue;
            const pulse = 0.72 + 0.28 * Math.sin(t * 0.9 + col + r);
            c.globalAlpha = layer ? 0.35 * pulse : 0.85 * pulse;
            c.fillStyle = "#ffd98a";
            const wx = x + (col + 0.5) * bw / cols - bw / cols * 0.16;
            const wy = h - bh + (r + 0.6) * bh / rows - bh / rows * 0.18;
            c.fillRect(wx, wy, bw / cols * 0.32, bh / rows * 0.36);
          }
        }
        c.globalAlpha = 1;
      }
    }
    c.fillStyle = "#0d1018";
    c.fillRect(0, h * 0.955, w, h * 0.045);
    const car = ((t * 0.09) % 1.2) * w;
    c.fillStyle = "#ffe9a8";
    c.beginPath();
    c.arc(car, h * 0.972, Math.max(1.4, h * 0.006), 0, Math.PI * 2);
    c.fill();
    c.fillStyle = "#ff6b6b";
    c.beginPath();
    c.arc((car + w * 0.55) % w, h * 0.982, Math.max(1.2, h * 0.005),
      0, Math.PI * 2);
    c.fill();
  },

  space(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#04030c"], [1, "#0b0a1e"]]);
    const nebula = c.createRadialGradient(w * 0.7, h * 0.3, 0,
      w * 0.7, h * 0.3, w * 0.6);
    nebula.addColorStop(0, "rgba(120, 70, 190, 0.35)");
    nebula.addColorStop(1, "rgba(120, 70, 190, 0)");
    c.fillStyle = nebula;
    c.fillRect(0, 0, w, h);
    for (const star of p.stars) {
      const x = (((star.x + t * 0.004) % 1) + 1) % 1;
      c.globalAlpha = 0.4 + 0.6 * Math.abs(Math.sin(t * 0.8 + star.p));
      c.fillStyle = "#dfe8ff";
      c.beginPath();
      c.arc(x * w, star.y * h, star.r, 0, Math.PI * 2);
      c.fill();
    }
    c.globalAlpha = 1;
    const px = w * 0.24, py = h * 0.30, pr = h * 0.095;
    c.fillStyle = "#4761b8";
    c.beginPath();
    c.arc(px, py, pr, 0, Math.PI * 2);
    c.fill();
    c.strokeStyle = "rgba(190, 208, 255, 0.75)";
    c.lineWidth = Math.max(1, h * 0.008);
    c.save();
    c.translate(px, py);
    c.rotate(-0.35);
    c.beginPath();
    c.ellipse(0, 0, pr * 1.8, pr * 0.42, 0, 0, Math.PI * 2);
    c.stroke();
    c.restore();
  },

  beach(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#4fb8f0"], [0.42, "#bfe9ff"],
      [0.55, "#2a9dd6"], [0.75, "#1a6f9e"], [1, "#0e4f74"]]);
    paintSun(c, w * 0.78, h * 0.16, h * 0.07, "#fff4be");
    for (let i = 0; i < 8; i += 1) {
      const base = 0.58 + i * 0.045;
      const y = h * base;
      c.strokeStyle = `rgba(255, 255, 255, ${0.34 - i * 0.025})`;
      c.lineWidth = Math.max(1, h * 0.004);
      c.beginPath();
      for (let x = 0; x <= w; x += Math.max(4, w / 40)) {
        const wobble = Math.sin(x / w * 7 + t * (0.8 + i * 0.12) + i) * h * 0.006;
        if (x === 0) c.moveTo(x, y + wobble);
        else c.lineTo(x, y + wobble);
      }
      c.stroke();
    }
    c.strokeStyle = "rgba(20, 30, 50, 0.55)";
    c.lineWidth = Math.max(1, h * 0.005);
    for (const gull of p.gulls) {
      const x = (((gull.x + t * gull.v) % 1.2) - 0.1) * w;
      const y = gull.y * h + Math.sin(t + gull.x * 9) * h * 0.01;
      const s = gull.s * h * 0.018;
      c.beginPath();
      c.arc(x - s, y, s, Math.PI * 1.1, Math.PI * 1.9);
      c.arc(x + s, y, s, Math.PI * 1.1, Math.PI * 1.9);
      c.stroke();
    }
  },

  forest(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#0d2c1c"], [0.7, "#123726"], [1, "#0a1a12"]]);
    c.save();
    c.globalAlpha = 0.10;
    c.fillStyle = "#eaffd0";
    for (let i = 0; i < 3; i += 1) {
      c.beginPath();
      c.moveTo(w * (0.2 + i * 0.3), 0);
      c.lineTo(w * (0.32 + i * 0.3), 0);
      c.lineTo(w * (0.52 + i * 0.3), h);
      c.lineTo(w * (0.36 + i * 0.3), h);
      c.closePath();
      c.fill();
    }
    c.restore();
    for (const tree of p.trees) {
      const x = ((((tree.x - t * tree.v) % 1.2) + 1.2) % 1.2 - 0.1) * w;
      const th = tree.h * h;
      c.fillStyle = "#0a1d12";
      c.fillRect(x, h - th * 0.55, Math.max(2, tree.w * w), th * 0.55);
      c.fillStyle = "#17452b";
      c.beginPath();
      c.arc(x + tree.w * w * 0.5, h - th * 0.62, th * 0.20, 0, Math.PI * 2);
      c.arc(x + tree.w * w * 0.5 - th * 0.12, h - th * 0.50, th * 0.15, 0, Math.PI * 2);
      c.arc(x + tree.w * w * 0.5 + th * 0.12, h - th * 0.50, th * 0.15, 0, Math.PI * 2);
      c.fill();
    }
    for (const bit of p.bits) {
      const x = (bit.x + Math.sin(t * 0.5 + bit.p) * 0.03) * w;
      const y = (bit.y + Math.cos(t * 0.4 + bit.p) * 0.02) * h;
      const glow = c.createRadialGradient(x, y, 0, x, y, bit.r * 5);
      glow.addColorStop(0, "rgba(210, 255, 150, 0.85)");
      glow.addColorStop(1, "rgba(210, 255, 150, 0)");
      c.fillStyle = glow;
      c.beginPath();
      c.arc(x, y, bit.r * 5, 0, Math.PI * 2);
      c.fill();
    }
  },

  storm(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#1a1e2a"], [0.6, "#2b3240"], [1, "#141822"]]);
    paintClouds(c, w, h, t * 1.6, p.clouds, "#4a5364", 0.42);
    c.strokeStyle = "rgba(190, 215, 255, 0.5)";
    c.lineWidth = Math.max(1, h * 0.0026);
    c.beginPath();
    for (const drop of p.drops) {
      const y = (((drop.y + t * drop.v) % 1) + 1) % 1;
      const x = (drop.x + y * 0.06) % 1;
      c.moveTo(x * w, y * h);
      c.lineTo(x * w + h * 0.004, y * h + drop.l * h);
    }
    c.stroke();
    const flash = Math.max(0, Math.sin(t * 0.9) - 0.988) * 26;
    if (flash > 0.02) {
      c.fillStyle = `rgba(235, 245, 255, ${Math.min(0.5, flash)})`;
      c.fillRect(0, 0, w, h);
    }
  },

  snow(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#8aa6c4"], [0.7, "#c5d8ea"], [1, "#eaf2f8"]]);
    paintHills(c, w, h, [["#dbe9f4", 0.80, 0.10], ["#f2f8fd", 0.88, 0.12]]);
    c.fillStyle = "#ffffff";
    for (const flake of p.flakes) {
      const y = (((flake.y + t * flake.v) % 1) + 1) % 1;
      const x = (flake.x + Math.sin(t * 0.8 + flake.p) * 0.02) % 1;
      c.globalAlpha = 0.55 + 0.45 * Math.abs(Math.sin(flake.p + t));
      c.beginPath();
      c.arc(x * w, y * h, flake.r, 0, Math.PI * 2);
      c.fill();
    }
    c.globalAlpha = 1;
  },

  disco(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#12061f"], [1, "#05030a"]]);
    const hues = ["#ff4d94", "#4dd2ff", "#ffe14d", "#8c4dff", "#4dff9e"];
    c.save();
    c.globalCompositeOperation = "lighter";
    for (let i = 0; i < 5; i += 1) {
      const angle = t * 0.5 + i * Math.PI / 2.5;
      const spread = 0.22;
      c.fillStyle = hues[i];
      c.globalAlpha = 0.14;
      c.beginPath();
      c.moveTo(w * 0.5, -h * 0.05);
      c.lineTo(w * 0.5 + Math.sin(angle - spread) * w, h * 1.1);
      c.lineTo(w * 0.5 + Math.sin(angle + spread) * w, h * 1.1);
      c.closePath();
      c.fill();
    }
    c.restore();
    for (let i = 0; i < 5; i += 1) {
      c.globalAlpha = 0.35 + 0.25 * Math.sin(t * 2 + i);
      c.fillStyle = hues[i];
      c.beginPath();
      c.ellipse(w * (0.12 + i * 0.19), h * 0.955, w * 0.09, h * 0.022,
        0, 0, Math.PI * 2);
      c.fill();
    }
    for (const bit of p.bits) {
      c.globalAlpha = 0.4 + 0.5 * Math.abs(Math.sin(t * 1.8 + bit.p));
      c.fillStyle = "#ffffff";
      c.beginPath();
      c.arc(bit.x * w, bit.y * h * 0.7, bit.r * 0.8, 0, Math.PI * 2);
      c.fill();
    }
    c.globalAlpha = 1;
  },

  stage(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#330a12"], [0.7, "#1c060c"], [1, "#12040a"]]);
    c.fillStyle = "#4a0b16";
    c.fillRect(0, 0, w * 0.20, h);
    c.fillRect(w * 0.80, 0, w * 0.20, h);
    c.strokeStyle = "rgba(0, 0, 0, 0.35)";
    c.lineWidth = Math.max(1, w * 0.006);
    for (let i = 1; i < 5; i += 1) {
      c.beginPath();
      c.moveTo(w * 0.04 * i, 0);
      c.lineTo(w * 0.04 * i, h);
      c.stroke();
      c.beginPath();
      c.moveTo(w * (0.80 + 0.04 * i), 0);
      c.lineTo(w * (0.80 + 0.04 * i), h);
      c.stroke();
    }
    const spot = c.createRadialGradient(w * 0.5, h * 0.34, 0,
      w * 0.5, h * 0.34, w * 0.42);
    spot.addColorStop(0, `rgba(255, 246, 214, ${0.20 + 0.05 * Math.sin(t)})`);
    spot.addColorStop(1, "rgba(255, 246, 214, 0)");
    c.fillStyle = spot;
    c.fillRect(0, 0, w, h);
    c.fillStyle = "#2a0a10";
    c.fillRect(0, h * 0.94, w, h * 0.06);
    c.fillStyle = "rgba(255, 220, 170, 0.10)";
    c.beginPath();
    c.ellipse(w * 0.5, h * 0.955, w * 0.24, h * 0.02, 0, 0, Math.PI * 2);
    c.fill();
  },

  grid(c, w, h, t) {
    paintSky(c, w, h, [[0, "#160a33"], [0.5, "#5b1a6e"],
      [0.62, "#1a0a2e"], [1, "#0b0418"]]);
    const horizon = h * 0.62;
    const sunX = w * 0.5, sunY = h * 0.42, sunR = h * 0.13;
    const sunGrad = c.createLinearGradient(0, sunY - sunR, 0, sunY + sunR);
    sunGrad.addColorStop(0, "#ffd36e");
    sunGrad.addColorStop(1, "#ff3d81");
    c.fillStyle = sunGrad;
    c.beginPath();
    c.arc(sunX, sunY, sunR, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = "#1a0a2e";
    for (let i = 0; i < 6; i += 1) {
      const y = sunY + sunR * (0.05 + i * 0.16);
      c.fillRect(sunX - sunR, y, sunR * 2, sunR * 0.045 + i * sunR * 0.012);
    }
    c.strokeStyle = "rgba(255, 60, 200, 0.35)";
    c.lineWidth = 1;
    c.beginPath();
    for (let i = -10; i <= 10; i += 1) {
      c.moveTo(w * 0.5, horizon);
      c.lineTo(w * 0.5 + i * w * 0.1, h);
    }
    c.stroke();
    const phase = (t * 0.55) % 1;
    c.beginPath();
    for (let i = 0; i < 14; i += 1) {
      const f = ((i + phase) / 14);
      const y = horizon + (h - horizon) * f * f;
      c.moveTo(0, y);
      c.lineTo(w, y);
    }
    c.stroke();
  },

  lava(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#1a0605"], [0.55, "#4a0f08"], [1, "#8c2208"]]);
    c.fillStyle = "rgba(255, 120, 40, 0.55)";
    c.beginPath();
    c.ellipse(w * 0.5, h * 1.02, w * 0.62, h * 0.10,
      0, 0, Math.PI * 2);
    c.fill();
    for (const bit of p.bits) {
      const y = 1 - (((bit.y + t * bit.v) % 1) + 1) % 1;
      const x = (bit.x + Math.sin(t * 0.7 + bit.p) * 0.02) * w;
      const glow = c.createRadialGradient(x, y * h, 0, x, y * h, bit.r * 9);
      glow.addColorStop(0, "rgba(255, 200, 90, 0.95)");
      glow.addColorStop(0.4, "rgba(255, 110, 40, 0.45)");
      glow.addColorStop(1, "rgba(255, 60, 20, 0)");
      c.fillStyle = glow;
      c.beginPath();
      c.arc(x, y * h, bit.r * 9, 0, Math.PI * 2);
      c.fill();
    }
  },
  /* Story backgrounds: a place a scene can be acted out in. */
  classroom(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#f6ead0"], [0.60, "#e9d8b6"],
      [0.61, "#c79a63"], [1, "#a97c4a"]]);
    const wx = w * 0.06, wy = h * 0.09, ww = w * 0.30, wh = h * 0.30;
    const glass = c.createLinearGradient(0, wy, 0, wy + wh);
    glass.addColorStop(0, "#7fc0f0");
    glass.addColorStop(1, "#d6ecfb");
    c.fillStyle = glass;
    c.fillRect(wx, wy, ww, wh);
    c.fillStyle = "#fff6c9";
    c.beginPath();
    c.arc(wx + ww * 0.72, wy + wh * 0.28, wh * 0.13, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = "#8fd06b";
    c.fillRect(wx, wy + wh * 0.74, ww, wh * 0.26);
    c.strokeStyle = "#f8f4ea";
    c.lineWidth = Math.max(3, w * 0.012);
    c.strokeRect(wx, wy, ww, wh);
    c.beginPath();
    c.moveTo(wx + ww / 2, wy);
    c.lineTo(wx + ww / 2, wy + wh);
    c.moveTo(wx, wy + wh / 2);
    c.lineTo(wx + ww, wy + wh / 2);
    c.stroke();
    c.fillStyle = "#ffffff";
    c.fillRect(w * 0.63, h * 0.13, w * 0.24, h * 0.17);
    c.strokeStyle = "#c88a4a";
    c.lineWidth = Math.max(1.5, w * 0.006);
    c.strokeRect(w * 0.63, h * 0.13, w * 0.24, h * 0.17);
    c.fillStyle = "#e84545";
    starShape(c, w * 0.75, h * 0.215, w * 0.045, w * 0.020, 5);
    c.fill();
    c.fillStyle = "#ffffff";
    c.beginPath();
    c.arc(w * 0.55, h * 0.10, Math.max(5, h * 0.022), 0, Math.PI * 2);
    c.fill();
    c.strokeStyle = "#3a2a1a";
    c.lineWidth = Math.max(1.4, h * 0.004);
    c.beginPath();
    c.moveTo(w * 0.55, h * 0.10);
    c.lineTo(w * 0.55, h * 0.085);
    c.moveTo(w * 0.55, h * 0.10);
    c.lineTo(w * 0.562, h * 0.10);
    c.stroke();
  },

  castle(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#2a231e"], [0.7, "#1c1815"], [1, "#100d0b"]]);
    for (let row = 0; row < 10; row += 1) {
      const y = h * (0.03 + row * 0.072);
      for (let col = -1; col < 7; col += 1) {
        const x = w * (col * 0.16 + (row % 2 ? 0.08 : 0));
        c.fillStyle = (row + col) % 3 ? "#3b332c" : "#453b33";
        c.fillRect(x + w * 0.005, y, w * 0.148, h * 0.062);
      }
    }
    for (const bx of [0.16, 0.84]) {
      c.fillStyle = "#8c1f2b";
      c.beginPath();
      c.moveTo(w * bx - w * 0.06, h * 0.05);
      c.lineTo(w * bx + w * 0.06, h * 0.05);
      c.lineTo(w * bx + w * 0.06, h * 0.33);
      c.lineTo(w * bx, h * 0.39);
      c.lineTo(w * bx - w * 0.06, h * 0.33);
      c.closePath();
      c.fill();
      c.fillStyle = "#e8c26a";
      starShape(c, w * bx, h * 0.17, w * 0.03, w * 0.013, 5);
      c.fill();
    }
    for (const tx of [0.30, 0.70]) {
      const flick = 0.82 + 0.18 * Math.sin(t * 7 + tx * 10);
      const glow = c.createRadialGradient(w * tx, h * 0.30, 0,
        w * tx, h * 0.30, h * 0.13 * flick);
      glow.addColorStop(0, "rgba(255, 190, 90, 0.50)");
      glow.addColorStop(1, "rgba(255, 190, 90, 0)");
      c.fillStyle = glow;
      c.beginPath();
      c.arc(w * tx, h * 0.30, h * 0.13 * flick, 0, Math.PI * 2);
      c.fill();
      c.fillStyle = "#4a3a2a";
      c.fillRect(w * tx - w * 0.008, h * 0.31, w * 0.016, h * 0.05);
      c.fillStyle = "#ffd27a";
      c.beginPath();
      c.ellipse(w * tx, h * 0.295, w * 0.012, h * 0.028 * flick,
        0, 0, Math.PI * 2);
      c.fill();
    }
    c.fillStyle = "#120f0d";
    c.fillRect(0, h * 0.90, w, h * 0.10);
  },

  bedroom(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#3b3358"], [0.6, "#4a4068"],
      [0.61, "#3a2f45"], [1, "#241d2c"]]);
    c.globalAlpha = 0.10;
    c.fillStyle = "#ffffff";
    for (let i = 0; i < 12; i += 1) {
      c.fillRect(w * (i * 0.085), 0, w * 0.03, h * 0.6);
    }
    c.globalAlpha = 1;
    const wx = w * 0.06, wy = h * 0.10, ww = w * 0.26, wh = h * 0.26;
    c.fillStyle = "#101a34";
    c.fillRect(wx, wy, ww, wh);
    c.fillStyle = "#f6f0d0";
    c.beginPath();
    c.arc(wx + ww * 0.60, wy + wh * 0.34, wh * 0.16, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = "#101a34";
    c.beginPath();
    c.arc(wx + ww * 0.70, wy + wh * 0.27, wh * 0.13, 0, Math.PI * 2);
    c.fill();
    c.strokeStyle = "#d8d2e2";
    c.lineWidth = Math.max(2, w * 0.006);
    c.strokeRect(wx, wy, ww, wh);
    c.fillStyle = "#6b4a7a";
    c.fillRect(w * 0.62, h * 0.52, w * 0.30, h * 0.22);
    c.fillStyle = "#9a76b0";
    c.fillRect(w * 0.62, h * 0.56, w * 0.30, h * 0.10);
    c.fillStyle = "#f2e9f7";
    c.fillRect(w * 0.66, h * 0.50, w * 0.16, h * 0.08);
    c.fillStyle = "#3a3040";
    c.fillRect(w * 0.135, h * 0.44, w * 0.018, h * 0.12);
    const lamp = c.createRadialGradient(w * 0.145, h * 0.43, 0,
      w * 0.145, h * 0.43, h * 0.16);
    lamp.addColorStop(0, "rgba(255, 214, 140, 0.45)");
    lamp.addColorStop(1, "rgba(255, 214, 140, 0)");
    c.fillStyle = lamp;
    c.beginPath();
    c.arc(w * 0.145, h * 0.43, h * 0.16, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = "#ffd88a";
    c.beginPath();
    c.moveTo(w * 0.095, h * 0.44);
    c.lineTo(w * 0.195, h * 0.44);
    c.lineTo(w * 0.178, h * 0.375);
    c.lineTo(w * 0.112, h * 0.375);
    c.closePath();
    c.fill();
  },

  kitchen(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#f2e3cf"], [0.55, "#e6d3ba"],
      [0.56, "#c9a97f"], [1, "#a8875c"]]);
    c.strokeStyle = "rgba(255, 255, 255, 0.5)";
    c.lineWidth = Math.max(1, w * 0.003);
    for (let x = 0; x < w; x += w * 0.09) {
      c.beginPath();
      c.moveTo(x, 0);
      c.lineTo(x, h * 0.5);
      c.stroke();
    }
    for (let y = 0; y < h * 0.5; y += h * 0.06) {
      c.beginPath();
      c.moveTo(0, y);
      c.lineTo(w, y);
      c.stroke();
    }
    c.fillStyle = "#8a5a30";
    c.fillRect(w * 0.05, h * 0.31, w * 0.42, h * 0.02);
    const jars = ["#e84545", "#f2c744", "#3fa757", "#3b7dd8"];
    jars.forEach((color, i) => {
      const jx = w * (0.08 + i * 0.095);
      c.fillStyle = color;
      c.fillRect(jx, h * 0.23, w * 0.055, h * 0.075);
      c.fillStyle = "#f8f4ea";
      c.fillRect(jx, h * 0.21, w * 0.055, h * 0.02);
    });
    c.fillStyle = "#bfe4fb";
    c.fillRect(w * 0.62, h * 0.10, w * 0.28, h * 0.24);
    c.strokeStyle = "#f8f4ea";
    c.lineWidth = Math.max(2.5, w * 0.011);
    c.strokeRect(w * 0.62, h * 0.10, w * 0.28, h * 0.24);
    c.beginPath();
    c.moveTo(w * 0.76, h * 0.10);
    c.lineTo(w * 0.76, h * 0.34);
    c.stroke();
    c.fillStyle = "#4a4a55";
    c.fillRect(w * 0.28, h * 0.74, w * 0.40, h * 0.045);
    c.fillStyle = "#c0392b";
    c.beginPath();
    c.arc(w * 0.42, h * 0.72, w * 0.048, Math.PI, 0);
    c.fill();
    c.strokeStyle = "rgba(255, 255, 255, 0.45)";
    c.lineWidth = Math.max(1.5, h * 0.005);
    for (const dx of [-0.02, 0.02]) {
      c.beginPath();
      c.moveTo(w * (0.42 + dx), h * 0.68);
      c.quadraticCurveTo(w * (0.42 + dx * 2.2),
        h * (0.64 + 0.03 * Math.sin(t * 2 + dx * 20)),
        w * (0.42 + dx), h * 0.60);
      c.stroke();
    }
  },

  garden(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#63b8f0"], [0.45, "#bfe7ff"],
      [0.46, "#6bbd55"], [1, "#3f8f3a"]]);
    paintSun(c, w * 0.80, h * 0.15, h * 0.07, "#fff6c9");
    paintClouds(c, w, h, t, p.clouds, "#ffffff", 0.75);
    c.fillStyle = "#f8f4ea";
    for (let i = 0; i < 14; i += 1) {
      c.fillRect(w * (0.01 + i * 0.074), h * 0.41, w * 0.026, h * 0.14);
    }
    c.fillRect(0, h * 0.455, w, h * 0.016);
    c.fillRect(0, h * 0.515, w, h * 0.016);
    const petals = ["#ff7aa8", "#ffd34d", "#c98bff", "#ff9a5a"];
    for (let row = 0; row < 3; row += 1) {
      for (let i = 0; i < 9; i += 1) {
        const x = w * (0.05 + i * 0.108 + (row % 2 ? 0.04 : 0));
        const y = h * (0.75 + row * 0.072);
        c.strokeStyle = "#2f7a33";
        c.lineWidth = Math.max(1.5, h * 0.005);
        c.beginPath();
        c.moveTo(x, y + h * 0.055);
        c.lineTo(x, y);
        c.stroke();
        c.fillStyle = petals[(i + row) % petals.length];
        c.beginPath();
        c.arc(x, y, Math.max(3, h * 0.016), 0, Math.PI * 2);
        c.fill();
      }
    }
    c.fillStyle = "#5b3a1e";
    c.fillRect(w * 0.87, h * 0.28, w * 0.045, h * 0.30);
    c.fillStyle = "#2f7a33";
    c.beginPath();
    c.arc(w * 0.89, h * 0.26, h * 0.10, 0, Math.PI * 2);
    c.fill();
  },

  market(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#2a2a55"], [0.5, "#7a4a72"],
      [0.62, "#e88a5a"], [0.64, "#4a3040"], [1, "#221a22"]]);
    paintStars(c, w, h, t, p.stars, 0.45);
    const stalls = [[0.05, "#e84545"], [0.36, "#3b7dd8"], [0.67, "#3fa757"]];
    for (const [sx, color] of stalls) {
      for (let i = 0; i < 5; i += 1) {
        c.fillStyle = i % 2 ? "#f8f4ea" : color;
        c.fillRect(w * (sx + i * 0.054), h * 0.29, w * 0.054, h * 0.07);
      }
      c.fillStyle = "#8a5a30";
      c.fillRect(w * sx, h * 0.44, w * 0.265, h * 0.11);
      c.fillStyle = "#6b4422";
      c.fillRect(w * sx, h * 0.55, w * 0.265, h * 0.03);
      const goods = ["#ffd34d", "#e84545", "#3fa757"];
      goods.forEach((tint, i) => {
        c.fillStyle = tint;
        c.beginPath();
        c.arc(w * (sx + 0.06 + i * 0.07), h * 0.42, Math.max(3, h * 0.014),
          0, Math.PI * 2);
        c.fill();
      });
    }
    c.fillStyle = "#1b141b";
    c.fillRect(0, h * 0.60, w, h * 0.40);
    for (const lx of [0.22, 0.78]) {
      const glow = c.createRadialGradient(w * lx, h * 0.24, 0,
        w * lx, h * 0.24, h * 0.10);
      glow.addColorStop(0, "rgba(255, 220, 140, 0.42)");
      glow.addColorStop(1, "rgba(255, 220, 140, 0)");
      c.fillStyle = glow;
      c.beginPath();
      c.arc(w * lx, h * 0.24, h * 0.10, 0, Math.PI * 2);
      c.fill();
    }
  },

  cave(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#0a0c14"], [0.6, "#151b26"], [1, "#0a0d12"]]);
    c.fillStyle = "#1d2430";
    for (let i = 0; i < 8; i += 1) {
      const x = w * (0.04 + i * 0.13);
      const len = h * (0.07 + ((i * 7) % 5) * 0.022);
      c.beginPath();
      c.moveTo(x - w * 0.045, 0);
      c.lineTo(x + w * 0.045, 0);
      c.lineTo(x, len);
      c.closePath();
      c.fill();
    }
    const crystals = [[0.20, 0.55, "#6ee7ff"], [0.78, 0.48, "#c084fc"]];
    for (const [cx, cy, tint] of crystals) {
      const pulse = 0.72 + 0.28 * Math.sin(t * 1.6 + cx * 7);
      const glow = c.createRadialGradient(w * cx, h * cy, 0,
        w * cx, h * cy, h * 0.16 * pulse);
      glow.addColorStop(0, "rgba(140, 230, 255, 0.40)");
      glow.addColorStop(1, "rgba(140, 230, 255, 0)");
      c.fillStyle = glow;
      c.beginPath();
      c.arc(w * cx, h * cy, h * 0.16 * pulse, 0, Math.PI * 2);
      c.fill();
      c.fillStyle = tint;
      c.beginPath();
      c.moveTo(w * cx, h * cy - h * 0.07);
      c.lineTo(w * cx + w * 0.03, h * cy);
      c.lineTo(w * cx, h * cy + h * 0.05);
      c.lineTo(w * cx - w * 0.03, h * cy);
      c.closePath();
      c.fill();
    }
    c.fillStyle = "rgba(110, 200, 235, 0.16)";
    c.fillRect(0, h * 0.88, w, h * 0.12);
  },

  ship(c, w, h, t, p) {
    paintSky(c, w, h, [[0, "#2e6ea8"], [0.38, "#8cc4e8"],
      [0.44, "#2b7ba8"], [1, "#0d3f5e"]]);
    paintSun(c, w * 0.18, h * 0.13, h * 0.06, "#fff6c9");
    paintClouds(c, w, h, t, p.clouds, "#ffffff", 0.6);
    for (let i = 0; i < 6; i += 1) {
      const y = h * (0.46 + i * 0.032);
      c.strokeStyle = `rgba(255, 255, 255, ${0.34 - i * 0.045})`;
      c.lineWidth = Math.max(1.5, h * 0.004);
      c.beginPath();
      for (let x = 0; x <= w; x += Math.max(4, w / 40)) {
        const wob = Math.sin(x / w * 8 + t * (0.9 + i * 0.1)) * h * 0.006;
        if (!x) c.moveTo(x, y + wob);
        else c.lineTo(x, y + wob);
      }
      c.stroke();
    }
    c.fillStyle = "#a9793f";
    c.fillRect(0, h * 0.78, w, h * 0.22);
    c.strokeStyle = "#8a5a28";
    c.lineWidth = Math.max(1.5, h * 0.003);
    for (let i = 1; i < 8; i += 1) {
      c.beginPath();
      c.moveTo(0, h * (0.78 + i * 0.027));
      c.lineTo(w, h * (0.78 + i * 0.027));
      c.stroke();
    }
    c.fillStyle = "#f8f4ea";
    c.beginPath();
    c.moveTo(w * 0.80, h * 0.14);
    c.quadraticCurveTo(w * 0.55, h * 0.34, w * 0.80, h * 0.52);
    c.closePath();
    c.fill();
    c.fillStyle = "#6b4422";
    c.fillRect(w * 0.795, h * 0.10, w * 0.020, h * 0.70);
    c.fillStyle = "#e84545";
    c.beginPath();
    c.moveTo(w * 0.795, h * 0.10);
    c.lineTo(w * 0.69, h * 0.13);
    c.lineTo(w * 0.795, h * 0.16);
    c.closePath();
    c.fill();
  },
};

function drawCartoon(time) {
  const c = cartoon.ctx;
  if (!c || !cartoon.width || !cartoon.height) return;
  const w = cartoon.width;
  const h = cartoon.height;
  c.setTransform(cartoon.dpr, 0, 0, cartoon.dpr, 0, 0);
  c.clearRect(0, 0, w, h);
  const paint = SCENE_DRAW[cartoon.scene] || SCENE_DRAW.night;
  if (!cartoon.parts) cartoon.parts = sceneParts(cartoon.scene);
  paint(c, w, h, time, cartoon.parts);
}

function sizeCartoonCanvas() {
  for (const target of [cartoon, castState]) {
    const canvas = target.canvas;
    if (!canvas) continue;
    const rect = canvas.getBoundingClientRect();
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const width = Math.max(1, Math.round(rect.width * dpr));
    const height = Math.max(1, Math.round(rect.height * dpr));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    target.width = rect.width;
    target.height = rect.height;
    target.dpr = dpr;
  }
}

function stageRunning() {
  // A script is a show even when it has no background and no side actor:
  // Adam alone still needs the timeline and his lines. A prop on Adam or
  // on the stage needs the cast canvas too, even with no side character.
  return !!cartoon.scene || castState.chars.size > 0
    || castState.script.length > 0 || castState.items.size > 0
    || castState.tables.size > 0 || !!castState.card;
}

function syncStageLoop() {
  if (stageRunning()) startCartoonLoop();
  else stopCartoonLoop();
}

function cartoonTick(now) {
  cartoon.raf = 0;
  if (!stageRunning()) return;
  const paused = document.hidden || REDUCE_MOTION
    || document.body.classList.contains("no-motion");
  const dt = cartoon.last ? Math.min(0.12, (now - cartoon.last) / 1000) : 0;
  cartoon.last = now;
  if (!paused && cartoon.scene) {
    cartoon.time += dt * cartoon.speed;
    drawCartoon(cartoon.time);
  }
  /* The show's clock runs even when the motion is off: reduced motion
     still has to advance lines and scenes. */
  if (castState.chars.size || castState.script.length
      || castState.items.size || castState.tables.size || castState.card) {
    castStep(dt, now);
    if ((castState.chars.size || castState.items.size
        || castState.tables.size || castState.card) && !paused) {
      drawCast(dt);
    }
  }
  cartoon.raf = requestAnimationFrame(cartoonTick);
}

function startCartoonLoop() {
  if (cartoon.raf || !stageRunning()) return;
  cartoon.last = 0;
  cartoon.raf = requestAnimationFrame(cartoonTick);
}

function stopCartoonLoop() {
  if (cartoon.raf) cancelAnimationFrame(cartoon.raf);
  cartoon.raf = 0;
  cartoon.last = 0;
}

function clearCartoonCanvas() {
  const c = cartoon.ctx;
  if (!c || !cartoon.canvas) return;
  c.setTransform(1, 0, 0, 1, 0, 0);
  c.clearRect(0, 0, cartoon.canvas.width, cartoon.canvas.height);
}

/* Draw a named background, or clear it for the empty/plain stage. A
   script uses this for each scene it chains, and the stage uses it when
   no show is running. */
function setCartoonScene(name, speed) {
  const raw = String(name || "").toLowerCase();
  const key = (raw === "plain" || raw === "none" || raw === "off")
    ? "" : raw;
  if (key && !SCENE_DRAW[key]) return;
  cartoon.speed = clampRate(speed);
  if (key === cartoon.scene) return;
  cartoon.scene = key;
  cartoon.time = 0;
  cartoon.parts = null;
  cartoon.last = 0;
  const stack = $("#face-stack");
  if (stack) stack.dataset.scene = key;
  if (key) {
    sizeCartoonCanvas();
    drawCartoon(0);
  } else {
    clearCartoonCanvas();
  }
  // The caller owns the loop: a scene change can happen inside
  // cartoonTick, and starting a second loop there would double it.
}

/* After a show, put back the background the stage was using before it.
   Without this a script's last scene would stay up for good. */
function restoreStageScene() {
  setCartoonScene(cartoon.headScene || "", cartoon.headSpeed || 1);
}

function applyCartoon(h) {
  const stack = $("#face-stack");
  if (!stack) return;

  const scene = String(h.scene || "").toLowerCase();
  const sceneSpeed = clampRate(h.scene_speed);
  /* Remember the stage's own scene, but let a running script drive the
     background: head updates come often and must not cut away from the
     scene the script chose. */
  cartoon.headScene = scene;
  cartoon.headSpeed = sceneSpeed;
  const scripted = castState.script.length > 0 && castState.step >= 0;
  if (!scripted) setCartoonScene(scene, sceneSpeed);

  cartoon.motion = String(h.motion || "").toLowerCase();
  cartoon.motionSpeed = clampRate(h.motion_speed);
  cartoon.motionFrames = Math.max(1, Math.min(60,
    Math.round(Number(h.motion_frames) || 24)));
  refreshSprite();
  syncStageLoop();
}

/* The sprite has at most one cycle at a time. A scripted walk wins over
   the stage's looping motion while that step runs; both use the same
   classes, so they can never fight over the transform. */
function refreshSprite() {
  const sprite = $("#face-sprite");
  if (!sprite) return;
  const name = castState.adamMove || cartoon.motion || "";
  const scripted = !!castState.adamMove;
  const speed = scripted ? 1 : clampRate(cartoon.motionSpeed);
  const frames = scripted ? 24 : (cartoon.motionFrames || 24);
  const key = name ? `${name}|${speed}|${frames}` : "";
  if (key === cartoon.spriteKey) return;
  cartoon.spriteKey = key;
  for (const known of Object.keys(MOTION_SECONDS)) {
    sprite.classList.remove(`move-${known}`);
  }
  if (!name) {
    sprite.style.removeProperty("--cycle");
    sprite.style.animationTimingFunction = "";
    return;
  }
  sprite.classList.add(`move-${name}`);
  const cycle = (MOTION_SECONDS[name] || 2.4) / speed;
  sprite.style.setProperty("--cycle", `${cycle.toFixed(3)}s`);
  sprite.style.animationTimingFunction = frames > 1
    ? `steps(${frames}, end)` : "";
}

/* Size the canvases now and whenever the stage changes size (fullscreen,
   a phone rotation, the kiosk layout). */
(function initCartoonCanvas() {
  const canvas = $("#face-scene");
  if (canvas) {
    cartoon.canvas = canvas;
    cartoon.ctx = canvas.getContext("2d");
  }
  const stack = $("#face-stack");
  const resize = () => {
    sizeCartoonCanvas();
    if (cartoon.scene) drawCartoon(cartoon.time);
    if (castState.chars.size) drawCast(0);
  };
  if (window.ResizeObserver && stack) {
    new ResizeObserver(resize).observe(stack);
  }
  window.addEventListener("resize", resize);
})();


/* ------------------------------------------------------------------ */
/* cartoon cast: Puff, The Sorceress and Chef Wardo                   */
/* ------------------------------------------------------------------ */

/* The three side characters are not on stage by default. `CartoonPlugin`
   puts them there with a `cast` call, and `script` writes their moves and
   lines. Puff is a purple balloon animal on a leash, so he stays at
   Adam's side while Adam moves; The Sorceress walks, waves and casts;
   Chef Wardo walks, waves and licks his spoon. Everything is drawn here,
   so no character needs a picture file. */

const CAST_PLACES = { left: 0.16, center: 0.5, right: 0.84 };
const CAST_HOME = { pet: "left", sorceress: "right", chef: "left" };
const ADAM_ACTIONS = new Set(["idle", "walk", "run", "float", "hop",
  "dance", "wave", "bow", "spin"]);
const ACTION_SECONDS = {
  idle: 1.5, walk: 1.9, run: 1.3, float: 5.0, hop: 1.3, wave: 1.6,
  dance: 2.4, sit: 2.6, cast: 2.4, bow: 1.6, bark: 1.3, spin: 1.7,
};

/* Chef Wardo's catchphrase. He shouts it after every right answer while
   he is on stage, and licks his spoon. The cheer is written GOT EMMM!,
   but a speech engine says that as "got emmum"; the spoken form is the
   real words. */
const CHEF_CHEER = "GOT EMMM!";
const CHEF_CHEER_SAID = "Got 'em!";

const castState = {
  chars: new Map(),
  adamX: 0.5, adamTarget: 0.5, adamMove: "",
  leash: true,
  script: [], step: -1, stepUntil: 0, startedId: -1,
  voicePending: false,   // waiting for this step's clip, up to a short cap
  replyHold: false,      // the show turn's chat reply is silenced
  holdUserId: "",        // the user message that started this show
  adamFeel: "",          // Adam's show face, from a step or the tool
  items: new Map(),      // holder (adam/pet/sorceress/stage) -> item
  tables: new Map(),     // place (left/center/right) -> table style
  card: null,            // the flash card on show
  cardShownAt: 0, cardRevealed: false,   // a card's answer, once shown
  canvas: null, ctx: null, width: 0, height: 0, dpr: 1, time: 0,
};

let showTimer = null;   // advances script steps even when frames are paused
let chefCheerTimer = null;   // Chef Wardo waits for the answer line to end

function placeOf(value) {
  const key = String(value || "").toLowerCase();
  if (key === "left" || key === "l") return "left";
  if (key === "center" || key === "centre" || key === "middle"
    || key === "c") return "center";
  if (key === "right" || key === "r") return "right";
  return null;
}

function newActor(name, place) {
  const home = placeOf(place) || CAST_HOME[name] || "center";
  const where = CAST_PLACES[home];
  return { x: where, target: where, place: home, mode: "idle", modeLeft: 0,
    facing: name === "sorceress" ? -1 : 1, feel: "" };
}

function resetStage() {
  castState.adamX = 0.5;
  castState.adamTarget = 0.5;
  const body = $("#face-body");
  if (body) body.style.removeProperty("--adam-x");
}

/* A script is the performance: the show speaks its own lines. The chat
   row for this turn is not a narration, so hide it and drop its voice.
   It stays hidden; a new user message only ends the silence for the new
   answer, not for the performed story. */
function holdShowReplyItems() {
  const list = $("#messages");
  if (!list) return;
  const rows = Array.from(list.children);
  let lastUser = -1;
  rows.forEach((li, index) => {
    if (li.classList.contains("user")) lastUser = index;
  });
  castState.holdUserId = lastUser >= 0
    ? String(rows[lastUser].dataset.id || "") : "";
  let targets = rows.slice(lastUser + 1)
    .filter((li) => li.classList.contains("ai"));
  if (!targets.length && lastUser < 0) {
    targets = rows.filter((li) => li.classList.contains("ai")).slice(-1);
  }
  for (const li of targets) markHeldReply(li);
}

function lastUserId() {
  const list = $("#messages");
  if (!list) return "";
  const users = Array.from(list.children)
    .filter((li) => li.classList.contains("user"));
  const last = users[users.length - 1];
  return last ? String(last.dataset.id || "") : "";
}

function releaseIfNewUser() {
  if (!castState.replyHold) return;
  if (lastUserId() === castState.holdUserId) return;
  // The old story reply stays hidden. This only lets the answer to the
  // new question appear and speak normally.
  castState.replyHold = false;
  castState.holdUserId = "";
}

function startShowHold() {
  castState.replyHold = true;
  holdShowReplyItems();
}

function moveToward(value, target, step) {
  if (value < target) return Math.min(target, value + step);
  if (value > target) return Math.max(target, value - step);
  return target;
}

/* The show owns faces and props while it runs; clear them in one place
   when it starts or ends, then let the head state put the stage's own
   decorations back. */
function clearStageDecor() {
  castState.adamFeel = "";
  for (const actor of castState.chars.values()) actor.feel = "";
  castState.items.clear();
  castState.card = null;
  castState.cardRevealed = false;
}

/* A card shows its answer straight away when it is a card to read, and
   after the person answers when it is a question. */
function cardShowsAnswer() {
  const card = castState.card;
  if (!card) return false;
  if (castState.cardRevealed) return true;
  const after = Number(card.reveal_after) || 0;
  return after > 0 && performance.now() - castState.cardShownAt >= after * 1000;
}

function stopScript(recenter) {
  stopCastVoice();
  castPendingLine = null;
  clearTimeout(chefCheerTimer);
  chefCheerTimer = null;
  clearStageDecor();
  if (showTimer) {
    clearInterval(showTimer);
    showTimer = null;
  }
  castState.voicePending = false;
  castState.step = -1;
  castState.stepUntil = 0;
  castState.adamMove = "";
  for (const name of castState.chars.keys()) {
    const actor = castState.chars.get(name);
    actor.mode = "idle";
    actor.modeLeft = 0;
  }
  if (recenter) {
    clearQuiz();
    resetStage();
  }
  refreshSprite();
}

function endScript() {
  castState.script = [];
  stopScript();
  restoreStageScene();
  // Put back any face or prop the stage had before the show.
  if (view.lastHead) setTimeout(() => applyCast(view.lastHead), 0);
}

/* One step length rule for the step clock. */
function stepSeconds(step) {
  const action = String((step && step.do) || "idle").toLowerCase();
  const say = String((step && step.say) || "");
  return Math.max(0.4, Math.min(60,
    Number(step && step.seconds) || Math.max(ACTION_SECONDS[action] || 1.5,
      1.2 + say.length * 0.07)));
}

function nextStep(index) {
  const steps = castState.script;
  if (!steps.length || index >= steps.length) {
    endScript();
    return;
  }
  castState.step = index;
  clearTimeout(chefCheerTimer);
  chefCheerTimer = null;
  const step = steps[index] || {};
  const who = String(step.who || "adam").toLowerCase();
  const action = String(step.do || "idle").toLowerCase();
  const say = String(step.say || "");
  const seconds = stepSeconds(step);
  castState.stepUntil = performance.now() + seconds * 1000;
  // One voice at a time: the last step's line ends with its step.
  stopCastVoice();
  // A line gets time for its clip to arrive; showTick enforces the cap.
  castState.voicePending = !!(say && castSoundOn());
  const place = placeOf(step.to);
  // A step can change the background, so one show chains scenes.
  const scene = String(step.scene || "").toLowerCase();
  if (scene) setCartoonScene(scene, step.scene_speed);
  // A face and a prop belong to this step until the next one replaces them.
  if (step.feel !== undefined) {
    const feel = String(step.feel || "").toLowerCase();
    if (who === "adam") {
      castState.adamFeel = feel;
      if (view.lastHead) setTimeout(() => applyHead(view.lastHead), 0);
    } else {
      const actor = castState.chars.get(who);
      if (actor) actor.feel = feel;
    }
  }
  if (step.item !== undefined) {
    const holder = String(step.item_who || who || "stage").toLowerCase();
    const thing = String(step.item || "").toLowerCase();
    const into = place || "center";
    if (!thing) {
      castState.items.delete(holder);
      if (holder === "table") castState.items.delete(`table|${into}|0`);
    } else if (holder === "table") {
      // A table shows a row of props: keep each in its own slot.
      let slot = 0;
      while (castState.items.has(`table|${into}|${slot}`) && slot < 4) {
        slot += 1;
      }
      castState.items.set(`table|${into}|${slot}`,
        { name: thing, place: into, table: true, slot });
    } else {
      castState.items.set(holder, { name: thing, place: into });
    }
  }
  // A flash card belongs to its step: a step without a card has none.
  const card = (step.card && typeof step.card === "object") ? step.card : null;
  castState.card = card ? Object.assign({}, card) : null;
  castState.cardShownAt = performance.now();
  castState.cardRevealed = false;
  // A card is drawn on the cast canvas, which is hidden until it has a
  // reason to show; a card on its own is reason enough.
  if (castState.card && castState.canvas) {
    castState.canvas.classList.add("on");
    if (!castState.width) sizeCartoonCanvas();
  }
  // One speaker at a time, and no motion carried in from the last step.
  castState.adamMove = "";

  if (who === "adam") {
    castState.adamMove = ADAM_ACTIONS.has(action) && action !== "idle"
      ? action : "";
    if (place) castState.adamTarget = CAST_PLACES[place];
  } else {
    const actor = castState.chars.get(who);
    if (actor) {
      actor.mode = action;
      actor.modeLeft = seconds;
      if (place) {
        actor.target = CAST_PLACES[place];
        actor.facing = actor.target < actor.x ? -1 : 1;
      } else if (action === "walk" || action === "run") {
        actor.target = actor.x < 0.5 ? 0.85 : 0.15;
        actor.facing = actor.target < actor.x ? -1 : 1;
      }
    }
  }
  playCastLine(who, say, seconds);
  // A lesson question stops the clock until the person answers.
  if (step.ask) startQuiz(step);
  refreshSprite();
}

/* The step clock is a timer, not the animation loop. A page that asks
   for reduced motion, or hides the cartoon, still moves the story on;
   only the drawing pauses. */
function showTick() {
  if (!castState.script.length) {
    if (showTimer) { clearInterval(showTimer); showTimer = null; }
    return;
  }
  const now = performance.now();
  if (quiz.active) {
    if (now > quiz.deadline) submitQuizAnswer("", true);
    return;
  }
  const waiting = castState.voicePending
    && now < castState.stepUntil + CAST_VOICE_WAIT_MS;
  if (castState.step >= 0 && now >= castState.stepUntil && !waiting) {
    nextStep(castState.step + 1);
  }
}

function startShowTimer() {
  if (showTimer) return;
  showTimer = setInterval(showTick, 100);
}

/* Stage faces and props set by the standalone tools. A running script
   owns them, so a head update must not wipe a step's face or prop. */
function applyStageDecor(h) {
  const performing = castState.script.length > 0 && castState.step >= 0;
  if (performing) return;
  const feels = (h && h.feel && typeof h.feel === "object") ? h.feel : {};
  const adamFeel = String(feels.adam || "").toLowerCase();
  const changed = adamFeel !== castState.adamFeel;
  castState.adamFeel = adamFeel;
  for (const [name, actor] of castState.chars) {
    actor.feel = String(feels[name] || "").toLowerCase();
  }
  castState.tables = new Map();
  const tables = (h && h.tables && typeof h.tables === "object") ? h.tables : {};
  for (const [place, style] of Object.entries(tables)) {
    const where = placeOf(place);
    if (where) castState.tables.set(where, String(style || "wood"));
  }
  castState.items = new Map();
  for (const it of (h && Array.isArray(h.items) ? h.items : [])) {
    const name = String(it.item || "").toLowerCase();
    if (!name) continue;
    const who = String(it.who || "stage").toLowerCase();
    const at = placeOf(it.place) || "center";
    if (who === "table") {
      const slot = Math.max(0, Math.min(4, Number(it.slot) || 0));
      castState.items.set(`table|${at}|${slot}`,
        { name, place: at, table: true, slot });
      continue;
    }
    castState.items.set(who, { name, place: at });
  }
  if (changed && view.lastHead) {
    setTimeout(() => applyHead(view.lastHead), 0);
  }
}

/* The head state is the source of truth. A new script id starts the
   sequence once, on every page that shows it. */
function applyCast(h) {
  const names = Array.isArray(h.cast)
    ? h.cast.map((name) => String(name).toLowerCase()) : [];
  const hadCast = castState.chars.size > 0;
  let added = false;
  for (const name of names) {
    if (!CAST_HOME[name]) continue;
    if (!castState.chars.has(name)) {
      castState.chars.set(name, newActor(name, (h.cast_place || {})[name]));
      added = true;
      continue;
    }
    // A later cast place moves a character that is already on stage.
    const actor = castState.chars.get(name);
    const place = placeOf((h.cast_place || {})[name]);
    if (place && place !== actor.place) {
      actor.place = place;
      actor.target = CAST_PLACES[place];
      actor.facing = actor.target < actor.x ? -1 : 1;
    }
  }
  for (const name of Array.from(castState.chars.keys())) {
    if (names.includes(name)) continue;
    castState.chars.delete(name);
  }
  for (const who of Array.from(castState.items.keys())) {
    if (typeof who === "string" && who.startsWith("table|")) continue;
    if (who !== "stage" && who !== "adam" && !castState.chars.has(who)) {
      castState.items.delete(who);
    }
  }
  castState.leash = h.leash !== false;

  const script = Array.isArray(h.script) ? h.script : [];
  const id = Number(h.script_id) || 0;
  if (id !== castState.startedId) {
    castState.startedId = id;
    // A new show replaces any question that was waiting.
    clearQuiz();
    castState.script = script.map((step) => (step && typeof step === "object")
      ? step : {});
    castState.adamMove = "";
    clearStageDecor();
    stopCastVoice();
    if (castState.script.length) {
      // The show speaks for itself. Hold the written explanation and its
      // voice until the last step; a reply for this turn arrives just
      // after this state, so without the hold it lands mid-story.
      stopHostAudio();
      if ("speechSynthesis" in window && window.speechSynthesis.speaking
          && !castSpeechActive) {
        try { window.speechSynthesis.cancel(); } catch (e) { /* ignore */ }
      }
      startShowHold();
      nextStep(0);
      startShowTimer();
    } else {
      stopScript(true);
      restoreStageScene();
    }
  }

  const hasCast = castState.chars.size > 0;
  if (!hasCast && hadCast) resetStage();
  applyStageDecor(h);
  const showCanvas = hasCast || castState.items.size > 0
    || castState.tables.size > 0 || !!castState.card;
  if (castState.canvas) castState.canvas.classList.toggle("on", showCanvas);
  if (showCanvas && (added || !castState.width)) sizeCartoonCanvas();
  refreshSprite();
  syncStageLoop();
}

function castStep(dt, now) {
  // showTick owns the step clock; this only moves the actors.
  castState.adamX = moveToward(castState.adamX, castState.adamTarget,
    dt * 0.30);
  const body = $("#face-body");
  if (body) {
    body.style.setProperty("--adam-x",
      `${((castState.adamX - 0.5) * 35).toFixed(2)}%`);
  }
  const pet = castState.chars.get("pet");
  if (pet && castState.leash) {
    pet.target = Math.min(0.93, Math.max(0.07, castState.adamX + 0.20));
  }
  for (const actor of castState.chars.values()) {
    const next = moveToward(actor.x, actor.target, dt * 0.26);
    if (Math.abs(next - actor.x) > 0.0005) {
      actor.facing = next > actor.x ? 1 : -1;
    }
    actor.x = next;
    if (actor.modeLeft > 0) {
      actor.modeLeft -= dt;
      if (actor.modeLeft <= 0) actor.mode = "idle";
    }
  }
}

function drawCast(dt) {
  const c = castState.ctx;
  if (!c || !castState.width || !castState.height) return;
  const w = castState.width;
  const h = castState.height;
  castState.time += dt;
  const t = castState.time;
  c.setTransform(castState.dpr, 0, 0, castState.dpr, 0, 0);
  c.clearRect(0, 0, w, h);
  const ground = h * 0.945;
  const pet = castState.chars.get("pet");
  const mage = castState.chars.get("sorceress");
  const chef = castState.chars.get("chef");
  if (pet && castState.leash) drawLeash(c, w, h, pet);
  if (mage) drawSorceress(c, mage, w, h, ground, t);
  if (chef) drawChef(c, chef, w, h, ground, t);
  if (pet) drawPet(c, pet, w, h, ground, t);
  drawStageItems(c, w, h, ground, t, pet, mage, chef);
  drawTables(c, w, h, ground, t);
  drawFlashCard(c, w, h, t);
}

function drawLeash(c, w, h, pet) {
  const handX = w * (0.5 + (castState.adamX - 0.5) * 0.35 + 0.055);
  const handY = h * 0.635;
  const collarX = pet.x * w;
  const collarY = h * 0.858;
  c.strokeStyle = "#7a4a2a";
  c.lineWidth = Math.max(1.2, h * 0.0035);
  c.beginPath();
  c.moveTo(handX, handY);
  c.quadraticCurveTo((handX + collarX) / 2,
    Math.max(handY, collarY) + h * 0.07, collarX, collarY);
  c.stroke();
}

/* Puff: a balloon dog, purple with a knot at each twist. Legs swing when
   walking, the tail wags at rest, and a bark is a hop with an open mouth. */
function drawPet(c, ch, w, h, ground, t) {
  const u = h * 0.058;
  const walking = ch.mode === "walk" || ch.mode === "run";
  const speed = ch.mode === "run" ? 14 : 9;
  const bob = walking ? Math.abs(Math.sin(t * speed)) * u * 0.10
    : Math.sin(t * 2.2) * u * 0.04;
  const hop = (ch.mode === "hop" || ch.mode === "bark")
    ? Math.abs(Math.sin(t * 5.2)) * u * 0.55 : 0;
  const body = "#a45cff";
  const dark = "#7a2fd6";
  const light = "#cb9dff";
  const outline = "#54209c";
  c.save();
  c.translate(ch.x * w, ground - bob - hop);
  c.scale(ch.facing < 0 ? -1 : 1, 1);
  if (ch.mode === "dance") c.rotate(Math.sin(t * 5) * 0.10);
  if (ch.mode === "sit") c.translate(0, -u * 0.15);
  if (ch.mode === "spin") c.scale(Math.cos(t * 8), 1);

  c.fillStyle = "rgba(0, 0, 0, 0.26)";
  c.beginPath();
  c.ellipse(0, hop * 0.4, u * 1.25, u * 0.20, 0, 0, Math.PI * 2);
  c.fill();

  c.strokeStyle = dark;
  c.lineWidth = u * 0.22;
  c.lineCap = "round";
  for (const [lx, phase] of [[-0.72, 0], [-0.38, 0], [0.48, 1], [0.82, 1]]) {
    const swing = walking ? Math.sin(t * speed + phase * Math.PI) * u * 0.10 : 0;
    c.beginPath();
    c.moveTo(lx * u, -u * 0.55);
    c.lineTo(lx * u + swing, -u * 0.02);
    c.stroke();
  }

  c.save();
  c.translate(-u * 1.05, -u * 1.15);
  c.rotate((ch.mode === "bark" ? Math.sin(t * 14) * 0.45 : -0.5)
    + Math.sin(t * 2) * 0.08);
  c.fillStyle = dark;
  c.beginPath();
  c.ellipse(0, 0, u * 0.16, u * 0.34, 0, 0, Math.PI * 2);
  c.fill();
  c.restore();

  c.fillStyle = body;
  c.strokeStyle = outline;
  c.lineWidth = u * 0.06;
  c.beginPath();
  c.ellipse(0, -u * 0.95, u * 1.02, u * 0.58, 0, 0, Math.PI * 2);
  c.fill();
  c.stroke();
  c.beginPath();
  c.ellipse(u * 0.62, -u * 1.25, u * 0.44, u * 0.42, -0.2, 0, Math.PI * 2);
  c.fill();
  c.stroke();
  c.beginPath();
  c.arc(u * 1.12, -u * 1.78, u * 0.40, 0, Math.PI * 2);
  c.fill();
  c.stroke();

  c.save();
  c.translate(u * 1.00, -u * 2.12);
  c.rotate(-0.35);
  c.beginPath();
  c.ellipse(0, 0, u * 0.14, u * 0.38, 0, 0, Math.PI * 2);
  c.fill();
  c.stroke();
  c.restore();
  c.save();
  c.translate(u * 1.34, -u * 2.08);
  c.rotate(0.38);
  c.beginPath();
  c.ellipse(0, 0, u * 0.13, u * 0.34, 0, 0, Math.PI * 2);
  c.fill();
  c.stroke();
  c.restore();

  c.fillStyle = light;
  c.beginPath();
  c.ellipse(u * 1.46, -u * 1.70, u * 0.26, u * 0.19, 0, 0, Math.PI * 2);
  c.fill();
  c.stroke();

  c.fillStyle = dark;
  for (const [kx, ky] of [[-0.9, -1.25], [0.05, -1.45], [0.62, -0.72]]) {
    c.beginPath();
    c.arc(kx * u, ky * u, u * 0.075, 0, Math.PI * 2);
    c.fill();
  }

  c.fillStyle = "#241033";
  c.beginPath();
  c.arc(u * 1.64, -u * 1.74, u * 0.06, 0, Math.PI * 2);
  c.fill();
  drawPetFace(c, u, ch, t);

  c.fillStyle = "rgba(255, 255, 255, 0.32)";
  c.beginPath();
  c.ellipse(-u * 0.35, -u * 1.25, u * 0.34, u * 0.16, -0.5, 0, Math.PI * 2);
  c.fill();
  c.beginPath();
  c.arc(u * 1.06, -u * 1.92, u * 0.11, 0, Math.PI * 2);
  c.fill();

  // A paw up, rocking: Puff's wave.
  if (ch.mode === "wave") {
    const paw = Math.sin(t * 9) * u * 0.14;
    c.strokeStyle = dark;
    c.lineWidth = u * 0.22;
    c.lineCap = "round";
    c.beginPath();
    c.moveTo(u * 0.55, -u * 1.05);
    c.lineTo(u * 0.95, -u * 1.75 + paw);
    c.stroke();
    c.fillStyle = body;
    c.strokeStyle = outline;
    c.lineWidth = u * 0.06;
    c.beginPath();
    c.arc(u * 0.98, -u * 1.82 + paw, u * 0.16, 0, Math.PI * 2);
    c.fill();
    c.stroke();
  }
  c.restore();
}

/* Puff's face. The eyes, brows and mouth change with the show's `feel`;
   an open mouth on `bark` and a tongue on `silly` are the extras. */
function drawPetFace(c, u, ch, t) {
  const feel = String(ch.feel || "").toLowerCase();
  const eyeY = -u * 1.86;
  const dark = "#241033";
  const mouthX = u * 1.47;
  const mouthY = -u * 1.74;
  if (["angry", "sad", "thinking"].includes(feel)) {
    const tilt = feel === "angry" ? 0.12 : (feel === "sad" ? -0.10 : -0.04);
    c.strokeStyle = "#3a1450";
    c.lineWidth = u * 0.06;
    c.lineCap = "round";
    c.beginPath();
    c.moveTo(u * 0.92, eyeY - u * 0.14 + tilt * u);
    c.lineTo(u * 1.10, eyeY - u * 0.20 - tilt * u);
    c.moveTo(u * 1.16, eyeY - u * 0.20 - tilt * u);
    c.lineTo(u * 1.34, eyeY - u * 0.14 + tilt * u);
    c.stroke();
  }
  c.fillStyle = dark;
  if (feel === "wink") {
    c.strokeStyle = dark;
    c.lineWidth = u * 0.055;
    c.beginPath();
    c.moveTo(u * 0.94, eyeY);
    c.lineTo(u * 1.10, eyeY);
    c.stroke();
    c.beginPath();
    c.arc(u * 1.24, eyeY, u * 0.055, 0, Math.PI * 2);
    c.fill();
  } else {
    const wide = feel === "surprised" || feel === "scared";
    const r = wide ? u * 0.075 : u * 0.055;
    c.beginPath();
    c.arc(u * 1.02, eyeY, r, 0, Math.PI * 2);
    c.arc(u * 1.24, eyeY, r, 0, Math.PI * 2);
    c.fill();
    if (feel === "silly") {
      c.fillStyle = "#ffffff";
      c.beginPath();
      c.arc(u * 1.00, eyeY - u * 0.02, u * 0.025, 0, Math.PI * 2);
      c.arc(u * 1.22, eyeY - u * 0.02, u * 0.025, 0, Math.PI * 2);
      c.fill();
    }
  }
  c.strokeStyle = "#3a1450";
  c.lineWidth = u * 0.045;
  c.beginPath();
  if (ch.mode === "bark") {
    c.arc(mouthX, mouthY + u * 0.06, u * 0.13, 0, Math.PI * 2);
  } else if (feel === "happy" || feel === "silly") {
    c.arc(mouthX, mouthY, u * 0.16, 0.15, Math.PI - 0.15);
  } else if (feel === "sad" || feel === "angry") {
    c.arc(mouthX, mouthY + u * 0.08, u * 0.14,
      Math.PI + 0.3, Math.PI * 2 - 0.3);
  } else if (feel === "surprised" || feel === "scared") {
    c.arc(mouthX, mouthY, u * 0.10, 0, Math.PI * 2);
  } else {
    c.moveTo(mouthX - u * 0.13, mouthY);
    c.lineTo(mouthX + u * 0.13, mouthY);
  }
  c.stroke();
  if (feel === "silly") {
    c.fillStyle = "#ff7aa8";
    c.beginPath();
    c.ellipse(mouthX, mouthY + u * 0.14, u * 0.055, u * 0.10,
      0, 0, Math.PI * 2);
    c.fill();
  }
  if (feel === "thinking") {
    c.fillStyle = "#ffe9a8";
    for (const [bx, br] of [[2.10, 0.045], [2.27, 0.06], [2.44, 0.075]]) {
      c.beginPath();
      c.arc(u * bx, -u * (2.30 - (bx - 2.10) * 0.35), u * br, 0,
        Math.PI * 2);
      c.fill();
    }
  }
}

/* The Sorceress: robe, pointed hat and a staff with a glowing orb. She
   walks with a robe sway, waves with her free hand and raises the staff
   when she casts. */
function drawSorceress(c, ch, w, h, ground, t) {
  const u = h * 0.083;
  const walking = ch.mode === "walk" || ch.mode === "run";
  const speed = ch.mode === "run" ? 11 : 6;
  const bob = walking ? Math.abs(Math.sin(t * speed)) * u * 0.12
    : Math.sin(t * 1.8) * u * 0.05;
  const hop = ch.mode === "hop" ? Math.abs(Math.sin(t * 5)) * u * 0.6 : 0;
  const sway = walking ? Math.sin(t * speed) * 0.04
    : Math.sin(t * 0.9) * 0.012;
  const robe = "#4b2a86";
  const robeDark = "#38206a";
  const robeLight = "#6b46b0";
  const skin = "#f0c49c";
  const hair = "#2b1a3d";
  const gold = "#e8c26a";
  const hat = "#3a1f66";

  c.save();
  c.translate(ch.x * w, ground - bob - hop);
  c.scale(ch.facing < 0 ? -1 : 1, 1);
  c.rotate(sway);
  if (ch.mode === "sit") c.scale(1, 0.86);
  if (ch.mode === "dance") c.rotate(Math.sin(t * 4.5) * 0.08);
  if (ch.mode === "spin") c.scale(Math.cos(t * 8), 1);
  if (ch.mode === "bow") {
    c.translate(0, -u * 0.12);
    c.rotate(0.10);
  }

  c.fillStyle = "rgba(0, 0, 0, 0.24)";
  c.beginPath();
  c.ellipse(0, 0, u * 1.10, u * 0.20, 0, 0, Math.PI * 2);
  c.fill();

  c.fillStyle = robe;
  c.strokeStyle = robeDark;
  c.lineWidth = u * 0.05;
  c.beginPath();
  c.moveTo(-u * 0.55, -u * 2.55);
  c.lineTo(u * 0.55, -u * 2.55);
  c.quadraticCurveTo(u * 0.85, -u * 1.2, u * 1.15, 0);
  c.lineTo(-u * 1.15, 0);
  c.quadraticCurveTo(-u * 0.85, -u * 1.2, -u * 0.55, -u * 2.55);
  c.closePath();
  c.fill();
  c.stroke();

  c.fillStyle = robeLight;
  c.beginPath();
  c.moveTo(-u * 1.15, 0);
  c.lineTo(u * 1.15, 0);
  c.lineTo(u * 1.00, -u * 0.22);
  c.lineTo(-u * 1.00, -u * 0.22);
  c.closePath();
  c.fill();

  c.fillStyle = gold;
  c.fillRect(-u * 0.62, -u * 2.62, u * 1.24, u * 0.18);

  c.fillStyle = robeLight;
  c.beginPath();
  c.moveTo(-u * 0.50, -u * 3.30);
  c.lineTo(u * 0.50, -u * 3.30);
  c.lineTo(u * 0.58, -u * 2.55);
  c.lineTo(-u * 0.58, -u * 2.55);
  c.closePath();
  c.fill();

  c.strokeStyle = robeLight;
  c.lineWidth = u * 0.30;
  c.lineCap = "round";
  const wave = ch.mode === "wave" || ch.mode === "cast";
  c.beginPath();
  c.moveTo(-u * 0.48, -u * 3.10);
  if (wave) c.lineTo(-u * 0.86, -u * 3.70);
  else c.lineTo(-u * 0.78, -u * 2.20);
  c.stroke();
  c.beginPath();
  c.moveTo(u * 0.48, -u * 3.10);
  c.lineTo(u * 0.86, -u * 2.60);
  c.stroke();

  c.fillStyle = skin;
  c.beginPath();
  if (wave) c.arc(-u * 0.90, -u * 3.78, u * 0.14, 0, Math.PI * 2);
  else c.arc(-u * 0.80, -u * 2.12, u * 0.14, 0, Math.PI * 2);
  c.fill();

  c.fillStyle = hair;
  c.beginPath();
  c.ellipse(0, -u * 3.95, u * 0.62, u * 0.68, 0, 0, Math.PI * 2);
  c.fill();
  c.beginPath();
  c.moveTo(-u * 0.55, -u * 3.90);
  c.quadraticCurveTo(-u * 0.88, -u * 3.20, -u * 0.52, -u * 2.60);
  c.lineTo(-u * 0.18, -u * 2.70);
  c.quadraticCurveTo(-u * 0.34, -u * 3.30, 0, -u * 3.90);
  c.closePath();
  c.fill();

  c.fillStyle = skin;
  c.beginPath();
  c.arc(0, -u * 3.95, u * 0.50, 0, Math.PI * 2);
  c.fill();

  drawSorceressFace(c, u, ch, t);

  c.fillStyle = hat;
  c.strokeStyle = robeDark;
  c.lineWidth = u * 0.04;
  c.beginPath();
  c.ellipse(0, -u * 4.42, u * 0.78, u * 0.16, 0, 0, Math.PI * 2);
  c.fill();
  c.stroke();
  c.beginPath();
  c.moveTo(-u * 0.44, -u * 4.44);
  c.lineTo(u * 0.44, -u * 4.44);
  c.lineTo(u * 0.10, -u * 5.95);
  c.quadraticCurveTo(u * 0.24, -u * 5.30, u * 0.12, -u * 4.60);
  c.closePath();
  c.fill();
  c.stroke();
  c.fillStyle = gold;
  c.fillRect(-u * 0.46, -u * 4.66, u * 0.92, u * 0.13);
  c.fillStyle = "#ffe9a8";
  c.beginPath();
  c.arc(u * 0.02, -u * 5.10, u * 0.09, 0, Math.PI * 2);
  c.fill();

  c.strokeStyle = "#5a3a2a";
  c.lineWidth = u * 0.11;
  c.beginPath();
  c.moveTo(u * 0.98, -u * 0.10);
  c.lineTo(u * 0.98, -u * 3.70);
  c.stroke();

  c.fillStyle = skin;
  c.beginPath();
  c.arc(u * 0.90, -u * 2.52, u * 0.14, 0, Math.PI * 2);
  c.fill();

  const pulse = ch.mode === "cast" ? 1 + 0.20 * Math.sin(t * 6) : 1;
  const orb = c.createRadialGradient(u * 0.98, -u * 3.85, 0,
    u * 0.98, -u * 3.85, u * 0.55 * pulse);
  orb.addColorStop(0, "rgba(255, 240, 255, 1)");
  orb.addColorStop(0.45, "rgba(214, 126, 255, 0.95)");
  orb.addColorStop(1, "rgba(160, 60, 240, 0)");
  c.fillStyle = orb;
  c.beginPath();
  c.arc(u * 0.98, -u * 3.85, u * 0.55 * pulse, 0, Math.PI * 2);
  c.fill();

  if (ch.mode === "cast") {
    for (let i = 0; i < 5; i += 1) {
      const angle = t * 2 + i * Math.PI / 2.5;
      const radius = u * (0.7 + 0.35 * Math.sin(t * 3 + i));
      c.fillStyle = i % 2 ? "#ffe9a8" : "#e3a6ff";
      c.beginPath();
      c.arc(u * 0.98 + Math.cos(angle) * radius,
        -u * 3.85 + Math.sin(angle) * radius * 0.8,
        u * 0.07, 0, Math.PI * 2);
      c.fill();
    }
  }
  c.restore();
}

/* The Sorceress's face. Brows and mouth carry the expression; a wink
   closes one eye and `thinking` floats three dots beside her hat. */
function drawSorceressFace(c, u, ch, t) {
  const feel = String(ch.feel || "").toLowerCase();
  const eyeY = -u * 4.00;
  const mouthY = -u * 3.86;
  const ink = "#2a1838";
  const line = u * 0.055;
  c.lineCap = "round";
  c.strokeStyle = ink;
  c.lineWidth = line;
  if (["angry", "sad", "thinking", "surprised"].includes(feel)) {
    const inner = feel === "angry" ? 0.07 : (feel === "sad" ? -0.07 : 0.02);
    c.beginPath();
    if (feel === "surprised") {
      c.arc(-u * 0.18, eyeY - u * 0.14, u * 0.09, Math.PI * 1.1, Math.PI * 1.9);
      c.arc(u * 0.18, eyeY - u * 0.14, u * 0.09, Math.PI * 1.1, Math.PI * 1.9);
    } else {
      c.moveTo(-u * 0.29, eyeY - u * 0.16 + inner * u);
      c.lineTo(-u * 0.08, eyeY - u * 0.16 - inner * u);
      c.moveTo(u * 0.08, eyeY - u * 0.16 - inner * u);
      c.lineTo(u * 0.29, eyeY - u * 0.16 + inner * u);
    }
    c.stroke();
  }
  if (feel === "wink") {
    c.beginPath();
    c.moveTo(-u * 0.27, eyeY);
    c.lineTo(-u * 0.09, eyeY);
    c.stroke();
    c.fillStyle = ink;
    c.beginPath();
    c.arc(u * 0.18, eyeY, u * 0.055, 0, Math.PI * 2);
    c.fill();
  } else {
    const wide = feel === "surprised" || feel === "scared";
    if (wide) {
      c.fillStyle = "#ffffff";
      c.beginPath();
      c.ellipse(-u * 0.18, eyeY, u * 0.075, u * 0.085, 0, 0, Math.PI * 2);
      c.ellipse(u * 0.18, eyeY, u * 0.075, u * 0.085, 0, 0, Math.PI * 2);
      c.fill();
      c.fillStyle = ink;
      c.beginPath();
      c.arc(-u * 0.18, eyeY, u * 0.032, 0, Math.PI * 2);
      c.arc(u * 0.18, eyeY, u * 0.032, 0, Math.PI * 2);
      c.fill();
    } else if (feel === "thinking") {
      c.fillStyle = "#ffffff";
      c.beginPath();
      c.ellipse(-u * 0.18, eyeY, u * 0.06, u * 0.07, 0, 0, Math.PI * 2);
      c.ellipse(u * 0.18, eyeY, u * 0.06, u * 0.07, 0, 0, Math.PI * 2);
      c.fill();
      c.fillStyle = ink;
      c.beginPath();
      c.arc(-u * 0.18, eyeY - u * 0.025, u * 0.028, 0, Math.PI * 2);
      c.arc(u * 0.18, eyeY - u * 0.025, u * 0.028, 0, Math.PI * 2);
      c.fill();
    } else {
      c.fillStyle = ink;
      c.beginPath();
      c.arc(-u * 0.18, eyeY, u * 0.055, 0, Math.PI * 2);
      c.arc(u * 0.18, eyeY, u * 0.055, 0, Math.PI * 2);
      c.fill();
    }
  }
  c.strokeStyle = "#8a4a4a";
  c.lineWidth = u * 0.045;
  c.beginPath();
  if (feel === "happy" || feel === "silly") {
    c.arc(0, mouthY, u * 0.15, 0.15, Math.PI - 0.15);
  } else if (feel === "sad" || feel === "angry") {
    c.arc(0, mouthY + u * 0.07, u * 0.13,
      Math.PI + 0.25, Math.PI * 2 - 0.25);
  } else if (feel === "surprised" || feel === "scared") {
    c.arc(0, mouthY, u * 0.075, 0, Math.PI * 2);
  } else if (feel === "thinking") {
    c.moveTo(-u * 0.12, mouthY);
    c.lineTo(u * 0.03, mouthY - u * 0.02);
  } else {
    c.moveTo(-u * 0.13, mouthY);
    c.lineTo(u * 0.13, mouthY);
  }
  c.stroke();
  if (feel === "silly") {
    c.fillStyle = "#e06a8a";
    c.beginPath();
    c.ellipse(0, mouthY + u * 0.12, u * 0.05, u * 0.09, 0, 0, Math.PI * 2);
    c.fill();
  }
  if (feel === "thinking") {
    c.fillStyle = "#ffe9a8";
    for (const [bx, br] of [[0.72, 0.04], [0.86, 0.055], [1.00, 0.07]]) {
      c.beginPath();
      c.arc(u * bx, -u * (4.30 - (bx - 0.72) * 0.30), u * br, 0,
        Math.PI * 2);
      c.fill();
    }
  }
}

/* ------------------------------------------------------------------ */
/* Chef Wardo                                                          */
/* ------------------------------------------------------------------ */

/* An 8-year-old who is sure he is a chef: a round belly under a white
   jacket, a tall hat, and a jar of peanut butter with a spoon in it in
   one hand. `lick` is his cheer after a right answer: the spoon comes
   out of the jar and goes to his mouth. */
function drawChef(c, ch, w, h, ground, t) {
  const u = h * 0.066;
  const walking = ch.mode === "walk" || ch.mode === "run";
  const speed = ch.mode === "run" ? 13 : 8;
  const bob = walking ? Math.abs(Math.sin(t * speed)) * u * 0.11
    : Math.sin(t * 2.0) * u * 0.045;
  const hop = ch.mode === "hop" ? Math.abs(Math.sin(t * 5)) * u * 0.6 : 0;
  const lick = ch.mode === "lick";
  const skin = "#f6c8a0";
  const jacket = "#f8f8fc";
  const jacketDark = "#cfd3e0";
  const trouser = "#41597c";
  const outline = "#a6abbd";

  c.save();
  c.translate(ch.x * w, ground - bob - hop);
  c.scale(ch.facing < 0 ? -1 : 1, 1);
  if (ch.mode === "dance") c.rotate(Math.sin(t * 4.6) * 0.08);
  if (ch.mode === "spin") c.scale(Math.cos(t * 8), 1);
  if (ch.mode === "bow") {
    c.translate(0, -u * 0.10);
    c.rotate(0.10);
  }
  if (ch.mode === "sit") c.scale(1, 0.88);

  c.fillStyle = "rgba(0, 0, 0, 0.24)";
  c.beginPath();
  c.ellipse(0, 0, u * 0.92, u * 0.18, 0, 0, Math.PI * 2);
  c.fill();

  // Short legs and big shoes, shuffling when he walks.
  const swing = walking ? Math.sin(t * speed) * u * 0.16 : 0;
  c.strokeStyle = trouser;
  c.lineWidth = u * 0.28;
  c.lineCap = "round";
  c.beginPath();
  c.moveTo(-u * 0.30, -u * 0.86);
  c.lineTo(-u * 0.30 + swing, -u * 0.12);
  c.moveTo(u * 0.30, -u * 0.86);
  c.lineTo(u * 0.30 - swing, -u * 0.12);
  c.stroke();
  c.fillStyle = "#4b3a2a";
  c.beginPath();
  c.ellipse(-u * 0.30 + swing, -u * 0.05, u * 0.22, u * 0.11, 0, 0,
    Math.PI * 2);
  c.ellipse(u * 0.30 - swing, -u * 0.05, u * 0.22, u * 0.11, 0, 0,
    Math.PI * 2);
  c.fill();

  // The round belly in a white chef's jacket.
  c.fillStyle = jacket;
  c.strokeStyle = outline;
  c.lineWidth = u * 0.05;
  c.beginPath();
  c.ellipse(0, -u * 1.66, u * 0.86, u * 0.90, 0, 0, Math.PI * 2);
  c.fill();
  c.stroke();
  c.strokeStyle = jacketDark;
  c.lineWidth = u * 0.05;
  c.beginPath();
  c.moveTo(-u * 0.12, -u * 2.40);
  c.quadraticCurveTo(-u * 0.20, -u * 1.66, -u * 0.10, -u * 0.95);
  c.stroke();
  c.fillStyle = jacketDark;
  for (let i = 0; i < 3; i += 1) {
    c.beginPath();
    c.arc(-u * 0.34, -u * (2.05 - i * 0.34), u * 0.055, 0, Math.PI * 2);
    c.fill();
  }
  // A red neckerchief, because every chef has one.
  c.fillStyle = "#e84545";
  c.beginPath();
  c.moveTo(-u * 0.44, -u * 2.42);
  c.lineTo(u * 0.44, -u * 2.42);
  c.lineTo(0, -u * 2.10);
  c.closePath();
  c.fill();

  // The left arm holds the jar of peanut butter. The sleeve gets a grey
  // edge, or a white arm on a white jacket would be invisible.
  c.lineCap = "round";
  c.beginPath();
  c.moveTo(-u * 0.68, -u * 2.18);
  c.lineTo(-u * 0.98, -u * 1.60);
  c.strokeStyle = outline;
  c.lineWidth = u * 0.38;
  c.stroke();
  c.strokeStyle = jacket;
  c.lineWidth = u * 0.30;
  c.stroke();
  c.fillStyle = skin;
  c.beginPath();
  c.arc(-u * 1.02, -u * 1.55, u * 0.15, 0, Math.PI * 2);
  c.fill();
  drawPeanutJar(c, u, -u * 1.02, -u * 1.36);

  // The spoon waits in the jar while the free arm rests.
  if (!lick) drawChefSpoon(c, u, -u * 0.97, -u * 2.06, 0.20);

  // Head, hair and the tall hat.
  c.fillStyle = skin;
  c.strokeStyle = "#d9a67c";
  c.lineWidth = u * 0.045;
  c.beginPath();
  c.arc(0, -u * 3.35, u * 0.52, 0, Math.PI * 2);
  c.fill();
  c.stroke();
  c.beginPath();
  c.arc(u * 0.50, -u * 3.32, u * 0.13, 0, Math.PI * 2);
  c.fill();
  c.stroke();
  c.fillStyle = "#5a3a22";
  c.beginPath();
  c.ellipse(0, -u * 3.72, u * 0.40, u * 0.15, 0, 0, Math.PI * 2);
  c.fill();
  c.fillStyle = "#ffffff";
  c.strokeStyle = outline;
  c.lineWidth = u * 0.045;
  c.beginPath();
  c.moveTo(-u * 0.44, -u * 3.78);
  c.lineTo(u * 0.44, -u * 3.78);
  c.lineTo(u * 0.40, -u * 4.02);
  c.lineTo(-u * 0.40, -u * 4.02);
  c.closePath();
  c.fill();
  c.stroke();
  // Three outlined puffs, so a white hat still shows on a pale scene.
  for (const [px, py, pr] of [[-0.28, 4.18, 0.26], [0, 4.32, 0.31],
                              [0.28, 4.18, 0.26]]) {
    c.beginPath();
    c.arc(u * px, -u * py, u * pr, 0, Math.PI * 2);
    c.fill();
    c.stroke();
  }

  drawChefFace(c, u, ch, t, lick);

  // The free arm is drawn last: it rests on the belly, waves, or lifts
  // the spoon to his mouth. The spoon sits in front of the face, so a
  // lick never hides it behind his head.
  const waveSwing = Math.sin(t * 9) * u * 0.14;
  const handX = lick ? u * 0.62
    : (ch.mode === "wave" ? u * 1.02 : u * 0.96);
  const handY = lick ? -u * 2.82
    : (ch.mode === "wave" ? -u * 3.05 + waveSwing : -u * 1.74);
  c.lineCap = "round";
  c.beginPath();
  c.moveTo(u * 0.66, -u * 2.18);
  c.lineTo(handX, handY);
  c.strokeStyle = outline;
  c.lineWidth = u * 0.38;
  c.stroke();
  c.strokeStyle = jacket;
  c.lineWidth = u * 0.30;
  c.stroke();
  c.fillStyle = skin;
  c.beginPath();
  c.arc(handX, handY, u * 0.15, 0, Math.PI * 2);
  c.fill();

  if (lick) {
    // The spoon comes out of the jar and goes to his mouth.
    const bowlX = u * 0.20;
    const bowlY = -u * 3.12;
    c.strokeStyle = "#c6ced8";
    c.lineWidth = u * 0.085;
    c.beginPath();
    c.moveTo(bowlX, bowlY);
    c.lineTo(handX, handY);
    c.stroke();
    c.fillStyle = "#e2e8f0";
    c.strokeStyle = "#a9b2bd";
    c.lineWidth = u * 0.035;
    c.beginPath();
    c.ellipse(bowlX, bowlY, u * 0.13, u * 0.17, 0.6, 0, Math.PI * 2);
    c.fill();
    c.stroke();
    c.fillStyle = "#b97a3c";
    c.beginPath();
    c.arc(bowlX, bowlY, u * 0.075, 0, Math.PI * 2);
    c.fill();
  }
  c.restore();
}

/* The jar: peanut butter behind glass, a cream label and a blue lid. */
function drawPeanutJar(c, u, x, y) {
  c.save();
  c.translate(x, y);
  c.fillStyle = "#a9702f";
  c.strokeStyle = "#d8dde6";
  c.lineWidth = u * 0.045;
  c.beginPath();
  c.moveTo(-u * 0.34, 0);
  c.lineTo(-u * 0.34, -u * 0.70);
  c.lineTo(u * 0.34, -u * 0.70);
  c.lineTo(u * 0.34, 0);
  c.closePath();
  c.fill();
  c.stroke();
  c.fillStyle = "#fbf2d8";
  c.fillRect(-u * 0.30, -u * 0.54, u * 0.60, u * 0.32);
  c.fillStyle = "#8a4a2a";
  c.font = `bold ${Math.max(6, u * 0.26)}px sans-serif`;
  c.textAlign = "center";
  c.textBaseline = "middle";
  c.fillText("PB", 0, -u * 0.38);
  c.fillStyle = "#3b6fd8";
  c.fillRect(-u * 0.38, -u * 0.84, u * 0.76, u * 0.15);
  c.restore();
}

/* A spoon with the bowl at (x, y) and the handle going down. */
function drawChefSpoon(c, u, x, y, tilt) {
  c.save();
  c.translate(x, y);
  c.rotate(tilt);
  c.strokeStyle = "#c6ced8";
  c.lineWidth = u * 0.075;
  c.lineCap = "round";
  c.beginPath();
  c.moveTo(0, 0);
  c.lineTo(0, u * 0.85);
  c.stroke();
  c.fillStyle = "#e2e8f0";
  c.strokeStyle = "#a9b2bd";
  c.lineWidth = u * 0.035;
  c.beginPath();
  c.ellipse(0, -u * 0.10, u * 0.13, u * 0.17, 0, 0, Math.PI * 2);
  c.fill();
  c.stroke();
  c.restore();
}

/* His face: the eyes, brows and mouth take the show's `feel`; the tongue
   comes out for `silly` and for the spoon lick after a right answer. */
function drawChefFace(c, u, ch, t, lick) {
  const feel = String(ch.feel || "").toLowerCase();
  const eyeY = -u * 3.42;
  const mouthY = -u * 3.14;
  const ink = "#3a2418";
  c.lineCap = "round";
  if (["angry", "sad", "thinking"].includes(feel)) {
    const tilt = feel === "angry" ? 0.06 : (feel === "sad" ? -0.05 : -0.02);
    c.strokeStyle = "#6b4a32";
    c.lineWidth = u * 0.05;
    c.beginPath();
    c.moveTo(-u * 0.29, eyeY - u * 0.18 + tilt * u);
    c.lineTo(-u * 0.09, eyeY - u * 0.20 - tilt * u);
    c.moveTo(u * 0.09, eyeY - u * 0.20 - tilt * u);
    c.lineTo(u * 0.29, eyeY - u * 0.18 + tilt * u);
    c.stroke();
  }
  if (feel === "wink") {
    c.strokeStyle = ink;
    c.lineWidth = u * 0.05;
    c.beginPath();
    c.moveTo(-u * 0.26, eyeY);
    c.lineTo(-u * 0.08, eyeY);
    c.stroke();
    c.fillStyle = ink;
    c.beginPath();
    c.arc(u * 0.18, eyeY, u * 0.055, 0, Math.PI * 2);
    c.fill();
  } else if (feel === "surprised" || feel === "scared") {
    c.fillStyle = "#ffffff";
    c.beginPath();
    c.ellipse(-u * 0.18, eyeY, u * 0.075, u * 0.085, 0, 0, Math.PI * 2);
    c.ellipse(u * 0.18, eyeY, u * 0.075, u * 0.085, 0, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = ink;
    c.beginPath();
    c.arc(-u * 0.18, eyeY, u * 0.034, 0, Math.PI * 2);
    c.arc(u * 0.18, eyeY, u * 0.034, 0, Math.PI * 2);
    c.fill();
  } else if (feel === "thinking") {
    c.fillStyle = "#ffffff";
    c.beginPath();
    c.ellipse(-u * 0.18, eyeY, u * 0.06, u * 0.07, 0, 0, Math.PI * 2);
    c.ellipse(u * 0.18, eyeY, u * 0.06, u * 0.07, 0, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = ink;
    c.beginPath();
    c.arc(-u * 0.18, eyeY - u * 0.025, u * 0.028, 0, Math.PI * 2);
    c.arc(u * 0.18, eyeY - u * 0.025, u * 0.028, 0, Math.PI * 2);
    c.fill();
  } else {
    c.fillStyle = ink;
    c.beginPath();
    c.arc(-u * 0.18, eyeY, u * 0.055, 0, Math.PI * 2);
    c.arc(u * 0.18, eyeY, u * 0.055, 0, Math.PI * 2);
    c.fill();
    if (feel === "silly" || lick) {
      c.fillStyle = "#ffffff";
      c.beginPath();
      c.arc(-u * 0.20, eyeY - u * 0.02, u * 0.022, 0, Math.PI * 2);
      c.arc(u * 0.16, eyeY - u * 0.02, u * 0.022, 0, Math.PI * 2);
      c.fill();
    }
  }
  c.strokeStyle = "#8a4a4a";
  c.lineWidth = u * 0.045;
  c.beginPath();
  if (feel === "sad" || feel === "angry") {
    c.arc(0, mouthY + u * 0.07, u * 0.13,
      Math.PI + 0.25, Math.PI * 2 - 0.25);
  } else if (feel === "surprised" || feel === "scared") {
    c.arc(0, mouthY, u * 0.075, 0, Math.PI * 2);
  } else if (feel === "thinking") {
    c.moveTo(-u * 0.12, mouthY);
    c.lineTo(u * 0.02, mouthY - u * 0.02);
  } else {
    c.arc(0, mouthY, u * 0.16, 0.18, Math.PI - 0.18);
  }
  c.stroke();
  if (feel === "silly" || lick) {
    c.fillStyle = "#e06a8a";
    c.beginPath();
    c.ellipse(-u * 0.05, mouthY + u * 0.11, u * 0.055, u * 0.09, 0, 0,
      Math.PI * 2);
    c.fill();
  }
  if (feel === "thinking") {
    c.fillStyle = "#ffe9a8";
    for (const [bx, br] of [[0.78, 0.04], [0.92, 0.055], [1.06, 0.07]]) {
      c.beginPath();
      c.arc(u * bx, -u * (3.95 - (bx - 0.78) * 0.30), u * br, 0,
        Math.PI * 2);
      c.fill();
    }
  }
}

/* ------------------------------------------------------------------ */
/* cartoon props                                                       */
/* ------------------------------------------------------------------ */

/* Items are canvas drawings, so one name works on every stage size and
   no picture file is needed. `s` is roughly half the item's height. */

function starShape(c, x, y, outer, inner, points) {
  const count = Math.max(3, points || 5);
  c.beginPath();
  for (let i = 0; i < count * 2; i += 1) {
    const radius = i % 2 ? inner : outer;
    const angle = (i * Math.PI) / count - Math.PI / 2;
    const px = x + Math.cos(angle) * radius;
    const py = y + Math.sin(angle) * radius;
    if (i === 0) c.moveTo(px, py);
    else c.lineTo(px, py);
  }
  c.closePath();
}

function drawCastItem(c, name, x, y, s, t) {
  if (!name) return;
  c.save();
  c.translate(x, y + Math.sin(t * 1.8) * s * 0.06);
  c.rotate(Math.sin(t * 1.3) * 0.05);
  c.lineJoin = "round";
  c.lineCap = "round";
  switch (name) {
    case "flower": {
      c.strokeStyle = "#3f9b46";
      c.lineWidth = s * 0.14;
      c.beginPath();
      c.moveTo(0, s * 0.95);
      c.quadraticCurveTo(-s * 0.12, s * 0.30, 0, -s * 0.12);
      c.stroke();
      c.fillStyle = "#4cb85a";
      c.beginPath();
      c.ellipse(-s * 0.24, s * 0.36, s * 0.22, s * 0.09, -0.6, 0,
        Math.PI * 2);
      c.fill();
      c.fillStyle = "#ff7aa8";
      for (let i = 0; i < 5; i += 1) {
        const angle = (i * Math.PI * 2) / 5;
        c.beginPath();
        c.ellipse(Math.cos(angle) * s * 0.30,
          -s * 0.32 + Math.sin(angle) * s * 0.30, s * 0.22, s * 0.14,
          angle, 0, Math.PI * 2);
        c.fill();
      }
      c.fillStyle = "#ffd66b";
      c.beginPath();
      c.arc(0, -s * 0.32, s * 0.14, 0, Math.PI * 2);
      c.fill();
      break;
    }
    case "balloon": {
      c.strokeStyle = "#c9c9d8";
      c.lineWidth = s * 0.06;
      c.beginPath();
      c.moveTo(0, s * 0.35);
      c.quadraticCurveTo(s * 0.20, s * 0.70, 0, s * 0.98);
      c.stroke();
      c.fillStyle = "#ff6b8a";
      c.beginPath();
      c.ellipse(0, -s * 0.10, s * 0.38, s * 0.46, 0, 0, Math.PI * 2);
      c.fill();
      c.beginPath();
      c.moveTo(0, s * 0.32);
      c.lineTo(-s * 0.08, s * 0.46);
      c.lineTo(s * 0.08, s * 0.46);
      c.closePath();
      c.fill();
      c.fillStyle = "rgba(255, 255, 255, 0.55)";
      c.beginPath();
      c.ellipse(-s * 0.12, -s * 0.26, s * 0.08, s * 0.14, -0.5, 0,
        Math.PI * 2);
      c.fill();
      break;
    }
    case "book": {
      c.fillStyle = "#f4ead2";
      c.strokeStyle = "#b08a5a";
      c.lineWidth = s * 0.06;
      c.beginPath();
      c.moveTo(-s * 0.45, -s * 0.28);
      c.quadraticCurveTo(0, -s * 0.40, s * 0.45, -s * 0.28);
      c.lineTo(s * 0.45, s * 0.30);
      c.quadraticCurveTo(0, s * 0.18, -s * 0.45, s * 0.30);
      c.closePath();
      c.fill();
      c.stroke();
      c.strokeStyle = "#c9b08a";
      c.lineWidth = s * 0.025;
      for (let row = 0; row < 3; row += 1) {
        const ry = -s * 0.10 + row * s * 0.14;
        c.beginPath();
        c.moveTo(-s * 0.33, ry);
        c.lineTo(-s * 0.08, ry + s * 0.02);
        c.moveTo(s * 0.08, ry + s * 0.02);
        c.lineTo(s * 0.33, ry);
        c.stroke();
      }
      c.strokeStyle = "#b08a5a";
      c.beginPath();
      c.moveTo(0, -s * 0.34);
      c.lineTo(0, s * 0.24);
      c.stroke();
      break;
    }
    case "gift": {
      c.fillStyle = "#ff6b8a";
      c.fillRect(-s * 0.36, -s * 0.30, s * 0.72, s * 0.64);
      c.fillStyle = "#ffd66b";
      c.fillRect(-s * 0.07, -s * 0.30, s * 0.14, s * 0.64);
      c.fillRect(-s * 0.36, -s * 0.08, s * 0.72, s * 0.14);
      c.strokeStyle = "#ffd66b";
      c.lineWidth = s * 0.08;
      c.beginPath();
      c.arc(-s * 0.10, -s * 0.38, s * 0.12, Math.PI * 0.2, Math.PI * 1.2);
      c.arc(s * 0.10, -s * 0.38, s * 0.12, Math.PI * 1.8, Math.PI * 2.8);
      c.stroke();
      break;
    }
    case "cake": {
      c.fillStyle = "#f3d7a0";
      c.fillRect(-s * 0.40, -s * 0.10, s * 0.80, s * 0.42);
      c.fillStyle = "#ff9ab8";
      c.fillRect(-s * 0.42, -s * 0.24, s * 0.84, s * 0.16);
      c.fillStyle = "#fff3d6";
      c.fillRect(-s * 0.03, -s * 0.44, s * 0.06, s * 0.22);
      c.fillStyle = "#ffcf4d";
      c.beginPath();
      c.ellipse(0, -s * 0.50, s * 0.05, s * 0.09, 0, 0, Math.PI * 2);
      c.fill();
      break;
    }
    case "apple": {
      c.fillStyle = "#e84545";
      c.beginPath();
      c.arc(-s * 0.14, 0, s * 0.30, 0, Math.PI * 2);
      c.arc(s * 0.14, 0, s * 0.30, 0, Math.PI * 2);
      c.fill();
      c.strokeStyle = "#6b4a2a";
      c.lineWidth = s * 0.06;
      c.beginPath();
      c.moveTo(0, -s * 0.22);
      c.lineTo(s * 0.05, -s * 0.44);
      c.stroke();
      c.fillStyle = "#3f9b46";
      c.beginPath();
      c.ellipse(s * 0.20, -s * 0.34, s * 0.14, s * 0.065, -0.5, 0,
        Math.PI * 2);
      c.fill();
      break;
    }
    case "heart": {
      c.fillStyle = "#ff4d6d";
      c.beginPath();
      c.moveTo(0, s * 0.44);
      c.bezierCurveTo(-s * 0.78, -s * 0.05, -s * 0.34, -s * 0.58, 0,
        -s * 0.20);
      c.bezierCurveTo(s * 0.34, -s * 0.58, s * 0.78, -s * 0.05, 0,
        s * 0.44);
      c.fill();
      c.fillStyle = "rgba(255, 255, 255, 0.38)";
      c.beginPath();
      c.ellipse(-s * 0.22, -s * 0.24, s * 0.10, s * 0.06, -0.6, 0,
        Math.PI * 2);
      c.fill();
      break;
    }
    case "star": {
      c.fillStyle = "#ffd34d";
      starShape(c, 0, 0, s * 0.50, s * 0.22, 5);
      c.fill();
      c.fillStyle = "rgba(255, 255, 255, 0.45)";
      starShape(c, -s * 0.06, -s * 0.06, s * 0.20, s * 0.09, 5);
      c.fill();
      break;
    }
    case "crown": {
      c.fillStyle = "#ffd34d";
      c.beginPath();
      c.moveTo(-s * 0.46, s * 0.28);
      c.lineTo(-s * 0.46, -s * 0.20);
      c.lineTo(-s * 0.22, s * 0.02);
      c.lineTo(0, -s * 0.34);
      c.lineTo(s * 0.22, s * 0.02);
      c.lineTo(s * 0.46, -s * 0.20);
      c.lineTo(s * 0.46, s * 0.28);
      c.closePath();
      c.fill();
      c.fillStyle = "#ff6b8a";
      c.beginPath();
      c.arc(0, -s * 0.16, s * 0.07, 0, Math.PI * 2);
      c.fill();
      c.fillStyle = "#4d9de0";
      c.beginPath();
      c.arc(-s * 0.28, 0, s * 0.055, 0, Math.PI * 2);
      c.arc(s * 0.28, 0, s * 0.055, 0, Math.PI * 2);
      c.fill();
      break;
    }
    case "wand": {
      c.strokeStyle = "#6b4a2a";
      c.lineWidth = s * 0.10;
      c.beginPath();
      c.moveTo(-s * 0.26, s * 0.48);
      c.lineTo(s * 0.10, -s * 0.20);
      c.stroke();
      c.fillStyle = "#ffd34d";
      starShape(c, s * 0.20, -s * 0.34, s * 0.24, s * 0.10, 5);
      c.fill();
      c.fillStyle = "#fff3b0";
      c.beginPath();
      c.arc(-s * 0.30, -s * 0.30, s * 0.045, 0, Math.PI * 2);
      c.arc(s * 0.46, -s * 0.02, s * 0.035, 0, Math.PI * 2);
      c.arc(-s * 0.02, -s * 0.52, s * 0.03, 0, Math.PI * 2);
      c.fill();
      break;
    }
    case "lantern": {
      c.strokeStyle = "#4a4a5a";
      c.lineWidth = s * 0.06;
      c.beginPath();
      c.arc(0, -s * 0.40, s * 0.16, Math.PI, 0);
      c.stroke();
      c.fillStyle = "#4a4a5a";
      c.fillRect(-s * 0.30, -s * 0.34, s * 0.60, s * 0.08);
      c.fillRect(-s * 0.30, s * 0.24, s * 0.60, s * 0.08);
      c.fillRect(-s * 0.24, -s * 0.28, s * 0.48, s * 0.54);
      c.fillStyle = "#ffd97a";
      c.fillRect(-s * 0.16, -s * 0.22, s * 0.32, s * 0.42);
      c.fillStyle = "rgba(255, 240, 170, 0.35)";
      c.beginPath();
      c.arc(0, 0, s * 0.34, 0, Math.PI * 2);
      c.fill();
      break;
    }
    case "key": {
      c.strokeStyle = "#d8b24a";
      c.lineWidth = s * 0.12;
      c.beginPath();
      c.arc(-s * 0.20, -s * 0.18, s * 0.16, 0, Math.PI * 2);
      c.stroke();
      c.beginPath();
      c.moveTo(-s * 0.05, s * 0.02);
      c.lineTo(s * 0.32, s * 0.40);
      c.stroke();
      c.beginPath();
      c.moveTo(s * 0.18, s * 0.54);
      c.lineTo(s * 0.34, s * 0.38);
      c.moveTo(s * 0.28, s * 0.42);
      c.lineTo(s * 0.40, s * 0.54);
      c.stroke();
      break;
    }
    case "umbrella": {
      c.fillStyle = "#4d9de0";
      c.beginPath();
      c.arc(0, -s * 0.02, s * 0.50, Math.PI, 0);
      c.closePath();
      c.fill();
      c.strokeStyle = "#2a6aa0";
      c.lineWidth = s * 0.035;
      for (const dx of [-0.32, 0, 0.32]) {
        c.beginPath();
        c.moveTo(0, -s * 0.02);
        c.lineTo(dx * s * 1.4, -s * 0.02 + s * 0.02);
        c.stroke();
      }
      c.strokeStyle = "#6b4a2a";
      c.lineWidth = s * 0.08;
      c.beginPath();
      c.moveTo(0, -s * 0.02);
      c.lineTo(0, s * 0.34);
      c.quadraticCurveTo(0, s * 0.56, s * 0.18, s * 0.50);
      c.stroke();
      break;
    }
    case "ice_cream": {
      c.fillStyle = "#d9a05b";
      c.beginPath();
      c.moveTo(-s * 0.28, 0);
      c.lineTo(s * 0.28, 0);
      c.lineTo(0, s * 0.55);
      c.closePath();
      c.fill();
      c.fillStyle = "#ff9ab8";
      c.beginPath();
      c.arc(0, -s * 0.14, s * 0.27, 0, Math.PI * 2);
      c.arc(-s * 0.13, -s * 0.32, s * 0.18, 0, Math.PI * 2);
      c.fill();
      c.fillStyle = "#fff3d6";
      c.beginPath();
      c.arc(s * 0.14, -s * 0.34, s * 0.16, 0, Math.PI * 2);
      c.fill();
      c.fillStyle = "#e84545";
      c.beginPath();
      c.arc(0, -s * 0.50, s * 0.07, 0, Math.PI * 2);
      c.fill();
      break;
    }
    case "mug": {
      c.fillStyle = "#e9eef5";
      c.strokeStyle = "#b7c3d4";
      c.lineWidth = s * 0.05;
      c.beginPath();
      c.moveTo(-s * 0.30, -s * 0.22);
      c.lineTo(s * 0.22, -s * 0.22);
      c.lineTo(s * 0.18, s * 0.34);
      c.lineTo(-s * 0.26, s * 0.34);
      c.closePath();
      c.fill();
      c.stroke();
      c.beginPath();
      c.arc(s * 0.26, s * 0.03, s * 0.16, -Math.PI / 2, Math.PI / 2);
      c.stroke();
      c.strokeStyle = "#c9d3e0";
      c.lineWidth = s * 0.04;
      c.beginPath();
      c.moveTo(-s * 0.12, -s * 0.34);
      c.quadraticCurveTo(-s * 0.22, -s * 0.46, -s * 0.10, -s * 0.56);
      c.moveTo(s * 0.06, -s * 0.34);
      c.quadraticCurveTo(-s * 0.04, -s * 0.46, s * 0.08, -s * 0.56);
      c.stroke();
      c.fillStyle = "#8a5a2a";
      c.fillRect(-s * 0.30, -s * 0.22, s * 0.52, s * 0.06);
      break;
    }
    case "map": {
      c.fillStyle = "#f2dfb0";
      c.strokeStyle = "#b08a5a";
      c.lineWidth = s * 0.05;
      c.beginPath();
      c.moveTo(-s * 0.44, -s * 0.30);
      c.lineTo(s * 0.40, -s * 0.26);
      c.lineTo(s * 0.44, s * 0.30);
      c.lineTo(-s * 0.40, s * 0.26);
      c.closePath();
      c.fill();
      c.stroke();
      c.strokeStyle = "#b08a5a";
      c.lineWidth = s * 0.03;
      c.setLineDash([s * 0.06, s * 0.05]);
      c.beginPath();
      c.moveTo(-s * 0.28, s * 0.12);
      c.quadraticCurveTo(0, -s * 0.16, s * 0.20, s * 0.02);
      c.stroke();
      c.setLineDash([]);
      c.strokeStyle = "#c0392b";
      c.lineWidth = s * 0.05;
      c.beginPath();
      c.moveTo(s * 0.16, -s * 0.08);
      c.lineTo(s * 0.30, s * 0.06);
      c.moveTo(s * 0.30, -s * 0.08);
      c.lineTo(s * 0.16, s * 0.06);
      c.stroke();
      break;
    }
    case "coin": {
      c.fillStyle = "#ffd34d";
      c.beginPath();
      c.arc(0, 0, s * 0.36, 0, Math.PI * 2);
      c.fill();
      c.strokeStyle = "#c99a2e";
      c.lineWidth = s * 0.05;
      c.beginPath();
      c.arc(0, 0, s * 0.26, 0, Math.PI * 2);
      c.stroke();
      c.fillStyle = "#c99a2e";
      starShape(c, 0, 0, s * 0.16, s * 0.07, 5);
      c.fill();
      break;
    }
    default:
      c.fillStyle = "#ffd34d";
      starShape(c, 0, 0, s * 0.45, s * 0.20, 5);
      c.fill();
  }
  c.restore();
}

/* Draw every item where its holder's hand is. A stage item sits on the
   ground with a small shadow. */
function drawStageItems(c, w, h, ground, t, pet, mage, chef) {
  const s = Math.max(7, h * 0.058);
  for (const [who, held] of castState.items) {
    if (!held || !held.name) continue;
    if (held.table) continue;          // drawn on its table instead
    if (who === "stage") {
      const x = w * (CAST_PLACES[held.place] || 0.5);
      c.fillStyle = "rgba(0, 0, 0, 0.22)";
      c.beginPath();
      c.ellipse(x, ground, s * 0.72, s * 0.14, 0, 0, Math.PI * 2);
      c.fill();
      drawCastItem(c, held.name, x, ground - s * 0.85, s, t);
    } else if (who === "adam") {
      const x = w * (0.5 + (castState.adamX - 0.5) * 0.35 + 0.075);
      drawCastItem(c, held.name, x, h * 0.635, s, t);
    } else if (who === "pet" && pet) {
      // In front of the paws, not over the mouth: the pet's face has to
      // stay readable for its expression.
      const dir = pet.facing < 0 ? -1 : 1;
      drawCastItem(c, held.name, pet.x * w + dir * s * 1.95,
        ground - h * 0.045, s * 0.85, t);
    } else if (who === "sorceress" && mage) {
      // Her free hand can sit past the stage edge, so keep the prop on
      // screen; a clamped item still reads as held beside her.
      const dir = mage.facing < 0 ? -1 : 1;
      const u = h * 0.083;
      const handX = mage.x * w - dir * u * 0.85;
      const x = Math.min(w - s * 0.85, Math.max(s * 0.85, handX));
      drawCastItem(c, held.name, x, ground - u * 2.35, s, t);
    } else if (who === "chef" && chef) {
      // His other hand is free; the jar stays in the first one.
      const dir = chef.facing < 0 ? -1 : 1;
      const u = h * 0.060;
      drawCastItem(c, held.name, chef.x * w + dir * u * 1.70,
        ground - u * 1.55, s * 0.9, t);
    }
  }
}

/* ------------------------------------------------------------------ */
/* tables and flash cards                                              */
/* ------------------------------------------------------------------ */

/* A table stands in front of the cast, so a prop on it reads as sitting
   on a real desk. `style` picks the look: wood, school or picnic. */
function drawTable(c, cx, half, topY, ground, style) {
  const thick = Math.max(4, (ground - topY) * 0.10);
  const top = style === "school" ? "#c9d4e2"
    : (style === "picnic" ? "#f7f2e6" : "#a9743f");
  const edge = style === "school" ? "#8f9cb0"
    : (style === "picnic" ? "#d6cbb4" : "#7f5222");
  c.fillStyle = "rgba(0, 0, 0, 0.26)";
  c.beginPath();
  c.ellipse(cx, ground, half * 1.06, Math.max(3, (ground - topY) * 0.055),
    0, 0, Math.PI * 2);
  c.fill();
  c.fillStyle = edge;
  const legW = Math.max(4, half * 0.10);
  c.fillRect(cx - half * 0.82, topY, legW, ground - topY);
  c.fillRect(cx + half * 0.82 - legW, topY, legW, ground - topY);
  c.fillStyle = top;
  c.fillRect(cx - half, topY - thick * 0.35, half * 2, thick);
  if (style === "picnic") {
    c.fillStyle = "#e84545";
    for (let i = 0; i < 6; i += 1) {
      for (let j = 0; j < 2; j += 1) {
        if ((i + j) % 2) continue;
        c.fillRect(cx - half + (i * half) / 3,
          topY - thick * 0.35 + (j * thick) / 2, half / 3, thick / 2);
      }
    }
  } else if (style === "school") {
    c.fillStyle = "#8794a8";
    c.fillRect(cx + half * 0.36, topY - thick * 1.6, half * 0.22, thick * 1.3);
    c.fillStyle = "#f2c744";
    c.fillRect(cx + half * 0.44, topY - thick * 2.8, thick * 0.4, thick * 2.3);
  } else {
    c.strokeStyle = "rgba(0, 0, 0, 0.15)";
    c.lineWidth = Math.max(1, thick * 0.15);
    for (let i = 1; i < 4; i += 1) {
      c.beginPath();
      c.moveTo(cx - half, topY - thick * 0.35 + (thick * i) / 4);
      c.lineTo(cx + half, topY - thick * 0.35 + (thick * i) / 4);
      c.stroke();
    }
  }
  c.strokeStyle = "rgba(0, 0, 0, 0.22)";
  c.lineWidth = Math.max(1, thick * 0.12);
  c.beginPath();
  c.moveTo(cx - half, topY + thick * 0.65);
  c.lineTo(cx + half, topY + thick * 0.65);
  c.stroke();
}

/* Every table, with its props laid out in a row on the top. */
function drawTables(c, w, h, ground, t) {
  if (!castState.tables.size) return;
  const half = Math.min(w * 0.22, h * 0.19);
  const topY = ground - h * 0.26;
  for (const [place, style] of castState.tables) {
    const cx = w * (CAST_PLACES[place] || 0.5);
    drawTable(c, cx, half, topY, ground, style);
    const props = [];
    for (const held of castState.items.values()) {
      if (held.table && held.place === place) props.push(held);
    }
    if (!props.length) continue;
    props.sort((a, b) => (a.slot || 0) - (b.slot || 0));
    const size = Math.max(7, h * 0.052);
    const spread = Math.min(half * 1.55, size * 1.7 * props.length);
    const gap = props.length > 1 ? spread / (props.length - 1) : 0;
    props.forEach((held, index) => {
      const x = cx - spread / 2 + gap * index;
      drawCastItem(c, held.name, x, topY - size * 0.95, size, t);
    });
  }
}

/* Text that shrinks until it fits the card. */
function cardText(c, text, x, y, size, maxWidth, color) {
  let px = size;
  for (let i = 0; i < 18; i += 1) {
    c.font = `700 ${px}px "Comic Sans MS", "Trebuchet MS", sans-serif`;
    if (c.measureText(text).width <= maxWidth || px <= 9) break;
    px *= 0.9;
  }
  c.fillStyle = color;
  c.textAlign = "center";
  c.textBaseline = "middle";
  c.fillText(text, x, y);
}

function drawCardShape(c, name, x, y, r) {
  c.fillStyle = "#ffd34d";
  c.strokeStyle = "#c99a2e";
  c.lineWidth = Math.max(2, r * 0.10);
  c.beginPath();
  if (name === "circle" || name === "oval") {
    c.ellipse(x, y, r, name === "oval" ? r * 0.62 : r, 0, 0, Math.PI * 2);
  } else if (name === "square") {
    c.rect(x - r * 0.85, y - r * 0.85, r * 1.7, r * 1.7);
  } else if (name === "rectangle") {
    c.rect(x - r, y - r * 0.6, r * 2, r * 1.2);
  } else if (name === "triangle") {
    c.moveTo(x, y - r);
    c.lineTo(x + r, y + r * 0.8);
    c.lineTo(x - r, y + r * 0.8);
    c.closePath();
  } else if (name === "heart") {
    c.moveTo(x, y + r * 0.8);
    c.bezierCurveTo(x - r * 1.4, y - r * 0.1, x - r * 0.6, y - r * 1.1,
      x, y - r * 0.35);
    c.bezierCurveTo(x + r * 0.6, y - r * 1.1, x + r * 1.4, y - r * 0.1,
      x, y + r * 0.8);
  } else if (name === "diamond") {
    c.moveTo(x, y - r);
    c.lineTo(x + r * 0.75, y);
    c.lineTo(x, y + r);
    c.lineTo(x - r * 0.75, y);
    c.closePath();
  } else {
    starShape(c, x, y, r, r * 0.45, 5);
  }
  c.fill();
  c.stroke();
}

/* A flash card at the top right of the stage. A quiz card hides its
   answer until the person answers; a reading card turns over by itself. */
function drawFlashCard(c, w, h, t) {
  const card = castState.card;
  if (!card) return;
  const width = Math.min(w * 0.42, h * 0.30);
  const height = width * 0.78;
  const x = w - width - w * 0.05;
  const y = h * 0.06;
  const radius = Math.min(width, height) * 0.09;
  const path = () => {
    c.beginPath();
    c.moveTo(x + radius, y);
    c.lineTo(x + width - radius, y);
    c.quadraticCurveTo(x + width, y, x + width, y + radius);
    c.lineTo(x + width, y + height - radius);
    c.quadraticCurveTo(x + width, y + height, x + width - radius, y + height);
    c.lineTo(x + radius, y + height);
    c.quadraticCurveTo(x, y + height, x, y + height - radius);
    c.lineTo(x, y + radius);
    c.quadraticCurveTo(x, y, x + radius, y);
    c.closePath();
  };
  c.save();
  c.fillStyle = "rgba(0, 0, 0, 0.30)";
  c.save();
  c.translate(4, 7);
  path();
  c.fill();
  c.restore();
  const paper = c.createLinearGradient(0, y, 0, y + height);
  paper.addColorStop(0, "#ffffff");
  paper.addColorStop(1, "#eef3ff");
  c.fillStyle = paper;
  path();
  c.fill();
  c.strokeStyle = "#5b6bb5";
  c.lineWidth = Math.max(2, width * 0.014);
  path();
  c.stroke();

  const cx = x + width / 2;
  const kind = String(card.kind || "text");
  const front = String(card.front || "");
  const answer = String(card.answer || "");
  const shown = cardShowsAnswer();
  if (kind === "color") {
    const sw = width * 0.46;
    const top = y + height * 0.20;
    c.fillStyle = String(card.color || "#cccccc");
    c.fillRect(cx - sw / 2, top, sw, sw * 0.60);
    c.strokeStyle = "#9aa5c4";
    c.lineWidth = Math.max(1.5, width * 0.008);
    c.strokeRect(cx - sw / 2, top, sw, sw * 0.60);
    cardText(c, front, cx, y + height * 0.74, width * 0.20, width * 0.84,
      "#2b3352");
  } else if (kind === "shape") {
    drawCardShape(c, String(card.shape || front), cx, y + height * 0.40,
      width * 0.17);
    cardText(c, front, cx, y + height * 0.80, width * 0.17, width * 0.84,
      "#2b3352");
  } else {
    cardText(c, front, cx, y + height * 0.40, width * 0.30, width * 0.86,
      "#2b3352");
    if (card.word) {
      cardText(c, String(card.word), cx, y + height * 0.60, width * 0.14,
        width * 0.84, "#7a83a8");
    }
    if (!answer) {
      // nothing to hide
    } else if (shown) {
      cardText(c, answer, cx, y + height * 0.78, width * 0.20, width * 0.86,
        "#1f9d55");
    } else {
      cardText(c, "?", cx, y + height * 0.78, width * 0.22, width * 0.86,
        "#b8c0d8");
    }
  }
  c.restore();
}

/* The cast canvas is wired here, after the cast state exists: the scene
   initialiser runs before it and must not touch it. */
(function initCastCanvas() {
  const canvas = $("#face-cast");
  if (!canvas) return;
  castState.canvas = canvas;
  castState.ctx = canvas.getContext("2d");
})();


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
  // The script is the answer. Do not speak a separate explanation for
  // this turn, even if its voice arrives after the last step.
  if (castState.replyHold) return;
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
  if (castState.replyHold) return;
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
/* cartoon voices                                                      */
/* ------------------------------------------------------------------ */

/* Each script line is real audio, not only a caption. The host renders
   Adam's line in his own voice and each side character in theirs; this
   page plays the clip on whatever device is looking at it. When the host
   cannot make a clip, the browser's own speech engine reads the line
   with a voice picked for that character. */

/* Fallback tuning only. The host clip is the main voice; keep these
   pitches in the same spirit as VOICE_SETTINGS in sepian_web_app.py. */
const CAST_VOICE_STYLE = {
  adam: { pitch: 0.82, rate: 1.0,
    match: ["daniel", "ryan", "george", "david", "male"] },
  sorceress: { pitch: 1.32, rate: 0.92,
    match: ["serena", "kate", "hazel", "female", "samantha"] },
  pet: { pitch: 2.0, rate: 1.25,
    match: ["female", "zira", "samantha"] },
  chef: { pitch: 1.58, rate: 1.12,
    match: ["child", "kid", "zira", "female", "samantha"] },
};

/* A slow TTS must not cut a line. The show holds this long after the step
   for the clip to arrive, then gives the browser voice a chance. */
const CAST_VOICE_WAIT_MS = 10000;

let castAudio = null;
let castVoiceToken = 0;
let castSpeechActive = false;
let castAudioUnlocked = false;
let castSpeechUnlocked = false;
let castUnlockToken = 0;
let castVoiceWarned = false;
const castVoiceCache = new Map();
let castPendingLine = null;

/* The voices have their own switch. Chat replies and cartoon lines are
   different jobs, so muting the chat must not silence a lesson. */
function castSoundOn() {
  const opt = $("#opt-cast-voice") || $("#opt-speak");
  return !!(opt && opt.checked);
}

/* One short notice if the browser refuses the first clip. The next tap
   unlocks the audio element, and the following line plays normally. */
function warnCastVoiceBlocked() {
  if (castVoiceWarned) return;
  castVoiceWarned = true;
  toast("Tap the page once so the character voices can play.");
}

function browserVoiceFor(who) {
  if (!("speechSynthesis" in window)) return null;
  const voices = window.speechSynthesis.getVoices() || [];
  if (!voices.length) return null;
  const style = CAST_VOICE_STYLE[who] || CAST_VOICE_STYLE.adam;
  const english = voices.filter((v) => /^en([-_]|$)/i.test(v.lang || ""));
  const pool = english.length ? english : voices;
  for (const hint of style.match) {
    const found = pool.find((v) => (v.name || "").toLowerCase()
      .includes(hint));
    if (found) return found;
  }
  return pool[0];
}

/* The browser fallback: a pitch and a pace per character, so even a
   device with only one installed voice keeps the three speakers apart. */
function speakCastLine(who, text) {
  if (!castSoundOn() || !text || !("speechSynthesis" in window)) return;
  const style = CAST_VOICE_STYLE[who] || CAST_VOICE_STYLE.adam;
  try {
    window.speechSynthesis.cancel();
    castSpeechActive = true;
    phoneHoldForReply();
    const utter = new SpeechSynthesisUtterance(String(text).slice(0, 300));
    const voice = browserVoiceFor(who);
    if (voice) utter.voice = voice;
    utter.lang = (voice && voice.lang) || "en-GB";
    utter.pitch = style.pitch;
    utter.rate = style.rate;
    utter.onend = () => { castSpeechActive = false; phoneReleaseReply(); };
    utter.onerror = () => { castSpeechActive = false; phoneReleaseReply(); };
    window.speechSynthesis.speak(utter);
  } catch (e) {
    castSpeechActive = false;
    phoneReleaseReply();
  }
}

function stopCastVoice() {
  castVoiceToken += 1;
  castUnlockToken += 1;
  try {
    if (castAudio) {
      castAudio.onended = null;
      castAudio.onerror = null;
      castAudio.onloadedmetadata = null;
      castAudio.onplaying = null;
      castAudio.pause();
      castAudio.currentTime = 0;
    }
  } catch (e) { /* sound is never an error path */ }
  if (castSpeechActive && "speechSynthesis" in window) {
    try { window.speechSynthesis.cancel(); } catch (e) { /* ignore */ }
  }
  if (castSpeechActive) phoneReleaseReply();
  castSpeechActive = false;
}

/* Ask the host for one line. The cache holds the promise, so two steps
   with the same words share one request. A failed request returns null
   and the browser voice takes over. */
function requestCastVoice(who, text) {
  const key = who + "\u0000" + text;
  if (castVoiceCache.has(key)) return castVoiceCache.get(key);
  const pending = api("/api/say", {
    quiet: true, method: "POST", body: { who, text },
  }).then((data) => {
    if (data && data.url) return data;
    castVoiceCache.delete(key);
    return null;
  }).catch(() => {
    // A busy host or a short network fault must not silence that line
    // for the rest of the page. The next use asks again.
    castVoiceCache.delete(key);
    return null;
  });
  castVoiceCache.set(key, pending);
  if (castVoiceCache.size > 160) {
    castVoiceCache.delete(castVoiceCache.keys().next().value);
  }
  return pending;
}

function playCastLine(who, text, seconds) {
  if (!text || !castSoundOn()) return;
  stopCastVoice();
  const token = castVoiceToken;
  const step = castState.step;
  castPendingLine = {
    who, text, seconds: Number(seconds) || 0, step,
    ready: false, played: false,
    until: Math.max(performance.now()
      + Math.max(1, Number(seconds) || 0) * 1000, castState.stepUntil)
      + CAST_VOICE_WAIT_MS,
  };
  requestCastVoice(who, text).then((clip) => {
    if (token !== castVoiceToken || step !== castState.step) return;
    castState.voicePending = false;
    if (!clip || !clip.url) {
      if (castPendingLine) castPendingLine.played = true;
      speakCastLine(who, text);
      return;
    }
    // The host knows the clip length; extend the step now, before the
    // audio even loads, so a short step cannot cut the line off.
    const known = Number(clip.seconds) || 0;
    if (known > 0) {
      const need = performance.now() + (known + 0.4) * 1000;
      if (need > castState.stepUntil) castState.stepUntil = need;
    }
    let fellBack = false;
    const fallback = (mediaFailed) => {
      if (fellBack) return;
      fellBack = true;
      if (mediaFailed && castPendingLine) castPendingLine.played = true;
      speakCastLine(who, text);
    };
    try {
      if (!castAudio) castAudio = new Audio();
      castAudio.onended = null;
      castAudio.onerror = null;
      castAudio.onloadedmetadata = null;
      castAudio.pause();
      castAudio.src = clip.url;
      castUnlockToken += 1;
      if (castPendingLine && castPendingLine.step === step) {
        castPendingLine.ready = true;
      }
      castAudio.onplaying = () => {
        castAudioUnlocked = true;
        if (castPendingLine && castPendingLine.step === step) {
          castPendingLine.played = true;
        }
      };
      castAudio.onloadedmetadata = () => {
        const length = Number(castAudio.duration)
          || Number(clip.seconds) || 0;
        if (length > 0 && castState.step === step) {
          const need = performance.now() + (length + 0.4) * 1000;
          if (need > castState.stepUntil) castState.stepUntil = need;
        }
      };
      castAudio.onended = () => phoneReleaseReply();
      castAudio.onerror = () => fallback(true);
      phoneHoldForReply();
      const started = castAudio.play();
      if (started && typeof started.then === "function") {
        started.then(() => { castAudioUnlocked = true; }).catch(() => {
          warnCastVoiceBlocked();
          fallback(false);
        });
      }
    } catch (e) {
      fallback(true);
    }
  });
}

/* A phone blocks a clip that starts before any real gesture. The first
   tap unlocks the audio element and retries the line that was blocked. */
function unlockCastSound() {
  if (!castSoundOn()) return;
  if (castPendingLine && !castPendingLine.played && castPendingLine.ready
      && castPendingLine.step === castState.step
      && performance.now() < castPendingLine.until
      && castAudio && castAudio.paused) {
    const pending = castPendingLine;
    stopCastVoice();
    castAudio.onplaying = () => {
      castAudioUnlocked = true;
      pending.played = true;
    };
    try {
      const started = castAudio.play();
      if (started && typeof started.then === "function") {
        started.then(() => {
          castAudioUnlocked = true;
          pending.played = true;
        }).catch(() => { /* the next tap tries again */ });
      } else {
        castAudioUnlocked = true;
        pending.played = true;
      }
    } catch (e) { /* the next tap tries again */ }
    return;
  }
  // A phone blocks a clip that starts later in the show. Play a silent
  // sample from the same audio element during this real tap, so the
  // browser treats the element as unlocked for every later line.
  if (!castAudioUnlocked) {
    try {
      if (!castAudio) castAudio = new Audio();
      if (!castAudio.paused) return;
      castAudio.onended = null;
      castAudio.onerror = null;
      castAudio.src = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=";
      const token = ++castUnlockToken;
      const started = castAudio.play();
      if (started && typeof started.then === "function") {
        started.then(() => { castAudioUnlocked = true; })
          .catch(() => { castAudioUnlocked = false; });
      } else {
        castAudioUnlocked = true;
      }
      setTimeout(() => {
        if (token !== castUnlockToken) return;
        if (castState.voicePending || !castAudio.paused) return;
        if (castPendingLine && !castPendingLine.played) return;
        try {
          castAudio.removeAttribute("src");
          castAudio.load();
        } catch (e) { /* ignore */ }
      }, 120);
    } catch (e) { castAudioUnlocked = false; }
  }
  // The browser speech fallback also needs a gesture on some devices.
  // Do this once: a silent utterance on every tap could queue behind a
  // real fallback line.
  if ("speechSynthesis" in window && !castSpeechActive
      && !castSpeechUnlocked) {
    try {
      castSpeechUnlocked = true;
      const silent = new SpeechSynthesisUtterance(".");
      silent.volume = 0;
      silent.rate = 2;
      window.speechSynthesis.speak(silent);
    } catch (e) { /* ignore */ }
  }
}

for (const gesture of ["pointerdown", "keydown", "touchstart"]) {
  document.addEventListener(gesture, unlockCastSound, { passive: true });
}

/* ------------------------------------------------------------------ */
/* menus                                                               */
/* ------------------------------------------------------------------ */

const MENUS = [
  ["btn-sys", "menu-sys"],
  ["btn-vis", "menu-vis"],
  ["btn-life", "menu-life"],
  ["btn-soc", "menu-soc"],
  ["btn-menu", "menu-main"],
  ["btn-qs", "menu-qs"],
  ["btn-detector", "menu-detector"],
  ["btn-video", "menu-video"],
  ["btn-mood", "menu-mood"],
  ["btn-plugins", "menu-plugins"],
  ["btn-device", "menu-device"],
  ["btn-lights", "menu-lights"],
  ["btn-desktop", "menu-desktop"],
  ["btn-audio", "menu-audio"],
  ["btn-inst", "menu-inst"],
  ["btn-models", "menu-models"],
];

/* Close every menu, except the one (or the ones) still in use. A submenu
   keeps its parent open, so both ids arrive here. */
function closeMenus(keep) {
  const kept = Array.isArray(keep) ? keep : (keep ? [keep] : []);
  for (const [btnId, menuId] of MENUS) {
    const btn = $("#" + btnId), menu = $("#" + menuId);
    if (!btn || !menu) continue;
    if (kept.includes(menu)) continue;
    menu.hidden = true;
    btn.setAttribute("aria-expanded", "false");
  }
}

/* Where a menu sits: under its own button for a toolbar menu, beside it for
   a submenu. The work is done in viewport pixels, then made relative to the
   menu's offset parent (the header), so the launch bar above never pushes a
   menu down. */
function placeMenu(menu, btn) {
  const box = menu.getBoundingClientRect();
  const at = btn.getBoundingClientRect();
  const parent = btn.closest(".menu");
  let left;
  let top;
  if (parent) {
    const pbox = parent.getBoundingClientRect();
    left = pbox.right + 4;
    if (left + box.width > window.innerWidth - 8) {
      left = pbox.left - box.width - 4;
    }
    top = at.top - 6;
  } else {
    left = at.left;
    top = at.bottom + 6;
  }
  left = Math.max(8, Math.min(left, window.innerWidth - box.width - 8));
  top = Math.max(8, Math.min(top, window.innerHeight - box.height - 8));
  const origin = menu.offsetParent
    ? menu.offsetParent.getBoundingClientRect() : { left: 0, top: 0 };
  menu.style.left = Math.round(left - origin.left) + "px";
  menu.style.top = Math.round(top - origin.top) + "px";
}

function openMenu(btn, menu) {
  const parentMenu = btn.closest(".menu");
  closeMenus(parentMenu ? [menu, parentMenu] : menu);
  menu.hidden = false;
  placeMenu(menu, btn);
  fitOpenMenu(menu);
  btn.setAttribute("aria-expanded", "true");
  const first = menu.querySelector("button:not([disabled])");
  if (first) first.focus();
}

/* A menu whose content arrives after it opens (Models) can grow past the
   bottom of a short window; pull it back up once it has its real height. */
function fitOpenMenu(menu) {
  if (!menu || menu.hidden) return;
  /* Compare viewport rectangles: style.top is relative to the header. */
  const overflow = menu.getBoundingClientRect().bottom
    - (window.innerHeight - 12);
  if (overflow <= 0) return;
  menu.style.top = Math.max(12, (parseFloat(menu.style.top) || 0) - overflow) + "px";
}

for (const [btnId, menuId] of MENUS) {
  const btn = $("#" + btnId), menu = $("#" + menuId);
  if (!btn || !menu) continue;
  btn.addEventListener("click", (event) => {
    event.stopPropagation();
    if (menu.hidden) {
      openMenu(btn, menu);
      if (menuId === "menu-inst") refreshInstances();
      if (menuId === "menu-audio") audioLoad();
      if (menuId === "menu-models") loadModels();
    } else closeMenus();
  });
  menu.addEventListener("keydown", (event) => {
    const items = Array.from(menu.querySelectorAll("button:not([disabled])"));
    /* The Audio menu holds sliders, not buttons, so there is nothing to
       walk with the arrow keys. */
    if (!items.length) {
      if (event.key === "Escape") {
        closeMenus();
        btn.focus();
      }
      return;
    }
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

/* Keep the Models menu on screen while its list fills and wraps. */
if ("ResizeObserver" in window) {
  const modelsMenu = $("#menu-models");
  if (modelsMenu) {
    new ResizeObserver(() => fitOpenMenu(modelsMenu)).observe(modelsMenu);
  }
}

document.addEventListener("click", (event) => {
  if (!event.target.closest(".menu") && !event.target.closest(".tb")) closeMenus();
});

/* ------------------------------------------------------------------ */
/* audio: speaker and microphone volume                                */
/* ------------------------------------------------------------------ */

const audioSliders = {
  speaker: $("#audio-speaker"),
  mic: $("#audio-mic"),
};
const audioOutputs = {
  speaker: $("#audio-speaker-v"),
  mic: $("#audio-mic-v"),
};
const audioStatus = $("#audio-status");

function audioPaint(state) {
  if (!state || !state.ok) {
    if (audioStatus) {
      audioStatus.textContent = (state && state.error)
        || "The sound mixer is not available.";
    }
    return;
  }
  for (const kind of ["speaker", "mic"]) {
    const row = state[kind];
    const slider = audioSliders[kind];
    if (!row || !slider) continue;
    slider.value = String(row.percent);
    slider.setAttribute("aria-valuetext", `${row.percent}%${row.muted ? " (muted)" : ""}`);
    if (audioOutputs[kind]) {
      audioOutputs[kind].textContent = `${row.percent}%${row.muted ? " · muted" : ""}`;
    }
  }
  if (audioStatus) audioStatus.textContent = "";
}

async function audioLoad() {
  try {
    audioPaint(await api("/api/audio"));
  } catch (error) {
    if (audioStatus) audioStatus.textContent = error.message;
  }
}

for (const kind of ["speaker", "mic"]) {
  const slider = audioSliders[kind];
  if (!slider) continue;
  slider.addEventListener("input", () => {
    if (audioOutputs[kind]) audioOutputs[kind].textContent = `${slider.value}%`;
  });
  slider.addEventListener("change", async () => {
    try {
      audioPaint(await api("/api/audio", {
        method: "POST",
        body: { target: kind, percent: Number(slider.value) },
      }));
    } catch (error) {
      if (audioStatus) audioStatus.textContent = error.message;
    }
  });
}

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
/* models: what Sepian runs, and where each model lives                */
/* ------------------------------------------------------------------ */

function renderModels(result) {
  const list = $("#models-list");
  const status = $("#models-status");
  if (!list || !status) return;
  list.textContent = "";
  const groups = Array.isArray(result && result.groups) ? result.groups : [];
  let count = 0;
  for (const group of groups) {
    const items = Array.isArray(group.items) ? group.items : [];
    if (!items.length) continue;
    const section = el("div", { class: "models-group" });
    section.append(el("h4", { text: group.title || "Models" }));
    for (const item of items) {
      count += 1;
      const row = el("div", { class: "model-row" });
      const info = el("div", { class: "model-info" });
      info.append(el("span", { class: "model-name", text: item.name || "unknown" }));
      if (item.location) {
        info.append(el("span", { class: "model-loc", text: item.location }));
      }
      if (item.device) {
        info.append(el("span", { class: "model-device", text: item.device }));
      }
      if (item.detail) {
        info.append(el("span", { class: "model-detail", text: item.detail }));
      }
      row.append(info);
      if (item.state) {
        row.append(el("span", {
          class: "model-state" + (item.state_kind ? " " + item.state_kind : ""),
          text: item.state,
        }));
      }
      if (item.action) {
        const label = item.action.label || "Use";
        const button = el("button", {
          type: "button",
          class: "btn small model-action",
          text: label,
          title: item.action.detail ? `${label} — ${item.action.detail}` : label,
        });
        button.addEventListener("click", (event) => {
          event.stopPropagation();
          switchMainModel(item.action, button);
        });
        row.append(button);
      }
      section.append(row);
    }
    list.append(section);
  }
  status.textContent = count
    ? `${count} models — active first, then the box and CPU/GPU.`
    : "No models were reported.";
  fitOpenMenu($("#menu-models"));
}

async function switchMainModel(choice, button) {
  const status = $("#models-status");
  if (status) {
    status.textContent = choice.kind === "revert"
      ? "Changing back…"
      : `Switching to ${choice.model}…`;
  }
  if (button) button.disabled = true;
  try {
    const body = choice.kind === "revert"
      ? { revert: true }
      : {
        model: choice.model,
        url: choice.url,
        type: choice.type,
        num_ctx: choice.num_ctx,
        disable_thinking: choice.disable_thinking,
        request_timeout: choice.request_timeout,
        stream_chunk_timeout: choice.stream_chunk_timeout,
      };
    const result = await api("/api/models/main", { method: "POST", body });
    await loadModels();
    if (status) {
      status.textContent = `Main model: ${result.model} — ${result.server_type} at ${result.server_url}.`;
    }
  } catch (e) {
    if (status) status.textContent = `Could not change the main model: ${e.message}`;
    if (button) button.disabled = false;
  }
}

async function loadModels() {
  const list = $("#models-list"), status = $("#models-status");
  if (!list || !status) return;
  if (!list.childElementCount) status.textContent = "Checking where the models live…";
  try {
    renderModels(await api("/api/models"));
  } catch (e) {
    status.textContent = `Could not list models: ${e.message}`;
  }
}

const modelsRefresh = $("#models-refresh");
if (modelsRefresh) {
  modelsRefresh.addEventListener("click", (event) => {
    event.stopPropagation();
    loadModels();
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
  $("#mi-game").setAttribute("aria-checked", f.game_mode ? "true" : "false");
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

/* ---- password gate ---- */
/* Chat needs nothing; every other part of Sepian answers 401 with
   needs_password, and this dialog turns that into one question. */
function openUnlock() {
  const error = $("#unlock-error");
  if (error) error.hidden = true;
  showDialog("dlg-unlock");
  const input = $("#unlock-password");
  if (input) { input.value = ""; setTimeout(() => input.focus(), 30); }
}

async function submitUnlock(event) {
  if (event) event.preventDefault();
  const input = $("#unlock-password");
  const error = $("#unlock-error");
  const password = input ? input.value : "";
  if (!password) return;
  try {
    const res = await fetch("/unlock", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        password, next: location.pathname + location.search,
      }),
    });
    if (!res.ok) throw new Error("refused");
    closeDialog("dlg-unlock");
    location.reload();
  } catch (e) {
    if (error) error.hidden = false;
    if (input) { input.select(); input.focus(); }
  }
}

{
  const form = $("#unlock-form");
  const cancel = $("#unlock-cancel");
  if (form) form.addEventListener("submit", submitUnlock);
  if (cancel) cancel.addEventListener("click", () => closeDialog("dlg-unlock"));
}

/* ---- chat account ---- */
/* An account names this visitor in the conversation and gives their chat a
   file of its own, so it is the same chat on every device. It is not the
   owner's password and never opens the gated pages. */

let accountName = "";

function openAccount() {
  const status = $("#account-status");
  const error = $("#account-error");
  if (error) error.hidden = true;
  if (status) {
    status.textContent = accountName
      ? `Signed in as ${accountName}. Your conversation is saved under this account, and Sepian knows your name.`
      : "An account is required to use Sepian. Sign in or create one on the sign-in page; it keeps your conversation saved and lets Sepian know your name.";
  }
  const submit = $("#account-submit");
  const create = $("#account-create");
  const out = $("#account-signout");
  if (submit) submit.hidden = !!accountName;
  if (create) create.hidden = !!accountName;
  if (out) out.hidden = !accountName;
  showDialog("dlg-account");
  const input = $("#account-user");
  if (input && !accountName) setTimeout(() => input.focus(), 30);
}

async function submitAccount(path) {
  const user = ($("#account-user") || {}).value || "";
  const password = ($("#account-password") || {}).value || "";
  const error = $("#account-error");
  try {
    const res = await api(path, { method: "POST", body: { user, password } });
    accountName = (res && res.name) || user;
    closeDialog("dlg-account");
    toast(`Signed in as ${accountName}.`);
    /* The chat is chosen from the sign-in cookie on the server, so reload
       to attach this page to the account's conversation. */
    location.reload();
  } catch (e) {
    if (error) {
      error.textContent = e.message || "That did not work.";
      error.hidden = false;
    }
  }
}

{
  const form = $("#account-form");
  const create = $("#account-create");
  const out = $("#account-signout");
  const close = $("#account-close");
  if (form) form.addEventListener("submit", (event) => {
    event.preventDefault();
    submitAccount("/api/account/login");
  });
  if (create) create.addEventListener("click", (event) => {
    event.preventDefault();
    submitAccount("/api/account/register");
  });
  if (out) out.addEventListener("click", async () => {
    try { await api("/api/account/logout", { method: "POST", body: {} }); }
    catch (e) { /* signing out is best-effort; reload shows the truth */ }
    location.reload();
  });
  if (close) close.addEventListener("click", () => closeDialog("dlg-account"));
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
  api("/api/send", { method: "POST", body: { text, chat: CHAT_ID } })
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

/* Put the Supervisor's background ticks and the responsibilities reminder
   back on after a picture or clip has finished on the model box. Generation
   itself parks them; nothing else resumes them, so this is the switch that
   says the job is really over. */
const generationOverBtn = $("#btn-generation-over");
if (generationOverBtn) {
  generationOverBtn.addEventListener("click", async () => {
    try {
      const data = await api("/api/action", {
        method: "POST", body: { name: "generation_over" } });
      const result = (data && data.result) || {};
      toast(result.message || "Supervisor and reminders back on.");
    } catch (e) {
      toast(`Generation over failed: ${e.message}`, true);
    }
  });
}

/* attachments */
$("#btn-attach").addEventListener("click", () => $("#file-input").click());

/* ---- photo from this device's camera ---- */

const snap = { stream: null, busy: false, facing: "environment" };

/* Why this page cannot open a camera, or null when it can. Same rules as the
   microphone: the browser only offers getUserMedia on a trusted page, so a
   phone needs the https address rather than http://<lan-ip>. */
function snapProblem() {
  if (!window.isSecureContext) {
    return "The camera needs a trusted page: this one is not a secure "
      + "context, so the browser hides it. Open the https address printed by "
      + "sepian_web.py, or accept the certificate warning (Advanced → Proceed).";
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    return "This browser exposes no camera API on this page. Open the "
      + "https address printed by sepian_web.py.";
  }
  return null;
}

function stopSnapStream() {
  if (snap.stream) {
    for (const track of snap.stream.getTracks()) track.stop();
    snap.stream = null;
  }
  const video = $("#snap-video");
  if (video) video.srcObject = null;
}

/* Open (or reopen) the stream on one camera. `facing` is a hint, not a
   demand: "ideal" lets a laptop with one camera still answer. */
async function startSnapStream(facing) {
  const video = $("#snap-video");
  if (!video) return;
  stopSnapStream();
  const stream = await navigator.mediaDevices.getUserMedia({
    video: {
      facingMode: { ideal: facing },
      width: { ideal: 1280 },
      height: { ideal: 960 },
    },
    audio: false,
  });
  snap.stream = stream;
  snap.facing = facing;
  video.srcObject = stream;
  // A selfie mirrored in the preview should be saved the way it looks.
  video.style.transform = facing === "user" ? "scaleX(-1)" : "";
  const started = video.play();
  if (started && started.catch) started.catch(() => {});
}

async function openSnap() {
  const problem = snapProblem();
  if (problem) {
    toast(problem, true);
    return;
  }
  try {
    await startSnapStream(snap.facing);
  } catch (e) {
    toast(`camera: ${e.message}`, true);
    return;
  }
  showDialog("dlg-snap");
  report(`photo: ${snap.facing === "user" ? "front" : "rear"} camera open`);
}

async function switchSnapCamera() {
  const problem = snapProblem();
  if (problem) {
    toast(problem, true);
    return;
  }
  const previous = snap.facing;
  const wanted = previous === "user" ? "environment" : "user";
  try {
    await startSnapStream(wanted);
  } catch (e) {
    // A tablet with one camera, or a phone that refuses the other lens:
    // keep the picture we had rather than a dead preview.
    toast(`camera: ${e.message}`, true);
    try {
      await startSnapStream(previous);
    } catch (again) {
      toast(`camera: ${again.message}`, true);
    }
    return;
  }
  report(`photo: switched to the ${wanted === "user" ? "front" : "rear"} camera`);
}

function closeSnap() {
  stopSnapStream();
  closeDialog("dlg-snap");
}

async function takeSnap() {
  const video = $("#snap-video");
  if (!video || !video.videoWidth || snap.busy) return;
  // 1600px on the long edge is plenty for a vision model and keeps the
  // upload small on a phone connection.
  const scale = Math.min(1, 1600 / Math.max(video.videoWidth, video.videoHeight));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(video.videoWidth * scale);
  canvas.height = Math.round(video.videoHeight * scale);
  const ctx = canvas.getContext("2d");
  if (snap.facing === "user") {
    // Match the mirrored selfie preview, so the photo is what you saw.
    ctx.translate(canvas.width, 0);
    ctx.scale(-1, 1);
  }
  ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
  snap.busy = true;
  try {
    const blob = await new Promise((resolve) =>
      canvas.toBlob(resolve, "image/jpeg", 0.9));
    if (!blob) throw new Error("could not encode the photo");
    const stamp = new Date().toISOString().replace(/[:.]/g, "-");
    await api("/api/attach?name=" + encodeURIComponent(`photo-${stamp}.jpg`), {
      method: "POST",
      body: blob,
      headers: { "Content-Type": "application/octet-stream" },
    });
    toast("Photo attached to your next message.");
    if (messageBox) messageBox.focus();
  } catch (e) {
    toast(`photo: ${e.message}`, true);
  } finally {
    snap.busy = false;
  }
}

$("#btn-snap").addEventListener("click", openSnap);
$("#snap-switch").addEventListener("click", switchSnapCamera);
$("#snap-take").addEventListener("click", takeSnap);
$("#snap-close").addEventListener("click", closeSnap);
/* Esc or a backdrop close must release the camera too, or the indicator
   light stays on with nothing using it. */
$("#dlg-snap").addEventListener("close", stopSnapStream);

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
  const castVoice = $("#opt-cast-voice");
  try {
    localStorage.setItem("sepian-prefs", JSON.stringify({
      speak: $("#opt-speak").checked,
      castVoice: castVoice ? castVoice.checked : true,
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
  const castVoice = $("#opt-cast-voice");
  if (castVoice) castVoice.checked = saved.castVoice !== false;
  if (saved.large) $("#opt-large").checked = true;
  $("#opt-contrast").checked = saved.contrast !== false;
  if (saved.motion === false) $("#opt-motion").checked = false;
  applyPrefs();
}

for (const id of ["opt-speak", "opt-cast-voice",
                  "opt-large", "opt-contrast", "opt-motion"]) {
  const box = $("#" + id);
  if (box) box.addEventListener("change", applyPrefs);
}

/* ------------------------------------------------------------------ */
/* TV link: newest tunnel address, straight from the server            */
/* ------------------------------------------------------------------ */

function copyText(text) {
  /* navigator.clipboard needs a secure context and the LAN page is plain
     http, so keep the textarea fallback for the TV and phone case. */
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise((resolve, reject) => {
    const box = document.createElement("textarea");
    box.value = text;
    box.setAttribute("readonly", "");
    box.style.position = "fixed";
    box.style.opacity = "0";
    document.body.appendChild(box);
    box.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(box);
    if (ok) resolve(); else reject(new Error("copy blocked"));
  });
}

async function refreshTvLink() {
  const link = $("#tv-link");
  if (!link) return;
  try {
    const resp = await fetch("/api/link", {cache: "no-store"});
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const data = await resp.json();
    if (!data || !data.ok || !data.page) {
      link.textContent = "no link yet";
      link.removeAttribute("href");
      return;
    }
    link.textContent = data.tunnel || data.page;
    link.href = data.page;
    link.title = data.page;
    const when = $("#tv-link-when");
    if (when) when.textContent = data.minted ? "last refreshed " + data.minted : "";
  } catch (e) {
    link.textContent = "link unavailable";
  }
}

const tvCopyBtn = $("#tv-link-copy");
if (tvCopyBtn) {
  tvCopyBtn.addEventListener("click", async () => {
    const link = $("#tv-link");
    if (!link || !link.getAttribute("href")) return;
    try {
      await copyText(link.href);
      tvCopyBtn.textContent = "Copied";
      setTimeout(() => { tvCopyBtn.textContent = "Copy"; }, 1600);
    } catch (e) {
      tvCopyBtn.textContent = "Copy failed";
    }
  });
}

refreshTvLink();
setInterval(refreshTvLink, 120000);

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
  ["#btn-pics", "/pics/", "homo-pics", "popup=yes,width=1280,height=900"],
  ["#btn-terminal", "/terminal", "homo-terminal", "popup=yes,width=1180,height=760"],
  // Blink is not a HoMo app; it just opens the same way, in its own window.
  ["#btn-blink", "/blink", "blink-cameras", "popup=yes,width=1280,height=900"],
  ["#btn-wyze", "/wyze", "wyze-cameras", "popup=yes,width=1240,height=900"],
];

/* Apps that also have a box on this page. Their toolbar button reveals that
   box instead of popping a separate window: on a TV there is no window
   manager to find, and "Open in window" is still inside the box header. */
const HOMO_PANELS = {
  "/coder": "coder-panel",
  "/vision": "vision-panel",
  "/tunes": "tunes-panel",
};

for (const [selector, path, windowName, features] of HOMO_LAUNCHES) {
  const button = $(selector);
  if (!button) continue;
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    closeMenus();
    const panelId = HOMO_PANELS[path];
    const panel = panelId ? document.getElementById(panelId) : null;
    if (panel) {
      panel.hidden = false;
      if (panel.scrollIntoView) {
        panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      return;
    }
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

/* Close puts the editor away and leaves the chat in its place. */
const coderClose = $("#coder-close");
if (coderClose && coderPanel) {
  coderClose.addEventListener("click", () => {
    if (document.body.classList.contains("coder-full")) setCoderFull(false);
    coderPanel.hidden = true;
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
  const box = stack.closest(".face-stage");
  if (!document.body.classList.contains("head-full")) {
    stack.style.removeProperty("width");
    stack.style.removeProperty("height");
    if (box) {
      box.style.removeProperty("width");
      box.style.removeProperty("height");
    }
    return;
  }
  /* Read the real padding and gap from the sheet, so this arithmetic does
     not drift from the CSS. The heard caption takes its own band when it is
     up, so the head shrinks instead of hiding behind it. */
  const wrap = stack.closest(".face-wrap");
  const heard = $("#heard");
  const wrapStyle = wrap ? getComputedStyle(wrap) : null;
  const gap = wrapStyle ? (parseFloat(wrapStyle.rowGap) || 0) : 0;
  const pad = wrapStyle
    ? (parseFloat(wrapStyle.paddingTop) || 0)
      + (parseFloat(wrapStyle.paddingBottom) || 0)
    : 0;
  const caption = (heard && !heard.hidden) ? heard.offsetHeight + gap : 0;
  const quizPanel = $("#quiz-panel");
  const quizRoom = (quizPanel && !quizPanel.hidden)
    ? quizPanel.offsetHeight + gap : 0;
  const room = ((wrap && wrap.clientHeight) || window.innerHeight) - pad;
  const ratio = view.faceRatio || (1380 / 752);
  const available = Math.max(200, room - caption - quizRoom);
  const width = Math.min(window.innerWidth, available * ratio);
  const pxWidth = Math.round(width);
  const pxHeight = Math.round(width / ratio);
  stack.style.width = `${pxWidth}px`;
  stack.style.height = `${pxHeight}px`;
  // The board is positioned against .face-stage. Match it to the real
  // face box, so the chalkboard sits on the picture, not on the black
  // letterbox around it.
  if (box) {
    box.style.width = `${pxWidth}px`;
    box.style.height = `${pxHeight}px`;
  }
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
/* A state snapshot can land while the tab is hidden; the caption has no
   height then, so refit the head when the page comes back. */
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) fitFullHead();
});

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
      if (event.item && event.item.tag === "user") {
        showHeard(event.item);
        // A new question needs its own answer now, even if a story is
        // still playing. The old explanation is no longer held.
        releaseIfNewUser();
      }
      break;
    case "stream":
      appendStream(event.id, event.text);
      break;
    case "clear":
      view.items.clear();
      $("#messages").textContent = "";
      showHeard(null);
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
      for (const key of ["stability", "valence", "arousal", "curiosity", "trust", "love"]) {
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
    case "open_homo_terminal": {
      const opened = window.open("/terminal", "homo-terminal",
        "popup=yes,width=1180,height=760");
      if (opened) opened.focus();
      toast("Opening HoMo Terminal.");
      break;
    }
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
      const data = await api("/api/state" + chatQuery(), { quiet: true });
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
  const ws = new WebSocket(`${scheme}//${location.host}/ws${chatQuery()}`);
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
      api("/api/state" + chatQuery(), { quiet: true }).catch((e) => {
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
    const extra = node.dataset.beatMode ? { mode: node.dataset.beatMode } : {};
    action(name, extra).then((res) => {
      /* Only the re-scan reports back anything worth surfacing ("no face
         art found" would otherwise be silent). */
      if (name === "reload_face" && res && res.message) toast(res.message);
      if (name === "beat_lights_toggle") {
        const result = (res && res.result) || {};
        node.setAttribute("aria-pressed", result.running ? "true" : "false");
        node.classList.toggle("on", Boolean(result.running));
        toast(result.message || (result.running ? "Beat Lights on" : "Beat Lights off"),
              result.ok === false);
      }
      if (name === "open_heal") {
        const result = (res && res.result) || {};
        toast(result.message || result.error || "HoMo Heal", result.ok === false);
      }
      if (name === "open_gary") {
        const result = (res && res.result) || {};
        toast(result.message || result.error || "HoMo Gary", result.ok === false);
      }
      if (name === "desktop_mode_on" || name === "desktop_mode_off") {
        const result = (res && res.result) || {};
        toast(result.message || result.error || "Desktop mode",
              result.ok === false);
      }
      if (name.indexOf("rainbow_lights_") === 0 ||
          name.indexOf("fire_lights_") === 0 ||
          name.indexOf("fade_lights_") === 0 ||
          name === "lights_all_off") {
        /* A failed request was already reported by action()'s catch; only
           speak for an answer that really came back from the server. */
        const result = res && res.result;
        if (result) {
          /* Stopping everything also stops Beat Lights, so the toggle must
             not keep claiming they are on. */
          if (name === "lights_all_off" &&
              (result.stopped || []).indexOf("Beat lights") !== -1) {
            const primary = $("#btn-beat-lights");
            if (primary) {
              primary.setAttribute("aria-pressed", "false");
              primary.classList.remove("on");
            }
          }
          toast(result.message || result.error || "Lights", result.ok === false);
        }
      }
      if (name === "beat_lights_on" || name === "beat_lights_off" ||
          name === "beat_lights_mode") {
        const result = (res && res.result) || {};
        const primary = $("#btn-beat-lights");
        if (primary) {
          primary.setAttribute("aria-pressed", result.running ? "true" : "false");
          primary.classList.toggle("on", Boolean(result.running));
        }
        if (result.mode) {
          for (const modeBtn of $$("#menu-lights [data-beat-mode]")) {
            modeBtn.setAttribute("aria-checked",
              modeBtn.dataset.beatMode === result.mode ? "true" : "false");
          }
        }
        toast(result.message || result.error || "Beat Lights", result.ok === false);
      }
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
    if (node.dataset.open === "account") openAccount();
  });
}

/* ------------------------------------------------------------------ */
/* boot                                                                */
/* ------------------------------------------------------------------ */

/* The launch bar's Settings button arrives as /?open=settings, so any
   Sepian page can send you straight to the settings dialog. */
try {
  if (new URLSearchParams(location.search).get("open") === "settings") {
    openSettings();
  }
} catch (error) {
  /* A malformed query string just skips the shortcut. */
}

loadPrefs();
pollCameraStatus();
setInterval(pollCameraStatus, 1500);
pollResponsibilities();
setInterval(pollResponsibilities, 30000);
pollDreamJournal();
setInterval(pollDreamJournal, 30000);
api("/api/state" + chatQuery())
  .then((data) => {
    if (data.account && data.account.name) accountName = data.account.name;
    /* One transcript path for boot and live updates, so the heard caption
       is filled from history even when the socket never opens. */
    mergeState(data.state);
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
