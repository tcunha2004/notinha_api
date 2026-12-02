import logging
import os


def setup_logging() -> None:
    """Root logger level from LOG_LEVEL (default INFO). Call once per process.
    basicConfig adds a handler only if none exists; the Lambda runtime pre-installs one, so the
    level is set explicitly too."""
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger().setLevel(level)
