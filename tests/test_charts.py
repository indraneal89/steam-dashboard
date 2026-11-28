import unittest
from dashboard import create_app
from library_data import Game
from playtime_charts import BUCKETS, summarize
from snapshot import Library


class ChartTests(unittest.TestCase):
    def test_bucket_boundaries_and_top_recent_shares(self):
        minutes = [0,None,1,119,120,599,600,2999,3000,11999,12000]
        games = [Game(i+1, f"Title {i}", m, None, i if m else None) for i,m in enumerate(minutes)]
        summary = summarize(games)
        self.assertEqual([2,2,2,2,1],list(summary.buckets.values()))
        self.assertAlmostEqual(100, summary.top_share)
        self.assertEqual(5,len(summary.recent))
        self.assertEqual(9,summary.recent_count)
        client = create_app(Library(lambda: games),"Fixture").test_client()
        for key,count in summary.buckets.items():
            page = client.get("/",query_string={"hours":key}).data
            self.assertEqual(count,page.count(b'<th scope="row">'))
            self.assertIn(b"11 titles in the full snapshot",page)
        self.assertIn(b"Nothing played in the last two weeks",create_app(Library(lambda: ()),"Fixture").test_client().get("/").data)
    def test_legacy_snapshot_does_not_claim_zero_recent_playtime(self):
        app = create_app(Library(lambda: (Game(1, "Legacy", 30),)), "Fixture")
        page = app.test_client().get("/").data
        self.assertIn(b"Two-week playtime unavailable.", page)
        self.assertNotIn(b"Nothing played in the last two weeks.", page)

    def test_rank_ties_and_unknown_time(self):
        result = summarize([Game(i,"Tie",1) for i in range(15,0,-1)]+[Game(16,"Unknown",None)])
        self.assertEqual(list(range(1,11)),[g.appid for g in result.ranked])
        self.assertEqual(15,result.known_titles)
        self.assertAlmostEqual(100*10/15,result.top_share)
