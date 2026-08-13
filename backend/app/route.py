"""The fixed train route and helpers for turning station marks into legs.

The journey always calls at the same stations in the same order, so the whole
coverage model is built around this list. A "leg" is the stretch between two
consecutive stations *in the direction of travel* - Hull->Brough and
Brough->Hull are different legs (different track, different reception), so a
leg is keyed by an ordered pair of canonical station indices.
"""
from __future__ import annotations

# Canonical calling order (as travelled from home towards London). Index 0..N-1.
STATIONS: list[str] = [
    "Beverley",
    "Cottingham",
    "Hull",
    "Brough",
    "Howden",
    "Selby",
    "Doncaster",
    "Retford",
    "Grantham",
    "London King's Cross",
]

# Direction identifiers used across the API. "to_london" travels through
# STATIONS in listed order; "to_beverley" is the return, i.e. reversed.
TO_LONDON = "to_london"
TO_BEVERLEY = "to_beverley"
DIRECTIONS = (TO_LONDON, TO_BEVERLEY)

DIRECTION_LABELS = {
    TO_LONDON: "Towards London King's Cross",
    TO_BEVERLEY: "Towards Beverley",
}


def sequence(direction: str) -> list[int]:
    """Canonical station indices in the order they are visited for a direction."""
    order = list(range(len(STATIONS)))
    if direction == TO_BEVERLEY:
        order.reverse()
    return order


def is_valid_direction(direction: str) -> bool:
    return direction in DIRECTIONS


def is_valid_station(index: int) -> bool:
    return 0 <= index < len(STATIONS)


def leg_key(from_index: int, to_index: int) -> str:
    """Direction-aware key for a leg, e.g. Hull(2)->Brough(3) == '2>3'."""
    return f"{from_index}>{to_index}"


def parse_leg_key(key: str) -> tuple[int, int]:
    a, b = key.split(">")
    return int(a), int(b)


def next_station_index(from_index: int, direction: str) -> int | None:
    """The station immediately after `from_index` when travelling `direction`.

    Returns None if `from_index` is the final station for that direction.
    """
    order = sequence(direction)
    try:
        pos = order.index(from_index)
    except ValueError:
        return None
    if pos + 1 >= len(order):
        return None
    return order[pos + 1]


def remaining_legs(from_index: int, direction: str) -> list[tuple[int, int]]:
    """All legs from `from_index` to the end of the line, in travel order."""
    order = sequence(direction)
    try:
        pos = order.index(from_index)
    except ValueError:
        return []
    legs: list[tuple[int, int]] = []
    for i in range(pos, len(order) - 1):
        legs.append((order[i], order[i + 1]))
    return legs
