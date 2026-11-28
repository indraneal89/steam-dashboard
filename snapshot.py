import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

from library_data import Game, SyncError, valid_appid, valid_minutes


TTL = 15 * 60
DEBOUNCE = 10


@dataclass(frozen=True)
class Snapshot:
    games: tuple
    synced_at: datetime


class DiskCache:
    def __init__(self, path: Path):
        self.path = path

    def read(self):
        try:
            with self.path.open(encoding="utf-8") as source:
                data = json.load(source)
            if data["version"] not in (1, 2) or not isinstance(data["games"], list):
                return None
            saved = datetime.fromisoformat(data["synced_at"])
            if saved.utcoffset() is None or saved > datetime.now(timezone.utc):
                return None
            games = []
            seen = set()
            for row in data["games"]:
                game = (Game(row["appid"], row["title"], row["minutes"]) if data["version"] == 1 else Game(**row))
                if (not valid_appid(game.appid) or game.appid in seen
                        or not isinstance(game.title, str) or not game.title.strip()
                        or (game.minutes is not None and not valid_minutes(game.minutes))
                        or (game.last_played is not None and not valid_appid(game.last_played))
                        or (game.minutes_2weeks is not None and not valid_minutes(game.minutes_2weeks))):
                    return None
                games.append(game)
                seen.add(game.appid)
            return Snapshot(tuple(games), saved)
        except (OSError, UnicodeError, ValueError, KeyError, TypeError):
            return None

    def write(self, snapshot):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"version": 2, "synced_at": snapshot.synced_at.isoformat(),
                "games": [asdict(game) for game in snapshot.games]}
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".snapshot-", delete=False) as output:
                temp = Path(output.name)
                json.dump(data, output, ensure_ascii=True)
            os.replace(temp, self.path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)


@dataclass(frozen=True)
class LibraryView:
    games: tuple
    synced_at: datetime | None
    stale: bool
    partial: bool
    message: str


class Library:
    def __init__(self, fetch, cache=None, now=None, timer=time.monotonic):
        self.fetch = fetch
        self.cache = cache
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.timer = timer
        self.snapshot = cache.read() if cache else None
        self.lock = Lock()
        self.next_attempt = 0
        self.error = ""
        self.storage_warning = ""
        self.preview = ()

    def view(self, *, force=False):
        # Serialize readers during a refresh so overlapping requests reuse its result.
        with self.lock:
            snapshot = self.snapshot
            expired = snapshot is None or (self.now() - snapshot.synced_at).total_seconds() >= TTL
            if (force or expired) and self.timer() >= self.next_attempt:
                try:
                    games = self.fetch()
                except SyncError as error:
                    self.error = str(error)
                    self.preview = error.partial
                    self.next_attempt = self.timer() + max(60, error.retry_after)
                else:
                    snapshot = self.snapshot = Snapshot(games, self.now())
                    self.preview = ()
                    self.error = self.storage_warning = ""
                    self.next_attempt = self.timer() + DEBOUNCE
                    if self.cache:
                        try:
                            self.cache.write(snapshot)
                        except OSError:
                            self.storage_warning = "The latest snapshot is available in memory only."
            stale = bool(snapshot and (self.error or (self.now() - snapshot.synced_at).total_seconds() >= TTL))
            return LibraryView(snapshot.games if snapshot else self.preview,
                               snapshot.synced_at if snapshot else None,
                               stale, bool(not snapshot and self.preview), self.error or self.storage_warning)
