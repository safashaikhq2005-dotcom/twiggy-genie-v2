"""
Twiggy MCP Server – Streamable HTTP / SSE, per-user bearer auth via contextvar.
"""
# from __future__ import annotations
import json
import logging
import contextvars
from typing import Optional, Any

from mcp.server.fastmcp import FastMCP

from .database import SessionLocal
from .auth import decode_token
from .models import User
from .services import commerce as svc

logger = logging.getLogger(__name__)

_current_token: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "twiggy_token", default=None
)


def _user_from_token(token: Optional[str]) -> Optional[User]:
    if not token:
        return None
    user_id = decode_token(token)
    if not user_id:
        return None
    db = SessionLocal()
    try:
        return db.query(User).filter(User.id == user_id).first()
    finally:
        db.close()


def _require_user() -> User:
    token = _current_token.get()
    user = _user_from_token(token)
    if not user:
        raise ValueError("Not authenticated – send Authorization: Bearer <token>")
    return user


def _run(fn, *args, **kwargs):
    db = SessionLocal()
    try:
        return fn(db, *args, **kwargs)
    finally:
        db.close()


mcp = FastMCP(
    "Twiggy Genie",
    instructions=(
        "Twiggy food-delivery MCP server. Search restaurants, browse menus, "
        "manage cart, preview and place orders. Always call preview_order and "
        "obtain a confirmation_id before place_order. Diet and allergen "
        "guardrails are enforced in code."
    ),
)


@mcp.tool(name="search_restaurants")
def search_restaurants(
    city: str = "",
    cuisine: str = "",
    veg_only: bool = False,
    max_price_band: int = 0,
    min_rating: float = 0.0,
    max_eta_minutes: int = 0,
    query: str = "",
    limit: int = 10,
) -> str:
    """Search restaurants with optional filters: city, cuisine, veg_only, max_price_band (1-4), min_rating, max_eta_minutes, free-text query."""
    user = _require_user()

    def _do(db):
        return svc.search_restaurants(
            db, user,
            city=city or None,
            cuisine=cuisine or None,
            veg_only=veg_only or None,
            max_price_band=max_price_band or None,
            min_rating=min_rating or None,
            max_eta_minutes=max_eta_minutes or None,
            query=query or None,
            limit=limit,
        )

    return json.dumps(_run(_do), default=str)


@mcp.tool(name="get_menu")
def get_menu(restaurant_id: str) -> str:
    """Get the menu for a restaurant. Dishes violating the user's diet or allergens are filtered out."""
    user = _require_user()

    def _do(db):
        return svc.get_menu(db, restaurant_id, user)

    return json.dumps(_run(_do), default=str)


@mcp.tool(name="add_to_cart")
def add_to_cart(dish_id: str, qty: int = 1) -> str:
    """Add a dish to the user's cart. Rejects diet/allergen violations in code."""
    user = _require_user()

    def _do(db):
        return svc.add_to_cart(db, user, dish_id, qty)

    return json.dumps(_run(_do), default=str)


@mcp.tool(name="view_cart")
def view_cart() -> str:
    """View the current cart contents and total."""
    user = _require_user()

    def _do(db):
        return svc.view_cart(db, user)

    return json.dumps(_run(_do), default=str)


@mcp.tool(name="clear_cart")
def clear_cart() -> str:
    """Clear all items from the cart."""
    user = _require_user()

    def _do(db):
        return svc.clear_cart(db, user)

    return json.dumps(_run(_do), default=str)


@mcp.tool(name="preview_order")
def preview_order() -> str:
    """Preview the current cart. Returns a confirmation_id required by place_order. Expires in 5 minutes."""
    user = _require_user()

    def _do(db):
        return svc.preview_order(db, user)

    return json.dumps(_run(_do), default=str)


@mcp.tool(name="place_order")
def place_order(confirmation_id: str) -> str:
    """Place the order using a valid, unexpired confirmation_id from preview_order."""
    user = _require_user()

    def _do(db):
        return svc.place_order(db, user, confirmation_id)

    return json.dumps(_run(_do), default=str)


@mcp.tool(name="track_order")
def track_order(order_id: str) -> str:
    """Track an order by order_id. Returns status and history."""
    user = _require_user()

    def _do(db):
        return svc.track_order(db, user, order_id)

    return json.dumps(_run(_do), default=str)


@mcp.tool(name="cancel_order")
def cancel_order(order_id: str) -> str:
    """Cancel an order if it has not yet gone out for delivery."""
    user = _require_user()

    def _do(db):
        return svc.cancel_order(db, user, order_id)

    return json.dumps(_run(_do), default=str)
