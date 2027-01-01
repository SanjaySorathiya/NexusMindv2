# NexusMind v2: Engineering Notes

Reference details for the FastAPI rebuild. The task checklist lives in `TODO.md`. Old app behaviour lives in `OLD_VERSION_NOTES.md`.

Last updated: 2026-12-31 (Phases 0 to 5 done, manual checks passed). Resume at Phase 6 in `TODO.md`.

---

## 1. Goal

Rebuild the Express + Prisma backend in Python (FastAPI) with the same features and the same API contract, and add AI engineering upgrades. The Next.js client stays unchanged.

Target roles: AI Engineer, Forward Deployed Engineer. Priority is speed: build parity first, add each upgrade inside its phase.

---

## 2. Locked Decisions

| Area | Decision |
| --- | --- |
| Streaming | Emit the Vercel AI SDK UI message stream protocol |
| Services | Two services from one Python package: `api` (FastAPI) and `worker` (Kafka consumer) |
| Background jobs | Kafka (KRaft locally, AWS MSK with mTLS in the cloud). Replaces Inngest. Celery is not used. |
| Kafka client | `aiokafka` (async, supports SSL and mTLS) |
| Cache and rate limits | Redis |
| Session | httpOnly cookie session issued by FastAPI |
| Google sign-in | Authlib (Google OAuth) in FastAPI |
| Auth API shape | Mimic the Better Auth endpoints the client uses, so `client/lib/auth-client.ts` stays unchanged |
| RAG tuning | Token-based chunks, top-k about 20, keep the best 5 to 8, multi-provider models (not strict parity) |
| Retrieval | Hybrid search (Pinecone dense plus sparse) and a Jina reranker. One Pinecone document index holds both (decision 2026-12-24, replaces the two-index plan of 2026-12-20). Pinecone makes the sparse vectors with the hosted `pinecone-sparse-english-v0`. |
| Embeddings | OpenAI by default, Jina embeddings as a setting. Index dimension follows the chosen model. |
| API base | Same `/api/...` routes, via Next.js rewrite (same origin) |
| Vector DB | Pinecone, one namespace per workspace |
| Agents | LangGraph only (no Pydantic AI) |
| LLM | Multi-provider through LangChain, routed by the LiteLLM SDK Router (in-process) with fallback models. Replaces Portkey. |
| Guardrails | OpenAI moderation plus NVIDIA NeMo Guardrails, with prompt-injection tests |
| ORM | SQLAlchemy 2 + Alembic |
| PDF extraction | pypdf (BSD) |
| Memory | Mem0, called with httpx (decision 2026-12-29, replaces the Python SDK) |
| Web search | Tavily (opt-in) |
| Other services | Firecrawl, Cloudinary, OpenAI (Python SDKs) |
| Connector | Google Drive (one connector), moved to Phase 11 (decision 2026-12-20) |
| Observability | OpenTelemetry, Langfuse and Logfire |
| Evals | Ragas |
| Security | OWASP Top 10 checklist, SAST and SCA in CI |
| Privacy | GDPR: delete and export user data |
| Data | Fresh start (no data migration) |
| Deploy | Docker Compose (`api`, `worker`, Kafka, Redis, Postgres). AWS guide with MSK and mTLS. |
| Testing | pytest, GitHub Actions CI |
| HTTP client | httpx only |

**Out of scope:** fine-tuning (Unsloth, LoRA, QLoRA), MLflow, DVC, Weights & Biases, MySQL, PHP, Elasticsearch.

---

## 3. Target API Parity (from the old Express routes)

| Group | Endpoints |
| --- | --- |
| Health | `GET /`, `GET /health` |
| User | `GET /api/user/quota` |
| Workspaces | `GET /`, `POST /`, `GET /:workspaceId`, `PATCH /:workspaceId`, `DELETE /:workspaceId` |
| Sources | `GET /`, `POST /bulk-delete`, `POST /text-markdown`, `POST /pdf`, `POST /website`, `POST /youtube`, `POST /:sourceId/retry`, `GET /:sourceId`, `DELETE /:sourceId` |
| Conversations | `GET /`, `POST /`, `POST /messages` (stream), `GET /:conversationId/messages`, `DELETE /:conversationId` |
| Artifacts | `GET /`, `POST /`, `GET /:artifactId`, `DELETE /:artifactId` |
| Memory | `GET /`, `GET /search`, `POST /`, `GET /:memoryId`, `PATCH /:memoryId`, `DELETE /:memoryId` |
| Auth (Better Auth shape) | `GET /api/auth/get-session`, `POST /api/auth/sign-in/social`, `GET /api/auth/callback/google`, `POST /api/auth/sign-out` |

New endpoints (not in the old app):

| Group | Endpoints |
| --- | --- |
| Google Drive source (Phase 11) | `POST /api/workspaces/:workspaceId/sources/google-drive` |
| GDPR | `GET /api/user/export`, `DELETE /api/user` |

Contract fixtures: `backend/tests/fixtures/contract/` (see its `README.md`).

---

## 4. Local Environment

Old and new versions run side by side.

| Item | Old (v1) | New (v2) |
| --- | --- | --- |
| API port | 8080 | 8081 |
| Postgres | container `nexusmind-postgres`, port 5435 | compose service `postgres`, port 5436 |
| Redis | none | port 6380 |
| Kafka | none | port 9092 (inside compose: `kafka:19092`) |
| Pinecone index | `nexusmind` | `nmv2local` |
| Docker project | none | `nexusmindv2` |

- Start the whole v2 stack from `backend/`: `docker compose up --build --wait`.
- `backend/.env` needs real `OPENAI_API_KEY` and `PINECONE_API_KEY`. `ANTHROPIC_API_KEY` is optional (fallback model).
- Inside compose, the service addresses override the values in `.env`.

---

## 5. Phase 1 Implementation Notes

### 5.1 Project and configuration

- `uv`, Python 3.12, ruff (lint and format), mypy strict.
- One `Settings` class (`core/config.py`) with `LocalSettings`, `TestSettings`, `ProductionSettings`, picked by `APP_ENV`. `ProductionSettings` refuses unsafe defaults.
- Strict startup: the app fails fast if `OPENAI_API_KEY` or `PINECONE_API_KEY` is empty, or if Postgres, Redis or Kafka is down. Tests skip this with a fake resource factory.

### 5.2 FastAPI skeleton and errors

- App factory `create_app(settings, resource_factory)`. `lifespan` opens and closes the shared clients (`AppResources`).
- Middleware: request ID (outermost), CORS (exposes `X-Conversation-Id` and `X-Request-ID`), GZip.
- One error shape: `{ "error": message, "details"?: ... }`. Validation errors give 400 with field errors grouped like zod `flattenError().fieldErrors`.
- Known gaps: message wording differs from zod (shape matches). 500 responses have no `X-Request-ID` header (revisit in Phase 7).

### 5.3 Database

- Files: `db/base.py`, `db/models.py`, `db/session.py`, `db/seed.py`, `api/deps.py`, `alembic.ini`, `migrations/`.
- Table names stay as in Prisma (`user`, `session`, `source_chunk`, ...). Columns are snake_case. IDs are UUID strings made in Python. Times are timezone-aware.
- `GOOGLE_DRIVE` is in the source type enum already, so Phase 4 needs no enum change.
- The Prisma `Verification` table is not ported (Better Auth email flows only). Phase 2 can add a table if Authlib needs one.
- Prisma default model typo `gpt-40-mini` is fixed to `gpt-4o-mini`.
- `get_db`: one session per request, no auto-commit. Routes call `await db.commit()`. Uncommitted work is rolled back.
- Relationships use `lazy="raise"`: load them on purpose with `selectinload`.
- Tests use in-memory SQLite (`aiosqlite`). The migration is also checked offline against the Postgres dialect. `alembic check` is clean on a real Postgres.
- Seed: fixed demo user `demo-user` and workspace `demo-workspace`, idempotent.

### 5.4 LLM gateway

- Files: `llm/gateway.py`, `llm/__init__.py`.
- Chain: primary `gpt-4o-mini`, fallback `anthropic/claude-haiku-5-5` (second provider). A model whose provider has no key is skipped with a warning. No usable model means startup fails.
- `build_router(settings, overrides)` builds the LiteLLM Router. `create_chat_model(router)` returns `ChatLiteLLMRouter`. Stored in `AppResources.llm_router`.
- Fallback format: `fallbacks=[{primary: [fallback, ...]}]`. `LLM_MAX_RETRIES` run on the same model first, then the next model runs. `LLM_TIMEOUT_SECONDS` per call.
- Tests use `mock_response="litellm.InternalServerError"` (no network). They prove the fallback answers and that an error is raised when all models fail.
- Later option: a LiteLLM proxy container with the same model order. Only the factory changes.

LiteLLM security rules (checked 2026-12-12):

- Exact pins: `litellm==1.111.1`, `langchain-litellm==0.12.0`.
- Never use `litellm` 1.82.7 or 1.82.8 (malicious releases, PyPI supply chain attack, 24 March 2026).
- Install from the lockfile only (`uv sync --frozen`) in CI and Docker.
- Bump rule: read the changelog, wait about 2 weeks after a release, run tests, then bump.
- Keep LiteLLM only inside the factory. If trust drops, swap it for LangChain `with_fallbacks()` over native provider classes.

LiteLLM gotchas found:

- Importing `litellm` loads `.env` into `os.environ` (DEV mode). Fixed with `LITELLM_MODE=PRODUCTION`.
- It downloads a model price list from GitHub at startup. Fixed with `LITELLM_LOCAL_MODEL_COST_MAP=True`.
- Both are set in `nexusmind/__init__.py` (since 2026-12-27) and `tests/conftest.py`, before litellm is imported. They were in `llm/__init__.py`, but `core/resources.py` imported litellm earlier, so they had no effect in `api` and `worker`. `tests/test_litellm_env.py` guards the order.
- `Router.model_list` is deprecated. Use `router.registry().all()`.
- Very noisy at DEBUG. `configure_logging` keeps LiteLLM at WARNING.

### 5.5 Redis cache

- Files: `cache/redis_cache.py`, `cache/__init__.py`.
- Key: `nexusmind:<CACHE_VERSION>:<namespace>:<parts>`. Values are JSON. Every value has a TTL.
- Methods: `get`, `set`, `delete`, `get_or_set` (returns `(value, hit)`). `None` is never cached.
- Fail-open: a Redis error is logged. A read is a miss, a write is skipped.
- `llm_cache_key(...)`: workspace, source version, model and a hash of the question (no question text in the key). Used in Phase 5 and 6. The source version must change whenever a source changes.
- Tests use `fakeredis`.

### 5.6 Service layout

- One package `nexusmind`, two commands: `nexusmind-api` (uvicorn, app factory) and `nexusmind-worker`. Both use the same settings and `open_resources`.
- Settings: `HOST` (default `127.0.0.1`, `0.0.0.0` in Docker), `WORKER_HEARTBEAT_FILE`, `WORKER_HEARTBEAT_SECONDS`.
- The worker touches a heartbeat file and stops cleanly on Ctrl+C or SIGTERM. Since 4.5 it runs the Kafka consumers and the stale-job reaper (section 5.11).
- Worker healthcheck: `python -m nexusmind.worker.healthcheck` (exit 0 if the heartbeat is fresh).

### 5.7 Docker

- Files: `backend/Dockerfile`, `backend/docker-compose.yml`, `backend/.dockerignore`.
- Dockerfile: two stages, uv `0.9`, `uv sync --frozen --no-dev --no-editable`, non-root user `app` (uid 10001). `.env` is excluded from the image.
- One-shot `migrate` service: `alembic upgrade head`, then the seed. `api` and `worker` wait for it.
- Healthchecks: postgres `pg_isready`, redis `ping`, kafka broker API check, api `/health`, worker heartbeat.
- Kafka: single node KRaft (`apache/kafka:4.0.0`), internal and host listeners.
- Image size: 907 MB on disk, about 198 MB compressed. `.venv` is 538 MB, LiteLLM alone 212 MB. Decision: do not shrink now (low gain, real risk).

### 5.8 CI

- File: `.github/workflows/backend-ci.yml`. Jobs: `checks` (uv sync --frozen, ruff, format check, mypy, pytest), `audit` (pip-audit on locked production dependencies), `docker` (compose config check, image build, not pushed).
- Runs on push to `main`, pull requests, weekly (Monday) and by hand.
- Safety: read-only token, checkout keeps no credentials, actions pinned to full commit SHAs (checkout v7.0.1, setup-uv v10.4.2).
- SAST (CodeQL or Semgrep) and image scanning come in Phase 8.

---

### 5.9 Phase 2 Authentication (done)

- Files: `auth/sessions.py` (cookie and session rows), `auth/google.py` (Authlib client), `auth/routes.py` (Better Auth compatible routes), `auth/deps.py` (`CurrentUser`, `require_auth`, `OwnedWorkspace`), `api/routers/user.py` (quota).
- Session cookie: `better-auth.session_token`, value `<random token>.<HMAC-SHA256 signature>`, signed with `AUTH_SECRET`. Flags: HttpOnly, SameSite=Lax, path `/`, Secure only in production (`cookie_secure`).
- The `session` table stores the SHA-256 hash of the token, never the raw token. Each sign-in creates a new row and revokes the old one. Sign-out deletes the row. Lifetime is `SESSION_TTL_SECONDS` (default 7 days).
- Expired rows are deleted by the worker reaper (since 4.5).
- Google OAuth: Authlib 1.9.11 (pinned; 1.9.12 skipped because it is too new and only changes OAuth 1). Callback path stays `/api/auth/callback/google`, built from `AUTH_URL`. Only verified Google emails are accepted. Users are matched by the Google account first, then by email. The `account` row links the Google subject.
- Authlib needs a session for the OAuth state. Starlette's `SessionMiddleware` holds only that state, in a 10-minute cookie named `nexusmind_oauth`. Login sessions do not use it.
- Login redirect target must stay on `CLIENT_URL`. Anything else falls back to `CLIENT_URL`.
- `get-session` returns HTTP 200 with a `null` body when signed out (Better Auth behaviour), `cache-control: no-store`, and millisecond UTC timestamps.
- Errors: 401 `{"error": "Unauthorized"}`. Foreign or missing workspace: 404 `{"error": "Workspace not found"}`.
- OAuth errors go to the client's `errorCallbackURL` (default `CLIENT_URL/sign-in`, must stay on `CLIENT_URL`) with `?error=access_denied` (user cancelled) or `?error=oauth_callback_error` (any other failure, including an unverified email or a profile without `sub` or `email`). The reason is logged. These are the codes `client/app/sign-in/page.tsx` shows.
- A callback with no OAuth state redirects to `AUTH_URL/api/auth/error?error=state_not_found` (contract fixture). `GET /api/auth/error` then sends the browser to `CLIENT_URL/sign-in?error=<code>`. Codes that are not `[a-z_]` become `oauth_callback_error`.
- First login inserts the user in a savepoint. If two first logins race, the second one reuses the existing row instead of returning 500.
- `ProductionSettings` rejects `AUTH_URL` or `CLIENT_URL` that is not public https (localhost, 127.0.0.1, plain http).
- Quota: `{usage, limit, isExhausted}`, with `isExhausted = usage >= limit`.
- Local ports: the API runs on 8081 in the Phase 2 test setup. The client needs `NEXT_PUBLIC_API_URL=http://localhost:8081` in `client/.env.local`. Google's authorized redirect URIs must include `http://localhost:8081/api/auth/callback/google`.
- Tests: 143 passing after the Phase 1 and 2 audit fixes (2026-12-18). Google and Better Auth flows run against a fake Google client with SQLite, with no network.

### 5.10 Phase 3 Workspaces (done)

- Files: `workspaces/schemas.py` (request and response models), `workspaces/service.py` (database and Pinecone), `workspaces/routes.py` (5 routes, router `require_auth`). Ownership uses `OwnedWorkspace` from Phase 2.
- Rules match the old zod schema: strings trimmed, `title` 1 to 120, `description` max 500, `icon` max 8, `defaultModel` `gpt-4o-mini` or `gpt-4o` (DB default `gpt-4o-mini`). Unknown keys ignored. Explicit `null` rejected (zod `.optional()` does the same). Empty PATCH returns 400 `{"error":"Validation failed","details":{}}`.
- Validation messages use Pydantic wording. Only the shape matches zod (decision 2026-12-19).
- Response: camelCase fields `id, title, description, icon, defaultModel, createdAt, updatedAt`, no `userId`. Dates in JS `toISOString()` format (`2026-11-18T09:07:10.258Z`), via `to_js_iso`.
- List order: `updatedAt` desc. Create 201, delete 204 with an empty body. Missing or foreign workspace: 404 `{"error":"Workspace not found"}`.
- Delete: Pinecone namespace first (`VectorStore.delete_workspace` since 4.4), then the row. Child rows go by `ON DELETE CASCADE`. Pinecone is best effort: a missing namespace (404) counts as done, other errors are logged and the delete still succeeds (decision 2026-12-19, same as old server).
- Tests: 176 passing, no warnings. `tests/test_workspaces.py` has 33 tests, including a contract test against `fixtures/contract/workspaces.json` and a fake Pinecone client. Third-party warnings (`langchain_litellm` deprecations, `pydantic` ReadOnly notes) are filtered in `pyproject.toml`; warnings from our code still show.

### 5.11 Phase 4 Sources and Ingestion (done)

Decisions (2026-12-20):

| Item | Decision |
| --- | --- |
| Website and YouTube | The request only validates and saves a PENDING source (201). The worker fetches the text. The old server did it inside the request (old issue 8). Errors show as FAILED with `processingError`. |
| PDF | Text is still extracted in the request, so scanned PDFs get 400 before Cloudinary |
| Embedding tokens | Tracked in metadata and logs, not charged to the user quota (same as the old app) |
| Pinecone | One document index, dense plus sparse (changed 2026-12-24), see section 2 |
| Google Drive | Moved to Phase 11 |
| Chunking | tiktoken, max 600 tokens, up to 72 overlap (12%), chunks never cross a PDF page |
| Kafka retries (2026-12-25) | 1 try + 3 retries with backoff 1, 2, 4 s, then a dead-letter topic. Permanent errors fail at once. |
| Status (2026-12-25) | Postgres is the truth for the UI, plus a best-effort event on `source.status` |
| Worker scope in 4.5 (2026-12-25) | Plain Python pipeline first, LangGraph in 4.6 |
| Reaper | Also deletes expired `session` rows |

4.1 Source endpoints (done, manual check passed 2026-12-22):

- Files: `sources/schemas.py`, `sources/service.py`, `sources/routes.py`, `sources/storage.py` (Cloudinary), `core/quota.py` (`ensure_quota`), `core/schemas.py` (shared `InputModel`, `to_js_iso`, `field_errors_of`), `events/` (topic names, `publish_json`), `ingestion/extractors/pdf.py` (pypdf).
- New dependencies: `pypdf>=7.4.2` (latest on purpose: almost every release has security limits for malformed PDFs), `cloudinary>=1.48.0`, `python-multipart>=0.0.37`. Cloudinary has no type stubs (mypy override).
- Messages and codes match the old server: `Source not found` (404), `Invalid query parameters` (400 on a bad filter), `PDF file is required`, `Only PDF files are allowed`, `File too large`, scanned PDF message, both retry messages, 402 quota body.
- List: newest `createdAt` first. `q` matches title or content, case-insensitive, LIKE wildcards escaped. `type` accepts the 5 old types only (not `GOOGLE_DRIVE`).
- PDF: form parsed by hand (`max_files=1`), `Content-Length` checked before the body is read, 4 MB limit, `%PDF-` magic bytes, NUL characters removed (Postgres rejects them). Broken file: 400 `Could not read this PDF file`. Password-protected: 400. Metadata same as the old server (`fileUrl`, `fileName`, `fileSize`, `publicId`, `resourceType`, `pageCount`, `pages`).
- Website: `http` or `https` only (SSRF guard). Missing `FIRECRAWL_API_KEY` gives 400 at once. Without a title, the URL is the title and `metadata.autoTitle` is true, so the worker can replace it with the page title. `content` is null on create.
- YouTube: the video id is checked in the request (same URL patterns as the old server). Default title `YouTube: <id>`.
- Event: topic `source.created`, key = source id, body `{eventId, occurredAt, sourceId, workspaceId}`. Sent after the row is committed. If Kafka refuses it, the source becomes FAILED with `Could not start processing. Please retry.`
- Retry: refused for READY or PROCESSING. Deletes old chunk rows, removes `processingError`, sets PENDING, publishes again. Returns 200.
- Delete and bulk delete: rows go, chunks by cascade, PDF files are deleted from Cloudinary (best effort). Bulk delete checks every id first: one missing id means 404 and nothing deleted (the old server deleted part of the list). Pinecone vectors are deleted too (4.4).
- Tests: SQLite test engine now turns on foreign keys (`tests/auth_helpers.py`), so cascades run as on Postgres. `tests/pdf_helpers.py` builds small PDFs in memory.
- Smoke-tested on the Docker stack (Postgres, Kafka): filters, `%` escaping, bulk delete rules, one Kafka event per created source.

4.2 Extractors (done, manual check passed 2026-12-22):

- Decisions (2026-12-22): YouTube language is English first, else any transcript (manual before auto-generated). Transcript cap stays 60,000 characters. No YouTube proxy setting for now (cloud IP blocks are a Phase 9 concern).
- New dependencies: `firecrawl-py>=4.63.0` (no type hints, mypy override), `youtube-transcript-api>=1.2.6`.
- `extract_source(source, settings)` in `ingestion/extract.py` returns `ExtractedContent(text, pages, title, metadata)`. PDF uses the pages stored at upload (no Cloudinary download). Website returns the page title only when `autoTitle` is true, plus `sourceUrl`. YouTube adds `transcriptLanguage`, `transcriptGenerated`, `transcriptTruncated`.
- Every failure raises `ExtractionError` (a 400 `BadRequestError`) with a safe message. It becomes `processingError` in the worker. Real SDK errors are only logged.
- Firecrawl: `AsyncFirecrawl.scrape(url, formats=["markdown"], only_main_content=True, timeout=60000)`. YouTube runs in a thread (the library uses `requests`).
- Fix: the source list adds `id` as a tie-breaker. On Windows the clock ticks about every 15 ms, so two sources could get the same `createdAt` and `test_list_is_empty_then_newest_first` failed now and then.
- Tests: 287 passing. Live check done for YouTube (English auto-generated transcript).

4.3 Chunking and embeddings (done, manual check passed 2026-12-23):

- New dependencies: `langchain-text-splitters>=1.2.0`, `tiktoken>=0.14.0`. Embeddings use `LiteLLMEmbeddings` from `langchain-litellm` (already installed).
- `chunk_content(ExtractedContent)` in `ingestion/chunking.py` returns `Chunk(index, content, token_count, page)`. Separators in order: paragraph, line, sentence, word, character. The index is global across PDF pages, `page` starts at 1. CPU-bound: call it in a thread.
- Overlap is made of whole pieces. Neighbour chunks share no text when the last piece (for example a long paragraph) is over 72 tokens.
- `llm/tokens.py` uses the `cl100k_base` file bundled with LiteLLM, so there is no download (checked in the Docker image with no network). Exact for OpenAI, an estimate for Jina.
- `create_embedding_model(settings, purpose="document" | "query")` and `embed_texts(model, texts, settings)` in `llm/embeddings.py`. Batches of 50. No fallback model, because vectors from two models cannot share an index.
- Jina sends the task `retrieval.passage` or `retrieval.query`. Switching needs `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSION` and `JINA_API_KEY` together, plus a matching index. A model of the wrong provider is refused.
- A provider error, a missing vector or a wrong vector size raises `EmbeddingError` (safe message). Only the error type is logged, never the text or the key.
- `EmbeddingResult.metadata` holds `embeddingModel` and `embeddingTokens`. 4.6 saves it to the source.
- Tests: 313 passing. Live check done with OpenAI (1536 numbers per vector).

4.4 Vector store (done, manual check passed 2026-12-24):

- Why one index: Pinecone calls the Vectors API legacy. A document index holds dense and sparse data together, so there is one upsert and one delete per source.
- Fields (fixed at creation, `vectorstore/index.py`): `embedding` (dense, `EMBEDDING_DIMENSION`, cosine) and `chunk_text` (stored text with `sparse_embed`). `max_tokens_per_sequence` is 2048, because the default of 512 would cut chunks of up to 600 tokens.
- Index name: `nmv2local` locally, `nexusmindv2` is the default elsewhere. `scripts/create_index.py` creates a missing index, refuses the v1 name `nexusmind`, and never changes or deletes an index.
- `VectorStore` (`vectorstore/store.py`, in `AppResources.vectors`): `replace_source`, `delete_sources`, `delete_workspace`. The SDK is blocking, so calls run in a thread.
- Document id is `<source_id>#<chunk_index>`, so a repeated save overwrites. Metadata: `workspace_id`, `source_id`, `chunk_index`, and `page` for PDFs only (Pinecone refuses null).
- Errors: `VectorStoreError` (502, safe message). `batch_upsert` reports failed batches instead of raising, so the count is checked. Logs hold the error type and codes only. API deletes are best effort, a re-index is strict.
- A missing namespace counts as deleted. A missing index is an error, so a wrong `PINECONE_INDEX` is visible.
- Pinecone applies writes a moment later, so a new or deleted chunk is not visible at once.
- Content hash (`ingestion/content_hash.py`): covers text, pages, chunk sizes, embedding model, dimension and index name. 4.6 saves it as `contentHash`. Retry removes it, because retry also deletes the chunk rows.
- `pinecone` 10.3 to 11.1 (`>=11.1.0,<12`): 11.1.0 drops `orjson`, which has four unfixed advisories, so the CI audit ignores are removed. It also adds server-side rank fusion for Phase 5. The release was only 6 days old, accepted for the security fix.
- Tests: 343 passing, with an in-memory fake index. Checked by hand on the real index.

4.5 Events and worker (done, manual check passed 2026-12-25):

- Topics: `source.created` and `source.status` (3 partitions), `source.created.dlq` (1). `events/setup.py` creates missing topics and adds missing partitions, never removes. Compose runs it as the one-shot `kafka-init` before `api` and `worker`.
- `events/client.py` builds the connection options, TLS included, for the producer, the consumers and the admin client.
- `worker/consumer.py`: group `nexusmind-worker`, one consumer per `WORKER_CONCURRENCY` (3), one event at a time each. The offset is committed after the job. If Kafka or Postgres is down, the event is read again after 5 s. A rebalance waits for the running job.
- `worker/source_jobs.py`: each try has a 240 s limit, below the 5-minute reaper limit. The dead-letter event is sent before the source becomes FAILED, so it cannot be lost. Unreadable events go straight to the dead-letter topic.
- Permanent or temporary: a plain `ExtractionError` is permanent (no captions, unsupported site, bad key). `TemporaryExtractionError` and every other error are retried.
- `ingestion/pipeline.py`: `start` marks PROCESSING and refreshes `updated_at`. `run` extracts, chunks, embeds, saves to Pinecone, then saves chunk rows, metadata and READY in one transaction. Metadata adds `chunkCount`, `indexedAt`, `embeddingModel`, `embeddingTokens`.
- Status updates are conditional: only PENDING or PROCESSING rows change, so a late run never overwrites a finished source. If the source was deleted or reaped during the run, its vectors are removed. If an overlapping run already made it READY, they are kept.
- `worker/reaper.py`: every `REAPER_INTERVAL_SECONDS` (600), PENDING or PROCESSING rows unchanged for `STALE_AFTER_SECONDS` (300) become FAILED, for sources and artifacts. It waits one interval after a start, so events queued during downtime run first.
- A crashed job loop stops the worker with an error, so Docker restarts it.
- Logs hold the error type and code line only, never the message (it can hold source text).
- Tests: 410 passing. Live checks: success, permanent error, wrong OpenAI key, retry, reaper, and a hard kill of the worker during a job.

4.6 Ingestion graph (done, manual check passed 2026-12-27):

- New dependencies: `langgraph`, `langgraph-checkpoint`, `langgraph-checkpoint-postgres`, `psycopg[binary]`.
- `ingestion/graph.py`: nodes `store`, `extract`, `chunk`, `embed`, `index`, `finalize`. The state holds plain dicts and lists. Change `GRAPH_VERSION` when the state changes, so old checkpoints are dropped.
- `ingestion/pipeline.py`: `run` continues at the node that failed, also after a worker restart or a user retry. A Pinecone error does not scrape the website or pay for embeddings again.
- Checkpoints (`ingestion/checkpoints.py`): Postgres schema `langgraph`, outside Alembic, created by the `migrate` service. Thread id is `ingest:<source id>`. Other graphs use their own prefix. The saver uses psycopg, the app uses asyncpg.
- A checkpoint made with other embedding, chunk or index settings is dropped (settings fingerprint).
- `contentHash` is saved in the source metadata. Same text and settings: chunk, embed and index are skipped.
- Checkpoints are deleted when the source is READY. For a FAILED source they are kept for `CHECKPOINT_TTL_SECONDS` (24 hours), then the reaper deletes them.
- On Windows, psycopg needs the selector event loop. `core/aio.py` (`run_main`) sets it.
- Tests: 423 passing.

### 5.12 Phase 5 Chat and RAG (done)

Decisions (2026-12-27):

| Item | Decision |
| --- | --- |
| Web search approval (5.6) | The assistant asks in the chat, the user replies yes or no. The graph pauses with `interrupt()` and the next message resumes it. No client change. Confirmed on 2026-12-31 (option A): the Web search button alone is not the permission. Design below, under 5.6. |
| Delete a source (2026-12-29, built in 5.6) | A pop-up in the Sources panel asks before a source is deleted and shows its name. Cancel does nothing. |
| Memory wording (2026-12-29, built in 5.6) | One line in the system prompt, so the chat does not say that it cannot save notes. |
| Output check (5.4) | The answer is checked in small blocks. A block is shown only after it passes. |
| Quota (5.4) | Only the tokens of the answer call are charged, as in the old app. Guardrail and grading calls are logged for cost tracking. |
| Follow-up questions (5.5) | A small model call rewrites a follow-up into a full question before the search, using the chat history. Not charged to the user quota. If it fails, the original message is used. |
| Build order | 5.1 to 5.6 as listed in `TODO.md`. 5.2 to 5.4 are checked with dev scripts and API calls. The UI chat works from 5.5. |

5.1 Conversations (done, manual check passed 2026-12-27):

- Files: `conversations/schemas.py`, `conversations/service.py`, `conversations/routes.py`. Tests: `tests/test_conversations.py` (24).
- Body shapes, status codes and the `Conversation not found` message match `fixtures/contract/conversations.json`.
- `save_message` stores a message and refreshes the conversation's `updated_at`, so the list shows the last active first. The chat route (5.5) will call it.
- `Citation` is the one model for workspace and web citations. Empty fields are left out of the JSON.

5.2 Retrieval (done, manual check passed 2026-12-28):

- Files: `rag/retrieve.py` (`Retriever`, `citations_of`, `source_overview`), `rag/reranker.py`, `rag/prompt.py`, `VectorStore.search`. No new dependency: Jina is called with httpx.
- Flow: embed the question, hybrid search (top 20), load the text from Postgres, rerank, keep the best 5.
- Postgres is the truth: a passage counts only if its source exists, is READY and is in the workspace. A deleted source is never quoted, even if its vectors are still in Pinecone.
- `RAG_TOP_N` is 5 (range in the plan: 5 to 8). A chunk has up to 600 tokens, and the prompt is charged to the user quota. More passages mean fewer questions per user.
- Reranker: `jina-reranker-v3.5`, no retry, 10 s limit. Without a key, or on any error, the search order is used.
- `RERANK_MIN_SCORE` is 0.0. Measured on public text: related passages score above 0, unrelated ones below. The search score is only a rank (about 0.016 to 0.033), so there is no cutoff without the reranker. Tune it in the Phase 7 evals.
- No passage left: the prompt gets the source overview (`[S1]` items) instead.
- The question is cut to 4,000 characters for the search only.
- Citation rules were made stricter on 2026-12-28: a marker on every sentence or list item, and a rule for missing information. The model still groups markers at the end of some lists, and gave none for a "what is missing" question. Measure it in the Phase 7 evals.
- Tests: 481 passing. Live check: question, PDF page 3, exact error code, overview question, unrelated question, no reranker.

5.3 Memory and summaries (done, manual check passed 2026-12-29):

- Files: `memory/` (`client.py`, `schemas.py`, `routes.py`), `conversations/summary.py`, `worker/summary_jobs.py`. No new dependency.
- Why no Mem0 SDK: by default it sends usage data with the account email to PostHog, it makes a blocking call at startup, and it installs unused packages (`qdrant-client`, `posthog`).
- Live Mem0 behaviour (2026-12-29): create with `infer=False` returns the id at once, update returns the full record, a deleted id gives 404, an id that is not a UUID gives 400 (answered as 404 here).
- Ownership: every record is checked against the user id. Another user's memory is 404.
- Without `MEM0_API_KEY` memory is off: empty lists, 404 for ids, 503 on create. A Mem0 failure is 502 on the endpoints. The chat continues without memory (3 s limit).
- `MemoryStore.for_chat` returns up to 8 texts: learned memories of this workspace, plus the user's manual notes. Untagged learned memories are left out.
- `MemoryStore.learn` runs after each answer only (decision 2026-12-29). The old summary job also sent messages, without a workspace tag.
- Summary: due when 8 messages are not covered yet (not `count % 8`, which never matches after an odd count). The job gets the previous summary plus the new messages only (decision 2026-12-29), so the cost does not grow. A repeated event does nothing.
- The first prompt lost old facts in the second round. The new one was measured with 6 runs of 4 rounds: all 7 checked facts kept, 167 to 226 words. Add it to the Phase 7 evals.
- `recent_messages`: the last 12 after a summary exists, plus any older message the summary does not cover yet.
- Topics `conversation.summarize` (3 partitions) and `conversation.summarize.dlq` (1), consumer group `<group>-summaries`, one consumer. 4 tries, 120 s each. After a failure the next chat turn asks again.
- Tests: 540 passing. Live check of the summary job through Kafka, the worker and OpenAI.

5.4 Safety and quota (done, manual check passed 2026-12-29):

- Files: `safety/`, `core/quota.py`, `auth/deps.py` (`UserWithQuota`). New dependency: `nemoguardrails==0.25.0`. The guard is loaded by `open_api_resources`, not by the worker.
- Message: OpenAI moderation and the NeMo guard run in parallel. Either one gives 400 `Message flagged by content policy` with `details.categories`. An attack has the category `prompt_injection`.
- Failure (decision 2026-12-29): moderation down means the chat continues, because the guard still runs. Guard down means 503 for the message, the passage is left out, or the answer stops.
- Sources: hidden commands in a source were obeyed 3 times out of 15 without a check, and a stricter system prompt did not help. So each passage is checked before the model reads it. Results are cached in Redis for 30 days by text hash and prompt version.
- Answer: blocks of about 250 characters (the first about 80), each checked while the model writes the next one. A fast check looks for the app's own keys, key patterns, and 10 words in a row copied from our rules. Then the NeMo check runs.
- Measured: 100% on the tuned set in two runs, and 38 of 38 on new cases, which were then added to the set. One check takes about 1.1 s. In one streamed answer the first block came 1 s after the first word of the model.
- NeMo sends usage data to NVIDIA by default. `nexusmind/__init__.py` turns it off, a test guards it.
- NeMo keeps every checked message in memory forever (`events_history_cache`). `_NoHistory` turns that off, a test guards it. Its logs can hold user text, so its logger is at CRITICAL.
- `fastembed` and `onnxruntime` are left out with a `uv` override. We do not use embedding search, and `fastembed` brings `pillow` 13.0.0 (CVE-2026-137940, no fix yet). The CI audit stays clean.
- Quota: `UserWithQuota` gives 402. `record_usage` adds in the database, so parallel answers all count. Parallel requests can still pass the check together and go a little over the limit, as in the old app.
- Tests: 645 passing. NeMo runs for real in the tests, with a fake model behind it. `scripts/try_guard.py` runs the same set against the real model.

5.5 Chat graph (done, manual check passed 2026-12-29):

- Files: `chat/`. Graph: `load`, then `reuse` (cached answer), or `memories` next to `rewrite`, `search` and `overview`, then `generate`.
- Order: quota (402), then the message check (400, 503). The graph starts during the check to save time, but it only reads. Nothing is written by the model, shown or saved before the check passes.
- The check and the saving are outside the graph: an HTTP error is only possible before the stream starts, and a stopped or blocked answer must be saved too.
- Grading (decision 2026-12-29): the reranker score and the passage check, no extra model call.
- The history comes from our database, not from the browser (the old app trusted the browser).
- Stop: the shown part is saved and charged with an estimate. Blocked: the safe part stays, plus a notice. Failed: nothing is saved or charged, and Retry uses the saved question again.
- Cache: only the first message of a chat, 1 hour, 0 tokens for the user. The key has the sources, the model, our prompt rules and the user's own notes. Learned memories are not in the key: Mem0 learns from every answer, so a repeat question would never hit.
- Checkpoints: thread `chat:<conversation id>`, written only at the end or at a pause, deleted after the turn. 5.6 uses them for the pause.
- Model choice: `LLM_CHAT_MODELS` are in the gateway with the same fallbacks.
- Speed, 4 live questions before and after: first text 15.0, 12.3, 8.8, 10.6 s, then 7.1, 4.8, 3.8, 6.8 s. The second run had its passage checks in the cache, new passages add about 1 s. Causes: steps in a row, the first Pinecone call (3 s, now at startup), and HTTP connections closed after 5 s idle (now 60 s). The log line `First text after` shows it for every answer.
- On Windows the API uses the selector event loop, because psycopg needs it.
- Tests: 684 passing. The order of the stream events is compared with the recorded old stream, and a live run used the real `ai` client package.

5.6 Web search and approval (done, manual check passed 2026-12-31):

Option A and the design below were approved by the user on 2026-12-31.

Files: `rag/web_search.py` (Tavily), `chat/approval.py` (search text, yes or no), `chat/graph.py`, `chat/turn.py` (`find_pending`), `chat/service.py`, `rag/prompt.py`, `worker/reaper.py`, `conversations/routes.py`, and `client/features/sources/components/sources-panel.tsx`. Plan: `docs/superpowers/plans/2026-12-31-web-search-approval.md`. No new dependency.

Why ask when the button is already on: the search text is written from the chat and can contain private details. The user sees the exact text before it goes to Tavily.

```
You:  What is the latest version of LangGraph?
Chat: I can search the web for "LangGraph latest version". Reply yes or no.
You:  yes
Chat: The latest version is ... [W1]
```

| Case | Behaviour |
| --- | --- |
| Button off | As today. No web search and no question about it. |
| Button on, the sources answer the question | Normal answer, no question about the web |
| Button on, the sources do not answer it, or the user asks for a web search | The chat shows the search text and asks for yes or no |
| Reply is yes | One search, then the answer to the first question, with `[W1]` markers |
| Reply is no | The answer to the first question, without the web |
| Any other reply | A new question. The waiting search is dropped. |
| Page reload | The question is a saved message, and the paused graph is in Postgres. A later yes still works, for 24 hours. |
| Tavily fails, or no result is left | The answer comes without the web and says so |
| No `TAVILY_API_KEY` | The chat never offers a search. If the button is on and the sources are not enough, the answer says that web search is not available. |

Graph:

- New steps after `search` and `overview`: `decide_web`, `ask_web`, `search_web`, then `generate`.
- `decide_web`: a small model call reads the question and the passages, and returns a search text or nothing. If it fails, there is no web search.
- `ask_web`: only calls `interrupt()`. LangGraph runs a paused step again from its start, so this step must do nothing else.
- `search_web`: runs only after yes, and only after the reply passed the message check.
- Yes and no are read with a fixed word list (such as yes, ok, sure, no), and the whole message must match. No model call. English only, so "yes" in another language counts as a new question.

Pause and resume:

- The pause uses the thread `chat:<conversation id>`. It is deleted after every turn, except while a question waits.
- A new question deletes the old thread first, because new input does not clear a LangGraph thread.
- If the answer after yes fails, the thread stays, so Retry works without a second search. A stopped or finished answer deletes it.
- A source that was deleted during the pause is removed from the saved passages before the answer.
- Paused state holds user text. It is deleted with its conversation, and the reaper deletes any chat thread that is older than 24 hours or has no conversation.

Tavily:

- `POST https://api.tavily.com/search` with httpx: `basic` depth (1 credit), 5 results, 10 s limit, no retry. Only the search text is sent, no user or workspace data.
- Not a LangChain tool, as first planned. The graph runs the search after the approval, the model never calls it. So a tool wrapper and the `langchain-tavily` package bring nothing. Jina and Mem0 are called the same way.
- Each result goes through `keep_safe` (title, link and text) before it gets its number. Only results with an `https` link are kept (user decision 2026-12-31), because the client shows them as links the user can open. Other results are left out.

Answer, cost and storage:

- Prompt: the web rules change from "you have a tool" to "these are web results". The rule "use ONLY the retrieved context" must also allow the `[W1]` blocks.
- Web citations have the type `WEB`, a title, a link and an excerpt. Workspace citations come first in the list.
- Quota: only the answer call is charged, as before. The question about the web costs 0 tokens. The `decide_web` tokens are logged.
- Answer cache: not read and not written when the button is on, because web answers get old.
- Mem0 learns from the first question and its answer, not from "yes" or from the question about the web.

Other parts of 5.6:

- Delete pop-up: "Are you sure you want to delete <source name>?" with Cancel and Delete. The pop-up for selected sources also lists their names.
- Memory wording: one line in the system prompt, so the chat does not say that it cannot save notes.

Known limits:

- When an answer uses both kinds of sources, the client button shows only the web count ("Web search - 3"). The list behind it shows all of them. No change planned.

Tests: yes, no, another reply, reload, Tavily failure, no key, an unsafe result, a bad link, a source deleted during the pause, Retry after a failure, and the cleanup of old threads.

Checked live on 2026-12-31:

- Pause and resume with the real Postgres checkpoints.
- The decision about the web: 12 questions, two runs, 24 of 24 as expected.
- The memory line: 24 tries, the model never said that it cannot save notes. The first version failed, because the rules about the context came after it. So it is now the last part of the prompt.
- A real Tavily search: checked by the user in the client (manual check 5.6).

Tests: 754 passing.

## 6. Open Risks and Known Gaps

| Item | Status | Action |
| --- | --- | --- |
| Pinecone free plan: 100 namespaces per index | One namespace per workspace, so about 100 workspaces with sources | Upgrade the plan before real use |
| Jina free key: 100,000 tokens per minute, 10 million in total, non-commercial use only | A question with 20 long passages uses about 11,000 tokens, so about 9 questions per minute. Above that, the search order is used. | Paid key before real use |
| First text takes about 4 to 8 s | Search, passage check and answer check run before it | Optional: check passages once at ingestion, so new passages need no check in the chat |
| ESLint does not start in `client/` | `package.json` asks for `eslint` 8, but `eslint.config.mjs` imports `eslint/config`, which version 8 does not have | Move to `eslint` 9, then lint |
| NeMo `LLMRails` is deprecated, removed in 0.27 or later | Its successor takes no custom model, so our gateway and its fallback would be lost. Pinned to 0.25.0. | Check each NeMo release. If needed, call the same prompts through our gateway, only `safety/guard.py` changes. |
| No guard blocks every attack | The check is a small model with a prompt | Add each new attack to `tests/fixtures/safety/cases.json` and run `scripts/try_guard.py` |
| Sparse search is English only | Known. Other languages rely on dense search. | Check in the Phase 7 retrieval evals |
| Source deleted while the worker is indexing it | Fixed in 4.5, kept in the 4.6 graph: the last step checks the source and removes its vectors | None |
| A retry repeats the whole job | Fixed in 4.6: a retry continues at the failed step for 24 hours | None |
| A source that waits over 5 minutes in a long queue can be reaped | Known. The user can retry. | Raise `WORKER_CONCURRENCY` and `KAFKA_TOPIC_PARTITIONS` together, or add workers |
| mTLS not tested against a real SSL broker | Only certificate loading is tested | Check with MSK in Phase 9 |
| 500 responses lack `X-Request-ID` | Known | Phase 7 |
| Error message wording differs from zod | Shape matches. Phase 3 decision: keep Pydantic wording | Accept, or align in Phase 8 contract tests |
| Pinecone delete on workspace delete is best effort | A failure leaves orphan vectors (logged) | Optional later: retry job in the worker |
| `langchain_litellm` uses deprecated LiteLLM `Router` attributes (warnings filtered) | Works today | Check on each LiteLLM or `langchain-litellm` upgrade; `test_forced_primary_failure_falls_back` guards it |
| Test settings pick up local `.env` values (seen: Pinecone index name) | Harmless so far | Check that `TestSettings` ignores `.env` |
| Image size 907 MB | Accepted | Optional later: remove `litellm/proxy` (about 70 MB), CI build cache, Trivy scan |
| Upload body size without `Content-Length` (chunked) is still spooled to disk before the 4 MB check | Known | Body size limit middleware in Phase 8 |
| Cloudinary PDF link returns 401 when opened | Account setting: Cloudinary blocks public PDF delivery by default. Upload and delete work. Nothing uses the link today (client does not show it, the worker uses stored page text). | Optional: Console > Settings > Security > "Allow delivery of PDF and ZIP files" |
| A container restart does not reload `backend/.env` | Process (seen 2026-12-21: new keys were empty in `api`) | Use `docker compose up -d --force-recreate api worker` after `.env` changes |
| Google redirect URI for port 8081 | Manual | Keep `http://localhost:8081/api/auth/callback/google` in the Google Cloud OAuth client |
| `client/.env.local` sets `NEXT_PUBLIC_API_URL=http://localhost:8081` | Manual | Remove this line in Phase 8 when the Next.js rewrite is in place |
| Docker image must be rebuilt after code changes | Process | Run `docker compose up --build --wait` in `backend/` |
