"""Linux X11 application capture. Video listener is loopback-only and token-gated."""
import ctypes
import ctypes.util
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import threading
import sys
import select
import time

try:
    from .app_stream import StreamApplication, load_apps, list_apps
except ImportError:
    from app_stream import StreamApplication, load_apps, list_apps

LOG = logging.getLogger('cloud.remote.source')


class XInput:
    def __init__(self, display):
        self.x = ctypes.CDLL(ctypes.util.find_library('X11'))
        self.t = ctypes.CDLL(ctypes.util.find_library('Xtst'))
        self.x.XOpenDisplay.argtypes=[ctypes.c_char_p];self.x.XOpenDisplay.restype=ctypes.c_void_p
        self.d=self.x.XOpenDisplay(display.encode())
        if not self.d:raise RuntimeError('无法连接GPU桌面 '+display)
        self.x.XStringToKeysym.argtypes=[ctypes.c_char_p];self.x.XStringToKeysym.restype=ctypes.c_ulong
        self.x.XKeysymToKeycode.argtypes=[ctypes.c_void_p,ctypes.c_ulong];self.x.XKeysymToKeycode.restype=ctypes.c_uint
        self.x.XRaiseWindow.argtypes=[ctypes.c_void_p,ctypes.c_ulong]
        self.x.XSetInputFocus.argtypes=[ctypes.c_void_p,ctypes.c_ulong,ctypes.c_int,ctypes.c_ulong]
        self.x.XFlush.argtypes=[ctypes.c_void_p];self.x.XCloseDisplay.argtypes=[ctypes.c_void_p]
        self.t.XTestFakeMotionEvent.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_ulong]
        self.t.XTestFakeButtonEvent.argtypes=[ctypes.c_void_p,ctypes.c_uint,ctypes.c_int,ctypes.c_ulong]
        self.t.XTestFakeKeyEvent.argtypes=[ctypes.c_void_p,ctypes.c_uint,ctypes.c_int,ctypes.c_ulong]
        self.keys=set();self.buttons=set()
    def fullscreen(self,window):
        class Message(ctypes.Structure):
            _fields_=[('type',ctypes.c_int),('serial',ctypes.c_ulong),('send_event',ctypes.c_int),('display',ctypes.c_void_p),('window',ctypes.c_ulong),('message_type',ctypes.c_ulong),('format',ctypes.c_int),('data',ctypes.c_long*5)]
        class Event(ctypes.Union):
            _fields_=[('message',Message),('pad',ctypes.c_long*24)]
        self.x.XInternAtom.argtypes=[ctypes.c_void_p,ctypes.c_char_p,ctypes.c_int];self.x.XInternAtom.restype=ctypes.c_ulong
        self.x.XDefaultRootWindow.argtypes=[ctypes.c_void_p];self.x.XDefaultRootWindow.restype=ctypes.c_ulong
        self.x.XSendEvent.argtypes=[ctypes.c_void_p,ctypes.c_ulong,ctypes.c_int,ctypes.c_long,ctypes.POINTER(Event)]
        state=self.x.XInternAtom(self.d,b'_NET_WM_STATE',False);full=self.x.XInternAtom(self.d,b'_NET_WM_STATE_FULLSCREEN',False)
        event=Event();event.message=Message(33,0,True,self.d,window,state,32,(ctypes.c_long*5)(1,full,0,1,0))
        self.x.XSendEvent(self.d,self.x.XDefaultRootWindow(self.d),False,(1<<20)|(1<<19),ctypes.byref(event));self.x.XFlush(self.d)
    def key(self,name,down):
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,32}',name):raise ValueError('Invalid key')
        code=self.x.XKeysymToKeycode(self.d,self.x.XStringToKeysym(name.encode()))
        if not code:raise ValueError('Unknown key '+name)
        self.t.XTestFakeKeyEvent(self.d,code,bool(down),0)
        if down:self.keys.add(code)
        else:self.keys.discard(code)
    def release(self):
        for code in self.keys:self.t.XTestFakeKeyEvent(self.d,code,False,0)
        for button in self.buttons:self.t.XTestFakeButtonEvent(self.d,button,False,0)
        self.keys.clear();self.buttons.clear();self.x.XFlush(self.d)
    def close(self):
        self.release();self.x.XCloseDisplay(self.d)


class InputWorker:
    """Keep Xlib and its error handler out of the long-lived host process."""
    def __init__(self,env,window,geometry):
        self.process=subprocess.Popen([sys.executable,str(Path(__file__).with_name('input_worker.py'))],env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        try:self._request(dict(init=True,window=window,geometry=geometry))
        except BaseException:self.close();raise
    def _request(self,body):
        self.process.stdin.write(json.dumps(body)+'\n');self.process.stdin.flush()
        if not select.select([self.process.stdout],[],[],5)[0]:raise RuntimeError('Input worker timeout')
        line=self.process.stdout.readline()
        if not line:raise RuntimeError('Input worker stopped')
        result=json.loads(line)
        if not result.get('ok'):raise RuntimeError(result.get('error','Input failed'))
        return result
    def send(self,events):return self._request(dict(events=events))
    def close(self):
        try:
            if self.process.poll() is None:
                self.process.stdin.close();self.process.wait(timeout=2)
        except (OSError,subprocess.TimeoutExpired):
            self.process.kill();self.process.wait()


class RemoteSource:
    def __init__(self, display=None, ffmpeg=None):
        self.display=os.getenv('CLOUD_REMOTE_DISPLAY') or display or ':20'
        self.ffmpeg=os.getenv('CLOUD_REMOTE_FFMPEG') or ffmpeg or shutil.which('ffmpeg') or str(Path.home()/'.cache/ocean-phone-stream/run-ffmpeg')
        self.env=dict(os.environ,DISPLAY=self.display)
        self.auth_override=os.getenv('CLOUD_REMOTE_XAUTHORITY')
        auth=self.auth_override or str(Path.home()/'.local/share/cloud_pc/gpu-desktop/Xauthority')
        if Path(auth).exists():self.env['XAUTHORITY']=auth
        self.lock=threading.RLock();self.session=None
        self.apps_path = None
    def windows(self):
        if self.apps_path:
            return list_apps(self.apps_path)
        if os.name!='posix':raise RuntimeError('当前串流源后端仅支持Linux X11')
        auth=self.auth_override or str(Path.home()/'.local/share/cloud_pc/gpu-desktop/Xauthority')
        if Path(auth).exists():self.env['XAUTHORITY']=auth
        result=subprocess.run(['xwininfo','-display',self.display,'-root','-tree'],env=self.env,capture_output=True,text=True,timeout=4)
        if result.returncode:raise RuntimeError('GPU桌面不可用；请先启动GPU虚拟桌面，或配置CLOUD_REMOTE_DISPLAY/XAUTHORITY')
        entries=[];seen=set()
        for line in result.stdout.splitlines():
            m=re.match(r'\s*(0x[0-9a-f]+) "([^"\n]+)".*?\s(\d+)x(\d+)\+',line)
            if not m:continue
            wid,title,w,h=m.groups()
            if int(w)<160 or int(h)<100 or title in seen:continue
            seen.add(title);entries.append({'id':wid,'title':title,'width':int(w),'height':int(h)})
        return {'ok':True,'windows':entries[:100],'display':self.display,'backend':'x11-nvenc'}
    def start(self,window,owner):
        if self.apps_path:
            return self._start_configured(window, owner)
        with self.lock:
            if self.session:raise RuntimeError('已有软件串流会话，请先停止')
            found=next((w for w in self.windows()['windows'] if w['id']==window),None)
            if not found:raise ValueError('目标窗口不存在')
            geo=subprocess.run(['xwininfo','-display',self.display,'-id',window],env=self.env,capture_output=True,text=True,timeout=3).stdout
            if 'IsViewable' not in geo:raise ValueError('窗口不可见；请在GPU桌面中打开目标软件')
            def value(key):return int(re.search(key+r':\s*(-?\d+)',geo).group(1))
            x,y=value('Absolute upper-left X'),value('Absolute upper-left Y')
            width,height=value('Width'),value('Height')
            root_info=subprocess.run(['xwininfo','-display',self.display,'-root'],env=self.env,capture_output=True,text=True,timeout=3).stdout
            root_id=re.search(r'Window id: (0x[0-9a-f]+)',root_info).group(1)
            width=int(re.search(r'Width:\s*(\d+)',root_info).group(1));height=int(re.search(r'Height:\s*(\d+)',root_info).group(1));x=y=0
            inp=InputWorker(self.env,window,dict(x=x,y=y,width=width,height=height))
            listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen(1);listener.settimeout(15)
            session={'id':secrets.token_hex(16),'owner':owner,'token':secrets.token_hex(24),'window':root_id,'target_window':window,'port':listener.getsockname()[1],
                     'listener':listener,'input':inp,'x':x,'y':y,'width':width,'height':height,'last':time.monotonic(),'closed':False,'process':None,'socket':None}
            self.session=session
            threading.Thread(target=self._video,args=(session,),daemon=True).start()
            threading.Thread(target=self._lease,args=(session,),daemon=True).start()
            LOG.info('remote_start session=%s window=%s display=%s',session['id'],window,self.display)
            return {'ok':True,'session_id':session['id'],'port':session['port'],'token':session['token'],'width':width,'height':height,'codec':'hevc','fps':30}
    def _start_configured(self, app_id, owner):
        with self.lock:
            if self.session:
                raise RuntimeError('已有软件串流会话，请先停止')
            app = load_apps(self.apps_path).get(app_id)
            if app is None:
                raise ValueError('应用未配置或已移除，请刷新列表')
            application = StreamApplication(app, self.env)
            listener = None
            inp = None
            try:
                application.launch()
                geometry = dict(application.geometry)
                window = None
                if app['mode'] == 'offscreen':
                    inp = application
                else:
                    env = application.env
                    root = subprocess.run(['xwininfo', '-display', env['DISPLAY'], '-root'], env=env, capture_output=True, text=True, timeout=3)
                    if root.returncode:
                        raise RuntimeError('无法连接目标桌面 ' + env['DISPLAY'] + ': ' + root.stderr[-300:])
                    window = re.search(r'Window id: (0x[0-9a-f]+)', root.stdout).group(1)
                    geometry = dict(x=0, y=0, width=int(re.search(r'Width:\s*(\d+)',root.stdout).group(1)), height=int(re.search(r'Height:\s*(\d+)',root.stdout).group(1)))
                    # Find the launched application's visible window, including launcher children via an explicit title.
                    finder = RemoteSource(env['DISPLAY'], self.ffmpeg)
                    finder.env = env
                    finder.auth_override = env.get('XAUTHORITY')
                    deadline = time.monotonic() + 6
                    target = None
                    while time.monotonic() < deadline and target is None:
                        for candidate in finder.windows()['windows']:
                            if app.get('window_title'):
                                matches = app['window_title'].casefold() in candidate['title'].casefold()
                            else:
                                prop = subprocess.run(['xprop', '-display', env['DISPLAY'], '-id', candidate['id'], '_NET_WM_PID'], env=env, capture_output=True, text=True, timeout=1)
                                matches = bool(re.search(r'=\s*' + str(application.process.pid) + r'\s*$', prop.stdout))
                            if matches:
                                target = candidate['id']
                                break
                        if target is None:
                            time.sleep(.1)
                    if target is None:
                        raise RuntimeError('未找到应用窗口，启动器可配置 window_title')
                    inp = InputWorker(env, target, geometry)
                listener = socket.socket()
                listener.bind(('127.0.0.1', 0))
                listener.listen(1)
                listener.settimeout(15)
                session = dict(id=secrets.token_hex(16), owner=owner, token=secrets.token_hex(24), window=window,
                               port=listener.getsockname()[1], listener=listener, input=inp, application=application,
                               width=app['width'], height=app['height'], x=0, y=0, last=time.monotonic(),
                               closed=False, process=None, socket=None)
                self.session = session
                threading.Thread(target=self._video,args=(session,),daemon=True).start()
                threading.Thread(target=self._lease,args=(session,),daemon=True).start()
                LOG.info('remote_configured_start session=%s app=%s mode=%s', session['id'], app_id, app['mode'])
                codec = 'h264' if app.get('encoder') in ('h264_nvenc', 'libx264') else 'hevc'
                return dict(ok=True, session_id=session['id'], port=session['port'], token=session['token'], width=app['width'], height=app['height'], fps=app['fps'], codec=codec, mode=app['mode'])
            except BaseException:
                if listener:
                    listener.close()
                if inp and inp is not application:
                    inp.close()
                application.close(failed=True)
                raise

    def _video(self,s):
        try:
            conn,_=s['listener'].accept();s['socket']=conn;conn.settimeout(5)
            expected=(s['token']+'\n').encode();received=bytearray()
            while len(received)<len(expected):
                b=conn.recv(len(expected)-len(received))
                if not b:raise ConnectionError('Video token missing')
                received.extend(b)
            if not secrets.compare_digest(bytes(received),expected):raise PermissionError('Invalid video token')
            cmd=[self.ffmpeg,'-hide_banner','-nostdin','-loglevel','error','-f','x11grab','-draw_mouse','1','-framerate','30','-window_id',s['window'],'-i',self.display,
                 '-an','-vf','scale=1280:-2,format=nv12','-c:v','hevc_nvenc','-gpu',self.env.get('CLOUD_REMOTE_GPU','0'),'-preset','p1','-tune','ull',
                 '-b:v',self.env.get('CLOUD_REMOTE_BITRATE','3000000'),'-maxrate',self.env.get('CLOUD_REMOTE_BITRATE','3000000'),'-bufsize','1M','-g','30','-bf','0','-flags','+global_header','-bsf:v','dump_extra=freq=keyframe',
                 '-f','mpegts','-mpegts_flags','+resend_headers','-muxdelay','0','-flush_packets','1','pipe:1']
            application = s.get('application')
            if application:
                cmd = application.encoder_command(self.ffmpeg)
            log=Path.home()/'.local/share/cloud_pc/remote_control.log';log.parent.mkdir(parents=True,exist_ok=True)
            with log.open('ab') as err:
                s['process']=subprocess.Popen(cmd,env=application.env if application else self.env,stdin=application.video_input() if application else subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=err)
                while not s['closed']:
                    data=os.read(s['process'].stdout.fileno(),65536)
                    if not data:break
                    conn.sendall(data)
        except Exception:
            if not s['closed']:LOG.exception('remote_video session=%s',s['id'])
        finally:self.stop(s['id'],s['owner'])
    def _lease(self,s):
        while not s['closed']:
            if time.monotonic()-s['last']>20:
                self.stop(s['id'],s['owner']);return
            time.sleep(1)
    def current(self,sid,owner):
        s=self.session
        if not s or s['id']!=sid or s['owner']!=owner or s['closed']:raise ValueError('串流会话已结束或不属于此管理界面')
        return s
    def input(self,sid,owner,events):
        with self.lock:
            session=self.current(sid,owner);session['last']=time.monotonic()
            return session['input'].send(events)
    def _native_input(self,sid,owner,events):
        if not isinstance(events,list) or len(events)>64:raise ValueError('最多64个输入事件')
        with self.lock:
            s=self.current(sid,owner);s['last']=time.monotonic();i=s['input']
            for e in events:
                kind=e.get('type')
                if kind=='move':
                    px,py=float(e['x']),float(e['y'])
                    if not 0<=px<=1 or not 0<=py<=1:raise ValueError('Invalid pointer')
                    i.t.XTestFakeMotionEvent(i.d,-1,s['x']+int(px*(s['width']-1)),s['y']+int(py*(s['height']-1)),0)
                elif kind=='button':
                    b=int(e['button'])
                    if b not in (1,2,3):raise ValueError('Invalid button')
                    down=e['down'] is True;i.t.XTestFakeButtonEvent(i.d,b,down,0)
                    if down:i.buttons.add(b)
                    else:i.buttons.discard(b)
                elif kind=='key':i.key(e['key'],e['down'] is True)
                elif kind=='wheel':
                    n=int(e['delta'])
                    if not -10<=n<=10:raise ValueError('Invalid scroll')
                    for _ in range(abs(n)):
                        b=4 if n>0 else 5;i.t.XTestFakeButtonEvent(i.d,b,True,0);i.t.XTestFakeButtonEvent(i.d,b,False,0)
                elif kind=='text':
                    text=e.get('text')
                    if not isinstance(text,str) or len(text.encode())>16384:raise ValueError('Paste too large')
                    helper=subprocess.Popen([sys.executable,str(Path(__file__).with_name('clipboard.py'))],env=self.env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
                    helper.stdin.write(text.encode());helper.stdin.close()
                    if not select.select([helper.stdout],[],[],3)[0] or helper.stdout.readline().strip()!=b'ready':
                        helper.kill();helper.wait();raise RuntimeError('Clipboard unavailable')
                    i.key('Control_L',True);i.key('v',True);i.key('v',False);i.key('Control_L',False)
                    threading.Thread(target=helper.wait,daemon=True).start()
                elif kind=='release':i.release()
                else:raise ValueError('Invalid input event')
            i.x.XFlush(i.d)
            return {'ok':True}
    def stop(self,sid,owner):
        with self.lock:
            s=self.session
            if not s or s['id']!=sid or s['owner']!=owner:return {'ok':True}
            s['closed']=True;self.session=None
            for item in [s['listener'],s['socket']]:
                if item:
                    try:item.close()
                    except OSError:pass
            p=s['process']
            if p and p.poll() is None:
                p.terminate()
                try:p.wait(timeout=2)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            try:
                s['input'].close()
            finally:
                if s.get('application') and s['input'] is not s['application']:
                    s['application'].close()
            LOG.info('remote_stop session=%s',sid)
            return {'ok':True}
