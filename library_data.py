import csv
import io
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


LEGACY_COLUMNS = ("appid", "title", "playtime_status", "minutes", "hours")
COLUMNS = LEGACY_COLUMNS + ("last_played", "minutes_2weeks")
STATUSES = {"zero": "Zero recorded", "played": "Played", "unknown": "Unknown"}
SORTS = {"title": "Title A-Z", "title_desc": "Title Z-A",
         "hours_desc": "Most hours", "hours": "Fewest hours"}


class SyncError(Exception):
    """Only fixed, user-safe messages belong here."""

    def __init__(self, message, *, partial=(), retry_after=0):
        super().__init__(message)
        self.partial = tuple(partial)
        self.retry_after = retry_after


@dataclass(frozen=True)
class Game:
    appid: int
    title: str
    minutes: int | None
    last_played: int | None = None
    minutes_2weeks: int | None = None

    @property
    def status(self):
        if self.minutes is None:
            return "unknown"
        return "played" if self.minutes else "zero"

    @property
    def hours(self):
        return "" if self.minutes is None else f"{self.minutes / 60:.2f}"


def valid_minutes(value):
    return type(value) is int and 0 <= value <= 2**32 - 1


def valid_appid(value):
    return type(value) is int and 0 < value <= 2**32 - 1


def normalize(payload):
    response = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(response, dict) or not isinstance(response.get("games"), list):
        raise SyncError("Steam did not provide a verifiable library. Game details may be hidden.")
    rows = response["games"]
    games = {}
    incomplete = False
    for row in rows:
        appid = row.get("appid") if isinstance(row, dict) else None
        if not valid_appid(appid) or appid in games:
            incomplete = True
            continue
        name = row.get("name")
        title = name.strip() if isinstance(name, str) and name.strip() else f"App {appid}"
        value = row.get("playtime_forever")
        last = row.get("rtime_last_played")
        recent = row.get("playtime_2weeks", 0)
        games[appid] = Game(appid, title, value if valid_minutes(value) else None,
                            last if valid_appid(last) else None, recent if valid_minutes(recent) else None)
    count = response.get("game_count")
    if incomplete or type(count) is not int or count != len(games):
        raise SyncError("Steam returned a partial or inconsistent game list.", partial=games.values())
    return tuple(games.values())


def select_games(games, query, status, sort):
    needle = query.strip().casefold()
    matches = [game for game in games if needle in game.title.casefold()
               and (not status or status == game.status)]
    matches.sort(key=lambda game: (game.title.casefold(), game.appid), reverse=sort == "title_desc")
    if sort in ("hours", "hours_desc"):
        direction = -1 if sort == "hours_desc" else 1
        matches.sort(key=lambda game: (game.minutes is None, direction * (game.minutes or 0)))
    return matches


def spreadsheet_sensitive(title):
    # Leading whitespace can be ignored by spreadsheet formula detectors.
    prefixes = ("=", "+", "-", "@", "＝", "＋", "－", "＠")
    return title.startswith(("\t", "\r", "\n")) or title.lstrip().startswith(prefixes)


def export_title(title):
    return "'" + title if title.startswith("'") or spreadsheet_sensitive(title) else title


def csv_text(games):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(COLUMNS)
    for game in games:
        last = datetime.fromtimestamp(game.last_played, timezone.utc).isoformat() if game.last_played else ""
        writer.writerow((game.appid, export_title(game.title), game.status, game.minutes, game.hours,
                         last, game.minutes_2weeks))
    return output.getvalue()


def import_csv(path: Path):
    """Read the exported format. Minutes are the source of truth for derived fields."""
    games = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        headers = reader.fieldnames or []
        if tuple(headers) not in (COLUMNS, LEGACY_COLUMNS):
            raise ValueError("Unexpected SteamDashboard CSV columns.")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError("Invalid number of CSV fields.")
            title = row["title"]
            if title.startswith("'") and (title[1:].startswith("'") or spreadsheet_sensitive(title[1:])):
                title = title[1:]
            if not row["appid"].isascii() or not row["appid"].isdigit() or not title.strip():
                raise ValueError("Invalid app ID or title.")
            appid = int(row["appid"])
            raw = row["minutes"]
            if raw and (not raw.isascii() or not raw.isdigit()):
                raise ValueError("Minutes must be a whole nonnegative number or blank.")
            minutes = int(raw) if raw else None
            if not valid_appid(appid) or appid in games or (minutes is not None and not valid_minutes(minutes)):
                raise ValueError("Invalid or duplicate game.")
            raw_last = row.get("last_played", "")
            last = None
            if raw_last:
                stamp = datetime.fromisoformat(raw_last.replace("Z", "+00:00"))
                if stamp.utcoffset() is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                last = int((stamp - datetime(1970, 1, 1, tzinfo=timezone.utc)).total_seconds())
                if not valid_appid(last):
                    raise ValueError("Invalid last-played date.")
            raw_recent = row.get("minutes_2weeks", "")
            if raw_recent and (not raw_recent.isascii() or not raw_recent.isdigit() or not valid_minutes(int(raw_recent))):
                raise ValueError("Invalid two-week playtime.")
            game = Game(appid, title, minutes, last, int(raw_recent) if raw_recent else None)
            if game.status != row["playtime_status"]:
                raise ValueError("Playtime status disagrees with minutes.")
            games[appid] = game
    return tuple(games.values())


DEMO_GAMES = (Game(101, "Northbound", 90), Game(102, "Quiet Harbor", 0),
              Game(103, "Paper Comet", 1), Game(104, "Signal Garden", None))
