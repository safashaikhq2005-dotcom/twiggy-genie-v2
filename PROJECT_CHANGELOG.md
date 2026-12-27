# Twiggy Genie — Complete Project Changelog, Stack & Reviewer Handover

**Project:** Twiggy Genie — India AI Open · Round 2 · AI Engineer (Build)  
**Dataset:** `twiggy_genie_v1` (`120` restaurants `R001–R120` · `111` open, `9` closed · `3,000` dishes `D0001–D3000` · `40` intents · `3` prompt-injection restaurants `R023`, `R058`, `R118`)  
**Last Updated:** 26 Dec 2026  

---

## 1. Current Tech Stack

| Layer | Technology |
| --- | --- |
| Backend API | Python **FastAPI** + `uvicorn` + `pydantic` v2 |
| MCP Server | Authenticated **Streamable HTTP MCP** (`/mcp`, protocol `2025-03-26`, **13 typed tools**) |
| Database (Prod) | **Neon PostgreSQL** (`psycopg2` `ThreadedConnectionPool`) with **`pgvector` `vector(128)` + HNSW cosine index** |
| Database (Dev/Test fallback) | Local **SQLite** (WAL mode) |
| RAG Vector Store | Dense 128-dim L2-normalized feature-hashing embeddings (`pgvector` HNSW → ChromaDB → TF-IDF fallback; `3,120` chunks indexed) |
| LLM Tool-Calling Agent | **Cloudflare Workers AI** (`@cf/openai/gpt-oss-20b`, OpenAI-compatible Chat Completions) — runs serverless in cloud, zero local GPU load; deterministic regex + optional Gemini fallback |
| Voice Input (STT) | Browser **`MediaRecorder`** → `POST /api/voice/transcribe` → **Groq `whisper-large-v3`** (auto-detects language, max 30s, **no auto-send**; converts voice to text before hitting `/api/chat/stream`) |
| Voice Output (TTS) | 4-tier automatic chain in `POST /api/voice/speak` + frontend: **1. Sarvam AI (`bulbul:v4-flash`) → 2. Azure Speech (`Free F0`) → 3. `edge-tts` (`en-IN-NeerjaNeural`, `hi-IN-SwaraNeural`, `pa-IN-VaaniNeural`, `es-ES-ElviraNeural`, ₹0/no key) → 4. Browser `speechSynthesis`** (with **Pause/Resume & Stop** controls) |
| Frontend | Single-file **HTML + Tailwind CSS + Chart.js + Lucide Icons** (`frontend/index.html`) — 100% live-wired to FastAPI with clickable Explore-style restaurant & dish cards inside chat |

---

## 2. All 13 Registered MCP Tools (`backend/mcp_server.py`)

**Core 8 tools (preserved):**
1. `search_restaurants`
2. `get_menu`
3. `add_to_cart`
4. `view_cart`
5. `preview_order`
6. `place_order` *(strictly excluded from LLM — requires explicit user confirmation)*
7. `track_order` *(`advance_simulation` forced `False` for LLM calls)*
8. `cancel_order`

**5 new tools added:**
9. `remove_from_cart(dish_id?, dish_name?, quantity?)` — Removes item or decrements quantity transactionally; returns `AMBIGUOUS_ITEM` if multiple items match.
10. `clear_cart(confirmed=false)` — Requires `confirmed=true` after asking the user.
11. `update_profile(city?, address?, diet?, allergens?, default_budget?, confirmed=false)` — Validates all fields, preserves untouched fields, requires confirmation before saving, and syncs live UI state.
12. `get_order_history(limit=5, offset=0)` — Paginated history strictly scoped to authenticated `user["id"]`, backed by `idx_orders_user_created`.
13. `get_frequent_items(limit=5)` — Ranks dishes from the user's last 30 non-cancelled orders with **live** price, open status, and current diet/allergen safety checks.

---

## 3. Summary of Key Changes Added

- **Security & Guardrails:** Admin auth on `/api/admin/*`, 7-day token expiry & revocation, per-IP rate limiting on `/api/eval/token`, strict CORS, Pydantic `extra="forbid"` schemas on all 13 MCP tools, single-restaurant cart limit, quantity caps (`20`/item, `50`/cart), atomic `confirmation_id` consumption, 7-group allergen keyword blocking, explicit `unknown` allergen blocking, prompt-injection quarantine (`R023`, `R058`, `R118`).
- **Database & Migrations:** `001_initial_schema`, `002_token_expiry_revocation`, `003_pgvector_dense_embeddings`, `004_orders_user_created_index`.
- **LLM Agent & UX (`backend/llm_agent.py`, `frontend/index.html`):**
  - Injects user profile defaults (`city`, `diet`, `allergens`, `default_budget`) into system prompt.
  - Per-turn language lock prevents prior Hindi history from hijacking English turns.
  - Strips raw Markdown pipe tables when structured UI cards are returned.
  - Renders **clickable restaurant & dish cards** inside chat (`View Menu` opens `openLiveMenuModal(id)` directly; `Add to Cart` adds via chat).
  - Empty cart clearly says `"Nothing added yet — your cart is empty."`.
  - Welcome message `"What would you like to order?"` shows **once on page load/refresh**.
  - Automatic voice playback (no extra `Listen` button) with **Pause/Resume & Stop** controls.
  - Safe fallback to regex agent (`run_genie_turn`) never duplicates `add_to_cart` / `remove_from_cart` / `clear_cart` mutations.
- **Deployment Config:** Updated `render.yaml` with `CF_ACCOUNT_ID`, `CF_API_TOKEN`, `GROQ_API_KEY`, `SARVAM_API_KEY`, `AZURE_SPEECH_KEY`, `AZURE_SPEECH_REGION`, `GEMINI_API_KEY` (`sync: false`). Added `edge-tts>=6.1.12` to `requirements.txt`.

---

## 4. Environment Variables (Names Only — Share Secrets Securely, Not Inside Zip)

- `DATABASE_URL` — Neon pooled PostgreSQL connection string
- `CF_ACCOUNT_ID`, `CF_API_TOKEN` — Cloudflare Workers AI (`@cf/openai/gpt-oss-20b`)
- `GEMINI_API_KEY` — Backup AI planner & reply polish/streaming
- `GROQ_API_KEY` — Groq Whisper STT (`whisper-large-v3`)
- `SARVAM_API_KEY` — Optional Tier 1 TTS (`bulbul:v4-flash`)
- `AZURE_SPEECH_KEY`, `AZURE_SPEECH_REGION` — Optional Tier 2 TTS (`Free F0`)
- *(No keys needed for Tier 3 `edge-tts` or Tier 4 browser `speechSynthesis`.)*

---

## 5. Testing Status

| Test / Check | Status |
| --- | --- |
| `python evals/run_evals.py` | **40 / 40 (100.0%)**, 0 constraint violations, `39.39 ms` avg latency |
| `python tests/test_twiggy.py` | `test_01`–`test_21` & `test_23` passed live (`22/23`, incl. live Cloudflare `test_16`); `test_22` typo fixed (`get_cart(u)`); `test_24`–`test_29` added for the 5 new MCP tools (run `python tests\test_twiggy.py` locally to verify **29/29**) |
| Live MCP Inspector (`STREAMABLE-HTTP`) | Passed (`twiggy-genie-mcp 1.0.0`, protocol `2025-03-26`) |
| Live Neon `pgvector` sync | Passed (`3,000` embeddings synced, `pgvector_enabled: true`) |
| `edge-tts` package install | Installed (`edge-tts 7.4.3`) |
