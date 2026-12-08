"""Real Python host ↔ Android production Java CLDB implementation, via TCP.

Set CLOUD_BINARY_JSON_JAR to org.json:json:20240303 and JAVA_HOME to JDK17.
The JVM harness supplies only the Android-free CLDC control wrapper.
"""
import asyncio
import hashlib
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'shared_components'))
sys.path.insert(0,str(ROOT/'desktop_version'))
from common.binary import (BinaryService, file_info, open_data, send_file, write_frame,
                           DATA, END, HEADER, MAGIC, read_frame, AUTH, close_writer)
from slave.file_service import FileService
from slave.connection import SlaveServer
from host.connection import SlaveClient
from cloud_pc.host_program.binary_transfer import BinaryTransfers,prepare
from cloud_pc.host_program.device_transport import open_tunnel


class AndroidBinaryInterop(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        jar=Path(os.environ.get('CLOUD_BINARY_JSON_JAR',str(Path.home()/'.cache/cloudpc-binary-tests/json-20240303.jar')))
        java_home=Path(os.environ.get('JAVA_HOME',str(Path.home()/'.cache/ar-android-build/jdk-17.0.20.1+1')))
        if not jar.exists() or not (java_home/'bin/javac').exists():raise unittest.SkipTest('JDK17 and org.json test JAR required')
        cls.classes=tempfile.TemporaryDirectory();cls.java=str(java_home/'bin/java')
        subprocess.run([str(java_home/'bin/javac'),'-encoding','UTF-8','-cp',str(jar),'-d',cls.classes.name,
            str(ROOT/'android_slave/app/src/main/java/com/cloudpc/androidslave/BinaryChannel.java'),
            str(ROOT/'android_slave/tests/BinaryChannelHarness.java')],check=True)
        cls.classpath=cls.classes.name+os.pathsep+str(jar)
    @classmethod
    def tearDownClass(cls):cls.classes.cleanup()

    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.base=Path(self.tmp.name)
        self.clients={};self.loops=[];self.processes=[]
        for name in ('py','j0','j1'):(self.base/name).mkdir()
        self.slave=SlaveServer(allowed_hosts=['127.0.0.1']);self.slave.file_service=FileService(str(self.base/'py'))
        self.slave.binary=BinaryService(self.slave.file_service);self.slave._running=True
        self.server=await asyncio.start_server(self.slave._handle_connection,'127.0.0.1',0)
        self.pyport=self.server.sockets[0].getsockname()[1]
        await self.client('py',self.pyport)
        port1=await self.java_server('j1','')
        port0=await self.java_server('j0',f'127.0.0.1:{self.pyport},127.0.0.1:{port1}')
        self.slave.binary.devices.add(f'127.0.0.1:{port1}')
        self.jobs=BinaryTransfers(self.clients)
        self.source=self.base/'payload.bin';self.source.write_bytes(os.urandom(3*1024*1024+17))
    async def java_server(self,name,devices):
        p=subprocess.Popen([self.java,'-cp',self.classpath,'com.cloudpc.androidslave.BinaryChannelHarness',
            str(self.base/name),'0',devices,'500'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        self.processes.append(p)
        ready=await asyncio.wait_for(asyncio.to_thread(p.stdout.readline),10)
        self.assertTrue(ready.startswith('READY '),ready);port=int(ready.split()[1])
        await self.client(name,port);return port
    async def client(self,name,port):
        c=SlaveClient('127.0.0.1',port,name);self.assertTrue(await c.connect());c._running=True
        self.clients[name]=c;self.loops.append(asyncio.create_task(c._message_loop()))
    async def asyncTearDown(self):
        if hasattr(self,'jobs'):await self.jobs.close()
        for c in self.clients.values():await c.disconnect()
        self.slave._running=False;self.server.close();await self.server.wait_closed()
        for t in self.loops:t.cancel()
        await asyncio.gather(*self.loops,return_exceptions=True)
        for p in self.processes:
            p.terminate();await asyncio.to_thread(p.wait);p.stdout.close()
        self.slave.file_service.close();await asyncio.sleep(.03);self.tmp.cleanup()
    async def job(self,target,**body):
        j=self.jobs.start(target,body);await asyncio.wait_for(self.jobs.tasks[j['transfer_id']],20)
        return self.jobs.status(j['transfer_id'])
    async def put(self,target='j0',**extra):
        return await self.job(target,operation='upload',local_path=str(self.source),path='received.bin',**extra)

    async def test_upload_download_over_1_mib(self):
        r=await self.put();self.assertEqual(r['stage'],'completed',r)
        dest=self.base/'copy.bin'
        r=await self.job('j0',operation='download',path='received.bin',local_path=str(dest))
        self.assertEqual(r['stage'],'completed',r);self.assertEqual(file_info(dest),file_info(self.source))
    async def test_empty_file_and_overwrite(self):
        self.source.write_bytes(b'');self.assertEqual((await self.put())['stage'],'completed')
        self.assertEqual((await self.put())['stage'],'failed')
        self.source.write_bytes(b'new');self.assertEqual((await self.put(overwrite=True))['stage'],'completed')
        self.assertEqual((self.base/'j0/received.bin').read_bytes(),b'new')
    async def test_host_relays_both_directions(self):
        self.assertEqual((await self.put())['stage'],'completed')
        for source,target in [('j0','py'),('py','j1')]:
            r=await self.job(target,operation='relay',source_id=source,source_path='received.bin',path='received.bin')
            self.assertEqual(r['stage'],'completed',r)
            self.assertEqual(file_info(self.base/target/'received.bin'),file_info(self.source))
    async def test_android_downstream_put_to_python_and_java(self):
        for name in ('py','j1'):
            c=self.clients[name];r=await self.put(device={'host':c.host_ip,'port':c.port})
            self.assertEqual(r['stage'],'completed',r)
            self.assertEqual(file_info(self.base/name/'received.bin'),file_info(self.source))
        self.assertFalse((self.base/'j0/received.bin').exists())
    async def test_python_downstream_put_to_android(self):
        c=self.clients['j1'];r=await self.put('py',device={'host':c.host_ip,'port':c.port})
        self.assertEqual(r['stage'],'completed',r)
        self.assertEqual(file_info(self.base/'j1/received.bin'),file_info(self.source))
    async def test_path_and_device_rejection(self):
        for path in ['../escape.bin','missing/file.bin']:
            r=await self.job('j0',operation='upload',local_path=str(self.source),path=path)
            self.assertEqual(r['stage'],'failed',r)
        r=await self.put(device={'host':'127.0.0.1','port':1});self.assertEqual(r['stage'],'failed',r)
    async def test_corruption_offset_and_oversized_frame_cleanup(self):
        c=self.clients['j0'];info={'size':3,'sha256':hashlib.sha256(b'abc').hexdigest()}
        for mode in ('corruption','offset','oversized'):
            ticket=await prepare(c,dict(operation='put',path=mode+'.bin',**info))
            rd,wr=await open_data(c.host_ip,c.port,ticket['ticket'])
            if mode=='oversized':wr.write(HEADER.pack(MAGIC,1,DATA,300000,0));await wr.drain()
            else:
                await write_frame(wr,DATA,1 if mode=='offset' else 0,b'xyz')
                if mode=='corruption':await write_frame(wr,END,3)
            self.assertEqual(await asyncio.wait_for(rd.read(),3),b'');await close_writer(wr)
        self.assertFalse(list((self.base/'j0').glob('*.bin')))
        self.assertFalse(list((self.base/'j0').glob('.cldb-*')))
    async def test_ticket_reuse_wrong_peer_and_revocation(self):
        c=self.clients['j0'];body=dict(operation='put',path='ticket.bin',**file_info(self.source))
        ticket=await prepare(c,body)
        # A bad peer must not consume the rightful owner's pending ticket.
        rd,wr=await asyncio.open_connection(c.host_ip,c.port,local_addr=('127.0.0.2',0))
        await write_frame(wr,AUTH,0,ticket['ticket'].encode());self.assertEqual(await rd.read(),b'');await close_writer(wr)
        rd,wr=await open_data(c.host_ip,c.port,ticket['ticket'])
        with self.assertRaises((asyncio.IncompleteReadError,ConnectionError)):
            await open_data(c.host_ip,c.port,ticket['ticket'])
        await c.disconnect();self.assertEqual(await asyncio.wait_for(rd.read(),3),b'');await close_writer(wr)
        self.assertFalse((self.base/'j0/ticket.bin').exists())
    async def test_large_file_does_not_block_control(self):
        self.source.write_bytes(os.urandom(20*1024*1024+123))
        ticket=await prepare(self.clients['j0'],dict(operation='put',path='large.bin',**file_info(self.source)))
        rd,wr=await open_data('127.0.0.1',self.clients['j0'].port,ticket['ticket'])
        transfer=asyncio.create_task(send_file(rd,wr,self.source,file_info(self.source)))
        # This second request uses the existing control connection while DATA runs.
        other=await asyncio.wait_for(prepare(self.clients['j0'],dict(operation='put',path='empty.bin',
            size=0,sha256=hashlib.sha256(b'').hexdigest())),3)
        self.assertTrue(other['ok']);result=await asyncio.wait_for(transfer,15)
        self.assertEqual(result['size'],self.source.stat().st_size);await close_writer(wr)
    async def test_one_way_video_and_tunnel_session_revocation(self):
        # Reuse a whitelisted Java endpoint as an opaque stream source: CLDC hello
        # is sent once, followed by downstream heartbeats, without upstream writes.
        target=self.clients['j1']
        rd,wr=await open_tunnel(self.clients['j0'],'127.0.0.1',target.port)
        from common.protocol import pack_message
        wr.write(pack_message(1,{'role':'host','host_name':'Host'}));await wr.drain()
        header=await rd.readexactly(12)
        import struct
        length=struct.unpack('!4sHHI',header)[3];await rd.readexactly(length)
        # No reverse data after hello: use a separate allowed streaming source in
        # test below for continuous activity. Here verify explicit owner revoke.
        await self.clients['j0'].disconnect()
        self.assertEqual(await asyncio.wait_for(rd.read(),3),b'');await close_writer(wr)
    async def test_tunnel_continuous_one_way_then_idle(self):
        async def video(reader,writer):
            try:
                for _ in range(18):writer.write(b'video');await writer.drain();await asyncio.sleep(.05)
                await reader.read()
            finally:writer.close();await writer.wait_closed()
        source=await asyncio.start_server(video,'127.0.0.1',0);port=source.sockets[0].getsockname()[1]
        await self.java_server('video',f'127.0.0.1:{port}')
        try:
            rd,wr=await open_tunnel(self.clients['video'],'127.0.0.1',port)
            self.assertEqual(await asyncio.wait_for(rd.readexactly(90),3),b'video'*18)
            self.assertEqual(await asyncio.wait_for(rd.read(),3),b'');await close_writer(wr)
        finally:source.close();await source.wait_closed()
