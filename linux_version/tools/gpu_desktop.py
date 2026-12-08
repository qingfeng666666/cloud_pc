#!/usr/bin/env python3
"""Optional NVIDIA Xorg desktop for generic application streaming, no RDP/UE dependency."""
import argparse
import json
import os
from pathlib import Path
import pwd
import re
import signal
import subprocess
import time


def edid720():
    b=bytearray(128);b[:8]=bytes.fromhex('00ffffffffffff00');b[8:10]=bytes.fromhex('1e14');b[10:12]=(720).to_bytes(2,'little');b[12:16]=(1).to_bytes(4,'little');b[16:20]=bytes([1,36,1,4]);b[20:25]=bytes([0x80,34,19,120,0x0a]);b[35]=0x20;b[38:54]=bytes([1,1])*8
    b[54:72]=bytes.fromhex('011d007251d01e206e28550054be1000001e');b[72:90]=b'\0\0\0\xfd\0'+bytes([50,75,30,90,15])+b'\0'*8
    b[90:108]=b'\0\0\0\xfc\0'+b'CloudPC-GPU\n '.ljust(13,b' ');b[108:126]=b'\0\0\0\xff\0'+b'CLOUD-720\n'.ljust(13,b' ');b[127]=(-sum(b[:127]))%256
    assert len(b)==128 and sum(b)%256==0
    return b


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--user',required=True);parser.add_argument('--gpu-index',type=int,default=0);parser.add_argument('--display',default=':20');parser.add_argument('--keep-gdm',action='store_true');parser.add_argument('--app',nargs=argparse.REMAINDER)
    args=parser.parse_args()
    if os.geteuid()!=0:parser.error('Only this optional desktop launcher needs root; host and apps run as the normal user')
    if not re.fullmatch(r':[0-9]+',args.display):parser.error('Invalid display')
    display=args.display
    if Path('/tmp/.X'+display[1:]+'-lock').exists():raise RuntimeError(':20 already occupied; no existing session stopped')
    account=pwd.getpwnam(args.user);base=Path(account.pw_dir)/'.local/share/cloud_pc/gpu-desktop';base=base if display==':20' else base/('display-'+display[1:]);base.mkdir(parents=True,exist_ok=True)
    os.chown(base,account.pw_uid,account.pw_gid)
    bus=subprocess.check_output(['nvidia-smi','--id='+str(args.gpu_index),'--query-gpu=pci.bus_id','--format=csv,noheader'],text=True).strip()
    m=re.fullmatch(r'[0-9A-Fa-f]+:([0-9A-Fa-f]+):([0-9A-Fa-f]+)\.([0-9])',bus)
    if not m:raise RuntimeError('Cannot determine NVIDIA PCI BusID')
    busid='PCI:%d:%d:%d'%tuple(int(v,16) for v in m.groups())
    (base/'virtual720.edid').write_bytes(edid720());auth=base/'Xauthority';auth.touch(mode=0o600)
    subprocess.run(['xauth','-f',str(auth),'add',display,'MIT-MAGIC-COOKIE-1',os.urandom(16).hex()],check=True);auth.chmod(0o600);os.chown(auth,account.pw_uid,account.pw_gid)
    config=base/'xorg.conf'
    config.write_text(f'''Section "ServerLayout"
 Identifier "CloudGPU"
 Screen 0 "GPU"
EndSection
Section "ServerFlags"
 Option "AutoAddDevices" "false"
 Option "AutoAddGPU" "false"
 Option "AllowMouseOpenFail" "true"
EndSection
Section "Files"
 ModulePath "/usr/lib/x86_64-linux-gnu/nvidia/xorg,/usr/lib/xorg/modules"
EndSection
Section "Device"
 Identifier "Card"
 Driver "nvidia"
 BusID "{busid}"
 Option "AllowEmptyInitialConfiguration" "true"
 Option "ConnectedMonitor" "DFP-0"
 Option "UseDisplayDevice" "DFP-0"
 Option "CustomEDID" "DFP-0:{base/'virtual720.edid'}"
EndSection
Section "Screen"
 Identifier "GPU"
 Device "Card"
 DefaultDepth 24
 Option "MetaModes" "DFP-0:1280x720 +0+0"
 SubSection "Display"
  Depth 24
  Virtual 1280 720
 EndSubSection
EndSection
''')
    children=[];restore=False
    def user(cmd):return ['runuser','-u',args.user,'--','env','DISPLAY='+display,'XAUTHORITY='+str(auth),'XDG_RUNTIME_DIR=/run/user/'+str(account.pw_uid)]+cmd
    def start(cmd,name):
        p=subprocess.Popen(cmd,stdout=open(base/name,'w'),stderr=subprocess.STDOUT,start_new_session=True);children.append(p);return p
    def stop(*_):raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    try:
        restore=not args.keep_gdm and subprocess.run(['systemctl','is-active','--quiet','display-manager.service']).returncode==0
        if restore:subprocess.run(['systemctl','stop','display-manager.service'],check=True);time.sleep(2)
        xorg=start(['/usr/lib/xorg/Xorg',display,'-config',str(config),'-auth',str(auth),'-logfile',str(base/'Xorg.log'),'-noreset','-nolisten','tcp','vt9' if args.keep_gdm else 'vt8']+(['-sharevts','-novtswitch','-isolateDevice',busid] if args.keep_gdm else []),'xorg-console.log')
        for _ in range(100):
            if xorg.poll() is not None:raise RuntimeError('GPU desktop failed; inspect '+str(base/'Xorg.log'))
            query=subprocess.run(user(['xrandr','--query']),capture_output=True,text=True)
            if query.returncode==0 and ' connected' in query.stdout:break
            time.sleep(.2)
        else:raise RuntimeError('No virtual connected output')
        wm=start(user(['xfwm4','--sm-client-disable','--compositor=off']),'window-manager.log');time.sleep(1)
        subprocess.run(user(['xset','s','off']),check=False);subprocess.run(user(['xset','-dpms']),check=False)
        if args.app:start(user(args.app),'application.log')
        (base/'state.json').write_text(json.dumps({'running':True,'display':display,'gpu':args.gpu_index,'pid':os.getpid()}))
        print('GPU desktop ready on :20; only local X11 socket; host manages remote access',flush=True)
        while xorg.poll() is None and wm.poll() is None:time.sleep(1)
    except KeyboardInterrupt:pass
    finally:
        for p in reversed(children):
            if p.poll() is None:os.killpg(p.pid,signal.SIGTERM)
        for p in reversed(children):
            try:p.wait(timeout=4)
            except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.wait()
        if restore:subprocess.run(['systemctl','start','display-manager.service'])
        (base/'state.json').write_text(json.dumps({'running':False}))

if __name__=='__main__':main()
