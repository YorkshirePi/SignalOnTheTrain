"""JSON-file persistence for the coverage map and settings.

The valuable, long-lived data is the learned coverage map (per-leg profiles
from every recorded run) plus the user's threshold settings - those are stored
here. Live samples and the current journey position are kept only in memory
(re-mark a station if you restart mid-journey).

Mirrors BEVoarMap's approach: a PyInstaller --onefile build extracts to a fresh
temp dir each launch, so when frozen we write to a stable per-user location
instead of next to the executable.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

from . import route, timetable
from .coverage import DEFAULT_BINS, DEFAULT_LEG_SECONDS


def _data_dir() -> Path:
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "SignalOnTheTrain" / "data"
    return Path(__file__).resolve().parent.parent / "data"


DATA_DIR = _data_dir()
MAP_PATH = DATA_DIR / "coverage.json"
DATA_DIR.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()

DEFAULT_SETTINGS = {
    "probe": {
        "targets": [["1.1.1.1", 443], ["8.8.8.8", 443], ["9.9.9.9", 443]],
        "interval_s": 2.0,
        "timeout_s": 2.0,
    },
    "thresholds": {
        "green_min": 70.0,
        "amber_min": 35.0,
        "lat_good_ms": 80.0,
        "lat_bad_ms": 600.0,
        "red_loss": 0.6,
    },
    "bins": DEFAULT_BINS,
    "status_window_s": 15.0,
    "default_leg_seconds": DEFAULT_LEG_SECONDS,
    # The app keeps learning on every journey. `recency` (0<r<=1) sets how much
    # newer runs count for vs older ones (1.0 = all runs equal); `max_runs_per_leg`
    # bounds how many runs are kept per leg so the map file can't grow forever.
    "learning": {"recency": 0.85, "max_runs_per_leg": 40},
}


def _blank_map() -> dict:
    return {
        "version": 1,
        "settings": json.loads(json.dumps(DEFAULT_SETTINGS)),
        "legs": {},
        "timetable": json.loads(json.dumps(timetable.DEFAULT_TIMETABLE)),
    }


def load_map() -> dict:
    with _lock:
        if not MAP_PATH.exists():
            return _blank_map()
        with open(MAP_PATH) as f:
            data = json.load(f)
    # Backfill any settings keys added since the file was written.
    merged = _blank_map()
    merged["legs"] = data.get("legs", {})
    # Keep a user-edited timetable if present; otherwise seed the default.
    if data.get("timetable", {}).get("services"):
        merged["timetable"] = data["timetable"]
    saved = data.get("settings", {})
    for key, default in DEFAULT_SETTINGS.items():
        if isinstance(default, dict):
            merged["settings"][key] = {**default, **saved.get(key, {})}
        else:
            merged["settings"][key] = saved.get(key, default)
    return merged


def save_map(data: dict) -> None:
    with _lock:
        tmp = MAP_PATH.with_suffix(".tmp")
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        tmp.replace(MAP_PATH)


def get_settings() -> dict:
    return load_map()["settings"]


def get_timetable() -> dict:
    return load_map()["timetable"]


def set_timetable(tt: dict) -> dict:
    data = load_map()
    data["timetable"] = tt
    save_map(data)
    return data["timetable"]


def update_settings(patch: dict) -> dict:
    data = load_map()
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(data["settings"].get(key), dict):
            data["settings"][key].update(value)
        else:
            data["settings"][key] = value
    save_map(data)
    return data["settings"]


def add_run(from_index: int, to_index: int, run: dict) -> int:
    """Append a recorded run to a leg; returns the leg's new run count.

    Runs are kept oldest-first and trimmed to `max_runs_per_leg` so the map
    keeps learning indefinitely without the stored file growing without bound.
    """
    data = load_map()
    key = route.leg_key(from_index, to_index)
    leg = data["legs"].setdefault(key, {"runs": []})
    leg["runs"].append(run)
    max_runs = int(data["settings"].get("learning", {}).get("max_runs_per_leg", 40))
    if max_runs > 0 and len(leg["runs"]) > max_runs:
        leg["runs"] = leg["runs"][-max_runs:]
    save_map(data)
    return len(leg["runs"])


def reset_map() -> None:
    data = load_map()
    data["legs"] = {}
    save_map(data)


def delete_leg(key: str) -> bool:
    data = load_map()
    if key in data["legs"]:
        del data["legs"][key]
        save_map(data)
        return True
    return False
