"""One active management UI and host-owned recovery of its slave connection."""
import asyncio
import ipaddress
import json
import logging
import re
import struct
import time
from collections import deque
from pathlib import Path

LOG = logging.getLogger("cloud.host.management")
REGISTER, REGISTER_RESULT = 0x0701, 0x0781
MANAGEMENT_RECONNECT_WINDOW = 5 * 60 * 60


class ManagementSessions:
    def __init__(self, api, interval=5, state_path=None):
        self.api = api
        if interval <= 0: raise ValueError("Management interval must be positive")
        self.interval = interval
        self.state_path = Path(state_path) if state_path else None
        self.owner = None
        self.retired = deque(maxlen=1024)
        self.server = None
        self.watch_task = None
        if self.state_path and self.state_path.exists():
            try:
                state = json.loads(self.state_path.read_text(encoding="utf-8"))
                owner = state.get("owner")
                if isinstance(owner,dict) and isinstance(owner.get("address"),str) and re.fullmatch(r"[a-f0-9]{32}",owner.get("session_id","")):
                    self.owner = owner
                self.retired.extend(state.get("retired",[])[:1024])
            except (OSError, ValueError, TypeError):
                LOG.exception("Cannot restore management session")

    def save(self):
        if self.state_path:
            self.state_path.parent.mkdir(parents=True,exist_ok=True)
            temporary = self.state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"owner":self.owner,"retired":list(self.retired)}),encoding="utf-8")
            temporary.chmod(0o600)
            temporary.replace(self.state_path)

    def client(self):
        if not self.owner or self.owner["address"] == "host": return None
        matches=[c for c in self.api._clients.values() if self.owner["address"] in (c.address,getattr(c,"management_address",c.address)) or (hasattr(c,"matches_address") and c.matches_address(self.owner["address"]))]
        return matches[0] if len(matches)==1 else None

    def reconnect_window_open(self):
        activated_at = self.owner.get("activated_at") if self.owner else None
        return type(activated_at) in (int, float) and 0 <= time.time() - activated_at < MANAGEMENT_RECONNECT_WINDOW

    def apply_policy(self):
        client = self.client()
        if client and getattr(client,'config_name','') and self.owner['address']!=client.management_address:
            self.owner['address']=client.management_address
            self.save()
        required = client if self.reconnect_window_open() else None
        for c in self.api._clients.values():
            c.set_management_required(c is required,self.interval)
        return required

    def authorize(self, session_id, address):
        if not self.owner or self.owner["session_id"]!=session_id or self.owner["address"]!=address:
            return {"ok":False,"code":"management_inactive","error":"本管理界面未激活或已被其他界面接替"}
        return None

    async def activate(self, session_id, address, route_hint=None):
        if not isinstance(session_id,str) or not re.fullmatch(r"[a-f0-9]{32}",session_id):
            return {"ok":False,"error":"Invalid management session"}
        if session_id in self.retired:
            return {"ok":False,"code":"management_inactive","error":"旧管理会话已失效，请手动重新激活"}
        if address != "host" and not any(address in (c.address,getattr(c,"management_address",c.address)) for c in self.api._clients.values()):
            return {"ok":False,"error":"管理从机尚未配置"}
        if self.owner and self.owner["session_id"]==session_id and self.owner["address"]!=address:
            return {"ok":False,"error":"管理会话不属于此设备"}
        changed = not self.owner or self.owner["session_id"]!=session_id
        if changed:
            previous = self.owner
            if previous: self.retired.append(previous["session_id"])
            self.owner = {"session_id":session_id,"address":address,"activated_at":time.time()}
            try: self.save()
            except OSError:
                self.owner = previous
                if previous: self.retired.pop()
                raise
            self.api.activity.record(address,"激活管理界面","已接替旧界面" if previous else "已激活")
        c = self.apply_policy()
        if c:
            hint_host=route_hint.get('host') if isinstance(route_hint,dict) else route_hint
            hint_port=route_hint.get('port') if isinstance(route_hint,dict) else None
            route_changed=bool(hint_host and (c.host_ip!=hint_host or (hint_port is not None and c.port!=hint_port)))
            if changed or route_changed:
                await c.reconnect_management(route_hint)
            elif c.state!="online":
                await c.manual_connect()
        # Old UI authorization is already revoked before any new connection work.
        controls=getattr(self.api,'remote_controls',None)
        if changed and controls and previous:
            for sid,record in list(controls.sessions.items()):
                if record['owner'].endswith(':'+previous['session_id']):
                    await controls.stop(sid)
        denied=self.authorize(session_id,self.owner['address'] if self.owner else address)
        if denied:return denied
        client = self.client()
        return {"ok":True,"active":True,
                "connection_ready":self.owner["address"]=="host" or bool(client and client.state=="online" and client.is_connected),
                "reconnect_interval":self.interval}

    def release(self, session_id, address):
        denied = self.authorize(session_id,address)
        if denied: return denied
        previous = self.owner
        self.retired.append(session_id);self.owner=None
        try: self.save()
        except OSError:
            self.owner=previous;self.retired.pop();raise
        self.apply_policy()
        self.api.activity.record(address,"关闭管理界面","取消持续重连")
        return {"ok":True,"active":False}

    def status(self):
        # Do not expose the session bearer token in health/activity diagnostics.
        return {"active":bool(self.owner),"address":self.owner["address"] if self.owner else None,
                "reconnect_interval":self.interval,
                "persistent_reconnect":self.reconnect_window_open() and self.client() is not None}

    async def watch(self):
        while True:
            try:
                c = self.apply_policy()
                if c and c.state!="online": await c.manual_connect()
            except Exception: LOG.exception("Management connection recovery")
            await asyncio.sleep(self.interval)

    async def start(self, bind=None, port=19526):
        self.apply_policy()
        if bind is not None:
            self.server=await asyncio.start_server(self.bootstrap,bind,port,limit=4096)
            LOG.info("Management CLDC registration listener %s:%s",bind,port)
        self.watch_task=asyncio.create_task(self.watch())

    async def close(self):
        if self.watch_task:
            self.watch_task.cancel()
            await asyncio.gather(self.watch_task,return_exceptions=True)
        if self.server:
            self.server.close();await self.server.wait_closed()

    async def bootstrap(self, reader, writer):
        try:
            peer = str(ipaddress.ip_address(writer.get_extra_info("peername")[0]))
            candidates = [c for c in self.api._clients.values() if c.host_ip==peer or (hasattr(c,'candidates') and any(r['host']==peer and not r.get('via') for r in c.candidates))]
            if not candidates: return  # Only already-configured slaves may register.
            h = await asyncio.wait_for(reader.readexactly(12),5)
            magic,version,kind,length=struct.unpack("!4sHHI",h)
            if magic!=b"CLDC" or version!=1 or kind!=REGISTER or not 0<length<=4096: return
            body=json.loads(await asyncio.wait_for(reader.readexactly(length),5))
            if not isinstance(body,dict): return
            targets=[c for c in candidates if any(r["host"]==peer and r["port"]==body.get("slave_port",9527) and not r.get("via") for r in getattr(c,"candidates",[{"host":c.host_ip,"port":c.port}]))]
            if len(targets)!=1: result={"ok":False,"error":"管理从机端口未配置或不唯一"}
            elif not self._registration_allowed(targets[0],body):
                result={'ok':False,'error':'从机注册认证失败；请核对配对配置'}
            elif body.get("operation")=="activate":
                result=await self.activate(body.get("session_id"),getattr(targets[0],"management_address",targets[0].address),route_hint={'host':peer,'port':body.get('slave_port',9527)})
            elif body.get("operation")=="release":
                result=self.release(body.get("session_id"),getattr(targets[0],"management_address",targets[0].address))
            else: result={"ok":False,"error":"注册端口不接受业务或转发请求"}
            if body.get('operation')=='activate' and result.get('ok') and not result.get('connection_ready'):
                client=targets[0]
                try:await asyncio.wait_for(client._connected_event.wait(),2)
                except asyncio.TimeoutError:pass
                denied=self.authorize(body.get('session_id'),client.management_address)
                if denied:result=denied
                elif client.state=='online' and client.is_connected:
                    result=dict(result,connection_ready=True)
                else:
                    result=dict(result,ok=False,code='host_connecting',error='主机正在回连本机从机，请稍候',connection_ready=False)
            data=json.dumps(result,ensure_ascii=False).encode()
            writer.write(struct.pack("!4sHHI",b"CLDC",1,REGISTER_RESULT,len(data))+data)
            await asyncio.wait_for(writer.drain(),5)
        except (OSError, ValueError, asyncio.TimeoutError, asyncio.IncompleteReadError):
            LOG.warning("Management registration rejected")
        finally:
            writer.close()
            try: await writer.wait_closed()
            except OSError: pass

    def _registration_allowed(self,client,body):
        # bootstrap already matched actual peer IP + configured slave port.
        # Registration selects a UI; the host still establishes the session.
        return True
