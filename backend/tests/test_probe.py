from app.probe import Sample, Thresholds, classify, window_score

TH = Thresholds()


def _samples(specs):
    # specs: list of (ok, latency_ms)
    return [Sample(t=float(i), ok=ok, latency_ms=lat) for i, (ok, lat) in enumerate(specs)]


def test_empty_window_is_unknown():
    assert window_score([], TH) is None
    assert classify(None, TH) == "unknown"


def test_fast_stable_link_is_green():
    score = window_score(_samples([(True, 40)] * 6), TH)
    assert score == 100.0
    assert classify(score, TH) == "green"


def test_total_loss_is_red():
    score = window_score(_samples([(False, None)] * 6), TH)
    assert score == 0.0
    assert classify(score, TH) == "red"


def test_heavy_loss_forces_red_even_with_good_latency():
    # 4 of 6 failed -> loss 0.66 >= red_loss(0.6)
    specs = [(False, None)] * 4 + [(True, 40)] * 2
    score = window_score(_samples(specs), TH)
    assert score == 0.0
    assert classify(score, TH) == "red"


def test_high_latency_pulls_toward_amber_or_red():
    score = window_score(_samples([(True, 500)] * 6), TH)
    # 500ms is between good(80) and bad(600): partial score, not green
    assert 0 < score < TH.green_min
    assert classify(score, TH) in ("amber", "red")


def test_occasional_loss_reduces_score():
    good = window_score(_samples([(True, 60)] * 6), TH)
    lossy = window_score(_samples([(True, 60)] * 5 + [(False, None)]), TH)
    assert lossy < good


def test_thresholds_from_dict_overrides():
    th = Thresholds.from_dict({"green_min": 90})
    assert th.green_min == 90
    assert th.amber_min == Thresholds().amber_min
