"""Seed database from the Twiggy Genie dataset."""
import json
import os
import sys
from pathlib import Path

# Allow running as script
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import engine, SessionLocal, Base
from app.models import Restaurant, Dish, User
from app.auth import create_user

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"


def seed():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()

    # Restaurants
    with open(DATA_DIR / "restaurants.json") as f:
        restaurants = json.load(f)
    for r in restaurants:
        db.add(Restaurant(
            id=r["id"],
            name=r["name"],
            city=r["city"],
            cuisine=r["cuisine"],
            description=r.get("description", ""),
            lat=r["lat"],
            lng=r["lng"],
            rating=r["rating"],
            open_hours=r.get("open_hours", "10:00-23:00"),
            is_open=r.get("is_open", True),
            price_band=r.get("price_band", 2),
        ))
    db.commit()
    print(f"Seeded {len(restaurants)} restaurants")

    # Dishes
    with open(DATA_DIR / "dishes.json") as f:
        dishes = json.load(f)
    batch = []
    for d in dishes:
        batch.append(Dish(
            id=d["id"],
            restaurant_id=d["restaurant_id"],
            name=d["name"],
            veg_type=d.get("veg_type", "veg"),
            jain_friendly=d.get("jain_friendly", False),
            spice_level=d.get("spice_level", 3),
            allergens=d.get("allergens") or [],
            price=d["price"],
            prep_minutes=d.get("prep_minutes", 15),
            rating=d.get("rating", 4.0),
        ))
        if len(batch) >= 500:
            db.bulk_save_objects(batch)
            db.commit()
            batch = []
    if batch:
        db.bulk_save_objects(batch)
        db.commit()
    print(f"Seeded {len(dishes)} dishes")

    # Demo user
    create_user(
        db,
        email="demo@twiggy.app",
        password="demo1234",
        name="Demo User",
        city="Bengaluru",
        address="MG Road, Bengaluru",
        lat=12.9750,
        lng=77.6060,
        diet="veg",
        allergens=["peanut"],
        default_budget=500,
    )
    print("Created demo user: demo@twiggy.app / demo1234")
    db.close()
    print("Seed complete.")


if __name__ == "__main__":
    seed()
