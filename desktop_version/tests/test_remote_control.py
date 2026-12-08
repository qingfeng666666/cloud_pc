import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock,Mock,patch
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT.parent),str(ROOT/'shared_components')]
from cloud_pc.host_program.remote_control import RemoteControls
from cloud_pc.shared_components.remote_control.source import RemoteSource

class HostRemoteTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_owner_may_control(self):
        manager=RemoteControls(Mock());manager.sessions['id']={'owner':'a'}
        with self.assertRaises(ValueError):await manager.request({'action':'input','session_id':'id'},'b')
    async def test_start_requires_local_slave_receiver(self):
        manager=RemoteControls(Mock())
        with self.assertRaisesRegex(ValueError,'本机从机'):await manager.request({'action':'start','window_id':'0x1'},'a')
    async def test_explicit_source_scope(self):
        manager=RemoteControls(Mock())
        manager.api._clients={}
        with self.assertRaisesRegex(ValueError,'Windows从机'):await manager.request({'action':'list','target':'other'},'a')
    async def test_stop_closes_binary_and_receiver(self):
        api=Mock();api.request=AsyncMock(return_value={'ok':True});manager=RemoteControls(api)
        manager.source=Mock();client=Mock();manager.sessions['id']={'owner':'a','source':'s','receiver':client,'writer':Mock(),'dest':Mock(),'task':None}
        with patch('cloud_pc.host_program.remote_control.close_writer',new=AsyncMock()) as close:
            await manager.stop('id');self.assertEqual(close.await_count,2)
        manager.source.stop.assert_called_once_with('s','a');self.assertFalse(manager.sessions);api.request.assert_awaited_once()
    async def test_input_updates_lease_and_keeps_batch(self):
        source=RemoteSource();worker=Mock();worker.send.return_value={'ok':True}
        source.session={'id':'s','owner':'a','closed':False,'input':worker,'last':0}
        self.assertEqual(source.input('s','a',[{'type':'release'}]),{'ok':True});self.assertGreater(source.session['last'],0)
        worker.send.assert_called_once_with([{'type':'release'}])
    async def test_stop_from_other_owner_is_noop(self):
        source=RemoteSource();source.session={'id':'s','owner':'a','closed':False}
        source.stop('s','b');self.assertIsNotNone(source.session)
    async def test_invalid_native_input_rejected_before_x11(self):
        source=RemoteSource();source.session={'id':'s','owner':'a','closed':False,'input':Mock(),'last':0}
        with self.assertRaises(ValueError):source._native_input('s','a',[{'type':'move','x':2,'y':0}])
        with self.assertRaises(ValueError):source._native_input('s','a',[{'type':'button','button':8,'down':True}])
        with self.assertRaises(ValueError):source._native_input('s','a',[{'type':'wheel','delta':500}])
        with self.assertRaises(ValueError):source._native_input('s','a',[{'type':'unknown'}])

if __name__=='__main__':unittest.main()
