# 二进制文件传输 v1

## 通道和边界

JSON CLDC 控制连接继续处理命令、申请、票据和路由；数据使用独立 TCP 连接，不混入原控制字节流。两类连接复用从机配置的监听端口（默认 9527），首四字节 `CLDC` / `CLDB` 分流，不增加防火墙端口。

主机主动连接从机。主机转发从机间文件时分别连接来源和目标，从机不相互连接。向下挂设备传文件时，由中转从机主动连接指定设备；仅允许 `slave.json.binary_devices` 中明确列出的 `IP:端口`，默认空。设备须实现本协议的接收端。Android 从机从1.0.6起实现同一套文件/转发协议；旧APK须先更新安装，不能靠主机源码更新获得能力。ALXR是独立应用，不随从机更新。

文件按原始字节传送，不重新编码、不使用Base64。持续视频等数据使用下述通用TCP tunnel：AUTH/ready后透明转发原始字节，无预设文件长度或整流哈希；编码、封装、解码、帧时钟、丢帧及码率控制由上层应用负责，通道不绑定H.265或任何游戏。

## 控制协议

CLDC `0x0801` 请求，`0x0881` 回应，按 `request_id` 关联，不占用已有 `0x0701` 文件 RPC 类型。

请求字段：

- `operation`：`put` 或 `get`。
- `path`：最终目标或来源路径。
- `size`、`sha256`：上传时必需；下载由来源计算。
- `overwrite`：上传默认 false，显式 true 才覆盖。
- `device`：可选 `{ "host": "192.168.137.239", "port": 9532 }`，表示经本从机再转发一跳；这是配置示例，不表示现有 ALXR 监听该端口。

成功回应含随机一次性 `ticket`、`transfer_id`、从元数据准备完成时起60秒有效期以及文件元数据。票据绑定控制会话和申请方 TCP IP，控制会话关闭即撤销未用票据并关闭已绑定数据连接。全局最多 16 个准备中/待连接/活动传输，每条控制会话最多 4 个并发准备请求。

控制握手沿用现有 CLDC 的可信局域网模型，**不等同于新增了密码认证**。票据防止无授权数据连接，但 TCP/JSON 本身未加密；跨不可信网络应使用 WireGuard 等安全隧道。

## 数据协议

通用 TCP 转发新增 `tcp_tunnel_v1` 能力。JSON `0x0801` 请求 `{"operation":"tunnel","device":{"host":"192.168.137.239","port":9531}}`，仍要求 `binary_devices` 精确白名单、同一控制会话/IP 绑定和一次性票据。CLDB AUTH/ready 完成后，该连接切换为不解释内容的双向 TCP 字节流。主机使用 `host_program/device_transport.py` 的 `open_tunnel` 建立通道，可在其上执行设备自己的 CLDC 或其他协议，WIN 从机不需要助手专用程序。双向整体连续45秒无数据才超时，单向持续视频不会因反向无数据被关闭；上层在完全无数据时可发自己的保活；控制会话关闭会连带关闭隧道。主机侧 `DevicePeer` 提供通用 CLDC 握手、心跳、关联请求响应与推送事件处理。

固定 18 字节大端头：`magic[4] + version:u8 + type:u8 + payload_length:u32 + offset:u64`。

类型 AUTH=1、DATA=2、END=3、ACK=4。首包 AUTH 携带 64 字节 ASCII 票据，接收方确认 ready 后传 DATA；每包最多 256 KiB，按偏移连续传输。每条数据连接只承载一个文件，因此不需要每包重复传文件 ID。单文件上限 1 TiB。

END 后接收方验证长度和 SHA-256，将同目录临时文件原子提交，再返回 committed ACK。下载和主机中转也必须等最终接收方 ACK，不能把中转节点已接收视为文件已落地。接收方的 ACK 是传输层收尾信息，文件申请、路由仍走 JSON 控制连接。

默认目标已存在即失败；写入遵守 `CLOUD_MUTATION_ROOTS`，目标父目录须已存在。取消、断连、校验失败清理本次临时文件，不留下可见的半个目标文件。已原子提交的文件不会因为随后 ACK 丢失或取消而自动回滚；此时不得自动重试覆盖。

中转逐块读写并等待 drain，缓冲有界，不完整落盘、不解码图片。每次 socket 读写空闲超时 30 秒，并非整个大文件最多只能传 30 秒。整文件预计算哈希可能耗时，主机任务状态 preparing 与 transferring 分开。

## 主机本机 API

只访问 `http://127.0.0.1:19527/api/<目标从机ID>/binary`，POST JSON。拒绝带浏览器 Origin 的调用。请求启动后台任务后立即返回 `transfer_id`，不是等待大文件传完才返回；结果使用同一路由查询。

上传：

```json
{"operation":"upload","local_path":"/data/photo.jpg","path":"photo.jpg"}
```

下载（本机目标父目录须存在）：

```json
{"operation":"download","path":"photo.jpg","local_path":"/data/download/photo.jpg"}
```

经主机转发来源从机到目标从机：

```json
{"operation":"relay","source_id":"来源从机ID","source_path":"photo.jpg","path":"photo.jpg"}
```

上传或上述 relay 可附加 `device`，由目标从机再转发到白名单设备。目标从机的配置示例：

```json
{"binary_devices":["192.168.137.239:9532"]}
```

查询和取消：

```json
{"operation":"status","transfer_id":"启动时返回的ID"}
{"operation":"cancel","transfer_id":"启动时返回的ID"}
```

状态为 preparing / transferring / completed / failed / cancelled。主机最多同时 4 个任务，内存保存最近 32 个任务记录。取消后检查目标，不能假定已提交文件回滚。

## 三端实现

Windows/Linux共用`shared_components/common/binary.py`；Android1.0.6使用`BinaryChannel.java`，线格式与票据语义一致。三端声明`binary_transfer_v1`、`tcp_tunnel_v1`，支持put/get、经主机在从机间中转、白名单下挂设备put，以及通用TCP tunnel。不新增业务监听端口，不把文件或视频塞进JSON/Base64。

Android仍只允许共享根目录内读写；Windows/Linux沿用各自文件权限策略，协议一致不表示操作系统权限或Shell一致。Android接收前检查目录/覆盖条件，校验SHA-256后用同目录临时文件提交；控制连接断开撤销未用票据并关闭其数据连接。最多4个数据连接，与4个控制连接分别限额；文件哈希准备在独立线程执行，心跳/管理请求不等待大文件计算。

旧JSON小文件写入接口仍为1MiB、旧JSON下载仍有各端限制，仅用于兼容；大文件必须走本协议。协议单文件上限1TiB，不代表设备有这么多存储或已实测1TiB。无断点续传、无跨重启恢复、不自动重发未知结果的写操作。

经从机转发文件时，30秒空闲按双向整体活动判断，上传期间不因下游尚未返回最终ACK而误超时。TCP tunnel按双向整体45秒空闲判断。写入仍有30秒背压等待上限，不无限缓冲。

## 持续视频示例

从机配置`binary_devices`显式允许目标（如该从机本地某个视频服务`127.0.0.1:9000`）。主机内的业务代码调用现有通用接口：

```python
from cloud_pc.host_program.device_transport import open_tunnel
reader, writer = await open_tunnel(client, "127.0.0.1", 9000)
# 此127.0.0.1是从机所在设备。之后按视频服务协议发送请求或读取码流。
# HTTP源可发送GET，再读取HTTP响应；原始H.265/TCP源则直接按其协议读写。
```

其内部仍通过JSON申请一次性票据，主机主动连接从机9527，经CLDB AUTH/ready转入有界TCP转发。应用必须实现相应源/接收端；添加通道不等于所有旧播放器已自动改为经云电脑播放。当前独立手机播放器仍按它配置的HTTP地址取流，需要另行接入才会使用该转发路径。

## 验证

- Python真实TCP与Java生产二进制实现的JVM互通测试：文件收发、主机中转、Python↔Java下挂转发、20MiB文件与控制并行、空文件、目录/覆盖拒绝、损坏/偏移/超长帧清理、票据重用/错误来源/会话撤销、单向持续流与整体空闲关闭。
- Python测试同时覆盖哈希准备中撤销、每会话限额、慢速单向文件转发。执行`python3 -m unittest cloud_pc.desktop_version.tests.test_binary_transfer cloud_pc.desktop_version.tests.test_android_binary_interop`；Java互通测试需JDK17与org.json:json:20240303测试JAR（只在JVM测试使用，不打入APK）。
- 2026-11-09：29项互通/回归测试通过。Windows实际构建EXE在独立19529端口验证20MiB往返与持续单向流；没有覆盖正在运行的9527实例。NVENC生成H.265经Java生产实现转发52秒，约13.7MB，收发SHA-256一致并实际解码出图；测试运行于JVM，不能替代Android真机验收。
- Android APK release签名沿用原证书，需用户安装新版本后确认握手能力、再做真机大文件/视频验证。首次更新仍需要HTTP下载安装，旧版无法通过未具备的大文件通道自举接收16MB APK。
