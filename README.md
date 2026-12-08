# Cloud PC 云电脑

Cloud PC 用于联通自己的多台设备，让运行在一台机器上的 LLM 通过统一接口操控其他设备，完成文件访问、命令执行和消息转发。同时提供远程 LLM 对话界面，方便继续对话、查看回复和任务执行状态。

程序分为主机、从机和独立管理界面。主机主动建立连接，普通请求可双向发送；管理界面经本机主机或从机取得信息。支持 Windows、Linux、Android，具体能力按平台报告；用户提前配置主机上的 Codex、DSH 或 OpenCode，按需启动或复用。

## 快速开始

- Windows：运行所需的 CloudHost.exe、CloudSlave.exe、CloudManagement.exe。
- Linux：使用发布脚本；源码在仓库父目录执行以下所需入口，各用独立终端。
- Android：安装从机与管理界面两个 APK；需要 VPN 时独立启动 WireGuard，再启动从机。

```bash
python3 -m cloud_pc.host_program.main --headless
python3 -m cloud_pc.shared_components.slave.main
python3 -m cloud_pc.management_ui.main
```

首次运行生成 host.json、slave.json 或 management.json。Windows 配置在对应 EXE 同目录，Linux 发布脚本指定自身目录，源码默认在仓库根目录。设置主机目标列表与从机允许来源后，在管理界面激活连接。详见[启动指南](docs/guides/slave-usage.md)、[配置参考](docs/reference/configuration.md)和[连接指南](docs/guides/connect-host.md)。

## 文档

[完整文档入口](docs/README.md) · [设计](docs/design/README.md) · [接口](docs/reference/interfaces.md) · [使用指南](docs/guides/README.md) · [实现差距](docs/records/gaps/20261112-design-implementation.md)

设计状态为 Review。源码具备三种串流源模式和主机授权的热点数据直传路径，不能据此推断历史安装包均已覆盖。源码、真实设备与安装包验收分别记录。产品发布版本与 CLDC 协议版本、第三方版本独立。

## 网络与安全

程序面向可信局域网。跨网络使用时可通过 WireGuard 等方式形成可达网络。来源 IP 允许策略不是密码学认证；Android 区分主机和中转来源。仅本机开放的管理接口不得映射到公网。端口与信任边界集中见[接口参考](docs/reference/interfaces.md)。

## 依赖

以下针对源码运行；使用已打包的 EXE/APK 时无需另外安装 Python 依赖。

| 模块 | Python/系统依赖 | 安装清单 |
| --- | --- | --- |
| 无窗口主机，`headless=true` | Python 标准库；所选 LLM 命令行/API 服务由用户单独安装配置 | `requirements-host.txt` |
| 主机自带桌面窗口，`headless=false` | PySide6，Windows/Linux 图形会话 | `requirements-host-gui.txt` |
| Windows/Linux 从机 | NumPy、SciPy、sounddevice；音频需 PortAudio 和可用输入/输出设备 | `requirements-slave.txt` |
| Windows 独立管理界面 | tkinter/Tk、Pillow | `requirements-ui-windows.txt` |
| Linux 独立管理界面 | GTK3、PyGObject、GdkPixbuf，由系统包管理器安装 | 见下方示例 |
| Windows EXE 打包 | PyInstaller 及待打包模块的运行依赖 | `requirements-build.txt` |
| 安卓工程构建 | Java 17、Android SDK 36、Gradle 依赖 | 各安卓工程的 Gradle 配置 |

在仓库根目录按需安装，例如：

```bash
python3 -m pip install -r requirements-slave.txt
python3 -m pip install -r requirements-host-gui.txt
```

`requirements.txt` 和兼容入口 `shared_components/requirements.txt` 汇总桌面开发依赖，包含 PySide6、Pillow、NumPy、SciPy、sounddevice、PyInstaller；只运行无窗口主机时无需安装全部依赖。

Ubuntu/Debian 的 Linux 管理界面与音频系统依赖示例：

```bash
sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-gdkpixbuf-2.0 libportaudio2
```

GTK 系统绑定需对启动程序使用的 Python 可见，独立虚拟环境未必能导入系统安装的 `gi`。Windows 安装 Python 时需包含 Tcl/Tk。当前从机截图后端依赖 Windows PowerShell、System.Drawing 和交互桌面，未提供 Linux 原生截图实现。


## 源码布局

| 目录 | 内容 |
|---|---|
| host_program/ | 主机入口、会话、路由、LLM 接入 |
| desktop_version/host/ | 主机网络与可选桌面窗口 |
| shared_components/slave/ | Windows/Linux 从机 |
| shared_components/common/ | 协议、配置和通用能力 |
| shared_components/remote_control/ | 串流源后端 |
| android_slave/ | Android 从机及 WireGuard 接入 |
| management_ui/、management_android/ | 桌面和 Android 管理界面 |
| docs/ | 现行设计、参考、指南及记录 |

Git 仓库不包含构建产物，安装包单独通过 Releases 发布。

## 开发与发布

源码与安装包分开管理：Git 仓库保存源码、构建脚本、文档和示例配置，EXE/APK/ZIP 通过 Releases 发布。

个人配置、私钥、访问令牌、日志及构建缓存不应提交。项目提供了 `.gitignore`，但提交前仍应检查暂存内容；密钥一旦进入提交历史，需要更换密钥并处理历史。

发布安装包应从已审查的源码构建，并使用自己的发布签名。

### 许可证

本项目自有代码与文档采用 [MIT 许可证](LICENSE)，版权署名为 `Cloud PC contributors`。

第三方组件与版本见 [第三方声明](THIRD_PARTY_NOTICES.md)，安卓安装包发布前执行 [第三方发布检查](docs/THIRD_PARTY_RELEASE.md)。

第三方代码与依赖不因本项目采用 MIT 而改变许可证，仍遵循各自的版权声明和许可条款。安卓 WireGuard 客户端/库的 Apache-2.0 声明不代表其所有原生依赖均采用 Apache-2.0。发布 APK 等安装包前，需按实际包含的组件核对许可证、通知及适用的对应源码提供义务；仓库根目录的 MIT 许可证不能替代这些要求。

### 构建限制

`host_program/package_llm_release.py` 是特定部署环境下的辅助工具，其中包含固定路径、日期和外部模块依赖，不是通用的独立构建入口。使用前需适配自己的环境。

### 测试

在仓库父目录执行：

```bash
python3 -m unittest discover -s cloud_pc/management_ui/tests -v
python3 -m unittest discover -s cloud_pc/desktop_version/tests -v
```
