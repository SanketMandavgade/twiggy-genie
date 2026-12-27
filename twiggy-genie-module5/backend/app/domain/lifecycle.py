"""The order lifecycle. The status is never stored: it is a pure function of when the order was placed and
what time it is now, so it is deterministic and needs no background worker.

    PLACED            at 0
    ACCEPTED          1 minute after placing
    PREPARING         3 minutes after placing
    OUT_FOR_DELIVERY  when the slowest dish is ready (prep_minutes)
    DELIVERED         at the order's ETA (prep + travel)

`speed` compresses time (60 means one real second counts as one minute); the default is real time.
CANCELLED sits outside this chain: an order can be cancelled only while it is PLACED or ACCEPTED.
"""
from datetime import datetime, timedelta

CHAIN = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
CANCELLABLE = frozenset({"PLACED", "ACCEPTED"})
ACCEPTED_AFTER, PREPARING_AFTER = 1, 3  # minutes


def offsets(prep_minutes: int, eta_minutes: int) -> dict[str, float]:
    """Minutes after placing at which each status begins. Kept strictly increasing even for tiny prep/eta values."""
    out = max(prep_minutes, PREPARING_AFTER + 1)
    return {"PLACED": 0, "ACCEPTED": ACCEPTED_AFTER, "PREPARING": PREPARING_AFTER,
            "OUT_FOR_DELIVERY": out, "DELIVERED": max(eta_minutes, out + 1)}


def timeline(placed_at: datetime, prep_minutes: int, eta_minutes: int, speed: float = 1.0) -> list[dict]:
    steps = offsets(prep_minutes, eta_minutes)
    return [{"status": s, "at": placed_at + timedelta(minutes=steps[s] / speed)} for s in CHAIN]


def status_at(placed_at: datetime, now: datetime, prep_minutes: int, eta_minutes: int, speed: float = 1.0,
              cancelled_at: datetime | None = None) -> str:
    if cancelled_at is not None:
        return "CANCELLED"
    current = "PLACED"
    for step in timeline(placed_at, prep_minutes, eta_minutes, speed):
        if now >= step["at"]:
            current = step["status"]
    return current
