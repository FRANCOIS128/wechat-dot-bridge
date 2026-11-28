"""Verify the new wait cooperates with the MCP SDK's concurrency and cancellation."""
import tempfile
import threading
import unittest
from contextlib import closing
from unittest.mock import Mock

import anyio
import mcp_types as types
from mcp.shared.message import SessionMessage

from wechat_dot_bridge.mcp import MCPServer
from wechat_dot_bridge.sdk_adapter import SDKAdapter
from wechat_dot_bridge.store import Store


class FollowupWireTests(unittest.TestCase):
    def test_wait_leaves_reply_callable_and_cancellation_releases_waiter(self):
        with tempfile.TemporaryDirectory() as directory, closing(Store(directory)) as store:
            store.import_binding({"id": "bot", "owner": "owner", "token": "fixture",
                                  "base_url": "https://ilinkai.weixin.qq.com"})
            store.set_enabled(True)
            store.ingest("bot", [{"source_id": "1", "peer": "owner", "text": "fixture",
                                  "created_at": store.clock(), "context_token": "fixture"}], "1")
            mid = store.list_pending()[0]["message_id"]
            waiting, ended = threading.Event(), threading.Event()
            events = Mock()
            events.begin_warm_wait.return_value = "fixture-token"
            events.poll_warm_wait.side_effect = lambda token: waiting.set()
            events.end_warm_wait.side_effect = lambda token: ended.set()
            adapter = SDKAdapter(MCPServer(store, events))

            async def verify():
                send, incoming = anyio.create_memory_object_stream(1)
                outgoing, receive = anyio.create_memory_object_stream(1)
                async with send, receive, anyio.create_task_group() as tasks:
                    tasks.start_soon(adapter.run_streams, incoming, outgoing)

                    async def call(request_id, name, arguments):
                        await send.send(SessionMessage(types.JSONRPCRequest(
                            jsonrpc="2.0", id=request_id, method="tools/call",
                            params={"name": name, "arguments": arguments})))

                    await call(1, "wait_for_weixin_followup", {"after_message_id": mid})
                    self.assertTrue(await anyio.to_thread.run_sync(waiting.wait, 2))
                    await call(2, "reply_weixin_message", {"message_id": mid, "text": "queued"})
                    with anyio.fail_after(2):
                        reply = (await receive.receive()).message
                    self.assertEqual(reply.id, 2)
                    self.assertFalse(reply.result["isError"])
                    await send.send(SessionMessage(types.JSONRPCNotification(
                        jsonrpc="2.0", method="notifications/cancelled", params={"requestId": 1})))
                    self.assertTrue(await anyio.to_thread.run_sync(ended.wait, 2))
                    tasks.cancel_scope.cancel()

            anyio.run(verify)
            events.begin_warm_wait.assert_called_once_with(mid, 30)
            events.end_warm_wait.assert_called_once_with("fixture-token")

    def test_wait_rejects_forbidden_arguments_and_bounds(self):
        with tempfile.TemporaryDirectory() as directory, closing(Store(directory)) as store:
            events = Mock()
            bridge = MCPServer(store, events)
            for extra in ({"wait_seconds": True}, {"wait_seconds": 31}, {"owner": "other"}):
                with self.subTest(extra=extra):
                    result = bridge.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                        "name": "wait_for_weixin_followup", "arguments": {"after_message_id": "mid", **extra}}})
                    self.assertEqual(result["error"]["code"], -32602)
            events.begin_warm_wait.assert_not_called()
