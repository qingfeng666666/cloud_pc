"""DSH 0.2 launch-token exchange; credentials stay in memory, never in replies."""
import http.cookiejar
import json
from pathlib import Path
import re
import threading
from urllib import request, error, parse

class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class DshTransport:
    def __init__(self, url, config):
        self.url=url.rstrip('/')
        self.config=config
        self.modern=False
        self.lock=threading.RLock()
        self.jar=http.cookiejar.CookieJar()
        self.opener=request.build_opener(request.ProxyHandler({}),request.HTTPCookieProcessor(self.jar),NoRedirect())

    def login(self):
        log=Path(self.config.get('launch_log') or Path.home()/'.local/state/cloud_pc/llm_logs/DshBackend.log')
        try:
            with log.open('rb') as file:
                file.seek(max(0,log.stat().st_size-131072))
                text=file.read().decode('utf-8',errors='replace')
        except OSError:
            raise RuntimeError('DSH新版鉴权需要启动日志；请通过主机启动DSH或配置launch_log') from None
        tokens=re.findall(re.escape(self.url)+r'/\?token=([A-Za-z0-9_-]{32,128})(?:\s|$)',text)
        if not tokens:
            raise RuntimeError('未找到DSH启动令牌；请通过主机重新启动DSH，或配置其launch_log')
        self.jar.clear()
        req=request.Request(self.url+'/connect?'+parse.urlencode({'token':tokens[-1],'interactions':'none'}))
        try:
            response=self.opener.open(req,timeout=10)
        except error.HTTPError as exc:
            status=exc.code;exc.close()
            if status not in (302,303):raise RuntimeError('DSH启动令牌握手失败：HTTP '+str(status)) from None
        else:response.close()
        if not list(self.jar):raise RuntimeError('DSH鉴权没有返回API凭据')
        self.modern=True

    def rpc(self,method,body,rid):
        with self.lock:
            for attempt in range(2):
                endpoint=method.replace('.','/') if self.modern else method
                params=dict(body)
                if self.modern:
                    if method=='session.prompt':params.setdefault('requestId',rid)
                    params={'args':{'_request' if method=='session.list' else 'request':params}}
                payload={'type':'client-request','rpcId':rid,'method':endpoint,'payload':params}
                req=request.Request(self.url+'/api/'+endpoint,json.dumps(payload,ensure_ascii=False).encode(),{'Content-Type':'application/json'})
                try:
                    with self.opener.open(req,timeout=15) as response:return json.load(response)
                except error.HTTPError as exc:
                    status=exc.code;exc.close()
                    if status!=401 or attempt:
                        raise RuntimeError('本地DSH API HTTP '+str(status)) from None
                    # Authentication rejects before dispatch: only this case is retried.
                    self.login()
            raise RuntimeError('DSH鉴权失败；未重发操作')

    def event_headers(self):
        # A separate API operator per mux avoids invalidating HTTP or another mux.
        stream=DshTransport(self.url,self.config)
        stream.login()
        req=request.Request(self.url+'/api/remote.mux');stream.jar.add_cookie_header(req)
        return {'Cookie':req.get_header('Cookie','')}
