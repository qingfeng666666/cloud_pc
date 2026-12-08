"""Bounded host-side DSH conversation cache, fed by the native event stream.

UI reads never wait for DSH HTTP. History is loaded once on selection and
resynchronized after an event-stream reconnect/gap. No prompts are replayed.
"""
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
import base64
import hashlib
import json
import logging
import os
import socket
import struct
import threading
import time
from urllib.parse import urlsplit

LOG=logging.getLogger('cloud.host.dsh')

class EventStream:
    def __init__(self,url,stop,headers=None,route='/api/events.mux'):
        p=urlsplit(url)
        if p.hostname not in {'127.0.0.1','localhost','::1'}:raise ValueError('DSH events must be local')
        self.stop=stop;self.sock=socket.create_connection((p.hostname,p.port or 80),timeout=5)
        self.buffer=bytearray();self.deadline=time.monotonic()+5;self.send_lock=threading.Lock()
        try:
            key=base64.b64encode(os.urandom(16)).decode()
            host=('['+p.hostname+']' if ':' in p.hostname else p.hostname)+':'+str(p.port or 80)
            extra=''.join(k+': '+v+'\r\n' for k,v in (headers or {}).items())
            self.sock.sendall(('GET '+route+' HTTP/1.1\r\nHost: '+host+'\r\nOrigin: http://'+host+
                '\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: '+key+'\r\n'+extra+'\r\n').encode())
            raw=bytearray()
            while not raw.endswith(b'\r\n\r\n'):
                raw.extend(self.exact(1))
                if len(raw)>16384:raise ValueError('DSH handshake too large')
            if not raw.startswith(b'HTTP/1.1 101 '):raise ConnectionError('DSH event upgrade refused')
            expected=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            fields={k.lower():v.strip() for k,v in (line.split(':',1) for line in raw.decode().split('\r\n')[1:] if ':' in line)}
            if fields.get('sec-websocket-accept')!=expected:raise ValueError('Invalid DSH event handshake')
            self.deadline=None
        except BaseException:self.close();raise

    def exact(self,n):
        while len(self.buffer)<n:
            if self.stop.is_set():raise ConnectionAbortedError('DSH cache stopped')
            if self.deadline and time.monotonic()>self.deadline:raise TimeoutError('DSH event handshake timeout')
            self.sock.settimeout(1)
            try:data=self.sock.recv(min(65536,max(1,n-len(self.buffer))))
            except socket.timeout:continue
            if not data:raise ConnectionError('DSH event stream closed')
            self.buffer.extend(data)
        data=bytes(self.buffer[:n]);del self.buffer[:n];return data

    def receive(self):
        parts=bytearray()
        while True:
            a,b=self.exact(2);op=a&15;size=b&127
            if b&128:raise ValueError('Unexpected masked server frame')
            if size==126:size=struct.unpack('!H',self.exact(2))[0]
            elif size==127:size=struct.unpack('!Q',self.exact(8))[0]
            if size+len(parts)>8_000_000:raise ValueError('DSH event too large')
            data=self.exact(size)
            if op==8:raise ConnectionError('DSH events closed')
            if op==9:
                if size>125:raise ValueError('Invalid ping')
                mask=os.urandom(4)
                with self.send_lock:self.sock.sendall(bytes([0x8a,0x80|size])+mask+bytes(v^mask[i%4] for i,v in enumerate(data)))
                continue
            if op==10:continue
            if op not in (0,1):raise ValueError('Unsupported DSH event opcode')
            parts.extend(data)
            if a&128:return json.loads(parts)

    def send(self,value):
        data=json.dumps(value,ensure_ascii=False).encode();size=len(data);mask=os.urandom(4)
        header=bytes([0x81,0x80|(size if size<126 else 126 if size<65536 else 127)])
        if size>=126:header+=struct.pack('!H' if size<65536 else '!Q',size)
        with self.send_lock:self.sock.sendall(header+mask+bytes(v^mask[i%4] for i,v in enumerate(data)))

    def close(self):
        try:self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:pass
        self.sock.close()

class Conversation:
    def __init__(self):
        self.messages=deque(maxlen=200);self.partial=OrderedDict();self.seq=-1
        self.busy=False;self.status='idle';self.details={};self.tools=set();self.approvals=set()
        self.history_more=False

    def apply(self,event):
        from cloud_pc.host_program.llm_backends import visible_blocks,block_text
        seq=event.get('seq')
        if isinstance(seq,int):
            if seq<=self.seq:return
            self.seq=seq
        kind=event.get('type');data=event.get('data') or {};key=(data.get('turn'),data.get('step'))
        if kind=='turn/start':
            # Streaming previews are turn-local, not durable history. A previous
            # interrupted turn may never have emitted assistant/message.
            self.partial.clear()
            self.busy=True;self.status='working';self.details={};self.tools.clear();self.approvals.clear()
        elif kind=='turn/end':
            self.partial.clear()
            self.busy=False;self.tools.clear();self.approvals.clear();self.details={}
            reason=(data.get('reason') or {}).get('kind')
            self.status='stopped' if reason in {'interrupted','aborted'} else 'failed' if reason=='error' else 'completed'
        elif kind=='llm/retry':self.status='retrying';self.details={'attempt':data.get('retry',0)}
        elif kind in {'llm/retry-started','step/start'}:self.status='working';self.details={}
        elif kind=='tool/call':
            self.tools.add(data.get('callId'));self.messages.append({'role':'工具执行','text':str(data.get('name','工具'))+' · 已调用'})
        elif kind=='tool/result':
            msg=data.get('message') or {};self.tools.discard(msg.get('source',{}).get('callId'))
            self.messages.append({'role':'工具结果','text':('失败' if data.get('error') else '完成')+'\n'+block_text(msg.get('content'))[-8000:]})
        elif kind=='approval/asked':self.approvals.add(data.get('id'))
        elif kind=='approval/decided':self.approvals.discard(data.get('id'))
        elif kind=='assistant/chunk':
            chunk=data.get('chunk') or {};blocks=self.partial.setdefault(key,{})
            index=chunk.get('index',0)
            if chunk.get('type')=='block-start':blocks[index]={'type':chunk.get('blockType'),'text':''}
            elif chunk.get('type')=='text-delta':
                b=blocks.setdefault(index,{'type':'text','text':''});b['text']=(b.get('text','')+chunk.get('text',''))[-65536:]
            elif chunk.get('type')=='block-end' and isinstance(chunk.get('block'),dict):blocks[index]=chunk['block']
            while len(self.partial)>8:self.partial.popitem(last=False)
            self.status='working';self.details={}
        elif kind in {'user/message','assistant/message'}:
            msg=data.get('message') or data
            if msg.get('source',{}).get('kind')=='plugin':return
            if kind=='assistant/message':self.partial.pop(key,None)
            for m in visible_blocks(msg.get('content',[]),kind.split('/')[0]):
                self.messages.append({'role':m['role'],'text':m['text'][-65536:]})

    def snapshot(self):
        from cloud_pc.host_program.llm_backends import snapshot,visible_blocks,run_status
        messages=list(self.messages)
        for blocks in self.partial.values():messages.extend(visible_blocks(list(blocks.values())))
        state=self.status
        if self.busy:
            if self.approvals:state='waiting_approval'
            elif self.tools:state='executing'
            elif state in {'idle','stopped','completed','failed'}:state='working'
        elif state in {'working','executing','waiting_approval','retrying'}:state='idle'
        return snapshot(messages,self.busy,run_status=run_status(state,**self.details),history_more=self.history_more)

class DshLiveCache:
    def __init__(self,backend,stream_factory=EventStream):
        self.backend=backend;self.stream_factory=stream_factory;self.lock=threading.RLock()
        self.entries=OrderedDict();self.stop=threading.Event();self.thread=None;self.stream=None
        self.connected=False;self.generation=0
        self.pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='dsh-history')

    def _start(self):
        if self.thread is None:
            self.thread=threading.Thread(target=self._events,daemon=True,name='dsh-events');self.thread.start()

    def _schedule(self,sid,entry):
        if entry['loading'] or self.stop.is_set() or time.monotonic()<entry['retry_at']:return
        entry['loading']=True;entry['pending']=[]
        self.pool.submit(self._load,sid,entry,self.generation)

    def current(self,sid):
        from cloud_pc.host_program.llm_backends import run_status
        with self.lock:
            self._start()
            entry=self.entries.get(sid)
            if entry is None:
                if len(self.entries)>=8:
                    candidates=[k for k,v in self.entries.items() if not v['loading']]
                    if not candidates:return {'ok':False,'error':'DSH 会话缓存繁忙，请稍后重试'}
                    self.entries.pop(candidates[0])
                entry={'state':None,'loading':False,'pending':[],'dirty':True,'error':'','retry_at':0,'invalid':False}
                self.entries[sid]=entry
                if self.connected and getattr(self,'modern',False):self._subscribe(sid)
            self.entries.move_to_end(sid)
            if entry['dirty'] and not entry['invalid']:self._schedule(sid,entry)
            if entry['invalid']:return {'ok':False,'error':entry['error']}
            if entry['state'] is None:
                failed=bool(entry['error'])
                return {'ok':True,'available':False,'text':('DSH 暂时无响应，等待后台恢复' if failed else '正在后台读取 DSH 会话…'),'revision':'dsh-loading',
                        'busy':True,'loading':True,'cached':True,'stale':True,'cache_error':entry['error'],
                        'run_status':run_status('disconnected') if failed else {'state':'working','label':'正在加载会话'}}
            result=entry['state'].snapshot()
            result.update(cached=True,loading=entry['loading'],stale=entry['dirty'] or not self.connected,
                          cache_error=entry['error'],event_connected=self.connected)
            if not self.connected:result['run_status']=run_status('disconnected')
            return result

    def _load(self,sid,entry,generation):
        started=time.monotonic()
        try:
            items=self.backend.rpc('session.list',{}).get('items',[])
            item=next((i for i in items if i['sessionId']==sid),None)
            if item is None:raise ValueError('DSH 会话不存在')
            history=self.backend.rpc('session.history',{'sessionId':sid,'maxMessages':20})
            state=Conversation()
            for row in history.get('events',[]):state.apply(row.get('event',{}))
            # session.list precedes history: an observed turn/end takes priority.
            if not any(r.get('event',{}).get('type') in {'turn/start','turn/end'} for r in history.get('events',[])):
                state.busy=bool(item.get('running'))
            state.history_more=bool(history.get('hasMore'))
            with self.lock:
                if self.entries.get(sid) is not entry:return
                for event in entry['pending']:state.apply(event)
                entry.update(state=state,dirty=(generation!=self.generation),error='',invalid=False,retry_at=0,
                             loading=False,pending=[])
            LOG.info('DSH_HISTORY_LOADED session=%s events=%d elapsed_ms=%d',sid,len(history.get('events',[])),int((time.monotonic()-started)*1000))
        except Exception as exc:
            with self.lock:entry.update(error=str(exc)[:200],invalid=str(exc)=='DSH 会话不存在',dirty=True,
                                       retry_at=time.monotonic()+5,loading=False,pending=[])
            LOG.warning('DSH_HISTORY_FAILED session=%s type=%s elapsed_ms=%d',sid,type(exc).__name__,int((time.monotonic()-started)*1000))

    def event(self,payload):
        sid=payload.get('sessionId')
        with self.lock:
            entry=self.entries.get(sid)
            if entry is None:return
            if payload.get('type')=='session/subscribed':
                state=entry['state']
                if state is None or payload.get('lastSeq',-1)!=state.seq:
                    entry['dirty']=True;self._schedule(sid,entry)
                return
            if payload.get('type')!='session/event':return
            event=payload.get('event') or {}
            if entry['loading']:
                if len(entry['pending'])<4000:entry['pending'].append(event)
                else:entry['dirty']=True;self.generation+=1
            elif entry['state'] is not None:
                seq=event.get('seq');state=entry['state']
                if isinstance(seq,int) and state.seq>=0 and seq>state.seq+1:
                    entry['dirty']=True;self._schedule(sid,entry)
                    entry['pending'].append(event)
                else:state.apply(event)

    def _subscribe(self,sid):
        self.stream.send({'type':'open','streamId':sid,'endpoint':'session/follow',
            'payload':{'args':{'request':{'address':{'kind':'session','sessionId':sid},'maxMessages':20}}}})

    def _events(self):
        while not self.stop.is_set():
            stream=None
            try:
                headers={}
                env=self.backend.config.get('password_env')
                if env:
                    password=os.environ.get(env)
                    if password is None:raise RuntimeError('DSH API authentication environment missing')
                    headers['Authorization']='Basic '+base64.b64encode((self.backend.config.get('username','opencode')+':'+password).encode()).decode()
                transport=getattr(self.backend,'transport',None)
                self.modern=bool(transport and transport.modern)
                if transport:
                    self.backend.rpc('session.list',{})
                    self.modern=transport.modern
                if self.modern:
                    headers=transport.event_headers()
                    stream=self.stream_factory(self.backend.url,self.stop,headers,route='/api/remote.mux')
                else:stream=self.stream_factory(self.backend.url,self.stop,headers)
                with self.lock:self.stream=stream;self.connected=True;self.generation+=1
                LOG.info('DSH_EVENTS_CONNECTED')
                if self.modern:
                    with self.lock:
                        for sid in self.entries:self._subscribe(sid)
                while not self.stop.is_set():
                    value=stream.receive()
                    if not self.modern:self.event(value.get('payload',{}));continue
                    if value.get('type')=='error':raise ConnectionError('DSH follow rejected')
                    if value.get('type')!='item':continue
                    frame=value.get('value',{});sid=value.get('streamId')
                    if frame.get('type')=='snapshot':
                        self.event({'type':'session/subscribed','sessionId':sid})
                    elif frame.get('type')=='event':
                        self.event({'type':'session/event','sessionId':sid,'event':frame.get('event',{})})
            except Exception as exc:
                if not self.stop.is_set():LOG.warning('DSH_EVENTS_DISCONNECTED type=%s',type(exc).__name__)
            finally:
                if stream:stream.close()
                with self.lock:
                    self.connected=False;self.stream=None
                    for entry in self.entries.values():entry['dirty']=True
            self.stop.wait(5)

    def submitted(self,sid,stopped=False):
        with self.lock:
            entry=self.entries.get(sid)
            if entry and entry['state']:
                entry['state'].busy=not stopped;entry['state'].status='stopped' if stopped else 'working'

    def close(self):
        self.stop.set()
        with self.lock:stream=self.stream
        if stream:stream.close()
        if self.thread:self.thread.join(timeout=6)
        self.pool.shutdown(wait=False)
