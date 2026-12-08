"""Configured application launch and capture for desktop and offscreen sessions."""
import json
import os
import queue
from pathlib import Path
import subprocess
import threading
import time

MODES = {
    'native_desktop': '原生桌面',
    'gpu_virtual': 'GPU 虚拟桌面',
    'offscreen': '离屏串流',
}


def command_array(value, name):
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and '\0' not in item for item in value) or not value[0]:
        raise ValueError(name + ' 必须是可执行文件和参数组成的非空数组')
    return value


def load_apps(path):
    path = Path(path)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict) or not isinstance(data.get('apps'), list):
        raise ValueError('stream_apps.json 需要 apps 数组')
    apps = {}
    for item in data['apps']:
        if not isinstance(item, dict):
            raise ValueError('apps 项必须是对象')
        app = dict(item)
        app_id = app.get('id')
        if not isinstance(app_id, str) or not app_id.strip() or app_id in apps:
            raise ValueError('应用 id 必须非空且唯一')
        if not isinstance(app.get('title'), str) or not app['title'].strip():
            raise ValueError('应用 title 必须非空')
        command_array(app.get('command'), 'command')
        if not Path(app['command'][0]).is_absolute():
            raise ValueError('command 的可执行文件必须使用绝对路径')
        if app.get('cwd') is not None and (not isinstance(app['cwd'], str) or not Path(app['cwd']).is_absolute()):
            raise ValueError('cwd 必须是绝对路径')
        app.setdefault('mode', 'native_desktop')
        if not isinstance(app['mode'], str) or app['mode'] not in MODES:
            raise ValueError('未知串流模式')
        for key in ('setup_command', 'teardown_command'):
            if key in app:
                command_array(app[key], key)
        env = app.get('env', {})
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) and '\0' not in k + v and '=' not in k for k, v in env.items()):
            raise ValueError('env 必须是字符串环境变量对象')
        for key, default, minimum, maximum in [('width', 1280, 16, 8192), ('height', 720, 16, 8192), ('fps', 30, 1, 120), ('bitrate', 3000000, 100000, 100000000), ('gpu', 0, 0, 32)]:
            value = app.get(key, default)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(key + ' 数值超出支持范围')
            app[key] = value
        if app['width'] % 2 or app['height'] % 2:
            raise ValueError('编码宽高必须为偶数')
        if app.get('encoder', 'hevc_nvenc') not in ('hevc_nvenc', 'h264_nvenc', 'libx264', 'libx265'):
            raise ValueError('不支持的编码器')
        if app['mode'] == 'offscreen' and app.get('pixel_format', 'bgra') not in ('bgra', 'rgba', 'rgb24', 'bgr24', 'nv12', 'yuv420p'):
            raise ValueError('不支持的离屏像素格式')
        apps[app_id] = app
    return apps


def list_apps(path):
    return {'ok': True, 'windows': [
        {'id': app['id'], 'title': app['title'] + ' · ' + MODES[app['mode']], 'mode': app['mode']}
        for app in load_apps(path).values()
    ]}


def windows_monitors():
    """Return monitor names and virtual-desktop rectangles, including IDD outputs."""
    import ctypes as c
    from ctypes import wintypes as w

    class Info(c.Structure):
        _fields_ = [('size', w.DWORD), ('monitor', w.RECT), ('work', w.RECT), ('flags', w.DWORD), ('device', w.WCHAR * 32)]

    user = c.windll.user32
    user.GetMonitorInfoW.argtypes = [w.HANDLE, c.POINTER(Info)]
    results = []
    callback_type = c.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, c.POINTER(w.RECT), w.LPARAM)

    @callback_type
    def callback(handle, dc, rect, param):
        info = Info()
        info.size = c.sizeof(info)
        if user.GetMonitorInfoW(handle, c.byref(info)):
            r = info.monitor
            results.append({'device': info.device, 'x': r.left, 'y': r.top, 'width': r.right-r.left, 'height': r.bottom-r.top, 'primary': bool(info.flags & 1)})
        return True

    if not user.EnumDisplayMonitors(None, None, callback, 0):
        raise OSError('无法枚举 Windows 显示输出')
    return results


def place_window(process, geometry, title=None):
    import ctypes as c
    from ctypes import wintypes as w
    user = c.windll.user32
    user.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
    user.SetWindowPos.argtypes = [w.HWND, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT]
    callback_type = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    deadline = time.monotonic() + 6
    found = []

    @callback_type
    def callback(handle, param):
        if not user.IsWindowVisible(handle):
            return True
        pid = w.DWORD()
        user.GetWindowThreadProcessId(handle, c.byref(pid))
        text = c.create_unicode_buffer(1024)
        user.GetWindowTextW(handle, text, 1024)
        if (title and title.casefold() in text.value.casefold()) or (not title and pid.value == process.pid):
            found.append(handle)
            return False
        return True

    while time.monotonic() < deadline:
        user.EnumWindows(callback, 0)
        if found:
            handle = found[0]
            user.ShowWindow(w.HWND(handle), 9)
            if not user.SetWindowPos(handle, None, geometry['x'], geometry['y'], geometry['width'], geometry['height'], 0x0040):
                raise OSError('无法将应用放置到目标显示输出')
            user.SetForegroundWindow(w.HWND(handle))
            return
        time.sleep(.1)
    raise RuntimeError('未找到应用窗口。启动器拉起其他进程时请配置 window_title')


class StreamApplication:
    def __init__(self, app, env=None, platform=None):
        self.app = app
        self.platform = platform or os.name
        self.env = dict(env or os.environ)
        self.env.update(app.get('env', {}))
        self.process = None
        self.setup_started = False
        self.closed = False
        self.input_queue = queue.Queue(maxsize=8)
        self.input_error = None
        self.geometry = {'x': 0, 'y': 0, 'width': app['width'], 'height': app['height']}
        if self.platform != 'nt' and app['mode'] != 'offscreen':
            self.env['DISPLAY'] = app.get('display') or (self.env.get('DISPLAY', ':0') if app['mode'] == 'native_desktop' else ':20')
            if app.get('xauthority'):
                self.env['XAUTHORITY'] = app['xauthority']
        self.cwd = app.get('cwd') or str(Path(app['command'][0]).parent)

    def launch(self):
        try:
            if self.app.get('setup_command'):
                self.setup_started = True
                subprocess.run(self.app['setup_command'], env=self.env, cwd=self.cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=10)
            if self.platform == 'nt' and self.app['mode'] != 'offscreen':
                monitors = windows_monitors()
                wanted = self.app.get('monitor')
                if self.app['mode'] == 'gpu_virtual' and not wanted:
                    raise ValueError('gpu_virtual 需要 monitor，例如 \\\\.\\DISPLAY2')
                monitor = next((m for m in monitors if m['device'].casefold() == wanted.casefold()), None) if isinstance(wanted, str) else next((m for m in monitors if m['primary']), None)
                if not monitor:
                    raise RuntimeError('目标显示输出不可用，请检查 monitor 或虚拟显示驱动')
                self.geometry = dict(monitor)
            offscreen = self.app['mode'] == 'offscreen'
            self.process = subprocess.Popen(self.app['command'], env=self.env, cwd=self.cwd,
                                            stdin=subprocess.PIPE if offscreen else subprocess.DEVNULL,
                                            stdout=subprocess.PIPE if offscreen else subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, bufsize=0)
            if offscreen:
                threading.Thread(target=self._input_writer, daemon=True).start()
            if self.platform == 'nt' and self.app['mode'] == 'gpu_virtual':
                place_window(self.process, self.geometry, self.app.get('window_title'))
            return self
        except BaseException:
            self.close(failed=True)
            raise

    def capture_args(self):
        a = self.app
        if a['mode'] == 'offscreen':
            return ['-f', 'rawvideo', '-pixel_format', a.get('pixel_format', 'bgra'), '-video_size', '%dx%d' % (a['width'], a['height']), '-framerate', str(a['fps']), '-i', 'pipe:0']
        if self.platform == 'nt':
            if a['mode'] == 'native_desktop' and not a.get('monitor'):
                return ['-f', 'lavfi', '-i', 'ddagrab=output_idx=0:framerate=' + str(a['fps'])]
            g = self.geometry
            return ['-f', 'gdigrab', '-framerate', str(a['fps']), '-offset_x', str(g['x']), '-offset_y', str(g['y']), '-video_size', '%dx%d' % (g['width'], g['height']), '-i', 'desktop']
        return ['-f', 'x11grab', '-draw_mouse', '1', '-framerate', str(a['fps']), '-i', self.env['DISPLAY']]

    def encoder_command(self, ffmpeg):
        a = self.app
        encoder = a.get('encoder', 'hevc_nvenc')
        command = [ffmpeg, '-hide_banner', '-nostdin', '-nostats', '-stats_period', '0.5', '-progress', 'pipe:2'] + self.capture_args()
        filters = 'scale=%d:%d,format=nv12' % (a['width'], a['height'])
        if self.platform == 'nt' and a['mode'] == 'native_desktop' and not a.get('monitor'):
            filters = 'hwdownload,format=bgra,' + filters
        command += ['-an', '-vf', filters, '-c:v', encoder]
        if encoder.endswith('_nvenc'):
            command += ['-gpu', str(a['gpu']), '-preset', 'p1', '-tune', 'ull', '-zerolatency', '1', '-delay', '0', '-rc-lookahead', '0']
        else:
            command += ['-preset', 'ultrafast', '-tune', 'zerolatency']
        return command + ['-b:v', str(a['bitrate']), '-maxrate', str(a['bitrate']), '-bufsize', '100k', '-g', str(a['fps']), '-bf', '0', '-omit_video_pes_length', '0', '-muxdelay', '0', '-muxpreload', '0', '-flush_packets', '1', '-f', 'mpegts', 'pipe:1']

    def video_input(self):
        return self.process.stdout if self.app['mode'] == 'offscreen' else subprocess.DEVNULL

    def send(self, events):
        if not isinstance(events, list) or len(events) > 64:
            raise ValueError('最多64个输入事件')
        raw = (json.dumps({'events': events}, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf8')
        if len(raw) > 65536:
            raise ValueError('离屏输入消息过大')
        if self.closed or self.process.poll() is not None:
            raise RuntimeError('离屏程序已退出')
        if self.input_error:
            raise RuntimeError('离屏输入通道已关闭: ' + self.input_error)
        try:
            self.input_queue.put_nowait(raw)
        except queue.Full:
            raise RuntimeError('离屏程序未及时消费输入')
        return {'ok': True, 'stage': 'queued'}

    def _input_writer(self):
        try:
            while not self.closed:
                try:
                    raw = self.input_queue.get(timeout=.2)
                except queue.Empty:
                    continue
                # Unbuffered pipes may perform short writes, especially on Windows.
                remaining = memoryview(raw)
                while remaining and not self.closed:
                    count = self.process.stdin.write(remaining)
                    if not count:
                        raise BrokenPipeError('Input pipe closed')
                    remaining = remaining[count:]
                self.process.stdin.flush()
        except (OSError, ValueError) as exc:
            self.input_error = str(exc)


    def close(self, failed=False):
        if self.closed:
            return
        self.closed = True
        process = self.process
        if process and (self.app['mode'] == 'offscreen' or failed or self.app.get('stop_app') is True):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            for pipe in (process.stdin, process.stdout):
                if pipe:
                    pipe.close()
        if self.setup_started and self.app.get('teardown_command'):
            subprocess.run(self.app['teardown_command'], env=self.env, cwd=self.cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=True)
