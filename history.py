"""Local daily observations and week-of-observation playtime totals."""
import hashlib
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, timedelta


WARNING = "History is unavailable this session."
INCOMPLETE = "History skipped a snapshot with incomplete library coverage."
METRICS = ("titles", "minutes", "played", "unplayed", "recent")


@dataclass(frozen=True)
class Report:
    days: int
    weeks: tuple
    baseline: tuple | None
    latest: tuple | None

    @property
    def measured(self):
        return [(week, value) for week, value in self.weeks if value is not None]


def metrics(games):
    known = [g.minutes for g in games if g.minutes is not None]
    recent = [g.minutes_2weeks for g in games if g.minutes_2weeks is not None]
    return (len(games), sum(known) if known else None, sum(m > 0 for m in known),
            known.count(0), sum(recent) if recent else None)


def initialize(db):
    db.execute("CREATE TABLE IF NOT EXISTS daily(day TEXT, appid INTEGER, minutes INTEGER NOT NULL, PRIMARY KEY(day,appid))")
    db.execute("CREATE INDEX IF NOT EXISTS daily_app_day ON daily(appid,day)")
    db.execute("CREATE TABLE IF NOT EXISTS samples(day TEXT PRIMARY KEY, titles INTEGER, minutes INTEGER, "
               "played INTEGER, unplayed INTEGER, recent INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS candidate(id INTEGER PRIMARY KEY, signature TEXT, first_day TEXT)")


def observe(db, day, games):
    known = {g.appid: g.minutes for g in games if g.minutes is not None}
    if not known or len({g.appid for g in games}) != len(games):
        return False
    previous = db.execute("SELECT day,titles FROM samples ORDER BY day DESC LIMIT 1").fetchone()
    if previous:
        if previous[0] > day.isoformat():
            return False
        previous_known = {r[0] for r in db.execute("SELECT appid FROM daily WHERE day=?", (previous[0],))}
        visible = {g.appid for g in games}
        if (previous_known & visible) - known.keys():
            return False
        if previous_known - visible or len(games) < previous[1]:
            # A temporary visibility drop must not erase today's more complete observation.
            signature = hashlib.sha256(",".join(map(str, sorted(visible))).encode()).hexdigest()
            candidate = db.execute("SELECT signature,first_day FROM candidate WHERE id=1").fetchone()
            if not candidate or candidate[0] != signature or candidate[1] >= day.isoformat():
                db.execute("INSERT OR REPLACE INTO candidate VALUES(1,?,?)", (signature, day.isoformat()))
                return False
    db.execute("DELETE FROM candidate")
    db.execute("DELETE FROM daily WHERE day=?", (day.isoformat(),))
    db.executemany("INSERT INTO daily VALUES(?,?,?)", ((day.isoformat(), appid, m) for appid, m in known.items()))
    db.execute("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?)", (day.isoformat(), *metrics(games)))
    cutoff = (day - timedelta(days=399)).isoformat()
    db.execute("DELETE FROM daily WHERE day < ?", (cutoff,))
    db.execute("DELETE FROM samples WHERE day < ?", (cutoff,))
    return True


def report(db, today):
    monday = today - timedelta(days=today.weekday())
    start = monday - timedelta(weeks=11)
    weeks = {start + timedelta(weeks=i): None for i in range(12)}
    query = """WITH deltas AS (
                 SELECT day, minutes - lag(minutes) OVER (PARTITION BY appid ORDER BY day) AS change FROM daily
               ) SELECT day,sum(CASE WHEN change < 0 THEN 0 ELSE change END)
                 FROM deltas WHERE day BETWEEN ? AND ? GROUP BY day"""
    for stamp, minutes in db.execute(query, (start.isoformat(), today.isoformat())):
        if minutes is not None:
            day = date.fromisoformat(stamp)
            week = day - timedelta(days=day.weekday())
            weeks[week] = (weeks[week] or 0) + minutes
    base = db.execute("SELECT * FROM samples WHERE day BETWEEN ? AND ? ORDER BY day LIMIT 1",
                      ((today-timedelta(days=59)).isoformat(), (today-timedelta(days=1)).isoformat())).fetchone()
    latest = db.execute("SELECT * FROM samples WHERE day<=? ORDER BY day DESC LIMIT 1",(today.isoformat(),)).fetchone()
    days = db.execute("SELECT count(*) FROM samples WHERE day<=?",(today.isoformat(),)).fetchone()[0]
    return Report(days, tuple(weeks.items()), base, latest)


class History:
    def __init__(self, path, today=None):
        self.path = path
        self.report = Report(0, (), None, None)
        self.warning = ""
        try:
            if path.exists():
                with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=2)) as db:
                    self.report = report(db, today or date.today())
        except (OSError, sqlite3.Error):
            self.warning = WARNING

    def record(self, snapshot):
        if self.warning == WARNING:
            return self.warning
        day = snapshot.synced_at.astimezone().date()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                initialize(db)
                accepted = observe(db, day, snapshot.games)
                result = report(db, day)
            self.report = result
            self.warning = "" if accepted else INCOMPLETE
        except (OSError, sqlite3.Error):
            self.warning = WARNING
        return self.warning


def demo_report(games, today):
    with closing(sqlite3.connect(":memory:")) as db:
        initialize(db)
        for age in (60, 49, 37, 16, 8, 0):
            fixture = tuple(replace(g, minutes=max(0,g.minutes-age) if g.minutes is not None else None) for g in games)
            observe(db, today-timedelta(days=age), fixture)
        return report(db, today)


def tile_deltas(summary, games, day):
    if not summary or not summary.baseline or not summary.latest:
        return {}
    current = metrics(games)
    if summary.latest != (day.isoformat(), *current):
        return {}
    baseline_day, *values = summary.baseline
    return {key: (value - before, date.fromisoformat(baseline_day))
            for key, value, before in zip(METRICS, current, values) if value is not None and before is not None}
