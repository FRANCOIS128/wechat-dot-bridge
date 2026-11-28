"""Prepare or report a first/follow-up pair sent manually from the owner's phone."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import secrets
import sqlite3


def probes(run):
    return [f"微信测速 {run}-{turn}，请只回复 OK。" for turn in ("A", "B")]


def elapsed_ms(start, end):
    if start is None or end is None:
        return None
    return round((end - start) * 1000, 2)


def lookup(db, prompt):
    probe = re.fullmatch(r"微信测速 ([A-Za-z0-9_-]{1,32}-[AB])，请只回复 OK。", prompt)
    if probe:
        tag = probe.group(1)
        pattern = re.compile(r"\s*微信测速\s*" + re.escape(tag)
                             + r"\s*[,，]\s*请只回复\s*OK\s*[.。．]?\s*")
        db.create_function("matches_latency_probe", 1, lambda body: int(bool(pattern.fullmatch(body))))
        rows = db.execute(
            "SELECT id FROM messages WHERE instr(text, ?) > 0 AND matches_latency_probe(text) LIMIT 2",
            (tag,),
        ).fetchall()
    else:
        rows = db.execute("SELECT id FROM messages WHERE text=? LIMIT 2", (prompt,)).fetchall()
    if len(rows) != 1:
        return {"status": "not_received" if not rows else "ambiguous_duplicate"}
    mid = rows[0][0]
    # Track the exact reply so an earlier progress notification cannot shorten the measurement.
    final_reply = db.execute("""
        SELECT t.at, t.reply_id FROM message_timeline t JOIN replies r ON r.client_id=t.reply_id
        WHERE t.message_id=? AND t.stage='weixin_accepted' AND r.message_id=t.message_id
        AND r.final=1 AND r.is_notice=0 AND r.attachment_id IS NULL AND r.status='accepted'
        AND trim(r.text)='OK' ORDER BY t.id LIMIT 1
    """, (mid,)).fetchone()
    accepted, reply_id = final_reply if final_reply else (None, None)
    queued = db.execute("""
        SELECT id, at FROM message_timeline
        WHERE message_id=? AND stage='reply_queued' AND reply_id=? ORDER BY id LIMIT 1
    """, (mid, reply_id)).fetchone()
    queued_id, queued_at = queued if queued else (None, None)
    # Only route activity that preceded reply enqueue can explain the answer.
    # Before completion this reports the route observed so far.
    route_rows = db.execute("""
        SELECT stage, MIN(at) FROM message_timeline
        WHERE message_id=? AND (? IS NULL OR id <= ?)
        AND stage IN ('received', 'warm_claim', 'warm_fallback', 'event_start')
        GROUP BY stage
    """, (mid, queued_id, queued_id))
    stages = dict(route_rows)
    received = stages.get('received')
    claimed = stages.get('warm_claim')
    webhook = stages.get('event_start')
    routes = {(False, False): 'unobserved', (True, False): 'warm_claim_only',
              (False, True): 'webhook_only', (True, True): 'warm_and_webhook'}
    route = routes[claimed is not None, webhook is not None]
    opened = db.execute(
        "SELECT MIN(at) FROM message_timeline WHERE message_id=? AND stage='warm_open'", (mid,)
    ).fetchone()[0]
    inline = db.execute("""
        SELECT json_type(CAST(body AS TEXT), '$.data.text') IS NOT NULL FROM deliveries
        WHERE message_id=? ORDER BY rowid DESC LIMIT 1
    """, (mid,)).fetchone()
    reads = db.execute(
        "SELECT count(*) FROM message_timeline WHERE message_id=? AND stage='read_result' AND outcome='ok'",
        (mid,),
    ).fetchone()[0]
    return {"status": "accepted_exact_OK" if accepted is not None else "waiting_for_exact_final_OK",
            "inline_text": bool(inline[0]) if inline else None, "observed_successful_reads": reads,
            "observed_route": route, "warm_fallback_before_OK_queue": 'warm_fallback' in stages,
            "warm_wait_opened_at": opened, "receive_to_warm_claim_ms": elapsed_ms(received, claimed),
            "warm_claim_to_OK_queue_ms": elapsed_ms(claimed, queued_at),
            "OK_queue_to_accept_ms": elapsed_ms(queued_at, accepted),
            "received_at": received, "accepted_at": accepted, "receive_to_OK_accept_ms": elapsed_ms(received, accepted)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", help="reuse a generated run label")
    parser.add_argument("--state-dir", type=Path, help="report on an existing bridge state directory (read only)")
    args = parser.parse_args()
    if args.state_dir and not args.run:
        parser.error("--state-dir requires --run")
    run = args.run or secrets.token_hex(4)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", run):
        parser.error("--run must be 1 to 32 letters, digits, underscores or hyphens")
    first, follow = probes(run)
    if not args.state_dir:
        print(f"Run {run}\nFirst (after idle): {first}\nFollow-up (after first OK appears): {follow}")
        return
    dbfile = args.state_dir / "bridge.sqlite3"
    if not dbfile.is_file():
        parser.error("no existing bridge.sqlite3 in the specified directory")
    with closing(sqlite3.connect(dbfile.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        results = [lookup(db, prompt) for prompt in (first, follow)]
    first_accepted = results[0].get("accepted_at")
    follow_received = results[1].get("received_at")
    gap = elapsed_ms(first_accepted, follow_received)
    print(json.dumps({"run": run, "first": results[0], "follow_up": results[1],
                      "first_accept_to_follow_received_ms": gap}, indent=2))


if __name__ == "__main__":
    main()
