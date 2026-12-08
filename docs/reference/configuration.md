# 配置参考

> 状态：Review · 描述对象：配置契约；对应当前源码。职责见[总体设计](../design/overall.md)，接口常量见[接口参考](interfaces.md)。

## 文件位置与加载

三个模块分别使用 `host.json`、`slave.json`、`management.json`。Windows 发布版在对应 EXE 同目录；Linux 发布版在启动脚本指定的配置目录，发布脚本应设为自身目录；源码默认位于仓库根目录。`CLOUD_CONFIG_DIR` 可覆盖默认目录，支持 `--config` 的入口也可指定文件。首次启动生成默认值，升级保留既有文件；无效 JSON 报错，不静默恢复默认值。手工修改后重启对应模块。

Android 各应用在自身外部文件目录保存配置，典型位置为 `/storage/emulated/0/Android/data/com.cloudpc.androidslave/files/slave.json` 与 `/storage/emulated/0/Android/data/com.cloudpc.management/files/management.json`。系统文件访问限制可能使文件管理器无法直接进入。密钥、地址、历史会话等实际配置不应提交公共仓库。

## 主机 host.json

| 字段 | 默认值 | 作用 |
|---|---|---|
| headless | true | 是否不启动主机自带桌面窗口 |
| slaves | [] | 初始连接目标及候选地址 |
| current_slaves | [] | 保存的从机列表状态，由程序维护 |
| relay_grants | [] | 保存的转接配置，由程序维护 |
| management_bind / management_port | 0.0.0.0 / 19526 | 管理激活登记监听；不是本地 HTTP 操作接口 |
| management_interval | 5 | 主动激活新管理会话后 5 小时内的连接检查间隔，单位秒 |
| log_level | INFO | 日志等级 |
| llm | 见下文 | 已在主机安装的 LLM 接入配置 |
| remote_control | 见下文 | 主机作为串流源时的默认配置 |

`slaves` 可使用单地址字符串，或带稳定名称的对象。建议给设备命名；`ips` 最多 16 个候选，按配置顺序尝试，当前管理登记的实际来源地址可获得运行期优先级。不会因此改写候选顺序。`via` 引用另一已配置设备名称，表示经该设备中转；不允许循环路径。设备名称不是接口返回的设备 ID。

```json
{
  "headless": true,
  "slaves": [
    {"name": "Windows设备", "host": "10.0.0.6", "port": 9527},
    {"name": "手机", "port": 9527, "ips": [
      {"host": "192.168.137.62", "via": "Windows设备"},
      "10.42.0.173",
      "10.0.0.7"
    ]}
  ]
}
```

LLM 默认启用三个提供方：Codex 命令为 `["codex","app-server","--stdio"]`、socket 为 `auto`；DSH 地址 `http://127.0.0.1:3080`，启动命令 `["dsh","web"]`；OpenCode 地址 `http://127.0.0.1:4096`，启动命令 `["opencode","serve","--hostname","127.0.0.1","--port","4096"]`。每个提供方可设置 `enabled`。请求相应提供方时才启动或复用服务；模型、凭据和权限由用户提前配置，不随主机启动擅自变更。

`remote_control` 默认值：`display=":20"`、`ffmpeg=""`、`xauthority=""`、`apps_file=""`、`gpu=0`、`bitrate=3000000`。空 FFmpeg 路径使用程序的查找逻辑；空应用配置保留旧窗口枚举兼容入口，新部署应填写明确的应用列表文件。

## Windows/Linux 从机 slave.json

| 字段 | 默认值 | 作用 |
|---|---|---|
| root | shared | 文件接口写入根目录；相对路径按配置目录解析 |
| port | 9527 | CLDC 业务监听 |
| name | 本机主机名 | 展示名称 |
| allowed_hosts | ["10.0.0.2"] | 允许建立主机连接的实际来源 IP |
| management_port | 19528 | 仅本机管理桥监听端口 |
| binary_devices | [] | 允许二进制隧道连接的明确目标 |
| local_services | [] | 允许通用本地转发的服务列表 |
| log_level | INFO | 日志等级 |

读文件范围、写入范围与 exec 权限不是同一规则。Python 从机的读取受系统账号权限约束，文件接口修改受配置根目录约束；exec 使用程序账号权限，不是目录沙箱。Windows exec 默认 PowerShell，Linux 默认 `/bin/sh`。以设备返回的 `directory_access` 为准。

Windows 路径在 JSON 中需双写反斜杠，例如 `"root":"F:\\project"`，也可使用 `"root":"F:/project"`。

## Android 从机 slave.json

| 字段 | 新安装默认值 | 作用 |
|---|---|---|
| name / port / root | AndroidSlave / 9527 / shared | 展示名、监听端口、共享目录 |
| host_ips | ["10.0.0.2"] | 主机候选及允许来源地址 |
| relay_ips | [] | 允许的中转连接来源地址 |
| host_registration_port | 19526 | 首次管理激活登记端口 |
| wireguard_config | 空字符串 | 用户自行填写的 WireGuard 配置 |

`host_ips` 与 `relay_ips` 合并用于来源检查，但两者不得重叠；仅接受有效数字 IP。旧 `host_ip/allowed_hosts` 按迁移逻辑转换，不能作为新配置继续维护。手机处于 Windows 热点下时，中转来源通常是该热点网关，不能把它误认为远端主机自身的 IP。启动从机时保存界面设置；启动 WireGuard 时保存 VPN 配置，两项独立启停。Android 不提供任意 exec。

## 管理界面 management.json

Windows/Linux 默认 `role="slave"`、`host_ip="10.0.0.2"`、`last_dialogue=null`。`role` 决定通过本机主机还是本机从机通信；不能把主机的本地 HTTP 接口对外开放来替代本机桥。

Android 管理界面经本机从机 Binder 通信，不维护独立远端设备清单。配置中 `on_host` 表示所在角色，`last_llm_provider`、`last_llm_session` 和 `recent_llm_sessions` 保存会话导航状态。设备列表从主机取得，旧 `host_ip` 及固定从机条目由迁移移除。管理激活状态由主机决定，配置中的历史页面不代表当前拥有管理权。

## 串流应用列表

文件顶层为 `{"apps":[...]}`，每项 `id/title/command` 必填，id 非空且唯一。command、setup_command、teardown_command 为可执行文件和参数组成的非空字符串数组，不能填成一段 Shell 文本。command[0] 必须是绝对路径，cwd 如提供也必须是绝对路径。

| 字段 | 默认值 / 限制 | 作用 |
|---|---|---|
| mode | native_desktop | native_desktop / gpu_virtual / offscreen |
| command / cwd / env | 必填命令 / 程序目录 / 空对象 | 启动参数、工作目录、字符串环境变量 |
| width / height | 1280 / 720；16～8192、偶数 | 输出尺寸 |
| fps | 30；1～120 | 目标帧率 |
| bitrate | 3000000；100000～100000000 | bit/s |
| gpu | 0；0～32 | 编码 GPU 索引 |
| encoder | hevc_nvenc | hevc_nvenc / h264_nvenc / libx264 / libx265；接收端须兼容 |
| display / xauthority | 按模式和环境决定 / 不覆盖 | Linux X11 输出与认证；虚拟模式默认 :20 |
| monitor / window_title | 不指定 | Windows 输出设备名与窗口匹配；gpu_virtual 必须指定 monitor |
| pixel_format | bgra | 离屏支持 bgra/rgba/rgb24/bgr24/nv12/yuv420p |
| setup_command / teardown_command | 不执行 | 环境准备与恢复，各自受超时约束 |
| stop_app | false | 桌面串流结束是否终止软件；离屏进程随会话清理 |

```json
{
  "apps": [
    {
      "id": "editor",
      "title": "编辑器",
      "command": ["/opt/editor/bin/editor"],
      "cwd": "/opt/editor",
      "mode": "gpu_virtual",
      "display": ":20",
      "width": 1280,
      "height": 720,
      "fps": 30,
      "encoder": "hevc_nvenc"
    }
  ]
}
```

示例路径需替换为实际程序。离屏应用必须实现[帧与输入契约](interfaces.md#软件串流)，仅修改 mode 无法为普通软件增加离屏能力。解析权威实现为 `shared_components/remote_control/app_stream.py`，修改解析字段时同步本表。

## 维护边界

配置由用户和相应模块共同维护。读取失败必须保留原文件并报出具体原因；不将运行期探测结果无条件写入用户候选地址。配置变更验收至少包括：首次生成、保留旧值、无效 JSON、路径解析、候选地址切换与来源拒绝。字段变化同时更新本参考、示例及迁移说明。
