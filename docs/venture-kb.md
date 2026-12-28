# Venture KB: vertical slice and roadmap

Venture KB wraps public articles from venture capital firms into a searchable,
citable knowledge base. It uses [sci-rag-kit](https://github.com/sustainability-software-lab/sci-rag-kit)
for ingestion, chunking, hybrid retrieval, evaluation, REST, and MCP, and adds a
small sync pipeline plus a source-diverse view of retrieval.

## What is running now

- 25 articles from 4 firms: Battery Ventures (4), Insight Partners (8), NEA (8),
  Sequoia Capital (5). Each article is stored as clean Markdown (or HTML where
  readability extraction failed) under `data/raw/<firm>/` and described in
  `data/corpus.jsonl`.
- One PostgreSQL 16 + pgvector container (`docker compose up -d --wait`, port 5433)
  holding documents, chunks, vectors, full-text index, and the schema for the
  knowledge graph.
- Embeddings from `local-hash` (offline, lexical, not semantic). Generation
  uses a DeepSeek key through the `openai-compatible` provider, so
  `answer_question` and the search page's generated answer work. HyDE, graph
  extraction, and community summaries have not been run on this corpus yet.
  Retrieval, citations, filtering, REST, MCP, and the evaluation harness all
  work.
- REST at `http://127.0.0.1:8000` (`/docs` for OpenAPI) and MCP at `/mcp/`
  with 8 tools (`search_corpus`, `answer_question`, `get_document`,
  `get_citations`, `search_entities`, `get_entity_relationships`, `list_sources`,
  `corpus_stats`).

## Files added on top of the kit

| Path | Purpose |
| --- | --- |
| `scripts/sync_vc_feeds.py` | Poll firm RSS feeds, rank unseen items, extract article text, append to the manifest |
| `scripts/compare_views.py` | Ask each firm the same question through the REST API and keep the best distinct document per firm |
| `scripts/web_ui.py` + `scripts/web_ui.html` | Minimal search page with an input bar that returns a generated cited answer plus matching passages, served on port 8090 |
| `domain/domain.yaml` | VC ontology (Firm, Investor, Company, Technology, Market, Thesis, Investment, Product, Metric, Geography) and six query classes |
| `domain/eval_seed_questions.jsonl` | 10 questions with reference answers, 9 answerable plus 1 unanswerable a16z probe |
| `data/feed_state.json` | Seen URLs, published timestamps, and local paths for incremental sync |

## Run it

```bash
cd venture-kb
docker compose up -d --wait
uv run sci-rag serve                      # REST + MCP on :8000
uv run python scripts/web_ui.py           # search page on http://127.0.0.1:8090/
uv run python scripts/sync_vc_feeds.py --limit 4   # add new articles
uv run sci-rag ingest --manifest data/corpus.jsonl
uv run sci-rag eval retrieval --questions domain/eval_seed_questions.jsonl
uv run python scripts/compare_views.py "What is AI doing to software engineering jobs?"
```

Register the MCP server with Claude Code (stdio transport):

```bash
claude mcp add venture-kb -- uv run --directory "C:\Users\veryy\Desktop\FounderGraph AI Master Repo\venture-kb" sci-rag mcp
```

Cursor and other HTTP MCP clients can point at `http://127.0.0.1:8000/mcp/`.

Query example:

```bash
curl -s -X POST http://127.0.0.1:8000/v1/query \
  -H "Content-Type: application/json" \
  -d '{"query":"AI and the future of software engineering","top_k":5,"profile":"deep","sources":["nea"]}'
```

Each item returns `title`, `content`, `citation`, `source`, `score`, `layers`,
and `document_id`. The citation carries the firm, author, year, title, and
original URL. `sources` filters by firm; `year_min`/`year_max`, `authors`, and
`journals` filter metadata.

## The five objectives

### 1. Freshness and completeness

Current mechanism: `scripts/sync_vc_feeds.py` fetches each feed, ignores URLs
already in `data/feed_state.json`, ranks unseen items (AI keyword hits first,
then recency), downloads the article, extracts the body with trafilatura (HTML
fallback for sites that defeat readability), writes it under `data/raw/<firm>/`,
and appends a manifest row. Running the script again picks up newly published
items only. Existing documents are skipped by the kit on re-ingest, so a sync
run is cheap.

To make this continuous and trustworthy:

- Schedule the sync (Windows Task Scheduler or cron), for example hourly, and
  alert when a feed fails or yields zero items for several runs.
- Use conditional GET (`ETag`, `Last-Modified`) and store them per feed to avoid
  downloading unchanged feeds.
- Detect edits to already-seen URLs with a content hash and decide whether to
  replace chunks or record a new version. The current script treats a URL as
  immutable.
- Screen relevance before download or embedding: rule-based topic scoring is
  free; an LLM screen is more accurate but costs tokens. Keep a quarantine or
  "low relevance" state rather than silently dropping items.
- Store canonical URLs and deduplicate syndicated copies across firms.
- Deletion and retraction handling: a feed item disappearing should not
  automatically delete a cited document; mark it stale instead.
- RSS feeds only expose recent items; completeness for older archives needs a
  sitemap crawl or a backfill import.

### 2. Token cost and latency at scale

What limits cost today:

- Only new documents are chunked and embedded; re-running the sync or ingest
  does not re-embed unchanged content (content-hash dedupe in the kit).
- Metadata and source filters run in SQL before ranking, so scoped queries do
  not spend work on ineligible documents.
- Profiles: `interactive` runs vector and keyword only; `deep` adds graph,
  community, and HyDE; `auto` routes per question. Per-stage timeouts and
  trace status expose expensive or slow stages.
- Fusion is weighted reciprocal rank fusion, so layers can be turned on or off
  independently and measured.

For scale when a real embedding model is used:

- Embed once at ingest, batch requests, and cache by chunk hash. Embedding
  every article is the dominant ingestion cost; query embedding is one call
  per query unless HyDE is on.
- Keep HyDE, reranking, and graph extraction for deep queries; they multiply
  LLM calls per query.
- Prefer cheap narrowing (firm, year, topic classification) before semantic
  search, and tune `top_k` and candidate pool sizes.
- Watch pgvector HNSW settings and index build cost; 1536 dimensions fits the
  2000-dimension HNSW limit.
- Measure latency per stage from the `traces` array in every `/v1/query`
  response rather than guessing.

### 3. Retrieval accuracy

Current measurement: `domain/eval_seed_questions.jsonl` holds 10 questions.
On 9 answerable questions with `local-hash`, `full_deep` scored hit@5 = 1.00,
hit@10 = 1.00, MRR = 0.92 (report in `eval_results/`). This is a small sample
and the embedder is lexical, so treat it as a pipeline baseline, not evidence
of semantic quality.

Next steps:

- Expand to 20 to 30 questions, including questions that span two firms and
  questions with known competing answers.
- Swap `local-hash` for a real embedding model (`SCI_RAG_GOOGLE_API_KEY` and
  `SCI_RAG_EMBEDDING_PROVIDER=google`) and re-run the same evaluation before
  and after. The kit's `eval retrieval --ablation` isolates each layer.
- Clean the remaining HTML-fallback articles (Sequoia) before scaling; residual
  page chrome hurts chunk quality.
- Tune fusion weights in `domain/domain.yaml` against the eval set, not by
  intuition.
- Reranking is available as an extra and is usually the cheapest accuracy win
  after real embeddings.

### 4. Synthesis of competing views

The failure mode is real in this corpus: an unfiltered query for "AI and
software engineering jobs" returned three chunks from the same NEA article
before any other firm appeared. The top-k list ranks chunks, not viewpoints.

`scripts/compare_views.py` implements the first fix from the brief: query each
firm separately with the `sources` filter, deduplicate by document, and present
one best item per firm with its citation. Sample output for the software
engineering question gives Battery (AI sells work, not tools), Insight
(predictions about agents writing code), NEA (productivity distribution
changes), and Sequoia (the agentic web).

The next layer is a synthesis step that takes one or two cited passages per
firm and asks a model to state where firms agree and disagree, with every
claim tied to a citation. That needs an LLM provider key. A second retrieval
pass can find disagreement by searching more than `top_k` and keeping at most
one or two chunks per document during fusion.

### 5. Trust and the information-overload pain point

- Every result is traceable: title, firm in `authors` and `source`, year,
  original URL in the formatted citation, license class, and the retrieval
  layers that found it.
- `license_class` is `restricted` for all 25 articles (public web articles,
  internal copy only). Source, license, and metadata filters are enforced in
  SQL inside every retrieval layer before ranking, so scoped requests cannot
  leak excluded documents.
- `answer_question` refuses without credentials instead of answering from
  model priors, and an explicit unanswerable question in the eval set checks
  honesty (asking about a16z, which is not in the corpus).
- Open server mode is for localhost development. Set `SCI_RAG_API_KEYS` with
  scopes (`retrieval:query`, `retrieval:answer`, `corpus:read`) before exposing
  the server to agents beyond localhost.

## Known gaps

- Publication date is exposed as year only in citations; `data/feed_state.json`
  keeps the exact ISO timestamp. Exposing the full date needs a small schema or
  manifest addition and a migration.
- No scheduler yet; sync is a command to run manually or from Task Scheduler.
- No a16z (or Kleiner Perkins) articles: their feeds were unreachable or not
  extractable in this pass. Add a feed to `FEEDS` in the sync script.
- Generation uses the DeepSeek key from the Wille project, which has no
  embeddings endpoint; embeddings stay on `local-hash` until a Gemini/Google
  key is set. HyDE, graph extraction, and community summaries are untested
  with the current provider.
- `local-hash` is lexical; do not draw semantic-retrieval conclusions from the
  current eval numbers.
