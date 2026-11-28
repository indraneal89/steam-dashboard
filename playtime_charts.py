"""Library-wide activity metrics from the current normalized snapshot."""
from collections import Counter
from dataclasses import dataclass

from library_data import Game


BUCKETS = {"tried": (1, 120, "< 2 h · tried it"), "short": (120, 600, "2–10 h"),
           "medium": (600, 3000, "10–50 h"), "long": (3000, 12000, "50–200 h"),
           "deep": (12000, None, "200 h+")}


def in_bucket(game, key):
    low, high, _ = BUCKETS[key]
    return game.minutes is not None and game.minutes >= low and (high is None or game.minutes < high)


@dataclass(frozen=True)
class StatusSlice:
    status: str
    count: int
    start: float
    percent: float


@dataclass(frozen=True)
class PlaytimeCharts:
    breakdown: tuple[StatusSlice, ...]
    ranked: tuple[Game, ...]
    known_titles: int
    known_minutes: int
    top_share: float | None
    buckets: dict
    recent: tuple[Game, ...]
    recent_minutes: int | None
    recent_count: int


def summarize(games):
    counts = Counter(game.status for game in games)
    breakdown = []
    preceding = 0
    for status in ("played", "zero", "unknown"):
        count = counts[status]
        scale = 100 / len(games) if games else 0
        breakdown.append(StatusSlice(status, count, preceding * scale, count * scale))
        preceding += count
    played = sorted((g for g in games if g.status == "played"), key=lambda g: (-g.minutes, g.title.casefold(), g.appid))
    ranked = tuple(played[:10])
    minutes = sum(g.minutes for g in played)
    buckets = {key: sum(in_bucket(g, key) for g in played) for key in BUCKETS}
    recent = sorted((g for g in games if g.minutes_2weeks), key=lambda g: (-g.minutes_2weeks, g.title.casefold(), g.appid))
    recent_total = sum(g.minutes_2weeks for g in recent) if any(g.minutes_2weeks is not None for g in games) else None
    return PlaytimeCharts(tuple(breakdown), ranked, len(games)-counts["unknown"], minutes,
                          100 * sum(g.minutes for g in ranked) / minutes if minutes else None,
                          buckets, tuple(recent[:5]), recent_total, len(recent))
