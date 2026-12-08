import asyncio
import json
from pathlib import Path
import shlex
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT.parent))
sys.path.insert(0, str(ROOT/'shared_components'))
sys.path.insert(0, str(ROOT/'desktop_version'))
from common.shell_command import shell_payload, shell_program_name, execution_spec
import base64
from host.api_server import HostAPI
from slave.task_service import TaskService


class FakeClient:
    def __init__(self, service=None):
        self.is_connected=True;self.address='test:9527';self.capabilities=set()
        self.subs, self.sent, self.service = {}, [], service
    def subscribe(self, kind, callback):
        self.subs.setdefault(kind, []).append(callback)
        return lambda: self.subs[kind].remove(callback)
    async def reply(self, kind, value):
        for callback in list(self.subs.get(kind, [])):
            await callback(value)
    async def send(self, kind, value):
        self.sent.append((kind, value))
        if self.service:
            await self.service.exec(value['task_id'], value['cmd'], value['args'],
                                    value['cwd'], None, self.reply)
        else:
            await self.reply(0x0202, {'task_id':value['task_id'], 'status':'completed','exit_code':0})


class ShellTests(unittest.TestCase):
    def test_raw_text_preserved(self):
        commands = [
            'python -c "import json; print(json.dumps({\'name\': \'中文 空格\'}))"',
            '"C:\\Program Files\\Python\\python.exe" -c "print(1)"',
            'echo "a b" > "test file.txt" && type "test file.txt"',
            'printf "%s" "" | wc -c', '  echo hello  ', 'echo first\necho second',
        ]
        for command in commands:
            self.assertEqual(shell_payload(command), {'cmd':command,'args':[]})
        self.assertEqual(shell_program_name(commands[1]), 'python.exe')
    def test_invalid(self):
        for command in ('', '   ', None, 1, 'echo\0bad'):
            with self.assertRaises(ValueError): shell_payload(command)
    def test_windows_powershell_command_preserved(self):
        command="Get-Process | Select-Object Name,Id; '中文' > 'test file.txt'"
        argv, shell=execution_spec(command, windows=True)
        self.assertFalse(shell)
        self.assertTrue(argv[0].endswith('powershell.exe'))
        self.assertIn('-NonInteractive',argv)
        self.assertTrue(base64.b64decode(argv[-1]).decode('utf-16le').endswith(command))

    def test_legacy_args_and_linux(self):
        argv,_=execution_spec('C:/test space/python.exe',["a'b",''],windows=True)
        self.assertTrue(base64.b64decode(argv[-1]).decode('utf-16le').endswith("& 'C:/test space/python.exe' 'a''b' ''"))
        self.assertEqual(execution_spec('printf',["a b",''],windows=False),("printf 'a b' ''",True))


class ExecTests(unittest.IsolatedAsyncioTestCase):
    async def test_host_payload_verbatim_and_cleanup(self):
        api=HostAPI(); client=FakeClient();api._clients['win']=client
        command='"C:\\Program Files\\Python\\python.exe" -c "import json; print(1)"'
        result=await api._exec_command('win',command,'C:/test space')
        self.assertEqual(result['exit_code'],0)
        self.assertEqual(client.sent[0][1]['cmd'],command)
        self.assertEqual(client.sent[0][1]['args'],[])
        self.assertEqual(client.sent[0][1]['cwd'],'C:/test space')
        self.assertTrue(all(not callbacks for callbacks in client.subs.values()))
    async def test_powershell_pipeline_forwarded(self):
        api=HostAPI();client=FakeClient();api._clients['win']=client
        command='Get-Process | Select-Object Name,Id'
        result=await api._exec_command('win',command,'')
        self.assertEqual(result['exit_code'],0)
        self.assertEqual(client.sent[0][1]['cmd'],command)
    async def test_real_python_quotes_spaces_unicode_empty_args(self):
        with tempfile.TemporaryDirectory(prefix='cloud exec space ') as folder:
            service=TaskService();client=FakeClient(service);api=HostAPI();api._clients['test']=client
            source="import json,sys;print(json.dumps({'value':'中文 空格','args':sys.argv[1:]},ensure_ascii=False))"
            command=shlex.quote(sys.executable)+' -c '+shlex.quote(source)+' '+shlex.quote('')+' '+shlex.quote('a b')
            result=await asyncio.wait_for(api._exec_command('test',command,folder),5)
            self.assertEqual(result['exit_code'],0,result)
            self.assertEqual(json.loads(result['stdout']),{'value':'中文 空格','args':['','a b']})
    async def test_real_shell_redirection(self):
        with tempfile.TemporaryDirectory() as folder:
            api=HostAPI();api._clients['test']=FakeClient(TaskService())
            result=await asyncio.wait_for(api._exec_command('test','printf "a b" > "test file.txt" && cat "test file.txt"',folder),5)
            self.assertEqual(result['exit_code'],0,result)
            self.assertEqual(result['stdout'],'a b')
            self.assertEqual((Path(folder)/'test file.txt').read_text(),'a b')


if __name__=='__main__': unittest.main()
