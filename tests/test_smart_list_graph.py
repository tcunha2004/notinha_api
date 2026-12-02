"""The pure smart list nodes (no database)."""

from datetime import date, datetime, timedelta

from workflow.smart_list.nodes.compute_cycles.node import node_compute_cycles
from workflow.smart_list.nodes.estimate_prices.node import node_estimate_prices
from workflow.smart_list.state import Check, Line

TODAY = date(2026, 11, 15)


def line(
    day,
    month=11,
    qty=6,
    store="s1",
    total=30.0,
    name="Leite integral",
    unit="UN",
    size=1000,
    pkg="ml",
    category="LATICÍNIOS",
):
    return Line(
        "leite integral",
        name,
        category,
        store,
        datetime(2026, month, day, 10),
        qty,
        unit,
        total,
        size,
        pkg,
    )


def run(lines, checks=(), days=None, stores=("s1",), today=TODAY):
    days = days or sorted({l.at.date() for l in lines})
    state = {
        "user_id": "u",
        "today": today,
        "lines": lines,
        "checks": list(checks),
        "purchase_days": [(d, 10) for d in days],
        "store_ids": list(stores),
    }
    return {**state, **node_compute_cycles(state)}


def test_due_item_enters_the_list_with_typical_quantity_and_latest_name():
    out = run([line(1), line(8, name="leite integral"), line(15)])
    [item] = out["items"]
    assert (item.key, item.name, item.typical_quantity, item.typical_unit) == (
        "leite integral",
        "Leite integral",
        6,
        "UN",
    )
    assert item.forecast.expected == date(2026, 11, 22)


def test_not_due_yet_stays_off():
    lines = [
        line(1, qty=6),
        line(8, qty=6),
        line(15, qty=30),
    ]  # big stock: expected far away
    assert run(lines)["items"] == []


def test_check_counts_as_a_purchase():
    # Every 14 days, last bought Nov 1: needed by Nov 15 → on the list.
    lines = [line(4, month=10), line(18, month=10), line(1)]
    weekly = [
        date(2026, 10, 25),
        date(2026, 11, 1),
        date(2026, 11, 8),
        date(2026, 11, 15),
    ]
    assert run(lines, days=weekly)["items"]
    # Checked off today: the cycle restarts (next need Nov 29, after the next trip on Nov 22).
    check = Check("leite integral", datetime(2026, 11, 15, 9), 6000, "ml")
    assert run(lines, [check], days=weekly)["items"] == []


def test_abandoned_item_leaves_the_list():
    lines = [
        line(1, month=8),
        line(15, month=8),
        line(29, month=8),
    ]  # every 14 days, due Sep 12
    weekly = [
        date(2026, 8, 1) + timedelta(weeks=n) for n in range(16)
    ]  # trips until Nov 14
    assert run(lines, days=weekly)["items"] == []


def test_vacation_without_receipts_keeps_the_item():
    lines = [line(1, month=8), line(15, month=8), line(29, month=8)]
    trips = [
        date(2026, 8, 1) + timedelta(weeks=n) for n in range(5)
    ]  # last trip Aug 29
    assert run(lines, days=trips, today=date(2026, 9, 30))["items"]


def test_item_running_out_between_trips_is_listed_before_the_trip_day():
    # Every 10 days, due Nov 17. Weekly trips, the next on Nov 15 and the one after on Nov 22.
    lines = [line(18, month=10), line(28, month=10), line(7)]
    trips = [
        date(2026, 10, 18),
        date(2026, 10, 25),
        date(2026, 11, 1),
        date(2026, 11, 8),
    ]
    assert run(lines, days=trips, today=date(2026, 11, 9))["items"]


def test_prices_use_latest_line_per_store_and_skip_unreadable_or_storeless():
    # Day 15 has two lines of 3 × 1 L (same day: they add up to the usual 6 L).
    lines = [
        line(1, store="s1", total=30.0),
        line(8, store="s1", total=33.0),
        line(15, qty=3, store="s2", total=None),
        line(15, qty=3, store=None, total=20.0),
    ]
    state = run(lines, stores=("s1", "s2"))
    out = node_estimate_prices(state)
    [item] = out["items"]
    assert item.typical_quantity == 6  # per purchase, not per line
    assert item.prices == {
        "s1": 33.0
    }  # s2 had no readable total; the storeless line is ignored


def test_price_per_printed_unit_when_the_quantity_is_not_comparable():
    # PCT says nothing in g/ml/un: 3 PCT for 15 is 5 each, and the user usually takes 3.
    def pct(day, store, qty, total):
        return line(
            day, store=store, qty=qty, total=total, unit="PCT", size=None, pkg=None
        )

    lines = [pct(1, "s1", 3, 15.0), pct(8, "s1", 3, 15.0), pct(15, "s2", 1, 6.0)]
    [item] = node_estimate_prices(run(lines, stores=("s1", "s2")))["items"]
    assert item.typical_quantity == 3
    assert item.prices == {"s1": 15.0, "s2": 18.0}
