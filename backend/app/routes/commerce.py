from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from typing import Optional, List

from ..database import get_db
from ..auth import get_current_user
from ..models import User, Restaurant, Dish, Order
from ..schemas import (
    RestaurantOut, DishOut, CartOut, OrderOut, AddToCartRequest, PlaceOrderRequest
)
from ..services import commerce as svc

router = APIRouter(prefix="/api", tags=["commerce"])


@router.get("/restaurants")
def list_restaurants(
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    veg_only: Optional[bool] = None,
    max_price_band: Optional[int] = None,
    min_rating: Optional[float] = None,
    max_eta_minutes: Optional[int] = None,
    query: Optional[str] = None,
    limit: int = Query(20, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return svc.search_restaurants(
        db, user,
        city=city, cuisine=cuisine, veg_only=veg_only,
        max_price_band=max_price_band, min_rating=min_rating,
        max_eta_minutes=max_eta_minutes, query=query, limit=limit,
    )


@router.get("/restaurants/{restaurant_id}/menu")
def restaurant_menu(
    restaurant_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = svc.get_menu(db, restaurant_id, user)
    if "error" in result:
        raise HTTPException(404, result["error"])
    return result


@router.get("/cart")
def get_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.view_cart(db, user)


@router.post("/cart/add")
def cart_add(
    body: AddToCartRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = svc.add_to_cart(db, user, body.dish_id, body.qty)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Failed"))
    return result


@router.delete("/cart")
def cart_clear(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.clear_cart(db, user)


@router.post("/orders/preview")
def order_preview(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    result = svc.preview_order(db, user)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Failed"))
    return result


@router.post("/orders/place")
def order_place(
    body: PlaceOrderRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = svc.place_order(db, user, body.confirmation_id)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Failed"))
    return result


@router.get("/orders/{order_id}")
def order_track(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = svc.track_order(db, user, order_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "Not found"))
    return result


@router.post("/orders/{order_id}/cancel")
def order_cancel(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = svc.cancel_order(db, user, order_id)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Failed"))
    return result


@router.get("/orders")
def list_orders(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    orders = (
        db.query(Order)
        .filter(Order.user_id == user.id)
        .order_by(Order.created_at.desc())
        .limit(20)
        .all()
    )
    return [
        {
            "id": o.id,
            "status": o.status,
            "total": o.total,
            "restaurant_id": o.restaurant_id,
            "items": o.items,
            "created_at": o.created_at.isoformat() if o.created_at else None,
            "delivery_eta_minutes": o.delivery_eta_minutes,
        }
        for o in orders
    ]
