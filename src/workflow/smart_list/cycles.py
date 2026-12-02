"""Lista Inteligente math: when an item is needed again and which store is cheapest. No database."""

import statistics
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby

MIN_DAYS = 3  # purchases on different days before an item is predictable
CAP = 3  # a misread quantity delays the item at most this many median gaps
DEFAULT_GAP = 7  # days between shopping trips when there's no history to tell
PAUSE = 3  # a gap over this many times the item's median gap is a pause (trip, habit change), not use
RECENT = 8  # the rhythm comes from this many latest normal gaps, so a habit change weighs in fast
# ponytail: one fixed regularity cutoff (stdev / mean of the gaps); tune here if real routine items fall off.
MAX_CV = 0.4
MIN_TRIP_LINES = 5  # a shopping trip; a bakery or pharmacy receipt is smaller

_UNITS = {
    "KG": (1000, "g"),
    "G": (1, "g"),
    "L": (1000, "ml"),
    "ML": (1, "ml"),
    "UN": (1, "un"),
}


@dataclass(frozen=True)
class Buy:
    day: date
    amount: float | None  # in `measure`; None = not comparable
    measure: str | None


@dataclass(frozen=True)
class Forecast:
    last: date
    expected: date
    interval_days: float
    typical_amount: float | None
    measure: str | None


@dataclass(frozen=True)
class StoreTotal:
    store_id: str
    total: float
    covered: int


def measure(
    quantity: float | None,
    unit: str | None,
    package_size: float | None,
    package_unit: str | None,
) -> tuple[float, str] | None:
    """A receipt line as (amount, "g" | "ml" | "un"), or None when the unit says nothing (PCT, CX)."""
    if quantity is None:
        return None
    if package_size is not None and package_unit:
        return quantity * package_size, package_unit
    if factor := _UNITS.get((unit or "").upper()):
        return quantity * factor[0], factor[1]
    return None


def merge_by_day(buys: list[Buy]) -> list[Buy]:
    """One Buy per day, oldest first. A day mixing measures can't be added up."""
    merged = []
    for day, group in groupby(sorted(buys, key=lambda b: b.day), key=lambda b: b.day):
        same = list(group)
        comparable = (
            all(b.amount is not None for b in same)
            and len({b.measure for b in same}) == 1
        )
        amount = sum(b.amount for b in same) if comparable else None  # type: ignore[misc]
        merged.append(Buy(day, amount, same[0].measure if comparable else None))
    return merged


def forecast(buys: list[Buy]) -> Forecast | None:
    """When the item will be needed again, from the recent consumption rate.
    None = not enough history, or too irregular to tell."""
    buys = merge_by_day(buys)
    if len(buys) < MIN_DAYS:
        return None
    pairs = list(zip(buys, buys[1:]))
    gaps = [(b.day - a.day).days for a, b in pairs]
    usual = statistics.median(gaps)
    # (buy, gap until the next buy) for the latest normal gaps. 3+ buys always leave 2+ of them.
    recent = [(a, g) for (a, _), g in zip(pairs, gaps) if g <= PAUSE * usual][-RECENT:]
    normal = [g for _, g in recent]
    if statistics.pstdev(normal) / statistics.mean(normal) > MAX_CV:
        return None
    median_gap = statistics.median(normal)
    last = buys[-1].day
    comparable = (
        all(b.amount is not None for b in buys) and len({b.measure for b in buys}) == 1
    )
    # Each normal gap says how fast the amount bought at its start was used; the median shrugs off a misread.
    rate = statistics.median(a.amount / g for a, g in recent) if comparable else 0  # type: ignore[operator]
    days = buys[-1].amount / rate if rate > 0 else median_gap  # type: ignore[operator]
    days = min(days, CAP * median_gap)
    return Forecast(
        last=last,
        expected=last + timedelta(days=round(days)),
        interval_days=median_gap,
        typical_amount=statistics.median(b.amount for b in buys)
        if comparable
        else None,  # type: ignore[type-var]
        measure=buys[-1].measure if comparable else None,
    )


def shopping_gap(days: list[date], today: date) -> float:
    """The user's usual days between shopping trips, over the last 90 days."""
    recent = sorted({d for d in days if today - timedelta(days=90) <= d <= today})
    if len(recent) < 2:
        return DEFAULT_GAP
    return statistics.median((b - a).days for a, b in zip(recent, recent[1:]))


def trip_days(purchase_days: list[tuple[date, int]]) -> list[date]:
    """Days the user went shopping: receipts adding up to a big purchase. A user who only sends small
    receipts has no such day, so every receipt day counts."""
    lines: dict[date, int] = {}
    for d, n in purchase_days:
        lines[d] = lines.get(d, 0) + n
    big = [d for d, n in lines.items() if n >= MIN_TRIP_LINES]
    return sorted(big or lines)


def next_trip(trips: list[date], today: date, gap: float) -> date:
    """The last trip plus the usual gap, or today when the user is late."""
    return max(today, max(trips) + timedelta(days=round(gap))) if trips else today


def on_list(f: Forecast, next_trip: date, gap: float) -> bool:
    """Runs out before the trip after the next one, so it has to be bought on the next one."""
    return f.expected < next_trip + timedelta(days=round(gap))


def abandoned(f: Forecast, today: date, trips: list[date]) -> bool:
    """A whole cycle late, and the user went shopping since without buying it."""
    late = today > f.expected + timedelta(days=round(f.interval_days))
    return late and any(f.expected < t <= today for t in trips)


def urgency(f: Forecast, today: date) -> float:
    """Share of the cycle already gone by. Ordering only, never shown."""
    return (today - f.last).days / max((f.expected - f.last).days, 1)


def item_cost(
    line_total: float,
    line_amount: tuple[float, str] | None,
    typical_amount: float | None,
    measure: str | None,
) -> float:
    """What the typical quantity would cost at the price of this line."""
    if (
        typical_amount
        and line_amount
        and line_amount[1] == measure
        and line_amount[0] > 0
    ):
        return line_total / line_amount[0] * typical_amount
    return line_total


def rank_stores(totals: list[StoreTotal]) -> tuple[list[StoreTotal], float | None]:
    """Stores best first (most items covered, then cheapest) and how much the best one saves.
    Savings only compare stores that cover the same number of items."""
    ranked = sorted(totals, key=lambda s: (-s.covered, s.total))
    if (
        len(ranked) < 2
        or not ranked[0].covered
        or ranked[1].covered != ranked[0].covered
    ):
        return ranked, None
    return ranked, round(ranked[1].total - ranked[0].total, 2)
