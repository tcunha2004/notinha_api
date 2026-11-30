"""AWS Lambda entry point, triggered daily by EventBridge. Database down = the invocation fails."""

from workflow.smart_list.__main__ import run_all


def handler(event, context) -> dict:
    return {"failed": run_all()}
