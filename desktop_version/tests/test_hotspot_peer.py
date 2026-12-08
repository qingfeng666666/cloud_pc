import asyncio
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT.parent),str(ROOT/'shared_components'),str(ROOT/'desktop_version')]
from common.peer import PeerService,signature,REQUEST,RESULT
from common.protocol import pack_message
from host.connection import SlaveClient
from host.api_server import HostAPI
from slave.connection import SlaveServer
from slave.file_service import FileService
from common.binary import BinaryService
from cloud_pc.host_program.hotspot_peer import relationship

class PeerTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.jar=Path.home()/'.cache/cloudpc-binary-tests/json-20240303.jar';cls.java=Path.home()/'.cache/ar-android-build/jdk-17.0.20.1+1/bin'
        cls.classes=tempfile.TemporaryDirectory()
        subprocess.run([str(cls.java/'javac'),'-cp',str(cls.jar),'-d',cls.classes.name,*[str(ROOT/f) for f in ['android_slave/app/src/main/java/com/cloudpc/androidslave/BinaryChannel.java','android_slave/app/src/main/java/com/cloudpc/androidslave/PeerTransport.java','android_slave/tests/PeerTransportHarness.java']]],check=True)
    @classmethod
    def tearDownClass(cls):cls.classes.cleanup()
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.slaves=[];self.servers=[];self.clients=[];self.loops=[];self.processes=[];self.api=HostAPI()
    async def asyncTearDown(self):
        for c in self.clients:await c.disconnect()
        for task in self.loops:task.cancel()
        await asyncio.gather(*self.loops,return_exceptions=True)
        for s in self.servers:s.close();await s.wait_closed()
        for p in self.processes:p.terminate();await asyncio.to_thread(p.wait);p.stdout.close()
        self.tmp.cleanup()
    async def node(self,name,java=False):
        root=self.root/name;root.mkdir()
        if java:
            p=subprocess.Popen([str(self.java/'java'),'-cp',self.classes.name+os.pathsep+str(self.jar),'com.cloudpc.androidslave.PeerTransportHarness',str(root)],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
            self.processes.append(p);port=int((await asyncio.to_thread(p.stdout.readline)).decode().split()[1])
        else:
            s=SlaveServer(allowed_hosts=['127.0.0.1']);s.file_service=FileService(str(root));s.binary=BinaryService(s.file_service);s.peer=PeerService(s.binary,s.file_service,9527);s._running=True
            server=await asyncio.start_server(s._handle_connection,'127.0.0.1',0);self.servers.append(server);self.slaves.append(s);port=server.sockets[0].getsockname()[1];s.peer.port=port
        c=SlaveClient('127.0.0.1',port);assert await c.connect();c._running=True;self.clients.append(c);self.loops.append(asyncio.create_task(c._message_loop()));self.api.register_client(c)
        return c,root
    async def cmd(self,c,body):return await self.api.request(c.slave_id,REQUEST,body,RESULT,timeout=10)
    async def exchange(self,source_java,target_java):
        source,root=await self.node('source',source_java);target,dest=await self.node('target',target_java)
        grant=await self.cmd(target,{'operation':'authorize','peer_ip':'127.0.0.2','kind':'message'})
        result=await self.cmd(source,{'operation':'send','peer_ip':'127.0.0.1','local_ip':'127.0.0.2','peer_port':target.port,'grant':grant,'data':{'text':'热点消息'}})
        self.assertTrue(result['ok'],result);messages=await self.cmd(target,{'operation':'inbox'});self.assertEqual(messages['messages'][0]['data'],{'text':'热点消息'})
        replay=await self.cmd(source,{'operation':'send','peer_ip':'127.0.0.1','local_ip':'127.0.0.2','peer_port':target.port,'grant':grant,'data':{}});self.assertTrue(replay.get('error') or not replay.get('ok'))
        (root/'sample.bin').write_bytes(os.urandom(2*1024*1024+17));info=await self.cmd(source,{'operation':'info','path':'sample.bin'})
        grant=await self.cmd(target,{'operation':'authorize','peer_ip':'127.0.0.2','kind':'file','request':{'operation':'put','path':'received.bin','size':info['size'],'sha256':info['sha256']}})
        result=await self.cmd(source,{'operation':'send','peer_ip':'127.0.0.1','local_ip':'127.0.0.2','peer_port':target.port,'grant':grant,'path':'sample.bin'})
        self.assertTrue(result.get('ok'),result);self.assertEqual((root/'sample.bin').read_bytes(),(dest/'received.bin').read_bytes())
    async def test_python_to_java(self):await self.exchange(False,True)
    async def test_java_to_python(self):await self.exchange(True,False)
    async def test_wrong_key_and_host_revocation(self):
        source,_=await self.node('source');target,_=await self.node('target',True)
        grant=await self.cmd(target,{'operation':'authorize','peer_ip':'127.0.0.2','kind':'message'});bad=copy.deepcopy(grant);bad['key']='0'*64
        request={'operation':'send','peer_ip':'127.0.0.1','local_ip':'127.0.0.2','peer_port':target.port,'grant':bad,'data':{}}
        r=await self.cmd(source,request);self.assertTrue(r.get('error') or not r.get('ok'))
        await target.disconnect();await asyncio.sleep(.05);request['grant']=grant
        r=await self.cmd(source,request);self.assertTrue(r.get('error') or not r.get('ok'))
    async def test_peer_grant_does_not_allow_plain_control_or_wrong_source(self):
        source,_=await self.node('source');target,_=await self.node('target')
        grant=await self.cmd(target,{'operation':'authorize','peer_ip':'127.0.0.2','kind':'message'})
        reader,writer=await asyncio.open_connection('127.0.0.1',target.port,local_addr=('127.0.0.2',0))
        writer.write(pack_message(1,{'host_name':'Host','role':'host'}));await writer.drain()
        try:
            try:result=await asyncio.wait_for(reader.read(1),2)
            except ConnectionResetError:result=b''
            self.assertEqual(result,b'')
        finally:writer.close()
        wrong=await self.cmd(source,{'operation':'send','peer_ip':'127.0.0.1','local_ip':'127.0.0.3','peer_port':target.port,'grant':grant,'data':{}})
        self.assertTrue(wrong.get('error') or not wrong.get('ok'))
        service=self.slaves[-1].peer;service.grants[grant['grant_id']]['expires']=0
        expired=await self.cmd(source,{'operation':'send','peer_ip':'127.0.0.1','local_ip':'127.0.0.2','peer_port':target.port,'grant':grant,'data':{}})
        self.assertTrue(expired.get('error') or not expired.get('ok'))

    async def test_raw_tunnel_and_scoped_revoke(self):
        from common.peer import open_authorized_tunnel
        target,_=await self.node('target')
        async def echo(reader,writer):
            try:
                while True:
                    block=await reader.read(65536)
                    if not block:break
                    writer.write(block);await writer.drain()
            finally:writer.close()
        server=await asyncio.start_server(echo,'127.0.0.1',0);self.servers.append(server);port=server.sockets[0].getsockname()[1]
        self.slaves[-1].binary.devices.add('127.0.0.1:'+str(port))
        grant=await self.cmd(target,{'operation':'authorize','peer_ip':'127.0.0.2','kind':'tunnel','request':{'operation':'tunnel','device':{'host':'127.0.0.1','port':port}}})
        r,w=await open_authorized_tunnel(grant,'127.0.0.1',target.port,'127.0.0.2')
        try:
            raw=os.urandom(100000);w.write(raw);await w.drain();self.assertEqual(await r.readexactly(len(raw)),raw)
            self.assertTrue((await self.cmd(target,{'operation':'revoke','grant_id':grant['grant_id']}))['ok'])
            self.assertEqual(await asyncio.wait_for(r.read(1),2),b'')
        finally:w.close()

    def test_topology_requires_hotspot_and_matching_wifi_gateway(self):
        hotspot={'hotspot_ips':['192.168.137.1'],'hotspot_evidence':'windows_ics_private_interface','interfaces':[]}
        child={'interfaces':[{'wifi':True,'gateway':['192.168.137.1'],'addresses':[{'ip':'192.168.137.62','prefix':24}]}]}
        self.assertEqual(relationship(hotspot,child)['source_ip'],'192.168.137.1')
        hotspot['hotspot_evidence']='unavailable';self.assertIsNone(relationship(hotspot,child))
        hotspot['hotspot_evidence']='windows_ics_private_interface';child['interfaces'][0]['gateway']=['10.42.0.1'];self.assertIsNone(relationship(hotspot,child))

if __name__=='__main__':unittest.main()
