# Venture KB

A searchable, citable knowledge base over venture capital firms' public research articles, exposed as an MCP server and a REST API. Built on [sci-rag-kit](https://github.com/sustainability-software-lab/sci-rag-kit): PostgreSQL + pgvector, hybrid retrieval, citations, an evaluation harness, and an MCP endpoint.

## What is here

- **Corpus pipeline**: `scripts/sync_vc_feeds.py` polls public RSS feeds (Battery Ventures, Insight Partners, NEA, Sequoia Capital), extracts clean article text, and writes `data/raw/<firm>/` plus `data/corpus.jsonl`. Raw articles and sync state are not committed; run the sync to fetch them.
- **VC domain**: `domain/domain.yaml` holds a VC ontology and query classes. `domain/eval_seed_questions.jsonl` has 10 evaluation questions with reference answers.
- **MCP server** (8 tools): `search_corpus`, `answer_question`, `get_document`, `get_citations`, `search_entities`, `get_entity_relationships`, `list_sources`, `corpus_stats`.
- **REST API**: `/v1/query` (cited passages), `/v1/answer` (cited answer), `/docs` OpenAPI.
- **Web page**: `scripts/web_ui.html` + `scripts/web_ui.py`, an input bar that shows a generated cited answer and matching passages.
- **Competing views helper**: `scripts/compare_views.py` queries each firm separately and deduplicates by document.

## Quick start

Prerequisites: Docker (for Postgres 16 + pgvector), [uv](https://docs.astral.sh/uv/), and Python 3.12 (uv manages it).

```bash
docker compose up -d --wait
cp .env.example .env        # then edit .env, see Configuration below
uv run sci-rag db upgrade
uv run python scripts/sync_vc_feeds.py --limit 4   # fetches articles into data/raw
uv run sci-rag ingest --manifest data/corpus.jsonl
uv run sci-rag eval retrieval --questions domain/eval_seed_questions.jsonl
uv run sci-rag serve        # REST + MCP on http://127.0.0.1:8000
uv run python scripts/web_ui.py   # web page on http://127.0.0.1:8090
```

Re-run the sync later to pick up newly published articles; it skips URLs already in `data/feed_state.json`.

## Use it from a coding agent (MCP)

MCP is an open protocol. Any MCP-capable agent (Claude Code, Cursor, Cline, Windsurf, and others) can use this server. Postgres must be running.

**Claude Code or any stdio MCP client** (the agent launches the server):

```bash
claude mcp add venture-kb -- uv run --directory /absolute/path/to/venture-kb sci-rag mcp
```

Cursor (`~/.cursor/mcp.json`) or any client that takes a command and arguments:

```json
{
  "mcpServers": {
    "venture-kb": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/venture-kb", "sci-rag", "mcp"]
    }
  }
}
```

**Streamable HTTP** (an already running server, e.g. remote or shared):

```
http://127.0.0.1:8000/mcp/
```

Clients without MCP support can call the REST API directly: `POST /v1/query` and `POST /v1/answer` (OpenAPI at `/docs`).

Server mode without `SCI_RAG_API_KEYS` is open and intended for localhost development only. Before exposing it, set API keys with scopes such as `retrieval:query` and `retrieval:answer` (see `.env.example` and `docs/api.md`).

## Configuration

Settings live in `.env` (gitignored; copy from `.env.example`).

- **Offline retrieval (no keys)**: set `SCI_RAG_EMBEDDING_PROVIDER=local-hash`. Retrieval and citations work; generated answers and graph layers stay disabled.
- **Generated cited answers**: configure an LLM provider. The `openai-compatible` route works with DeepSeek, OpenAI, vLLM, or Ollama:
  ```
  SCI_RAG_LLM_PROVIDER=openai-compatible
  SCI_RAG_LLM_MODEL=<model id>
  SCI_RAG_OPENAI_BASE_URL=https://api.deepseek.com
  SCI_RAG_OPENAI_API_KEY=<key>
  ```
  and run `uv sync --extra openai`. A Google AI Studio key (`SCI_RAG_GOOGLE_API_KEY`) is the shortest route that also gives real semantic embeddings via `gemini-embedding-001` and unlocks HyDE, graph extraction, and community summaries.
- **Embeddings**: embeddings are fixed at ingest time. Changing provider or dimension requires re-ingesting the corpus.

Never commit `.env` or API keys.

## Project notes

`docs/venture-kb.md` covers the architecture, the five design objectives (freshness and completeness, token cost and latency, retrieval accuracy, synthesis of competing views, trust), measured retrieval scores, and known gaps.

## License

Derived from Sci RAG Kit, BSD 3-Clause. See `LICENSE`.
