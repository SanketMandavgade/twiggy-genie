from collections.abc import Callable
from datetime import datetime, timedelta, timezone

# India has no daylight saving, so a fixed offset is exact and needs no tz database in the container.
IST = timezone(timedelta(hours=5, minutes=30), "IST")

Clock = Callable[[], datetime]


def system_clock() -> datetime:
    return datetime.now(IST)
