# -*- coding: utf-8 -*-
"""UI 槽位契约 — Region（区域）+ SlotEntry（条目）通用挂载模型

宿主（主程序或插件宿主）声明区域，插件向区域挂载条目。
新增 UI 槽位 = 宿主 declare_region + 消费 get_region_entries，无需改注册表 API。
"""

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

# ── 区域种类（字符串常量而非 Enum：允许宿主自定义扩展值）──
MENU = "menu"                # 菜单区域（右键菜单/下拉菜单，region_id 约定 "menu:<target>"）
LIST_ITEM = "list_item"      # 列表条目区域（侧边栏/会话列表）
TOOLBAR_BUTTON = "toolbar_button"  # 工具栏按钮区域（region_id 约定 "toolbar:<name>"）
PANEL = "panel"              # 面板容器区域（设置面板/卡片容器）
CONTENT = "content"          # 内容渲染区域（HTML 片段/widget 工厂）
BADGE = "badge"              # 徽标区域（页签/标题旁小圆标，region_id 约定 "badge:<target>"）

VALID_REGION_KINDS = frozenset({MENU, LIST_ITEM, TOOLBAR_BUTTON, PANEL, CONTENT, BADGE})


# BADGE 区域条目约定（region_id="workbench:tab" 挂到工作台页签）：
# - metadata["tab_id"]: 必填，徽标挂到哪个页签（对应 register_workbench_tab 的 page_id）
# - payload 三形态：
#     str            → 文本徽标（空串 = 移除）
#     QWidget        → 任意自定义 widget 直接挂载（文字右侧、关闭钮左侧）
#     Callable       → 无参工厂，主线程调用返回 QWidget（延迟构造）
# - metadata["tooltip"]: 可选悬停提示（仅文本徽标生效）
# 同 tab 多条目时 priority 最高者生效。


# 侧栏 / 标题栏条目行尾胶囊（不是 region，挂在注册 metadata 上）：
# - metadata["sidebar_badge"] 取值：
#     int / str                     → 胶囊文本（0 / "" / None = 不显示）
#     {"text": ..., "tooltip": ..., "tone": ..., "dot": ..., "color": ..., "bg": ...}
# - tone 预设色（默认 muted）：muted（灰）/ accent / success / warning / danger
# - dot=True → 只画一个小圆点，不显示文字（"有新内容"这类无计数的提示）
# - color / bg 可直接给 #rrggbb 覆盖 tone（仅该处生效）
# 宿主在 refresh_ui_plugins 与标题栏 tab 同步时读它；纯文本状态，改它不触发
# 控件重建（插件市场待更新计数每 30 分钟刷新一次，重建侧栏代价 500ms+）。

SIDEBAR_BADGE_TONES = ("muted", "accent", "success", "warning", "danger")


@dataclass(frozen=True)
class SidebarBadge:
    """行尾胶囊声明（宿主渲染成 QLabel 小胶囊）

    Attributes:
        text: 胶囊文本（dot=True 时忽略）
        tooltip: 悬停提示
        tone: 预设色名，见 SIDEBAR_BADGE_TONES
        dot: True = 只画圆点不显示文字
        color / bg: 直接指定的前景 / 背景（#rrggbb），空 = 用 tone
    """

    text: str = ""
    tooltip: str = ""
    tone: str = "muted"
    dot: bool = False
    color: str = ""
    bg: str = ""


def parse_sidebar_badge(metadata: Any) -> Optional[SidebarBadge]:
    """解析 metadata["sidebar_badge"] → SidebarBadge；无声明/不显示返回 None

    0 / 空串 / None 一律视为「不显示」，避免调用方各自判一遍假值。
    """
    if not isinstance(metadata, dict):
        return None
    raw = metadata.get("sidebar_badge")
    if raw is None:
        return None
    if isinstance(raw, dict):
        text = str(raw.get("text", "") or "").strip()
        tooltip = str(raw.get("tooltip", "") or "")
        tone = str(raw.get("tone", "muted") or "muted").strip().lower()
        dot = bool(raw.get("dot"))
        color = str(raw.get("color", "") or "").strip()
        bg = str(raw.get("bg", "") or "").strip()
    else:
        text, tooltip, tone, dot, color, bg = str(raw).strip(), "", "muted", False, "", ""
    if tone not in SIDEBAR_BADGE_TONES:
        tone = "muted"
    if dot:
        if not (color or bg or tone != "muted"):
            tone = "accent"  # 纯圆点默认用强调色，灰点在浅底上几乎看不见
        return SidebarBadge("", tooltip, tone, True, color, bg)
    if text in ("", "0"):
        return None
    return SidebarBadge(text, tooltip, tone, False, color, bg)


@dataclass(frozen=True)
class SlotEntry:
    """区域条目 — 插件挂载到某区域的单个 UI 单元

    Attributes:
        entry_id: 条目唯一 ID（region 内唯一；同 id 高 priority 覆盖低者）
        plugin_name: 所属插件名（unload 时按此清理）
        region_id: 所属区域 ID
        priority: 排序权重（大者在前）；同 id 覆盖判定也用它
        payload: 条目负载 — 由区域 kind 约定结构（dict/Info 对象/回调等）
        metadata: 附加元数据（图标路径、分组、可见性等）
    """

    entry_id: str
    plugin_name: str
    region_id: str
    priority: int = 0
    payload: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)
