import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from library_data import Game, SyncError, csv_text, import_csv, normalize
from snapshot import DiskCache, Snapshot


class ActivityTests(unittest.TestCase):
    def test_partial_reply_preserves_missing_recent_as_unknown(self):
        rows = [{"appid": 1}, {"appid": 2, "playtime_2weeks": 12}]
        with self.assertRaises(SyncError) as failed:
            normalize({"response": {"game_count": 3, "games": rows}})
        self.assertEqual([None, 12], [game.minutes_2weeks for game in failed.exception.partial])

    def test_activity_normalization_and_interchange(self):
        rows = [{"appid": 1, "rtime_last_played": 0}, {"appid": 2, "rtime_last_played": 1712345678,
                 "playtime_2weeks": 22}, {"appid": 3, "rtime_last_played": -4, "playtime_2weeks": True}]
        games = normalize({"response": {"game_count": 3, "games": rows}})
        self.assertEqual([(None, 0), (1712345678, 22), (None, None)], [(g.last_played,g.minutes_2weeks) for g in games])
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "data.csv"
            p.write_text(csv_text(games), encoding="utf-8")
            self.assertEqual(games, import_csv(p))
            p.write_text("appid,title,playtime_status,minutes,hours\n1,Old,zero,0,0.00\n", encoding="utf-8")
            self.assertEqual((Game(1, "Old", 0),), import_csv(p))
            cache = DiskCache(Path(folder) / "snapshot.json")
            cache.path.write_text(json.dumps({"version": 1, "games": [{"appid": 1, "title":"Old","minutes":0}],
                                              "synced_at": "2020-01-01T00:00:00+00:00"}))
            self.assertEqual((Game(1, "Old", 0),), cache.read().games)
            cache.write(Snapshot(games, datetime.now(timezone.utc)))
            self.assertEqual(2, json.loads(cache.path.read_text())["version"])
            self.assertEqual(games, cache.read().games)

class RefreshTests(unittest.TestCase):
    def test_cached_reader_returns_during_one_slow_refresh(self):
        from threading import Event
        from snapshot import Library
        entered, release = Event(), Event()
        calls = []
        def fetch():
            calls.append(1)
            if len(calls) > 1:
                entered.set()
                self.assertTrue(release.wait(2))
            return (Game(1, "Fixture", len(calls)),)
        tick = [0]
        library = Library(fetch, timer=lambda: tick[0])
        self.assertEqual(1, library.view().games[0].minutes)
        tick[0] = 20
        try:
            self.assertTrue(library.view(force=True).refreshing)
            self.assertTrue(entered.wait(1))
            view = library.view(force=True)
            self.assertEqual(1, view.games[0].minutes)
            self.assertTrue(view.refreshing)
            self.assertEqual(2, len(calls))
        finally:
            release.set()
        with library.changed:
            self.assertTrue(library.changed.wait_for(lambda: library.worker is None, 2))
        self.assertEqual(2, library.view().games[0].minutes)

class ListTests(unittest.TestCase):
    def test_search_sorts_paging_chips_and_export(self):
        import csv, io
        from dashboard import create_app
        from library_data import select_games
        from snapshot import Library
        games = tuple(Game(i, f"Title {i:03}", i, i if i % 2 else None, i if i % 2 else None) for i in range(1, 150))
        self.assertEqual([13, 113, *range(130,140)], sorted(g.appid for g in select_games(games,"13","","title")))
        for sort in ("last_played","last_played_desc","recent","recent_desc"):
            self.assertEqual(None, select_games(games,"","",sort)[-1].last_played)
        client = create_app(Library(lambda: games), "Fixture").test_client()
        for p, expected in [("0",100),("bad",100),("200",49)]:
            html = client.get("/",query_string={"page":p}).data
            self.assertEqual(expected, html.count(b'<th scope="row">'))
        html = client.get("/?q=Title&sort=recent_desc").data
        self.assertIn(b'aria-label="Remove Title"',html)
        self.assertIn(b'aria-sort="descending"',html)
        self.assertEqual(150,len(list(csv.reader(io.StringIO(client.get("/export.csv?page=2").data.decode("utf-8-sig"))))))

class SignalTests(unittest.TestCase):
    def test_cutoffs_and_daily_suggestions(self):
        from backlog import signal_for, suggest
        from genre_view import genre_view, DEMO_GENRES, DEMO_LIBRARY
        from store_genres import StaticGenres
        now = datetime(2026, 1, 5, tzinfo=timezone.utc)
        stamp = int(now.timestamp())
        for minutes, days, seconds, expected in [(0,0,0,"never"),(119,365,0,None),(119,365,1,"bounced"),
                (120,400,0,None),(1199,200,0,None),(1200,182,0,None),(1200,182,1,"dormant")]:
            self.assertEqual(expected,signal_for(Game(1,"A",minutes,stamp-days*86400-seconds),now))
        self.assertIsNone(signal_for(Game(1,"A",42),now))
        meta = genre_view(DEMO_LIBRARY, StaticGenres(DEMO_GENRES))
        pick = suggest(DEMO_LIBRARY,meta,now,0)
        self.assertEqual(pick,suggest(DEMO_LIBRARY,meta,now,0))
        self.assertNotEqual(pick.game,suggest(DEMO_LIBRARY,meta,now,1).game)
        self.assertIsNone(suggest([],meta,now,0))

class GenreOrderTests(unittest.TestCase):
    def test_expansion_and_unknown_last(self):
        from dashboard import create_app
        from snapshot import Library
        from store_genres import StaticGenres, GenreInfo
        games = tuple(Game(i, str(i), None if i==10 else i%2) for i in range(1,11))
        meta = StaticGenres({i:GenreInfo("known",(f"Genre {i}",)) for i in range(1,11)})
        page = create_app(Library(lambda:games),"Fixture",genre_provider=meta).test_client().get("/?gsort=unplayed").data
        self.assertIn(b"Show all 10 genres",page)
        self.assertEqual(8,page.split(b"<details><summary>Show all")[0].count(b'class="genre-row"'))
        self.assertIn(b'aria-label="Genre 10: 1 unknown"',page.split(b"Show all 10 genres")[1])
