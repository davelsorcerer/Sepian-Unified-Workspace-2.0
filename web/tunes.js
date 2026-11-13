/* HoMo Tunes — internet song search and playback.
   Search and extraction happen on the server. This page keeps the result
   list, the now-playing card and the native audio element in sync. */

"use strict";

const $ = (selector, root = document) => root.querySelector(selector);

const els = {
  searchForm: $("#search-form"),
  searchInput: $("#search-input"),
  results: $("#results"),
  resultsCount: $("#results-count"),
  emptyResults: $("#empty-results"),
  searchHint: $("#search-hint"),
  art: $("#art"),
  artFallback: $("#art-fallback"),
  nowSource: $("#now-source"),
  nowTitle: $("#now-title"),
  nowArtist: $("#now-artist"),
  nowAlbum: $("#now-album"),
  audio: $("#audio"),
  playerNote: $("#player-note"),
  recent: $("#recent"),
  recentEmpty: $("#recent-empty"),
  status: $("#status"),
  statusSource: $("#status-source"),
  toasts: $("#toasts"),
};

const state = {
  results: [],
  recent: [],
  current: null,
  loadToken: 0,
  booted: false,
  pending: [],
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

function formatDuration(value) {
  const seconds = Math.max(0, Number(value) || 0);
  if (!seconds) return "";
  const minutes = Math.floor(seconds / 60);
  const rest = Math.floor(seconds % 60);
  return `${minutes}:${String(rest).padStart(2, "0")}`;
}

function sourceLabel(track) {
  if (!track) return "";
  if (track.preview || track.source === "itunes") return "iTunes · preview";
  return "YouTube";
}

function setStatus(text, isError = false) {
  els.status.textContent = text || "";
  els.status.classList.toggle("error", !!isError);
}

function toast(text, isError = false) {
  const node = el("div", {
    class: "toast" + (isError ? " error" : ""),
    text: String(text || ""),
  });
  els.toasts.append(node);
  setTimeout(() => node.remove(), isError ? 8000 : 4500);
}

function postState() {
  if (window.parent === window) return;
  try {
    window.parent.postMessage({
      type: "homo-tunes-state",
      title: state.current ? state.current.title : "",
      artist: state.current ? state.current.artist : "",
      playing: !!state.current && !els.audio.paused,
      preview: !!(state.current && state.current.preview),
    }, location.origin);
  } catch (error) {
    /* Standalone windows have no parent listener. */
  }
}

async function api(path, options = {}) {
  const { query, ...rest } = options;
  const url = new URL(path, location.origin);
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null) url.searchParams.set(key, value);
    }
  }
  const opts = Object.assign({ credentials: "same-origin" }, rest);
  if (opts.body !== undefined && typeof opts.body !== "string") {
    opts.headers = Object.assign({}, opts.headers, {
      "Content-Type": "application/json",
    });
    opts.body = JSON.stringify(opts.body);
  }
  const response = await fetch(url, opts);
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

/* ------------------------------------------------------------------ */
/* Results                                                             */
/* ------------------------------------------------------------------ */

function resultNode(track, compact = false) {
  const node = el("button", {
    class: "result" + (compact ? " compact" : "")
      + (state.current && state.current.id === track.id ? " is-playing" : ""),
    type: "button",
    role: "listitem",
    title: `${track.title || "Untitled"}${track.artist ? " — " + track.artist : ""}`,
  });
  const art = el("img", {
    class: "result-art",
    src: track.thumbnail || "/static/tunes-mark.svg",
    alt: "",
    loading: "lazy",
  });
  art.addEventListener("error", () => {
    art.src = "/static/tunes-mark.svg";
  });
  const copy = el("span", { class: "result-copy" },
    el("span", { class: "result-title", text: track.title || "Untitled" }),
    el("span", {
      class: "result-meta",
      text: [track.artist, track.album].filter(Boolean).join(" · ")
        || "Unknown artist",
    }),
  );
  const side = el("span", { class: "result-side" },
    el("span", { class: "result-time", text: formatDuration(track.duration) }),
    el("span", {
      class: "source-badge" + (track.preview ? " preview" : ""),
      text: track.preview ? "Preview" : "YouTube",
    }),
  );
  node.append(art, copy, side);
  node.addEventListener("click", () => playTrack(track));
  return node;
}

function renderResults() {
  els.results.textContent = "";
  const rows = state.results;
  els.resultsCount.textContent = String(rows.length);
  els.resultsCount.hidden = !rows.length;
  els.emptyResults.hidden = !!rows.length;
  els.searchHint.hidden = !!rows.length;
  for (const track of rows) els.results.append(resultNode(track));
}

function remember(track) {
  if (!track || !track.id) return;
  state.recent = [track, ...state.recent.filter((item) => item.id !== track.id)]
    .slice(0, 10);
  renderRecent();
}

function renderRecent() {
  els.recent.textContent = "";
  els.recentEmpty.hidden = !!state.recent.length;
  for (const track of state.recent) {
    const row = el("button", {
      class: "recent-item",
      type: "button",
      role: "listitem",
      title: `${track.title || "Untitled"}${track.artist ? " — " + track.artist : ""}`,
    });
    row.append(
      el("span", { text: `${track.title || "Untitled"}${track.artist ? " · " + track.artist : ""}` }),
      el("span", { text: track.preview ? "preview" : formatDuration(track.duration) }),
    );
    row.addEventListener("click", () => playTrack(track));
    els.recent.append(row);
  }
}

/* ------------------------------------------------------------------ */
/* Playback                                                            */
/* ------------------------------------------------------------------ */

function showArt(track) {
  const src = track && track.thumbnail ? track.thumbnail : "";
  els.art.hidden = !src;
  els.artFallback.hidden = !!src;
  if (src) {
    els.art.src = src;
    els.art.alt = `Artwork for ${track.title || "track"}`;
  } else {
    els.art.removeAttribute("src");
    els.art.alt = "";
  }
}

function updateNow(track, result = {}) {
  const current = Object.assign({}, track, result);
  state.current = current;
  els.nowTitle.textContent = current.title || "Unknown track";
  els.nowArtist.textContent = current.artist || "Unknown artist";
  els.nowAlbum.textContent = current.album || "";
  els.nowSource.textContent = current.preview || current.source === "itunes"
    ? "iTunes preview" : "Now playing";
  els.playerNote.textContent = current.preview
    ? "iTunes provides a 30-second preview for this track. Search YouTube for full playback."
    : "Playing through HoMo Tunes. Adam's media requests always wait for your approval.";
  showArt(current);
  els.audio.hidden = false;
  els.statusSource.textContent = sourceLabel(current);
  document.title = `${current.title || "HoMo Tunes"} — HoMo Tunes`;
  postState();
  renderResults();
}

function tryPlay() {
  const attempt = els.audio.play();
  if (attempt && typeof attempt.catch === "function") {
    attempt.catch(() => setStatus("Loaded. Press play to start."));
  }
}

async function playTrack(track) {
  if (!track || !track.id) return;
  const token = ++state.loadToken;
  const name = track.title || "that track";
  setStatus(`Preparing ${name}…`);
  els.audio.pause();
  els.audio.removeAttribute("src");
  els.audio.load();
  updateNow(track);
  remember(track);
  try {
    const data = await api("/api/tunes/play", {
      method: "POST",
      body: { track },
    });
    if (token !== state.loadToken) return;
    const stream = String(data.stream_url || "");
    if (!stream) throw new Error("The track did not produce a stream.");
    updateNow(track, data);
    els.audio.src = stream;
    els.audio.load();
    setStatus(`Loading ${name}…`);
    tryPlay();
  } catch (error) {
    if (token !== state.loadToken) return;
    setStatus(error.message, true);
    toast(error.message, true);
  }
}

els.audio.addEventListener("play", () => {
  setStatus(`Playing ${state.current ? state.current.title : "track"}.`);
  postState();
});
els.audio.addEventListener("pause", () => {
  if (state.current && !els.audio.ended) {
    setStatus(`Paused ${state.current.title || "track"}.`);
  }
  postState();
});
els.audio.addEventListener("ended", () => {
  setStatus(`Finished ${state.current ? state.current.title : "track"}.`);
  postState();
});
els.audio.addEventListener("error", () => {
  if (!state.current || !els.audio.getAttribute("src")) return;
  const message = "HoMo Tunes could not play this track. Try another result.";
  setStatus(message, true);
  toast(message, true);
});

/* ------------------------------------------------------------------ */
/* Search and events                                                   */
/* ------------------------------------------------------------------ */

async function runSearch(raw) {
  const query = String(raw || "").trim();
  if (!query) {
    els.searchInput.focus();
    toast("Type a song or artist first.", true);
    return;
  }
  const button = els.searchForm.querySelector("button[type=submit]");
  button.disabled = true;
  setStatus(`Looking up ${query}…`);
  try {
    const data = await api("/api/tunes/search", {
      query: { q: query, limit: 10 },
    });
    state.results = Array.isArray(data.results) ? data.results : [];
    renderResults();
    if (state.results.length) {
      setStatus(`Found ${state.results.length} result${state.results.length === 1 ? "" : "s"} for “${query}”.`);
      els.results.querySelector(".result")?.focus();
    } else {
      setStatus(`No results for “${query}”.`, true);
    }
  } catch (error) {
    state.results = [];
    renderResults();
    setStatus(error.message, true);
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

els.searchForm.addEventListener("submit", (event) => {
  event.preventDefault();
  runSearch(els.searchInput.value);
});

els.art.addEventListener("error", () => {
  els.art.hidden = true;
  els.artFallback.hidden = false;
});

document.addEventListener("keydown", (event) => {
  const tag = String((event.target && event.target.tagName) || "").toUpperCase();
  if (["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(tag)) return;
  if (event.metaKey || event.ctrlKey || event.altKey) return;
  if (event.code === "Space" && state.current) {
    event.preventDefault();
    if (els.audio.paused) tryPlay();
    else els.audio.pause();
  }
});

window.addEventListener("message", (event) => {
  if (event.origin !== location.origin) return;
  const data = event.data || {};
  if (!state.booted) {
    state.pending.push(data);
    return;
  }
  if (data.type === "homo-tunes-open" && data.track) {
    playTrack(data.track);
  } else if (data.type === "homo-tunes-stop") {
    els.audio.pause();
  }
});

/* ------------------------------------------------------------------ */
/* Boot                                                                */
/* ------------------------------------------------------------------ */

async function boot() {
  renderResults();
  renderRecent();
  const params = new URLSearchParams(location.search);
  const query = params.get("q") || "";
  if (query) {
    els.searchInput.value = query;
    await runSearch(query);
  }
  state.booted = true;
  if (window.parent !== window) {
    try {
      window.parent.postMessage({ type: "homo-tunes-ready" }, location.origin);
    } catch (error) { /* no parent listener */ }
  }
  for (const data of state.pending.splice(0)) {
    if (data.type === "homo-tunes-open" && data.track) playTrack(data.track);
  }
  postState();
}

boot();
