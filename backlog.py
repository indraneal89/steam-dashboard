from dataclasses import dataclass

from genre_view import GenreBar
from library_data import Game


SIGNALS = {
    "never": ("Never played", "Zero recorded lifetime minutes."),
    "bounced": ("Bounced off", "Under two hours played, last played over 365 days ago."),
    "dormant": ("Dormant", "At least 20 hours played, last played over 182 days ago."),
}


def signal_for(game, now):
    if game.minutes == 0:
        return "never"
    if game.minutes is None or game.last_played is None:
        return None
    age = now.timestamp() - game.last_played
    if 1 <= game.minutes < 120 and age > 365 * 86400:
        return "bounced"
    if game.minutes >= 1200 and age > 182 * 86400:
        return "dormant"
    return None


@dataclass(frozen=True)
class Suggestion:
    game: Game
    genres: tuple[str, ...]
    best: GenreBar
    next_pick: int
    count: int


def suggest(games, metadata, now, pick):
    bars = {bar.key: bar for bar in metadata.bars}
    choices = []
    for game in games:
        info = metadata.by_id[game.appid]
        if game.minutes == 0 and info.state == "known" and info.labels:
            best = min((bars["g:" + label.casefold()] for label in info.labels),
                       key=lambda bar: (-bar.played, bar.label.casefold()))
            choices.append((game, info.labels, best))
    choices.sort(key=lambda choice: (-choice[2].played, choice[0].title.casefold(), choice[0].appid))
    top = choices[:10]
    if not top:
        return None
    game, genres, best = top[(now.astimezone().timetuple().tm_yday + pick) % len(top)]
    return Suggestion(game, genres, best, (pick + 1) % len(top), len(top))
