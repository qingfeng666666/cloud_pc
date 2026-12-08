"""Loopback-only Windows streaming probe; access via CloudPC binary tunnel.
Configured desktop, virtual display and application offscreen capture.
"""
import ctypes as C
import json,subprocess,time,threading,sys,socket
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
try:
    from .app_stream import StreamApplication, load_apps, list_apps
except ImportError:
    from app_stream import StreamApplication, load_apps, list_apps
u=C.windll.user32
u.SetProcessDPIAware()
u.GetForegroundWindow.restype=C.c_void_p
u.IsWindow.argtypes=[C.c_void_p]
u.SetForegroundWindow.argtypes=[C.c_void_p]
session=None
lock=threading.RLock()
ffmpeg=None
log=Path(__file__).with_suffix('.log')
apps_path=Path(__file__).with_name('stream_apps.json')
STREAM_MODES={'native_desktop': '原生桌面', 'gpu_virtual': 'GPU 虚拟桌面', 'offscreen': '离屏串流'}
extensions_path=Path(__file__).with_name('input_extensions.json')
extensions=json.loads(extensions_path.read_text()) if extensions_path.exists() else {}
def wall_ms():
    value=C.c_ulonglong();C.windll.kernel32.GetSystemTimePreciseAsFileTime(C.byref(value))
    return (value.value-116444736000000000)/10000.0
extension_links={}
def extension_send(kind,payload):
    spec=extensions[kind]
    if spec.get('host')!='127.0.0.1':raise ValueError('Extensions must be loopback services')
    try:
        if kind not in extension_links:
            sock=socket.create_connection(('127.0.0.1',int(spec['port'])),timeout=.6);sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
            extension_links[kind]=(sock,sock.makefile('rb'))
        sock,inp=extension_links[kind];sock.sendall((json.dumps(payload)+'\n').encode())
        reply=json.loads(inp.readline(8193))
        if not reply.get('ok'):raise RuntimeError(reply.get('error','Input extension failed'))
        return reply
    except Exception:
        link=extension_links.pop(kind,None)
        if link:
            try:link[1].close();link[0].close()
            except Exception:pass
        raise
def release(owner=None):
    for key in list(held):u.keybd_event(key,0,2,0)
    held.clear()
    if owner:
        for kind in extensions:
            try:extension_send(kind,{'type':'reset','stream_session':owner})
            except Exception as ex:event('extension_reset_failed',reason=str(ex))
        for sock,inp in extension_links.values():
            try:inp.close();sock.close()
            except Exception:pass
        extension_links.clear()
    u.mouse_event(0x0004|0x0010|0x0040,0,0,0,0)
held=set()
def event(name,**fields):
    with log.open('a',encoding='utf8') as out:
        out.write(json.dumps(dict(time=time.time(),event=name,**fields),ensure_ascii=False)+'\n')

keys={**{chr(c).lower():c for c in range(65,91)},**{str(i):48+i for i in range(10)},'Return':13,'Escape':27,'space':32,'BackSpace':8,'Tab':9,'Control_L':17,'Shift_L':16,'Alt_L':18,'Up':38,'Down':40,'Left':37,'Right':39}
def stop():
    global session
    with lock:
        if session:
            p=session.get('process')
            if p and p.poll() is None:p.terminate()
            event('session_stop',session_id=session['id'])
            try:
                release(session['id'])
            finally:
                application=session.get('application')
                session=None
                if application:application.close()
        release()
def execute(b):
    global session
    a=b.get('action')
    with lock:
        if a=='list':return list_apps(apps_path)
        if a=='start':
            if session:raise ValueError('session already active')
            app = load_apps(apps_path).get(b['window_id'])
            if app is None:
                raise ValueError('应用未配置或已移除，请刷新列表')
            application = StreamApplication(app).launch()
            import secrets
            sid = secrets.token_hex(16)
            session = {'id':sid,'time':time.monotonic(),'process':None,'video':False,'application':application}
            event('session_start',session_id=sid,app=app['id'],mode=app['mode'])
            codec = 'h264' if app.get('encoder') in ('h264_nvenc','libx264') else 'hevc'
            return {'ok':True,'session_id':sid,'width':app['width'],'height':app['height'],'fps':app['fps'],
                    'codec':codec,'mode':app['mode'],'input_extensions':list(extensions),'input_stream':True}
        if not session or b.get('session_id')!=session['id']:raise ValueError('session expired')
        session['time']=time.monotonic()
        if a=='stop':stop();return ({'ok':True})
        if a!='input':raise ValueError('unsupported action')
        es=b.get('events',[])
        if len(es)>64:raise ValueError('too many events')
        application=session.get('application')
        if application and application.app['mode']=='offscreen':
            return application.send(es)
        geometry=application.geometry if application else dict(x=0,y=0,width=u.GetSystemMetrics(0),height=u.GetSystemMetrics(1))
        applied=wall_ms()
        for e in es:
            t=e['type']
            if t=='move':u.SetCursorPos(geometry['x']+int(max(0,min(1,e['x']))*(geometry['width']-1)),geometry['y']+int(max(0,min(1,e['y']))*(geometry['height']-1)))
            elif t=='key':
                k=keys[e['key']];down=e['down'];u.keybd_event(k,0,0 if down else 2,0);held.add(k) if down else held.discard(k)
            elif t=='button':
                flags={1:(2,4),2:(32,64),3:(8,16)}[e['button']];u.mouse_event(flags[0 if e['down'] else 1],0,0,0,0)
            elif t=='wheel':u.mouse_event(0x0800,0,0,int(max(-10,min(10,e['delta']))*120),0)
            elif t=='release':release(session['id'])
            elif t in extensions:
                reply=extension_send(t,dict(e,stream_session=session['id'],_transport=b.get('trace',{})))
                applied=reply.get('applied_wall_ms',wall_ms())
            elif t=='text':
                text=e['text']
                if len(text.encode())>16384:raise ValueError('text too long')
                # Use Win32 Unicode SendInput via ctypes, preserving UTF-16 surrogate units.
                class KI(C.Structure):_fields_=[('vk',C.c_ushort),('scan',C.c_ushort),('flags',C.c_uint32),('time',C.c_uint32),('extra',C.c_size_t)]
                class UN(C.Union):_fields_=[('ki',KI),('padding',C.c_byte*32)]
                class IN(C.Structure):_fields_=[('type',C.c_uint32),('value',UN)]
                raw=text.encode('utf-16-le')
                for i in range(0,len(raw),2):
                    unit=int.from_bytes(raw[i:i+2],'little')
                    for f in (4,6):
                        inp=IN();inp.type=1;inp.value.ki=KI(0,unit,f,0,0)
                        if u.SendInput(1,C.byref(inp),C.sizeof(IN))!=1:raise RuntimeError('Unicode input rejected')
        clock=session.get('media_clock')
        result={'ok':True,'applied_wall_ms':applied}
        if clock:result['video_clock']={'media_ms':clock[0],'sample_age_ms':round((time.monotonic()-clock[1])*1000)}
        return result
class H(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def json(self,data):
        raw=json.dumps(data).encode();self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    def do_POST(self):
        global session
        try:
            n=int(self.headers.get('Content-Length',0))
            if n>65536:raise ValueError('input too large')
            b=json.loads(self.rfile.read(n));a=b.get('action')
            self.json(execute(b))
        except Exception as e:
            event('request_error',action=locals().get('a','parse'),error=type(e).__name__+': '+str(e))
            self.json({'ok':False,'error':str(e)})
    def control(self):
        with lock:
            if not session or self.path!='/control/'+session['id'] or session.get('control_open'):
                self.send_error(403);return
            record=session;record['control_open']=True
        self.connection.settimeout(10);self.connection.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
        self.send_response(200);self.end_headers();last=-1;count=0
        try:
            while True:
                raw=self.rfile.readline(65537)
                if not raw:break
                received=wall_ms();begin=time.perf_counter()
                if len(raw)>65536 or not raw.endswith(b'\n'):raise ValueError('Control frame too large')
                body=json.loads(raw);seq=body.get('seq')
                if not isinstance(seq,int) or seq<=last:raise ValueError('Invalid control sequence')
                last=seq
                trace=dict(body.get('trace',{}),trace_seq=seq,windows_received_wall_ms=received)
                error=trace.get('clock_error_ms',99999);clock_offset=trace.get('clock_offset_ms')
                age=received-(trace.get('phone_sent_wall_ms',received)+(clock_offset or 0))+trace.get('client_queue_ms',0)
                if clock_offset is not None and error<40 and age>200+error:
                    result={'ok':True,'stale_skipped':True}
                else:
                    result=execute({'action':'input','session_id':record['id'],'events':body.get('events',[]),'trace':trace})
                result.update(trace_seq=seq,windows_received_wall_ms=received,windows_reply_wall_ms=wall_ms(),windows_processing_ms=round((time.perf_counter()-begin)*1000,3))
                self.wfile.write((json.dumps(result)+'\n').encode());self.wfile.flush();count+=1
                if count%50==1:event('input_stream_sample',trace_seq=seq,windows_processing_ms=result['windows_processing_ms'])
        except Exception as ex:event('input_stream_closed',reason=str(ex))
        finally:
            with lock:
                if session is record:stop()
    def do_GET(self):
        if self.path.startswith('/control/'):
            return self.control()
        with lock:
            if not session or self.path!='/video/'+session['id'] or session['video']:self.send_error(403);return
            record=session;record['video']=True
            application=record['application']
            command=application.encoder_command(ffmpeg)
            try:
                p=subprocess.Popen(command,stdin=application.video_input(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=0x08000000)
            except Exception as ex:
                event('encoder_start_failed',error=str(ex));stop();self.send_error(500,'Encoder failed to start');return
            record['process']=p
            def progress():
                with log.open('ab') as out:
                    for line in iter(p.stderr.readline,b''):
                        out.write(line);out.flush()
                        if line.startswith(b'out_time_us='):
                            try:record['media_clock']=(int(line.split(b'=',1)[1])/1000,time.monotonic())
                            except ValueError:pass
            threading.Thread(target=progress,daemon=True).start()
        self.send_response(200);self.send_header('Content-Type','video/mp2t');self.end_headers()
        try:
            while True:
                chunk=p.stdout.read(1316)
                if not chunk:break
                self.wfile.write(chunk);self.wfile.flush()
        except (OSError,ConnectionError) as ex:event('video_socket_closed',reason=type(ex).__name__)
        finally:
            with lock:
                if session is record:
                    event('video_end',exit_code=p.poll());stop()
def lease():
    while True:
        time.sleep(2)
        with lock:
            if session and time.monotonic()-session['time']>20:
                event('lease_expired',session_id=session['id']);stop()
def start_server(ffmpeg_path, config_path=None, port=19529):
    global ffmpeg, apps_path
    ffmpeg=ffmpeg_path
    if config_path:
        apps_path=Path(config_path)
    server=ThreadingHTTPServer(('127.0.0.1',port),H)
    threading.Thread(target=lease,daemon=True).start()
    return server

if __name__=='__main__':
    start_server(sys.argv[1], sys.argv[2] if len(sys.argv)>2 else None).serve_forever()
