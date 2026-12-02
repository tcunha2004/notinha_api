from datetime import date, timedelta

from workflow.smart_list.cycles import (
    Buy,
    StoreTotal,
    abandoned,
    forecast,
    item_cost,
    measure,
    merge_by_day,
    next_trip,
    on_list,
    rank_stores,
    shopping_gap,
    trip_days,
    urgency,
)

D0 = date(2026, 11, 1)


def day(n):
    return D0 + timedelta(days=n)


def milk(*pairs):
    return [Buy(day(n), amount, "ml") for n, amount in pairs]


def test_measure_uses_package_then_weight_then_count():
    assert measure(6, "UN", 1000, "ml") == (6000, "ml")
    assert measure(0.535, "KG", None, None) == (535, "g")
    assert measure(2, "L", None, None) == (2000, "ml")
    assert measure(3, "UN", None, None) == (3, "un")
    assert measure(1, "PCT", None, None) is None
    assert measure(None, "UN", 1000, "ml") is None


def test_merge_by_day_sums_lines_of_the_same_day():
    merged = merge_by_day(
        [Buy(day(0), 1000, "ml"), Buy(day(0), 2000, "ml"), Buy(day(3), 500, "ml")]
    )
    assert merged == [Buy(day(0), 3000, "ml"), Buy(day(3), 500, "ml")]
    # Different measures (or an unmeasurable line) in one day: that day can't be compared.
    assert merge_by_day([Buy(day(0), 1, "un"), Buy(day(0), 500, "g")]) == [
        Buy(day(0), None, None)
    ]


def test_needs_three_different_days():
    assert forecast(milk((0, 6000), (0, 6000), (7, 6000))) is None


def test_steady_rhythm():
    f = forecast(milk((0, 6000), (7, 6000), (14, 6000)))
    assert (f.last, f.expected, f.interval_days) == (day(14), day(21), 7)
    assert (f.typical_amount, f.measure) == (6000, "ml")


def test_buying_double_takes_twice_as_long():
    assert forecast(milk((0, 6000), (7, 6000), (14, 12000))).expected == day(28)


def test_misread_quantity_is_capped_at_three_intervals():
    assert forecast(milk((0, 6000), (7, 6000), (14, 120000))).expected == day(
        14 + 3 * 7
    )


def test_unmeasurable_falls_back_to_median_gap():
    buys = [Buy(day(0), None, None), Buy(day(5), None, None), Buy(day(15), None, None)]
    f = forecast(buys)
    assert (f.expected, f.typical_amount) == (
        day(23),
        None,
    )  # median gap 7.5 → round() → 8
    # Mixed measures across days are not comparable either.
    mixed = [Buy(day(0), 1, "un"), Buy(day(7), 500, "g"), Buy(day(14), 1, "un")]
    assert forecast(mixed).expected == day(21)


def test_shopping_gap_is_median_of_last_90_days_else_7():
    today = day(100)
    assert shopping_gap([day(80), day(87), day(94), day(95)], today) == 7
    assert (
        shopping_gap([day(1), day(95)], today) == 7
    )  # day(1) is older than 90 days → 1 date
    assert shopping_gap([], today) == 7


def test_trip_days_are_big_receipts_else_every_day():
    assert trip_days([(day(7), 5), (day(2), 1), (day(0), 12)]) == [day(0), day(7)]
    assert trip_days([(day(3), 2), (day(0), 1)]) == [
        day(0),
        day(3),
    ]  # only small receipts: all count
    assert trip_days([]) == []


def test_next_trip_is_the_last_one_plus_the_gap_or_today_when_late():
    assert next_trip([day(0), day(7)], today=day(8), gap=7) == day(14)
    assert next_trip([day(0), day(7)], today=day(20), gap=7) == day(20)
    assert next_trip([], today=day(3), gap=7) == day(3)


def test_on_list_when_it_runs_out_before_the_trip_after_the_next():
    f = forecast(milk((0, 6000), (7, 6000), (14, 6000)))  # expected day 21
    assert on_list(f, next_trip=day(15), gap=7)  # runs out on 21, before the trip on 22
    assert not on_list(
        f, next_trip=day(14), gap=7
    )  # runs out on 21: bought on the trip that day


def test_abandoned_after_a_whole_cycle_late_with_a_trip_in_between():
    f = forecast(milk((0, 6000), (14, 6000), (28, 6000)))  # expected day 42, cycle 14
    assert abandoned(f, today=day(57), trips=[day(50)])
    assert not abandoned(
        f, today=day(57), trips=[day(28)]
    )  # no trip since it was due: vacation
    assert not abandoned(
        f, today=day(56), trips=[day(50)]
    )  # exactly one cycle late: not yet


def test_urgency_grows_as_time_passes():
    f = forecast(milk((0, 6000), (7, 6000), (14, 6000)))
    assert urgency(f, day(14)) == 0
    assert urgency(f, day(21)) == 1
    assert urgency(f, day(28)) == 2


def test_item_cost_per_measure_when_comparable_else_line_total():
    assert (
        item_cost(10.0, (250, "g"), 500, "g") == 20.0
    )  # 250 g por R$ 10 → 500 g = R$ 20
    assert item_cost(10.0, (250, "g"), 6, "un") == 10.0
    assert item_cost(10.0, None, 500, "g") == 10.0
    assert item_cost(10.0, (250, "g"), None, None) == 10.0


def test_cheapest_only_among_stores_with_the_same_coverage():
    ranked, saving = rank_stores(
        [
            StoreTotal("pharmacy", 9.9, 1),
            StoreTotal("epa", 87.4, 7),
            StoreTotal("assai", 79.9, 7),
        ]
    )
    assert [s.store_id for s in ranked] == ["assai", "epa", "pharmacy"]
    assert saving == 7.5
    ranked, saving = rank_stores(
        [StoreTotal("epa", 87.4, 7), StoreTotal("pharmacy", 9.9, 1)]
    )
    assert (ranked[0].store_id, saving) == ("epa", None)
    assert rank_stores([]) == ([], None)


def at(*days, amount=400, unit="g"):
    return [Buy(day(n), amount, unit) for n in days]


def test_a_pause_is_left_out_of_the_rhythm():
    # Every 14 days, a 100-day pause, then bought again: back to the old rhythm, not diluted.
    f = forecast(at(0, 14, 28, 42, 142))
    assert (f.expected, f.interval_days) == (day(156), 14)


def test_the_recent_rhythm_wins_after_a_habit_change():
    weekly = list(range(0, 70, 7))  # 0..63, 9 gaps of 7
    fortnightly = list(
        range(77, 176, 14)
    )  # 77..175, then 8 gaps of 14 (63→77 included)
    f = forecast(at(*weekly, *fortnightly, amount=6000, unit="ml"))
    assert (f.expected, f.interval_days) == (day(189), 14)


def test_an_irregular_item_is_not_predictable():
    # Gaps 43, 20, 6, 7, 28, 44: stdev/mean = 0.62 > 0.4.
    assert forecast(at(0, 43, 63, 69, 76, 104, 148)) is None


def test_one_missed_receipt_is_still_regular():
    # Weekly with one 14-day gap: stdev/mean = 0.32.
    assert forecast(
        at(0, 7, 14, 28, 35, 42, 49, amount=6000, unit="ml")
    ).expected == day(56)


def test_rhythm_is_the_median_per_gap_so_one_odd_buy_does_not_move_it():
    # 6 L each week, one 60 L misread in the middle: the median rate is still 6 L / 7 days.
    f = forecast(milk((0, 6000), (7, 6000), (14, 60000), (21, 6000), (28, 6000)))
    assert f.expected == day(35)
