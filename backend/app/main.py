from __future__ import annotations

import datetime as dt
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import coverage, route, store, timetable
from .coverage import build_run_profile
from .models import MarkRequest, SettingsPatch
from .probe import Sampler, Thresholds, classify, window_score


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _apply_probe_settings()
    _sampler.start()
    _start_finalizer()
    yield
    _sampler.stop()
    _finalizer_stop.set()


app = FastAPI(title="SignalOnTheTrain", lifespan=_lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- live state (in memory only) ---------------------------------------------
_sampler = Sampler()
_state_lock = threading.Lock()
# The most recent station the user marked, anchoring the tap-based timeline.
_last_mark: dict | None = None  # {"station_index", "direction", "t"}
# The service currently being tracked from the clock, plus any running delay and
# which legs have already been folded into the map this journey (so automatic
# learning and tap-learning never double-count a leg).
_journey: dict = {"key": None, "direction": None, "service_id": None, "delay_s": 0.0}
_recorded_legs: set[str] = set()


def _apply_probe_settings() -> None:
    probe = store.get_settings()["probe"]
    targets = [(str(h), int(p)) for h, p in probe["targets"]]
    _sampler.configure(targets, float(probe["interval_s"]), float(probe["timeout_s"]))


def _thresholds() -> Thresholds:
    return Thresholds.from_dict(store.get_settings()["thresholds"])


def _recency() -> float:
    return float(store.get_settings()["learning"]["recency"])


def _today_sod_to_epoch(sod: float, reference: dt.datetime) -> float:
    """Convert a seconds-of-day on `reference`'s date into an epoch timestamp."""
    midnight = dt.datetime(reference.year, reference.month, reference.day)
    return midnight.timestamp() + sod


def _learned_durations(direction: str) -> dict[tuple[int, int], float]:
    """Typical leg durations learned from recorded runs (tap-based fallback)."""
    data = store.load_map()
    bins = int(data["settings"]["bins"])
    recency = float(data["settings"]["learning"]["recency"])
    out: dict[tuple[int, int], float] = {}
    for a, b in route.remaining_legs(route.sequence(direction)[0], direction):
        agg = coverage.aggregate_leg(
            data["legs"].get(route.leg_key(a, b), {}).get("runs", []), bins, recency
        )
        if agg is not None:
            out[(a, b)] = agg["typical_duration"]
    return out


def _set_journey(direction: str, service_id: str, delay_s: float, reference: dt.datetime) -> None:
    """Record which service we're tracking; reset learned-legs on a new journey."""
    global _recorded_legs
    key = f"{service_id}:{reference.date().isoformat()}"
    if _journey["key"] != key:
        _recorded_legs = set()
    _journey.update({"key": key, "direction": direction, "service_id": service_id, "delay_s": delay_s})


# --- automatic leg learning from the timetable -------------------------------
_finalizer_stop = threading.Event()
_finalizer_thread: threading.Thread | None = None


def _finalize_completed_legs() -> None:
    """Fold any leg whose scheduled window has fully passed into the map.

    This is what lets learning continue with no button presses at all: once the
    timetable says the train has reached the next station, the samples gathered
    across that leg become a recorded run.
    """
    with _state_lock:
        direction = _journey["direction"]
        service_id = _journey["service_id"]
        delay = _journey["delay_s"]
        journey_key = _journey["key"]
    if not direction or not service_id:
        return
    tt = store.get_timetable()
    service = timetable.service_by_id(tt, service_id)
    if service is None:
        return

    now = dt.datetime.now()
    now_ts = now.timestamp()
    bins = int(store.get_settings()["bins"])
    for win in timetable.leg_windows(service, direction, delay):
        key = route.leg_key(win["from_idx"], win["to_idx"])
        if key in _recorded_legs:
            continue
        end_ts = _today_sod_to_epoch(win["end_sod"], now)
        if now_ts < end_ts:
            continue  # leg not finished yet
        start_ts = _today_sod_to_epoch(win["start_sod"], now)
        samples = _sampler.samples_between(start_ts, end_ts)
        run = build_run_profile(samples, start_ts, end_ts, _thresholds(), bins=bins)
        # Mark as handled regardless: its window is in the past, so re-checking
        # it every tick would never find new samples.
        _recorded_legs.add(key)
        if run is not None:
            store.add_run(win["from_idx"], win["to_idx"], run)


def _finalizer_loop() -> None:
    while not _finalizer_stop.is_set():
        try:
            _finalize_completed_legs()
        except Exception:
            pass  # never let the background learner crash the server
        _finalizer_stop.wait(20.0)


def _start_finalizer() -> None:
    global _finalizer_thread
    _finalizer_stop.clear()
    _finalizer_thread = threading.Thread(target=_finalizer_loop, name="leg-finalizer", daemon=True)
    _finalizer_thread.start()


# --- route / status ----------------------------------------------------------
@app.get("/api/route")
def get_route():
    return {
        "stations": [{"index": i, "name": n} for i, n in enumerate(route.STATIONS)],
        "directions": [
            {"id": d, "label": route.DIRECTION_LABELS[d]} for d in route.DIRECTIONS
        ],
    }


@app.get("/api/status")
def get_status():
    """Current live link quality, from the most recent window of probes."""
    settings = store.get_settings()
    th = _thresholds()
    window = float(settings["status_window_s"])
    samples = _sampler.recent(window)
    score = window_score(samples, th)
    latest = _sampler.latest()
    return {
        "rag": classify(score, th),
        "score": score,
        "window_seconds": window,
        "sample_count": len(samples),
        "latest_latency_ms": round(latest.latency_ms, 1) if latest and latest.latency_ms else None,
        "latest_ok": latest.ok if latest else None,
        "sampling": _sampler._thread is not None and _sampler._thread.is_alive(),
        "server_time": time.time(),
    }


# --- journey marking ---------------------------------------------------------
@app.post("/api/mark")
def mark_station(req: MarkRequest):
    """Record arrival at a station; anchors the timeline and learns the leg.

    If the previous mark was the immediately preceding station in the same
    direction, the samples gathered between the two marks are scored into a new
    run for that leg and folded into the coverage map.
    """
    global _last_mark
    if not route.is_valid_station(req.station_index):
        raise HTTPException(422, "Unknown station index.")
    if not route.is_valid_direction(req.direction):
        raise HTTPException(422, "Unknown direction.")

    now = time.time()
    settings = store.get_settings()
    recorded = None

    with _state_lock:
        prev = _last_mark
        if (
            prev is not None
            and prev["direction"] == req.direction
            and route.next_station_index(prev["station_index"], req.direction) == req.station_index
        ):
            samples = _sampler.samples_between(prev["t"], now)
            run = build_run_profile(
                samples, prev["t"], now, _thresholds(), bins=int(settings["bins"])
            )
            if run is not None:
                count = store.add_run(prev["station_index"], req.station_index, run)
                recorded = {
                    "leg": route.leg_key(prev["station_index"], req.station_index),
                    "from": route.STATIONS[prev["station_index"]],
                    "to": route.STATIONS[req.station_index],
                    "duration_seconds": run["duration"],
                    "run_count": count,
                }
                # A tap-learned leg is done; don't let the finalizer re-add it.
                _recorded_legs.add(recorded["leg"])
        _last_mark = {"station_index": req.station_index, "direction": req.direction, "t": now}

    # If the timetable knows this station, use the tap to calibrate how late the
    # train is running so clock-based tracking stays accurate from here on.
    delay = None
    now_dt = dt.datetime.now()
    tt = store.get_timetable()
    service = timetable.pick_service(tt, req.direction, None, timetable.now_seconds_of_day(now_dt))
    if service is not None:
        sched = timetable.station_sod(service, req.station_index)
        if sched is not None:
            delay = round(timetable.now_seconds_of_day(now_dt) - sched, 1)
            with _state_lock:
                _set_journey(req.direction, service["id"], delay, now_dt)

    return {
        "marked": {
            "station_index": req.station_index,
            "name": route.STATIONS[req.station_index],
            "direction": req.direction,
        },
        "recorded_leg": recorded,
        "delay_seconds": delay,
    }


@app.get("/api/state")
def get_state():
    with _state_lock:
        mark = dict(_last_mark) if _last_mark else None
    if mark:
        mark["name"] = route.STATIONS[mark["station_index"]]
        mark["seconds_since"] = round(time.time() - mark["t"], 1)
    return {"last_mark": mark}


@app.post("/api/state/clear")
def clear_state():
    global _last_mark
    with _state_lock:
        _last_mark = None
    return {"ok": True}


# --- prediction --------------------------------------------------------------
@app.get("/api/predict")
def predict(station_index: int, direction: str):
    if not route.is_valid_station(station_index):
        raise HTTPException(422, "Unknown station index.")
    if not route.is_valid_direction(direction):
        raise HTTPException(422, "Unknown direction.")
    data = store.load_map()
    settings = data["settings"]
    return coverage.predict_timeline(
        data["legs"],
        station_index,
        direction,
        _thresholds(),
        bins=int(settings["bins"]),
        default_leg_seconds=float(settings["default_leg_seconds"]),
        recency=float(settings["learning"]["recency"]),
    )


# --- timetable + live timeline ----------------------------------------------
@app.get("/api/timetable")
def get_timetable():
    tt = store.get_timetable()
    services = [
        {
            "id": s["id"],
            "direction": s["direction"],
            "label": timetable.service_label(s, s["direction"]),
        }
        for s in tt.get("services", [])
    ]
    return {
        "services": services,
        "directions_with_timetable": [
            d for d in route.DIRECTIONS if timetable.has_timetable(tt, d)
        ],
    }


@app.get("/api/timeline")
def get_timeline(direction: str, service_id: str | None = None):
    """The coverage timeline ahead, anchored from the clock via the timetable.

    Falls back to the last tapped station (advanced by a stopwatch) for any
    direction that has no timetable, so this one endpoint always drives the UI.
    Every time value is seconds from now (0 = the train's current position).
    """
    if not route.is_valid_direction(direction):
        raise HTTPException(422, "Unknown direction.")

    data = store.load_map()
    settings = data["settings"]
    th = _thresholds()
    bins = int(settings["bins"])
    recency = float(settings["learning"]["recency"])
    default_leg = float(settings["default_leg_seconds"])
    tt = store.get_timetable()

    now_dt = dt.datetime.now()
    now_sod = timetable.now_seconds_of_day(now_dt)
    service = timetable.pick_service(tt, direction, service_id, now_sod)

    if service is not None:
        with _state_lock:
            delay = _journey["delay_s"] if _journey["direction"] == direction else 0.0
            _set_journey(direction, service["id"], delay, now_dt)
        sched_now = now_sod - delay
        loc = timetable.locate(service, direction, sched_now)
        durations = timetable.durations(service, direction)
        base = {
            "has_timetable": True,
            "direction": direction,
            "service": {"id": service["id"], "label": timetable.service_label(service, direction)},
            "delay_seconds": round(delay, 1),
            "server_time": now_dt.timestamp(),
        }
        if loc["phase"] == "after":
            return {**base, "phase": "after", "bands": [], "stations": [], "series": []}

        from_idx = loc["from_idx"]
        frac = loc.get("frac", 0.0)
        ordered = route.remaining_legs(from_idx, direction)
        tl = coverage.build_timeline_from_position(
            data["legs"], ordered, durations, frac, th,
            bins=bins, recency=recency, default_leg_seconds=default_leg,
        )
        _attach_clock(tl, now_dt)
        return {
            **base,
            "phase": loc["phase"],
            "position": {
                "from": {"index": from_idx, "name": route.STATIONS[from_idx]},
                "to": {"index": loc["to_idx"], "name": route.STATIONS[loc["to_idx"]]},
                "frac": round(frac, 3),
                "seconds_to_departure": round(loc.get("seconds_to_departure", 0.0), 1),
            },
            **tl,
        }

    # No timetable for this direction: anchor on the last tap instead.
    with _state_lock:
        mark = dict(_last_mark) if _last_mark and _last_mark["direction"] == direction else None
    base = {"has_timetable": False, "direction": direction, "server_time": now_dt.timestamp()}
    if mark is None:
        return {**base, "phase": "idle", "bands": [], "stations": [], "series": []}

    durations = _learned_durations(direction)
    ordered_all = route.remaining_legs(mark["station_index"], direction)
    elapsed = time.time() - mark["t"]
    idx, frac, done = coverage.advance_position(ordered_all, durations, elapsed, default_leg)
    if done:
        return {**base, "phase": "after", "bands": [], "stations": [], "series": []}
    ordered = ordered_all[idx:]
    tl = coverage.build_timeline_from_position(
        data["legs"], ordered, durations, frac, th,
        bins=bins, recency=recency, default_leg_seconds=default_leg,
    )
    _attach_clock(tl, now_dt)
    a, b = ordered[0]
    return {
        **base,
        "phase": "running",
        "position": {
            "from": {"index": a, "name": route.STATIONS[a]},
            "to": {"index": b, "name": route.STATIONS[b]},
            "frac": round(frac, 3),
            "seconds_to_departure": 0.0,
        },
        **tl,
    }


def _attach_clock(tl: dict, now_dt: dt.datetime) -> None:
    """Add wall-clock ETAs (e.g. '07:27') to each upcoming station."""
    for s in tl.get("stations", []):
        eta = now_dt + dt.timedelta(seconds=s["at_seconds"])
        s["eta_clock"] = eta.strftime("%H:%M")


# --- coverage map ------------------------------------------------------------
@app.get("/api/map")
def get_map():
    """Summary of the learned coverage map for every recorded leg."""
    data = store.load_map()
    bins = int(data["settings"]["bins"])
    recency = float(data["settings"]["learning"]["recency"])
    th = _thresholds()
    legs = []
    total_runs = 0
    for key, leg in data["legs"].items():
        a, b = route.parse_leg_key(key)
        agg = coverage.aggregate_leg(leg.get("runs", []), bins, recency)
        if agg is None:
            continue
        total_runs += agg["run_count"]
        rag = [classify(s, th) for s in agg["profile"]]
        legs.append(
            {
                "key": key,
                "from": route.STATIONS[a],
                "to": route.STATIONS[b],
                "run_count": agg["run_count"],
                "typical_duration": agg["typical_duration"],
                "profile": agg["profile"],
                "rag": rag,
            }
        )
    legs.sort(key=lambda x: x["key"])
    return {
        "legs": legs,
        "station_count": len(route.STATIONS),
        "total_runs": total_runs,
        "learned_legs": len(legs),
    }


@app.post("/api/map/reset")
def reset_map():
    store.reset_map()
    return {"ok": True}


@app.delete("/api/map/legs/{key}")
def delete_leg(key: str):
    ok = store.delete_leg(key)
    if not ok:
        raise HTTPException(404, "Leg not found.")
    return {"ok": True}


# --- settings ----------------------------------------------------------------
@app.get("/api/settings")
def read_settings():
    return store.get_settings()


@app.put("/api/settings")
def write_settings(patch: SettingsPatch):
    updated = store.update_settings(patch.model_dump(exclude_none=True))
    _apply_probe_settings()
    return updated


# --- static frontend ---------------------------------------------------------
def _frontend_dir() -> Path:
    frozen_base = getattr(sys, "_MEIPASS", None)
    if frozen_base:
        return Path(frozen_base) / "frontend"
    return Path(__file__).resolve().parent.parent.parent / "frontend"


FRONTEND_DIR = _frontend_dir()
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
