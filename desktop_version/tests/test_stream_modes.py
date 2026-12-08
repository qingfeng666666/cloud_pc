import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT.parent), str(ROOT/'shared_components')]
from cloud_pc.shared_components.remote_control.app_stream import StreamApplication, load_apps, list_apps
from cloud_pc.shared_components.remote_control.source import RemoteSource


class StreamModesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.producer = self.root/'producer.py'
        self.received = self.root/'input.json'
        self.producer.write_text('''import sys,threading,time,json
from pathlib import Path
def inputs():
 for line in sys.stdin:
  Path(sys.argv[1]).write_text(line)
threading.Thread(target=inputs,daemon=True).start()
frame=bytes([20,120,200,255])*64*48
while True:
 sys.stdout.buffer.write(frame);sys.stdout.buffer.flush();time.sleep(1/30)
''')
        self.app = dict(id='test', title='Test', mode='offscreen', command=[sys.executable, '-u', str(self.producer), str(self.received)], width=64, height=48, fps=30, bitrate=100000, gpu=0, encoder='libx264')
        self.path = self.root/'apps.json'
        self.path.write_text(json.dumps({'apps':[self.app]}))

    def tearDown(self):
        self.tmp.cleanup()

    def test_configuration_modes_and_validation(self):
        for mode in ('native_desktop','gpu_virtual','offscreen'):
            self.app['mode'] = mode
            self.path.write_text(json.dumps({'apps':[self.app]}))
            self.assertEqual(list_apps(self.path)['windows'][0]['mode'], mode)
        self.app['width'] = 63
        self.path.write_text(json.dumps({'apps':[self.app]}))
        with self.assertRaises(ValueError):load_apps(self.path)

    def test_windows_virtual_monitor_capture_and_placement(self):
        app = dict(self.app,mode='gpu_virtual',monitor='DISPLAY2')
        rect = dict(device='DISPLAY2',x=-1280,y=0,width=1280,height=720,primary=False)
        with patch('cloud_pc.shared_components.remote_control.app_stream.windows_monitors',return_value=[rect]), patch('cloud_pc.shared_components.remote_control.app_stream.place_window') as place, patch('cloud_pc.shared_components.remote_control.app_stream.subprocess.Popen') as launch:
            stream = StreamApplication(app,platform='nt').launch()
            place.assert_called_once_with(launch.return_value,rect,None)
            self.assertIn('-1280',stream.capture_args())
            self.assertIn('desktop',stream.capture_args())
        with patch('cloud_pc.shared_components.remote_control.app_stream.windows_monitors',return_value=[]):
            with self.assertRaisesRegex(RuntimeError,'显示输出'):
                StreamApplication(app,platform='nt').launch()

    def test_linux_displays_are_selected_per_application(self):
        stream=StreamApplication(dict(self.app,mode='gpu_virtual',display=':37',xauthority='/example/auth'),platform='posix')
        self.assertEqual(stream.env['DISPLAY'],':37')
        self.assertEqual(stream.env['XAUTHORITY'],'/example/auth')
        self.assertIn(':37',stream.capture_args())

    def test_offscreen_real_frames_input_encoding_and_cleanup(self):
        ffmpeg=shutil.which('ffmpeg') or str(Path.home()/'.cache/ocean-phone-stream/run-ffmpeg')
        if not Path(ffmpeg).exists():self.skipTest('FFmpeg unavailable')
        source=RemoteSource(ffmpeg=ffmpeg)
        source.apps_path=str(self.path)
        result=source.start('test','owner')
        stream=source.session['application']
        connection=socket.create_connection(('127.0.0.1',result['port']),timeout=10)
        connection.sendall((result['token']+'\n').encode())
        try:
            events=[{'type':'move','x':.5,'y':.2},{'type':'text','text':'输入测试'}]
            self.assertTrue(source.input(result['session_id'],'owner',events)['ok'])
            deadline=time.monotonic()+3
            while not self.received.exists() and time.monotonic()<deadline:time.sleep(.02)
            self.assertEqual(json.loads(self.received.read_text())['events'],events)
            data=connection.recv(65536)
            self.assertGreater(len(data),188)
            self.assertEqual(data[0],0x47)
            self.assertEqual(result['codec'],'h264')
        finally:
            source.stop(result['session_id'],'owner');connection.close()
        self.assertIsNotNone(stream.process.poll())
        self.assertIsNone(source.session)
