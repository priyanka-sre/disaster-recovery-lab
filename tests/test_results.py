from results import compare, confirmed_rows


def test_log_keeps_only_complete_rows():
    log = "Fri Jan  1 2027 (every 0.2s)\n\n1|100.5\n2|100.7\n3|10"
    assert confirmed_rows(log) == {1: 100.5, 2: 100.7}


def test_nothing_lost():
    result = compare({1: 10.0, 2: 11.0}, {1, 2})
    assert (result["lost_rows"], result["lost_seconds"]) == (0, 0.0)


def test_newest_rows_lost():
    result = compare({1: 10.0, 2: 11.0, 3: 14.0}, {1})
    assert (result["lost_rows"], result["lost_seconds"]) == (2, 4.0)
    assert not result["gap_in_middle"]


def test_gap_in_the_middle_is_flagged():
    assert compare({1: 10.0, 2: 11.0, 3: 12.0}, {1, 3})["gap_in_middle"]


def test_unconfirmed_rows_are_not_counted():
    assert compare({1: 10.0}, {1, 2})["lost_rows"] == 0
