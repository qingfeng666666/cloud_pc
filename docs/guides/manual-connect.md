# 手动连接从机

普通设备有限次重连结束后，可在管理界面从机列表单击设备，让主机重新发起连接；双击进入截图。活动管理界面所在设备有专门的持续回连策略。

也可在主机本机使用 HTTP 操作接口，先取得当前设备 ID，再提交连接：

```bash
curl http://127.0.0.1:19527/api/slaves
curl -X POST http://127.0.0.1:19527/api/DEVICE_ID/connect -H 'Content-Type: application/json' -d '{}'
```

将 DEVICE_ID 替换为列表真实 ID，不填展示名称。提交成功不等于已连接，随后查看状态或列表结果。新增目标先修改主机设备配置或使用管理界面的新增功能。完整接口见[接口参考](../reference/interfaces.md)。
