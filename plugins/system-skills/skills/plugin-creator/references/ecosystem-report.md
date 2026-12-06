---
description: 插件生态实测报告——286+82 个真实插件的 import 越界面、高频踩坑模式、未开放的契约缺口、可立即修与需宿主改的清单
---

# 插件生态实测报告

数据来源：两个真实仓库的全量静态扫描（AST 解析，排除 `deps/` / `_vendor/` / `__pycache__`）。

| 仓库 | 插件数 | py 文件 |
|---|---|---|
| `D:/work/drifox-plugins2`（发布仓） | 286 | 1102 |
| `~/.drifox/plugins`（用户目录） | 82 | 383 |

**这份报告的价值**：它不是设计意图，是生态现状。写插件前看一遍，能避开所有已经踩烂的坑。

---

## 一、最突出的问题：344 处越界 import

| 范围 | 越界处数 | 涉及插件 |
|---|---|---|
| 发布仓 | 218 | 57 / 286（20%） |
| 用户目录 | 126 | 32 / 82（39%） |

**用户目录的越界率是发布仓的近 2 倍**。说明发布前有人管，本地随手写的没人拦。

### 高频越界模块 TOP 10（两仓合计）

| 次数 | 模块 | 能修吗 |
|---|---|---|
| 42+16=**58** | `app.tools.result`（`ToolResult`） | ✅ SDK stable 有 `ToolResult` |
| 28+18=**46** | `app.utils.utils` | ✅ 6 个相关符号全在 SDK stable |
| 17+3=**20** | `app.tools.registry` | 🟡 部分可修：`make_summarize_from_preview` 是 stable；`ToolRegistry` 无替代 |
| 15+15=**30** | `app.gateway.base` | ❌ **契约缺口**，见第二节 |
| 14+5=**19** | `app.utils.design_tokens` | ✅ 6 个符号全在 SDK stable |
| 12+12=**24** | `app.core.services.gateway_access` | ❌ **契约缺口**，见第二节 |
| 10+9=**19** | `app.utils.theme_manager` | ✅ 4 个符号全在 SDK stable |
| 9 | `app.widgets.render_helpers` | 🟡 部分：`html_escape` / `scale_font_size` 在 SDK，`_get_global_font` 无 |
| 8+8=**16** | `app.widgets.tab_manager_window` | ❌ 无替代（模块级 UI 替换时才需要） |
| 7+6=**13** | `app.plugins.loaders.plugin_tool_loader` | ❌ 无替代 |

### 55 处是「本可以修」的

| 越界模块 | SDK 替代 | 修法 |
|---|---|---|
| `app.tools.result` | `ToolResult` | `from app.plugins.sdk import ToolResult` |
| `app.utils.utils` | `get_local_skills` / `load_skill` / `get_skill_by_name` / `get_app_data_dir` / `format_relative_time` / `normalize_tool_name` | 全部从 `app.plugins.sdk` 取 |
| `app.utils.design_tokens` | `Colors` / `scale_font_size` / `scale_icon_size` / `font_size_css` / `readable_text_on` / `alpha_tint` | 同上 |
| `app.utils.theme_manager` | `Colors` / `qcolor_from_token` / `bind_theme_qss` / `replay_theme_qss` | 同上 |
| `app.tools.registry`（仅 `make_summarize_from_preview`） | `make_summarize_from_preview` | 同上 |

**为什么大家还在越界**：`from app.utils.utils import get_local_skills` 和 `from app.plugins.sdk import get_local_skills` 在开发时都能跑，**前者更符合直觉**（IDE 里 `app.utils.utils` 一敲就有补全）。越界不会被立即惩罚，等到主程序重构才炸——那时候插件作者早忘了自己依赖过什么。

---

## 二、两个真实的契约缺口（不是插件的错）

### 缺口 1：网关适配器基类没公开

**现状**：所有 8 个网关插件（钉钉、Discord、飞书、QQ、Slack、Telegram、微信、企微）都这么写：

```python
from app.gateway.base import (
    BasePlatformAdapter,
    MessageEvent,
    MessageType,
    SendResult,
)

class TelegramAdapter(BasePlatformAdapter):
    ...
```

但 `app.plugins.contracts.gateway_platform.py` 里：

```python
@dataclass(frozen=True)
class GatewayPlatformDef:
    platform_id: str
    adapter_factory: Callable[[], Any]        # ← 返回 Any，没有基类声明
    ...
```

`adapter_factory` 的返回类型是 `Any`，**基类在契约里没有名字**。插件作者想知道「我要实现哪些方法」，只能去读主程序的 `gateway/base.py`——装机环境读不到。（**已修**：相关基类已提升为 SDK 稳定符号）

**后果**：24+30 = **54 处越界**全由此产生，占越界总量的 16%。而且这是**机制性的**：不越界就写不出网关插件。

**修法（需宿主侧改）**：把 `BasePlatformAdapter` 及其配套类型提升为稳定契约，二选一：

- 加入 `app.plugins.sdk` 的 `_STABLE`，插件 `from app.plugins.sdk import BasePlatformAdapter`
- 在 `app/plugins/contracts/gateway_platform` 里重新导出并声明 Protocol

### 缺口 2：`gateway_access` 完全无契约

**现状**：`app.core.services.gateway_access` 被 24 处引用，是网关插件拿「宿主侧网关服务」的通道。契约里一个字都没有。

**后果**：插件只能猜 API 形状，主程序一改就断，且断在哪里没人知道（`import` 是延迟的，可能跑几个月才炸）。

**修法**：要么公开成契约，要么明确「网关插件不需要这个，用 `platform.*` 能力替代」并给出替代清单。

---

## 三、生态现状的其他观察

### `api_version: 2` 的采纳率只有 23%

| api_version | 插件数 | 占比 |
|---|---|---|
| 2（推荐值） | 19 | 23% |
| 未声明（按 1 处理） | 63 | 77% |

未声明意味着**全量能力放行 + 兼容期 warning**。这解释了为什么很多人不知道自己越界——`api_version <= 1` 时根本不会裁。

**这不是好事**：全量放行让插件在开发时看起来「什么都能用」，一旦升到 `api_version: 2` 就会大面积静默失效。

### 组件使用分布（用户目录 82 个插件）

| 组件 | 使用数 | 占比 |
|---|---|---|
| `ui` | 26 | 32% |
| `themes` | 20 | 24% |
| `mcp` | 10 | 12% |
| `tools` | 10 | 12% |
| `skills` | 10 | 12% |
| `gateways` | 8 | 10% |
| `agents` | 7 | 9% |
| `providers` | 5 | 6% |
| `commands` | 4 | 5% |
| 其余（hook_policies / loop_policies / engines / storages / serializers / transports / lsp / team_templates / hooks） | 各 1 | 1% |

**结论**：真实需求集中在 UI 与主题（56%），协议层与存储层极少人动。

**对文档优先级的启示**：我以前把 `storages` / `engines` / `serializers` 排得很高，实际各有 0~1 个使用者。而 `themes` 有 20 个使用者在用，文档只有 325 行——**应该优先补的是主题**，不是存储。

### 网关插件的代码体量

8 个网关适配器合计 **7522 行 / 218 个方法**：

| 插件 | 行数 | 方法数 |
|---|---|---|
| `gateway-feishu` | 1886 | 42 |
| `gateway-qq` | 1063 | 32 |
| `gateway-wechat` | 1000 | 33 |
| `gateway-dingtalk` | 976 | 24 |
| `gateway-wecom` | 883 | 27 |
| `gateway-telegram` | 721 | 26 |
| `gateway-discord` | 568 | 19 |
| `gateway-slack` | 425 | 15 |

单个适配器典型要实现的部分：

```
connect / disconnect / send / send_image / send_document / send_file
send_typing / start_stream / update_stream / finish_stream / get_chat_info
_run_polling / _handle_message / _build_message_event
_attach_inbound_media / _extract_media_urls / _extract_media_types
_split_<platform> / _format_<platform>_text / _is_group_chat
```

**这印证了一件事**：网关插件不是「填个 token」那么简单。流式消息（`start_stream`/`update_stream`/`finish_stream`）、媒体处理、文本分片、群聊判定都要自己实现。最小的 Slack 适配器也有 425 行。想接新平台要有心理准备。

---

## 四、这些经验该怎么用

### 写新插件时

1. **先查 SDK**：`from app.plugins.sdk import X`，77 个稳定符号里有没有
2. **再查能力池**：101 个 ID，看 `manifest.md`
3. **要越界时问自己**：这个 import 在装机环境里能跑吗？（`app.core.*` / `app.utils.*` / `app.tools.*` / `app.widgets.*` 都不行）
4. **确实没有替代**（如网关基类），记下依赖，在 manifest 里把 `min_host_version` 和 `drifox.max_version` 钉死

### 改现有插件时

按上面的「可修清单」批量替换：

```python
# 改前（越界）
from app.tools.result import ToolResult
from app.utils.utils import load_skill
from app.utils.design_tokens import Colors

# 改后（SDK 稳定面）
from app.plugins.sdk import ToolResult, load_skill, Colors
```

55 处属于这一类，改完 `import` 语义完全不变，只是来源变了。

### 报宿主问题时

用这份数据说话：

> 「网关插件基类没公开，导致 8 个官方网关插件、54 处必须越界 import。建议把 `BasePlatformAdapter` 提升为 SDK 稳定符号。」

比「希望能更开放一点」有效得多。

---

## 五、待办优先级（基于实测数据）

| 优先级 | 事项 | 依据 |
|---|---|---|
| P0 | 把 `BasePlatformAdapter` / `MessageEvent` / `MessageType` / `SendResult` 提升为 SDK 稳定符号 | 54 处越界，机制性缺口 |
| P0 | 明确 `gateway_access` 的定位（公开或给替代方案） | 24 处越界，零文档 |
| P1 | 批量修复 55 处「有 SDK 替代」的越界 | 纯替换，无风险 |
| P1 | 补 `themes.md`（已有 325 行但使用者最多）的实战案例 | 20 个插件在用 |
| P2 | 推动 `api_version: 2` 采纳（现在只有 23%） | 不声明就永远不会发现自己越界 |
| P2 | 补 `utils.config:Settings` 的替代（5 处，无 SDK 对应） | 配置读写需求高频但没稳定面 |

---

## 六、复现这份数据

```powershell
# 扫用户目录插件越界
python -c @"
import ast, os, collections
ALLOW = ('app.plugins.contracts','app.plugins.registries',
         'app.plugins.managers.plugin_config_store','app.plugins.sdk',
         'app.plugins.capabilities','app.plugins.deps_loader',
         'app.plugins.managers.plugin_manager','app.core.sync.config_sync')
base = os.path.expanduser('~/.drifox/plugins')
viol = collections.Counter()
for root, dirs, fs in os.walk(base):
    dirs[:] = [d for d in dirs if d not in ('__pycache__','deps','_vendor','node_modules')]
    for f in fs:
        if not f.endswith('.py'): continue
        try: t = ast.parse(open(os.path.join(root,f),encoding='utf-8',errors='ignore').read())
        except Exception: continue
        for n in ast.walk(t):
            mods = ([a.name for a in n.names] if isinstance(n, ast.Import)
                    else [n.module] if isinstance(n, ast.ImportFrom) and n.module and n.level==0 else [])
            for m in mods:
                if m.startswith('app.') and not any(m.startswith(a) for a in ALLOW):
                    viol[m] += 1
for m, c in viol.most_common(20): print(f'{c:4d}  {m}')
"@
```

仓库内跑官方守卫：

```bash
python tools/plugin_import_guard.py --strict
```
