from pydantic import BaseModel, Field, EmailStr
from typing import Optional, List, Any
from datetime import datetime


# ── Auth ──────────────────────────────────────────────
class SignupRequest(BaseModel):
    email: str
    password: str
    name: Optional[str] = ""
    city: Optional[str] = "Bengaluru"
    address: Optional[str] = ""
    lat: Optional[float] = 12.9716
    lng: Optional[float] = 77.5946
    diet: Optional[str] = "veg"
    allergens: Optional[List[str]] = []
    default_budget: Optional[int] = 500


class LoginRequest(BaseModel):
    email: str
    password: str


class TokenResponse(BaseModel):
    token: str
    user_id: str
    email: str
    name: str
    diet: str
    allergens: List[str]
    city: str
    default_budget: int


class ProfileUpdate(BaseModel):
    name: Optional[str] = None
    city: Optional[str] = None
    address: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    diet: Optional[str] = None
    allergens: Optional[List[str]] = None
    default_budget: Optional[int] = None


# ── Eval token (required contract) ────────────────────
class EvalTokenRequest(BaseModel):
    diet: str = "veg"
    allergens: List[str] = []
    city: str = "Bengaluru"
    budget: int = 500
    address: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None


class EvalTokenResponse(BaseModel):
    token: str
    user_id: str


# ── Commerce ──────────────────────────────────────────
class RestaurantOut(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str
    lat: float
    lng: float
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    delivery_eta_minutes: Optional[int] = None

    class Config:
        from_attributes = True


class DishOut(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: List[str]
    price: int
    prep_minutes: int
    rating: float

    class Config:
        from_attributes = True


class CartItem(BaseModel):
    dish_id: str
    name: str
    price: int
    qty: int
    veg_type: str = "veg"
    allergens: List[str] = []
    restaurant_id: str = ""
    restaurant_name: str = ""


class CartOut(BaseModel):
    id: str
    items: List[CartItem]
    restaurant_id: Optional[str] = None
    total: int = 0
    item_count: int = 0


class OrderOut(BaseModel):
    id: str
    restaurant_id: str
    items: List[Any]
    total: int
    status: str
    delivery_address: str
    delivery_eta_minutes: int
    created_at: datetime
    status_history: List[Any] = []

    class Config:
        from_attributes = True


class PreviewOrderOut(BaseModel):
    confirmation_id: str
    items: List[CartItem]
    total: int
    restaurant_id: Optional[str]
    restaurant_name: Optional[str] = None
    delivery_eta_minutes: int
    expires_in_seconds: int = 300
    message: str = "Confirm by saying yes or calling place_order with this confirmation_id"


class PlaceOrderRequest(BaseModel):
    confirmation_id: str


class AddToCartRequest(BaseModel):
    dish_id: str
    qty: int = 1


class SearchRestaurantsRequest(BaseModel):
    city: Optional[str] = None
    cuisine: Optional[str] = None
    veg_only: Optional[bool] = None
    max_price_band: Optional[int] = None
    min_rating: Optional[float] = None
    max_eta_minutes: Optional[int] = None
    query: Optional[str] = None
    limit: int = 20


# ── Agent chat ────────────────────────────────────────
class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: str
    history: Optional[List[ChatMessage]] = []


class ChatResponse(BaseModel):
    reply: str
    tool_calls: List[Any] = []
    cart: Optional[CartOut] = None
    needs_confirmation: bool = False
    confirmation_id: Optional[str] = None
