# Contract fixtures (old Express server, captured 2026-12-04)

Phase 0 output of `docs/TODO.md`. These files freeze the API contract of the old Express + Prisma server, so the FastAPI backend can be tested against it. Behaviour notes for the old app are in `docs/OLD_VERSION_NOTES.md`.

Recorded from the running old server (`http://localhost:8080`) with a real session, then redacted (emails, names, tokens, user ids, CV text). One JSON file per route group. Each file is a list of entries with `name`, `request` (method, path, body) and `response` (status, headers, body).

| File | Contents |
| --- | --- |
| `health.json`, `auth.json`, `user.json` | health, auth routes and 401 checks, quota (including `usage` after a run) |
| `workspaces.json`, `sources.json`, `conversations.json`, `artifacts.json`, `memory.json` | success and error cases for every route group |
| `chat_stream_turn.meta.json`, `chat_stream_turn.txt` | request, headers and the raw AI SDK UI message stream (SSE) of one chat turn |
| `schema.prisma` | reference data model, copied unchanged from the old server |

## How the new backend uses these

- **Phase 3 to 6** (workspaces, sources, chat, artifacts): status codes, body shapes and error shapes must match the entries here.
- **Phase 7.3** (quality gates): the FastAPI chat stream is compared with `chat_stream_turn.txt` in a contract test.
- **Phase 1 and 4** (database): `schema.prisma` is the reference when porting the models to SQLAlchemy.
- **Not copied:** known old-server bugs (see below). The new backend returns the correct status instead.

## Conventions

- Ids and paths: entries use real ids from the capture (`cmx...`) or the placeholder `ws-fixture-temp` (a temporary workspace used to record the PDF, YouTube, website, artifact and not-found cases). Treat ids as examples, not fixed values.
- Redacted values: user ids, emails, tokens, OAuth client id, state and PKCE values, memory text and ids. Placeholders such as `<new conversation id>` and `{workspaceId}` mark values that change per run.
- Long lists are truncated in the file where the entry name says so.
- Error shape: `{ error: string, details?: ... }`. Validation: 400 `{ error: "Validation failed", details: { field: [msgs] } }`.
- `DELETE` routes return 204 with no body. `GET /api/auth/get-session` returns `null` (status 200) when not signed in.

## Coverage

All 36 routes of the old server have at least one entry (checked by script on 2026-12-07): 2 health, 4 auth, 1 user, 5 workspaces, 9 sources, 5 conversations, 4 artifacts, 6 memory.

| Area | Recorded |
| --- | --- |
| Auth | get-session (with and without cookie), sign-in social, bad provider, callback without state, sign-out, 401 on protected routes |
| Workspaces | list, get, create, update, delete, validation errors (missing title, bad `defaultModel`, empty PATCH), 404 |
| Sources | text, Markdown, PDF (success, wrong type, missing file), website, YouTube (success and no transcript), list filters, polling PENDING to READY, retry on READY (400), single and bulk delete, 404 |
| Conversations | create, list, messages (before and after a turn), delete, validation error, moderation 400 with `details.categories`, 404 |
| Artifacts | all six types (SUMMARY, TAKEAWAYS, FLASHCARDS, QUIZ, MINDMAP, REPORT) created and read as READY, polling, list, delete, validation error, 404 |
| Memory | list, search, create, get, update, delete, validation errors |
| Quota | `usage`, `limit`, `isExhausted` |

## Chat stream notes

- Protocol: AI SDK UI message stream v1 (`x-vercel-ai-ui-message-stream: v1`, `text/event-stream`), ends with `data: [DONE]`.
- Event order: `start`, `start-step`, `text-start`, many `text-delta`, `text-end`, `finish-step`, `finish`, `[DONE]`.
- `messageMetadata.citations` is sent on `start`, `finish` and again in a `message-metadata` event before and after every delta (105 `message-metadata` events and 101 `text-delta` events in the recorded turn). The new backend must match this.
- `X-Conversation-Id` header is returned for a new conversation (no `conversationId` in the body).
- The recorded request has `model`, `webSearch` and `messages` in the AI SDK `parts` format.

## Observed behaviour and gaps

- **Old-server bugs, do not copy.** Mem0 returns no record at once, so the code throws: `POST /api/memories` and `PATCH /api/memories/:id` return 500 even though the change is saved. `GET /api/memories/:id` after delete returns 500, not 404. The new backend returns 201, 200 and 404.
- Auth: `sign-in/social` returns `{ url, redirect: true }` with the Google URL (client id, state and PKCE values redacted). Bad provider returns 404 `{ message, code: "PROVIDER_NOT_FOUND" }`. Callback without state returns 302 to `/api/auth/error?error=state_not_found`. `sign-out` returns `{ success: true }`.
- Website import (Firecrawl) is recorded as success: 201 with a `PENDING` source, then `READY` on poll.
- Not captured live, derived from code: 402 quota error (`{ error: "Token quota exceeded", details: { usage, limit } }`), retry success on a FAILED source (sets PENDING and queues a job).
- The deleted-source Pinecone vector leak (`docs/OLD_VERSION_NOTES.md` issue 16) is not visible in these fixtures. The new backend needs its own test for it (Phase 4.4).
- `/api/inngest` is the job queue endpoint of the old stack. It is not part of the API contract and is not recorded. New endpoints (Google Drive source, `GET /api/user/export`, `DELETE /api/user`) have no old fixtures.
