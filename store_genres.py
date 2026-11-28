"""Public Steam Store genre lookup. Only a numeric app ID enters the HTTP client."""
import json
import math
import sqlite3
import time
from collections import deque
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Event, Lock, Thread

import requests

from http_backoff import retry_delay
from library_data import valid_appid


STORE_URL = "https://store.steampowered.com/api/appdetails"
DAY = 86400
POSITIVE_TTL = 30 * DAY
MISSING_TTL = DAY
FAILURE_TTL = 900


@dataclass(frozen=True)
class GenreInfo:
    state: str
    labels: tuple[str, ...] = ()


PENDING = GenreInfo("pending")
UNAVAILABLE = GenreInfo("unavailable")
UNCATEGORIZED = GenreInfo("uncategorized")


@dataclass(frozen=True)
class Record:
    info: GenreInfo
    retry_at: float


class StoreFailure(Exception):
    def __init__(self, cooldown=10):
        super().__init__("Steam Store lookup could not be completed.")
        self.cooldown = cooldown


def parse_details(appid, payload):
    entry = payload.get(str(appid)) if isinstance(payload, dict) else None
    if not isinstance(entry, dict):
        raise StoreFailure()
    if entry.get("success") is False:
        return UNAVAILABLE
    data = entry.get("data")
    if (entry.get("success") is not True or not isinstance(data, dict)
            or not valid_appid(data.get("steam_appid")) or data["steam_appid"] != appid):
        raise StoreFailure()
    genres = data.get("genres", [])
    if not isinstance(genres, list):
        raise StoreFailure()
    labels = {}
    for genre in genres:
        name = genre.get("description") if isinstance(genre, dict) else None
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise StoreFailure()
        labels.setdefault(name.strip().casefold(), name.strip())
    return GenreInfo("known", tuple(labels[key] for key in sorted(labels))) if labels else UNCATEGORIZED


def fetch_genres(appid):
    if not valid_appid(appid):
        raise ValueError("A numeric Steam App ID is required.")
    # A fresh session prevents cookie carryover and ignores proxies and netrc credentials.
    with requests.Session() as session:
        session.trust_env = False
        try:
            with session.get(STORE_URL, params={"appids": appid, "l": "english"},
                             timeout=(3, 6), allow_redirects=False) as response:
                if response.status_code == 404:
                    return UNAVAILABLE
                if response.status_code == 429 or response.status_code >= 500:
                    delay = retry_delay(response.headers.get("Retry-After"))
                    raise StoreFailure(max(60 if response.status_code == 429 else 10, delay))
                if response.status_code != 200:
                    raise StoreFailure()
                return parse_details(appid, response.json())
        except (requests.RequestException, ValueError):
            raise StoreFailure() from None


class GenreCache:
    def __init__(self, path):
        self.path = path

    def load(self):
        records = {}
        try:
            uri = self.path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
                for appid, state, labels, retry_at in db.execute("SELECT appid,state,labels,retry_at FROM genres"):
                    try:
                        names = json.loads(labels)
                        if (not valid_appid(appid) or state not in {"known", "uncategorized", "unavailable"}
                                or not isinstance(names, list) or (state == "known") != bool(names)
                                or not all(isinstance(n, str) and 0 < len(n) <= 100 for n in names)
                                or not math.isfinite(retry_at)):
                            continue
                        records[appid] = Record(GenreInfo(state, tuple(names)), retry_at)
                    except (ValueError, TypeError):
                        continue
        except (OSError, sqlite3.Error):
            pass
        return records

    def reserve(self, day, daily_limit):
        """Atomically count one outbound lookup across all instances before sending it."""
        if daily_limit < 1:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS budget(day TEXT PRIMARY KEY, used INTEGER NOT NULL)")
            result = db.execute("INSERT INTO budget(day,used) VALUES (?,1) ON CONFLICT(day) DO UPDATE "
                                "SET used=used+1 WHERE used < ?", (day.isoformat(), daily_limit))
            return result.rowcount == 1

    def save(self, appid, record, transient):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS genres (appid INTEGER PRIMARY KEY, state TEXT NOT NULL, "
                       "labels TEXT NOT NULL, retry_at REAL NOT NULL)")
            # A failed lookup must also preserve a successful write from a concurrent process.
            update = ("retry_at=max(retry_at, excluded.retry_at)" if transient else
                      "state=excluded.state, labels=excluded.labels, retry_at=excluded.retry_at")
            db.execute("INSERT INTO genres VALUES (?,?,?,?) ON CONFLICT(appid) DO UPDATE SET " + update,
                       (appid, record.info.state, json.dumps(record.info.labels), record.retry_at))


class StoreGenres:
    def __init__(self, cache, fetch=fetch_genres, *, daily_limit=1500, spacing=2, clock=time.time):
        self.cache, self.fetch, self.clock = cache, fetch, clock
        self.daily_limit, self.spacing = daily_limit, spacing
        self.records = cache.load()
        self.jobs = deque()
        self.active = None
        self.resume_at = 0
        self.budget_until = 0
        self.lock = Lock()
        self.stopped = Event()
        self.worker = None
        self.disk_error = False
        self.budget_error = False

    def snapshot(self, appids):
        # The caller supplies priority order. Reconcile pending jobs with the current library.
        now = self.clock()
        with self.lock:
            result = {}
            pending = deque()
            for appid in dict.fromkeys(appids):
                record = self.records.get(appid)
                result[appid] = record.info if record else PENDING
                if appid != self.active and (record is None or record.retry_at <= now):
                    pending.append(appid)
            self.jobs = pending
            if self.jobs and self.worker is None and not self.stopped.is_set():
                self.worker = Thread(target=self._work, name="steam-store-genres", daemon=True)
                self.worker.start()
            if self.budget_error:
                note = "Store lookups are paused while the daily budget is unavailable."
            elif self.budget_until > now:
                note = "The daily Store lookup budget is used. Lookups resume after local midnight."
            elif self.disk_error:
                note = "The genre cache is available in memory only."
            elif self.resume_at > now + self.spacing:
                note = "Steam Store lookups are paused for backoff."
            else:
                note = ""
        return result, note

    def _work(self):
        while not self.stopped.is_set():
            with self.lock:
                if not self.jobs:
                    self.worker = None
                    return
                wait = max(0, self.resume_at - self.clock())
                if not wait:
                    appid = self.active = self.jobs.popleft()
            if wait:
                self.stopped.wait(min(wait, 60))
                continue
            now = self.clock()
            local_day = datetime.fromtimestamp(now).date()
            try:
                reserved = self.cache.reserve(local_day, self.daily_limit)
                budget_error = False
            except (OSError, sqlite3.Error):
                reserved = False
                budget_error = True
            with self.lock:
                self.budget_error = budget_error
                if not reserved:
                    midnight = datetime.combine(local_day + timedelta(days=1), datetime.min.time()).timestamp()
                    self.budget_until = 0 if budget_error else midnight
                    self.resume_at = now + 60 if budget_error else midnight
                    self.jobs.appendleft(appid)
                    self.active = None
                    continue
            transient = False
            cooldown = self.spacing
            try:
                info = self.fetch(appid)
                ttl = MISSING_TTL if info.state == "unavailable" else POSITIVE_TTL
            except StoreFailure as failure:
                transient = True
                previous = self.records.get(appid)
                info = previous.info if previous else UNAVAILABLE
                cooldown = max(self.spacing, failure.cooldown)
                ttl = max(FAILURE_TTL, cooldown)
            now = self.clock()
            record = Record(info, now + ttl)
            try:
                self.cache.save(appid, record, transient)
                disk_error = False
            except (OSError, sqlite3.Error):
                disk_error = True
            with self.lock:
                self.records[appid] = record
                self.disk_error = disk_error
                self.resume_at = now + cooldown
                self.active = None

    def close(self):
        self.stopped.set()


class StaticGenres:
    def __init__(self, records=None, note=""):
        self.records = records or {}
        self.note = note

    def snapshot(self, appids):
        return {appid: self.records.get(appid, UNAVAILABLE) for appid in appids}, self.note
