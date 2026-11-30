# AI Interview Prep Kit

Turns a job description + a company URL into a structured, editable interview
preparation kit: a company brief, a role breakdown, a categorised question
bank, flashcards, and a day-by-day study schedule.

Under the hood it's an agentic RAG pipeline: a **LangGraph** workflow whose
research agent gathers sources through an **MCP** server, indexes them into a
per-kit vector store, and grounds every generation step in retrieved passages.

## Live deployment

- **App**: http://140.245.244.19:8080/
- **API docs (Swagger UI)**: http://140.245.244.19:8080/api/docs
- **OpenAPI spec (JSON)**: http://140.245.244.19:8080/api/docs.json

## Tech stack

| Layer | Choice |
|---|---|
| Frontend | Next.js 16 (App Router) + Tailwind CSS 4 |
| Backend | Python 3.12, FastAPI, Uvicorn |
| Orchestration | LangGraph (`StateGraph`, parallel branches, conditional edges, a tool-calling subgraph) |
| LLM | Groq (`openai/gpt-oss-120b`) via LangChain (`langchain-groq`), schema-enforced structured output |
| Tools | MCP server (`mcp` / FastMCP) consumed through `langchain-mcp-adapters` |
| RAG | Gemini `gemini-embedding-001` (768-d), `RecursiveCharacterTextSplitter`, a custom LangChain `VectorStore` persisted in MongoDB |
| Search | Tavily (public interview-discussion search) |
| Database | MongoDB (PyMongo async client) |
| Auth | JWT in an httpOnly cookie, bcrypt password hashes |
| Tests | pytest (unit, graph, agent, MCP and route tests) |

## Architecture

```
apps/web ── fetch (credentials: include) ──▶ apps/api-py (FastAPI)
                                                 │
                     routes: auth, kits, builder, regenerate, practice, retrieval
                                                 │
                                  pipeline/graph.py  (LangGraph StateGraph)
                                                 │
   ┌──────────────────────┬──────────────────────┼─────────────────────┬────────────────────┐
agents/research.py     rag/                  llm/prompts/          scheduling/         schema/
(tool-calling agent)   (chunk, embed,        (one structured       (coverage check,    (kit contract +
       │                store, retrieve)      chain per step)       day allocator)      cross-ref checks)
       ▼
mcp_server.py ── crawl_company_site · search_interview_discussion · fetch_page
       │
security/ (SSRF guard, safe fetch, robots.txt) + retrieval/ (crawler, Tavily)
```

The HTTP API and the batch CLI run the same graph; there is no second
implementation.

## The generation graph

```
START ──▶ extract_requirements ──────────────────────▶ generate_flashcards ──┐
  │                    │                                                      │
  └──▶ research ──▶ build_index ──▶ write_brief ─────────────────────────────┤
      (agent +     (chunk +            │                                      ├──▶ assemble ──▶ END
       MCP tools)   embed)             ▼                                      │
                             generate_questions ──▶ check_coverage ──done──▶ coverage_done
                                                      │      ▲
                                            gaps left ▼      │
                                                   close_gaps ┘
```

- **Parallel fan-out.** Requirement extraction (JD only) and company research
  (network-bound) start together. `generate_questions` waits on both;
  `assemble` waits on the brief, the flashcards and the coverage loop.
- **Coverage loop as a conditional edge.** `check_coverage` is plain code: a
  requirement with no covering question is a gap. The router sends gaps to
  `close_gaps`, which regenerates questions for exactly those requirements,
  then loops back. It stops when everything is covered, after 3 extra passes,
  or when a pass produces nothing new. Anything still uncovered is reported in
  `coverage` and `warnings`, never hidden.
- **Hiring process changes the output.** If retrieved hiring-page or
  discussion passages mention a system-design round, a dedicated
  system-design pass runs over the must-have technical requirements.
- **Observable.** Every node records its duration and key facts (tool calls,
  chunks indexed, coverage per pass). `GET /api/kits/{id}/trace` returns it.

## Research agent and MCP

`agents/research.py` is a LangGraph subgraph: `agent ⇄ tools → ensure_coverage`.
The model (Groq, tool calling) decides which tools to call. The tools come
from Trao's own MCP server, `trao-research` (`app/mcp_server.py`):

| Tool | What it does |
|---|---|
| `crawl_company_site(url)` | Same-origin BFS crawl, keyword-ranked link discovery, robots.txt respected, ≤ 12 pages |
| `search_interview_discussion(company)` | Tavily search for public write-ups of the interview process |
| `fetch_page(url)` | One page, through the same SSRF-guarded fetcher |

The server runs two ways: **streamable HTTP**, mounted in the API at
`/api/mcp/` behind a bearer token (`MCP_TOKEN`), which is what the deployed
graph uses; and **stdio** (`python -m app.mcp_server`), which the batch CLI
spawns. Any other MCP client can use the same tools.

Guardrails around the agent:

- **Tool policy before every call.** Crawls and fetches are limited to the
  company's own origin, so instructions injected into a crawled page can't
  steer the agent to other hosts or internal addresses. Each tool also has a
  per-run budget. Rejected calls are logged and returned to the model as
  observations.
- **Compact observations.** Full tool output goes into the RAG corpus; the
  model only sees a summary (URLs, titles, short previews). Twelve raw pages
  would blow Groq's per-minute token budget on the first turn.
- **Off-topic search results are dropped.** Results that don't mention the
  company are discarded, since search engines pad thin results with
  near-misses.
- **Deterministic floor.** `ensure_coverage` runs the crawl and the search if
  the agent skipped them, so a kit never depends on the model remembering.
- **Transport failure.** If the MCP connection breaks mid-run, research is
  redone with the same tool functions in-process and a warning is recorded.

## RAG

1. **Corpus.** Crawled pages (tagged `company_page` / `hiring_page`), Tavily
   results (`discussion`) and Tavily's answer (`search_answer`).
2. **Chunking.** `RecursiveCharacterTextSplitter` (900 chars, 120 overlap), each
   chunk prefixed with its page title. At most 8 chunks per source and 64 per
   kit, with hiring and discussion material first. The cap is sized to the
   Gemini free tier (≈100 embedded texts/minute) so query embeddings still fit.
3. **Embeddings.** `gemini-embedding-001` at 768 dimensions, task-typed
   (`RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY`) and L2-normalised. 429s wait for
   the server's `retryDelay`, and query embeddings are cached. Without a key,
   a feature-hashing embedder keeps the pipeline working lexically.
4. **Vector store.** `rag/store.py` implements LangChain's `VectorStore`
   interface: exact cosine k-NN with one matrix-vector product, plus metadata
   filters. A kit has at most 64 chunks, so exact search is faster and simpler
   than an ANN index; Atlas Vector Search or pgvector could replace it
   without touching the graph. Chunks and their vectors are persisted per kit
   in the `kit_chunks` collection.
5. **Retrieval per node.** The brief retrieves "what the company does /
   culture / hiring" passages. Each question category retrieves passages for
   its own requirements plus hiring-process passages, filtered by kind.
   Prompts get numbered passages with source URLs, inside an untrusted-content
   fence, within a character budget.
6. **Reuse.** Regenerating the brief or a question category retrieves from the
   stored index, so there is no re-crawling or re-embedding.
   `POST /api/kits/{id}/search` exposes the index directly.

## Repository layout

```
apps/
  api-py/   FastAPI backend, LangGraph pipeline, MCP server, batch CLI, tests
    app/
      agents/       research agent (LangGraph subgraph)
      pipeline/     kit graph, retrieval queries, single-section regeneration
      rag/          embeddings, vector store, chunking, Mongo persistence
      research/     tool implementations + MCP client wiring
      mcp_server.py MCP server (stdio / streamable HTTP)
      llm/          structured-output chains and prompts
      retrieval/    crawler, page cleaner, Tavily search
      security/     SSRF guard, safe fetch, robots.txt
      scheduling/   coverage check, day allocator
      schema/       kit contract and API models
      routes/, auth/, state/, cli/
    tests/
  web/      Next.js frontend
```

## Setup: local

1. Backend (Python 3.12):
   ```
   cd apps/api-py
   python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
   pip install -r requirements-dev.txt
   cp .env.example .env    # then fill in the keys below
   uvicorn app.main:app --reload --port 4000
   ```
2. Frontend:
   ```
   cd apps/web && npm install
   cp .env.example .env.local   # points at http://localhost:4000
   npm run dev
   ```
3. API docs are served by the backend at `http://localhost:4000/api/docs`.

## Environment variables (`apps/api-py/.env`)

| Variable | Purpose |
|---|---|
| `GROQ_API_KEY` / `GROQ_MODEL` | LLM calls (default model `openai/gpt-oss-120b`) |
| `TAVILY_API_KEY` | Public interview-discussion search |
| `GEMINI_API_KEY` / `GEMINI_EMBEDDING_MODEL` | Embeddings for the RAG index; without a key, lexical fallback |
| `RAG_MAX_CHUNKS` | Corpus cap per kit (default 64) |
| `MCP_TOKEN` | Enables the MCP endpoint at `/api/mcp/` and authenticates calls to it |
| `MCP_SERVER_URL` | Where the graph reaches the MCP server over HTTP; without it (or a token) it spawns the stdio server |
| `MONGODB_URI` | MongoDB connection string |
| `JWT_SECRET` | Signs session JWTs |
| `PORT`, `CORS_ORIGIN` | Listen port; frontend origin allowed to send credentials |
| `APP_ENV` | `production` makes the session cookie `SameSite=None; Secure` |

`apps/web/.env.local` needs only `NEXT_PUBLIC_API_URL`, baked in at build time.

## Tests

```
cd apps/api-py
pytest                                                      # unit, graph, agent, RAG, MCP
TEST_MONGODB_URI=mongodb://127.0.0.1:27017/trao-pytest pytest   # + every HTTP route
```

The graph and agent tests replace the LLM with scripted fakes, so they
exercise the real control flow: parallel branches, the coverage loop
(including giving up), tool-policy rejections, the deterministic fallback and
MCP transport failure. The route tests run every endpoint against a
throwaway database, which is dropped afterwards.

## Batch entry point

```
cd apps/api-py
python -m app.cli.evaluate --input cases.json --output kits.json
```

Runs the same graph per case and writes one result per case; a failure is
classified (`COMPANY_URL_INVALID`, `LLM_RATE_LIMITED`, `LLM_INVALID_JSON`, …)
and recorded instead of stopping the run. The CLI allows private/loopback
company URLs so it can run against local fixture sites; it uses its own stdio
MCP server for that, because the public HTTP MCP server always blocks private
networks.

## Deployment

One Ubuntu VM behind nginx (`deploy/nginx.conf`): `:8080` proxies `/api/*`
to Uvicorn on `127.0.0.1:4000` and everything else to Next.js on
`127.0.0.1:3000`, which keeps frontend and API same-origin. The API runs as
the systemd unit in `deploy/trao-api-py.service`; MongoDB runs natively on
the same box. If the API restarts mid-generation, those kits are marked
`GENERATION_INTERRUPTED` on startup instead of staying "generating" forever.

## Builder: generated / edited / pinned state

Each kit stores a `meta` object next to the `kit` (never inside it, so the kit
contract stays clean):

```
company_brief: { state: generated | edited }
schedule:      { state: generated | edited }
questions:     { [id]: generated | edited | pinned }
flashcards:    { [id]: generated | edited | pinned }
```

- Editing an item marks it `edited`; hand-added items start `pinned`; a
  generated item can be pinned without editing.
- Regenerating a question category replaces only that category's `generated`
  items. Edited and pinned questions survive. The requirements the category is
  responsible for are recomputed first (its own kind, plus anything only
  covered by a question about to be replaced).
- The brief and schedule are single blobs and are regenerated wholesale; the
  UI warns first if they were hand-edited.
- Deleting or editing a question prunes dangling schedule references and
  recomputes that day's minutes. A category regeneration rebuilds the schedule
  only if the schedule wasn't hand-edited.

## Schedule allocation

Each question gets a priority score (`difficulty × 10`, `+50` per must-have
requirement it covers, `+5` for system design). Questions are sorted by score
and split into `days_available` contiguous chunks, so day 1 carries the
hardest material. Extra days become "Review and consolidation" slots, so
`schedule.days` always has exactly `days_available` entries. Minutes come
from a difficulty table and are always integers.

## Practice mode

`GET /api/kits/{id}/practice/next` orders flashcards by last recorded
confidence, ascending, with never-seen cards first. That fits short,
interview-focused sessions better than a multi-week spaced-repetition
schedule.

## Edge cases

| Case | Handling |
|---|---|
| Invalid / private / unreachable company URL | SSRF guard rejects it; warning recorded; generation continues from the JD and search |
| No hiring page found | Warning; the brief says so instead of inventing a process |
| Two-line JD | Extraction keeps only what's explicit; flagged when very short |
| No public discussion | Warning; generation continues |
| Malformed model output | Groq strict JSON-schema decoding; parse failures are retried, then fail that kit or CLI case cleanly |
| Rate limits | Groq: wait for `retry-after`, then exponential backoff. Gemini: wait for `retryDelay`. Corpus capped to fit free tiers |
| MCP transport failure | Research redone in-process, warning recorded |
| Duplicate submission | Same user + JD + URL returns the existing in-flight/ready kit |
| Server restart mid-generation | Kit marked `GENERATION_INTERRUPTED` on startup |
| 1-day / 90-day schedule | Always exactly `days_available` days |

## Security

- **SSRF**: `security/url_validation.py` allows only http(s) and resolves
  hostnames, rejecting private, loopback, link-local, reserved and
  IPv4-mapped addresses. `security/fetch_safe.py` re-validates **every
  redirect hop**, so a public page can't bounce the crawler onto an internal
  address. It also enforces a content-type allowlist, a 2 MB cap and a 10 s
  timeout.
- **robots.txt** is fetched and honoured per host.
- **Prompt injection**: all external text (JD, pages, search results,
  retrieved passages) is fenced as untrusted data. The research agent's tool
  policy also limits what injected text could make it do.
- **MCP endpoint**: disabled unless `MCP_TOKEN` is set; bearer token compared
  in constant time.

## Known limitations

- The VM is small and shared, so generation time varies with CPU steal
  (roughly 30–110 s per kit).
- The per-kit vector store is exact search over at most 64 chunks: right for
  this scale, not for a shared corpus.
- Company names come from the hostname, not from page content.
- Practice mode is confidence-ordered, not a spaced-repetition scheduler.
