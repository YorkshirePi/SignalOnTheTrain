"""Turn recorded samples into per-leg coverage profiles and forward predictions.

A leg's profile is the quality score sampled at evenly spaced points along the
leg, normalised to travel progress 0..1 so runs of slightly different duration
line up. Averaging the profiles of every recorded run of a leg gives the
coverage "map"; projecting those profiles forward in real time - leg after leg
from wherever you are now - gives the timeline of upcoming red/amber/green
stretches and how long each lasts.
"""
from __future__ import annotations

import statistics
import time
from typing import Optional

from . import route
from .probe import Sample, Thresholds, classify, window_score

DEFAULT_BINS = 24
DEFAULT_LEG_SECONDS = 360.0  # fallback typical duration for a leg with no timing


def build_run_profile(
    samples: list[Sample], t0: float, t1: float, th: Thresholds, bins: int = DEFAULT_BINS
) -> Optional[dict]:
    """Score one traversal of a leg into a normalised `bins`-length profile.

    Samples are bucketed by their progress fraction along the leg; each bucket
    is scored and empty buckets are filled by interpolating their neighbours.
    Returns None if the leg is too short or has no usable samples.
    """
    duration = t1 - t0
    if duration <= 0:
        return None

    buckets: list[list[Sample]] = [[] for _ in range(bins)]
    for s in samples:
        if s.t < t0 or s.t > t1:
            continue
        frac = (s.t - t0) / duration
        idx = min(bins - 1, int(frac * bins))
        buckets[idx].append(s)

    raw: list[float | None] = [window_score(b, th) if b else None for b in buckets]
    if all(v is None for v in raw):
        return None

    return {
        "duration": round(duration, 1),
        "profile": _fill_gaps(raw),
        "recorded_at": time.time(),
        "sample_count": sum(len(b) for b in buckets),
    }


def _fill_gaps(values: list[float | None]) -> list[float]:
    """Linearly interpolate None entries between known values; extend the ends."""
    n = len(values)
    known = [i for i, v in enumerate(values) if v is not None]
    if not known:
        return [0.0] * n
    out: list[float] = [0.0] * n
    for i in range(n):
        if values[i] is not None:
            out[i] = float(values[i])  # type: ignore[arg-type]
            continue
        left = max((k for k in known if k < i), default=None)
        right = min((k for k in known if k > i), default=None)
        if left is None:
            out[i] = float(values[right])  # type: ignore[index]
        elif right is None:
            out[i] = float(values[left])  # type: ignore[index]
        else:
            lv = float(values[left])  # type: ignore[arg-type]
            rv = float(values[right])  # type: ignore[arg-type]
            out[i] = lv + (rv - lv) * (i - left) / (right - left)
    return [round(v, 1) for v in out]


def aggregate_leg(
    runs: list[dict], bins: int = DEFAULT_BINS, recency: float = 1.0
) -> Optional[dict]:
    """Combine every recorded run of a leg into one profile and typical duration.

    The app keeps learning: each journey adds another run, and the map is the
    weighted average of them all. `recency` (0<r<=1) sets how much newer runs
    count for - 1.0 weights every run equally, while a smaller value lets the
    map track changes in coverage over time by fading older runs. Runs are
    assumed to be stored oldest-first, so the last run always carries weight 1.
    """
    if not runs:
        return None
    recency = min(1.0, max(0.01, recency))
    n = len(runs)
    # Newest run (last) has weight 1; each older run is scaled by `recency`.
    weights = [recency ** (n - 1 - i) for i in range(n)]

    profile: list[float] = []
    for i in range(bins):
        num = 0.0
        den = 0.0
        for r, w in zip(runs, weights):
            if i < len(r["profile"]):
                num += r["profile"][i] * w
                den += w
        profile.append(round(num / den, 1) if den else 0.0)

    dur_num = sum(r["duration"] * w for r, w in zip(runs, weights) if r.get("duration"))
    dur_den = sum(w for r, w in zip(runs, weights) if r.get("duration"))
    typical = (dur_num / dur_den) if dur_den else DEFAULT_LEG_SECONDS
    return {
        "profile": profile,
        "typical_duration": round(typical, 1),
        "run_count": n,
    }


def _profile_at(profile: list[float], frac: float) -> float:
    """Sample a bins-length profile at a 0..1 progress fraction (interpolated)."""
    if not profile:
        return 0.0
    if len(profile) == 1:
        return profile[0]
    x = max(0.0, min(1.0, frac)) * (len(profile) - 1)
    lo = int(x)
    hi = min(lo + 1, len(profile) - 1)
    return profile[lo] + (profile[hi] - profile[lo]) * (x - lo)


def predict_timeline(
    legs_map: dict[str, dict],
    from_index: int,
    direction: str,
    th: Thresholds,
    bins: int = DEFAULT_BINS,
    step_s: float = 5.0,
    default_leg_seconds: float = DEFAULT_LEG_SECONDS,
    recency: float = 1.0,
) -> dict:
    """Project coverage forward from `from_index` to the end of the line.

    Returns the upcoming stations with their predicted arrival offsets, the
    fine-grained score series, and that series compressed into RAG bands.
    """
    upcoming = route.remaining_legs(from_index, direction)
    series: list[dict] = []
    stations: list[dict] = [
        {"index": from_index, "name": route.STATIONS[from_index], "at_seconds": 0.0}
    ]
    legs_missing: list[dict] = []
    legs_covered: list[dict] = []

    t = 0.0
    for a, b in upcoming:
        agg = aggregate_leg(
            legs_map.get(route.leg_key(a, b), {}).get("runs", []), bins, recency
        )
        leg_info = {
            "from": route.STATIONS[a],
            "to": route.STATIONS[b],
            "key": route.leg_key(a, b),
        }
        if agg is None:
            duration = default_leg_seconds
            legs_missing.append(leg_info)
            n_steps = max(1, int(duration / step_s))
            for k in range(n_steps):
                series.append(
                    {"t": round(t + k * step_s, 1), "score": None, "rag": "unknown"}
                )
        else:
            duration = agg["typical_duration"]
            legs_covered.append({**leg_info, "run_count": agg["run_count"]})
            n_steps = max(1, int(duration / step_s))
            for k in range(n_steps):
                frac = k / n_steps
                score = round(_profile_at(agg["profile"], frac), 1)
                series.append(
                    {"t": round(t + k * step_s, 1), "score": score, "rag": classify(score, th)}
                )
        t += duration
        stations.append({"index": b, "name": route.STATIONS[b], "at_seconds": round(t, 1)})

    return {
        "from": {"index": from_index, "name": route.STATIONS[from_index]},
        "direction": direction,
        "total_seconds": round(t, 1),
        "stations": stations,
        "series": series,
        "bands": _to_bands(series, total=t),
        "legs_covered": legs_covered,
        "legs_missing": legs_missing,
    }


def advance_position(
    ordered_legs: list[tuple[int, int]],
    durations: dict[tuple[int, int], float],
    elapsed: float,
    default_leg_seconds: float = DEFAULT_LEG_SECONDS,
) -> tuple[int, float, bool]:
    """Walk `elapsed` seconds along the legs; return (leg_index, frac, finished).

    Used to place the train when position comes from a stopwatch since the last
    tap (no timetable) rather than from the clock.
    """
    t = 0.0
    for idx, leg in enumerate(ordered_legs):
        d = durations.get(leg) or default_leg_seconds
        if elapsed < t + d:
            return idx, ((elapsed - t) / d if d > 0 else 0.0), False
        t += d
    last = max(0, len(ordered_legs) - 1)
    return last, 1.0, True


def build_timeline_from_position(
    legs_map: dict[str, dict],
    ordered_legs: list[tuple[int, int]],
    durations: dict[tuple[int, int], float],
    start_frac: float,
    th: Thresholds,
    bins: int = DEFAULT_BINS,
    step_s: float = 5.0,
    recency: float = 1.0,
    default_leg_seconds: float = DEFAULT_LEG_SECONDS,
) -> dict:
    """Project coverage forward from a point partway into `ordered_legs[0]`.

    `ordered_legs` is the current leg followed by every leg to the end of the
    line; `start_frac` is how far into that first leg the train already is. Leg
    durations come from `durations` (the timetable, or learned typical times),
    falling back to `default_leg_seconds`. Times in the result are seconds from
    now (0 = the train's current position).
    """
    series: list[dict] = []
    stations: list[dict] = []
    legs_missing: list[dict] = []
    legs_covered: list[dict] = []

    t = 0.0
    for idx, (a, b) in enumerate(ordered_legs):
        f0 = min(max(start_frac if idx == 0 else 0.0, 0.0), 0.999)
        base = durations.get((a, b)) or default_leg_seconds
        duration = base * (1.0 - f0)
        key = route.leg_key(a, b)
        agg = aggregate_leg(legs_map.get(key, {}).get("runs", []), bins, recency)
        info = {"from": route.STATIONS[a], "to": route.STATIONS[b], "key": key}
        n_steps = max(1, int(duration / step_s))
        if agg is None:
            legs_missing.append(info)
            for k in range(n_steps):
                series.append({"t": round(t + k * step_s, 1), "score": None, "rag": "unknown"})
        else:
            legs_covered.append({**info, "run_count": agg["run_count"]})
            for k in range(n_steps):
                frac = f0 + (k / n_steps) * (1.0 - f0)
                score = round(_profile_at(agg["profile"], frac), 1)
                series.append({"t": round(t + k * step_s, 1), "score": score, "rag": classify(score, th)})
        t += duration
        stations.append({"index": b, "name": route.STATIONS[b], "at_seconds": round(t, 1)})

    return {
        "total_seconds": round(t, 1),
        "stations": stations,
        "series": series,
        "bands": _to_bands(series, total=t),
        "legs_covered": legs_covered,
        "legs_missing": legs_missing,
    }


def _to_bands(series: list[dict], total: float) -> list[dict]:
    """Compress a per-step RAG series into contiguous bands."""
    if not series:
        return []
    bands: list[dict] = []
    cur = {"rag": series[0]["rag"], "start_seconds": series[0]["t"]}
    for point in series[1:]:
        if point["rag"] != cur["rag"]:
            cur["end_seconds"] = point["t"]
            cur["duration_seconds"] = round(cur["end_seconds"] - cur["start_seconds"], 1)
            bands.append(cur)
            cur = {"rag": point["rag"], "start_seconds": point["t"]}
    cur["end_seconds"] = round(total, 1)
    cur["duration_seconds"] = round(cur["end_seconds"] - cur["start_seconds"], 1)
    bands.append(cur)
    return bands
