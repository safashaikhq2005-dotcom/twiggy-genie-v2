# Twiggy Genie — Environment Variables Reference

> **Security notice:** No actual secret values, tokens, passwords, or connection strings are stored in this document. Configure real values only in local `.env` (git-ignored) or Render dashboard environment variables.

---

## 1. Database & Storage

| Variable | Where Used | Default | Required | Purpose |
|---|---|---|---|---|
| `DATABASE_URL` | `backend/database.py:265` | `""` | Production only | PostgreSQL DSN (Neon). When empty, falls back to SQLite. |
| `REQUIRE_POSTGRES` | `backend/database.py:267` | `""` | Production (`true` in `render.yaml`) | Refuses SQLite fallback when set to `1`/`true`/`yes`. |
| `TWIGGY_DB_PATH` | `backend/main.py:41` | `<root>/twiggy.db` | Local SQLite | Path to SQLite database file. Ignored when `DATABASE_URL` is PostgreSQL. |
| `TWIGGY_DATA_DIR` | `backend/main.py:40` | `<root>/data` | Optional | Directory containing seed JSON files. |
| `CHROMA_PERSIST_DIR` | `backend/rag_vector.py:63` | `./chroma_db` | Optional | ChromaDB persistence directory. |
| `PG_POOL_MIN` | `backend/database.py:117` | `2` | Optional | Minimum PostgreSQL pool connections. |
| `PG_POOL_MAX` | `backend/database.py:116` | `20` | Optional | Maximum PostgreSQL pool connections. |
| `PG_POOL_ACQUIRE_TIMEOUT` | `backend/database.py:92` | `5.0` | Optional | Seconds to wait on pool exhaustion. |
| `PG_HEALTHCHECK_INTERVAL_SEC` | `backend/database.py:91` | `30.0` | Optional | Interval for connection health checks. |

## 2. AI & LLM Providers

| Variable | Where Used | Default | Required | Purpose |
|---|---|---|---|---|
| `CF_ACCOUNT_ID` | `backend/llm_agent.py:138` | `""` | Optional | Cloudflare account ID for Workers AI (`@cf/openai/gpt-oss-20b`). |
| `CF_API_TOKEN` | `backend/llm_agent.py:139,210` | `""` | Optional | Cloudflare API token for tool-calling agent. |
| `GEMINI_API_KEY` | `backend/agent.py:164,220`, `backend/main.py:498` | `""` | Optional | Gemini API key (`gemini-2.5-flash` planner & SSE streaming). |

## 3. Voice (STT & TTS)

| Variable | Where Used | Default | Required | Purpose |
|---|---|---|---|---|
| `GROQ_API_KEY` | `backend/main.py:678` | `""` | Optional (for STT) | Groq API key for `whisper-large-v3` transcription (`POST /api/voice/transcribe`). |
| `SARVAM_API_KEY` | `backend/main.py:780` | `""` | Optional (TTS tier 1) | Sarvam AI TTS (`bulbul:v4-flash`). |
| `AZURE_SPEECH_KEY` | `backend/main.py:811` | `""` | Optional (TTS tier 2) | Azure Speech neural TTS key (Free F0). |
| `AZURE_SPEECH_REGION` | `backend/main.py:812` | `""` | Optional (TTS tier 2) | Azure Speech service region. |

*(Tier 3 `edge-tts` and Tier 4 browser `speechSynthesis` require no API keys.)*

## 4. Security, Auth & Server Settings

| Variable | Where Used | Default | Required | Purpose |
|---|---|---|---|---|
| `ALLOWED_ORIGINS` | `backend/main.py:72` | `_DEFAULT_ORIGINS` (includes `"null"`) | Optional | Comma-separated CORS allowed origins. |
| `TOKEN_TTL_SECONDS` | `backend/database.py:93` | `604800` (7 days) | Optional | Bearer token expiration window. |
| `EVAL_TOKEN_RATE_LIMIT` | `backend/main.py:75` | `30` | Optional | Max `/api/eval/token` requests per IP per window. |
| `EVAL_TOKEN_RATE_WINDOW_SEC` | `backend/main.py:76` | `60` | Optional | Rate-limit rolling window in seconds. |
| `MAX_UPLOAD_BYTES` | `backend/main.py:78` | `10485760` (10 MB) | Optional | Admin dataset upload size cap. |
| `ENABLE_DEMO_ADMIN` | `backend/database.py:508` | `""` | Optional | Enables seeded demo admin when set to `1`/`true`/`yes`. |
| `DEMO_ADMIN_EMAIL` | `backend/database.py:509` | `demo@twiggy.ai` | Optional | Demo admin email if enabled. |
| `DEMO_ADMIN_PASSWORD` | `backend/database.py:510` | `""` | Optional | Demo admin password if enabled. |

## 5. Legacy Variables (Only in `backend/app/`)

These are **not** used by the active `backend/*.py` server:
- `SECRET_KEY` (`backend/app/auth.py:14`)
- `PORT` (`backend/app/main.py:137`)
- `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, `GROQ_MODEL` (`backend/app/agent/genie.py:22-39`)
