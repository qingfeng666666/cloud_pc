"""Generic host-owned TCP tunnel and request-correlated CLDC device client."""
import asyncio
import json
import uuid
from common.binary import open_data,close_writer,TUNNEL_CAPABILITY
from common.protocol import pack_message,unpack_header
from cloud_pc.host_program.binary_transfer import prepare

async def open_tunnel(client,host,port):
    if TUNNEL_CAPABILITY not in client.capabilities:raise ConnectionError('中转从机需要更新至支持 tcp_tunnel_v1 的版本')
    ticket=await prepare(client,{'operation':'tunnel','device':{'host':host,'port':port}})
    return await open_data(client.host_ip,client.port,ticket['ticket'],connector=getattr(client,'open_transport',None))

async def read_message(reader):
    header=await asyncio.wait_for(reader.readexactly(12),35)
    _,kind,length=unpack_header(header)
    if length>8_000_000:raise ValueError('Device frame exceeds 8 MB')
    body=json.loads(await asyncio.wait_for(reader.readexactly(length),35))
    if not isinstance(body,dict):raise ValueError('Device message must be an object')
    return kind,body

class DevicePeer:
    def __init__(self,reader,writer,on_event,on_disconnect):
        self.reader=reader;self.writer=writer;self.on_event=on_event;self.on_disconnect=on_disconnect
        self.pending={};self.lock=asyncio.Lock();self.tasks=[];self.closed=False
    async def handshake(self,body):
        await self.send(1,body)
        kind,result=await read_message(self.reader)
        if kind!=2:raise ConnectionError('Device handshake rejected')
        self.tasks=[asyncio.create_task(self.receive()),asyncio.create_task(self.heartbeat())]
        return result
    async def send(self,kind,body):
        if self.closed:raise ConnectionError('Device disconnected')
        data=pack_message(kind,body)
        if len(data)>65536+12:raise ValueError('Device command exceeds 64 KiB')
        async with self.lock:
            self.writer.write(data);await asyncio.wait_for(self.writer.drain(),10)
    async def request(self,kind,expected,body,timeout=10):
        if len(self.pending)>=16:raise RuntimeError('Too many device requests')
        rid=uuid.uuid4().hex;future=asyncio.get_running_loop().create_future()
        self.pending[rid]=(expected,future)
        try:
            await self.send(kind,dict(body,request_id=rid))
            return await asyncio.wait_for(future,timeout)
        finally:self.pending.pop(rid,None)
    async def receive(self):
        try:
            while not self.closed:
                kind,body=await read_message(self.reader)
                pending=self.pending.get(body.get('request_id'))
                if pending and kind==pending[0] and not pending[1].done():pending[1].set_result(body)
                self.on_event(kind,body)
        except Exception:
            await self.close()
    async def heartbeat(self):
        try:
            while not self.closed:
                await asyncio.sleep(10);await self.send(3,{})
        except (OSError,ConnectionError,asyncio.TimeoutError):await self.close()
    async def close(self):
        if self.closed:return
        self.closed=True
        for _,future in self.pending.values():
            if not future.done():future.set_exception(ConnectionError('Device disconnected; operation not replayed'))
        others=[t for t in self.tasks if t is not asyncio.current_task()]
        for task in others:task.cancel()
        if others:await asyncio.gather(*others,return_exceptions=True)
        await close_writer(self.writer);self.on_disconnect()
