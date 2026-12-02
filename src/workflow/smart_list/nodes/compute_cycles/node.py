import statistics

from workflow.smart_list.cycles import (
    Buy,
    abandoned,
    forecast,
    measure,
    next_trip,
    on_list,
    shopping_gap,
    trip_days,
    urgency,
)
from workflow.smart_list.state import GraphState, Line, ListItem


def _typical(lines: list[Line]) -> tuple[float, str]:
    """Median quantity per purchase day, in the unit of the latest line."""
    unit = lines[-1].unit or "UN"
    per_day: dict = {}
    for l in lines:
        if l.quantity is not None and (l.unit or "UN") == unit:
            per_day[l.at.date()] = per_day.get(l.at.date(), 0) + l.quantity
    return (statistics.median(per_day.values()) if per_day else 1), unit


def node_compute_cycles(state: GraphState) -> dict:
    today = state["today"]
    trips = trip_days(state["purchase_days"])  # type: ignore[typeddict-item]
    gap = shopping_gap(trips, today)
    upcoming = next_trip(trips, today, gap)
    by_key: dict[str, list[Line]] = {}
    for line in state["lines"]:  # type: ignore[typeddict-item]  # oldest first
        by_key.setdefault(line.key, []).append(line)

    items = []
    for key, lines in by_key.items():
        buys = [
            Buy(
                l.at.date(),
                *(
                    measure(l.quantity, l.unit, l.package_size, l.package_unit)
                    or (None, None)
                ),
            )
            for l in lines
        ]
        buys += [
            Buy(c.at.date(), c.amount, c.measure)
            for c in state["checks"]
            if c.key == key
        ]  # type: ignore[typeddict-item]
        f = forecast(buys)
        if not f or abandoned(f, today, trips) or not on_list(f, upcoming, gap):
            continue
        quantity, unit = _typical(lines)
        category = next((l.category for l in reversed(lines) if l.category), None)
        items.append(
            ListItem(
                key, lines[-1].name, category, quantity, unit, f, urgency(f, today)
            )
        )
    return {"items": sorted(items, key=lambda i: -i.urgency)}
