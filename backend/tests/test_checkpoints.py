"""Postgres URL for the checkpointer. The saver itself is checked live on Docker."""

import pytest

from nexusmind.ingestion.checkpoints import psycopg_url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql+asyncpg://u:p%40ss@db:5432/nm", "postgresql://u:p%40ss@db:5432/nm"),
        ("postgresql+asyncpg://u:p@db/nm?ssl=require", "postgresql://u:p@db/nm?sslmode=require"),
    ],
)
def test_asyncpg_url_becomes_a_psycopg_url(url: str, expected: str) -> None:
    assert psycopg_url(url) == expected
