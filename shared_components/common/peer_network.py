"""Local interface facts only; never infer hotspot ownership from an SSID."""
import json
import os
import subprocess


def network_info(listen_port):
    if os.name=='nt':
        script=r'''
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$ProgressPreference='SilentlyContinue'
$all=@(Get-NetIPAddress -AddressFamily IPv4 | Where-Object {$_.IPAddress -notlike '169.254.*' -and $_.IPAddress -ne '127.0.0.1'})
$routes=@(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue)
$private=@()
try {
 $ics=New-Object -ComObject HNetCfg.HNetShare
 foreach($link in $ics.EnumEveryConnection){
  $cfg=$ics.INetSharingConfigurationForINetConnection($link)
  if($cfg.SharingEnabled -and $cfg.SharingConnectionType -eq 1){$private+=($ics.NetConnectionProps($link)).Name}
 }
}catch{}
$ifs=@($all | ForEach-Object {$address=$_;@{name=$address.InterfaceAlias;addresses=@(@{ip=$address.IPAddress;prefix=[int]$address.PrefixLength});gateway=@($routes | Where-Object {$_.InterfaceIndex -eq $address.InterfaceIndex} | Select-Object -ExpandProperty NextHop);wifi=($address.InterfaceAlias -match 'WLAN|Wi-Fi|Wireless')}})
$hot=@($all | Where-Object {$private -contains $_.InterfaceAlias} | Select-Object -ExpandProperty IPAddress)
$evidence='windows_ics_private_interface'
try {
 Add-Type -AssemblyName System.Runtime.WindowsRuntime
 $profiles=[Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]::GetConnectionProfiles()
 $active=$false
 foreach($p in $profiles){try{
  $m=[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]::CreateFromConnectionProfile($p)
  if([string]$m.TetheringOperationalState -eq 'On'){$active=$true;break}
 }catch{}}
 if($active){
  $indexes=@(Get-NetAdapter -IncludeHidden | Where-Object {$_.InterfaceDescription -match 'Wi-Fi Direct' -and $_.Status -eq 'Up'} | Select-Object -ExpandProperty InterfaceIndex)
  $hot=@($all | Where-Object {$indexes -contains $_.InterfaceIndex} | Select-Object -ExpandProperty IPAddress)
  $evidence='windows_tethering_active_private'
 }
}catch{}
@{interfaces=$ifs;hotspot_ips=$hot;hotspot_evidence=$evidence} | ConvertTo-Json -Depth 7 -Compress
'''
        raw=subprocess.check_output(['powershell.exe','-NoLogo','-NoProfile','-NonInteractive','-Command',script],timeout=15)
        result=json.loads(raw.decode('utf-8-sig'))
    else:
        interfaces=json.loads(subprocess.check_output(['ip','-j','-4','address','show'],timeout=5))
        routes=json.loads(subprocess.check_output(['ip','-j','-4','route','show','table','main'],timeout=5))
        ifs=[];hot=[]
        for link in interfaces:
            name=link['ifname'];addresses=[{'ip':a['local'],'prefix':a['prefixlen']} for a in link.get('addr_info',[]) if a.get('scope')=='global']
            if not addresses:continue
            wifi=os.path.exists('/sys/class/net/'+name+'/wireless')
            ifs.append({'name':name,'addresses':addresses,'gateway':[r['gateway'] for r in routes if r.get('dev')==name and r.get('dst')=='default' and r.get('gateway')],'wifi':wifi})
            if wifi:
                try:
                    con=subprocess.check_output(['nmcli','-g','GENERAL.CONNECTION','device','show',name],timeout=3).decode().strip()
                    cfg=subprocess.check_output(['nmcli','-g','802-11-wireless.mode,ipv4.method','connection','show',con],timeout=3).decode().splitlines()
                    if cfg==['ap','shared']:hot.extend(a['ip'] for a in addresses)
                except (OSError,subprocess.SubprocessError):pass
        result={'interfaces':ifs,'hotspot_ips':hot,'hotspot_evidence':'networkmanager_ap_shared'}
    result.update(ok=True,listen_port=listen_port)
    return result
