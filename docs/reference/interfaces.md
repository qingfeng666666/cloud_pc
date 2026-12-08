# 接口参考

适用范围为当前 Cloud PC JSON 控制、CLDB 文件/隧道、CLDP 热点直连以及管理 API。协议版本与产品安装包版本分别标识。字段大小、时间和固定端点以本文为权威定义，用户可配置默认值见[配置参考](configuration.md)。历史定义见[归档](../archive/README.md)。

## 通信端点

| 端点 | 监听范围与用途 |
|---|---|
| 主机 HTTP `127.0.0.1:19527` | 主机同设备 API |
| 主机注册 `19526/TCP` | 可配置监听地址，配置中的从机向其发送首次管理注册 |
| 从机 `9527/TCP` | 默认控制和数据监听端口，可配置；按 CLDC、CLDB、CLDP 前缀分流 |
| 桌面从机桥 `127.0.0.1:19528` | Windows/Linux 管理界面访问同设备从机 |
| Android Binder Provider | 签名权限保护的同设备管理桥，无 TCP 端口 |
| Windows 从机源 `127.0.0.1:19529` | 软件串流本地源，外部访问须经授权数据隧道 |
| Windows 主机源与其他临时接收器 | 随机回环端口，归属相应会话 |

`127.0.0.1` 指服务所在设备。普通请求通过主机已建立的业务连接双向发送。

## CLDC 控制封装

头为大端 `magic[4] + version:u16 + type:u16 + payload_length:u32`，共 12 字节。magic 为 ASCII `CLDC`，协议版本为 1，正文为 UTF-8 JSON 对象，正文最大 8 MiB。

`_request_id` 为传输关联标识，`request_id` 为某些业务操作自己的 ID。能力 `request_id_v1` 表示回复可回传 `_request_id`。任务 ID、管理会话 ID 和传输 ID 均有独立含义。

| 类型 | 请求 → 结果/事件 | 连接上下文 |
|---|---|---|
| 主机握手 | `0x0001` → `0x0002` | 从机业务连接 |
| 心跳 | `0x0003` | 业务连接 |
| 断开 | `0x00FF` | 业务连接 |
| 列目录 | `0x0101` → `0x0181` | 文件兼容接口 |
| JSON 下载 | `0x0102` → `0x0182` 分块、`0x0183` 完成 | 小文件兼容接口 |
| JSON 上传 | `0x0103` → `0x0184` | 小文件兼容接口 |
| 元信息 | `0x0104` → `0x0185` | 文件接口 |
| 删除、重命名、建目录 | `0x0105/0106/0107` → `0x0186` | 平台按能力支持 |
| 受限文件变更 | `0x0108` → `0x0187` | 文件接口 |
| 执行 | `0x0201` → `0x0202` 状态、`0x0203` 输出 | 任务接口 |
| 取消、查询任务 | `0x0204/0205` → `0x0284/0285` | `task_query_v1` |
| 采集配置 | `0x0302` → `0x0382` | 按能力协商 |
| 管理诊断 | `0x0605` → `0x0685` | 从机管理诊断 |
| 管理主动请求 | `0x0607` → 主机以 `0x0606` 回结果，再由从机 `0x0686` 确认 | `management_push_v1` |
| 关联 RPC | `0x0701` → `0x0781` | 从机业务连接 |
| 主机中转 RPC | `0x0702` → `0x0782` | 从机向主机提交 |
| 管理注册 | `0x0701` → `0x0781` | 主机注册端口的短连接 |
| 二进制准备 | `0x0801` → `0x0881` | 已建立的控制会话 |
| 本地请求 | `0x0901` → `0x0981` | 从机通用应用转发 |
| 软件串流控制 | `0x0A01` → `0x0A81` | 源/接收会话 |
| 热点控制 | `0x0B01` → `0x0B81` | 主机协调授权 |
| 通用错误 | `0x0FFF` | 结合请求上下文处理 |

`0x0701/0x0781` 的业务 RPC 与管理注册由监听端口和连接用途区分。`0x0602/0x0682` 等旧事件取队列方式仅属兼容范围，当前管理路径使用主动请求。已删除的 UE/数字人专用消息不作为通用接口能力。

## 管理路径

Android 管理界面通过同设备 Binder，桌面从机模式通过回环从机桥，主机模式通过本机主机 HTTP。业务请求在已建连接中包含 `operation`、`payload` 和 `send_id`。`send_id` 与结果 `request_id` 对应，用于本次管理请求返回。

```json
{"event":"host_management_request","send_id":"32位小写十六进制ID","operation":"slaves","payload":{"_management_session":"当前管理会话ID"}}
```

结果通过 `0x0606` 交付。

```json
{"request_id":"与send_id对应","result":{"ok":true}}
```

主机同设备管理 HTTP 请求采用 `X-Management-Session`。激活/释放为 `POST /api/management/session/activate` 和 `/release`，正文 `{"session_id":"32位小写十六进制ID"}`。首次注册短连接正文另含 `operation=activate|release` 和 `slave_port`，不接受自报 IP 替代实际来源。

| 字段或错误码 | 值与含义 |
|---|---|
| `active` | 管理归属已激活 |
| `connection_ready` | 管理所需的主从连接已在线 |
| `host_connecting` | 首次注册回连尚未就绪，结果包含 `ok=false,active=true` |
| `management_inactive` | 会话已被接替、失效或不属于此来源 |
| 首次注册就绪等待 | 最多 2 秒，未就绪时返回连接中 |
| 本地管理注册 TCP/读超时 | Android 默认分别 5 秒 |
| Android 业务结果等待 | 默认 30 秒 |

设备管理使用 `POST /api/management/slaves`，`action` 为 `list/add/remove/connect/active`，目标按该接口返回的设备 ID 或已配置地址指定。简略操作记录为 `GET /api/management/activity`。截图接口为 `POST /api/cloud/screen/capture`。截图目标为主机时用 `target=host`，从机目标使用其已配置地址字段。对应 CLDC 操作名为 `slaves/activity/screenshot`。

## 设备操作

| 主机本地 HTTP | 输入/结果 |
|---|---|
| `GET /api/slaves` | 返回 `slaves`，包括 `id/name/configured_name/host/port/connected/ips/via/capabilities/directory_access` 等可用字段 |
| `POST /api/<id>/connect` | 正文 `{}`，返回是否已启动连接；在线状态另查列表 |
| `GET /api/<id>/list?path=...` | 从机目录列表 |
| `GET /api/<id>/download?path=...` | 旧内容返回/兼容下载入口，不等价于主机文件落地任务 |
| `POST /api/<id>/rpc` | `operation` 与对象 `payload` |
| `POST /api/<id>/exec` | `cmd/cwd/task_id?/timeout_ms?/run_in_background?` |
| `GET /api/<id>/task_status?task_id=...` | 查询任务，返回源为从机或主机最后记录 |
| `POST /api/<id>/task_cancel` | 正文含 `task_id` |
| `POST /api/<id>/local_request` | 目标 `host/port`、对象 `request` 和可选 `timeout`，按本地白名单转交 |
| `GET /api/<id>/management_diag` | 汇集本机管理诊断，Android 可导出当前管理日志到从机共享目录 |

关联 RPC 外部结构为 `{"operation":"file.read","payload":{"path":"..."}}`。主机分配关联编号。Python 从机通过 `native_file_tools_v1` 报告下列文件工具；Android 等端点不能据此假定支持。`file.list/file.stat` 属于基础关联 RPC。

| operation | payload 主要字段 | 结果和约束 |
|---|---|---|
| file.read | file_path（兼容 path）、offset、limit | UTF-8 文本；offset 从 1 开始，默认 limit=200、最大 2000 行；返回带行号的 lines、sha256、total_lines、has_more、next_offset |
| file.write | file_path、content、expected_sha256 | UTF-8 写入；覆盖已有文件必须匹配旧文件哈希；新建无需旧哈希 |
| file.edit | file_path、old_string、new_string、expected_sha256、replace_all | 字面替换；默认要求唯一匹配；返回 replacements 和新哈希 |
| file.glob | path、pattern、limit | 文件路径匹配；limit 默认 100、最大 250；返回 matches、truncated、scanned、skipped |
| file.grep | path、pattern、include、limit | pattern 为字面文本，不是正则；include 默认 `*`；返回路径、行号和文本 |
| file.read_image | file_path | PNG/JPEG/GIF/WebP；返回 media_type 与 Base64 data，供模型查看，不是大文件传输接口 |

单文件工具上限 8 MiB；read 单次返回最多 60,000 字符。glob/grep 最多扫描 5,000 个文件或 3 秒；grep 单行返回最多 2,000 字符并标识截断。路径最长 4,096 字符。写入使用临时文件、同步和原子替换，检查外部修改，拒绝符号链接替换。错误返回 `ok=false,error={code,message}`，常见 code 为 `PERMISSION_DENIED/NOT_FOUND/BAD_REQUEST/INTERNAL_ERROR`。这些限制不等同于二进制文件传输的容量限制。

任务 ID 为 8～80 个字母、数字、下划线或连字符。HTTP 等待默认 60000 ms，最多按任务 API 支持值处理。返回 `state=submitted`、`may_still_be_running=true` 或未知时，需查询任务 ID。每条任务输出查询最多返回 4000 字符，保存每流最后 131072 字符，每端最多保留 512 条任务记录。

## 目录与能力

`directory_access` 字段包括 `shared_root/read_scope/read_roots/write_roots/write_scope/exec_supported/exec_scope/exec_directory_restricted/exec_shell/system`。旧端或离线未知时可为 null。

`read_scope` 为 `os_permissions` 或 `shared_root`。`write_scope=file_interfaces`，`write_roots` 为文件修改接口根目录。`exec_scope` 为 `process_account_permissions` 或 `unsupported`。当前任意代码执行不采用目录沙箱，`exec_directory_restricted=false`。具体路径与 Shell 来自设备报告。

## 二进制文件与隧道

主机本地入口为 `POST /api/<目标id>/binary`。返回后台 `transfer_id`，状态查询使用同一路由。

```json
{"operation":"upload","local_path":"/data/photo.jpg","path":"photo.jpg","overwrite":false}
```

```json
{"operation":"download","path":"photo.jpg","local_path":"/data/download/photo.jpg","overwrite":false}
```

```json
{"operation":"relay","source_id":"来源设备ID","source_path":"photo.jpg","path":"photo.jpg","route":"auto","overwrite":false}
```

```json
{"operation":"status","transfer_id":"上次返回的ID"}
```

取消用 `operation=cancel`。状态为 `preparing/transferring/completed/failed/cancelled`。主机同时最多 4 个任务，内存保留最近 32 条任务历史。状态 completed 表示最终接收方已确认提交。

控制准备操作为 `put/get/tunnel`。文件 put 包含 `path/size/sha256/overwrite`，get 由来源返回元数据，tunnel 包含 `device={host,port}`。成功结果包含 `ticket/transfer_id/expires_in` 及文件所需元数据。

CLDB 头为大端 `magic[4]=CLDB + version:u8=1 + type:u8 + payload_length:u32 + offset:u64`，共 18 字节。AUTH=1、DATA=2、END=3、ACK=4。AUTH 携带 64 字节 ASCII ticket；ACK 正文的阶段为 ready 或 committed。每块数据最大 256 KiB，文件上限 1 TiB，票据有效期为准备完成后 60 秒。

接收时验证长度、偏移与 SHA-256，同目录临时文件原子提交。文件目标父目录必须已存在，默认不覆盖。控制会话关闭时撤销票据并关闭所属数据连接。Python 全局最多 16 个准备或活动传输，每控制会话最多 4 个，Android 控制与数据连接各最多 4 个。

普通 socket 读写/背压默认上限 30 秒，文件中转按双向整体活动判定 30 秒闲置，透明 TCP 隧道按双向整体 45 秒闲置。文件 END 后校验与提交，tunnel 在 ready 后切换成无文件帧封装的双向字节流。

## 热点直连

能力为 `hotspot_peer_v1`，源侧串流桥另需 `peer_bridge_v1`。主机协调入口 `POST /api/peer`，正文包含 `operation/source_id/target_id`。操作包括 `check/message/transfer/tunnel_authorize/inbox/revoke`，个别操作只要求目标。单从机 `/api/<id>/peer` 公开 `network/inbox/revoke`。

授权包含随机 grant_id、256 位 key、来源 IP、kind、票据与 60 秒有效期，kind 为 `message/file/tunnel`。消息最多 64 KiB，接收队列最多 8 条。

数据连接以 `CLDP` 开始，换行 JSON 预检包含 `grant_id/nonce/proof`。nonce 为 64 位十六进制字符串，proof 为 HMAC-SHA256，输入为 ASCII `CLDP-v1\n角色\ngrant_id\n客户端nonce\n服务端nonce`；客户端首次证明的服务端 nonce 为空。服务端返回新 nonce 与角色为 server 的证明。授权消费后，文件/隧道继续使用 CLDB AUTH 与票据。

桥操作 `bridge_start/bridge_status/bridge_stop` 由主机下发。start 限定本地白名单服务、对端授权、可选的 HTTP 前言与双向转发。运行作业与当前主机控制会话绑定。`auto/direct/host` 路由值见二进制 API。

## 软件串流

管理入口 `POST /api/management/remote`，CLDC 管理操作 `remote_control`，动作 `list/start/input/stop`。target 为 `host` 或已配置从机 ID。start 包含 `window_id`，配置应用列表中该字段实际为应用 ID。旧 Linux 配置没有 apps_file 时保留窗口 ID 入口。

源返回 `session_id/width/height/fps/codec/input_extensions/input_stream`，width/height 单位像素，fps 单位帧/秒。手机接收会话返回本机 `video_url/input_url`，只供本设备播放器使用。输入/停止附对应 session_id。

桌面事件为 `move{x,y}`、`button{button,down}`、`key{key,down}`、`wheel{delta}`、`text{text}` 和 `release`。x/y 为 0～1 归一化画面坐标；鼠标按钮为 1/2/3，滚轮 delta 范围为 -10～10，文本最多 16384 UTF-8 字节，每批最多 64 个事件。扩展事件按源宣告的 input_extensions 传递。持续输入为有界换行 JSON 信封，包含 seq、events 和可选 trace。

离屏应用 stdout 连续输出紧密排列的原始帧，无额外帧头。BGRA/RGBA 为 width×height×4 字节，RGB24/BGR24 为 ×3，NV12/YUV420P 为 ×1.5，尺寸为偶数。stdin 每行 `{"events":[...]}`，UTF-8 编码。程序 stderr 用于诊断。输入队列满返回错误，queued 仅表示入队。

默认视频为 H.265 NVENC、1280×720、30 fps、3000000 bit/s，应用可覆盖输出参数。当前安卓播放器解码 H.265。源租约为 20 秒，管理输入/空事件保活；直连桥 raw copy 空闲上限 30 秒。虚拟手柄适配器在 600 ms 无输入时归零，在 3 秒仍无输入时撤除虚拟设备，显式退出时立即撤除。

## LLM 对话

统一 `POST /api/management/llm/<operation>`，CLDC 操作为 `llm_<operation>`。

| operation | 输入 | 主要输出 |
|---|---|---|
| providers | `{}` | 提供商及启用情况 |
| sessions | provider、可选 cursor | 会话列表、下一页游标和缓存信息 |
| create | provider、request_id | 新 session_id |
| open/current | provider、session_id | text、revision、busy、run_status、status_text 及历史裁剪标志 |
| send | provider、session_id、request_id、text | 提交编号、阶段与排队状态 |
| stop | provider、session_id、request_id | 中止当前回合的结果 |

provider 为 codex/dsh/opencode。SEND 文本非空、最多 16384 UTF-8 字节，不允许 NUL。主机排队总量最多 64 条，正文仅内存保存。请求 ID 对应去重记录持久化。

run_status.state 包含 idle、working、executing、waiting_approval、retrying、completed、stopped、failed。连接错误单独表达。公开状态可带累计工作时间、queued_count 等字段。界面轮询当前会话文字的默认周期为 1 秒，控制请求本身在已有连接上主动发送。

## 兼容与错误

端点能力缺失时返回明确错误，不根据其他设备的能力推断。通用 RPC 返回 `ok=false,error={code,message}`，部分本地 API 使用字符串 error，应按具体端点解析。管理会话错误额外带 code；任务可能仍运行时保留 task_id。

Python 协议常量入口为 `shared_components/common/protocol.py`，管理注册上下文在 `host_program/management_session.py`，Android 在其 CldcServer/BinaryChannel/PeerTransport 中匹配。字段说明与代码不一致时记录实现差距并按项目决策权限裁决。
