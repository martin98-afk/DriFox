# IM 平台插件开发指南

平台适配器由各自的插件实现，`system-im` 通过能力池发布注册服务，并负责连接、入站消息路由和回复。平台插件只需要平台 SDK、配置与 IM 注册服务。

## 1. 插件结构

在插件目录下放置 `.drifox-plugin/plugin.json` 和 `ui/__init__.py`。UI 入口可以只注册服务依赖。有自定义登录卡时，在同一 `register_ui` 里追加卡片注册即可。

```json
{
  "name": "gateway-teams",
  "version": "1.0.0",
  "type": "user",
  "api_version": 2,
  "components": {"ui": true},
  "capabilities": ["service.system-im:register_platform", "plugin.config.read", "plugin.config.write"],
  "config_schema": {
    "title": "Teams 配置",
    "fields": [
      {"key":"enabled","label":"启用","type":"bool","default":false},
      {"key":"token","label":"Token","type":"password","default":""}
    ]
  }
}
```

### config_schema 字段类型（通用契约，所有插件共用）

| type | 控件 | 附加属性 |
|---|---|---|
| `text` | 单行输入 | `placeholder` |
| `password` | 密码输入 | `placeholder` |
| `bool` | 开关 | — |
| `select` | 下拉选择 | **必填** `options`（见下） |
| `number` | 整数输入 | `min` / `max` / `step`（默认 0 / 2^31-1 / 1） |
| `textarea` | 多行文本 | `rows`（显示行数，默认 3）、`placeholder` |
| `link` | 外链按钮 | **必填** `url`（强制 http/https，纯展示不存储） |
| `action` | 声明式工具调用按钮 | **必填** `action`（ToolActionSpec：tool + args + 可选 poll，见 README §4.1） |
| `model` | 服务商 + 模型两级下拉 | `placeholder` 改服务商首项文案；需声明 `provider.list` + `model.enumerate` 能力 |

`select` 的 `options` 三种声明形态（value 为存储值，label 为显示名）：

```json
"options": {"a": "模式A", "b": "模式B"}            // dict: value → label
"options": ["a", "b"]                              // list[str]: value=label
"options": [{"value": "a", "label": "模式A"}]      // list[dict]
```

---

## 2. `GatewayPlatformDef` 字段一览

`plugins/integrations/contracts/gateway_platform.py` 定义的 frozen dataclass：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `platform_id` | `str` | ✅ | 平台唯一 ID（任意字符串，建议 `kebab-case`，与内置平台不冲突） |
| `display_name` | `str` | ✅ | IM 平台行显示名 |
| `adapter_factory` | `() -> BasePlatformAdapter` | ✅ | 适配器工厂：无参调用，适配器在 `__init__` 里自己读插件配置 |
| `check_requirements` | `() -> bool` | ⬜ | 缺省 `lambda: True`；SDK 缺失时返回 False 让 manager 跳过 |
| `is_enabled` | `() -> bool` | ⬜ | 缺省 False。`start_all` / `get_status` 据此决定该平台是否参与连接 |
| `set_enabled` | `(bool) -> None` | ⬜ | 写回启用状态（设置卡开关、`platform.control` 能力调它）；缺省 None 表示只读 |
| `validate` | `() -> (bool, str)` | ⬜ | **adapter 加载/重建前**校验配置可用性（manager 启动装配与配置更新重建分支），非保存前校验 |
| `ui_order` | `int` | ⬜ | IM 平台列表排序，缺省 100 |
| `icon_hint` | `str` | ⬜ | **保留字段，当前无消费方**。图标按插件根 `icon.svg`/`icon_dark.svg` 文件约定自动选，无字段参与 |
| `source` | `str` | ⬜ | 注册来源（loader 自动填 `plugin:<name>`，手写注册可省略） |

`source` 与 `id` 是注册表与 runtime loader 内部用，**插件开发者不需要手动设**。

---

## 3. 注册平台

以下入口假定同目录的 `adapter.py` 已实现 `TeamsAdapter`，构造时接收配置读取函数。也可直接复制[离线示例](../../plugins/system-skills/skills/plugin-creator/examples/config-schema-plugin/ui/__init__.py)。

```python
from drifox_zero.sdk import GatewayPlatformDef, pool_for
from .adapter import TeamsAdapter

REGISTER = "service.system-im:register_platform"


def register_ui(registry):
    pool = pool_for(surface="ui")

    def attach(ready):
        read = ready["plugin.config.read"]
        write = ready["plugin.config.write"]
        definition = GatewayPlatformDef(
            platform_id="teams",
            display_name="Teams",
            adapter_factory=lambda: TeamsAdapter(read),
            is_enabled=lambda: bool(read("enabled", False)),
            set_enabled=lambda value: write("enabled", value),
            validate=lambda: (bool(read("token")), "请配置 Token"),
        )
        return ready[REGISTER]("gateway-teams", definition)

    pool.inject([REGISTER, "plugin.config.read", "plugin.config.write"], attach)
```

适配器继承 `drifox_zero.sdk.BasePlatformAdapter`，实现 `connect`、`disconnect`、`send`、`get_chat_info`。入站数据转成 `MessageEvent` 后调用 `await self.handle_message(event)`。首次握手收到的消息也要交付，避免被游标更新吞掉。发送操作返回 `SendResult`。

`attach` 把注销函数交还给能力池。平台先加载时等待 IM，IM 重载时先断开旧实例再注册新定义。相同 ID 重复注册会失败。旧版 `gateways/<platform>.py` 和 `register(registry)` 仍由兼容路径读取，迁移时移除旧入口。

### 账号和回执

- 适配器可以提供只读属性 `account_key`，值应为区分机器人账号的稳定、不含凭据的字符串。优先使用应用或机器人 ID 的摘要。没有稳定 ID 时可以使用登录令牌的摘要，此时凭据轮换可能改变路由。宿主从当前适配器取值，忽略入站元数据中同名字段。旧适配器省略该属性时仍使用原路由。
- 写入群背景时，若 `capture_group.supports_account_key` 为真，请在调用中传入 `account_key=adapter.account_key`。读取时使用同一账号标识，避免不同机器人共享群消息。
- 轮询适配器可以通过 `event.metadata["on_accepted"]` 提供同步确认回调。收到真值表示入站事务已提交或平台 ID 已受理。收到假值应保留原游标，等待重新投递。不要将入站确认当作模型完成或手机收到回复的凭证。
- `finish_stream` 仅在明确未提交正文时返回 `SendResult(False, error="rejected")` 允许宿主退回普通消息。部分成功需带上已提交的 `message_id`。网络异常或丢失回执时保留未知状态，禁止无条件重发所有分片。

## 4. SDK deps 自包含指引

**背景**：DriFox 主程序打包（PyInstaller）排除所有可选平台 SDK（钉钉/Telegram/
Discord/飞书/Slack/Teams SDK 等），主程序体积可控。运行时平台 SDK 完全由插件
自提供——vendor 到 `<插件>/deps/`。

### 4.1 vendor 方法

```bash
# 推荐：用 pip download 只取 wheel，解压到 deps/
cd plugins/gateway-teams
mkdir deps && cd deps
pip download --no-deps --dest . teams-sdk==1.2.3
# 解压 *.whl / *.tar.gz 到当前目录（或写脚本自动化）
```

或直接 `pip install --target deps teams-sdk==1.2.3`（生成扁平目录）。

### 4.2 sys.path 注入

模块**顶层**放注入段（每个 `.py` 文件一份或放共享 `__init__.py`）：

```python
import os as _os, sys as _sys
_deps = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), "..", "deps"))
if _deps not in _sys.path:
    _sys.path.insert(0, _deps)
```

主程序**无全局注入机制**——每个插件自己在入口处注入（参考
`drifox-plugins2/plugins/gateway-dingtalk/gateways/dingtalk.py` 与
`drifox-plugins2/plugins/codegraph-tools/tools/codegraph.py` 同款模式）。

### 4.3 SDK 本体延迟导入（历史教训：2026-06-16）

**`gateways/<id>.py` 模块顶层绝不 `import teams_sdk`**。原因：
- 主程序任意位置 `from plugins.integrations.gateway.base import MessageEvent` 触发 `plugins.integrations.gateway`
  包初始化，若包内某适配器顶层 import SDK，SDK 缺失即导致整个 gateway 包加载失败。
- 第三方插件目录扫描在 `runtime_component_loader` 阶段逐文件 `exec_module`，
  顶层 import 异常即整个根扫描失败。

正确做法：

| 位置 | 允许 | 不允许 |
|---|---|---|
| 模块顶层 | `sys.path` 注入、标准库、主程序 API | SDK 顶层 import |
| 函数体 / 类方法 | SDK import（`check_requirements`、`__init__` 等） | — |
| `check_requirements()` | `try: import sdk; ...` 探测 | `import sdk` 无 try |

### 4.4 跨插件同名 SDK 冲突

两个插件同时 vendor 不同版本的同一 SDK 时，宿主**不再**允许「先注入者 wins」这种
静默结果。加载链路现在的处理（2026-11）：

1. 全部插件扫描合并后，`deps_loader.find_deps_conflicts` 对同一规范化包名的版本
   区间求交，不可调和即判冲突（`specs_conflict`，保守口径：读不懂的约束不算冲突）
2. 裁决优先级 `system > claude > user`，同类型按插件名字典序，保证每次启动结果一致
3. 让出方标记 `deps_conflict_reason` → `PluginInfo.load_blocked` 为真，其 deps 路径
   从 `sys.path` 摘除，tool/provider/runtime/UI 四类组件一律不加载
4. 插件市场「诊断报告」的异常项会列出被拦截插件与具体冲突包，启用插件前也会做同样
   检查，冲突直接拒绝并在 `last_error` 里说明

插件侧建议不变：同一生态内的 SDK 尽量收敛版本；确有版本分裂需求时走私有路径 +
`sys.modules` 别名，别指望宿主替你把两个版本同时跑起来（同进程内 C 扩展只能有一个）。

依赖版本判定也变了：`missing_pip_deps` 现在读 `deps/*.dist-info/METADATA` 的
`Version` 与声明范围比对，声明 `httpx>=0.28` 而 deps 里装着 0.20 会判缺失并触发
重装（重装前按 RECORD 精确清理旧分发，避免新旧文件共存）。

### 4.5 适配器断连纪律（历史教训：2026-08-20 连接泄漏）

**`disconnect()` 必须真正关闭连接/线程/loop，且幂等可重入**。反面教材：
gateway-feishu 曾靠 `hasattr(client, "stop"/"close"/"_running")` 探测 SDK 停止
方法——lark_oapi ws `Client` 三者皆无（`start()` 永久阻塞于
`run_until_complete(_select())`，ping/receive 均 `while True`，`auto_reconnect`
默认无限重连），三分支全部落空 → 连接/线程/loop 永生，每次 stop/热重载泄漏
一条长连接 + deps `.pyd` 句柄不释放（卸载失败）。

纪律清单（见 `gateway-feishu/gateways/feishu.py::disconnect` 范本）：

1. **禁 SDK 自动重连**（`client._auto_reconnect = False`），否则断连后 SDK 自己连回来
2. **经 SDK 线程自己的 loop** 调度断连（`run_coroutine_threadsafe(client._disconnect(), ws_loop)`），
   不能跨 loop 直接 await
3. **cancel loop 全部任务 + 停 loop**（`call_soon_threadsafe` 回调内 `task.cancel()` + `loop.stop()`），
   阻塞中的 `run_until_complete` 才会返回、线程才会退出
4. **join 线程带超时**（防 SDK 卡死拖垮 stop 协程），join 后再清引用
5. **connect 重入防御**：connect 开头若上一轮线程仍存活，先 `await self.disconnect()`
   再重连，防连接叠加
6. 平台注销时，IM 立即摘除旧适配器，在平台线程取消未完成的握手并执行 `stop()`。
   即使连接状态显示离线，也要清理长轮询和自动重连任务。`connect()` 收到取消时应释放已创建的资源并重新抛出取消异常。
7. 热更新时，同一平台的新连接在后台等待旧实例断开。等待跨越 IM 服务重载，其他平台与 Qt 事件循环可以继续工作。
   旧版 `gateways/` 组件的删除路径保留同步等待，以便随后释放依赖文件。

回归测试：社区仓 `tests/test_gateway_feishu_lifecycle.py`（FakeWSClient 走真实
`_run_feishu_client` 线程协议，断言线程退出/loop 停止/幂等/防御清理）。

---

## 5. 验证

- 分别先加载 IM、先加载平台。平台出现一次，卸载任一插件后旧实例断连，重新加载后只建立一条连接。
- 用 `/status` 检查消息收发。用 `/model` 与 `/project` 切换后再发普通消息，检查目标会话的模型和工作目录。
- 对支持流式回复的平台，失败时回落到普通消息，成功后避免再发第二份正文。
- 旧接口和新接口的测试见 `tests/plugins/test_system_im_plugin.py`、`tests/plugins/test_plugin_creator_skills.py`、`tests/core/test_gateway_on_demand.py` 和 `tests/gateway/`。
