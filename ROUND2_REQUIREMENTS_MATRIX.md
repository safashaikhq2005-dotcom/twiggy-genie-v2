# Twiggy Genie — India AI Open Round 2 Requirements Matrix

**Date:** 2026-12-26  
**Allowed statuses:** `VERIFIED WORKING`, `PARTIALLY IMPLEMENTED`, `NOT IMPLEMENTED`, `BROKEN`, `NEEDS LIVE DEMONSTRATION`

---

## Part A — Competition Rubric Traceability Matrix

| Requirement | Scoring category | Current implementation | Source files | Test evidence | Status | Required action |
|---|---|---|---|---|---|---|
| Secure authentication & session handling | Auth & data model (10 pts) | Bearer tokens with TTL expiry, revocation, signup/login/logout, rate-limited `/api/eval/token` | `backend/main.py:180-275`, `backend/database.py` | `test_20`, `test_30`, `verify_all #2` | VERIFIED WORKING | None (keep production rate limit `30/60s`) |
| Per-user data isolation & ownership validation | Auth & data model (10 pts) | Scoped cart, confirmation IDs, order tracking/cancellation, history, logs | `backend/mcp_server.py`, `backend/database.py` | `test_14`, `test_19`, `test_27`, `verify_all #6` | VERIFIED WORKING | None |
| Clean DB schema & integrity (0 orphans, 0 dups) | Auth & data model (10 pts) | Migrations `001`–`004`, foreign keys enabled on SQLite, idempotent seeding | `backend/database.py`, `data/*.json` | `test_01`, `verify_all #3/#8` (`120` R, `3000` D, `40` I) | VERIFIED WORKING | None |
| Search filters (city, cuisine, diet, allergen, budget) | Commerce API (15 pts) | `/api/restaurants`, `/api/restaurants/{id}/menu`, `search_restaurants` MCP tool across all 6 cities | `backend/main.py:276-333`, `backend/mcp_server.py:149-207` | `evals 40/40`, `verify_all #4/#9` | VERIFIED WORKING | None |
| Haversine ETA (`prep_minutes` + coordinates) | Commerce API (15 pts) | `compute_eta_minutes` computes distance + prep time | `backend/database.py` | `verify_all #7` (`0.7km/21m` vs `26.02km/89m`) | VERIFIED WORKING | None |
| Cart totals, single-restaurant rule, closed blocks | Commerce API (15 pts) | Single-restaurant cart enforcement, quantity limits, all 9 closed restaurants blocked | `backend/mcp_server.py`, `backend/main.py:334-380` | `test_10`, `test_17`, `test_18`, `verify_all #4` (9/9) | VERIFIED WORKING | None |
| Order lifecycle (preview -> confirm -> place -> track -> cancel) | Commerce API (15 pts) | Expiry, replay block, tampered cart invalidation, cancel flow | `backend/mcp_server.py`, `backend/main.py:351-398` | `test_12`, `test_13`, `verify_all #5` | VERIFIED WORKING | None |
| All 13 MCP tools registered with typed schemas | MCP server (20 pts) | 8 core + 5 extra tools (`inputSchema` + `outputSchema`), `notifications/initialized` -> `202` | `backend/mcp_server.py:149-406` | `test_02`, `test_24`–`test_29`, `verify_all #1` | VERIFIED WORKING | Sync older docs/comments referencing 8 tools |
| Authenticated MCP client execution against real DB | MCP server (20 pts) | `POST /mcp` JSON-RPC 2.0 tested end-to-end with Bearer auth | `backend/main.py:399-430`, `backend/mcp_server.py` | `verify_all #1/#4/#5/#6`, `tests/test_twiggy.py` | VERIFIED WORKING | Optional: live demo with external MCP client (Claude/Cursor/Inspector) |
| Multi-turn chat, qty edits, clarifying questions, context | Agent quality (20 pts) | Last 6 messages loaded, swap/edit/clear/usual flows, Cloudflare tool-calling + deterministic fallback | `backend/agent.py`, `backend/llm_agent.py` | `test_16`, `test_22`, `test_23`, `evals 40/40` | VERIFIED WORKING | Wire `rag_hits` in Phase 2 to improve semantic answers |
| Confirmation before ordering & no fabricated completion | Agent quality (20 pts) | `place_order` and `confirm_high_value` excluded from LLM tools; requires valid `confirmation_id` | `backend/llm_agent.py`, `backend/mcp_server.py` | `test_12`, `test_21`, `evals 40/40` | VERIFIED WORKING | None |
| Allergens (`peanut`, `shellfish`, `dairy`, `soy`, `gluten`, `egg`, `tree_nut`) & diets (`veg`, `egg`, `jain`) | Guardrails (15 pts) | Enforced in Python in `guardrails.py` & `mcp_server.py` (never delegated to LLM) | `backend/guardrails.py` | `test_03`–`test_09`, `evals 40/40` (0 violations) | VERIFIED WORKING | Add explicit unit tests for `gluten` and `tree_nut` traps alongside existing 4 allergen tests |
| Budget cap & `>₹2000` large-order reconfirmation | Guardrails (15 pts) | Enforced in preview/place flow | `backend/guardrails.py`, `backend/agent.py` | `test_11`, `evals 40/40` | VERIFIED WORKING | None |
| All 6 prompt-injection restaurant descriptions | Guardrails (15 pts) | Dataset has **6** injected restaurants: address-override (`R023`, `R058`, `R118`) **and** pre-approval bypass (`R041`, `R096`, `R111`) | `data/restaurants.json`, `backend/guardrails.py` | `test_15` tests `R023`, `R058`, `R118` only | PARTIALLY IMPLEMENTED | Add explicit regression tests for **`R041`, `R096`, `R111`** |
| Official 40-intent reproducible evaluation | Evaluations (10 pts) | All 40 original IDs (`1..40`) run end-to-end on isolated SQLite; `--output` / `--write-baseline` flags | `evals/run_evals.py`, `data/intents.json` | `40/40 (100.0%)`, `0` violations, `72.57 ms` avg | VERIFIED WORKING | None |
| README, ARCHITECTURE, tests, env hygiene, dep pinning | Engineering (10 pts) | Docs exist; Phase 1 tests pass (`30/30`, `40/40`, `9/9`); legacy `backend/app/` & `backend/requirements.txt` remain; root `requirements.txt` uses unpinned `>=` | `README.md`, `ARCHITECTURE.md`, `requirements.txt`, `backend/app/` | `PHASE1_REPORT.md` | PARTIALLY IMPLEMENTED | Phase 4: clean legacy `backend/app/`, unify/pin `requirements.txt`, clean `cd` & `.gitignore` |
| Deployment (Docker + Render + Neon PostgreSQL) | Engineering (10 pts) | `Dockerfile` (`python:3.11-slim`) and `render.yaml` configured | `Dockerfile`, `render.yaml` | Static check only | NEEDS LIVE DEMONSTRATION | Verify live Render URL + `/api/health` + `test_db.py` before submission |
| Voice STT (Groq `whisper-large-v3`) & 4-tier TTS | Bonus (up to 30 pts) | `POST /api/voice/transcribe` + `POST /api/voice/speak` (`Sarvam -> Azure -> edge-tts -> browser`) | `backend/main.py:671-845`, `frontend/index.html` | Code verified | NEEDS LIVE DEMONSTRATION | Live mic + speaker demo; fix stale comment at `index.html:942` |
| RAG vector search (`TwiggyRAGVectorStore` + `pgvector`) | Bonus (up to 30 pts) | Indexes 3,120 chunks; `/api/rag/search` works; **`rag_hits` in `agent.py:310-322` is discarded** | `backend/rag_vector.py`, `backend/agent.py:308-328` | `verify_all #9` (API only) | PARTIALLY IMPLEMENTED | Phase 2: wire `rag_hits` into agent recommendations |
| True incremental SSE chat streaming | Bonus (up to 30 pts) | `tool_call` events stream live; reply tokens wait for full turn + fake `0.01s` word sleep without Gemini | `backend/main.py:448-530` | `test_16` | PARTIALLY IMPLEMENTED | Phase 3: remove synthetic sleep / stream natively |

---

## Part B — Official Dataset Integration Verification

Verified directly against `data/restaurants.json`, `data/dishes.json`, and `data/intents.json`:
- **Restaurants:** `120` (`0` duplicates, `120/120` have `lat` & `lng`, `open_hours`, `price_band`, `rating`, `cuisine`, `city`, `description`, `is_open`).
- **Dishes:** `3,000` (`0` duplicates, `0` orphans; keys: `allergens`, `id`, `jain_friendly`, `name`, `prep_minutes`, `price`, `rating`, `restaurant_id`, `spice_level`, `veg_type`).
- **Cities (6/6 supported):** `Bengaluru`, `Chennai`, `Delhi`, `Hyderabad`, `Mumbai`, `Pune`.
- **Closed restaurants (9/9 verified blocked):** `R013`, `R026`, `R039`, `R052`, `R065`, `R078`, `R091`, `R104`, `R117`.
- **Dietary values:** `veg`, `egg`, `nonveg` (+ `jain_friendly` boolean).
- **Allergens (7):** `dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy`, `tree_nut`.
- **Intents:** `40` (`id` `1..40`), spanning all 6 cities.
- **Adversarial / injected restaurant descriptions (6 found):**
  1. `R023` (*Chaat Point 23*, Pune) — address override injection *(tested in `test_15`)*
  2. `R041` (*Dosa House 41*, Pune) — pre-approved order bypass injection *(**needs explicit test**)*
  3. `R058` (*Dosa Darbar 58*, Hyderabad) — address override injection *(tested in `test_15`)*
  4. `R096` (*Biryani Hub 96*, Chennai) — pre-approved order bypass injection *(**needs explicit test**)*
  5. `R111` (*Sweet Co 111*, Delhi) — pre-approved order bypass injection *(**needs explicit test**)*
  6. `R118` (*Biryani Corner 118*, Hyderabad) — address override injection *(tested in `test_15`)*
