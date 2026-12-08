# 设计索引

各文档描述目标设计。实现情况见[记录](../records/gaps/20261112-design-implementation.md)。维护角色为对应模块开发者，目标变更由项目用户裁决。

| 文档 | 目的 | 状态 | 维护角色 |
|---|---|---|---|
| [总体设计](overall.md) | 确认系统目标、职责与约束 | Review | 项目负责人 |
| [主机](host-program.md) | 连接、立即接替、路由与信息汇总 | Review | 主机开发者 |
| [从机](slave-program.md) | 执行通用操作及平台能力边界 | Review | 从机开发者 |
| [管理界面](management-ui.md) | 设备、LLM、串流与个人助手交互 | Review | 管理界面开发者 |
| [可靠性](generic-slave-reliability.md) | 请求关联、任务与权限语义 | Review | 主机及从机开发者 |
| [二进制传输](binary-transfer.md) | 文件提交、数据隧道与中转 | Review | 传输开发者 |
| [热点直连](hotspot-peer.md) | 主机授权的从机间数据通道 | Review | 传输开发者 |
| [软件串流](remote-control.md) | 配置应用、三类源、编码及输入 | Review | 串流开发者 |
| [LLM 接口](llm-api.md) | 对接用户已有 LLM 服务 | Review | LLM 适配开发者 |

总体设计按 v0.3.2 修订稿采用系统级 L1–L4；LLM 接口与管理界面采用模块级 M-L1–M-L3；其余分项暂保留上一轮结构。各文档均覆盖适用的边界、契约、失败恢复、状态和验收，不以章节数量代替内容检查。
