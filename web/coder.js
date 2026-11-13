/* HoMo Coder — a small, dependency-free editor over Sepian's File Roller
   APIs. The server is the security boundary: every path is resolved against
   the home root before it is read, listed or saved. */

"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const STORE_FOLDER = "homo-coder-folder";

const els = {
  pathForm: $("#path-form"),
  pathInput: $("#path-input"),
  save: $("#btn-save"),
  files: $("#btn-files"),
  refresh: $("#btn-refresh"),
  places: $("#places"),
  folderForm: $("#folder-form"),
  folderInput: $("#folder-input"),
  entries: $("#entries"),
  fileName: $("#file-name"),
  filePath: $("#file-path"),
  fileKind: $("#file-kind"),
  codeArea: $("#code-area"),
  previewPane: $("#preview-pane"),
  previewImage: $("#preview-image"),
  previewMark: $("#preview-mark"),
  previewTitle: $("#preview-title"),
  previewMeta: $("#preview-meta"),
  previewNote: $("#preview-note"),
  previewOpen: $("#preview-open"),
  previewDownload: $("#preview-download"),
  previewHex: $("#preview-hex"),
  gutter: $("#gutter"),
  code: $("#code"),
  status: $("#status"),
  linecol: $("#linecol"),
  saveState: $("#save-state"),
  toasts: $("#toasts"),
};

let booted = false;
const queuedMessages = [];

const state = {
  cwd: "",
  home: "",
  places: [],
  entries: [],
  path: "",
  savedText: "",
  dirty: false,
  readOnly: false,
  preview: null,
  saving: false,
  loadId: 0,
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
  return (bytes / (1024 * 1024)).toFixed(1) + " MB";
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

function postState() {
  if (window.parent === window) return;
  try {
    window.parent.postMessage({
      type: "homo-coder-state",
      path: state.path,
      dirty: state.dirty,
      readOnly: state.readOnly,
    }, location.origin);
  } catch (error) {
    /* A normal window can be opened without a parent that listens. */
  }
}

function updateChrome() {
  const hasFile = !!state.path;
  els.fileName.textContent = hasFile ? basename(state.path) : "No file open";
  els.filePath.textContent = hasFile
    ? state.path
    : "Choose a text file to edit.";
  els.filePath.title = hasFile ? state.path : "";
  const kind = hasFile ? (state.kind || "text").replace(/^\./, "").toUpperCase() : "";
  els.fileKind.textContent = kind;
  els.fileKind.hidden = !kind;
  els.save.disabled = !hasFile || state.readOnly || state.saving;
  els.save.textContent = state.saving ? "Saving…" : "Save";
  els.saveState.textContent = !hasFile ? "No file"
    : state.readOnly ? "Read-only"
    : state.dirty ? "Unsaved" : "Saved";
  els.saveState.classList.toggle("dirty", hasFile && state.dirty && !state.readOnly);
  els.saveState.classList.toggle("saved", hasFile && !state.dirty && !state.readOnly);
  document.title = (state.dirty ? "* " : "")
    + (hasFile ? basename(state.path) : "HoMo Coder");
  postState();
}

function updateGutter() {
  const count = Math.max(1, els.code.value.split("\n").length);
  let text = "";
  for (let index = 1; index <= count; index += 1) {
    text += index + (index === count ? "" : "\n");
  }
  els.gutter.textContent = text;
  els.gutter.scrollTop = els.code.scrollTop;
}

function updateCaret() {
  const before = els.code.value.slice(0, els.code.selectionStart || 0);
  const lines = before.split("\n");
  els.linecol.textContent = `Ln ${lines.length}, Col ${(lines[lines.length - 1] || "").length + 1}`;
}

function markDirty() {
  state.dirty = els.code.value !== state.savedText;
  updateGutter();
  updateCaret();
  updateChrome();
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
  const opts = Object.assign({ credentials: "same-origin" }, rest);
  if (opts.body !== undefined && typeof opts.body !== "string"
      && !(opts.body instanceof Blob)) {
    opts.headers = Object.assign({}, opts.headers, {
      "Content-Type": "application/json",
    });
    opts.body = JSON.stringify(opts.body);
  }
  const response = await fetch(url, opts);
  let data = null;
  try { data = await response.json(); } catch (error) { data = null; }
  if (response.status === 401) {
    throw new Error("Not signed in. Reload the Sepian page and try again.");
  }
  if (!response.ok || (data && data.ok === false)) {
    throw new Error((data && (data.error || data.message))
      || `Request failed (${response.status}).`);
  }
  return data || {};
}

/* ------------------------------------------------------------------ */
/* File browser                                                        */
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
  const size = formatBytes(entry.size);
  return entry.kind === "text" ? `${size} · text` : `${size} · ${entry.kind || "file"}`;
}

function renderEntries(selected = "") {
  els.entries.textContent = "";
  if (!state.entries.length) {
    els.entries.append(el("p", {
      class: "sidebar-empty",
      text: "This folder is empty.",
    }));
    return;
  }
  for (const entry of state.entries) {
    const row = el("button", {
      class: "file-row" + (entry.is_dir ? " folder" : "")
        + (entry.path === selected ? " selected" : ""),
      type: "button",
      role: "listitem",
      title: entry.path,
    });
    const icon = el("span", {
      class: "file-icon",
      text: entry.is_dir ? "▸" : (entry.kind === "text" ? "≡" : "·"),
      "aria-hidden": "true",
    });
    const copy = el("span", { class: "file-copy" },
      el("strong", { text: entry.name }),
      el("small", { text: fileMeta(entry) }),
    );
    row.append(icon, copy);
    row.addEventListener("click", () => {
      if (entry.is_dir) {
        loadFolder(entry.path);
      } else {
        openPath(entry.path);
      }
    });
    els.entries.append(row);
  }
}

async function loadFolder(raw = "", options = {}) {
  const loadId = ++state.loadId;
  setStatus("Loading folder…");
  try {
    const data = await api("/api/files", { query: { path: raw || "" } });
    if (loadId !== state.loadId) return;
    state.cwd = data.path;
    state.home = data.home || state.home;
    state.places = Array.isArray(data.places) ? data.places : [];
    state.entries = Array.isArray(data.entries) ? data.entries : [];
    els.folderInput.value = state.cwd;
    try { localStorage.setItem(STORE_FOLDER, state.cwd); } catch (error) { /* private mode */ }
    renderPlaces();
    renderEntries(options.selected || "");
    setStatus(`${state.entries.length} item${state.entries.length === 1 ? "" : "s"} · ${state.cwd}`);
  } catch (error) {
    if (loadId !== state.loadId) return;
    setStatus(error.message, true);
    toast(error.message, true);
  }
}

/* ------------------------------------------------------------------ */
/* Editor and read-only previews                                       */
/* ------------------------------------------------------------------ */

function showEditor() {
  state.preview = null;
  els.codeArea.hidden = false;
  els.previewPane.hidden = true;
  els.previewImage.hidden = true;
  els.previewImage.removeAttribute("src");
  els.previewHex.hidden = true;
  els.previewHex.textContent = "";
}

function showPreview(data) {
  state.preview = data;
  const kind = String(data.kind || "file");
  const name = basename(data.path);
  const label = (data.ext || kind).replace(/^\./, "").toUpperCase();
  const rawUrl = data.raw_url || data.url || "";
  const isImage = kind === "image" && !!data.url;
  const hex = typeof data.hex === "string" ? data.hex : "";

  els.codeArea.hidden = true;
  els.previewPane.hidden = false;
  els.previewTitle.textContent = name;
  els.previewMeta.textContent = `${label} · ${formatBytes(data.size)} · read-only`;
  els.previewMark.textContent = kind === "image" ? "▧"
    : kind === "pdf" ? "PDF"
    : kind === "audio" ? "♫"
    : kind === "video" ? "▶" : "⬡";

  els.previewOpen.href = rawUrl || "#";
  els.previewOpen.hidden = !rawUrl;
  els.previewDownload.href = data.download_url || rawUrl || "#";
  els.previewDownload.hidden = !rawUrl;

  els.previewImage.hidden = !isImage;
  if (isImage) {
    els.previewImage.alt = `Preview of ${name}`;
    els.previewImage.src = data.url;
  } else {
    els.previewImage.alt = "";
    els.previewImage.removeAttribute("src");
  }

  els.previewHex.hidden = !hex;
  els.previewHex.textContent = hex;
  if (hex) {
    els.previewNote.textContent = data.preview_truncated
      ? "Binary preview — first 2 KB shown. Read-only; download to inspect the rest."
      : "Binary preview — read-only. Download to edit in another app.";
  } else if (isImage) {
    els.previewNote.textContent = "Image preview — read-only.";
  } else if (kind === "pdf") {
    els.previewNote.textContent = "PDF — open raw in a new tab to read it.";
  } else if (kind === "audio") {
    els.previewNote.textContent = "Audio file — open raw in a new tab to play it.";
  } else if (kind === "video") {
    els.previewNote.textContent = "Video file — open raw in a new tab to play it.";
  } else {
    els.previewNote.textContent = "No inline preview for this file type; open raw to inspect it.";
  }
}

els.previewImage.addEventListener("error", () => {
  if (els.previewImage.hidden) return;
  els.previewImage.hidden = true;
  els.previewNote.textContent = "Image preview could not be loaded; open raw or download it.";
});

async function openPath(raw, options = {}) {
  const value = String(raw || "").trim();
  if (!value) return;
  setStatus("Opening…");
  try {
    const data = await api("/api/files/preview", { query: { path: value } });
    if (data.is_dir) {
      els.pathInput.value = data.path;
      await loadFolder(data.path);
      return;
    }
    if (state.dirty && state.path && !options.force) {
      if (!window.confirm("Discard unsaved changes and open this file?")) {
        setStatus("Open cancelled.");
        return;
      }
    }
    const textMode = data.kind === "text";
    state.path = data.path;
    state.savedText = "";
    state.dirty = false;
    state.readOnly = true;
    state.kind = data.ext || data.kind || "file";
    els.pathInput.value = state.path;
    els.code.scrollTop = 0;
    els.code.scrollLeft = 0;
    if (textMode) {
      const text = typeof data.text === "string" ? data.text : "";
      state.savedText = text;
      state.readOnly = !!data.truncated;
      state.kind = data.ext || "text";
      els.code.value = text;
      els.code.readOnly = state.readOnly;
      showEditor();
    } else {
      els.code.value = "";
      els.code.readOnly = true;
      showPreview(data);
    }
    updateGutter();
    updateCaret();
    updateChrome();
    await loadFolder(parentPath(state.path), { selected: state.path });
    setStatus(textMode
      ? (state.readOnly
        ? `Opened ${basename(state.path)} read-only (file is too large to edit).`
        : `Opened ${basename(state.path)}.`)
      : `Opened ${basename(state.path)} read-only (${data.kind || "binary"} preview).`);
    document.body.classList.remove("show-files");
    if (textMode && !state.readOnly) els.code.focus();
    postState();
  } catch (error) {
    setStatus(error.message, true);
    toast(error.message, true);
  }
}

async function saveFile() {
  if (!state.path) {
    toast("Open a file before saving.", true);
    return;
  }
  if (state.readOnly) {
    toast("This file is read-only in HoMo Coder.", true);
    return;
  }
  if (!state.dirty) {
    setStatus("No changes to save.");
    return;
  }
  state.saving = true;
  updateChrome();
  setStatus("Saving…");
  try {
    const data = await api("/api/files/write", {
      method: "POST",
      body: { path: state.path, text: els.code.value },
    });
    state.savedText = els.code.value;
    state.dirty = false;
    state.saving = false;
    updateChrome();
    setStatus(`Saved ${basename(state.path)} (${formatBytes(data.size)}).`);
    toast(`Saved ${basename(state.path)}.`);
  } catch (error) {
    state.saving = false;
    updateChrome();
    setStatus(error.message, true);
    toast(error.message, true);
  }
}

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

els.save.addEventListener("click", saveFile);
els.refresh.addEventListener("click", () => loadFolder(state.cwd));
els.files.addEventListener("click", () => {
  const showing = document.body.classList.toggle("show-files");
  els.files.setAttribute("aria-expanded", showing ? "true" : "false");
  if (showing) {
    els.folderInput.focus();
    els.folderInput.select();
  }
});

els.code.addEventListener("input", markDirty);
els.code.addEventListener("scroll", () => {
  els.gutter.scrollTop = els.code.scrollTop;
});
els.code.addEventListener("keyup", updateCaret);
els.code.addEventListener("click", updateCaret);
els.code.addEventListener("select", updateCaret);
els.code.addEventListener("keydown", (event) => {
  const modifier = event.ctrlKey || event.metaKey;
  const key = String(event.key || "").toLowerCase();
  if (modifier && key === "s") {
    event.preventDefault();
    saveFile();
    return;
  }
  if (modifier && key === "o") {
    event.preventDefault();
    els.pathInput.focus();
    els.pathInput.select();
    return;
  }
  if (event.key === "Tab") {
    event.preventDefault();
    const start = els.code.selectionStart || 0;
    const end = els.code.selectionEnd || 0;
    els.code.setRangeText("  ", start, end, "end");
    els.code.dispatchEvent(new Event("input", { bubbles: true }));
  }
});

function handleParentMessage(data) {
  if (!data || typeof data !== "object") return;
  if (data.type === "homo-coder-open") {
    openPath(data.path);
  } else if (data.type === "homo-coder-focus-files") {
    document.body.classList.add("show-files");
    els.files.setAttribute("aria-expanded", "true");
    els.pathInput.focus();
    els.pathInput.select();
  }
}

window.addEventListener("message", (event) => {
  if (event.origin !== location.origin) return;
  if (!booted) {
    queuedMessages.push(event.data);
    return;
  }
  handleParentMessage(event.data);
});

window.addEventListener("beforeunload", (event) => {
  if (!state.dirty) return;
  event.preventDefault();
  event.returnValue = "";
});

/* ------------------------------------------------------------------ */
/* Boot                                                                */
/* ------------------------------------------------------------------ */

async function boot() {
  updateChrome();
  updateGutter();
  updateCaret();

  try {
    const params = new URLSearchParams(window.location.search);
    const initial = params.get("path") || params.get("file") || "";
    if (initial) {
      await openPath(initial);
    } else {
      let folder = "";
      try { folder = localStorage.getItem(STORE_FOLDER) || ""; } catch (error) { folder = ""; }
      await loadFolder(folder);
    }
  } finally {
    booted = true;
    if (window.parent !== window) {
      try {
        window.parent.postMessage({ type: "homo-coder-ready" }, location.origin);
      } catch (error) { /* no parent listener */ }
    }
    for (const data of queuedMessages.splice(0)) handleParentMessage(data);
  }
}

boot();
