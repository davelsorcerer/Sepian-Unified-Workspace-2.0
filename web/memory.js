/* HoMo Memory Optimizer — read system headroom, release idle Sepian-owned
   memory, and show exactly what the last cleanup did. */

"use strict";

const $ = (selector) => document.querySelector(selector);
const els = {
  optimize: $("#optimize"),
  refresh: $("#refresh"),
  refreshState: $("#refresh-state"),
  actionStatus: $("#action-status"),
  advice: $("#advice"),
  ring: $("#ring"),
  availableGb: $("#available-gb"),
  health: $("#health"),
  healthText: $("#health-text"),
  gaugeNote: $("#gauge-label"),
  usedRam: $("#used-ram"),
  usedPercent: $("#used-percent"),
  cachedRam: $("#cached-ram"),
  swapUsed: $("#swap-used"),
  swapTotal: $("#swap-total"),
  processRam: $("#process-ram"),
  gpuMetric: $("#gpu-metric"),
  gpuRam: $("#gpu-ram"),
  gpuNote: $("#gpu-note"),
  imagePill: $("#image-pill"),
  imageModel: $("#image-model"),
  imageDetail: $("#image-detail"),
  cleanupSummary: $("#cleanup-summary"),
  cleanupTime: $("#cleanup-time"),
  actions: $("#actions"),
  processList: $("#process-list"),
  toast: $("#toast"),
};

const state = {
  busy: false,
  timer: 0,
  toastTimer: 0,
};

function finite(value) {
  return typeof value === "number" && Number.isFinite(value);
}

function gb(value, digits = 2) {
  return finite(value) ? value.toFixed(digits) : "—";
}

function ram(mb) {
  if (!finite(mb)) return "—";
  if (mb >= 1024) return `${gb(mb / 1024, mb >= 10240 ? 0 : 1)} GB`;
  return `${Math.round(mb)} MB`;
}

function setText(node, text) {
  if (node) node.textContent = text;
}

function toast(message) {
  if (!els.toast) return;
  els.toast.textContent = message;
  els.toast.hidden = false;
  clearTimeout(state.toastTimer);
  state.toastTimer = window.setTimeout(() => {
    els.toast.hidden = true;
  }, 7000);
}

function healthFor(memory) {
  const total = Number(memory && memory.total_gb);
  const available = Number(memory && memory.available_gb);
  if (!memory || !memory.available || !finite(total) || total <= 0) {
    return {
      key: "tight",
      label: "Memory unavailable",
      note: "The system memory readings could not be loaded.",
    };
  }
  const ratio = available / total;
  if (ratio < 0.10) {
    return {
      key: "critical",
      label: "Low memory",
      note: "Close a large unused app before the next local edit.",
    };
  }
  if (ratio < 0.18) {
    return {
      key: "tight",
      label: "Headroom is tight",
      note: "Optimizing now is worthwhile before a local image edit.",
    };
  }
  return {
    key: "ok",
    label: "Room to work",
    note: "There is headroom for Sepian's next image edit.",
  };
}

function applyHealth(memory) {
  const health = healthFor(memory);
  document.body.classList.remove("tone-ok", "tone-tight", "tone-critical");
  document.body.classList.add(`tone-${health.key}`);
  setText(els.healthText, health.label);
  if (els.gaugeNote) {
    if (memory && memory.available) {
      setText(els.gaugeNote, health.note);
    } else {
      setText(els.gaugeNote, "Memory readings are unavailable right now.");
    }
  }
}

function renderMemory(memory) {
  if (!memory || !memory.available) {
    setText(els.availableGb, "—");
    setText(els.usedRam, "—");
    setText(els.usedPercent, "unavailable");
    setText(els.cachedRam, "—");
    setText(els.swapUsed, "—");
    setText(els.swapTotal, "unavailable");
    setText(els.processRam, "—");
    if (els.ring) els.ring.style.setProperty("--used", "0");
    applyHealth(memory);
    return;
  }

  if (els.ring) els.ring.style.setProperty(
    "--used", String(Math.max(0, Math.min(100, memory.percent_used || 0))));
  setText(els.availableGb, gb(memory.available_gb, 1));
  setText(els.usedRam, `${gb(memory.used_gb, 1)} GB`);
  setText(els.usedPercent, `${gb(memory.percent_used, 1)}% of ${gb(memory.total_gb, 1)} GB`);
  setText(els.cachedRam, `${gb(memory.cached_gb, 1)} GB`);
  if (finite(memory.swap_total_gb) && memory.swap_total_gb > 0) {
    setText(els.swapUsed, `${gb(memory.swap_used_gb, 1)} GB`);
    setText(els.swapTotal, `of ${gb(memory.swap_total_gb, 1)} GB`);
  } else {
    setText(els.swapUsed, "None");
    setText(els.swapTotal, "no swap configured");
  }
  applyHealth(memory);
}

function renderProcess(processInfo) {
  setText(els.processRam,
    processInfo && finite(processInfo.rss_mb)
      ? ram(processInfo.rss_mb) : "—");
}

function renderGpu(gpus) {
  if (!els.gpuMetric) return;
  const gpu = Array.isArray(gpus) && gpus.length ? gpus[0] : null;
  if (!gpu) {
    els.gpuMetric.hidden = true;
    return;
  }
  els.gpuMetric.hidden = false;
  setText(els.gpuRam,
    `${gb(gpu.memory_used_gb, 1)} / ${gb(gpu.memory_total_gb, 1)} GB`);
  const util = finite(gpu.utilization_percent)
    ? `${Math.round(gpu.utilization_percent)}% util · ` : "";
  setText(els.gpuNote,
    `${util}${gb(gpu.memory_free_gb, 1)} GB free · ${gpu.name || "GPU"}`);
}

function setPill(text, tone) {
  if (!els.imagePill) return;
  els.imagePill.textContent = text;
  els.imagePill.classList.remove("ok", "warn", "bad");
  if (tone) els.imagePill.classList.add(tone);
}

function renderImageModel(image) {
  if (!image || !image.available) {
    setPill("Unavailable", "warn");
    setText(els.imageModel, "Local image backend is not loaded.");
    setText(els.imageDetail,
      (image && image.reason)
        || "Start the image plugin to let the optimizer release its model.");
    return;
  }
  if (image.error) {
    setPill("Needs attention", "bad");
    setText(els.imageModel, image.model || "Local image model");
    setText(els.imageDetail, image.error);
    return;
  }
  if (image.busy) {
    setPill("In use", "warn");
    setText(els.imageModel, image.model || "Local image model");
    setText(els.imageDetail,
      "An image job is running. Optimizing will not interrupt it.");
    return;
  }
  if (image.loaded) {
    setPill("Resident", "ok");
    setText(els.imageModel, image.model || "Local image model");
    const mode = image.mode === "edit" ? "image editing" : "image generation";
    const device = image.device ? ` on ${image.device.toUpperCase()}` : "";
    setText(els.imageDetail,
      `Loaded for ${mode}${device}. Releasing it frees RAM and GPU memory; `
      + "it reloads on the next request.");
    return;
  }
  setPill("Released", "ok");
  setText(els.imageModel, "No local image model is resident.");
  setText(els.imageDetail,
    "It loads automatically when a local generation or edit asks for it.");
}

function renderProcesses(processes) {
  if (!els.processList) return;
  els.processList.replaceChildren();
  const rows = Array.isArray(processes) ? processes : [];
  if (!rows.length) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 3;
    td.className = "empty-row";
    td.textContent = "Process readings are unavailable.";
    tr.appendChild(td);
    els.processList.appendChild(tr);
    return;
  }
  for (const row of rows) {
    const tr = document.createElement("tr");
    const nameCell = document.createElement("td");
    const name = document.createElement("span");
    name.className = "proc-name";
    name.textContent = row.name || "unknown";
    nameCell.appendChild(name);
    if (row.self) {
      const tag = document.createElement("span");
      tag.className = "self-tag";
      tag.textContent = "Sepian";
      nameCell.appendChild(tag);
    }
    const pidCell = document.createElement("td");
    pidCell.textContent = row.pid || "—";
    const ramCell = document.createElement("td");
    ramCell.className = "num";
    ramCell.textContent = ram(row.rss_mb);
    tr.append(nameCell, pidCell, ramCell);
    els.processList.appendChild(tr);
  }
}

function renderCleanup(result) {
  if (!result || !els.actions) return;
  setText(els.cleanupSummary, result.summary || "Cleanup finished.");
  if (els.cleanupTime) {
    els.cleanupTime.hidden = false;
    const seconds = finite(result.seconds) ? ` · ${result.seconds}s` : "";
    els.cleanupTime.textContent = `just now${seconds}`;
  }
  els.actions.replaceChildren();
  const actions = Array.isArray(result.actions) ? result.actions : [];
  if (!actions.length) {
    const empty = document.createElement("li");
    empty.className = "action-empty";
    empty.textContent = "No cleanup details were returned.";
    els.actions.appendChild(empty);
    return;
  }
  for (const action of actions) {
    const li = document.createElement("li");
    const dot = document.createElement("span");
    dot.className = "action-dot";
    if (action.ok === false) dot.classList.add("bad");
    else if (!action.changed) dot.classList.add("warn");
    const copy = document.createElement("div");
    const title = document.createElement("p");
    title.className = "action-title";
    title.textContent = action.label || "Memory action";
    const detail = document.createElement("p");
    detail.className = "action-detail";
    detail.textContent = action.detail || "";
    copy.append(title, detail);
    li.append(dot, copy);
    els.actions.appendChild(li);
  }
}

function renderSnapshot(data) {
  if (!data || !data.ok) return;
  renderMemory(data.memory);
  renderProcess(data.process);
  renderGpu(data.gpus);
  renderImageModel(data.image_model);
  renderProcesses(data.top_processes);
  if (data.advice && els.advice) {
    setText(els.advice, data.advice);
  }
}

function setRefreshState(text) {
  setText(els.refreshState, text);
}

function setActionStatus(text) {
  setText(els.actionStatus, text);
}

function setBusy(busy) {
  state.busy = busy;
  if (els.optimize) els.optimize.disabled = busy;
  if (els.refresh) els.refresh.disabled = busy;
}

async function readJson(response) {
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null;
  }
  if (!response.ok || !data || data.ok === false) {
    const detail = data && data.error ? data.error : `HTTP ${response.status}`;
    throw new Error(detail);
  }
  return data;
}

async function load({ quiet = false } = {}) {
  if (state.busy) return;
  try {
    const response = await fetch("/api/memory", {
      cache: "no-store",
      credentials: "same-origin",
      headers: { "Accept": "application/json" },
    });
    const data = await readJson(response);
    renderSnapshot(data);
    if (!quiet) {
      const at = new Date(data.at);
      setRefreshState(Number.isNaN(at.getTime())
        ? "Watching memory"
        : `Updated ${at.toLocaleTimeString([], {
            hour: "2-digit", minute: "2-digit", second: "2-digit",
          })}`);
    }
  } catch (error) {
    if (!quiet) {
      setRefreshState("Memory unavailable");
      toast(`Could not read memory: ${error.message}`);
    }
  }
}

async function optimize() {
  if (state.busy) return;
  setBusy(true);
  setActionStatus("Reclaiming idle memory…");
  if (els.optimize) els.optimize.setAttribute("aria-busy", "true");
  try {
    const response = await fetch("/api/memory", {
      method: "POST",
      cache: "no-store",
      credentials: "same-origin",
      headers: {
        "Accept": "application/json",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ action: "optimize", unload_models: true }),
    });
    const result = await readJson(response);
    renderSnapshot(result.after);
    renderCleanup(result);
    setActionStatus(result.summary || "Cleanup finished.");
    setRefreshState("Memory updated just now");
    const unloaded = (result.actions || []).find(
      (action) => action.id === "image_model" && action.changed);
    if (unloaded) {
      toast("Idle image model released. The next edit will reload it.");
    }
  } catch (error) {
    setActionStatus("Cleanup could not finish.");
    toast(`Memory cleanup failed: ${error.message}`);
  } finally {
    setBusy(false);
    if (els.optimize) els.optimize.removeAttribute("aria-busy");
  }
}

els.optimize?.addEventListener("click", optimize);
els.refresh?.addEventListener("click", () => {
  setRefreshState("Refreshing…");
  load();
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) load({ quiet: true });
});

load();
state.timer = window.setInterval(() => {
  if (!document.hidden) load({ quiet: true });
}, 12000);
