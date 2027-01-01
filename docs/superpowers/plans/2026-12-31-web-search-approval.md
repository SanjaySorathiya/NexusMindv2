# 5.6 Web Search and Approval Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** The chat can search the web after the user says yes, and asks before a source is deleted.

**Architecture:** New graph steps (`decide_web`, `ask_web`, `search_web`) run between the source search and the answer. `ask_web` pauses the graph with `interrupt()`. The next message resumes it from the Postgres checkpoint.

**Tech Stack:** FastAPI, LangGraph, httpx, Next.js. No new dependency.

**Spec:** `docs/ENGINEERING_NOTES.md`, section 5.12, "5.6 Web search and approval".

## Global Constraints

- No commit or push. The user does it.
- Tavily: `basic` depth, 5 results, 10 s limit, no retry, only the search text is sent.
- Only results with an `https` link are kept.
- Question text: `I can search the web for "<search text>". Reply yes or no.`
- With the button off, the answers and the stream do not change.
- Logs hold types and counts, never user text.

## Review Focus

- "Yes" with no waiting question: a normal message, no search (Task 3).
- "Yes" refused by the message check (503): the question still waits (Task 3).
- "No" after an answer that failed after "yes": no web answer (Task 3).
- "Thanks!" with the button on: no question about the web (Task 3).
- A search text with a secret or unsafe words: never shown and never sent (Task 3).

---

### Task 1: Tavily client

**Files:** create `backend/src/nexusmind/rag/web_search.py`, modify `core/config.py`, test `tests/test_web_search.py`

**Produces:** `WebResult(title, url, text)`, `WebSearch(http, *, api_key, timeout).search(query) -> list[WebResult]`, `WebSearchError`, `web_citations_of(results) -> list[Citation]`, setting `tavily_timeout_seconds = 10.0`

- [x] Tests: the request body and header, `https` only, long text is cut, HTTP error, timeout and bad body raise `WebSearchError`, logs hold no search text
- [x] Code, then the tests pass

### Task 2: Prompt, decision and reply

**Files:** create `chat/approval.py`, modify `rag/prompt.py`, tests `tests/test_approval.py`, `tests/test_prompt.py`

**Produces:** `read_reply(text) -> bool | None`, `question_for(query) -> str`, `search_text(model, history, question, passages) -> str | None`, and `build_system_prompt(..., web_results=(), web_note=None, can_remember=False)` with `WEB_FAILED` and `WEB_UNAVAILABLE`

- [x] Tests: word list with case and punctuation, "yes but ..." is no reply, a failed model call gives None, `[W1]` blocks, notes, memory line only when memory is on
- [x] Code, then the tests pass

### Task 3: Graph, pause and resume

**Files:** modify `chat/graph.py`, `chat/turn.py`, `chat/service.py`, `chat/routes.py`, `chat/schemas.py`, `ingestion/checkpoints.py`, test `tests/test_chat.py` (it has the shared fakes)

**Consumes:** everything from Tasks 1 and 2. **Produces:** `CHAT_THREAD_PREFIX`, `find_pending(tools, conversation_id, approved)`

- [x] Tests: every row of the behaviour table in the spec, the Review Focus lines, quota, cache, Mem0, a source deleted during the pause, Retry without a second search
- [x] Code, then the tests pass

### Task 4: Cleanup of paused chats

**Files:** modify `worker/reaper.py`, `conversations/routes.py`, tests `tests/test_reaper.py`, `tests/test_conversations.py`

- [x] Tests: the thread goes with its conversation, the reaper deletes threads that are over 24 hours old or have no conversation, other prefixes stay
- [x] Code, then the tests pass

### Task 5: Delete pop-up

**Files:** modify `client/features/sources/components/sources-panel.tsx`

- [x] One source: "Are you sure you want to delete <source name>?" with Cancel and Delete
- [x] Selected sources: the pop-up lists the names
- [x] `npm run typecheck` passes

### Task 6: Check and document

- [x] All tests, `ruff check`, `ruff format --check`, `mypy`
- [x] Update `ENGINEERING_NOTES.md` and `TODO.md` with the manual check. Manual check passed 2026-12-31.
