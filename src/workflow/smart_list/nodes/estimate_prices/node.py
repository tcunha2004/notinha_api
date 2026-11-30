from datetime import timedelta

from workflow.smart_list.cycles import item_cost, measure
from workflow.smart_list.state import GraphState, Line, ListItem


def _cost(line: Line, item: ListItem) -> float:
    """The typical quantity at this line's price: per g/ml/un when comparable, else per printed unit."""
    total: float = line.total_amount  # type: ignore[assignment]  # filtered by the caller
    f = item.forecast
    if f.typical_amount:
        amount = measure(line.quantity, line.unit, line.package_size, line.package_unit)
        return item_cost(total, amount, f.typical_amount, f.measure)
    amount = (line.quantity, line.unit or "UN") if line.quantity else None
    return item_cost(total, amount, item.typical_quantity, item.typical_unit)


def node_estimate_prices(state: GraphState) -> dict:
    """What each item's typical quantity would cost in each store, from the latest price paid there.
    No price = no entry (never R$ 0)."""
    since = state["today"] - timedelta(days=180)
    stores = set(state["store_ids"])  # type: ignore[typeddict-item]
    latest = {
        (l.key, l.store_id): l
        for l in state["lines"]  # type: ignore[typeddict-item]  # oldest first: the last one wins
        if l.store_id in stores and l.total_amount and l.at.date() >= since
    }
    for item in state["items"]:  # type: ignore[typeddict-item]
        for store_id in stores:
            if line := latest.get((item.key, store_id)):
                item.prices[store_id] = round(_cost(line, item), 2)
    return {"items": state["items"]}  # type: ignore[typeddict-item]
