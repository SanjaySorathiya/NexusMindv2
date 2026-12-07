# NexusMind: Old Version Notes

Snapshot of the Express + Prisma + Inngest version, taken before the FastAPI rewrite.

| Item | Value |
| --- | --- |
| Git commit | `a6cb591 Initial commit` (single commit) |
| Snapshot date | 2026-12-02 |
| Branch | `main` |
| Uncommitted at snapshot | `.gitignore` deleted, `README.md` modified, untracked `.Notes/`, `DEPLOY.md`, `client/`, `docker-compose.yml`, `package-lock.json`, `server/` |

**Old code backup:** the old `server/` folder is kept as `BKP_server_nexusmind_v1` in the project root. It is listed in `.gitignore` and will not be committed. Extract it outside the repo when a task needs the old code (for example recording fixtures or checking exact behaviour).

Use this file as the reference for behaviour that the new backend must keep. The FastAPI plan lives in `docs/TODO.md`.

---

## 1. What the App Does

NexusMind groups knowledge into **workspaces**. Each workspace holds its own sources, chats, and generated study artifacts.

| Feature | Summary |
| --- | --- |
| Workspaces | Per-user knowledge spaces |
| Sources | PDF upload, website import, YouTube transcript, text, Markdown |
| Ingestion | Background pipeline: extract, chunk, embed, index in Pinecone |
| Chat (RAG) | Streaming answers with `[1]` citations from workspace sources |
| Web search | Opt-in Tavily tool, cited as `[W1]`, `[W2]` |
| Memory | Mem0 long-term memory plus rolling conversation summaries |
| Studio artifacts | Summary, Takeaways, Flashcards, Quiz, Mind Map, Report |
| Safety | OpenAI moderation on chat input |
| Quota | Lifetime token budget per user |
| Auth | Google sign-in through Better Auth |

---

## 2. Architecture

```
Browser
  │  (cookies, same origin in production via Next.js /api rewrite)
  ▼
Next.js client (client/)            ── Vercel AI SDK useChat for chat
  │  /api/*
  ▼
Express API (server/)               ── Better Auth at /api/auth/*
  │        │            │          │
  │        │            │          └─ Inngest serve at /api/inngest
  ▼        ▼            ▼
Postgres  Pinecone   OpenAI / Mem0 / Tavily / Firecrawl / Cloudinary
(Prisma)  (per-workspace namespace)
  ▲
  │ events (source/created, conversation/summarize, artifact/generate)
Inngest (job queue, cron reaper)
```

---

## 3. Tech Stack

| Layer | Technology | Version or note |
| --- | --- | --- |
| Frontend | Next.js | 16 (`output: "standalone"`) |
| Frontend | React | 19.2.4 |
| Frontend | Tailwind CSS | 4 |
| Frontend | shadcn/ui, Base UI, lucide-react, recharts | UI kit |
| Frontend | TanStack Query | 5 |
| Frontend | Vercel AI SDK | `ai` 7, `@ai-sdk/react` 4 |
| Frontend | Better Auth client | 1.6 |
| Backend | Express | 5 |
| Backend | TypeScript | 7 (`typescript` in server) |
| Backend | Zod | 4 (validation) |
| Backend | Prisma | 7, `prisma-client` generator, output `src/generated/prisma` |
| Backend | Postgres adapter | `@prisma/adapter-pg`, `pg` |
| Backend | Better Auth | 1.6, Prisma adapter, Google provider |
| Backend | Inngest | 4 (jobs and cron) |
| Backend | AI SDK | `ai` 7, `@ai-sdk/openai` 4 |
| Backend | OpenAI SDK | `openai` 7 (moderation, embeddings) |
| Backend | Pinecone | `@pinecone-database/pinecone` 8 |
| Backend | Mem0 | `mem0ai` 3 |
| Backend | Tavily | `@tavily/core` 0.7 |
| Backend | Firecrawl | `firecrawl` 4 (website to markdown) |
| Backend | YouTube transcripts | `youtube-transcript` 1 |
| Backend | PDF text | `unpdf` 1 |
| Backend | Media storage | Cloudinary (`cloudinary` 2) |
| Backend | Uploads | `multer` 2, memory storage |
| Runtime | Node.js | 22.x (both packages) |
| Database | PostgreSQL | 16 (Docker image `postgres:16-alpine`) |

---

## 4. Repository Layout

| Path | Purpose |
| --- | --- |
| `client/app/` | Next.js routes: `layout.tsx`, `page.tsx`, `sign-in/`, `workspace/` |
| `client/features/` | Feature folders: `artifacts`, `chat`, `conversations`, `sources`, `workspaces` |
| `client/hooks/` | `use-require-auth`, `use-user-quota`, `use-debounced-value`, `use-mobile` |
| `client/lib/` | `api.ts` (fetch wrapper), `auth-client.ts`, `config.ts`, `query-keys.ts`, `utils.ts` |
| `client/AGENTS.md` | Warns that Next.js 16 has breaking changes. Read `node_modules/next/dist/docs/` before writing code. |
| `server/src/index.ts` | Express app, CORS, routers, Inngest serve, error handler |
| `server/src/routes/` | One router per feature |
| `server/src/controllers/` | HTTP handlers and job steps |
| `server/src/services/` | Prisma queries and business logic |
| `server/src/lib/` | External clients: OpenAI, Pinecone, Mem0, Tavily, Firecrawl, YouTube, PDF, Cloudinary, quota, moderation, chunking, RAG retrieval |
| `server/src/lib/aiConfig.ts` | Model names and RAG tuning constants |
| `server/src/inngest/` | Job definitions and event client |
| `server/src/validators/` | Zod schemas for request bodies and params |
| `server/src/middleware/` | `requireAuth`, `upload` (multer), `errorHandler` |
| `server/src/types/errors.ts` | `AppError` classes with HTTP status codes |
| `server/prisma/schema.prisma` | Data model |
| `server/prisma/migrations/` | SQL migrations |
| `server/api/index.ts` | Vercel serverless entry point |
| `server/scripts/verify-quota.ts` | Quota check script |
| `server/vercel.json` | Rewrites all paths to `/api/index`, max duration 60 s |
| `server/skills-lock.json` | Agent skills lock file (not app code) |
| `.Notes/` | Architecture diagrams and screenshots (see section 16) |
| `DEPLOY.md` | Docker and Vercel deployment guide |
| `docker-compose.yml` | `postgres`, `server`, `client` services |

---

## 5. Environment Variables

### Server (`server/.env`)

| Variable | Required | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | Yes | Postgres connection string |
| `BETTER_AUTH_SECRET` | Yes | Auth signing secret |
| `BETTER_AUTH_URL` | Yes | Auth base URL (API) |
| `CLIENT_URL` | Yes | Allowed CORS origin and trusted origin for auth |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Yes | Google sign-in |
| `OPENAI_API_KEY` | Yes | Chat, embeddings, moderation, artifacts, summaries |
| `PINECONE_API_KEY` | Yes | Vector store |
| `PINECONE_INDEX` | Optional | Defaults to `nexusmind` |
| `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET` | Yes for PDFs | PDF storage |
| `CLOUDINARY_FOLDER` | Optional | Defaults to `nexusmind/pdfs` |
| `FIRECRAWL_API_KEY` | Optional | Website import (import returns an error if missing) |
| `TAVILY_API_KEY` | Optional | Web search tool (silently disabled if missing) |
| `MEM0_API_KEY` | Optional | Memory (memory calls fail or return empty if missing) |
| `INNGEST_DEV` | Local | Set to `1` to disable event signing in dev |
| `INNGEST_EVENT_KEY`, `INNGEST_SIGNING_KEY`, `INNGEST_SERVE_ORIGIN` | Production | Inngest Cloud |
| `INNGEST_BASE_URL` | Docker | Points to the Inngest dev server (`http://host.docker.internal:8288`) |
| `TOKEN_QUOTA_PER_USER` | Optional | Lifetime token budget, default `50000` |
| `PORT` | Optional | Default `8080` |
| `VERCEL` | Set by Vercel | When `1`, Express does not call `listen` |

### Client (`client/.env.local`)

| Variable | Purpose |
| --- | --- |
| `NEXT_PUBLIC_API_URL` | API base URL. Local default `http://localhost:8080`. Empty in production (same-origin rewrite). |
| `API_ORIGIN` | Server-side only. Vercel project value used by `next.config.ts` to proxy `/api/*` to the API. Compiled at build time. |
| `NEXT_PUBLIC_WEB3FORMS_KEY` | Feedback form key |

---

## 6. Data Model

All tables use Prisma `@@map` names in snake or lower case.

| Model (table) | Key fields | Notes |
| --- | --- | --- |
| `User` (`user`) | `id`, `name`, `email` (unique), `tokenUsage` (Int, default 0) | `tokenUsage` is the lifetime quota counter |
| `Session` (`session`) | `token` (unique), `expiresAt`, `userId` | Better Auth sessions |
| `Account` (`account`) | `providerId`, `accountId`, tokens | Better Auth OAuth accounts |
| `Verification` (`verification`) | `identifier`, `value`, `expiresAt` | Better Auth verification |
| `Workspace` (`workspace`) | `title`, `description`, `icon`, `defaultModel` | Default model string is `gpt-40-mini` (typo, see section 15) |
| `Source` (`source`) | `type` (PDF, WEBSITE, YOUTUBE, TEXT, MARKDOWN), `status` (PENDING, PROCESSING, READY, FAILED), `content` (full text), `url`, `metadata` (JSON) | Metadata holds `fileUrl`, `publicId`, `pages`, `pageCount`, `chunkCount`, `indexedAt`, `processingError`, `videoId`, `importedFrom` |
| `SourceChunk` (`source_chunk`) | `sourceId`, `index`, `content`, `tokenCount`, `metadata` (JSON with `page`) | Unique on `(sourceId, index)` |
| `Conversation` (`conversation`) | `title`, `summary`, `summaryMessageCount`, `summarizedAt` | Rolling summary |
| `Message` (`message`) | `role` (USER, ASSISTANT), `content`, `citations` (JSON) | Citations stored per assistant message |
| `LearningArtifact` (`learning_artifact`) | `type` (SUMMARY, TAKEAWAYS, FLASHCARDS, QUIZ, MINDMAP, REPORT), `status`, `content` (JSON), `sourceIds` (String[]), `metadata` | Generated asynchronously |

**Cascades:** deleting a user deletes workspaces. Deleting a workspace deletes sources, conversations, and artifacts. Deleting a source deletes chunks. Deleting a conversation deletes messages.

**Vectors (Pinecone, not in Postgres):** one namespace per workspace. Vector ID = chunk ID. Metadata: `workspaceId`, `sourceId`, `chunkId`, `chunkIndex`, `sourceTitle`, `sourceType`, `text` (truncated to 35,000 chars), `page` (PDFs only).

---

## 7. API Routes

All routes except `/`, `/health`, and `/api/auth/*` require a session (`requireAuth`, returns 401 `{ "error": "Unauthorized" }`).

| Method | Path | Notes |
| --- | --- | --- |
| ALL | `/api/auth/*` | Better Auth handler (Google sign-in, session, sign-out) |
| GET | `/` | `{ "message": "Hello" }` |
| GET | `/health` | `{ "status": "ok" }` |
| GET | `/api/user/quota` | `{ usage, limit, isExhausted }` |
| GET | `/api/workspaces` | List workspaces |
| POST | `/api/workspaces` | Create workspace (201) |
| GET | `/api/workspaces/:workspaceId` | Get workspace |
| PATCH | `/api/workspaces/:workspaceId` | Update (at least one field) |
| DELETE | `/api/workspaces/:workspaceId` | Delete workspace, its vectors too (204) |
| GET | `/api/workspaces/:workspaceId/sources` | Query: `q`, `type`, `status` |
| GET | `/api/workspaces/:workspaceId/sources/:sourceId` | Get source |
| POST | `/api/workspaces/:workspaceId/sources/text-markdown` | Body: `type` (TEXT or MARKDOWN), `title`, `content` (201) |
| POST | `/api/workspaces/:workspaceId/sources/pdf` | Multipart, field `file`, optional `title`, PDF only, 4 MB max |
| POST | `/api/workspaces/:workspaceId/sources/website` | Body: `url`, optional `title`. Scrapes synchronously. |
| POST | `/api/workspaces/:workspaceId/sources/youtube` | Body: `url`, optional `title`. Fetches transcript synchronously. |
| POST | `/api/workspaces/:workspaceId/sources/bulk-delete` | Body: `sourceIds[]` (204). Deletes DB rows only, Pinecone vectors stay (see issue 16). |
| POST | `/api/workspaces/:workspaceId/sources/:sourceId/retry` | Only when status is not PROCESSING or READY |
| DELETE | `/api/workspaces/:workspaceId/sources/:sourceId` | Deletes source row and its chunk rows (204). Pinecone vectors stay (see issue 16). |
| GET | `/api/workspaces/:workspaceId/conversations` | Sorted by `updatedAt` desc |
| POST | `/api/workspaces/:workspaceId/conversations` | Create empty conversation |
| POST | `/api/workspaces/:workspaceId/conversations/messages` | Streams chat (AI SDK UI message stream). Header `X-Conversation-Id` returns the ID. |
| GET | `/api/workspaces/:workspaceId/conversations/:conversationId/messages` | Message history |
| DELETE | `/api/workspaces/:workspaceId/conversations/:conversationId` | Delete (204) |
| GET | `/api/workspaces/:workspaceId/artifacts` | List artifacts |
| POST | `/api/workspaces/:workspaceId/artifacts` | Body: `type`, optional `title` (max 120), optional `sourceIds[]` |
| GET | `/api/workspaces/:workspaceId/artifacts/:artifactId` | Get artifact |
| DELETE | `/api/workspaces/:workspaceId/artifacts/:artifactId` | Delete artifact |
| GET | `/api/memories` | List user memories (up to 100) |
| GET | `/api/memories/search` | Search memories |
| POST | `/api/memories` | Create manual memory |
| GET | `/api/memories/:memoryId` | Get memory |
| PATCH | `/api/memories/:memoryId` | Update memory |
| DELETE | `/api/memories/:memoryId` | Delete memory |
| ALL | `/api/inngest` | Inngest function endpoint |

**Route quirks:** `/api/workspaces/:id/sources` and the other nested routers use `mergeParams`. The `POST /api/workspaces/:id/conversations/messages` route is the streaming chat. Its body follows the AI SDK `useChat` shape.

---

## 8. Background Jobs (Inngest)

| Function | Trigger | Retries | What it does |
| --- | --- | --- | --- |
| `process-source` | Event `source/created` | 3 | Mark PROCESSING, extract, chunk, embed and index, mark READY. On error, mark FAILED. |
| `summarize-conversation` | Event `conversation/summarize` | 2 | Rolling summary, then push recent messages to Mem0 |
| `generate-artifact` | Event `artifact/generate` | 2 | Generate the artifact and set status |
| `reap-stale-sources` | Cron `*/10 * * * *` | 0 | Mark sources and artifacts stuck for more than 5 minutes as FAILED |

**Events sent by the API:**
- `source/created` with `{ sourceId, workspaceId }` (every source type)
- `conversation/summarize` with `{ conversationId, userId }` (when `messageCount % 8 === 0`)
- `artifact/generate` (sent by the artifact service)

**Note:** `inngest/client.ts` types only the first two events. The artifact event has no type.

---

## 9. Ingestion Pipeline (How Each Source Type Works)

| Source type | Where the text comes from | When | Notes |
| --- | --- | --- | --- |
| PDF | `unpdf` extraction at upload time, per page. Stored in `metadata.pages`. | Upload request | Scanned PDFs are rejected ("Scanned PDF not supported"). The file goes to Cloudinary after extraction. |
| WEBSITE | Firecrawl scrape to markdown | Import request (synchronous) | Errors if the page has no markdown |
| YOUTUBE | `youtube-transcript` | Import request (synchronous) | Transcript capped at 60,000 chars. Only standard URL patterns are supported. |
| TEXT, MARKDOWN | Body content | Create request | Stored as-is |

**Processing steps (`process-source`):**
1. Mark PROCESSING.
2. Extract. For PDFs, use stored pages. Else re-download from Cloudinary. Else use stored `content`.
3. Save text to `source.content`.
4. Chunk. With pages, use `chunkPages` (chunks never cross a page). Else use `chunkText`.
5. Delete old chunk rows, then insert new ones.
6. Embed in batches of 50 (`text-embedding-3-small`, 1536 dims).
7. Upsert to Pinecone in batches of 100, into the workspace namespace.
8. Mark READY with `chunkCount` and `indexedAt`.

**Chunking rules (`lib/chunking.ts`):** separators are tried in order: `\n\n`, `\n`, `. `, ` `, then raw characters. Default size 1000 chars, overlap 100 (overlap only applies to the raw character fallback). `tokenCount` is stored as `ceil(chars / 4)`.

---

## 10. Chat (RAG) Flow

Steps in `conversationService.streamWorkspaceConversation`:

1. Resolve the model. Use the request value or the workspace `defaultModel`. Fall back to `gpt-4o-mini` when the value is not in `CHAT_MODELS`.
2. Enable web search only if the request asks for it and `TAVILY_API_KEY` is set.
3. Take the last user message. Error if empty (400, "A user message is required").
4. **Moderation** (OpenAI `omni-moderation-latest`). Flagged input returns 400 with `details.categories`.
5. **Quota check.** Returns 402 when usage is at or above the limit.
6. Resolve the conversation (create one if no ID is given, with the title from the first message).
7. Save the user message.
8. In parallel:
   - Retrieve chunks: embed the query, Pinecone `topK = 6` in the workspace namespace, drop matches below `RAG_MIN_SCORE = 0.15`.
   - Search Mem0 for this user, scoped to the workspace.
   - Load the source overview (up to 10 newest sources, 400-char snippets, includes non-READY sources).
9. Build the system prompt (section 11).
10. Trim history to the last 12 messages when a summary exists.
11. Stream with `streamText` (`gpt-4o-mini` or `gpt-4o`). With web search on, `web_search` is a tool and `stopWhen: isStepCount(3)`.
12. Attach `citations` as message metadata for the live UI.
13. **On finish:** save the assistant message with citations (workspace sources plus web results), touch `updatedAt`, set the title if empty, queue a summary every 8 messages, and call Mem0 `add` (not awaited).
14. Record token usage (fire-and-forget) from the stream's `totalTokens`.

**Citation object (stored in `message.citations`):** `sourceId`, `sourceTitle`, `sourceType`, `chunkId`, `chunkIndex`, `page?`, `excerpt` (280 chars), `score`. Web citations use `sourceType: "WEB"`, `sourceTitle`, `url`, `excerpt`.

### System prompt rules (preserve the behaviour)

- Plain text only. No Markdown. Lists use `- ` or `1.`.
- With chunks: cite every factual claim as `[1]`, `[1][3]`, and so on. Never invent block numbers.
- With no chunks but sources exist: use the source catalog (`[S1]`, and so on) for overview questions. Never invent `[n]` citations. Say when a source is still processing or failed.
- With no sources: answer from general knowledge and suggest adding sources.
- Web search on: cite as `[W1]`, `[W2]`.
- Memories are for tone only. They are never cited like `[1]`.

---

## 11. Conversation Summary and Memory

- **Summary job:** runs every 8 persisted messages. Uses the full transcript and the previous summary. Output is under 250 words, third person. Saved to `conversation.summary`.
- **Chat context:** after a summary exists, only the last 12 UI messages are sent to the model.
- **Mem0:** after each chat turn, the user and assistant text are added with `source: "learned"`, `conversationId`, and `workspaceId` (so memories do not leak across workspaces). The summary job also adds the last 16 messages.
- **Manual memories:** `source: "manual"` in metadata. Learned or manual is derived from metadata.
- Mem0 errors are logged and do not stop the chat.

---

## 12. Studio Artifacts

| Type | Output shape |
| --- | --- |
| SUMMARY | `{ markdown }` |
| TAKEAWAYS | `{ items: string[] }` (3 to 20) |
| FLASHCARDS | `{ cards: [{ front, back }] }` (3 to 30) |
| QUIZ | `{ questions: [{ question, options[2..5], correctIndex, explanation }] }` (3 to 15) |
| MINDMAP | `{ nodes: [{ id, label }], edges: [{ id, source, target }] }` (2 to 40 nodes) |
| REPORT | `{ markdown, sections: [{ title, content }] }` |

**Generation rules:**
- Source text comes from READY sources (or the selected `sourceIds`). It is joined with `# Title` headers and capped at 120,000 chars.
- Errors: 400 if no READY sources, or if selected sources have no text.
- Each type checks quota before the call and records usage after it.
- Model: `CHAT_MODEL` (`gpt-4o-mini`). Uses `generateText` (not streamed) with `Output.object` (structured output) for all types except SUMMARY.
- Artifacts are created with status PENDING, then generated by the Inngest job.

---

## 13. Auth and Sessions

- **Library:** Better Auth with the Prisma adapter (Postgres). Only the Google provider is configured.
- **Mount point:** `app.all("/api/auth/{*any}", toNodeHandler(auth))`. This is mounted before `express.json()`.
- **Frontend:** `createAuthClient` with `credentials: "include"`. `useSession`, `signIn`, and `signOut` are exported from `client/lib/auth-client.ts`.
- **Guard:** `requireAuth` calls `auth.api.getSession` with the request headers. It sets `req.session` (typed as `Session`) and returns 401 on failure.
- **Cookies:** `app.set("trust proxy", 1)` so secure cookies work behind Vercel's HTTPS proxy.
- **CORS:** one origin (`CLIENT_URL`), credentials on, `X-Conversation-Id` exposed.
- **Per-user isolation:** every workspace query checks `userId`. Missing or foreign records return 404.

---

## 14. Errors, Limits, and Timeouts

### Error response shape

All errors are JSON. Most have `{ "error": "message" }`. Some add `details`.

| Error class | HTTP | Body |
| --- | --- | --- |
| `ValidationError` | 400 | `{ error, details? }` |
| Zod error | 400 | `{ error: "Validation failed", details: { field: [msgs] } }` |
| Multer error | 400 | `{ error }` |
| Non-PDF upload | 400 | `{ error: "Only PDF files are allowed" }` |
| Moderation flagged | 400 | `{ error: "Message flagged by content policy", details: { categories } }` |
| Unauthorized | 401 | `{ error: "Unauthorized" }` |
| Not found | 404 | `{ error }` |
| Conflict | 409 | `{ error }` |
| Quota exceeded | 402 | `{ error: "Token quota exceeded", details: { usage, limit } }` |
| Cloudinary 403 | 400 | Message about API key upload permission |
| Anything else | 500 | `{ error: "Internal server error" }` |

### Limits

| Limit | Value |
| --- | --- |
| PDF upload size | 4 MB (Vercel body limit 4.5 MB) |
| PDF type | `application/pdf` only |
| Lifetime token quota | 50,000 (`TOKEN_QUOTA_PER_USER`) |
| Workspace title | 120 chars |
| Workspace description | 500 chars |
| Workspace icon | 8 chars |
| Source title | 200 chars |
| Artifact title | 120 chars |
| Artifact source text | 120,000 chars |
| YouTube transcript | 60,000 chars |
| Pinecone metadata text | 35,000 chars per chunk |
| Mem0 list | 100 memories |
| Tavily results | 5 per search (`basic` depth) |
| Client request timeout | 15 s (`lib/api.ts`) |
| Vercel function max duration | 60 s (`vercel.json`) |
| Stale job threshold | 5 minutes (`STALE_PROCESSING_MINUTES`) |

---

## 15. Constants (`server/src/lib/aiConfig.ts`)

| Constant | Value | Purpose |
| --- | --- | --- |
| `CHAT_MODEL` | `gpt-4o-mini` | Default chat and artifact model |
| `CHAT_MODELS` | `gpt-4o-mini`, `gpt-4o` | Allowed models |
| `EMBEDDING_MODEL` | `text-embedding-3-small` | Embeddings |
| `EMBEDDING_DIMENSIONS` | 1536 | Must match the Pinecone index |
| `CHUNK_SIZE` | 1000 | Characters per chunk |
| `CHUNK_OVERLAP` | 100 | Overlap for raw character fallback |
| `RAG_TOP_K` | 6 | Chunks retrieved per query |
| `RAG_MIN_SCORE` | 0.15 | Cosine cutoff. Tuned for `text-embedding-3-small`. A higher value makes the bot say it cannot see the sources. |
| `CONVERSATION_SUMMARY_INTERVAL` | 8 | Messages between summaries |
| `RECENT_MESSAGE_WINDOW` | 12 | UI messages sent after a summary |
| `STALE_PROCESSING_MINUTES` | 5 | Reaper threshold |

**Pinecone index:** name from `PINECONE_INDEX` (default `nexusmind`). Serverless on AWS `us-east-1`, dimension 1536, metric cosine. Created automatically on first use.

---

## 16. Deployment

### Docker Compose (self-hosting)

| Service | Image or build | Port |
| --- | --- | --- |
| `postgres` | `postgres:16-alpine` | 5435 to 5432 |
| `server` | `server/Dockerfile` | 8080 |
| `client` | `client/Dockerfile` | 3001 |

- Server container runs `prisma migrate deploy` at start, then `node dist/index.js`.
- Inngest dev server runs on the host at port 8288. The server reaches it through `host.docker.internal`.
- Quick start: `cp server/.env.example server/.env`, then `docker compose up --build`.

### Vercel (cloud)

- Two projects: the web client and the API (`server/`).
- API: `vercel.json` sends all paths to `api/index.ts`. Build command `npx prisma generate`.
- Web: `API_ORIGIN` is set in the project env. `next.config.ts` rewrites `/api/*` to the API.
- Hosted Postgres and Inngest Cloud for jobs.

### Production domains and OAuth setup

| Item | Value |
| --- | --- |
| Web (live) | `https://nexusmind.sanjaysorathiya.dev` |
| API (live) | `https://nexusmindapi.sanjaysorathiya.dev` (health: `/health`) |
| Repo | `https://github.com/SanjaySorathiya/NexusMind` |
| Google OAuth JS origin | The web URL |
| Google OAuth redirect URI (prod) | `https://nexusmindapi.sanjaysorathiya.dev/api/auth/callback/google` |
| Google OAuth redirect URI (local) | `http://localhost:8080/api/auth/callback/google` |
| Deploy order | API project first, then web project (web needs the API URL for `API_ORIGIN`) |
| Production rule | Do not set `NEXT_PUBLIC_API_URL`. The browser calls `/api/*` on the web domain and Next.js forwards to `API_ORIGIN`. |
| Custom domain change | Update `CLIENT_URL` in the API, plus Google OAuth origins and redirect URIs, then redeploy the API |

Keep the same callback path (`/api/auth/callback/google`) in FastAPI, so the Google OAuth client settings do not need to change.

### Local development

- Client on port 3001 (`npm run dev`). Server on port 8080 (`npm run dev`, which uses `tsx watch`).
- Client defaults to `http://localhost:8080` when not in production.

---

## 17. Known Issues and Quirks

| # | Issue | Location | Impact |
| --- | --- | --- | --- |
| 1 | `defaultModel` default is `gpt-40-mini` (zero, not `o`) | `schema.prisma` | Invalid model string. The code falls back to `gpt-4o-mini` because the value is not in `CHAT_MODELS`, so it works by accident. |
| 2 | `importWebSearchSchema` is defined but no route uses it | `validators/sourceValidator.ts` | Dead code |
| 3 | Event type union does not include `artifact/generate` | `inngest/client.ts` | Event is untyped |
| 4 | `CHAT_MODELS` is defined twice (`aiConfig.ts` and `workspaceValidator.ts`) | Two files | Easy to drift |
| 5 | Quota check runs before generation but is not atomic | `quota.ts`, all generation paths | Concurrent requests can exceed the limit |
| 6 | Token usage from ingestion (embeddings) is not counted | `openAI.ts` | Embedding cost is free for the user |
| 7 | Moderation runs only on chat, not on artifacts or source text | `conversationService.ts` | Generated content is not screened |
| 8 | Website and YouTube imports run synchronously in the request | `sourceController.ts` | Slow pages can hit the 60 s Vercel limit |
| 9 | Full source text is stored in Postgres and again in chunks | `source.content` and `source_chunk` | Duplicate storage |
| 10 | PDF pages stored in `source.metadata` JSON | `sourceChunkController.ts` | Large rows for big PDFs |
| 11 | Pinecone text metadata truncated to 35,000 chars | `embedAndIndexSource` | Long chunks lose text in retrieval |
| 12 | Mem0 `add` is not awaited in chat | `conversationService.ts` | Errors only logged |
| 13 | Token usage is fire-and-forget in chat | `onFinish` in `streamText` | A failed update is only logged |
| 14 | `RAG_MIN_SCORE` comment notes that a higher value hides all chunks | `aiConfig.ts` | Changing the model needs a re-tune |
| 15 | `client/AGENTS.md` warns that Next.js 16 differs from older docs | `client/` | Read the bundled docs before changing client code |
| 16 | **Deleting a source (single or bulk) does not delete its Pinecone vectors.** Only the Postgres rows are removed. Retrieval searches the workspace namespace without checking the source still exists. | `sourceService.ts` (`deleteSourceForWorkspace`), `sourceController.ts` | Deleted source text can still be retrieved and cited in chat. Orphan vectors also stay in Pinecone. Only retry and workspace delete clean up vectors. Fix in the rewrite. |
| 17 | **Memory create and update return 500 even though the change is saved.** Mem0 returns no record at once, so the code throws. `GET /api/memories/:id` after delete also returns 500, not 404. Seen when recording the contract fixtures. | memory service and controller | The rewrite must return 201, 200 and 404. Do not copy this. |

---

## 18. Behaviour to Preserve in the Rewrite

These are the parts the frontend depends on.

| Area | Must stay the same |
| --- | --- |
| Chat stream | AI SDK UI message stream format. `X-Conversation-Id` header on the stream response. |
| Chat citations | Metadata on the streamed message, and the stored `citations` JSON shape |
| Chat prompt | Plain-text reply rule and citation rules (section 10) |
| Status codes | 201 on create, 204 on delete, 401, 402 quota, 400 moderation, 404 not found |
| Error shape | `{ error, details? }`, with Zod `details` as `fieldErrors` |
| Quota endpoint | `{ usage, limit, isExhausted }` |
| Source statuses | PENDING, PROCESSING, READY, FAILED, plus `processingError` in metadata |
| Retry rule | Retry is refused when the source is PROCESSING or READY |
| Reaper | Stale sources and artifacts marked FAILED after 5 minutes, checked every 10 minutes |
| Artifact shapes | Section 12 JSON, so the UI renders without change |
| Memory scope | Learned memories are tagged with the workspace |
| Auth | Google sign-in, cookie session, same-origin `/api` in production |

Recorded request and response samples for these are in `backend/tests/fixtures/contract/` (see its `README.md`).

---

## 19. Diagrams and Screenshots

Stored in `.Notes/`:

| File | Shows |
| --- | --- |
| `Architecture-Overview.png` | Whole system |
| `Auth-Flow.png` | Login and session |
| `DOCKER_DEPLOY.png` | Docker deployment |
| `Deployment.png` | Cloud deployment |
| `Query-Chat-Flow.png` | Chat RAG flow |
| `RAG-Ingestion-Pipeline.png` | Ingestion pipeline |
| `Workspace-Flow.png` | Workspace flow |
| `screenshots/` | UI screenshots |

---

## 20. Dev Commands

| Where | Command | Purpose |
| --- | --- | --- |
| `client/` | `npm run dev` | Next.js dev server on port 3001 |
| `client/` | `npm run build`, `npm run typecheck`, `npm run lint`, `npm run format` | Build and checks |
| `server/` | `npm run dev` | `tsx watch src/index.ts` |
| `server/` | `npm run build` | `prisma generate` and `tsc` |
| `server/` | `npm run start` | `node dist/index.js` |
| `server/` | `npm run typecheck` | Type check only |
| `server/` | `npx prisma migrate dev` | Create or apply migrations (dev) |
| `server/` | `npx prisma migrate deploy` | Apply migrations (production) |
| Root | `docker compose up --build` | Full stack in containers |
