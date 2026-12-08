"""Cloud host's Android current-window transport on its existing CLDC session."""
from __future__ import annotations

import asyncio
import logging
import re
import time

from common.protocol import TYPE_MANAGEMENT_REQUEST

LOG = logging.getLogger("cloud.host.android_current")


class AndroidCurrentChannel:
    def __init__(self, api, client, current, legacy=True):
        self.api, self.client, self.current = api, client, current
        self.legacy = legacy
        self.last_error = None
        self.last_revision = None
        self._tasks = set()
        self._seen = set()
        self._recent = []
        self._mutations = asyncio.Lock()
        self._background_reads = asyncio.Semaphore(2)
        self._foreground_reads = asyncio.Semaphore(2)
        self._view_epoch = 0
        self.stats = {"management_requests": 0}
        self._busy_queue=asyncio.Queue(maxsize=16)
        self._busy_worker=None

    async def request(self, kind, body, reply):
        result = await self.api.request(self.client.slave_id, kind, body, reply, timeout=10)
        if not result.get("ok"):
            raise RuntimeError(result.get("error", "Android request failed"))
        return result

    async def run(self):
        # Callback only schedules work: never block the CLDC reader, which
        # must remain able to receive heartbeats and result acknowledgements.
        unsubscribe = self.client.subscribe(TYPE_MANAGEMENT_REQUEST, self.receive_request)
        try:
            await asyncio.Future()  # Wait for pushed frames; no business polling.
        finally:
            unsubscribe()
            if self._busy_worker:
                self._busy_worker.cancel()
                await asyncio.gather(self._busy_worker,return_exceptions=True)
            tasks = list(self._tasks)
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def receive_request(self, event):
        if not isinstance(event, dict): return
        request_id = event.get("send_id", "")
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32}", request_id): return
        if request_id in self._seen: return
        if len(self._tasks) >= 16:
            LOG.warning("Management push capacity reached slave=%s", self.client.slave_id)
            # Never execute a request twice or silently queue unbounded work.
            try:self._busy_queue.put_nowait(request_id)
            except asyncio.QueueFull:
                # A bounded rejection path must not create one task per input.
                # Closing makes all pending UI requests fail explicitly.
                writer=getattr(self.client,'_writer',None)
                if writer:writer.close()
                return
            if self._busy_worker is None or self._busy_worker.done():
                self._busy_worker=asyncio.create_task(self._reject_busy())
            return
        self._seen.add(request_id)
        self._recent.append(request_id)
        if len(self._recent) > 256:
            self._seen.discard(self._recent.pop(0))
        operation = event.get("operation")
        if operation in {"llm_providers", "llm_sessions", "llm_open"}:
            self._view_epoch += 1
        task = asyncio.create_task(self._scheduled(event, self._view_epoch))
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    async def _reject_busy(self):
        while not self._busy_queue.empty():
            rid=self._busy_queue.get_nowait()
            try:
                await asyncio.wait_for(self.client.send(0x0606,{'request_id':rid,'result':
                    {'ok':False,'code':'BUSY','error':'主机管理请求繁忙；该请求未执行，未自动重发'}}),1)
            except (ConnectionError,OSError,asyncio.TimeoutError):
                writer=getattr(self.client,'_writer',None)
                if writer:writer.close()
                return
            finally:self._busy_queue.task_done()

    def _finished(self, task):
        self._tasks.discard(task)
        if not task.cancelled() and task.exception():
            LOG.warning("Management push failed slave=%s error=%s", self.client.slave_id,
                        type(task.exception()).__name__)

    async def _scheduled(self, event, epoch):
        operation = event.get("operation")
        payload = event.get("payload") or {}
        # The assistant page's long-poll is a read: keep it off the ordered
        # mutation lane so a waiting poll never blocks SEND/STOP/create.
        assistant_read = operation == "assistant_ui" and payload.get("method") == "GET"
        background = operation in {"llm_current", "current", "screenshot", "activity"} or assistant_read
        readonly = background or operation in {"llm_providers", "llm_sessions", "llm_open"}
        # 'slaves' also supports add/remove: conservatively keep it on the
        # ordered mutation lane, along with SEND/STOP/create.
        gate = self._background_reads if background else self._foreground_reads if readonly else self._mutations
        started = time.monotonic()
        async with gate:
            if background and not assistant_read and epoch != self._view_epoch:
                await self.request(0x0606, {"request_id": event["send_id"], "result":
                    {"ok": False, "code": "superseded", "error": "读取请求已过期"}}, 0x0686)
                return
            await self.management(event)
        LOG.info("Management push operation=%s slave=%s id=%s elapsed_ms=%d", operation,
                 self.client.slave_id, event["send_id"], (time.monotonic() - started) * 1000)

    async def management(self, event):
        self.stats["management_requests"] += 1
        request_id = event.get("send_id", "")
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32}", request_id):
            raise ValueError("Invalid management request ID")
        operation, body = event.get("operation"), event.get("payload", {})
        activity_id = None
        session = None
        try:
            if not isinstance(body, dict):
                raise ValueError("Invalid management body")
            body = dict(body)
            session=body.pop("_management_session",None)
            identity=getattr(self.client,"management_address",self.client.address)
            denied=self.api.management.authorize(session,identity)
            if operation=="management_activate":
                result=await self.api.management.activate(body.get("session_id"),identity)
            elif operation=="management_release":
                result=self.api.management.release(body.get("session_id"),identity)
            elif denied:
                result = denied
            elif isinstance(operation, str) and operation.startswith("llm_"):
                result = await self.api.llm_request(operation[4:], body, self.client.host_ip)
            elif operation == "room_ui":
                from cloud_pc.host_program.room_ui import request as room_ui_request
                result = await asyncio.to_thread(room_ui_request, body)
            elif operation == "assistant_ui":
                from cloud_pc.host_program.assistant_ui import request as assistant_ui_request
                result = await asyncio.to_thread(assistant_ui_request, body)
            elif operation == "remote_control":
                from cloud_pc.host_program.remote_control import RemoteControls
                if not hasattr(self.api,'remote_controls'): self.api.remote_controls=RemoteControls(self.api)
                result=await self.api.remote_controls.request(body,getattr(self.client,"management_address",self.client.address)+":"+self.api.management.owner['session_id'],self.client)
            elif operation == "activity":
                result = self.api.activity.snapshot(self.api._clients.values())
            elif operation == "current":
                result = await asyncio.to_thread(self.current.snapshot)
            elif operation in {"send", "stop"}:
                activity_id = self.api.activity.record(self.client.host_ip, "转发Codex " + operation.upper(), "进行中")
                # Keep the UI's ID stable, independent of host reconnect IDs.
                result = await asyncio.to_thread(self.current.action, operation, body)
            elif operation == "slaves":
                result = await self.api.slave_settings(body, self.client.host_ip)
            elif operation == "screenshot":
                if body.get("target") == "host":
                    from cloud_pc.host_program.screen_capture import capture_host_screen
                    result = await asyncio.to_thread(capture_host_screen)
                    result=self.api.management.authorize(session,identity) or result
                    await self.request(0x0606, {"request_id": request_id, "result": result}, 0x0686)
                    return
                result = await self.api.management_screenshot(body)
            else:
                raise ValueError("不支持的管理操作")
        except Exception as exc:
            result = {"ok": False, "error": str(exc)[:160]}
        if operation not in ('management_activate','management_release'):
            result=self.api.management.authorize(session,getattr(self.client,'management_address',self.client.address)) or result
        if activity_id:
            self.api.activity.record(self.client.host_ip, "转发Codex " + operation.upper(),
                                     "完成" if result.get("ok") else "失败", activity_id)
        LOG.info("Management operation=%s slave=%s id=%s ok=%s", operation, self.client.slave_id,
                 request_id, result.get("ok", False))
        await self.request(0x0606, {"request_id": request_id, "result": result}, 0x0686)
