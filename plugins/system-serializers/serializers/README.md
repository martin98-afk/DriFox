# serializers（消息序列化器）

运行时组件之一（万物即插件 Phase B）。把 `app/core/message_content.py` 的协议特判
序列化逻辑收敛为可插拔组件：**adapter（决策层）决定「协议开关」，serializer（执行层）
决定「消息形态」**。

## 目录约定

- 插件目录下放 `serializers/*.py`，每文件暴露 `register(registry)`（与
  tools/providers 对称），注册项带 `id` 属性 + 两个序列化方法。
- user 根可覆盖 system 根同名实现（`user > system`），热重载 watcher 自动生效。

## 契约

`app/plugins/contracts/message_serializer.py`：

- `MessageSerializer`（Protocol）：`id: str` + `serialize_messages(messages, ctx) -> List[Dict]`
  （等价旧 `messages_to_api`）+ `serialize_responses(messages, ctx) -> tuple`
  （等价旧 `messages_to_responses_input`，返回 `(input_items, instructions)`）。
- `SerializeContext`：`supports_vision`（模型能力，worker 注入）+ `flags`
  （`ProtocolFlags`，由 ModelAdapter 解析）。

## 默认实现

`plugins/system-serializers/serializers/openai.py`（id=`"openai"`）：逻辑与旧实现逐点等价，
辅助函数复用 `app.core.message_content`（`normalize_message` /
`_extract_content_for_api` / `_build_api_tool_call` / `_prune_tool_content_for_api` /
`_extract_responses_content`）。

### 本地图片附件

视觉请求会按 Codex 桌面端的顺序保留用户正文，再用独立文本块 `<image name=[Image #1] path="/绝对路径/截图.png">` 和 `</image>` 包住对应的图片块。编号在每条消息内从 1 开始。Chat 和 Responses 共用这一步，历史消息重新发送时也适用。Anthropic Messages 沿用 Chat 序列化结果，将图片转换为原生 `image` 块，保留图片前后的路径标签。

路径取自用户主动添加的 `_image_attachments`，粘贴截图使用本地保存路径。模型服务商会收到这些路径。标签仅在序列化时添加，不写回聊天正文。视频采样帧和没有对应附件的图片不添加路径，附件与图片无法配对时保留原内容。

## 消费入口

`message_content.to_api_message / messages_to_api / messages_to_responses_input`
为薄壳，统一经 `SerializerRegistry.get_instance().resolve()`（无该 id 回退 `openai`）
委托。`ProtocolFlags.serializer_id` 字段已立（默认 `openai`），Phase B 走
「覆盖式替换」（注册同 id 覆盖），Phase C 再做「worker 单入口 + adapter 指定序列化策略」。

## 示例

```python
class MySerializer:
    id = "my-serializer"

    def serialize_messages(self, messages, ctx):
        return [{"role": "user", "content": "custom"}]

    def serialize_responses(self, messages, ctx):
        return ([], "custom")

def register(registry):
    registry.register(MySerializer())
```
