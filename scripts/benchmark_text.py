"""Paired, offline benchmark of an already subscribed local WeChat Dot Bridge."""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
from statistics import median
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_pipeline import ACCOUNT, CALLBACK_URL, CONTEXT, OWNER, SIGNING_SECRET, FixtureWeixin
from wechat_dot_bridge.events import Events
from wechat_dot_bridge.mcp import MCPServer
from wechat_dot_bridge.store import Store
from wechat_dot_bridge.transport import WeixinWorker


def call(server, name, arguments):
    result = server.handle({"id": 1, "jsonrpc": "2.0", "method": "tools/call",
                            "params": {"name": name, "arguments": arguments}})
    if "error" in result or result["result"]["isError"]:
        raise RuntimeError(f"{name} failed")
    return result["result"]["structuredContent"]


def measure_pair(state, inline, texts=("微信延迟测试 1；请仅回复 OK。", "微信延迟测试 2；请仅回复 OK。")):
    delivered = []

    def callback(url, body, headers):
        payload = json.loads(body)
        if payload.get("type") == "verification":
            return 200, json.dumps({"challenge": payload["challenge"]}).encode()
        delivered.append(payload["data"])
        return 200, b"{}"

    store = Store(state)
    try:
        store.import_binding({"id": ACCOUNT, "owner": OWNER, "token": "synthetic-benchmark",
                              "base_url": "https://ilinkai.weixin.qq.com"})
        store.set_enabled(True)
        transport = FixtureWeixin(time.time)
        worker = WeixinWorker(store, transport)
        events = Events(store, allowed_hosts=["callback.example.com"], post=callback)
        server = MCPServer(store, events)
        events.subscribe({"name": "weixin.message", "arguments": {"inline_text": True} if inline else {},
                          "delivery": {"mode": "webhook", "url": CALLBACK_URL, "secret": SIGNING_SECRET}})
        elapsed = []
        for index, content in enumerate(texts, start=1):
            wire = {"message_id": index, "from_user_id": OWNER, "to_user_id": ACCOUNT,
                    "create_time_ms": int(time.time() * 1000), "message_type": 1,
                    "message_state": 2, "context_token": CONTEXT,
                    "item_list": [{"type": 1, "text_item": {"text": content}}]}
            transport.poll_response = {"ret": 0, "msgs": [wire], "get_updates_buf": str(index)}
            start = time.perf_counter_ns()
            if not worker.poll_once() or not events.deliver_once():
                raise RuntimeError("Missing inbound event")
            data = delivered.pop()
            mid = data["message_id"]
            if ("text" in data) != inline:
                raise RuntimeError("Event payload does not match selected subscription")
            text = data["text"] if inline else call(server, "read_weixin_message", {"message_id": mid})["text"]
            if text != content:
                raise RuntimeError("Simulated recipient did not obtain the complete message")
            result = call(server, "reply_weixin_message", {"message_id": mid, "text": "OK", "reply_key": "ok"})
            if result["status"] != "queued" or not worker.send_once():
                raise RuntimeError("No reply dispatched")
            elapsed.append((time.perf_counter_ns() - start) / 1e6)
            status = call(server, "get_weixin_send_status", {"message_id": mid})
            if status["status"] != "accepted" or len(transport.posts) != index:
                raise RuntimeError("Simulated WeChat did not accept exactly one reply")
        return elapsed
    finally:
        store.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=25, help="number of fresh first/follow-up pairs per mode")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    samples = defaultdict(list)
    with tempfile.TemporaryDirectory() as tmp:
        # Keep one-time Python import costs from being assigned to whichever mode runs first.
        for inline in (False, True):
            measure_pair(Path(tmp).resolve() / f"warmup_{inline}", inline)
        for trial in range(args.pairs):
            modes = (False, True) if trial % 2 == 0 else (True, False)
            for inline in modes:
                mode = "inline" if inline else "id_only"
                pair = measure_pair(Path(tmp).resolve() / f"{trial}_{mode}", inline)
                for label, duration in zip(("first", "follow_up"), pair):
                    samples[(mode, label)].append(duration)
    print("Offline only: synthetic iLink and callback, deterministic reply, no network or Dot.")
    print("Mode       Turn        N    median_ms   p95_ms")
    for (mode, label), values in sorted(samples.items()):
        p95 = sorted(values)[math.ceil(len(values) * .95) - 1]
        print(f"{mode:<10} {label:<9} {len(values):>3}    {median(values):>7.3f}   {p95:>7.3f}")


if __name__ == "__main__":
    main()
