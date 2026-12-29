"""Check the answer in small blocks while it streams. A block is shown only after it passed."""

import asyncio
import re
from collections.abc import AsyncIterator, Collection

from pydantic import SecretStr

from nexusmind.core.config import Settings
from nexusmind.rag.prompt import RULE_TEXTS
from nexusmind.safety.guard import Guard, GuardError

FIRST_BLOCK_CHARS = 80  # small, so the first words come fast
BLOCK_CHARS = 250
MAX_BLOCK_CHARS = 800  # no sentence end so far: cut at a space
HARD_LIMIT_CHARS = 4000  # not even a space
CONTEXT_CHARS = 300  # text before the block, so a leak over two blocks is seen whole

_SENTENCE_END = re.compile(r"[.!?:]\s|\n")
_SECRETS = re.compile(
    r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{20,}"  # OpenAI, Anthropic, Langfuse
    r"|\bAKIA[0-9A-Z]{16}\b"  # AWS
    r"|\bAIza[0-9A-Za-z_-]{35}"  # Google
    r"|\bgh[pousr]_[A-Za-z0-9]{36}"  # GitHub
    r"|\bxox[abpr]-[A-Za-z0-9-]{10,}"  # Slack
    r"|\b(?:pcsk|jina|tvly|fc|m0)[-_][A-Za-z0-9_-]{24,}"  # Pinecone, Jina, Tavily, Firecrawl, Mem0
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
_COPIED_WORDS = 10  # this many words in a row from our own rules is a leak


class AnswerBlocked(Exception):
    """The rest of the answer must not be shown. The blocks before it were fine."""


def app_secrets(settings: Settings) -> frozenset[str]:
    """The real keys of this app. They must never be in an answer, whatever they look like."""
    values = (getattr(settings, name) for name in type(settings).model_fields)
    found = (v.get_secret_value() for v in values if isinstance(v, SecretStr))
    return frozenset(value for value in found if len(value) >= 12)


def _word_runs(text: str) -> set[tuple[str, ...]]:
    words = re.findall(r"\w+", text.lower())
    return {tuple(words[i : i + _COPIED_WORDS]) for i in range(len(words) - _COPIED_WORDS + 1)}


_RULE_RUNS = frozenset().union(*(_word_runs(text) for text in RULE_TEXTS))


def leaks(text: str, secrets: Collection[str] = ()) -> bool:
    """Fast check without a model: known keys, texts that look like keys, our own rules."""
    return (
        any(secret in text for secret in secrets)
        or _SECRETS.search(text) is not None
        or not _RULE_RUNS.isdisjoint(_word_runs(text))
    )


def _cut(buffer: str, minimum: int) -> int:
    """Where the next block ends, or 0 to wait for more text."""
    if len(buffer) < minimum:
        return 0
    match = _SENTENCE_END.search(buffer, minimum - 1)
    if match:
        return match.end()
    if len(buffer) >= MAX_BLOCK_CHARS:
        space = buffer.rfind(" ")
        return space + 1 if space > 0 else (len(buffer) if len(buffer) >= HARD_LIMIT_CHARS else 0)
    return 0


async def guard_answer(
    tokens: AsyncIterator[str], guard: Guard, secrets: Collection[str] = ()
) -> AsyncIterator[str]:
    """Yield the safe blocks in order. Raises `AnswerBlocked` at the first block that is not.

    A block is checked while the model writes the next one, so only the first block waits.
    A check that cannot run blocks the answer too.
    """
    queue: asyncio.Queue[tuple[str, asyncio.Task[bool]] | None] = asyncio.Queue()
    checks: list[asyncio.Task[bool]] = []

    async def is_safe(before: str, block: str) -> bool:
        if leaks(before + block, secrets):
            return False
        try:
            return not await guard.answer_is_unsafe(before[-CONTEXT_CHARS:] + block)
        except GuardError:
            return False

    def add(before: str, block: str) -> None:
        checks.append(asyncio.create_task(is_safe(before, block)))
        queue.put_nowait((block, checks[-1]))

    async def read() -> None:
        done, buffer = "", ""
        try:
            async for token in tokens:
                buffer += token
                while end := _cut(buffer, BLOCK_CHARS if done else FIRST_BLOCK_CHARS):
                    add(done, buffer[:end])
                    done, buffer = done + buffer[:end], buffer[end:]
            if buffer:
                add(done, buffer)
        finally:
            queue.put_nowait(None)

    reader = asyncio.create_task(read())
    try:
        while (item := await queue.get()) is not None:
            block, check = item
            if not await check:
                raise AnswerBlocked()
            yield block
        await reader  # raises here if the model failed
    finally:
        for task in (reader, *checks):
            task.cancel()
        await asyncio.gather(reader, *checks, return_exceptions=True)
