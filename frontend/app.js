"use strict";

const RAG_LABEL = { green: "GREEN", amber: "AMBER", red: "RED", unknown: "No data" };
const RAG_COLOR = { green: "var(--green)", amber: "var(--amber)", red: "var(--red)", unknown: "var(--unknown)" };

const state = {
  stations: [],
  directions: [],
  direction: null,
  anchor: null, // { stationIndex, direction, atMs }
  prediction: null,
};

// ---- helpers ---------------------------------------------------------------
async function api(path, opts) {
  const res = await fetch(path, opts);
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch (e) {}
    throw new Error(msg);
  }
  return res.status === 204 ? null : res.json();
}

function fmtDuration(seconds) {
  seconds = Math.max(0, Math.round(seconds));
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  if (m === 0) return `${s}s`;
  if (s === 0) return `${m}m`;
  return `${m}m ${s}s`;
}

function fmtClock(seconds) {
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

function saveAnchor() {
  if (state.anchor) localStorage.setItem("sott.anchor", JSON.stringify(state.anchor));
  else localStorage.removeItem("sott.anchor");
}

// ---- initial load ----------------------------------------------------------
async function init() {
  const route = await api("/api/route");
  state.stations = route.stations;
  state.directions = route.directions;
  state.direction = route.directions[0].id;

  renderDirectionToggle();
  renderStationButtons();

  // Restore any in-progress journey (server keeps the last mark in memory;
  // localStorage keeps the wall-clock anchor across refreshes).
  try {
    const stored = JSON.parse(localStorage.getItem("sott.anchor") || "null");
    const srv = await api("/api/state");
    if (srv.last_mark) {
      state.direction = srv.last_mark.direction;
      state.anchor = {
        stationIndex: srv.last_mark.station_index,
        direction: srv.last_mark.direction,
        atMs: Date.now() - srv.last_mark.seconds_since * 1000,
      };
    } else if (stored) {
      state.anchor = stored;
      state.direction = stored.direction;
    }
  } catch (e) {}

  renderDirectionToggle();
  renderStationButtons();
  if (state.anchor) await refreshPrediction();

  await refreshMap();
  pollStatus();
  setInterval(pollStatus, 2500);
  setInterval(tick, 1000);
}

// ---- live status pill ------------------------------------------------------
async function pollStatus() {
  const pill = document.getElementById("live-pill");
  try {
    const s = await api("/api/status");
    const rag = s.rag || "unknown";
    pill.className = `pill pill-${rag}`;
    let text = `Link: ${RAG_LABEL[rag]}`;
    if (s.score !== null && s.score !== undefined) text += ` (${Math.round(s.score)})`;
    if (s.latest_latency_ms) text += ` · ${Math.round(s.latest_latency_ms)}ms`;
    pill.textContent = text;
  } catch (e) {
    pill.className = "pill pill-unknown";
    pill.textContent = "Link: unavailable";
  }
}

// ---- direction + station controls ------------------------------------------
function renderDirectionToggle() {
  const wrap = document.getElementById("direction-toggle");
  wrap.innerHTML = "";
  state.directions.forEach((d) => {
    const btn = document.createElement("button");
    btn.textContent = d.label;
    if (d.id === state.direction) btn.classList.add("active");
    btn.onclick = () => {
      state.direction = d.id;
      renderDirectionToggle();
      renderStationButtons();
    };
    wrap.appendChild(btn);
  });
}

function orderedStations() {
  const seq = state.stations.map((s) => s.index);
  if (state.direction === "to_beverley") seq.reverse();
  return seq;
}

function renderStationButtons() {
  const wrap = document.getElementById("station-buttons");
  wrap.innerHTML = "";
  const order = orderedStations();
  order.forEach((idx, pos) => {
    const st = state.stations[idx];
    const btn = document.createElement("button");
    btn.innerHTML = `<span class="seq">Stop ${pos + 1}</span>${st.name}`;
    if (state.anchor && state.anchor.stationIndex === idx && state.anchor.direction === state.direction) {
      btn.classList.add("current");
    }
    btn.onclick = () => markStation(idx);
    wrap.appendChild(btn);
  });
}

// ---- marking ---------------------------------------------------------------
async function markStation(stationIndex) {
  const status = document.getElementById("mark-status");
  status.className = "status";
  status.textContent = "Recording…";
  try {
    const res = await api("/api/mark", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ station_index: stationIndex, direction: state.direction }),
    });
    state.anchor = { stationIndex, direction: state.direction, atMs: Date.now() };
    saveAnchor();
    if (res.recorded_leg) {
      const r = res.recorded_leg;
      status.className = "status ok";
      status.textContent = `Recorded ${r.from} → ${r.to} (${fmtDuration(r.duration_seconds)}, run ${r.run_count}).`;
      await refreshMap();
    } else {
      status.className = "status ok";
      status.textContent = `Marked ${res.marked.name}. Timeline anchored here.`;
    }
    renderStationButtons();
    await refreshPrediction();
  } catch (e) {
    status.className = "status error";
    status.textContent = `Could not record: ${e.message}`;
  }
}

// ---- prediction / timeline -------------------------------------------------
async function refreshPrediction() {
  if (!state.anchor) return;
  const p = await api(
    `/api/predict?station_index=${state.anchor.stationIndex}&direction=${state.anchor.direction}`
  );
  state.prediction = p;
  document.getElementById("timeline-empty").classList.add("hidden");
  document.getElementById("timeline-wrap").classList.remove("hidden");

  const dirLabel = (state.directions.find((d) => d.id === p.direction) || {}).label || "";
  document.getElementById("anchor-label").textContent = `from ${p.from.name} · ${dirLabel}`;

  renderTimelineBar();
  renderStationTicks();
  renderUpcoming();
  renderTimelineNote();
  tick();
}

function renderTimelineBar() {
  const bar = document.getElementById("timeline-bar");
  const p = state.prediction;
  bar.innerHTML = "";
  const total = p.total_seconds || 1;
  p.bands.forEach((b) => {
    const seg = document.createElement("div");
    seg.className = `seg ${b.rag}`;
    seg.style.width = `${(b.duration_seconds / total) * 100}%`;
    seg.title = `${RAG_LABEL[b.rag]} · ${fmtDuration(b.duration_seconds)}`;
    bar.appendChild(seg);
  });
  const marker = document.createElement("div");
  marker.className = "now-marker";
  marker.id = "now-marker";
  bar.appendChild(marker);
}

function renderStationTicks() {
  const wrap = document.getElementById("timeline-stations");
  const p = state.prediction;
  wrap.innerHTML = "";
  const total = p.total_seconds || 1;
  p.stations.forEach((s) => {
    const tick = document.createElement("div");
    tick.className = "tick";
    tick.style.left = `${(s.at_seconds / total) * 100}%`;
    tick.textContent = s.name.replace("London King's Cross", "King's Cross");
    wrap.appendChild(tick);
  });
}

function renderUpcoming() {
  const wrap = document.getElementById("upcoming-list");
  const p = state.prediction;
  wrap.innerHTML = "";
  p.bands.forEach((b) => {
    const row = document.createElement("div");
    row.className = "upcoming-row";
    row.innerHTML =
      `<span class="dot ${b.rag}"></span>` +
      `<span>${RAG_LABEL[b.rag]} for ${fmtDuration(b.duration_seconds)}</span>` +
      `<span class="when">starts ${fmtClock(b.start_seconds)}</span>`;
    wrap.appendChild(row);
  });
}

function renderTimelineNote() {
  const note = document.getElementById("timeline-note");
  const p = state.prediction;
  if (p.legs_missing && p.legs_missing.length) {
    const names = p.legs_missing.map((l) => `${l.from}→${l.to}`).join(", ");
    note.textContent = `No data yet for: ${names}. Shown hatched — take a test run this direction to fill them in.`;
  } else {
    note.textContent = "Predicted from your recorded runs. Times are estimates and shift with each journey.";
  }
}

// Runs every second: advances the "now" marker and the live countdown.
function tick() {
  const p = state.prediction;
  if (!p || !state.anchor) return;
  const elapsed = (Date.now() - state.anchor.atMs) / 1000;
  const total = p.total_seconds || 1;
  const frac = Math.max(0, Math.min(1, elapsed / total));

  const marker = document.getElementById("now-marker");
  if (marker) marker.style.left = `${frac * 100}%`;

  const summary = document.getElementById("now-summary");
  if (elapsed >= total) {
    summary.innerHTML = `<span class="now-rag" style="background:var(--unknown)">Journey complete</span>` +
      `<span class="next-change">Tap a station to start the next leg.</span>`;
    return;
  }

  const cur = p.bands.find((b) => elapsed >= b.start_seconds && elapsed < b.end_seconds) || p.bands[0];
  const next = p.bands.find((b) => b.start_seconds > elapsed);
  let html =
    `<span class="now-rag" style="background:${RAG_COLOR[cur.rag]};color:#08101c">Now: ${RAG_LABEL[cur.rag]}</span>`;
  if (next) {
    html += `<span class="next-change">Changes to <strong>${RAG_LABEL[next.rag]}</strong> in ` +
      `<strong>${fmtDuration(next.start_seconds - elapsed)}</strong>, lasting ${fmtDuration(next.duration_seconds)}.</span>`;
  } else {
    html += `<span class="next-change">Stays ${RAG_LABEL[cur.rag]} for the rest (${fmtDuration(cur.end_seconds - elapsed)}).</span>`;
  }
  summary.innerHTML = html;
}

// ---- coverage map ----------------------------------------------------------
async function refreshMap() {
  const wrap = document.getElementById("map-list");
  const data = await api("/api/map");
  wrap.innerHTML = "";

  const learn = document.getElementById("learn-status");
  if (learn) {
    learn.textContent = data.total_runs
      ? `Learning: ${data.total_runs} run(s) across ${data.learned_legs} leg(s). It keeps improving every journey — recent trips count for the most.`
      : "Nothing learned yet. It starts learning the moment you tap two stations in a row.";
  }

  if (!data.legs.length) {
    wrap.innerHTML = `<div class="empty">No legs recorded yet. Tap stations along a journey to build the map.</div>`;
    return;
  }
  data.legs.forEach((leg) => {
    const row = document.createElement("div");
    row.className = "leg-row";
    const strip = leg.rag.map((r) => `<span class="${r}"></span>`).join("");
    row.innerHTML =
      `<div class="leg-name">${leg.from} → ${leg.to}<small>${leg.run_count} run(s)</small></div>` +
      `<div class="leg-strip">${strip}</div>` +
      `<div class="leg-meta">~${fmtDuration(leg.typical_duration)}</div>`;
    wrap.appendChild(row);
  });
}

async function resetMap() {
  if (!confirm("Clear all recorded coverage data? This cannot be undone.")) return;
  await api("/api/map/reset", { method: "POST" });
  await refreshMap();
}

document.getElementById("btn-reset-map").onclick = resetMap;
init();
