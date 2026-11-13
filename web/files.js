/* HoMo File Roller — Sepian's file browser.
   The server is the security boundary: every path is resolved and checked
   against the configured home-only root before it is listed, previewed or
   downloaded. This file only renders the resulting metadata. */
"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const VIEW_KEY = "homo-file-view";
const HIDDEN_KEY = "homo-file-hidden";

const els = {
  searchForm: $("#search-form"),
  searchInput: $("#search-input"),
  pathForm: $("#path-form"),
  pathInput: $("#path-input"),
  back: $("#btn-back"),
  forward: $("#btn-forward"),
  up: $("#btn-up"),
  home: $("#btn-home"),
  refresh: $("#btn-refresh"),
  places: $("#places"),
  placesList: $("#places-list"),
  placesClose: $("#places-close"),
  placesToggle: $("#btn-places"),
  breadcrumbs: $("#breadcrumbs"),
  hiddenToggle: $("#hidden-toggle"),
  viewList: $("#view-list"),
  viewGrid: $("#view-grid"),
  searchBanner: $("#search-banner"),
  searchLabel: $("#search-label"),
  searchClear: $("#search-clear"),
  fileHeader: $("#file-header"),
  fileScroll: $("#file-scroll"),
  fileList: $("#file-list"),
  loading: $("#loading"),
  empty: $("#empty-state"),
  emptyTitle: $("#empty-title"),
  emptyText: $("#empty-text"),
  error: $("#error-state"),
  errorText: $("#error-text"),
  errorRetry: $("#error-retry"),
  preview: $("#preview"),
  previewBody: $("#preview-body"),
  previewClose: $("#preview-close"),
  statusCount: $("#status-count"),
  statusPath: $("#status-path"),
  toasts: $("#toasts"),
};

const state = {
  path: "",
  home: "",
  parent: "",
  crumbs: [],
  places: [],
  entries: [],
  selected: "",
  history: [],
  index: -1,
  view: readView(),
  hidden: readFlag(),
  search: "",
  searchRoot: "",
  searchResults: [],
  searchTruncated: false,
  retryTarget: "",
  loadId: 0,
  controller: null,
  previewController: null,
};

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

function readView() {
  try {
    return localStorage.getItem(VIEW_KEY) === "grid" ? "grid" : "list";
  } catch (error) {
    return "list";
  }
}

function readFlag() {
  try {
    return localStorage.getItem(HIDDEN_KEY) === "1";
  } catch (error) {
    return false;
  }
}

function toast(message, isError = false) {
  if (!message) return;
  const node = el("div", {
    class: "toast" + (isError ? " error" : ""),
    text: message,
  });
  els.toasts.append(node);
  setTimeout(() => node.remove(), isError ? 8000 : 4200);
}

async function api(path, params = {}, options = {}) {
  const url = new URL(path, window.location.origin);
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null) {
      url.searchParams.set(key, String(value));
    }
  }
  const response = await fetch(url, {
    credentials: "same-origin",
    headers: { "Accept": "application/json" },
    signal: options.signal,
  });
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null;
  }
  if (response.status === 401) {
    throw new Error("Your Sepian session has expired. Reload Sepian and launch File Roller again.");
  }
  if (!response.ok || !data || data.ok === false) {
    throw new Error((data && data.error)
      || "The file service could not complete that request.");
  }
  return data;
}

function displayPath(path) {
  if (!path) return "~";
  if (state.home && path === state.home) return "~";
  if (state.home && path.startsWith(state.home + "/")) {
    return "~/" + path.slice(state.home.length + 1);
  }
  return path;
}

function formatSize(bytes) {
  const value = Number(bytes) || 0;
  if (value < 1024) return value + " B";
  if (value < 1024 * 1024) return (value / 1024).toFixed(value < 10240 ? 1 : 0) + " KB";
  if (value < 1024 * 1024 * 1024) {
    return (value / (1024 * 1024)).toFixed(value < 10 * 1024 * 1024 ? 1 : 0) + " MB";
  }
  return (value / (1024 * 1024 * 1024)).toFixed(1) + " GB";
}

function formatDate(seconds) {
  const value = Number(seconds);
  if (!value) return "—";
  return new Date(value * 1000).toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function kindLabel(entry) {
  return {
    folder: "Folder",
    image: "Image",
    text: "Text file",
    pdf: "PDF document",
    archive: "Archive",
    audio: "Audio",
    video: "Video",
    file: "File",
  }[entry.kind] || "File";
}

function badgeLabel(entry) {
  if (entry.is_dir) return "DIR";
  if (entry.ext) return entry.ext.replace(".", "").slice(0, 4).toUpperCase();
  return {
    image: "IMG", text: "TXT", pdf: "PDF", archive: "ZIP",
    audio: "AUD", video: "VID", file: "FILE",
  }[entry.kind] || "FILE";
}

function badge(entry) {
  return el("span", {
    class: "file-badge kind-" + (entry.kind || "file"),
    "aria-hidden": "true",
    text: badgeLabel(entry),
  });
}

function setBusy(busy) {
  els.loading.hidden = !busy;
  els.fileScroll.setAttribute("aria-busy", busy ? "true" : "false");
}

function setStatus(count, path) {
  els.statusCount.textContent = count || "Ready";
  els.statusPath.textContent = path || "";
  els.statusPath.title = path || "";
}

function showError(message, target) {
  state.retryTarget = target || "";
  els.loading.hidden = true;
  els.fileList.hidden = true;
  els.fileHeader.hidden = true;
  els.empty.hidden = true;
  els.error.hidden = false;
  els.errorText.textContent = message;
  els.pathInput.value = target ? displayPath(target) : "";
  setStatus("Could not open folder", target || state.path);
}

function clearError() {
  els.error.hidden = true;
  els.fileList.hidden = false;
}

function closePlaces() {
  els.places.classList.remove("open");
  els.placesToggle.setAttribute("aria-expanded", "false");
}

function openPlaces() {
  els.places.classList.add("open");
  els.placesToggle.setAttribute("aria-expanded", "true");
}

function togglePlaces() {
  if (els.places.classList.contains("open")) closePlaces();
  else openPlaces();
}

function closePreview() {
  state.selected = "";
  if (state.previewController) {
    state.previewController.abort();
    state.previewController = null;
  }
  els.preview.classList.remove("open");
  for (const node of els.fileList.querySelectorAll(".selected")) {
    node.classList.remove("selected");
  }
  renderPreviewPlaceholder();
}

function renderPreviewPlaceholder() {
  els.previewBody.textContent = "";
  const box = el("div", { class: "preview-empty" });
  box.append(
    el("img", { src: "/static/file-roller-mark.svg", alt: "" }),
    el("p", { text: "Select a file to preview it." }),
    el("small", { text: "Text and images open here; everything can be downloaded." }),
  );
  els.previewBody.append(box);
}

function renderPlaces() {
  els.placesList.textContent = "";
  for (const place of state.places) {
    const active = state.path === place.path
      || (place.name === "Home" && state.path.startsWith(place.path + "/"))
      || (place.name !== "Home" && state.path.startsWith(place.path + "/"));
    const button = el("button", {
      class: "place-btn" + (active ? " active" : ""),
      type: "button",
      title: place.path,
    });
    button.append(
      el("span", { class: "place-glyph", "aria-hidden": "true", text: place.name.slice(0, 1).toUpperCase() }),
      el("span", { class: "place-copy" },
        el("strong", { text: place.name }),
        el("small", { text: displayPath(place.path) })),
    );
    button.addEventListener("click", () => {
      closePlaces();
      loadFolder(place.path, { push: true });
    });
    els.placesList.append(button);
  }
}

function renderBreadcrumbs() {
  els.breadcrumbs.textContent = "";
  state.crumbs.forEach((crumb, index) => {
    if (index) {
      els.breadcrumbs.append(el("span", { class: "crumb-sep", "aria-hidden": "true", text: "›" }));
    }
    const last = index === state.crumbs.length - 1;
    const button = el("button", {
      class: "crumb",
      type: "button",
      text: crumb.name,
      title: crumb.path,
      "aria-current": last ? "page" : null,
    });
    button.addEventListener("click", () => loadFolder(crumb.path, { push: true }));
    els.breadcrumbs.append(button);
  });
}

function renderChrome() {
  els.back.disabled = state.index <= 0;
  els.forward.disabled = state.index < 0 || state.index >= state.history.length - 1;
  els.up.disabled = !state.parent;
  els.hiddenToggle.setAttribute("aria-pressed", state.hidden ? "true" : "false");
  els.viewList.setAttribute("aria-pressed", state.view === "list" ? "true" : "false");
  els.viewGrid.setAttribute("aria-pressed", state.view === "grid" ? "true" : "false");
  if (document.activeElement !== els.pathInput) {
    els.pathInput.value = displayPath(state.path);
  }
  document.title = (state.path === state.home || !state.path
    ? "Home" : (state.path.split("/").pop() || "Files"))
    + " — HoMo File Roller";
}

function renderSearchBanner() {
  if (!state.search) {
    els.searchBanner.hidden = true;
    return;
  }
  els.searchBanner.hidden = false;
  els.searchLabel.textContent = `Search results for “${state.search}” in ${displayPath(state.searchRoot)}`;
}

function makeFileNode(entry) {
  const isGrid = state.view === "grid";
  const node = el(isGrid ? "button" : "button", {
    class: isGrid ? "file-card" : "file-row",
    type: "button",
    "data-path": entry.path,
    title: entry.path,
    "aria-label": `${entry.name}, ${kindLabel(entry)}${entry.is_dir ? "" : ", " + formatSize(entry.size)}`,
  });
  node.classList.toggle("selected", entry.path === state.selected);

  if (isGrid) {
    node.append(
      badge(entry),
      el("span", { class: "file-name", text: entry.name }),
      el("span", {
        class: "file-meta",
        text: entry.is_dir ? "Folder" : formatSize(entry.size),
      }),
    );
  } else {
    const main = el("span", { class: "file-main" },
      badge(entry),
      el("span", { class: "file-name", text: entry.name }));
    node.append(
      main,
      el("span", { class: "file-size", text: entry.is_dir ? "—" : formatSize(entry.size) }),
      el("span", { class: "file-date", text: formatDate(entry.modified) }),
    );
  }

  node.addEventListener("click", () => selectEntry(entry, node));
  node.addEventListener("dblclick", () => {
    if (entry.is_dir) loadFolder(entry.path, { push: true });
  });
  return node;
}

function renderFiles() {
  const rows = state.search ? state.searchResults : state.entries;
  els.fileList.textContent = "";
  els.fileList.className = "file-list " + state.view;
  els.fileList.hidden = false;
  els.fileHeader.hidden = state.view === "grid";
  els.empty.hidden = true;

  if (!rows.length) {
    els.empty.hidden = false;
    els.emptyTitle.textContent = state.search ? "No matches" : "This folder is empty";
    els.emptyText.textContent = state.search
      ? `Nothing in this folder matches “${state.search}”.`
      : "There are no files to show here.";
    setStatus(state.search ? "0 results" : "0 items", displayPath(state.path));
    return;
  }

  for (const entry of rows) {
    els.fileList.append(makeFileNode(entry));
  }
  const count = rows.length;
  const suffix = state.search
    ? ` result${count === 1 ? "" : "s"}${state.searchTruncated ? " (limited)" : ""}`
    : ` item${count === 1 ? "" : "s"}`;
  setStatus(`${count}${suffix}`, displayPath(state.path));
}

function renderAll() {
  renderPlaces();
  renderBreadcrumbs();
  renderSearchBanner();
  renderFiles();
  renderChrome();
}

function setSelectedNode(path) {
  for (const node of els.fileList.querySelectorAll(".selected")) {
    node.classList.remove("selected");
  }
  for (const node of els.fileList.querySelectorAll("[data-path]")) {
    if (node.dataset.path === path) node.classList.add("selected");
  }
}

function selectEntry(entry, node) {
  state.selected = entry.path;
  setSelectedNode(entry.path);
  els.preview.classList.add("open");
  if (entry.is_dir) {
    renderPreviewFolder(entry);
  } else {
    loadPreview(entry);
  }
}

function selectFilePath(target) {
  const wanted = String(target || "").trim();
  if (!wanted) return;
  const entry = state.entries.find((item) =>
    item.name === wanted || item.path === wanted);
  if (!entry) return;
  const node = Array.from(els.fileList.querySelectorAll("[data-path]"))
    .find((item) => item.dataset.path === entry.path);
  if (!node) return;
  selectEntry(entry, node);
  node.scrollIntoView({ block: "nearest" });
}

function previewHead(entry) {
  const head = el("div", { class: "preview-file-head" });
  const copy = el("div", { class: "preview-title-wrap" },
    el("span", { class: "preview-file-name", text: entry.name }),
    el("span", { class: "preview-kind", text: kindLabel(entry) }));
  head.append(badge(entry), copy);
  return head;
}

function renderMeta(entry) {
  const meta = el("dl", { class: "preview-meta" });
  const rows = [
    ["Kind", kindLabel(entry)],
    ["Size", entry.is_dir ? "Folder" : formatSize(entry.size)],
    ["Modified", formatDate(entry.modified)],
    ["MIME", entry.mime || "—"],
  ];
  if (entry.symlink) rows.push(["Type", "Symbolic link to a file in your home"]);
  for (const [label, value] of rows) {
    const row = el("div");
    row.append(el("dt", { text: label }), el("dd", { text: value }));
    meta.append(row);
  }
  return meta;
}

function renderPreviewFolder(entry) {
  els.previewBody.textContent = "";
  els.previewBody.append(
    previewHead(entry),
    el("p", { class: "preview-path", text: entry.path }),
    renderMeta(entry),
  );
  const actions = el("div", { class: "preview-actions" });
  const open = el("button", {
    class: "primary-action",
    type: "button",
    text: "Open folder",
  });
  open.addEventListener("click", () => loadFolder(entry.path, { push: true }));
  actions.append(open);
  els.previewBody.append(actions);
}

function downloadUrl(entry) {
  if (entry.download_url) return entry.download_url;
  return "/api/files/raw?path=" + encodeURIComponent(entry.path) + "&download=1";
}

function addPathActions(entry) {
  const actions = el("div", { class: "preview-actions" });
  const download = el("a", {
    href: downloadUrl(entry),
    class: "primary-action",
    text: "Download",
    download: "",
  });
  actions.append(download);
  if (entry.url && entry.kind !== "text") {
    actions.append(el("a", {
      href: entry.url,
      target: "_blank",
      rel: "noopener,noreferrer",
      text: "Open raw",
    }));
  }
  const copy = el("button", { type: "button", text: "Copy path" });
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(entry.path);
      toast("Path copied.");
    } catch (error) {
      toast("Could not copy the path.", true);
    }
  });
  actions.append(copy);
  return actions;
}

function renderPreviewFile(entry) {
  els.previewBody.textContent = "";
  els.previewBody.append(
    previewHead(entry),
    el("p", { class: "preview-path", text: entry.path }),
    renderMeta(entry),
    addPathActions(entry),
  );

  if (entry.kind === "text") {
    const pre = el("pre", { class: "preview-text", text: entry.text || "" });
    els.previewBody.append(pre);
    if (entry.truncated) {
      els.previewBody.append(el("p", {
        class: "preview-note",
        text: "Preview truncated at 512 KB. Download the file for all of it.",
      }));
    }
    return;
  }

  if (entry.kind === "image") {
    const wrap = el("div", { class: "preview-image-wrap" });
    wrap.append(el("img", {
      class: "preview-image",
      src: entry.url,
      alt: entry.name,
      loading: "lazy",
    }));
    els.previewBody.append(wrap);
    return;
  }

  if (entry.kind === "pdf") {
    els.previewBody.append(el("iframe", {
      class: "pdf-frame",
      src: entry.url,
      title: `PDF preview of ${entry.name}`,
    }));
    return;
  }

  if (entry.kind === "audio") {
    els.previewBody.append(el("audio", {
      class: "preview-media",
      src: entry.url,
      controls: true,
      preload: "metadata",
    }));
    return;
  }

  if (entry.kind === "video") {
    els.previewBody.append(el("video", {
      class: "preview-media",
      src: entry.url,
      controls: true,
      preload: "metadata",
    }));
    return;
  }

  els.previewBody.append(el("p", {
    class: "preview-message",
    text: entry.kind === "archive"
      ? "Archive preview is not available here. Download it to open it."
      : "This file is binary, so there is no inline preview. Download it to open it.",
  }));
}

async function loadPreview(entry) {
  if (state.previewController) state.previewController.abort();
  state.previewController = new AbortController();
  const controller = state.previewController;
  els.previewBody.textContent = "";
  els.previewBody.append(el("div", { class: "preview-message", text: "Loading preview…" }));
  try {
    const data = await api("/api/files/preview", { path: entry.path },
      { signal: controller.signal });
    if (controller !== state.previewController) return;
    if (data.kind === "folder") renderPreviewFolder(data);
    else renderPreviewFile(data);
  } catch (error) {
    if (error && error.name === "AbortError") return;
    if (controller !== state.previewController) return;
    els.previewBody.textContent = "";
    els.previewBody.append(
      previewHead(entry),
      el("p", { class: "preview-path", text: entry.path }),
      el("p", { class: "preview-message", text: error.message || "Preview failed." }),
      addPathActions(entry),
    );
  } finally {
    if (controller === state.previewController) state.previewController = null;
  }
}

async function loadFolder(target, options = {}) {
  const loadId = ++state.loadId;
  if (state.controller) state.controller.abort();
  state.controller = new AbortController();
  const controller = state.controller;
  state.retryTarget = "";
  setBusy(true);
  els.error.hidden = true;
  els.empty.hidden = true;
  closePreview();

  try {
    const data = await api("/api/files", {
      path: target,
      hidden: state.hidden ? "1" : "0",
    }, { signal: controller.signal });
    if (loadId !== state.loadId) return;
    state.path = data.path;
    state.home = data.home;
    state.parent = data.parent;
    state.crumbs = data.crumbs || [];
    state.places = data.places || [];
    state.entries = data.entries || [];
    state.search = "";
    state.searchRoot = "";
    state.searchResults = [];
    state.searchTruncated = false;
    els.searchInput.value = "";
    if (options.push !== false) {
      state.history = state.history.slice(0, state.index + 1);
      state.history.push(data.path);
      state.index = state.history.length - 1;
    } else if (state.index < 0) {
      state.history = [data.path];
      state.index = 0;
    } else {
      state.history[state.index] = data.path;
    }
    clearError();
    renderAll();
    if (options.select) selectFilePath(options.select);
  } catch (error) {
    if (error && error.name === "AbortError") return;
    if (loadId !== state.loadId) return;
    showError(error.message || "That folder could not be opened.", target || state.path);
  } finally {
    if (loadId === state.loadId) {
      state.controller = null;
      setBusy(false);
    }
  }
}

async function runSearch() {
  const query = els.searchInput.value.trim();
  if (!query) {
    clearSearch();
    return;
  }
  if (query.length < 2) {
    toast("Type at least two characters to search.", true);
    return;
  }
  const loadId = ++state.loadId;
  if (state.controller) state.controller.abort();
  state.controller = new AbortController();
  const controller = state.controller;
  closePreview();
  setBusy(true);
  els.error.hidden = true;
  try {
    const data = await api("/api/files/search", {
      path: state.path,
      q: query,
      hidden: state.hidden ? "1" : "0",
    }, { signal: controller.signal });
    if (loadId !== state.loadId) return;
    state.search = query;
    state.searchRoot = data.path;
    state.searchResults = data.results || [];
    state.searchTruncated = !!data.truncated;
    els.searchBanner.hidden = false;
    renderSearchBanner();
    renderFiles();
    renderChrome();
  } catch (error) {
    if (error && error.name === "AbortError") return;
    if (loadId !== state.loadId) return;
    showError(error.message || "That search could not be completed.", state.path);
  } finally {
    if (loadId === state.loadId) {
      state.controller = null;
      setBusy(false);
    }
  }
}

function clearSearch() {
  state.search = "";
  state.searchRoot = "";
  state.searchResults = [];
  state.searchTruncated = false;
  els.searchInput.value = "";
  els.searchBanner.hidden = true;
  renderFiles();
  renderChrome();
}

function setView(view) {
  state.view = view === "grid" ? "grid" : "list";
  try {
    localStorage.setItem(VIEW_KEY, state.view);
  } catch (error) { /* private mode */ }
  renderFiles();
  renderChrome();
}

function setHidden(show) {
  state.hidden = !!show;
  try {
    localStorage.setItem(HIDDEN_KEY, state.hidden ? "1" : "0");
  } catch (error) { /* private mode */ }
  loadFolder(state.path, { push: false });
}

function goBack() {
  if (state.index <= 0) return;
  state.index -= 1;
  loadFolder(state.history[state.index], { push: false });
}

function goForward() {
  if (state.index < 0 || state.index >= state.history.length - 1) return;
  state.index += 1;
  loadFolder(state.history[state.index], { push: false });
}

function goUp() {
  if (state.parent) loadFolder(state.parent, { push: true });
}

/* ------------------------------------------------------------------ */
/* Events                                                              */
/* ------------------------------------------------------------------ */

els.searchForm.addEventListener("submit", (event) => {
  event.preventDefault();
  runSearch();
});
els.searchInput.addEventListener("input", () => {
  if (!els.searchInput.value.trim() && state.search) clearSearch();
});
els.pathForm.addEventListener("submit", (event) => {
  event.preventDefault();
  loadFolder(els.pathInput.value, { push: true });
});
els.pathInput.addEventListener("focus", () => els.pathInput.select());
els.back.addEventListener("click", goBack);
els.forward.addEventListener("click", goForward);
els.up.addEventListener("click", goUp);
els.home.addEventListener("click", () => loadFolder(state.home || "", { push: true }));
els.refresh.addEventListener("click", () => loadFolder(state.path, { push: false }));
els.placesToggle.addEventListener("click", togglePlaces);
els.placesClose.addEventListener("click", closePlaces);
els.hiddenToggle.addEventListener("click", () => setHidden(!state.hidden));
els.viewList.addEventListener("click", () => setView("list"));
els.viewGrid.addEventListener("click", () => setView("grid"));
els.searchClear.addEventListener("click", clearSearch);
els.errorRetry.addEventListener("click", () => {
  loadFolder(state.retryTarget || state.path, { push: false });
});
els.previewClose.addEventListener("click", closePreview);

document.addEventListener("click", (event) => {
  if (els.places.classList.contains("open")
      && !event.target.closest("#places")
      && !event.target.closest("#btn-places")) {
    closePlaces();
  }
});

document.addEventListener("keydown", (event) => {
  const modifier = event.ctrlKey || event.metaKey;
  const key = String(event.key || "").toLowerCase();
  const typing = /^(input|textarea|select)$/i.test(
    (event.target && event.target.tagName) || "");

  if (modifier && key === "l") {
    event.preventDefault();
    els.pathInput.focus();
    els.pathInput.select();
    return;
  }
  if (event.altKey && event.key === "ArrowLeft") {
    event.preventDefault();
    goBack();
    return;
  }
  if (event.altKey && event.key === "ArrowRight") {
    event.preventDefault();
    goForward();
    return;
  }
  if (event.key === "Backspace" && !typing) {
    event.preventDefault();
    goUp();
    return;
  }
  if (event.key === "Escape") {
    if (state.search) clearSearch();
    else if (els.preview.classList.contains("open")) closePreview();
    else if (els.places.classList.contains("open")) closePlaces();
    return;
  }
  if (key === "/" && !modifier && !typing) {
    event.preventDefault();
    els.searchInput.focus();
    els.searchInput.select();
  }
});

/* ------------------------------------------------------------------ */
/* Boot                                                                */
/* ------------------------------------------------------------------ */

if (state.view === "grid") {
  els.viewGrid.setAttribute("aria-pressed", "true");
} else {
  els.viewList.setAttribute("aria-pressed", "true");
}
els.hiddenToggle.setAttribute("aria-pressed", state.hidden ? "true" : "false");
renderPreviewPlaceholder();
const bootParams = new URLSearchParams(window.location.search);
loadFolder(bootParams.get("path") || "", {
  push: true,
  select: bootParams.get("select") || "",
});
