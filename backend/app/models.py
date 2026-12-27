from sqlalchemy import (
    Column, String, Integer, Float, Boolean, Text, DateTime, ForeignKey, JSON, Enum as SAEnum
)
from sqlalchemy.orm import relationship
from datetime import datetime, timezone
import enum
from .database import Base


class DietType(str, enum.Enum):
    veg = "veg"
    nonveg = "nonveg"
    jain = "jain"
    egg = "egg"  # for dish veg_type


class OrderStatus(str, enum.Enum):
    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    PREPARING = "PREPARING"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class User(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True)
    email = Column(String, unique=True, index=True, nullable=False)
    password_hash = Column(String, nullable=False)
    name = Column(String, default="")
    city = Column(String, default="Bengaluru")
    address = Column(String, default="")
    lat = Column(Float, default=12.9716)
    lng = Column(Float, default=77.5946)
    diet = Column(String, default="veg")  # veg | nonveg | jain
    allergens = Column(JSON, default=list)  # list of strings
    default_budget = Column(Integer, default=500)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    carts = relationship("Cart", back_populates="user")
    orders = relationship("Order", back_populates="user")


class Restaurant(Base):
    __tablename__ = "restaurants"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    city = Column(String, index=True)
    cuisine = Column(String, index=True)
    description = Column(Text, default="")
    lat = Column(Float)
    lng = Column(Float)
    rating = Column(Float, default=4.0)
    open_hours = Column(String, default="10:00-23:00")
    is_open = Column(Boolean, default=True)
    price_band = Column(Integer, default=2)

    dishes = relationship("Dish", back_populates="restaurant")


class Dish(Base):
    __tablename__ = "dishes"

    id = Column(String, primary_key=True)
    restaurant_id = Column(String, ForeignKey("restaurants.id"), index=True)
    name = Column(String, nullable=False)
    veg_type = Column(String, default="veg")  # veg | egg | nonveg
    jain_friendly = Column(Boolean, default=False)
    spice_level = Column(Integer, default=3)
    allergens = Column(JSON, default=list)
    price = Column(Integer)
    prep_minutes = Column(Integer, default=15)
    rating = Column(Float, default=4.0)

    restaurant = relationship("Restaurant", back_populates="dishes")


class Cart(Base):
    __tablename__ = "carts"

    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id"), index=True)
    restaurant_id = Column(String, ForeignKey("restaurants.id"), nullable=True)
    items = Column(JSON, default=list)  # [{dish_id, name, price, qty, ...}]
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    user = relationship("User", back_populates="carts")


class Order(Base):
    __tablename__ = "orders"

    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id"), index=True)
    restaurant_id = Column(String, ForeignKey("restaurants.id"))
    items = Column(JSON, default=list)
    total = Column(Integer)
    status = Column(String, default=OrderStatus.PLACED.value)
    delivery_address = Column(String, default="")
    delivery_eta_minutes = Column(Integer, default=30)
    confirmation_id = Column(String, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    status_history = Column(JSON, default=list)

    user = relationship("User", back_populates="orders")


class Confirmation(Base):
    """Short-lived confirmation tokens from preview_order."""
    __tablename__ = "confirmations"

    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id"), index=True)
    cart_snapshot = Column(JSON)
    total = Column(Integer)
    expires_at = Column(DateTime)
    used = Column(Boolean, default=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
