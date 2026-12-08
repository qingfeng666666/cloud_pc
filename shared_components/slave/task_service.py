"""
从机任务服务 — 命令执行、进程管理、输出转发

支持 shell 模式：命令通过 Windows PowerShell / /bin/sh（Linux）执行。
Windows 需要 CMD 语法时显式调用 cmd.exe /c。
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import threading
import sys
import re
import hashlib
import json
import signal
import time
from common.task_records import TaskRecords
from common.shell_command import execution_spec
from typing import Dict, List, Optional

logger = logging.getLogger("slave.task")




class TaskService:
    """从机任务执行服务"""

    def __init__(self,storage_path=':memory:'):
        # PyInstaller on the slave currently uses Python 3.8.
        self._running: Dict[str, subprocess.Popen] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self.records=TaskRecords(storage_path)
        self._cancelled=set()

    async def exec(self, task_id: str, cmd: str, args: List[str],
                   cwd: str, env: Optional[dict], send):
        """执行命令并实时回传输出（shell 模式）"""
        self._loop = asyncio.get_event_loop()
        if not isinstance(task_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,80}',task_id):
            await send(0x0FFF,{'code':'BAD_TASK_ID','message':'Invalid task_id','task_id':task_id})
            return
        fingerprint=hashlib.sha256(json.dumps([cmd,args,cwd,env],sort_keys=True).encode()).hexdigest()
        try:
            fresh=self.records.begin(task_id,fingerprint)
            if not fresh:
                await send(0x0202,self.query(task_id));return
            if len(self._running)>=16:
                self.records.update(task_id,state='rejected',error='Task capacity reached (16)')
                raise ValueError('Task capacity reached (16)')
        except ValueError as exc:
            await send(0x0FFF,{'code':'TASK_REJECTED','message':str(exc),'task_id':task_id});return

        # 工作目录
        full_cwd = cwd if cwd else os.getcwd()
        if not os.path.isdir(full_cwd):
            self.records.update(task_id,state='rejected',error='INVALID_CWD')
            await send(0x0FFF, {
                "code": "INVALID_CWD",
                "message": f"Working directory not found: {cwd}",
                "task_id": task_id,
            })
            return

        # 拼接完整命令行
        command_line, use_shell = execution_spec(cmd, args)

        # 合并环境变量
        proc_env = os.environ.copy()
        if env:
            proc_env.update(env)

        logger.info(f"Exec [{task_id}]: {command_line} (cwd={full_cwd})")

        try:
            proc = subprocess.Popen(
                command_line,
                cwd=full_cwd,
                env=proc_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding='utf-8' if os.name=='nt' else None,
                errors="replace",  # Child output encoding errors must not kill reader threads.
                bufsize=1,
                shell=use_shell,
                start_new_session=os.name!='nt',
            )
        except Exception as e:
            self.records.update(task_id,state='failed',error=str(e))
            await send(0x0FFF, {
                "code": "EXEC_ERROR",
                "message": str(e),
                "task_id": task_id,
            })
            return

        self._running[task_id] = proc
        self.records.update(task_id,state='running',pid=proc.pid)
        send_error=None
        try:await send(0x0202, {'task_id':task_id,'status':'running'})
        except BaseException as exc:send_error=exc

        # 两个线程分别读 stdout/stderr
        stdout_done = threading.Event()
        stderr_done = threading.Event()

        def read_stream(stream_name: str, pipe, done_event: threading.Event):
            try:
                while True:
                    line=pipe.readline(65536)
                    if not line:break
                    self.records.append(task_id,stream_name,line)
                    if self._loop and self._loop.is_running():
                        future=asyncio.run_coroutine_threadsafe(
                            send(0x0203, {
                                "task_id": task_id,
                                "stream": stream_name,
                                "text": line,
                            }),
                            self._loop,
                        )
                        try:future.result(timeout=2)
                        except Exception:future.cancel()  # durable query remains available
            except ValueError:
                pass
            finally:
                pipe.close()
                done_event.set()

        threading.Thread(target=read_stream, args=("stdout", proc.stdout, stdout_done),
                         daemon=True).start()
        threading.Thread(target=read_stream, args=("stderr", proc.stderr, stderr_done),
                         daemon=True).start()

        # 等进程结束
        loop = self._loop

        def wait_process():
            exit_code = proc.wait()
            stdout_done.wait()
            stderr_done.wait()
            state='cancelled' if task_id in self._cancelled else 'completed' if exit_code==0 else 'failed'
            self._cancelled.discard(task_id)
            self.records.update(task_id,state=state,exit_code=exit_code)
            if loop and loop.is_running():
                asyncio.run_coroutine_threadsafe(
                    send(0x0202, {
                        "task_id": task_id,
                        "status": state,
                        "exit_code": exit_code,
                    }),
                    loop,
                )
            self._running.pop(task_id, None)
            logger.info(f"Task [{task_id}] finished, exit_code={exit_code}")

        threading.Thread(target=wait_process, daemon=True).start()
        # Start drain/wait threads even if the requesting connection has gone.
        if send_error:raise send_error

    def query(self,task_id,limit=4000):
        result=self.records.snapshot(task_id,limit)
        if result.get('ok'):result['status']=result['state']
        return result

    def kill(self, task_id: str) -> bool:
        """终止指定任务"""
        proc = self._running.get(task_id)
        if proc is None or proc.poll() is not None:
            return False

        logger.info(f"Killing task [{task_id}]")
        self._cancelled.add(task_id)
        try:
            if os.name=='nt':
                subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'],stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            else:os.killpg(proc.pid,signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                if os.name=='nt':proc.kill()
                else:os.killpg(proc.pid,signal.SIGKILL)
                proc.wait(timeout=2)
        except Exception as e:
            self._cancelled.discard(task_id)
            self.records.update(task_id,cancel_error=str(e)[:200])
            logger.warning(f"Error killing task [{task_id}]: {e}")
            return False
        return proc.poll() is not None
