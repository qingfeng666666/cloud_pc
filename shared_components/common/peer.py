"""Host-authorized single-operation peer links on the existing slave listener."""
import asyncio
from collections import deque
import hashlib
import hmac
import ipaddress
import json
import os
import logging
import secrets
import time
import uuid
from common.async_compat import to_thread
from common.binary import (AUTH,ACK,write_frame,read_frame,send_file,file_info,close_writer,MAGIC as BINARY_MAGIC)

MAGIC=b'CLDP'
from common.protocol import TYPE_PEER_CONTROL as REQUEST,TYPE_PEER_RESULT as RESULT
CAPABILITY='hotspot_peer_v1'
LOG=logging.getLogger('cloud.peer')


def signature(key,role,gid,client,server=''):
    return hmac.new(bytes.fromhex(key),('\n'.join(['CLDP-v1',role,gid,client,server])).encode('ascii'),hashlib.sha256).hexdigest()

async def line_read(reader):
    raw=await asyncio.wait_for(reader.readuntil(b'\n'),10)
    if len(raw)>8192:raise ValueError('Peer handshake too large')
    value=json.loads(raw)
    if not isinstance(value,dict):raise ValueError('Expected peer object')
    return value

async def line_write(writer,value):
    writer.write(json.dumps(value,separators=(',',':')).encode()+b'\n');await asyncio.wait_for(writer.drain(),10)

class PeerService:
    def __init__(self,binary,files,listen_port):
        self.binary=binary;self.files=files;self.port=listen_port
        self.grants={};self.active={};self.active_ids={};self.inbox=deque(maxlen=8);self.jobs={}
    def permits(self,ip):
        return any(g['peer']==ip and g['expires']>time.monotonic() for g in self.grants.values())
    def revoke(self,owner,gid=None):
        for key,job in list(self.jobs.items()):
            if job[0]==owner and (gid is None or gid==key):job[1].cancel()
        for k,g in list(self.grants.items()):
            if g['owner']==owner and (gid is None or k==gid):
                self.grants.pop(k)
                if g.get('ticket'):self.binary.tickets.pop(g['ticket']['ticket'],None)
        for writer,session in list(self.active.items()):
            if session==owner and (gid is None or self.active_ids.get(writer)==gid):writer.close()
    async def control(self,body,owner):
        op=body.get('operation')
        if op=='network':
            from common.peer_network import network_info
            return await to_thread(network_info,self.port)
        if op=='info':return dict(ok=True,**await to_thread(file_info,self.files._read_path(body['path'])))
        if op=='inbox':
            entries=list(self.inbox);self.inbox.clear();return {'ok':True,'messages':entries}
        if op=='revoke':self.revoke(owner,body.get('grant_id'));return {'ok':True}
        if op=='authorize':
            now=time.monotonic();self.grants={k:g for k,g in self.grants.items() if g['expires']>now}
            if len(self.grants)+len(self.active)>=8:raise ValueError('Peer capacity reached')
            peer=str(ipaddress.IPv4Address(body['peer_ip']));kind=body['kind']
            if kind not in ('file','message','tunnel'):raise ValueError('Unknown peer operation')
            gid=secrets.token_hex(16);key=secrets.token_hex(32);ticket=None
            if kind!='message':
                request=dict(body['request'])
                if request.get('operation')!=('put' if kind=='file' else 'tunnel'):raise ValueError('Invalid peer operation scope')
                ticket=await self.binary.prepare(request,owner,peer)
            self.grants[gid]={'peer':peer,'key':key,'kind':kind,'expires':time.monotonic()+60,'owner':owner,'ticket':ticket}
            return {'ok':True,'grant_id':gid,'key':key,'kind':kind,'ticket':ticket,'expires_in':60}
        if op=='bridge_start':return await self.bridge_start(body,owner)
        if op=='bridge_stop':
            job=self.jobs.get(body['grant_id'])
            if job and job[0]==owner:
                job[1].cancel();await asyncio.gather(job[1],return_exceptions=True)
            return {'ok':True}
        if op=='bridge_status':
            job=self.jobs.get(body['grant_id'])
            return {'ok':True,'running':bool(job and job[0]==owner and not job[1].done())}
        if op=='send':return await self.send(body,owner)
        raise ValueError('Unsupported peer control')
    async def bridge_start(self,body,owner):
        """Forward an allowlisted local service to a host-authorized peer tunnel."""
        if len(self.jobs)>=4:raise ValueError('Peer bridge capacity reached')
        device=body['device'];host=str(ipaddress.ip_address(device['host']));port=int(device['port'])
        if host+':'+str(port) not in self.binary.devices:raise PermissionError('Local service not allowlisted')
        gid=body['grant']['grant_id']
        if gid in self.jobs:raise ValueError('Bridge already exists')
        writers=[]
        try:
            remote_r,remote_w=await open_authorized_tunnel(body['grant'],body['peer_ip'],body['peer_port'],body['local_ip']);writers.append(remote_w)
            local_r,local_w=await asyncio.wait_for(asyncio.open_connection(host,port),10);writers.append(local_w)
            for prefix in ('local_preface','peer_preface'):
                value=body.get(prefix,'')
                if not isinstance(value,str) or len(value)>8192:raise ValueError('Invalid service preface')
            local_w.write(body.get('local_preface','').encode());await local_w.drain()
            remote_w.write(body.get('peer_preface','').encode());await remote_w.drain()
            for reader,enabled in ((local_r,body.get('local_http')),(remote_r,body.get('peer_http'))):
                if enabled:
                    header=await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'),15)
                    if not header.split(b'\r\n',1)[0].split(b' ')[1:2]==[b'200']:raise ConnectionError('Service rejected peer bridge')
            async def copy(reader,writer):
                while True:
                    data=await asyncio.wait_for(reader.read(65536),30)
                    if not data:return
                    writer.write(data);await asyncio.wait_for(writer.drain(),5)
            async def run():
                tasks=[asyncio.create_task(copy(local_r,remote_w))]
                if body.get('duplex'):tasks.append(asyncio.create_task(copy(remote_r,local_w)))
                try:
                    done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                    for task in done:task.result()
                except Exception as exc:LOG.warning('peer_bridge_closed id=%s reason=%s',gid,type(exc).__name__)
                finally:
                    for task in tasks:task.cancel()
                    await asyncio.gather(*tasks,return_exceptions=True)
                    for writer in writers:await close_writer(writer)
                    self.jobs.pop(gid,None)
            self.jobs[gid]=(owner,asyncio.create_task(run()))
            LOG.info('peer_bridge_started id=%s duplex=%s',gid,bool(body.get('duplex')))
            return {'ok':True,'grant_id':gid,'route':'peer_direct'}
        except BaseException:
            for writer in writers:await close_writer(writer)
            raise
    async def handle(self,reader,writer):
        try:
            request=await line_read(reader);gid=request.get('grant_id');g=self.grants.get(gid)
            if not g or g['expires']<=time.monotonic() or writer.get_extra_info('peername')[0]!=g['peer']:raise PermissionError('Peer grant absent or expired')
            client=request.get('nonce','')
            if len(client)!=64 or any(c not in '0123456789abcdef' for c in client):raise PermissionError('Invalid peer nonce')
            expected=signature(g['key'],'client',gid,client)
            if not hmac.compare_digest(expected,str(request.get('proof',''))):raise PermissionError('Invalid peer proof')
            self.grants.pop(gid);self.active[writer]=g['owner'];self.active_ids[writer]=gid;LOG.info('peer_authenticated kind=%s peer=%s',g['kind'],g['peer']);server=secrets.token_hex(32)
            await line_write(writer,{'ok':True,'nonce':server,'proof':signature(g['key'],'server',gid,client,server)})
            if g['kind']=='message':
                raw=await asyncio.wait_for(reader.readuntil(b'\n'),10)
                if len(raw)>65536:raise ValueError('Peer message too large')
                data=json.loads(raw)['data'];mid=uuid.uuid4().hex
                if len(self.inbox)>=8:
                    await line_write(writer,{'ok':False,'error':'Peer message inbox full'});return
                self.inbox.append({'id':mid,'peer_ip':g['peer'],'data':data,'received_at_ms':int(time.time()*1000)})
                await line_write(writer,{'ok':True,'message_id':mid})
            else:
                prefix=await asyncio.wait_for(reader.readexactly(4),5)
                if prefix!=BINARY_MAGIC:raise PermissionError('Expected authorized binary stream')
                await self.binary.handle(reader,writer,prefix,expected_ticket=g['ticket']['ticket'])
        except Exception as exc:LOG.info("peer_rejected_or_closed type=%s",type(exc).__name__)
        finally:self.active.pop(writer,None);self.active_ids.pop(writer,None);await close_writer(writer)
    async def send(self,body,owner):
        if len(self.active)>=8:raise ValueError('Peer capacity reached')
        grant=body['grant'];host=str(ipaddress.IPv4Address(body['peer_ip']));local=str(ipaddress.IPv4Address(body['local_ip']))
        port=body['peer_port']
        if type(port) is not int or not 1<=port<=65535:raise ValueError('Invalid peer port')
        reader,writer=await asyncio.wait_for(asyncio.open_connection(host,port,local_addr=(local,0),limit=1024*1024),10)
        self.active[writer]=owner;self.active_ids[writer]=grant['grant_id']
        try:
            client=secrets.token_hex(32);gid=grant['grant_id'];key=grant['key']
            writer.write(MAGIC);await line_write(writer,{'grant_id':gid,'nonce':client,'proof':signature(key,'client',gid,client)})
            result=await line_read(reader);expected=signature(key,'server',gid,client,result.get('nonce',''))
            if not result.get('ok') or not hmac.compare_digest(expected,str(result.get('proof',''))):raise PermissionError('Peer identity proof failed')
            if grant['kind']=='message':
                raw=json.dumps({'data':body['data']},ensure_ascii=False,separators=(',',':')).encode()+b'\n'
                if len(raw)>65536:raise ValueError('Peer message too large')
                writer.write(raw);await writer.drain();return await line_read(reader)
            if grant['kind']!='file':raise ValueError('Use peer connection SDK for opaque tunnel')
            path=self.files._read_path(body['path']);info={'size':grant['ticket']['size'],'sha256':grant['ticket']['sha256']}
            if os.stat(path).st_size!=info['size']:raise ValueError('Source changed before peer transfer')
            await write_frame(writer,AUTH,data=grant['ticket']['ticket'].encode());kind,_,raw=await read_frame(reader)
            if kind!=ACK or json.loads(raw).get('stage')!='ready':raise ConnectionError('Peer binary not ready')
            return dict(await send_file(reader,writer,path,info),route='peer_direct')
        finally:self.active.pop(writer,None);self.active_ids.pop(writer,None);await close_writer(writer)


async def open_authorized_tunnel(grant,peer_ip,peer_port,local_ip):
    """Application/MCP SDK: direct raw duplex stream after host-scoped authorization.

    Caller closes the returned writer. The receiver also closes it on host revoke.
    The target local TCP service must already be allowlisted by the receiver.
    """
    if grant.get('kind')!='tunnel':raise ValueError('A tunnel-scoped grant is required')
    peer_ip=str(ipaddress.IPv4Address(peer_ip));local_ip=str(ipaddress.IPv4Address(local_ip))
    reader,writer=await asyncio.wait_for(asyncio.open_connection(peer_ip,peer_port,local_addr=(local_ip,0)),10)
    try:
        client=secrets.token_hex(32);gid=grant['grant_id'];key=grant['key']
        writer.write(MAGIC);await line_write(writer,{'grant_id':gid,'nonce':client,'proof':signature(key,'client',gid,client)})
        response=await line_read(reader)
        if not response.get('ok') or not hmac.compare_digest(signature(key,'server',gid,client,response.get('nonce','')),str(response.get('proof',''))):raise PermissionError('Peer identity proof failed')
        await write_frame(writer,AUTH,data=grant['ticket']['ticket'].encode('ascii'))
        kind,_,raw=await read_frame(reader)
        if kind!=ACK or json.loads(raw).get('stage')!='ready':raise ConnectionError('Authorized tunnel not ready')
        return reader,writer
    except BaseException:
        await close_writer(writer);raise
