"""Host-owned remote control sessions: JSON control, CLDB video relay."""
import asyncio
import json
import logging
import os
import threading
from pathlib import Path
import secrets
import time
from cloud_pc.shared_components.remote_control.source import RemoteSource
from cloud_pc.host_program.device_transport import open_tunnel
from common.binary import close_writer
from common.async_compat import to_thread

LOG=logging.getLogger('cloud.remote.host')
REQUEST,RESULT=0x0A01,0x0A81


class RemoteControls:
    def __init__(self,api):
        self.api=api
        store=getattr(api,'config_store',None)
        settings=store.load() if store else {}
        cfg=settings.get('remote_control',{}) if isinstance(settings,dict) else {}
        self.source=RemoteSource(cfg.get('display'),cfg.get('ffmpeg'))
        apps_file=cfg.get('apps_file')
        if apps_file:
            from common.portable_config import program_directory
            base=store.path.parent if store and isinstance(getattr(store,'path',None),Path) else program_directory()
            self.source.apps_path=str(base / apps_file)
        if cfg.get('xauthority'):
            self.source.env['XAUTHORITY']=cfg['xauthority'];self.source.auth_override=cfg['xauthority']
        self.source.env['CLOUD_REMOTE_GPU']=str(cfg.get('gpu',0))
        self.source.env['CLOUD_REMOTE_BITRATE']=str(cfg.get('bitrate',3000000))
        self.sessions={};self.lock=asyncio.Lock()
    async def request(self,body,owner,receiver=None):
        action=body.get('action')
        target=body.get('target','host');remote=None
        if action in ('list','start') and target=='host' and os.name=='nt':
            from cloud_pc.host_program.windows_remote import WindowsRemote
            if not hasattr(self,'windows_server'):
                from cloud_pc.shared_components.remote_control.windows_probe import start_server
                self.windows_server=start_server(self.source.ffmpeg,self.source.apps_path,port=0)
                threading.Thread(target=self.windows_server.serve_forever,daemon=True).start()
            remote=WindowsRemote(port=self.windows_server.server_port)
        if action in ('list','start') and target!='host':
            from cloud_pc.host_program.windows_remote import WindowsRemote
            client=getattr(self.api,'_clients',{}).get(target)
            if not client or not client.is_connected:raise ValueError('Windows从机未连接')
            remote=WindowsRemote(client)
        if action=='list':return await remote.request({'action':'list'}) if remote else await to_thread(self.source.windows)
        if action=='start':
            if receiver is None:raise ValueError('请通过本机从机连接管理界面以建立二进制视频回传')
            if 'remote_video_receiver_v1' not in receiver.capabilities:raise ValueError('请将安卓从机更新到1.0.7或更新版本')
            async with self.lock:
                for existing,record in list(self.sessions.items()):
                    if record['owner']!=owner:await self.stop(existing)
                if self.sessions:raise ValueError('已有活动远控会话')
                sid=secrets.token_hex(16);source=None;sink=None;writer=None;dest=None;input_writers=[];input_links=None
                try:
                    sink=await self.api.request(receiver.slave_id,REQUEST,{'action':'receive','session_id':sid},RESULT,timeout=8)
                    if not sink.get('ok'):raise RuntimeError(sink.get('error','接收端未就绪，请更新从机'))
                    if remote:
                        source=await remote.request({'action':'start','window_id':body['window_id']})
                        if remote.client and 'peer_bridge_v1' in remote.client.capabilities:
                            direct=await self._start_direct(remote,receiver,source,sink,sid,owner,body)
                            if direct is not None:return direct
                        reader,writer,_=await remote.http('/video/'+source['session_id'])
                    else:
                        source=await to_thread(self.source.start,body['window_id'],owner)
                        reader,writer=await asyncio.open_connection('127.0.0.1',source['port'])
                        writer.write((source['token']+'\n').encode());await writer.drain()
                    _,dest=await open_tunnel(receiver,'127.0.0.1',sink['port'])
                    dest.write(('POST /feed/'+sink['token']+' HTTP/1.1\r\nHost: localhost\r\n\r\n').encode());await dest.drain()
                    if remote and body.get('input_stream') is True and source.get('input_stream') and 'remote_input_stream_v1' in receiver.capabilities:
                        phone_in,phone_out=await open_tunnel(receiver,'127.0.0.1',sink['port']);input_writers.append(phone_out)
                        phone_out.write(('POST /input-feed/'+sink['token']+' HTTP/1.1\r\nHost: localhost\r\n\r\n').encode());await phone_out.drain()
                        header=await asyncio.wait_for(phone_in.readuntil(b'\r\n\r\n'),10)
                        if not header.startswith(b'HTTP/1.1 200'):raise RuntimeError('Input relay rejected connection')
                        win_in,win_out,_=await remote.http('/control/'+source['session_id']);input_writers.append(win_out)
                        input_links=(phone_in,phone_out,win_in,win_out)
                    session={'remote':remote,'owner':owner,'source':source['session_id'],'receiver':receiver,'writer':writer,'dest':dest,'task':None,'input_tasks':[],'input_writers':input_writers}
                    self.sessions[sid]=session
                    session['task']=asyncio.create_task(self._video(sid,reader,dest))
                    if input_links:
                        pi,po,wi,wo=input_links
                        session['input_tasks']=[asyncio.create_task(self._input_up(sid,pi,wo)),asyncio.create_task(self._input_down(sid,wi,po))]
                    self.api.activity.record(receiver.host_ip,'软件串流远控',body['window_id'])
                    return {'ok':True,'session_id':sid,'video_url':sink['video_url'],'width':source['width'],'height':source['height'],'fps':source.get('fps',30),'codec':source.get('codec','hevc'),'input_extensions':source.get('input_extensions',[]),**({'input_url':sink['input_url']} if input_links else {})}
                except BaseException:
                    for input_writer in input_writers:await close_writer(input_writer)
                    if writer:await close_writer(writer)
                    if dest:await close_writer(dest)
                    if source:
                        if remote:await remote.request({'action':'stop','session_id':source['session_id']})
                        else:await to_thread(self.source.stop,source['session_id'],owner)
                    if sink:
                        try:await self.api.request(receiver.slave_id,REQUEST,{'action':'receive_stop','session_id':sid},RESULT,timeout=3)
                        except Exception:pass
                    raise
        sid=body.get('session_id');s=self.sessions.get(sid)
        if not s or s['owner']!=owner:raise ValueError('远控会话已结束或已失效')
        if action=='input':
            if s.get('remote'):
                try:return await s['remote'].request({'action':'input','session_id':s['source'],'events':body.get('events',[])})
                except Exception as exc:
                    LOG.warning('remote_input_failed session=%s event_types=%s reason=%s',sid,[e.get('type') for e in body.get('events',[])],str(exc));raise
            return await to_thread(self.source.input,s['source'],owner,body.get('events',[]))
        if action=='stop':await self.stop(sid);return {'ok':True}
        raise ValueError('不支持的远控操作')
    async def _start_direct(self,remote,receiver,source,sink,sid,owner,body):
        peers=self.api.hotspot_peers
        check=await peers.check(remote.client.slave_id,receiver.slave_id)
        if not check['eligible']:
            LOG.info('remote_route host_relay reason=%s',check['reason']);return None
        route=check['route'];grants=[];started=[]
        use_input=body.get('input_stream') is True and source.get('input_stream') and 'remote_input_stream_v1' in receiver.capabilities
        try:
            for kind in (['video','input'] if use_input else ['video']):
                grant=await peers.command(receiver,{'operation':'authorize','peer_ip':route['source_ip'],'kind':'tunnel','request':{'operation':'tunnel','device':{'host':'127.0.0.1','port':sink['port']}}})
                grants.append(grant['grant_id'])
                control=kind=='input'
                await peers.command(remote.client,{'operation':'bridge_start','grant':grant,'peer_ip':route['target_ip'],'peer_port':check['target_network']['listen_port'],'local_ip':route['source_ip'],'device':{'host':'127.0.0.1','port':19529},'local_preface':'GET /'+('control' if control else 'video')+'/'+source['session_id']+' HTTP/1.1\r\nHost: localhost\r\n\r\n','peer_preface':'POST /'+('input-feed' if control else 'feed')+'/'+sink['token']+' HTTP/1.1\r\nHost: localhost\r\n\r\n','local_http':True,'peer_http':control,'duplex':control})
                started.append(grant['grant_id'])
            session={'remote':remote,'owner':owner,'source':source['session_id'],'receiver':receiver,'writer':None,'dest':None,'task':None,'input_tasks':[],'input_writers':[],'peer_grants':grants}
            self.sessions[sid]=session
            session['task']=asyncio.create_task(self._watch_direct(sid))
            LOG.info('remote_route peer_direct session=%s source=%s receiver=%s video=true input=%s',sid,route['source_ip'],route['target_ip'],use_input)
            self.api.activity.record(receiver.host_ip,'从机直连串流',body['window_id'])
            return {'ok':True,'route':'peer_direct','session_id':sid,'video_url':sink['video_url'],'width':source['width'],'height':source['height'],'fps':source.get('fps',30),'codec':source.get('codec','hevc'),'input_extensions':source.get('input_extensions',[]),**({'input_url':sink['input_url']} if use_input else {})}
        except BaseException:
            await asyncio.gather(*(peers.command(remote.client,{'operation':'bridge_stop','grant_id':g},timeout=3) for g in grants),*(peers.command(receiver,{'operation':'revoke','grant_id':g},timeout=3) for g in grants),return_exceptions=True)
            raise
    async def _watch_direct(self,sid):
        try:
            while sid in self.sessions:
                await asyncio.sleep(3)
                record=self.sessions.get(sid)
                if not record:return
                management=getattr(self.api,'management',None)
                if not management or not management.owner or not record['owner'].endswith(':'+management.owner['session_id']):return
                for grant in record['peer_grants']:
                    state=await self.api.hotspot_peers.command(record['remote'].client,{'operation':'bridge_status','grant_id':grant},timeout=5)
                    if not state.get('running'):return
        except Exception as exc:LOG.warning('remote_peer_monitor_closed session=%s reason=%s',sid,type(exc).__name__)
        finally:await self.stop(sid)
    async def _input_up(self,sid,reader,writer):
        count=0
        try:
            while True:
                raw=await asyncio.wait_for(reader.readline(),10)
                if not raw:break
                if len(raw)>65536 or not raw.endswith(b'\n'):raise ValueError('Input packet exceeds limit')
                begin=time.monotonic();packet=json.loads(raw)
                record=self.sessions.get(sid);owner=getattr(self.api,'management',None)
                if not record or not owner or not owner.owner or not record['owner'].endswith(':'+owner.owner['session_id']):break
                trace=packet.setdefault('trace',{});trace['host_received_wall_ms']=time.time()*1000
                trace['host_forward_ms']=round((time.monotonic()-begin)*1000,3)
                encoded=(json.dumps(packet,separators=(',',':'))+'\n').encode()
                if len(encoded)>65536:raise ValueError('Input packet exceeds limit')
                writer.write(encoded);await asyncio.wait_for(writer.drain(),2);count+=1
                if count%50==1:LOG.info('remote_input_stream session=%s seq=%s host_forward_ms=%.3f',sid,packet.get('seq'),(time.monotonic()-begin)*1000)
        except Exception as ex:LOG.warning('remote_input_up_closed session=%s reason=%s',sid,str(ex))
        finally:await self.stop(sid)
    async def _input_down(self,sid,reader,writer):
        try:
            while True:
                raw=await asyncio.wait_for(reader.readline(),10)
                if not raw:break
                if len(raw)>65536 or not raw.endswith(b'\n'):raise ValueError('Input reply exceeds limit')
                writer.write(raw);await asyncio.wait_for(writer.drain(),2)
        except Exception as ex:LOG.warning('remote_input_down_closed session=%s reason=%s',sid,str(ex))
        finally:await self.stop(sid)
    async def _video(self,sid,reader,dest):
        since=time.monotonic();byte_count=0;chunks=0;drain_sum=0;drain_max=0
        try:
            while True:
                chunk=await asyncio.wait_for(reader.read(65536),10)
                if not chunk:
                    LOG.warning('remote_video source_eof session=%s',sid);break
                record=self.sessions.get(sid);owner=getattr(self.api,'management',None)
                if not record or not owner or not owner.owner or not record['owner'].endswith(':'+owner.owner['session_id']):
                    LOG.warning('remote_video owner_changed session=%s',sid);break
                begin=time.monotonic();dest.write(chunk);await asyncio.wait_for(dest.drain(),5)
                duration=(time.monotonic()-begin)*1000;byte_count+=len(chunk);chunks+=1;drain_sum+=duration;drain_max=max(drain_max,duration)
                now=time.monotonic()
                if now-since>=5:
                    LOG.info('remote_relay_stats session=%s bytes=%s rate_kbps=%.1f drain_avg_ms=%.3f drain_max_ms=%.3f user_queue_bytes=%s',sid,byte_count,byte_count*8/(now-since)/1000,drain_sum/chunks,drain_max,dest.transport.get_write_buffer_size())
                    since=now;byte_count=chunks=0;drain_sum=drain_max=0
        except Exception as exc:LOG.info('remote_video ended session=%s reason=%s',sid,type(exc).__name__)
        finally:await self.stop(sid)
    async def stop(self,sid):
        s=self.sessions.pop(sid,None)
        if not s:return
        LOG.info('remote_session_stop session=%s caller=%s',sid,asyncio.current_task().get_name())
        task=s['task']
        if task and task is not asyncio.current_task():
            task.cancel();await asyncio.gather(task,return_exceptions=True)
        input_tasks=s.get('input_tasks',[])
        for t in input_tasks:
            if t is not asyncio.current_task():t.cancel()
        if input_tasks:await asyncio.gather(*(t for t in input_tasks if t is not asyncio.current_task()),return_exceptions=True)
        for w in s.get('input_writers',[]):await close_writer(w)
        if s.get('peer_grants'):
            peers=self.api.hotspot_peers
            await asyncio.gather(*(peers.command(s['remote'].client,{'operation':'bridge_stop','grant_id':g},timeout=3) for g in s['peer_grants']),*(peers.command(s['receiver'],{'operation':'revoke','grant_id':g},timeout=3) for g in s['peer_grants']),return_exceptions=True)
        if s.get('remote'):
            try:await s['remote'].request({'action':'stop','session_id':s['source']})
            except Exception:pass
        else:await to_thread(self.source.stop,s['source'],s['owner'])
        if s['writer']:await close_writer(s['writer'])
        if s['dest']:await close_writer(s['dest'])
        try:await self.api.request(s['receiver'].slave_id,REQUEST,{'action':'receive_stop','session_id':sid},RESULT,timeout=3)
        except Exception:pass
    async def close(self):
        for sid in list(self.sessions):await self.stop(sid)
        if hasattr(self,'windows_server'):
            await to_thread(self.windows_server.shutdown)
            self.windows_server.server_close()
