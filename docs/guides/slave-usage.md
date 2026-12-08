# 启动与从机使用

## Windows

发布包分别运行 `CloudHost.exe`、`CloudSlave.exe`、`CloudManagement.exe`，只启动本机需要的模块。对应配置放在 EXE 同目录。先填写从机允许来源和主机设备列表，再运行程序。无需为普通启动一律使用管理员权限；防火墙、设备采集及特定命令权限另行检查。

## Linux

发布包使用对应模块启动脚本。源码目录名为 `cloud_pc`，在其父目录分别执行所需入口，各占一个终端：

```bash
python3 -m cloud_pc.host_program.main --headless
python3 -m cloud_pc.shared_components.slave.main
python3 -m cloud_pc.management_ui.main
```

桌面界面需要图形会话和对应依赖，无窗口主机不需要启动桌面。依赖清单见[仓库 README](../../README.md)。不要重复启动占用同一端口的实例。

## Android

安装从机 APK 和管理界面 APK。需 VPN 时填写配置后点击启动 WireGuard，再启动从机；无需 VPN 可只启动从机。允许后台运行，并按系统提示授予采集和通知权限；手机省电策略仍可能暂停网络或采集。管理界面通过本机从机连接主机，不直接访问远端本地 HTTP 接口。

## 操作与安全

从机提供文件、执行、采集和通用转发能力，实际功能以能力报告为准。Android 没有任意 Shell 执行功能。来源允许列表不是密码学身份认证，仅用于可信局域网或受保护的 VPN。根目录与 exec 权限的区别见[配置参考](../reference/configuration.md)。

## 日志位置

| 哪台机器、哪个程序 | 日志 |
|---|---|
| 主机机器的主机程序 | 程序配置目录的 host.log，以及启动终端输出 |
| Windows/Linux 从机机器的从机程序 | 共享根目录下 slave.log |
| Android 手机的从机程序 | 共享目录下 slave_runtime.log；界面复制最新 100 条 |
| Android 手机的管理界面 | 自身文件目录的 share；诊断导出至本机从机共享目录 management_ui.log |

主机和安卓从机采用当天日志策略；管理界面自身使用大小轮转，不能假定旧日志始终可导出。出现问题保留发生时间、操作、网络切换及两端日志，不在日志中传播密钥。管理界面的操作记录由主机维护，不需要逐台查询从机。
