from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from library_data import DEMO_GAMES, Game
from store_genres import GenreInfo, PENDING, UNCATEGORIZED, UNAVAILABLE


SPECIAL = {"@none": "Uncategorized", "@pending": "Pending", "@unavailable": "Unavailable"}
STATE_KEYS = {"uncategorized": "@none", "pending": "@pending", "unavailable": "@unavailable"}


def options_for(info):
    if info.state == "known":
        return [("g:" + name.casefold(), name) for name in info.labels]
    key = STATE_KEYS[info.state]
    return [(key, SPECIAL[key])]


@dataclass(frozen=True)
class GenreBar:
    key: str
    label: str
    played: int
    unplayed: int
    unknown: int

    @property
    def known(self):
        return self.played + self.unplayed

    @property
    def total(self):
        return self.known + self.unknown

    @property
    def unplayed_share(self):
        return 100 * self.unplayed / self.known if self.known else None


@dataclass
class GenreView:
    by_id: dict
    options: list
    coverage: Counter
    bars: list[GenreBar]
    note: str


def genre_view(games, provider):
    # Only IDs reach the Store client. Prioritize unplayed titles, then the most-played.
    ordered = sorted(games, key=lambda g: (g.minutes != 0, g.minutes is None, -(g.minutes or 0), g.appid))
    records, note = provider.snapshot([game.appid for game in ordered])
    labels = {}
    coverage = Counter()
    by_genre = defaultdict(Counter)
    for game in games:
        info = records[game.appid]
        coverage[info.state] += 1
        if info.state == "known":
            for key, name in dict(options_for(info)).items():
                labels[key] = name
                by_genre[key][game.status] += 1
    options = sorted(labels.items(), key=lambda pair: pair[1].casefold()) + list(SPECIAL.items())
    bars = [GenreBar(key, labels[key], counts["played"], counts["zero"], counts["unknown"])
            for key, counts in by_genre.items()]
    bars.sort(key=lambda bar: (-bar.total, bar.label.casefold()))
    return GenreView(records, options, coverage, bars, note)

def match_genres(games, view, selected):
    if not selected:
        return games
    wanted = set(selected)
    return [g for g in games if any(key in wanted for key, _ in options_for(view.by_id[g.appid]))]


DEMO_LIBRARY = (*DEMO_GAMES, Game(105, "Amber Relay", 0), Game(106, "Lantern Ferry", 0),
                Game(107, "Where Maps End", 0), Game(108, "Glass Orchard", 0),
                Game(109, "Radio Ember", None), Game(110, "Tidal Almanac", 80),
                Game(111, "Beacon Keeper", 0), Game(112, "Cinder Circuit", 1200))
# Relative fixture ages keep the demo useful regardless of the date it is launched.
_demo_now = int(datetime.now(timezone.utc).timestamp())
_demo_activity = {101: (2, 40), 103: (390, 0), 110: (6, 25), 112: (220, 0)}
DEMO_LIBRARY = tuple(replace(g, last_played=_demo_now - _demo_activity[g.appid][0] * 86400,
                             minutes_2weeks=_demo_activity[g.appid][1]) if g.appid in _demo_activity
                     else replace(g, minutes_2weeks=0 if g.minutes is not None else None) for g in DEMO_LIBRARY)
DEMO_GENRES = {
    101: GenreInfo("known", ("Adventure", "Simulation")), 102: GenreInfo("known", ("Adventure", "Indie")),
    103: GenreInfo("known", ("Action", "Indie")), 104: GenreInfo("known", ("Indie",)),
    105: GenreInfo("known", ("Action", "Indie")), 106: GenreInfo("known", ("Adventure",)),
    107: UNCATEGORIZED, 108: UNAVAILABLE, 109: PENDING,
    110: GenreInfo("known", ("Simulation", "Strategy")), 111: PENDING, 112: GenreInfo("known", ("Action",)),
}
