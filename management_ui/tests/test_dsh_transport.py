import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
from cloud_pc.host_program.dsh_transport import DshTransport

class Response(io.BytesIO):
    def __enter__(self):return self
    def __exit__(self,*args):self.close()

class TransportTests(unittest.TestCase):
    def test_modern_list_envelope(self):
        transport=DshTransport('http://127.0.0.1:3080',{})
        transport.modern=True
        with patch.object(transport.opener,'open',return_value=Response(b'{"result":{"ok":true,"value":{}}}')) as open_:
            transport.rpc('session.list',{},'r')
            req=open_.call_args.args[0];body=json.loads(req.data)
            self.assertTrue(req.full_url.endswith('/api/session/list'))
            self.assertEqual(body['payload'],{'args':{'_request':{}}})

    def test_401_only_retries_after_auth_with_stable_request_id(self):
        transport=DshTransport('http://127.0.0.1:3080',{})
        def login():transport.modern=True
        rejected=HTTPError('http://127.0.0.1:3080',401,'Unauthorized',{},io.BytesIO())
        with patch.object(transport,'login',side_effect=login),patch.object(transport.opener,'open',side_effect=[rejected,Response(b'{}')]) as open_:
            transport.rpc('session.prompt',{'sessionId':'s'},'same-id')
            bodies=[json.loads(c.args[0].data) for c in open_.call_args_list]
            self.assertEqual(bodies[0]['rpcId'],bodies[1]['rpcId'])
            self.assertEqual(bodies[1]['payload']['args']['request']['requestId'],'same-id')

    def test_server_failure_is_not_replayed(self):
        transport=DshTransport('http://127.0.0.1:3080',{})
        error=HTTPError('http://127.0.0.1:3080',500,'Failure',{},io.BytesIO(b'private upstream body'))
        with patch.object(transport.opener,'open',side_effect=error) as open_:
            with self.assertRaisesRegex(RuntimeError,'HTTP 500') as result:
                transport.rpc('session.prompt',{},'r')
            self.assertEqual(open_.call_count,1)
            self.assertNotIn('private',str(result.exception))

    def test_connection_failure_is_not_replayed(self):
        transport=DshTransport('http://127.0.0.1:3080',{})
        with patch.object(transport.opener,'open',side_effect=URLError('disconnected')) as open_:
            with self.assertRaises(URLError):transport.rpc('session.prompt',{},'r')
            self.assertEqual(open_.call_count,1)

if __name__=='__main__':unittest.main()
