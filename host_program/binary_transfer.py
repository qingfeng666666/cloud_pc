"""Host-owned binary jobs: file upload/download, slave relay and device next hop."""
import asyncio
import logging
import os
import uuid
from common.binary import (CAPABILITY, PREPARE, RESULT, ACK, DATA, END, file_info,
    open_data, send_file, receive_file, read_frame, write_frame, close_writer)

LOG=logging.getLogger('cloud.host.binary')

async def prepare(client,body):
    if not client.is_connected or CAPABILITY not in client.capabilities:
        raise ConnectionError('Target is offline or does not support binary_transfer_v1')
    rid=uuid.uuid4().hex;future=asyncio.get_running_loop().create_future()
    async def receive(reply):
        if reply.get('request_id')==rid and not future.done():future.set_result(reply)
    unsubscribe=client.subscribe(RESULT,receive)
    try:
        await client.send(PREPARE,dict(body,request_id=rid))
        result=await asyncio.wait_for(future,60)
        if not result.get('ok'):raise RuntimeError(result.get('error','Transfer rejected'))
        return result
    finally:unsubscribe()

class BinaryTransfers:
    def __init__(self,clients,peer=None):self.clients=clients;self.jobs={};self.tasks={};self.peer=peer
    def start(self,target_id,body):
        if sum(not t.done() for t in self.tasks.values())>=4:raise ValueError('Four binary jobs already running')
        if body.get('operation') not in ('upload','download','relay'):raise ValueError('Invalid binary operation')
        if target_id not in self.clients:raise ValueError('Unknown target slave')
        while len(self.jobs)>=32:
            old=next((k for k in self.jobs if self.tasks[k].done()),None)
            if old is None:raise ValueError('Binary job history full')
            self.jobs.pop(old);self.tasks.pop(old)
        job=uuid.uuid4().hex
        self.jobs[job]={'ok':True,'transfer_id':job,'stage':'preparing','target_id':target_id}
        self.tasks[job]=asyncio.create_task(self.run(job,target_id,dict(body)))
        return dict(self.jobs[job])
    def status(self,job):return dict(self.jobs.get(job,{'ok':False,'error':'Unknown transfer'}))
    def cancel(self,job):
        if job not in self.tasks:raise ValueError('Unknown transfer')
        if not self.tasks[job].done():self.jobs[job].update(ok=False,stage='cancelled',error='Cancellation requested; commit may already have occurred')
        self.tasks[job].cancel();return {'ok':True,'transfer_id':job,'message':'Cancellation requested; a committed file is not rolled back'}
    async def close(self):
        for task in self.tasks.values():task.cancel()
        await asyncio.gather(*self.tasks.values(),return_exceptions=True)
    async def run(self,job,target_id,body):
        connections=[];state=self.jobs[job];target=self.clients[target_id]
        try:
            operation=body['operation'];path=body['path']
            route=body.get('route','auto')
            if route not in ('auto','host','direct'):raise ValueError('route must be auto, host or direct')
            if operation=='relay' and route!='host' and self.peer:
                result=await self.peer.execute({'operation':'transfer','source_id':body['source_id'],'target_id':target_id,
                                                'source_path':body['source_path'],'path':path,'overwrite':body.get('overwrite',False)})
                if not result.get('not_eligible'):
                    if not result.get('ok'):raise RuntimeError(result.get('error','Peer transfer failed'))
                    state.update(stage='completed',size=result['size'],sha256=result['sha256'],route='peer_direct');return
                if route=='direct':raise RuntimeError(result['error'])
            elif operation=='relay' and route=='direct':raise ValueError('Peer coordinator unavailable')
            state['route']='host_relay' 
            if operation=='download':
                ticket=await prepare(target,{'operation':'get','path':path})
                reader,writer=await open_data(target.host_ip,target.port,ticket['ticket'],connector=getattr(target,'open_transport',None));connections.append(writer)
                state.update(stage='transferring',size=ticket['size'])
                result=await receive_file(reader,writer,os.path.abspath(body['local_path']),ticket,bool(body.get('overwrite',False)))
            else:
                source_reader=source_writer=None
                if operation=='upload':info=await asyncio.to_thread(file_info,body['local_path'])
                else:
                    source=self.clients[body['source_id']]
                    info=await prepare(source,{'operation':'get','path':body['source_path']})
                request={'operation':'put','path':path,'size':info['size'],'sha256':info['sha256'],
                         'overwrite':bool(body.get('overwrite',False))}
                if body.get('device'):request['device']=body['device']
                ticket=await prepare(target,request)
                reader,writer=await open_data(target.host_ip,target.port,ticket['ticket'],connector=getattr(target,'open_transport',None));connections.append(writer)
                state.update(stage='transferring',size=info['size'])
                if operation=='upload':result=await send_file(reader,writer,body['local_path'],info)
                else:
                    source_reader,source_writer=await open_data(source.host_ip,source.port,info['ticket'],connector=getattr(source,'open_transport',None));connections.append(source_writer)
                    while True:
                        kind,offset,data=await read_frame(source_reader)
                        if kind not in (DATA,END):raise ValueError('Unexpected relay frame')
                        await write_frame(writer,kind,offset,data)
                        if kind==END:break
                    kind,offset,data=await read_frame(reader)
                    if kind!=ACK:raise ValueError('Missing final receiver acknowledgment')
                    import json
                    result=json.loads(data)
                    if not result.get('ok') or result.get('sha256')!=info['sha256'] or result.get('size')!=info['size']:
                        raise IOError('Final receiver integrity confirmation failed')
                    await write_frame(source_writer,ACK,offset,data)
            state.update(stage='completed',size=result['size'],sha256=result['sha256'])
            LOG.info('binary_complete id=%s target=%s operation=%s size=%s',job,target.address,operation,result['size'])
        except asyncio.CancelledError:
            state.update(ok=False,stage='cancelled',error='Cancelled; final commit may already have occurred')
        except Exception as exc:
            state.update(ok=False,stage='failed',error=str(exc)[:240])
            LOG.warning('binary_failed id=%s target=%s type=%s',job,target.address,type(exc).__name__)
        finally:
            for writer in connections:await close_writer(writer)
