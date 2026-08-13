from __future__ import annotations

import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import coverage, route, store
from .coverage import build_run_profile
from .models import MarkRequest, SettingsPatch
from .probe import Sampler, Thresholds, classify, window_score


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _apply_probe_settings()
    _sampler.start()
    yield
    _sampler.stop()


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
# The most recent station the user marked, anchoring the live timeline.
_last_mark: dict | None = None  # {"station_index", "direction", "t"}


def _apply_probe_settings() -> None:
    probe = store.get_settings()["probe"]
    targets = [(str(h), int(p)) for h, p in probe["targets"]]
    _sampler.configure(targets, float(probe["interval_s"]), float(probe["timeout_s"]))


def _thresholds() -> Thresholds:
    return Thresholds.from_dict(store.get_settings()["thresholds"])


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
        _last_mark = {"station_index": req.station_index, "direction": req.direction, "t": now}

    return {
        "marked": {
            "station_index": req.station_index,
            "name": route.STATIONS[req.station_index],
            "direction": req.direction,
        },
        "recorded_leg": recorded,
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
