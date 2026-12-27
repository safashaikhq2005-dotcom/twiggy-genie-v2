# Twiggy Genie — Existing Features Inventory

**Date:** 2026-12-26  
**Project root:** `C:\Users\Safa Shaikh\Desktop\twiggy-genie\`  
**Policy:** Preserve **Categories A, B, and C**. Report **Category D** for user review — never auto-delete.

Categories:
- **A** = Competition mandatory (India AI Open Round 2)
- **B** = Existing additional feature (potential Bonus up to 30 pts)
- **C** = Shared infrastructure
- **D** = Experimental, legacy, or incomplete

---

| Feature | Files / Modules | Current Functionality | Working? | Category | Regression Test Coverage |
|---|---|---|---|---|---|
| **Auth (Signup / Login / Logout / Eval Token)** | `backend/main.py:180-275`, `backend/database.py` | Bearer token auth with TTL expiry, revocation, `/api/eval/token` rate limiting (`30/60s`), per-user data isolation | **Yes** | **A** | `test_14`, `test_19`, `test_20`, `test_30`, `verify_all #2/#6` |
| **User Profile & Preferences** | `backend/main.py:218-254`, `backend/mcp_server.py:357`, `frontend/index.html` | Diet, allergens, city, address, default budget, `update_profile` MCP tool (validated + confirmation-gated) | **Yes** | **A** | `test_26`, `verify_all #2` |
| **Dataset Importer & Schema (120R / 3,000D / 40I)** | `backend/database.py`, `data/*.json`, `data/*.csv` | Idempotent seed preserving original IDs across 6 cities, 9 closed restaurants, coordinates, `prep_minutes`, allergens, Jain flag | **Yes** | **A** | `test_01`, `verify_all #3/#8` |
| **Commerce API (Search, Menu, Cart, Orders, ETA)** | `backend/main.py:276-398`, `backend/database.py` | Filters (city/cuisine/diet/allergen/budget), single-restaurant cart, Haversine ETA (`prep_minutes` + distance), preview -> confirm -> place -> track -> cancel lifecycle | **Yes** | **A** | `test_10`, `test_13`, `test_17`, `test_18`, `verify_all #4/#5/#7` |
| **Streamable HTTP MCP Server (13 Tools)** | `backend/mcp_server.py:149-406`, `backend/main.py:399-430` | JSON-RPC 2.0 (`initialize`, `notifications/initialized` -> `202`, `tools/list`, `tools/call`), typed input/output schemas, 8 core + 5 added tools (`remove_from_cart`, `clear_cart`, `update_profile`, `get_order_history`, `get_frequent_items`) | **Yes** | **A** (8 core) + **B** (5 extra) | `test_02`, `test_24`–`test_29`, `verify_all #1` |
| **AI Agent (Cloudflare Tool-Calling + Fallback)** | `backend/llm_agent.py`, `backend/agent.py` | Multi-turn context (last 6 messages), tool calling via `@cf/openai/gpt-oss-20b` (`place_order` excluded from LLM), deterministic fallback, clarifying questions | **Yes** | **A** (core) + **B** (Cloudflare LLM) | `test_16`, `test_21`, `test_22`, `test_23`, `evals 40/40` |
| **Guardrails Engine** | `backend/guardrails.py`, `backend/mcp_server.py`, `backend/agent.py` | Veg/egg/Jain checks, allergen blocks (`peanut`, `shellfish`, `dairy`, `soy`, `gluten`, `egg`, `tree_nut`), closed restaurants, `>₹2000` reconfirm, fake/tampered confirmation IDs, prompt-injection defense | **Yes** (3 of 6 injections tested) | **A** | `test_03`–`test_15`, `verify_all #4/#5/#9` |
| **Reproducible 40-Intent Evaluation Suite** | `evals/run_evals.py`, `evals/latest_results.json` | Runs all 40 official intents on isolated SQLite with safety assertion and `--output` / `--write-baseline` flags | **Yes** (`40/40`, `0` violations) | **A** | `evals/run_evals.py` |
| **Isolated Test & Verification Suites** | `tests/test_twiggy.py`, `verify_all.py` | 30 `unittest` integration/adversarial tests + 9-point verifier, safe SQLite isolation, Windows teardown fixed | **Yes** (`30/30`, `9/9`) | **C** | Self-verified |
| **Neon PostgreSQL + `pgvector` HNSW Pool** | `backend/database.py` | `ThreadedConnectionPool`, backoff retry, TTL health checks, `vector(128)` + HNSW cosine index, SQLite WAL fallback, migrations `001`–`004` | **Yes** (SQLite tested; Postgres live demo) | **B / C** | `test_db.py` (manual) |
| **Voice Input (STT) — Groq `whisper-large-v3`** | `backend/main.py:671-706`, `frontend/index.html:1100-1176` | Tap-to-record `MediaRecorder`, multilingual auto-detect, feeds transcript into chat input (same path as text) | **Yes** (needs live key for demo) | **B** | Manual live demo |
| **Voice Output (TTS) — 4-Tier Chain** | `backend/main.py:758-845`, `frontend/index.html:942-1040` | Sarvam AI -> Azure Speech -> `edge-tts` -> browser `speechSynthesis`, auto-speak with `Voice ON/OFF`, `Pause/Resume`, `Stop` | **Yes** (needs live demo) | **B** | Manual live demo |
| **Order Status SSE Stream & Events** | `backend/main.py:381,533` | Live SSE order tracking stream + order event log | **Yes** | **B** | Manual live demo |
| **Chat SSE Stream** | `backend/main.py:448-530`, `frontend/index.html:877` | Streams `tool_call` events live; reply tokens wait for full turn completion (synthetic word sleep without Gemini) | **Partial** | **B** | `test_16` |
| **RAG Vector Store (`TwiggyRAGVectorStore`)** | `backend/rag_vector.py`, `backend/main.py:628-665` | Indexes 3,120 chunks (`tfidf_vector_store`), exposes `/api/rag/search` and admin endpoints | **Partial** (`rag_hits` unused in `agent.py`) | **B** | `verify_all #9` (API/guardrail check only) |
| **Admin Dataset Panel & Live Eval Runner** | `backend/main.py:549-627`, `frontend/index.html:1337-1350` | Admin stats, flagged prompt-injection restaurants, CSV/JSON upload (10 MB cap), live eval trigger | **Yes** | **B** | Manual live demo |
| **Gemini Planner & Stream Polishing** | `backend/agent.py:147-235`, `backend/main.py:496-521` | `_plan_tools_with_gemini` active when `GEMINI_API_KEY` set; `_maybe_polish_with_llm` is **unused dead code** | **Partial / Dead helper** | **D** | None |
| **Legacy `backend/app/` Package & `backend/requirements.txt`** | `backend/app/*`, `backend/requirements.txt` | Older SQLAlchemy + Groq/OpenAI/OpenRouter implementation (`backend/app/auth.py:14` has hardcoded fallback `SECRET_KEY`) | **Unused / Legacy** | **D** | None |
| **Deployment Config (Docker + Render)** | `Dockerfile`, `.dockerignore`, `render.yaml`, `requirements.txt` | Docker (`python:3.11-slim`) + Render free web service manifest | **Needs live check** | **C** | None |
| **Root Cleanup Artifacts** | `cd` (0 B), `twiggy-genie-audit.zip` | Stray empty file and older zip archive | **Stray** | **D** | N/A |
