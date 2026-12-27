"""Delivery ETA = prep_minutes + travel time from restaurant lat/lng to user address."""
from haversine import haversine, Unit
from typing import Optional


# Average delivery speed in km/h for city traffic
AVG_SPEED_KMH = 18.0
# Minimum travel time
MIN_TRAVEL_MIN = 8
# Buffer
BUFFER_MIN = 5


def travel_minutes(rest_lat: float, rest_lng: float, user_lat: float, user_lng: float) -> int:
    if rest_lat is None or rest_lng is None or user_lat is None or user_lng is None:
        return 20
    dist_km = haversine((rest_lat, rest_lng), (user_lat, user_lng), unit=Unit.KILOMETERS)
    mins = int((dist_km / AVG_SPEED_KMH) * 60) + BUFFER_MIN
    return max(MIN_TRAVEL_MIN, mins)


def delivery_eta(
    prep_minutes: int,
    rest_lat: float,
    rest_lng: float,
    user_lat: float,
    user_lng: float,
) -> int:
    return prep_minutes + travel_minutes(rest_lat, rest_lng, user_lat, user_lng)


def max_prep_for_eta(max_eta: int, rest_lat: float, rest_lng: float, user_lat: float, user_lng: float) -> int:
    """Max prep time that still keeps total ETA under max_eta."""
    travel = travel_minutes(rest_lat, rest_lng, user_lat, user_lng)
    return max(0, max_eta - travel)
