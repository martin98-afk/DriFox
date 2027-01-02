# 独立会话网关 v1

[JSON Schema](session-v1.schema.json) 使用 Draft 2020-12。根节点校验客户端请求。按请求选择同一文件的 `#/$defs/Status`、`Snapshot`、`ChatPage`、`Protocol`、`Options`、`Sessions`、`Excerpt` 或 `EventBatch` 校验成功响应的 `result`。快照和事件允许后端追加公开字段。重同步时 SDK 额外产生 `SnapshotEvent`，不会将它写回服务端。

契约描述正常客户端输入。会话归属、可选能力、模型选择、版本、附件总字节和实际内容仍由网关及后端校验。详见[独立前端接入](../../docs/plugins/frontend.md)。

TypeScript 客户端按 NodeNext 模式直接导入 [client.mjs](client.mjs)，相邻的 [client.d.mts](client.d.mts) 提供 HTTP 客户端、具名会话操作和 DTO 类型。用 `"snapshot" in event` 区分 SDK 快照和服务端增量。可扩展响应只声明客户端使用的字段，类型声明不会在运行时过滤数据。

在仓库根执行 `python -m pytest tests/plugins/test_gateway_dto.py tests/plugins/test_session_protocol_process.py`。安装 Node 和 TypeScript 5.9.3 并把 node、tsc 加入 PATH 可运行全部 SDK 检查。测试同时检查真实 JS 请求、严格类型、握手枚举和本地 Worker 返回的公开数据。

Node 主进程还可导入 `stdio.mjs` 的 `connectProcess`。安装匹配的 Node 类型声明后，用 `tsc --strict --noEmit --module NodeNext --target ES2022 tests/fixtures/gateway_stdio.mts` 编译管道接入示例。客户端拥有子进程生命周期，标准输入输出均需使用管道。
