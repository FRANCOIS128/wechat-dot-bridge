"""One bounded, owner-scoped follow-up handoff. Webhook delivery remains the fallback."""

from dataclasses import dataclass
import json
import secrets
import time

from .errors import BridgeError
from .timing import record


MAX_WAIT_SECONDS = 30
ANCHOR_MAX_AGE = 30
FALLBACK_SECONDS = 20


@dataclass(frozen=True)
class WarmWaiter:
    token: str
    subscription_id: str
    account: str
    owner: str
    after_rowid: int
    replied_at: float
    deadline: float


class WarmFollowups:
    """Methods share the Events instance and Store transaction lock with the webhook worker."""

    _warm_waiter = None

    def _warm_scope(self):
        binding = self.store.get_binding()
        if not binding or not binding["enabled"] or binding["status"] != "ready":
            return None
        rows = self.store.db.execute("""SELECT id, principal, arguments FROM subscriptions
            WHERE status='active' AND (expires_at=0 OR expires_at>?)""", (self.clock(),)).fetchall()
        if len(rows) != 1:
            return None
        row = rows[0]
        if (json.loads(row["principal"]) != [binding["id"], binding["owner"]]
                or json.loads(row["arguments"]).get("inline_text") is not True):
            return None
        return row["id"], binding["id"], binding["owner"]

    def begin_warm_wait(self, after_message_id, timeout_seconds):
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= MAX_WAIT_SECONDS:
            raise BridgeError("invalid_wait_seconds")
        with self.store._transaction():
            scope = self._warm_scope()
            if not scope:
                raise BridgeError("warm_wait_unavailable")
            now = time.monotonic()
            if self._warm_waiter and self._warm_waiter.deadline > now:
                raise BridgeError("warm_wait_in_use")
            subscription_id, account, owner = scope
            # Require a recent, real final reply to an event from this subscription.
            # Do not extend an old anchor's window by repeatedly issuing waits.
            anchor = self.store.db.execute("""SELECT m.rowid, MAX(r.created_at) AS replied_at
                FROM messages m JOIN replies r ON r.message_id=m.id
                JOIN deliveries d ON d.message_id=m.id AND d.subscription_id=?
                WHERE m.id=? AND m.account=? AND m.peer=? AND r.final=1 AND r.is_notice=0
                AND r.status IN ('queued','sending','accepted')
                AND (d.status IN ('sending','acknowledged') OR EXISTS (
                     SELECT 1 FROM message_timeline WHERE message_id=m.id AND stage='warm_claim'))
                AND NOT EXISTS (SELECT 1 FROM message_timeline WHERE message_id=m.id AND stage='warm_open')
                GROUP BY m.rowid""", (subscription_id, after_message_id, account, owner)).fetchone()
            if not anchor or not 0 <= self.clock() - anchor["replied_at"] <= ANCHOR_MAX_AGE:
                raise BridgeError("warm_anchor_unavailable")
            token = secrets.token_hex(16)
            record(self.store, after_message_id, "warm_open")
            self._warm_waiter = WarmWaiter(token, *scope, anchor["rowid"], anchor["replied_at"],
                                           now + timeout_seconds)
            return token

    def _warm_candidate(self, scope):
        """Only the immediate next owner message can bypass a webhook. Caller holds Store lock."""
        waiter = self._warm_waiter
        if not waiter:
            return None
        if (time.monotonic() >= waiter.deadline
                or scope != (waiter.subscription_id, waiter.account, waiter.owner)):
            self._warm_waiter = None
            return None
        row = self.store.db.execute("""SELECT m.id, m.text, m.is_plain_text, m.created_at, w.state,
                   (SELECT min(at) FROM message_timeline WHERE message_id=m.id AND stage='received') AS received_at,
                   d.event_id, d.status, d.attempts, d.error, d.body
            FROM messages m JOIN message_work w ON w.message_id=m.id
            LEFT JOIN deliveries d ON d.message_id=m.id AND d.subscription_id=?
            WHERE m.rowid>? AND m.account=? AND m.peer=? ORDER BY m.rowid LIMIT 1""",
            (waiter.subscription_id, waiter.after_rowid, waiter.account, waiter.owner)).fetchone()
        if row is None:
            return None
        if (not row["is_plain_text"] or row["state"] != "waiting"
                or row["received_at"] is None or row["received_at"] < waiter.replied_at
                or (row["event_id"] is not None and (
                    row["status"] != "pending" or row["attempts"] or row["error"]
                    or "text" not in json.loads(row["body"])["data"]))):
            self._warm_waiter = None
            return None
        return row

    def poll_warm_wait(self, token):
        with self.store._transaction():
            waiter = self._warm_waiter
            if not waiter or waiter.token != token:
                return {"status": "timeout"}
            row = self._warm_candidate(self._warm_scope())
            if row is None:
                return None if self._warm_waiter else {"status": "timeout"}
            mid = row["id"]
            # Use exactly the same event body and filtering as the regular path.
            body = row["body"] or self._enqueue_event(waiter.subscription_id, mid, row["created_at"],
                                                      row["text"], self.clock())
            data = json.loads(body)["data"]
            self._warm_waiter = None
            if "text" not in data:
                return {"status": "timeout"}
            # Even a cancelled tool call or process exit now falls back by deadline.
            self.store.db.execute("""UPDATE deliveries SET next_attempt=?, error='warm_claimed'
                WHERE subscription_id=? AND message_id=?""",
                (self.clock() + FALLBACK_SECONDS, waiter.subscription_id, mid))
            record(self.store, mid, "warm_claim")
            return {"status": "message", **data}

    def end_warm_wait(self, token):
        with self.store.lock:
            if self._warm_waiter and self._warm_waiter.token == token:
                self._warm_waiter = None
