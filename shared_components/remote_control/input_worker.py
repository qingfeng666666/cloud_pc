"""Private stdin/stdout worker. Exiting/EOF releases all keys and buttons."""
import json
import os
import sys
from source import XInput,RemoteSource

def main():
    source=RemoteSource(os.environ['DISPLAY']);inp=None
    try:
        for line in sys.stdin:
            try:
                if len(line)>131072:raise ValueError('Input batch too large')
                body=json.loads(line)
                if body.get('init'):
                    if inp is not None:raise ValueError('Already initialized')
                    inp=XInput(os.environ['DISPLAY']);inp.fullscreen(int(body['window'],16))
                    inp.x.XRaiseWindow(inp.d,int(body['window'],16));inp.x.XSetInputFocus(inp.d,int(body['window'],16),2,0);inp.x.XFlush(inp.d)
                    source.session=dict(body['geometry'],id='input',owner='parent',closed=False,input=inp,last=0)
                    result={'ok':True}
                else:result=source._native_input('input','parent',body['events'])
            except Exception as exc:
                if inp:inp.release()
                result={'ok':False,'error':str(exc)}
            print(json.dumps(result),flush=True)
    finally:
        if inp:inp.close()

if __name__=='__main__':main()
