import asyncio
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cloud_pc/shared_components"))
sys.path.insert(0, str(ROOT / "cloud_pc/desktop_version"))
from host.connection import SlaveClient
from host.api_server import HostAPI
from cloud_pc.host_program.management_session import ManagementSessions
from slave.management_bridge import ManagementBridge


class ManagementTests(unittest.IsolatedAsyncioTestCase):
    def api(self):
        api = HostAPI()
        for number in (1, 2):
            c = SlaveClient("127.0.0.1", 9526 + number, slave_id=str(number))
            c.manual_connect = AsyncMock(return_value={"ok": True, "started": False})
            api._clients[c.slave_id] = c
        return api

    async def test_takeover_retires_old_ui_and_only_one_persistent_slave(self):
        api = self.api()
        a, b = api._clients.values()
        sessions = api.management
        self.assertTrue((await sessions.activate("a" * 32, a.address))["ok"])
        self.assertTrue(a.management_required)
        self.assertFalse(b.management_required)
        self.assertTrue((await sessions.activate("b" * 32, b.address))["ok"])
        self.assertFalse(a.management_required)
        self.assertTrue(b.management_required)
        self.assertEqual(sessions.authorize("a" * 32, a.address)["code"], "management_inactive")
        self.assertFalse((await sessions.activate("a" * 32, a.address))["ok"])
        self.assertFalse(sessions.release("a" * 32, a.address)["ok"])
        self.assertTrue(sessions.release("b" * 32, b.address)["ok"])
        self.assertFalse(any(c.management_required for c in api._clients.values()))

    async def test_activation_uses_established_slave_identity_behind_proxy(self):
        from cloud_pc.host_program.android_current import AndroidCurrentChannel
        api=self.api();phone=list(api._clients.values())[1]
        phone.config_name='phone';phone.host_ip='192.168.137.62'
        bridge=AndroidCurrentChannel(api,phone,api.adapter,legacy=False)
        bridge.request=AsyncMock(return_value={'ok':True})
        event={'send_id':'c'*32,'operation':'management_activate','payload':{'session_id':'d'*32}}
        await bridge.management(event)
        self.assertEqual(api.management.owner['address'],'device:phone')
        self.assertIs(api.management.client(),phone)
        self.assertTrue(bridge.request.await_args.args[1]['result']['ok'])
        await bridge.management({'send_id':'e'*32,'operation':'management_release','payload':{'session_id':'d'*32}})
        self.assertIsNone(api.management.owner)

    async def test_watch_restores_exhausted_owner_only(self):
        api = self.api()
        a, b = api._clients.values()
        api.management.interval = .01
        await api.management.activate("a" * 32, a.address)
        a.manual_connect.reset_mock()
        await api.management.start()
        try:
            await asyncio.sleep(.035)
            self.assertGreaterEqual(a.manual_connect.await_count, 2)
            b.manual_connect.assert_not_awaited()
            self.assertNotIn("session_id", api.management.status())
        finally:
            await api.close()

    async def test_restore_owner_by_address_after_host_restart(self):
        api = self.api()
        a = api._clients["1"]
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "management.json"
            sessions = ManagementSessions(api, state_path=state)
            await sessions.activate("a" * 32, a.address)
            restored = ManagementSessions(api, state_path=state)
            self.assertIs(restored.client(), a)
            self.assertIsNone(restored.authorize("a" * 32, a.address))

    async def test_persistent_reconnect_expires_without_renewal_and_new_session_reenables_it(self):
        api = self.api()
        client = api._clients["1"]
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "management.json"
            with patch("cloud_pc.host_program.management_session.time.time", return_value=1000) as clock:
                sessions = ManagementSessions(api, state_path=state)
                await sessions.activate("a" * 32, client.address)
                clock.return_value += 5 * 3600 - 1
                sessions = ManagementSessions(api, state_path=state)
                sessions.apply_policy()
                self.assertTrue(client.management_required)
                self.assertTrue(sessions.status()["persistent_reconnect"])

                clock.return_value += 1
                client.manual_connect.reset_mock()
                client.reconnect_management = AsyncMock()
                result = await sessions.activate("a" * 32, client.address)
                self.assertFalse(client.management_required)
                self.assertFalse(result["connection_ready"])
                self.assertIsNone(sessions.authorize("a" * 32, client.address))
                self.assertFalse(sessions.status()["persistent_reconnect"])
                client.manual_connect.assert_not_awaited()
                client.reconnect_management.assert_not_awaited()
                self.assertEqual(json.loads(state.read_text())["owner"]["activated_at"], 1000)

                await sessions.activate("b" * 32, client.address)
                self.assertTrue(client.management_required)
                self.assertTrue(sessions.status()["persistent_reconnect"])
                client.reconnect_management.assert_awaited_once()

    async def test_slave_bootstrap_then_host_reconnect_and_release(self):
        api = self.api()
        await api.management.start("127.0.0.1", 0)
        api._clients['1'].auth_key='a'*64
        bridge = ManagementBridge(9527,auth_key='a'*64)
        bridge.host_address = "127.0.0.1"
        bridge.registration_port = api.management.server.sockets[0].getsockname()[1]
        try:
            result = await asyncio.to_thread(bridge.register, "activate", {"session_id": "a" * 32})
            self.assertFalse(result["ok"])
            self.assertEqual(result['code'],'host_connecting')
            self.assertTrue(result['active'])
            self.assertTrue(api._clients["1"].management_required)
            result = await asyncio.to_thread(bridge.register, "exec", {"session_id": "a" * 32})
            self.assertFalse(result["ok"])
            result = await asyncio.to_thread(bridge.register, "release", {"session_id": "a" * 32})
            self.assertTrue(result["ok"])
        finally:
            await api.close()

    async def test_persistent_reconnect_exceeds_normal_limit_then_stops(self):
        c = SlaveClient("127.0.0.1")
        c._running = True
        c.set_management_required(True, .001)
        c.connect = AsyncMock(return_value=False)
        with patch("host.connection.RECONNECT_MAX", 2):
            task = asyncio.create_task(c._reconnect_loop())
            await asyncio.sleep(.02)
            self.assertGreater(c.connect.await_count, 2)
            c.set_management_required(False)
            await asyncio.wait_for(task, .5)
        self.assertEqual(c.state, "failed")

    async def test_local_ui_takeover_denies_old_current_read(self):
        from cloud_pc.management_ui.client import HostClient
        api = self.api()
        api.adapter = SimpleNamespace(snapshot=lambda: {"ok": True, "text": "hello"})
        server = await asyncio.start_server(api._handle_http, "127.0.0.1", 0)
        url = "http://127.0.0.1:" + str(server.sockets[0].getsockname()[1])
        first, second = HostClient(url), HostClient(url)
        try:
            self.assertTrue((await asyncio.to_thread(first.current))["ok"])
            self.assertTrue((await asyncio.to_thread(second.current))["ok"])
            self.assertEqual((await asyncio.to_thread(first.current))["code"], "management_inactive")
            self.assertFalse((await asyncio.to_thread(first.activate))["ok"])
            self.assertTrue((await asyncio.to_thread(first.activate, True))["ok"])
        finally:
            server.close()
            await server.wait_closed()

    async def test_unconfigured_bootstrap_peer_and_port_rejected(self):
        api = self.api()
        await api.management.start("127.0.0.1", 0)
        bridge = ManagementBridge(9999)
        bridge.host_address = "127.0.0.1"
        bridge.registration_port = api.management.server.sockets[0].getsockname()[1]
        try:
            result = await asyncio.to_thread(bridge.register, "activate", {"session_id": "a" * 32})
            self.assertFalse(result["ok"])
            for client in api._clients.values(): client.host_ip = "127.0.0.2"
            result = await asyncio.to_thread(bridge.register, "activate", {"session_id": "a" * 32})
            self.assertFalse(result["ok"])
            self.assertIsNone(api.management.owner)
        finally:
            await api.close()

    async def test_unregistered_remote_ui_cannot_send(self):
        from cloud_pc.host_program.android_current import AndroidCurrentChannel
        api = self.api()
        api.request = AsyncMock(return_value={"ok": True})
        adapter = SimpleNamespace(action=lambda *_: self.fail("Inactive UI reached adapter"))
        await AndroidCurrentChannel(api, api._clients["1"], adapter).management({
            "send_id": "a" * 32, "operation": "send", "payload": {"text": "test"}})
        self.assertEqual(api.request.call_args.args[2]["result"]["code"], "management_inactive")

class TakeoverConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_registration_interrupts_old_candidate_wait(self):
        client=SlaveClient('192.168.137.62')
        client.candidates=[{'host':'192.168.137.62','port':9527,'via':'win'},{'host':'10.42.0.173','port':9527}]
        started=asyncio.Event()
        async def old_wait():
            started.set()
            await asyncio.sleep(60)
        old=asyncio.create_task(old_wait())
        client._run_task=old
        client.state='connecting'
        client.manual_connect=AsyncMock(return_value={'ok':True})
        await started.wait()
        await asyncio.wait_for(client.reconnect_management('10.42.0.173'),.5)
        self.assertTrue(old.cancelled())
        self.assertEqual(client._preferred_route['host'],'10.42.0.173')
        client._connect_one=AsyncMock(return_value=True)
        await client.connect()
        self.assertEqual(client.host_ip,'10.42.0.173')
        client.manual_connect.assert_awaited_once()

    async def test_new_ui_immediately_retires_previous_owner(self):
        api=HostAPI();client=SlaveClient('10.42.0.173',slave_id='phone')
        client.config_name='phone';api._clients['phone']=client
        client.reconnect_management=AsyncMock(return_value={'ok':True})
        await api.management.activate('a'*32,client.management_address)
        await api.management.activate('b'*32,client.management_address,route_hint='10.42.0.173')
        self.assertEqual(api.management.authorize('a'*32,client.management_address)['code'],'management_inactive')
        self.assertIsNone(api.management.authorize('b'*32,client.management_address))
        self.assertEqual(client.reconnect_management.await_count,2)
        # A repeat from the same UI does not restart its pending connection.
        client.manual_connect=AsyncMock()
        await api.management.activate('b'*32,client.management_address,route_hint='10.42.0.173')
        self.assertEqual(client.reconnect_management.await_count,2)

    async def test_bootstrap_prioritizes_actual_peer_and_waits_for_ready(self):
        from slave.connection import SlaveServer
        slave=SlaveServer(allowed_hosts=['127.0.0.1'])
        slave._running=True
        listener=await asyncio.start_server(slave._handle_connection,'127.0.0.1',0)
        port=listener.sockets[0].getsockname()[1]
        api=HostAPI()
        client=SlaveClient('127.0.0.2',port,slave_id='phone')
        client.config_name='phone'
        client.candidates=[{'host':'127.0.0.2','port':port},{'host':'127.0.0.1','port':port}]
        api.register_client(client)
        old=asyncio.create_task(asyncio.sleep(60))
        client._run_task=old;client.state='connecting'
        await api.management.start('127.0.0.1',0)
        reader,writer=await asyncio.open_connection('127.0.0.1',api.management.server.sockets[0].getsockname()[1])
        try:
            data=json.dumps({'operation':'activate','session_id':'c'*32,'slave_port':port}).encode()
            writer.write(struct.pack('!4sHHI',b'CLDC',1,0x0701,len(data))+data)
            await writer.drain()
            header=await asyncio.wait_for(reader.readexactly(12),1)
            _,_,_,size=struct.unpack('!4sHHI',header)
            result=json.loads(await reader.readexactly(size))
            self.assertTrue(result['ok'],result)
            self.assertTrue(result['connection_ready'])
            self.assertTrue(old.cancelled())
            self.assertEqual(client.host_ip,'127.0.0.1')
        finally:
            writer.close();await writer.wait_closed()
            await api.close()
            listener.close();await listener.wait_closed()
