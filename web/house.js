/* Adam's house — floor plan, room pins and the walk between rooms.
 *
 * The server owns the truth (house.py); this module draws it and turns a
 * click into a move. Editing changes only the local layout until Save.
 */
(() => {
  "use strict";

  const $h = (sel, root = document) => root.querySelector(sel);
  const $$h = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function hEl(tag, attrs = {}, text) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (key === "dataset") Object.assign(node.dataset, value);
      else node.setAttribute(key, value);
    }
    if (text != null) node.textContent = text;
    return node;
  }

  const H = {
    snap: null,
    local: null,
    dirty: false,
    edit: false,
    linkFrom: null,
    suppressClick: false,
    pinKey: "",
    listKey: "",
    viewKey: "",
    stageRoom: "",
    walkKey: null,
    arrivedOn: 0,
    raf: 0,
    timer: 0,
    open: false,
  };

  const svgNS = "http://www.w3.org/2000/svg";

  function mapEl() { return $h("#house-map"); }

  function roomsById() {
    const map = new Map();
    for (const room of H.local ? H.local.rooms : []) map.set(room.id, room);
    return map;
  }

  /* The room behind Adam on the stage. While walking, face the destination
     (the same focus House.focus() gives the Tk view). */
  function stageRoomId() {
    const snap = H.snap;
    if (!snap) return "";
    if (snap.walk && Array.isArray(snap.walk.path) && snap.walk.path.length) {
      return snap.walk.path[snap.walk.path.length - 1];
    }
    return snap.room || "";
  }

  function applyStageRoom() {
    const img = $h("#face-room");
    if (!img) return;
    const roomId = stageRoomId();
    const room = roomsById().get(roomId);
    const previous = H.stageRoom;
    H.stageRoom = roomId;
    const src = room && room.image
      ? `/api/house/file?name=${encodeURIComponent(room.image)}` : "";
    if (!src) {
      img.hidden = true;
      img.removeAttribute("src");
      img.alt = "";
    } else {
      if (img.getAttribute("src") !== src) img.setAttribute("src", src);
      img.alt = `${room.name} behind Adam`;
      img.hidden = false;
    }
    if (previous && roomId && room && previous !== roomId) {
      document.dispatchEvent(new CustomEvent("sepian:roomchange", {
        detail: { from: previous, room: roomId, name: room.name },
      }));
    }
  }

  function slugify(value) {
    return String(value).toLowerCase().replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "").slice(0, 32) || "room";
  }

  /* ---------------------------------------------------------------- */
  /* loading                                                          */
  /* ---------------------------------------------------------------- */

  async function load(quiet = false) {
    try {
      const data = await api("/api/house", { quiet });
      H.snap = data.house;
      if (!H.dirty) {
        H.local = {
          rooms: H.snap.rooms.map((r) => ({
            id: r.id, name: r.name, short: r.short || r.name,
            x: r.x, y: r.y, image: r.image,
          })),
          links: H.snap.links.map((l) => l.slice()),
        };
      }
      render();
    } catch (e) {
      if (!quiet) toast(`House: ${e.message}`, true);
    }
  }

  /* ---------------------------------------------------------------- */
  /* drawing                                                          */
  /* ---------------------------------------------------------------- */

  function drawLinks() {
    const svg = $h("#house-links");
    const rooms = roomsById();
    const walk = H.snap && H.snap.walk;
    const hot = new Set();
    if (walk) {
      for (let i = 0; i < walk.path.length - 1; i += 1) {
        hot.add([walk.path[i], walk.path[i + 1]].sort().join("|"));
      }
    }
    const frag = document.createDocumentFragment();
    for (const [a, b] of (H.local ? H.local.links : [])) {
      const ra = rooms.get(a);
      const rb = rooms.get(b);
      if (!ra || !rb) continue;
      const line = document.createElementNS(svgNS, "line");
      line.setAttribute("x1", ra.x * 100);
      line.setAttribute("y1", ra.y * 100);
      line.setAttribute("x2", rb.x * 100);
      line.setAttribute("y2", rb.y * 100);
      if (hot.has([a, b].sort().join("|"))) line.setAttribute("class", "path");
      frag.append(line);
    }
    svg.textContent = "";
    svg.append(frag);
  }

  function drawPins() {
    const pins = $h("#house-pins");
    const rooms = H.local ? H.local.rooms : [];
    const key = rooms.map((r) => `${r.id}:${r.name}:${r.short || ""}`).join(",")
      + `|${H.edit}`;
    if (H.pinKey !== key) {
      H.pinKey = key;
      pins.textContent = "";
      for (const room of rooms) {
        const pin = hEl("button", {
          type: "button", class: "house-pin", dataset: { room: room.id },
        }, room.short || room.name);
        pin.style.left = `${room.x * 100}%`;
        pin.style.top = `${room.y * 100}%`;
        pin.setAttribute("aria-label", `Go to the ${room.name}`);
        pin.addEventListener("pointerdown", (ev) => onPinDown(ev, room.id));
        pin.addEventListener("click", (ev) => onPinClick(ev, room.id));
        pins.append(pin);
      }
    }
    const snap = H.snap;
    for (const pin of $$h(".house-pin", pins)) {
      const room = roomsById().get(pin.dataset.room);
      if (!room) continue;
      pin.style.left = `${room.x * 100}%`;
      pin.style.top = `${room.y * 100}%`;
      pin.classList.toggle("current", !!snap && !snap.walk && snap.room === room.id);
      pin.classList.toggle("linkfrom", H.linkFrom === room.id);
    }
  }

  function fillPictures() {
    const roomSel = $h("#house-pic-room");
    const fileSel = $h("#house-pic-file");
    if (!roomSel || !fileSel || !H.local) return;

    const key = H.local.rooms.map((r) => r.id).join(",");
    if (roomSel.dataset.key !== key) {
      roomSel.dataset.key = key;
      roomSel.textContent = "";
      for (const room of H.local.rooms) {
        roomSel.append(hEl("option", { value: room.id }, room.name));
      }
    }

    const images = (H.snap && H.snap.images) || [];
    const imageKey = images.map((img) => img.name).join("|");
    if (fileSel.dataset.key !== imageKey) {
      fileSel.dataset.key = imageKey;
      fileSel.textContent = "";
      fileSel.append(hEl("option", { value: "" }, "No picture"));
      for (const img of images) {
        fileSel.append(hEl("option", { value: img.name }, img.label || img.name));
      }
    }

    const room = roomsById().get(roomSel.value) || H.local.rooms[0];
    if (room) {
      roomSel.value = room.id;
      fileSel.value = room.image || "";
    }
  }

  function drawRooms() {
    const snap = H.snap;
    const list = $h("#house-rooms");
    const key = (H.local ? H.local.rooms.map((r) => r.id).join(",") : "")
      + `|${snap ? snap.room : ""}|${H.edit}`;
    if (H.listKey === key) return;
    H.listKey = key;
    list.textContent = "";
    for (const room of (H.local ? H.local.rooms : [])) {
      const current = snap && !snap.walk && snap.room === room.id;
      const button = hEl("button", {
        type: "button", dataset: { room: room.id },
      });
      button.setAttribute("aria-current", current ? "true" : "false");
      button.append(hEl("span", {}, room.name),
        hEl("span", { class: "go-hint" }, current ? "here" : "go"));
      button.addEventListener("click", () => { if (!H.edit) moveTo(room.id); });
      list.append(hEl("li", {}, button));
    }
  }

  function setView(roomId) {
    const room = roomsById().get(roomId);
    if (!room) return;
    const img = $h("#house-view-img");
    const empty = $h("#house-view-empty");
    const src = room.image
      ? `/api/house/file?name=${encodeURIComponent(room.image)}` : "";
    const key = `${room.id}|${src}`;
    if (H.viewKey !== key) {
      H.viewKey = key;
      if (src) {
        img.src = src;
        img.alt = room.name;
        img.hidden = false;
        empty.hidden = true;
      } else {
        img.hidden = true;
        img.removeAttribute("src");
        empty.hidden = false;
      }
      $h("#house-view-title").textContent = room.name;
      $h("#house-view-file").textContent = `house/rooms/${room.id}.jpg`;
    }
    $h("#house-view-caption").textContent = room.image
      ? `Picture: ${room.image}` : "No picture of this room yet";
  }

  function placeMe(x, y) {
    const me = $h("#house-me");
    me.hidden = false;
    me.style.left = `${x * 100}%`;
    me.style.top = `${y * 100}%`;
  }

  function pointAlong(path, t) {
    const rooms = roomsById();
    const pts = path.map((id) => rooms.get(id)).filter(Boolean);
    if (!pts.length) return { x: 0.5, y: 0.5 };
    if (pts.length === 1 || t <= 0) return { x: pts[0].x, y: pts[0].y };
    if (t >= 1) return { x: pts[pts.length - 1].x, y: pts[pts.length - 1].y };
    let total = 0;
    const legs = [];
    for (let i = 0; i < pts.length - 1; i += 1) {
      const d = Math.hypot(pts[i + 1].x - pts[i].x, pts[i + 1].y - pts[i].y);
      legs.push(d);
      total += d;
    }
    if (total === 0) return { x: pts[0].x, y: pts[0].y };
    let want = total * t;
    for (let i = 0; i < legs.length; i += 1) {
      if (want <= legs[i] || i === legs.length - 1) {
        const f = legs[i] ? Math.min(1, want / legs[i]) : 0;
        return {
          x: pts[i].x + (pts[i + 1].x - pts[i].x) * f,
          y: pts[i].y + (pts[i + 1].y - pts[i].y) * f,
        };
      }
      want -= legs[i];
    }
    return { x: pts[pts.length - 1].x, y: pts[pts.length - 1].y };
  }

  function render() {
    const snap = H.snap;
    if (!snap || !H.local) return;

    $h("#house-status").textContent = snap.walk
      ? `Walking: ${snap.walk.names.join(" → ")}`
      : `In the ${snap.room_name}.`;

    const plan = $h("#house-plan");
    if (snap.has_plan) {
      const src = `/api/house/file?name=${encodeURIComponent(snap.plan)}`;
      if (plan.getAttribute("src") !== src) plan.setAttribute("src", src);
      plan.hidden = false;
      $h("#house-empty").hidden = true;
    } else {
      plan.hidden = true;
      $h("#house-empty").hidden = false;
    }

    drawPins();
    drawLinks();
    drawRooms();
    fillPictures();
    setView(snap.walk ? snap.walk.path[0] : snap.room);
    applyStageRoom();

    if (!snap.walk) {
      const room = roomsById().get(snap.room);
      if (room) placeMe(room.x, room.y);
    }
    startFrame();
  }

  /* ---------------------------------------------------------------- */
  /* walking                                                          */
  /* ---------------------------------------------------------------- */

  function startFrame() {
    if (H.raf) cancelAnimationFrame(H.raf);
    H.raf = 0;
    if (H.snap && H.snap.walk) H.raf = requestAnimationFrame(frame);
  }

  function frame() {
    H.raf = 0;
    const snap = H.snap;
    if (!snap || !snap.walk) return;
    const walk = snap.walk;
    if (H.walkKey !== walk.started) {
      H.walkKey = walk.started;
      H.arrivedOn = 0;
    }
    const duration = Math.max(0.1, Number(walk.duration));
    const t = Math.min(1, Math.max(0, (Date.now() / 1000 - walk.started) / duration));
    const point = pointAlong(walk.path, t);
    placeMe(point.x, point.y);

    if (t >= 1) {
      if (!H.arrivedOn) {
        H.arrivedOn = Date.now();
        setTimeout(() => load(true), 120);
      }
      return;
    }
    H.raf = requestAnimationFrame(frame);
  }

  async function moveTo(roomId) {
    try {
      const res = await api("/api/house/move", { method: "POST", body: { room: roomId } });
      if (!res.ok) {
        toast(res.error || "Adam cannot go there.", true);
        return;
      }
      H.snap = null;
      await load(true);
    } catch (e) {
      toast(`House: ${e.message}`, true);
    }
  }

  /* ---------------------------------------------------------------- */
  /* editing                                                          */
  /* ---------------------------------------------------------------- */

  function onPinDown(ev, roomId) {
    if (!H.edit || ev.button !== 0) return;
    const room = roomsById().get(roomId);
    if (!room) return;
    const pin = ev.currentTarget;
    const box = mapEl().getBoundingClientRect();
    let moved = false;
    ev.preventDefault();
    try { pin.setPointerCapture(ev.pointerId); } catch (e) { /* ignore */ }

    const onMove = (event) => {
      const x = Math.min(1, Math.max(0, (event.clientX - box.left) / box.width));
      const y = Math.min(1, Math.max(0, (event.clientY - box.top) / box.height));
      if (Math.abs(x - room.x) > 0.002 || Math.abs(y - room.y) > 0.002) moved = true;
      room.x = Math.round(x * 10000) / 10000;
      room.y = Math.round(y * 10000) / 10000;
      pin.style.left = `${room.x * 100}%`;
      pin.style.top = `${room.y * 100}%`;
      H.dirty = true;
      drawLinks();
      if (!H.snap || !H.snap.walk) placeMe(room.x, room.y);
    };
    const onUp = () => {
      pin.removeEventListener("pointermove", onMove);
      pin.removeEventListener("pointerup", onUp);
      pin.removeEventListener("pointercancel", onUp);
      if (moved) H.suppressClick = true;
    };
    pin.addEventListener("pointermove", onMove);
    pin.addEventListener("pointerup", onUp);
    pin.addEventListener("pointercancel", onUp);
  }

  function toggleLink(a, b) {
    if (a === b) return;
    const links = H.local.links;
    const index = links.findIndex((l) => (
      (l[0] === a && l[1] === b) || (l[0] === b && l[1] === a)
    ));
    if (index >= 0) links.splice(index, 1);
    else links.push([a, b]);
  }

  function onPinClick(ev, roomId) {
    if (H.suppressClick) { H.suppressClick = false; return; }
    if (!H.edit) { moveTo(roomId); return; }
    if (ev.shiftKey) {
      const room = roomsById().get(roomId);
      if (!room) return;
      if (!window.confirm(`Remove the ${room.name}?`)) return;
      H.local.rooms = H.local.rooms.filter((r) => r.id !== roomId);
      H.local.links = H.local.links.filter((l) => l[0] !== roomId && l[1] !== roomId);
      H.dirty = true;
      H.pinKey = "";
      H.linkFrom = null;
      render();
      return;
    }
    if (!H.linkFrom) { H.linkFrom = roomId; render(); return; }
    if (H.linkFrom === roomId) { H.linkFrom = null; render(); return; }
    toggleLink(H.linkFrom, roomId);
    H.linkFrom = null;
    H.dirty = true;
    H.listKey = "";
    render();
  }

  function setEdit(on) {
    H.edit = on;
    H.linkFrom = null;
    H.pinKey = "";
    H.listKey = "";
    $h("#house-edit").setAttribute("aria-pressed", on ? "true" : "false");
    $h("#house-edit").textContent = on ? "Done editing" : "Edit layout";
    $h("#house-edit-hint").hidden = !on;
    $h("#house-edit-actions").hidden = !on;
    $h("#house-picture-tools").hidden = !on;
    mapEl().classList.toggle("editing", on);
    render();
  }

  async function saveLayout() {
    try {
      const rooms = H.local.rooms.map((r) => ({
        id: r.id, name: r.name, short: r.short || r.name,
        x: r.x, y: r.y, image: r.image || null,
      }));
      const res = await api("/api/house/layout", {
        method: "POST",
        body: { rooms, links: H.local.links },
      });
      if (!res.ok) {
        toast(res.error || "Could not save the layout.", true);
        return;
      }
      H.dirty = false;
      H.snap = res.house;
      H.pinKey = "";
      H.listKey = "";
      setEdit(false);
      load(true);
      toast("Layout saved.");
    } catch (e) {
      toast(`House: ${e.message}`, true);
    }
  }

  function addRoom() {
    const name = window.prompt("Name of the new room", "Room");
    if (!name) return;
    const base = slugify(name);
    let id = base;
    let n = 2;
    const taken = new Set(H.local.rooms.map((r) => r.id));
    while (taken.has(id)) { id = `${base}-${n}`; n += 1; }
    const roomName = name.trim().slice(0, 60);
    H.local.rooms.push({
      id, name: roomName, short: roomName.slice(0, 24),
      x: 0.5, y: 0.5, image: null,
    });
    H.dirty = true;
    H.pinKey = "";
    H.listKey = "";
    render();
  }

  /* ---------------------------------------------------------------- */
  /* open / close                                                     */
  /* ---------------------------------------------------------------- */

  function openHouse() {
    const dialog = $h("#dlg-house");
    if (!dialog) return;
    if (!dialog.open) dialog.showModal();
    H.open = true;
    load();
    if (H.timer) clearInterval(H.timer);
    H.timer = setInterval(() => { if (!H.edit) load(true); }, 1500);
  }

  function closeHouse() {
    const dialog = $h("#dlg-house");
    if (dialog && dialog.open) dialog.close();
  }

  function wire() {
    const dialog = $h("#dlg-house");
    if (!dialog) return;

    $h("#btn-house").addEventListener("click", () => {
      if (typeof closeMenus === "function") closeMenus();
      openHouse();
    });
    $h("#house-close").addEventListener("click", closeHouse);
    $h("#house-edit").addEventListener("click", () => setEdit(!H.edit));
    $h("#house-add").addEventListener("click", addRoom);
    $h("#house-save").addEventListener("click", saveLayout);
    $h("#house-revert").addEventListener("click", () => {
      H.dirty = false;
      H.pinKey = "";
      H.listKey = "";
      setEdit(false);
      load(true);
    });
    $h("#house-pic-room").addEventListener("change", fillPictures);
    $h("#house-pic-file").addEventListener("change", (ev) => {
      const room = roomsById().get($h("#house-pic-room").value);
      if (!room) return;
      room.image = ev.target.value || null;
      H.dirty = true;
      H.viewKey = "";
      render();
    });

    dialog.addEventListener("close", () => {
      H.open = false;
      if (H.timer) clearInterval(H.timer);
      H.timer = 0;
      if (H.raf) cancelAnimationFrame(H.raf);
      H.raf = 0;
    });

    const plan = $h("#house-plan");
    plan.addEventListener("load", () => {
      if (plan.naturalWidth && plan.naturalHeight) {
        mapEl().style.aspectRatio = `${plan.naturalWidth} / ${plan.naturalHeight}`;
      }
    });
  }

  wire();
  // Keep the stage current even when the House dialog is closed, so a move
  // Adam makes through chat also changes the picture behind him.
  setInterval(() => {
    if (!H.open && document.visibilityState === "visible") load(true);
  }, 2000);
  // Load once at boot so the stage gets the current room picture without
  // opening the House dialog first.
  load(true);
})();
