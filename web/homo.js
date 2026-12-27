/* HoMo Browser — the start page of a real, full-screen browser.
   An address typed here opens in the browser engine itself (the whole window
   navigates), so sign-in, video, scripts and cookie-bound sites work as they
   do in any browser. Sepian's sandboxed view — /api/webbrowse fetched pages
   drawn in a frame — is still here as an option in the menu. This file
   supplies the HoMo start page: search, quick links, bookmarks, history,
   downloads and keyboard shortcuts. */
"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const SEARCH_BASE = "https://lite.duckduckgo.com/lite/?q=";
const BOOKMARK_KEY = "homo-browser-bookmarks-v1";
const HISTORY_KEY = "homo-browser-history-v1";
const DOWNLOAD_KEY = "homo-browser-downloads-v1";
const REAL_KEY = "homo-browser-real-pages-v1";
const MAX_HISTORY = 300;
const MAX_DOWNLOADS = 40;
const MAX_DOWNLOAD_BYTES = 256 * 1024 * 1024;

const els = {
  tabs: $("#tabs"),
  newTab: $("#btn-new-tab"),
  address: $("#address"),
  addressForm: $("#address-form"),
  back: $("#btn-back"),
  forward: $("#btn-forward"),
  reload: $("#btn-reload"),
  home: $("#btn-home"),
  bookmark: $("#btn-bookmark"),
  panelBookmarks: $("#btn-panel-bookmarks"),
  panelHistory: $("#btn-panel-history"),
  progress: $("#progress"),
  start: $("#start-page"),
  startForm: $("#start-form"),
  startQuery: $("#start-query"),
  recentWrap: $("#recent-wrap"),
  recentList: $("#recent-list"),
  recentClear: $("#recent-clear"),
  viewport: $("#viewport"),
  statusText: $("#status-text"),
  statusUrl: $("#status-url"),
  sidePanel: $("#side-panel"),
  panelTitle: $("#panel-title"),
  panelActions: $("#panel-actions"),
  panelList: $("#panel-list"),
  panelClose: $("#panel-close"),
  menuButton: $("#btn-menu"),
  menu: $("#homo-menu"),
  menuSystem: $("#menu-system"),
  menuMode: $("#menu-mode"),
  viewPill: $("#view-pill"),
  menuDownloadPage: $("#menu-download-page"),
  menuDownloadCount: $("#menu-download-count"),
  about: $("#about-dialog"),
  toasts: $("#toasts"),
};

const state = {
  tabs: [],
  active: -1,
  nextId: 1,
  bookmarks: readStore(BOOKMARK_KEY),
  history: readStore(HISTORY_KEY),
  downloads: readStore(DOWNLOAD_KEY),
  panel: "",
  real: true,
};

state.bookmarks = state.bookmarks
  .filter((item) => item && typeof item.url === "string")
  .slice(0, 250);
state.history = state.history
  .filter((item) => item && typeof item.url === "string")
  .slice(0, MAX_HISTORY);
state.downloads = state.downloads
  .filter((item) => item && typeof item.url === "string")
  .slice(0, MAX_DOWNLOADS)
  .map((item) => ({
    ...item,
    done: true,
    ok: item.ok !== false,
    error: item.error || "",
    loaded: Number(item.loaded) || Number(item.size) || 0,
    total: Number(item.total) || Number(item.size) || 0,
    savedPath: item.savedPath || "",
    savedFolder: item.savedFolder || "",
    savedName: item.savedName || "",
    blob: null,
    blobUrl: "",
    controller: null,
  }));

/* ------------------------------------------------------------------ */
/* Small helpers                                                       */
/* ------------------------------------------------------------------ */

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

function readStore(key) {
  try {
    const value = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(value) ? value : [];
  } catch (error) {
    return [];
  }
}

function writeStore(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch (error) {
    /* Private windows can refuse storage; the browser still works. */
  }
}

function readFlag(key, fallback) {
  try {
    const value = localStorage.getItem(key);
    if (value === "1") return true;
    if (value === "0") return false;
  } catch (error) {
    /* No storage: keep the default. */
  }
  return fallback;
}

/* Real-browser mode is the default: the address bar, search box, quick links,
   bookmarks and history hand the address to the browser engine by navigating
   the whole window. The sandboxed Sepian view keeps its own tabs and frames. */
function applyMode() {
  document.body.classList.toggle("real-mode", state.real);
  if (els.menuMode) {
    els.menuMode.textContent = state.real
      ? "Use the sandboxed Sepian view"
      : "Use real browser pages";
  }
  if (els.viewPill) {
    els.viewPill.textContent = state.real ? "Real browser" : "Sandboxed view";
  }
}

function toggleMode() {
  state.real = !state.real;
  try {
    localStorage.setItem(REAL_KEY, state.real ? "1" : "0");
  } catch (error) {
    /* The choice lasts for this window when storage is unavailable. */
  }
  applyMode();
  if (!state.real) {
    const tab = activeTab();
    if (tab) showStart(tab);
    toast("Pages now open in Sepian's sandboxed view.");
  } else {
    toast("Pages now open in the real browser.");
  }
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[character]));
}

function hostFor(url) {
  try {
    return new URL(url).hostname.replace(/^www\./i, "") || "web page";
  } catch (error) {
    return "web page";
  }
}

function prettyUrl(url) {
  try {
    const parsed = new URL(url);
    const path = parsed.pathname === "/" ? "" : parsed.pathname;
    return parsed.hostname.replace(/^www\./i, "") + path + parsed.search;
  } catch (error) {
    return String(url || "");
  }
}

function normalizeTarget(raw) {
  let value = String(raw || "").trim();
  if (!value) return null;
  if (value.startsWith("//")) value = "https:" + value;

  if (/^[a-z][a-z0-9+.-]*:/i.test(value)) {
    try {
      const parsed = new URL(value);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
      return parsed.href;
    } catch (error) {
      return null;
    }
  }

  const looksLikeHost = !/\s/.test(value)
    && (/^[^/?#]+\.[^/?#]+/.test(value)
        || /^localhost(?::\d+)?(?:[/?#]|$)/i.test(value));
  if (looksLikeHost) return "https://" + value;
  return SEARCH_BASE + encodeURIComponent(value);
}

function titleFromHtml(html, url) {
  const match = String(html || "").match(/<title[^>]*>([\s\S]{0,600}?)<\/title>/i);
  if (match) {
    try {
      const doc = new DOMParser().parseFromString(match[1], "text/html");
      const title = (doc.documentElement.textContent || "")
        .replace(/\s+/g, " ")
        .trim();
      if (title) return title.slice(0, 100);
    } catch (error) {
      /* Fall back to the hostname. */
    }
  }
  return hostFor(url);
}

/* ------------------------------------------------------------------ */
/* Downloads                                                           */
/* ------------------------------------------------------------------ */

function activeDownloads() {
  return state.downloads.filter((item) => !item.done);
}

function finishedDownloads() {
  return state.downloads.filter((item) => item.done);
}

function safeDownloadName(value) {
  const name = String(value || "")
    .replace(/[\\/:*?"<>|\u0000-\u001f]+/g, "_")
    .replace(/^\.+$/, "")
    .trim()
    .slice(0, 160);
  return name || "download";
}

function downloadNameFromUrl(url) {
  try {
    const raw = decodeURIComponent(new URL(url).pathname.split("/").pop() || "");
    return safeDownloadName(raw);
  } catch (error) {
    return "download";
  }
}

function downloadNameFromDisposition(value) {
  if (!value) return "";
  let match = /filename\*\s*=\s*(?:UTF-8'')?([^;]+)/i.exec(value);
  if (match) {
    try {
      return safeDownloadName(decodeURIComponent(match[1].trim().replace(/^"|"$/g, "")));
    } catch (error) {
      /* Fall through to the plain filename form. */
    }
  }
  match = /filename\s*=\s*"?([^";]+)"?/i.exec(value);
  return match ? safeDownloadName(match[1].trim()) : "";
}

function savedHeader(response, name) {
  const value = response.headers.get(name) || "";
  if (!value) return "";
  try {
    return decodeURIComponent(value);
  } catch (error) {
    return value;
  }
}

function pageDownloadName(tab) {
  try {
    const last = new URL(tab.url).pathname.split("/").pop() || "page";
    const name = decodeURIComponent(last);
    return safeDownloadName(/\.[a-z0-9]{1,8}$/i.test(name) ? name : name + ".html");
  } catch (error) {
    return "page.html";
  }
}

function formatBytes(value) {
  let number = Number(value);
  if (!Number.isFinite(number) || number <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let index = 0;
  while (number >= 1024 && index < units.length - 1) {
    number /= 1024;
    index += 1;
  }
  return (index === 0 ? Math.round(number) : number.toFixed(number >= 10 ? 0 : 1))
    + " " + units[index];
}

function formatDownloadTime(value) {
  if (!value) return "";
  try {
    return new Date(value).toLocaleString([], {
      month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
    });
  } catch (error) {
    return "";
  }
}

function downloadDetail(item) {
  if (!item.done) {
    return item.total
      ? formatBytes(item.loaded) + " of " + formatBytes(item.total)
      : formatBytes(item.loaded) + " received";
  }
  if (!item.ok) return item.error || "Download failed";
  return [formatBytes(item.loaded), formatDownloadTime(item.finishedAt)]
    .filter(Boolean)
    .join(" \u00b7 ");
}

function persistDownloads() {
  const rows = state.downloads
    .filter((item) => item.done)
    .slice(0, MAX_DOWNLOADS)
    .map((item) => ({
      id: item.id,
      url: item.url,
      name: item.name,
      loaded: item.loaded,
      total: item.total,
      ok: item.ok,
      error: item.error || "",
      startedAt: item.startedAt,
      finishedAt: item.finishedAt,
      savedPath: item.savedPath || "",
      savedFolder: item.savedFolder || "",
      savedName: item.savedName || "",
    }));
  writeStore(DOWNLOAD_KEY, rows);
}

function revokeDownload(item) {
  if (!item) return;
  if (item.blobUrl) URL.revokeObjectURL(item.blobUrl);
  item.blobUrl = "";
  item.blob = null;
}

function trimDownloads() {
  if (state.downloads.length <= MAX_DOWNLOADS) return;
  for (const item of state.downloads.slice(MAX_DOWNLOADS)) revokeDownload(item);
  state.downloads = state.downloads.slice(0, MAX_DOWNLOADS);
}

function updateDownloadBadge() {
  if (!els.menuDownloadCount) return;
  const active = activeDownloads().length;
  const finished = finishedDownloads().length;
  if (!active && !finished) {
    els.menuDownloadCount.hidden = true;
    els.menuDownloadCount.textContent = "";
    els.menuDownloadCount.removeAttribute("title");
    return;
  }
  els.menuDownloadCount.hidden = false;
  els.menuDownloadCount.textContent = active
    ? active + " active"
    : String(finished);
  els.menuDownloadCount.title = active
    ? active + (active === 1 ? " active download" : " active downloads")
    : finished + (finished === 1 ? " finished download" : " finished downloads");
}

function renderDownloadState() {
  updateDownloadBadge();
  if (state.panel === "downloads") renderDownloadsPanel();
}

let downloadRenderTimer = 0;
function scheduleDownloadRender() {
  if (downloadRenderTimer) return;
  downloadRenderTimer = window.setTimeout(() => {
    downloadRenderTimer = 0;
    renderDownloadState();
  }, 180);
}

function saveBlob(item) {
  if (!item.blobUrl) return false;
  const anchor = document.createElement("a");
  anchor.href = item.blobUrl;
  anchor.download = item.name || "download";
  anchor.rel = "noopener";
  anchor.style.display = "none";
  // The synthetic save click must not bubble to the document click handler,
  // which closes the Downloads panel when a click lands outside it.
  anchor.addEventListener("click", (event) => event.stopPropagation(), { once: true });
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  return true;
}

function startDownload(raw, suggestedName = "") {
  const target = normalizeTarget(raw);
  if (!target) {
    toast("That download address is not valid.", true);
    return null;
  }
  if (activeDownloads().some((item) => item.url === target)) {
    toast("That file is already downloading.");
    return null;
  }

  const item = {
    id: "download-" + Date.now() + "-" + Math.random().toString(36).slice(2, 7),
    url: target,
    name: safeDownloadName(suggestedName) || downloadNameFromUrl(target),
    loaded: 0,
    total: 0,
    done: false,
    ok: true,
    error: "",
    startedAt: Date.now(),
    finishedAt: 0,
    savedPath: "",
    savedFolder: "",
    savedName: "",
    controller: new AbortController(),
    blob: null,
    blobUrl: "",
  };
  if (!suggestedName) item.name = downloadNameFromUrl(target);
  state.downloads.unshift(item);
  renderDownloadState();

  (async () => {
    try {
      const response = await fetch(
        "/api/webbrowse/download?save=1&url=" + encodeURIComponent(target),
        {
          credentials: "same-origin",
          headers: { "Accept": "*/*", "X-Sepian-Browse": "1" },
          signal: item.controller.signal,
        },
      );
      if (!response.ok) {
        let data = null;
        try { data = await response.json(); } catch (error) { data = null; }
        throw new Error((data && data.error)
          || "Download failed (HTTP " + response.status + ").");
      }

      item.savedPath = savedHeader(response, "X-HoMo-Saved-Path");
      item.savedFolder = savedHeader(response, "X-HoMo-Saved-Folder");
      item.savedName = savedHeader(response, "X-HoMo-Saved-Name");
      const headerName = downloadNameFromDisposition(
        response.headers.get("Content-Disposition") || "");
      if (!suggestedName && headerName && headerName !== "download") {
        item.name = headerName;
      }
      item.total = Number(response.headers.get("Content-Length")) || 0;
      let blob;
      if (!response.body) {
        blob = await response.blob();
        item.loaded = blob.size;
      } else {
        const reader = response.body.getReader();
        const chunks = [];
        let received = 0;
        try {
          while (true) {
            const step = await reader.read();
            if (step.done) break;
            if (!step.value) continue;
            received += step.value.byteLength;
            if (received > MAX_DOWNLOAD_BYTES) {
              try { await reader.cancel(); } catch (error) { /* ignore */ }
              throw new Error("That download is too large for HoMo Browser.");
            }
            chunks.push(step.value);
            item.loaded = received;
            scheduleDownloadRender();
          }
        } catch (error) {
          try { await reader.cancel(); } catch (cancelError) { /* ignore */ }
          throw error;
        }
        blob = new Blob(chunks, {
          type: response.headers.get("Content-Type") || "application/octet-stream",
        });
        item.loaded = blob.size;
      }

      item.done = true;
      item.ok = true;
      item.error = "";
      item.finishedAt = Date.now();
      item.total = Math.max(item.total, item.loaded);
      item.blob = blob;
      item.blobUrl = URL.createObjectURL(blob);
      item.controller = null;
      state.downloads = [item, ...state.downloads.filter((other) => other !== item)];
      trimDownloads();
      persistDownloads();
      if (!item.savedPath) saveBlob(item);
      renderDownloadState();
      toast(item.savedPath
        ? "Downloaded " + item.name + " to HoMo File Roller."
        : "Downloaded " + item.name + ".");
    } catch (error) {
      if (error && error.name === "AbortError") {
        state.downloads = state.downloads.filter((other) => other !== item);
        renderDownloadState();
        toast("Download canceled.");
        return;
      }
      item.done = true;
      item.ok = false;
      item.error = (error && error.message) || "Download failed.";
      item.finishedAt = Date.now();
      item.controller = null;
      state.downloads = [item, ...state.downloads.filter((other) => other !== item)];
      trimDownloads();
      persistDownloads();
      renderDownloadState();
      toast(item.error, true);
    }
  })();
  return item;
}

function cancelDownload(item) {
  if (item && item.controller) item.controller.abort();
}

function downloadCurrentPage() {
  const tab = activeTab();
  if (!tab || !tab.url) {
    toast("Open a page before downloading it.", true);
    return;
  }
  startDownload(tab.url, pageDownloadName(tab));
}

function clearFinishedDownloads() {
  for (const item of finishedDownloads()) revokeDownload(item);
  state.downloads = activeDownloads();
  persistDownloads();
  renderDownloadState();
  toast("Finished downloads cleared.");
}

function renderDownloadRow(item) {
  const row = el("div", { class: "download-item", title: item.url });
  const head = el("div", { class: "download-head" });
  const copy = el("div", { class: "download-copy" },
    el("strong", { text: item.name || "Download" }),
    el("small", { text: downloadDetail(item) }),
  );
  const actions = el("div", { class: "download-actions" });

  if (!item.done) {
    const cancel = el("button", {
      class: "download-action", type: "button", text: "Cancel",
    });
    cancel.addEventListener("click", () => cancelDownload(item));
    actions.append(cancel);
  } else {
    if (item.ok) {
      if (item.savedFolder) {
        const open = el("button", {
          class: "download-action",
          type: "button",
          text: "Open",
          title: "Open in HoMo File Roller",
        });
        open.addEventListener("click", () => openInFileRoller(item));
        actions.append(open);
      }
      const save = el("button", {
        class: "download-action",
        type: "button",
        text: item.blobUrl ? "Save a copy" : "Download again",
      });
      save.addEventListener("click", () => {
        if (!saveBlob(item)) startDownload(item.url, item.name);
      });
      actions.append(save);
    } else {
      const retry = el("button", {
        class: "download-action", type: "button", text: "Retry",
      });
      retry.addEventListener("click", () => {
        state.downloads = state.downloads.filter((other) => other !== item);
        revokeDownload(item);
        renderDownloadState();
        startDownload(item.url, item.name);
      });
      actions.append(retry);
    }
    const remove = el("button", {
      class: "download-action download-remove",
      type: "button",
      "aria-label": "Remove " + (item.name || "download"),
      title: "Remove from downloads",
      text: "\u00d7",
    });
    remove.addEventListener("click", () => {
      state.downloads = state.downloads.filter((other) => other !== item);
      revokeDownload(item);
      persistDownloads();
      renderDownloadState();
    });
    actions.append(remove);
  }

  head.append(copy, actions);
  row.append(head);
  if (!item.done) {
    const progress = el("div", {
      class: "download-progress",
      role: "progressbar",
      "aria-label": "Downloading " + (item.name || "file"),
    });
    if (item.total) {
      progress.setAttribute("aria-valuemin", "0");
      progress.setAttribute("aria-valuemax", String(item.total));
      progress.setAttribute("aria-valuenow", String(item.loaded));
    }
    const bar = el("span", { class: "download-bar" });
    if (item.total) {
      bar.style.width = Math.min(100, (item.loaded / item.total) * 100) + "%";
    } else {
      bar.classList.add("indeterminate");
    }
    progress.append(bar);
    row.append(progress);
  }
  return row;
}

function openInFileRoller(item) {
  if (!item || !item.savedFolder) {
    toast("Download the file again to open it in File Roller.", true);
    return;
  }
  const params = new URLSearchParams({ path: item.savedFolder });
  if (item.savedName) params.set("select", item.savedName);
  const url = "/files?" + params.toString();
  const opened = window.open(
    url, "homo-file-roller", "popup=yes,width=1280,height=860");
  if (opened) {
    opened.focus();
    return;
  }
  window.location.assign(url);
}

function renderDownloadsPanel() {
  els.panelActions.textContent = "";
  els.panelList.textContent = "";
  els.panelTitle.textContent = "Downloads";
  const active = activeDownloads();
  const finished = finishedDownloads();

  if (finished.length) {
    const clear = el("button", {
      class: "text-btn", type: "button", text: "Clear finished",
    });
    clear.addEventListener("click", clearFinishedDownloads);
    els.panelActions.append(clear);
  }

  if (!active.length && !finished.length) {
    els.panelList.append(el("p", {
      class: "panel-empty",
      text: "Downloads are saved in HoMo File Roller and will appear here.",
    }));
    return;
  }

  if (active.length) {
    els.panelList.append(el("div", {
      class: "panel-section-label", text: "Active",
    }));
    for (const item of active) els.panelList.append(renderDownloadRow(item));
  }
  if (finished.length) {
    els.panelList.append(el("div", {
      class: "panel-section-label", text: "Finished",
    }));
    for (const item of finished) els.panelList.append(renderDownloadRow(item));
  }
}

function toast(message, isError = false) {
  if (!message) return;
  const node = el("div", { class: "toast" + (isError ? " error" : ""), text: message });
  els.toasts.append(node);
  setTimeout(() => node.remove(), isError ? 8000 : 4200);
}

function statusDocument(title, message, busy = false) {
  return "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
    + "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
    + "<meta name=\"color-scheme\" content=\"dark\">"
    + "<title>" + escapeHtml(title) + "</title><style>"
    + "html,body{margin:0;min-height:100%;background:#08080d;color:#f7f5f6;"
    + "font:15px/1.55 'Segoe UI',system-ui,sans-serif}"
    + "body{display:grid;place-items:center;padding:28px;box-sizing:border-box}"
    + "main{width:min(32rem,100%);text-align:center}"
    + "img{width:62px;height:62px;object-fit:contain;filter:drop-shadow(0 0 16px rgba(255,49,92,.28))}"
    + ".eyebrow{margin:8px 0 3px;color:#ff7b94;font-size:11px;font-weight:700;"
    + "letter-spacing:.16em;text-transform:uppercase}"
    + "h1{margin:0 0 8px;font-size:1.3rem;letter-spacing:-.02em}"
    + "p{margin:0;color:#9a97a3;overflow-wrap:anywhere}"
    + ".loader{width:26px;height:26px;margin:22px auto 0;border:2px solid #2a2a36;"
    + "border-top-color:#ff315c;border-radius:50%;animation:spin .8s linear infinite}"
    + "@keyframes spin{to{transform:rotate(360deg)}}"
    + "@media(prefers-reduced-motion:reduce){.loader{animation:none}}"
    + "</style></head><body><main><img src=\"/static/homo-mark.png\" alt=\"\">"
    + "<p class=\"eyebrow\">HoMo Browser</p><h1>" + escapeHtml(title) + "</h1>"
    + "<p>" + escapeHtml(message) + "</p>"
    + (busy ? "<div class=\"loader\" aria-hidden=\"true\"></div>" : "")
    + "</main></body></html>";
}

/* ------------------------------------------------------------------ */
/* Tabs                                                                */
/* ------------------------------------------------------------------ */

function activeTab() {
  return state.tabs[state.active] || null;
}

function createTab() {
  const frame = document.createElement("iframe");
  frame.className = "page-frame";
  frame.title = "Web page";
  frame.hidden = true;
  frame.setAttribute("sandbox", "allow-scripts");
  frame.setAttribute("referrerpolicy", "no-referrer");
  frame.setAttribute("loading", "lazy");

  const tab = {
    id: state.nextId++,
    title: "New Tab",
    url: "",
    history: [],
    index: -1,
    home: true,
    loading: false,
    statusText: "Ready",
    loadId: 0,
    controller: null,
    frame,
  };
  els.viewport.append(frame);
  state.tabs.push(tab);
  return tab;
}

function renderTabs() {
  const active = activeTab();
  els.tabs.textContent = "";
  for (const tab of state.tabs) {
    const wrap = el("div", {
      class: "tab" + (tab === active ? " active" : ""),
      role: "presentation",
    });
    const select = el("button", {
      class: "tab-select",
      type: "button",
      role: "tab",
      "aria-selected": tab === active ? "true" : "false",
      title: tab.title || "New Tab",
    });
    select.append(
      el("span", { class: "tab-favicon", "aria-hidden": "true" }),
      el("span", { class: "tab-title", text: tab.title || "New Tab" }),
    );
    select.addEventListener("click", () => activateTab(tab));
    const close = el("button", {
      class: "tab-close",
      type: "button",
      "aria-label": "Close " + (tab.title || "tab"),
      title: "Close tab",
    }, "\u00d7");
    close.addEventListener("click", (event) => {
      event.stopPropagation();
      closeTab(tab);
    });
    wrap.append(select, close);
    els.tabs.append(wrap);
  }
}

function refreshBusy() {
  const tab = activeTab();
  const busy = !!(tab && tab.loading);
  els.progress.hidden = !busy;
  els.viewport.setAttribute("aria-busy", busy ? "true" : "false");
}

function syncChrome(tab = activeTab()) {
  if (!tab) return;
  if (document.activeElement !== els.address) els.address.value = tab.url || "";
  els.addressForm.classList.toggle("is-secure", /^https:/i.test(tab.url));
  els.back.disabled = tab.index <= 0;
  els.forward.disabled = tab.index < 0 || tab.index >= tab.history.length - 1;
  els.reload.disabled = !tab.url;
  els.bookmark.disabled = !tab.url;
  els.menuSystem.disabled = !tab.url;
  els.menuDownloadPage.disabled = !tab.url;

  const marked = !!tab.url && state.bookmarks.some((item) => item.url === tab.url);
  els.bookmark.textContent = marked ? "\u2605" : "\u2606";
  els.bookmark.setAttribute("aria-pressed", marked ? "true" : "false");

  if (tab.url) els.statusUrl.textContent = prettyUrl(tab.url);
  else els.statusUrl.textContent = "";
  if (tab.loading) els.statusText.textContent = "Loading " + hostFor(tab.url) + "\u2026";
  else els.statusText.textContent = tab.statusText || "Ready";
  refreshBusy();
}

function activateTab(tab, options = {}) {
  const index = state.tabs.indexOf(tab);
  if (index < 0) return;
  state.active = index;

  for (const item of state.tabs) {
    item.frame.hidden = item !== tab || item.home;
  }
  els.start.hidden = !tab.home;
  els.viewport.hidden = tab.home;

  renderTabs();
  syncChrome(tab);
  if (options.focusAddress) {
    setTimeout(() => {
      els.address.focus();
      els.address.select();
    }, 0);
  }
}

function newTab(url = "", options = {}) {
  const tab = createTab();
  activateTab(tab, { focusAddress: !url });
  if (url) navigate(url, { tab, push: true });
  else renderRecent();
  return tab;
}

function closeTab(tab) {
  const index = state.tabs.indexOf(tab);
  if (index < 0) return;
  const wasActive = tab === activeTab();
  tab.loadId += 1;
  if (tab.controller) tab.controller.abort();
  tab.frame.remove();
  state.tabs.splice(index, 1);
  if (!state.tabs.length) {
    newTab();
    return;
  }
  if (wasActive) {
    activateTab(state.tabs[Math.min(index, state.tabs.length - 1)]);
    return;
  }
  if (index < state.active) state.active -= 1;
  renderTabs();
  syncChrome();
}

/* ------------------------------------------------------------------ */
/* Navigation                                                          */
/* ------------------------------------------------------------------ */

function showPage(tab) {
  tab.home = false;
  els.start.hidden = true;
  els.viewport.hidden = false;
  tab.frame.hidden = false;
}

function showStart(tab) {
  tab.loadId += 1;
  if (tab.controller) tab.controller.abort();
  tab.home = true;
  tab.loading = false;
  tab.url = "";
  tab.title = "New Tab";
  tab.statusText = "Ready";
  tab.frame.hidden = true;
  tab.frame.removeAttribute("srcdoc");
  if (tab === activeTab()) {
    els.start.hidden = false;
    els.viewport.hidden = true;
    renderTabs();
    syncChrome(tab);
    renderRecent();
  }
}

function addHistory(url, title) {
  state.history = state.history.filter((item) => item.url !== url);
  state.history.unshift({
    url,
    title: title || hostFor(url),
    ts: Date.now(),
  });
  state.history = state.history.slice(0, MAX_HISTORY);
  writeStore(HISTORY_KEY, state.history);
  renderRecent();
  if (state.panel === "history") renderPanel();
}

function navigate(raw, options = {}) {
  const tab = options.tab || activeTab() || newTab();
  const target = normalizeTarget(raw);
  if (!target) {
    toast("Enter an http or https address, or a search phrase.", true);
    return false;
  }

  if (state.real && !options.sandbox) {
    /* The browser engine renders the page: sign-in, video, scripts and every
       other address work, and the window's own Back returns to this page. */
    addHistory(target, hostFor(target));
    /* On sepian6.com HoMo Browser runs in a full-screen frame inside the
       Sepian page. Most sites refuse to load inside a frame, so move the
       whole window to the address instead of only this frame. In HoMo Phone
       that also hands the address to the phone's own browser. */
    if (window.top !== window.self) {
      try {
        window.top.location.assign(target);
        return true;
      } catch (error) {
        /* The parent page is another origin; try a new window. */
      }
      try {
        window.open(target, "_blank", "noopener");
        return true;
      } catch (error) {
        /* Fall through to this frame. */
      }
    }
    window.location.assign(target);
    return true;
  }

  if (options.push !== false) {
    tab.history = tab.history.slice(0, tab.index + 1);
    tab.history.push(target);
    tab.index = tab.history.length - 1;
  }

  tab.url = target;
  tab.title = hostFor(target);
  tab.statusText = "Loading";
  showPage(tab);
  if (tab !== activeTab()) activateTab(tab);
  else {
    renderTabs();
    syncChrome(tab);
  }
  loadPage(tab, target);
  return true;
}

async function loadPage(tab, url) {
  const loadId = ++tab.loadId;
  if (tab.controller) tab.controller.abort();
  tab.controller = new AbortController();
  tab.loading = true;
  tab.statusText = "Loading";

  if (tab === activeTab()) {
    els.viewport.setAttribute("aria-busy", "true");
    els.statusText.textContent = "Loading " + hostFor(url) + "\u2026";
    els.statusUrl.textContent = prettyUrl(url);
    els.progress.hidden = false;
  }
  tab.frame.srcdoc = statusDocument("Opening " + hostFor(url) + "\u2026", url, true);

  try {
    const response = await fetch(
      "/api/webbrowse?url=" + encodeURIComponent(url),
      {
        credentials: "same-origin",
        headers: { "Accept": "application/json", "X-Sepian-Browse": "1" },
        signal: tab.controller.signal,
      },
    );
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      data = null;
    }
    if (tab.loadId !== loadId || !state.tabs.includes(tab)) return;

    if (!response.ok || !data || !data.ok) {
      let message = (data && data.error)
        || "The page could not be loaded (HTTP " + response.status + ").";
      if (response.status === 401) {
        message = "Your Sepian session has expired. Reload Sepian and launch HoMo Browser again.";
      }
      if (/not a web page/i.test(message)) {
        const fileUrl = tab.url || url;
        showStart(tab);
        startDownload(fileUrl, "");
        toast("That address is a file; the download is in Downloads.");
        return;
      }
      throw new Error(message);
    }

    const finalUrl = normalizeTarget(data.url || url) || url;
    tab.url = finalUrl;
    if (tab.index >= 0) tab.history[tab.index] = finalUrl;
    tab.title = titleFromHtml(data.html, finalUrl);
    tab.statusText = "Loaded " + hostFor(finalUrl);
    tab.frame.srcdoc = data.html;
    addHistory(finalUrl, tab.title);
    renderTabs();
  } catch (error) {
    if (error && error.name === "AbortError") return;
    if (tab.loadId !== loadId || !state.tabs.includes(tab)) return;
    const message = (error && error.message) || "The site did not respond.";
    tab.statusText = "Could not load page";
    tab.title = "Can't load " + hostFor(tab.url);
    tab.frame.srcdoc = statusDocument("Could not load this page", message);
    renderTabs();
  } finally {
    if (tab.loadId === loadId && state.tabs.includes(tab)) {
      tab.loading = false;
      tab.controller = null;
      if (tab === activeTab()) {
        els.progress.hidden = true;
        els.viewport.setAttribute("aria-busy", "false");
        syncChrome(tab);
      }
    }
  }
}

function goBack() {
  const tab = activeTab();
  if (!tab || tab.index <= 0) return;
  tab.index -= 1;
  const url = tab.history[tab.index];
  tab.url = url;
  showPage(tab);
  syncChrome(tab);
  loadPage(tab, url);
}

function goForward() {
  const tab = activeTab();
  if (!tab || tab.index < 0 || tab.index >= tab.history.length - 1) return;
  tab.index += 1;
  const url = tab.history[tab.index];
  tab.url = url;
  showPage(tab);
  syncChrome(tab);
  loadPage(tab, url);
}

function reloadPage() {
  const tab = activeTab();
  if (tab && tab.url) {
    tab.statusText = "Loading";
    loadPage(tab, tab.url);
  }
}

function goHome() {
  const tab = activeTab();
  if (tab) showStart(tab);
}

/* ------------------------------------------------------------------ */
/* Start page                                                          */
/* ------------------------------------------------------------------ */

function renderRecent() {
  const rows = state.history.slice(0, 5);
  els.recentWrap.hidden = rows.length === 0;
  els.recentList.textContent = "";
  for (const row of rows) {
    const button = el("button", {
      class: "recent-item",
      type: "button",
      title: row.url,
    },
      el("strong", { text: row.title || hostFor(row.url) }),
      el("span", { text: prettyUrl(row.url) }),
    );
    button.addEventListener("click", () => navigate(row.url));
    els.recentList.append(button);
  }
}

/* ------------------------------------------------------------------ */
/* Bookmarks and history panel                                         */
/* ------------------------------------------------------------------ */

function renderPanel() {
  if (!state.panel) return;
  if (state.panel === "downloads") {
    renderDownloadsPanel();
    return;
  }
  els.panelActions.textContent = "";
  els.panelList.textContent = "";
  const isHistory = state.panel === "history";
  els.panelTitle.textContent = isHistory ? "History" : "Bookmarks";

  if (isHistory && state.history.length) {
    const clear = el("button", { class: "text-btn", type: "button", text: "Clear history" });
    clear.addEventListener("click", () => {
      if (!window.confirm("Clear HoMo browsing history?")) return;
      state.history = [];
      writeStore(HISTORY_KEY, []);
      renderRecent();
      renderPanel();
      toast("Browsing history cleared.");
    });
    els.panelActions.append(clear);
  }

  const rows = isHistory ? state.history : state.bookmarks;
  if (!rows.length) {
    els.panelList.append(el("p", {
      class: "panel-empty",
      text: isHistory
        ? "No pages visited yet."
        : "Bookmark a page with the star, and it will appear here.",
    }));
    return;
  }

  for (const row of rows) {
    const item = el("div", { class: "panel-item" });
    const open = el("button", {
      class: "panel-open",
      type: "button",
      title: row.url,
    },
      el("strong", { text: row.title || hostFor(row.url) }),
      el("small", { text: prettyUrl(row.url) }),
    );
    open.addEventListener("click", () => {
      closePanel();
      navigate(row.url);
    });

    const remove = el("button", {
      class: "panel-remove",
      type: "button",
      "aria-label": "Remove " + (row.title || "item"),
      title: isHistory ? "Remove from history" : "Remove bookmark",
    }, "\u00d7");
    remove.addEventListener("click", (event) => {
      event.stopPropagation();
      if (isHistory) {
        state.history = state.history.filter((entry) => entry.url !== row.url);
        writeStore(HISTORY_KEY, state.history);
        renderRecent();
      } else {
        state.bookmarks = state.bookmarks.filter((entry) => entry.url !== row.url);
        writeStore(BOOKMARK_KEY, state.bookmarks);
        syncChrome();
      }
      renderPanel();
    });
    item.append(open, remove);
    els.panelList.append(item);
  }
}

function openPanel(kind) {
  closeMenu();
  state.panel = kind;
  els.sidePanel.hidden = false;
  els.panelBookmarks.setAttribute("aria-pressed", kind === "bookmarks" ? "true" : "false");
  els.panelHistory.setAttribute("aria-pressed", kind === "history" ? "true" : "false");
  renderPanel();
}

function closePanel() {
  state.panel = "";
  els.sidePanel.hidden = true;
  els.panelBookmarks.setAttribute("aria-pressed", "false");
  els.panelHistory.setAttribute("aria-pressed", "false");
}

function toggleBookmark() {
  const tab = activeTab();
  if (!tab || !tab.url) {
    toast("Open a page before bookmarking it.", true);
    return;
  }
  const exists = state.bookmarks.some((item) => item.url === tab.url);
  if (exists) {
    state.bookmarks = state.bookmarks.filter((item) => item.url !== tab.url);
    toast("Bookmark removed.");
  } else {
    state.bookmarks.unshift({
      url: tab.url,
      title: tab.title || hostFor(tab.url),
      ts: Date.now(),
    });
    state.bookmarks = state.bookmarks.slice(0, 250);
    toast("Bookmarked " + (tab.title || hostFor(tab.url)) + ".");
  }
  writeStore(BOOKMARK_KEY, state.bookmarks);
  syncChrome(tab);
  if (state.panel === "bookmarks") renderPanel();
}

/* ------------------------------------------------------------------ */
/* Menu                                                                */
/* ------------------------------------------------------------------ */

function setMenu(open) {
  els.menu.hidden = !open;
  els.menuButton.setAttribute("aria-expanded", open ? "true" : "false");
}

function closeMenu() {
  setMenu(false);
}

function openInNormalTab() {
  const tab = activeTab();
  if (!tab || !tab.url) {
    toast("Open a page first.", true);
    return;
  }
  window.open(tab.url, "_blank", "noopener,noreferrer");
}

function clearBrowsingData() {
  if (!window.confirm("Clear HoMo bookmarks and browsing history? This cannot be undone.")) return;
  state.bookmarks = [];
  state.history = [];
  writeStore(BOOKMARK_KEY, []);
  writeStore(HISTORY_KEY, []);
  renderRecent();
  if (state.panel) renderPanel();
  syncChrome();
  toast("Bookmarks and history cleared.");
}

function handleMenu(action) {
  closeMenu();
  if (action === "new-tab") newTab();
  else if (action === "bookmark") toggleBookmark();
  else if (action === "downloads") openPanel("downloads");
  else if (action === "download-page") downloadCurrentPage();
  else if (action === "bookmarks") openPanel("bookmarks");
  else if (action === "history") openPanel("history");
  else if (action === "system") openInNormalTab();
  else if (action === "mode") toggleMode();
  else if (action === "clear") clearBrowsingData();
  else if (action === "about") els.about.showModal();
}

/* ------------------------------------------------------------------ */
/* Events                                                              */
/* ------------------------------------------------------------------ */

els.addressForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (navigate(els.address.value)) els.address.blur();
});
els.address.addEventListener("focus", () => els.address.select());

els.startForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const value = els.startQuery.value;
  if (navigate(value)) {
    els.startQuery.value = "";
    els.address.blur();
  }
});

for (const link of document.querySelectorAll(".quick-link")) {
  link.addEventListener("click", () => navigate(link.dataset.url));
}

els.recentClear.addEventListener("click", () => {
  if (!state.history.length) return;
  if (!window.confirm("Clear HoMo browsing history?")) return;
  state.history = [];
  writeStore(HISTORY_KEY, []);
  renderRecent();
  if (state.panel === "history") renderPanel();
  toast("Browsing history cleared.");
});

els.newTab.addEventListener("click", () => newTab());
els.back.addEventListener("click", goBack);
els.forward.addEventListener("click", goForward);
els.reload.addEventListener("click", reloadPage);
els.home.addEventListener("click", goHome);
els.bookmark.addEventListener("click", toggleBookmark);
els.panelBookmarks.addEventListener("click", () => {
  if (state.panel === "bookmarks") closePanel();
  else openPanel("bookmarks");
});
els.panelHistory.addEventListener("click", () => {
  if (state.panel === "history") closePanel();
  else openPanel("history");
});
els.panelClose.addEventListener("click", closePanel);

els.menuButton.addEventListener("click", (event) => {
  event.stopPropagation();
  if (els.menu.hidden) {
    closePanel();
    setMenu(true);
  } else {
    closeMenu();
  }
});
for (const item of els.menu.querySelectorAll("[data-menu]")) {
  item.addEventListener("click", () => handleMenu(item.dataset.menu));
}

els.about.addEventListener("click", (event) => {
  if (event.target === els.about) els.about.close();
});

window.addEventListener("message", (event) => {
  const data = event.data;
  if (!data || (data.type !== "sepian-web-open"
      && data.type !== "sepian-web-download")) return;
  const tab = state.tabs.find((item) => item.frame.contentWindow === event.source);
  if (!tab) return;
  const target = normalizeTarget(data.url);
  if (!target) return;
  if (data.type === "sepian-web-download") {
    startDownload(target, data.name || "");
    return;
  }
  if (data.newTab) newTab(target);
  else navigate(target, { tab });
});

document.addEventListener("click", (event) => {
  if (!els.menu.hidden
      && !event.target.closest("#homo-menu")
      && !event.target.closest("#btn-menu")) {
    closeMenu();
  }
  if (state.panel
      && !event.target.closest("#side-panel")
      && !event.target.closest("#homo-menu")
      && !event.target.closest("#btn-panel-bookmarks")
      && !event.target.closest("#btn-panel-history")) {
    closePanel();
  }
});

document.addEventListener("keydown", (event) => {
  const modifier = event.ctrlKey || event.metaKey;
  const key = String(event.key || "").toLowerCase();
  const typing = /^(input|textarea|select)$/i.test(
    (event.target && event.target.tagName) || "");

  if (modifier && key === "l") {
    event.preventDefault();
    els.address.focus();
    els.address.select();
    return;
  }
  if (modifier && key === "t") {
    event.preventDefault();
    newTab();
    return;
  }
  if (modifier && key === "w") {
    event.preventDefault();
    const tab = activeTab();
    if (tab) closeTab(tab);
    return;
  }
  if (modifier && key === "r") {
    event.preventDefault();
    reloadPage();
    return;
  }
  if (modifier && key === "d") {
    event.preventDefault();
    toggleBookmark();
    return;
  }
  if (modifier && key === "j") {
    event.preventDefault();
    openPanel("downloads");
    return;
  }
  if (modifier && key === "tab") {
    event.preventDefault();
    if (state.tabs.length > 1) {
      const offset = event.shiftKey ? -1 : 1;
      const next = (state.active + offset + state.tabs.length) % state.tabs.length;
      activateTab(state.tabs[next]);
    }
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
  if (key === "escape") {
    if (!els.menu.hidden) closeMenu();
    else if (state.panel) closePanel();
    else if (els.about.open) els.about.close();
    return;
  }
  if (key === "/" && !modifier && !typing) {
    event.preventDefault();
    els.address.focus();
    els.address.select();
  }
});

/* ------------------------------------------------------------------ */
/* Boot                                                                */
/* ------------------------------------------------------------------ */

state.real = readFlag(REAL_KEY, true);
applyMode();

const firstTab = createTab();
activateTab(firstTab);
renderRecent();
renderDownloadState();

/* The desktop launcher can pass an initial address as ?url=... . Read it
   once, navigate the first tab, then remove only that parameter so a
   normal reload starts on the HoMo page again. */
let initialTarget = "";
try {
  const launchParams = new URLSearchParams(window.location.search);
  initialTarget = launchParams.get("url") || "";
  if (initialTarget) {
    launchParams.delete("url");
    const cleanQuery = launchParams.toString();
    const cleanUrl = window.location.pathname
      + (cleanQuery ? "?" + cleanQuery : "")
      + window.location.hash;
    window.history.replaceState(null, "", cleanUrl);
  }
} catch (error) {
  initialTarget = "";
}
if (initialTarget) navigate(initialTarget, { tab: firstTab, push: true });
