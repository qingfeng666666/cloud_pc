"""CLDB v1: separate bounded TCP data streams authorized over CLDC control.

One transfer per connection. No Base64, pickle or unbounded file buffers.
Control tickets are single-use, peer/session-bound and expire after 60 s.
"""
import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import secrets
import struct
import stat
import tempfile
import time
import uuid
from common.async_compat import to_thread

from common.protocol import MessageReader, pack_message, TYPE_HANDSHAKE_REQ, TYPE_HEARTBEAT, TYPE_BINARY_PREPARE, TYPE_BINARY_RESULT

CAPABILITY='binary_transfer_v1'
TUNNEL_CAPABILITY='tcp_tunnel_v1'
PREPARE=TYPE_BINARY_PREPARE
RESULT=TYPE_BINARY_RESULT
MAGIC=b'CLDB'
HEADER=struct.Struct('!4sBBIQ')
AUTH,DATA,END,ACK=1,2,3,4
CHUNK=256*1024
LOG=logging.getLogger('cloud.binary')
TUNNEL_IDLE_TIMEOUT=45
RELAY_IDLE_TIMEOUT=30

async def read_frame(reader,prefix=None):
    raw=(prefix or b'')+await asyncio.wait_for(reader.readexactly(HEADER.size-len(prefix or b'')),30)
    magic,version,kind,length,offset=HEADER.unpack(raw)
    if magic!=MAGIC or version!=1 or kind not in (AUTH,DATA,END,ACK) or length>CHUNK:
        raise ValueError('Invalid binary frame')
    data=await asyncio.wait_for(reader.readexactly(length),30)
    return kind,offset,data

async def write_frame(writer,kind,offset=0,data=b''):
    if len(data)>CHUNK:raise ValueError('Binary frame too large')
    writer.write(HEADER.pack(MAGIC,1,kind,len(data),offset)+data)
    await asyncio.wait_for(writer.drain(),30)

async def close_writer(writer):
    writer.close()
    try:await asyncio.wait_for(writer.wait_closed(),3)
    except (OSError,asyncio.TimeoutError):pass

def file_info(path):
    if not stat.S_ISREG(os.stat(path).st_mode):raise ValueError('Source must be a regular file')
    digest=hashlib.sha256();size=0
    with open(path,'rb') as source:
        while True:
            data=source.read(CHUNK)
            if not data:break
            size+=len(data);digest.update(data)
            if size>1024**4:raise ValueError('File exceeds 1 TiB')
    return {'size':size,'sha256':digest.hexdigest()}

def metadata(body):
    size=body.get('size');sha=body.get('sha256','')
    if type(size) is not int or not 0<=size<=1024**4:raise ValueError('Invalid file size (limit 1 TiB)')
    if not isinstance(sha,str) or len(sha)!=64 or any(c not in '0123456789abcdef' for c in sha):raise ValueError('Invalid SHA256')
    return {'size':size,'sha256':sha}

async def send_file(reader,writer,path,info):
    with open(path,'rb') as source:
        offset=0;digest=hashlib.sha256()
        while True:
            data=await to_thread(source.read,CHUNK)
            if not data:break
            if offset+len(data)>info['size']:raise ValueError('Source changed during transfer')
            digest.update(data);await write_frame(writer,DATA,offset,data);offset+=len(data)
        if offset!=info['size'] or digest.hexdigest()!=info['sha256']:raise ValueError('Source changed during transfer')
        await write_frame(writer,END,offset)
        kind,_,payload=await read_frame(reader)
        if kind!=ACK:raise ValueError('Missing receiver commit acknowledgment')
        result=json.loads(payload)
        if not result.get('ok') or result.get('size')!=offset or result.get('sha256')!=info['sha256']:
            raise IOError('Receiver did not confirm file integrity')
        return result

async def receive_file(reader,writer,path,info,overwrite=False,validate=None):
    info=metadata(info)
    # Target parent must already exist. Atomic commit, no partial target visible.
    if validate:validate()
    fd,temporary=tempfile.mkstemp(prefix='.cldb-',dir=os.path.dirname(os.path.abspath(path)))
    try:
        offset=0;digest=hashlib.sha256()
        with os.fdopen(fd,'wb') as target:
            while True:
                kind,position,data=await read_frame(reader)
                if position!=offset:raise ValueError('Nonsequential binary offset')
                if kind==END:
                    if data or offset!=info['size'] or digest.hexdigest()!=info['sha256']:raise ValueError('File integrity check failed')
                    await to_thread(target.flush);await to_thread(os.fsync,target.fileno());break
                if kind!=DATA or not data or offset+len(data)>info['size']:raise ValueError('Invalid binary data')
                await to_thread(target.write,data);digest.update(data);offset+=len(data)
        if validate:validate()
        if overwrite:await to_thread(os.replace,temporary,path)
        else:
            await to_thread(os.link,temporary,path)
            os.unlink(temporary)
        result={'ok':True,'stage':'committed',**info}
        await write_frame(writer,ACK,data=json.dumps(result).encode());return result
    finally:
        if os.path.exists(temporary):os.unlink(temporary)

async def open_data(host,port,ticket,connector=None):
    reader,writer=await asyncio.wait_for(connector() if connector else asyncio.open_connection(host,port),10)
    try:
        await write_frame(writer,AUTH,data=ticket.encode('ascii'))
        kind,_,payload=await read_frame(reader)
        if kind!=ACK or json.loads(payload).get('stage')!='ready':raise ConnectionError('Binary channel rejected')
        return reader,writer
    except BaseException:
        await close_writer(writer);raise

class BinaryService:
    def __init__(self,files,devices=(),auth_keys=None):
        self.auth_keys=dict(auth_keys or {})
        self.files=files;self.devices=set(devices);self.tickets={};self.active={};self.preparing=0
        self.preparing_sessions={};self.revoked_prepares=set()

    def revoke(self,session):
        if self.preparing_sessions.get(session,0):self.revoked_prepares.add(session)
        for key,value in list(self.tickets.items()):
            if value['session']==session:self.tickets.pop(key,None)
        for writer,owner in list(self.active.items()):
            if owner==session:writer.close()

    async def prepare(self,body,session,peer):
        now=time.monotonic()
        self.tickets={k:v for k,v in self.tickets.items() if v['expires']>now}
        if len(self.tickets)+len(self.active)+self.preparing>=16:raise ValueError('Binary transfer capacity reached')
        owned=sum(v['session']==session for v in self.tickets.values())+sum(v==session for v in self.active.values())+self.preparing_sessions.get(session,0)
        if owned>=4:raise ValueError('Control session binary capacity reached')
        self.preparing+=1
        self.preparing_sessions[session]=self.preparing_sessions.get(session,0)+1
        try:return await self._prepare(body,session,peer)
        finally:
            self.preparing-=1
            count=self.preparing_sessions[session]-1
            if count:self.preparing_sessions[session]=count
            else:
                self.preparing_sessions.pop(session,None);self.revoked_prepares.discard(session)

    async def _prepare(self,body,session,peer):
        now=time.monotonic()
        self.tickets={k:v for k,v in self.tickets.items() if v['expires']>now}
        if len(self.tickets)+len(self.active)>=16:raise ValueError('Binary transfer capacity reached')
        operation=body.get('operation');path=body.get('path')
        if operation=='tunnel':
            device=body.get('device') or {}
            host=str(ipaddress.ip_address(device['host']));port=int(device['port'])
            if host+':'+str(port) not in self.devices:raise PermissionError('Device not in binary_devices allowlist')
            token=secrets.token_hex(32)
            self.tickets[token]={'session':session,'peer':peer,'expires':now+60,'tunnel':(host,port)}
            return {'ok':True,'ticket':token,'transfer_id':uuid.uuid4().hex,'expires_in':60}
        if operation not in ('put','get') or not isinstance(path,str) or not path or len(path)>4096:raise ValueError('Invalid transfer request')
        transfer={'session':session,'peer':peer,'expires':now+60,'body':dict(body)}
        if body.get('device'):
            if operation!='put':raise ValueError('Device GET is not supported in v1')
            device=body['device'];host=str(ipaddress.ip_address(device['host']));port=int(device['port'])
            if str(host)+':'+str(port) not in self.devices:raise PermissionError('Device not in binary_devices allowlist')
            # The device validates its own final path; no arbitrary network proxy.
            transfer['remote']=(host,port)
            info=metadata(body) if operation=='put' else {}
        elif operation=='put':
            destination=self.files._mutation_path(path)
            if os.path.exists(destination) and not body.get('overwrite',False):raise FileExistsError('Target exists')
            transfer['path']=destination;info=metadata(body)
        else:
            transfer['path']=self.files._read_path(path)
            info=await to_thread(file_info,transfer['path'])
        if session in self.revoked_prepares:raise ConnectionError('Control session closed during preparation')
        # Hashing a large source may take time; TTL starts when the ticket is issued.
        transfer['expires']=time.monotonic()+60
        token=secrets.token_hex(32);transfer['info']=info;self.tickets[token]=transfer
        LOG.info('binary_prepare operation=%s session=%s relay=%s',operation,session,bool(transfer.get('remote')))
        return {'ok':True,'ticket':token,'transfer_id':uuid.uuid4().hex,'expires_in':60,**info}

    async def handle(self,reader,writer,prefix,expected_ticket=None):
        try:
            kind,offset,raw=await read_frame(reader,prefix)
            if kind!=AUTH or offset or len(raw)!=64:raise PermissionError('Invalid transfer ticket')
            token=raw.decode('ascii')
            if expected_ticket is not None and token!=expected_ticket:raise PermissionError('Ticket outside peer grant scope')
            transfer=self.tickets.get(token)
            if not transfer or transfer['expires']<time.monotonic() or writer.get_extra_info('peername')[0]!=transfer['peer']:
                raise PermissionError('Expired or unauthorized transfer ticket')
            self.tickets.pop(token);self.active[writer]=transfer['session']
            if transfer.get('tunnel'):
                await self.tunnel(reader,writer,transfer['tunnel'])
            elif transfer.get('remote'):
                await self.relay(reader,writer,transfer)
            else:
                await write_frame(writer,ACK,data=b'{"stage":"ready"}')
                if transfer['body']['operation']=='get':await send_file(reader,writer,transfer['path'],transfer['info'])
                else:
                    def validate():
                        if writer.is_closing() or self.active.get(writer)!=transfer['session']:
                            raise ConnectionError('Control/data session closed before commit')
                        if self.files._mutation_path(transfer['body']['path'])!=transfer['path']:raise PermissionError('Target path changed')
                    await receive_file(reader,writer,transfer['path'],transfer['info'],transfer['body'].get('overwrite',False),validate)
            LOG.info('binary_complete session=%s relay=%s',transfer['session'],bool(transfer.get('remote')))
        except (Exception,asyncio.CancelledError) as exc:
            LOG.warning('binary_failed type=%s',type(exc).__name__)
        finally:
            self.active.pop(writer,None);await close_writer(writer)

    async def relay(self,reader,writer,transfer):
        # A control connection authorizes the next hop; it stays alive until final ACK.
        host,port=transfer['remote'];cr,cw=await asyncio.wait_for(asyncio.open_connection(host,port),10)
        remote_writer=None;heartbeat=None;tasks=[];last_activity=[time.monotonic()]
        try:
            from common.auth import CHALLENGE,PROOF,nonce,proof,check,valid_key
            key=self.auth_keys.get(host+':'+str(port),'')
            client_nonce=nonce()
            await self._control(cw,TYPE_HANDSHAKE_REQ,{'host_name':'Host','role':'host','nonce':client_nonce})
            messages=MessageReader(cr);kind,hello=await asyncio.wait_for(messages.read_one(),10)
            if kind==CHALLENGE:
                if not valid_key(key):raise PermissionError('Old downstream receiver requires an upgrade or its legacy key')
                server_nonce=hello.get('nonce','')
                await self._control(cw,PROOF,{'proof':proof(key,client_nonce,server_nonce,'client')})
                kind,hello=await asyncio.wait_for(messages.read_one(),5)
            if kind!=2 or CAPABILITY not in hello.get('capabilities',[]):raise ValueError('Device lacks binary receiver')
            request=dict(transfer['body']);request.pop('device',None);request['request_id']=uuid.uuid4().hex
            await self._control(cw,PREPARE,request)
            kind,reply=await asyncio.wait_for(messages.read_one(),60)
            if kind!=RESULT or not reply.get('ok'):raise ConnectionError('Device rejected transfer')
            async def keep_alive():
                while True:
                    await self._control(cw,TYPE_HEARTBEAT,{})
                    await asyncio.wait_for(messages.read_one(),15);await asyncio.sleep(5)
            heartbeat=asyncio.create_task(keep_alive())
            remote_reader,remote_writer=await open_data(host,port,reply['ticket'])
            await write_frame(writer,ACK,data=b'{"stage":"ready"}')
            # Forward framed bytes without decoding images or buffering complete files.
            async def pump(source,destination):
                while True:
                    data=await source.read(64*1024)
                    if not data:
                        if destination.can_write_eof():destination.write_eof()
                        return
                    last_activity[0]=time.monotonic()
                    destination.write(data);await asyncio.wait_for(destination.drain(),30)
                    last_activity[0]=time.monotonic()
            async def idle_watchdog():
                while True:
                    await asyncio.sleep(min(1,RELAY_IDLE_TIMEOUT/4))
                    if time.monotonic()-last_activity[0]>=RELAY_IDLE_TIMEOUT:raise TimeoutError('File relay idle in both directions')
            tasks=[asyncio.create_task(pump(reader,remote_writer)),asyncio.create_task(pump(remote_reader,writer)),asyncio.create_task(idle_watchdog())]
            done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
            for task in done:task.result()
        finally:
            for task in tasks+([heartbeat] if heartbeat else []):task.cancel()
            if tasks or heartbeat:await asyncio.gather(*(tasks+([heartbeat] if heartbeat else [])),return_exceptions=True)
            if remote_writer:await close_writer(remote_writer)
            await close_writer(cw)

    @staticmethod
    async def _control(writer,kind,payload):
        writer.write(pack_message(kind,payload));await asyncio.wait_for(writer.drain(),10)

    async def tunnel(self,reader,writer,target):
        """Opaque TCP forwarding: no device/assistant protocol parsing here."""
        downstream_reader,downstream_writer=await asyncio.wait_for(asyncio.open_connection(*target),10)
        tasks=[]
        last_activity=[time.monotonic()]
        try:
            await write_frame(writer,ACK,data=b'{"stage":"ready"}')
            async def pump(source,destination):
                while True:
                    data=await source.read(64*1024)
                    if not data:return
                    last_activity[0]=time.monotonic()
                    destination.write(data);await asyncio.wait_for(destination.drain(),30)
                    last_activity[0]=time.monotonic()
            async def idle_watchdog():
                while True:
                    await asyncio.sleep(min(1,TUNNEL_IDLE_TIMEOUT/4))
                    if time.monotonic()-last_activity[0]>=TUNNEL_IDLE_TIMEOUT:
                        raise TimeoutError('TCP tunnel idle in both directions')
            tasks=[asyncio.create_task(pump(reader,downstream_writer)),asyncio.create_task(pump(downstream_reader,writer)),
                   asyncio.create_task(idle_watchdog())]
            done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
            for task in done:task.result()
        finally:
            for task in tasks:task.cancel()
            if tasks:await asyncio.gather(*tasks,return_exceptions=True)
            await close_writer(downstream_writer)
