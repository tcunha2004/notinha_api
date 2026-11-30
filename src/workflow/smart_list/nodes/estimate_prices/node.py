from datetime import timedelta

from workflow.smart_list.cycles import item_cost, measure
from workflow.smart_list.state import GraphState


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
                cost = item_cost(
                    line.total_amount,  # type: ignore[arg-type]
                    measure(line.quantity, line.unit, line.package_size, line.package_unit),
                    item.forecast.typical_amount,
                    item.forecast.measure,
                )
                item.prices[store_id] = round(cost, 2)
    return {"items": state["items"]}  # type: ignore[typeddict-item]
