from datetime import datetime, timezone


def duration(minutes):
    if minutes is None:
        return "—"
    return f"{minutes:,} min" if minutes < 60 else f"{minutes / 60:,.1f} h"


def relative(stamp, now):
    seconds = max(0, int(now.timestamp() - stamp.timestamp()))
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    days = seconds // 86400
    return f"{days} day{'s' if days != 1 else ''} ago"


def from_stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc)
