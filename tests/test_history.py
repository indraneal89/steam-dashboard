import sqlite3
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

from dashboard import create_app
from history import History, WARNING, initialize, observe, report, tile_deltas
from library_data import Game, SyncError
from snapshot import DiskCache, Library, Snapshot


class HistoryTests(unittest.TestCase):
    def test_sparse_weeks_new_game_decrease_and_retention(self):
        with sqlite3.connect(":memory:") as db:
            initialize(db)
            d = date(2025, 12, 28)
            self.assertTrue(observe(db, d-timedelta(days=410), [Game(1,"A",2)]))
            observe(db,d,[Game(1,"A",60)])
            # First sample for B has no attributable playtime.
            observe(db,d+timedelta(days=2),[Game(1,"A",120),Game(2,"B",600)])
            observe(db,d+timedelta(days=16),[Game(1,"A",100),Game(2,"B",630)])
            end = d+timedelta(days=16)
            summary = report(db,end)
            weeks = dict(summary.weeks)
            self.assertEqual(3,summary.days)
            self.assertEqual(60,weeks[date(2025,12,29)])
            self.assertIsNone(weeks[date(2026,1,5)])
            self.assertEqual(30,weeks[date(2026,1,12)])
            self.assertEqual((1,d),tile_deltas(summary,[Game(1,"A",100),Game(2,"B",630)],end)["titles"])
            observe(db,end,[Game(1,"A",101),Game(2,"B",632)])
            self.assertEqual(32,dict(report(db,end).weeks)[date(2026,1,12)])

    def test_private_partial_and_regressed_same_day_do_not_change_history(self):
        with sqlite3.connect(":memory:") as db:
            initialize(db)
            d = date(2026,3,5)
            full = [Game(1,"A",20),Game(2,"B",10)]
            self.assertTrue(observe(db,d,full))
            for bad in ([],[Game(1,"A",None)],[Game(1,"A",None),Game(2,"B",10)],full[:1],full[:1]):
                self.assertFalse(observe(db,d,bad))
            self.assertEqual(2,db.execute("SELECT count(*) FROM daily").fetchone()[0])
            self.assertTrue(observe(db,d+timedelta(days=1),full[:1]))

    def test_first_history_write_is_on_worker_failure_does_not_break_library(self):
        source_thread = threading.get_ident()
        writes = []
        recorder = Mock()
        recorder.record.side_effect = lambda snapshot: writes.append(threading.get_ident()) or ""
        lib = Library(lambda:(Game(1,"A",15),),history=recorder)
        self.assertEqual(15,lib.view().games[0].minutes)
        self.assertEqual(1,len(writes))
        self.assertNotEqual(source_thread,writes[0])
        failed = Mock(side_effect=SyncError("Incomplete",partial=[Game(1,"A",0)]))
        self.assertTrue(Library(failed,history=recorder).view().partial)
        self.assertEqual(1,len(writes))
        with tempfile.TemporaryDirectory() as folder:
            blocked = Path(folder)/"file"
            blocked.write_text("fixture",encoding="utf-8")
            lib = Library(lambda:(Game(1,"A",15),),history=History(blocked/"db.sqlite3"))
            view = lib.view()
            self.assertEqual(WARNING,view.message)
            self.assertIsNotNone(view.synced_at)

    def test_history_warning_visible_with_a_fresh_disk_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = DiskCache(Path(folder) / "snapshot.json")
            cache.write(Snapshot((Game(1, "Fixture", 15),), datetime.now(timezone.utc)))
            path = Path(folder) / "history.sqlite3"
            path.write_bytes(b"fixture-invalid-database")
            source = Mock()
            view = Library(source, cache, history=History(path)).view()
            self.assertEqual(WARNING, view.message)
            self.assertEqual(15, view.games[0].minutes)
            source.assert_not_called()

    def test_csv_hides_history_and_demo_uses_memory(self):
        lib=Library(lambda:(Game(1,"A",5),))
        self.assertNotIn(b"Hours per week",create_app(lib,"Local CSV").test_client().get("/").data)
        self.assertIn(b"12-week total",create_app(lib,"Synthetic demo").test_client().get("/").data)
