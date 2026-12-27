# Twiggy Genie — Phase 1 Completion Report

**Date:** 2026-12-26  
**Scope:** Phase 1 — Test Safety, Isolation, HTTP 429 Fix, Windows `WinError 32` Fix, Evaluation Output Isolation & Green Baseline.  
**Status:** **COMPLETE — ALL 3 SUITES GREEN (30/30, 40/40, 9/9)**

---

## 1. Files Modified

1. `backend/database.py` — Added `_SqliteConnAdapter` wrapper and returned it from `TwiggyDB._conn()` for SQLite.
2. `tests/test_twiggy.py` — Forced isolated SQLite + safety assertion before importing `backend.main`, added `EVAL_TOKEN_RATE_LIMIT=200` for rapid multi-test runs, closed client/collected garbage on teardown, and added `test_30_eval_token_rate_limit_enforced`.
3. `verify_all.py` — Defaulted to isolated temporary SQLite (no `load_dotenv`), added explicit `--live` opt-in flag, added DB safety assertion, and cleaned up temp directory on exit.
4. `evals/run_evals.py` — Passed `database_url=""` explicitly with safety assertion, and added `--output` and `--write-baseline` flags (default writes timestamped JSON to system temp directory without overwriting `evals/latest_results.json`).

No frontend, voice, MCP tool, guardrail, dataset, dependency, or `.env` files were modified.

---

## 2. Root Causes & Fixes Implemented

### A. Test Database Isolation (Critical)
- **Root cause:** `backend/main.py` runs `load_dotenv(.../.env)` on import (`override=False`). `tests/test_twiggy.py` did not clear `DATABASE_URL`, `verify_all.py` explicitly loaded `.env` and mutated DB rows, and `evals/run_evals.py` did not pass `database_url=""`.
- **Fix:** All three scripts now explicitly force `DATABASE_URL=""`, `REQUIRE_POSTGRES="false"`, and a temp SQLite path (`TWIGGY_DB_PATH` / `database_url=""`), with a runtime safety assertion that aborts immediately if `db.engine != "sqlite"` or the DB path is outside the temp directory. `verify_all.py` supports `--live` only when explicitly requested.

### B. HTTP 429 Failures in `test_27` and `test_28`
- **Root cause:** Production rate limit `_EVAL_RATE_LIMIT` defaults to `30` requests per `60s` per IP (`backend/main.py:75`). Running all 29 tests sequentially in ~7s exceeded 30 `/api/eval/token` requests, causing `test_27` and `test_28` to fail with `AssertionError: 429 != 200`.
- **Fix:** Production rate limiting (`30/60s`) remains completely unchanged. `tests/test_twiggy.py` sets `EVAL_TOKEN_RATE_LIMIT=200` before importing `backend.main` for the multi-test suite, and adds **`test_30_eval_token_rate_limit_enforced`** to patch `_EVAL_RATE_LIMIT=2` and verify requests 1–2 return `200` and request 3 returns `429`.

### C. Windows `PermissionError [WinError 32]` in `tearDownClass`
- **Root cause:** Python's built-in `sqlite3.Connection.__exit__` commits/rolls back transactions **without closing the OS file handle**. On Windows, unclosed handles locked `test.db` when `cls._tmp.cleanup()` ran.
- **Fix:** Added `_SqliteConnAdapter` in `backend/database.py` (mirroring `_PgConnAdapter`) whose `__exit__` commits on success, rolls back on exception, and **always closes the SQLite connection** in a `finally` block. Also closed `cls.client` and called `gc.collect()` before `cls._tmp.cleanup()` (no sleeps).

### D. Silent Overwrite of `evals/latest_results.json`
- **Root cause:** `evals/run_evals.py` unconditionally overwrote `evals/latest_results.json`.
- **Fix:** Added `--output <path>` and `--write-baseline` flags. Default runs save to a timestamped temp file (`twiggy_eval_<timestamp>.json`).

---

## 3. Commands Executed & Actual Results

Python interpreter: isolated Python `3.11.9` `.venv` (`C:\Users\SAFASH~1\AppData\Local\Temp\twiggy-baseline-20261226-220956\.venv\Scripts\python.exe`), executed directly in `C:\Users\Safa Shaikh\Desktop\twiggy-genie\`.

| Command | Result | Passed | Failed | Skipped | Errors | Exit Code |
|---|---|---|---|---|---|---|
| `tests\test_twiggy.py` | **OK** (`9.814s`) | **30** (`29` baseline + `test_30`) | 0 | 0 | 0 | `0` |
| `evals\run_evals.py` | **OK** (`0` violations, `3.73` avg tools, `72.57 ms` avg) | **40 / 40 (100.0%)** | 0 | 0 | 0 | `0` |
| `verify_all.py` | **OK** (`13` tools, `9/9` closed blocked, `0` orphans) | **9 / 9** | 0 | 0 | 0 | `0` |

### Proof of Isolation
- All 3 suites printed `[TwiggyDB] Engine: sqlite` even with `.env` present in the project root.
- **No live Neon PostgreSQL database was accessed.**
- `evals\run_evals.py` wrote results to `C:\Users\SAFASH~1\AppData\Local\Temp\twiggy_eval_20261226_224801.json`.
- Original `evals\latest_results.json` timestamp remained identical:
  - Before: `2026-12-26T21:19:07.3479455+05:30`
  - After: `2026-12-26T21:19:07.3479455+05:30`

---

## 4. Remaining Failures
- **None** in Phase 1 scope. Ready for approval before beginning Phase 2 (Real RAG Integration & Dead-Code Cleanup).
