from dataclasses import dataclass, field
from datetime import date, datetime
from typing import NotRequired, TypedDict

from workflow.smart_list.cycles import Forecast


@dataclass(frozen=True)
class Line:
    """One receipt line of an identified product."""

    key: str  # product name normalized (brand_key)
    name: str
    category: str | None
    store_id: str | None
    at: datetime  # when it was bought, Brasília local time
    quantity: float | None
    unit: str | None
    total_amount: float | None
    package_size: float | None
    package_unit: str | None


@dataclass(frozen=True)
class Check:
    """An item checked off by hand: counts as a purchase."""

    key: str
    at: datetime  # Brasília local time
    amount: float | None
    measure: str | None


@dataclass
class ListItem:
    key: str
    name: str
    category: str | None
    typical_quantity: float
    typical_unit: str
    forecast: Forecast
    urgency: float
    prices: dict[str, float] = field(default_factory=dict)  # store_id → estimated cost


class GraphState(TypedDict):
    user_id: str
    today: date
    lines: NotRequired[list[Line]]
    checks: NotRequired[list[Check]]
    purchase_days: NotRequired[list[tuple[date, int]]]  # (day, receipt lines that day)
    store_ids: NotRequired[list[str]]
    items: NotRequired[list[ListItem]]
