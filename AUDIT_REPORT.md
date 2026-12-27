# Twiggy Genie — Complete Project Audit Report

**Project root:** `C:\Users\Safa Shaikh\Desktop\twiggy-genie\`  
**Audit date:** 2026-12-26  
**Scope:** Static source inspection + isolated Python 3.11.9 baseline test verification (no application code modified, no `.env` secrets read or exposed).

---

## 1. Executive Summary

Twiggy Genie has a working FastAPI + MCP (13 tools) + SQLite/PostgreSQL backend, a unified frontend chat/voice flow (`frontend/index.html`), and passing evaluation (`40/40`, 0 constraint violations) and verification (`9/9`) suites under isolated SQLite.

However, the inspection confirmed **10 concrete issues** across AI/RAG orchestration, streaming, test isolation, rate limiting, legacy duplicate code, and dependency hygiene. Notably:
- **Confirmed bugs:** `_maybe_polish_with_llm` is dead code; `rag_hits` in `backend/agent.py` is never used to shape the reply; `/api/chat/stream` buffers the full agent turn before streaming tokens (and simulates word-by-word streaming when `GEMINI_API_KEY` is unset); `tests/test_twiggy.py` hits HTTP `429` on `test_27`/`test_28` and fails `tearDownClass` with Windows `WinError 32`; test scripts can hit the live configured PostgreSQL database.
- **Verified NOT broken (debunked assumptions):** Voice and text chat **do** share the same backend execution path; browser `SpeechRecognition` is **not** used; there is **no** silent local `DEMO` fallback replacing the live backend in `frontend/index.html`.

---

## 2. Investigation of the 8 Priority Questions

| # | Question | Verified Status | Evidence |
|---|---|---|---|
| 1 | Voice and text chat use different execution paths? | **No — Unified** | `frontend/index.html:1100-1176` records audio via `MediaRecorder`, sends `POST /api/voice/transcribe` (line `1153`), puts the transcript in the chat input, and sends through `POST /api/chat/stream` (line `877`) / `POST /api/chat` (line `923`). |
| 2 | Browser voice recognition bypasses backend agent? | **No — Not used** | `SpeechRecognition` has **0 matches** in `frontend/index.html`. Only `MediaRecorder` -> Groq `whisper-large-v3` (`backend/main.py:671-706`) is used for STT. |
| 3 | Local demo silently replaces the live backend? | **No — Removed/Absent** | `DEMO` has **0 matches** in `frontend/index.html`. All UI actions call `API_BASE` directly. |
| 4 | Current agent is primarily rule-based? | **Partially — Hybrid** | `backend/llm_agent.py:138-299` runs Cloudflare Workers AI (`@cf/openai/gpt-oss-20b`) tool-calling when `CF_ACCOUNT_ID` + `CF_API_TOKEN` are set. When unset or on failure, it falls back to rule-based `run_genie_turn` (`backend/agent.py:238+`) with optional Gemini planner (`_plan_tools_with_gemini`, `agent.py:147-202`). |
| 5 | Gemini LLM polishing code may be unused? | **Yes — Confirmed unused** | `_maybe_polish_with_llm` (`backend/agent.py:214-235`) has **1 match total** across `backend/` (its definition only). It is never called. |
| 6 | RAG search results may not influence the final answer? | **Yes — Confirmed unused** | `rag_hits = rag_store.search(...)` (`backend/agent.py:310-318`) is only referenced once more at line `322` to log `"hits": len(rag_hits)` in `trace`. Retrieved chunks never influence the reply. |
| 7 | MCP tool count and documentation may not match? | **Partial drift** | `backend/mcp_server.py:149-406` defines **13 active MCP tools** (8 core + 5 added). Older comments (`verify_all.py:58`, `tests/test_twiggy.py:29` coexistence, and legacy `backend/app/mcp_server.py`) still reflect the 8-tool layout. |
| 8 | Streaming generates entire response before sending? | **Yes — Confirmed** | `chat_stream_endpoint` (`backend/main.py:448-530`) streams `tool_call` events live via `asyncio.Queue` (lines `454-485`), but awaits `turn_done` (lines `490-494`) before emitting any reply tokens. Without `GEMINI_API_KEY` it fakes streaming with `split(" ")` + `await asyncio.sleep(0.01)` (lines `523-526`). Even with `GEMINI_API_KEY`, it asks Gemini to re-deliver the already computed reply (lines `504-509`). |

---

## 3. Detailed Findings

### Finding 1 — `rag_hits` is fetched and discarded in `backend/agent.py`
- **File & function:** `backend/agent.py`, `run_genie_turn` (lines `308-328`)
- **Current behaviour:** `rag_store.search(...)` runs on non-confirmation, non-edit turns, stores results in `rag_hits`, and logs only `len(rag_hits)` in `trace`. The matched dishes/scores are never passed into search ranking, clarification prompts, or final replies.
- **Expected behaviour:** When `rag_hits` returns guardrail-safe items matching the user's city/diet/allergens, pass the top dish IDs/names as semantic candidates to `search_restaurants` / response synthesis (while still verifying live DB price, availability, and safety).
- **Severity:** **High** (RAG adds latency without improving answer quality).
- **Required code changes:** Wire `rag_hits` into the fallback candidate selection in `backend/agent.py` and optionally into the system/context message of `backend/llm_agent.py`.
- **How to test the fix:** Add a unit test verifying that a semantic query (e.g., phrasing that misses exact SQL substring match) returns and recommends dishes surfaced by `rag_store.search`, with live DB price and allergen guardrails preserved.

### Finding 2 — `_maybe_polish_with_llm` is dead code
- **File & function:** `backend/agent.py`, `_maybe_polish_with_llm` (lines `214-235`)
- **Current behaviour:** Defined in `backend/agent.py` but never invoked anywhere in the codebase.
- **Expected behaviour:** Either remove it (preferred when `llm_agent.py` handles natural-language generation) or wire it intentionally into non-guardrail fallback replies with exact fact-preservation tests.
- **Severity:** **Low** (maintenance/dead-code confusion).
- **Required code changes:** Remove `_maybe_polish_with_llm` or call it behind an explicit config flag with strict unit tests confirming prices, ETAs, and confirmation IDs cannot be altered.
- **How to test the fix:** Confirm via `grep_search` that zero unused LLM helper functions remain, and run `evals/run_evals.py` (`40/40`, `0` violations).

### Finding 3 — `/api/chat/stream` buffers the full turn before streaming reply tokens
- **File & function:** `backend/main.py`, `chat_stream_endpoint` (lines `448-530`)
- **Current behaviour:** Tool events stream incrementally, but reply tokens wait until `run_chat_turn` finishes (`lines 490-494`). Without `GEMINI_API_KEY`, replies are split on whitespace with a synthetic `0.01s` delay (`lines 523-526`).
- **Expected behaviour:** Stream tokens directly from the active LLM response when enabled, or emit a single clean `reply` event when using deterministic fallback (avoiding fake sleeps).
- **Severity:** **Medium** (perceived latency + misleading SSE semantics).
- **Required code changes:** Support true incremental streaming in `backend/llm_agent.py` (or document/label deterministic fallback chunks clearly) and remove artificial `asyncio.sleep(0.01)` buffering.
- **How to test the fix:** Measure time-to-first-token on `POST /api/chat/stream` with a test client and verify `tool_call`, `token`, and `done` SSE events arrive in order without blocking or altering prices/guardrails.

### Finding 4 — Integration tests hit HTTP `429` rate limit on `/api/eval/token`
- **File & function:** `backend/main.py`, `_check_eval_rate_limit` (lines `75-97`, `258`); `tests/test_twiggy.py`, `test_27` (line `390`) & `test_28` (line `412`)
- **Current behaviour:** `_EVAL_RATE_LIMIT` defaults to `30` requests per `60s` per IP. Running all 29 tests takes `7.364s` and exceeds 30 token mints, causing `test_27` and `test_28` to fail with `AssertionError: 429 != 200`.
- **Expected behaviour:** Production rate limiting stays enabled (`30/60s`), while the test suite either reuses tokens appropriately or sets an explicit test-only `EVAL_TOKEN_RATE_LIMIT` override before importing `backend.main`.
- **Severity:** **High** (blocks green CI / baseline suite).
- **Required code changes:** Set `os.environ.setdefault("EVAL_TOKEN_RATE_LIMIT", "200")` in `tests/test_twiggy.py` `setUpClass` (or reset the rate-limit deque in test teardown) without weakening production defaults.
- **How to test the fix:** Run `python tests\test_twiggy.py` in isolated SQLite and confirm `29/29` pass (`0` failures).

### Finding 5 — Windows SQLite `PermissionError [WinError 32]` in test teardown
- **File & function:** `tests/test_twiggy.py`, `tearDownClass` (lines `30-32`)
- **Current behaviour:** `cls._tmp.cleanup()` raises `PermissionError: [WinError 32]` on Windows because an open SQLite handle still references `test.db`.
- **Expected behaviour:** Close any active SQLite connections (or add `gc.collect()` / explicit close helper on `TwiggyDB`) before removing the temp directory so cleanup exits with code `0`.
- **Severity:** **Medium** (causes non-zero exit code on Windows even if all tests pass).
- **Required code changes:** Ensure `TwiggyDB._conn()` handles are closed cleanly (explicitly or via `contextlib.closing`) and release references before `cls._tmp.cleanup()`.
- **How to test the fix:** Run `python tests\test_twiggy.py` on Windows and verify exit code `0` with no teardown error.

### Finding 6 — Test & verification scripts are not safely isolated from `.env` / PostgreSQL
- **Files & lines:** `tests/test_twiggy.py:23-26`, `verify_all.py:19-24,110`, `evals/run_evals.py:28,143-144`, `backend/main.py:34-35,44`, `backend/database.py:265-266`
- **Current behaviour:**
  - `tests/test_twiggy.py` sets `TWIGGY_DB_PATH` but does not clear `DATABASE_URL` or set `REQUIRE_POSTGRES=false`. Importing `backend.main` runs `load_dotenv` and can connect to/mutate live Neon PostgreSQL.
  - `verify_all.py` explicitly calls `load_dotenv(ROOT / ".env")` and executes write/update queries (`UPDATE confirmations SET expires_at = ?` at line `110`) against the configured DB.
  - `evals/run_evals.py` omits `database_url=""` and unconditionally overwrites `evals/latest_results.json`.
- **Expected behaviour:** All automated tests run against an isolated temp SQLite database by default and never touch production PostgreSQL or overwrite tracked eval baselines unless explicitly requested (e.g., `--write-baseline`).
- **Severity:** **Critical** (risk of polluting production database during testing).
- **Required code changes:** Force `DATABASE_URL=""` and `REQUIRE_POSTGRES="false"` in `tests/test_twiggy.py`; add `--isolated` (default) / `--live` flag in `verify_all.py`; add `--output` flag in `evals/run_evals.py`.
- **How to test the fix:** Run all three scripts with a dummy non-empty `.env` `DATABASE_URL` present (or mocked) and verify `db.engine == "sqlite"` and original `evals/latest_results.json` unchanged unless `--output` is passed.

### Finding 7 — Legacy duplicate `backend/app/` codebase with hardcoded fallback secret
- **Files & lines:** `backend/app/` (entire folder), specifically `backend/app/auth.py:14` (`SECRET_KEY` hardcoded fallback string) and `backend/app/agent/genie.py:20-39` (Groq/OpenAI/OpenRouter client)
- **Current behaviour:** An older SQLAlchemy-based application tree coexists alongside the active `backend/*.py` modules.
- **Expected behaviour:** Only one authoritative backend codebase exists in `backend/` (or legacy code is archived clearly outside the runtime package).
- **Severity:** **Medium** (security scanner noise + developer/audit confusion).
- **Required code changes:** Confirm nothing imports `backend.app.*`, then remove or archive `backend/app/` with user approval.
- **How to test the fix:** Grep for `from backend.app` / `import backend.app` (confirm 0 active imports) and re-run all test suites.

### Finding 8 — Diverged `requirements.txt` files & unpinned dependencies
- **Files:** root `requirements.txt` (`278` B, unpinned `>=` bounds) vs. `backend/requirements.txt` (`357` B, legacy pinned deps including `sqlalchemy==2.0.36`, `openai==1.58.1`, `mcp==1.9.4`, missing `edge-tts`).
- **Current behaviour:** Root `requirements.txt` pulls very recent major versions (e.g., `chromadb-1.5.9`, `google-genai-3.12.0`, `pydantic-2.14.4`) with heavy transitive installs (`onnxruntime`, `kubernetes`). `Dockerfile` uses `python:3.11-slim`, while the host `py` launcher defaults to Python 3.14.
- **Expected behaviour:** One canonical, reproducible `requirements.txt` aligned with the target Python version (`3.11`).
- **Severity:** **Medium** (reproducibility & container build risk).
- **Required code changes:** Delete or deprecate `backend/requirements.txt` and pin tested compatible versions in root `requirements.txt`.
- **How to test the fix:** Fresh `venv` install with Python 3.11 + full test suite green.

### Finding 9 — Stale TTS comment in `frontend/index.html`
- **File & line:** `frontend/index.html:942`
- **Current behaviour:** Comment says `Azure female neural TTS -> browser speechSynthesis fallback`, omitting Sarvam AI and `edge-tts`.
- **Expected behaviour:** Comment accurately reflects the 4-tier chain (`Sarvam AI -> Azure Speech -> edge-tts -> browser speechSynthesis`).
- **Severity:** **Low**.
- **Required code changes:** Update comment text.
- **How to test the fix:** Static review of `frontend/index.html:942`.

### Finding 10 — Root repository hygiene & Git tracking
- **Files:** stray 0-byte `cd` file, `twiggy-genie-audit.zip` in project root, `.gitignore` does not ignore `*.zip`, and no `.git` directory was detected in the project root.
- **Current behaviour:** Unnecessary artifacts sit in the root directory without version control safety net.
- **Expected behaviour:** Clean root folder, `*.zip` in `.gitignore`, and Git initialized before major refactors.
- **Severity:** **Low**.
- **Required code changes:** Remove stray `cd` file (with approval), add `*.zip` to `.gitignore`, optionally run `git init`.
- **How to test the fix:** Verify root directory listing and `.gitignore` rules.

---

## 4. Isolated Baseline Verification Results (Python 3.11.9 `.venv`)

Executed inside `C:\Users\SAFASH~1\AppData\Local\Temp\twiggy-baseline-20261226-220956` with no `.env`, `DATABASE_URL=""`, `REQUIRE_POSTGRES="false"`, and all AI/voice API keys blanked:

| Suite | Passed | Failed | Skipped | Errors | Exit Code |
|---|---|---|---|---|---|
| `tests/test_twiggy.py` | 27 | 2 (`429` on `test_27`, `test_28`) | 0 | 1 (`WinError 32` teardown) | `1` |
| `evals/run_evals.py` | 40 / 40 (100.0%, 0 violations, `28.09 ms` avg) | 0 | 0 | 0 | `0` |
| `verify_all.py` | 9 / 9 (`13` tools, `9/9` closed blocked, `0` orphans) | 0 | 0 | 0 | `0` |
