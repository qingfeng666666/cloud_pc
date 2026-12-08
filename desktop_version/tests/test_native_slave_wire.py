import json
from test_generic_slave import GenericTests


class NativeSlaveWire(GenericTests):
    async def test_native_edit_over_actual_host_connection(self):
        self.assertIn('native_file_tools_v1',self.client.capabilities)
        p=self.root/'中文.json';p.write_text('{"name":"测试连接","timeout":20}',encoding='utf-8')
        r=await self.client.rpc('file.read',{'file_path':str(p)})
        self.assertTrue(r['ok'],r)
        r=await self.client.rpc('file.edit',{'file_path':str(p),'old_string':'"timeout":20',
            'new_string':'"timeout":30','expected_sha256':r['result']['sha256']})
        self.assertTrue(r['ok'],r)
        self.assertEqual(json.loads(p.read_text(encoding='utf-8')),{'name':'测试连接','timeout':30})

    async def test_background_task_and_filtered_list(self):
        r=await self.api._exec_command('test','sleep 20',str(self.root),'nativejob_0001',100,True)
        self.assertEqual(r['job_id'],'nativejob_0001')
        listing=await self.api._route('GET','test','job_list',{},'')
        self.assertEqual(listing['jobs'][0]['task_id'],'nativejob_0001')
        await self.api._route('POST','test','task_cancel',{},json.dumps({'task_id':'nativejob_0001'}))
