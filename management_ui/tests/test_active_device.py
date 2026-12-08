import sys
from pathlib import Path
import unittest
from unittest.mock import AsyncMock
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT/'cloud_pc/shared_components'),str(ROOT/'cloud_pc/desktop_version')]
from host.api_server import HostAPI

class ActiveDeviceTests(unittest.IsolatedAsyncioTestCase):
    async def test_regular_slave_activity_and_reconnection(self):
        api=HostAPI()
        client=SimpleNamespace(slave_id='win',slave_name='Windows',host_ip='192.0.2.1',port=9527,address='192.0.2.1:9527',is_connected=True,_writer=object(),capabilities=set())
        api._clients['win']=client
        self.assertFalse(api.slave_list()['slaves'][0]['active'])
        result=await api.slave_settings({'action':'active','slave_id':'win','enabled':True})
        self.assertTrue(result['slaves'][0]['active'])
        client._writer=object()
        self.assertFalse(api.slave_list()['slaves'][0]['active'])
        result=await api.slave_settings({'action':'active','slave_id':'win','enabled':False})
        self.assertFalse(result['slaves'][0]['active'])

    async def test_unguarded_device_endpoint_cannot_activate(self):
        api=HostAPI()
        api.routed_capture.devices['test']={}
        api.routed_capture.route=AsyncMock()
        result=await api._route('POST','test','active',{},'{"enabled":true}')
        self.assertFalse(result['ok']);api.routed_capture.route.assert_not_called()

    async def test_management_settings_can_activate(self):
        api=HostAPI()
        api.routed_capture.devices['test']={'active':False,'connected':True}
        api.routed_capture.route=AsyncMock(return_value={'ok':True})
        api.slave_list=lambda:{'ok':True,'slaves':[]}
        self.assertTrue((await api.slave_settings({'action':'active','slave_id':'test','enabled':True}))['ok'])
        api.routed_capture.route.assert_awaited_once_with('test','active',{'enabled':True})

    async def test_opening_screenshot_never_activates(self):
        api=HostAPI()
        api.routed_capture.devices['test']={'config':{'host':'192.0.2.1'}}
        api.routed_capture.route=AsyncMock(return_value={'ok':False,'snapshot':None})
        result=await api.management_screenshot({'slave_host':'192.0.2.1','slave_port':9531})
        self.assertFalse(result['ok'])
        api.routed_capture.route.assert_awaited_once_with('test','snapshot',{})
