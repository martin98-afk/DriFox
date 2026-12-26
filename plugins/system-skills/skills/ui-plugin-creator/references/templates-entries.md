# UI 插件代码模板 — 输入框按钮 / 标题栏常驻 tab

> 何时读：输入框旁加快捷动作按钮、标题栏加常驻入口时。
> 前置依赖：patterns.md §10（全屏窗口模式）；剪贴板用 setImage、提示用 InfoBar（坑见 §9.3/§9.4）。
> 产出：register_input_button / register_titlebar_tab 注册骨架。

## 九、输入框按钮模板（输入框工具栏快捷动作）

> 参考实现：`plugins/quick-screenshot/`（选区截图按钮，2026-09-04 实战沉淀）。
> 适配场景：输入框加个按钮触发即时动作（截图、增强提示词、快捷插入等）。

### 9.1 注册 API 与 position 锚定

```python
registry.register_input_button(
    plugin_name,          # 插件名
    button_id,            # 按钮唯一 id
    icon_path=...,        # 深色主题图标（浅色线条 SVG）
    icon_light_path=...,  # 浅色主题图标（深色线条 SVG），主题切换主程序自动刷新
    tooltip="...",
    on_click=_on_clicked, # callback(context)
    on_right_click=None,  # 可选；注册后按钮右键派发 callback(context)，不弹系统菜单
    position="before:new_session",  # 可选；缺省 "end"
)
```

- `position` 取值：`"start"` / `"end"` / `"before:<id>"` / `"after:<id>"`；
  **锚点缺失时降级末尾追加，不报错**（安全兜底）。
- 系统锚点（objectName）：`new_session`（新建会话按钮）；
  `memory` / `history` 已迁工作台，仅剩零尺寸锚点（兼容旧插件，勿依赖视觉位置）。
- 图标为 **24×24 线性 SVG**，线条 `stroke`：深色主题用 `#d0d0d0`，浅色主题用 `#3a3a3a`。
- `on_click(context)` 的 context 含：`main_widget` / `window_id` / `item_id` / `tab_index`。
- `on_right_click` 仅新版主程序支持：旧主程序上多传该 kwarg 会 TypeError，
  插件侧用 `inspect.signature` 检测降级（参考 quick-screenshot `register_ui`）。

### 9.2 ui/__init__.py 完整骨架

```python
# -*- coding: utf-8 -*-
"""<功能一句话说明>。"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict

from loguru import logger

PLUGIN_NAME = "quick-screenshot"
_BUTTON_ID = "quick-screenshot"
_TOOLTIP = "..."

# 存活临时窗口/任务引用（模块级，单实例防护；按需）
_active_overlay = None


def _icons_dir() -> Path:
    # ui/__init__.py -> ui/icons/
    return Path(__file__).resolve().parent / "icons"


def register_ui(registry) -> None:
    """热重载兼容：清理旧子模块缓存，再注册按钮。"""
    prefix = f"ui_plugin_{PLUGIN_NAME}."
    for k in [k for k in sys.modules if k.startswith(prefix)]:
        del sys.modules[k]

    icons = _icons_dir()
    registry.register_input_button(
        PLUGIN_NAME,
        _BUTTON_ID,
        icon_path=str(icons / "screenshot.svg"),
        icon_light_path=str(icons / "screenshot_light.svg"),
        tooltip=_TOOLTIP,
        on_click=_on_clicked,
        position="before:new_session",
    )


def _on_clicked(context: Dict[str, Any]) -> None:
    global _active_overlay
    main_widget = context.get("main_widget")
    _close_stale()  # 单实例防护：旧窗口存活先关（见 §9.4）
    try:
        # 延迟 import PyQt5/app.plugins.sdk/子模块 —— 注册期不加载 UI 依赖
        ...
    except Exception as e:  # noqa: BLE001 — 全流程兜底，不留残留窗口
        logger.error(f"[{PLUGIN_NAME}] 动作失败: {e}")
```

### 9.3 剪贴板写图规范（坑 ⚠️）

**往剪贴板写图片一律 `setImage(img.toImage())`，禁用 `setPixmap`：**

```python
QApplication.clipboard().setImage(pixmap.toImage())   # ✅
QApplication.clipboard().setPixmap(pixmap)            # ❌ 粘贴链路会静默失败
```

原因：`setPixmap` 后剪贴板所有权在本进程，**同进程粘贴时 Qt 直接返回内部对象**，
`mimeData().imageData()` 拿到的是 **QPixmap**；主程序输入框
`insertFromMimeData`（bottom_input_area.py）对图片的 `isinstance(img, QImage)` 检查
会静默跳过 → 表现为「复制成功提示有，粘贴却无反应」。
外部工具（微信/Snipaste）截图不受影响：剪贴板所有权在外部，Qt 读 CF_DIB 自动转 QImage。
（主程序 2026-09 已兼容 QPixmap 双类型，但插件侧直接存 QImage 语义最稳。）

### 9.4 提示通道规范（坑 ⚠️）

**用户反馈统一走 InfoBar（app.plugins.sdk），QToolTip 在 DriFox 内不可靠：**
主程序源码明确注释「绕开 QToolTip 样式问题」（bottom_toolbar_module 自绘 hover tooltip），
QToolTip.showText 可能不显示。InfoBar 需要 parent：

```python
def _notify(main_widget, title: str, msg: str) -> None:
    try:
        from app.plugins.sdk import InfoBar, InfoBarPosition

        InfoBar.success(title, msg, parent=main_widget,
                        position=InfoBarPosition.BOTTOM, duration=2500)
    except Exception:  # noqa: BLE001 — InfoBar 失败才降级 QToolTip
        from PyQt5.QtGui import QCursor
        from PyQt5.QtWidgets import QToolTip

        QToolTip.showText(QCursor.pos(), msg)
```

### 9.5 临时全屏窗口的生命周期模式

选区截图/全屏遮罩类动作窗口（完整模式见 `patterns.md §10`）：

- **每次点击新建实例**，窗口 `WA_DeleteOnClose`，用完即毁；
- **模块级引用 `_active_overlay` 做单实例防护**：重复点击先 `close()` 旧窗
  （`RuntimeError` 兜底 C++ 已销毁竞态）；
- `destroyed` 信号连接模块级清理函数，置空引用；
- 兜底原则：on_click 全流程 try/except，异常路径必须关闭已创建的全屏窗，
  **不允许残留置顶窗卡死桌面**。

### 9.6 外部 API 调用型按钮的 worker 模式（多引擎回退链）

按钮动作要调云端 API（ASR/LLM/生图等）时，固定这套骨架（实战参照 voice-input 0.4.x）：

**worker（QThread，三信号）**：
- `finished_ok(str)` 成功 / `failed(str)` 失败 / `status(str)` 浮窗阶段文案；
- 纯函数核心 `transcribe_xxx(url, model, key, path) -> str`，无 Qt 依赖便于单测；
- key 由主线程点击时从配置读出**作参数传入**，worker 不碰存储；
- 全链路 try/except，失败人话化后 emit failed。

**多引擎回退链（配置了「自动/仅A/仅B」时）**：

```python
chain = _build_chain(cfg)          # [(url, model, key, 名称), ...] 头部优先
# 头部失败自动转下一个，本次任务不丢；链空在入口拦截提示去设置页
worker.failed.connect(lambda err, rest=chain[1:]: _on_failed(context, err, rest))

def _on_failed(context, err, rest):
    if rest:
        _notify(..., f"{tried}失败，转用{rest[0][3]}")
        _start_cloud(context, rest)   # 递归转下一引擎
    else:
        _reset_state(); _notify(..., "error", err)
```

**实测先行（接新 API 必走）**：写 worker 前用临时脚本（%TEMP% 下，key 走环境变量）
分两步验证：① 无 key 探测端点在线与鉴权模式；② 真实 key 走完整请求核对返回结构。
免费通道常见「认证过了但请求挂起不响应」（限流），30s 超时必须兜，
超时错误单独标记「可能限流」便于触发转备用。

**会话状态机**：涉及录音/采集类动作时用 `idle → recording → recognizing → idle`
单实例状态机，识别中再点只提示不叠加；60s 上限看门狗 QTimer 自动收尾。

### 9.7 验证清单

```
1. 按钮出现在锚定位置（如新建会话左侧）？      → position 锚点
2. 深浅主题切换图标都可见？                    → icon_path + icon_light_path 两套
3. 动作触发正常？热重载后仍正常？              → sys.modules 前缀清理
4. 剪贴板内容在 DriFox 输入框 Ctrl+V 有反应？  → setImage 而非 setPixmap（§9.3）
5. 成功/失败提示都可见？                       → InfoBar（§9.4），别用 QToolTip
6. 重复点击/热重载/异常路径无残留窗口？        → §9.5 单实例防护 + 兜底
7. 云端动作：无 key/断网/备用引擎转推路径都有提示？ → §9.6 回退链 + 超时兕底
```

> 完整验证清单见 `checklist.md §13`。

---

## 十、标题栏常驻 tab 模板（tab + full 卡组合）

> 参考实现：`plugins/team-board/ui/__init__.py`（团队视图内常驻）。
> 适配场景：插件有一个全屏级主界面，入口是窗口顶部常驻 tab（无 ×，点击切换）。
> 反例形态（入口不常驻）：`plugins/agent_trace`、`plugins/assistant_hub` 把入口收进
> 左侧栏「插件扩展」区（`sidebar_group="custom"`，不要 `primary_entry` 和
> `hide_sidebar`），点开时由 full 卡显隐事件挂可关闭的临时 tab。

### 10.1 推荐写法：primary_entry 声明式（一处注册、多处分发）

在 `register_floating_card` 的 metadata 里声明 `primary_entry`，框架自动派生
标题栏 tab 并生成点击回调（已可见则忽略、否则唤出），插件零回调样板：

```python
CARD_ID = "my_feature"  # 派生 tab 的 tab_id = card_id（共用同一命名空间）


def register_ui(registry) -> None:
    # 热重载兼容：清理 ui_plugin_my_feature.* 旧子模块（略，见 §4.2）

    registry.register_floating_card(
        plugin_name=PLUGIN_NAME,
        card_id=CARD_ID,
        widget_class=MyCardWidget,      # QWidget 子类，占满内容区
        container="full",
        title="我的功能",
        default_visible=False,
        metadata={
            "icon_dark": str(icons_dir / "icon.svg"),
            "icon_light": str(icons_dir / "icon_light.svg"),
            "hide_sidebar": True,  # 入口只有标题栏 tab，侧边栏不重复列出
            # 全窗口卡判据在 container="full" 本身；full_card=True 是全仓零消费方遗留键，勿写
            # 主入口声明：框架自动派生标题栏 tab（label 缺省用卡 title）
            "primary_entry": {"kind": "titlebar", "label": "我的功能", "priority": 0},
        },
    )
```

侧栏入口同理：`"primary_entry": "sidebar"`（或 dict 带 kind），框架派生侧栏项，
回调语义为 toggle（已显示则关闭、未显示则打开，对齐侧栏开关直觉）。

也可分开注册：`register_titlebar_tab(..., card_id=CARD_ID)` /
`register_sidebar_item(..., card_id=CARD_ID)`，效果等同，适合 tab 与卡不在同一处
注册的场景。允许先注册 tab 后注册卡的顺序（card_id 暂未注册仅告警不阻断）。

### 10.2 兼容旧写法（手写 on_click）

`register_titlebar_tab(on_click=...)` / `register_sidebar_item(on_click=...)` 仍完全
兼容；与 `card_id` 同传时 `on_click` 优先。存量插件不必急着迁移，新代码一律用声明式。

### 10.3 踩坑记录（来自 agent_trace 实战，声明式已由框架承载）

- 手写回调不能用 `card_manager.show_card`：插件卡实例是懒创建的，`show_card` 在
  `card_widget is None` 处**静默 return**。框架生成的回调内部走
  `_show_floating_card`（懒创建 + 宿主解析 + 可见性检查单点承载），用声明式可绕开此坑。
- `register_titlebar_tab` 的 `icon_path` **无主题感知**（CustomTabButton 单一路径渲染，
  不像 register_input_button 有 icon_light_path），深色主题下深色描边图标会不可见。
  **纯文字 label 更安全**；确要图标则给浅色线条 SVG 并实测深浅两主题。
- Tab 模式宿主是 TabManagerWindow（不是 MainWidget）：框架回调内部已做宿主解析
  （Tab 全局容器 / 单窗口回退），手写回调时注意别遍历单个 main_widget 的 card_manager。
- 语义差异（框架已按语义分流）：tab 点击 = 已可见忽略不关闭（「切到该页」直觉）；
  侧栏点击 = toggle（「开关」直觉，right 容器卡沿用「再点关闭页签并收起工作台」）。
  先 `card_manager.is_card_visible(CARD_ID, window_id)` 判断。

### 10.3 验证清单

```
1. tab 出现在标题栏，label 正确？              → register_titlebar_tab
2. 点击能打开 full 卡？再点 × 能关闭？         → toggle_floating_card（非 show_card！）
3. Tab 模式（多窗口）下点击仍正常？            → 宿主解析走 registry
4. 深浅主题下 tab 文字/图标都可见？            → 纯文字最稳
5. 已可见时点 tab 不闪退？                     → is_card_visible 前置判断
6. 热重载后 tab 与卡片均正常？                 → sys.modules 前缀清理
```

> 完整验证清单见 `checklist.md §14.1`。

---

## 十一、标题栏常驻 tab 配套列表

参考实现：[`examples/titlebar-list/`](../examples/titlebar-list/)，会议纪要列表示例。适用于点击顶部常驻 tab 后，在左侧会话列表区域显示插件自己的列表；点击内置「对话」tab 返回对话。

```python
registry.register_titlebar_list(
    plugin_name="meeting-notes-example",
    tab_id="meeting-notes-example",
    label="\u4f1a\u8bae\u7eaa\u8981",
    widget_factory=lambda parent, context: MeetingNotesList(parent, context),
)
```

- `widget_factory(parent, context)` 首次选中时惰性调用，必须返回 `QWidget`。
- 宿主会缓存 widget，热重载和插件卸载时销毁旧实例。
- context 包含 `tab_id`、`list_id`、`panel`、`main_widget`、`window_id`、`services` 和 `capabilities`。
- 宿主隐藏「新建对话」，将账户栏上方的会话列表区域交给 widget。可实现 `set_compact(bool)` 自绘折叠窄栏，省略时宿主显示插件图标，点击展开原列表。
- 标题、行文字和选中态使用 context 的主题色，在 `refresh_style()` 中用 `context["context_provider"]()` 读取最新值。
- 传 `card_id` 绑定右侧详情卡片，或用 `on_click` 打开自定义页面。点击、命令及其快捷键共用页面激活入口；纯列表也有命令。创建工厂异常会记录插件名和堆栈，列表位置显示失败提示。
- 也支持既有 `register_titlebar_tab(..., list_factory=...)` 形式，新插件建议使用意图更清晰的 `register_titlebar_list`。

验证工厂仅调用一次、「对话」可回到原生列表、插件热重载会重建 widget，以及收起侧栏和工作区树模式下的显示。
