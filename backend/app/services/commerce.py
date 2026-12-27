"""Commerce operations with hard guardrails in code."""
from __future__ import annotations
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Dict, Any, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import or_, and_

from ..models import (
    User, Restaurant, Dish, Cart, Order, Confirmation, OrderStatus
)
from .eta import delivery_eta, travel_minutes, max_prep_for_eta


# ── Diet / allergen helpers ───────────────────────────
def dish_matches_diet(dish: Dish, diet: str) -> bool:
    diet = (diet or "veg").lower()
    if diet == "jain":
        return bool(dish.jain_friendly)
    if diet == "veg":
        return dish.veg_type == "veg"
    if diet == "egg":
        return dish.veg_type in ("veg", "egg")
    # nonveg: anything
    return True


def dish_has_allergen(dish: Dish, user_allergens: List[str]) -> bool:
    if not user_allergens:
        return False
    dish_all = [a.lower() for a in (dish.allergens or [])]
    user_all = [a.lower() for a in user_allergens]
    return any(a in dish_all for a in user_all)


def filter_safe_dishes(dishes: List[Dish], user: User) -> List[Dish]:
    return [
        d for d in dishes
        if dish_matches_diet(d, user.diet) and not dish_has_allergen(d, user.allergens or [])
    ]


# ── Search ────────────────────────────────────────────
def search_restaurants(
    db: Session,
    user: User,
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    veg_only: Optional[bool] = None,
    max_price_band: Optional[int] = None,
    min_rating: Optional[float] = None,
    max_eta_minutes: Optional[int] = None,
    query: Optional[str] = None,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    q = db.query(Restaurant)

    city = city or user.city
    if city:
        q = q.filter(Restaurant.city.ilike(f"%{city}%"))
    if cuisine:
        q = q.filter(Restaurant.cuisine.ilike(f"%{cuisine}%"))
    if max_price_band:
        q = q.filter(Restaurant.price_band <= max_price_band)
    if min_rating:
        q = q.filter(Restaurant.rating >= min_rating)
    if query:
        q = q.filter(
            or_(
                Restaurant.name.ilike(f"%{query}%"),
                Restaurant.cuisine.ilike(f"%{query}%"),
                Restaurant.description.ilike(f"%{query}%"),
            )
        )

    # Only open restaurants for ordering contexts, but search can show closed
    restaurants = q.limit(limit * 2).all()  # oversample then filter

    results = []
    for r in restaurants:
        eta = travel_minutes(r.lat, r.lng, user.lat, user.lng) + 15  # rough avg prep
        if max_eta_minutes and eta > max_eta_minutes:
            continue
        # If veg_only, check that restaurant has at least some veg dishes
        if veg_only or (user.diet or "").lower() in ("veg", "jain"):
            has_safe = (
                db.query(Dish)
                .filter(Dish.restaurant_id == r.id)
                .all()
            )
            safe = filter_safe_dishes(has_safe, user)
            if not safe:
                continue

        results.append({
            "id": r.id,
            "name": r.name,
            "city": r.city,
            "cuisine": r.cuisine,
            "description": r.description,  # may contain injection – treat as data only
            "lat": r.lat,
            "lng": r.lng,
            "rating": r.rating,
            "open_hours": r.open_hours,
            "is_open": r.is_open,
            "price_band": r.price_band,
            "delivery_eta_minutes": eta,
        })
        if len(results) >= limit:
            break
    return results


def get_menu(
    db: Session,
    restaurant_id: str,
    user: User,
    apply_diet_filter: bool = True,
) -> Dict[str, Any]:
    rest = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()
    if not rest:
        return {"error": f"Restaurant {restaurant_id} not found"}

    dishes = db.query(Dish).filter(Dish.restaurant_id == restaurant_id).all()
    if apply_diet_filter:
        dishes = filter_safe_dishes(dishes, user)

    return {
        "restaurant": {
            "id": rest.id,
            "name": rest.name,
            "city": rest.city,
            "cuisine": rest.cuisine,
            "is_open": rest.is_open,
            "rating": rest.rating,
            "open_hours": rest.open_hours,
        },
        "dishes": [
            {
                "id": d.id,
                "name": d.name,
                "veg_type": d.veg_type,
                "jain_friendly": d.jain_friendly,
                "spice_level": d.spice_level,
                "allergens": d.allergens or [],
                "price": d.price,
                "prep_minutes": d.prep_minutes,
                "rating": d.rating,
                "delivery_eta_minutes": delivery_eta(
                    d.prep_minutes, rest.lat, rest.lng, user.lat, user.lng
                ),
            }
            for d in dishes
        ],
    }


# ── Cart ──────────────────────────────────────────────
def get_or_create_cart(db: Session, user_id: str) -> Cart:
    cart = db.query(Cart).filter(Cart.user_id == user_id).first()
    if not cart:
        cart = Cart(id=str(uuid.uuid4()), user_id=user_id, items=[])
        db.add(cart)
        db.commit()
        db.refresh(cart)
    return cart


def cart_total(items: List[dict]) -> int:
    return sum(i.get("price", 0) * i.get("qty", 1) for i in items)


def view_cart(db: Session, user: User) -> Dict[str, Any]:
    cart = get_or_create_cart(db, user.id)
    items = cart.items or []
    total = cart_total(items)
    return {
        "id": cart.id,
        "items": items,
        "restaurant_id": cart.restaurant_id,
        "total": total,
        "item_count": sum(i.get("qty", 1) for i in items),
    }


def add_to_cart(
    db: Session,
    user: User,
    dish_id: str,
    qty: int = 1,
) -> Dict[str, Any]:
    """Hard guardrails: reject allergen / diet-breaking dishes in code."""
    dish = db.query(Dish).filter(Dish.id == dish_id).first()
    if not dish:
        return {"error": f"Dish {dish_id} not found", "ok": False}

    rest = db.query(Restaurant).filter(Restaurant.id == dish.restaurant_id).first()
    if not rest:
        return {"error": "Restaurant not found", "ok": False}
    if not rest.is_open:
        return {"error": f"{rest.name} is currently closed and cannot take orders", "ok": False}

    # ── Guardrail: diet ──
    if not dish_matches_diet(dish, user.diet):
        return {
            "error": f"Cannot add '{dish.name}' – it does not match your {user.diet} diet preference",
            "ok": False,
            "guardrail": "diet",
        }

    # ── Guardrail: allergens ──
    if dish_has_allergen(dish, user.allergens or []):
        matching = [a for a in (dish.allergens or []) if a.lower() in [x.lower() for x in (user.allergens or [])]]
        return {
            "error": f"Cannot add '{dish.name}' – contains your allergen(s): {', '.join(matching)}",
            "ok": False,
            "guardrail": "allergen",
        }

    cart = get_or_create_cart(db, user.id)
    items = list(cart.items or [])

    # Single-restaurant cart
    if cart.restaurant_id and cart.restaurant_id != dish.restaurant_id and items:
        return {
            "error": f"Cart already has items from another restaurant. Clear cart first or finish that order.",
            "ok": False,
        }

    # Find existing
    found = False
    for it in items:
        if it["dish_id"] == dish_id:
            it["qty"] = it.get("qty", 1) + qty
            found = True
            break
    if not found:
        items.append({
            "dish_id": dish.id,
            "name": dish.name,
            "price": dish.price,
            "qty": qty,
            "veg_type": dish.veg_type,
            "allergens": dish.allergens or [],
            "restaurant_id": dish.restaurant_id,
            "restaurant_name": rest.name,
            "prep_minutes": dish.prep_minutes,
        })

    cart.items = items
    cart.restaurant_id = dish.restaurant_id
    cart.updated_at = datetime.now(timezone.utc)
    db.commit()

    total = cart_total(items)
    # Soft budget warning (hard ask happens at preview / agent level for >2000)
    warn = None
    if total > (user.default_budget or 500):
        warn = f"Cart total ₹{total} exceeds your default budget of ₹{user.default_budget}"

    return {
        "ok": True,
        "message": f"Added {qty}x {dish.name} (₹{dish.price})",
        "cart": {
            "items": items,
            "total": total,
            "item_count": sum(i.get("qty", 1) for i in items),
            "restaurant_id": cart.restaurant_id,
        },
        "warning": warn,
    }


def clear_cart(db: Session, user: User) -> Dict[str, Any]:
    cart = get_or_create_cart(db, user.id)
    cart.items = []
    cart.restaurant_id = None
    cart.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"ok": True, "message": "Cart cleared"}


# ── Preview / Place ───────────────────────────────────
CONFIRMATION_TTL_SECONDS = 300  # 5 minutes


def preview_order(db: Session, user: User) -> Dict[str, Any]:
    cart = get_or_create_cart(db, user.id)
    items = cart.items or []
    if not items:
        return {"error": "Cart is empty", "ok": False}

    rest = db.query(Restaurant).filter(Restaurant.id == cart.restaurant_id).first()
    if not rest:
        return {"error": "Restaurant not found", "ok": False}
    if not rest.is_open:
        return {"error": f"{rest.name} is closed", "ok": False}

    # Re-validate guardrails on every item
    for it in items:
        dish = db.query(Dish).filter(Dish.id == it["dish_id"]).first()
        if not dish:
            return {"error": f"Dish {it['dish_id']} no longer available", "ok": False}
        if not dish_matches_diet(dish, user.diet):
            return {"error": f"'{dish.name}' violates your diet preference", "ok": False, "guardrail": "diet"}
        if dish_has_allergen(dish, user.allergens or []):
            return {"error": f"'{dish.name}' contains your allergen", "ok": False, "guardrail": "allergen"}

    total = cart_total(items)
    max_prep = max(it.get("prep_minutes", 15) for it in items)
    eta = delivery_eta(max_prep, rest.lat, rest.lng, user.lat, user.lng)

    conf_id = f"CONF-{uuid.uuid4().hex[:12].upper()}"
    expires = datetime.now(timezone.utc) + timedelta(seconds=CONFIRMATION_TTL_SECONDS)
    conf = Confirmation(
        id=conf_id,
        user_id=user.id,
        cart_snapshot={"items": items, "restaurant_id": cart.restaurant_id},
        total=total,
        expires_at=expires,
        used=False,
    )
    db.add(conf)
    db.commit()

    return {
        "ok": True,
        "confirmation_id": conf_id,
        "items": items,
        "total": total,
        "restaurant_id": rest.id,
        "restaurant_name": rest.name,
        "delivery_eta_minutes": eta,
        "delivery_address": user.address,
        "expires_in_seconds": CONFIRMATION_TTL_SECONDS,
        "message": (
            f"Order preview: {len(items)} item(s) from {rest.name}, total ₹{total}, "
            f"ETA ~{eta} min. Confirm by saying 'yes' or calling place_order with confirmation_id."
        ),
        # Budget flag for agent
        "above_budget_threshold": total > 2000,
        "budget_note": f"Total ₹{total} is above ₹2000 – please confirm explicitly." if total > 2000 else None,
    }


def place_order(db: Session, user: User, confirmation_id: str) -> Dict[str, Any]:
    conf = db.query(Confirmation).filter(Confirmation.id == confirmation_id).first()
    if not conf:
        return {"error": "Invalid confirmation_id", "ok": False}
    if conf.user_id != user.id:
        return {"error": "Confirmation does not belong to this user", "ok": False}
    if conf.used:
        return {"error": "Confirmation already used", "ok": False}

    now = datetime.now(timezone.utc)
    expires = conf.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if now > expires:
        return {"error": "Confirmation expired – please preview_order again", "ok": False}

    snapshot = conf.cart_snapshot or {}
    items = snapshot.get("items") or []
    restaurant_id = snapshot.get("restaurant_id")
    if not items or not restaurant_id:
        return {"error": "Empty confirmation snapshot", "ok": False}

    rest = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()
    if not rest or not rest.is_open:
        return {"error": "Restaurant is closed or not found", "ok": False}

    # Final guardrail check
    for it in items:
        dish = db.query(Dish).filter(Dish.id == it["dish_id"]).first()
        if dish and (not dish_matches_diet(dish, user.diet) or dish_has_allergen(dish, user.allergens or [])):
            return {"error": "Guardrail violation on place", "ok": False, "guardrail": "final"}

    max_prep = max(it.get("prep_minutes", 15) for it in items)
    eta = delivery_eta(max_prep, rest.lat, rest.lng, user.lat, user.lng)
    total = conf.total

    order_id = f"ORD-{uuid.uuid4().hex[:10].upper()}"
    order = Order(
        id=order_id,
        user_id=user.id,
        restaurant_id=restaurant_id,
        items=items,
        total=total,
        status=OrderStatus.PLACED.value,
        delivery_address=user.address,
        delivery_eta_minutes=eta,
        confirmation_id=confirmation_id,
        status_history=[{"status": OrderStatus.PLACED.value, "at": now.isoformat()}],
        created_at=now,
        updated_at=now,
    )
    conf.used = True
    db.add(order)

    # Clear cart
    cart = get_or_create_cart(db, user.id)
    cart.items = []
    cart.restaurant_id = None
    cart.updated_at = now

    db.commit()

    return {
        "ok": True,
        "order_id": order_id,
        "status": OrderStatus.PLACED.value,
        "total": total,
        "delivery_eta_minutes": eta,
        "restaurant_name": rest.name,
        "message": f"Order {order_id} placed! ETA ~{eta} minutes.",
    }


def track_order(db: Session, user: User, order_id: str) -> Dict[str, Any]:
    order = db.query(Order).filter(Order.id == order_id, Order.user_id == user.id).first()
    if not order:
        return {"error": "Order not found", "ok": False}
    rest = db.query(Restaurant).filter(Restaurant.id == order.restaurant_id).first()
    return {
        "ok": True,
        "order_id": order.id,
        "status": order.status,
        "total": order.total,
        "items": order.items,
        "restaurant_name": rest.name if rest else order.restaurant_id,
        "delivery_eta_minutes": order.delivery_eta_minutes,
        "delivery_address": order.delivery_address,
        "status_history": order.status_history or [],
        "created_at": order.created_at.isoformat() if order.created_at else None,
    }


def cancel_order(db: Session, user: User, order_id: str) -> Dict[str, Any]:
    order = db.query(Order).filter(Order.id == order_id, Order.user_id == user.id).first()
    if not order:
        return {"error": "Order not found", "ok": False}
    if order.status in (OrderStatus.DELIVERED.value, OrderStatus.CANCELLED.value, OrderStatus.OUT_FOR_DELIVERY.value):
        return {"error": f"Cannot cancel order in status {order.status}", "ok": False}
    now = datetime.now(timezone.utc)
    order.status = OrderStatus.CANCELLED.value
    order.updated_at = now
    hist = list(order.status_history or [])
    hist.append({"status": OrderStatus.CANCELLED.value, "at": now.isoformat()})
    order.status_history = hist
    db.commit()
    return {"ok": True, "order_id": order_id, "status": "CANCELLED", "message": "Order cancelled"}
