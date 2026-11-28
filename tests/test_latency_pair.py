import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts.benchmark_text import measure_pair
from scripts.live_latency import lookup, probes


class LiveLatencyTests(unittest.TestCase):
    def test_prepared_pair_matches_exact_final_replies_on_both_paths(self):
        for inline in (False, True):
            with self.subTest(inline=inline), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp).resolve() / "test-state"
                first, follow = probes("synthetic")
                measure_pair(state, inline, texts=(first, follow))
                db = sqlite3.connect(state / "bridge.sqlite3")
                self.addCleanup(db.close)
                first_sample, follow_sample = (lookup(db, text) for text in (first, follow))
                for sample in (first_sample, follow_sample):
                    self.assertEqual(sample["status"], "accepted_exact_OK")
                    self.assertEqual(sample["inline_text"], inline)
                    self.assertEqual(sample["observed_successful_reads"], 0 if inline else 1)
                    self.assertGreaterEqual(sample["receive_to_OK_accept_ms"], 0)
                self.assertGreaterEqual(follow_sample["received_at"], first_sample["accepted_at"])
                self.assertEqual(lookup(db, "unrelated")["status"], "not_received")
                db.execute("UPDATE replies SET final=0")
                self.assertIsNone(lookup(db, follow)["receive_to_OK_accept_ms"])

    def test_warm_route_counts_only_activity_before_final_ok_is_queued(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve() / "state"
            first, follow = probes("warm-route")
            measure_pair(state, True, texts=(first, follow))
            db = sqlite3.connect(state / "bridge.sqlite3")
            self.addCleanup(db.close)
            mid, reply_id = db.execute("""
                SELECT m.id, r.client_id FROM messages m JOIN replies r ON r.message_id=m.id
                WHERE m.text=?
            """, (follow,)).fetchone()
            for before_reply, expected in [
                (["warm_claim"], "warm_claim_only"),
                (["warm_claim", "warm_fallback", "event_start"], "warm_and_webhook"),
            ]:
                with self.subTest(expected=expected):
                    db.execute("DELETE FROM message_timeline WHERE message_id=?", (mid,))
                    stages = ["received", *before_reply, "reply_queued", "event_start",
                              "warm_fallback", "weixin_accepted"]
                    db.executemany("""
                        INSERT INTO message_timeline(message_id, stage, at, reply_id)
                        VALUES(?, ?, ?, ?)
                    """, [(mid, stage, i, reply_id if stage in ("reply_queued", "weixin_accepted") else None)
                          for i, stage in enumerate(stages)])
                    sample = lookup(db, follow)
                    self.assertEqual(sample["observed_route"], expected)
                    self.assertEqual(sample["warm_fallback_before_OK_queue"], "warm_fallback" in before_reply)
