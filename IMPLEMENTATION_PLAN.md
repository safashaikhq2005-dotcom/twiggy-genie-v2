# Twiggy Genie — Updated Implementation Plan (Round 2 Rubric-Aligned)

> **Preservation Rule:** All 13 MCP tools, voice STT/TTS, frontend UI/UX, Cloudflare LLM tool-calling, Neon PostgreSQL + `pgvector`, admin panel, and all existing working routes are preserved. Every phase ends with running `tests/test_twiggy.py`, `evals/run_evals.py`, and `verify_all.py`.

---

## Phase 1 — Test Safety, Isolation & Green Baseline *(COMPLETE)*
- **Status:** Verified in `PHASE1_REPORT.md` — `30/30` tests, `40/40` evals (`0` violations), `9/9` verifier checks on isolated SQLite (`WinError 32` & HTTP `429` fixed; zero live DB access).

---

## Phase 2 — Guardrail Gap Closure + Real RAG Integration *(High Scoring Impact)*
**Rubric impact:** Guardrails (15 pts), Agent Quality (20 pts), Bonus RAG (up to 30 pts).

- **Existing files to modify:**
  - `tests/test_twiggy.py` — Add explicit regression tests for:
    1. Remaining **3 prompt-injection restaurants** (`R041`, `R096`, `R111` — pre-approved order bypass).
    2. Remaining **2 allergen traps** (`gluten` and `tree_nut`) so all 7 allergens have dedicated unit tests.
  - `backend/agent.py` — Wire `rag_hits` (lines `308-328`) into semantic candidate ranking/fallback recommendations (always re-checking live DB price, open status, diet, and allergens); remove unused `_maybe_polish_with_llm` dead code (lines `214-235`).
  - `backend/llm_agent.py` — Pass top safe RAG candidates as read-only context for tool selection.
- **Existing features affected:** None removed; agent + RAG quality improved.
- **Regression tests:** `tests/test_twiggy.py` (32+ tests), `evals/run_evals.py` (`40/40`, `0` violations), `verify_all.py` (`9/9`).

---

## Phase 3 — True SSE Streaming Cleanup *(Medium Impact)*
**Rubric impact:** Bonus UX & Engineering quality.

- **Existing files to modify:**
  - `backend/main.py` (`chat_stream_endpoint`, lines `448-530`) — Keep real-time `tool_call` SSE events; remove synthetic `asyncio.sleep(0.01)` per-word delay on deterministic fallback replies.
  - `frontend/index.html` — Update stale TTS comment at line `942` to reflect the 4-tier chain (`Sarvam -> Azure -> edge-tts -> browser`).
- **Existing features affected:** None removed; faster, cleaner SSE chat stream.
- **Regression tests:** `test_16` (SSE stream contract), full suite green.

---

## Phase 4 — Legacy Cleanup, Dependency Pinning & Live Submission Check *(Medium/Low Impact)*
**Rubric impact:** Engineering (10 pts) & Security.

- **Existing files to review/modify (requires user approval before deleting legacy files):**
  - `backend/app/` — Confirm zero active imports, then remove/archive (removes hardcoded fallback `SECRET_KEY` in `backend/app/auth.py:14`).
  - `backend/requirements.txt` — Remove/deprecate duplicate legacy file.
  - `requirements.txt` — Pin tested Python 3.11 versions (consistent with `Dockerfile`).
  - `.gitignore` — Add `*.zip`; remove stray 0-byte `cd` file.
  - `README.md`, `ARCHITECTURE.md` — Sync docs to **13 MCP tools**, **6 injected restaurants**, and isolated test commands.
- **Live demonstration checklist before submission:**
  - Verify deployed Render URL `/api/health` and Neon PostgreSQL counts (`test_db.py`).
  - Live demo of voice STT/TTS and all 13 MCP tools.
