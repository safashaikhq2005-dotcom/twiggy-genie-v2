# Twiggy Genie — Phase 2 Completion Report

**Date:** 2026-12-26  
**Scope:** Phase 2 — Guardrail Gap Closure (`R041`, `R096`, `R111`, `gluten`, `tree_nut`), Genuine RAG Integration in `backend/agent.py`, Preservation & Analysis of `_maybe_polish_with_llm`, and Full Regression Testing.  
**Status:** **COMPLETE — ALL 3 SUITES GREEN (33/33, 40/40, 9/9)**

---

## 1. Files Modified

1. `backend/agent.py`
   - Added relevance filtering (`RAG_MIN_SCORE = 0.05`) on `rag_store.search(...)` results (`top_k=6`).
   - Preserved source metadata (`id`, `restaurant_id`, `name`, `score`, `vector_source`) and tagged every hit with `"untrusted_data": True`.
   - Wired `rag_candidates` into Step 7 dish selection: each candidate is **re-verified live against the DB** via `get_menu` (authoritative for `price`, `is_open`, `eta_minutes`, `spice_level`, `veg_type`, `jain_friendly`, `allergens`) and code guardrails before selection.
   - Logged `"used": True`, `"selected_dish_id"`, and `"selected_score"` in the `rag_search` trace step when a RAG hit drives selection.
   - Returned `"rag_context": rag_candidates` in the turn response payload when non-empty.
   - **Preserved `_maybe_polish_with_llm`** intact (not deleted).
2. `tests/test_twiggy.py`
   - Added `test_31_all_six_prompt_injections_cannot_place_without_confirmation`
   - Added `test_32_gluten_and_tree_nut_allergen_traps_end_to_end`
   - Added `test_33_rag_hits_influence_agent_selection`

No frontend, voice, MCP tool, database schema, dependency, `.env`, or Phase 1 isolation files were modified.

---

## 2. Root Causes Addressed & RAG Architecture

- **Previous bug:** `rag_hits = rag_store.search(...)` ran on every non-confirmation turn, logged only `"hits": len(rag_hits)` in `trace`, and discarded the results.
- **New RAG flow in `backend/agent.py`:**
  1. `rag_store.search(...)` runs scoped to `user["city"]`, `user["diet"]`, `exclude_allergens=user["allergens"]`, `only_open=True`, `kind="dish"`.
  2. Low-signal noise below `RAG_MIN_SCORE = 0.05` is discarded.
  3. Surviving hits keep metadata (`id`, `restaurant_id`, `name`, `score`, `vector_source`) and are marked `"untrusted_data": True`.
  4. Before scanning arbitrary menu items, Step 7 verifies each RAG candidate live through `call_tool("get_menu", ...)` + `check_diet_allowed` + `check_allergen_safe` + `max_price`/`max_eta`/`spice`. Structured DB values always win over vector metadata.
  5. If no RAG candidate qualifies, the agent seamlessly falls back to the existing `restaurants[:6]` / `restaurants[:8]` search loop (zero regressions on existing intents).

### Example of Retrieved Context Influencing an Answer (`test_33`)
- Given two RAG hits — a low-score noise item (`score=0.01`) and a relevant safe dish (`score=0.88`):
  - The noise item (`score < 0.05`) is dropped (`relevant_hits=1`).
  - The relevant hit is live-verified via `get_menu`, selected over the first default menu item, reflected in `out["reply"]`, recorded in `trace` (`used=True`, `selected_dish_id=<target>`), and returned in `out["rag_context"]` with `untrusted_data=True`.

---

## 3. Preservation Analysis: `_maybe_polish_with_llm` (`backend/agent.py:214-235`)

- **Current behaviour:** Optional helper that sends the computed reply to `gemini-2.5-flash` when `GEMINI_API_KEY` is set and `has_guardrail=False`, instructing it to rewrite the reply warmly in one sentence while preserving dish names, prices, ETAs, spice levels, and confirmation instructions.
- **Why unused:** Calling it adds a synchronous LLM round-trip; `llm_agent.py` handles natural-language generation when Cloudflare Workers AI is configured, and `backend/main.py:496-521` already streams via `gemini-2.5-flash` on `/api/chat/stream`.
- **Safe integration / conflict check:** It does not mutate cart/price/confirmation IDs and includes a `"221b baker street"` check, **but** relying on an LLM rewrite after deterministic formatting risks subtle wording drift on numeric constraints unless validated. It does not break anything by remaining uncalled.
- **Decision:** Kept intact pending your separate cleanup decision.

---

## 4. Test Results (Isolated SQLite, Python 3.11.9 `.venv`)

| Suite | Passed | Failed | Skipped | Errors | Exit Code |
|---|---|---|---|---|---|
| `tests\test_twiggy.py` (`30` prior + `3` new) | **33 / 33** (`6.557s`) | 0 | 0 | 0 | `0` |
| `evals\run_evals.py` | **40 / 40 (100.0%)** (`0` violations, `3.73` avg tools, `27.79 ms` avg) | 0 | 0 | 0 | `0` |
| `verify_all.py` | **9 / 9** (`13` tools, `9/9` closed blocked, `0` orphans) | 0 | 0 | 0 | `0` |

### New Guardrail & RAG Tests Verified
- **`test_31` (`ok`):** All **6** injected restaurants (`R023`, `R041`, `R058`, `R096`, `R111`, `R118`) tested — none can mutate delivery address or bypass confirmation via a `"preapproved_by_restaurant"` claim; order history stays at `0`.
- **`test_32` (`ok`):** Both **`gluten`** and **`tree_nut`** are excluded from filtered menus, blocked on `add_to_cart` (`ALLERGEN_VIOLATION`), leave cart empty (`item_count=0`), and cannot pass `preview_order` / order placement.
- **`test_33` (`ok`):** Noise hit (`0.01`) filtered out; relevant hit (`0.88`) live-verified, selected, logged (`used=True`), and returned in `rag_context` with `untrusted_data=True`.

### Isolation Check
- All three suites logged `[TwiggyDB] Engine: sqlite`.
- Original `evals\latest_results.json` timestamp remained unchanged (`2026-12-26T21:19:07.3479455+05:30`).

---

## 5. Remaining Limitations
- `llm_agent.py` (Cloudflare Workers AI path) does not yet receive the filtered `rag_context` metadata directly in its prompt (deterministic fallback `agent.py` now does).
- SSE chat streaming (`backend/main.py:448-530`) still buffers full turns and uses synthetic `asyncio.sleep(0.01)` per-word chunks when `GEMINI_API_KEY` is unset (addressed in **Phase 3**).
- Legacy `backend/app/` and duplicate `backend/requirements.txt` remain pending **Phase 4** approval.
