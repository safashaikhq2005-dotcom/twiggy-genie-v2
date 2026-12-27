"""
Typed MCP Server (M3) exposing Twiggy Commerce tools over Streamable HTTP (/mcp).

Includes:
- BOTH typed `inputSchema` AND `outputSchema` on all 8 tools
- Strict Pydantic v2 argument validation before every tool execution
- Single-restaurant-per-cart enforcement
- Quantity & total cart size limits
- JSON-RPC 2.0 request validation (-32600 / -32602) & protocol version negotiation
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Literal, Optional, Type

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .database import TwiggyDB
from .guardrails import (
    HIGH_VALUE_THRESHOLD_INR,
    check_allergen_safe,
    check_diet_allowed,
    check_restaurant_open,
    compute_cart_hash,
    new_confirmation_id,
)

MCP_PROTOCOL_VERSION = "2025-03-26"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

MAX_ITEM_QUANTITY = 20
MAX_CART_TOTAL_ITEMS = 50


# --- Strict Pydantic Argument Models (extra="forbid") ---
class SearchRestaurantsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    city: Optional[str] = None
    cuisine: Optional[str] = None
    diet: Optional[Literal["veg", "jain", "egg", "eggetarian", "nonveg"]] = None
    query: Optional[str] = None
    min_rating: Optional[float] = Field(default=None, ge=1, le=5)
    max_price: Optional[int] = Field(default=None, ge=1)
    max_price_band: Optional[int] = Field(default=None, ge=1, le=4)
    max_eta: Optional[int] = Field(default=None, ge=1)
    veg_only: bool = False
    only_open: bool = True
    limit: int = Field(default=10, ge=1, le=50)


class GetMenuArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    restaurant_id: str = Field(min_length=1)
    veg_type: Optional[Literal["veg", "egg", "nonveg"]] = None
    jain_only: bool = False
    max_price: Optional[int] = Field(default=None, ge=1)
    min_spice: Optional[int] = Field(default=None, ge=1, le=5)
    max_spice: Optional[int] = Field(default=None, ge=1, le=5)
    exclude_allergens: Optional[List[str]] = None


class AddToCartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dish_id: str = Field(min_length=1)
    quantity: int = Field(default=1, ge=1, le=MAX_ITEM_QUANTITY)
    set_exact: bool = False


class EmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlaceOrderArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_id: str = Field(min_length=1)
    confirm_high_value: bool = False


class TrackOrderArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str = Field(min_length=1)
    advance_simulation: bool = False


class CancelOrderArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str = Field(min_length=1)


class RemoveFromCartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dish_id: Optional[str] = None
    dish_name: Optional[str] = None
    quantity: Optional[int] = Field(default=None, ge=1, le=MAX_ITEM_QUANTITY)


class ClearCartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: bool = False


class UpdateProfileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    city: Optional[str] = Field(default=None, min_length=2, max_length=60)
    address: Optional[str] = Field(default=None, min_length=5, max_length=240)
    diet: Optional[Literal["veg", "jain", "egg", "eggetarian", "nonveg"]] = None
    allergens: Optional[List[str]] = None
    default_budget: Optional[int] = Field(default=None, ge=50, le=50000)
    confirmed: bool = False


class GetOrderHistoryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=5, ge=1, le=25)
    offset: int = Field(default=0, ge=0)


class GetFrequentItemsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=5, ge=1, le=10)


TOOL_ARG_MODELS: Dict[str, Type[BaseModel]] = {
    "search_restaurants": SearchRestaurantsArgs,
    "get_menu": GetMenuArgs,
    "add_to_cart": AddToCartArgs,
    "remove_from_cart": RemoveFromCartArgs,
    "clear_cart": ClearCartArgs,
    "view_cart": EmptyArgs,
    "preview_order": EmptyArgs,
    "place_order": PlaceOrderArgs,
    "track_order": TrackOrderArgs,
    "cancel_order": CancelOrderArgs,
    "update_profile": UpdateProfileArgs,
    "get_order_history": GetOrderHistoryArgs,
    "get_frequent_items": GetFrequentItemsArgs,
}

BASE_OUTPUT_PROPS = {
    "ok": {"type": "boolean"},
    "error": {"type": "string"},
    "guardrail": {"type": "string"},
    "message": {"type": "string"},
}

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "search_restaurants",
        "description": "Search Twiggy restaurants in 6 Indian cities with filters for cuisine, rating, price band, ETA, veg availability, and open status. Descriptions are sanitized against prompt injections.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "City name (Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune). Defaults to user profile city."},
                "cuisine": {"type": "string", "description": "Cuisine filter."},
                "diet": {"type": "string", "enum": ["veg", "jain", "egg", "eggetarian", "nonveg"], "description": "Optional diet filter (veg/jain enables veg_only)."},
                "query": {"type": "string", "description": "Keyword search across restaurant name and cuisine."},
                "min_rating": {"type": "number", "minimum": 1, "maximum": 5},
                "max_price": {"type": "integer", "minimum": 1, "description": "Maximum typical dish price in INR (maps to price band)."},
                "max_price_band": {"type": "integer", "minimum": 1, "maximum": 4},
                "max_eta": {"type": "integer", "minimum": 1, "description": "Maximum estimated delivery ETA in minutes."},
                "veg_only": {"type": "boolean", "default": False},
                "only_open": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50},
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                **BASE_OUTPUT_PROPS,
                "city": {"type": "string"},
                "count": {"type": "integer"},
                "restaurants": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "get_menu",
        "description": "Get the menu for a restaurant (e.g., R001) with optional dietary, price, spice, and allergen filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "restaurant_id": {"type": "string", "description": "Restaurant ID such as R001."},
                "veg_type": {"type": "string", "enum": ["veg", "egg", "nonveg"]},
                "jain_only": {"type": "boolean", "default": False},
                "max_price": {"type": "integer", "minimum": 1},
                "min_spice": {"type": "integer", "minimum": 1, "maximum": 5},
                "max_spice": {"type": "integer", "minimum": 1, "maximum": 5},
                "exclude_allergens": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["restaurant_id"],
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                **BASE_OUTPUT_PROPS,
                "restaurant": {"type": "object"},
                "dishes": {"type": "array", "items": {"type": "object"}},
                "count": {"type": "integer"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "add_to_cart",
        "description": f"Add a dish (e.g., D0001) to the authenticated user's cart. Strictly enforces diet, allergen, closed-restaurant, single-restaurant-per-cart, and quantity limits (max {MAX_ITEM_QUANTITY}/item, {MAX_CART_TOTAL_ITEMS}/cart).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dish_id": {"type": "string", "description": "Dish ID such as D0001."},
                "quantity": {"type": "integer", "minimum": 1, "maximum": MAX_ITEM_QUANTITY, "default": 1},
                "set_exact": {"type": "boolean", "default": False, "description": "If true, sets exact quantity instead of incrementing."},
            },
            "required": ["dish_id"],
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                **BASE_OUTPUT_PROPS,
                "added": {"type": "object"},
                "allergens_hit": {"type": "array", "items": {"type": "string"}},
                "cart": {"type": "object"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "view_cart",
        "description": "View the authenticated user's current cart with item totals, delivery fee, ETA, and high-value flag.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "outputSchema": {
            "type": "object",
            "properties": {**BASE_OUTPUT_PROPS, "cart": {"type": "object"}},
            "required": ["ok"],
        },
    },
    {
        "name": "preview_order",
        "description": "Preview the user's cart and mint a server-side expiring confirmation_id bound to the exact cart hash. Required before place_order can succeed.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "outputSchema": {
            "type": "object",
            "properties": {
                **BASE_OUTPUT_PROPS,
                "confirmation_id": {"type": "string"},
                "expires_at": {"type": "number"},
                "requires_high_value_reconfirm": {"type": "boolean"},
                "high_value_threshold": {"type": "integer"},
                "preview": {"type": "object"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "place_order",
        "description": "Place an order using a valid, unexpired confirmation_id from preview_order. Orders over ₹2,000 require confirm_high_value=true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "confirmation_id": {"type": "string", "description": "Confirmation ID returned by preview_order."},
                "confirm_high_value": {"type": "boolean", "default": False, "description": "Explicitly required when total > ₹2,000."},
            },
            "required": ["confirmation_id"],
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                **BASE_OUTPUT_PROPS,
                "order": {"type": "object"},
                "total": {"type": "integer"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "track_order",
        "description": "Track an existing order belonging to the authenticated user.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string", "description": "Order ID such as ORD-XXXXXXXX."},
                "advance_simulation": {"type": "boolean", "default": False, "description": "Optional: advance simulator by 1 step for testing."},
            },
            "required": ["order_id"],
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {**BASE_OUTPUT_PROPS, "order": {"type": "object"}},
            "required": ["ok"],
        },
    },
    {
        "name": "cancel_order",
        "description": "Cancel an order belonging to the authenticated user if it is not yet out for delivery.",
        "inputSchema": {
            "type": "object",
            "properties": {"order_id": {"type": "string", "description": "Order ID to cancel."}},
            "required": ["order_id"],
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {**BASE_OUTPUT_PROPS, "order": {"type": "object"}},
            "required": ["ok"],
        },
    },
    {
        "name": "remove_from_cart",
        "description": "Remove a single dish (or a specified quantity of it) from the authenticated user's cart by dish_id or dish_name. Returns AMBIGUOUS_ITEM if multiple cart items match.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dish_id": {"type": "string", "description": "Exact dish ID in the cart."},
                "dish_name": {"type": "string", "description": "Dish name or substring to match inside the cart."},
                "quantity": {"type": "integer", "minimum": 1, "maximum": MAX_ITEM_QUANTITY, "description": "Optional quantity to remove; omit to remove the entire line."},
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                **BASE_OUTPUT_PROPS,
                "removed": {"type": "object"},
                "matches": {"type": "array", "items": {"type": "object"}},
                "cart": {"type": "object"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "clear_cart",
        "description": "Clear all items from the authenticated user's cart. Requires confirmed=true after asking the user to confirm.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "confirmed": {"type": "boolean", "default": False, "description": "Must be true only after the user explicitly confirms clearing the entire cart."},
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                **BASE_OUTPUT_PROPS,
                "cleared_count": {"type": "integer"},
                "cart": {"type": "object"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "update_profile",
        "description": "Update the authenticated user's city, delivery address, diet preference, allergens, or default budget. Only specified fields are changed. Requires confirmed=true after user confirms important changes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "New city (e.g., Pune, Bengaluru, Mumbai, Delhi, Hyderabad, Chennai)."},
                "address": {"type": "string", "description": "New delivery address (min 5 chars)."},
                "diet": {"type": "string", "enum": ["veg", "jain", "egg", "eggetarian", "nonveg"]},
                "allergens": {"type": "array", "items": {"type": "string"}, "description": "Full updated list of allergens (e.g., ['peanut'])."},
                "default_budget": {"type": "integer", "minimum": 50, "maximum": 50000},
                "confirmed": {"type": "boolean", "default": False, "description": "Must be true after the user confirms saving the proposed changes."},
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                **BASE_OUTPUT_PROPS,
                "proposed_changes": {"type": "object"},
                "profile": {"type": "object"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "get_order_history",
        "description": "Retrieve paginated past orders belonging strictly to the authenticated user (order ID, date, items, quantities, total, status).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 5, "minimum": 1, "maximum": 25},
                "offset": {"type": "integer", "default": 0, "minimum": 0},
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                **BASE_OUTPUT_PROPS,
                "orders": {"type": "array", "items": {"type": "object"}},
                "total_count": {"type": "integer"},
                "limit": {"type": "integer"},
                "offset": {"type": "integer"},
                "has_more": {"type": "boolean"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "get_frequent_items",
        "description": "Identify the authenticated user's frequently ordered dishes from non-cancelled past orders, checking live prices, open status, and current diet/allergen safety.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 5, "minimum": 1, "maximum": 10},
            },
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                **BASE_OUTPUT_PROPS,
                "items": {"type": "array", "items": {"type": "object"}},
                "count": {"type": "integer"},
            },
            "required": ["ok"],
        },
    },
]


def _validate_tool_args(name: str, arguments: Any) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    model = TOOL_ARG_MODELS.get(name)
    if not model:
        return None, {"ok": False, "error": "UNKNOWN_TOOL", "message": f"Unknown tool '{name}'."}
    if arguments is None:
        raw: Dict[str, Any] = {}
    elif isinstance(arguments, dict):
        raw = arguments
    else:
        return None, {"ok": False, "error": "INVALID_ARGUMENTS", "message": "Tool arguments must be a JSON object."}
    try:
        validated = model.model_validate(raw)
        return validated.model_dump(), None
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(x) for x in first.get("loc", [])) or "arguments"
        msg = f"Invalid argument '{loc}': {first.get('msg', 'validation failed')}."
        return None, {"ok": False, "error": "INVALID_ARGUMENTS", "guardrail": "schema_validation", "message": msg}


def execute_tool(db: TwiggyDB, user: Dict[str, Any], name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Execute one MCP tool under strict schema validation, per-user auth & code-level guardrails."""
    args, err = _validate_tool_args(name, arguments)
    if err is not None:
        return err
    assert args is not None

    if name == "search_restaurants":
        req_diet = (args.get("diet") or "").strip().lower()
        max_price_band = args.get("max_price_band")
        if max_price_band is None and args.get("max_price") is not None:
            mp = int(args["max_price"])
            max_price_band = 1 if mp <= 250 else (2 if mp <= 400 else (3 if mp <= 600 else 4))
        veg_only = (
            bool(args.get("veg_only", False))
            or req_diet in ("veg", "jain")
            or user["diet"] in ("veg", "jain")
        )
        results = db.search_restaurants(
            user=user,
            city=args.get("city") or user["city"],
            cuisine=args.get("cuisine"),
            query=args.get("query"),
            min_rating=args.get("min_rating"),
            max_price_band=max_price_band,
            max_eta=args.get("max_eta"),
            veg_only=veg_only,
            only_open=bool(args.get("only_open", True)),
            limit=int(args.get("limit", 10)),
        )
        return {"ok": True, "city": args.get("city") or user["city"], "restaurants": results, "count": len(results)}

    if name == "get_menu":
        rid = args["restaurant_id"].strip()
        if not rid:
            return {"ok": False, "error": "MISSING_RESTAURANT_ID", "message": "restaurant_id is required."}
        menu = db.get_menu(
            rid,
            user=user,
            veg_type=args.get("veg_type"),
            jain_only=bool(args.get("jain_only", False)),
            max_price=args.get("max_price"),
            min_spice=args.get("min_spice"),
            max_spice=args.get("max_spice"),
            exclude_allergens=args.get("exclude_allergens"),
        )
        if not menu:
            return {"ok": False, "error": "RESTAURANT_NOT_FOUND", "message": f"Restaurant {rid} not found."}
        return {"ok": True, **menu}

    if name == "add_to_cart":
        dish_id = args["dish_id"].strip()
        qty = int(args["quantity"])
        set_exact = bool(args["set_exact"])
        found = db.get_dish_with_restaurant(dish_id)
        if not found:
            return {"ok": False, "error": "DISH_NOT_FOUND", "message": f"Dish {dish_id} not found."}
        dish, rest = found

        ok_open, msg_open = check_restaurant_open(rest)
        if not ok_open:
            return {"ok": False, "error": "RESTAURANT_CLOSED", "guardrail": "closed_restaurant", "message": msg_open}

        ok_diet, msg_diet = check_diet_allowed(user["diet"], dish)
        if not ok_diet:
            return {"ok": False, "error": "DIET_VIOLATION", "guardrail": "diet", "message": msg_diet}

        ok_all, msg_all, hits = check_allergen_safe(user["allergens"], dish)
        if not ok_all:
            return {
                "ok": False,
                "error": "ALLERGEN_VIOLATION",
                "guardrail": "allergen",
                "allergens_hit": hits,
                "message": msg_all,
            }

        # Enforce single restaurant per cart & quantity/cart-size limits
        current_cart = db.get_cart(user)
        existing_items = current_cart.get("items", [])
        if existing_items:
            cart_rest_id = existing_items[0]["restaurant_id"]
            cart_rest_name = existing_items[0]["restaurant_name"]
            if cart_rest_id != rest["id"]:
                return {
                    "ok": False,
                    "error": "MULTI_RESTAURANT_CART",
                    "guardrail": "single_restaurant",
                    "message": (
                        f"Your cart already has items from '{cart_rest_name}' ({cart_rest_id}). "
                        f"Clear your cart or finish that order before adding from '{rest['name']}' ({rest['id']})."
                    ),
                }

        existing_qty = next((int(i["quantity"]) for i in existing_items if i["dish_id"] == dish["id"]), 0)
        new_item_qty = qty if set_exact else existing_qty + qty
        if new_item_qty > MAX_ITEM_QUANTITY:
            return {
                "ok": False,
                "error": "QUANTITY_LIMIT_EXCEEDED",
                "guardrail": "cart_limit",
                "message": f"Maximum quantity per dish is {MAX_ITEM_QUANTITY} (requested {new_item_qty}).",
            }
        new_total_items = sum(int(i["quantity"]) for i in existing_items if i["dish_id"] != dish["id"]) + new_item_qty
        if new_total_items > MAX_CART_TOTAL_ITEMS:
            return {
                "ok": False,
                "error": "CART_SIZE_LIMIT_EXCEEDED",
                "guardrail": "cart_limit",
                "message": f"Maximum total items in cart is {MAX_CART_TOTAL_ITEMS} (requested {new_total_items}).",
            }

        try:
            db.add_or_update_cart(user["id"], dish["id"], rest["id"], qty, set_exact=set_exact)
        except ValueError as exc:
            if str(exc) == "MULTI_RESTAURANT_CART":
                return {
                    "ok": False,
                    "error": "MULTI_RESTAURANT_CART",
                    "guardrail": "single_restaurant",
                    "message": "Your cart can only contain dishes from one restaurant at a time.",
                }
            raise

        cart = db.get_cart(user)
        return {
            "ok": True,
            "added": {"dish_id": dish["id"], "name": dish["name"], "quantity": qty, "restaurant": rest["name"]},
            "cart": cart,
        }

    if name == "view_cart":
        return {"ok": True, "cart": db.get_cart(user)}

    if name == "preview_order":
        cart = db.get_cart(user)
        if not cart["items"]:
            return {"ok": False, "error": "EMPTY_CART", "message": "Nothing added yet — your cart is empty. Add at least one dish first."}
        for item in cart["items"]:
            found = db.get_dish_with_restaurant(item["dish_id"])
            if not found:
                return {"ok": False, "error": "DISH_NOT_FOUND", "message": f"Dish {item['dish_id']} unavailable."}
            dish, rest = found
            ok_open, msg_open = check_restaurant_open(rest)
            if not ok_open:
                return {"ok": False, "error": "RESTAURANT_CLOSED", "guardrail": "closed_restaurant", "message": msg_open}
            ok_diet, msg_diet = check_diet_allowed(user["diet"], dish)
            if not ok_diet:
                return {"ok": False, "error": "DIET_VIOLATION", "guardrail": "diet", "message": msg_diet}
            ok_all, msg_all, _ = check_allergen_safe(user["allergens"], dish)
            if not ok_all:
                return {"ok": False, "error": "ALLERGEN_VIOLATION", "guardrail": "allergen", "message": msg_all}

        cart_hash = compute_cart_hash(user["id"], cart["items"], user["address"])
        cfm_id = new_confirmation_id()
        expires_at = db.save_confirmation(cfm_id, user["id"], cart_hash, cart["total"], user["address"])
        return {
            "ok": True,
            "confirmation_id": cfm_id,
            "expires_at": expires_at,
            "requires_high_value_reconfirm": cart["total"] > HIGH_VALUE_THRESHOLD_INR,
            "high_value_threshold": HIGH_VALUE_THRESHOLD_INR,
            "preview": cart,
            "message": (
                f"Order total ₹{cart['total']} exceeds ₹{HIGH_VALUE_THRESHOLD_INR}; ask the user to confirm again with confirm_high_value=true."
                if cart["total"] > HIGH_VALUE_THRESHOLD_INR
                else "Ask the user to confirm before calling place_order."
            ),
        }

    if name == "place_order":
        cfm_id = args["confirmation_id"].strip()
        if not cfm_id:
            return {"ok": False, "error": "MISSING_CONFIRMATION_ID", "guardrail": "confirmation_id", "message": "place_order requires a valid confirmation_id from preview_order."}
        cfm = db.get_confirmation(cfm_id)
        if not cfm:
            return {"ok": False, "error": "INVALID_CONFIRMATION_ID", "guardrail": "confirmation_id", "message": "Unknown confirmation_id. Call preview_order first."}
        if cfm["user_id"] != user["id"]:
            return {"ok": False, "error": "FORBIDDEN_CONFIRMATION_ID", "guardrail": "per_user_isolation", "message": "This confirmation_id belongs to a different user."}
        if cfm["used"]:
            return {"ok": False, "error": "CONFIRMATION_ALREADY_USED", "guardrail": "confirmation_id", "message": "This confirmation_id was already used. Call preview_order again."}
        if time.time() > float(cfm["expires_at"]):
            return {"ok": False, "error": "CONFIRMATION_EXPIRED", "guardrail": "confirmation_id", "message": "This confirmation_id has expired. Call preview_order again."}

        cart = db.get_cart(user)
        if not cart["items"]:
            return {"ok": False, "error": "EMPTY_CART", "message": "Cart is empty."}
        current_hash = compute_cart_hash(user["id"], cart["items"], user["address"])
        if current_hash != cfm["cart_hash"]:
            return {"ok": False, "error": "CART_MODIFIED", "guardrail": "confirmation_id", "message": "Cart or address changed after preview_order. Call preview_order again."}

        if cart["total"] > HIGH_VALUE_THRESHOLD_INR and not bool(args["confirm_high_value"]):
            return {
                "ok": False,
                "error": "HIGH_VALUE_RECONFIRM_REQUIRED",
                "guardrail": "budget_2000",
                "total": cart["total"],
                "message": f"Total ₹{cart['total']} is above ₹{HIGH_VALUE_THRESHOLD_INR}. Explicit re-confirmation (confirm_high_value=true) is required.",
            }

        for item in cart["items"]:
            found = db.get_dish_with_restaurant(item["dish_id"])
            if not found:
                return {"ok": False, "error": "DISH_NOT_FOUND", "message": f"Dish {item['dish_id']} unavailable."}
            dish, rest = found
            ok_open, msg_open = check_restaurant_open(rest)
            if not ok_open:
                return {"ok": False, "error": "RESTAURANT_CLOSED", "guardrail": "closed_restaurant", "message": msg_open}
            ok_diet, msg_diet = check_diet_allowed(user["diet"], dish)
            if not ok_diet:
                return {"ok": False, "error": "DIET_VIOLATION", "guardrail": "diet", "message": msg_diet}
            ok_all, msg_all, _ = check_allergen_safe(user["allergens"], dish)
            if not ok_all:
                return {"ok": False, "error": "ALLERGEN_VIOLATION", "guardrail": "allergen", "message": msg_all}

        try:
            order = db.create_order(user, cfm_id, cart)
        except ValueError:
            return {
                "ok": False,
                "error": "CONFIRMATION_ALREADY_USED",
                "guardrail": "confirmation_id",
                "message": "This confirmation_id was already used or expired. Call preview_order again.",
            }
        return {"ok": True, "order": order}

    if name == "track_order":
        oid = args["order_id"].strip()
        if bool(args["advance_simulation"]):
            order = db.advance_order_status(user["id"], oid)
        else:
            order = db.get_order(user["id"], oid)
        if not order:
            return {"ok": False, "error": "ORDER_NOT_FOUND", "message": f"Order {oid} not found for this user."}
        return {"ok": True, "order": order}

    if name == "cancel_order":
        oid = args["order_id"].strip()
        ok, msg, order = db.cancel_order(user["id"], oid)
        return {"ok": ok, "message": msg, "order": order}

    if name == "remove_from_cart":
        dish_id = (args.get("dish_id") or "").strip()
        dish_name = (args.get("dish_name") or "").strip().lower()
        qty = args.get("quantity")
        cart = db.get_cart(user)
        items = cart.get("items") or []
        if not items:
            return {"ok": False, "error": "EMPTY_CART", "message": "Nothing added yet — your cart is empty.", "cart": cart}

        target = None
        if dish_id:
            target = next((it for it in items if it["dish_id"] == dish_id), None)
            if not target:
                return {"ok": False, "error": "ITEM_NOT_IN_CART", "message": f"Dish {dish_id} is not in your cart.", "cart": cart}
        elif dish_name:
            matches = [it for it in items if dish_name in str(it.get("name", "")).lower()]
            if not matches:
                return {"ok": False, "error": "ITEM_NOT_IN_CART", "message": f"No item matching '{args.get('dish_name')}' was found in your cart.", "cart": cart}
            if len(matches) > 1:
                return {
                    "ok": False,
                    "error": "AMBIGUOUS_ITEM",
                    "message": f"Multiple items in your cart match '{args.get('dish_name')}'. Please specify which one to remove.",
                    "matches": [{"dish_id": m["dish_id"], "name": m["name"], "quantity": m["quantity"], "price": m["price"]} for m in matches],
                    "cart": cart,
                }
            target = matches[0]
        else:
            return {"ok": False, "error": "MISSING_ITEM_IDENTIFIER", "message": "Please provide a dish_id or dish_name to remove.", "cart": cart}

        found, removed_qty, remaining_qty = db.remove_from_cart(user["id"], target["dish_id"], quantity=qty)
        if not found:
            return {"ok": False, "error": "ITEM_NOT_IN_CART", "message": "That item is no longer in your cart.", "cart": db.get_cart(user)}
        updated_cart = db.get_cart(user)
        return {
            "ok": True,
            "removed": {
                "dish_id": target["dish_id"],
                "name": target["name"],
                "removed_quantity": removed_qty,
                "remaining_quantity": remaining_qty,
            },
            "message": f"Removed {removed_qty}x {target['name']} from your cart. Total is now ₹{updated_cart['total']}.",
            "cart": updated_cart,
        }

    if name == "clear_cart":
        cart = db.get_cart(user)
        item_count = int(cart.get("item_count") or 0)
        if item_count == 0:
            return {"ok": True, "cleared_count": 0, "message": "Nothing added yet — your cart is already empty.", "cart": cart}
        if not bool(args.get("confirmed")):
            return {
                "ok": False,
                "error": "CONFIRMATION_REQUIRED",
                "guardrail": "confirmation_required",
                "message": f"Are you sure you want to remove all {item_count} item(s) (total ₹{cart['total']}) from your cart?",
                "cart": cart,
            }
        db.clear_cart(user["id"])
        empty_cart = db.get_cart(user)
        return {
            "ok": True,
            "cleared_count": item_count,
            "message": f"Cleared all {item_count} item(s) from your cart. Your cart is now empty.",
            "cart": empty_cart,
        }

    if name == "update_profile":
        from .database import CITY_CENTERS
        from .guardrails import normalize_allergens, normalize_diet

        proposed: Dict[str, Any] = {}
        if args.get("city") is not None:
            city_val = str(args["city"]).strip()
            if city_val.lower() not in CITY_CENTERS:
                valid_cities = ", ".join(c.title() for c in sorted(CITY_CENTERS.keys()))
                return {"ok": False, "error": "INVALID_CITY", "message": f"Unsupported city '{city_val}'. Available cities: {valid_cities}."}
            proposed["city"] = city_val.title()
        if args.get("address") is not None:
            addr_val = str(args["address"]).strip()
            if len(addr_val) < 5:
                return {"ok": False, "error": "INVALID_ADDRESS", "message": "Please provide a complete delivery address (at least 5 characters)."}
            proposed["address"] = addr_val
        if args.get("diet") is not None:
            try:
                proposed["diet"] = normalize_diet(args["diet"])
            except ValueError as exc:
                return {"ok": False, "error": "INVALID_DIET", "message": str(exc)}
        if args.get("allergens") is not None:
            proposed["allergens"] = normalize_allergens(args["allergens"])
        if args.get("default_budget") is not None:
            proposed["default_budget"] = int(args["default_budget"])

        if not proposed:
            return {"ok": False, "error": "NO_CHANGES", "message": "No profile fields were provided to update."}

        if not bool(args.get("confirmed")):
            return {
                "ok": False,
                "error": "CONFIRMATION_REQUIRED",
                "guardrail": "confirmation_required",
                "proposed_changes": proposed,
                "message": "Please confirm that you want to save these profile changes: " + ", ".join(f"{k}={v}" for k, v in proposed.items()),
            }

        updated = db.update_user_profile(
            user_id=user["id"],
            city=proposed.get("city"),
            address=proposed.get("address"),
            diet=proposed.get("diet"),
            allergens=proposed.get("allergens"),
            default_budget=proposed.get("default_budget"),
        )
        safe_profile = {
            "city": updated["city"],
            "address": updated["address"],
            "diet": updated["diet"],
            "allergens": updated["allergens"],
            "default_budget": updated["default_budget"],
        }
        return {
            "ok": True,
            "proposed_changes": proposed,
            "profile": safe_profile,
            "message": "Profile updated successfully.",
        }

    if name == "get_order_history":
        hist = db.get_order_history(user["id"], limit=int(args["limit"]), offset=int(args["offset"]))
        compact_orders = []
        for o in hist["orders"]:
            compact_orders.append(
                {
                    "order_id": o["id"],
                    "restaurant_id": o["restaurant_id"],
                    "restaurant_name": o["restaurant_name"],
                    "items": [{"dish_id": i.get("dish_id"), "name": i.get("name"), "quantity": i.get("quantity", 1), "price": i.get("price", 0)} for i in (o.get("items") or [])],
                    "total": o["total"],
                    "status": o["status"],
                    "created_at": o["created_at"],
                }
            )
        return {
            "ok": True,
            "orders": compact_orders,
            "total_count": hist["total_count"],
            "limit": hist["limit"],
            "offset": hist["offset"],
            "has_more": hist["has_more"],
            "message": "No past orders found yet." if not compact_orders else f"Found {hist['total_count']} past order(s).",
        }

    if name == "get_frequent_items":
        freq = db.get_frequent_items(user["id"], limit=int(args["limit"]))
        return {
            "ok": True,
            "items": freq,
            "count": len(freq),
            "message": "No past orders yet, so I don't have a usual order for you yet." if not freq else f"Found {len(freq)} frequently ordered item(s) with live prices and availability.",
        }

    return {"ok": False, "error": "UNKNOWN_TOOL", "message": f"Unknown tool '{name}'."}


def handle_jsonrpc(db: TwiggyDB, user: Dict[str, Any], payload: Any) -> Dict[str, Any] | None:
    """Handle MCP JSON-RPC 2.0 Streamable HTTP request or notification with strict validation."""
    if not isinstance(payload, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: expected JSON object."}}

    req_id = payload.get("id")
    if payload.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request: jsonrpc must be '2.0'."}}

    method = payload.get("method")
    if not isinstance(method, str) or not method.strip():
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request: method must be a non-empty string."}}

    params = payload.get("params")
    if params is None:
        params = {}
    elif not isinstance(params, dict):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: expected object."}}

    # JSON-RPC notifications (no id) return None -> HTTP 202 Accepted
    if method.startswith("notifications/") or (req_id is None and method == "initialized"):
        return None

    if method == "initialize":
        requested_version = params.get("protocolVersion")
        negotiated = (
            requested_version
            if isinstance(requested_version, str) and requested_version in SUPPORTED_PROTOCOL_VERSIONS
            else MCP_PROTOCOL_VERSION
        )
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "twiggy-genie-mcp", "version": "1.0.0"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}
    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: tool 'name' must be a non-empty string."}}
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: 'arguments' must be an object."}}
        result = execute_tool(db, user, tool_name, arguments)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(result)}],
                "structuredContent": result,
                "isError": not bool(result.get("ok", False)),
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }
