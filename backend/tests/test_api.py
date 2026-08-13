import time

import pytest
from fastapi.testclient import TestClient

from app import route, store
from app.main import app
from app.probe import Sample


@pytest.fixture
def client():
    store.reset_map()
    with TestClient(app) as c:
        yield c
    store.reset_map()


def test_route_endpoint_lists_all_stations(client):
    data = client.get("/api/route").json()
    assert len(data["stations"]) == len(route.STATIONS)
    assert data["stations"][0]["name"] == "Beverley"
    assert {d["id"] for d in data["directions"]} == set(route.DIRECTIONS)


def test_predict_endpoint_works_with_empty_map(client):
    grantham = route.STATIONS.index("Grantham")
    r = client.get(f"/api/predict?station_index={grantham}&direction=to_london")
    assert r.status_code == 200
    body = r.json()
    assert body["from"]["name"] == "Grantham"
    assert body["bands"]  # all unknown, but present
    assert body["legs_missing"]


def test_predict_rejects_bad_input(client):
    assert client.get("/api/predict?station_index=99&direction=to_london").status_code == 422
    assert client.get("/api/predict?station_index=0&direction=sideways").status_code == 422


def test_mark_out_of_order_does_not_record(client):
    # Marking Beverley then Selby (not consecutive) records no leg.
    client.post("/api/mark", json={"station_index": 0, "direction": "to_london"})
    r = client.post("/api/mark", json={"station_index": 5, "direction": "to_london"}).json()
    assert r["recorded_leg"] is None


def test_consecutive_marks_record_a_leg(client, monkeypatch):
    from app import main

    hull = route.STATIONS.index("Hull")
    brough = route.STATIONS.index("Brough")

    # First mark anchors at Hull.
    client.post("/api/mark", json={"station_index": hull, "direction": "to_london"})

    # Backdate the anchor so the leg spans a real minute, then inject synthetic
    # samples across that window (build_run_profile filters by the leg bounds).
    now = time.time()
    main._last_mark["t"] = now - 60
    fake = [Sample(t=now - 60 + i * 2, ok=True, latency_ms=50.0) for i in range(30)]
    monkeypatch.setattr(main._sampler, "samples_between", lambda t0, t1: fake)

    r = client.post("/api/mark", json={"station_index": brough, "direction": "to_london"}).json()
    assert r["recorded_leg"] is not None
    assert r["recorded_leg"]["from"] == "Hull"
    assert r["recorded_leg"]["to"] == "Brough"
    assert r["recorded_leg"]["run_count"] == 1

    # The recorded leg now appears on the map.
    legs = client.get("/api/map").json()["legs"]
    assert any(l["from"] == "Hull" and l["to"] == "Brough" for l in legs)


def test_timetable_endpoint_lists_both_directions(client):
    data = client.get("/api/timetable").json()
    assert len(data["services"]) == 4
    assert set(data["directions_with_timetable"]) == {"to_london", "to_beverley"}


def test_timeline_endpoint_returns_a_phase_for_each_direction(client):
    for direction in ("to_london", "to_beverley"):
        body = client.get(f"/api/timeline?direction={direction}").json()
        assert body["has_timetable"] is True
        assert body["phase"] in ("before", "running", "after")
        # Running/before include a position and coverage series.
        if body["phase"] in ("before", "running"):
            assert "position" in body
            assert "bands" in body


def test_timeline_rejects_bad_direction(client):
    assert client.get("/api/timeline?direction=sideways").status_code == 422


def test_settings_roundtrip(client):
    client.put("/api/settings", json={"thresholds": {"green_min": 88}})
    assert client.get("/api/settings").json()["thresholds"]["green_min"] == 88
