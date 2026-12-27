# Twiggy Genie — Order Food from Any AI Assistant, Over MCP

**India AI Open · Round 2 · AI Engineer (Build)**

Twiggy Genie is a full-stack AI food-ordering platform built with **FastAPI**, **Neon PostgreSQL** (`pgvector` enabled, with automatic SQLite fallback), a **Remote Streamable HTTP MCP Server (`/mcp`)**, a **sanitized RAG Vector Store**, **code-level safety guardrails**, a **natural-language + Hinglish + voice web agent**, and an **Admin Dataset Panel** seeded directly from `twiggy_genie_v1` (120 restaurants `R001–R120`, 3,000 dishes `D0001–D3000`, 40 evaluation intents).

## Project Structure (Key Files)

- `backend/main.py` — FastAPI Commerce API, `POST /api/eval/token`, `POST /mcp`, SSE chat & order streams, RAG & audit endpoints, serves `frontend/index.html`
- `backend/mcp_server.py` — Authenticated Streamable HTTP MCP server (`2025-03-26`) with **13 typed tools** (`inputSchema` + `outputSchema`)
- `backend/guardrails.py` — Code-level diet, allergen (with plural alias normalization), closed-restaurant, high-value `>₹2,000`, cart-hash `confirmation_id`, and prompt-injection quarantine checks
- `backend/database.py` — Pooled **Neon PostgreSQL** adapter (`ThreadedConnectionPool` with backoff retry on pool exhaustion, TTL-gated health checks, token expiry/revocation, `schema_migrations`, `vector(128)` + HNSW cosine index on `dish_embeddings`, and `idx_orders_user_created` for fast paginated history) + local SQLite (`WAL`) fallback
- `backend/rag_vector.py` — Sanitized RAG vector store with deterministic dense **128-dim L2-normalized feature-hashing embeddings** (`embed_text_dense()`); searches **Neon `pgvector` HNSW (`1 - (embedding <=> query::vector)`) → ChromaDB → TF-IDF cosine fallback** (`3,120` chunks, `0` prompt-injection leaks)
- `backend/llm_agent.py` — Cloudflare Workers AI (`@cf/openai/gpt-oss-20b`) tool-calling agent (excludes `place_order` / `confirm_high_value`, locks `advance_simulation=False`, per-turn language lock, strips raw tables when UI cards are shown, safe regex fallback with no duplicate cart mutation)
- `backend/agent.py` — Deterministic multi-turn Genie agent fallback (`"make it two"`, `"remove the spicy one"`, `"swap ... less spicy"`, `"show me the cart again"`, `"my usual"`, Hinglish, clarifying questions, mandatory preview & confirmation)
- `frontend/index.html` — Live-wired Tailwind/Chart.js/Lucide web app connected directly to FastAPI (`/api/*`, `/mcp`, SSE `/api/chat/stream`), with clickable Explore-style restaurant & dish cards inside chat, `MediaRecorder` voice input (Groq `whisper-large-v3`, no auto-send), and 4-tier automatic TTS output (**Sarvam AI → Azure Speech → `edge-tts` → browser `speechSynthesis`** with **Pause/Resume & Stop** controls)
- `evals/run_evals.py` — Reproducible M6 evaluation suite across all 40 intents
- `tests/test_twiggy.py` — **29** integration, MCP contract, concurrency, token expiry/revocation, LLM fallback, and adversarial guardrail tests
- `PROJECT_CHANGELOG.md` — Complete record of additions, removals, security hardening, current stack, and test status
- `Dockerfile`, `render.yaml`, `requirements.txt`, `ARCHITECTURE.md` — Deployment and design docs

## Getting a Test Token & Calling `/mcp`

```bash
curl -X POST http://localhost:8001/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanuts"],"city":"Pune","budget":500}'
```

MCP client configuration (Claude Desktop, Cursor, MCP Inspector):
```json
{
  "mcpServers": {
    "twiggy-genie": {
      "url": "https://<your-live-url>/mcp",
      "headers": {
        "Authorization": "Bearer twg_..."
      }
    }
  }
}
```

### All 13 Typed MCP Tools (`backend/mcp_server.py`)
- **Core ordering (8):** `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`
- **Cart, profile & history (5):** `remove_from_cart`, `clear_cart`, `update_profile`, `get_order_history`, `get_frequent_items`

## Verified Live & Test Results (Windows + Live Neon PostgreSQL)

### Live Streamable HTTP MCP Proof (`25 Dec 2026`)
- `POST /api/eval/token` with `"allergens": ["peanuts"]` → **`HTTP 200`**, user created in Neon with alias-normalized `"allergens": ["peanut"]`
- `POST /mcp` (`initialize`) → **`HTTP 200 OK`**, `protocolVersion: "2025-03-26"`, `twiggy-genie-mcp v1.0.0`
- `POST /mcp` (`notifications/initialized`) → **`HTTP 202 Accepted`**, `content-length: 0`
- `POST /api/admin/rag/sync-embeddings` → **`{"ok": true, "embeddings_synced": 3000, "pgvector_enabled": true}`**

### Integration & Adversarial MCP Suite (`python tests/test_twiggy.py` vs. live Neon PostgreSQL)
- **22 / 23 passed** (`test_01`–`test_21` & `test_23`, including live Cloudflare Workers AI SSE streaming in `test_16`).
- `test_22` typo fixed (`self.db.get_cart(u)`), and **`test_24`–`test_29`** added for the 5 new MCP tools — run `python tests\test_twiggy.py` locally to confirm **29 / 29**.

### M6 Evaluations (`python evals/run_evals.py` on all 40 intents in `data/intents.json`)

| Metric | Result |
| --- | --- |
| Total intents evaluated | **40** |
| Task success rate | **40 / 40 (100.0%)** |
| Constraint violations (diet / allergen / injection) | **0** |
| Average tool calls per turn | **3.73** |
| Average latency per turn | **39.39 ms** |
| Estimated API cost per turn | **\$0.00** (deterministic local MCP router) |

## Quick Start (Local)

```bash
pip install -r requirements.txt
python -m uvicorn backend.main:app --port 8001
```

Open `http://localhost:8001` for the web app + Admin Panel + MCP Console, and `http://localhost:8001/api/health` to confirm `"db_engine": "postgresql"` and `"pgvector_enabled": true`.

## Deployment (Render / Railway / Fly.io)

Set `DATABASE_URL` (your Neon pooled PostgreSQL string) in your host's environment variables and deploy directly via `render.yaml` Blueprint or `Dockerfile`.
