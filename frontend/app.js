"use strict";

const RAG_LABEL = { green: "GREEN", amber: "AMBER", red: "RED", unknown: "No data" };
const RAG_COLOR = { green: "var(--green)", amber: "var(--amber)", red: "var(--red)", unknown: "var(--unknown)" };

const state = {
  stations: [],
  directions: [],
  direction: null,
  services: [],
  serviceId: "auto",
  timeline: null,
  fetchedAt: 0, // Date.now() when the timeline was fetched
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
  if (s === 0) return `${m} min`;
  return `${m} min ${s}s`;
}

function elapsedSinceFetch() {
  return (Date.now() - state.fetchedAt) / 1000;
}

// ---- initial load ----------------------------------------------------------
async function init() {
  const [route, tt] = await Promise.all([api("/api/route"), api("/api/timetable")]);
  state.stations = route.stations;
  state.directions = route.directions;
  state.services = tt.services;
  state.direction = route.directions[0].id;

  renderDirectionToggle();
  renderServiceSelect();
  renderStationButtons();

  await refreshTimeline();
  await refreshMap();

  pollStatus();
  setInterval(pollStatus, 2500);
  setInterval(refreshTimeline, 12000); // re-sync with the clock/timetable
  setInterval(tick, 1000); // smooth countdowns between refreshes
}

// ---- live status pill ------------------------------------------------------
async function pollStatus() {
  const pill = document.getElementById("live-pill");
  try {
    const s = await api("/api/status");
    const rag = s.rag || "unknown";
    pill.className = `pill pill-${rag}`;
    let text = `Link now: ${RAG_LABEL[rag]}`;
    if (s.latest_latency_ms) text += ` · ${Math.round(s.latest_latency_ms)}ms`;
    pill.textContent = text;
  } catch (e) {
    pill.className = "pill pill-unknown";
    pill.textContent = "Link: unavailable";
  }
}

// ---- controls --------------------------------------------------------------
function renderDirectionToggle() {
  const wrap = document.getElementById("direction-toggle");
  wrap.innerHTML = "";
  state.directions.forEach((d) => {
    const btn = document.createElement("button");
    btn.textContent = d.label;
    if (d.id === state.direction) btn.classList.add("active");
    btn.onclick = () => {
      state.direction = d.id;
      state.serviceId = "auto";
      renderDirectionToggle();
      renderServiceSelect();
      renderStationButtons();
      refreshTimeline();
    };
    wrap.appendChild(btn);
  });
}

function renderServiceSelect() {
  const sel = document.getElementById("service-select");
  sel.innerHTML = "";
  const auto = document.createElement("option");
  auto.value = "auto";
  auto.textContent = "Auto — detect from the time";
  sel.appendChild(auto);
  state.services
    .filter((s) => s.direction === state.direction)
    .forEach((s) => {
      const opt = document.createElement("option");
      opt.value = s.id;
      opt.textContent = s.label;
      sel.appendChild(opt);
    });
  sel.value = state.serviceId;
  sel.onchange = () => {
    state.serviceId = sel.value;
    refreshTimeline();
  };
}

function orderedStations() {
  const seq = state.stations.map((s) => s.index);
  if (state.direction === "to_beverley") seq.reverse();
  return seq;
}

function renderStationButtons() {
  const wrap = document.getElementById("station-buttons");
  wrap.innerHTML = "";
  orderedStations().forEach((idx, pos) => {
    const st = state.stations[idx];
    const btn = document.createElement("button");
    btn.innerHTML = `<span class="seq">Stop ${pos + 1}</span>${st.name}`;
    btn.onclick = () => markStation(idx);
    wrap.appendChild(btn);
  });
}

async function markStation(stationIndex) {
  const status = document.getElementById("mark-status");
  status.className = "status";
  status.textContent = "Updating…";
  try {
    const res = await api("/api/mark", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ station_index: stationIndex, direction: state.direction }),
    });
    let msg = `Set position to ${res.marked.name}.`;
    if (res.delay_seconds !== null && res.delay_seconds !== undefined) {
      msg += ` ${describeDelay(res.delay_seconds)}.`;
    }
    if (res.recorded_leg) {
      const r = res.recorded_leg;
      msg += ` Learned ${r.from} → ${r.to}.`;
      await refreshMap();
    }
    status.className = "status ok";
    status.textContent = msg;
    await refreshTimeline();
  } catch (e) {
    status.className = "status error";
    status.textContent = `Could not update: ${e.message}`;
  }
}

function describeDelay(seconds) {
  const m = Math.round(Math.abs(seconds) / 60);
  if (m < 1) return "Running on time";
  return seconds > 0 ? `Running ${m} min late` : `Running ${m} min early`;
}

// ---- timeline --------------------------------------------------------------
async function refreshTimeline() {
  const q = state.serviceId && state.serviceId !== "auto" ? `&service_id=${state.serviceId}` : "";
  try {
    const tl = await api(`/api/timeline?direction=${state.direction}${q}`);
    state.timeline = tl;
    state.fetchedAt = Date.now();
    renderTimeline();
  } catch (e) {
    document.getElementById("position-card").innerHTML =
      `<div class="pos-idle">Couldn't load the timeline: ${e.message}</div>`;
  }
}

function renderTimeline() {
  const tl = state.timeline;
  const card = document.getElementById("position-card");
  const wrap = document.getElementById("timeline-wrap");

  if (!tl || tl.phase === "idle") {
    card.innerHTML = `<div class="pos-idle">Pick your direction to see the coverage ahead. ` +
      `If this direction has no timetable yet, tap a station to start.</div>`;
    wrap.classList.add("hidden");
    return;
  }
  if (tl.phase === "after") {
    const label = tl.service ? ` (${tl.service.label})` : "";
    card.innerHTML = `<div class="pos-idle">That service${label} has finished for today. ` +
      `Pick another train above, or the other direction.</div>`;
    wrap.classList.add("hidden");
    return;
  }

  // Position card
  const pos = tl.position;
  let head = "";
  if (tl.phase === "before") {
    head = `<div class="pos-line">Not departed yet — <strong>${pos.from.name}</strong> ` +
      `leaves in <strong>${fmtDuration(pos.seconds_to_departure)}</strong>.</div>`;
  } else {
    head = `<div class="pos-line">Between <strong>${pos.from.name}</strong> and ` +
      `<strong>${pos.to.name}</strong> — arriving ${pos.to.name} in ` +
      `<strong id="eta-next">${fmtDuration(tl.stations[0].at_seconds)}</strong>` +
      (tl.stations[0].eta_clock ? ` (${tl.stations[0].eta_clock})` : "") + `.</div>`;
  }
  const svc = tl.service ? `<div class="pos-sub">On the ${tl.service.label}. ${describeDelay(tl.delay_seconds || 0)}.</div>` : "";
  card.innerHTML = head + svc;

  // Timeline bar + ticks
  wrap.classList.remove("hidden");
  const total = tl.total_seconds || 1;
  const bar = document.getElementById("timeline-bar");
  bar.innerHTML = "";
  tl.bands.forEach((b) => {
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

  const ticks = document.getElementById("timeline-stations");
  ticks.innerHTML = "";
  tl.stations.forEach((s) => {
    const tick = document.createElement("div");
    tick.className = "tick";
    tick.style.left = `${(s.at_seconds / total) * 100}%`;
    const name = s.name.replace("London King's Cross", "King's Cross");
    tick.innerHTML = `${name}${s.eta_clock ? `<br><span class="tick-eta">${s.eta_clock}</span>` : ""}`;
    ticks.appendChild(tick);
  });

  // Upcoming list
  const list = document.getElementById("upcoming-list");
  list.innerHTML = "";
  tl.bands.forEach((b) => {
    const row = document.createElement("div");
    row.className = "upcoming-row";
    row.innerHTML =
      `<span class="dot ${b.rag}"></span>` +
      `<span>${RAG_LABEL[b.rag]} for ${fmtDuration(b.duration_seconds)}</span>` +
      `<span class="when">in ${fmtDuration(b.start_seconds)}</span>`;
    list.appendChild(row);
  });

  // Note about missing legs
  const note = document.getElementById("timeline-note");
  if (tl.legs_missing && tl.legs_missing.length) {
    const names = tl.legs_missing.map((l) => `${l.from}→${l.to}`).join(", ");
    note.textContent = `No coverage data yet for: ${names} (shown hatched). Ride the route and it fills in.`;
  } else {
    note.textContent = "Predicted from your recorded runs; it sharpens every journey.";
  }

  tick();
}

// Runs every second: advances the "now" marker and countdowns between refreshes.
function tick() {
  const tl = state.timeline;
  if (!tl || !tl.bands || !tl.bands.length || (tl.phase !== "running" && tl.phase !== "before")) return;
  const elapsed = elapsedSinceFetch();
  const total = tl.total_seconds || 1;
  const frac = Math.max(0, Math.min(1, elapsed / total));

  const marker = document.getElementById("now-marker");
  if (marker) marker.style.left = `${frac * 100}%`;

  const summary = document.getElementById("now-summary");
  if (!summary) return;
  if (elapsed >= total) {
    summary.innerHTML = `<span class="now-rag" style="background:var(--unknown)">Arrived</span>`;
    return;
  }
  const cur = tl.bands.find((b) => elapsed >= b.start_seconds && elapsed < b.end_seconds) || tl.bands[0];
  const next = tl.bands.find((b) => b.start_seconds > elapsed);
  let html = `<span class="now-rag" style="background:${RAG_COLOR[cur.rag]};color:#08101c">Now: ${RAG_LABEL[cur.rag]}</span>`;
  if (next) {
    html += `<span class="next-change">Changes to <strong>${RAG_LABEL[next.rag]}</strong> in ` +
      `<strong>${fmtDuration(next.start_seconds - elapsed)}</strong>, lasting ${fmtDuration(next.duration_seconds)}.</span>`;
  } else {
    html += `<span class="next-change">Stays ${RAG_LABEL[cur.rag]} for the rest (${fmtDuration(cur.end_seconds - elapsed)}).</span>`;
  }
  summary.innerHTML = html;

  const eta = document.getElementById("eta-next");
  if (eta) eta.textContent = fmtDuration(Math.max(0, tl.stations[0].at_seconds - elapsed));
}

// ---- coverage map ----------------------------------------------------------
async function refreshMap() {
  const wrap = document.getElementById("map-list");
  const data = await api("/api/map");
  wrap.innerHTML = "";

  const learn = document.getElementById("learn-status");
  if (learn) {
    learn.textContent = data.total_runs
      ? `Learning: ${data.total_runs} run(s) across ${data.learned_legs} leg(s). Recent trips count for the most.`
      : "Nothing learned yet. It starts learning the moment the train moves between two stations.";
  }

  if (!data.legs.length) {
    wrap.innerHTML = `<div class="empty">No legs recorded yet. Ride the route and the map builds itself.</div>`;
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
  await refreshTimeline();
}

document.getElementById("btn-reset-map").onclick = resetMap;
init();
