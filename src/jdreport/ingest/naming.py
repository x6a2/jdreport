"""The date window a shop export's file name carries.

JD's exports are named after the range they cover, in two shapes:

    订单明细信息--2026-09-24-00-00-00-TO-2026-10-24-23-59-59--109999999999.xlsx
    sales_2026-09-24_2026-10-24.xlsx

Reading the window off the name means the user does not have to retype dates that are
already in front of them; the pattern is deliberately strict so a file that merely
*contains* a date (a service export named after the moment it was pulled) yields nothing.
"""

from __future__ import annotations

import re

# --2026-09-24-00-00-00-TO-2026-10-24-23-59-59--
_JD_RANGE = re.compile(
    r"(\d{4}-\d{2}-\d{2})-\d{2}-\d{2}-\d{2}-TO-(\d{4}-\d{2}-\d{2})-\d{2}-\d{2}-\d{2}"
)
# sales_2026-09-24_2026-10-24
_PLAIN_RANGE = re.compile(r"(\d{4}-\d{2}-\d{2})[_~](\d{4}-\d{2}-\d{2})")


def filename_window(name: str) -> tuple[str, str] | None:
    """The inclusive window in an export's file name as ISO dates, or ``None``."""
    text = str(name)
    for pattern in (_JD_RANGE, _PLAIN_RANGE):
        match = pattern.search(text)
        if match is None:
            continue
        start, end = match.group(1), match.group(2)
        if start <= end:  # ISO dates sort the way the calendar does
            return start, end
    return None
