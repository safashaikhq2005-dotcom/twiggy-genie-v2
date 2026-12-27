"""
Compatibility translator router (`backend/compat_api.py`) for the Twiggy React/Vite UI bundle.

Maps all frontend UI routes directly to the existing Twiggy Genie backend:
- Same SQLite/PostgreSQL database (`db`)
- Same 13 MCP tools (`execute_tool`) and guardrails
- Same RAG store (`rag_store`) and LLM/deterministic streaming (`run_chat_turn`)
- Same voice STT (`GROQ_API_KEY`) and 3-tier TTS chain (`voice_speak`)
- Zero duplicate business logic; zero removed features.

Note: `/api/group`, `/api/group/{code}`, and `/api/group/{code}/items` live directly in `backend/main.py`.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, UploadFile, File
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .llm_agent import run_chat_turn
from .mcp_server import execute_tool


class _CartAddBody(BaseModel):
    dish_id: str = Field(min_length=1, max_length=64)
    quantity: int = Field(default=1, ge=1, le=20)
    set_exact: bool = False


class _CartPatchBody(BaseModel):
    quantity: int = Field(ge=0, le=20)


class _OrderPlaceBody(BaseModel):
    confirmation_id: str = Field(min_length=1)
    reconfirmed: bool = False
    confirm_high_value: bool = False


class _GenieChatBody(BaseModel):
    message: str = Field(min_length=1)


class _VoiceTtsBody(BaseModel):
    text: str = Field(min_length=1, max_length=2500)
    provider: Optional[str] = None
    language: Optional[str] = None


def build_compat_router(
    db: Any,
    rag_store: Any,
    get_current_user: Callable[..., Dict[str, Any]],
    voice_speak_fn: Callable[..., Any],
) -> APIRouter:
    router = APIRouter()

    # Keep per-user latest pending confirmation ID so /api/genie/chat works seamlessly
    _pending_lock = threading.Lock()
    _pending_confirmations: Dict[str, Optional[str]] = {}

    # --- 1. Profile & MCP Token ---
    @router.get("/api/me")
    def compat_me(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
        return user

    @router.post("/api/me/mcp-token")
    def compat_mcp_token(
        authorization: Optional[str] = Header(default=None),
        user: Dict[str, Any] = Depends(get_current_user),
    ) -> Dict[str, Any]:
        token = ""
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization.split(" ", 1)[1].strip()
        if not token:
            _, token = db.create_eval_token(
                diet=user.get("diet", "veg"),
                allergens=user.get("allergens", []),
                city=user.get("city", "Pune"),
                budget=int(user.get("default_budget", 500)),
            )
        return {"token": token}

    # --- 2. Metadata, Suggestions & Usual ---
    @router.get("/api/meta")
    def compat_meta() -> Dict[str, Any]:
        stats = db.get_admin_stats()
        return {
            "cities": ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"],
            "diets": ["veg", "egg", "nonveg", "jain"],
            "allergens": ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"],
            "cuisines": ["North Indian", "South Indian", "Biryani", "Chinese", "Seafood", "Street Food", "Desserts", "Healthy"],
            "voice_providers": ["sarvam", "azure", "edge", "browser"],
            "stats": stats,
        }

    @router.get("/api/suggestions")
    def compat_suggestions(user: Dict[str, Any] = Depends(get_current_user)) -> List[str]:
        city = user.get("city") or "Pune"
        diet = user.get("diet") or "veg"
        return [
            f"Something spicy {diet} under ₹350 in {city}",
            "Fast delivery under 30 minutes",
            "Order my usual",
            "Show what's in my cart",
        ]

    @router.get("/api/usual")
    def compat_usual(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
        res = execute_tool(db, user, "get_frequent_items", {"limit": 5})
        return {"usual": res.get("items") or []}

    # --- 3. Restaurants & Menus ---
    @router.get("/api/restaurants")
    def compat_restaurants(
        city: Optional[str] = None,
        cuisine: Optional[str] = None,
        q: Optional[str] = None,
        user: Dict[str, Any] = Depends(get_current_user),
    ) -> List[Dict[str, Any]]:
        args: Dict[str, Any] = {"city": city or user.get("city"), "limit": 120}
        if cuisine:
            args["cuisine"] = cuisine
        if q:
            args["query"] = q
        res = execute_tool(db, user, "search_restaurants", args)
        return list(res.get("restaurants") or [])

    @router.get("/api/restaurants/{restaurant_id}/menu")
    def compat_restaurant_menu(
        restaurant_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ) -> Dict[str, Any]:
        res = execute_tool(
            db,
            user,
            "get_menu",
            {
                "restaurant_id": restaurant_id,
                "jain_only": user.get("diet") == "jain",
                "exclude_allergens": user.get("allergens") or [],
            },
        )
        if not res.get("ok"):
            raise HTTPException(status_code=404, detail=res.get("message") or res.get("error") or "Restaurant not found.")
        return res

    # --- 4. Cart ---
    @router.get("/api/cart")
    def compat_get_cart(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
        return db.get_cart(user)

    @router.post("/api/cart/items")
    def compat_add_cart_item(
        req: _CartAddBody,
        user: Dict[str, Any] = Depends(get_current_user),
    ) -> Dict[str, Any]:
        res = execute_tool(
            db,
            user,
            "add_to_cart",
            {"dish_id": req.dish_id, "quantity": req.quantity, "set_exact": req.set_exact},
        )
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("message") or res.get("error") or "Could not add item.")
        return res.get("cart") or db.get_cart(user)

    @router.patch("/api/cart/items/{dish_id}")
    def compat_patch_cart_item(
        dish_id: str,
        req: _CartPatchBody,
        user: Dict[str, Any] = Depends(get_current_user),
    ) -> Dict[str, Any]:
        if req.quantity <= 0:
            res = execute_tool(db, user, "remove_from_cart", {"dish_id": dish_id})
        else:
            res = execute_tool(db, user, "add_to_cart", {"dish_id": dish_id, "quantity": req.quantity, "set_exact": True})
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("message") or res.get("error") or "Could not update cart.")
        return res.get("cart") or db.get_cart(user)

    # --- 5. Orders, Preview, Cancel & Live SSE Stream ---
    @router.get("/api/orders")
    def compat_list_orders(user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
        return list(db.list_orders(user["id"]))

    @router.post("/api/orders/preview")
    def compat_preview_order(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
        res = execute_tool(db, user, "preview_order", {})
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("message") or res.get("error") or "Cannot preview order.")
        with _pending_lock:
            _pending_confirmations[user["id"]] = res.get("confirmation_id")
        return res

    @router.post("/api/orders")
    def compat_place_order(
        req: _OrderPlaceBody,
        user: Dict[str, Any] = Depends(get_current_user),
    ) -> Dict[str, Any]:
        res = execute_tool(
            db,
            user,
            "place_order",
            {
                "confirmation_id": req.confirmation_id,
                "confirm_high_value": bool(req.reconfirmed or req.confirm_high_value),
            },
        )
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("message") or res.get("error") or "Could not place order.")
        with _pending_lock:
            _pending_confirmations.pop(user["id"], None)
        return res.get("order") or res

    @router.get("/api/orders/{order_id}")
    def compat_get_order(order_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
        res = execute_tool(db, user, "track_order", {"order_id": order_id, "advance_simulation": False})
        if not res.get("ok"):
            raise HTTPException(status_code=404, detail=res.get("message") or "Order not found.")
        return res.get("order") or res

    @router.post("/api/orders/{order_id}/cancel")
    def compat_cancel_order(order_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
        res = execute_tool(db, user, "cancel_order", {"order_id": order_id})
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("message") or res.get("error") or "Cannot cancel order.")
        return res

    @router.get("/api/orders/{order_id}/stream")
    async def compat_order_stream(
        order_id: str,
        request: Request,
        token: Optional[str] = Query(default=None),
    ) -> StreamingResponse:
        if not token:
            raise HTTPException(status_code=401, detail="Missing token.")
        u = db.get_user_by_token(token)
        if not u:
            raise HTTPException(status_code=401, detail="Invalid or expired token.")

        async def _gen():
            for _ in range(30):
                if await request.is_disconnected():
                    return
                res = execute_tool(db, u, "track_order", {"order_id": order_id, "advance_simulation": False})
                if res.get("ok"):
                    payload = res.get("order") or res
                    yield f"event: status\ndata: {json.dumps(payload)}\n\n"
                    if str(payload.get("status", "")).lower() in ("delivered", "cancelled"):
                        return
                await asyncio.sleep(2.5)

        return StreamingResponse(_gen(), media_type="text/event-stream")

    # --- 6. Genie Thread & Incremental SSE Chat ---
    @router.get("/api/genie/thread")
    def compat_genie_thread(
        limit: int = Query(default=40, ge=1, le=100),
        user: Dict[str, Any] = Depends(get_current_user),
    ) -> Dict[str, Any]:
        rows = db.get_agent_conversations(user["id"], limit=limit)
        messages = [
            {"role": r.get("role", "assistant"), "content": r.get("message", "")}
            for r in rows
        ]
        return {"messages": messages}

    @router.post("/api/genie/chat")
    async def compat_genie_chat(
        req: _GenieChatBody,
        request: Request,
        user: Dict[str, Any] = Depends(get_current_user),
    ) -> StreamingResponse:
        stream_timeout_sec = float(os.environ.get("STREAM_TIMEOUT_SEC", "45.0"))
        loop = asyncio.get_running_loop()
        event_q: asyncio.Queue = asyncio.Queue()
        cancel_event = threading.Event()
        with _pending_lock:
            pending_cfm = _pending_confirmations.get(user["id"])

        def _put(kind: str, payload: Dict[str, Any]) -> None:
            if not cancel_event.is_set():
                try:
                    loop.call_soon_threadsafe(event_q.put_nowait, (kind, payload))
                except RuntimeError:
                    pass

        def _on_tool_event(step: Dict[str, Any]) -> None:
            tc_id = f"tc_{uuid.uuid4().hex[:8]}"
            _put("tool_call", {"id": tc_id, "name": step.get("tool"), "args": step.get("args") or {}})
            _put(
                "tool_result",
                {
                    "id": tc_id,
                    "ok": bool(step.get("ok", False)),
                    "summary": step.get("error") or ("ok" if step.get("ok") else "failed"),
                    "ms": step.get("latency_ms"),
                },
            )

        def _on_delta(piece: str) -> None:
            if piece:
                _put("delta", {"text": piece})

        async def _run_bg() -> None:
            try:
                out = await asyncio.to_thread(
                    run_chat_turn,
                    db=db,
                    user=user,
                    message=req.message,
                    pending_confirmation_id=pending_cfm,
                    confirm_high_value=False,
                    rag_store=rag_store,
                    on_tool_event=_on_tool_event,
                    on_content_delta=_on_delta,
                    cancel_event=cancel_event,
                )
                if cancel_event.is_set():
                    return
                with _pending_lock:
                    _pending_confirmations[user["id"]] = out.get("confirmation_id")
                await loop.run_in_executor(
                    None,
                    lambda: db.log_agent_turn(
                        user["id"], req.message, out["reply"], out.get("trace", []), out.get("guardrail_triggered")
                    ),
                )
                await event_q.put(("turn_done", out))
            except Exception as exc:
                if not cancel_event.is_set():
                    await event_q.put(("turn_error", {"message": str(exc)}))

        async def _gen():
            yield f"event: status\ndata: {json.dumps({'message': 'Thinking...'})}\n\n"
            task = asyncio.create_task(_run_bg())
            started = time.perf_counter()
            emitted_delta = False
            try:
                while True:
                    if await request.is_disconnected():
                        cancel_event.set()
                        return
                    if (time.perf_counter() - started) > stream_timeout_sec:
                        cancel_event.set()
                        yield f"event: error\ndata: {json.dumps({'message': 'Provider timed out.'})}\n\n"
                        return
                    try:
                        kind, payload = await asyncio.wait_for(event_q.get(), timeout=0.5)
                    except asyncio.TimeoutError:
                        continue
                    if kind == "tool_call":
                        yield f"event: tool_call\ndata: {json.dumps(payload)}\n\n"
                    elif kind == "tool_result":
                        yield f"event: tool_result\ndata: {json.dumps(payload)}\n\n"
                    elif kind == "delta":
                        emitted_delta = True
                        yield f"event: delta\ndata: {json.dumps(payload)}\n\n"
                    elif kind == "turn_error":
                        yield f"event: error\ndata: {json.dumps(payload)}\n\n"
                        return
                    elif kind == "turn_done":
                        out = payload
                        if out.get("cart") is not None:
                            yield f"event: cart\ndata: {json.dumps({'cart': out['cart']})}\n\n"
                        if out.get("order") is not None:
                            yield f"event: order\ndata: {json.dumps({'order': out['order']})}\n\n"
                        if not emitted_delta and not out.get("streamed_content") and out.get("reply"):
                            yield f"event: delta\ndata: {json.dumps({'text': out['reply']})}\n\n"
                        yield f"event: done\ndata: {json.dumps({'text': out.get('reply', ''), 'metrics': {'latency_ms': out.get('latency_ms'), 'tool_calls': len(out.get('trace') or [])}})}\n\n"
                        return
            finally:
                cancel_event.set()
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass

        return StreamingResponse(_gen(), media_type="text/event-stream")

    # --- 7. Voice STT & TTS Aliases ---
    @router.post("/api/voice/stt")
    async def compat_voice_stt(
        request: Request,
        user: Dict[str, Any] = Depends(get_current_user),
    ) -> Dict[str, Any]:
        import httpx

        groq_key = os.environ.get("GROQ_API_KEY", "").strip()
        if not groq_key:
            raise HTTPException(status_code=503, detail="Voice transcription is not configured (GROQ_API_KEY missing).")
        audio_bytes = await request.body()
        if not audio_bytes:
            raise HTTPException(status_code=400, detail="Audio body is empty.")
        content_type = request.headers.get("content-type", "audio/webm").split(";")[0].strip() or "audio/webm"
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {groq_key}"},
                files={"file": ("recording.webm", audio_bytes, content_type)},
                data={"model": "whisper-large-v3", "response_format": "verbose_json"},
            )
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Groq Whisper error (HTTP {resp.status_code}).")
        payload = resp.json()
        return {"text": str(payload.get("text") or "").strip(), "language": str(payload.get("language") or "en")}

    @router.post("/api/voice/tts")
    async def compat_voice_tts(
        req: _VoiceTtsBody,
        user: Dict[str, Any] = Depends(get_current_user),
    ) -> Any:
        from .main import VoiceSpeakRequest
        return await voice_speak_fn(VoiceSpeakRequest(text=req.text, language=req.language), user=user)

    return router
