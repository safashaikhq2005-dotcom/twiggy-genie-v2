"""Background order status advancement simulator."""
import asyncio
import logging
from datetime import datetime, timezone
from sqlalchemy.orm import Session

from ..database import SessionLocal
from ..models import Order, OrderStatus

logger = logging.getLogger(__name__)

# Status progression and approximate delays (seconds) for demo
PROGRESSION = [
    (OrderStatus.PLACED, OrderStatus.ACCEPTED, 15),
    (OrderStatus.ACCEPTED, OrderStatus.PREPARING, 20),
    (OrderStatus.PREPARING, OrderStatus.OUT_FOR_DELIVERY, 40),
    (OrderStatus.OUT_FOR_DELIVERY, OrderStatus.DELIVERED, 60),
]


async def advance_orders_loop(interval: float = 10.0):
    """Periodically advance order statuses."""
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception as e:
            logger.exception("Order simulator error: %s", e)
        await asyncio.sleep(interval)


def _tick():
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        active = (
            db.query(Order)
            .filter(Order.status.notin_([OrderStatus.DELIVERED.value, OrderStatus.CANCELLED.value]))
            .all()
        )
        for order in active:
            history = order.status_history or []
            last_change = order.updated_at
            if last_change and last_change.tzinfo is None:
                last_change = last_change.replace(tzinfo=timezone.utc)
            elapsed = (now - last_change).total_seconds() if last_change else 999

            for current, nxt, delay in PROGRESSION:
                if order.status == current.value and elapsed >= delay:
                    order.status = nxt.value
                    order.updated_at = now
                    history.append({"status": nxt.value, "at": now.isoformat()})
                    order.status_history = history
                    db.commit()
                    logger.info("Order %s → %s", order.id, nxt.value)
                    break
    finally:
        db.close()
