"""Run the daily Lista Inteligente by hand: `PYTHONPATH=src uv run python -m workflow.smart_list`."""

import sys

from common.db import close_pool
from common.logs import setup_logging
from workflow.smart_list.run import run_all

if __name__ == "__main__":
    setup_logging()
    try:
        failed = run_all()
    finally:
        close_pool()
    sys.exit(1 if failed else 0)
