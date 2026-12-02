"""Environment and logging of the processes: the API, and the Lambda that only runs the smart list."""

import importlib
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

import workflow.config


def test_bedrock_region_comes_from_aws_region(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "langchain.chat_models.init_chat_model", lambda *a, **kw: calls.append(kw)
    )
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    try:
        importlib.reload(workflow.config)
        assert [c["region_name"] for c in calls] == ["eu-west-1", "eu-west-1"]
    finally:
        monkeypatch.undo()
        importlib.reload(workflow.config)


@pytest.mark.parametrize("llm", [workflow.config.LLM, workflow.config.GROUPING_LLM])
def test_bedrock_calls_have_timeouts_and_bounded_retries(llm):
    config = llm.client.meta.config
    assert (config.connect_timeout, config.read_timeout) == (5, 60)
    assert (config.retries["mode"], config.retries["total_max_attempts"]) == (
        "standard",
        2,
    )


def test_lambda_imports_without_the_api_only_variables():
    """The Lambda has DATABASE_URL and AWS_REGION (set by Lambda itself) and nothing else."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GOOGLE_CLIENT_ID", "S3_BUCKET_NAME", "TAVILY_API_KEY")
    }
    env["PYTHONPATH"] = str(Path(__file__).parent.parent / "src")
    env["PYTHON_DOTENV_DISABLED"] = "1"  # don't pick up a developer's .env
    code = (
        "import sys, workflow.smart_list.lambda_handler, workflow.smart_list.__main__;"
        "assert 'api' not in sys.modules, 'the Lambda imported the API'"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        cwd=os.path.dirname(__file__),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-800:]


@pytest.fixture
def root_logger():
    root = logging.getLogger()
    level, handlers = root.level, root.handlers[:]
    yield root
    root.setLevel(level)
    root.handlers[:] = handlers


def test_setup_logging_sets_the_level_from_log_level(monkeypatch, root_logger):
    from common.logs import setup_logging

    monkeypatch.setenv("LOG_LEVEL", "debug")
    setup_logging()
    assert root_logger.level == logging.DEBUG


def test_setup_logging_defaults_to_info_and_keeps_an_installed_handler(
    monkeypatch, root_logger
):
    """The Lambda runtime installs its own root handler: only the level is ours."""
    from common.logs import setup_logging

    monkeypatch.delenv("LOG_LEVEL", raising=False)
    mine = logging.NullHandler()
    root_logger.handlers[:] = [mine]
    setup_logging()
    assert root_logger.level == logging.INFO
    assert root_logger.handlers == [mine]


def test_a_503_from_the_database_is_logged_with_its_traceback(client, caplog):
    import psycopg

    from api.main import api

    @api.get("/_down")
    def down():
        raise psycopg.OperationalError("connection refused")

    try:
        with caplog.at_level(logging.ERROR):
            assert client.get("/_down").status_code == 503
    finally:
        api.router.routes.pop()
    assert "connection refused" in caplog.text
