import csv
import io
import json
import re
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from dashboard import create_app, private_origin
from library_data import COLUMNS, DEMO_GAMES, Game, SyncError, csv_text, import_csv, normalize, select_games
from snapshot import DiskCache, Library, Snapshot, TTL
from steam_source import CREDENTIAL, ENDPOINT, SteamSource, read_api_key, retry_delay


HERE = Path(__file__).parent
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
FAKE = "synthetic-unit-test-value"


def payload(rows):
    return {"response": {"game_count": len(rows), "games": rows}}


class GameTests(unittest.TestCase):
    def test_classification_uses_raw_minutes(self):
        values = [0, 1, 59, 60, None, -1, "0", True, 1.5]
        rows = [{"appid": i, "playtime_forever": value} for i, value in enumerate(values, 1)]
        rows.append({"appid": 10})
        games = normalize(payload(rows))
        self.assertEqual(["zero", "played", "played", "played"] + ["unknown"] * 6, [g.status for g in games])
        self.assertEqual(["0.00", "0.02", "0.98", "1.00"], [g.hours for g in games[:4]])
        self.assertEqual("", games[-1].hours)
        self.assertEqual("App 10", games[-1].title)

    def test_private_empty_and_partial_are_distinct(self):
        self.assertEqual((), normalize(payload([])))
        for response in [{}, {"game_count": 0}, {"games": []}]:
            with self.subTest(response=response), self.assertRaises(SyncError):
                normalize({"response": response})
        for broken in [{"appid": 4}, {"appid": True}, None]:
            with self.subTest(broken=broken), self.assertRaises(SyncError) as exc:
                normalize(payload([{"appid": 4}, broken]))
            self.assertEqual([4], [g.appid for g in exc.exception.partial])

    def test_search_filter_and_hours_order_with_unknown_last(self):
        selected = select_games(DEMO_GAMES, "COMET", "played", "title")
        self.assertEqual(["Paper Comet"], [g.title for g in selected])
        self.assertEqual([0, 1, 90, None], [g.minutes for g in select_games(DEMO_GAMES, "", "", "hours")])
        self.assertEqual([90, 1, 0, None], [g.minutes for g in select_games(DEMO_GAMES, "", "", "hours_desc")])

    def test_csv_safe_exact_columns_and_roundtrip(self):
        titles = ["=1+2", " \t@SUM(1)", "+X", "-8", "\tTest", "'Name", "＝1+2", '�t�, "part II"\nnext']
        games = [Game(i, name, None if i % 2 else i) for i, name in enumerate(titles, 1)]
        data = csv_text(games)
        rows = list(csv.reader(io.StringIO(data, newline="")))
        self.assertEqual(list(COLUMNS), rows[0])
        for row in rows[1:-1]:
            self.assertTrue(row[1].startswith("'"))
        self.assertEqual(["unknown", "", ""], rows[1][2:5])
        with tempfile.TemporaryDirectory(dir=HERE) as temp:
            path = Path(temp) / "input.csv"
            path.write_bytes(b"\xef\xbb\xbf" + data.encode())
            self.assertEqual(tuple(games), import_csv(path))
            for invalid in [data + data.splitlines()[1] + "\r\n", "appid,title\n4,A\n",
                            csv_text([Game(4, "A", 0)]).replace(",zero,", ",played,")]:
                path.write_text(invalid, encoding="utf-8")
                with self.assertRaises(ValueError):
                    import_csv(path)


class SteamTests(unittest.TestCase):
    def test_vault_uses_exact_generic_target_only_mocked(self):
        import win32cred
        with patch.object(win32cred, "CredRead", return_value={"CredentialBlob": FAKE.encode("utf-16-le")}) as read:
            self.assertEqual(FAKE, read_api_key())
            read.assert_called_once_with(CREDENTIAL, win32cred.CRED_TYPE_GENERIC)
        import pywintypes
        with patch.object(win32cred, "CredRead", side_effect=pywintypes.error(1168, "CredRead", FAKE)):
            with self.assertRaises(SyncError) as exc:
                read_api_key()
            self.assertNotIn(FAKE, str(exc.exception))

    def source(self, replies):
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.side_effect = replies
        self.session = session
        self.sleep = MagicMock()
        return SteamSource("7" * 17, lambda: FAKE, lambda: session, self.sleep)

    @staticmethod
    def reply(status, body=None, delay=None):
        result = MagicMock()
        result.__enter__.return_value = result
        result.status_code = status
        result.headers = {"Retry-After": delay} if delay else {}
        result.json.return_value = body
        return result

    def test_success_header_only_https_redirects_off_and_free_games_excluded(self):
        source = self.source([self.reply(200, payload([{"appid": 42, "playtime_forever": 5}]))])
        self.assertEqual(5, source()[0].minutes)
        args, kwargs = self.session.get.call_args
        self.assertEqual((ENDPOINT,), args)
        self.assertTrue(ENDPOINT.startswith("https://api.steampowered.com/"))
        self.assertEqual({"x-webapi-key": FAKE}, kwargs["headers"])
        self.assertNotIn(FAKE, repr(kwargs["params"]))
        params = json.loads(kwargs["params"]["input_json"])
        self.assertTrue(params["include_appinfo"])
        self.assertFalse(params["include_played_free_games"])
        self.assertFalse(kwargs["allow_redirects"])
        self.assertFalse(self.session.trust_env)
        self.assertEqual((3, 8), kwargs["timeout"])

    def test_transient_retry_limit_and_long_retry_after(self):
        source = self.source([requests.Timeout(FAKE), self.reply(503), self.reply(200, payload([]))])
        self.assertEqual((), source())
        self.assertEqual([0.5, 1.0], [c.args[0] for c in self.sleep.call_args_list])
        source = self.source([self.reply(429, delay="120")])
        with self.assertRaises(SyncError) as exc:
            source()
        self.assertEqual(120, exc.exception.retry_after)
        self.sleep.assert_not_called()
        source = self.source([requests.Timeout(FAKE) for _ in range(3)])
        with self.assertRaises(SyncError) as exc:
            source()
        self.assertEqual(3, self.session.get.call_count)
        self.assertNotIn(FAKE, str(exc.exception))
        self.assertEqual(0, retry_delay("not a date"))

    def test_denial_redirect_and_malformed_body_do_not_retry_or_echo(self):
        malformed = self.reply(200)
        malformed.json.side_effect = ValueError(FAKE)
        for response in (self.reply(401), self.reply(403), self.reply(302), malformed):
            source = self.source([response])
            with self.subTest(response=response.status_code), self.assertRaises(SyncError) as exc:
                source()
            self.assertNotIn(FAKE, str(exc.exception))
            self.sleep.assert_not_called()


class SnapshotTests(unittest.TestCase):
    def test_fresh_cache_survives_restart_failed_or_partial_refresh_and_recovers(self):
        tick = [0]
        def now():
            return NOW + timedelta(seconds=tick[0])
        with tempfile.TemporaryDirectory(dir=HERE) as temp:
            path = Path(temp) / "account.json"
            cache = DiskCache(path)
            upstream = MagicMock(side_effect=[DEMO_GAMES, SyncError("Partial.", partial=DEMO_GAMES[:1]),
                                              SyncError("Unavailable."), DEMO_GAMES[:2]])
            def build():
                return Library(upstream, cache, now, lambda: tick[0])
            initial = build().view()
            original = path.read_bytes()
            library = build()
            tick[0] = TTL - 1
            self.assertFalse(library.view().stale)
            upstream.assert_called_once()
            tick[0] = TTL
            def after_refresh():
                library.view()
                with library.changed:
                    self.assertTrue(library.changed.wait_for(lambda: library.worker is None, timeout=3))
                return library.view()
            failed = after_refresh()
            self.assertTrue(failed.stale)
            self.assertEqual(initial.games, failed.games)
            self.assertEqual(initial.synced_at, failed.synced_at)
            self.assertEqual(original, path.read_bytes())
            library.view(force=True)
            self.assertEqual(2, upstream.call_count)
            tick[0] += 60
            self.assertTrue(after_refresh().stale)
            tick[0] += 60
            self.assertEqual(2, len(after_refresh().games))
            self.assertFalse(library.view().stale)
            self.assertEqual(now(), cache.read().synced_at)
            self.assertEqual(4, upstream.call_count)

    def test_partial_first_attempt_is_labeled_and_never_saved(self):
        cache = MagicMock()
        cache.read.return_value = None
        upstream = MagicMock(side_effect=SyncError("Incomplete.", partial=DEMO_GAMES[:1]))
        view = Library(upstream, cache).view()
        self.assertIsNone(view.synced_at)
        self.assertTrue(view.partial)
        self.assertEqual(1, len(view.games))
        cache.write.assert_not_called()

    def test_atomic_write_failure_preserves_previous_file(self):
        with tempfile.TemporaryDirectory(dir=HERE) as temp:
            cache = DiskCache(Path(temp) / "library.json")
            original = Snapshot(DEMO_GAMES, NOW)
            cache.write(original)
            with patch("snapshot.os.replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    cache.write(Snapshot((), NOW))
            self.assertEqual(original, cache.read())
            self.assertEqual([cache.path], list(Path(temp).iterdir()))
            cache.path.write_bytes(b"{invalid")
            self.assertIsNone(cache.read())

    def test_concurrent_refreshes_are_coalesced(self):
        gate = threading.Barrier(4)
        upstream = MagicMock(return_value=DEMO_GAMES)
        library = Library(upstream)
        def refresh(_):
            gate.wait(timeout=5)
            return library.view(force=True).games
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual([DEMO_GAMES] * 4, list(pool.map(refresh, range(4))))
        upstream.assert_called_once()


class WebTests(unittest.TestCase):
    def test_refresh_referrer_policy_and_csrf_rejection(self):
        origin = "http://127.0.0.1:8765"
        library = Library(lambda: DEMO_GAMES)
        client = create_app(library, "Fixture").test_client()
        page = client.get("/", base_url=origin)
        self.assertEqual("same-origin", page.headers["Referrer-Policy"])
        token = re.search(rb'name="token" value="([a-f0-9]+)"', page.data).group(1).decode()
        invalid = [
            ("foreign site", {"token": token}, "https://elsewhere.invalid"),
            ("mismatched port", {"token": token}, "http://127.0.0.1:9999"),
            ("opaque origin", {"token": token}, "null"),
            ("missing token", {}, origin),
            ("incorrect token", {"token": "invalid"}, origin),
        ]
        with patch.object(library, "view", wraps=library.view) as refresh:
            for scenario, form, submitted_origin in invalid:
                with self.subTest(scenario=scenario):
                    response = client.post("/refresh", base_url=origin, data=form,
                                           headers={"Origin": submitted_origin})
                    self.assertEqual(403, response.status_code)
                    refresh.assert_not_called()
            valid = client.post("/refresh", base_url=origin, data={"token": token},
                                headers={"Origin": origin, "Sec-Fetch-Site": "same-origin"})
            self.assertEqual(303, valid.status_code)
            refresh.assert_called_once_with(force=True)

    def test_filters_export_csrf_host_and_private_origin(self):
        app = create_app(Library(lambda: DEMO_GAMES), "Fixture", public_origin="https://example.test.ts.net:8443")
        client = app.test_client()
        root = client.get("/?status=zero")
        self.assertEqual(200, root.status_code)
        overview, table = root.data.split(b"<tbody>", 1)
        self.assertIn(b"Northbound", overview)
        self.assertIn(b"Quiet Harbor", table)
        self.assertNotIn(b"Northbound", table)
        self.assertIn("no-store", root.headers["Cache-Control"])
        token = re.search(rb'name="token" value="([a-f0-9]+)"', root.data).group(1).decode()
        for form, headers in [({}, {}), ({"token": token}, {"Origin": "https://elsewhere.invalid"}),
                              ({"token": token}, {"Sec-Fetch-Site": "cross-site"})]:
            self.assertEqual(403, client.post("/refresh", data=form, headers=headers).status_code)
        origin = "https://example.test.ts.net:8443"
        ok = client.post("/refresh", base_url=origin, data={"token": token, "status": "zero"}, headers={"Origin": origin})
        self.assertEqual(303, ok.status_code)
        self.assertIn("status=zero", ok.headers["Location"])
        self.assertEqual(400, client.get("/", headers={"Host": "wrong.invalid"}).status_code)
        self.assertEqual(405, client.get("/refresh").status_code)
        self.assertEqual(413, client.post("/refresh", data={"payload": "x" * 9000}).status_code)
        self.assertEqual(origin, private_origin(origin))
        export = client.get("/export.csv?status=unknown")
        rows = list(csv.reader(io.StringIO(export.data.decode("utf-8-sig"))))
        self.assertEqual([list(COLUMNS), ["104", "Signal Garden", "unknown", "", "", "", ""]], rows)

    def test_no_snapshot_no_empty_library_export_and_safe_html(self):
        no_data = Library(MagicMock(side_effect=SyncError("Credential unavailable.")))
        client = create_app(no_data, "Test").test_client()
        self.assertIn(b"Credential unavailable.", client.get("/").data)
        self.assertEqual(503, client.get("/export.csv").status_code)
        partial = Library(MagicMock(side_effect=SyncError("Partial.", partial=[Game(1, "<script>", None)])))
        client = create_app(partial, "Test").test_client()
        page = client.get("/").data
        self.assertIn(b"Showing available rows only", page)
        self.assertIn(b"&lt;script&gt;", page)
        self.assertIn("partial", client.get("/export.csv").headers["Content-Disposition"])
