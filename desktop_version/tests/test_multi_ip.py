import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT.parent),str(ROOT/'shared_components'),str(ROOT/'desktop_version')]
from common.slave_targets import normalize_targets
from common.portable_config import ConfigStore
from common.protocol import MessageReader,pack_message
from common.binary import BinaryService
from host.main import create_clients
from host.api_server import HostAPI
from slave.connection import SlaveServer
from slave.file_service import FileService
from cloud_pc.host_program.binary_transfer import BinaryTransfers

class MultiIpTests(unittest.IsolatedAsyncioTestCase):
    async def test_handshake_failure_falls_back_and_keeps_one_device(self):
        async def bad(r,w):
            await MessageReader(r).read_one();w.write(pack_message(0x00ff,{}));await w.drain();w.close()
        async def good(r,w):
            await MessageReader(r).read_one();w.write(pack_message(2,{'slave_name':'Phone','capabilities':[]}));await w.drain();await r.read();w.close()
        a=await asyncio.start_server(bad,'127.0.0.1',0);b=await asyncio.start_server(good,'127.0.0.1',0)
        cfg=[{'name':'phone','ips':[f"127.0.0.1:{a.sockets[0].getsockname()[1]}",f"127.0.0.1:{b.sockets[0].getsockname()[1]}"]}]
        clients=create_clients(cfg);c=clients[0]
        try:
            self.assertTrue(await c.connect());self.assertEqual(c.port,b.sockets[0].getsockname()[1]);self.assertEqual(len(clients),1)
            self.assertTrue(await c.connect());self.assertEqual(c.slave_id,create_clients(cfg)[0].slave_id)
            api=HostAPI();api._clients[c.slave_id]=c;row=api.slave_list()['slaves'][0];self.assertEqual(len(row['ips']),2)
        finally:
            await c.disconnect();a.close();b.close();await a.wait_closed();await b.wait_closed()

    def test_config_validation_and_same_ip_different_routes(self):
        cfg=[{'name':'a','host':'10.0.0.5'},{'name':'b','host':'10.0.0.6'},
             {'name':'c','ips':[{'host':'192.168.1.2','via':'a'}]},
             {'name':'d','ips':[{'host':'192.168.1.2','via':'b'}]}]
        self.assertEqual(len(normalize_targets(cfg)),4)
        for bad in [[{'name':'a','ips':[]}],[{'name':'a','ips':[{'host':'1.2.3.4','via':'missing'}]}],
                    [{'name':'a','ips':[{'host':'1.2.3.4','via':'b'}]},{'name':'b','ips':[{'host':'1.2.3.5','via':'a'}]}]]:
            with self.assertRaises(ValueError):normalize_targets(bad)
        with tempfile.TemporaryDirectory() as tmp:
            store=ConfigStore('host',Path(tmp)/'host.json');store.update({'slaves':cfg});self.assertEqual(store.load()['slaves'],cfg)

    async def test_tunnel_control_and_binary_use_selected_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            servers=[];slaves=[];clients=[];loops=[]
            try:
                for name in ['bridge','phone']:
                    root=Path(tmp)/name;root.mkdir();(root/'proof.txt').write_text('routed binary payload')
                    slave=SlaveServer(allowed_hosts=['127.0.0.1']);slave.file_service=FileService(str(root));slave.binary=BinaryService(slave.file_service);slave._running=True
                    server=await asyncio.start_server(slave._handle_connection,'127.0.0.1',0);servers.append(server);slaves.append(slave)
                bp,pp=[s.sockets[0].getsockname()[1] for s in servers]
                slaves[0].binary.devices.add(f'127.0.0.1:{pp}')
                clients=create_clients([{'name':'bridge','host':'127.0.0.1','port':bp},{'name':'phone','ips':[{'host':'127.0.0.1','port':pp,'via':'bridge'}]}])
                for c in clients:
                    self.assertTrue(await c.connect());c._running=True;loops.append(asyncio.create_task(c._message_loop()))
                manager=BinaryTransfers({c.slave_id:c for c in clients});dest=Path(tmp)/'received.txt'
                result=manager.start(clients[1].slave_id,{'operation':'download','path':'proof.txt','local_path':str(dest)})
                await asyncio.wait_for(manager.tasks[result['transfer_id']],5)
                self.assertEqual(manager.jobs[result['transfer_id']]['stage'],'completed');self.assertEqual(dest.read_text(),'routed binary payload')
            finally:
                for c in reversed(clients):await c.disconnect()
                for task in loops:task.cancel()
                await asyncio.gather(*loops,return_exceptions=True)
                for server in servers:server.close();await server.wait_closed()


if __name__=='__main__':unittest.main()
