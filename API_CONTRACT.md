# Twiggy Genie — API & MCP Contract

**Base URL (local):** `http://localhost:8001`  
**Auth header (protected routes):** `Authorization: Bearer <token>`  
**Token source:** `POST /api/eval/token` (or `/api/auth/signup`, `/api/auth/login`); stored in browser `localStorage` under `twiggy_auth_token`.

---

## 1. System & Health

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/` | None | Serves `frontend/index.html` |
| `GET` | `/api/health` | None | Health check (Render `healthCheckPath`) |

## 2. Authentication & Profile

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `POST` | `/api/auth/signup` | None | Create user account |
| `POST` | `/api/auth/login` | None | Authenticate user and issue Bearer token |
| `POST` | `/api/auth/logout` | Bearer | Revoke current token |
| `POST` | `/api/eval/token` | None (rate-limited `30/60s` per IP) | Mint evaluation/demo user token with diet, allergens, city, budget |
| `GET` | `/api/profile` | Bearer | Fetch current user profile |
| `PUT` | `/api/profile` | Bearer | Update current user profile |
| `GET` | `/api/profile/usual` | Bearer | Fetch frequent/usual items |

## 3. Restaurants, Menus & RAG

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/api/restaurants` | Bearer | Search/filter restaurants (city, cuisine, diet, query) |
| `GET` | `/api/restaurants/{restaurant_id}/menu` | Bearer | Fetch restaurant menu with allergen/diet metadata |
| `GET` | `/api/rag/search` | Bearer | Semantic vector search (`q`, `city`, `diet`, `exclude_allergens`, `top_k`) |

## 4. Cart & Orders

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/api/cart` | Bearer | View active cart and totals |
| `POST` | `/api/cart/items` | Bearer | Add/update cart item (guardrail-checked) |
| `DELETE` | `/api/cart` | Bearer | Clear cart |
| `POST` | `/api/orders/preview` | Bearer | Preview order total & issue `confirmation_id` |
| `POST` | `/api/orders` | Bearer | Place order (requires valid `confirmation_id` + high-value reconfirm above ₹2000) |
| `GET` | `/api/orders` | Bearer | List user orders |
| `GET` | `/api/orders/{order_id}` | Bearer | Track order status (supports `?advance=true`) |
| `POST` | `/api/orders/{order_id}/cancel` | Bearer | Cancel eligible order |
| `GET` | `/api/orders/{order_id}/events` | Bearer | Order event log |
| `GET` | `/api/orders/{order_id}/stream` | Bearer | SSE live order status stream |

## 5. Agent Chat, Voice & Logs

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `POST` | `/api/chat` | Bearer | Synchronous Genie chat turn |
| `POST` | `/api/chat/stream` | Bearer | SSE chat stream (`tool_call`, `token`, `done`, `error`) |
| `POST` | `/api/voice/transcribe` | Bearer | STT via Groq `whisper-large-v3` (`multipart/form-data` audio file) |
| `POST` | `/api/voice/speak` | Bearer | TTS 4-tier chain: Sarvam AI -> Azure Speech -> `edge-tts` -> client fallback |
| `GET` | `/api/agent/logs` | Bearer | User agent tool trace logs |
| `GET` | `/api/agent/conversations` | Bearer | User conversation history |

## 6. Admin Endpoints

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/api/admin/stats` | Admin Bearer | Dataset stats and flagged prompt-injection restaurants |
| `POST` | `/api/admin/upload` | Admin Bearer | Upload dataset file (max `10 MB` default) |
| `POST` | `/api/admin/run-evals` | Admin Bearer | Trigger evaluation suite |
| `GET` | `/api/admin/rag/stats` | Admin Bearer | RAG backend & `pgvector` status |
| `POST` | `/api/admin/rag/reindex` | Admin Bearer | Rebuild RAG index |
| `POST` | `/api/admin/rag/sync-embeddings` | Admin Bearer | Sync dish embeddings to PostgreSQL `pgvector` |

## 7. Streamable HTTP MCP Endpoint (`POST /mcp`)

JSON-RPC 2.0 endpoint (`initialize`, `notifications/initialized` -> `202`, `tools/list`, `tools/call`) authenticated via Bearer token.

**13 Registered Tools (`backend/mcp_server.py:149-406`):**
1. `search_restaurants`
2. `get_menu`
3. `add_to_cart`
4. `view_cart`
5. `preview_order`
6. `place_order`
7. `track_order`
8. `cancel_order`
9. `remove_from_cart`
10. `clear_cart` (requires `confirmed=true`)
11. `update_profile` (requires `confirmed=true`)
12. `get_order_history`
13. `get_frequent_items`
