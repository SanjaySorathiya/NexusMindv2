"""The Alembic migration must match the models.

No Postgres runs here. Alembic writes the SQL for the Postgres dialect (offline mode),
and we compare it with `Base.metadata`. To test against a real database, run
`uv run alembic upgrade head` once Postgres is up.
"""

import io
import re
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from nexusmind.db.base import Base
from nexusmind.db.models import ArtifactStatus, ArtifactType, MessageRole, SourceStatus, SourceType

BACKEND_DIR = Path(__file__).resolve().parents[1]
PG_URL = "postgresql+asyncpg://user:pass@localhost/db"


def make_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", PG_URL)
    cfg.attributes["configure_logger"] = False
    return cfg


def render_sql(*, upgrade: bool) -> str:
    cfg = make_config()
    cfg.output_buffer = io.StringIO()
    if upgrade:
        command.upgrade(cfg, "head", sql=True)
    else:
        command.downgrade(cfg, "head:base", sql=True)
    return cfg.output_buffer.getvalue()


@pytest.fixture(scope="module")
def upgrade_sql() -> str:
    return render_sql(upgrade=True)


def tables_in(sql: str) -> dict[str, set[str]]:
    """Map each CREATE TABLE in the SQL to its column names."""
    tables: dict[str, set[str]] = {}
    for match in re.finditer(r'CREATE TABLE "?(\w+)"? \((.*?)\n\);', sql, re.DOTALL):
        columns: set[str] = set()
        for line in match.group(2).splitlines():
            word = line.strip().split(" ")[0]
            if word and word not in {"CONSTRAINT", "PRIMARY", "UNIQUE", "FOREIGN"}:
                columns.add(word)
        tables[match.group(1)] = columns
    return tables


def test_there_is_a_single_head() -> None:
    assert len(ScriptDirectory.from_config(make_config()).get_heads()) == 1


def test_migration_creates_the_same_tables_and_columns_as_the_models(upgrade_sql: str) -> None:
    from_migration = tables_in(upgrade_sql)
    from_models = {name: {c.name for c in t.columns} for name, t in Base.metadata.tables.items()}
    from_migration.pop("alembic_version")
    assert from_migration == from_models


def test_migration_creates_every_enum_with_the_same_values(upgrade_sql: str) -> None:
    enums = {
        "source_type": SourceType,
        "source_status": SourceStatus,
        "message_role": MessageRole,
        "artifact_type": ArtifactType,
        "artifact_status": ArtifactStatus,
    }
    for name, enum_class in enums.items():
        values = ", ".join(f"'{e.value}'" for e in enum_class)
        assert f"CREATE TYPE {name} AS ENUM ({values});" in upgrade_sql


def test_migration_uses_postgres_types(upgrade_sql: str) -> None:
    assert "JSONB" in upgrade_sql
    assert "source_ids VARCHAR[] NOT NULL" in upgrade_sql
    assert "TIMESTAMP WITH TIME ZONE" in upgrade_sql


def test_migration_creates_every_model_index(upgrade_sql: str) -> None:
    expected = {i.name for t in Base.metadata.tables.values() for i in t.indexes}
    found = set(re.findall(r"CREATE INDEX (\w+) ON", upgrade_sql))
    assert found == expected


def test_downgrade_drops_all_tables_and_enum_types() -> None:
    sql = render_sql(upgrade=False)
    for table in Base.metadata.tables:
        assert re.search(rf'DROP TABLE "?{table}"?;', sql)
    for enum_name in (
        "source_type",
        "source_status",
        "message_role",
        "artifact_type",
        "artifact_status",
    ):
        assert f"DROP TYPE IF EXISTS {enum_name};" in sql
