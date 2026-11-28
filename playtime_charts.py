"""Library-wide charts derived from one normalized snapshot of lifetime minutes."""
from collections import Counter
from dataclasses import dataclass
from itertools import accumulate

from library_data import Game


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
    checkpoints: tuple[tuple[int, float], ...]
    curve: tuple[tuple[float, float], ...]


def summarize(games):
    counts = Counter(game.status for game in games)
    total_titles = len(games)
    breakdown = []
    preceding = 0
    for status in ("played", "zero", "unknown"):
        count = counts[status]
        start = 100 * preceding / total_titles if total_titles else 0
        percent = 100 * count / total_titles if total_titles else 0
        breakdown.append(StatusSlice(status, count, start, percent))
        preceding += count

    played = sorted((game for game in games if game.status == "played"),
                    key=lambda game: (-game.minutes, game.title.casefold(), game.appid))
    cumulative = list(accumulate(game.minutes for game in played))
    minutes = cumulative[-1] if cumulative else 0
    checkpoints = []
    curve = []
    if played:
        size = len(played)
        milestones = sorted({min(n, size) for n in (1, 3, 10)})
        checkpoints = [(rank, 100 * cumulative[rank - 1] / minutes) for rank in milestones]
        # Keep milestones exact while bounding SVG size for very large libraries.
        ranks = sorted({i * size // 100 for i in range(1, 101)} | set(milestones))
        curve = [(0.0, 0.0)] + [(100 * rank / size, 100 * cumulative[rank - 1] / minutes)
                                for rank in ranks if rank]
    return PlaytimeCharts(tuple(breakdown), tuple(played[:10]), total_titles - counts["unknown"],
                          minutes, tuple(checkpoints), tuple(curve))
