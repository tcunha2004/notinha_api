import statistics

from workflow.smart_list.cycles import Buy, forecast, measure, on_list, shopping_gap, urgency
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
    gap = shopping_gap(state["shopping_days"], today)  # type: ignore[typeddict-item]
    by_key: dict[str, list[Line]] = {}
    for line in state["lines"]:  # type: ignore[typeddict-item]  # oldest first
        by_key.setdefault(line.key, []).append(line)

    items = []
    for key, lines in by_key.items():
        buys = [
            Buy(l.at.date(), *(measure(l.quantity, l.unit, l.package_size, l.package_unit) or (None, None)))
            for l in lines
        ]
        buys += [Buy(c.at.date(), c.amount, c.measure) for c in state["checks"] if c.key == key]  # type: ignore[typeddict-item]
        f = forecast(buys)
        if not (f and on_list(f, today, gap)):
            continue
        quantity, unit = _typical(lines)
        category = next((l.category for l in reversed(lines) if l.category), None)
        items.append(ListItem(key, lines[-1].name, category, quantity, unit, f, urgency(f, today)))
    return {"items": sorted(items, key=lambda i: -i.urgency)}
