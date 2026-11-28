import unittest

from dashboard import create_app
from library_data import Game, SyncError
from playtime_charts import summarize
from snapshot import Library


class ChartTests(unittest.TestCase):
    def test_counts_known_minutes_and_cumulative_shares(self):
        games = [Game(1, "First", 60), Game(2, "Second", 30), Game(3, "Third", 6),
                 Game(4, "Fourth", 4), Game(5, "Zero", 0), Game(6, "Unknown", None)]
        result = summarize(games)
        self.assertEqual([4, 1, 1], [s.count for s in result.breakdown])
        self.assertEqual(5, result.known_titles)
        self.assertEqual(100, result.known_minutes)
        self.assertAlmostEqual(100, sum(s.percent for s in result.breakdown))
        self.assertAlmostEqual(100 * 5 / 6, result.breakdown[-1].start)
        self.assertEqual(((1, 60.0), (3, 96.0), (4, 100.0)), result.checkpoints)
        self.assertEqual(((0, 0), (25, 60), (50, 90), (75, 96), (100, 100)), result.curve)

    def test_ties_rank_deterministically_and_top_ten_is_capped(self):
        games = [Game(i, "Tie", 1) for i in range(13, 1, -1)] + [Game(1, "Alpha", 1)]
        result = summarize(games)
        self.assertEqual(list(range(1, 11)), [game.appid for game in result.ranked])
        self.assertAlmostEqual(100 * 10 / 13, dict(result.checkpoints)[10])
        self.assertEqual(13, result.known_minutes)
        self.assertEqual((100, 100), result.curve[-1])

    def test_empty_zero_unknown_and_single_title(self):
        for games, known in [([], 0), ([Game(1, "A", None)], 0), ([Game(1, "B", 0)], 1)]:
            with self.subTest(games=games):
                result = summarize(games)
                self.assertEqual(known, result.known_titles)
                self.assertEqual(0, result.known_minutes)
                self.assertEqual(((), (), ()), (result.ranked, result.curve, result.checkpoints))
        solo = summarize([Game(1, "One minute", 1)])
        self.assertEqual(((1, 100),), solo.checkpoints)
        self.assertEqual(((0, 0), (100, 100)), solo.curve)
        many = summarize([Game(n, str(n), 1) for n in range(1, 10001)])
        self.assertLessEqual(len(many.curve), 104)
        self.assertEqual((100, 100), many.curve[-1])

    def test_partial_and_failed_responses_have_distinct_chart_states(self):
        def partial():
            raise SyncError("Incomplete.", partial=(Game(1, "<Leader>", 60), Game(2, "Hidden", None)))
        client = create_app(Library(partial), "Fixture").test_client()
        page = client.get("/?status=zero")
        overview, table = page.data.split(b'<table>', 1)
        self.assertIn(b"Partial library", overview)
        self.assertIn(b"2 available titles", overview)
        self.assertIn(b"&lt;Leader&gt;", overview)
        self.assertNotIn(b"&lt;Leader&gt;", table)
        self.assertIn(b"No games match", table)
        self.assertIn(b"100.0%", overview)
        self.assertNotIn("unsafe-inline", page.headers["Content-Security-Policy"])
        self.assertNotIn(b" style=", page.data)
        self.assertNotIn(b"<script", page.data)

        def unavailable():
            raise SyncError("Unavailable.")
        fail = create_app(Library(unavailable), "Fixture").test_client().get("/")
        self.assertNotIn(b'id="concentration-title"', fail.data)
        for value, text in [(0, b"Known playtime totals zero"), (None, b"Playtime is unknown for every")]:
            client = create_app(Library(lambda: (Game(1, "Sample", value),)), "Fixture").test_client()
            final = client.get("/").data
            self.assertIn(text, final)
            self.assertNotIn(b'class="curve-line"', final)
