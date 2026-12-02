# NexusMind: FastAPI Migration TODO

Goal: rebuild the Express + Prisma backend in Python (FastAPI) with the same features and the same API contract. The Next.js client stays unchanged.

## Locked Decisions

| Area | Decision |
| --- | --- |
| Streaming | Emit the Vercel AI SDK UI message stream protocol |
| Background jobs | Celery + Redis (replaces Inngest) |
| Session | httpOnly cookie session issued by FastAPI |
| Google sign-in | Authlib (Google OAuth) in FastAPI |
| Auth API shape | Mimic the Better Auth endpoints the client uses, so `client/lib/auth-client.ts` stays unchanged |
| RAG tuning | New values: token-based chunks, top-k about 20, keep the best 5 to 8, multi-provider models (not strict parity) |
| API base | Same `/api/...` routes, via Next.js rewrite (same origin) |
| Vector DB | Pinecone, one namespace per workspace |
| Agents | LangGraph only (no Pydantic AI) |
| LLM | Multi-provider through LangChain |
| ORM | SQLAlchemy 2 + Alembic |
| PDF extraction | pypdf (BSD) |
| Memory | Mem0 (Python SDK) |
| Web search | Tavily (opt-in) |
| Other services | Firecrawl, Cloudinary, OpenAI (Python SDKs) |
| Observability | OpenTelemetry + Langfuse |
| Evals | Ragas |
| Data | Fresh start (no data migration) |
| Deploy | Docker Compose (FastAPI, Celery worker, Celery Beat, Redis, Postgres) |
| Testing | pytest, GitHub Actions CI |
| HTTP client | httpx only |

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

---

## Phase 0: Preparation and Contract Freeze

- [ ] Old `server/` is backed up by the owner as a zip outside the project. It is not in git and will not be committed.
- [ ] Record the current API contract (needs the old server running: ask the owner for the zip backup first)
  - [ ] Capture sample request and response bodies for every route
  - [ ] Record the AI SDK stream for one chat turn as a test fixture
  - [ ] Export the Prisma schema as the reference data model
- [ ] Set up the new backend folder (for example `backend/`) beside `client/` and `server/`
- [ ] Create `docs/` decision log for future changes

**Exit criteria:** contract fixtures are saved in the repo.

---

## Phase 1: Foundation

- [ ] Python project setup
  - [ ] Use `pyproject.toml` with `uv` or `poetry`
  - [ ] Pin Python version (3.12+)
  - [ ] Add linters and formatters (ruff, mypy or pyright)
- [ ] Configuration
  - [ ] `pydantic-settings` class for all env vars
  - [ ] `.env.example` with every key documented
  - [ ] Separate settings for local, test and production
- [ ] FastAPI app skeleton
  - [ ] App factory function
  - [ ] `lifespan` to create and close shared clients (httpx, Redis, Pinecone, LLM)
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
- [ ] Docker
  - [ ] Dockerfile for the API (multi-stage, non-root user)
  - [ ] Add FastAPI, Celery worker, Celery Beat, Redis and Postgres to `docker-compose.yml`
  - [ ] Healthchecks for each service
- [ ] CI
  - [ ] GitHub Actions workflow: lint, type check, pytest

**Exit criteria:** `docker compose up` starts the API with a healthy `/health`, and CI passes on an empty test suite.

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
- [ ] `POST /api/workspaces/{id}/sources/bulk-delete`
- [ ] `POST /api/workspaces/{id}/sources/{sourceId}/retry`
- [ ] `DELETE /api/workspaces/{id}/sources/{sourceId}`

### 4.2 Extractors

- [ ] PDF extraction with pypdf
- [ ] Website extraction with the Firecrawl Python SDK
- [ ] YouTube transcript extraction (Python transcript library)
- [ ] Text and Markdown input

### 4.3 Chunking and embeddings

- [ ] Port `chunking.ts` to Python (about 500 to 800 tokens, 10 to 15% overlap)
- [ ] Embedding client through LangChain (OpenAI embeddings), batched
- [ ] Token counting for cost tracking

### 4.4 Vector store

- [ ] Pinecone client wrapper
- [ ] Upsert with metadata: `workspace_id`, `source_id`, `page`, `chunk_index`
- [ ] Delete vectors by `source_id` before re-indexing
- [ ] Delete Pinecone vectors when a source is deleted, both single and bulk delete (the old version only removed the Postgres rows, see `docs/OLD_VERSION_NOTES.md` issue 16)
  - [ ] Test: after deleting a source, a query on the workspace returns no chunks from it
- [ ] Content hash to skip unchanged sources

### 4.5 Background jobs (Celery)

- [ ] Celery app with Redis broker and result backend
- [ ] Ingestion task: extract, chunk, embed, index
- [ ] Retries with exponential backoff (`autoretry_for`)
- [ ] Celery Beat task: stale-job reaper
- [ ] Source status updates (pending, processing, ready, failed)

### 4.6 Ingestion graph (LangGraph)

- [ ] Graph nodes: store, extract, chunk, embed, index, finalize
- [ ] Checkpointer with `langgraph-checkpoint-postgres`
- [ ] Failure path that marks the source as failed and keeps the error

**Exit criteria:** uploading a PDF, website, YouTube link or text source produces indexed chunks, and a failed job can be retried.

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
- [ ] Pinecone top-k search (about 20), filtered by workspace
- [ ] Top-n context selection (5 to 8)
- [ ] Citation mapping `[1]`, `[2]` to source and page
- [ ] Source overview fallback: when no chunks match, give the model up to 10 newest sources (title, type, status, 400-char snippet) as `[S1]` items
- [ ] System prompt rules: plain text only (no Markdown), strict citation rules, memories never cited (see `docs/OLD_VERSION_NOTES.md` section 10)

### 5.3 Memory and summaries

- [ ] Mem0 client (Python SDK)
- [ ] Load user memory into the prompt
- [ ] Rolling conversation summary as a Celery task, every 8 messages, under 250 words
- [ ] After a summary exists, send only the last 12 messages to the model
- [ ] Tag learned Mem0 memories with `workspace_id` so they never leak to other workspaces
- [ ] Memory endpoints
  - [ ] `GET /api/memories`
  - [ ] `GET /api/memories/search`
  - [ ] `POST /api/memories`
  - [ ] `GET /api/memories/{memoryId}`
  - [ ] `PATCH /api/memories/{memoryId}`
  - [ ] `DELETE /api/memories/{memoryId}`

### 5.4 Safety and quota

- [ ] Input moderation (OpenAI moderation API)
- [ ] Token quota check as a dependency, and usage recording

### 5.5 Chat graph (LangGraph)

- [ ] State model (Pydantic v2): question, workspace, docs, web results, answer, citations, quota
- [ ] Nodes: moderate, route, retrieve, grade documents, generate, cite
- [ ] Checkpointer keyed by conversation ID (`thread_id`)
- [ ] `recursion_limit` set
- [ ] `POST /api/workspaces/{id}/conversations/messages` streams via `StreamingResponse`
- [ ] Map LangGraph stream events to AI SDK UI message stream events
- [ ] Send `citations` as message metadata in the stream (the UI shows source chips live)
- [ ] Return the `X-Conversation-Id` header (new conversations are created on the first message)

### 5.6 Web search (opt-in)

- [ ] Tavily as a LangChain tool
- [ ] Only runs when the user turns web search on
- [ ] Web citations use `[W1]`, `[W2]`

**Exit criteria:** `useChat` in the Next.js client streams answers with citations, and memory and quota work.

---

## Phase 6: Studio Artifacts

- [ ] `GET /api/workspaces/{id}/artifacts`
- [ ] `POST /api/workspaces/{id}/artifacts` (generates the artifact)
- [ ] `GET /api/workspaces/{id}/artifacts/{artifactId}`
- [ ] `DELETE /api/workspaces/{id}/artifacts/{artifactId}`
- [ ] Artifact graph (LangGraph) for each type
  - [ ] Summary
  - [ ] Key Takeaways
  - [ ] Flashcards
  - [ ] Quiz
  - [ ] Mind Map
  - [ ] Report
- [ ] Pydantic v2 output schemas for each artifact type (structured output)
- [ ] Artifact status events (same as `artifactEvents.ts`)

**Exit criteria:** all six artifact types generate and render in the existing UI.

---

## Phase 7: Observability and Evaluation

### 7.1 Telemetry

- [ ] OpenTelemetry for FastAPI, httpx, SQLAlchemy and Celery
- [ ] Request ID in logs and traces
- [ ] Langfuse callback for LangChain and LangGraph
- [ ] Track cost and latency per answer

### 7.2 Evaluation

- [ ] Golden dataset: 50 to 100 Q&A pairs with expected source IDs
- [ ] Retrieval metrics: recall@k, MRR
- [ ] Answer metrics with Ragas: faithfulness, answer relevance, citation accuracy
- [ ] Judge model fixed, temperature 0
- [ ] Check the judge against a small human-labelled sample

### 7.3 Quality gates

- [ ] Contract tests: FastAPI stream compared with recorded AI SDK stream fixtures
- [ ] CI job: small eval subset on PRs that change prompts or retrieval
- [ ] Fail the job on regression thresholds
- [ ] Prompt versions stored in git or Langfuse

**Exit criteria:** a PR that lowers answer quality fails CI.

---

## Phase 8: Frontend Integration and Testing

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
- [ ] Security review
  - [ ] Input validation on every route
  - [ ] Ownership checks on every workspace route
  - [ ] Upload size and type limits
  - [ ] Secrets only from env

**Exit criteria:** the client works with no code change, except the rewrite config.

---

## Phase 9: Deployment and Cutover

- [ ] Production Docker Compose profile (API, worker, beat, Redis, Postgres)
- [ ] Database migration step on startup (`alembic upgrade head`)
- [ ] Deploy the new backend to staging
- [ ] Smoke test on staging
- [ ] Cutover plan
  - [ ] Announce the cutover date
  - [ ] Switch production to the new backend
  - [ ] Keep the old `server/` ready for rollback during the first week
- [ ] Write new docs (the old ones were deleted, see `docs/OLD_VERSION_NOTES.md` for reference)
  - [ ] New root `README.md` (FastAPI architecture and stack)
  - [ ] New root `DEPLOY.md` (Docker Compose and cloud steps, Google OAuth redirect URIs)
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

## Phase 11 (Later): New Features

These are out of scope for parity. Start only after Phase 10.

- [ ] Human approval step in the agent (LangGraph `interrupt()`)
- [ ] Hybrid search (keyword plus vector)
- [ ] Reranking step
- [ ] Multi-provider LLM switching in the UI
