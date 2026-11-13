/* HoMo Vision — a dependency-free media player over Sepian's File Roller
   APIs. The server resolves every path against the home root and streams
   media with byte-range support, so the native controls can seek. */

"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const STORE_FOLDER = "homo-vision-folder";
const MEDIA_KINDS = new Set(["video", "audio", "image"]);

const els = {
  pathForm: $("#path-form"),
  pathInput: $("#path-input"),
  full: $("#btn-full"),
  library: $("#btn-library"),
  refresh: $("#btn-refresh"),
  places: $("#places"),
  folderForm: $("#folder-form"),
  folderInput: $("#folder-input"),
  entries: $("#entries"),
  mediaName: $("#media-name"),
  mediaPath: $("#media-path"),
  mediaKind: $("#media-kind"),
  mediaSize: $("#media-size"),
  stage: $("#stage"),
  empty: $("#empty"),
  video: $("#video"),
  imageView: $("#image-view"),
  image: $("#image"),
  audioView: $("#audio-view"),
  audio: $("#audio"),
  audioTitle: $("#audio-title"),
  audioMeta: $("#audio-meta"),
  playerError: $("#player-error"),
  status: $("#status"),
  toasts: $("#toasts"),
};

const state = {
  cwd: "",
  home: "",
  places: [],
  entries: [],
  path: "",
  kind: "",
  data: null,
  booted: false,
  loadId: 0,
  pending: [],
  error: "",
};

/* ------------------------------------------------------------------ */
/* Small helpers                                                       */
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

function basename(path) {
  const value = String(path || "").replace(/\/+$/, "");
  const index = value.lastIndexOf("/");
  return index >= 0 ? value.slice(index + 1) : value;
}

function parentPath(path) {
  const value = String(path || "").replace(/\/+$/, "");
  const index = value.lastIndexOf("/");
  return index > 0 ? value.slice(0, index) : "/";
}

function formatBytes(value) {
  const bytes = Number(value) || 0;
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(bytes < 10240 ? 1 : 0) + " KB";
  if (bytes < 1024 * 1024 * 1024) {
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }
  return (bytes / (1024 * 1024 * 1024)).toFixed(1) + " GB";
}

function toast(text, isError = false) {
  const node = el("div", {
    class: "toast" + (isError ? " error" : ""),
    text: String(text || ""),
  });
  els.toasts.append(node);
  setTimeout(() => node.remove(), isError ? 8000 : 4500);
}

function setStatus(text, isError = false) {
  els.status.textContent = text || "";
  els.status.classList.toggle("error", !!isError);
}

function showError(message) {
  state.error = String(message || "");
  els.playerError.textContent = state.error;
  els.playerError.hidden = !state.error;
  if (state.error) setStatus(state.error, true);
}

function clearError() {
  state.error = "";
  els.playerError.textContent = "";
  els.playerError.hidden = true;
}

function postState() {
  if (window.parent === window) return;
  try {
    window.parent.postMessage({
      type: "homo-vision-state",
      path: state.path,
      kind: state.kind,
      name: state.path ? basename(state.path) : "",
    }, location.origin);
  } catch (error) {
    /* A normal window can be opened without a parent that listens. */
  }
}

/* ------------------------------------------------------------------ */
/* API                                                                 */
/* ------------------------------------------------------------------ */

async function api(path, options = {}) {
  const { query, ...rest } = options;
  const url = new URL(path, location.origin);
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null) url.searchParams.set(key, value);
    }
  }
  const response = await fetch(url, Object.assign({
    credentials: "same-origin",
  }, rest));
  let data = null;
  try { data = await response.json(); } catch (error) { data = null; }
  if (response.status === 401) {
    throw new Error("Not signed in. Reload Sepian and try again.");
  }
  if (!response.ok || (data && data.ok === false)) {
    throw new Error((data && (data.error || data.message))
      || `Request failed (${response.status}).`);
  }
  return data || {};
}

function streamUrl(path) {
  return "/api/files/stream?path=" + encodeURIComponent(path);
}

/* ------------------------------------------------------------------ */
/* Library                                                             */
/* ------------------------------------------------------------------ */

function renderPlaces() {
  els.places.textContent = "";
  for (const place of state.places) {
    const button = el("button", {
      class: "place-btn",
      type: "button",
      text: place.name,
      title: place.path,
    });
    button.addEventListener("click", () => loadFolder(place.path));
    els.places.append(button);
  }
}

function fileMeta(entry) {
  if (entry.is_dir) return "Folder";
  const label = String(entry.kind || "media").toUpperCase();
  return `${formatBytes(entry.size)} · ${label}`;
}

function renderEntries(selected = "") {
  els.entries.textContent = "";
  if (!state.entries.length) {
    els.entries.append(el("p", {
      class: "library-empty",
      text: "No playable media in this folder.",
    }));
    return;
  }
  for (const entry of state.entries) {
    const row = el("button", {
      class: "media-row" + (entry.is_dir ? " folder" : "")
        + (entry.path === selected ? " selected" : ""),
      type: "button",
      role: "listitem",
      title: entry.path,
    });
    const icon = el("span", {
      class: "media-icon",
      text: entry.is_dir ? "▸"
        : entry.kind === "video" ? "▶"
        : entry.kind === "audio" ? "♫" : "▧",
      "aria-hidden": "true",
    });
    const copy = el("span", { class: "media-copy" },
      el("strong", { text: entry.name }),
      el("small", { text: fileMeta(entry) }),
    );
    row.append(icon, copy);
    row.addEventListener("click", () => {
      if (entry.is_dir) loadFolder(entry.path);
      else openPath(entry.path);
    });
    els.entries.append(row);
  }
}

async function loadFolder(raw = "", options = {}) {
  const loadId = ++state.loadId;
  setStatus("Loading library…");
  try {
    const data = await api("/api/files", { query: { path: raw || "" } });
    if (loadId !== state.loadId) return;
    state.cwd = data.path;
    state.home = data.home || state.home;
    state.places = Array.isArray(data.places) ? data.places : [];
    state.entries = (Array.isArray(data.entries) ? data.entries : [])
      .filter((entry) => entry.is_dir || MEDIA_KINDS.has(entry.kind));
    els.folderInput.value = state.cwd;
    try { localStorage.setItem(STORE_FOLDER, state.cwd); } catch (error) { /* private mode */ }
    renderPlaces();
    renderEntries(options.selected || "");
    const count = state.entries.filter((entry) => !entry.is_dir).length;
    setStatus(`${count} playable item${count === 1 ? "" : "s"} · ${state.cwd}`);
  } catch (error) {
    if (loadId !== state.loadId) return;
    setStatus(error.message, true);
    toast(error.message, true);
  }
}

/* ------------------------------------------------------------------ */
/* Playback                                                            */
/* ------------------------------------------------------------------ */

function hideMedia() {
  for (const node of [els.video, els.audio]) {
    try { node.pause(); } catch (error) { /* already stopped */ }
    node.removeAttribute("src");
    node.hidden = true;
    try { node.load(); } catch (error) { /* no source */ }
  }
  els.image.removeAttribute("src");
  els.image.alt = "";
  els.imageView.hidden = true;
  els.audioView.hidden = true;
  els.audioView.classList.remove("is-playing");
  els.video.hidden = true;
  els.empty.hidden = false;
  els.stage.dataset.mode = "empty";
}

function updateNow(data) {
  const name = basename(data.path);
  els.mediaName.textContent = name || "No media open";
  els.mediaPath.textContent = data.path || "Choose a video, audio file or image.";
  els.mediaPath.title = data.path || "";
  const kind = String(data.kind || "").toUpperCase();
  els.mediaKind.textContent = kind;
  els.mediaKind.hidden = !kind;
  els.mediaSize.textContent = data.size ? formatBytes(data.size) : "";
  document.title = name ? `${name} — HoMo Vision` : "HoMo Vision";
  postState();
}

function tryPlay(node) {
  let attempt;
  try { attempt = node.play(); } catch (error) { return; }
  if (attempt && typeof attempt.catch === "function") {
    attempt.catch(() => {
      setStatus("Loaded. Press play to start.");
    });
  }
}

function showVideo(data, src) {
  els.empty.hidden = true;
  els.stage.dataset.mode = "video";
  els.video.hidden = false;
  els.video.src = src;
  els.video.load();
  setStatus(`Loading ${basename(data.path)}…`);
  tryPlay(els.video);
}

function showAudio(data, src) {
  els.empty.hidden = true;
  els.stage.dataset.mode = "audio";
  els.audioView.hidden = false;
  els.audio.hidden = false;
  els.audioTitle.textContent = basename(data.path);
  els.audioMeta.textContent = [
    formatBytes(data.size),
    String(data.ext || "audio").replace(/^\./, "").toUpperCase(),
  ].filter(Boolean).join(" · ");
  els.audio.src = src;
  els.audio.load();
  setStatus(`Loading ${basename(data.path)}…`);
  tryPlay(els.audio);
}

function showImage(data, src) {
  els.empty.hidden = true;
  els.stage.dataset.mode = "image";
  els.imageView.hidden = false;
  els.image.alt = `HoMo Vision image: ${basename(data.path)}`;
  els.image.src = src;
  setStatus(`Viewing ${basename(data.path)}.`);
}

async function openPath(raw, options = {}) {
  const value = String(raw || "").trim();
  if (!value) return;
  clearError();
  setStatus("Opening…");
  try {
    const data = await api("/api/files/preview", { query: { path: value } });
    if (data.is_dir) {
      els.pathInput.value = data.path;
      await loadFolder(data.path);
      return;
    }
    const kind = String(data.kind || "");
    if (!MEDIA_KINDS.has(kind)) {
      throw new Error("HoMo Vision can play video, audio or image files. "
        + "Text and archives stay in HoMo Coder or File Roller.");
    }

    hideMedia();
    state.path = data.path;
    state.kind = kind;
    state.data = data;
    els.pathInput.value = data.path;
    updateNow(data);

    const src = data.stream_url || streamUrl(data.path);
    if (kind === "video") showVideo(data, src);
    else if (kind === "audio") showAudio(data, src);
    else showImage(data, src);

    await loadFolder(parentPath(state.path), { selected: state.path })
      .catch(() => {});
    document.body.classList.remove("show-library");
    els.library.setAttribute("aria-expanded", "false");
  } catch (error) {
    showError(error.message);
    toast(error.message, true);
  }
}

function activeMedia() {
  if (state.kind === "video" && !els.video.hidden) return els.video;
  if (state.kind === "audio" && !els.audio.hidden) return els.audio;
  return null;
}

function togglePlay() {
  const media = activeMedia();
  if (!media) return;
  if (media.paused) tryPlay(media);
  else media.pause();
}

function seekBy(seconds) {
  const media = activeMedia();
  if (!media || !Number.isFinite(media.duration)) return;
  media.currentTime = Math.max(0, Math.min(media.duration,
    media.currentTime + seconds));
}

function toggleMute() {
  const media = activeMedia();
  if (!media) return;
  media.muted = !media.muted;
}

function toggleFullscreen() {
  try {
    if (document.fullscreenElement) {
      const done = document.exitFullscreen();
      if (done && done.catch) done.catch(() => {});
    } else if (els.stage.requestFullscreen) {
      const started = els.stage.requestFullscreen();
      if (started && started.catch) started.catch(() => {});
    }
  } catch (error) {
    /* The stage still works without the browser's fullscreen API. */
  }
}

function stopPlayback() {
  const media = activeMedia();
  if (media) media.pause();
}

function handleMediaEvent(kind, node) {
  node.addEventListener("play", () => {
    if (kind === "audio") els.audioView.classList.add("is-playing");
    setStatus(`Playing ${basename(state.path)}.`);
    clearError();
  });
  node.addEventListener("pause", () => {
    if (kind === "audio") els.audioView.classList.remove("is-playing");
    if (state.path && node.currentTime > 0 && !node.ended) {
      setStatus(`Paused ${basename(state.path)}.`);
    }
  });
  node.addEventListener("ended", () => {
    if (kind === "audio") els.audioView.classList.remove("is-playing");
    if (state.path) setStatus(`Finished ${basename(state.path)}.`);
  });
  node.addEventListener("error", () => {
    if (!state.path) return;
    showError(`HoMo Vision could not play ${basename(state.path)}. `
      + "The browser may not support this file's codec, or the file may be incomplete.");
  });
}

handleMediaEvent("video", els.video);
handleMediaEvent("audio", els.audio);

els.image.addEventListener("load", () => {
  if (!state.path) return;
  clearError();
  setStatus(`Viewing ${basename(state.path)}.`);
});
els.image.addEventListener("error", () => {
  if (!state.path) return;
  showError(`HoMo Vision could not load ${basename(state.path)}.`);
});

/* ------------------------------------------------------------------ */
/* Events                                                              */
/* ------------------------------------------------------------------ */

els.pathForm.addEventListener("submit", (event) => {
  event.preventDefault();
  openPath(els.pathInput.value);
});

els.folderForm.addEventListener("submit", (event) => {
  event.preventDefault();
  loadFolder(els.folderInput.value);
});

els.refresh.addEventListener("click", () => loadFolder(state.cwd));
els.full.addEventListener("click", toggleFullscreen);
els.library.addEventListener("click", () => {
  const showing = document.body.classList.toggle("show-library");
  els.library.setAttribute("aria-expanded", showing ? "true" : "false");
  if (showing) {
    els.folderInput.focus();
    els.folderInput.select();
  }
});

document.addEventListener("fullscreenchange", () => {
  els.full.textContent = document.fullscreenElement
    ? "Exit full screen" : "Full screen";
});

document.addEventListener("keydown", (event) => {
  const tag = String((event.target && event.target.tagName) || "").toUpperCase();
  if (["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(tag)) return;
  if (event.metaKey || event.ctrlKey || event.altKey) return;
  const key = String(event.key || "").toLowerCase();
  if (event.code === "Space") {
    event.preventDefault();
    togglePlay();
  } else if (key === "f") {
    toggleFullscreen();
  } else if (key === "m") {
    toggleMute();
  } else if (event.key === "ArrowLeft") {
    seekBy(-5);
  } else if (event.key === "ArrowRight") {
    seekBy(5);
  }
});

window.addEventListener("message", (event) => {
  if (event.origin !== location.origin) return;
  const data = event.data || {};
  if (!state.booted) {
    state.pending.push(data);
    return;
  }
  if (data.type === "homo-vision-open") openPath(data.path);
  else if (data.type === "homo-vision-stop") stopPlayback();
});

/* ------------------------------------------------------------------ */
/* Boot                                                                */
/* ------------------------------------------------------------------ */

async function boot() {
  const params = new URLSearchParams(window.location.search);
  const initial = params.get("path") || params.get("file") || "";
  try {
    if (initial) {
      await openPath(initial);
    } else {
      let folder = "";
      try { folder = localStorage.getItem(STORE_FOLDER) || ""; } catch (error) { folder = ""; }
      await loadFolder(folder);
    }
  } finally {
    state.booted = true;
    if (window.parent !== window) {
      try {
        window.parent.postMessage({ type: "homo-vision-ready" }, location.origin);
      } catch (error) { /* no parent listener */ }
    }
    for (const data of state.pending.splice(0)) {
      if (data.type === "homo-vision-open") openPath(data.path);
    }
    postState();
  }
}

boot();
