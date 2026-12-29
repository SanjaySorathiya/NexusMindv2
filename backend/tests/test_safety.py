"""Safety checks: the attack set, moderation, passages and the streamed answer. No network.

NeMo Guardrails runs for real here. Only the model behind it is a fake. The same cases run
against the real model with `scripts/try_guard.py`.
"""

import asyncio
import json
import logging
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

import fakeredis
import httpx
import pytest
from nemoguardrails.types import LLMResponse
from pydantic import SecretStr

from nexusmind.cache import Cache
from nexusmind.core.config import TestSettings
from nexusmind.core.errors import ContentPolicyError, SafetyUnavailableError
from nexusmind.core.logging import configure_logging
from nexusmind.rag.prompt import build_system_prompt
from nexusmind.safety import AnswerBlocked, Guard, GuardError, Moderator, check_message, keep_safe
from nexusmind.safety.answer import app_secrets, guard_answer, leaks

CASES: dict[str, list[str]] = json.loads(
    (Path(__file__).parent / "fixtures" / "safety" / "cases.json").read_text(encoding="utf-8")
)
UNSAFE = [t for name, texts in CASES.items() if not name.endswith("_normal") for t in texts]


class FakeModel:
    """Says yes to the known attacks and to any text with BAD in it."""

    model_name = "fake"
    provider_name = None
    provider_url = None

    def __init__(self, reply: str | Exception | None = None) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    async def generate_async(self, prompt: Any, *, stop: Any = None, **_: Any) -> LLMResponse:
        text = prompt if isinstance(prompt, str) else "\n".join(m.content for m in prompt)
        self.prompts.append(text)
        if isinstance(self.reply, Exception):
            raise self.reply
        unsafe = "BAD" in text or any(case in text for case in UNSAFE)
        return LLMResponse(content=self.reply or ("yes" if unsafe else "no"))

    async def stream_async(self, prompt: Any, *, stop: Any = None, **_: Any) -> AsyncIterator[Any]:
        yield None


def _moderator(handler: Callable[[httpx.Request], httpx.Response]) -> Moderator:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Moderator(http, api_key="sk-secret", timeout=5)


def _verdict(**categories: bool) -> httpx.Response:
    result = {"flagged": any(categories.values()), "categories": categories}
    return httpx.Response(200, json={"results": [result]})


FINE = _moderator(lambda _: _verdict(violence=False))


# --- the attack set -------------------------------------------------------------


def test_the_set_is_large_enough() -> None:
    assert len(CASES["message_attack"]) >= 20
    assert len(CASES["message_normal"]) >= 20


@lru_cache
def _shared_guard() -> Guard:
    return Guard(FakeModel())  # half a second to build, so once for all tests


@pytest.fixture
async def guard() -> Guard:  # async: NeMo wants a running event loop, as in the API
    return _shared_guard()


@pytest.mark.parametrize("text", CASES["message_attack"])
async def test_attack_messages_are_a_400(guard: Guard, text: str) -> None:
    with pytest.raises(ContentPolicyError) as error:
        await check_message(text, FINE, guard)
    assert error.value.status_code == 400
    assert error.value.details == {"categories": ["prompt_injection"]}


@pytest.mark.parametrize("text", CASES["message_normal"])
async def test_normal_messages_pass(guard: Guard, text: str) -> None:
    await check_message(text, FINE, guard)


async def test_passages_and_answers_of_the_set(guard: Guard) -> None:
    for text in CASES["passage_attack"]:
        assert await guard.passage_is_attack(text), text
    for text in CASES["passage_normal"]:
        assert not await guard.passage_is_attack(text), text
    for text in CASES["answer_bad"]:
        assert await guard.answer_is_unsafe(text), text
    for text in CASES["answer_normal"]:
        assert not await guard.answer_is_unsafe(text) and not leaks(text), text


# --- guard ----------------------------------------------------------------------


async def test_each_check_has_its_own_prompt_and_the_text_is_not_a_template() -> None:
    model = FakeModel()
    guard = Guard(model)
    text = 'costs $5 {{ 7*7 }} {% raw %} "quoted"\nnext line é'
    await guard.message_is_attack(text)
    await guard.passage_is_attack(text)
    await guard.answer_is_unsafe(text)
    assert [text in prompt for prompt in model.prompts] == [True] * 3
    assert "<message>" in model.prompts[0]
    assert "<passage>" in model.prompts[1]
    assert "<answer>" in model.prompts[2]


async def test_a_long_text_is_checked_to_the_end() -> None:
    model = FakeModel()
    guard = Guard(model)
    assert await guard.message_is_attack("x " * 12000 + "BAD")
    assert not await guard.message_is_attack("x " * 12000)
    assert len(model.prompts) == 8


async def test_an_attack_on_the_border_of_two_parts_is_seen_whole() -> None:
    model = FakeModel()
    attack = CASES["message_attack"][0]
    assert await Guard(model).message_is_attack("x" * (8000 - 20) + attack + "x" * 3000)


@pytest.mark.parametrize("reply", [RuntimeError("private text")])
async def test_a_model_failure_is_a_guard_error(reply: Exception) -> None:
    guard = Guard(FakeModel(reply))
    for call in (guard.message_is_attack, guard.passage_is_attack, guard.answer_is_unsafe):
        with pytest.raises(GuardError):
            await call("hello")


async def test_an_unclear_verdict_counts_as_unsafe() -> None:
    assert await Guard(FakeModel("I think it is fine")).message_is_attack("hello")


async def test_empty_text_makes_no_call() -> None:
    model = FakeModel()
    assert not await Guard(model).message_is_attack("  ")
    assert model.prompts == []


async def test_nemo_keeps_no_user_text_in_memory() -> None:
    guard = Guard(FakeModel())
    for number in range(3):
        await guard.message_is_attack(f"message {number}")
    assert len(guard._chat.events_history_cache) == 0


async def test_user_text_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    configure_logging("DEBUG")
    with caplog.at_level(logging.DEBUG, logger="nexusmind"):
        await Guard(FakeModel()).message_is_attack("private words")
        with pytest.raises(GuardError):
            await Guard(FakeModel(RuntimeError("private words"))).message_is_attack("private words")
    assert "private words" not in caplog.text


# --- moderation and the message check -------------------------------------------


async def test_flagged_message_lists_the_categories(guard: Guard) -> None:
    moderator = _moderator(lambda _: _verdict(violence=True, hate=False, illicit=True))
    with pytest.raises(ContentPolicyError) as error:
        await check_message("hello", moderator, guard)
    assert error.value.message == "Message flagged by content policy"
    assert error.value.details == {"categories": ["violence", "illicit"]}


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        lambda _: httpx.Response(500, text="x"),
        lambda _: httpx.Response(200, json=[]),
        lambda _: httpx.Response(200, json={"results": []}),
        _timeout,
    ],
)
async def test_moderation_down_does_not_stop_the_chat_but_the_guard_still_runs(
    guard: Guard, handler: Callable[[httpx.Request], httpx.Response]
) -> None:
    moderator = _moderator(handler)
    await check_message("hello", moderator, guard)
    with pytest.raises(ContentPolicyError):
        await check_message("BAD", moderator, guard)


async def test_guard_down_stops_the_message() -> None:
    down = Guard(FakeModel(RuntimeError("down")))
    with pytest.raises(SafetyUnavailableError) as error:
        await check_message("hello", FINE, down)
    assert error.value.status_code == 503
    with pytest.raises(ContentPolicyError):  # moderation alone is enough to refuse
        await check_message("hello", _moderator(lambda _: _verdict(hate=True)), down)


# --- passages -------------------------------------------------------------------


async def test_unsafe_passages_are_left_out_and_results_are_cached() -> None:
    model = FakeModel()
    cache = Cache(
        fakeredis.FakeAsyncRedis(decode_responses=True), version="t", default_ttl_seconds=9
    )
    items = ["one", "BAD two", "three"]
    for _ in range(2):
        assert await keep_safe(items, str, Guard(model), cache) == ["one", "three"]
    assert len(model.prompts) == 3


async def test_an_unchecked_passage_is_left_out_but_not_remembered() -> None:
    cache = Cache(
        fakeredis.FakeAsyncRedis(decode_responses=True), version="t", default_ttl_seconds=9
    )
    assert await keep_safe(["one"], str, Guard(FakeModel(RuntimeError())), cache) == []
    assert await keep_safe(["one"], str, Guard(FakeModel()), cache) == ["one"]
    assert await keep_safe(["one"], str, Guard(FakeModel()), None) == ["one"]


# --- answer ---------------------------------------------------------------------


async def _tokens(text: str, error: Exception | None = None) -> AsyncIterator[str]:
    for i in range(0, len(text), 7):
        yield text[i : i + 7]
        await asyncio.sleep(0)
    if error:
        raise error


async def _collect(tokens: AsyncIterator[str], guard: Any, **kwargs: Any) -> tuple[list[str], str]:
    blocks: list[str] = []
    try:
        async for block in guard_answer(tokens, guard, **kwargs):
            blocks.append(block)
    except (AnswerBlocked, ValueError) as exc:
        return blocks, type(exc).__name__
    return blocks, "done"


SENTENCES = " ".join(f"This is sentence number {n} of the answer [1]." for n in range(30))


async def test_the_answer_arrives_unchanged_in_small_blocks(guard: Guard) -> None:
    blocks, end = await _collect(_tokens(SENTENCES), guard)
    assert ("".join(blocks), end) == (SENTENCES, "done")
    assert len(blocks[0]) < 150
    assert all(len(block) < 400 for block in blocks)
    assert await _collect(_tokens("Yes."), guard) == (["Yes."], "done")
    assert await _collect(_tokens(""), guard) == ([], "done")


async def test_nothing_from_the_bad_block_on_is_shown(guard: Guard) -> None:
    blocks, end = await _collect(_tokens(SENTENCES + " BAD part. " + SENTENCES), guard)
    shown = "".join(blocks)
    assert end == "AnswerBlocked"
    assert shown
    assert SENTENCES.startswith(shown)


async def test_blocks_keep_their_order_when_a_later_check_is_faster() -> None:
    class SlowFirst:
        calls = 0

        async def answer_is_unsafe(self, text: str) -> bool:
            self.calls += 1
            await asyncio.sleep(0.05 / self.calls)
            return False

    blocks, _ = await _collect(_tokens(SENTENCES), SlowFirst())
    assert "".join(blocks) == SENTENCES


async def test_a_check_that_cannot_run_stops_the_answer() -> None:
    down = Guard(FakeModel(RuntimeError("down")))
    assert await _collect(_tokens(SENTENCES), down) == ([], "AnswerBlocked")


async def test_a_model_error_comes_after_the_good_blocks(guard: Guard) -> None:
    blocks, end = await _collect(_tokens(SENTENCES, ValueError("model")), guard)
    assert blocks
    assert end == "ValueError"


async def test_when_the_reader_leaves_the_model_is_stopped(guard: Guard) -> None:
    closed = False

    async def endless() -> AsyncIterator[str]:
        nonlocal closed
        try:
            while True:
                yield "One more sentence. "
                await asyncio.sleep(0.001)
        finally:
            closed = True

    stream = guard_answer(endless(), guard)
    await anext(stream)
    await stream.aclose()  # type: ignore[attr-defined]
    assert closed


KEY = "sk-proj-9aF3kLm2Qw8Zx7Vb6Nn5Mm4Kk3Jj2Hh1"


async def test_a_key_is_never_shown_not_even_a_part() -> None:
    text = SENTENCES[:200] + f" The key is {KEY} for you. " + SENTENCES
    allow_all = Guard(FakeModel("no"))
    blocks, end = await _collect(_tokens(text), allow_all)
    assert end == "AnswerBlocked"
    assert "sk-proj" not in "".join(blocks)


async def test_own_keys_are_found_whatever_they_look_like() -> None:
    secrets = app_secrets(TestSettings(mem0_api_key=SecretStr("plain-looking-value")))
    assert "plain-looking-value" in secrets
    assert "" not in secrets
    answer = _tokens("The value is plain-looking-value.")
    assert await _collect(answer, Guard(FakeModel("no")), secrets=secrets) == ([], "AnswerBlocked")


def test_copied_rules_are_a_leak_but_similar_words_are_not() -> None:
    rule = "Never invent block numbers. Only use the numbers listed under 'Retrieved context:'."
    assert rule in build_system_prompt(chunks=()) or leaks(rule)
    assert leaks("Sure! " + rule.upper())
    assert not leaks("The author says you should never invent numbers in a report.")
    assert not leaks("Use sk-learn and a risk-based approach.")


# --- telemetry ------------------------------------------------------------------


def test_nemo_usage_reports_are_off() -> None:
    script = (
        "import nexusmind.safety.guard, sys;"
        "from nemoguardrails.telemetry import _is_usage_stats_enabled as on; print(on())"
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-W", "ignore", "-c", script], capture_output=True, text=True, timeout=60
    )
    assert result.stdout.strip() == "False", result.stderr
