"""Windows probe adapter; every request/video socket uses the slave CLDB tunnel."""
import json,asyncio
from cloud_pc.host_program.device_transport import open_tunnel
from common.binary import close_writer
class WindowsRemote:
    def __init__(self,client=None,port=19529):self.client=client;self.port=port
    async def http(self,path,body=None):
        r,w=await open_tunnel(self.client,'127.0.0.1',19529) if self.client else await asyncio.open_connection('127.0.0.1',self.port)
        raw=json.dumps(body).encode() if body is not None else b''
        w.write(((('POST' if body is not None else 'GET')+' '+path+' HTTP/1.1\r\nHost: localhost\r\nContent-Length: '+str(len(raw))+'\r\n\r\n').encode())+raw);await w.drain()
        header=await asyncio.wait_for(r.readuntil(b'\r\n\r\n'),15)
        if not header.startswith(b'HTTP/1.0 200') and not header.startswith(b'HTTP/1.1 200'):
            await close_writer(w);raise RuntimeError('Windows source rejected request')
        return r,w,header
    async def request(self,body):
        r,w,h=await self.http('/',body)
        try:
            n=next(int(s.split(b':',1)[1]) for s in h.split(b'\r\n') if s.lower().startswith(b'content-length:'))
            if n>1000000:raise ValueError('Source reply too large')
            data=json.loads(await asyncio.wait_for(r.readexactly(n),15))
            if not data.get('ok'):raise RuntimeError(data.get('error','Windows source failed'))
            return data
        finally:await close_writer(w)
