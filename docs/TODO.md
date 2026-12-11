# NexusMind: FastAPI Migration and Upgrade TODO

Goal: rebuild the Express + Prisma backend in Python (FastAPI) with the same features and the same API contract, and add the AI engineering upgrades below. The Next.js client stays unchanged.

Target roles for this portfolio: AI Engineer, Forward Deployed Engineer. Priority is speed. Build the parity plan first and add each upgrade inside its phase.

## Locked Decisions

| Area | Decision |
| --- | --- |
| Streaming | Emit the Vercel AI SDK UI message stream protocol |
| Services | Two services from one Python package: `api` (FastAPI) and `worker` (Kafka consumer) |
| Background jobs | Kafka (KRaft locally, AWS MSK with mTLS in the cloud). Replaces Inngest. Celery is not used. |
| Cache and rate limits | Redis |
| Session | httpOnly cookie session issued by FastAPI |
| Google sign-in | Authlib (Google OAuth) in FastAPI |
| Auth API shape | Mimic the Better Auth endpoints the client uses, so `client/lib/auth-client.ts` stays unchanged |
| RAG tuning | New values: token-based chunks, top-k about 20, keep the best 5 to 8, multi-provider models (not strict parity) |
| Retrieval | Hybrid search (Pinecone dense plus sparse) and a Jina reranker |
| Embeddings | OpenAI by default, Jina embeddings as a setting. Index dimension follows the chosen model. |
| API base | Same `/api/...` routes, via Next.js rewrite (same origin) |
| Vector DB | Pinecone, one namespace per workspace |
| Agents | LangGraph only (no Pydantic AI) |
| LLM | Multi-provider through LangChain, routed by Portkey with fallback models |
| Guardrails | OpenAI moderation plus NVIDIA NeMo Guardrails, with prompt-injection tests |
| ORM | SQLAlchemy 2 + Alembic |
| PDF extraction | pypdf (BSD) |
| Memory | Mem0 (Python SDK) |
| Web search | Tavily (opt-in) |
| Other services | Firecrawl, Cloudinary, OpenAI (Python SDKs) |
| Connector | Google Drive (one connector) |
| Observability | OpenTelemetry, Langfuse and Logfire |
| Evals | Ragas |
| Security | OWASP Top 10 checklist, SAST and SCA in CI |
| Privacy | GDPR: delete and export user data |
| Data | Fresh start (no data migration) |
| Deploy | Docker Compose (`api`, `worker`, Kafka, Redis, Postgres). AWS guide with MSK and mTLS. |
| Testing | pytest, GitHub Actions CI |
| HTTP client | httpx only |

**Out of scope:** fine-tuning (Unsloth, LoRA, QLoRA), MLflow, DVC, Weights & Biases, MySQL, PHP, Elasticsearch.

## Target API Parity (from the current Express routes)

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

**New endpoints (additions, not in the old app):**

| Group | Endpoints |
| --- | --- |
| Google Drive source | `POST /api/workspaces/:workspaceId/sources/google-drive` |
| GDPR | `GET /api/user/export`, `DELETE /api/user` |

---

## Phase 0: Preparation and Contract Freeze

- [x] Old `server/` is backed up as `BKP_server_nexusmind_v1` in the project root. It is in `.gitignore` and is never committed.
- [x] Record the current API contract (captured from the running old server, see `backend/tests/fixtures/contract/README.md`)
  - [x] Capture sample request and response bodies for every route
  - [x] Record the AI SDK stream for one chat turn as a test fixture
  - [x] Export the Prisma schema as the reference data model
- [x] Set up the new backend folder (`backend/`) beside `client/`
- [x] Keep `docs/` as the single place for notes. Add decisions to this file, not to new docs.

**Exit criteria:** contract fixtures are saved in the repo.

---

## Phase 1: Foundation

- [x] Python project setup
  - [x] Use `pyproject.toml` with `uv` or `poetry`
  - [x] Pin Python version (3.12+)
  - [x] Add linters and formatters (ruff, mypy or pyright)
- [x] Configuration
  - [x] `pydantic-settings` class for all env vars
  - [x] `.env.example` with every key documented
  - [x] Separate settings for local, test and production
- [ ] FastAPI app skeleton
  - [ ] App factory function
  - [ ] `lifespan` to create and close shared clients (httpx, Redis, Kafka producer, Pinecone, LLM)
  - [ ] `APIRouter` per feature module
  - [ ] CORS middleware, request ID middleware, GZip middleware
  - [ ] Health routes (`/`, `/health`)
- [ ] Error handling
  - [ ] One error response shape (matching the current frontend expectations)
  - [ ] Exception handlers for `HTTPException`, validation errors and unhandled errors
  - [ ] Error mapping for Pydantic validation errors (same format as `zod-error.ts`)
- [ ] Database
  - [ ] SQLAlchemy 2 async engine and session factory
  - [ ] Port the Prisma schema to SQLAlchemy models
  - [ ] Alembic setup and initial migration
  - [ ] `get_db` dependency using `Annotated[AsyncSession, Depends(get_db)]`
- [ ] LLM gateway (Portkey)
  - [ ] One LLM client factory that every feature uses
  - [ ] Fallback model config (primary model fails, use the next one)
  - [ ] Timeouts and retries
  - [ ] Test: a forced primary failure falls back and the answer still returns
- [ ] Redis cache
  - [ ] Cache wrapper with key, TTL and a version prefix
  - [ ] Cache for repeat LLM queries (used in Phase 5 and 6)
- [ ] Service layout
  - [ ] One Python package, two entry points: `api` and `worker`
  - [ ] Shared models, settings and clients live in the package
- [ ] Docker
  - [ ] Dockerfile for the package (multi-stage, non-root user), one image for `api` and `worker`
  - [ ] `docker-compose.yml`: `api`, `worker`, Kafka (KRaft), Redis, Postgres
  - [ ] Healthchecks for each service
  - [ ] One-command start with a seed demo workspace
- [ ] CI
  - [ ] GitHub Actions workflow: lint, type check, pytest

### Phase 1 progress notes (updated 2026-12-11)

| Item | Status |
| --- | --- |
| Python project setup, Configuration | Done and confirmed |
| FastAPI app skeleton | Code and tests ready (16 pytest pass, ruff and mypy clean). Waiting for your manual check, so the box stays unticked. |
| Error handling and the rest | Not started. Next task: Error handling. |

Decisions made in this phase:

- Kafka client: `aiokafka` (async, supports SSL/mTLS).
- Startup is strict: the app fails fast if `OPENAI_API_KEY`, `PINECONE_API_KEY` or `PORTKEY_API_KEY` is empty, or if Redis or Kafka is down. Tests skip this with a fake resource factory.
- Seed data: a fixed demo user and workspace (idempotent script), because auth comes in Phase 2.
- LLM gateway: build fallback in code first, designed so it can move to Portkey config-based fallback later.

LLM fallback, logical order (to build in the LLM gateway task):

1. One factory builds the chat model. Every feature calls it, never `ChatOpenAI` directly.
2. The factory points the client at the Portkey base URL and adds the Portkey headers.
3. Model list = `LLM_PRIMARY_MODEL` then `LLM_FALLBACK_MODELS`, in order.
4. Each model gets `LLM_TIMEOUT_SECONDS` and `LLM_MAX_RETRIES`.
5. In code mode, LangChain `with_fallbacks()` chains the models. If one fails, the next runs.
6. The test replaces the models with fakes. The primary is forced to fail, the answer must still return from the next model.
7. Later switch: set a Portkey config with the same model order, then turn off the in-code chain. Only the factory changes. No feature code changes.

Your side before the Docker task:

- Start Docker Desktop (engine was not running).
- Fill `backend/.env` with real `OPENAI_API_KEY`, `PINECONE_API_KEY` and `PORTKEY_API_KEY`.

**Exit criteria:** `docker compose up` starts the API and worker with a healthy `/health`, and CI passes on an empty test suite.

---

## Phase 2: Authentication and Users

- [ ] Session design
  - [ ] Signed httpOnly, Secure, SameSite cookie
  - [ ] Session table or signed token store, with expiry and rotation
- [ ] Google OAuth with Authlib
  - [ ] Login route, callback route, logout route
  - [ ] Map Google profile to the `users` table
  - [ ] `users` table includes `token_usage` (lifetime quota counter, default 0)
- [ ] Better Auth compatible endpoints (client uses only `useSession`, `signIn.social`, `signOut`)
  - [ ] `GET /api/auth/get-session` returns the `{ session, user }` shape `useSession` expects, or `null`
  - [ ] `POST /api/auth/sign-in/social` with `{ provider: "google", callbackURL }` returns the redirect URL
  - [ ] `GET /api/auth/callback/google` sets the cookie, then redirects to `callbackURL`
  - [ ] `POST /api/auth/sign-out` clears the session
  - [ ] Check the exact request and response shapes against the `better-auth` 1.6 client before coding
  - [ ] Keep the callback path `/api/auth/callback/google` so the Google Cloud OAuth settings stay unchanged (see `docs/OLD_VERSION_NOTES.md` section 16)
- [ ] CORS for local dev: allow `CLIENT_URL` with credentials (client calls `localhost:8080` cross-origin), and expose `X-Conversation-Id`
- [ ] Dependencies
  - [ ] `get_current_user` using `Annotated[User, Depends(get_current_user)]`
  - [ ] `require_auth` for protected routers
  - [ ] Workspace ownership check as a reusable dependency
- [ ] Users
  - [ ] `GET /api/user/quota` (per-user token quota)
- [ ] Tests
  - [ ] Auth flow with a mocked Google provider
  - [ ] Access denied for another user's workspace

**Exit criteria:** the Next.js login works against the FastAPI backend without client code changes.

---

## Phase 3: Workspaces

- [ ] Pydantic v2 request and response models (`from_attributes=True`)
- [ ] Endpoints
  - [ ] `GET /api/workspaces`
  - [ ] `POST /api/workspaces`
  - [ ] `GET /api/workspaces/{workspace_id}`
  - [ ] `PATCH /api/workspaces/{workspace_id}`
  - [ ] `DELETE /api/workspaces/{workspace_id}` (also delete its Pinecone namespace)
- [ ] Tests for each endpoint, including ownership checks

**Exit criteria:** workspace endpoints match the fixtures from Phase 0.

---

## Phase 4: Sources and Ingestion Pipeline

### 4.1 Source endpoints

- [ ] `GET /api/workspaces/{id}/sources` with filters `q`, `type`, `status`
- [ ] `GET /api/workspaces/{id}/sources/{sourceId}`
- [ ] Quota check on every source create (402 `{ error, details: { usage, limit } }`, default limit 50,000)
- [ ] PDF: extract text before the Cloudinary upload, reject scanned PDFs (400), 4 MB limit
- [ ] Retry refused when the source is READY or PROCESSING (400)
- [ ] `POST /api/workspaces/{id}/sources/text-markdown`
- [ ] `POST /api/workspaces/{id}/sources/pdf` (`UploadFile`, size limit)
- [ ] `POST /api/workspaces/{id}/sources/website`
- [ ] `POST /api/workspaces/{id}/sources/youtube`
- [ ] `POST /api/workspaces/{id}/sources/google-drive` (new)
- [ ] `POST /api/workspaces/{id}/sources/bulk-delete`
- [ ] `POST /api/workspaces/{id}/sources/{sourceId}/retry`
- [ ] `DELETE /api/workspaces/{id}/sources/{sourceId}`

### 4.2 Extractors

- [ ] PDF extraction with pypdf
- [ ] Website extraction with the Firecrawl Python SDK
- [ ] YouTube transcript extraction (Python transcript library)
- [ ] Text and Markdown input
- [ ] Google Drive connector (new)
  - [ ] Read-only Drive scope, separate from sign-in scope
  - [ ] Import a Google Doc or a PDF from Drive as a source
  - [ ] Store the connector token encrypted, delete it when the user is deleted (see Phase 8 GDPR)

### 4.3 Chunking and embeddings

- [ ] Port `chunking.ts` to Python (about 500 to 800 tokens, 10 to 15% overlap)
- [ ] Embedding client through LangChain, batched
  - [ ] OpenAI embeddings by default
  - [ ] Jina embeddings behind a setting
  - [ ] Pinecone index dimension follows the chosen model (fresh index, no migration)
- [ ] Token counting for cost tracking

### 4.4 Vector store

- [ ] Pinecone client wrapper
- [ ] Upsert dense and sparse vectors (for hybrid search in Phase 5)
- [ ] Upsert with metadata: `workspace_id`, `source_id`, `page`, `chunk_index`
- [ ] Delete vectors by `source_id` before re-indexing
- [ ] Delete Pinecone vectors when a source is deleted, both single and bulk delete (the old version only removed the Postgres rows, see `docs/OLD_VERSION_NOTES.md` issue 16)
  - [ ] Test: after deleting a source, a query on the workspace returns no chunks from it
- [ ] Content hash to skip unchanged sources

### 4.5 Events and worker (Kafka)

- [ ] Kafka client library and topic setup (a script creates topics)
- [ ] Producer in `api`: publish `source.created` after the source row is saved
- [ ] Consumer in `worker`: run the ingestion graph for each event
- [ ] Consumer group, offset commit after success, dead-letter topic after retries
- [ ] Retries with exponential backoff
- [ ] Idempotent handler (a repeated event does not duplicate chunks)
- [ ] Status events published back for UI polling (pending, processing, ready, failed)
- [ ] Stale-job reaper: a timer loop in `worker`, every 10 minutes, marks work stuck for more than 5 minutes as FAILED
- [ ] mTLS settings (CA, client cert, key) read from env, used for MSK in Phase 9

### 4.6 Ingestion graph (LangGraph)

- [ ] Graph nodes: store, extract, chunk, embed, index, finalize
- [ ] Checkpointer with `langgraph-checkpoint-postgres`
- [ ] Failure path that marks the source as failed and keeps the error

**Exit criteria:** uploading a PDF, website, YouTube link, Drive file or text source produces indexed chunks through Kafka, and a failed job can be retried.

---

## Phase 5: Chat and RAG

### 5.1 Conversations

- [ ] `GET /api/workspaces/{id}/conversations`
- [ ] `POST /api/workspaces/{id}/conversations`
- [ ] `GET /api/workspaces/{id}/conversations/{conversationId}/messages`
- [ ] `DELETE /api/workspaces/{id}/conversations/{conversationId}`
- [ ] Message persistence with citations

### 5.2 Retrieval

- [ ] Query embedding
- [ ] Hybrid search: Pinecone dense plus sparse, filtered by workspace, top-k about 20
- [ ] Jina reranker, keep the top 5 to 8 as context
- [ ] If the reranker fails, fall back to the hybrid order
- [ ] Citation mapping `[1]`, `[2]` to source and page
- [ ] Source overview fallback: when no chunks match, give the model up to 10 newest sources (title, type, status, 400-char snippet) as `[S1]` items
- [ ] System prompt rules: plain text only (no Markdown), strict citation rules, memories never cited (see `docs/OLD_VERSION_NOTES.md` section 10)

### 5.3 Memory and summaries

- [ ] Mem0 client (Python SDK)
- [ ] Load user memory into the prompt
- [ ] Rolling conversation summary as a Kafka job (`conversation.summarize`), every 8 messages, under 250 words
- [ ] After a summary exists, send only the last 12 messages to the model
- [ ] Tag learned Mem0 memories with `workspace_id` so they never leak to other workspaces
- [ ] Memory endpoints
  - [ ] `GET /api/memories`
  - [ ] `GET /api/memories/search`
  - [ ] `POST /api/memories`
  - [ ] `GET /api/memories/{memoryId}`
  - [ ] `PATCH /api/memories/{memoryId}`
  - [ ] `DELETE /api/memories/{memoryId}`
  - [ ] Return 201 on create, 200 on update and 404 after delete (the old server returned 500 for these, see `docs/OLD_VERSION_NOTES.md` issue 17)

### 5.4 Safety and quota

- [ ] Input moderation (OpenAI moderation API)
- [ ] NeMo Guardrails on input and output
  - [ ] Prompt-injection rules, including injection hidden in source text and web results
  - [ ] Output check: no system prompt leak, no secrets
- [ ] Prompt-injection test set (at least 20 attack prompts) run in pytest
- [ ] Token quota check as a dependency, and usage recording

### 5.5 Chat graph (LangGraph)

- [ ] State model (Pydantic v2): question, workspace, docs, web results, answer, citations, quota
- [ ] Nodes: moderate, guard, route, retrieve, rerank, grade documents, generate, cite
- [ ] Redis cache for repeat questions on unchanged sources (key includes workspace, question and source version)
- [ ] Checkpointer keyed by conversation ID (`thread_id`)
- [ ] `recursion_limit` set
- [ ] `POST /api/workspaces/{id}/conversations/messages` streams via `StreamingResponse`
- [ ] Map LangGraph stream events to AI SDK UI message stream events
- [ ] Send `citations` as message metadata in the stream (the UI shows source chips live)
- [ ] Return the `X-Conversation-Id` header (new conversations are created on the first message)

### 5.6 Web search (opt-in) and human approval

- [ ] Tavily as a LangChain tool
- [ ] Only runs when the user turns web search on
- [ ] Web citations use `[W1]`, `[W2]`
- [ ] Human-in-the-loop: LangGraph `interrupt()` for one action (suggested: confirm before a web search, or before deleting a source from chat)
  - [ ] The stream reports the pending approval, the user approves or rejects, the graph resumes
  - [ ] Test: reject path and approve path

**Exit criteria:** `useChat` in the Next.js client streams answers with citations, and memory, quota, guardrails and approval work.

---

## Phase 6: Studio Artifacts

- [ ] `GET /api/workspaces/{id}/artifacts`
- [ ] `POST /api/workspaces/{id}/artifacts` (creates a PENDING artifact and publishes `artifact.requested` to Kafka)
- [ ] `GET /api/workspaces/{id}/artifacts/{artifactId}`
- [ ] `DELETE /api/workspaces/{id}/artifacts/{artifactId}`
- [ ] `worker` consumer runs the artifact graph and sets the status
- [ ] Artifact graph (LangGraph) for each type
  - [ ] Summary
  - [ ] Key Takeaways
  - [ ] Flashcards
  - [ ] Quiz
  - [ ] Mind Map
  - [ ] Report
- [ ] Pydantic v2 output schemas for each artifact type (structured output)
- [ ] Redis cache keyed by type and source versions
- [ ] Artifact status events (same as `artifactEvents.ts`)

**Exit criteria:** all six artifact types generate through Kafka and render in the existing UI.

---

## Phase 7: Observability and Evaluation

### 7.1 Telemetry

- [ ] OpenTelemetry for FastAPI, httpx, SQLAlchemy and Kafka (trace context in message headers)
- [ ] Request ID in logs and traces
- [ ] Langfuse callback for LangChain and LangGraph
- [ ] Logfire for FastAPI and Pydantic traces
- [ ] Track cost and latency per answer
- [ ] Cost and latency view (Langfuse dashboard or a small admin endpoint), including cache hit rate and fallback count

### 7.2 Evaluation

- [ ] Golden dataset: 50 to 100 Q&A pairs with expected source IDs
- [ ] Retrieval metrics: recall@k, MRR, with and without hybrid and reranking
- [ ] Answer metrics with Ragas: faithfulness, answer relevance, citation accuracy
- [ ] Judge model fixed, temperature 0
- [ ] Check the judge against a small human-labelled sample

### 7.3 Quality gates

- [ ] Contract tests: FastAPI stream compared with the recorded AI SDK stream fixture (`backend/tests/fixtures/contract/chat_stream_turn.txt`), and REST responses compared with the other fixtures there
- [ ] CI job: small eval subset on PRs that change prompts or retrieval
- [ ] Fail the job on regression thresholds
- [ ] Prompt versions stored in git or Langfuse

**Exit criteria:** a PR that lowers answer quality fails CI.

---

## Phase 8: Frontend Integration, Security and Privacy

- [ ] Next.js rewrite from `/api/*` to the FastAPI service
- [ ] Session cookie works end to end (same origin)
- [ ] Run the existing client test flow against FastAPI
- [ ] End-to-end tests for the main flows
  - [ ] Sign in
  - [ ] Create workspace
  - [ ] Add source and wait for ingestion
  - [ ] Ask a question and see citations
  - [ ] Generate an artifact
- [ ] Load test for chat streaming and ingestion
- [ ] Security (OWASP Top 10)
  - [ ] Checklist mapped to the app: access control, injection, SSRF on website import, upload limits, secrets
  - [ ] Input validation on every route
  - [ ] Ownership checks on every workspace route
  - [ ] Upload size and type limits
  - [ ] Secrets only from env
  - [ ] SAST and SCA in GitHub Actions (for example CodeQL or Semgrep, plus a dependency audit). Fail the build on high findings.
- [ ] Privacy (GDPR)
  - [ ] `GET /api/user/export`: all user data as JSON (workspaces, sources, conversations, artifacts, memories)
  - [ ] `DELETE /api/user`: delete Postgres rows, Pinecone namespaces, Mem0 memories, Cloudinary files and Drive tokens
  - [ ] Test: after delete, no data for the user remains in any store
  - [ ] No secrets or full prompts in logs

**Exit criteria:** the client works with no code change, except the rewrite config, and security and privacy checks pass.

---

## Phase 9: Deployment and Cutover

- [ ] Production Docker Compose profile (`api`, `worker`, Kafka, Redis, Postgres)
- [ ] Database migration step on startup (`alembic upgrade head`)
- [ ] AWS deploy guide (in `DEPLOY.md`)
  - [ ] Services: ECS or EC2 for `api` and `worker`, RDS Postgres, ElastiCache Redis, MSK for Kafka
  - [ ] MSK with mTLS (client certificates, topic ACLs)
  - [ ] Secrets in AWS Secrets Manager
  - [ ] Cost note and a teardown step, because MSK costs money while it runs
  - [ ] Setup checklist for a customer environment
- [ ] Deploy the new backend to staging
- [ ] Smoke test on staging
- [ ] Cutover plan
  - [ ] Announce the cutover date
  - [ ] Switch production to the new backend
  - [ ] Keep the old `server/` ready for rollback during the first week
- [ ] Write new docs (the old ones were deleted, see `docs/OLD_VERSION_NOTES.md` for reference)
  - [ ] New root `README.md` (FastAPI architecture, stack, one-command demo start)
  - [ ] New root `DEPLOY.md` (Docker Compose and AWS steps, Google OAuth redirect URIs)
  - [ ] Restore the links in `client/README.md` (back link to `../README.md`, deployment links to `../DEPLOY.md`)
  - [ ] `docs/TODO.md` (mark all done)

**Exit criteria:** production runs on FastAPI and the old server is removed after the rollback window.

---

## Phase 10: Cleanup

- [ ] Remove the Express and Prisma code from `server/` once the rollback window closes
- [ ] Remove Inngest config and env keys
- [ ] Remove Better Auth code and env keys
- [ ] Remove unused env keys from docs and `.env.example`
- [ ] Final review of logs, dependencies and licences

**Exit criteria:** the repo has one backend, and no dead code or unused secrets.

---

## Phase 11 (Later): More Features

These are out of scope for the first release. Start only after Phase 10.

- [ ] More connectors (Notion, Confluence)
- [ ] Multi-provider LLM switching in the UI
- [ ] Split `worker` into more services if load needs it
