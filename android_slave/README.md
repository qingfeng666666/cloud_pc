# Android 从机

## 1.0.14

本机管理界面的 `assistant_ui` 操作加入允许列表，供安卓管理界面的「个人助手」经管理通道打开 18890 页面。

正式下载：`http://10.0.0.2:18765/cloud-android-slave-1.0.14.apk`。

## 1.0.13

允许签名授权的本机管理界面把 8800 页面请求交给已连接的云电脑主机。使用现有 Binder 和管理连接。


## 1.0.12 主机与中转地址分开配置

手机slave.json使用host_ips（真实主机的候选IP）和relay_ips（主机经中转设备连接手机时的来源IP），界面分别编辑，点启动保存并生效。不再同时保留host_ip/allowed_hosts。两类列表不能重复，实际接收规则是两者的并集；登记优先走已建立的CLDC，没有连接时使用主机地址，不能拿中转地址当主机登记目标。

```json
{
  "host_ips": ["10.42.0.1", "10.0.0.2", "192.168.4.10"],
  "relay_ips": ["192.168.137.1"]
}
```

以上是当前部署示例，不写入发布程序默认值。新安装默认host_ips=["10.0.0.2"]、relay_ips=[]。升级将旧allowed_hosts原样保留到host_ips，再删除旧字段；无法可靠知道旧列表里哪些是转发器，需用户把中转IP移到relay_ips一次。原始空白名单仍保持拒绝，不擅自补放行。WireGuard等其他配置保留。主机运行时传来的地址提示不再覆盖用户的IP配置。管理界面自身请求里的host_ip参数不属于手机slave.json的配置字段。

管理诊断返回host_ips、relay_ips及当前已加载的effective_source_ips，方便区分文件已保存与监听策略是否生效。此项是安卓配置整理，Windows/Linux现有allowed_hosts配置暂不改动。

## 1.0.11 中转激活与配置重载

管理界面激活/释放优先走已建立的CLDC，避免把转发器地址当主机。允许主机IP等设置变化后点启动会重载监听，无变化则保持连接。管理界面APK无需更新。

## 1.0.10 热点直传

新增hotspot_peer_v1，主机验证热点关系后授权其他从机直接发送文件与JSON消息。复用9527端口，随机密钥挑战校验，仅单次授权可连接；普通非主机请求仍拒绝。与主机保持控制连接，管理界面无需更新。详见[设计与用法](../shared_components/design/HOTSPOT_PEER.md)。

## 1.0.9 本机输入中继计时

管理界面1.0.21与安卓从机1.0.9配合记录发送至本机中继、写出耗时。仅增加通用信封诊断，不修改手柄映射及网络设置。

## 安卓从机1.0.8 持续输入通道

需同时更新管理界面1.0.19和从机1.0.8。发送与回执独立，新增排队、处理、往返及时钟误差日志，复用既有CLDB，不新增对外端口。手机实机输入延迟待安装后验证。

## 1.0.7 软件串流接收

新增 remote_video_receiver_v1 能力，为安卓管理界面 1.0.10 提供仅本机的视频接收器。视频沿既有 CLDB 二进制通道传输，临时端点授权绑定主机连接，退出或断线撤销；不增加公网监听端口。[设计与配置](../shared_components/design/REMOTE_CONTROL.md)。

从机提供通用文件访问、主机会话内管理请求及白名单 JSON/TCP 转发；不加载数字人、UE、模型、关节记录器或设备门户业务。应用业务由独立 MCP/应用负责。

## 启动与主机来源设置

1. 安装 Release APK；需要 VPN 时填入自己的配置并启动 WireGuard，不需要 VPN 可跳过。
2. 首次启动生成 `slave.json`，`allowed_hosts` 默认包含 `10.0.0.2`，或旧配置中已设置的 `host_ip`。
3. 在“允许连接的主机 IP”中填写实际主机来源 IP，多个用逗号分隔，之后重新启动从机。WireGuard 内填主机隧道 IP，局域网内填主机的局域网 IP，不填网段或通配符。
4. 点击“启动从机”。WireGuard 和从机独立启停；启动从机不会自动采集或启动其他应用。

配置位于应用外部文件目录，界面显示具体路径；`root` 默认 `shared`。管理界面是独立 APK，通过本机 Binder → 从机已建立的主机会话通信。

## 能力与限制

- CLDC/CLDB共用TCP9527，通过前4字节分流；控制连接、数据连接分别最多4条，前缀/握手有5秒期限，控制空闲读超时30秒。
- 主机主动连接；从机先检查 TCP 实际来源 IP，再检查主机角色。非允许来源直接关闭，不相信消息内自报的 IP。空列表拒绝全部连接，不需要配对密钥。
- 管理激活通过本机 Binder → 从机 → 主机登记。主机只接受已配置从机实际 IP/端口登记，再主动建立业务连接；登记成功不保证已连通。
- 目录、属性、读取和共享目录内明确修改；1.0.6加入CLDB二进制文件上传/下载、主机中转、白名单下挂转发及通用TCP隧道。旧JSON下载8MiB/写入1MiB仅为兼容，大文件走CLDB，分块256KiB，校验SHA-256，不整文件装入内存。
- `0x0901` / `0x0981` 提供通用 JSON/TCP 转发；目标须预先列入 `slave.json.local_services`，例如 `127.0.0.1:55701`。请求含 `host`、`port`、`request` 对象和最多 60 秒 `timeout`，请求、响应各最多 1 MiB。Android 此接口响应须为 JSON 对象。
- 不支持桌面 shell、屏幕/麦克风采集时明确返回不支持。UE 或数字人由独立服务实现，再经白名单通道转发。
- 不再开启历史实验端口 TCP 9541、UDP 9999，不再内置 HoloLens 设备门户操作。

## 日志与网络诊断

该手机共享目录内：`slave_runtime.log`。1.0.5起按手机本地日期记录，跨天在下一次写入/查看时删除旧日志重新开始，不保留历史归档；旧`slave_runtime.previous.log`也会清理。日志覆盖启动异常、来源拒绝、握手失败、连接和请求失败，不含 WireGuard 私钥。管理界面日志可经诊断汇集为 `management_ui.log`。

保留网络切换诊断：被动记录 Wi-Fi/移动网络/VPN 变化与 WireGuard 本地计数，不主动探测、不自动重启 VPN。WireGuard 上游 `tunnel:1.0.20260102` 保持原样，许可证见项目第三方声明。

## 构建

JDK 17、Android SDK 36、Gradle 8.11.1；`gradle :app:assembleRelease` 后按自己的发行证书签名。配置和密钥不打入 APK；覆盖安装须使用相同签名。

### 1.0.5 后台连接诊断

“查看从机运行日志”只显示最新100条完整JSON记录（不再按64KB截断），有“复制100条”按钮；共享文件保留当天所有记录。切换前后台即时记录`app_visibility`；亮灭屏、解锁、省电/Doze变化和每30秒采样记录`runtime_state`，含foreground、interactive、locked、power_save、device_idle、battery_optimization_exempt、background_restricted及进程importance。这些是Android公开状态，不等于已识别厂商全部后台管控策略。

每条CLDC连接含connection标识、对端端口、本机地址；记录心跳收到、回复成功刷入socket、处理耗时及断开前最后接收间隔。`heartbeat_reply_sent`不等于对端已收到TCP数据。诊断只记录状态，不改变重连、网络绑定、省电豁免，不获取CPU/Wi-Fi保持锁，不额外主动探测网络。WireGuard上游代码保持不变。

文件逻辑测试（JDK17）：编译`RuntimeLogFile.java`与`tests/RuntimeLogFileTest.java`，运行`com.cloudpc.androidslave.RuntimeLogFileTest`，覆盖11项UTF-8/完整100条/跨日与重启清理检查。APK实际设备事件需更新后验收。

### 1.0.6 二进制能力与Windows/Linux同步

新增`binary_transfer_v1`、`tcp_tunnel_v1`。JSON申请票据，9527上另一条TCP连接承载文件或透明数据流；控制/数据独立，可传持续视频，但不负责视频编解码。`slave.json.binary_devices`默认空，转发到本机服务或下挂设备前必须配置允许的`IP:端口`；大文件写入仍限制在共享根内，不改变允许主机IP策略。控制会话关闭会撤销票据/断开传输，失败临时文件清理。详细请求、限制与三端验收见[二进制设计](../shared_components/design/BINARY_TRANSFER.md)。

1.0.5新增的100条预览、复制、每日清空和运行状态/心跳日志保留。新版本首次须通过HTTP下载覆盖安装，旧版本没有大文件接收能力，不能用旧接口接收16MB安装包自举。实际手机文件落盘与播放需更新后验收。
