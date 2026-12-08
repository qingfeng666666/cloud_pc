"""Host-owned device capture over a generic, allowlisted slave TCP tunnel."""
import asyncio
import copy
from collections import deque
import ipaddress
import logging
import re
import time
from pathlib import Path
from cloud_pc.host_program.device_transport import open_tunnel,DevicePeer

LOG=logging.getLogger('cloud.host.routed_capture')

class RoutedCapture:
    def __init__(self,api,settings=()):
        self.api=api;self.devices={};self.tasks=[]
        from cloud_pc.host_program.alxr_management import AlxrManagement
        self.management_ui=AlxrManagement(api)
        for config in settings:
            sid=config['id']
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',sid):raise ValueError('Invalid routed device id')
            ipaddress.IPv4Address(config['host'])
            if config.get('kind')!='alxr_cldc':raise ValueError('Unsupported routed device kind')
            self.devices[sid]={'config':dict(config),'name':config.get('name',sid),
                'connected':False,'active':False,'capturing':False,'screen':None,
                'audio':deque(maxlen=8),'ready':asyncio.Event(),'error':'','dropped_audio':0,'epoch':0,
                'peer':None,'connect_lock':asyncio.Lock()}

    def listing(self):
        return [{'id':sid,'name':d['name'],'address':d['config']['host']+':'+str(d['config'].get('port',9531)),
                 'host':d['config']['host'],'port':d['config'].get('port',9531),
                 'connected':d['connected'],'active':d['active'],'capturing':d['capturing'],
                 'via':d['config']['via'],'capabilities':['alxr_capture_v1','runtime_snapshot_stream_v1'],
                 'operations':['active','state','snapshot','voice_wait','reply','rpc'],
                 'error':d['error']} for sid,d in self.devices.items()]

    def start(self):
        async def bootstrap(sid):
            for attempt in range(3):
                if sid not in self.devices:return
                try:
                    result=await self.connect(sid)
                    if result.get('connected'):return
                except (ConnectionError,RuntimeError,ValueError) as exc:
                    self.devices[sid]['error']=str(exc)
                await asyncio.sleep(3*(attempt+1))
            LOG.warning('routed device connection attempts ended id=%s; manual connect available',sid)
        for sid in self.devices:
            task=asyncio.create_task(bootstrap(sid));task.bootstrap_id=sid;self.tasks.append(task)

    async def remote(self,d,body):
        cfg=d['config'];action=body['action']
        if action=='connect':
            async with d['connect_lock']:
                if d['peer'] and not d['peer'].closed:
                    return {'ok':True,'connected':True,'active':d['active'],'name':d['name'],'host':cfg['host']}
                clients=[c for c in self.api._clients.values() if c.address==cfg['via']]
                if len(clients)!=1 or not clients[0].is_connected:raise ConnectionError('中转从机未连接')
                token_file=cfg.get('token_file')
                if not token_file:raise ValueError('设备认证 token_file 未配置')
                token=Path(token_file).read_text(encoding='utf-8').strip()
                if not token:raise ValueError('设备认证文件为空')
                reader,writer=await open_tunnel(clients[0],cfg['host'],cfg.get('port',9531))
                def disconnected():
                    if d['peer'] is not None and d['peer'] is not peer:return
                    self.management_ui.stop(d)
                    d.update(connected=False,active=False,capturing=False,peer=None,error='设备连接已断开')
                    d['ready'].set()
                peer=DevicePeer(reader,writer,lambda kind,message:self.observe(d,kind,message),disconnected)
                try:
                    hello=await peer.handshake({'host_name':'Host','token':token})
                except BaseException:
                    await peer.close();raise
                d['peer']=peer;d['error']=''
                d['capabilities']=hello.get('capabilities',[])
                self.management_ui.opened(d)
                return {'ok':True,'connected':True,'active':False,'name':hello.get('slave_name',d['name']),'host':cfg['host']}
        peer=d['peer']
        if action=='disconnect':
            if peer:await peer.close()
            return {'ok':True,'connected':False}
        if peer is None or peer.closed:raise ConnectionError('设备未连接')
        if action=='active':return await peer.request(0x0302,0x0382,{'enabled':body['enabled']})
        if action=='reply':return await peer.request(0x0305,0x0385,{'text':body['text']})
        if action=='control':return await peer.request(0x0501,0x0581,body['command'])
        raise ValueError('Unsupported device operation')

    def observe(self,d,kind,body):
        if kind==0x0306:
            self.management_ui.observe(d,body)
            return
        if kind in (0x0382,0x0385):
            if 'active' in body:d['active']=bool(body['active'])
            d['capturing']=bool(body.get('capturing',d['capturing']))
            return
        if kind!=0x0303 or not d['active']:return
        if body.get('kind')=='screen':
            d['screen']=body;d['capturing']=True
        elif body.get('kind')=='audio':
            if len(d['audio'])>=d['audio'].maxlen:d['dropped_audio']+=1
            else:
                frame={'sequence':body['sequence'],'received_at':time.time(),'audio_data':body['data']}
                if body.get('paired_capture_version')==1:
                    # The device froze this pair. Never attach the host's latest
                    # screen, which may belong to a later instant or utterance.
                    for key in ('paired_capture_version','image_data','frame_metadata','audio_start_ms','audio_end_ms','pairing'):
                        if key in body:frame[key]=copy.deepcopy(body[key])
                    if 'image_data' in body:frame['captured_at_ms']=body.get('image_captured_at_ms')
                else:frame['pairing']='unpaired_audio_no_image_substitution'
                d['audio'].append(frame)
            d['ready'].set()

    async def connect(self,sid):
        d=self.devices[sid]
        if d['connected']:return {'ok':True,'connected':True,'active':d['active'],'name':d['name'],'host':d['config']['host']}
        result=await self.remote(d,{'action':'connect'})
        if result.get('connected') and result.get('host')!=d['config']['host']:
            raise ValueError('Windows 中转目标与主机配置不一致，未启用采集')
        if result.get('connected') and result.get('active'):
            stopped=await self.remote(d,{'action':'active','enabled':False})
            if not stopped.get('ok'):raise RuntimeError('重连后无法确认停止采集，未接管活动状态')
            result=dict(result,active=False)
        d['connected']=bool(result.get('connected'));d['active']=bool(result.get('active'))
        d['name']=result.get('name',d['name']);d['error']=result.get('error','')
        return result


    async def route(self,sid,action,body):
        d=self.devices[sid]
        if action=='connect':return await self.connect(sid)
        if action=='state':return next(x for x in self.listing() if x['id']==sid)
        if action=='active':
            enabled=body.get('enabled')
            if not isinstance(enabled,bool):raise ValueError('enabled 必须是布尔值')
            d['epoch']+=1
            result=await self.remote(d,{'action':'active','enabled':enabled})
            if result.get('ok'):
                d['active']=enabled;d['capturing']=enabled and bool(result.get('capturing'))
                if not enabled:d['audio'].clear();d['screen']=None
                self.api.activity.record(d['config']['host'],'设置活动设备' if enabled else '取消活动设备','完成')
            return result
        if action=='snapshot':return {'ok':bool(d['screen']),'snapshot':d['screen'],'active':d['active']}
        if action=='voice_wait':
            if not d['audio']:
                d['ready'].clear()
                try:await asyncio.wait_for(d['ready'].wait(),12)
                except asyncio.TimeoutError:pass
            return {'ok':True,'frame':d['audio'].popleft()} if d['audio'] else {'ok':True,'pending':True}
        if action=='reply':return await self.remote(d,{'action':'reply','text':body.get('text')})
        if action=='rpc':
            if body.get('operation')!='control.command':
                return {'ok':False,'error':'Unsupported RPC operation','operations':['control.command']}
            command=body.get('payload')
            if not isinstance(command,dict) or not isinstance(command.get('action'),str) or not command['action']:
                raise ValueError('control.command payload requires action')
            return await self.remote(d,{'action':'control','command':dict(command)})
        return {'ok':False,'error':'该设备不支持此操作','operations':['connect','active','state','snapshot','voice_wait','reply']}

    async def close(self):
        await self.management_ui.close()
        # Cancellation of collection alone must not leave a microphone active.
        for d in self.devices.values():
            if d['connected'] and d['active']:
                try:await self.remote(d,{'action':'active','enabled':False})
                except Exception:LOG.warning('could not confirm routed capture shutdown')
            if d['peer']:await d['peer'].close()
        for task in self.tasks:task.cancel()
        await asyncio.gather(*self.tasks,return_exceptions=True)

    async def remove(self,sid):
        d=self.devices[sid]
        if d['connected']:
            result=await self.remote(d,{'action':'disconnect'})
            if not result.get('ok'):raise RuntimeError('无法确认断开该设备，未移除配置')
        tasks=[t for t in self.tasks if getattr(t,'device_id',None)==sid or getattr(t,'bootstrap_id',None)==sid]
        for task in tasks:task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        self.devices.pop(sid,None)
