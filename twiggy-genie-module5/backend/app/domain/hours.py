import re
from datetime import datetime

from app.domain.clock import IST

_HOURS = re.compile(r"^(\d\d):(\d\d)-(\d\d):(\d\d)$")


def within_hours(open_hours: str, now: datetime) -> bool:
    """Is `now` (converted to IST) inside 'HH:MM-HH:MM'? The start is included, the end is not.
    A window that ends before it starts (18:00-02:00) runs past midnight.
    Anything unparseable, or a window with equal start and end, counts as closed (fail closed)."""
    match = _HOURS.match(open_hours or "")
    if not match:
        return False
    h1, m1, h2, m2 = map(int, match.groups())
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59:
        return False
    start, end = h1 * 60 + m1, h2 * 60 + m2
    if start == end:
        return False
    local = now.astimezone(IST)
    minute = local.hour * 60 + local.minute
    return start <= minute < end if start < end else (minute >= start or minute < end)


def is_open_now(is_open_flag: bool, open_hours: str, now: datetime, enforce_hours: bool) -> bool:
    """`is_open` is the dataset's own closed flag and always applies. Hours apply only when enforced
    (see the opening-hours decision: no restaurant is inside its hours from 02:00 to 09:59)."""
    if not is_open_flag:
        return False
    return within_hours(open_hours, now) if enforce_hours else True
