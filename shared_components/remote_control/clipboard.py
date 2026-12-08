"""Short-lived X11 clipboard owner, used only for an explicit remote paste."""
import ctypes as C
import os
import select
import sys
import time

class Request(C.Structure):
    _fields_=[('type',C.c_int),('serial',C.c_ulong),('send_event',C.c_int),('display',C.c_void_p),('owner',C.c_ulong),('requestor',C.c_ulong),('selection',C.c_ulong),('target',C.c_ulong),('property',C.c_ulong),('time',C.c_ulong)]
class Notify(C.Structure):
    _fields_=[('type',C.c_int),('serial',C.c_ulong),('send_event',C.c_int),('display',C.c_void_p),('requestor',C.c_ulong),('selection',C.c_ulong),('target',C.c_ulong),('property',C.c_ulong),('time',C.c_ulong)]
class Event(C.Union):
    _fields_=[('type',C.c_int),('request',Request),('notify',Notify),('pad',C.c_long*24)]

def main():
    text=sys.stdin.buffer.read(65537)
    if len(text)>65536:raise ValueError('Paste too large')
    x=C.CDLL('libX11.so.6');x.XOpenDisplay.restype=C.c_void_p;d=x.XOpenDisplay(None)
    if not d:raise RuntimeError('Clipboard display unavailable')
    x.XDefaultRootWindow.argtypes=[C.c_void_p];x.XDefaultRootWindow.restype=C.c_ulong
    x.XCreateSimpleWindow.argtypes=[C.c_void_p,C.c_ulong,C.c_int,C.c_int,C.c_uint,C.c_uint,C.c_uint,C.c_ulong,C.c_ulong];x.XCreateSimpleWindow.restype=C.c_ulong
    w=x.XCreateSimpleWindow(d,x.XDefaultRootWindow(d),0,0,1,1,0,0,0)
    x.XInternAtom.argtypes=[C.c_void_p,C.c_char_p,C.c_int];x.XInternAtom.restype=C.c_ulong
    atoms={n:x.XInternAtom(d,n.encode(),False) for n in ['CLIPBOARD','UTF8_STRING','TARGETS','STRING','TEXT','ATOM']}
    x.XSetSelectionOwner.argtypes=[C.c_void_p,C.c_ulong,C.c_ulong,C.c_ulong];x.XSetSelectionOwner(d,atoms['CLIPBOARD'],w,0)
    x.XFlush.argtypes=[C.c_void_p];x.XFlush(d)
    x.XPending.argtypes=[C.c_void_p];x.XNextEvent.argtypes=[C.c_void_p,C.POINTER(Event)]
    x.XChangeProperty.argtypes=[C.c_void_p,C.c_ulong,C.c_ulong,C.c_ulong,C.c_int,C.c_int,C.c_void_p,C.c_int]
    x.XSendEvent.argtypes=[C.c_void_p,C.c_ulong,C.c_int,C.c_long,C.POINTER(Event)]
    print('ready',flush=True);deadline=time.monotonic()+4
    while time.monotonic()<deadline:
        if not x.XPending(d):time.sleep(.01);continue
        e=Event();x.XNextEvent(d,C.byref(e))
        if e.type!=30:continue
        r=e.request;p=r.property or r.target;success=True
        if r.target==atoms['TARGETS']:
            data=(C.c_ulong*4)(atoms['TARGETS'],atoms['UTF8_STRING'],atoms['TEXT'],atoms['STRING']);x.XChangeProperty(d,r.requestor,p,atoms['ATOM'],32,0,data,4)
        elif r.target in (atoms['UTF8_STRING'],atoms['TEXT'],atoms['STRING']):
            data=C.create_string_buffer(text);x.XChangeProperty(d,r.requestor,p,atoms['UTF8_STRING'],8,0,data,len(text))
        else:success=False
        n=Event();n.notify=Notify(31,0,True,d,r.requestor,r.selection,r.target,p if success else 0,r.time)
        x.XSendEvent(d,r.requestor,False,0,C.byref(n));x.XFlush(d)
    x.XCloseDisplay.argtypes=[C.c_void_p];x.XCloseDisplay(d)

if __name__=='__main__':main()
