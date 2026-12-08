import asyncio
import logging
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'shared_components'), str(ROOT/'desktop_version')]
from common.protocol import MessageReader, pack_message
from host.connection import SlaveClient
from cloud_pc.host_program.daily_logging import TodayOnlyFileHandler, configure


class DailyLogTests(unittest.TestCase):
    def test_daily_reset_restart_and_delayed_old_record(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'host.log'
            path.write_text('legacy old log\n')
            clock = [time.time()]
            def open_handler():
                h = TodayOnlyFileHandler(path, clock=lambda:clock[0])
                h.setFormatter(logging.Formatter('%(asctime)s %(message)s', datefmt='%Y-%m-%d %H:%M:%S'))
                return h
            def emit(h,text,when=None):
                r = logging.LogRecord('host',logging.INFO,'',0,text,(),None)
                r.created = clock[0] if when is None else when
                h.handle(r)
            h=open_handler();emit(h,'first');h.close()
            self.assertNotIn('legacy',path.read_text())
            h=open_handler();emit(h,'second')
            self.assertIn('first',path.read_text());self.assertIn('second',path.read_text())
            before=clock[0];clock[0]+=86400
            emit(h,'tomorrow');emit(h,'late-yesterday',before)
            self.assertNotIn('first',path.read_text());self.assertNotIn('second',path.read_text())
            self.assertNotIn('late-yesterday',path.read_text());self.assertIn('tomorrow',path.read_text())
            h.close();self.assertEqual([p.name for p in Path(directory).iterdir()],['host.log'])

    def test_redirected_same_file_is_not_duplicated(self):
        root=logging.getLogger();old=list(root.handlers);level=root.level
        try:
            with tempfile.TemporaryDirectory() as directory:
                path=Path(directory)/'host.log'
                with path.open('a') as console, patch('sys.stderr',console):
                    configure('INFO',str(path));logging.getLogger('host').info('unique-log-line')
                    self.assertEqual(path.read_text().count('unique-log-line'),1)
        finally:
            for h in list(root.handlers):root.removeHandler(h);h.close()
            root.handlers=old;root.setLevel(level)


class HeartbeatLogTests(unittest.IsolatedAsyncioTestCase):
    async def test_connect_timeout_names_stage_and_error(self):
        client=SlaveClient('127.0.0.1',9527,'timeout')
        with self.assertLogs('host',logging.INFO) as logs, patch('host.connection.asyncio.open_connection',AsyncMock(side_effect=TimeoutError())):
            self.assertFalse(await client.connect())
        text='\n'.join(logs.output)
        self.assertIn('stage=tcp_connect',text);self.assertIn('TimeoutError',text)

    async def test_real_socket_send_reply_and_connection_correlation(self):
        seen=asyncio.Event()
        async def slave(reader,writer):
            messages=MessageReader(reader)
            try:
                kind,body=await messages.read_one()
                writer.write(pack_message(2,{'slave_name':'test'}));await writer.drain()
                while True:
                    kind,body=await messages.read_one()
                    if kind==0x00ff:break
                    if kind==3:
                        await asyncio.sleep(.01)
                        writer.write(pack_message(3,body));await writer.drain();seen.set()
            except (ConnectionError,asyncio.IncompleteReadError):pass
            finally:writer.close();await writer.wait_closed()
        server=await asyncio.start_server(slave,'127.0.0.1',0)
        client=SlaveClient('127.0.0.1',server.sockets[0].getsockname()[1],'diagnostic')
        task=None
        try:
            with self.assertLogs('host',logging.INFO) as logs, patch('host.connection.HEARTBEAT_INTERVAL',.03):
                self.assertTrue(await client.connect());client._running=True
                task=asyncio.create_task(client._message_loop())
                await asyncio.wait_for(seen.wait(),2);await asyncio.sleep(.015)
                await client.disconnect()
            text='\n'.join(logs.output)
            for event in ['heartbeat_send_attempt','heartbeat_send_queued','heartbeat_reply_received']:
                self.assertIn(event,text)
            self.assertIn('connection='+client._connection_id,text)
            self.assertIn('local='+client._socket_label,text)
            self.assertIn('peer='+client.address,text)
            self.assertRegex(text,r'rtt_ms=\d')
        finally:
            if task:task.cancel();await asyncio.gather(task,return_exceptions=True)
            server.close();await server.wait_closed()

    async def test_failed_send_is_recorded_without_success_claim(self):
        client=SlaveClient('127.0.0.1',9527,'failed');client._writer=object();client._running=True
        client.send=AsyncMock(side_effect=BrokenPipeError('connection closed'))
        with self.assertLogs('host',logging.INFO) as logs, patch('host.connection.HEARTBEAT_INTERVAL',0):
            await client._heartbeat_sender()
        text='\n'.join(logs.output)
        self.assertIn('heartbeat_send_attempt',text);self.assertIn('heartbeat_send_failed',text)
        self.assertNotIn('heartbeat_send_queued',text)
        self.assertFalse(client._heartbeat_pending)


if __name__=='__main__':unittest.main()
