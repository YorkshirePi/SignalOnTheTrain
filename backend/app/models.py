from __future__ import annotations

from pydantic import BaseModel


class MarkRequest(BaseModel):
    station_index: int
    direction: str  # "to_london" | "to_beverley"


class SettingsPatch(BaseModel):
    probe: dict | None = None
    thresholds: dict | None = None
    learning: dict | None = None
    bins: int | None = None
    status_window_s: float | None = None
    default_leg_seconds: float | None = None


class Station(BaseModel):
    index: int
    name: str
