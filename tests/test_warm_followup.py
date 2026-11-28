"""Owner-scoped handoff through the same durable inbox and signed webhook fallback."""

import base64
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_events as event_fixtures
from wechat_dot_bridge.errors import BridgeError
from wechat_dot_bridge.events import Events
from wechat_dot_bridge.store import Store
from wechat_dot_bridge.warm_followup import FALLBACK_SECONDS


class WarmFollowupTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.clock = event_fixtures.FakeClock()
        self.store = Store(self.directory.name, clock=self.clock)
        self.addCleanup(self.store.close)
        self.callback = event_fixtures.Callback()
        self.events = Events(self.store, ["callback.example.com"], self.callback, self.clock)
        self.store.import_binding(dict(id="bot", owner="owner", token="fixture-token",
                                       base_url="https://ilinkai.weixin.qq.com"))
        self.store.set_enabled(True)
        self.params = {"name": "weixin.message", "arguments": {"inline_text": True},
                       "delivery": {"mode": "webhook", "url": "https://callback.example.com/events",
                                    "secret": "whsec_" + base64.b64encode(b"S" * 32).decode()}}
        self.sid = self.events.subscribe(self.params)["id"]

    def add(self, text, plain=True):
        self.store.ingest("bot", [dict(source_id=text, peer="owner", text=text, is_plain_text=plain,
            created_at=self.clock(), context_token="fixture-context")], text)
        return self.store.db.execute("SELECT id FROM messages WHERE source_id=?", (text,)).fetchone()[0]

    def anchor(self):
        mid = self.add("first")
        self.assertTrue(self.events.deliver_once())
        self.store.queue_reply(mid, "answer", reply_key="final")
        return mid

    def timeline(self, mid):
        return [r[0] for r in self.store.db.execute(
            "SELECT stage FROM message_timeline WHERE message_id=? ORDER BY id", (mid,))]

    def test_claimed_followup_finishes_without_second_webhook(self):
        anchor = self.anchor()
        wait_id = self.events.begin_warm_wait(anchor, 30)
        self.assertIsNone(self.events.poll_warm_wait(wait_id))
        mid = self.add("followup")
        self.assertFalse(self.events.deliver_once())
        expected = {"status": "message", "message_id": mid, "text": "followup"}
        self.assertEqual(self.events.poll_warm_wait(wait_id), expected)
        self.events.end_warm_wait(wait_id)
        self.store.queue_reply(mid, "followup answer", reply_key="final")
        self.clock.now += FALLBACK_SECONDS + 1
        self.assertFalse(self.events.deliver_once())
        self.assertIn("warm_claim", self.timeline(mid))
        self.assertNotIn("event_start", self.timeline(mid))
        self.assertEqual(self.events.poll_warm_wait(wait_id), {"status": "timeout"})
        # A genuinely new reply can anchor the next bounded wait.
        third = self.events.begin_warm_wait(mid, 10)
        self.events.end_warm_wait(third)

    def test_next_message_can_arrive_just_before_wait_but_attempted_event_always_wins(self):
        anchor = self.anchor()
        mid = self.add("first followup")
        wait_id = self.events.begin_warm_wait(anchor, 10)
        self.assertEqual(self.events.poll_warm_wait(wait_id)["message_id"], mid)
        self.store.queue_reply(mid, "ok", reply_key="final")
        third = self.add("second followup")
        self.assertTrue(self.events.deliver_once())
        wait_id = self.events.begin_warm_wait(mid, 10)
        self.assertEqual(self.events.poll_warm_wait(wait_id), {"status": "timeout"})
        self.assertNotIn("warm_claim", self.timeline(third))

    def test_missing_reply_falls_back_once_after_restart_even_if_tool_disconnected(self):
        anchor = self.anchor()
        wait_id = self.events.begin_warm_wait(anchor, 30)
        mid = self.add("followup")
        self.events.poll_warm_wait(wait_id)
        self.store.close()
        self.store = Store(self.directory.name, clock=self.clock)
        self.addCleanup(self.store.close)
        self.events = Events(self.store, ["callback.example.com"], self.callback, self.clock)
        self.assertFalse(self.events.deliver_once())
        self.clock.now += FALLBACK_SECONDS + 1
        self.assertTrue(self.events.deliver_once())
        data = json.loads(self.callback.calls[-1][1])["data"]
        self.assertEqual(data, {"message_id": mid, "text": "followup"})
        self.assertEqual(self.timeline(mid).count("warm_fallback"), 1)
        self.assertFalse(self.events.deliver_once())

    def test_active_wait_cannot_be_replaced_or_reused_and_release_is_immediate(self):
        anchor = self.anchor()
        wait_id = self.events.begin_warm_wait(anchor, 30)
        with self.assertRaisesRegex(BridgeError, "warm_wait_in_use"):
            self.events.begin_warm_wait(anchor, 30)
        self.events.end_warm_wait("wrong-token")
        self.add("followup")
        self.assertFalse(self.events.deliver_once())
        self.events.end_warm_wait(wait_id)
        self.assertTrue(self.events.deliver_once())
        with self.assertRaisesRegex(BridgeError, "warm_anchor_unavailable"):
            self.events.begin_warm_wait(anchor, 30)

    def test_freshness_bounds_and_subscription_loss(self):
        anchor = self.anchor()
        with self.assertRaisesRegex(BridgeError, "invalid_wait_seconds"):
            self.events.begin_warm_wait(anchor, 31)
        self.clock.now += 31
        with self.assertRaisesRegex(BridgeError, "warm_anchor_unavailable"):
            self.events.begin_warm_wait(anchor, 10)
        mid = self.add("new")
        self.assertTrue(self.events.deliver_once())
        self.store.queue_reply(mid, "ok")
        wait_id = self.events.begin_warm_wait(mid, 10)
        self.events.cancel_by_id(self.sid)
        self.assertEqual(self.events.poll_warm_wait(wait_id), {"status": "timeout"})
        self.events.subscribe({**self.params, "arguments": {}})
        with self.assertRaisesRegex(BridgeError, "warm_wait_unavailable"):
            self.events.begin_warm_wait(mid, 10)

    def test_negative_controls_media_and_stale_pending(self):
        anchor = self.anchor()
        wait_id = self.events.begin_warm_wait(anchor, 10)
        self.add("quoted or media", plain=False)
        self.assertTrue(self.events.deliver_once())
        self.assertEqual(self.events.poll_warm_wait(wait_id), {"status": "timeout"})
        self.assertNotIn("text", json.loads(self.callback.calls[-1][1])["data"])

    def test_oversize_plain_text_stays_on_regular_read_path(self):
        anchor = self.anchor()
        self.events.begin_warm_wait(anchor, 10)
        self.store.ingest("bot", [dict(source_id="escaped", peer="owner", text="\x01" * 65000,
            created_at=self.clock(), context_token="fixture-context")], "next")
        self.assertTrue(self.events.deliver_once())
        self.assertEqual(set(json.loads(self.callback.calls[-1][1])["data"]), {"message_id"})

    def test_cannot_steal_earlier_unanswered_message(self):
        mid = self.add("prior")
        self.assertTrue(self.events.deliver_once())
        self.add("already waiting while first task was running")
        self.clock.now += 5
        self.store.queue_reply(mid, "ok")
        wait_id = self.events.begin_warm_wait(mid, 10)
        self.assertEqual(self.events.poll_warm_wait(wait_id), {"status": "timeout"})
        self.assertTrue(self.events.deliver_once())

    def test_timed_out_wait_falls_back_and_progress_alone_does_not_hide_unfinished_work(self):
        mid = self.anchor()
        with patch("wechat_dot_bridge.warm_followup.time.monotonic", return_value=100):
            wait_id = self.events.begin_warm_wait(mid, 10)
        with patch("wechat_dot_bridge.warm_followup.time.monotonic", return_value=111):
            self.assertEqual(self.events.poll_warm_wait(wait_id), {"status": "timeout"})
        second = self.add("second")
        self.assertTrue(self.events.deliver_once())
        self.store.queue_reply(second, "answer")
        wait_id = self.events.begin_warm_wait(second, 10)
        third = self.add("third")
        self.events.poll_warm_wait(wait_id)
        self.store.queue_reply(third, "working", reply_key="progress", final=False)
        self.clock.now += FALLBACK_SECONDS + 1
        self.assertTrue(self.events.deliver_once())
        self.assertIn("event_start", self.timeline(third))

    def test_failed_final_gets_fallback_and_uncertain_final_never_replays(self):
        for outcome in ("failed", "uncertain", "accepted"):
            with self.subTest(outcome=outcome):
                anchor = self.add("anchor " + outcome)
                self.assertTrue(self.events.deliver_once())
                self.store.queue_reply(anchor, "previous")
                sent = self.store.claim_send()
                self.store.finish_send(anchor, "accepted", reply_id=sent["reply_id"])
                wait_id = self.events.begin_warm_wait(anchor, 10)
                mid = self.add("next " + outcome)
                self.events.poll_warm_wait(wait_id)
                self.store.queue_reply(mid, "response", reply_key="final")
                self.clock.now += FALLBACK_SECONDS + 1
                self.assertFalse(self.events.deliver_once())
                sent = self.store.claim_send()
                self.assertFalse(self.events.deliver_once())
                self.store.finish_send(mid, outcome, reply_id=sent["reply_id"])
                self.assertEqual(self.events.deliver_once(), outcome == "failed")
                self.events.subscribe(self.params)
                self.assertFalse(self.events.deliver_once())

    def test_concurrent_poll_and_event_worker_do_not_dispatch_the_same_candidate(self):
        anchor = self.anchor()
        wait_id = self.events.begin_warm_wait(anchor, 10)
        mid = self.add("followup")
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(self.events.poll_warm_wait, wait_id)
            second = pool.submit(self.events.poll_warm_wait, wait_id)
            delivery = pool.submit(self.events.deliver_once)
            results = [first.result(), second.result()]
            self.assertFalse(delivery.result())
        self.assertCountEqual([result["status"] for result in results], ["message", "timeout"])
        self.assertEqual(self.timeline(mid).count("warm_claim"), 1)
