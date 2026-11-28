import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import requests

from dashboard import create_app
from genre_view import DEMO_GENRES, DEMO_LIBRARY, genre_view, match_genres
from library_data import Game, SyncError
from snapshot import Library
from store_genres import (DAY, FAILURE_TTL, POSITIVE_TTL, STORE_URL, GenreCache, GenreInfo, PENDING,
                          Record, StaticGenres, StoreFailure, StoreGenres, UNCATEGORIZED, UNAVAILABLE,
                          fetch_genres, parse_details)


HERE = Path(__file__).parent
ACTION = GenreInfo("known", ("Action",))


class PublicStoreTests(unittest.TestCase):
    @staticmethod
    def data(genres):
        return {"620": {"success": True, "data": {"steam_appid": 620, "genres": genres}}}

    def test_multi_label_dedup_and_optional_or_unusable_metadata(self):
        games = self.data([{"description": " Adventure "}, {"description": "action"}, {"description": "adventure"}])
        self.assertEqual(("action", "Adventure"), parse_details(620, games).labels)
        for payload in [self.data([]), {"620": {"success": True, "data": {"steam_appid": 620}}}]:
            self.assertEqual(UNCATEGORIZED, parse_details(620, payload))
        self.assertEqual(UNAVAILABLE, parse_details(620, {"620": {"success": False}}))
        for malformed in [{}, self.data("Action"), self.data([{}]),
                          {"620": {"success": True, "data": {"steam_appid": 22}}}]:
            with self.subTest(payload=malformed), self.assertRaises(StoreFailure):
                parse_details(620, malformed)

    def test_prepared_request_has_only_public_appid_and_locale(self):
        seen = []
        def send(session, request, **kwargs):
            seen.append((session.trust_env, request, kwargs))
            value = requests.Response()
            value.status_code = 200
            value._content = json.dumps(self.data([{"description": "Action"}])).encode()
            value._content_consumed = True
            value.headers["Set-Cookie"] = "fixture=do-not-replay"
            return value
        with patch.object(requests.Session, "send", send):
            self.assertEqual(ACTION, fetch_genres(620))
            self.assertEqual(ACTION, fetch_genres(620))
            for invalid in (True, "620", -5):
                with self.assertRaises(ValueError):
                    fetch_genres(invalid)
        self.assertEqual(2, len(seen))
        for env, req, kwargs in seen:
            self.assertFalse(env)
            parts = urlsplit(req.url)
            self.assertEqual(STORE_URL, req.url.split("?")[0])
            self.assertEqual({"appids": ["620"], "l": ["english"]}, parse_qs(parts.query))
            self.assertIsNone(req.body)
            self.assertFalse({"authorization", "cookie", "x-webapi-key"} & {k.lower() for k in req.headers})
            self.assertFalse(kwargs["allow_redirects"])
            self.assertEqual((3, 6), kwargs["timeout"])

    def test_rate_limit_delisting_and_redirect(self):
        for status, expected in [(429, 120), (503, 120), (302, 10), (404, None)]:
            with self.subTest(status=status), patch("store_genres.requests.Session") as constructor:
                response = constructor.return_value.__enter__.return_value.get.return_value.__enter__.return_value
                response.status_code = status
                response.headers = {"Retry-After": "120"}
                if expected is None:
                    self.assertEqual(UNAVAILABLE, fetch_genres(620))
                else:
                    with self.assertRaises(StoreFailure) as caught:
                        fetch_genres(620)
                    self.assertEqual(expected, caught.exception.cooldown)


class WorkerTests(unittest.TestCase):
    def finish(self, store):
        with store.lock:
            worker = store.worker
        if worker:
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive(), "Fixture worker did not finish.")

    def test_whole_library_queue_is_nonblocking_and_deduplicated(self):
        entered, release = Event(), Event()
        called = []
        def fetch(appid):
            called.append(appid)
            entered.set()
            if not release.wait(3):
                raise AssertionError("Page thread blocked on the Store.")
            return ACTION
        cache = MagicMock()
        cache.load.return_value = {}
        store = StoreGenres(cache, fetch, spacing=0)
        try:
            ids = list(range(1, 171))
            view, _ = store.snapshot(ids)
            self.assertTrue(entered.wait(1))
            self.assertTrue(all(r == PENDING for r in view.values()))
            store.snapshot(ids)
            self.assertEqual([1], called)
            release.set()
            self.finish(store)
            self.assertEqual(ids, called)
        finally:
            release.set()
            store.close()

    def test_shared_budget_resets_at_midnight_and_priority_is_local(self):
        from concurrent.futures import ThreadPoolExecutor
        from datetime import date, timedelta
        from threading import get_ident
        with tempfile.TemporaryDirectory(dir=HERE) as temp:
            path = Path(temp) / "budget.sqlite3"
            today = date(2026, 11, 22)
            caches = [GenreCache(path), GenreCache(path)]
            with ThreadPoolExecutor(max_workers=2) as pool:
                slots = list(pool.map(lambda n: caches[n%2].reserve(today, 3), range(8)))
            self.assertEqual(3,sum(slots))
            self.assertTrue(GenreCache(path).reserve(today+timedelta(days=1),3))
        main = get_ident()
        cache = MagicMock()
        cache.load.return_value = {}
        work_threads = []
        def worker_only(*args):
            work_threads.append(get_ident())
            return True
        cache.reserve.side_effect = worker_only
        cache.save.side_effect = worker_only
        calls = []
        def fetch(appid):
            calls.append(appid)
            worker_only()
            return ACTION
        store = StoreGenres(cache, fetch, spacing=0)
        try:
            genre_view([Game(5,"Low",4),Game(4,"Unknown",None),Game(3,"High",90),Game(2,"Zero",0)],store)
            self.finish(store)
            self.assertEqual([2,3,5,4],calls)
            self.assertNotIn(main,work_threads)
            cache.load.assert_called_once()
        finally:
            store.close()

    def test_cache_hit_expiry_retry_and_last_good_survives_restart(self):
        tick = [1000]
        with tempfile.TemporaryDirectory(dir=HERE) as temp:
            cache = GenreCache(Path(temp) / "genres.sqlite3")
            cache.save(7, Record(ACTION, 1010), False)
            lookup = MagicMock(side_effect=[StoreFailure(2), UNCATEGORIZED, UNAVAILABLE])
            store = StoreGenres(cache, lookup, spacing=0, clock=lambda: tick[0])
            try:
                self.assertEqual(ACTION, store.snapshot([7])[0][7])
                lookup.assert_not_called()
                tick[0] = 1010
                store.snapshot([7])
                self.finish(store)
                persisted = cache.load()[7]
                self.assertEqual(ACTION, persisted.info)
                self.assertEqual(1010 + FAILURE_TTL, persisted.retry_at)
                tick[0] = persisted.retry_at
                store.snapshot([7])
                self.finish(store)
                self.assertEqual(Record(UNCATEGORIZED, tick[0] + POSITIVE_TTL), cache.load()[7])
                store.snapshot([9])
                self.finish(store)
                self.assertEqual(Record(UNAVAILABLE, tick[0] + DAY), cache.load()[9])
                reopened = StoreGenres(cache, MagicMock(), clock=lambda: tick[0])
                self.assertEqual({7: UNCATEGORIZED, 9: UNAVAILABLE}, reopened.snapshot([7,9])[0])
                reopened.fetch.assert_not_called()
                reopened.close()
                cache.save(7, Record(UNAVAILABLE, tick[0]+60), True)
                self.assertEqual(UNCATEGORIZED, cache.load()[7].info)
            finally:
                store.close()

    def test_rate_limit_applies_to_other_appids(self):
        fetched = MagicMock(side_effect=StoreFailure(120))
        cache = MagicMock()
        cache.load.return_value = {}
        store = StoreGenres(cache, fetched, clock=lambda: 1000, spacing=0)
        try:
            store.snapshot([15])
            self.finish(store)
            view, note = store.snapshot([16])
            self.assertIn("backoff", note)
            self.assertEqual(PENDING, view[16])
            self.assertEqual(1120, store.resume_at)
            fetched.assert_called_once_with(15)
        finally:
            store.close()
            self.finish(store)


class GenreFeatureTests(unittest.TestCase):
    def test_stacks_totals_shares_and_overlapping_membership(self):
        view = genre_view(DEMO_LIBRARY, StaticGenres(DEMO_GENRES))
        self.assertEqual({"known": 8, "uncategorized": 1, "pending": 2, "unavailable": 1}, dict(view.coverage))
        bars = {b.label: b for b in view.bars}
        observed = {b.label: (b.played, b.unplayed, b.unknown, b.total, b.known) for b in view.bars}
        self.assertEqual({"Indie": (1, 2, 1, 4, 3), "Action": (2, 1, 0, 3, 3),
                          "Adventure": (1, 2, 0, 3, 3), "Simulation": (2, 0, 0, 2, 2),
                          "Strategy": (1, 0, 0, 1, 1)}, observed)
        self.assertEqual(13, sum(bar.total for bar in view.bars))
        self.assertAlmostEqual(200 / 3, bars["Indie"].unplayed_share)
        self.assertAlmostEqual(100 / 3, bars["Action"].unplayed_share)
        self.assertEqual(0, bars["Simulation"].unplayed_share)
        self.assertEqual(["Indie", "Action", "Adventure", "Simulation", "Strategy"], list(bars))
        for key, expected in [("@none", [107]), ("@unavailable", [108]), ("@pending", [109, 111])]:
            self.assertEqual(expected, [g.appid for g in match_genres(DEMO_LIBRARY, view, [key])])

    def test_no_known_denominator_and_missing_genre_metadata(self):
        rows = (Game(1, "Hidden", None), Game(2, "No genre", 0), Game(3, "Unlisted", None))
        provider = StaticGenres({1: GenreInfo("known", ("Action", "Action")), 2: PENDING, 3: UNCATEGORIZED})
        summary = genre_view(rows, provider)
        self.assertEqual(1, len(summary.bars))
        action, = summary.bars
        self.assertEqual((0, 0, 1, 1), (action.played, action.unplayed, action.unknown, action.total))
        self.assertIsNone(action.unplayed_share)
        self.assertEqual([], genre_view([], provider).bars)
        missing = create_app(Library(lambda: rows[1:]), "Fixture", genre_provider=provider)
        self.assertIn(b"No titles in this snapshot have a listed Store genre", missing.test_client().get("/").data)
        only_zero, = genre_view((Game(1, "Unplayed", 0),), provider).bars
        self.assertEqual(100, only_zero.unplayed_share)

    def test_any_genre_with_search_status_sort_export_and_refresh(self):
        client = create_app(Library(lambda: DEMO_LIBRARY), "Fixture", genre_provider=StaticGenres(DEMO_GENRES)).test_client()
        query = [("genre", "g:adventure"), ("genre", "g:indie"), ("status", "zero"), ("sort", "title_desc")]
        page = client.get("/", query_string=query)
        overview, table = page.data.split(b"<tbody>",1)
        for name in [b"Quiet Harbor", b"Lantern Ferry", b"Amber Relay"]:
            self.assertIn(name, table)
        self.assertNotIn(b"Signal Garden", table)
        self.assertIn(b"8 of 12", overview)
        self.assertIn(b"3 of 12 titles", page.data)
        self.assertIn(b"Library by genre", overview)
        self.assertIn(b"2 of 3 with known playtime", overview)
        self.assertIn(b'value="g:indie" checked', page.data)
        self.assertIn(b'value="g:adventure" checked', page.data)
        rows = list(csv.reader(io.StringIO(client.get("/export.csv", query_string=query).data.decode("utf-8-sig"))))
        self.assertEqual(["appid","title","playtime_status","minutes","hours","last_played","minutes_2weeks"], rows[0])
        self.assertEqual(["Quiet Harbor", "Lantern Ferry", "Amber Relay"], [r[1] for r in rows[1:]])
        narrow = client.get("/", query_string=query+[("q","lantern")]).data.split(b"<tbody>")[1]
        self.assertIn(b"Lantern Ferry", narrow)
        self.assertNotIn(b"Quiet Harbor", narrow)
        token = page.data.split(b'name="token" value="')[1].split(b'"')[0].decode()
        refreshed = client.post("/refresh", data={"token":token, "genre":["g:indie","g:adventure"]})
        self.assertEqual(["g:indie","g:adventure"], parse_qs(urlsplit(refreshed.location).query)["genre"])

    def test_partial_coverage_and_no_playtime_do_not_invent_a_genre_count(self):
        def fetch():
            raise SyncError("Incomplete.", partial=[Game(1,"Partial zero",0),Game(2,"Never measured",None)])
        provider = StaticGenres({1:PENDING,2:ACTION})
        page = create_app(Library(fetch),"Fixture",genre_provider=provider).test_client().get("/").data
        self.assertIn(b"available partial library",page)
        self.assertIn(b"1 of 2",page)
        self.assertIn(b"1 pending", page)
        self.assertIn(b"Unplayed share unavailable", page)
        self.assertIn(b"No titles with known playtime", page)
        self.assertNotIn(b"% unplayed", page)
        self.assertIn(b'aria-label="Action: 1 unknown"', page)
        self.assertNotIn(b'aria-label="Action: 0 unplayed', page)
        self.assertNotIn(b'aria-label="Action: 0 played', page)
