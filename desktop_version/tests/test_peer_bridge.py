import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from test_remote_control import HostRemoteTests
from common.peer import PeerService

class PeerBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplex_and_stop(self):
        servers=[];writers=[];arrived=asyncio.Event()
        async def local(r,w):
            writers.append(w);await r.readuntil(b'\r\n\r\n')
            w.write(b'HTTP/1.1 200 OK\r\n\r\nvideo');await w.drain()
            self.assertEqual(await r.readexactly(5),b'input');arrived.set()
            await r.read()
        async def peer(r,w):
            writers.append(w);await r.readuntil(b'\r\n\r\n')
            w.write(b'HTTP/1.1 200 OK\r\n\r\ninput');await w.drain()
            self.assertEqual(await r.readexactly(5),b'video');await r.read()
        for callback in (local,peer):servers.append(await asyncio.start_server(callback,'127.0.0.1',0))
        a,b=[s.sockets[0].getsockname()[1] for s in servers]
        service=PeerService(SimpleNamespace(devices={'127.0.0.1:'+str(a)}),None,9527)
        async def tunnel(*args):return await asyncio.open_connection('127.0.0.1',b)
        try:
            with patch('common.peer.open_authorized_tunnel',tunnel):
                await service.control({'operation':'bridge_start','device':{'host':'127.0.0.1','port':a},'grant':{'grant_id':'g'},'peer_ip':'127.0.0.1','peer_port':b,'local_ip':'127.0.0.1','local_preface':'GET / HTTP/1.1\r\n\r\n','peer_preface':'POST / HTTP/1.1\r\n\r\n','local_http':True,'peer_http':True,'duplex':True},'owner')
            await asyncio.wait_for(arrived.wait(),2)
            self.assertTrue((await service.control({'operation':'bridge_status','grant_id':'g'},'owner'))['running'])
            await service.control({'operation':'bridge_stop','grant_id':'g'},'owner')
            self.assertFalse(service.jobs)
        finally:
            for w in writers:w.close()
            for s in servers:s.close();await s.wait_closed()
    async def test_endpoint_denied(self):
        service=PeerService(SimpleNamespace(devices=set()),None,9527)
        with self.assertRaises(PermissionError):await service.bridge_start({'device':{'host':'127.0.0.1','port':1}},'owner')

class DirectHostTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_start_does_not_open_host_video_tunnel(self):
        from unittest.mock import AsyncMock,Mock
        from cloud_pc.host_program.remote_control import RemoteControls
        api=Mock();api.request=AsyncMock(return_value={'ok':True})
        peers=api.hotspot_peers;peers.check=AsyncMock(return_value={'eligible':True,'route':{'source_ip':'192.168.137.1','target_ip':'192.168.137.62'},'target_network':{'listen_port':9527}})
        peers.command=AsyncMock(side_effect=[{'grant_id':'v'},{'ok':True},{'grant_id':'i'},{'ok':True}])
        manager=RemoteControls(api);remote=Mock();remote.client.slave_id='win';receiver=Mock();receiver.slave_id='phone';receiver.capabilities=['remote_input_stream_v1']
        sink={'port':1234,'token':'t','video_url':'localvideo','input_url':'localinput'}
        source={'session_id':'s','input_stream':True,'width':1280,'height':720}
        result=await manager._start_direct(remote,receiver,source,sink,'sid','owner',{'input_stream':True,'window_id':'desktop'})
        self.assertEqual(result['route'],'peer_direct');self.assertEqual(result['input_url'],'localinput')
        self.assertIsNone(manager.sessions['sid']['writer']);self.assertEqual(len(manager.sessions['sid']['peer_grants']),2)
        peers.command.side_effect=None;peers.command.return_value={'ok':True};remote.request=AsyncMock()
        await manager.stop('sid');self.assertFalse(manager.sessions)
    async def test_non_hotspot_falls_back_before_start(self):
        from unittest.mock import AsyncMock,Mock
        from cloud_pc.host_program.remote_control import RemoteControls
        api=Mock();api.hotspot_peers.check=AsyncMock(return_value={'eligible':False,'reason':'not hotspot'})
        manager=RemoteControls(api)
        self.assertIsNone(await manager._start_direct(Mock(),Mock(),{}, {},'sid','owner',{}))
        api.hotspot_peers.command.assert_not_called()
