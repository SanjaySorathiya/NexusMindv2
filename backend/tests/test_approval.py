"""Does the question need a web search, and did the user say yes? No network."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from nexusmind.chat import approval
from nexusmind.chat.approval import question_for, read_reply, search_text


@pytest.mark.parametrize("text", ["yes", "Yes!", " YES, please. ", "ok", "sure", "go ahead", "y"])
def test_yes(text: str) -> None:
    assert read_reply(text) is True


@pytest.mark.parametrize("text", ["no", "No.", "no thanks", "No, thank you!", "nope", "n"])
def test_no(text: str) -> None:
    assert read_reply(text) is False


@pytest.mark.parametrize(
    "text", ["yes but search for cats", "What is DNS?", "no idea, what is it?", "", "?!", "ja"]
)
def test_anything_else_is_a_new_question(text: str) -> None:
    assert read_reply(text) is None


def test_the_question_shows_the_exact_search_text() -> None:
    assert (
        question_for("LangGraph latest version")
        == 'I can search the web for "LangGraph latest version". Reply yes or no.'
    )


class Model:
    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply
        self.messages: list[Any] = []

    async def ainvoke(self, messages: Any) -> Any:
        self.messages = messages
        if isinstance(self.reply, Exception):
            raise self.reply
        return SimpleNamespace(content=self.reply, usage_metadata=None)


async def _ask(reply: str | Exception) -> tuple[str | None, Model]:
    model: Any = Model(reply)
    history = [("user", "What is LangGraph?"), ("assistant", "A library.")]
    return await search_text(model, history, "latest version?", ["LangGraph is a library."]), model


async def test_the_model_sees_the_chat_and_the_passages() -> None:
    found, model = await _ask("LangGraph latest version")
    assert found == "LangGraph latest version"
    prompt = model.messages[1][1]
    assert "What is LangGraph?" in prompt
    assert "latest version?" in prompt
    assert "LangGraph is a library." in prompt


@pytest.mark.parametrize("reply", ["NO_SEARCH", "NO_SEARCH.", "", ' "" ', RuntimeError("down")])
async def test_no_search(reply: str | Exception) -> None:
    assert (await _ask(reply))[0] is None


async def test_the_search_text_is_one_short_line_without_quotes() -> None:
    assert (await _ask('"LangGraph\n  latest" version'))[0] == "LangGraph latest version"
    long = (await _ask("word " * 200))[0]
    assert long is not None
    assert len(long) <= approval.QUERY_CHARS


async def test_a_slow_model_means_no_search(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval, "TIMEOUT_SECONDS", 0.01)

    class Slow:
        async def ainvoke(self, messages: Any) -> Any:
            await asyncio.sleep(5)

    model: Any = Slow()
    assert await search_text(model, [], "q", []) is None
