from app import coverage, route
from app.probe import Sample, Thresholds

TH = Thresholds()


def _run_samples(t0, duration, spec_fn, interval=2.0):
    """Generate samples across a leg, spec_fn(frac)->(ok, latency)."""
    samples = []
    t = t0
    while t <= t0 + duration:
        frac = (t - t0) / duration
        ok, lat = spec_fn(frac)
        samples.append(Sample(t=t, ok=ok, latency_ms=lat))
        t += interval
    return samples


def test_build_run_profile_captures_a_dead_zone():
    # Good at the ends, dead in the middle third.
    def spec(frac):
        if 0.4 <= frac <= 0.6:
            return (False, None)
        return (True, 40)

    samples = _run_samples(1000.0, 300.0, spec)
    run = coverage.build_run_profile(samples, 1000.0, 1300.0, TH, bins=10)
    assert run is not None
    assert run["duration"] == 300.0
    profile = run["profile"]
    assert len(profile) == 10
    assert profile[0] > 80  # green start
    assert profile[-1] > 80  # green end
    assert min(profile) < 20  # dead middle


def test_build_run_profile_rejects_zero_duration():
    assert coverage.build_run_profile([], 100.0, 100.0, TH) is None


def test_aggregate_leg_averages_runs_and_takes_median_duration():
    runs = [
        {"duration": 300.0, "profile": [100.0] * 8},
        {"duration": 360.0, "profile": [0.0] * 8},
        {"duration": 330.0, "profile": [50.0] * 8},
    ]
    agg = coverage.aggregate_leg(runs, bins=8)
    assert agg["run_count"] == 3
    assert agg["typical_duration"] == 330.0  # median
    assert agg["profile"][0] == 50.0  # mean of 100,0,50


def test_recency_weighting_favours_newer_runs():
    # Oldest run says green, newest says red. Equal weighting sits in the
    # middle; recency weighting pulls the aggregate towards the newer (red) run.
    runs = [
        {"duration": 300.0, "profile": [100.0] * 4},  # oldest
        {"duration": 300.0, "profile": [0.0] * 4},  # newest
    ]
    equal = coverage.aggregate_leg(runs, bins=4, recency=1.0)["profile"][0]
    recent = coverage.aggregate_leg(runs, bins=4, recency=0.5)["profile"][0]
    assert equal == 50.0
    assert recent < equal  # closer to the newest run's 0


def test_predict_timeline_marks_missing_legs_and_builds_bands():
    # Doncaster has several legs ahead of it, so we can cover the first and
    # leave the rest missing.
    doncaster = route.STATIONS.index("Doncaster")
    key = route.leg_key(doncaster, doncaster + 1)
    # One recorded run for the first upcoming leg: green then red.
    legs_map = {
        key: {
            "runs": [
                {"duration": 240.0, "profile": [100.0] * 6 + [0.0] * 6},
            ]
        }
    }
    result = coverage.predict_timeline(
        legs_map, doncaster, route.TO_LONDON, TH, bins=12, step_s=10.0
    )
    assert result["from"]["name"] == "Doncaster"
    rags = {b["rag"] for b in result["bands"]}
    assert "green" in rags
    assert "red" in rags
    # Legs after Doncaster->Retford have no data -> unknown + listed missing.
    assert "unknown" in rags
    assert len(result["legs_missing"]) >= 1
    assert result["legs_covered"][0]["from"] == "Doncaster"
    # Stations list starts at the anchor and reaches the terminus.
    assert result["stations"][0]["name"] == "Doncaster"
    assert result["stations"][-1]["name"] == "London King's Cross"


def test_advance_position_walks_legs():
    doncaster = route.STATIONS.index("Doncaster")
    ordered = route.remaining_legs(doncaster, route.TO_LONDON)
    durations = {leg: 300.0 for leg in ordered}
    # 350s in: past the first 300s leg, 50s into the second (frac ~0.17).
    idx, frac, done = coverage.advance_position(ordered, durations, 350.0)
    assert idx == 1
    assert abs(frac - 50.0 / 300.0) < 0.01
    assert not done
    # Beyond the end.
    total = 300.0 * len(ordered)
    _, _, done = coverage.advance_position(ordered, durations, total + 10)
    assert done


def test_build_timeline_from_position_uses_schedule_and_partial_first_leg():
    doncaster = route.STATIONS.index("Doncaster")
    ordered = route.remaining_legs(doncaster, route.TO_LONDON)
    first = ordered[0]
    # First leg green->red over 240s; start 50% through it.
    legs_map = {route.leg_key(*first): {"runs": [{"duration": 240.0, "profile": [100.0] * 6 + [0.0] * 6}]}}
    durations = {first: 240.0}
    tl = coverage.build_timeline_from_position(
        legs_map, ordered, durations, start_frac=0.5, th=TH, bins=12, step_s=10.0
    )
    # Only the remaining half of the first leg is projected (120s). The green
    # first half is behind us, so it should reach red and never show green.
    assert tl["stations"][0]["at_seconds"] == 120.0
    rags = {b["rag"] for b in tl["bands"]}
    assert "red" in rags
    assert "green" not in rags
    # Downstream legs have no data.
    assert tl["legs_missing"]


def test_bands_are_contiguous_and_cover_total():
    grantham = route.STATIONS.index("Grantham")
    result = coverage.predict_timeline({}, grantham, route.TO_LONDON, TH, step_s=10.0)
    bands = result["bands"]
    assert bands[0]["start_seconds"] == 0
    for a, b in zip(bands, bands[1:]):
        assert a["end_seconds"] == b["start_seconds"]
    assert abs(bands[-1]["end_seconds"] - result["total_seconds"]) < 1e-6
