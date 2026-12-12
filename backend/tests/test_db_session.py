"""Engine, session factory and the `get_db` dependency."""

from collections.abc import Iterator

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from nexusmind.api.app import create_app
from nexusmind.api.deps import DbSession
from nexusmind.core.config import Settings, TestSettings
from nexusmind.core.resources import AppResources
from nexusmind.db.base import Base
from nexusmind.db.models import User
from nexusmind.db.session import check_database, create_engine, create_session_factory


async def sqlite_resources(settings: Settings) -> AppResources:
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return AppResources(db_engine=engine, db_session_factory=create_session_factory(engine))


def build_router() -> APIRouter:
    router = APIRouter(prefix="/_test")

    @router.get("/one")
    async def one(db: DbSession) -> dict[str, int]:
        return {"value": (await db.execute(text("select 1"))).scalar_one()}

    @router.post("/add-without-commit")
    async def add_without_commit(db: DbSession) -> dict[str, bool]:
        db.add(User(name="Ada", email="ada@example.com"))
        await db.flush()
        return {"ok": True}

    @router.post("/add-with-commit")
    async def add_with_commit(db: DbSession) -> dict[str, bool]:
        db.add(User(name="Bob", email="bob@example.com"))
        await db.commit()
        return {"ok": True}

    @router.get("/count")
    async def count(db: DbSession) -> dict[str, int]:
        return {"users": (await db.execute(select(func.count()).select_from(User))).scalar_one()}

    return router


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(TestSettings(), resource_factory=sqlite_resources)
    app.include_router(build_router())
    with TestClient(app) as c:
        yield c


def test_get_db_gives_a_working_session(client: TestClient) -> None:
    assert client.get("/_test/one").json() == {"value": 1}


def test_changes_are_not_saved_unless_the_route_commits(client: TestClient) -> None:
    client.post("/_test/add-without-commit")
    assert client.get("/_test/count").json() == {"users": 0}


def test_committed_changes_are_saved(client: TestClient) -> None:
    client.post("/_test/add-with-commit")
    assert client.get("/_test/count").json() == {"users": 1}


async def test_check_database_passes_for_a_working_database() -> None:
    engine = create_engine("sqlite+aiosqlite://")
    await check_database(engine)
    await engine.dispose()


async def test_check_database_fails_when_the_database_is_unreachable() -> None:
    engine = create_engine("sqlite+aiosqlite:///no_such_folder/x.db")
    with pytest.raises(Exception, match="unable to open database file"):
        await check_database(engine)
    await engine.dispose()


async def test_resources_close_disposes_the_engine() -> None:
    disposed: list[bool] = []

    class FakeEngine:
        async def dispose(self) -> None:
            disposed.append(True)

    resources = AppResources(db_engine=FakeEngine())  # type: ignore[arg-type]
    await resources.close()
    assert disposed == [True]
