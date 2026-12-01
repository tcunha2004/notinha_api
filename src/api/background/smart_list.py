"""Rewrites a user's Lista Inteligente right after a receipt, so the list doesn't wait for the daily run.
Runs after the upload response; a failure only logs (the next receipt or the daily run tries again)."""

import logging

from workflow.smart_list.__main__ import brasilia_today
from workflow.smart_list.graph import Graph

log = logging.getLogger(__name__)


def refresh_smart_list(user_id: str) -> None:
    try:
        Graph().compiler.invoke({"user_id": user_id, "today": brasilia_today()})
    except Exception:
        log.exception("Smart list refresh failed for %s", user_id)
