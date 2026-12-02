"""The docs and .env.example must keep up with the environment variables the code reads (every module under src/)."""

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
CONFIG_VARS = {
    v
    for f in (ROOT / "src").rglob("*.py")
    for v in re.findall(r'os\.(?:environ\[|getenv\()"(\w+)"', f.read_text())
}


def test_env_example_lists_every_variable_the_config_reads():
    example = (ROOT / ".env.example").read_text()
    assert {
        v for v in CONFIG_VARS if not re.search(rf"^{v}=", example, re.MULTILINE)
    } == set()


def test_readme_documents_every_variable_the_config_reads():
    readme = (ROOT / "README.md").read_text()
    assert {v for v in CONFIG_VARS if f"`{v}`" not in readme} == set()


def test_readme_503_body_matches_the_handler():
    assert '{"detail": "Unavailable service"}' in (ROOT / "README.md").read_text()
