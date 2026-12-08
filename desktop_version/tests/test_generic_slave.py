"""Real authenticated sockets; no capture/Qt dependencies are required."""
import asyncio
import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT.parent),str(ROOT/'shared_components'),str(ROOT/'desktop_version')]
from common.auth import RegistrationVerifier,sign_registration,proof,check
from host.connection import SlaveClient
from host.api_server import HostAPI
from slave.connection import SlaveServer
from slave.file_service import FileService

class GenericTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.slave=SlaveServer(allowed_hosts=['127.0.0.1']);self.slave._running=True
        self.slave.file_service=FileService(str(self.root))
        self.server=await asyncio.start_server(self.slave._handle_connection,'127.0.0.1',0)
        self.client=SlaveClient('127.0.0.1',self.server.sockets[0].getsockname()[1],'test')
        self.assertTrue(await self.client.connect());self.client._running=True
        self.loop=asyncio.create_task(self.client._message_loop())
        self.api=HostAPI();self.api.register_client(self.client)

    async def asyncTearDown(self):
        self.client._running=False;await self.client.disconnect()
        self.loop.cancel();await asyncio.gather(self.loop,return_exceptions=True)
        await self.slave.stop();self.server.close();await self.server.wait_closed()
        await self.api.close();self.temp.cleanup()

    async def test_allowed_host_needs_no_key(self):
        self.assertIn('host_ip_allowlist_v1',self.client.capabilities)
        missing=SlaveClient('127.0.0.1',self.client.port)
        self.assertTrue(await missing.connect());await missing.disconnect()

    async def test_device_list_omits_obsolete_authentication_flag(self):
        device=self.api.slave_list()['slaves'][0]
        self.assertTrue(device['connected'])
        self.assertEqual(device['host_policy'],'source_ip')
        self.assertNotIn('authenticated',device)

    async def test_directory_policy_in_device_list_and_clear_on_disconnect(self):
        policy=self.api.slave_list()['slaves'][0]['directory_access']
        self.assertEqual(policy['shared_root'],str(self.root))
        self.assertEqual(policy['write_roots'],[str(self.root)])
        self.assertEqual(policy['read_scope'],'os_permissions')
        self.assertIsNone(policy['read_roots'])
        self.assertFalse(policy['exec_directory_restricted'])
        self.assertEqual(policy['system'],'windows' if sys.platform=='win32' else 'linux')
        self.assertEqual(policy['exec_shell'],'powershell.exe' if sys.platform=='win32' else '/bin/sh')
        await self.client.disconnect()
        self.assertIsNone(self.api.slave_list()['slaves'][0]['directory_access'])

    async def test_other_source_cannot_spoof_ip_in_body(self):
        from common.protocol import pack_message
        reader,writer=await asyncio.open_connection('127.0.0.1',self.client.port,local_addr=('127.0.0.2',0))
        try:
            writer.write(pack_message(1,{'host_name':'Host','role':'host','host_ip':'127.0.0.1'}));await writer.drain()
            try:self.assertEqual(await asyncio.wait_for(reader.read(),2),b'')
            except ConnectionResetError:pass
        finally:writer.close()

    async def test_wrong_role_and_empty_allowlist_are_rejected(self):
        from common.protocol import pack_message
        reader,writer=await asyncio.open_connection('127.0.0.1',self.client.port)
        writer.write(pack_message(1,{'role':'slave','host_name':'Host'}));await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(),2),b'');writer.close();await writer.wait_closed()
        old=self.slave.allowed_hosts;self.slave.allowed_hosts=set()
        try:
            denied=SlaveClient('127.0.0.1',self.client.port)
            self.assertFalse(await denied.connect())
        finally:self.slave.allowed_hosts=old

    async def test_concurrent_download_integrity(self):
        texts=['hello 中文','different data']
        for n,text in enumerate(texts):(self.root/str(n)).write_text(text)
        results=await asyncio.gather(*(self.api._download_file_impl('test',str(self.root/str(n))) for n in range(2)))
        self.assertEqual([r.get('text') for r in results],texts)
        self.assertTrue(all(r['checksum_verified'] for r in results))

    async def test_error_is_immediate_and_domain_commands_removed(self):
        result=await asyncio.wait_for(self.api.request('test',0x0401,{},0x0481),2)
        self.assertEqual(result['code'],'UNSUPPORTED')
        result=await asyncio.wait_for(self.api._download_file_impl('test',str(self.root/'absent')),2)
        self.assertIn('error',result)

    async def test_jobs_are_queryable_and_duplicate_does_not_execute(self):
        command="printf 'hello'"
        result=await self.api._exec_command('test',command,str(self.root),'repeat_0001')
        self.assertEqual(result.get('stdout'),'hello',result)
        duplicate=await self.api._exec_command('test',command,str(self.root),'repeat_0001')
        self.assertEqual(duplicate['state'],'completed')
        self.assertEqual(duplicate['stdout'],'hello')
        conflict=await self.api._exec_command('test','echo changed',str(self.root),'repeat_0001')
        self.assertIn('conflicts',conflict['error'])

    async def test_requests_preserve_business_id(self):
        result=await self.api.request('test',0x0401,{'request_id':'business-id'},0x0481)
        self.assertEqual(result['request_id'],'business-id')
        self.assertEqual(len(result['_request_id']),32)

    async def test_visible_task_cancel(self):
        started=asyncio.create_task(self.api._exec_command('test','sleep 20',str(self.root),'cancel_0001'))
        for _ in range(100):
            row=self.slave.task_service.records.get('cancel_0001')
            if row and row['state']=='running':break
            await asyncio.sleep(.01)
        result=await self.api._route('POST','test','task_cancel',{},json.dumps({'task_id':'cancel_0001'}))
        self.assertTrue(result['cancel_requested'],result)
        await asyncio.wait_for(started,3)
        status=await self.api._task_status('test','cancel_0001')
        self.assertEqual(status['state'],'cancelled',status)

    async def test_local_service_is_allowlisted_and_generic(self):
        async def echo(reader,writer):
            value=json.loads(await reader.readline())
            writer.write(json.dumps({'echo':value}).encode());await writer.drain();writer.close()
        server=await asyncio.start_server(echo,'127.0.0.1',0)
        port=server.sockets[0].getsockname()[1]
        request={'host':'127.0.0.1','port':port,'request':{'application':'any-mcp','value':12}}
        try:
            denied=await self.api.request('test',0x0901,request,0x0981)
            self.assertEqual(denied['code'],'PERMISSION_DENIED')
            self.slave.local_services.add('127.0.0.1:'+str(port))
            result=await self.api.request('test',0x0901,request,0x0981)
            self.assertEqual(result['response']['echo'],request['request'])
        finally:server.close();await server.wait_closed()

    async def test_transfer_owner_cleanup(self):
        files=self.slave.file_service;target=str(self.root/'upload.txt')
        async def noop(*_):pass
        body={'operation':'write_chunk','path':target,'chunk':0,'total':2,'data':base64.b64encode(b'a').decode()}
        await files.mutate(body,noop,11)
        temporary=next(iter(files._uploads.values()))['temporary']
        with self.assertRaises(PermissionError):await files.mutate(body,noop,12)
        files.disconnect(11)
        self.assertFalse(Path(temporary).exists());self.assertFalse(files._uploads)

class AuthTests(unittest.TestCase):
    def test_directory_metadata_is_not_guessed_for_old_or_invalid_peers(self):
        from common.directory_access import normalize
        for value in (None,{},[],{'shared_root':'x','read_scope':'all','write_roots':[]}):
            self.assertIsNone(normalize(value))
        android=normalize({'shared_root':'/app/shared','read_scope':'shared_root','write_roots':['/app/shared'],'exec_supported':False})
        self.assertEqual(android['read_roots'],['/app/shared'])
        self.assertEqual(android['exec_scope'],'unsupported')
    def test_registration_replay_and_role_separation(self):
        key='a'*64;verifier=RegistrationVerifier()
        body=sign_registration(key,{'operation':'activate','session_id':'b'*32,'slave_port':9527})
        self.assertTrue(verifier.verify(key,body));self.assertFalse(verifier.verify(key,body))
        self.assertFalse(check(key,'b'*64,'c'*64,'server',proof(key,'b'*64,'c'*64,'client')))

    def test_persistent_tasks_restart_does_not_claim_completion(self):
        from common.task_records import TaskRecords
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'jobs.db';records=TaskRecords(path)
            records.begin('persistent','fingerprint');records.update('persistent',state='running')
            records.append('persistent','stdout','x'*140000);records.close()
            records=TaskRecords(path);row=records.snapshot('persistent')
            self.assertEqual(row['state'],'unknown_after_restart');self.assertTrue(row['may_still_be_running'])
            self.assertTrue(row['output_truncated']);self.assertEqual(len(row['stdout']),4000);records.close()

class FakeClient:
    def __init__(self,correlated=True):
        self.capabilities={'request_id_v1'} if correlated else set()
        self.is_connected=True;self.subs={};self.sent=[];self.address='fake:9527';self.host_ip='fake'
    def subscribe(self,kind,callback):
        self.subs.setdefault(kind,[]).append(callback)
        return lambda:self.subs[kind].remove(callback)
    async def send(self,kind,payload):self.sent.append((kind,payload))
    async def emit(self,kind,payload):
        for callback in list(self.subs.get(kind,[])):await callback(payload)
    async def disconnect(self):self.is_connected=False

class ReplyIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_overload_has_bounded_rejection_work(self):
        from cloud_pc.host_program.android_current import AndroidCurrentChannel
        from types import SimpleNamespace
        client=FakeClient();client.slave_id='fake'
        channel=AndroidCurrentChannel(SimpleNamespace(),client,SimpleNamespace())
        gate=asyncio.Event()
        tasks=[asyncio.create_task(gate.wait()) for _ in range(16)]
        channel._tasks.update(tasks)
        try:
            for index in range(100):await channel.receive_request({'send_id':format(index,'032x')})
            self.assertEqual(len(channel._tasks),16)
            self.assertLessEqual(channel._busy_queue.qsize(),16)
        finally:
            for task in tasks:task.cancel()
            if channel._busy_worker:channel._busy_worker.cancel()
            await asyncio.gather(*tasks,*([channel._busy_worker] if channel._busy_worker else []),return_exceptions=True)
    async def test_late_response_cannot_complete_next_request(self):
        api=HostAPI();client=FakeClient();api._clients['fake']=client
        first=await api.request('fake',0x0101,{},0x0181,timeout=.01)
        self.assertIn('error',first);old=client.sent[0][1]['_request_id']
        second=asyncio.create_task(api.request('fake',0x0101,{},0x0181,timeout=1))
        await asyncio.sleep(0);new=client.sent[-1][1]['_request_id']
        await client.emit(0x0181,{'_request_id':old,'wrong':True});self.assertFalse(second.done())
        await client.emit(0x0181,{'_request_id':new,'right':True})
        self.assertTrue((await second)['right']);await api.close()

    async def test_legacy_timeout_closes_before_reuse(self):
        api=HostAPI();client=FakeClient(False);api._clients['fake']=client
        await api.request('fake',0x0101,{},0x0181,timeout=.01)
        self.assertFalse(client.is_connected)
        self.assertEqual((await api.request('fake',0x0101,{},0x0181))['error'],'Slave not connected')
        await api.close()

    async def test_truncated_download_is_error_not_success(self):
        api=HostAPI();client=FakeClient();api._clients['fake']=client
        task=asyncio.create_task(api._download_file_impl('fake','x'));await asyncio.sleep(0)
        rid=client.sent[-1][1]['_request_id']
        await client.emit(0x0182,{'_request_id':rid,'path':'x','chunk':0,'total':2,'size':3,'data':'YWJj'})
        await client.emit(0x0183,{'_request_id':rid,'path':'x','total_chunks':2,'total_size':6})
        self.assertIn('Incomplete download',(await task)['error']);await api.close()
