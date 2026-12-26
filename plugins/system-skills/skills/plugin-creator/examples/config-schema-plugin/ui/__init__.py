"""配置与 IM 服务注入示例。示例不连接外部平台。"""

from app.plugins.sdk import BasePlatformAdapter, ChatInfo, GatewayPlatformDef, SendResult, pool_for

PLUGIN_NAME = "config-schema-example"  # [改名] 与清单一致
REGISTER = "service.system-im:register_platform"


class ExampleAdapter(BasePlatformAdapter):
    platform_id = "example"  # [改名] 唯一平台 ID
    name = "Example"

    def __init__(self, read):
        super().__init__()
        self.read = read

    async def connect(self):
        # [必改] 建连时用 self.read("endpoint") 和 self.read("api_secret") 读取本插件配置。
        # 将收到的消息转换为 MessageEvent 并 await self.handle_message(event)。
        return False

    async def disconnect(self):
        # [必改] 关闭连接并等待接收任务退出。
        pass

    async def send(self, chat_id, content, **kwargs):
        return SendResult(success=False, error="示例未连接")

    async def get_chat_info(self, chat_id):
        return ChatInfo(chat_id=chat_id)


def _attach(ready):
    read = ready["plugin.config.read"]
    write = ready["plugin.config.write"]
    definition = GatewayPlatformDef(
        platform_id=ExampleAdapter.platform_id,
        display_name=ExampleAdapter.name,
        adapter_factory=lambda: ExampleAdapter(read),
        is_enabled=lambda: bool(read("enabled", False)),
        set_enabled=lambda enabled: write("enabled", enabled),
        validate=lambda: (False, "请先实现示例适配器"),  # [必改] 按平台要求校验
    )
    # 将注销函数交还给注入作用域，服务撤销、插件停用时由能力池调用。
    return ready[REGISTER](PLUGIN_NAME, definition)


def register_ui(registry):
    pool = pool_for(plugin=PLUGIN_NAME, surface="ui")
    pool.inject([REGISTER, "plugin.config.read", "plugin.config.write"], _attach)
