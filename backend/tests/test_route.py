from app import route


def test_forward_sequence_is_listed_order():
    seq = route.sequence(route.TO_LONDON)
    assert seq == list(range(len(route.STATIONS)))
    assert route.STATIONS[seq[0]] == "Beverley"
    assert route.STATIONS[seq[-1]] == "London King's Cross"


def test_return_sequence_is_reversed():
    seq = route.sequence(route.TO_BEVERLEY)
    assert route.STATIONS[seq[0]] == "London King's Cross"
    assert route.STATIONS[seq[-1]] == "Beverley"


def test_next_station_depends_on_direction():
    hull = route.STATIONS.index("Hull")
    brough = route.STATIONS.index("Brough")
    cottingham = route.STATIONS.index("Cottingham")
    assert route.next_station_index(hull, route.TO_LONDON) == brough
    assert route.next_station_index(hull, route.TO_BEVERLEY) == cottingham


def test_next_station_at_terminus_is_none():
    last = len(route.STATIONS) - 1
    assert route.next_station_index(last, route.TO_LONDON) is None
    assert route.next_station_index(0, route.TO_BEVERLEY) is None


def test_leg_key_is_direction_aware():
    assert route.leg_key(2, 3) != route.leg_key(3, 2)
    assert route.parse_leg_key(route.leg_key(2, 3)) == (2, 3)


def test_remaining_legs_cover_to_end():
    grantham = route.STATIONS.index("Grantham")
    legs = route.remaining_legs(grantham, route.TO_LONDON)
    assert legs[0] == (grantham, grantham + 1)
    assert legs[-1][1] == len(route.STATIONS) - 1
