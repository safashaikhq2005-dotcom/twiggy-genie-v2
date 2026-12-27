"""
Twiggy Genie – Commerce API + MCP server + Genie agent chat.
"""
from __future__ import annotations
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from .database import engine, Base, get_db, SessionLocal
from .models import User
from .auth import get_current_user
from .routes import auth as auth_routes
from .routes import commerce as commerce_routes
from .schemas import ChatRequest
from .agent.genie import run_agent
from .services.order_simulator import advance_orders_loop
from .mcp_server import mcp, _current_token

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("twiggy")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Ensure tables exist
    Base.metadata.create_all(bind=engine)
    # Start order simulator
    task = asyncio.create_task(advance_orders_loop(12.0))
    logger.info("Twiggy Genie started")
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(
    title="Twiggy Genie",
    description="Order food from any AI assistant over MCP",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_routes.router)
app.include_router(commerce_routes.router)


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "twiggy-genie"}


@app.post("/api/chat")
def chat(
    body: ChatRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    history = [{"role": m.role, "content": m.content} for m in (body.history or [])]
    result = run_agent(db, user, body.message, history)
    return result


# ── MCP endpoint ──────────────────────────────────────
# We mount a thin ASGI wrapper that extracts the Bearer token
# into a contextvar so tools can authenticate the user.

from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.responses import Response


class TokenMiddleware:
    """Extract Authorization bearer and stash in contextvar for MCP tools."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        token = None
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            auth = headers.get(b"authorization", b"").decode()
            if auth.lower().startswith("bearer "):
                token = auth[7:].strip()
        token_token = _current_token.set(token)
        try:
            await self.app(scope, receive, send)
        finally:
            _current_token.reset(token_token)


# Build MCP ASGI app (streamable HTTP)
try:
    mcp_app = mcp.streamable_http_app()
    app.mount("/mcp", TokenMiddleware(mcp_app))
    logger.info("MCP server mounted at /mcp")
except Exception as e:
    logger.warning("Could not mount streamable MCP app: %s – trying sse", e)
    try:
        mcp_app = mcp.sse_app()
        app.mount("/mcp", TokenMiddleware(mcp_app))
    except Exception as e2:
        logger.error("MCP mount failed: %s", e2)


# Serve frontend (static SPA)
FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"


@app.get("/")
async def root():
    index = FRONTEND_DIR / "index.html"
    if index.exists():
        return FileResponse(index)
    return {"service": "twiggy-genie", "docs": "/docs", "mcp": "/mcp"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), reload=True)
