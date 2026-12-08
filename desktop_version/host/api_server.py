"""
主机本地 HTTP API — 让外部工具通过主机的从机连接操作远程文件/命令

只监听 127.0.0.1:19527，仅本机可访问。

端口:
  GET  /api/slaves                       列出已连接从机
  GET  /api/<slave_id>/list?path=/        列出目录
  GET  /api/<slave_id>/download?path=...  下载文件
  POST /api/<slave_id>/exec               执行命令 (body: {"cmd":"...","cwd":"..."})
  POST /api/<slave_id>/upload             上传文件 (multipart)
  POST /api/<slave_id>/delete?path=...    删除文件
  POST /api/<slave_id>/mkdir?path=...     新建目录
  POST /api/<slave_id>/local_request      通用白名单 JSON/TCP 转发
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from http import HTTPStatus
from urllib.parse import urlparse, parse_qs
from host.relay import RelayRouter
from common.rpc import RPC_CAPABILITY
from common.release import __version__
from common.shell_command import shell_payload, shell_program_name
from common.protocol import REQUEST_ID_CAPABILITY,TYPE_ERROR,TYPE_TASK_QUERY,TYPE_TASK_QUERY_RESULT,TYPE_TASK_KILL,TYPE_TASK_KILL_RESULT,TYPE_LOCAL_REQUEST,TYPE_LOCAL_RESULT,TASK_QUERY_CAPABILITY
from common.task_records import TaskRecords
import hashlib
from cloud_pc.host_program.adapter_client import CodexAdapterClient
from cloud_pc.host_program.android_current import AndroidCurrentChannel

logger = logging.getLogger("host.api")

API_PORT = 19527


class HostAPI:
    """本地 HTTP 服务器，代理请求到从机"""

    def __init__(self, relay_grants=(), adapter=None, management_bind=None,
                 management_port=19526, management_interval=5, management_state=None, llm_config=None,
                 config_store=None):
        self._clients: dict[str, "SlaveClient"] = {}
        from cloud_pc.host_program.activity import ActivityFeed
        self.activity = ActivityFeed()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._request_locks: dict[tuple[str, int], asyncio.Lock] = {}
        from cloud_pc.host_program.hotspot_peer import HotspotPeers
        self.hotspot_peers=HotspotPeers(self)
        self.relay = RelayRouter(self._clients, relay_grants)
        self._relay_unsubscribe = {}
        self._current_clients = []
        self._current_tasks = []
        self._management_channels = []
        self.adapter = adapter if adapter is not None else CodexAdapterClient()
        self._llm = None
        self.llm_config = llm_config
        self.config_store = config_store
        self._slave_settings_lock = asyncio.Lock()
        self._active_device_id = None
        self._active_device_connection = None
        self._job_unsubscribe={}
        self.jobs=TaskRecords(str(config_store.path.parent/'.state/task_jobs.sqlite3') if config_store else ':memory:')
        from cloud_pc.host_program.routed_capture import RoutedCapture
        self.routed_capture = RoutedCapture(self, config_store.load().get('routed_devices', []) if config_store else [])
        from cloud_pc.host_program.management_session import ManagementSessions
        self.management = ManagementSessions(self, management_interval, management_state)
        self.management_bind, self.management_port = management_bind, management_port

    def slave_list(self):
        return {"ok": True, "slaves": [{"id": c.slave_id, "name": c.slave_name or getattr(c,"config_name",""),
            "configured_name":getattr(c,"config_name",""), "ips":getattr(c,"candidates",[]),
            "via":getattr(c,"_selected_candidate",{}).get("via"),
            "host": c.host_ip, "port": c.port, "address": c.address,
            "connected": c.is_connected,
            'host_policy':getattr(c,'host_policy','unknown'),
            'directory_access':getattr(c,'directory_access',None) if c.is_connected else None,
            "active": self._active_device_id==c.slave_id and c.is_connected and getattr(c,'_writer',None) is self._active_device_connection,
            "capabilities": sorted(c.capabilities),
            "capture_supported": False} for c in self._clients.values()] +
            [dict(d,directory_access=None) for d in self.routed_capture.listing()]}

    async def slave_settings(self, body, source="127.0.0.1"):
        import ipaddress
        action = body.get("action", "list")
        if action == "list": return self.slave_list()
        if action == 'connect':
            sid = body.get('slave_id')
            if not isinstance(sid, str): return {'ok': False, 'error': '无效的从机 id'}
            if sid in self.routed_capture.devices:
                result = await self.routed_capture.connect(sid)
            elif sid in self._clients:
                result = await self._clients[sid].manual_connect()
            else:
                return {'ok': False, 'error': '设备不在主机列表中，请刷新列表'}
            self.activity.record(source, '手动连接从机 ' + str(sid),
                                 '已提交' if result.get('ok') else '失败')
            return {**self.slave_list(), 'ok': result.get('ok', False),
                    'connection': result, 'error': result.get('error', '')}
        if action == 'active':
            sid=body.get('slave_id');enabled=body.get('enabled')
            if sid not in self.routed_capture.devices and sid not in self._clients:return {'ok':False,'error':'设备不在主机列表中'}
            if not isinstance(enabled,bool):raise ValueError('enabled 必须是布尔值')
            async with self._slave_settings_lock:
                if enabled and sid in self._clients and not self._clients[sid].is_connected:
                    return {'ok':False,'error':'设备离线，请先连接'}
                if enabled:
                    for other,d in self.routed_capture.devices.items():
                        if other!=sid and d['active']:
                            stopped=await self.routed_capture.route(other,'active',{'enabled':False})
                            if not stopped.get('ok'):return stopped
                    if sid in self.routed_capture.devices and not self.routed_capture.devices[sid]['connected']:
                        connected=await self.routed_capture.connect(sid)
                        if not connected.get('connected'):return connected
                if sid in self.routed_capture.devices:
                    result=await self.routed_capture.route(sid,'active',{'enabled':enabled})
                    if not result.get('ok'):return result
                elif enabled:
                    client=self._clients[sid]
                    if not client.is_connected:return {'ok':False,'error':'设备离线，请先连接'}
                    self._active_device_id=sid;self._active_device_connection=getattr(client,'_writer',None)
                    self.activity.record(client.host_ip,'设置活动设备','完成（自动音频采集尚未接入）')
                if (sid in self.routed_capture.devices and enabled) or (not enabled and self._active_device_id==sid):
                    self._active_device_id=None;self._active_device_connection=None
            return self.slave_list()
        if action not in {"add", "remove"}: raise ValueError("不支持的从机设置操作")
        if self.config_store is None: raise ValueError("主机未配置持久化入口")
        routed=[sid for sid,d in self.routed_capture.devices.items() if
                (body.get('slave_id')==sid or (body.get('host')==d['config']['host'] and body.get('port')==9531))]
        if action=='remove' and routed:
            async with self._slave_settings_lock:
                for sid in routed:
                    await self.routed_capture.remove(sid)
                settings=self.config_store.load()
                self.config_store.update({'routed_devices':[d for d in settings.get('routed_devices',[]) if d['id'] not in routed]})
                self.activity.record(source,'移除中转从机','已保存主机配置')
            return self.slave_list()
        host = str(ipaddress.ip_address(str(body.get("host", "")).strip()))
        if ":" in host: raise ValueError("目前从机配置只支持 IPv4")
        port = body.get("port", 9527)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("端口应为1至65535")
        address = f"{host}:{port}"
        async with self._slave_settings_lock:
            targets = [c for c in self._clients.values() if (body.get("slave_id")==c.slave_id if body.get("slave_id") else (c.matches_address(address) if hasattr(c,"matches_address") else c.host_ip==host and c.port==port))]
            if len(targets)>1:raise ValueError("IP对应多个从机，请指定slave_id")
            if action == "remove" and self.management.owner and self.management.client() in targets:
                raise ValueError("不能移除当前管理界面所在从机，请先从其他设备接管管理")
            settings = self.config_store.load()
            def matches(value):
                if isinstance(value,dict):
                    return any(value==getattr(c,'config_entry',None) for c in targets)
                h, sep, p = value.rpartition(":")
                return (h if sep else value) == host and (int(p) if sep else 9527) == port
            addresses = list(settings.get("slaves", []))
            if action == "add":
                if not targets and not any(matches(a) for a in addresses): addresses.append(address)
                self.config_store.update({"slaves": addresses})
                if not targets:
                    from host.connection import SlaveClient
                    client = SlaveClient(host,port,auth_key=settings.get('auth_keys',{}).get(address,''),
                        allow_legacy=address in settings.get('legacy_slaves',[]))
                    client.set_loop(asyncio.get_running_loop())
                    self.register_client(client)
                    channel = AndroidCurrentChannel(self, client, self.adapter)
                    self._management_channels.append(channel)
                    self._current_tasks.append(asyncio.create_task(channel.run()))
                    await client.manual_connect()
                else:
                    await targets[0].manual_connect()
            else:
                self.config_store.update({"slaves": [a for a in addresses if not matches(a)],
                    "current_slaves": [a for a in settings.get("current_slaves", []) if not matches(a)]})
                for client in targets:
                    if self._active_device_id==client.slave_id:self._active_device_id=None;self._active_device_connection=None
                    await client.stop()
                    task = getattr(client, "_run_task", None)
                    if task and not task.done(): task.cancel()
                    for index in range(len(self._management_channels) - 1, -1, -1):
                        if self._management_channels[index].client is client:
                            self._current_tasks.pop(index).cancel()
                            self._management_channels.pop(index)
                    if client in self._current_clients: self._current_clients.remove(client)
                    self.unregister_client(client.slave_id)
            self.activity.record(source, ("添加从机 " if action == "add" else "移除从机 ") + address, "已保存主机配置")
        return self.slave_list()

    async def management_screenshot(self,body):
        matches=[(sid,d) for sid,d in self.routed_capture.devices.items()
                 if d['config']['host']==body.get('slave_host') and int(body.get('slave_port',9527))==9531]
        if len(matches)==1:
            result=await self.routed_capture.route(matches[0][0],'snapshot',{})
            snapshot=result.get('snapshot')
            if not snapshot:return {'ok':False,'error':'无截图，请先在管理界面将该设备设为活动'}
            return {'ok':True,'image_base64':snapshot['data'].split(',',1)[1],
                    'captured_at_ms':snapshot['captured_at_ms']}
        targets=[c for c in self._clients.values() if c.host_ip==body.get('slave_host')
                 and c.port==int(body.get('slave_port',9527))]
        if len(targets)!=1:return {'ok':False,'error':'从机未配置或目标不唯一'}
        return await self.request(targets[0].slave_id,0x0301,{'width':640,'height':360,'quality':65},0x0381,timeout=15)

    @property
    def llm(self):
        if self._llm is None:
            from cloud_pc.host_program.llm_service import LLMService
            self._llm = LLMService(config_path=self.llm_config)
        return self._llm

    async def llm_request(self, operation, body, source="127.0.0.1"):
        label = "LLM " + str(body.get("provider", "全部")) + " " + operation
        record = self.activity.record(source, label, "进行中") if operation != "current" else None
        try:
            result = await asyncio.to_thread(self.llm.dispatch, operation, body)
        except Exception as exc:
            result = {"ok": False, "error": str(exc)[:200]}
        if record:
            self.activity.record(source, label, "完成" if result.get("ok") else "失败", record)
        return result

    def enable_android_current(self, client):
        if client not in self._current_clients:
            self._current_clients.append(client)

    async def close(self):
        if hasattr(self,'remote_controls'):await self.remote_controls.close()
        if hasattr(self,'_binary_transfers'):await self._binary_transfers.close()
        await self.routed_capture.close()
        await self.management.close()
        for task in self._current_tasks:
            task.cancel()
        await asyncio.gather(*self._current_tasks, return_exceptions=True)
        self._current_tasks.clear()
        await self.relay.close()
        if self._llm:
            self._llm.close()
            self._llm = None

    def register_client(self, client: "SlaveClient"):
        previous = self._relay_unsubscribe.pop(client.slave_id, None)
        if previous:
            previous()
        self._clients[client.slave_id] = client
        client.activity_callback = lambda action, state: self.activity.record(client.host_ip, action, state)
        self._relay_unsubscribe[client.slave_id] = self.relay.attach(client)
        for unsubscribe in self._job_unsubscribe.pop(client.slave_id,[]):unsubscribe()
        async def output(body):
            row=self.jobs.get(body.get('task_id',''))
            if row and row['target']==client.address:
                self.jobs.append(row['task_id'],body.get('stream'),body.get('text'))
        async def status(body):
            row=self.jobs.get(body.get('task_id',''))
            if row and row['target']==client.address:
                self.jobs.update(row['task_id'],state=body.get('status','unknown'),exit_code=body.get('exit_code'))
        async def failed(body):
            row=self.jobs.get(body.get('task_id',''))
            if row and row['target']==client.address:
                self.jobs.update(row['task_id'],state='rejected',error=body.get('message',body.get('error','Command rejected')))
        self._job_unsubscribe[client.slave_id]=[client.subscribe(0x0203,output),client.subscribe(0x0202,status),client.subscribe(TYPE_ERROR,failed)]

    def unregister_client(self, slave_id: str):
        for unsubscribe in self._job_unsubscribe.pop(slave_id,[]):unsubscribe()
        unsubscribe = self._relay_unsubscribe.pop(slave_id, None)
        if unsubscribe:
            unsubscribe()
        self._clients.pop(slave_id, None)

    def set_loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    async def request(self, slave_id: str, msg_type: int,
                      payload: dict, expect_type: int,
                      timeout: float = 30.0) -> dict:
        """发送请求到从机，拦截指定响应类型

        msg_type: 发送的消息类型
        expect_type: 期望接收的响应类型
        """
        client = self._clients.get(slave_id)
        if client is None:
            return {"error": f"Slave not found: {slave_id}"}
        if not client.is_connected:
            return {"error": "Slave not connected"}

        correlated = REQUEST_ID_CAPABILITY in getattr(client, 'capabilities', ())
        request_id = uuid.uuid4().hex
        payload = dict(payload)
        if correlated: payload['_request_id'] = request_id
        # Legacy errors are untyped: serialize all legacy requests, and fence
        # the connection on timeout before another request can use it.
        lock = asyncio.Lock() if correlated else self._request_locks.setdefault((slave_id, 0), asyncio.Lock())
        async with lock:
            if not client.is_connected: return {'error':'Slave not connected'}
            fut = asyncio.get_running_loop().create_future()

            async def receive(p):
                if (not correlated or p.get('_request_id') == request_id) and not fut.done():
                    fut.set_result(p)

            unsubscribe = client.subscribe(expect_type, receive)
            async def receive_error(p):
                if not correlated and (p.get('task_id') and p.get('task_id')!=payload.get('task_id')):return
                if not correlated and p.get('path') is not None and p.get('path')!=payload.get('path'):return
                if not correlated or p.get('_request_id') == request_id:
                    await receive(dict(p, error=p.get('error') or p.get('message') or 'Slave rejected request'))
            remove_error = client.subscribe(TYPE_ERROR, receive_error)
            async def disconnected():
                if not fut.done(): fut.set_result({'error':'Slave disconnected'})
            remove_disconnect = client.subscribe_disconnect(disconnected) if hasattr(client,'subscribe_disconnect') else lambda:None
            action = {0x0101: "列出目录", 0x0102: "下载文件", 0x0104: "查询文件",
                      0x0105: "删除文件", 0x0107: "创建目录", 0x0108: "更新文件",
                      0x0301: "获取屏幕截图", TYPE_LOCAL_REQUEST: "转发本地服务请求"}.get(msg_type)
            operation_id = self.activity.record(client.host_ip, action, "进行中") if action else None
            try:
                await client.send(msg_type, payload)
                result = await asyncio.wait_for(fut, timeout=timeout)
                if operation_id:
                    self.activity.record(client.host_ip, action, "失败" if result.get("error") or result.get("ok") is False else "完成", operation_id)
                return result
            except asyncio.TimeoutError:
                if not correlated: await client.disconnect()
                if operation_id: self.activity.record(client.host_ip, action, "超时", operation_id)
                return {"error": "Request timeout"}
            except BaseException:
                if operation_id: self.activity.record(client.host_ip, action, "中断", operation_id)
                raise
            finally:
                unsubscribe()
                remove_error()
                remove_disconnect()

    # ── HTTP 服务器 ───────────────────────────────────

    async def start(self):
        server = await asyncio.start_server(
            self._handle_http, "127.0.0.1", API_PORT
        )
        logger.info(f"API server on http://127.0.0.1:{API_PORT}")
        self.routed_capture.start()
        # Merely starting the host must not start any LLM service. Selection
        # in the management UI triggers provider-specific readiness/list reads.
        await self.management.start(self.management_bind, self.management_port)
        self._management_channels = [AndroidCurrentChannel(self, client, self.adapter,
                                    legacy=client in self._current_clients) for client in self._clients.values()]
        self._current_tasks = [asyncio.create_task(channel.run()) for channel in self._management_channels]
        try:
            async with server:
                await server.serve_forever()
        finally:
            await self.close()

    async def _handle_http(self, reader, writer):
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30.0)
            request = raw.decode("ascii")
            lines = request.split("\r\n")
            if not lines:
                return

            method, path, _ = lines[0].split(" ", 2)
            headers = {}
            body_start = 0
            for i, line in enumerate(lines[1:], 1):
                if line == "":
                    body_start = i + 1
                    break
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            if "transfer-encoding" in headers:
                raise ValueError("Transfer-Encoding is unsupported")
            length = int(headers.get("content-length", "0"))
            if not 0 <= length <= 1024 * 1024:
                raise ValueError("Body too large")
            body = (await asyncio.wait_for(reader.readexactly(length), timeout=30.0)).decode("utf-8")

            parsed = urlparse(path)
            qs = parse_qs(parsed.query)

            # 路由
            path_parts = parsed.path.strip("/").split("/")

            session_route = parsed.path in {"/api/management/session/activate", "/api/management/session/release"}
            guarded = (parsed.path.startswith("/api/management/") or
                       parsed.path == "/api/cloud/screen/capture" or "x-management-session" in headers)
            denied = self.management.authorize(headers.get("x-management-session"), "host") if guarded and not session_route else None
            if headers.get("origin") and guarded:
                result = {"ok": False, "error": "Browser-origin management is not allowed"}
            elif session_route and method == "POST":
                data = json.loads(body)
                if not isinstance(data, dict): raise ValueError("JSON body must be an object")
                if parsed.path.endswith("activate"):
                    result = await self.management.activate(data.get("session_id"), "host")
                else:
                    result = self.management.release(data.get("session_id"), "host")
            elif denied:
                result = denied
            elif parsed.path == "/api/management/slaves" and method == "POST":
                data = json.loads(body)
                if not isinstance(data, dict): raise ValueError("JSON body must be an object")
                result = await self.slave_settings(data)
            elif parsed.path == "/api/management/room-ui" and method == "POST":
                from cloud_pc.host_program.room_ui import request as room_ui_request
                data = json.loads(body)
                if not isinstance(data, dict): raise ValueError("JSON body must be an object")
                result = await asyncio.to_thread(room_ui_request, data)
                result = self.management.authorize(headers.get("x-management-session"), "host") or result
            elif parsed.path == "/api/management/assistant-ui" and method == "POST":
                from cloud_pc.host_program.assistant_ui import request as assistant_ui_request
                data = json.loads(body)
                if not isinstance(data, dict): raise ValueError("JSON body must be an object")
                result = await asyncio.to_thread(assistant_ui_request, data)
                result = self.management.authorize(headers.get("x-management-session"), "host") or result
            elif parsed.path == "/api/management/remote" and method == "POST":
                from cloud_pc.host_program.remote_control import RemoteControls
                if not hasattr(self,'remote_controls'):self.remote_controls=RemoteControls(self)
                result=await self.remote_controls.request(json.loads(body),'host:'+self.management.owner['session_id'])
            elif parsed.path.startswith("/api/management/llm/") and method == "POST":
                data = json.loads(body)
                if not isinstance(data, dict): raise ValueError("JSON body must be an object")
                result = await self.llm_request(parsed.path.rsplit("/", 1)[1], data)
            elif parsed.path == "/api/management/current" and method == "GET":
                result = await asyncio.to_thread(self.adapter.snapshot)
            elif parsed.path in {"/api/management/current/send", "/api/management/current/stop"} and method == "POST":
                if headers.get("origin"):
                    result = {"ok": False, "error": "Browser-origin input is not allowed"}
                else:
                    data = json.loads(body)
                    if not isinstance(data, dict):
                        raise ValueError("JSON body must be an object")
                    label = "转发Codex " + parsed.path.rsplit("/", 1)[1].upper()
                    activity_id = self.activity.record("127.0.0.1", label, "进行中")
                    try:
                        result = await asyncio.to_thread(self.adapter.action, parsed.path.rsplit("/", 1)[1], data)
                        self.activity.record("127.0.0.1", label, "完成" if result.get("ok") else "失败", activity_id)
                    except BaseException:
                        self.activity.record("127.0.0.1", label, "中断", activity_id)
                        raise
            elif parsed.path == "/api/cloud/screen/capture" and method == "POST":
                data = json.loads(body)
                if not isinstance(data, dict):
                    raise ValueError("JSON body must be an object")
                if data.get("target") == "host":
                    from cloud_pc.host_program.screen_capture import capture_host_screen
                    result = await asyncio.to_thread(capture_host_screen)
                else:
                    result = await self.management_screenshot(data)
            elif parsed.path == "/api/management/activity" and method == "GET":
                result = self.activity.snapshot(self._clients.values())
            elif parsed.path == "/api/peer" and method == "POST":
                result=await self.hotspot_peers.execute(json.loads(body))
            elif parsed.path == "/health":
                result = {"ok": True, "service": "cloud-pc-host",
                          "app_version": __version__,
                          "management_session": self.management.status(),
                          "current_protocol": "ui-request-v1",
                          "llm_protocol": "session-api-v1",
                          "current_slaves": [client.address for client in self._current_clients]}
                result["management_channels"] = [{"address": channel.client.address,
                    "state": channel.client.state, "task_done": task.done(), **channel.stats}
                    for channel, task in zip(self._management_channels, self._current_tasks)]
            elif path_parts[0] == "api":
                if len(path_parts) == 1 or path_parts[1] == "slaves":
                    result = self.slave_list()
                elif len(path_parts) >= 2:
                    slave_id = path_parts[1]
                    action = path_parts[2] if len(path_parts) > 2 else ""
                    if action in {"connect", "binary", "file_mutate"} and headers.get("origin"):
                        raise ValueError("Browser-origin connection control is not allowed")
                    result = await self._route(method, slave_id, action, qs, body)
                else:
                    result = {"error": "Bad path"}
            else:
                result = {"error": "Not found", "path": parsed.path}

            resp = json.dumps(result, ensure_ascii=False, indent=2)
            writer.write(
                f"HTTP/1.1 200 OK\r\nContent-Type: application/json; charset=utf-8\r\n"
                f"Content-Length: {len(resp.encode('utf-8'))}\r\n"
                f"Cache-Control: no-store\r\nConnection: close\r\n\r\n{resp}".encode("utf-8")
            )
            await writer.drain()
        except Exception as e:
            logger.debug(f"HTTP error: {e}")
            error_body = json.dumps({"ok": False, "error": str(e)[:200]}, ensure_ascii=False).encode("utf-8")
            writer.write((f"HTTP/1.1 400 Bad Request\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {len(error_body)}\r\nConnection: close\r\n\r\n").encode() + error_body)
            await writer.drain()
        finally:
            writer.close()

    async def _route(self, method: str, slave_id: str, action: str,
                     qs: dict, body: str) -> dict:
        """路由 API 请求"""
        path_val = qs.get("path", [""])[0]
        if slave_id in self.routed_capture.devices:
            if action=='active':return {'ok':False,'error':'活动设备只能通过已授权的管理界面设置'}
            if action in {'connect','active','reply','rpc'} and method!='POST':return {'ok':False,'error':'POST required'}
            if action in {'state','snapshot','voice_wait'} and method!='GET':return {'ok':False,'error':'GET required'}
            data=json.loads(body) if isinstance(body,str) and body else body or {}
            if not isinstance(data,dict):raise ValueError('JSON must be an object')
            return await self.routed_capture.route(slave_id,action,data)

        if action == "connect":
            if method != "POST":
                return {"ok": False, "error": "POST required"}
            client = self._clients.get(slave_id)
            if client is None:
                return {"ok": False, "error": "Slave not configured"}
            return {"id": slave_id, "address": client.address, **await client.manual_connect()}

        if action == "list":
            if method != "GET":
                return {"error": "GET required"}
            client = self._clients.get(slave_id)
            if client and RPC_CAPABILITY in client.capabilities:
                result = await client.rpc("file.list", {"path": path_val or "/"})
                return result.get("result", result)
            return await self.request(
                slave_id, 0x0101, {"path": path_val}, expect_type=0x0181
            )

        elif action == "management_diag":
            if method != "GET":
                return {"error": "GET required"}
            return await self.request(slave_id, 0x0605, {"local_management_probe": True}, 0x0685, timeout=8)

        elif action == "rpc":
            if method != "POST":
                return {"error": "POST required"}
            client = self._clients.get(slave_id)
            if client is None:
                return {"error": "Slave not found"}
            try:
                data = json.loads(body)
                if not isinstance(data, dict):
                    raise ValueError("Body must be an object")
                return await client.rpc(data.get("operation"), data.get("payload", {}))
            except (ValueError, RuntimeError, ConnectionError, asyncio.TimeoutError) as exc:
                return {"ok": False, "error": str(exc) or "Request timeout"}

        elif action == "snapshot":
            if method!='GET':return {'ok':False,'error':'GET required'}
            client=self._clients.get(slave_id)
            if not client:return {'ok':False,'error':'Slave not configured'}
            return await self.management_screenshot({'slave_host':client.host_ip,'slave_port':client.port})

        elif action == "download":
            if method != "GET":
                return {"error": "GET required"}
            return await self._download_file(slave_id, path_val)

        elif action == "file_mutate":
            # Compatibility with small-file Android clients using CLDC 0x0108.
            # Path confinement and atomic writes remain enforced by the slave.
            if method != 'POST':return {'ok':False,'error':'POST required'}
            data=json.loads(body)
            if not isinstance(data,dict) or data.get('operation')!='write_chunk':
                return {'ok':False,'error':'Only write_chunk is supported here'}
            if data.get('chunk')!=0 or data.get('total')!=1:
                return {'ok':False,'error':'Only single-chunk small files are supported'}
            import base64
            content=base64.b64decode(data.get('data',''),validate=True)
            if len(content)>1024*1024:return {'ok':False,'error':'File exceeds 1 MiB'}
            if not data.get('path'):return {'ok':False,'error':'Path required'}
            return await self.request(slave_id,0x0108,data,expect_type=0x0187,timeout=30)

        elif action == "peer":
            if method!='POST':return {'ok':False,'error':'POST required'}
            data=json.loads(body)
            client=self._clients.get(slave_id)
            if not client or not client.is_connected:return {'ok':False,'error':'Slave offline'}
            if 'hotspot_peer_v1' not in client.capabilities:return {'ok':False,'error':'Slave requires hotspot peer update'}
            if data.get('operation') not in ('network','inbox','revoke'):return {'ok':False,'error':'Use /api/peer for verified pair authorization'}
            return await self.hotspot_peers.command(client,data)

        elif action == "binary":
            from cloud_pc.host_program.binary_transfer import BinaryTransfers
            if not hasattr(self,'_binary_transfers'):self._binary_transfers=BinaryTransfers(self._clients,peer=getattr(self,"hotspot_peers",None))
            if method!='POST':return {'ok':False,'error':'POST required'}
            data=json.loads(body)
            if data.get('operation')=='status':return self._binary_transfers.status(data.get('transfer_id'))
            if data.get('operation')=='cancel':return self._binary_transfers.cancel(data.get('transfer_id'))
            return self._binary_transfers.start(slave_id,data)

        elif action == "exec":
            if method != "POST":
                return {"error": "POST required"}
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                return {"error": "Invalid JSON body"}
            cmd = data.get("cmd", "")
            cwd = data.get("cwd", "")
            client = self._clients.get(slave_id)
            if client is None: return {"ok": False, "error": "Slave not configured"}
            try:
                executable = shell_program_name(cmd)[:60]
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            label = "执行命令 " + executable
            operation_id = self.activity.record(client.host_ip, label, "进行中")
            try:
                result = await self._exec_command(slave_id, cmd, cwd, data.get('task_id'),
                    data.get('timeout_ms',60000), data.get('run_in_background',False))
                state = "已提交" if result.get('state')=='submitted' else "超时" if result.get("error") == "Task timeout" else "失败" if result.get("error") or result.get("exit_code") not in (None, 0) else "完成"
                self.activity.record(client.host_ip, label, state, operation_id)
                return result
            except BaseException:
                self.activity.record(client.host_ip, label, "中断", operation_id)
                raise

        elif action == 'job_list':
            if method!='GET':return {'error':'GET required'}
            client=self._clients.get(slave_id)
            if not client:return {'error':'Slave not found'}
            return {'ok':True,'source':'host_last_known','jobs':[
                {k:r.get(k) for k in ('task_id','state','created_at','updated_at','exit_code')}
                for r in self.jobs.list() if r.get('target')==client.address]}

        elif action == 'task_status':
            if method!='GET':return {'error':'GET required'}
            return await self._task_status(slave_id,qs.get('task_id',[''])[0])

        elif action == 'task_cancel':
            if method!='POST':return {'error':'POST required'}
            data=json.loads(body)
            task_id=data.get('task_id','')
            row=self.jobs.get(task_id);client=self._clients.get(slave_id)
            if not row or not client or row['target']!=client.address:return {'error':'Task not found for this slave'}
            if TASK_QUERY_CAPABILITY not in client.capabilities:return {'error':'Slave upgrade required for confirmed task cancellation'}
            return await self.request(slave_id,TYPE_TASK_KILL,{'task_id':task_id},TYPE_TASK_KILL_RESULT,15)

        elif action == "delete":
            if method != "POST":
                return {"error": "POST required"}
            return await self.request(
                slave_id, 0x0105, {"path": path_val}, expect_type=0x0186
            )

        elif action == "mkdir":
            if method != "POST":
                return {"error": "POST required"}
            return await self.request(
                slave_id, 0x0107, {"path": path_val}, expect_type=0x0186
            )

        elif action == "local_request":
            if method != "POST":
                return {"error": "POST required"}
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                return {"error": "Invalid JSON body"}
            if not isinstance(data, dict) or not isinstance(data.get('request'), dict):
                return {"error": "request must be a JSON object"}
            return await self.request(
                slave_id, TYPE_LOCAL_REQUEST, data,
                expect_type=TYPE_LOCAL_RESULT,
                timeout=min(60.0, max(1.0, float(data.get('timeout',30)))) + 5,
            )

        else:
            return {"error": f"Unknown action: {action}"}

    async def _task_status(self,slave_id,task_id):
        client=self._clients.get(slave_id);row=self.jobs.get(task_id)
        if not row or not client or row['target']!=client.address:return {'error':'Task not found for this slave'}
        if client.is_connected and TASK_QUERY_CAPABILITY in client.capabilities:
            result=await self.request(slave_id,TYPE_TASK_QUERY,{'task_id':task_id},TYPE_TASK_QUERY_RESULT,10)
            if result.get('ok'):
                return dict(result,source='slave')
        return dict(self.jobs.snapshot(task_id),source='host_last_known')

    async def _exec_command(self, slave_id: str, cmd: str, cwd: str, task_id=None,
                            timeout_ms=60000,run_in_background=False) -> dict:
        """执行命令并收集全部输出"""
        if type(timeout_ms) is not int or not 1<=timeout_ms<=60000 or type(run_in_background) is not bool:
            return {'ok':False,'error':'timeout_ms must be 1..60000 and run_in_background boolean'}
        # The slave chooses its interpreter; the host forwards text verbatim.
        try:
            command = shell_payload(cmd)
        except ValueError as exc:
            return {"ok": False, "error": str(exc), "code": "INVALID_COMMAND"}
        import re
        task_id = task_id or uuid.uuid4().hex
        if not isinstance(task_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,80}',task_id):return {'error':'Invalid task_id'}

        # 注册临时回调收集输出
        outputs = []
        done = asyncio.Event()
        exit_code = None

        client = self._clients.get(slave_id)
        if client is None:
            return {"error": "Slave not found"}
        if not client.is_connected:return {'error':'Slave not connected'}
        fingerprint=hashlib.sha256(json.dumps([cmd,cwd],ensure_ascii=False).encode()).hexdigest()
        try:
            if not self.jobs.begin(task_id,fingerprint,client.address):return await self._task_status(slave_id,task_id)
        except ValueError as exc:return {'error':str(exc),'task_id':task_id}

        async def receive_output(payload):
            if payload.get("task_id") == task_id:
                outputs.append(payload)
                # Keep the HTTP response bounded too; durable listeners retain
                # a separately bounded tail after this request has returned.
                while sum(len(o.get('text','')) for o in outputs)>262144:outputs.pop(0)

        async def receive_status(payload):
            nonlocal exit_code
            if payload.get("task_id") == task_id and payload.get("status") != "running":
                exit_code = payload.get("exit_code")
                self.jobs.update(task_id,state=payload.get('status','unknown'),exit_code=exit_code)
                done.set()

        failure={}
        async def receive_error(payload):
            if payload.get('task_id')==task_id:
                failure.update(error=payload.get('message') or payload.get('error') or 'Task rejected',code=payload.get('code'))
                done.set()
        async def disconnected():
            failure.update(error='Slave disconnected; query task status before resubmitting',may_still_be_running=True)
            done.set()

        remove_output = client.subscribe(0x0203, receive_output)
        remove_status = client.subscribe(0x0202, receive_status)
        remove_error = client.subscribe(TYPE_ERROR,receive_error)
        remove_disconnect = client.subscribe_disconnect(disconnected) if hasattr(client,'subscribe_disconnect') else lambda:None
        try:
            await client.send(0x0201, {
                "task_id": task_id,
                **command,
                "cwd": cwd,
            })
            await asyncio.wait_for(done.wait(), timeout=.05 if run_in_background else timeout_ms/1000)
        except asyncio.TimeoutError:
            if run_in_background or timeout_ms!=60000:
                return {'ok':True,'task_id':task_id,'job_id':task_id,'state':'submitted',
                    'may_still_be_running':True,'message':'Submission is not completion; query job_output'}
            return {"error": "Task timeout", "task_id": task_id,'may_still_be_running':True,'status_action':'task_status'}
        except (ConnectionError,OSError) as exc:
            self.jobs.update(task_id,state='unknown',error=str(exc),may_still_be_running=True)
            return {'error':str(exc),'task_id':task_id,'may_still_be_running':True}
        finally:
            remove_output()
            remove_status()
            remove_error()
            remove_disconnect()

        if failure:return dict(failure,task_id=task_id)

        return {
            "task_id": task_id,
            "exit_code": exit_code,
            "stdout": "".join(o["text"] for o in outputs if o["stream"] == "stdout"),
            "stderr": "".join(o["text"] for o in outputs if o["stream"] == "stderr"),
            'output_truncated':any(self.jobs.get(task_id)[s+'_total']>131072 for s in ('stdout','stderr')),
        }

    async def _download_file(self, slave_id: str, path: str) -> dict:
        client = self._clients.get(slave_id)
        if client is None:
            return {"error": "Slave not found"}
        filename = path.replace("\\", "/").rsplit("/", 1)[-1]
        filename = "".join(c for c in filename if c.isprintable())[:100]
        action = "调用 DOWNLOAD 读取文件 " + filename
        operation_id = self.activity.record(client.host_ip, action, "进行中")
        try:
            result = await self._download_file_impl(slave_id, path)
            state = "超时" if result.get("error") == "Download timeout" else "失败" if result.get("error") else "完成"
            self.activity.record(client.host_ip, action, state, operation_id)
            return result
        except BaseException:
            self.activity.record(client.host_ip, action, "中断", operation_id)
            raise

    async def _download_file_impl(self, slave_id: str, path: str) -> dict:
        client = self._clients.get(slave_id)
        if client is None: return {'error':'Slave not found'}
        correlated = REQUEST_ID_CAPABILITY in getattr(client,'capabilities',())
        lock = asyncio.Lock() if correlated else self._request_locks.setdefault((slave_id,0),asyncio.Lock())
        async with lock:
            return await self._receive_download(client,path,correlated)

    async def _receive_download(self,client,path,correlated):
        import base64
        if not client.is_connected:return {'error':'Slave not connected'}
        rid=uuid.uuid4().hex;chunks={};expected=None;received=0
        future=asyncio.get_running_loop().create_future()
        def matches(p):
            return p.get('_request_id')==rid if correlated else p.get('path')==path
        def fail(message):
            if not future.done():future.set_result({'error':message,'path':path})
        async def chunk(p):
            nonlocal expected,received
            if not matches(p) or future.done():return
            try:
                index=p['chunk'];total=p['total'];size=p['size']
                if type(index)is not int or type(total)is not int or not 0<=index<total<=128:raise ValueError('Invalid chunk index/count')
                if index in chunks or (expected is not None and expected!=total):raise ValueError('Duplicate/inconsistent download chunks')
                raw=base64.b64decode(p['data'],validate=True)
                if type(size)is not int or len(raw)!=size or size>65536:raise ValueError('Invalid chunk size')
                received+=len(raw)
                if received>8*1024*1024:raise ValueError('JSON download exceeds 8 MiB; use binary transfer')
                expected=total;chunks[index]=raw
            except (KeyError,TypeError,ValueError) as exc:fail(str(exc))
        async def complete(p):
            if not matches(p) or future.done():return
            total=p.get('total_chunks');size=p.get('total_size')
            if type(total)is not int or type(size)is not int or total!=expected or len(chunks)!=total or size!=received:
                fail('Incomplete download: chunk count or total size mismatch');return
            data=b''.join(chunks[i] for i in range(total));sha=hashlib.sha256(data).hexdigest()
            if p.get('sha256') and p['sha256']!=sha:fail('Download SHA-256 mismatch');return
            result={'path':path,'size':len(data),'sha256':sha,'checksum_verified':bool(p.get('sha256'))}
            try:result['text']=data.decode('utf-8')
            except UnicodeDecodeError:result['base64']=base64.b64encode(data).decode('ascii')
            future.set_result(result)
        async def error(p):
            if not correlated and p.get('task_id'):return
            if matches(p) or not correlated:fail(p.get('message') or p.get('error') or 'Download rejected')
        async def disconnected():fail('Slave disconnected during download')
        removes=[client.subscribe(0x0182,chunk),client.subscribe(0x0183,complete),client.subscribe(TYPE_ERROR,error)]
        if hasattr(client,'subscribe_disconnect'):removes.append(client.subscribe_disconnect(disconnected))
        try:
            request={'path':path}
            if correlated:request['_request_id']=rid
            await client.send(0x0102,request)
            result=await asyncio.wait_for(future,30)
            if result.get('error') and not correlated:await client.disconnect()
            return result
        except asyncio.TimeoutError:
            if not correlated:await client.disconnect()
            return {'error':'Download timeout','path':path}
        finally:
            for remove in removes:remove()
