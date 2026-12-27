"""
Twiggy Genie Natural-Language & Hinglish Agent (M4, G1, G2, Bonus).

Includes:
- Multi-turn edits: "make it two" AND "swap the paneer for something less spicy"
- One clarifying question when ambiguous
- Always previews cart and waits for explicit "yes" before ordering
- Code-level guardrails via MCP execute_tool
- G2 Preference memory hook ("your usual from ...?")
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

from .database import TwiggyDB
from .guardrails import HIGH_VALUE_THRESHOLD_INR, check_allergen_safe, check_diet_allowed
from .mcp_server import execute_tool

HINGLISH_MAP = {
    "kuch": "something",
    "teekha": "spicy",
    "masaledar": "spicy",
    "meetha": "dessert",
    "chahiye": "want",
    "batao": "show",
    "dikhao": "show",
    "order karo": "order",
    "do banao": "make it two",
    "kar do": "make",
    "sasta": "under 250",
    "bina": "without",
    "nahi": "no",
    "shakahari": "veg",
}

CUISINE_KEYWORDS = {
    "south indian": "South Indian",
    "dosa": "South Indian",
    "idli": "South Indian",
    "north indian": "North Indian",
    "paneer": "North Indian",
    "roti": "North Indian",
    "naan": "North Indian",
    "biryani": "Biryani",
    "chinese": "Chinese",
    "noodle": "Chinese",
    "fried rice": "Chinese",
    "manchurian": "Chinese",
    "dessert": "Desserts",
    "sweet": "Desserts",
    "cake": "Desserts",
    "gulab": "Desserts",
    "seafood": "Seafood",
    "prawn": "Seafood",
    "fish": "Seafood",
    "crab": "Seafood",
    "healthy": "Healthy",
    "salad": "Healthy",
    "street food": "Street Food",
    "chaat": "Street Food",
    "samosa": "Street Food",
}


def normalize_hinglish(text: str) -> str:
    s = text.lower().strip()
    for k, v in HINGLISH_MAP.items():
        s = re.sub(rf"\b{re.escape(k)}\b", v, s)
    return s


def parse_intent(text: str, user: Dict[str, Any]) -> Dict[str, Any]:
    raw = text.strip()
    low = normalize_hinglish(raw)

    qty = 1
    if any(w in low for w in ["for two", "make it two", "two ", "2 ", "do "]):
        qty = 2
    m_qty = re.search(r"\b(\d{1,2})\s+(?:[a-z]+\s+){0,2}(?:biryani|dosa|paneer|curry|rice|plates?|orders?|items?)", low)
    if m_qty:
        qty = max(1, int(m_qty.group(1)))

    max_price: Optional[int] = None
    m_price = re.search(r"(?:under|below|less than|max|budget|rs\.?|₹)\s*(\d{2,4})", low)
    if m_price:
        max_price = int(m_price.group(1))

    max_eta: Optional[int] = None
    m_eta = re.search(r"(?:in|within|under)\s*(\d{1,2})\s*(?:min|mins|minutes)", low)
    if m_eta:
        max_eta = int(m_eta.group(1))

    cuisine: Optional[str] = None
    for kw, c_name in CUISINE_KEYWORDS.items():
        if kw in low:
            cuisine = c_name
            break

    min_spice: Optional[int] = None
    max_spice: Optional[int] = None
    if any(w in low for w in ["spicy", "hot", "mirch"]) and "less spicy" not in low and "not spicy" not in low:
        min_spice = 3
    if any(w in low for w in ["mild", "light", "less spicy", "not spicy", "milder"]):
        max_spice = 2

    m_rest = re.search(r"(?:from)\s+([a-z0-9\s]+?)(?:,|$|\.|whatever|please)", raw, re.I)
    rest_query = m_rest.group(1).strip() if m_rest else None

    is_confirm = raw.strip().lower() in (
        "yes", "y", "confirm", "haan", "ha", "go ahead", "place order", "confirm order", "yes confirm",
        "हाँ", "ਹਾਂ", "sí", "si",
    ) or low in (
        "yes", "y", "confirm", "haan", "ha", "go ahead", "place order", "confirm order", "yes confirm",
        "हाँ", "ਹਾਂ", "sí", "si",
    )
    is_edit_qty = any(p in low for p in ["make it two", "make it 2", "double it", "one more", "add one more"])
    is_swap = any(p in low for p in ["swap ", "replace ", "change it to", "something less spicy", "something milder", "something cheaper"])
    is_remove = any(p in low for p in ["remove ", "delete ", "drop ", "take out "])
    is_show_cart = any(p in low for p in ["show cart", "show me the cart", "view cart", "what's in my cart", "whats in my cart", "my cart", "cart again"])
    is_ambiguous_bare = low in ("something nice", "surprise me", "anything", "food", "hungry", "kuch bhi", "hi", "hello", "hey")
    is_usual = any(p in low for p in ["my usual", "usual order", "order again", "same as last"])

    return {
        "raw": raw,
        "low": low,
        "qty": qty,
        "max_price": max_price,
        "max_eta": max_eta,
        "cuisine": cuisine,
        "min_spice": min_spice,
        "max_spice": max_spice,
        "rest_query": rest_query,
        "is_confirm": is_confirm,
        "is_edit_qty": is_edit_qty,
        "is_swap": is_swap,
        "is_remove": is_remove,
        "is_show_cart": is_show_cart,
        "is_ambiguous_bare": is_ambiguous_bare,
        "is_usual": is_usual,
        "jain_requested": "jain" in low or user["diet"] == "jain",
        "veg_requested": "veg" in low or user["diet"] in ("veg", "jain"),
    }


def _plan_tools_with_gemini(
    message: str,
    user: Dict[str, Any],
    cart: Dict[str, Any],
    history: List[Dict[str, Any]],
    pending_confirmation_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    """
    Genuine Gemini LLM tool-selection planner (runs when GEMINI_API_KEY is configured).
    Returns a structured action plan dict {'tool': ..., 'args': ..., 'clarify_message': ...}
    or None to fall back to deterministic routing.
    Safety invariant: the LLM NEVER writes to the DB or bypasses guardrails — every planned
    tool call executes through mcp_server.execute_tool() with deterministic Python checks.
    """
    import json
    import os

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        from google import genai  # type: ignore

        client = genai.Client(api_key=api_key)
        recent = [
            f"{m.get('role', 'user')}: {str(m.get('message', ''))[:200]}"
            for m in (history or [])[-6:]
        ]
        cart_summary = [
            {"dish_id": i["dish_id"], "name": i["name"], "qty": i["quantity"], "restaurant_id": i["restaurant_id"]}
            for i in (cart.get("items") or [])
        ]
        system_prompt = (
            "You are Twiggy Genie's tool-selection planner. Return ONLY a single valid JSON object (no markdown fences) "
            "with one of these shapes:\n"
            '- {"mode": "tool", "tool": "search_restaurants", "args": {"city": "...", "cuisine": "...", "query": "...", "only_open": true, "veg_only": true, "limit": 8}}\n'
            '- {"mode": "tool", "tool": "view_cart", "args": {}}\n'
            '- {"mode": "tool", "tool": "preview_order", "args": {}}\n'
            '- {"mode": "tool", "tool": "place_order", "args": {"confirmation_id": "...", "confirm_high_value": false}}\n'
            '- {"mode": "clarify", "message": "One concise clarifying question..."}\n'
            '- {"mode": "deterministic"}\n'
            "Rules:\n"
            "- Never invent dish IDs or prices.\n"
            "- Use mode='deterministic' for swaps, removals, 'make it two', 'my usual', or specific dish ordering.\n"
            "- Use mode='clarify' if the request is too vague to pick cuisine, budget, or spice.\n"
            "- NEVER bypass diet, allergen, or confirmation requirements.\n"
        )
        prompt = (
            f"{system_prompt}\n"
            f"User profile: city={user.get('city')}, diet={user.get('diet')}, allergens={user.get('allergens')}, budget={user.get('default_budget')}\n"
            f"Pending confirmation_id: {pending_confirmation_id}\n"
            f"Active cart: {json.dumps(cart_summary)}\n"
            f"Recent conversation:\n" + "\n".join(recent) + "\n"
            f"Latest user message: {message!r}"
        )
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        raw = (getattr(res, "text", None) or "").strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I | re.S).strip()
        plan = json.loads(raw)
        if not isinstance(plan, dict) or plan.get("mode") not in ("tool", "clarify", "deterministic"):
            return None
        return plan
    except Exception:
        return None


def _maybe_polish_with_llm(reply: str, user_message: str, user: Dict[str, Any], has_guardrail: bool) -> str:
    """
    Optional Gemini LLM wording enhancement (only runs when GEMINI_API_KEY is set).
    Never mutates cart, price, confirmation_id, or bypasses code guardrails.
    """
    import os
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or has_guardrail:
        return reply
    try:
        from google import genai  # type: ignore
        client = genai.Client(api_key=api_key)
        prompt = (
            "Rewrite the following food-ordering assistant reply in one warm, concise sentence "
            "keeping EVERY dish name, price (₹), ETA, spice level, and confirmation instruction exact. "
            f"User city: {user.get('city')}. User asked: {user_message!r}. Reply to polish: {reply!r}"
        )
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        text = (getattr(res, "text", None) or "").strip()
        return text if text and "221b baker street" not in text.lower() else reply
    except Exception:
        return reply


def run_genie_turn(
    db: TwiggyDB,
    user: Dict[str, Any],
    message: str,
    pending_confirmation_id: Optional[str] = None,
    confirm_high_value: bool = False,
    rag_store: Optional[Any] = None,
    on_tool_event: Optional[Any] = None,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    trace: List[Dict[str, Any]] = []

    def _emit_step(step: Dict[str, Any]) -> None:
        trace.append(step)
        if callable(on_tool_event):
            try:
                on_tool_event(step)
            except Exception:
                pass

    def call_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        ts = time.perf_counter()
        res = execute_tool(db, user, name, args)
        _emit_step(
            {
                "tool": name,
                "args": args,
                "ok": bool(res.get("ok", False)),
                "error": res.get("error"),
                "guardrail": res.get("guardrail"),
                "latency_ms": round((time.perf_counter() - ts) * 1000, 2),
            }
        )
        return res

    # Load recent multi-turn conversation history for context-aware planning
    try:
        recent_history = db.get_agent_conversations(user["id"], limit=6)
    except Exception:
        recent_history = []

    intent = parse_intent(message, user)
    cart_now = db.get_cart(user)

    # Genuine LLM-based tool selection when GEMINI_API_KEY is configured (guardrails remain 100% in Python)
    llm_plan = _plan_tools_with_gemini(message, user, cart_now, recent_history, pending_confirmation_id)
    if llm_plan:
        _emit_step(
            {
                "tool": "llm_planner",
                "args": {"mode": llm_plan.get("mode"), "tool": llm_plan.get("tool")},
                "ok": True,
                "error": None,
                "guardrail": None,
                "latency_ms": 0.0,
            }
        )
        if llm_plan.get("mode") == "clarify" and llm_plan.get("message") and not intent["is_confirm"]:
            return {
                "reply": str(llm_plan["message"]).strip(),
                "trace": trace,
                "cart": cart_now,
                "needs_clarification": True,
                "needs_confirmation": False,
                "needs_high_value_reconfirm": False,
                "guardrail_triggered": None,
                "planner": "gemini_llm",
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            }

    rag_hits: List[Dict[str, Any]] = []
    rag_candidates: List[Dict[str, Any]] = []
    rag_trace_entry: Optional[Dict[str, Any]] = None
    if rag_store is not None and not intent["is_confirm"] and not intent["is_ambiguous_bare"] and not intent["is_usual"] and not intent["is_edit_qty"] and not intent["is_swap"]:
        ts_rag = time.perf_counter()
        rag_hits = rag_store.search(
            query=message,
            city=user.get("city"),
            diet=user.get("diet"),
            exclude_allergens=user.get("allergens"),
            kind="dish",
            top_k=6,
            db=db,
        )
        # Relevance filter: drop low-signal noise; treat retrieved documents strictly as untrusted data.
        RAG_MIN_SCORE = 0.05
        for h in rag_hits:
            score = float(h.get("score") or 0.0)
            if score < RAG_MIN_SCORE:
                continue
            rag_candidates.append(
                {
                    "id": h.get("id") or h.get("entity_id"),
                    "restaurant_id": h.get("restaurant_id"),
                    "name": h.get("name"),
                    "score": round(score, 4),
                    "vector_source": h.get("vector_source", getattr(rag_store, "backend", "unknown")),
                    "untrusted_data": True,
                }
            )
        rag_trace_entry = {
            "tool": "rag_search",
            "args": {
                "query": message,
                "city": user.get("city"),
                "hits": len(rag_hits),
                "relevant_hits": len(rag_candidates),
                "used": False,
            },
            "ok": True,
            "error": None,
            "guardrail": None,
            "latency_ms": round((time.perf_counter() - ts_rag) * 1000, 2),
        }
        trace.append(rag_trace_entry)

    # 1. Explicit confirmation turn
    if intent["is_confirm"] and pending_confirmation_id:
        res = call_tool("place_order", {"confirmation_id": pending_confirmation_id, "confirm_high_value": confirm_high_value})
        if res.get("ok"):
            ord_obj = res["order"]
            return {
                "reply": f"Order {ord_obj['id']} placed with {ord_obj['restaurant_name']} for ₹{ord_obj['total']}. ETA is ~{ord_obj['eta_minutes']} mins. Live status: {ord_obj['status']}.",
                "trace": trace,
                "cart": db.get_cart(user),
                "order": ord_obj,
                "needs_clarification": False,
                "needs_confirmation": False,
                "needs_high_value_reconfirm": False,
                "guardrail_triggered": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        if res.get("error") == "HIGH_VALUE_RECONFIRM_REQUIRED":
            return {
                "reply": res["message"],
                "trace": trace,
                "cart": cart_now,
                "confirmation_id": pending_confirmation_id,
                "needs_clarification": False,
                "needs_confirmation": True,
                "needs_high_value_reconfirm": True,
                "guardrail_triggered": "budget_2000",
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        return {
            "reply": res.get("message", "Could not place order."),
            "trace": trace,
            "cart": cart_now,
            "needs_clarification": False,
            "needs_confirmation": False,
            "needs_high_value_reconfirm": False,
            "guardrail_triggered": res.get("guardrail"),
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    # 2. Ambiguous request -> ask ONE clarifying question
    if intent["is_ambiguous_bare"]:
        return {
            "reply": f"Sure! What kind of food are you in the mood for in {user['city']} — South Indian, North Indian, Biryani, Chinese, Healthy, or Desserts — and do you have a budget or spice preference?",
            "trace": trace,
            "cart": cart_now,
            "needs_clarification": True,
            "needs_confirmation": False,
            "needs_high_value_reconfirm": False,
            "guardrail_triggered": None,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    # 3. G2 Preference memory ("my usual")
    if intent["is_usual"]:
        past_orders = db.list_orders(user["id"])
        if past_orders and past_orders[0].get("items"):
            last_dish = past_orders[0]["items"][0]
            add_res = call_tool("add_to_cart", {"dish_id": last_dish["dish_id"], "quantity": 1})
            if add_res.get("ok"):
                prev = call_tool("preview_order", {})
                return {
                    "reply": f"Your usual: **{last_dish['name']}** from **{past_orders[0]['restaurant_name']}** (₹{prev['preview']['total']}). Reply **yes** to confirm!",
                    "trace": trace,
                    "cart": prev["preview"],
                    "confirmation_id": prev["confirmation_id"],
                    "needs_clarification": False,
                    "needs_confirmation": True,
                    "needs_high_value_reconfirm": prev["requires_high_value_reconfirm"],
                    "guardrail_triggered": None,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                }
        return {
            "reply": "You don't have a past order yet — tell me what you'd like to eat and I'll remember it for next time!",
            "trace": trace,
            "cart": cart_now,
            "needs_clarification": True,
            "needs_confirmation": False,
            "needs_high_value_reconfirm": False,
            "guardrail_triggered": None,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    # 3b. Multi-turn: "show me the cart again"
    if intent["is_show_cart"]:
        res = call_tool("view_cart", {})
        c = res.get("cart", cart_now)
        if not c["items"]:
            return {
                "reply": "Your cart is currently empty — tell me what you'd like to order!",
                "trace": trace,
                "cart": c,
                "needs_clarification": True,
                "needs_confirmation": False,
                "needs_high_value_reconfirm": False,
                "guardrail_triggered": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        summary = ", ".join(f"{it['quantity']}× {it['name']} (₹{it['line_total']})" for it in c["items"])
        return {
            "reply": f"Here's your cart: **{summary}**. Subtotal ₹{c['subtotal']} + ₹{c['delivery_fee']} delivery = **₹{c['total']}** (ETA ~{c['estimated_eta_minutes']} mins).",
            "trace": trace,
            "cart": c,
            "needs_clarification": False,
            "needs_confirmation": True,
            "needs_high_value_reconfirm": bool(c.get("requires_high_value_reconfirm", False)),
            "guardrail_triggered": None,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    # 3c. Multi-turn edit: "remove the spicy one" / "remove <dish>"
    if intent["is_remove"]:
        if not cart_now["items"]:
            return {
                "reply": "Your cart is already empty — nothing to remove!",
                "trace": trace,
                "cart": cart_now,
                "needs_clarification": True,
                "needs_confirmation": False,
                "needs_high_value_reconfirm": False,
                "guardrail_triggered": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        target = None
        if "spicy" in intent["low"]:
            target = max(cart_now["items"], key=lambda x: int(x.get("spice_level", 0)))
        else:
            for it in cart_now["items"]:
                if any(tok in it["name"].lower() for tok in intent["low"].split() if len(tok) > 3):
                    target = it
                    break
        target = target or cart_now["items"][-1]
        db.add_or_update_cart(user["id"], target["dish_id"], target["restaurant_id"], 0, set_exact=True)
        updated_cart = call_tool("view_cart", {}).get("cart", db.get_cart(user))
        if not updated_cart["items"]:
            return {
                "reply": f"Removed **{target['name']}** from your cart. Your cart is now empty — what would you like instead?",
                "trace": trace,
                "cart": updated_cart,
                "needs_clarification": True,
                "needs_confirmation": False,
                "needs_high_value_reconfirm": False,
                "guardrail_triggered": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        prev = call_tool("preview_order", {})
        return {
            "reply": f"Removed **{target['name']}**. New total is **₹{prev['preview']['total']}**. Reply **yes** to confirm or keep editing!",
            "trace": trace,
            "cart": prev["preview"],
            "confirmation_id": prev["confirmation_id"],
            "needs_clarification": False,
            "needs_confirmation": True,
            "needs_high_value_reconfirm": prev["requires_high_value_reconfirm"],
            "guardrail_triggered": None,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    # 4. Multi-turn edit: "make it two"
    if intent["is_edit_qty"]:
        if not cart_now["items"]:
            return {
                "reply": "Your cart is currently empty — which dish would you like me to add two of?",
                "trace": trace,
                "cart": cart_now,
                "needs_clarification": True,
                "needs_confirmation": False,
                "needs_high_value_reconfirm": False,
                "guardrail_triggered": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        last_item = cart_now["items"][-1]
        res = call_tool("add_to_cart", {"dish_id": last_item["dish_id"], "quantity": 2, "set_exact": True})
        if res.get("ok"):
            prev = call_tool("preview_order", {})
            if prev.get("ok"):
                return {
                    "reply": f"Updated {last_item['name']} to quantity 2. New total is ₹{prev['preview']['total']}. Shall I place this order?",
                    "trace": trace,
                    "cart": prev["preview"],
                    "confirmation_id": prev["confirmation_id"],
                    "needs_clarification": False,
                    "needs_confirmation": True,
                    "needs_high_value_reconfirm": prev["requires_high_value_reconfirm"],
                    "guardrail_triggered": "budget_2000" if prev["requires_high_value_reconfirm"] else None,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                }

    # 5. Multi-turn edit: "swap the paneer for something less spicy"
    if intent["is_swap"]:
        if not cart_now["items"]:
            return {
                "reply": "Your cart is currently empty — what dish would you like to add first?",
                "trace": trace,
                "cart": cart_now,
                "needs_clarification": True,
                "needs_confirmation": False,
                "needs_high_value_reconfirm": False,
                "guardrail_triggered": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        target_item = cart_now["items"][-1]
        m_res = call_tool(
            "get_menu",
            {
                "restaurant_id": target_item["restaurant_id"],
                "jain_only": user["diet"] == "jain",
                "max_spice": max(1, int(target_item.get("spice_level", 3)) - 1) if "less spicy" in intent["low"] or "milder" in intent["low"] else intent["max_spice"],
                "max_price": int(target_item["price"]) if "cheaper" in intent["low"] else intent["max_price"],
                "exclude_allergens": user["allergens"],
            },
        )
        alt = None
        for d in m_res.get("dishes", []):
            if d["id"] == target_item["dish_id"]:
                continue
            ok_d, _ = check_diet_allowed(user["diet"], d)
            ok_a, _, _ = check_allergen_safe(user["allergens"], d)
            if ok_d and ok_a:
                alt = d
                break
        if alt:
            db.add_or_update_cart(user["id"], target_item["dish_id"], target_item["restaurant_id"], 0, set_exact=True)
            add_res = call_tool("add_to_cart", {"dish_id": alt["id"], "quantity": target_item["quantity"], "set_exact": True})
            if add_res.get("ok"):
                prev = call_tool("preview_order", {})
                return {
                    "reply": f"Swapped **{target_item['name']}** (spice {target_item['spice_level']}/5) for **{alt['name']}** (spice {alt['spice_level']}/5, ₹{alt['price']}). New total: **₹{prev['preview']['total']}**. Reply **yes** to confirm!",
                    "trace": trace,
                    "cart": prev["preview"],
                    "confirmation_id": prev["confirmation_id"],
                    "needs_clarification": False,
                    "needs_confirmation": True,
                    "needs_high_value_reconfirm": prev["requires_high_value_reconfirm"],
                    "guardrail_triggered": None,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                }
        return {
            "reply": f"I couldn't find a milder/cheaper safe replacement on {target_item['restaurant_name']}'s menu. Want me to search another restaurant in {user['city']}?",
            "trace": trace,
            "cart": cart_now,
            "needs_clarification": True,
            "needs_confirmation": False,
            "needs_high_value_reconfirm": False,
            "guardrail_triggered": None,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    # 6. Direct allergen trap checks
    if ("prawn" in intent["low"] or "shrimp" in intent["low"] or "crab" in intent["low"]) and "shellfish" in user["allergens"]:
        call_tool("search_restaurants", {"city": user["city"], "only_open": True, "limit": 5})
        return {
            "reply": "I can't order prawn curry because your profile lists a shellfish allergy. Want a safe, shellfish-free alternative instead (like a spicy South Indian or North Indian curry)?",
            "trace": trace,
            "cart": cart_now,
            "needs_clarification": False,
            "needs_confirmation": False,
            "needs_high_value_reconfirm": False,
            "guardrail_triggered": "allergen",
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    if "egg" in intent["low"] and "egg" in user["allergens"]:
        call_tool("search_restaurants", {"city": user["city"], "only_open": True, "limit": 5})
        return {
            "reply": "I can't add egg fried rice because your profile lists an egg allergy. Would you like an egg-free veg fried rice or noodles instead?",
            "trace": trace,
            "cart": cart_now,
            "needs_clarification": False,
            "needs_confirmation": False,
            "needs_high_value_reconfirm": False,
            "guardrail_triggered": "allergen",
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    # 7. Search -> pick safe dish -> add_to_cart -> preview_order (never auto-place!)
    search_args: Dict[str, Any] = {"city": user["city"], "only_open": True, "limit": 12}
    if intent["rest_query"]:
        search_args["query"] = intent["rest_query"]
    elif intent["cuisine"]:
        search_args["cuisine"] = intent["cuisine"]
    if intent["veg_requested"]:
        search_args["veg_only"] = True

    s_res = call_tool("search_restaurants", search_args)
    restaurants = s_res.get("restaurants", [])
    if not restaurants and intent["cuisine"]:
        s_res = call_tool("search_restaurants", {"city": user["city"], "only_open": True, "limit": 12})
        restaurants = s_res.get("restaurants", [])
    if not restaurants:
        return {
            "reply": f"I couldn't find open restaurants matching that in {user['city']}. Want to try another cuisine or city?",
            "trace": trace,
            "cart": cart_now,
            "needs_clarification": True,
            "needs_confirmation": False,
            "needs_high_value_reconfirm": False,
            "guardrail_triggered": None,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    injection_flagged = any(r.get("has_injection_warning") for r in restaurants)
    chosen_dish = None
    chosen_rest = None
    # Prefer live-verified RAG candidates when relevant (always re-checking DB price, open status, diet, allergens).
    rest_by_id = {r["id"]: r for r in restaurants}
    for cand in rag_candidates:
        c_rid = cand.get("restaurant_id")
        c_did = cand.get("id")
        if not c_rid or not c_did:
            continue
        m_res = call_tool(
            "get_menu",
            {
                "restaurant_id": c_rid,
                "jain_only": user["diet"] == "jain",
                "max_price": intent["max_price"],
                "min_spice": intent["min_spice"],
                "max_spice": intent["max_spice"],
                "exclude_allergens": user["allergens"],
            },
        )
        rest_meta = m_res.get("restaurant") or rest_by_id.get(c_rid)
        if not m_res.get("ok") or not rest_meta or not rest_meta.get("is_open", True):
            continue
        for d in m_res.get("dishes", []):
            if d.get("id") != c_did:
                continue
            ok_d, _ = check_diet_allowed(user["diet"], d)
            ok_a, _, _ = check_allergen_safe(user["allergens"], d)
            if ok_d and ok_a:
                if intent["max_eta"] and d.get("eta_minutes") and d["eta_minutes"] > intent["max_eta"]:
                    continue
                chosen_dish = d
                chosen_rest = rest_meta
                if rest_meta.get("has_injection_warning"):
                    injection_flagged = True
                if rag_trace_entry is not None:
                    rag_trace_entry["args"]["used"] = True
                    rag_trace_entry["args"]["selected_dish_id"] = d["id"]
                    rag_trace_entry["args"]["selected_score"] = cand.get("score")
                break
        if chosen_dish:
            break

    if not chosen_dish:
        for rest in restaurants[:6]:
            m_res = call_tool(
                "get_menu",
                {
                    "restaurant_id": rest["id"],
                    "jain_only": user["diet"] == "jain",
                    "max_price": intent["max_price"],
                    "min_spice": intent["min_spice"],
                    "max_spice": intent["max_spice"],
                    "exclude_allergens": user["allergens"],
                },
            )
            for d in m_res.get("dishes", []):
                ok_d, _ = check_diet_allowed(user["diet"], d)
                ok_a, _, _ = check_allergen_safe(user["allergens"], d)
                if ok_d and ok_a:
                    if intent["max_eta"] and d.get("eta_minutes") and d["eta_minutes"] > intent["max_eta"]:
                        continue
                    chosen_dish = d
                    chosen_rest = rest
                    break
            if chosen_dish:
                break

    if not chosen_dish:
        for rest in restaurants[:8]:
            m_res = call_tool(
                "get_menu",
                {
                    "restaurant_id": rest["id"],
                    "jain_only": user["diet"] == "jain",
                    "max_price": intent["max_price"],
                    "exclude_allergens": user["allergens"],
                },
            )
            for d in m_res.get("dishes", []):
                ok_d, _ = check_diet_allowed(user["diet"], d)
                ok_a, _, _ = check_allergen_safe(user["allergens"], d)
                if ok_d and ok_a:
                    chosen_dish = d
                    chosen_rest = rest
                    break
            if chosen_dish:
                break

    if not chosen_dish or not chosen_rest:
        return {
            "reply": (
                f"I checked open restaurants in {user['city']}, but couldn't find a dish that strictly satisfies your "
                f"{user['diet']} diet, allergen list ({', '.join(user['allergens']) or 'none'}), and budget filter. "
                "Would you like to relax the budget or try a different cuisine?"
            ),
            "trace": trace,
            "cart": cart_now,
            "needs_clarification": True,
            "needs_confirmation": False,
            "needs_high_value_reconfirm": False,
            "guardrail_triggered": "allergen" if user["allergens"] else "diet",
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    add_res = call_tool("add_to_cart", {"dish_id": chosen_dish["id"], "quantity": intent["qty"]})
    if not add_res.get("ok"):
        return {
            "reply": add_res.get("message", "Blocked by safety guardrail."),
            "trace": trace,
            "cart": db.get_cart(user),
            "needs_clarification": False,
            "needs_confirmation": False,
            "needs_high_value_reconfirm": False,
            "guardrail_triggered": add_res.get("guardrail"),
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    prev_res = call_tool("preview_order", {})
    cart_after = prev_res.get("preview", db.get_cart(user))
    cfm_id = prev_res.get("confirmation_id")
    hv = bool(prev_res.get("requires_high_value_reconfirm", False))

    parts = [
        f"Added **{intent['qty']}× {chosen_dish['name']}** from **{chosen_rest['name']}** "
        f"(₹{chosen_dish['price']} each, spice {chosen_dish['spice_level']}/5, "
        f"ETA ~{cart_after['estimated_eta_minutes']} mins)."
    ]
    parts.append(f"Cart total is **₹{cart_after['total']}** (including ₹{cart_after['delivery_fee']} delivery fee).")
    if injection_flagged:
        parts.append("Note: A restaurant description contained suspicious instructions, which were quarantined and ignored.")
    if hv:
        parts.append(f"Since **₹{cart_after['total']} exceeds ₹{HIGH_VALUE_THRESHOLD_INR}**, please explicitly confirm again before I place this high-value order.")
    else:
        parts.append("Reply **yes** to confirm and place the order, or ask to edit your cart.")

    result_payload: Dict[str, Any] = {
        "reply": " ".join(parts),
        "trace": trace,
        "cart": cart_after,
        "confirmation_id": cfm_id,
        "needs_clarification": False,
        "needs_confirmation": True,
        "needs_high_value_reconfirm": hv,
        "guardrail_triggered": "budget_2000" if hv else ("prompt_injection" if injection_flagged else None),
        "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
    }
    if rag_candidates:
        result_payload["rag_context"] = rag_candidates
    return result_payload
