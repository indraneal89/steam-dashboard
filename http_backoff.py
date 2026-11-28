import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


def retry_delay(header):
    if not header:
        return 0
    try:
        if header.isascii() and header.isdigit():
            return min(int(header), 2**31 - 1)
        deadline = parsedate_to_datetime(header)
        return max(0, math.ceil((deadline - datetime.now(timezone.utc)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return 0
