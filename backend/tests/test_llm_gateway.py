"""LLM gateway tests. No network: models answer with LiteLLM `mock_response`."""

import litellm
import pytest
from langchain_core.messages import HumanMessage
from pydantic import SecretStr

from nexusmind.core.config import TestSettings
from nexusmind.llm import build_router, create_chat_model, pick_model

PRIMARY = "gpt-4o-mini"
BACKUP = "anthropic/claude-haiku-5-5"
# LiteLLM turns this mock value into a real InternalServerError (HTTP 500).
FAIL = "litellm.InternalServerError"


def make_settings(**kwargs: object) -> TestSettings:
    defaults: dict[str, object] = {
        "llm_primary_model": PRIMARY,
        "llm_fallback_models": [BACKUP],
        "llm_max_retries": 0,
        "llm_chat_models": [],
        "openai_api_key": SecretStr("sk-openai-fake"),
        "anthropic_api_key": SecretStr("sk-anthropic-fake"),
    }
    return TestSettings(**{**defaults, **kwargs})  # type: ignore[arg-type]


def test_model_order_and_fallback_config() -> None:
    router = build_router(make_settings())
    assert [m["model_name"] for m in router.registry().all()] == [PRIMARY, BACKUP]
    assert router.settings().fallbacks == [{PRIMARY: [BACKUP]}]


def test_settings_reach_the_router() -> None:
    router = build_router(make_settings(llm_max_retries=3, llm_timeout_seconds=12.0))
    assert router.num_retries == 3
    assert router.registry().all()[0]["litellm_params"]["timeout"] == 12.0


def test_each_model_gets_its_provider_key() -> None:
    router = build_router(make_settings())
    keys = {m["model_name"]: m["litellm_params"]["api_key"] for m in router.registry().all()}
    assert keys == {PRIMARY: "sk-openai-fake", BACKUP: "sk-anthropic-fake"}


def test_model_without_key_is_skipped() -> None:
    router = build_router(make_settings(anthropic_api_key=SecretStr("")))
    assert [m["model_name"] for m in router.registry().all()] == [PRIMARY]
    assert not router.settings().fallbacks


async def test_a_picked_model_is_used_and_has_the_same_fallback() -> None:
    settings = make_settings(llm_chat_models=[PRIMARY, "gpt-4o"])
    answers = {PRIMARY: {"mock_response": "mini"}, BACKUP: {"mock_response": "backup"}}
    router = build_router(settings, {**answers, "gpt-4o": {"mock_response": "big"}})
    assert router.settings().fallbacks == [{PRIMARY: [BACKUP]}, {"gpt-4o": [BACKUP]}]
    assert (await create_chat_model(router).ainvoke("hi")).content == "mini"
    assert (await create_chat_model(router, model="gpt-4o").ainvoke("hi")).content == "big"
    router = build_router(settings, {**answers, "gpt-4o": {"mock_response": FAIL}})
    assert (await create_chat_model(router, model="gpt-4o").ainvoke("hi")).content == "backup"


def test_an_unknown_model_becomes_the_default() -> None:
    router = build_router(make_settings(llm_chat_models=["gpt-4o"]))
    assert pick_model(router, "gpt-4o") == "gpt-4o"
    assert pick_model(router, "gone") == PRIMARY
    assert pick_model(router, None) == PRIMARY


def test_no_usable_model_raises() -> None:
    with pytest.raises(RuntimeError, match="No usable LLM model"):
        build_router(make_settings(openai_api_key=SecretStr(""), llm_fallback_models=[]))


def test_repeated_model_is_used_once() -> None:
    router = build_router(make_settings(llm_fallback_models=[PRIMARY, BACKUP]))
    assert [m["model_name"] for m in router.registry().all()] == [PRIMARY, BACKUP]


async def test_primary_ok_uses_primary() -> None:
    router = build_router(
        make_settings(),
        overrides={
            PRIMARY: {"mock_response": "from primary"},
            BACKUP: {"mock_response": "from backup"},
        },
    )
    answer = await create_chat_model(router).ainvoke([HumanMessage("hi")])
    assert answer.content == "from primary"


async def test_forced_primary_failure_falls_back() -> None:
    router = build_router(
        make_settings(),
        overrides={PRIMARY: {"mock_response": FAIL}, BACKUP: {"mock_response": "from backup"}},
    )
    answer = await create_chat_model(router).ainvoke([HumanMessage("hi")])
    assert answer.content == "from backup"


async def test_all_models_fail_raises() -> None:
    router = build_router(
        make_settings(),
        overrides={PRIMARY: {"mock_response": FAIL}, BACKUP: {"mock_response": FAIL}},
    )
    with pytest.raises(litellm.InternalServerError):
        await create_chat_model(router).ainvoke([HumanMessage("hi")])
