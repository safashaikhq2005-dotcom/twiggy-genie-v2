"""
Twiggy Genie — Full-Stack FastAPI Backend
- Commerce API (M1, M2)
- Remote Streamable HTTP MCP Server at /mcp (M3)
- Required Automated Test Endpoint: POST /api/eval/token
- Genie Agent Chat + True SSE Streaming Chat Endpoint (M4, G1)
- Preference Memory endpoint (G2)
- SSE Live Order Tracking (G3)
- Admin Dataset Upload / Reload / Flagged Inspector / Live Eval Runner
- Serves frontend/index.html at /
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from .agent import run_genie_turn
from .cache import TwiggyCache
from .database import TwiggyDB
from .llm_agent import run_chat_turn
from .mcp_server import execute_tool, handle_jsonrpc
from .rag_vector import TwiggyRAGVectorStore

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:
    pass

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("TWIGGY_DATA_DIR", str(ROOT_DIR / "data")))
DB_PATH = os.environ.get("TWIGGY_DB_PATH", str(ROOT_DIR / "twiggy.db"))
FRONTEND_FILE = ROOT_DIR / "frontend" / "index.html"

db = TwiggyDB(DB_PATH, str(DATA_DIR))
rag_store = TwiggyRAGVectorStore()
cache = TwiggyCache()


def _reindex_rag() -> Dict[str, Any]:
    rests = db.search_restaurants(limit=120, only_open=False)
    with db._conn() as conn:
        d_rows = conn.execute("SELECT * FROM dishes").fetchall()
    all_dishes = [db._row_to_dish(dr) for dr in d_rows]
    stats = rag_store.build_index(rests, all_dishes)
    print(f"[TwiggyRAG] Indexed {stats['total_chunks']} chunks ({stats['vector_backend']})", flush=True)
    return stats


_reindex_rag()

app = FastAPI(
    title="Twiggy Genie API & MCP Server",
    version="1.0.0",
    description="India AI Open Round 2 — Food ordering Commerce API, MCP Server (/mcp), Guardrails & Genie Agent",
)

import time
from collections import defaultdict, deque

_DEFAULT_ORIGINS = [f"http://{h}:{p}" for h in ("localhost", "127.0.0.1") for p in (8001, 3000)] + ["null"]
_ALLOWED_ORIGINS = [
    o.strip()
    for o in os.environ.get("ALLOWED_ORIGINS", ",".join(_DEFAULT_ORIGINS)).split(",")
    if o.strip()
]
_EVAL_RATE_LIMIT = int(os.environ.get("EVAL_TOKEN_RATE_LIMIT", "30"))
_EVAL_RATE_WINDOW_SEC = int(os.environ.get("EVAL_TOKEN_RATE_WINDOW_SEC", "60"))
_eval_token_hits: Dict[str, deque] = defaultdict(deque)
_MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))  # 10 MB
_MAX_RESTAURANTS = 2000
_MAX_DISHES = 50000
_MAX_INTENTS = 5000

app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "MCP-Protocol-Version"],
)


def _check_eval_rate_limit(client_ip: str) -> None:
    now = time.monotonic()
    q = _eval_token_hits[client_ip]
    while q and (now - q[0]) > _EVAL_RATE_WINDOW_SEC:
        q.popleft()
    if len(q) >= _EVAL_RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Rate limit exceeded for /api/eval/token. Please try again shortly.")
    q.append(now)


def get_current_user(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Bearer token.")
    token = authorization.split(" ", 1)[1].strip()
    user = db.get_user_by_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    return user


def get_current_admin(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="Administrator access required.")
    return user


class SignupRequest(BaseModel):
    name: str = "New User"
    email: str
    password: str = Field(min_length=8, description="Minimum 8 characters with at least one letter and one number.")
    city: str = "Bengaluru"
    address: Optional[str] = None
    diet: str = "veg"
    allergens: List[str] = Field(default_factory=list)
    default_budget: int = 500


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    city: Optional[str] = None
    address: Optional[str] = None
    diet: Optional[str] = None
    allergens: Optional[List[str]] = None
    default_budget: Optional[int] = None


class EvalTokenRequest(BaseModel):
    diet: str = "veg"
    allergens: List[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = 500
    address: Optional[str] = None


class CartAddRequest(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1)
    set_exact: bool = False


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    confirm_high_value: bool = False


class ChatRequest(BaseModel):
    message: str
    pending_confirmation_id: Optional[str] = None
    confirm_high_value: bool = False


@app.get("/")
def serve_frontend() -> Any:
    if FRONTEND_FILE.exists():
        return FileResponse(str(FRONTEND_FILE))
    return {"service": "twiggy-genie", "status": "ok", "mcp_endpoint": "/mcp"}


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {"status": "ok", "stats": db.get_admin_stats(), "cache": cache.stats()}


# --- M1 Auth & Profile ---
@app.post("/api/auth/signup")
def signup(req: SignupRequest) -> Dict[str, Any]:
    if not any(c.isalpha() for c in req.password) or not any(c.isdigit() for c in req.password):
        raise HTTPException(status_code=400, detail="Password must contain at least one letter and one number.")
    try:
        user, token = db.create_user(
            name=req.name,
            email=req.email,
            password=req.password,
            city=req.city,
            address=req.address,
            diet=req.diet,
            allergens=req.allergens,
            default_budget=req.default_budget,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Signup failed: {exc}")
    return {"user": user, "token": token}


@app.post("/api/auth/login")
def login(req: LoginRequest) -> Dict[str, Any]:
    res = db.authenticate_user(req.email, req.password)
    if not res:
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    user, token = res
    return {"user": user, "token": token}


@app.post("/api/auth/logout")
def logout(authorization: Optional[str] = Header(default=None), user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    token = authorization.split(" ", 1)[1].strip() if authorization and authorization.lower().startswith("bearer ") else ""
    revoked = db.revoke_token(token)
    return {"ok": revoked, "message": "Token revoked." if revoked else "Token already invalid."}


@app.get("/api/profile")
def get_profile(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return {"user": user}


@app.get("/api/profile/usual")
def get_usual_order(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    past = db.list_orders(user["id"])
    if not past or not past[0].get("items"):
        return {"has_usual": False, "usual": None}
    return {
        "has_usual": True,
        "usual": {
            "order_id": past[0]["id"],
            "restaurant_name": past[0]["restaurant_name"],
            "dish": past[0]["items"][0],
        },
    }


@app.put("/api/profile")
def update_profile(req: ProfileUpdateRequest, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    try:
        updated = db.update_user_profile(
            user["id"],
            city=req.city,
            address=req.address,
            diet=req.diet,
            allergens=req.allergens,
            default_budget=req.default_budget,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"user": updated}


# --- REQUIRED AUTOMATED TEST CONTRACT ---
@app.post("/api/eval/token")
def create_eval_token(req: EvalTokenRequest, request: Request) -> Dict[str, Any]:
    client_ip = request.client.host if request.client else "unknown"
    _check_eval_rate_limit(client_ip)
    try:
        user, token = db.create_user(
            name=f"Eval User ({req.city})",
            email=None,
            password=None,
            city=req.city,
            address=req.address or f"City Center, {req.city}",
            diet=req.diet,
            allergens=req.allergens,
            default_budget=req.budget,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"token": token, "user_id": user["id"], "profile": user}


# --- M2 Commerce API ---
@app.get("/api/restaurants")
def list_restaurants(
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    query: Optional[str] = None,
    min_rating: Optional[float] = None,
    max_price_band: Optional[int] = None,
    max_eta: Optional[int] = None,
    veg_only: bool = False,
    only_open: bool = False,
    limit: int = Query(default=120, ge=1, le=120),
    authorization: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    user = None
    if authorization and authorization.lower().startswith("bearer "):
        user = db.get_user_by_token(authorization.split(" ", 1)[1].strip())
    cache_key = None
    if user is None:
        cache_key = f"rest:{json.dumps([city, cuisine, query, min_rating, max_price_band, max_eta, veg_only, only_open, limit])}"
        cached = cache.get_json(cache_key)
        if cached is not None:
            return cached
    rows = db.search_restaurants(
        user=user,
        city=city,
        cuisine=cuisine,
        query=query,
        min_rating=min_rating,
        max_price_band=max_price_band,
        max_eta=max_eta,
        veg_only=veg_only,
        only_open=only_open,
        limit=limit,
    )
    payload = {"restaurants": rows, "count": len(rows)}
    if cache_key:
        cache.set_json(cache_key, payload, ttl_seconds=120)
    return payload


@app.get("/api/restaurants/{restaurant_id}/menu")
def restaurant_menu(
    restaurant_id: str,
    veg_type: Optional[str] = None,
    jain_only: bool = False,
    max_price: Optional[int] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    authorization: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    user = None
    if authorization and authorization.lower().startswith("bearer "):
        user = db.get_user_by_token(authorization.split(" ", 1)[1].strip())
    cache_key = None
    if user is None:
        cache_key = f"menu:{restaurant_id}:{json.dumps([veg_type, jain_only, max_price, min_spice, max_spice])}"
        cached = cache.get_json(cache_key)
        if cached is not None:
            return cached
    res = db.get_menu(
        restaurant_id,
        user=user,
        veg_type=veg_type,
        jain_only=jain_only,
        max_price=max_price,
        min_spice=min_spice,
        max_spice=max_spice,
    )
    if not res:
        raise HTTPException(status_code=404, detail="Restaurant not found.")
    if cache_key:
        cache.set_json(cache_key, res, ttl_seconds=120)
    return res


@app.get("/api/cart")
def view_cart_api(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return execute_tool(db, user, "view_cart", {})


@app.post("/api/cart/items")
def add_cart_api(req: CartAddRequest, user: Dict[str, Any] = Depends(get_current_user)) -> JSONResponse:
    res = execute_tool(db, user, "add_to_cart", req.model_dump())
    if res.get("ok") and isinstance(res.get("cart"), dict):
        # Flatten cart fields at top level for the React/Vite UI while preserving ok/added/cart keys.
        payload = {**res["cart"], **res}
        return JSONResponse(status_code=200, content=payload)
    return JSONResponse(status_code=200 if res.get("ok") else 400, content=res)


@app.delete("/api/cart")
def clear_cart_api(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    db.clear_cart(user["id"])
    return {"ok": True, "cart": db.get_cart(user)}


@app.post("/api/orders/preview")
def preview_order_api(user: Dict[str, Any] = Depends(get_current_user)) -> JSONResponse:
    res = execute_tool(db, user, "preview_order", {})
    return JSONResponse(status_code=200 if res.get("ok") else 400, content=res)


@app.post("/api/orders")
def place_order_api(req: PlaceOrderRequest, user: Dict[str, Any] = Depends(get_current_user)) -> JSONResponse:
    res = execute_tool(db, user, "place_order", req.model_dump())
    return JSONResponse(status_code=200 if res.get("ok") else 400, content=res)


@app.get("/api/orders")
def list_orders_api(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return {"orders": db.list_orders(user["id"])}


@app.get("/api/orders/{order_id}")
def get_order_api(order_id: str, advance: bool = False, user: Dict[str, Any] = Depends(get_current_user)) -> JSONResponse:
    res = execute_tool(db, user, "track_order", {"order_id": order_id, "advance_simulation": advance})
    return JSONResponse(status_code=200 if res.get("ok") else 404, content=res)


@app.post("/api/orders/{order_id}/cancel")
def cancel_order_api(order_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> JSONResponse:
    res = execute_tool(db, user, "cancel_order", {"order_id": order_id})
    return JSONResponse(status_code=200 if res.get("ok") else 400, content=res)


# --- G3 Live Order Tracking (SSE) ---
@app.get("/api/orders/{order_id}/stream")
async def stream_order_status(order_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> StreamingResponse:
    async def event_gen():
        for _ in range(6):
            order = db.get_order(user["id"], order_id)
            if not order:
                yield f"data: {json.dumps({'error': 'not_found'})}\n\n"
                return
            yield f"data: {json.dumps(order)}\n\n"
            if order["status"] in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(2.5)
            db.advance_order_status(user["id"], order_id)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


# --- M3 Remote Streamable HTTP MCP Endpoint (/mcp) ---
@app.post("/mcp")
async def mcp_endpoint(request: Request, user: Dict[str, Any] = Depends(get_current_user)) -> Response:
    content_type = (request.headers.get("content-type") or "").lower()
    if content_type and "application/json" not in content_type:
        return JSONResponse(
            status_code=415,
            content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Content-Type must be application/json."}},
        )
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}},
        )
    headers = {"MCP-Protocol-Version": "2025-03-26"}
    if isinstance(payload, list):
        if not payload:
            return JSONResponse(
                status_code=400,
                content={"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: empty batch."}},
                headers=headers,
            )
        out = [r for r in (handle_jsonrpc(db, user, p) for p in payload) if r is not None]
        return JSONResponse(content=out, headers=headers) if out else Response(status_code=202, headers=headers)
    res = handle_jsonrpc(db, user, payload)
    if res is None:
        return Response(status_code=202, headers=headers)
    return JSONResponse(content=res, headers=headers)


# --- M4 Genie Agent Chat + G1 True SSE Streaming Chat ---
@app.post("/api/chat")
def chat_endpoint(req: ChatRequest, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    out = run_chat_turn(
        db=db,
        user=user,
        message=req.message,
        pending_confirmation_id=req.pending_confirmation_id,
        confirm_high_value=req.confirm_high_value,
        rag_store=rag_store,
    )
    try:
        db.log_agent_turn(user["id"], req.message, out["reply"], out.get("trace", []), out.get("guardrail_triggered"))
    except Exception:
        pass
    return out


@app.post("/api/chat/stream")
async def chat_stream_endpoint(
    req: ChatRequest,
    request: Request,
    user: Dict[str, Any] = Depends(get_current_user),
) -> StreamingResponse:
    """
    Genuine incremental SSE streaming endpoint.
    Event order:
      message_start -> (tool_call -> tool_result)* -> content_delta* -> message_complete
      or error on provider failure / timeout (never emits message_complete on failure/disconnect).
    Streams provider deltas directly without simulated sleep delays or word splitting.
    """
    import threading
    import uuid

    stream_timeout_sec = float(os.environ.get("STREAM_TIMEOUT_SEC", "45.0"))
    turn_id = f"turn_{uuid.uuid4().hex[:12]}"
    loop = asyncio.get_running_loop()
    event_q: asyncio.Queue = asyncio.Queue()
    cancel_event = threading.Event()

    def _safe_put(kind: str, payload: Dict[str, Any]) -> None:
        if not cancel_event.is_set():
            try:
                loop.call_soon_threadsafe(event_q.put_nowait, (kind, payload))
            except RuntimeError:
                pass

    def _on_tool_event(step: Dict[str, Any]) -> None:
        _safe_put("tool_call", step)
        # Emit companion tool_result for deterministic run_genie_turn steps (llm_agent emits its own)
        if "ok" in step:
            _safe_put(
                "tool_result",
                {
                    "tool": step.get("tool"),
                    "ok": bool(step.get("ok", False)),
                    "error": step.get("error"),
                    "guardrail": step.get("guardrail"),
                    "latency_ms": step.get("latency_ms"),
                },
            )

    def _on_content_delta(piece: str) -> None:
        if piece:
            _safe_put("content_delta", {"text": piece})

    async def _run_turn_bg() -> None:
        try:
            out = await asyncio.to_thread(
                run_chat_turn,
                db=db,
                user=user,
                message=req.message,
                pending_confirmation_id=req.pending_confirmation_id,
                confirm_high_value=req.confirm_high_value,
                rag_store=rag_store,
                on_tool_event=_on_tool_event,
                on_content_delta=_on_content_delta,
                cancel_event=cancel_event,
            )
            if cancel_event.is_set():
                return
            await loop.run_in_executor(
                None,
                lambda: db.log_agent_turn(
                    user["id"], req.message, out["reply"], out.get("trace", []), out.get("guardrail_triggered")
                ),
            )
            await event_q.put(("turn_done", out))
        except Exception as exc:
            if not cancel_event.is_set():
                await event_q.put(("turn_error", {"error": str(exc)}))

    async def gen():
        yield f"event: message_start\ndata: {json.dumps({'turn_id': turn_id, 'message': req.message})}\n\n"
        task = asyncio.create_task(_run_turn_bg())
        out: Optional[Dict[str, Any]] = None
        started_at = time.perf_counter()
        emitted_content_deltas = False
        try:
            while True:
                if await request.is_disconnected():
                    cancel_event.set()
                    return
                if (time.perf_counter() - started_at) > stream_timeout_sec:
                    cancel_event.set()
                    yield f"event: error\ndata: {json.dumps({'error': 'STREAM_TIMEOUT', 'message': 'Provider timed out before completing the response.'})}\n\n"
                    return
                try:
                    kind, payload = await asyncio.wait_for(event_q.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                if kind == "tool_call":
                    yield f"event: tool_call\ndata: {json.dumps(payload)}\n\n"
                elif kind == "tool_result":
                    yield f"event: tool_result\ndata: {json.dumps(payload)}\n\n"
                elif kind == "content_delta":
                    emitted_content_deltas = True
                    yield f"event: content_delta\ndata: {json.dumps(payload)}\n\n"
                elif kind == "turn_error":
                    yield f"event: error\ndata: {json.dumps(payload)}\n\n"
                    return
                elif kind == "turn_done":
                    out = payload
                    break

            assert out is not None
            streamed_llm = bool(out.get("streamed_content")) or emitted_content_deltas

            # Secondary genuine incremental streaming via Gemini when configured, no LLM stream ran, and no guardrail fired
            api_key = os.environ.get("GEMINI_API_KEY", "").strip()
            if not streamed_llm and api_key and not out.get("guardrail_triggered"):
                gem_q: asyncio.Queue = asyncio.Queue()

                def _stream_gemini_bg() -> None:
                    try:
                        from google import genai  # type: ignore

                        client = genai.Client(api_key=api_key)
                        prompt = (
                            "Deliver this exact food-ordering assistant reply warmly and concisely, "
                            "preserving EVERY dish name, price (₹), ETA, spice level, and confirmation instruction verbatim: "
                            f"{out['reply']!r}"
                        )
                        stream = client.models.generate_content_stream(model="gemini-2.5-flash", contents=prompt)
                        for chunk in stream:
                            if cancel_event.is_set():
                                break
                            piece = getattr(chunk, "text", None) or ""
                            if piece:
                                loop.call_soon_threadsafe(gem_q.put_nowait, ("chunk", piece))
                        loop.call_soon_threadsafe(gem_q.put_nowait, ("end", ""))
                    except Exception as exc:
                        loop.call_soon_threadsafe(gem_q.put_nowait, ("err", str(exc)))

                gem_task = asyncio.create_task(asyncio.to_thread(_stream_gemini_bg))
                collected: List[str] = []
                try:
                    while True:
                        if await request.is_disconnected():
                            cancel_event.set()
                            return
                        if (time.perf_counter() - started_at) > stream_timeout_sec:
                            cancel_event.set()
                            yield f"event: error\ndata: {json.dumps({'error': 'PROVIDER_TIMEOUT', 'message': 'Streaming provider timed out.'})}\n\n"
                            return
                        try:
                            gk, gv = await asyncio.wait_for(gem_q.get(), timeout=0.5)
                        except asyncio.TimeoutError:
                            continue
                        if gk == "chunk":
                            collected.append(gv)
                            yield f"event: content_delta\ndata: {json.dumps({'text': gv})}\n\n"
                        elif gk == "err":
                            yield f"event: error\ndata: {json.dumps({'error': 'PROVIDER_STREAM_ERROR', 'message': gv})}\n\n"
                            return
                        elif gk == "end":
                            break
                finally:
                    if not gem_task.done():
                        gem_task.cancel()
                        try:
                            await gem_task
                        except (asyncio.CancelledError, Exception):
                            pass
                if collected:
                    out["reply"] = "".join(collected).strip()
                    streamed_llm = True

            # Honest fallback when no streaming LLM provider is active: emit one real chunk immediately (NO word-splitting or sleep)
            if not streamed_llm and out.get("reply"):
                out["streaming_mode"] = "deterministic_single_chunk"
                yield f"event: content_delta\ndata: {json.dumps({'text': out['reply']})}\n\n"
            elif streamed_llm:
                out["streaming_mode"] = "provider_incremental"

            yield f"event: message_complete\ndata: {json.dumps(out)}\n\n"
        finally:
            cancel_event.set()
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/api/orders/{order_id}/events")
def order_events_api(order_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return {"order_id": order_id, "events": db.get_order_events(user["id"], order_id)}


@app.get("/api/agent/logs")
def agent_logs_api(limit: int = Query(default=40, ge=1, le=100), user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return {"logs": db.get_agent_logs(user["id"], limit=limit)}


@app.get("/api/agent/conversations")
def agent_conversations_api(limit: int = Query(default=40, ge=1, le=100), user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return {"messages": db.get_agent_conversations(user["id"], limit=limit)}


# --- Admin Dataset Panel Endpoints (Admin Auth Required) ---
@app.get("/api/admin/stats")
def admin_stats(admin: Dict[str, Any] = Depends(get_current_admin)) -> Dict[str, Any]:
    return {
        "stats": db.get_admin_stats(),
        "flagged_restaurants": db.list_flagged_restaurants(),
        "intents_count": len(db.get_intents()),
    }


def _parse_uploaded_records(filename: str, content: bytes, label: str, max_records: int, required_keys: Tuple[str, ...]) -> List[Dict[str, Any]]:
    if len(content) > _MAX_UPLOAD_BYTES:
        raise ValueError(f"{label} exceeds maximum upload size of {_MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
    text = content.decode("utf-8")
    if filename.lower().endswith(".csv"):
        records = list(csv.DictReader(io.StringIO(text)))
    elif filename.lower().endswith(".json"):
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError(f"{label} JSON file must contain a top-level array.")
        records = data
    else:
        raise ValueError(f"{label} must be a .json or .csv file.")
    if len(records) > max_records:
        raise ValueError(f"{label} exceeds maximum record count ({max_records}).")
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            raise ValueError(f"{label} row {idx} must be an object.")
        missing = [k for k in required_keys if k not in rec or rec[k] in (None, "")]
        if missing:
            raise ValueError(f"{label} row {idx} missing required field(s): {', '.join(missing)}.")
    return records


@app.post("/api/admin/upload")
async def admin_upload_dataset(
    restaurants_file: UploadFile = File(...),
    dishes_file: UploadFile = File(...),
    intents_file: Optional[UploadFile] = File(default=None),
    admin: Dict[str, Any] = Depends(get_current_admin),
) -> Dict[str, Any]:
    try:
        rests = _parse_uploaded_records(
            restaurants_file.filename or "restaurants.json",
            await restaurants_file.read(),
            "restaurants",
            _MAX_RESTAURANTS,
            ("id", "name", "city"),
        )
        dishes = _parse_uploaded_records(
            dishes_file.filename or "dishes.json",
            await dishes_file.read(),
            "dishes",
            _MAX_DISHES,
            ("id", "restaurant_id", "name", "price"),
        )
        intents = (
            _parse_uploaded_records(
                intents_file.filename or "intents.json",
                await intents_file.read(),
                "intents",
                _MAX_INTENTS,
                ("id", "text"),
            )
            if intents_file
            else None
        )
        summary = db.replace_dataset(rests, dishes, intents)
        summary["rag_index"] = _reindex_rag()
        cache.delete_prefix("rest:")
        cache.delete_prefix("menu:")
        return {"ok": True, "summary": summary}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Dataset upload failed: {exc}")


@app.post("/api/admin/run-evals")
def admin_run_evals(admin: Dict[str, Any] = Depends(get_current_admin)) -> Dict[str, Any]:
    from evals.run_evals import run_all_evals
    return run_all_evals(db=db)

# --- RAG & Vector Database Endpoints ---
@app.get("/api/rag/search")
def rag_search_api(
    q: str = Query(..., min_length=1),
    city: Optional[str] = None,
    diet: Optional[str] = None,
    exclude_allergens: Optional[str] = None,
    top_k: int = Query(default=8, ge=1, le=20),
    authorization: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    ex = [x.strip() for x in (exclude_allergens or "").split(",") if x.strip()]
    if authorization and authorization.lower().startswith("bearer "):
        u = db.get_user_by_token(authorization.split(" ", 1)[1].strip())
        if u:
            city = city or u["city"]
            diet = diet or u["diet"]
            ex = list(set(ex + u["allergens"]))
    hits = rag_store.search(query=q, city=city, diet=diet, exclude_allergens=ex, kind="dish", top_k=top_k, db=db)
    source = hits[0].get("vector_source", rag_store.backend) if hits else ("pgvector_hnsw" if db.pgvector_enabled else rag_store.backend)
    return {"query": q, "backend": source, "count": len(hits), "results": hits}


@app.get("/api/admin/rag/stats")
def admin_rag_stats(admin: Dict[str, Any] = Depends(get_current_admin)) -> Dict[str, Any]:
    return {**rag_store.get_stats(), "pgvector_enabled": db.pgvector_enabled}


@app.post("/api/admin/rag/reindex")
def admin_rag_reindex(admin: Dict[str, Any] = Depends(get_current_admin)) -> Dict[str, Any]:
    return {"ok": True, "stats": _reindex_rag()}


@app.post("/api/admin/rag/sync-embeddings")
def admin_rag_sync_embeddings(admin: Dict[str, Any] = Depends(get_current_admin)) -> Dict[str, Any]:
    rows = rag_store.export_dish_embedding_rows()
    count = db.upsert_dish_embeddings(rows)
    return {"ok": True, "embeddings_synced": count, "pgvector_enabled": db.pgvector_enabled}


# --- Phase 2: Voice Input (Groq Whisper large-v3, auto language detection) ---
_MAX_VOICE_BYTES = 5 * 1024 * 1024  # 5 MB safety cap
_MAX_VOICE_SECONDS = 30.5


@app.post("/api/voice/transcribe")
async def voice_transcribe(
    audio: UploadFile = File(...),
    user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    import httpx

    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not groq_key:
        raise HTTPException(
            status_code=503,
            detail="Voice transcription is not configured (GROQ_API_KEY missing in .env).",
        )

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Audio file is empty.")
    if len(audio_bytes) > _MAX_VOICE_BYTES:
        raise HTTPException(status_code=400, detail="Audio clip is too large (max 5 MB / 30 seconds).")

    filename = audio.filename or "recording.webm"
    content_type = audio.content_type or "audio/webm"

    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {groq_key}"},
                files={"file": (filename, audio_bytes, content_type)},
                data={
                    "model": "whisper-large-v3",
                    "response_format": "verbose_json",
                },
            )
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Groq Whisper error (HTTP {resp.status_code}).")
        payload = resp.json()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Voice transcription request failed: {exc}")

    duration = float(payload.get("duration") or 0.0)
    if duration > _MAX_VOICE_SECONDS:
        raise HTTPException(status_code=400, detail=f"Audio clip exceeds 30-second limit ({duration:.1f}s).")

    text = str(payload.get("text") or "").strip()
    detected_language = str(payload.get("language") or "en").strip().lower()
    return {
        "ok": True,
        "text": text,
        "language": detected_language,
        "duration": round(duration, 2),
    }


class VoiceSpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2500)
    language: Optional[str] = Field(default=None, max_length=24)


def _strip_markdown_for_tts(text: str) -> str:
    s = re.sub(r"```.*?```", " ", text, flags=re.S)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"[#*_~>|]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:1200]


def _pick_azure_voice(text: str, hint_lang: Optional[str] = None) -> Tuple[str, str]:
    """Choose female Azure Neural voice from reply script first, then detected language."""
    if re.search(r"[\u0900-\u097F]", text):
        return ("hi-IN", "hi-IN-SwaraNeural")
    if re.search(r"[\u0A00-\u0A7F]", text):
        return ("pa-IN", "pa-IN-VaaniNeural")
    lang = (hint_lang or "en").strip().lower()
    if lang.startswith("hi") or "hindi" in lang:
        return ("hi-IN", "hi-IN-SwaraNeural")
    if lang.startswith("pa") or "punjabi" in lang:
        return ("pa-IN", "pa-IN-VaaniNeural")
    if lang.startswith("es") or "spanish" in lang:
        return ("es-ES", "es-ES-ElviraNeural")
    return ("en-IN", "en-IN-NeerjaNeural")


@app.post("/api/voice/speak")
async def voice_speak(
    req: VoiceSpeakRequest,
    user: Dict[str, Any] = Depends(get_current_user),
):
    """
    4-tier automatic TTS fallback chain:
    1. ElevenLabs (ELEVENLABS_API_KEY)
    2. Cartesia (CARTESIA_API_KEY + CARTESIA_VOICE_ID)
    3. Deepgram Aura (DEEPGRAM_API_KEY)
    4. Free Microsoft Edge neural TTS (edge-tts — no API key)
    5. Returns HTTP 503 so frontend seamlessly falls back to browser speechSynthesis
    """
    import httpx

    clean_text = _strip_markdown_for_tts(req.text)
    if not clean_text:
        raise HTTPException(status_code=400, detail="No speakable text provided.")

    xml_lang, azure_voice_name = _pick_azure_voice(clean_text, req.language)
    errors: List[str] = []

    # --- Tier 1: ElevenLabs ---
    eleven_key = (
        os.environ.get("ELEVENLABS_API_KEY")
        or os.environ.get("elevanlabs_api_key")
        or ""
    ).strip()
    eleven_voice_id = (os.environ.get("ELEVENLABS_VOICE_ID") or "21m00Tcm4TlvDq8ikWAM").strip()
    if eleven_key:
        try:
            async with httpx.AsyncClient(timeout=18.0) as client:
                e_resp = await client.post(
                    f"https://api.elevenlabs.io/v1/text-to-speech/{eleven_voice_id}",
                    headers={
                        "xi-api-key": eleven_key,
                        "Accept": "audio/mpeg",
                        "Content-Type": "application/json",
                    },
                    json={
                        "text": clean_text,
                        "model_id": os.environ.get("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2"),
                    },
                )
            if e_resp.status_code == 200 and e_resp.content:
                return StreamingResponse(
                    iter([e_resp.content]),
                    media_type="audio/mpeg",
                    headers={"X-TTS-Provider": "elevenlabs", "X-Voice-Name": eleven_voice_id},
                )
            errors.append(f"ElevenLabs HTTP {e_resp.status_code}")
        except Exception as exc:
            errors.append(f"ElevenLabs error: {exc}")

    # --- Tier 2: Cartesia ---
    cartesia_key = (
        os.environ.get("CARTESIA_API_KEY")
        or os.environ.get("cartesia_api_key")
        or ""
    ).strip()
    cartesia_voice_id = (
        os.environ.get("CARTESIA_VOICE_ID")
        or "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"
    ).strip()
    if cartesia_key:
        try:
            async with httpx.AsyncClient(timeout=18.0) as client:
                c_resp = await client.post(
                    "https://api.cartesia.ai/tts/bytes",
                    headers={
                        "X-API-Key": cartesia_key,
                        "Cartesia-Version": "2024-06-10",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model_id": os.environ.get("CARTESIA_MODEL_ID", "sonic-2"),
                        "transcript": clean_text,
                        "voice": {"mode": "id", "id": cartesia_voice_id},
                        "output_format": {
                            "container": "mp3",
                            "encoding": "mp3",
                            "sample_rate": 24000,
                        },
                    },
                )
            if c_resp.status_code == 200 and c_resp.content:
                return StreamingResponse(
                    iter([c_resp.content]),
                    media_type="audio/mpeg",
                    headers={"X-TTS-Provider": "cartesia", "X-Voice-Name": cartesia_voice_id},
                )
            errors.append(f"Cartesia HTTP {c_resp.status_code}")
        except Exception as exc:
            errors.append(f"Cartesia error: {exc}")

    # --- Tier 3: Deepgram Aura ---
    deepgram_key = (
        os.environ.get("DEEPGRAM_API_KEY")
        or os.environ.get("deepgram_api_key")
        or ""
    ).strip()
    deepgram_model = (os.environ.get("DEEPGRAM_TTS_MODEL") or "aura-asteria-en").strip()
    if deepgram_key:
        try:
            async with httpx.AsyncClient(timeout=18.0) as client:
                d_resp = await client.post(
                    f"https://api.deepgram.com/v1/speak?model={deepgram_model}",
                    headers={
                        "Authorization": f"Token {deepgram_key}",
                        "Content-Type": "application/json",
                    },
                    json={"text": clean_text},
                )
            if d_resp.status_code == 200 and d_resp.content:
                return StreamingResponse(
                    iter([d_resp.content]),
                    media_type="audio/mpeg",
                    headers={"X-TTS-Provider": "deepgram", "X-Voice-Name": deepgram_model},
                )
            errors.append(f"Deepgram HTTP {d_resp.status_code}")
        except Exception as exc:
            errors.append(f"Deepgram error: {exc}")

    # --- Tier 4: Free Microsoft Edge neural TTS (edge-tts — no API key) ---
    try:
        import edge_tts

        audio_buf = bytearray()
        communicate = edge_tts.Communicate(clean_text, azure_voice_name)
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                audio_buf.extend(chunk["data"])
        if audio_buf:
            return StreamingResponse(
                iter([bytes(audio_buf)]),
                media_type="audio/mpeg",
                headers={"X-TTS-Provider": "edge-tts", "X-Voice-Name": azure_voice_name},
            )
        errors.append("edge-tts returned empty audio")
    except Exception as exc:
        errors.append(f"edge-tts error: {exc}")

    # --- Final fallback: Frontend uses browser speechSynthesis ---
    detail = "No server TTS provider available; falling back to browser speechSynthesis."
    if errors:
        detail = f"{detail} ({'; '.join(errors)})"
    raise HTTPException(status_code=503, detail=detail)


# --- Group Ordering (shared cart code, persisted in Redis / TwiggyCache) ---
import secrets as _secrets

_GROUP_TTL_SECONDS = 24 * 60 * 60  # 24 hours


class GroupItemRequest(BaseModel):
    dish_id: str = Field(min_length=1, max_length=64)
    quantity: int = Field(default=1, ge=1, le=20)


def _get_group_or_404(code: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    norm = (code or "").strip().upper()
    session = cache.get_json(f"group:{norm}")
    if not session:
        raise HTTPException(status_code=404, detail="Group order code not found.")
    owner = db.get_user(session["owner_id"])
    if not owner:
        raise HTTPException(status_code=404, detail="Group order owner no longer exists.")
    return session, owner


@app.post("/api/group")
def create_group_order(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    """Create a shareable group-order code linked to the authenticated user's cart (persisted in Redis/cache)."""
    code = f"GRP-{_secrets.token_hex(3).upper()}"
    while cache.get_json(f"group:{code}") is not None:
        code = f"GRP-{_secrets.token_hex(3).upper()}"
    session = {
        "code": code,
        "owner_id": user["id"],
        "created_at": time.time(),
    }
    cache.set_json(f"group:{code}", session, ttl_seconds=_GROUP_TTL_SECONDS)
    return {"code": code, "owner_id": user["id"], "cart": db.get_cart(user)}


@app.get("/api/group/{code}")
def get_group_order(code: str) -> Dict[str, Any]:
    """Return the shared group order's current cart for participants polling by code."""
    session, owner = _get_group_or_404(code)
    return {
        "code": session["code"],
        "owner_id": session["owner_id"],
        "cart": db.get_cart(owner),
    }


_GROUP_SUBSCRIBERS: Dict[str, List[asyncio.Queue]] = {}


def _publish_group_event(code: str, payload: Dict[str, Any]) -> None:
    """Broadcast a live cart update to all connected SSE subscribers for a group order."""
    queues = _GROUP_SUBSCRIBERS.get(code.upper()) or []
    for q in list(queues):
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            pass


@app.post("/api/group/{code}/items")
def add_group_order_item(code: str, req: GroupItemRequest) -> Dict[str, Any]:
    """Add a dish to the shared group cart using existing add_to_cart guardrails and broadcast live."""
    session, owner = _get_group_or_404(code)
    res = execute_tool(db, owner, "add_to_cart", {"dish_id": req.dish_id, "quantity": req.quantity})
    if not res.get("ok"):
        raise HTTPException(
            status_code=400,
            detail=res.get("message") or res.get("error") or "Could not add item to group cart.",
        )
    payload = {
        "ok": True,
        "code": session["code"],
        "cart": res.get("cart") or db.get_cart(owner),
        "updated_at": time.time(),
    }
    _publish_group_event(session["code"], payload)
    return payload


@app.get("/api/group/{code}/stream")
async def stream_group_order(code: str, request: Request) -> StreamingResponse:
    """Live Server-Sent Events stream for instant multi-user /api/group cart updates (no polling loop)."""
    session, owner = _get_group_or_404(code)
    group_code = session["code"].upper()
    queue: asyncio.Queue = asyncio.Queue(maxsize=32)
    _GROUP_SUBSCRIBERS.setdefault(group_code, []).append(queue)

    async def event_gen():
        try:
            initial = {
                "event": "group_state",
                "code": group_code,
                "cart": db.get_cart(owner),
                "updated_at": time.time(),
            }
            yield f"event: group_state\ndata: {json.dumps(initial)}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    update = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"event: group_update\ndata: {json.dumps(update)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            subs = _GROUP_SUBSCRIBERS.get(group_code)
            if subs and queue in subs:
                subs.remove(queue)
                if not subs:
                    _GROUP_SUBSCRIBERS.pop(group_code, None)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- React/Vite UI Bundle Compatibility Routes & Static Assets ---
from fastapi.staticfiles import StaticFiles
from .compat_api import build_compat_router

app.include_router(
    build_compat_router(
        db=db,
        rag_store=rag_store,
        get_current_user=get_current_user,
        voice_speak_fn=voice_speak,
    )
)

_ASSETS_DIR = ROOT_DIR / "frontend" / "assets"
_IMG_DIR = ROOT_DIR / "frontend" / "img"
if _ASSETS_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(_ASSETS_DIR)), name="frontend_assets")
if _IMG_DIR.exists():
    app.mount("/img", StaticFiles(directory=str(_IMG_DIR)), name="frontend_img")


@app.get("/{full_path:path}")
def serve_spa_fallback(full_path: str) -> Any:
    """Serve frontend/index.html for client-side React/Vite routes (never intercepting /api, /mcp, /assets, or /img)."""
    if full_path.startswith(("api/", "mcp", "assets/", "img/")):
        raise HTTPException(status_code=404, detail="Not found.")
    if FRONTEND_FILE.exists():
        return FileResponse(str(FRONTEND_FILE))
    raise HTTPException(status_code=404, detail="Frontend not found.")
