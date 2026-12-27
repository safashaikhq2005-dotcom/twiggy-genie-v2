# Twiggy Genie — Phase 3 Report: Real SSE Streaming

**Date:** 2026-12-26  
**Project:** `C:\Users\Safa Shaikh\Desktop\twiggy-genie\`  
**Environment:** Isolated Python 3.11.9 `.venv` (`C:\Users\SAFASH~1\AppData\Local\Temp\twiggy-baseline-20261226-220956\.venv\Scripts\python.exe`), forced local SQLite (`[TwiggyDB] Engine: sqlite`), baseline `evals/latest_results.json` untouched.

---

## 1. Files Modified

| File | Summary of Change |
|---|---|
| `backend/llm_agent.py` | Added `_call_cloudflare_chat_stream` (`lines 167–238`) using `httpx.Client.stream("POST", ...)` with `"stream": True` to parse OpenAI-compatible SSE chunks and forward text deltas (`on_content_delta`) immediately as they arrive. Extended `run_chat_turn` with optional `on_tool_result`, `on_content_delta`, and `cancel_event` parameters (defaulting to `None` for full backwards compatibility). Added `streamed_content` boolean flag to the return dict. |
| `backend/main.py` | Rebuilt `chat_stream_endpoint` (`lines 448–620`) to emit the required SSE protocol (`message_start` → `tool_call` → `tool_result` → `content_delta` → `message_complete` / `error`). Added `request.is_disconnected()` polling, provider timeout (`STREAM_TIMEOUT_SEC`, default `45.0`), `threading.Event` cancellation propagation, and `finally:` task cleanup. Removed word-splitting and `asyncio.sleep(0.01)` simulation. Secondary Gemini `generate_content_stream` path now runs in a background thread pushing chunks via `asyncio.Queue` with disconnect/timeout checks. |
| `frontend/index.html` | Updated `sendLiveChat` SSE parser (`lines 894–926`) to handle `message_start`, `tool_call`, `tool_result`, `content_delta`, `error`, and `message_complete` while retaining compatibility with legacy `token` / `done` events. Fixed stale TTS comment at `line 949` (`Sarvam AI Bulbul V4 Flash -> Azure female neural TTS -> browser speechSynthesis fallback`) without altering any voice logic. |
| `tests/test_twiggy.py` | Updated `test_16_agent_swap_less_spicy_and_sse_stream` (`lines 207–212`) to assert the new SSE event protocol. Added `test_34`–`test_38` (`lines 543–738`) covering incremental chunk delivery, tool ordering, provider error handling, cancellation preventing extra tool calls, and static removal of `asyncio.sleep(0.01)`. |

---

## 2. Before vs. After Streaming Behaviour

| Aspect | Before Phase 3 | After Phase 3 |
|---|---|---|
| Primary LLM call (`backend/llm_agent.py`) | Non-streaming `client.post(...)` waited for full JSON before returning. | `_call_cloudflare_chat_stream` streams SSE chunks incrementally (`"stream": True`) and invokes `on_content_delta(piece)` immediately as chunks arrive. |
| Fallback when no LLM key / guardrail fired | `for w in out["reply"].split(" "): yield token; await asyncio.sleep(0.01)` (artificial word-by-word delay). | Emits a single honest `content_delta` immediately with `streaming_mode: "deterministic_single_chunk"`. Zero word-splitting, zero `asyncio.sleep(0.01)`. |
| SSE event protocol | `tool_call`, `token`, `done`, `error`. | `message_start`, `tool_call`, `tool_result`, `content_delta`, `message_complete`, `error`. |
| Client disconnect / timeout / cleanup | None (`event_q.get()` waited indefinitely; no cancellation or `finally:` cleanup). | `await request.is_disconnected()`, `STREAM_TIMEOUT_SEC` (`45.0s`), `cancel_event.set()` stops pending tool calls & stream loops, unfinished tasks cancelled in `finally:`. |
| Provider error | Exception caught silently or fell through. | Emits `event: error` and returns immediately — **never** emits `message_complete`. |
| Frontend SSE parser | Only handled `tool_call`, `token`, `done`. | Handles `message_start`, `tool_call`, `tool_result`, `content_delta` (+ legacy `token`), `error`, `message_complete` (+ legacy `done`). |
| Stale TTS comment (`frontend/index.html`) | `Azure female neural TTS -> browser speechSynthesis fallback` | `Sarvam AI Bulbul V4 Flash -> Azure female neural TTS -> browser speechSynthesis fallback` (comment only; voice logic untouched). |

---

## 3. Key Code Excerpts

- **Real SSE streaming in `backend/llm_agent.py`:** `_call_cloudflare_chat_stream` uses `with client.stream("POST", endpoint, headers=headers, json=payload) as resp:`, iterates `resp.iter_lines()`, checks `cancel_event.is_set()`, parses `data: ...` JSON, invokes `on_content_delta(piece)` immediately for each `delta.content`, and reassembles streamed `tool_calls` by `index`.
- **Event order & honest fallback in `backend/main.py`:**
  - `yield f"event: message_start\ndata: ..."` immediately on connect.
  - Emits `tool_call` and `tool_result` in real time as each tool runs.
  - Emits `content_delta` as soon as the provider produces each chunk.
  - If no streaming LLM provider ran and no guardrail bypassed it, checks `GEMINI_API_KEY` and streams `client.models.generate_content_stream(...)` in a background thread via `gem_q`.
  - If still no streaming provider is active, emits one immediate `content_delta` with `out["streaming_mode"] = "deterministic_single_chunk"`.
  - Emits `message_complete` **only** when the turn completes without error, disconnect, or timeout.
- **No artificial delays verified by `test_38`:**
  - `self.assertNotIn("asyncio.sleep(0.01)", main_src)` -> **PASS**
  - `self.assertNotIn('out["reply"].split(" ")', main_src)` -> **PASS**

---

## 4. Test Commands & Actual Outputs

All tests ran inside the isolated Python 3.11.9 `.venv` with `DATABASE_URL=""`, `REQUIRE_POSTGRES="false"`, and `PYTHONIOENCODING="utf-8"`.

### `tests\test_twiggy.py` (38/38 passed, `EXIT_TEST_TWIGGY=0`)
```text
[TwiggyDB] Engine: sqlite
[TwiggyDB] First run: seeding 120 restaurants, 3,000 dishes, 40 intents...
[TwiggyDB] Seed complete in 0.0s!
[TwiggyRAG] Indexed 3120 chunks (tfidf_vector_store)
...
test_16_agent_swap_less_spicy_and_sse_stream ... ok
test_34_streaming_first_chunk_arrives_before_completion_mock_provider ... ok
test_35_streaming_tool_calls_and_results_order_mock_provider ... ok
test_36_streaming_provider_error_emits_error_not_complete_mock_provider ... ok
test_37_streaming_cancel_event_stops_extra_tools_mock_provider ... ok
test_38_no_artificial_sleep_word_splitting_in_main ... ok
----------------------------------------------------------------------
Ran 38 tests in 13.140s
OK
EXIT_TEST_TWIGGY=0
```

### `evals\run_evals.py` (40/40 passed, `EXIT_RUN_EVALS=0`)
```text
[TwiggyDB] Engine: sqlite
[TwiggyDB] First run: seeding 120 restaurants, 3,000 dishes, 40 intents...
[TwiggyDB] Seed complete in 0.0s!
Total intents: 40
Passed: 40/40 (100.0%)
Constraint violations: 0
Avg tool calls: 3.73
Avg latency: 54.6 ms
Results written to: C:\Users\SAFASH~1\AppData\Local\Temp\twiggy_eval_20261226_231303.json
Failures:
EXIT_RUN_EVALS=0
```

### `verify_all.py` (9/9 passed, `EXIT_VERIFY_ALL=0`)
```text
[PASS] 1. MCP core 8+ tools, schemas & 202 notification: 13 tools (8/8 core) with inputSchema & outputSchema, notifications/initialized -> 202
[PASS] 2. /api/eval/token contract & allergen normalization: Fresh user u_752db8b66801, token issued, 'peanuts' normalized -> ['peanut']
[PASS] 3. Foreign key integrity (0 orphan dishes): 3000 dishes checked, 0 orphans
[PASS] 4. All 9 closed restaurants blocked: All 9/9 closed restaurants blocked (R013, R026, R039, R052, R065, R078, R091, R104, R117)
[PASS] 5. Confirmation expiry & duplicate replay blocked: Expired blocked (CONFIRMATION_EXPIRED) & replay blocked (CONFIRMATION_ALREADY_USED)
[PASS] 6. Cross-user cart & order isolation: Cross-user cart, confirmation_id, track_order & cancel_order all isolated
[PASS] 7. Haversine ETA coordinate calculation: Near: 0.7km / 21m vs Far: 26.02km / 89m
[PASS] 8. Dataset re-import idempotency (0 duplicates): Re-import kept exact counts: 120 restaurants, 3,000 dishes, 40 intents (0 duplicates)
[PASS] 9. RAG respects DB prices & diet/allergen guardrails: 5 RAG hits verified against live DB price, veg & peanut constraints

SUMMARY: 9/9 checks PASSED
EXIT_VERIFY_ALL=0
```

---

## 5. Mock-Provider vs. Real-Provider Verification Status

- **Mock-provider tests (VERIFIED):** `test_34` through `test_37` deterministically verify incremental chunk arrival *before* generation completes (via `threading.Event` gate), exact SSE event ordering (`message_start` → `tool_call` → `tool_result` → `content_delta` → `message_complete`), error emission without false `message_complete`, and cancellation stopping pending tool calls.
- **Real-provider streaming test (NOT VERIFIED in this session):** Process environment checks returned `GEMINI_API_KEY_IN_PROC=False`, `CF_ACCOUNT_ID_IN_PROC=False`, and `CF_API_TOKEN_IN_PROC=False`, and `.env` is intentionally inaccessible from the sandbox. No real-provider API stream was executed; real-provider verification requires running locally with valid `CF_ACCOUNT_ID`/`CF_API_TOKEN` or `GEMINI_API_KEY`.

---

## 6. Preservation Confirmation

- All **13 MCP tools**, **35 FastAPI routes**, voice STT/TTS logic, frontend design, Phase 1 SQLite isolation, and Phase 2 RAG/guardrail tests remain intact.
- Database architecture was not modified.
- Only the stale TTS comment in `frontend/index.html` was updated; working voice code was untouched.

**Status:** Phase 3 is **complete** and ready for your review/approval before proceeding to the next phase.
