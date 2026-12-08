# 软件串流远控 v1（MVP）

## 范围与交互

安卓管理界面首页“软件串流远控”→选择主机或从机→选择配置的应用→启动应用并全屏播放、回传输入→退出。全屏视图提供退出、左/右键、文字粘贴和Enter；支持触摸拖动、外接键盘。现有截图、LLM会话不改。

当前源后端支持 Linux 和 Windows 的原生桌面、指定虚拟显示输出及离屏帧管道，接收端为安卓管理界面。Windows/Linux 管理界面播放尚未接入。主机上的窗口必须运行在配置指定的桌面；不能把XRDP内低帧率窗口经视频转发后称作解决了XRDP呈现瓶颈。

选择目标后将其切到GPU桌面全屏，采集整块专用桌面以包含软件菜单/弹窗；管理界面显示该桌面。该桌面应专用于远控软件，不放置无关应用或私人内容。会话不处理窗口移动、缩放及多窗口布局；会话中改变桌面分辨率需退出重连。

## 路由与权限

控制：管理界面→本机从机Binder `remote_control`→已有CLDC主机连接→主机。主机按现有活动管理会话授权处理，不建立管理界面直连主机的新网络端口。仅新建GPU桌面时需要本机sudo；云电脑主机、软件、视频编码和输入进程均以普通用户运行。

`/api/management/remote`请求含action=list/start/input/stop，target 为 host 或从机 ID。start 含 window_id（配置应用 ID）；input/stop含session_id。input的events为至多64条事件，type包括move（0..1归一化坐标）、button（1/2/3＋down）、key（X11 keysym名称＋down）、wheel（±10）、text（UTF-8，最多16KiB）、release。空events用于5秒控制保活。窗口ID只能从当前设备列出的窗口选择，不接受任意执行命令。

同一时刻一个控制会话；管理界面被接替后主机停止旧的视频转发。退出、视频断开、控制20秒无保活后清理进程和按键。输入按顺序批量转发；移动事件可合并，按键按下/松开不可丢弃或自动重试。Xlib输入放在独立子进程，避免X11错误杀死主机服务；中文输入使用GPU桌面的短时剪贴板粘贴，不进入LLM。

## 视频通道

主机源监听随机127.0.0.1端口，源连接要求随机token；FFmpeg采集X11画面并调用NVENC H.265编码，CPU参与原始像素采集。不是GPU纹理零拷贝路径。初版30fps/3Mbps上限/宽1280，源长宽比保持。

主机通过CLDC `0x0A01` / `0x0A81`让安卓从机建立视频接收会话，action=receive/receive_stop；从机宣告remote_video_receiver_v1。接收端生成随机token和仅本机端口，同时为这一主机控制连接临时加入精确的loopback端点授权，不修改持久binary_devices。其他控制会话不能使用该授权。

主机通过已有CLDB tunnel从安卓9527建立二进制连接，向临时本机接收器POST视频原始字节。管理界面仅GET本机127.0.0.1的token路径。链路为源→主机→安卓从机CLDB→本机接收器→管理界面；不把视频Base64化、不将帧放进JSON。接收器队列128×1316字节，堵塞两秒或播放断开即终止，不无限积压；转发有5秒drain超时。

## 配置与GPU桌面

host.json新增可选remote_control：

```json
{"remote_control":{"display":":20","ffmpeg":"","xauthority":"","gpu":0,"bitrate":3000000}}
```

空ffmpeg自动查PATH，再查本用户已有串流FFmpeg缓存；必须支持hevc_nvenc。空xauthority使用GPU桌面标准路径`~/.local/share/cloud_pc/gpu-desktop/Xauthority`（存在时），否则沿用主机环境。改变配置后重启主机。ffmpeg、display可用CLOUD_REMOTE_FFMPEG/DISPLAY覆盖默认值，Xauthority可用CLOUD_REMOTE_XAUTHORITY指定。

Linux可选启动脚本`linux_version/启动GPU桌面.sh --app <软件可执行文件> <参数...>`通过独立systemd系统服务启动NVIDIA Xorg :20、虚拟EDID和XFWM4。它临时停止本地GDM以释放显卡显示控制权，因此本地桌面应用会关闭；XRDP服务和配置不改。停止服务：`sudo systemctl stop cloud-pc-gpu-desktop`，随后恢复之前运行的GDM。并非默认启动主机即修改系统图形环境。

源服务日志：主机运行日志中的cloud.remote.*，FFmpeg日志`~/.local/share/cloud_pc/remote_control.log`；GPU桌面日志在`~/.local/share/cloud_pc/gpu-desktop/`。安卓接收错误进入从机共享目录slave_runtime.log；界面请求错误进入management_ui.log。原机未解锁的桌面不应作为专用源，工具不绕过锁屏。

## 验证标准

必须分别验证：授权与会话归属、真实二进制中转、真实解码、鼠标/键盘/中文输入确实生效、退出/断线释放按键、配置与构建兼容。桌面帧率、编码FPS和手机实际显示FPS分别记录；仅构建成功不能宣称真机完成。

## 安卓管理界面 1.0.11 输入

触屏按下/松开模拟鼠标单击，按住移动为拖动；“输入”按钮打开输入法，提交文字粘贴至远端焦点。Xbox 采用键鼠映射而非原生虚拟手柄：左摇杆 WASD，右摇杆鼠标，A/B 左/右键，X=E，Y=空格，LB=Q，RB=E，Start=Enter，Select=Esc。摇杆死区与按键去重，退出释放输入。构建与正式签名通过；手机及手柄实测待验收。

## Windows 通路实验（2026-11-10）

管理界面 1.0.13 可选择在线 Windows 从机。实验源脚本 `shared_components/remote_control/windows_probe.py` 由普通 Python 进程提供主屏采集与键鼠输入，只监听本机 19529；从机 binary_devices 必须显式允许 `127.0.0.1:19529`，主机以 CLDB 中转。Windows FFmpeg 新版须单独配置于启动参数。退出/20秒租约释放输入与编码进程。此实验源采集当前控制台桌面，不是隐藏桌面隔离，也不提供原生虚拟 Xbox。

Windows 终末地隐藏桌面试验尚未完成：直接启动游戏会因官方 SDK 启动授权失败，不能通过绕过启动器解决。当前控制台视频经过真实主从二进制通道及安卓接收器后成功解码，但不代表隐藏桌面和手机实屏验收。

2026-11-10 用户确认 Windows 暂用原桌面显示游戏并串流。此模式允许目标游戏出现在物理主屏，捕获整个主屏，输入会影响当前控制台焦点。隐藏桌面方案暂停，不改游戏或绕过启动授权。手机安装 share/cloud-management-1.0.13.apk 后，在“软件串流远控”选择 Windows 从机，再选择 Endfield 窗口。

Windows 低延迟源已切至 ddagrab（Desktop Duplication），随后仍有 hwdownload 与CPU缩放/格式转换，再由NVENC编码；不是零拷贝。启用编码零重排/输出延迟0及TS即时封装、100k VBV。实测编码约29fps，上限30；手机实屏FPS和端到端延迟尚未测得。

## 独立手柄桥

管理界面1.0.15挂载同级gamepad_bridge的Android采集库，仅在源宣告对应input_extensions时启用。主从核心只传通用输入对象；Windows串流适配器按input_extensions.json把对象转至本机扩展服务，按钮/轴解释在独立Windows接收器中完成。Windows已安装官方ViGEmBus，真实XInput和超时归零验证通过；手机蓝牙实机待验收。依赖与部署见 ../gamepad_bridge/design/ARCHITECTURE.md（仓库外同级工程，需一同提供构建）。

管理界面1.0.16新增分段诊断，维持原播放器缓冲参数。每5秒记录输出帧回调率、缓冲、播放位置、解码器/掉帧、源媒体进度差估计；Windows源以FFmpeg progress给出媒体时钟，主机记录转发drain与用户态队列。进度差为估计，不能当物理端到端时延。

1.0.16手机两次实测：送显30.0/30.1fps、硬解掉帧0、缓冲261/238ms、估计源领先280/328ms。1.0.17将播放器缓冲从150/650/100/150调为80/180/30/60ms，保留同样测量以对照；未更改采集/编码/网络参数，效果待实屏确认。退出后迟到回调不再误报故障。

1.0.18改测直接MediaCodec/Surface视频路径，替换通用播放器时间轴调度；TS拆帧有2MiB边界，真实码流与分段一致验证通过。硬解低延迟模式仅在设备报告支持时启用，解码入队到输出与队列指标保留。Windows TS PES长度优化与旧客户端兼容，Xbox及主从转发协议不变。手机硬件实屏与延迟改善尚待验收。

## 2026-11-10 持续输入与延迟测量

管理界面1.0.19、安卓从机1.0.8及新版主机共同启用。控制仍走既有授权连接和CLDB，安卓本机临时端点承接双向字节流；不新增对外端口。手柄采集50Hz，发送不等待执行回执；Windows扩展连接复用，避免每状态重建本机TCP。Windows使用精确UTC计时与perf_counter测量处理时间。停止串流关闭通道并归零，600ms状态看门狗保留。

remote_input_stats记录往返p50/p95、发送至Windows应用的估计时间、时钟误差上界、客户端排队和Windows处理时间。四时间戳校时的单向估计受网络不对称影响，不包括蓝牙无线传输及采样等待；不得作为物理按键到屏幕的实测延迟。校准可靠后，过期200ms以上（另计时钟误差）的状态跳过，不重放。

本机JVM使用生产安卓中继代码，经主机、Windows CLDB到真实XInput接收器：100包约47.9Hz，往返中位1.7ms，Windows应用中位0.37ms。尚未包含手机蓝牙和Wi-Fi。发送器另以回执延迟150ms测试，100次状态发送约2秒，按钮边沿完整；Python回归25项通过。实际手机结果需安装后操作并读取日志。


## 管理界面1.0.20：Wi-Fi低延迟请求

串流视图挂载时请求Android WIFI_MODE_FULL_LOW_LATENCY，离开视图或停止串流释放；Android 9采用HIGH_PERF。无需更换1.0.8安卓从机。仅申请WAKE_LOCK、ACCESS_WIFI_STATE普通权限；不扫描、不切换频段、不记录SSID/IP。锁held仅表示请求成功，不能声称硬件已生效。低延迟模式要求前台、亮屏、连接AP，依据Android WifiManager官方说明：https://developer.android.com/reference/android/net/wifi/WifiManager#WIFI_MODE_FULL_LOW_LATENCY 。

日志stream_wifi_mode记录申请/释放，stream_wifi_link记录可得的频率、RSSI与链路速率；remote_input_slow_write记录超过20ms的手机本机Socket写入（限每秒一条）。用于继续区分发送阻塞与无线链路，不把高event_to_emit静止计时误判成蓝牙延迟。

更新前热点信道1（2.4GHz），80次100ms间隔ICMP无丢包，RTT min/avg/max=3.688/40.544/158.759ms。低延迟请求能否降低尖峰需手机安装后对照，未更改热点设置。


## 2026-11-10 安卓本机中继诊断

管理界面1.0.21 + 安卓从机1.0.9：输入控制信封trace增加phone_sent_monotonic_ns、relay_received_monotonic_ns、relay_received_wall_ms和phone_to_relay_ms。仅检查通用信封，不解释事件内容/手柄数据。两个进程使用同手机System.nanoTime，测量发送到完整信封到达本机中继的时间；中继另记录Socket写入/flush耗时。不会将flush成功描述为数据已通过无线网卡。

从机slave_runtime.log中的remote_input_relay记录会话ID、seq、接收时刻、本机延迟、写入耗时，不记录按键/文本/令牌。正常每50包记录一次，>=20ms慢写额外记录但限每200ms一条。信封上限65536字节，分段和粘包按换行重组，EOF残帧拒绝。主机、Windows不需更新，已有trace透传和采样日志继续使用。

分析脚本gamepad_bridge/tools/analyze_input_latency.py检测新字段后增加phone_to_local_relay_ms（同机实际测量）与relay_to_host_extra_ms（减去最低值的跨机增量，非绝对单向延迟）。后者仍包含CLDB本机转发、无线网络和主机接收调度，不能仅凭此断言Wi-Fi根因。无新字段的旧端点仍可通信但不提供细分计时。

JVM测试验证分包/多包、事件内容保持、时间戳、超限、残帧和慢输出测量；发送器在回执延迟150ms条件下100次更新约2秒，103个事件含按钮边沿完整。实机细分结果待安装后采集。

## Windows 配置应用列表

在 Windows 串流源脚本旁编辑 `stream_apps.json`。应用列表和启动请求都会读取当前文件，保存后重新打开管理界面的软件列表即可。

```json
{
  "apps": [
    {
      "id": "endfield",
      "title": "终末地（官方启动器）",
      "command": ["G:\\Hypergryph Launcher\\Launcher.exe", "--game=Endfield", "--reason=4"],
      "cwd": "G:\\Hypergryph Launcher",
      "mode": "native_desktop"
    }
  ]
}
```

`id` 是唯一的应用标识，`title` 是管理界面显示名称。`command` 的第一项为可执行文件绝对路径，后面每项为一个独立参数。`cwd` 可省略，默认使用可执行文件所在目录。管理界面只传应用 ID，启动命令由 Windows 本地文件决定。结束串流时应用继续运行。

| mode | 用途 | Windows 状态 |
|---|---|---|
| `native_desktop` | 采集控制台主屏并用 NVENC 编码 | 可用，默认 |
| `gpu_virtual` | 采集独立的 GPU 虚拟桌面 | 已接入指定显示输出 |
| `offscreen` | 从程序的离屏渲染目标获取画面 | 已接入原始帧与输入管道 |

## 三模式后端与主机接入（2026-11-11）

主机和 Windows 串流源共用 `remote_control/app_stream.py`。三种模式均已接入配置应用启动、视频编码、输入与会话清理。Windows 主机使用进程内的本地 HTTP 源，监听随机 loopback 端口。Windows 从机的源服务继续监听 `127.0.0.1:19529`。

主机的 `host.json` 中设置 `remote_control.apps_file` 为应用配置文件路径。相对路径以 `host.json` 所在目录为基准。当前本机配置为 `stream_apps.json`。未设置该字段的旧配置继续使用原有 Linux 窗口列表入口。

应用列表在每次请求时重新读取。管理界面选择应用 ID，源端读取对应启动命令并创建会话。应用配置中的所有命令均采用参数数组，参数不会再被 Shell 拆分。需要 Shell 时，明确将 PowerShell 或 bash 及其参数写入数组。

### 桌面模式

`native_desktop` 在普通桌面启动应用。Windows 默认采用 Desktop Duplication（ddagrab）采集主屏，Linux 采用 X11 采集指定 `display`。编码默认 H.265 NVENC。

`gpu_virtual` 在指定的 GPU 显示输出或 X11 桌面中运行应用。Windows 用 `monitor` 指定显示设备名，例如 `\\.\DISPLAY2`。源端枚举输出，启动应用，依据进程 PID 或 `window_title` 找到窗口，将窗口放置到该输出，并采集其矩形区域。鼠标归一化坐标转换到目标输出的实际坐标，支持位于主屏左侧的负坐标输出。Linux 用 `display`、`xauthority` 选择 X11 桌面，并对该桌面的应用注入输入。

可设置 `setup_command` 和 `teardown_command`，分别执行设备本身提供的显示输出启停命令。显示驱动提供 Windows 虚拟输出，Xorg 提供 Linux 桌面。后端会报告目标输出不存在、桌面连接失败、窗口查找失败等具体错误。启动器拉起其他进程时可以设置 `window_title`。

### 离屏模式

`offscreen` 启动配置的渲染程序，通过匿名管道接收原始视频帧。渲染程序将完整帧连续写入 stdout，编码器从同一管道读取。stdout 专用于视频，程序日志应写 stderr 或文件。默认格式是 BGRA，每帧字节数为 `width × height × 4`，行紧密排列、无额外帧头。支持 RGBA、RGB24、BGR24、NV12 和 YUV420P，必须通过 `pixel_format` 声明实际格式。尺寸和帧率由 JSON 指定。

输入沿应用 stdin 传递，每行一个 UTF-8 JSON 对象，例如 `{"events":[{"type":"move","x":0.2,"y":0.6}]}`。事件格式沿用现有鼠标、键盘、文字和扩展输入格式。后端使用有界输入队列，程序消费过慢会明确报错。返回 `stage=queued` 表示已进入输入队列。结束串流时终止离屏程序，关闭帧管道和输入管道。

`offscreen_example.py` 提供可运行的参考接收端，输出 BGRA 画面，响应触摸移动和鼠标按钮。需要渲染 GPU 画面的应用可将自己的离屏渲染目标读回并写入此协议。当前帧管道是原始像素传输，GPU 渲染结果进入编码器之前包含 CPU 内存搬运。

### 应用配置

示例位于 `examples/stream_apps.linux.json` 和 `examples/stream_apps.windows.json`。`command`、`title`、`id` 为必填字段。

| 字段 | 用途 |
|---|---|
| `mode` | `native_desktop`、`gpu_virtual` 或 `offscreen` |
| `command` | 可执行文件绝对路径及参数数组 |
| `cwd`、`env` | 工作目录与额外环境变量 |
| `monitor` | Windows 目标显示设备名 |
| `display`、`xauthority` | Linux X11 桌面与认证文件 |
| `window_title` | 按标题子串定位启动器创建的目标窗口 |
| `width`、`height`、`fps` | 编码输出尺寸和帧率，离屏模式也用作输入帧格式 |
| `pixel_format` | 离屏原始帧格式，默认 `bgra` |
| `gpu`、`bitrate` | 编码 GPU 序号与码率，默认 0 和 3000000 |
| `encoder` | 默认 `hevc_nvenc`。当前安卓播放器使用 H.265。软件编码可用 `libx265` |
| `setup_command`、`teardown_command` | 可选的显示环境启停命令 |
| `stop_app` | 设为 true 时，退出桌面串流也结束本次启动的程序，默认保留。离屏程序随会话结束 |
