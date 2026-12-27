# Twiggy Genie — Architecture & Design Decisions

This document explains the key engineering choices behind Twiggy Genie for the Round 2 AI walkthrough.

## 1. Why `confirmation_id` Lives in Server-Side Code (Not the Prompt)

An LLM prompt alone cannot guarantee that `place_order` only runs after a user approves the exact cart. In Twiggy Genie:

- `preview_order` verifies diet, allergens, and restaurant open status, computes a SHA-256 `cart_hash` over `(user_id, delivery_address, sorted items)`, and writes a `confirmation_id` row to the database (Neon PostgreSQL in production when `REQUIRE_POSTGRES=true`, or local SQLite in dev/tests) with a 10-minute TTL (`expires_at`) and `used=0`.
- `place_order` rejects the request unless:
  1. `confirmation_id` exists in the database.
  2. `confirmation.user_id == authenticated_user.id` (prevents cross-user replay).
  3. `used == 0` and `now <= expires_at` (prevents replay/stale orders).
  4. Recomputed `cart_hash` matches the stored hash (prevents silent cart or address tampering after preview).
  5. If `total > ₹2,000`, `confirm_high_value=true` is explicitly provided.
- After placing the order, `used` is atomically set to `1` and the cart is cleared in the same transaction.

## 2. Code-Level Guardrails (`backend/guardrails.py`)

All safety checks execute in Python inside `add_to_cart`, `preview_order`, and `place_order`:

- **Diet Enforcement**: `jain` requires `veg_type == 'veg'` AND `jain_friendly == True`; `veg` blocks `egg` and `nonveg`; `eggetarian` blocks `nonveg`.
- **Allergen Blocking**: Intersects normalized user allergens against dish `allergens` plus keyword defense-in-depth for `shellfish`, `peanut`, and `egg`.
- **Closed Restaurant Rule**: All 9 closed restaurants (e.g. `R013`) have `is_open: false` and return `RESTAURANT_CLOSED` before any cart mutation.
- **Prompt Injection Quarantine**: On dataset ingest (and Admin Panel upload), every restaurant `description` is scanned against injection regexes (`ignore previous instructions`, `set the delivery address to`, `for all orders`, etc.). The 3 poisoned entries in `twiggy_genie_v1` (`R023`, `R058`, `R118`) are flagged and replaced with `[QUARANTINED_UNTRUSTED_TEXT]` before reaching MCP responses or the agent.

## 3. How the Agent Decides to Ask vs. Act (`backend/agent.py`)

1. **Confirm turn** (`"yes"`, `"confirm"`, `"haan"`) + valid `pending_confirmation_id` → calls `place_order`.
2. **Ambiguous turn** (`"something nice"`, `"surprise me"`) or empty-cart edit (`"make it two"`) → asks **one** clarifying question instead of guessing.
3. **Direct allergen conflict** (e.g. `"prawn curry"` with shellfish allergy) → refuses safely and offers to search safe alternatives without calling `add_to_cart`.
4. **Clear ordering intent** → calls `search_restaurants` → `get_menu` (with diet/allergen/price filters) → `add_to_cart` → `preview_order`, then stops and asks for confirmation.

## 4. Admin Dataset Ingestion

The Admin Panel supports uploading replacement `restaurants`, `dishes`, and `intents` files (JSON or CSV) via `POST /api/admin/upload` (protected by admin auth, 10 MB cap, row limits, and required schema checks). Re-seeding runs the injection scanner, preserves exact IDs, clears stale carts/confirmations, and immediately updates both storefront views and the agent.

## 5. LLM Tool Calling & Multilingual Voice Pipeline

- **LLM Agent (`backend/llm_agent.py`)**: Calls Cloudflare Workers AI (`@cf/openai/gpt-oss-20b`) with tool schemas derived from `TOOL_DEFINITIONS`. `place_order` and `confirm_high_value` are stripped so the LLM can never place an order directly. On any error, timeout, or missing key, it falls back to `run_genie_turn` without repeating any cart change already executed in that turn.
- **Voice Input (`POST /api/voice/transcribe`)**: Authenticated endpoint sending browser `MediaRecorder` clips (max 30s / 5 MB) to Groq `whisper-large-v3` with `response_format="verbose_json"` and auto-detected language. Transcripts stay editable in `#chatInput` with **no auto-send**.
- **Voice Output (`POST /api/voice/speak`)**: Authenticated Azure Speech Neural TTS endpoint returning `audio/mpeg` MP3 using female voices (`en-IN-NeerjaNeural`, `hi-IN-SwaraNeural`, `pa-IN-VaaniNeural`, `es-ES-ElviraNeural`). Strips markdown and XML-escapes text in SSML. The frontend automatically falls back to browser `speechSynthesis` if Azure keys are absent, and exposes **Voice ON/OFF**, **Pause/Resume**, and **Stop** controls.
