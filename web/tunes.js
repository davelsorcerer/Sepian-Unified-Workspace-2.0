/* HoMo Tunes — internet song search and playback.
   Search and extraction happen on the server. This page keeps the result
   list, the now-playing card and the native audio element in sync. */

"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const PlaylistLib = window.HoMoTunesPlaylists;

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
  playlistNew: $("#playlist-new"),
  playlistForm: $("#playlist-form"),
  playlistName: $("#playlist-name"),
  playlists: $("#playlists"),
  playlistsEmpty: $("#playlists-empty"),
  playlistDetail: $("#playlist-detail"),
  playlistDetailName: $("#playlist-detail-name"),
  playlistPlayAll: $("#playlist-play-all"),
  playlistDetailClose: $("#playlist-detail-close"),
  playlistTracks: $("#playlist-tracks"),
  playlistTracksEmpty: $("#playlist-tracks-empty"),
  playlistPicker: $("#playlist-picker"),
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
  playlists: [],
  openPlaylistId: "",
  pendingTrack: null,
  queue: [],
  queueIndex: -1,
  queueName: "",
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

function resultNode(track) {
  const row = el("div", { class: "result-row", role: "listitem" });
  const node = el("button", {
    class: "result"
      + (state.current && state.current.id === track.id ? " is-playing" : ""),
    type: "button",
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
  const addBtn = el("button", {
    class: "mini-btn result-add",
    type: "button",
    title: `Add ${track.title || "Untitled"} to playlist`,
    "aria-label": `Add ${track.title || "Untitled"} to playlist`,
    text: "+",
  });
  addBtn.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    openPickerFor(track, addBtn);
  });
  row.append(node, addBtn);
  return row;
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
/* Playlists                                                           */
/* ------------------------------------------------------------------ */

function loadPlaylists() {
  try {
    const raw = window.localStorage.getItem(PlaylistLib.STORAGE_KEY);
    state.playlists = raw ? PlaylistLib.sanitizePlaylists(JSON.parse(raw)) : [];
  } catch (error) {
    state.playlists = [];
  }
}

function savePlaylists() {
  try {
    window.localStorage.setItem(PlaylistLib.STORAGE_KEY, JSON.stringify(state.playlists));
  } catch (error) {
    toast("Playlists could not be saved in this browser.", true);
  }
}

function findOpenPlaylist() {
  return PlaylistLib.findPlaylist(state.playlists, state.openPlaylistId);
}

function queueLabel(current) {
  const base = sourceLabel(current);
  if (state.queue.length && state.queueIndex >= 0) {
    const name = state.queueName || "Playlist";
    return `${base} · ${name} ${state.queueIndex + 1}/${state.queue.length}`;
  }
  return base;
}

function closePicker() {
  els.playlistPicker.hidden = true;
  els.playlistPicker.textContent = "";
  state.pendingTrack = null;
}

function showPlaylistForm() {
  state.openPlaylistId = "";
  renderPlaylists();
  els.playlistForm.hidden = false;
  els.playlistNew.hidden = true;
  els.playlistName.value = "";
  els.playlistName.focus();
}

function openPickerFor(track, anchor) {
  const clean = PlaylistLib.sanitizeTrack(track);
  if (!clean) {
    toast("That song cannot be added to a playlist.", true);
    return;
  }
  els.playlistPicker.textContent = "";
  els.playlistPicker.append(el("div", { class: "picker-title", text: "Add to playlist" }));
  const key = PlaylistLib.trackKey(clean);
  for (const playlist of state.playlists) {
    const already = playlist.tracks.some((item) => PlaylistLib.trackKey(item) === key);
    const item = el("button", {
      type: "button",
      role: "menuitem",
      class: "picker-item" + (already ? " exists" : ""),
      text: (already ? "✓ " : "+ ") + playlist.name,
    });
    item.addEventListener("click", () => {
      const result = PlaylistLib.addTrack(state.playlists, playlist.id, clean);
      closePicker();
      if (!result.ok) {
        toast(result.error || "Could not add that song.", true);
        return;
      }
      savePlaylists();
      renderPlaylists();
      setStatus(`Added ${clean.title} to ${playlist.name}.`);
      toast(`Added to ${playlist.name}.`);
    });
    els.playlistPicker.append(item);
  }
  const fresh = el("button", {
    type: "button",
    role: "menuitem",
    class: "picker-item new",
    text: "New playlist…",
  });
  fresh.addEventListener("click", () => {
    closePicker();
    state.pendingTrack = clean;
    showPlaylistForm();
    setStatus("Type a playlist name, then press Create.");
  });
  els.playlistPicker.append(fresh);
  els.playlistPicker.hidden = false;
  const rect = anchor.getBoundingClientRect();
  const width = 220;
  const height = els.playlistPicker.offsetHeight || 120;
  const left = Math.max(8, Math.min(window.innerWidth - width - 8, rect.right - width));
  let top = rect.bottom + 6;
  if (top + height > window.innerHeight - 8) {
    top = Math.max(8, rect.top - height - 6);
  }
  els.playlistPicker.style.left = `${Math.max(8, left)}px`;
  els.playlistPicker.style.top = `${top}px`;
}

function renderPlaylistDetail(playlist) {
  els.playlistDetailName.textContent = playlist.name;
  els.playlistTracks.textContent = "";
  els.playlistTracksEmpty.hidden = playlist.tracks.length > 0;
  els.playlistPlayAll.disabled = !playlist.tracks.length;
  playlist.tracks.forEach((track, index) => {
    const row = el("div", {
      class: "playlist-track"
        + (state.current && state.current.id === track.id ? " is-playing" : ""),
      role: "listitem",
    });
    const play = el("button", {
      class: "playlist-track-play",
      type: "button",
      title: `Play ${track.title || "Untitled"}`,
    },
      el("span", { class: "playlist-track-title", text: track.title || "Untitled" }),
      el("span", {
        class: "playlist-track-meta",
        text: [track.artist, track.preview ? "preview" : formatDuration(track.duration)]
          .filter(Boolean).join(" · ") || "Unknown artist",
      }),
    );
    play.addEventListener("click", () => playPlaylist(playlist, index));
    const remove = el("button", {
      class: "mini-btn danger",
      type: "button",
      "aria-label": `Remove ${track.title || "Untitled"} from ${playlist.name}`,
      text: "Remove",
    });
    remove.addEventListener("click", () => {
      const result = PlaylistLib.removeTrack(
        state.playlists, playlist.id, PlaylistLib.trackKey(track));
      if (!result.ok) {
        toast(result.error || "Could not remove that song.", true);
        return;
      }
      savePlaylists();
      renderPlaylists();
      setStatus(`Removed ${track.title || "song"} from ${playlist.name}.`);
    });
    row.append(play, remove);
    els.playlistTracks.append(row);
  });
}

function renderPlaylists() {
  const open = findOpenPlaylist();
  if (!open) state.openPlaylistId = "";
  els.playlists.textContent = "";
  const listVisible = !open;
  els.playlists.hidden = !listVisible;
  els.playlistNew.hidden = !listVisible || !els.playlistForm.hidden;
  els.playlistsEmpty.hidden = !listVisible || state.playlists.length > 0;
  els.playlistDetail.hidden = listVisible;
  if (!listVisible) {
    els.playlistForm.hidden = true;
    renderPlaylistDetail(open);
    return;
  }
  for (const playlist of state.playlists) {
    const row = el("div", { class: "playlist-row", role: "listitem" });
    const openBtn = el("button", {
      class: "playlist-open",
      type: "button",
      title: `Open ${playlist.name}`,
    },
      el("span", { class: "playlist-name", text: playlist.name }),
      el("span", {
        class: "playlist-count",
        text: `${playlist.tracks.length} song${playlist.tracks.length === 1 ? "" : "s"}`,
      }),
    );
    openBtn.addEventListener("click", () => {
      closePicker();
      state.openPlaylistId = playlist.id;
      renderPlaylists();
    });
    const playBtn = el("button", {
      class: "mini-btn",
      type: "button",
      title: `Play ${playlist.name}`,
      "aria-label": `Play ${playlist.name}`,
      text: "Play",
    });
    playBtn.addEventListener("click", () => playPlaylist(playlist));
    const delBtn = el("button", {
      class: "mini-btn danger",
      type: "button",
      title: `Delete ${playlist.name}`,
      "aria-label": `Delete ${playlist.name}`,
      text: "Delete",
    });
    delBtn.addEventListener("click", () => deletePlaylist(playlist));
    row.append(openBtn, playBtn, delBtn);
    els.playlists.append(row);
  }
}

function deletePlaylist(playlist) {
  if (!playlist) return;
  if (typeof window.confirm === "function"
      && !window.confirm(`Delete the playlist “${playlist.name}”?`)) return;
  state.playlists = PlaylistLib.deletePlaylist(state.playlists, playlist.id);
  if (state.openPlaylistId === playlist.id) state.openPlaylistId = "";
  savePlaylists();
  renderPlaylists();
  setStatus(`Deleted playlist ${playlist.name}.`);
}

function playPlaylist(playlist, startIndex = 0) {
  if (!playlist || !playlist.tracks.length) {
    toast("Add songs to this playlist first.", true);
    return;
  }
  const index = Math.max(0, Math.min(playlist.tracks.length - 1, startIndex));
  state.queue = playlist.tracks.slice();
  state.queueIndex = index;
  state.queueName = playlist.name;
  playTrack(state.queue[index], { keepQueue: true });
}

/* Adam makes a playlist after the owner approves it in Sepian. The playlist
   is created here, or topped up if one with the same name already exists. */
function applyPlaylistMessage(payload) {
  const name = PlaylistLib.cleanName(payload && payload.name);
  if (!name) return;
  const rawTracks = payload && Array.isArray(payload.tracks) ? payload.tracks : [];
  const lower = name.toLowerCase();
  let playlist = state.playlists.find((item) =>
    item && String(item.name || "").toLowerCase() === lower);
  if (!playlist) {
    const created = PlaylistLib.createPlaylist(state.playlists, name);
    if (!created.ok) {
      setStatus(created.error || "Could not make that playlist.", true);
      toast(created.error || "Could not make that playlist.", true);
      return;
    }
    state.playlists = created.playlists;
    playlist = created.playlist;
  }
  let added = 0;
  let skipped = 0;
  for (const raw of rawTracks) {
    const result = PlaylistLib.addTrack(state.playlists, playlist.id, raw);
    if (result.ok) added += 1;
    else skipped += 1;
  }
  state.openPlaylistId = playlist.id;
  savePlaylists();
  renderPlaylists();
  const summary = `Adam made playlist “${playlist.name}” with ${added} song${added === 1 ? "" : "s"}`
    + (skipped ? ` (${skipped} skipped)` : "") + ".";
  setStatus(summary);
  toast(summary);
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
  els.statusSource.textContent = queueLabel(current);
  document.title = `${current.title || "HoMo Tunes"} — HoMo Tunes`;
  postState();
  renderResults();
  renderPlaylists();
}

function tryPlay() {
  const attempt = els.audio.play();
  if (attempt && typeof attempt.catch === "function") {
    attempt.catch(() => setStatus("Loaded. Press play to start."));
  }
}

async function playTrack(track, options = {}) {
  if (!track || !track.id) return;
  if (!options.keepQueue) {
    state.queue = [];
    state.queueIndex = -1;
    state.queueName = "";
  }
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
  const finished = state.current ? state.current.title : "track";
  if (state.queue.length && state.queueIndex >= 0
      && state.queueIndex + 1 < state.queue.length) {
    state.queueIndex += 1;
    const next = state.queue[state.queueIndex];
    setStatus(`Finished ${finished}. Next: ${next.title || "song"}.`);
    playTrack(next, { keepQueue: true });
    return;
  }
  state.queue = [];
  state.queueIndex = -1;
  state.queueName = "";
  setStatus(`Finished ${finished}.`);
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

els.playlistNew.addEventListener("click", () => {
  state.pendingTrack = null;
  showPlaylistForm();
});

els.playlistForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const pending = state.pendingTrack;
  const result = PlaylistLib.createPlaylist(state.playlists, els.playlistName.value);
  if (!result.ok) {
    toast(result.error || "Could not make that playlist.", true);
    els.playlistName.focus();
    return;
  }
  state.playlists = result.playlists;
  const playlist = result.playlist;
  if (pending) {
    const added = PlaylistLib.addTrack(state.playlists, playlist.id, pending);
    if (!added.ok) toast(added.error || "Could not add that song.", true);
  }
  state.pendingTrack = null;
  els.playlistForm.hidden = true;
  els.playlistName.value = "";
  els.playlistNew.hidden = false;
  state.openPlaylistId = playlist.id;
  savePlaylists();
  renderPlaylists();
  if (pending) {
    setStatus(`Added ${pending.title || "song"} to ${playlist.name}.`);
    toast(`Added to ${playlist.name}.`);
  } else {
    setStatus(`Created playlist ${playlist.name}.`);
  }
});

els.playlistPlayAll.addEventListener("click", () => playPlaylist(findOpenPlaylist(), 0));

els.playlistDetailClose.addEventListener("click", () => {
  state.openPlaylistId = "";
  renderPlaylists();
});

document.addEventListener("click", (event) => {
  if (els.playlistPicker.hidden) return;
  if (els.playlistPicker.contains(event.target)) return;
  closePicker();
});
document.addEventListener("scroll", () => {
  if (!els.playlistPicker.hidden) closePicker();
}, true);
window.addEventListener("resize", () => {
  if (!els.playlistPicker.hidden) closePicker();
});

els.art.addEventListener("error", () => {
  els.art.hidden = true;
  els.artFallback.hidden = false;
});

document.addEventListener("keydown", (event) => {
  const tag = String((event.target && event.target.tagName) || "").toUpperCase();
  if (["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(tag)) return;
  if (event.metaKey || event.ctrlKey || event.altKey) return;
  if (event.key === "Escape" && !els.playlistPicker.hidden) {
    closePicker();
    return;
  }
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
  } else if (data.type === "homo-tunes-playlist" && data.playlist) {
    applyPlaylistMessage(data.playlist);
  } else if (data.type === "homo-tunes-stop") {
    els.audio.pause();
  }
});

/* ------------------------------------------------------------------ */
/* Boot                                                                */
/* ------------------------------------------------------------------ */

async function boot() {
  loadPlaylists();
  renderResults();
  renderRecent();
  renderPlaylists();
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
    else if (data.type === "homo-tunes-playlist" && data.playlist) {
      applyPlaylistMessage(data.playlist);
    }
  }
  postState();
}

boot();
