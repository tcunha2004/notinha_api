"""AWS Lambda entry point, triggered daily by EventBridge. Database down = the invocation fails."""

from common.logs import setup_logging
from workflow.smart_list.run import run_all

setup_logging()


def handler(event, context) -> dict:
    return {"failed": run_all()}
