import asyncio
import base64
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

root = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(root), str(root / "cloud_pc/shared_components"), str(root / "cloud_pc/desktop_version")]

from cloud_pc.host_program import room_ui
from cloud_pc.host_program.android_current import AndroidCurrentChannel
from cloud_pc.management_ui.client import HostClient
from cloud_pc.management_ui.room_browser import RoomBrowser
from host.api_server import HostAPI
from host.connection import SlaveClient


class RoomUITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.room_calls = []

        def room(port, method, target, data=None, headers=None):
            self.room_calls.append((port, method, target, data, headers))
            if target == "/web/session":
                if headers != {"Sec-Fetch-Site": "same-origin"}:
                    return 403, b'{"error":"FORBIDDEN"}'
                return 200, b'{"token":"real-room-token"}'
            if target == "/":
                return 200, b'<header class="top"></header><script src="/web/app.js"></script>'
            if target == "/web/app.js":
                return 200, b'fetch("http://127.0.0.1:8817/manager/v1/settings", {force: true});'
            return 200, b'{"ok":true,"threads":[]}'

        patcher = patch.object(room_ui, "upstream", side_effect=room)
        patcher.start()
        self.addCleanup(patcher.stop)

    def request(self, method, target, **body):
        return room_ui.request({"method": method, "target": target, **body})

    async def test_fixed_destinations_and_internal_token(self):
        for target in ("//127.0.0.1:18881/", "/health", "/api/room/v2/inbox/../../exec",
                       "/api/room/v2/threads/x%0D%0A/members#fragment"):
            result = self.request("GET", target)
            self.assertIn(result["status"], (400, 404))
        self.assertEqual(self.room_calls, [])
        result = self.request("GET", "/web/session")
        body = base64.b64decode(result["data_b64"])
        self.assertNotIn(b"real-room-token", body)
        token = "Bearer " + json.loads(body)["token"]
        self.assertEqual(self.request("GET", "/api/room/v2/threads")["status"], 401)
        self.assertEqual(self.request("GET", "/api/room/v2/threads?room_id=room_001", authorization=token)["status"], 200)
        self.assertEqual(self.room_calls[-1], (8800, "GET", "/api/room/v2/threads?room_id=room_001",
                                             None, {"Authorization":"Bearer real-room-token"}))
        self.assertEqual(self.request("PUT", "/manager/v1/settings", authorization=token, body='{}')["status"], 200)
        self.assertEqual(self.room_calls[-1][0], 8817)

    async def test_oversized_history_retries_smaller_pages_and_preserves_cursor(self):
        original = room_ui.upstream.side_effect
        urls = []

        def upstream(port, method, target, data=None, headers=None):
            if "/history?" not in target:
                return original(port, method, target, data, headers)
            from urllib.parse import parse_qs, urlsplit
            query = parse_qs(urlsplit(target).query)
            urls.append(int(query["limit"][0]))
            self.assertEqual(query["after_seq"], ["100"])
            self.assertEqual(query["snapshot_max_seq"], ["200"])
            if urls[-1] > 25:
                raise room_ui.ResponseTooLarge
            return 200, b'{"messages":[],"has_more":true,"next_after_seq":125}'

        room_ui.upstream.side_effect = upstream
        result = self.request("GET", "/api/room/v2/history?after_seq=100&snapshot_max_seq=200&limit=100",
                              authorization="Bearer " + room_ui.BROWSER_TOKEN)
        self.assertEqual(urls, [100, 50, 25])
        self.assertEqual(result["status"], 200)
        self.assertEqual(json.loads(base64.b64decode(result["data_b64"]))["next_after_seq"], 125)

    async def test_desktop_loopback_goes_through_host_management_check(self):
        api = HostAPI()
        listener = await asyncio.start_server(api._handle_http, "127.0.0.1", 0)
        client = HostClient("http://127.0.0.1:" + str(listener.sockets[0].getsockname()[1]))
        browser = RoomBrowser(client)
        browser.start()
        opener = build_opener(ProxyHandler({}))
        url = browser.origin + browser.prefix

        def load():
            with opener.open(url, timeout=5) as response:
                return response.read()

        try:
            html = await asyncio.to_thread(load)
            self.assertIn(b'src="web/app.js"', html)
            self.assertIn(b'cloudpc-room-menu', html)
            request = Request(url + "web/session", headers={"Origin": "https://cross-origin.invalid"})
            with self.assertRaises(HTTPError) as denied:
                await asyncio.to_thread(opener.open, request, timeout=5)
            self.assertEqual(denied.exception.code, 403)
            self.assertTrue(client.registered)
            await api.management.activate("c" * 32, "host")
            with self.assertRaises(HTTPError) as inactive:
                await asyncio.to_thread(load)
            self.assertEqual(inactive.exception.code, 503)
            self.assertTrue(client.superseded)
        finally:
            await asyncio.to_thread(browser.close)
            listener.close()
            await listener.wait_closed()

    async def test_slave_request_uses_same_management_owner(self):
        api = HostAPI()
        slave = SlaveClient("127.0.0.1", slave_id="test")
        slave.manual_connect = AsyncMock()
        api._clients["test"] = slave
        channel = AndroidCurrentChannel(api, slave, api.adapter, legacy=False)
        channel.request = AsyncMock()
        await api.management.activate("a" * 32, slave.address)
        body = {"_management_session": "a" * 32, "method": "GET", "target": "/web/app.js"}
        await channel.management({"send_id": "b" * 32, "operation": "room_ui", "payload": body})
        result = channel.request.await_args.args[1]["result"]
        script = base64.b64decode(result["data_b64"])
        self.assertIn(b"force: false", script)
        self.assertIn(b'/manager/v1/settings', script)
        self.assertNotIn(b"127.0.0.1:8817", script)
        body["_management_session"] = "d" * 32
        await channel.management({"send_id": "d" * 32, "operation": "room_ui", "payload": body})
        self.assertEqual(channel.request.await_args.args[1]["result"]["code"], "management_inactive")


if __name__ == "__main__":
    unittest.main()
