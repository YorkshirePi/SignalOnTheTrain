"""The published timetable, so the train's position can be inferred from the clock.

Button presses tell the app exactly where the train is, but they're easy to
forget. The timetable fills the gap: given the time of day (and how late the
train is running, learned from any press you *do* make), the app knows which leg
the train is on without any input. A press then just re-calibrates the running
delay.

Times are local "HH:MM" strings, keyed by canonical station index (see route.py).
Both directions are seeded from the user's weekday timetable; add or edit
services and they'll be used the same way. (Weekday services only - there is no
day-of-week handling, so times are assumed to apply on the day the app runs.)
"""
from __future__ import annotations

import datetime as _dt

from . import route

# Each service lists its calling time at every station it serves. The two
# columns the user provided are the first two southbound services of the day.
DEFAULT_TIMETABLE: dict = {
    "services": [
        {
            "id": "london-0553",
            "direction": route.TO_LONDON,
            "times": {
                "0": "05:53",  # Beverley
                "1": "05:59",  # Cottingham
                "2": "06:15",  # Hull
                "3": "06:27",  # Brough
                "4": "06:38",  # Howden
                "5": "06:49",  # Selby
                "6": "07:07",  # Doncaster
                "7": "07:20",  # Retford
                "8": "07:42",  # Grantham
                "9": "08:47",  # London King's Cross
            },
        },
        {
            "id": "london-0810",
            "direction": route.TO_LONDON,
            "times": {
                "0": "08:10",
                "1": "08:17",
                "2": "08:36",
                "3": "08:48",
                "4": "08:59",
                "5": "09:11",
                "6": "09:28",
                "7": "09:46",
                "8": "10:08",
                "9": "11:17",
            },
        },
        {
            "id": "beverley-1904",
            "direction": route.TO_BEVERLEY,
            "times": {
                "9": "19:04",  # London King's Cross
                "8": "20:11",  # Grantham
                "7": "20:34",  # Retford
                "6": "20:50",  # Doncaster
                "5": "21:06",  # Selby
                "4": "21:15",  # Howden
                "3": "21:27",  # Brough
                "2": "21:54",  # Hull
                "1": "22:01",  # Cottingham
                "0": "22:07",  # Beverley
            },
        },
        {
            "id": "beverley-2018",
            "direction": route.TO_BEVERLEY,
            "times": {
                "9": "20:18",
                "8": "21:22",
                "7": "21:49",
                "6": "22:10",
                "5": "22:25",
                "4": "22:35",
                "3": "22:47",
                "2": "23:10",
                "1": "23:17",
                "0": "23:23",
            },
        },
    ]
}


def parse_hhmm(value: str) -> int:
    """"HH:MM" -> seconds since local midnight."""
    h, m = value.split(":")
    return int(h) * 3600 + int(m) * 60


def now_seconds_of_day(now: _dt.datetime | None = None) -> int:
    now = now or _dt.datetime.now()
    return now.hour * 3600 + now.minute * 60 + now.second


def service_by_id(tt: dict, service_id: str) -> dict | None:
    for s in tt.get("services", []):
        if s["id"] == service_id:
            return s
    return None


def services_for_direction(tt: dict, direction: str) -> list[dict]:
    return [s for s in tt.get("services", []) if s.get("direction") == direction]


def has_timetable(tt: dict, direction: str) -> bool:
    return bool(services_for_direction(tt, direction))


def station_sod(service: dict, station_index: int) -> int | None:
    v = service["times"].get(str(station_index))
    return parse_hhmm(v) if v is not None else None


def _ordered(service: dict, direction: str) -> list[tuple[int, int]]:
    """(station_index, seconds_of_day) in travel order for this service."""
    out = []
    for i in route.sequence(direction):
        v = service["times"].get(str(i))
        if v is not None:
            out.append((i, parse_hhmm(v)))
    return out


def service_label(service: dict, direction: str) -> str:
    ordered = _ordered(service, direction)
    if not ordered:
        return service.get("id", "service")
    dep = min(t for _, t in ordered)
    first = ordered[0][0]
    last = ordered[-1][0]
    hh = dep // 3600
    mm = (dep % 3600) // 60
    return f"{hh:02d}:{mm:02d} {route.STATIONS[first]} → {route.STATIONS[last]}"


def durations(service: dict, direction: str) -> dict[tuple[int, int], float]:
    """Scheduled leg durations in seconds, keyed by (from_index, to_index)."""
    ordered = _ordered(service, direction)
    out: dict[tuple[int, int], float] = {}
    for (a, sa), (b, sb) in zip(ordered, ordered[1:]):
        out[(a, b)] = float(max(1, sb - sa))
    return out


def pick_service(
    tt: dict, direction: str, service_id: str | None, now_sod: int
) -> dict | None:
    """Choose the service to track: an explicit id, else the best fit for now.

    "Best fit" is the one currently running; failing that the nearest by time,
    so the app auto-locks onto today's train without the user choosing.
    """
    services = services_for_direction(tt, direction)
    if not services:
        return None
    if service_id:
        chosen = service_by_id(tt, service_id)
        if chosen is not None:
            return chosen

    best = None
    best_distance = None
    for s in services:
        ordered = _ordered(s, direction)
        if not ordered:
            continue
        start = ordered[0][1]
        end = ordered[-1][1]
        if start <= now_sod <= end:
            distance = 0
        elif now_sod < start:
            distance = start - now_sod
        else:
            distance = now_sod - end
        if best_distance is None or distance < best_distance:
            best_distance = distance
            best = s
    return best


def locate(service: dict, direction: str, sched_sod: float) -> dict:
    """Where is the train at schedule-time `sched_sod` (delay already removed)?

    Returns phase 'before' (not departed), 'running' (with from/to/frac) or
    'after' (journey finished).
    """
    ordered = _ordered(service, direction)
    if not ordered:
        return {"phase": "after"}
    first_idx, first_sod = ordered[0]
    last_idx, last_sod = ordered[-1]
    if sched_sod < first_sod:
        second = ordered[1][0] if len(ordered) > 1 else first_idx
        return {
            "phase": "before",
            "from_idx": first_idx,
            "to_idx": second,
            "frac": 0.0,
            "seconds_to_departure": first_sod - sched_sod,
        }
    for (a, sa), (b, sb) in zip(ordered, ordered[1:]):
        if sa <= sched_sod < sb:
            frac = (sched_sod - sa) / (sb - sa) if sb > sa else 0.0
            return {"phase": "running", "from_idx": a, "to_idx": b, "frac": frac}
    return {"phase": "after", "from_idx": last_idx}


def leg_windows(service: dict, direction: str, delay_s: float = 0.0) -> list[dict]:
    """Wall-clock (seconds-of-day) window for each leg, shifted by any delay."""
    ordered = _ordered(service, direction)
    out = []
    for (a, sa), (b, sb) in zip(ordered, ordered[1:]):
        out.append(
            {
                "from_idx": a,
                "to_idx": b,
                "start_sod": sa + delay_s,
                "end_sod": sb + delay_s,
            }
        )
    return out
