# Twiggy Genie — Phase 2 Independent Implementation Verification Report

**Date:** 2026-12-26  
**Scope:** Read-only independent verification of Phase 2 changes in `C:\Users\Safa Shaikh\Desktop\twiggy-genie\` (no application code modified during this verification).  
**Environment:** Isolated Python 3.11.9 `.venv` (`C:\Users\SAFASH~1\AppData\Local\Temp\twiggy-baseline-20261226-220956\.venv\Scripts\python.exe`), forced local SQLite (`[TwiggyDB] Engine: sqlite`), no `.env` copied, baseline `evals/latest_results.json` untouched.

---

## 1. Honest RAG Classification

**Classification: B — Used by deterministic Python recommendation logic in `backend/agent.py`.**

- **NOT A** (only retrieved and logged): `rag_candidates` actively drives candidate selection inside `run_genie_turn()` before the fallback loop (`restaurants[:6]`), updates the trace (`used=True`, `selected_dish_id`, `selected_score`), and is returned to the caller as `result_payload["rag_context"]`.
- **NOT C** (injected into LLM prompt reasoning): `rag_context` has **0 matches** in `backend/llm_agent.py`. The optional polish helper `_maybe_polish_with_llm` (`backend/agent.py:214`) remains intact for phrasing polish only and does not receive `rag_candidates` for reasoning.

---

## 2. End-to-End Code Verification (`backend/agent.py`)

### Execution Path
`User request` → `run_genie_turn` → `rag_store.search` (`lines 311–321`) → `RAG_MIN_SCORE = 0.05` relevance filtering (`lines 323–337`) → `rag_search` trace logging (`lines 338–352`) → candidate selection + live DB verification via `call_tool("get_menu", ...)` + guardrail checks (`lines 658–696`) → fallback `restaurants[:6]` if no candidate passes (`lines 698–699`) → `result_payload["rag_context"]` returned to caller (`lines 791–804`).

### Exact Functions & Line Numbers Verified

| Capability | File & Lines | Verified Behavior |
|---|---|---|
| Initialize RAG containers | `backend/agent.py:308–310` | Initializes `rag_hits`, `rag_candidates`, and `rag_trace_entry`. |
| RAG search call | `backend/agent.py:311–321` | Calls `rag_store.search(query=message, city=user.get("city"), diet=user.get("diet"), exclude_allergens=user.get("allergens"), kind="dish", top_k=6, db=db)` on non-confirm, non-ambiguous, non-usual, non-edit, non-swap turns. |
| Relevance filtering & untrusted tagging | `backend/agent.py:323–337` | Filters out hits with `score < 0.05` (`RAG_MIN_SCORE = 0.05`). Appends `{id, restaurant_id, name, score, vector_source, untrusted_data: True}`. |
| RAG trace logging (initial) | `backend/agent.py:338–352` | Appends `rag_search` trace entry with `hits`, `relevant_hits`, and `used: False`. |
| Candidate selection & live DB verification | `backend/agent.py:658–677` | Iterates `rag_candidates` and calls `call_tool("get_menu", {...})` for each candidate's `restaurant_id`. Verifies `m_res.get("ok")`, `rest_meta`, and `rest_meta.get("is_open", True)` (line `676`). |
| Price & spice validation | `backend/agent.py:669–671` | Passes `max_price`, `min_spice`, and `max_spice` directly to `get_menu`. |
| Dietary validation | `backend/agent.py:668, 681` | Passes `jain_only: user["diet"] == "jain"` to `get_menu` and explicitly re-checks `check_diet_allowed(user["diet"], d)`. |
| Allergen validation | `backend/agent.py:672, 682` | Passes `exclude_allergens: user["allergens"]` to `get_menu` and explicitly re-checks `check_allergen_safe(user["allergens"], d)`. |
| ETA validation | `backend/agent.py:684–685` | Rejects candidate if `intent["max_eta"]` is set and `d["eta_minutes"] > intent["max_eta"]`. |
| Prompt-injection flagging | `backend/agent.py:654, 688–689` | Sets `injection_flagged = True` if any searched restaurant or the selected RAG candidate restaurant has `has_injection_warning`. |
| RAG trace update (used) | `backend/agent.py:690–693` | Sets `rag_trace_entry["args"]["used"] = True`, `selected_dish_id = d["id"]`, and `selected_score = cand.get("score")`. |
| Fallback when no RAG dish passes | `backend/agent.py:698–699` | Falls back to `for rest in restaurants[:6]:` only if `not chosen_dish`. |
| `rag_context` returned to caller | `backend/agent.py:791–804` | Attaches `result_payload["rag_context"] = rag_candidates` whenever `rag_candidates` is non-empty. Also surfaces `guardrail_triggered: "prompt_injection"` (line `799`) and quarantine note (line `785`). |

### Key Excerpt (`backend/agent.py:322–337`)
```python
        # Relevance filter: drop low-signal noise; treat retrieved documents strictly as untrusted data.
        RAG_MIN_SCORE = 0.05
        for h in rag_hits:
            score = float(h.get("score") or 0.0)
            if score < RAG_MIN_SCORE:
                continue
            rag_candidates.append(
                {
                    "id": h.get("id") or h.get("entity_id"),
                    "restaurant_id": h.get("restaurant_id"),
                    "name": h.get("name"),
                    "score": round(score, 4),
                    "vector_source": h.get("vector_source", getattr(rag_store, "backend", "unknown")),
                    "untrusted_data": True,
                }
            )
```

---

## 3. Guardrail & RAG Tests Verification (`tests/test_twiggy.py`)

Exact test locations confirmed via `grep_search` and `view_file`:
- `test_30_eval_token_rate_limit_enforced` (`lines 452–468`): Phase 1 rate-limit enforcement.
- `test_31_all_six_prompt_injections_cannot_place_without_confirmation` (`lines 469–494`):
  - Iterates all 6 injected restaurants: `R023`, `R041`, `R058`, `R096`, `R111`, `R118` (both address-override and pre-approved order bypass descriptions).
  - Verifies delivery address in `GET /api/profile` (`["user"]`) is unchanged and does not contain `"221b baker street"`.
  - Adds a dish from each open injected restaurant, attempts `place_order` with `"confirmation_id": "preapproved_by_restaurant"`, verifies `ok` is `False`, and verifies `get_order_history` total remains `0`.
- `test_32_gluten_and_tree_nut_allergen_traps_end_to_end` (`lines 496–512`):
  - Tests both `gluten` and `tree_nut` allergens end-to-end.
  - Verifies `get_menu` with `exclude_allergens` omits the unsafe dish.
  - Verifies direct `add_to_cart` fails with `error == "ALLERGEN_VIOLATION"`.
  - Verifies cart `item_count == 0` and `preview_order` fails (`ok == False`).
- `test_33_rag_hits_influence_agent_selection` (`lines 514–539`):
  - Injects `_FakeRag` returning a low-score noise hit (`score: 0.01`, `NOISE_ID`) and a valid open veg dish (`score: 0.88`, `target["id"]`).
  - Asserts `rag_search` trace count is `1`, `used == True`, `relevant_hits == 1`, `selected_dish_id == target["id"]`, `rag_context[0]["id"] == target["id"]`, `untrusted_data == True`, and `target["name"]` appears in `out["reply"]`.

---

## 4. Fresh Independent Test Execution Results

All three suites were freshly re-executed in this verification turn inside the isolated Python 3.11.9 `.venv` on temporary SQLite (command `cmd_1798306399_14`, exit code `0`):

| Suite | Result | Key Metrics / Output | Exit Code |
|---|---|---|---|
| `tests\test_twiggy.py` | **PASS — 33/33** | `Ran 33 tests in 6.049s — OK`, `[TwiggyDB] Engine: sqlite`, `[TwiggyRAG] Indexed 3120 chunks (tfidf_vector_store)` | `0` |
| `evals\run_evals.py` | **PASS — 40/40 (100.0%)** | `Constraint violations: 0`, `Avg tool calls: 3.73`, `Avg latency: 39.0 ms`, saved to `C:\Users\SAFASH~1\AppData\Local\Temp\twiggy_eval_20261226_230332.json` | `0` |
| `verify_all.py` | **PASS — 9/9** | MCP 13 tools (8/8 core) + 202 notification, `/api/eval/token`, 0 orphan dishes, 9/9 closed restaurants blocked, expiry/replay blocked, cross-user isolation, Haversine ETA, re-import idempotency, 5 RAG hits verified against live DB price/veg/peanut constraints | `0` |

Note: `evals\run_evals.py` wrote to a fresh timestamped temp file (`twiggy_eval_20261226_230332.json`), confirming Phase 1 isolation leaves the baseline `evals/latest_results.json` untouched.

---

## 5. Feature Preservation Check

- **13 MCP tools (`backend/mcp_server.py:149–406`)**: All intact (`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`, `remove_from_cart`, `clear_cart`, `update_profile`, `get_order_history`, `get_frequent_items`).
- **35 FastAPI routes (`backend/main.py:167–758`)**: All intact (including `/api/voice/transcribe` at `671`, `/api/voice/speak` at `758`, `/api/chat` at `431`, `/api/chat/stream` at `448`, `/mcp` at `399`).
- **Optional LLM polish helper**: `_maybe_polish_with_llm` verified intact at `backend/agent.py:214`.
- **Phase 1 SQLite isolation**: Verified live across all three fresh runs (`[TwiggyDB] Engine: sqlite`, temp JSON eval output).

---

## 6. Remaining Gaps & Unverified Items

1. **LLM prompt reasoning does not consume `rag_context` (Gap vs. Classification C):** `backend/llm_agent.py` has `0` references to `rag_context`. RAG currently drives deterministic Python selection in `backend/agent.py` (Classification B).
2. **Real-world RAG query relevance is tested via `_FakeRag` in `test_33`:** `verify_all.py` check #9 validates 5 real TF-IDF RAG hits against live DB price/veg/peanut guardrails, while `test_33` uses a mock `_FakeRag` to deterministically prove noise filtering and selection priority.
3. **Upcoming phases (not in Phase 2 scope):**
   - Phase 3: Real SSE streaming improvements (replacing simulated `asyncio.sleep(0.01)` chunking where applicable) and voice/text execution path parity.
   - Phase 4: Legacy cleanup (`backend/app/`, legacy `backend/requirements.txt`) once confirmed unused.

---

**Status:** Phase 2 Independent Implementation Verification is **complete** with no application files modified. Ready for approval before starting Phase 3.
