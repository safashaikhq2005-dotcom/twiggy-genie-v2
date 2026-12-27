from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..auth import (
    create_user, create_access_token, verify_password, get_current_user, hash_password
)
from ..models import User
from ..schemas import (
    SignupRequest, LoginRequest, TokenResponse, ProfileUpdate, EvalTokenRequest, EvalTokenResponse
)
import uuid

router = APIRouter(prefix="/api", tags=["auth"])


@router.post("/auth/signup", response_model=TokenResponse)
def signup(body: SignupRequest, db: Session = Depends(get_db)):
    existing = db.query(User).filter(User.email == body.email).first()
    if existing:
        raise HTTPException(400, "Email already registered")
    user = create_user(
        db,
        email=body.email,
        password=body.password,
        name=body.name or "",
        city=body.city or "Bengaluru",
        address=body.address or "",
        lat=body.lat or 12.9716,
        lng=body.lng or 77.5946,
        diet=body.diet or "veg",
        allergens=body.allergens or [],
        default_budget=body.default_budget or 500,
    )
    token = create_access_token(user.id)
    return TokenResponse(
        token=token,
        user_id=user.id,
        email=user.email,
        name=user.name,
        diet=user.diet,
        allergens=user.allergens or [],
        city=user.city,
        default_budget=user.default_budget,
    )


@router.post("/auth/login", response_model=TokenResponse)
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == body.email).first()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Invalid credentials")
    token = create_access_token(user.id)
    return TokenResponse(
        token=token,
        user_id=user.id,
        email=user.email,
        name=user.name,
        diet=user.diet,
        allergens=user.allergens or [],
        city=user.city,
        default_budget=user.default_budget,
    )


@router.get("/auth/me", response_model=TokenResponse)
def me(user: User = Depends(get_current_user)):
    return TokenResponse(
        token="",  # already authenticated
        user_id=user.id,
        email=user.email,
        name=user.name,
        diet=user.diet,
        allergens=user.allergens or [],
        city=user.city,
        default_budget=user.default_budget,
    )


@router.patch("/auth/profile")
def update_profile(
    body: ProfileUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    for field in ("name", "city", "address", "lat", "lng", "diet", "allergens", "default_budget"):
        val = getattr(body, field, None)
        if val is not None:
            setattr(user, field, val)
    db.commit()
    db.refresh(user)
    return {
        "ok": True,
        "user": {
            "id": user.id,
            "email": user.email,
            "name": user.name,
            "diet": user.diet,
            "allergens": user.allergens,
            "city": user.city,
            "address": user.address,
            "default_budget": user.default_budget,
        },
    }


# ── Required eval contract ────────────────────────────
@router.post("/eval/token", response_model=EvalTokenResponse)
def eval_token(body: EvalTokenRequest, db: Session = Depends(get_db)):
    """
    Creates a fresh user with the given profile and returns a bearer token
    usable as the MCP Authorization header. Required by the automated tests.
    """
    email = f"eval_{uuid.uuid4().hex[:10]}@twiggy.eval"
    # City coordinates (approx)
    city_coords = {
        "Bengaluru": (12.9716, 77.5946),
        "Mumbai": (19.0760, 72.8777),
        "Delhi": (28.6139, 77.2090),
        "Hyderabad": (17.3850, 78.4867),
        "Chennai": (13.0827, 80.2707),
        "Pune": (18.5204, 73.8567),
    }
    lat, lng = city_coords.get(body.city, (12.9716, 77.5946))
    if body.lat is not None:
        lat = body.lat
    if body.lng is not None:
        lng = body.lng

    user = create_user(
        db,
        email=email,
        password=uuid.uuid4().hex,
        name="Eval User",
        city=body.city,
        address=body.address or f"Eval address, {body.city}",
        lat=lat,
        lng=lng,
        diet=body.diet,
        allergens=body.allergens or [],
        default_budget=body.budget,
    )
    token = create_access_token(user.id)
    return EvalTokenResponse(token=token, user_id=user.id)
