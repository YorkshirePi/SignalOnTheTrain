from app import route, timetable

TT = timetable.DEFAULT_TIMETABLE


def _sod(hhmm):
    return timetable.parse_hhmm(hhmm)


def test_both_directions_are_seeded():
    assert timetable.has_timetable(TT, route.TO_LONDON)
    assert timetable.has_timetable(TT, route.TO_BEVERLEY)


def test_service_times_increase_along_travel_order():
    for s in TT["services"]:
        ordered = timetable._ordered(s, s["direction"])
        times = [t for _, t in ordered]
        assert times == sorted(times), s["id"]
        # Covers the whole line.
        assert len(ordered) == len(route.STATIONS)


def test_durations_match_the_schedule():
    svc = timetable.service_by_id(TT, "london-0553")
    d = timetable.durations(svc, route.TO_LONDON)
    hull = route.STATIONS.index("Hull")
    brough = route.STATIONS.index("Brough")
    # Hull 06:15 -> Brough 06:27 == 12 minutes.
    assert d[(hull, brough)] == 12 * 60


def test_locate_running_between_stations():
    svc = timetable.service_by_id(TT, "london-0553")
    hull = route.STATIONS.index("Hull")
    brough = route.STATIONS.index("Brough")
    # 06:21 is halfway between Hull (06:15) and Brough (06:27).
    loc = timetable.locate(svc, route.TO_LONDON, _sod("06:21"))
    assert loc["phase"] == "running"
    assert loc["from_idx"] == hull
    assert loc["to_idx"] == brough
    assert abs(loc["frac"] - 0.5) < 0.05


def test_locate_before_and_after():
    svc = timetable.service_by_id(TT, "london-0553")
    before = timetable.locate(svc, route.TO_LONDON, _sod("05:00"))
    assert before["phase"] == "before"
    assert before["seconds_to_departure"] > 0
    after = timetable.locate(svc, route.TO_LONDON, _sod("09:30"))
    assert after["phase"] == "after"


def test_pick_service_auto_selects_running_train():
    # 06:20 falls inside the 05:53 service, not the 08:10 one.
    svc = timetable.pick_service(TT, route.TO_LONDON, None, _sod("06:20"))
    assert svc["id"] == "london-0553"


def test_pick_service_honours_explicit_id():
    svc = timetable.pick_service(TT, route.TO_LONDON, "london-0810", _sod("06:20"))
    assert svc["id"] == "london-0810"


def test_return_direction_locates_correctly():
    svc = timetable.service_by_id(TT, "beverley-1904")
    grantham = route.STATIONS.index("Grantham")
    retford = route.STATIONS.index("Retford")
    # 20:22 is between Grantham (20:11) and Retford (20:34) on the way home.
    loc = timetable.locate(svc, route.TO_BEVERLEY, _sod("20:22"))
    assert loc["phase"] == "running"
    assert loc["from_idx"] == grantham
    assert loc["to_idx"] == retford
