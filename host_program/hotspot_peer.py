"""The host verifies local hotspot topology and delegates one scoped operation."""
import asyncio
import ipaddress
from common.peer import REQUEST,RESULT,CAPABILITY


def relationship(source,target):
    for child,parent,reverse in [(source,target,False),(target,source,True)]:
        if parent.get('hotspot_evidence') not in ('windows_ics_private_interface','windows_tethering_active_private','networkmanager_ap_shared','android_ap_interface'):
            continue
        for interface in child.get('interfaces',[]):
            if not interface.get('wifi'):continue
            for gateway in interface.get('gateway',[]):
                if gateway not in parent.get('hotspot_ips',[]):continue
                for address in interface.get('addresses',[]):
                    ip=address.get('ip');prefix=address.get('prefix')
                    try:
                        subnet=ipaddress.IPv4Network(str(ip)+'/'+str(prefix),strict=False)
                        if not 8<=prefix<=30 or ipaddress.IPv4Address(gateway) not in subnet or ip==gateway:continue
                    except (ValueError,TypeError):continue
                    return {'source_ip':gateway if reverse else ip,'target_ip':ip if reverse else gateway,
                            'evidence':'client_wifi_gateway_matches_active_hotspot'}
    return None

class HotspotPeers:
    def __init__(self,api):self.api=api
    async def command(self,client,body,timeout=25):
        result=await self.api.request(client.slave_id,REQUEST,body,RESULT,timeout=timeout)
        if result.get('error') or result.get('ok') is False:raise RuntimeError(result.get('error',result.get('message','Peer request failed')))
        return result
    async def check(self,source_id,target_id):
        clients=self.api._clients
        if source_id==target_id:raise ValueError('Source and target must differ')
        source=clients.get(source_id);target=clients.get(target_id)
        if not source or not target:raise ValueError('Peer devices must be configured')
        if not source.is_connected or not target.is_connected:return {'ok':True,'eligible':False,'reason':'One or both slaves are offline'}
        if any(CAPABILITY not in c.capabilities for c in (source,target)):return {'ok':True,'eligible':False,'reason':'Both slaves require hotspot_peer_v1 update'}
        try:a,b=await asyncio.gather(self.command(source,{'operation':'network'}),self.command(target,{'operation':'network'}))
        except (RuntimeError,ConnectionError,asyncio.TimeoutError) as exc:return {'ok':True,'eligible':False,'reason':'Network verification unavailable: '+str(exc)[:160]}
        route=relationship(a,b)
        return {'ok':True,'eligible':bool(route),'reason':'' if route else 'No confirmed direct hotspot relationship',
                'route':route,'source_network':a,'target_network':b}
    async def execute(self,body):
        op=body.get('operation');source_id=body.get('source_id');target_id=body.get('target_id')
        if op in ('inbox','revoke'):
            target=self.api._clients.get(target_id)
            if not target or CAPABILITY not in target.capabilities:raise ValueError('Updated target slave required')
            return await self.command(target,{'operation':op})
        if op=='message':
            import json
            if len(json.dumps({'data':body.get('data')},ensure_ascii=False,separators=(',',':')).encode())>65535:raise ValueError('Peer message exceeds 64KiB')
        check=await self.check(source_id,target_id)
        if op=='check':return check
        if op not in ('message','transfer','tunnel_authorize'):raise ValueError('Unsupported peer operation')
        if not check['eligible']:return {'ok':False,'not_eligible':True,'error':check['reason']}
        source=self.api._clients[source_id];target=self.api._clients[target_id];route=check['route']
        if op=='tunnel_authorize':
            grant=await self.command(target,{'operation':'authorize','peer_ip':route['source_ip'],'kind':'tunnel','request':{'operation':'tunnel','device':body['device']}})
            return {'ok':True,'grant':grant,'local_ip':route['source_ip'],'peer_ip':route['target_ip'],'peer_port':check['target_network']['listen_port'],'route':'peer_direct'}
        if op=='transfer':
            info=await self.command(source,{'operation':'info','path':body['source_path']},timeout=60)
            request={'operation':'put','path':body['path'],'size':info['size'],'sha256':info['sha256'],'overwrite':bool(body.get('overwrite',False))}
        else:request=None
        grant=await self.command(target,{'operation':'authorize','peer_ip':route['source_ip'],'kind':'file' if op=='transfer' else 'message','request':request})
        # Grant issuance is read-only. After send is submitted, never fall back/replay on failure.
        send={'operation':'send','peer_ip':route['target_ip'],'local_ip':route['source_ip'],
              'peer_port':check['target_network']['listen_port'],'grant':grant}
        if op=='transfer':send['path']=body['source_path']
        else:send['data']=body.get('data')
        try:result=await self.command(source,send,timeout=3600 if op=='transfer' else 30)
        except BaseException:
            async def revoke():
                await asyncio.gather(*(self.command(c,{'operation':'revoke','grant_id':grant['grant_id']},timeout=3) for c in (source,target)),return_exceptions=True)
            await asyncio.shield(revoke())
            raise
        self.api.activity.record(source.host_ip,'从机直传 → '+target.address,'完成' if result.get('ok') else '失败')
        return dict(result,route='peer_direct',source_id=source_id,target_id=target_id)
