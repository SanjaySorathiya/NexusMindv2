"""Declarative base and column types shared by all models."""

from sqlalchemy import JSON, MetaData, String
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase

# Stable constraint names. Alembic needs them to drop or change constraints later.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


# JSONB on Postgres. Plain JSON elsewhere (the tests use SQLite).
JsonType = JSON().with_variant(JSONB(), "postgresql")

# A native text[] on Postgres. A JSON list elsewhere.
StringListType = JSON().with_variant(ARRAY(String()), "postgresql")
