# UI 插件代码模板 — 插件级骨架（register_ui 入口 / plugin.json / _vendor/）

> 何时读：从零新建 UI 插件（缺 register_ui/plugin.json）、或插件需要 requests/PIL 等第三方包时。
> 前置依赖：workflow.md（四步流程）；_vendor 打包验证见 testing-vendor.md。
> 新插件用清单 `dependencies.pip` 声明依赖，遵循主技能禁用规则。§五只用于识别和迁移旧版手工打包方式，不应修改宿主或其他插件的模块缓存。

## 四、完整插件注册入口 + plugin.json

### 4.1 .drifox-plugin/plugin.json

```json
{
    "name": "<plugin-name>",
    "description": "<插件描述>",
    "version": "0.1.0",
    "author": {
        "name": "DriFox Contributors"
    },
    "type": "user",
    "api_version": 2,
    "capabilities": ["ui.slots"],
    "components": {
        "ui": true
    }
}
```

> 如果插件放在 `plugins/<plugin-name>/`（系统插件），`type` 可以省略。
> 用户插件放在 `~/.drifox/plugins/<plugin-name>/`。

### 4.2 ui/__init__.py 完整模板

```python
# -*- coding: utf-8 -*-
"""<plugin-name> UI 组件入口"""

import sys

from loguru import logger


def register_ui(registry):
    """注册 <plugin-name> 的 UI 组件

    热重载兼容：
    清理 sys.modules 中残留的子模块缓存，确保 Python 重新从 .py 源文件编译，
    避免旧的 __pycache__/.pyc 导致 NameError 等异常。

    注意：不主动删除 __pycache__/ 目录，Python 的 import 系统已通过
    源文件时间戳自动判断是否需要重新编译 .pyc，主动删除只会触发不必要的
    文件系统变更，导致插件热更新监视器误判为跨插件修改。

    """
    # 清理旧子模块缓存（避免热重载时 Python 用旧 sys.modules 缓存）
    safe_name = "<plugin_name>"  # 连字符替换为下划线
    prefix = f"ui_plugin_{safe_name}."
    stale = [k for k in sys.modules if k.startswith(prefix)]
    for k in stale:
        del sys.modules[k]

    from .cards import MyCardWidget

    # 注册浮动卡片（自动注册对应命令 /<card-id>）
    # container="bottom"：与系统配置卡片一致，显示在 chat_layout 下方并隐藏输入区
    # container="full"：完整覆盖对话区（与系统配置卡片一致，走覆盖层）
    registry["ui.slots"](
        "register",
        slot="card:floating",
        entry_id="<card-id>",
        widget_class=MyCardWidget,
        container="bottom",
        title="卡片标题",
        default_visible=False,
    )

    # 注册内容块渲染器（可选）
    # from .renderers import render_my_content
    # registry["ui.slots"]("register", slot="message:content", entry_id="my-type", render_func=render)

    logger.info("[<plugin-name>] UI components registered")
```

---

## 五、旧版 _vendor/ 布局辨识（仅迁移参考）

### 5.1 识别与迁移

- 旧插件可能有 `ui/_vendor/`、`sys.path.insert` 或手工清除模块缓存。先列出实际使用的包、依赖来源与平台。禁止从现有环境整体复制 site-packages，禁止改动其他插件或宿主的模块缓存。
- UI 使用 `native-controls.md` 的公开 SDK 和 PyQt5。清理禁用库及其导入代理、回退分支、安装脚本和随包副本。禁止将这类库转入 `dependencies.pip`。
- 业务依赖先确认是否已有宿主能力可以满足，例如 `net.http`。确需第三方包时按 `plugin-creator/references/manifest.md` 声明。原生扩展核对平台与 ABI。移除停止使用的旧注入逻辑。
- 运行目标插件检查，再在干净环境安装、加载、卸载与重载。旧版打包诊断见 `testing-vendor.md`，避免用开发环境预装的模块掩盖漏包。
