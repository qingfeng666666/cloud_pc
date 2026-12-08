import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'shared_components'))
from cloud_pc.host_program.routed_capture import RoutedCapture

class RoutedTests(unittest.IsolatedAsyncioTestCase):
    def manager(self):
        return RoutedCapture(SimpleNamespace(activity=SimpleNamespace(record=lambda *a:None)),[
            {'id':'headset','host':'192.168.137.239','via':'192.168.4.20:9527','kind':'alxr_cldc','name':'HoloLens'}])

    async def test_activation_and_local_cache(self):
        m=self.manager();calls=[]
        async def remote(d,body,endpoint='cloud'):
            calls.append(body);return {'ok':True,'active':body['enabled'],'capturing':False}
        m.remote=remote
        await m.route('headset','active',{'enabled':True})
        self.assertTrue(m.listing()[0]['active'])
        self.assertEqual(calls,[{'action':'active','enabled':True}])
        m.devices['headset']['screen']={'data':'jpeg'}
        self.assertTrue((await m.route('headset','snapshot',{}))['ok'])
        await m.route('headset','active',{'enabled':False})
        self.assertIsNone(m.devices['headset']['screen'])

    async def test_invalid_or_unsupported_command(self):
        m=self.manager()
        with self.assertRaises(ValueError):await m.route('headset','active',{'enabled':'true'})
        self.assertFalse((await m.route('headset','exec',{'cmd':'anything'}))['ok'])

    async def test_audio_wait_uses_host_cache(self):
        m=self.manager();m.devices['headset']['audio'].append({'sequence':42})
        self.assertEqual((await m.route('headset','voice_wait',{}))['frame']['sequence'],42)

    async def test_audio_keeps_device_pair_and_never_substitutes_latest_screen(self):
        m=self.manager();d=m.devices['headset'];d['active']=True
        d['screen']={'data':'unrelated-latest-image'}
        body={'kind':'audio','sequence':1,'data':'wav','paired_capture_version':1,
              'image_data':'voice-frame','image_captured_at_ms':123,'frame_metadata':{'frame_id':'a'},
              'audio_start_ms':100,'audio_end_ms':200}
        m.observe(d,0x0303,body)
        body['frame_metadata']['frame_id']='changed'
        frame=d['audio'].popleft()
        self.assertEqual(frame['image_data'],'voice-frame')
        self.assertEqual(frame['captured_at_ms'],123)
        self.assertEqual(frame['frame_metadata']['frame_id'],'a')
        m.observe(d,0x0303,{'kind':'audio','sequence':2,'data':'wav'})
        self.assertNotIn('image_data',d['audio'].popleft())

    async def test_generic_control_reuses_peer_without_activation(self):
        m=self.manager();calls=[]
        async def remote(d,body):
            calls.append(body);return {'ok':True}
        m.remote=remote
        self.assertTrue((await m.route('headset','rpc',{'operation':'control.command',
            'payload':{'action':'avatar_model_state'}}))['ok'])
        self.assertEqual(calls,[{'action':'control','command':{'action':'avatar_model_state'}}])
        self.assertFalse(m.devices['headset']['active'])
        with self.assertRaises(ValueError):
            await m.route('headset','rpc',{'operation':'control.command','payload':{'action':3}})

if __name__=='__main__':unittest.main()
