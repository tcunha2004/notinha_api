"""The DB tests run on their own database and leave nothing behind."""

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from api.config.config import DATABASE_URL

pytestmark = pytest.mark.usefixtures("test_db")


def test_app_uses_the_test_database_not_the_dev_one(test_db):
    assert DATABASE_URL == test_db
    assert conninfo_to_dict(DATABASE_URL)["dbname"] != "notinha"


def test_a_test_writes_data(test_db):
    with psycopg.connect(test_db) as conn:
        conn.execute(
            "INSERT INTO users (google_sub, email, name, picture) VALUES ('s', 'e', 'n', 'p')"
        )


def test_the_next_test_starts_empty(test_db):  # runs after the one above
    with psycopg.connect(test_db) as conn:
        assert conn.execute("SELECT count(*) FROM users").fetchone() == (0,)
