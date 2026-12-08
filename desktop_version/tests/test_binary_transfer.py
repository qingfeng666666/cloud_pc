import asyncio
import hashlib
import importlib.util
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'shared_components'))
sys.path.insert(0,str(ROOT/'desktop_version'))
from common.binary import BinaryService, file_info, open_data, send_file, receive_file, write_frame, read_frame, DATA, END, HEADER, MAGIC
from host.connection import SlaveClient
from slave.file_service import FileService
from cloud_pc.host_program.binary_transfer import BinaryTransfers, prepare


class BinaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from slave.connection import SlaveServer
        self.tmp=tempfile.TemporaryDirectory();self.base=Path(self.tmp.name)
        self.servers=[];self.slaves=[];self.clients={};self.loops=[]
        for index in range(3):
            root=self.base/str(index);root.mkdir()
            slave=SlaveServer(allowed_hosts=['127.0.0.1']);slave.file_service=FileService(str(root));slave.binary=BinaryService(slave.file_service);slave._running=True
            server=await asyncio.start_server(slave._handle_connection,'127.0.0.1',0)
            client=SlaveClient('127.0.0.1',server.sockets[0].getsockname()[1],str(index))
            self.assertTrue(await client.connect());client._running=True
            self.loops.append(asyncio.create_task(client._message_loop()));self.clients[str(index)]=client
            self.servers.append(server);self.slaves.append(slave)
        self.jobs=BinaryTransfers(self.clients)
        self.source=self.base/'source.bin';self.source.write_bytes(os.urandom(700_123))
    async def asyncTearDown(self):
        await self.jobs.close()
        for client in self.clients.values():await client.disconnect()
        for slave in self.slaves:slave._running=False
        for server in self.servers:server.close();await server.wait_closed()
        for task in self.loops:task.cancel()
        await asyncio.gather(*self.loops,return_exceptions=True)
        await asyncio.sleep(.05);self.tmp.cleanup()
    async def job(self,target,body):
        initial=self.jobs.start(target,body);await asyncio.wait_for(self.jobs.tasks[initial['transfer_id']],10)
        return self.jobs.status(initial['transfer_id'])
    async def upload(self,target='0',**extra):
        return await self.job(target,dict(operation='upload',local_path=str(self.source),path='received.bin',**extra))
    async def test_upload_download_integrity(self):
        result=await self.upload();self.assertEqual(result['stage'],'completed',result)
        self.assertEqual((self.base/'0/received.bin').read_bytes(),self.source.read_bytes())
        local=self.base/'download.bin'
        result=await self.job('0',{'operation':'download','path':'received.bin','local_path':str(local)})
        self.assertEqual(result['stage'],'completed',result);self.assertEqual(local.read_bytes(),self.source.read_bytes())
    async def test_host_relays_slave_to_slave(self):
        await self.upload()
        result=await self.job('1',{'operation':'relay','source_id':'0','source_path':'received.bin','path':'relayed.bin'})
        self.assertEqual(result['stage'],'completed',result)
        self.assertEqual((self.base/'1/relayed.bin').read_bytes(),self.source.read_bytes())
    async def test_host_via_slave_to_device(self):
        device=self.clients['2'];self.slaves[0].binary.devices.add(device.address)
        result=await self.upload(device={'host':device.host_ip,'port':device.port})
        self.assertEqual(result['stage'],'completed',result)
        self.assertFalse((self.base/'0/received.bin').exists())
        self.assertEqual((self.base/'2/received.bin').read_bytes(),self.source.read_bytes())
    async def test_slow_file_relay_keeps_reverse_ack_wait_open(self):
        destination=self.clients['2'];self.slaves[0].binary.devices.add(destination.address)
        data=b'file-data'*64
        with patch('common.binary.RELAY_IDLE_TIMEOUT',.2):
            ticket=await prepare(self.clients['0'],dict(operation='put',path='slow.bin',size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),device={'host':destination.host_ip,'port':destination.port}))
            reader,writer=await open_data(self.clients['0'].host_ip,self.clients['0'].port,ticket['ticket'])
            try:
                for offset in range(0,len(data),32):
                    await write_frame(writer,DATA,offset,data[offset:offset+32]);await asyncio.sleep(.05)
                await write_frame(writer,END,len(data));kind,offset,body=await asyncio.wait_for(read_frame(reader),3)
                self.assertEqual(kind,4)
                self.assertEqual((self.base/'2/slow.bin').read_bytes(),data)
            finally:writer.close();await writer.wait_closed()

    async def test_rejects_device_without_allowlist(self):
        result=await self.upload(device={'host':'127.0.0.1','port':self.clients['2'].port})
        self.assertEqual(result['stage'],'failed');self.assertIn('allowlist',result['error'])
    async def test_rejects_path_escape_and_overwrite(self):
        result=await self.job('0',{'operation':'upload','local_path':str(self.source),'path':'../outside.bin'})
        self.assertEqual(result['stage'],'failed');self.assertFalse((self.base/'outside.bin').exists())
        await self.upload();self.assertEqual((await self.upload())['stage'],'failed')
    async def test_corruption_removes_partial_file(self):
        client=self.clients['0'];info={'size':3,'sha256':hashlib.sha256(b'abc').hexdigest()}
        ticket=await prepare(client,dict(operation='put',path='bad.bin',**info))
        reader,writer=await open_data(client.host_ip,client.port,ticket['ticket'])
        await write_frame(writer,DATA,0,b'xyz');await write_frame(writer,END,3)
        self.assertEqual(await asyncio.wait_for(reader.read(),2),b'');writer.close();await writer.wait_closed()
        self.assertFalse((self.base/'0/bad.bin').exists());self.assertFalse(list((self.base/'0').glob('.cldb-*')))
    async def test_ticket_single_use_and_session_revocation(self):
        client=self.clients['0'];info=file_info(self.source)
        ticket=await prepare(client,dict(operation='put',path='one.bin',**info))
        reader,writer=await open_data(client.host_ip,client.port,ticket['ticket'])
        with self.assertRaises((ConnectionError,asyncio.IncompleteReadError)):
            await open_data(client.host_ip,client.port,ticket['ticket'])
        await client.disconnect()
        self.assertEqual(await asyncio.wait_for(reader.read(),2),b'');writer.close();await writer.wait_closed()
    async def test_empty_file(self):
        self.source.write_bytes(b'');result=await self.upload()
        self.assertEqual(result['stage'],'completed',result);self.assertEqual((self.base/'0/received.bin').stat().st_size,0)

    async def test_wrong_peer_and_expired_ticket(self):
        service=self.slaves[0].binary;client=self.clients['0'];info=file_info(self.source)
        ticket=await service.prepare(dict(operation='put',path='peer.bin',**info),999,'127.0.0.2')
        with self.assertRaises((ConnectionError,asyncio.IncompleteReadError)):
            await open_data(client.host_ip,client.port,ticket['ticket'])
        service.tickets[ticket['ticket']]['peer']='127.0.0.1';service.tickets[ticket['ticket']]['expires']=0
        with self.assertRaises((ConnectionError,asyncio.IncompleteReadError)):
            await open_data(client.host_ip,client.port,ticket['ticket'])

    async def test_oversized_frame_cleanup(self):
        client=self.clients['0'];info=file_info(self.source)
        ticket=await prepare(client,dict(operation='put',path='huge.bin',**info))
        reader,writer=await open_data(client.host_ip,client.port,ticket['ticket'])
        writer.write(HEADER.pack(MAGIC,1,DATA,1024*1024*1024,0));await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(),2),b'');writer.close();await writer.wait_closed()
        self.assertFalse(list((self.base/'0').glob('.cldb-*')))

    async def test_cancel_cleans_partial_and_preserves_target(self):
        started=asyncio.Event()
        async def slow_send(reader,writer,path,info):
            await write_frame(writer,DATA,0,b'123');started.set();await asyncio.Event().wait()
        with patch('cloud_pc.host_program.binary_transfer.send_file',slow_send):
            initial=self.jobs.start('0',dict(operation='upload',local_path=str(self.source),path='cancel.bin'))
            await asyncio.wait_for(started.wait(),2)
            self.jobs.cancel(initial['transfer_id'])
            await asyncio.wait_for(self.jobs.tasks[initial['transfer_id']],2)
            await asyncio.sleep(.05)
            self.assertEqual(self.jobs.status(initial['transfer_id'])['stage'],'cancelled')
            self.assertFalse((self.base/'0/cancel.bin').exists());self.assertFalse(list((self.base/'0').glob('.cldb-*')))

    async def test_host_api_starts_and_queries_binary_job(self):
        import json
        from types import SimpleNamespace
        from host.api_server import HostAPI
        api=HostAPI.__new__(HostAPI);api._clients=self.clients;api.routed_capture=SimpleNamespace(devices={})
        response=await api._route('POST','0','binary',{},json.dumps(dict(operation='upload',local_path=str(self.source),path='api.bin')))
        await asyncio.wait_for(api._binary_transfers.tasks[response['transfer_id']],5)
        result=await api._route('POST','0','binary',{},json.dumps(dict(operation='status',transfer_id=response['transfer_id'])))
        self.assertEqual(result['stage'],'completed',result)
        await api._binary_transfers.close()

    async def test_32mb_upload_keeps_control_rpc_responsive(self):
        self.source.write_bytes(b'0123456789abcdef'*(2*1024*1024))
        initial=self.jobs.start('0',dict(operation='upload',local_path=str(self.source),path='large.bin'))
        while not self.jobs.tasks[initial['transfer_id']].done():
            result=await asyncio.wait_for(self.clients['0'].rpc('file.list',{'path':'/'}),2)
            self.assertTrue(result['ok'],result);await asyncio.sleep(.005)
        result=self.jobs.status(initial['transfer_id']);self.assertEqual(result['stage'],'completed',result)
        self.assertEqual(file_info(self.base/'0/large.bin'),file_info(self.source))

    async def test_prepare_revocation_and_per_session_capacity(self):
        import threading
        service=self.slaves[0].binary;started=threading.Event();finish=threading.Event()
        real_info=file_info
        def slow_info(path):
            started.set();finish.wait(5);return real_info(path)
        (self.base/'0/source.bin').write_bytes(b'abc')
        with patch('common.binary.file_info',slow_info):
            task=asyncio.create_task(service.prepare({'operation':'get','path':'source.bin'},'hash-owner','127.0.0.1'))
            self.assertTrue(await asyncio.to_thread(started.wait,2))
            service.revoke('hash-owner');finish.set()
            with self.assertRaises(ConnectionError):await task
        self.assertFalse(service.tickets);self.assertFalse(service.preparing_sessions)
        for i in range(4):
            await service.prepare(dict(operation='put',path='quota'+str(i),size=0,sha256=hashlib.sha256(b'').hexdigest()),'quota','127.0.0.1')
        with self.assertRaises(ValueError):
            await service.prepare(dict(operation='put',path='excess',size=0,sha256=hashlib.sha256(b'').hexdigest()),'quota','127.0.0.1')
        service.revoke('quota');self.assertFalse(service.tickets)

    async def test_generic_tunnel_forwards_opaque_bytes(self):
        from cloud_pc.host_program.device_transport import open_tunnel
        async def echo(reader,writer):
            try:
                while True:
                    data=await reader.read(65536)
                    if not data:break
                    writer.write(data);await writer.drain()
            finally:writer.close();await writer.wait_closed()
        server=await asyncio.start_server(echo,'127.0.0.1',0);port=server.sockets[0].getsockname()[1]
        self.slaves[0].binary.devices.add('127.0.0.1:'+str(port))
        try:
            reader,writer=await open_tunnel(self.clients['0'],'127.0.0.1',port)
            payload=os.urandom(300000);writer.write(payload);await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.readexactly(len(payload)),3),payload)
            await self.clients['0'].disconnect()
            self.assertEqual(await asyncio.wait_for(reader.read(),3),b'')
            writer.close();await writer.wait_closed()
        finally:server.close();await server.wait_closed()

    async def test_one_way_video_keeps_tunnel_alive_and_full_idle_closes(self):
        from cloud_pc.host_program.device_transport import open_tunnel
        async def video(reader,writer):
            try:
                for _ in range(12):
                    writer.write(b'video');await writer.drain();await asyncio.sleep(.05)
                await reader.read()
            finally:writer.close();await writer.wait_closed()
        server=await asyncio.start_server(video,'127.0.0.1',0);port=server.sockets[0].getsockname()[1]
        self.slaves[0].binary.devices.add('127.0.0.1:'+str(port))
        try:
            with patch('common.binary.TUNNEL_IDLE_TIMEOUT',.2):
                reader,writer=await open_tunnel(self.clients['0'],'127.0.0.1',port)
                # Upstream sends no bytes; downstream traffic spans >3 idle periods.
                self.assertEqual(await asyncio.wait_for(reader.readexactly(60),3),b'video'*12)
                self.assertEqual(await asyncio.wait_for(reader.read(),2),b'')
                writer.close();await writer.wait_closed()
        finally:server.close();await server.wait_closed()

    async def test_native_device_over_tunnel_without_http_extension(self):
        import json
        from types import SimpleNamespace
        from common.protocol import MessageReader,pack_message
        from cloud_pc.host_program.routed_capture import RoutedCapture
        token=self.base/'device-token';token.write_text('test-token')
        async def device(reader,writer):
            messages=MessageReader(reader)
            try:
                kind,body=await messages.read_one();self.assertEqual(body['token'],'test-token')
                writer.write(pack_message(2,{'slave_name':'Test headset'}));await writer.drain()
                while True:
                    kind,body=await messages.read_one()
                    if kind==3:writer.write(pack_message(3,body))
                    elif kind==0x0302:
                        writer.write(pack_message(0x0382,{'ok':True,'request_id':body['request_id'],'active':body['enabled'],'capturing':body['enabled']}))
                        if body['enabled']:
                            writer.write(pack_message(0x0303,{'kind':'screen','data':'jpeg','sequence':1,'captured_at_ms':1}))
                            writer.write(pack_message(0x0303,{'kind':'audio','data':'wav','sequence':2,
                                'paired_capture_version':1,'image_data':'jpeg','image_captured_at_ms':int(time.time()*1000)}))
                    elif kind==0x0305:writer.write(pack_message(0x0385,{'ok':True,'active':True,'request_id':body['request_id']}))
                    await writer.drain()
            except (ConnectionError,asyncio.IncompleteReadError):pass
            finally:writer.close();await writer.wait_closed()
        server=await asyncio.start_server(device,'127.0.0.1',0);port=server.sockets[0].getsockname()[1]
        self.slaves[0].binary.devices.add('127.0.0.1:'+str(port))
        api=SimpleNamespace(_clients=self.clients,activity=SimpleNamespace(record=lambda *a:None))
        manager=RoutedCapture(api,[{'id':'test','kind':'alxr_cldc','host':'127.0.0.1','port':port,
            'via':self.clients['0'].address,'token_file':str(token)}])
        try:
            result=await manager.connect('test');self.assertTrue(result['connected']);self.assertEqual(result['name'],'Test headset')
            result=await manager.route('test','active',{'enabled':True});self.assertTrue(result['ok'])
            frame=(await asyncio.wait_for(manager.route('test','voice_wait',{}),3))['frame']
            self.assertEqual(frame['audio_data'],'wav');self.assertEqual(frame['image_data'],'jpeg')
            self.assertTrue((await manager.route('test','reply',{'text':'test'}))['ok'])
            await manager.route('test','active',{'enabled':False});self.assertIsNone(manager.devices['test']['screen'])
        finally:await manager.close();server.close();await server.wait_closed()


if __name__=='__main__':unittest.main()
