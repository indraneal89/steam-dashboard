import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from library_data import Game, csv_text, import_csv, normalize
from snapshot import DiskCache, Snapshot


class ActivityTests(unittest.TestCase):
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
