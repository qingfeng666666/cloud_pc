"""
主机连接管理 — TCP 连接从机、心跳检测、断线重连
支持同时连接多台从机
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid

from common.protocol import (
    MessageReader, pack_message,
    TYPE_HANDSHAKE_REQ, TYPE_HANDSHAKE_ACK,
    TYPE_HEARTBEAT, TYPE_DISCONNECT,
    TYPE_ERROR,
    TYPE_RPC_REQUEST, TYPE_RPC_RESULT,
)
from common.rpc import RPC_CAPABILITY, validate_request
from common.auth import CHALLENGE,PROOF,nonce,proof,check,valid_key
from host.config import (
    DEFAULT_SLAVE_PORT, HEARTBEAT_INTERVAL,
    HEARTBEAT_TIMEOUT, RECONNECT_MAX, RECONNECT_DELAYS,
)

logger = logging.getLogger("host")


class SlaveClient:
    """一条到从机的 TCP 连接"""

    def __init__(self, host_ip: str, port: int = DEFAULT_SLAVE_PORT,
                 slave_id: str = "",auth_key='',allow_legacy=False):
        self.host_ip = host_ip
        self.port = port
        self.slave_id = slave_id or str(uuid.uuid4())[:8]
        self.candidates=[{'host':host_ip,'port':port}]
        self.config_name='';self.config_entry=f'{host_ip}:{port}'
        self._selected_candidate=self.candidates[0]
        self._candidate_auth=None;self._candidate_legacy=None;self._resolve_via=lambda name:None
        self._connected_event=asyncio.Event()
        self._management_connect_lock=asyncio.Lock()
        self._preferred_route=None
        self.slave_name: str = ""  # 握手后得知

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._running = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._callbacks: dict[int, callable] = {}
        self._listeners: dict[int, list] = {}
        self.capabilities: set[str] = set()
        self.directory_access=None
        self._rpc_pending: dict[str, asyncio.Future] = {}
        self._reconnect_count = 0
        self._run_task: asyncio.Task | None = None
        self.activity_callback = lambda action, state: None
        self.management_required = False
        self.management_retry_interval = 5
        self._policy_changed = asyncio.Event()
        self.auth_key=auth_key;self.allow_legacy=allow_legacy
        self._disconnect_listeners=[]

        # ===== FIX: state machine =====
        self.state = "idle"  # idle / connecting / online / failed
        self._last_ack = time.time()
        self._connection_id = 'none'
        self._socket_label = '-'
        self._heartbeat_sequence = 0
        self._heartbeat_pending = {}

    @property
    def is_connected(self) -> bool:
        return self._writer is not None

    @property
    def address(self) -> str:
        return f"{self.host_ip}:{self.port}"

    # ── 回调注册 ──────────────────────────────────────

    def on_message(self, msg_type: int):
        def decorator(func):
            self._callbacks[msg_type] = func
            return func
        return decorator

    def set_loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    def subscribe(self, msg_type: int, callback):
        """Observe replies without replacing management-window callbacks."""
        listeners = self._listeners.setdefault(msg_type, [])
        listeners.append(callback)

        def unsubscribe():
            if callback in listeners:
                listeners.remove(callback)
            if not listeners:
                self._listeners.pop(msg_type, None)
        return unsubscribe

    def subscribe_disconnect(self,callback):
        self._disconnect_listeners.append(callback)
        return lambda:self._disconnect_listeners.remove(callback) if callback in self._disconnect_listeners else None

    async def _notify_disconnect(self):
        for callback in list(self._disconnect_listeners):
            try:await callback()
            except Exception:logger.exception('Disconnect observer failed')

    async def dispatch_message(self, msg_type: int, payload: dict):
        if msg_type == TYPE_RPC_RESULT:
            future = self._rpc_pending.get(payload.get("request_id"))
            if future is not None and not future.done():
                future.set_result(payload)
        callbacks = list(self._listeners.get(msg_type, ()))
        primary = self._callbacks.get(msg_type)
        if primary:
            callbacks.append(primary)
        for callback in callbacks:
            try:
                await callback(payload)
            except Exception:
                logger.exception("Callback error")

    async def rpc(self, operation: str, payload: dict, timeout: float = 15.0) -> dict:
        if not self.is_connected:
            raise ConnectionError("Slave not connected")
        if RPC_CAPABILITY not in self.capabilities:
            raise ValueError("Slave does not support correlated RPC")
        if len(self._rpc_pending) >= 16:
            raise RuntimeError("Too many RPC requests")
        request_id = uuid.uuid4().hex
        body = {"request_id": request_id, "operation": operation, "payload": payload}
        validate_request(body)
        future = asyncio.get_running_loop().create_future()
        self._rpc_pending[request_id] = future
        try:
            await self.send(TYPE_RPC_REQUEST, body)
            reply = await asyncio.wait_for(future, timeout)
            return {key: value for key, value in reply.items() if key != "request_id"}
        finally:
            self._rpc_pending.pop(request_id, None)

    def _fail_pending_rpc(self):
        self._connected_event.clear()
        self.capabilities.clear()
        self.directory_access=None
        for future in self._rpc_pending.values():
            if not future.done():
                future.set_exception(ConnectionError("Slave disconnected"))

    def schedule_send(self, msg_type: int, payload: dict | None = None):
        if self._loop is None:
            logger.warning(f"[{self.slave_id}] No loop set")
            return
        asyncio.run_coroutine_threadsafe(
            self.send(msg_type, payload), self._loop
        )

    async def send(self, msg_type: int, payload: dict | None = None):
        if self._writer is None:
            raise ConnectionError('Slave is disconnected; request was not submitted')
        self._writer.write(pack_message(msg_type, payload or {}))
        await self._writer.drain()

    # ── 连接 / 断开 ───────────────────────────────────

    @property
    def management_address(self):
        return 'device:'+self.config_name if self.config_name else self.address

    def matches_address(self,address):
        return address in (self.address,self.management_address) or any(
            address==f"{r['host']}:{r['port']}" for r in self.candidates)

    async def open_transport(self):
        route=self._selected_candidate
        if route.get('via'):
            parent=self._resolve_via(route['via'])
            if parent is None:raise ConnectionError('中转从机未配置')
            if not parent.is_connected or parent.state!='online':
                await asyncio.wait_for(parent._connected_event.wait(),5)
            if not parent.is_connected or parent.state!='online':raise ConnectionError('中转从机离线')
            from cloud_pc.host_program.device_transport import open_tunnel
            return await open_tunnel(parent,route['host'],route['port'])
        return await asyncio.open_connection(route['host'],route['port'])

    async def connect(self) -> bool:
        if self.state=='online' and self.is_connected:return True
        self._connected_event.clear()
        routes=list(self.candidates)
        if self._preferred_route in routes:
            routes.remove(self._preferred_route);routes.insert(0,self._preferred_route)
        for route in routes:
            self._selected_candidate=route;self.host_ip=route['host'];self.port=route['port']
            if self._candidate_auth is not None:self.auth_key=self._candidate_auth.get(self.address,'')
            if self._candidate_legacy is not None:self.allow_legacy=self.address in self._candidate_legacy
            logger.info('[%s] Trying candidate %s via=%s',self.slave_id,self.address,route.get('via','direct'))
            if await self._connect_one():return True
        return False

    async def _connect_one(self) -> bool:
        self._connection_id = uuid.uuid4().hex[:12]
        self._socket_label = '-'
        self._heartbeat_pending.clear()
        self._heartbeat_sequence = 0
        self.state = "connecting"
        self.activity_callback("连接从机", "连接中")
        logger.info(f"[{self.slave_id}] Connecting to {self.address} ...")

        connect_started = time.monotonic()
        try:
            self._reader, self._writer = await asyncio.wait_for(
                self.open_transport(),
                timeout=5.0,
            )
            local = self._writer.get_extra_info('sockname')
            self._socket_label = ':'.join(map(str, local[:2])) if local else '-'
        except Exception as e:
            logger.warning('[%s] Connection failed connection=%s peer=%s stage=tcp_connect elapsed_ms=%.3f error=%s:%s',
                           self.slave_id, self._connection_id, self.address,
                           (time.monotonic()-connect_started)*1000, type(e).__name__, str(e)[:240])
            self.state = "failed"
            self.activity_callback("连接从机", "失败")
            return False

        handshake_started = time.monotonic()
        try:
            client_nonce=nonce()
            self._writer.write(pack_message(TYPE_HANDSHAKE_REQ, {
                "host_name": "Host",
                "role": "host",
                "host_address": local[0] if local else "",
                "capabilities": ["management_push_v1"],
                'nonce':client_nonce,
            }))
            await self._writer.drain()

            msg_reader = MessageReader(self._reader)
            msg_type, payload = await asyncio.wait_for(
                msg_reader.read_one(), timeout=10.0
            )
            if msg_type==CHALLENGE:
                server_nonce=payload.get('nonce','')
                self._writer.write(pack_message(PROOF,{'proof':proof(self.auth_key,client_nonce,server_nonce,'client')}))
                await self._writer.drain()
                msg_type,payload=await asyncio.wait_for(msg_reader.read_one(),5)
                # Temporary compatibility with already-installed 1.0.2 slaves.
                # New slaves use only the source-IP policy; no peer-key check.
                if msg_type!=TYPE_HANDSHAKE_ACK:raise PermissionError('Old slave rejected host proof')

            if msg_type != TYPE_HANDSHAKE_ACK:
                raise ConnectionError("Bad handshake response")

            self.slave_name = payload.get("slave_name", self.host_ip)
            from common.directory_access import normalize
            self.directory_access=normalize(payload.get('directory_access'))
            self.host_policy=payload.get('host_policy','legacy')
            capabilities = payload.get("capabilities", [])
            self.capabilities = set(capabilities) if isinstance(capabilities, list) and all(
                isinstance(item, str) for item in capabilities) else set()
            self._reconnect_count = 0
            self.state = "online"
            self._connected_event.set()
            self.activity_callback("连接从机", "已连接")
            self._last_ack = time.time()

            logger.info('[%s] Connected OK connection=%s local=%s peer=%s',
                        self.slave_id, self._connection_id, self._socket_label, self.address)
            return True

        except Exception as e:
            logger.warning('[%s] Handshake failed connection=%s local=%s peer=%s stage=cldc_handshake elapsed_ms=%.3f error=%s:%s',
                           self.slave_id, self._connection_id, self._socket_label, self.address,
                           (time.monotonic()-handshake_started)*1000, type(e).__name__, str(e)[:240])

            try:
                if self._writer:
                    self._writer.close()
            except:
                pass

            self._reader = None
            self._writer = None
            self.state = "failed"
            self.activity_callback("连接握手", "失败")
            return False

    async def disconnect(self):
        self._fail_pending_rpc()
        await self._notify_disconnect()
        try:
            await self.send(TYPE_DISCONNECT, {"reason": "host_shutdown"})
            if self._writer:
                self._writer.close()
                await self._writer.wait_closed()
        except Exception:
            pass
        self._reader = None
        self._writer = None
        self.state = "idle"

    # ── 消息循环 ──────────────────────────────────────

    async def reconnect_management(self, route_hint=None):
        """A new UI registration supersedes an outstanding connection attempt."""
        async with self._management_connect_lock:
            hint_host = route_hint.get('host') if isinstance(route_hint,dict) else route_hint
            hint_port = route_hint.get('port') if isinstance(route_hint,dict) else None
            preferred = next((r for r in self.candidates if hint_host and r['host']==hint_host and (hint_port is None or r['port']==hint_port) and not r.get('via')), None)
            route_changed = preferred is not None and preferred != self._selected_candidate
            if preferred is not None:
                self._preferred_route = preferred
            if self.state == 'online' and self.is_connected and not route_changed:
                return {'ok':True,'started':False,'state':'online'}
            old_task = self._run_task
            if old_task and old_task is not asyncio.current_task() and not old_task.done():
                old_task.cancel()
                await asyncio.gather(old_task, return_exceptions=True)
            self._run_task = None
            self._fail_pending_rpc()
            writer = self._writer
            self._reader = self._writer = None
            self._connected_event.clear()
            if writer:
                writer.close()
            self.state = 'idle'
            logger.info('[%s] management_takeover_reconnect preferred=%s', self.slave_id, preferred['host'] if preferred else 'configured')
            return await self.manual_connect()

    async def manual_connect(self) -> dict:
        """Start another bounded connection cycle; do not create a parallel reader."""
        if self.state == "online" and self.is_connected:
            return {"ok": True, "started": False, "state": self.state, "message": "Already connected"}
        if self._run_task is not None and not self._run_task.done():
            return {"ok": True, "started": False, "state": self.state, "message": "Connection attempt already running"}
        self._reconnect_count = 0
        self.state = "connecting"
        self._run_task = asyncio.create_task(self.run())
        logger.info("[%s] Manual connection requested: %s", self.slave_id, self.address)
        return {"ok": True, "started": True, "state": self.state, "message": "Connection attempt started"}

    async def run(self):
        task = asyncio.current_task()
        if self._run_task is not None and not self._run_task.done() and self._run_task is not task:
            return
        self._run_task = task
        self._running = True

        if not await self.connect():
            await self._reconnect_loop()

        # FIX: always loop safely
        while self._running:

            if self._writer is None or self._reader is None:
                await self._reconnect_loop()
                continue

            try:
                await self._message_loop()
            except Exception as e:
                logger.warning(f"[{self.slave_id}] loop error: {e}")
                self.state = "failed"
                self.activity_callback("从机连接", "断开")

            self._reader = None
            self._writer = None
            self._connected_event.clear()

            if self._running:
                await self._reconnect_loop()

    async def _reconnect_loop(self):
        attempt = 0
        while self.management_required or attempt < RECONNECT_MAX:
            if not self._running:
                return

            delay = self.management_retry_interval if self.management_required else RECONNECT_DELAYS[min(attempt, len(RECONNECT_DELAYS) - 1)]
            self._reconnect_count = attempt + 1

            label = "active management; persistent" if self.management_required else f"{self._reconnect_count}/{RECONNECT_MAX}"
            logger.info(f"[{self.slave_id}] Reconnecting ({label}) in {delay}s...")
            self._policy_changed.clear()
            try:
                await asyncio.wait_for(self._policy_changed.wait(),timeout=delay)
                continue
            except asyncio.TimeoutError:
                pass

            if await self.connect():
                return
            attempt += 1

        logger.warning(f"[{self.slave_id}] Reconnect failed")
        self._running = False
        self.state = "failed"
        self.activity_callback("自动重连", "次数已用完，等待手动连接")

    def set_management_required(self, required, interval=5):
        if self.management_required != required:
            self.management_required = required
            self._policy_changed.set()
            self.activity_callback("管理从机重连策略", "持续重连" if required else "有限次重连")
        self.management_retry_interval = interval

    async def _message_loop(self):
        assert self._reader is not None
        msg_reader = MessageReader(self._reader)

        heartbeat_task = asyncio.create_task(self._heartbeat_sender())

        try:
            while self._running:
                try:
                    msg_type, payload = await asyncio.wait_for(
                        msg_reader.read_one(),
                        timeout=HEARTBEAT_INTERVAL + 5
                    )
                except asyncio.TimeoutError:
                    if time.time() - self._last_ack > HEARTBEAT_TIMEOUT:
                        logger.warning('[%s] heartbeat_timeout connection=%s local=%s peer=%s last_ack_age_ms=%.3f pending=%s',
                                       self.slave_id, self._connection_id, self._socket_label, self.address,
                                       (time.time()-self._last_ack)*1000, len(self._heartbeat_pending))
                        raise ConnectionError("Heartbeat timeout")
                    continue

                if msg_type == TYPE_HEARTBEAT:
                    self._last_ack = time.time()
                    echo = payload.get('echo')
                    pending = self._heartbeat_pending.pop(str(echo), None)
                    elapsed = round((time.monotonic()-pending[0])*1000, 3) if pending else None
                    logger.info('[%s] heartbeat_reply_received connection=%s local=%s peer=%s seq=%s echo=%r rtt_ms=%s',
                                self.slave_id, self._connection_id, self._socket_label, self.address,
                                pending[1] if pending else 'unmatched', echo, elapsed)
                    continue

                await self.dispatch_message(msg_type, payload)

        finally:
            heartbeat_task.cancel()
            self._fail_pending_rpc()
            await self._notify_disconnect()
            if self._writer:
                self._writer.close()

    async def _heartbeat_sender(self):
        while self._running and self._writer:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            self._heartbeat_sequence += 1
            sequence = self._heartbeat_sequence
            echo = int(time.time())
            started = time.monotonic()
            self._heartbeat_pending[str(echo)] = (started, sequence)
            while len(self._heartbeat_pending) > 8:
                self._heartbeat_pending.pop(next(iter(self._heartbeat_pending)))
            logger.info('[%s] heartbeat_send_attempt connection=%s local=%s peer=%s seq=%s echo=%s',
                        self.slave_id, self._connection_id, self._socket_label, self.address, sequence, echo)
            try:
                await self.send(TYPE_HEARTBEAT, {"echo": echo})
                logger.info('[%s] heartbeat_send_queued connection=%s local=%s peer=%s seq=%s echo=%s drain_ms=%.3f',
                            self.slave_id, self._connection_id, self._socket_label, self.address,
                            sequence, echo, (time.monotonic()-started)*1000)
            except Exception as error:
                self._heartbeat_pending.pop(str(echo), None)
                logger.warning('[%s] heartbeat_send_failed connection=%s local=%s peer=%s seq=%s echo=%s error=%s:%s',
                               self.slave_id, self._connection_id, self._socket_label, self.address,
                               sequence, echo, type(error).__name__, str(error)[:240])
                return

    async def stop(self):
        self._running = False
        self._policy_changed.set()
        await self.disconnect()
