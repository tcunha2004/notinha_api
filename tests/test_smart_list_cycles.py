from datetime import date, timedelta

from workflow.smart_list.cycles import (
    Buy,
    StoreTotal,
    forecast,
    item_cost,
    measure,
    merge_by_day,
    on_list,
    rank_stores,
    shopping_gap,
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
    merged = merge_by_day([Buy(day(0), 1000, "ml"), Buy(day(0), 2000, "ml"), Buy(day(3), 500, "ml")])
    assert merged == [Buy(day(0), 3000, "ml"), Buy(day(3), 500, "ml")]
    # Different measures (or an unmeasurable line) in one day: that day can't be compared.
    assert merge_by_day([Buy(day(0), 1, "un"), Buy(day(0), 500, "g")]) == [Buy(day(0), None, None)]


def test_needs_three_different_days():
    assert forecast(milk((0, 6000), (0, 6000), (7, 6000))) is None


def test_steady_rhythm():
    f = forecast(milk((0, 6000), (7, 6000), (14, 6000)))
    assert (f.last, f.expected, f.interval_days) == (day(14), day(21), 7)
    assert (f.typical_amount, f.measure) == (6000, "ml")


def test_buying_double_takes_twice_as_long():
    assert forecast(milk((0, 6000), (7, 6000), (14, 12000))).expected == day(28)


def test_misread_quantity_is_capped_at_three_intervals():
    assert forecast(milk((0, 6000), (7, 6000), (14, 120000))).expected == day(14 + 3 * 7)


def test_unmeasurable_falls_back_to_median_gap():
    buys = [Buy(day(0), None, None), Buy(day(5), None, None), Buy(day(15), None, None)]
    f = forecast(buys)
    assert (f.expected, f.typical_amount) == (day(23), None)  # median gap 7.5 → round() → 8
    # Mixed measures across days are not comparable either.
    mixed = [Buy(day(0), 1, "un"), Buy(day(7), 500, "g"), Buy(day(14), 1, "un")]
    assert forecast(mixed).expected == day(21)


def test_shopping_gap_is_median_of_last_90_days_else_7():
    today = day(100)
    assert shopping_gap([day(80), day(87), day(94), day(95)], today) == 7
    assert shopping_gap([day(1), day(95)], today) == 7  # day(1) is older than 90 days → 1 date
    assert shopping_gap([], today) == 7


def test_on_list_when_needed_before_next_trip():
    f = forecast(milk((0, 6000), (7, 6000), (14, 6000)))  # expected day 21
    assert on_list(f, today=day(14), gap=7)
    assert not on_list(f, today=day(13), gap=7)


def test_urgency_grows_as_time_passes():
    f = forecast(milk((0, 6000), (7, 6000), (14, 6000)))
    assert urgency(f, day(14)) == 0
    assert urgency(f, day(21)) == 1
    assert urgency(f, day(28)) == 2


def test_item_cost_per_measure_when_comparable_else_line_total():
    assert item_cost(10.0, (250, "g"), 500, "g") == 20.0  # 250 g por R$ 10 → 500 g = R$ 20
    assert item_cost(10.0, (250, "g"), 6, "un") == 10.0
    assert item_cost(10.0, None, 500, "g") == 10.0
    assert item_cost(10.0, (250, "g"), None, None) == 10.0


def test_cheapest_only_among_stores_with_the_same_coverage():
    ranked, saving = rank_stores(
        [StoreTotal("pharmacy", 9.9, 1), StoreTotal("epa", 87.4, 7), StoreTotal("assai", 79.9, 7)]
    )
    assert [s.store_id for s in ranked] == ["assai", "epa", "pharmacy"]
    assert saving == 7.5
    ranked, saving = rank_stores([StoreTotal("epa", 87.4, 7), StoreTotal("pharmacy", 9.9, 1)])
    assert (ranked[0].store_id, saving) == ("epa", None)
    assert rank_stores([]) == ([], None)
