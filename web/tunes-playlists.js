/* HoMo Tunes — playlist data helpers.
   Pure functions with no DOM access, so the page and Node tests share them. */

(function (root, factory) {
  const api = factory();
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root) root.HoMoTunesPlaylists = api;
})(typeof window !== "undefined" ? window : null, function () {
  "use strict";

  const STORAGE_KEY = "homo-tunes-playlists-v1";
  const MAX_NAME = 60;
  const MAX_TRACKS = 200;

  function text(value, limit) {
    const out = String(value == null ? "" : value).trim();
    return limit ? out.slice(0, limit) : out;
  }

  function seconds(value) {
    const number = Number(value);
    if (!Number.isFinite(number) || number <= 0) return 0;
    return Math.min(86400, Math.floor(number));
  }

  function sanitizeTrack(raw) {
    if (!raw || typeof raw !== "object") return null;
    const id = text(raw.id, 80);
    if (!id) return null;
    const source = text(raw.source, 20).toLowerCase() === "itunes" ? "itunes" : "youtube";
    const preview = source === "itunes" || !!raw.preview;
    const track = {
      id: id,
      source: source,
      title: text(raw.title, 240) || "Untitled",
      artist: text(raw.artist, 240) || "Unknown artist",
      album: text(raw.album, 240),
      duration: seconds(raw.duration),
      thumbnail: text(raw.thumbnail, 500),
      webpage_url: text(raw.webpage_url, 500),
      preview: preview,
    };
    if (source === "itunes") {
      track.preview_url = text(raw.preview_url, 1000);
    }
    return track;
  }

  function trackKey(track) {
    if (!track || !track.id) return "";
    const source = String(track.source || "youtube").toLowerCase() === "itunes"
      ? "itunes" : "youtube";
    return source + ":" + String(track.id);
  }

  function makeId(now) {
    const stamp = (now || Date.now()).toString(36);
    const salt = Math.random().toString(36).slice(2, 7);
    return "pl_" + stamp + salt;
  }

  function cleanName(name) {
    return text(name, MAX_NAME);
  }

  function findPlaylist(playlists, id) {
    if (!Array.isArray(playlists)) return null;
    for (const playlist of playlists) {
      if (playlist && playlist.id === id) return playlist;
    }
    return null;
  }

  function createPlaylist(playlists, name, now) {
    if (!Array.isArray(playlists)) playlists = [];
    const clean = cleanName(name);
    if (!clean) {
      return { ok: false, playlists: playlists, error: "Type a playlist name first." };
    }
    const lower = clean.toLowerCase();
    if (playlists.some((item) => item && String(item.name).toLowerCase() === lower)) {
      return {
        ok: false,
        playlists: playlists,
        error: `A playlist named “${clean}” already exists.`,
      };
    }
    const playlist = {
      id: makeId(now),
      name: clean,
      tracks: [],
      created: Number(now) || Date.now(),
    };
    return { ok: true, playlists: playlists.concat([playlist]), playlist: playlist };
  }

  function deletePlaylist(playlists, id) {
    if (!Array.isArray(playlists)) return [];
    return playlists.filter((item) => item && item.id !== id);
  }

  function addTrack(playlists, id, rawTrack) {
    if (!Array.isArray(playlists)) playlists = [];
    const track = sanitizeTrack(rawTrack);
    if (!track) {
      return { ok: false, playlists: playlists, error: "That song cannot be added." };
    }
    const playlist = findPlaylist(playlists, id);
    if (!playlist) {
      return { ok: false, playlists: playlists, error: "That playlist no longer exists." };
    }
    const key = trackKey(track);
    if (playlist.tracks.some((item) => trackKey(item) === key)) {
      return {
        ok: false,
        playlists: playlists,
        playlist: playlist,
        error: `“${track.title}” is already in ${playlist.name}.`,
      };
    }
    if (playlist.tracks.length >= MAX_TRACKS) {
      return {
        ok: false,
        playlists: playlists,
        playlist: playlist,
        error: `${playlist.name} is full (${MAX_TRACKS} songs).`,
      };
    }
    playlist.tracks.push(track);
    return { ok: true, playlists: playlists, playlist: playlist, track: track };
  }

  function removeTrack(playlists, id, key) {
    if (!Array.isArray(playlists)) return { ok: false, playlists: [] };
    const playlist = findPlaylist(playlists, id);
    if (!playlist) {
      return { ok: false, playlists: playlists, error: "That playlist no longer exists." };
    }
    const before = playlist.tracks.length;
    playlist.tracks = playlist.tracks.filter((item) => trackKey(item) !== key);
    if (playlist.tracks.length === before) {
      return {
        ok: false,
        playlists: playlists,
        playlist: playlist,
        error: "That song is not in this playlist.",
      };
    }
    return { ok: true, playlists: playlists, playlist: playlist };
  }

  function sanitizePlaylists(raw) {
    const out = [];
    const seen = new Set();
    if (!Array.isArray(raw)) return out;
    for (const item of raw) {
      if (!item || typeof item !== "object") continue;
      const name = cleanName(item.name);
      if (!name) continue;
      let id = text(item.id, 64);
      if (!id || seen.has(id)) id = makeId();
      if (seen.has(id)) continue;
      seen.add(id);
      const tracks = [];
      const keys = new Set();
      for (const rawTrack of Array.isArray(item.tracks) ? item.tracks : []) {
        const track = sanitizeTrack(rawTrack);
        if (!track) continue;
        const key = trackKey(track);
        if (keys.has(key)) continue;
        keys.add(key);
        tracks.push(track);
        if (tracks.length >= MAX_TRACKS) break;
      }
      out.push({
        id: id,
        name: name,
        tracks: tracks,
        created: Number(item.created) || 0,
      });
    }
    return out;
  }

  return {
    STORAGE_KEY: STORAGE_KEY,
    MAX_NAME: MAX_NAME,
    MAX_TRACKS: MAX_TRACKS,
    cleanName: cleanName,
    sanitizeTrack: sanitizeTrack,
    sanitizePlaylists: sanitizePlaylists,
    trackKey: trackKey,
    makeId: makeId,
    findPlaylist: findPlaylist,
    createPlaylist: createPlaylist,
    deletePlaylist: deletePlaylist,
    addTrack: addTrack,
    removeTrack: removeTrack,
  };
});
