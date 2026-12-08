"""Generic authenticated slave: files, jobs, capture and allowlisted transport.

Application logic (UE/avatar/pose/audio playback) belongs to a separate MCP.
The host establishes connections; slave requests use that existing session.
"""
from __future__ import annotations
import asyncio
import logging
import os
import re
import time
from common.async_compat import to_thread

from common.protocol import *
from common.host_policy import CAPABILITY as HOST_POLICY_CAPABILITY,normalize_hosts,is_allowed,is_host_handshake
from common.directory_access import CAPABILITY as DIRECTORY_ACCESS_CAPABILITY
from common.rpc import RPC_CAPABILITY, RELAY_CAPABILITY, RelaySession, execute_read
from common.release import __version__
from common.binary import BinaryService, CAPABILITY as BINARY_CAPABILITY, TUNNEL_CAPABILITY, MAGIC as BINARY_MAGIC, PREPARE as BINARY_PREPARE, RESULT as BINARY_RESULT
from common.peer import PeerService, MAGIC as PEER_MAGIC, REQUEST as PEER_REQUEST, RESULT as PEER_RESULT, CAPABILITY as PEER_CAPABILITY
from slave.config import SLAVE_NAME, ROOT_DIR, LISTEN_PORT, HEARTBEAT_TIMEOUT
from slave.file_service import FileService
from slave.management_bridge import ManagementBridge, CAPABILITY as MANAGEMENT_CAPABILITY, PUSH_CAPABILITY
from slave.task_service import TaskService
from slave.local_transport import request_local

logger=logging.getLogger('slave')


class SlaveServer:
    def __init__(self,binary_devices=(),listen_port=None,management_port=19528,
                 auth_key=None,allowed_hosts=(),local_services=(),task_storage=None,binary_auth_keys=None):
        self.listen_port=LISTEN_PORT if listen_port is None else listen_port
        self.management_port=management_port
        self.allowed_hosts=normalize_hosts(allowed_hosts);self.local_services=set(local_services)
        self._running=False;self._shutdown_requested=False;self._connection_seq=0
        self._writers=set();self._connection_tasks=set();self._server=None
        self.file_service=FileService(ROOT_DIR)
        self.binary=BinaryService(self.file_service,binary_devices,binary_auth_keys)
        self.peer=PeerService(self.binary,self.file_service,self.listen_port)
        self.task_service=TaskService(task_storage or ':memory:')
        self.host_sessions={}
        self.management_bridge=ManagementBridge(self.listen_port)
        self.runtime_capture=None

    async def start(self):
        if not self.allowed_hosts:raise ValueError('Configure slave.json allowed_hosts before listening; empty list denies all hosts')
        self._running=True;self._shutdown_requested=False
        try:
            from slave.runtime_capture import RuntimeSnapshotCapture
            self.runtime_capture=RuntimeSnapshotCapture(ROOT_DIR);self.runtime_capture.start()
        except ImportError:
            logger.warning('Optional capture dependencies unavailable; file/job/transport remain enabled')
        self.management_bridge.start(port=self.management_port)
        self._server=await asyncio.start_server(self._handle_connection,'0.0.0.0',self.listen_port)
        logger.info('Generic CloudSlave %s TCP:%s host_policy=source_ip',__version__,self.listen_port)
        async with self._server:await self._server.serve_forever()
        return self._shutdown_requested

    async def stop(self):
        self._running=False
        if self._server:self._server.close();await self._server.wait_closed()
        for writer in list(self._writers):writer.close()
        tasks=[t for t in self._connection_tasks if t is not asyncio.current_task()]
        for task in tasks:task.cancel()
        if tasks:await asyncio.gather(*tasks,return_exceptions=True)
        self.management_bridge.close()
        if self.runtime_capture:self.runtime_capture.stop()
        for task_id in list(self.task_service._running):await to_thread(self.task_service.kill,task_id)
        self.file_service.close()

    async def _handle_connection(self,reader,writer):
        addr=writer.get_extra_info('peername') or ('unknown',0)
        if len(self._writers)>=32 or (not is_allowed(addr[0],self.allowed_hosts) and not self.peer.permits(addr[0])):
            logger.info('connection_rejected peer=%s policy=source_ip',addr[0])
            writer.close();return
        self._writers.add(writer);owner=asyncio.current_task();self._connection_tasks.add(owner)
        self._connection_seq+=1;connection_id=self._connection_seq
        requests=set();session=None
        try:
            prefix=await asyncio.wait_for(reader.readexactly(4),5)
            if prefix==PEER_MAGIC:
                await self.peer.handle(reader,writer);return
            if not is_allowed(addr[0],self.allowed_hosts):raise PermissionError('Peer authorization permits only CLDP')
            if prefix==BINARY_MAGIC:
                await self.binary.handle(reader,writer,prefix);return
            messages=MessageReader(reader,initial=prefix)
            kind,body=await asyncio.wait_for(messages.read_one(),5)
            if kind!=TYPE_HANDSHAKE_REQ:raise PermissionError('Expected host handshake')
            if not is_host_handshake(body):raise PermissionError('Expected host role')
            await self._send(writer,TYPE_HANDSHAKE_ACK,{'slave_name':SLAVE_NAME,'app_version':__version__,
                'host_policy':'source_ip',
                'directory_access':self.file_service.directory_access(),
                'capabilities':[HOST_POLICY_CAPABILITY,DIRECTORY_ACCESS_CAPABILITY,REQUEST_ID_CAPABILITY,TASK_QUERY_CAPABILITY,
                    RPC_CAPABILITY,RELAY_CAPABILITY,MANAGEMENT_CAPABILITY,PUSH_CAPABILITY,PEER_CAPABILITY,'peer_bridge_v1',BINARY_CAPABILITY,TUNNEL_CAPABILITY,'native_file_tools_v1']})
            logger.info('accepted_host connection=%s peer=%s policy=source_ip',connection_id,addr[0])
            session=RelaySession(lambda t,p:self._send(writer,t,p));self.host_sessions[connection_id]=session
            if body.get('host_name')=='Host' and PUSH_CAPABILITY in body.get('capabilities',[]):
                loop=asyncio.get_running_loop()
                def push(event):
                    future=asyncio.run_coroutine_threadsafe(self._send(writer,TYPE_MANAGEMENT_REQUEST,event),loop)
                    future.result(timeout=5)
                self.management_bridge.connected(connection_id,addr[0],push)
            last=time.monotonic()
            while self._running:
                try:kind,body=await asyncio.wait_for(messages.read_one(),1)
                except asyncio.TimeoutError:
                    if time.monotonic()-last>HEARTBEAT_TIMEOUT:raise ConnectionError('Heartbeat timeout')
                    continue
                last=time.monotonic()
                if kind==TYPE_HEARTBEAT:await self._send(writer,kind,body);continue
                if kind==TYPE_DISCONNECT:break
                if kind==TYPE_RELAY_RESULT:session.resolve(body);continue
                if len(requests)>=16:
                    await self._send(writer,TYPE_ERROR,{'code':'BUSY','message':'Request capacity reached',
                        '_request_id':body.get('_request_id'),'request_id':body.get('request_id'),'task_id':body.get('task_id')})
                    continue
                async def dispatch(k=kind,p=dict(body)):
                    await self._dispatch(k,p,writer,connection_id)
                task=asyncio.create_task(dispatch());requests.add(task)
                def finished(done):
                    requests.discard(done)
                    if not done.cancelled() and done.exception():
                        logger.info('request_delivery_failed connection=%s type=%s',connection_id,type(done.exception()).__name__)
                task.add_done_callback(finished)
        except (ConnectionError,OSError,ValueError,PermissionError,asyncio.IncompleteReadError,asyncio.TimeoutError) as exc:
            logger.info('connection_closed connection=%s peer=%s type=%s',connection_id,addr[0],type(exc).__name__)
        finally:
            for task in requests:task.cancel()
            if requests:await asyncio.gather(*requests,return_exceptions=True)
            self.peer.revoke(connection_id)
            self.binary.revoke(connection_id)
            self.file_service.disconnect(connection_id)
            if session:session.close()
            self.host_sessions.pop(connection_id,None);self.management_bridge.disconnected(connection_id)
            if not self.host_sessions and self.runtime_capture:
                self.runtime_capture.configure_push(False)
            writer.close()
            try:await asyncio.wait_for(writer.wait_closed(),2)
            except (OSError,asyncio.TimeoutError):pass
            self._writers.discard(writer);self._connection_tasks.discard(owner)

    async def _dispatch(self,kind,body,writer,connection_id=None):
        rid=body.get('_request_id')
        async def reply(t,p):
            result=dict(p)
            if rid is not None:result['_request_id']=rid
            await self._send(writer,t,result)
        try:
            if rid is not None and (not isinstance(rid,str) or not re.fullmatch(r'[a-f0-9]{32}',rid)):
                raise ValueError('Invalid transport request ID')
            if kind==TYPE_MANAGEMENT_RESULT:
                self.management_bridge.resolve(body);await reply(TYPE_MANAGEMENT_RESULT_ACK,{'ok':True})
            elif kind==TYPE_RPC_REQUEST:await reply(TYPE_RPC_RESULT,await to_thread(execute_read,self.file_service,body))
            elif kind==PEER_REQUEST:
                result=await self.peer.control(body,connection_id)
                await reply(PEER_RESULT,result)
            elif kind==BINARY_PREPARE:
                try:result=await self.binary.prepare(body,connection_id,writer.get_extra_info('peername')[0])
                except Exception as exc:result={'ok':False,'error':str(exc)[:200]}
                await reply(BINARY_RESULT,dict(result,request_id=body.get('request_id')))
            elif kind==TYPE_LIST_DIR:
                path=body.get('path','/');entries=await to_thread(self.file_service.list_dir,path)
                await reply(TYPE_LIST_DIR_RESULT,{'path':path,'entries':entries})
            elif kind==TYPE_FILE_STAT:
                path=body.get('path','');info=await to_thread(self.file_service.file_stat,path)
                await reply(TYPE_FILE_STAT_RESULT,dict(info,path=path))
            elif kind==TYPE_DOWNLOAD:await self.file_service.download(body['path'],reply)
            elif kind==TYPE_FILE_MUTATE:await self.file_service.mutate(body,reply,connection_id)
            elif kind==TYPE_EXEC:
                await self.task_service.exec(body.get('task_id',''),body.get('cmd',''),body.get('args',[]),
                    body.get('cwd',''),body.get('env'),reply)
            elif kind==TYPE_TASK_QUERY:
                await reply(TYPE_TASK_QUERY_RESULT,self.task_service.query(body.get('task_id',''),body.get('output_limit',4000)))
            elif kind==TYPE_TASK_KILL:
                task_id=body.get('task_id','');killed=await to_thread(self.task_service.kill,task_id)
                await reply(TYPE_TASK_KILL_RESULT,{'ok':True,'task_id':task_id,'cancel_requested':killed,
                    'task':self.task_service.query(task_id)})
            elif kind==TYPE_LOCAL_REQUEST:
                await reply(TYPE_LOCAL_RESULT,await request_local(body,self.local_services))
            elif kind==TYPE_RUNTIME_SNAPSHOT_CONFIG:
                if not self.runtime_capture:raise RuntimeError('Capture capability unavailable')
                result=self.runtime_capture.configure_push(bool(body.get('enabled',False)),str(body.get('endpoint','')),
                    str(body.get('token','')),str(body.get('slave_name',SLAVE_NAME)))
                await reply(TYPE_RUNTIME_SNAPSHOT_CONFIG_RESULT,result)
            elif kind==0x0301:
                from slave.screen_capture import capture_screen_base64
                preview=await to_thread(capture_screen_base64,body.get('width',320),body.get('height',180),body.get('quality',45))
                if not preview.get('ok'):raise RuntimeError(preview.get('error','Capture failed'))
                await reply(0x0381,preview)
            else:
                await reply(TYPE_ERROR,{'code':'UNSUPPORTED','message':'Use generic transport or a dedicated MCP for application operations',
                    'task_id':body.get('task_id'),'request_id':body.get('request_id')})
        except Exception as exc:
            code='PERMISSION_DENIED' if isinstance(exc,PermissionError) else 'NOT_FOUND' if isinstance(exc,FileNotFoundError) else 'REQUEST_FAILED'
            await reply(TYPE_ERROR,{'code':code,'message':str(exc)[:300],'task_id':body.get('task_id'),
                'path':body.get('path'),'request_id':body.get('request_id')})

    async def _send(self,writer,kind,body):
        lock=getattr(writer,'_cloud_send_lock',None)
        if lock is None:lock=asyncio.Lock();setattr(writer,'_cloud_send_lock',lock)
        async with lock:
            writer.write(pack_message(kind,body));await asyncio.wait_for(writer.drain(),10)
