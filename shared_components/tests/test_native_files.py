import os
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from slave.file_service import FileService
from slave.native_files import execute


class NativeFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.files=FileService(str(self.root))
    def tearDown(self): self.tmp.cleanup()
    def test_utf8_edit_preserves_other_bytes_and_crlf(self):
        p=self.root/'a.json';raw=b'\xef\xbb\xbf'+ '{"name":"测试连接",\r\n"timeout":20}\r\n'.encode()
        p.write_bytes(raw)
        r=execute(self.files,'file.read',{'file_path':'a.json'})
        e=execute(self.files,'file.edit',{'file_path':'a.json','old_string':'"timeout":20',
            'new_string':'"timeout":30','expected_sha256':r['sha256']})
        self.assertEqual(p.read_bytes(),raw.replace(b':20',b':30'));self.assertTrue(e['written'])
    def test_no_hash_or_stale_hash_cannot_overwrite(self):
        p=self.root/'a';p.write_text('one one')
        for args in ({'content':'bad'},{'content':'bad','expected_sha256':'0'*64}):
            with self.assertRaises(ValueError):execute(self.files,'file.write',dict(file_path='a',**args))
        r=execute(self.files,'file.read',{'file_path':'a'})
        with self.assertRaises(ValueError):execute(self.files,'file.edit',{'file_path':'a',
            'old_string':'one','new_string':'two','expected_sha256':r['sha256']})
        self.assertEqual(p.read_text(),'one one')
    def test_new_write_and_search(self):
        execute(self.files,'file.write',{'file_path':'new.txt','content':'你好\nworld\n'})
        self.assertEqual(execute(self.files,'file.grep',{'pattern':'你好'})['matches'][0]['line'],1)
        self.assertEqual(len(execute(self.files,'file.glob',{'pattern':'*.txt'})['matches']),1)
    def test_policy_and_symlinks(self):
        with self.assertRaises(PermissionError):execute(self.files,'file.write',{'file_path':'../escape','content':'bad'})
        if os.name!='nt':
            (self.root/'target').write_text('safe');(self.root/'link').symlink_to(self.root/'target')
            with self.assertRaises(ValueError):execute(self.files,'file.write',{'file_path':'link','content':'bad'})
    def test_invalid_encoding_rejected(self):
        (self.root/'gbk').write_bytes('测试'.encode('gbk'))
        with self.assertRaises(UnicodeError):execute(self.files,'file.read',{'file_path':'gbk'})
    def test_paging(self):
        (self.root/'a').write_bytes(b'a\r\nb\r\nc')
        r=execute(self.files,'file.read',{'file_path':'a','limit':1})
        self.assertEqual(r['next_offset'],2);self.assertEqual(r['lines'][0]['text'],'a\r\n')

if __name__=='__main__':unittest.main()
