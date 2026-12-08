# 热点从机直连

主机始终主动建立、保持两端CLDC控制连接。仅当系统报告的客户端Wi-Fi网关对应另一从机的活动热点接口，且双方同子网时，主机才允许直连。SSID/IP相似、处于同一普通路由器下不构成授权。

新增peer_control_v1控制请求0x0B01/结果0x0B81，复用9527监听，新增CLDP预检前缀。主机按具体操作下发单次授权：随机grant_id、256位key、源IP、操作及60秒有效期。CLDP双方以随机nonce和HMAC-SHA256证明持钥，密钥不在点对点链路发送；授权只消费一次。普通非主机CLDC或未授权CLDB仍拒绝。主机控制连接断开时撤销授权并关闭相关数据连接。

首版公开操作：check/network（只读接口/网关/热点状态）、message（<=64KiB JSON消息，最多8条待取，满时拒绝、不静默丢弃）、transfer（沿CLDB直接传文件并校验提交）、inbox（取走消息）、revoke、tunnel_authorize（向应用/MCP发出受限原始流授权）。通用tunnel授权复用CLDB的本机端点白名单，供数据流接入；现有播放器视频路由不自动改动。

主机本地/api/peer负责检查关系和协调；现有binary relay默认auto：可确认直连条件时在两端执行直接发送，条件不满足则保持主机中转。已经发出写操作后不因未知结果自动换路重放。显式direct不满足条件则返回原因。

Windows优先读取WinRT移动热点On状态及活动Wi-Fi Direct接口，兼容ICS私有接口；Linux读取NetworkManager AP/shared接口。Android作为客户端报告物理Wi-Fi默认网关与接口地址，不需要位置权限。首版尚不能可靠确认Android作为热点方，遇到该情况不自动授权，保留主机中转。没有新增hotspot_interfaces配置字段。

测试应包括：不同子网/普通AP拒绝；错误HMAC/IP/过期/重放拒绝；主机断线撤销；Python/Java互通消息和文件、SHA256提交；直连条件不满足不影响既有主机路由。


## 使用与边界

主机、Windows/Linux从机源码已同步，Windows实机已替换G:/eu5_project/cloud_pc/CloudSlave.exe并保留.before-hotspot-peer-20261110备份；安卓需安装cloud-android-slave-1.0.10.apk，管理界面无需更新。主机已有控制连接是授权前提，手机换热点后可继续通过WireGuard地址或已放行的via隧道让主机连接；直传数据使用热点局域网地址，Android发送时绑定对应物理Network，避免走VPN。

不修改allowed_hosts/binary_devices来普遍放开其他从机。收到非主机连接时，只允许临时授权的来源走CLDP验证；普通CLDC/未授权CLDB仍拒绝。JSON消息只交付到接收队列，不当作EXEC命令自动执行。热点信息变化后新的授权必须重新验证；现有链路绑定原物理地址，断网/闲置/主机撤销或控制连接断开时终止，不自动重放旧操作。

### 本机主机API

所有示例发到127.0.0.1:19527，source_id/target_id来自/api/slaves；不是公开远程接口。

```json
{"operation":"check","source_id":"WIN_ID","target_id":"PHONE_ID"}
```

上例POST /api/peer，返回eligible、原因和接口事实。未更新端点或不满足热点关系时eligible=false。

```json
{"operation":"message","source_id":"WIN_ID","target_id":"PHONE_ID","data":{"type":"test","text":"直连测试"}}
```

上例POST /api/peer；POST /api/PHONE_ID/peer，body={"operation":"inbox"}取出收到的消息。

```json
{"operation":"relay","source_id":"WIN_ID","source_path":"G:/eu5_project/test.bin","path":"test.bin","route":"direct","overwrite":false}
```

上例POST /api/PHONE_ID/binary，沿用原有后台transfer_id/status接口。route=direct强制检查热点并直传；auto（默认）仅在尚未发送写操作且条件不符时使用原主机中转；host强制中转。已提交直传后失败不换路重放。

POST /api/SLAVE_ID/peer，operation=network/inbox/revoke，供主机查询单设备状态或撤销。撤销可附grant_id只关闭单次授权，省略表示撤销该主机控制会话下的peer授权。

### 通用原始数据流

POST /api/peer body含operation=tunnel_authorize、source_id、target_id、device={host,port}；目标本机服务须在binary_devices或该主机临时本机端点授权内。返回grant/local_ip/peer_ip/peer_port，仅供受信任应用使用，勿写入公开日志。应用可调用common.peer.open_authorized_tunnel取得reader/writer，后续字节不经过主机。流的协议、编码、业务内容由应用/MCP处理。现有软件串流播放器尚未接入该直传SDK，仍走原主机中转路线。

Windows热点查询使用微软NetworkOperatorTetheringManager接口，参考：https://learn.microsoft.com/en-us/uwp/api/windows.networking.networkoperators.networkoperatortetheringmanager 。实机确认热点192.168.137.1，其他设备连同一普通路由器不构成此规则。

## 验证记录

60项相关测试通过；最后消息锁范围调整后重跑6项peer测试通过。覆盖Python→Java、Java→Python中文消息和2MiB文件，SHA256/字节一致；错误密钥、错误来源、过期、重放、普通CLDC绕过拒绝；控制断开撤销，原始100KB隧道回显与单授权撤销；原CLDB中转、管理会话及多IP候选回归。

Windows EXE构建成功，已运行且握手报告hotspot_peer_v1；实际peer/network请求确认移动热点接口。Android APK正式签名，SHA256=42c61016b3bd72514816aa60f7c1eec78c3ced4e3e2e4e60ca77a5db2a7baa60，已通过CLDB传到手机share。手机实机直传性能待安装并连接Windows热点后验收，不将JVM互通测试描述为手机实测。


## 1.0.11 中转下的管理激活与界面配置生效

安卓管理激活/释放优先沿本机从机已有CLDC连接发送management_activate/management_release，由主机按该连接的逻辑设备身份办理，不根据NAT后的源IP认设备，也不在提交超时后另走bootstrap重发。仅无现成主机连接时保留原登记方式。

SlaveClient HELLO新增host_address，取主机该连接的本地接口地址；安卓只保存主机明确提供的地址，不把TCP转发器地址当作主机地址。实际业务走现有CLDC，不要求管理界面直接连接19527。

安卓点击启动从机前保存界面到slave.json；服务对name/port/root/allowed_hosts/binary_devices构造配置指纹。无变化不打断现有连接，有变化重新创建监听器并记录slave_config_reload。旧1.0.10及更早版运行中点启动会直接返回，需先停止再启动，这不是界面未保存。

Windows当前slave.json已保留原binary_devices并增加192.168.137.62:9527，已重启加载。部署时的stdout/stderr重定向已撤销，Windows控制台恢复显示日志，原落盘slave.log继续保留。手机allowed_hosts中应允许中转来源192.168.137.1；这不是Linux主机的IP，而是手机看到的转发器来源。保留10.42.0.1/10.0.0.2等原主机来源，才能切回其他路径。

22项管理会话、多IP、主机与peer回归通过，包含中转设备经已有连接激活/释放时使用其device身份。安卓1.0.11正式构建通过；实机管理激活待安装后复验。


## 安卓1.0.12地址字段整理

仅手机从机slave.json迁移为host_ips与relay_ips，分别表达主机地址和受信任转发来源，替代有重叠语义的host_ip/allowed_hosts。有效接收来源仍为并集；中转IP不会作为主机登记目的地址。界面保存的是两份完整列表，互不覆盖、禁止重叠。旧白名单先完整保留到host_ips（无法自动判定每个旧IP角色），用户把中转IP移到relay_ips一次。旧配置空列表仍拒绝所有来源。配置错误不覆盖文件。新增HostAccessConfigTest验证迁移、幂等、无关配置保留、角色分离、有效ACL、非法输入与空拒绝。管理界面APK、Windows主从程序无需因此重新构建。

## 软件串流接入（2026-11-10）

安卓管理界面选择 Windows 从机的软件后，主机先创建接收会话与源会话，再核验双方热点关系。
Windows 从机需报告 `peer_bridge_v1` 能力。满足条件时，主机为视频与输入分别签发一次性 tunnel 授权，
由 Windows 从机连接手机现有的 9527 端口。视频单向转发，输入与输入回执双向转发，数据不经过主机。
源端只允许访问 `binary_devices` 中已配置的本地服务；当前软件串流源为 `127.0.0.1:19529`。
手机接收服务使用既有临时本地视频端点，不增加对外端口，不需要更新管理界面 APK。

主机保留会话建立、授权、停止及状态监控职责。关闭串流、管理会话失效、主机控制连接断开，均会停止或撤销直连。
未确认热点关系或旧版源端则沿用主机转发；已启动直连后失败会清理并报错，不自动重放输入。
主机日志 `remote_route peer_direct` 表示所选直连路径；`remote_route host_relay` 记录热点核验失败的回退原因。

验证：`test_peer_bridge.py` 覆盖双向字节传输、HTTP 接入、停止清理、本地端点白名单、主机直连分支与非热点回退；
`test_hotspot_peer.py` 覆盖 Python/Java 跨端授权传输、错误授权拒绝及撤销。
真机核验确认 Windows 192.168.137.1 与安卓 192.168.137.62 的热点关系；实际游戏串流流畅度仍需播放验收。
