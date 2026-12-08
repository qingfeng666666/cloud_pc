"""Generic bounded JSON-over-TCP request, with explicit target allowlist.

No UE, avatar, audio, pose, model or device-specific semantics.
Persistent/custom MCP transports use the existing generic binary TCP tunnel.
"""
import asyncio
import ipaddress
import json


async def request_local(body, allowed):
    host=str(ipaddress.ip_address(body.get('host','127.0.0.1')))
    port=body.get('port')
    if type(port) is not int or not 1<=port<=65535: raise ValueError('Invalid target port')
    if host+':'+str(port) not in allowed: raise PermissionError('Target not in local_services allowlist')
    timeout=body.get('timeout',15)
    if not isinstance(timeout,(int,float)) or not 0<timeout<=60: raise ValueError('Invalid timeout')
    payload=body.get('request')
    if not isinstance(payload,dict): raise ValueError('request must be a JSON object')
    raw=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()+b'\n'
    if len(raw)>1024*1024: raise ValueError('Request exceeds 1 MiB')
    writer=None
    try:
        reader,writer=await asyncio.wait_for(asyncio.open_connection(host,port),min(timeout,5))
        writer.write(raw);await asyncio.wait_for(writer.drain(),timeout)
        decoder=json.JSONDecoder();data=bytearray();deadline=asyncio.get_running_loop().time()+timeout
        while len(data)<=1024*1024:
            remaining=deadline-asyncio.get_running_loop().time()
            if remaining<=0: raise TimeoutError('Local service response timeout')
            chunk=await asyncio.wait_for(reader.read(65536),remaining)
            if not chunk: raise ConnectionError('Local service closed before complete JSON response')
            data.extend(chunk)
            if len(data)>1024*1024: raise ValueError('Response exceeds 1 MiB')
            try: value,_=decoder.raw_decode(data.decode('utf-8').lstrip())
            except (json.JSONDecodeError,UnicodeDecodeError): continue
            return {'ok':True,'response':value}
        raise ValueError('Response exceeds 1 MiB')
    finally:
        if writer:
            writer.close()
            try: await asyncio.wait_for(writer.wait_closed(),2)
            except (OSError,asyncio.TimeoutError): pass
