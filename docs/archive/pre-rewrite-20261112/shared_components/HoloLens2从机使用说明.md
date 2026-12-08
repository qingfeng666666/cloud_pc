# HoloLens 2 从机使用说明

更新日期：2026-09-15。本文对应 UWP 从机程序 `SlaveUwp`（当前包版本 **1.0.0.20**，自报 `build=uwp-11-win-vad-aligned`）、端口 `9527`，以及常驻主机端程序 8765 与语音面板 8780 的配套用法。**采集为按需**：未连接主机前不录音、不截屏（见 §4.1）。

PC 从机（`cloud_slave.exe`）的说明见同目录 [`云电脑从机使用说明.md`](./云电脑从机使用说明.md)；本文只讲 HoloLens 2 这台。

## 0. 主机怎么访问从机（先看这一条）

主机**不直连**从机的 9527。主机上常驻运行**云电脑主机端程序** `host_control_service.py`（端口 8765），由它按需与从机建立 CLDC 协议连接；语音面板、DSH 助手工具、脚本一律经它的 `/api/cloud/*` 端点操作从机，每个请求用 `slave_host` / `slave_port` 指定目标从机：

```text
调用方（语音面板 8780 / DSH 助手工具 / 脚本 / curl）
   │  一律 POST http://127.0.0.1:8765/api/cloud/*   （带 slave_host 指定从机）
   ▼
常驻主机端程序 host_control_service.py   端口 8765
   │  CLDC 协议，TCP 9527
   ▼
HoloLens 2 从机 SlaveUwp

反向唯一通道：从机把语音段 POST 到语音面板 8780 /snapshot
（推送，不是主机去轮询从机文件）
```

因此：

- 探测状态、列/读写文件、下发推送配置、播放语音，全部经 8765；
- **不要**写直连 `10.42.0.128:9527` 的脚本（排障除外），否则会绕过主机端程序的统一策略与日志；
- 主机端程序是常驻的：它没起，下面所有接口都会失败。

## 1. 定位与能力边界

HoloLens 2 跑的是 **ARM64 UWP 应用**，受 AppContainer 沙箱限制。它与 PC 从机的差别必须先记住，否则会误判"功能坏了"：

```text
能力                     HoloLens 2 从机                    PC 从机(cloud_slave.exe)
文件 读取/列表/信息       接受绝对路径，能否读取由 UWP 权限决定 可以，按 --root 解析
文件 写/建目录/改名/删除   仅限本应用 LocalState\shared        可以，受 CLOUD_MUTATION_ROOTS 限制
执行命令(exec/kill)       ✗ 不可用（UWP 无法启动其它进程）    可以
UE / DigitalHumanBridge   ✗ 不可用                            可以
从机侧截屏                ✗ 不可用（拿不到全息视野）          可以
第一人称画面              ✓ 由主机经设备门户抓摄像头          不适用
音频播放                  ✓ 用头显扬声器播放主机下发的语音    可以
麦克风采集并推送          ✓ 采集成段推给主机                  可以
应用启动                  ✗ 只能人在头显里点开                可以由主机 start/kill
```

"不可用"的报文一律明确回错误（`UNSUPPORTED_ON_HOLOLENS`），**不会假装成功**。

## 2. 部署到 HoloLens 2

### 2.1 前置条件

- HoloLens 已开启**开发者模式**（设置 → 更新和安全 → 面向开发人员），并生成配对 PIN（同一页面的"配对"按钮）；
- 主机与 HoloLens 在同一网段（本项目：主机 Wi-Fi `10.42.0.1`，HoloLens `10.42.0.128`）；
- Windows 侧有 VS 2022（`G:\Visual Studio\2022`）与 Windows SDK 22621；`WinAppDeployCmd.exe` 必须用 **x64** 版本（x86 会报 `0x8007000B`）。

### 2.2 源码与产物位置（在云电脑上）

```text
源码工程     G:\eu5_project\cloud_pc\uwp_version\SlaveUwp\SlaveUwp\
  SlaveCore.cs          TCP 9527 + CLDC 报文分发
  FileService.cs        系统授权路径的读取、shared 内的写入（LIST_DIR/DOWNLOAD/FILE_STAT/FILE_MUTATE）
  MicCapture.cs         16k 单声道采集 + 能量 VAD 切段（AudioGraph，缓冲是 float32）
  HostPusher.cs         把语音段 POST 到主机的 /snapshot
  AudioPlayer.cs        播放主机下发的 WAV
  MainPage.xaml(.cs)    状态与 50 行日志显示、扩展执行申请
  Package.appxmanifest  包标识与版本号
打包/部署脚本 G:\eu5_project\cloud_pc\uwp_version\deploy7.bat（每次改版本号后新写一份）
产物         ...\SlaveUwp\AppPackages\SlaveUwp_<版本>_ARM64_Test\SlaveUwp_<版本>_ARM64.msix
构建日志     G:\eu5_project\cloud_pc\uwp_version\build_deploy7.log
```

包标识（改动要谨慎，安装身份由它决定）：

```text
Identity Name     791a751b-c4aa-48c2-a310-4563991d8c88
Publisher         CN=cloud_pc_uwp          （必须与签名证书 CN 一致）
PackageFamilyName 791a751b-c4aa-48c2-a310-4563991d8c88_p0denqd87sabg
签名证书          uwp_test.pfx（口令 cloudpc，含代码签名 EKU）
```

### 2.3 重新编译并安装

改完代码后**必须先把 `Package.appxmanifest` 的 `Version` 加一位**（例如 `1.0.0.6` → `1.0.0.7`），否则 `WinAppDeployCmd` 会报 "same identity … contents are different"。然后写一份部署脚本（照抄 `deploy7.bat`，只改版本号与日志名）：

```bat
@echo off
set MSB=G:\Visual Studio\2022\MSBuild\Current\Bin\MSBuild.exe
set WADC=C:\Program Files (x86)\Windows Kits\10\bin\10.0.22621.0\x64\WinAppDeployCmd.exe
set PROJ=G:\eu5_project\cloud_pc\uwp_version\SlaveUwp\SlaveUwp
set OUT=G:\eu5_project\cloud_pc\uwp_version\build_deploy8.log
set PKG=%PROJ%\AppPackages\SlaveUwp_1.0.0.7_ARM64_Test
cd /d %PROJ%
echo === build === > %OUT%
"%MSB%" -restore SlaveUwp.csproj /p:Configuration=Release /p:Platform=ARM64 /p:VisualStudioVersion=17.0 /t:Build /v:minimal /nologo >> %OUT% 2>&1
echo build_exit=%errorlevel% >> %OUT%
set MSIX=
for /f "delims=" %%i in ('dir /b /s "%PKG%\*.msix" 2^>nul') do if not defined MSIX set MSIX=%%i
echo msix=%MSIX% >> %OUT%
echo === deploy === >> %OUT%
"%WADC%" install -file "%MSIX%" -ip 10.42.0.128 -pin 10Y5KC >> %OUT% 2>&1
echo deploy_exit=%errorlevel% >> %OUT%
echo === done === >> %OUT%
```

在云电脑上运行它（长任务建议后台跑再轮询日志）：

```bat
start "" /b G:\eu5_project\cloud_pc\uwp_version\deploy8.bat
type G:\eu5_project\cloud_pc\uwp_version\build_deploy8.log
```

成功标志：`build_exit=0`、`msix=...msix`、`deploy_exit=0`、`Done.`

若同时更新 SlaveUwp 与独立 AR 应用，安装顺序必须是 **先 SlaveUwp、后 AR**。真机验证表明，
后装新版 SlaveUwp 会让两个包的 `windows.loopbackAccessRules` 暂时失效，即使两个进程均为
Running，AR 转发仍会报 `AR_TIMEOUT:loopback_connect`；最后重装/升级 AR 可重新注册规则。

### 2.4 在头显里启动程序

**安装完不会自动启动，也没有办法远程启动**（HoloLens 设备门户没有启动应用的 API，`POST /api/taskmanager/app` 各种 appid 形式都返回 500）。必须戴上头显：开始菜单 → 所有应用 → `SlaveUwp`。

界面应显示（看到这两行说明是新版本）：

```text
云电脑从机
TCP 9527 监听 · ...
监听中 · TCP 9527 · 等待主机连接
共享目录(文件服务根): U:\Users\...\LocalState\shared
```

头显里切到别的应用时程序可能被系统挂起；程序已申请扩展执行（`ExtendedExecutionSession`）降低概率，但**设备休眠/息屏会断 Wi-Fi，从机随即离线**，这是最常见的"连不上"原因。

## 3. 经常驻主机端程序连接与验证

### 3.1 常驻主机端程序

主机对从机的访问全部由**常驻主机端程序**完成；语音面板、DSH 助手工具、脚本都是它的调用方：

```text
8765  常驻主机端程序 host_control_service.py（云电脑主机控制，统一从机入口）
      源码 /mnt/old-linux/digital_human/src/services/host_control_service.py
      端点 /api/cloud/*（status、files/*、tasks/*、screen/capture、audio/play、
            runtime/snapshot-config、ue/*、bridge/*、performance/*）
8780  语音面板 voice_bridge（语音 → ASR → DSH 会话；也从机快照推送的接收端）
9202  ASR 服务（Silero VAD → WavLM Base+ SV 共享声纹库 → FunASR）
3080  DSH 会话服务（语音文本最终进这里的会话）
```

一键启动（桌面「启动个人助手主机端」或）：

```bash
bash /home/qf/assistant/start_host_all.sh
```

确认常驻程序在跑：

```bash
curl -s http://127.0.0.1:8765/health
# {"ok": true, "service": "cloud-host-control"}
ps -ef | grep "[h]ost_control_service"      # 应有 --port 8765 的 python 进程
tail -n 20 /home/qf/assistant/logs/host_control_service.py.out
```

HoloLens 视野抓帧需要设备门户凭证，脚本已带默认值，也可用环境变量覆盖：

```bash
HOLOLENS_PORTAL_USER=... HOLOLENS_PORTAL_PASSWORD=... bash /home/qf/assistant/start_host_all.sh
```

### 3.2 探测从机（经主机端程序，不直连 9527）

```bash
curl "http://127.0.0.1:8765/api/cloud/status?slave_host=10.42.0.128&slave_port=9527"
# 在线: {"connected": true, "host": "10.42.0.128", "port": 9527, "latency_ms": 156.2, "last_operation": ""}
# 离线: {"connected": false, "host": "10.42.0.128", "port": 9527, "error": "", "last_operation": ""}
#       注意 error 为空字符串就是"超时"——通常是从机休眠/息屏断网，或头显里没点开 SlaveUwp
```

从机在跑哪一版、当前有没有在采集，也经主机端程序读：握手回复里的 `slave.lifecycle`（无需直连 9527）：

```text
build=uwp-11-win-vad-aligned;ext_exec=allowed:Unspecified;capture=off;mic=off;frame_age_ms=-1;resumes=0;suspends=0
                                              ^^^^^^^^^^^^^^^^^^^^^^^
                                              capture/mic = 当前是否在录音（未连接=off）
                                              frame_age_ms = 距最后有效 AudioGraph 帧的毫秒数（未启动=-1）
```

推送配置报文的回复里另带 `build` / `mic` / `capturing` / `ext_exec` 字段。

```bash
curl -s -X POST http://127.0.0.1:8765/api/cloud/runtime/snapshot-config \
  -H 'Content-Type: application/json' \
  -d '{"slave_host":"10.42.0.128","slave_port":9527,"enabled":false}'
# {"ok": true, "enabled": false, "mic": "off", "build": "uwp-6"}
```

⚠️ 这条会把从机推送**关掉**，只在排障时用；测完必须在面板重新点一次「连接活动从机」恢复。正常使用中不要发这条。

### 3.3 在面板里选为活动从机

打开 <http://127.0.0.1:8780> → 活动从机选 **HoloLens 2 从机 (10.42.0.128)** → 点「▶ 连接活动从机」。面板会经常驻主机端程序下发快照推送配置（报文 `0x0302`），从机回复：

```text
{"ok": true, "enabled": true, "mic": "ok", "build": "uwp-6"}
```

`mic` 为 `ok` 才表示头显麦克风真的起来了（`failed` = 权限被拒或设备占用，`off` = 推送被关闭）；`build` 用来自查头显里究竟是哪一版在跑。

推送配置只存在从机内存里：**从机重启、或主机重装/重启 8780 之后，都要重新点一次「连接活动从机」**。连接失败时面板会显示原因（例如 `连接活动从机失败: 8765 runtime/snapshot-config HTTP 400: {"error": ""}`，说明主机端程序连不上从机，先从 §3.2 查在线状态）。

## 4. 语音链路

### 4.1 从机侧采集（按需：主机连接后才开）

**默认不采集**：程序启动后麦克风是关的（头显上也不会一直占着麦克风），头显画面更不会自动外传。
只有主机在 Voice Bridge 面板点了「连接活动从机」（下发 `0x0302 enabled=true`）才会：

```text
① 打开麦克风（AudioGraph 16kHz 单声道）并开始按 VAD 切段推送
② 主机侧同时开始按 5s 一帧抓头显第一人称画面（设备门户实时流，见 §5）
点「停止接收」或切换到别的从机（enabled=false）→ 立即关麦克风、停止推送；主机也停止抓帧
```

界面日志能看到这三行（用于确认状态）：

```text
采集待命：未连接主机前不录音、不截屏（连接后才开麦克风）
采集已开启：麦克风=ok（头显画面由主机侧按需抓取）
采集已关闭：麦克风已停止
```

采集参数（2026-09-14 按头显远场麦实测调整）：

```text
采样       16kHz 单声道；AudioGraph 的帧缓冲实际是 float32，须按 float 读后转 int16
           （图格式是 48000Hz/2ch/32bit，帧缓冲每 10ms 给 160 个 float 采样）
起音阈值   rms ≥ 0.006（≈ -44 dBFS）   ← 原来 0.015 时头显正常说话根本触发不了
维持阈值   rms ≥ 0.003
起音确认   150ms（原 220ms）
收尾       静音 800ms 结束一段；单段上限 8000ms；最短有效语音 200ms（原 300ms）
界面日志   每 2 秒一行"电平 rms=0.00xx 峰值=0.0xx"（说话时标"说话中"），
           触发后另打"检测到语音…"与"语音段 xxx ms 峰值=… → 推送"
```

头显实测电平（用于判断拾音够不够）：

```text
环境底噪   rms ≈ 0.001（-60 dBFS）
正常说话   rms ≈ 0.019（-34 dBFS）、峰值 0.17      ← 比 PC 从机低约 20dB
```

真机验证（2026-09-14）：

```text
采集开关（HoloLens 从机 1.0.0.16）
  未连接   lifecycle=...;capture=off;mic=off       桥 first_person=False
  点连接   lifecycle=...;capture=on;mic=on         桥 running=True first_person=True
  点停止   lifecycle=...;capture=off;mic=off       桥 running=False first_person=False

语音全链路（HoloLens 从机 1.0.0.17，读我的提示词 9.25s）
  桥日志：audio push:10.42.0.128 时长=9.25s | VAD ✓0.65/5.98s | 声纹 ✓0.496
          | ASR=220ms 投递=16ms 合计=236ms
          | text='做一步验证请你说一句完整的话四至六秒正常语音说完请告诉我' dshed=True
  → 文本作为一条输入消息进入当前 DSH 会话（闭环成立）

排查口径（本轮踩过的两个坑）
  1) 1.0.0.17 在起音确认达到 150ms 后执行 `_segment.Clear()`，会丢弃确认窗口且不写入当前帧；
     对“你好”一类短句影响尤其明显。1.0.0.18 改为持续保存 250ms rolling pre-roll，确认后把它
     整体放入语音段，开始/停止采集时同时清理缓存。界面启动日志会显示 `pre-roll 250ms`。
     该修复不改变主机 VAD 或声纹阈值；部署后仍须用短句复验，再决定是否补录头显麦声纹。
  2) 判断"音频到底好不好"要以【同一条音频 + 同一个服务】对拍：
     把 latest_speech.wav 的 PCM 直接 POST 给 9202/recognize，
     若它判通过而桥判不通过，问题在桥侧（本轮就是桥的会话 id 解析错了）。
```

### 4.2 推送契约（唯一的反向通道）

主机端程序负责"主机 → 从机"的访问；"从机 → 主机"只有这一条推送通道，目标是**语音面板**（8780），不是主机端程序。推送配置由主机端程序下发（`0x0302` 报文里的 endpoint/token）：

从机把每段语音 POST 到 `http://<主机>:8780/snapshot`：

```json
{"token": "<连接时下发的临时令牌>", "kind": "audio", "content_type": "audio/wav",
 "slave_name": "HoloLens 2 从机", "data_base64": "<WAV 的 base64>"}
```

主机校验令牌；令牌不对返回 403，头显日志会显示"推送被拒: HTTP 403"。

endpoint 里的主机 IP 由主机端程序按从机所在网段自动选择（HoloLens 在 Wi-Fi 直连网段时是 `10.42.0.1:8780`，PC 从机是 `192.168.4.10:8780`），不需要手工填。

### 4.3 主机侧处理

```text
落盘 → runtime_snapshots/latest_speech.wav
门控 → Silero VAD（阈值 0.35、语音占比 ≥0.10、≥0.15s）→ WavLM Base+ SV 共享声纹库 → FunASR
通过 → POST /api/session.prompt 投递 DSH 会话；每阶段耗时写入 /home/qf/assistant/logs/voice_bridge.log
```

日志一行示例：

```text
audio push:10.42.0.128 时长=7.80s | VAD ✓0.96/6.72s | 声纹 ✓0.83 | ASR=210ms 投递=45ms 合计=255ms | text='你好' dshed=True
```

**排障口径**：`VAD ✗ 语音占比 0.00` 且音频是白噪声特征（过零率 ≈0.5、频谱平坦度 >0.4）→ 从机侧格式问题；`VAD` 通过但 `声纹 ✗` → 说话人不是登记用户或音频太短；`text=''` 但 `VAD ✓` → 环境声/太短，属正常拒绝。

## 5. 第一人称画面（摄像头）

HoloLens 的 UWP 应用拿不到全息视野，画面由**主机经设备门户**抓它的摄像头（混合现实实时流 `https://10.42.0.128/api/holographic/stream/live_med.mp4`）。

### 5.1 一次性设置设备门户凭证

在能连到 10.42.0.128 的机器上（主机即可）：

```text
1. 浏览器打开 https://10.42.0.128 ，忽略自签证书警告
2. Setup access 页点「Request pin」，头显里会显示一个 PIN
3. 填 PIN + 用户名 + 密码（≥7 位，随便设，不用微软账号）→ Pair
4. 以后想改，访问 https://10.42.0.128/devicepair.htm 重走一遍
```

凭证通过环境变量交给主机服务：`HOLOLENS_PORTAL_USER` / `HOLOLENS_PORTAL_PASSWORD`（`start_host_all.sh` 里已有默认值，可覆盖）。凭证不写进代码。

### 5.2 三种抓帧入口

```text
语音桥自动抓帧   HoloLens 作为活动从机时自动启动，每 5s 一帧
                写入 /home/qf/assistant/runtime_snapshots/latest_screen.jpg
                状态见 GET /status 的 first_person / first_person_frames / first_person_error
8765 截图接口    POST /api/cloud/screen/capture {"slave_host":"10.42.0.128","width":854,"height":480}
                从机不支持截屏时自动走设备门户兜底，返回 {"ok":true,"source":"hololens-device-portal-mrc","image_base64":...}
                任何程序/脚本要画面都走这个接口，不要自己去连设备门户
手动抓一帧       /mnt/old-linux/digital_human/env/bin/python /home/qf/assistant/hololens_view.py --seconds 5
每 5s 循环       ... hololens_view.py --loop 5      （上面两条只作排障用，常规请走 8765 接口）
```

面板看画面：<http://127.0.0.1:8780/latest-screen>（返回最新一帧 JPEG）。

抓帧实现要点：实时流是分片 MP4，**尾部残缺的 `moof` 必须先裁掉**，否则 ffmpeg 直接报 `corrupted TRUN / error reading header`；解帧用 `imageio_ffmpeg` 自带的 ffmpeg，系统不需要装 ffmpeg。

### 5.3 设备门户上实测可用/不可用的接口

```text
可用   GET /api/os/info                             设备信息与系统版本
可用   GET /api/app/packagemanager/packages          已安装应用列表
可用   GET /api/resourcemanager/processes            进程列表
可用   GET /api/holographic/stream/live_med.mp4      混合现实实时流（画面来源）
可用   GET /api/holographic/mrc/status               录制状态
不可用 POST /api/taskmanager/app                     启动应用（500 参数错误）
不可用 GET  /api/holographic/screencapture           404
不可用 GET  /api/holographic/mrc/photo               404
```

注：对设备门户做 POST/PUT/DELETE 需要带 CSRF 头（先 GET 一次，取 `CSRF-Token` cookie 的值放进 `X-CSRF-Token`）。

## 6. 文件服务用法

相对路径的根固定为应用自己的目录：

```text
U:\Users\<用户>\AppData\Local\Packages\791a751b-c4aa-48c2-a310-4563991d8c88_p0denqd87sabg\LocalState\shared
```

- 1.0.0.25 起，相对路径按该根解析；读取、列目录、查询信息可传绝对路径，并向 Windows.Storage 请求访问。包声明了 `broadFileSystemAccess`，但用户仍可能需要在 HoloLens 的“设置 → 隐私 → 文件系统”允许访问；不同应用的私有 `LocalState` 不保证可读，不能把这个能力理解成“读取所有文件”。
- `FILE_MUTATE` 的写入、创建、重命名、删除仍只允许在本应用的 `shared` 目录，绝对路径越界会拒绝。
- ALXR 手关节 CSV 由 ALXR 主动经本机回环上传到从机 `shared/ar_hand_joints/`；ALXR 1.82.1.36 在窗口中显示上传失败的阶段，日志带 Winsock 错误码。更新从机后应再次升级 ALXR，以重新注册双向回环规则。
- 支持的报文：`LIST_DIR`、`DOWNLOAD`（64KiB 分块）、`FILE_STAT`、`FILE_MUTATE`（`write_chunk` / `mkdir` / `rename` / `delete`）；
- `write_chunk` 单块 ≤1 MiB，末块带 `sha256` 时从机校验后才落盘。

经**常驻主机端程序**（8765）的示例，任何调用方都用这套端点，不要直连 9527（`data_base64` 为下载返回字段）：

```bash
# 列目录
curl -s -X POST http://127.0.0.1:8765/api/cloud/files/list \
  -H 'Content-Type: application/json' \
  -d '{"slave_host":"10.42.0.128","path":"."}'

# 写文件（单块，带 sha256）
python3 - <<'PY'
import base64, hashlib, requests
data = "从机沙箱里的测试文件\n".encode()
r = requests.post("http://127.0.0.1:8765/api/cloud/files/mutate", json={
    "slave_host": "10.42.0.128", "operation": "write_chunk", "path": "demo/a.txt",
    "chunk": 0, "total": 1, "sha256": hashlib.sha256(data).hexdigest(),
    "data": base64.b64encode(data).decode()}, timeout=30)
print(r.json())
PY

# 下载回读（返回 data_base64）
curl -s -X POST http://127.0.0.1:8765/api/cloud/files/download \
  -H 'Content-Type: application/json' \
  -d '{"slave_host":"10.42.0.128","path":"demo/a.txt"}'

# 删除
curl -s -X POST http://127.0.0.1:8765/api/cloud/files/mutate \
  -H 'Content-Type: application/json' \
  -d '{"slave_host":"10.42.0.128","operation":"delete","path":"demo"}'
```

## 7. 排障清单

```text
现象                          优先检查
主机端程序没起                 curl http://127.0.0.1:8765/health；没起就 bash /home/qf/assistant/start_host_all.sh
                              它没起时所有 /api/cloud/* 都失败，面板连接也会失败
主机端程序报 connected:false    头显是否休眠/息屏（会断 Wi-Fi）；SlaveUwp 是否在运行（点开过没有）
                              error 为空字符串 = 超时；可 curl 443 端口确认网络（通=网络好、是程序没开）
主机端程序返回 {"error": ""}    同上（空串即超时），先看 §3.2 的在线状态
装完还是旧行为                头显里有没有重新点开应用；§3.2 读到的 build 是否变成新版本号
推送不生效(enabled=false)     面板是否重新点了「连接活动从机」；从机重启后配置会丢
头显日志 "推送被拒: HTTP 403"  主机令牌已更换（主机重启过 8780），重新连接一次
头显日志 "推送失败: ..."       主机 8780 没起，或主机 IP 变了（从机推的是 10.42.0.1:8780）
主机判"无人声"                 看头显每段的 rms/峰值；太小说明拾音不足，需调阈值或靠近说话
画面抓不到                     HOLOLENS_PORTAL_* 凭证是否设置；头显是否开着混合现实捕获
                              抓帧失败原因见 /status 的 first_person_error
安装报 same identity           manifest 版本号没加；每次打包都要加
安装报 0x800B0100              包没签名或证书缺代码签名 EKU；Publisher 与证书 CN 要一致
WinAppDeployCmd 报 0x8007000B  用了 x86 版本，换 x64
```

主机侧日志位置：

```text
/home/qf/assistant/logs/host_control_service.py.out   常驻主机端程序输出（主机 ↔ 从机）
/home/qf/assistant/logs/voice_bridge.log              语音每段耗时与门控结果
/home/qf/assistant/runtime_snapshots/latest_speech.wav   最近一段从机语音
/home/qf/assistant/runtime_snapshots/latest_screen.jpg   最近一帧第一人称画面
头显界面本身显示最近 50 行日志（截屏放大也能读）
```

## 8. 维护要点

1. **改代码 → 提 manifest 版本号 → 重新打包安装 → 头显里点开应用**，四步缺一不可；
2. 源码的唯一事实来源是云电脑 `G:\eu5_project\cloud_pc\uwp_version\SlaveUwp\SlaveUwp\`；本目录（`shared_components`）只放 PC 从机与公共协议 `common/protocol.py`，HoloLens 侧的协议实现是 C# 版，**报文字段必须与 `protocol.py` 对齐**（帧头 `CLDC` + u16 版本 + u16 类型 + u32 大端长度 + UTF-8 JSON）；
3. **新增能力一律加在常驻主机端程序（8765 `/api/cloud/*`）里**，调用方只认这套端点；不要为了省事让某个客户端直连从机 9527，否则从机访问会分叉出多条路径，策略与日志都对不上；
4. 不支持的能力继续返回明确错误，不要为了"看起来能用"而假装成功；
5. 每次改动同步记录到数字人主仓 `digital_human/CHANGELOG.md` 与 `PROJECT_STATUS.md`。
