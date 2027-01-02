# -*- coding: utf-8 -*-
"""UI 插件注册表 — 管理 UI 组件（content renderer / message factory / floating card）

单例模式，与 AgentManager/MemoryManagerCore 一致。
插件在 register_ui 入口通过 ui.slots 绑定前端组件。
"""

import functools
import inspect
import json
import os
import re
import stat
import threading
import weakref
from dataclasses import dataclass, field
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from loguru import logger

from .utils import project_changed

if TYPE_CHECKING:
    from .dependencies import command_parser
    CommandType = command_parser.CommandType  # noqa: F401

# re-export：让 `from plugins.qt_frontend.ui_plugin_registry import WorkspacePageInfo` 直接可用
from .contracts.ui_page import WorkspacePageInfo as WorkspacePageInfo  # noqa: E402,F401


# ═══════════════════════════════════════════════════════════════════════════
# 能力池：按插件名构建 / 投影 services
# ═══════════════════════════════════════════════════════════════════════════


def _create_floating_card(widget_class, parent):
    """构造中止时摘除已挂到容器的半成品卡片，避免旧标签信号继续运行。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QWidget

    existing = set(parent.children())
    try:
        return widget_class(parent=parent)
    except Exception as exc:
        # 工厂导入失败时没有卡片。构造中断时只撤走异常栈上的新实例，保留同期创建的其它子控件。
        partial = set()
        if not isinstance(widget_class, type):
            tb = exc.__traceback__
            while tb is not None:
                if tb.tb_frame.f_code.co_name == "__init__":
                    partial.add(id(tb.tb_frame.f_locals.get("self")))
                tb = tb.tb_next
        for widget in parent.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            matches = isinstance(widget, widget_class) if isinstance(widget_class, type) else id(widget) in partial
            if widget not in existing and matches:
                widget.hide()
                widget.setParent(None)
                QWidget.deleteLater(widget)
        raise


def _capabilities_for(plugin_name: str, win):
    """按插件名构建能力池；不可用时返回 None。"""
    if win is None:
        return None
    try:
        from drifox_zero.capabilities.bootstrap import ensure_registered
        from drifox_zero.capabilities.registry import CapabilityRegistry

        ensure_registered("ui")
        return CapabilityRegistry.get_instance().build_pool(
            surface="ui", host=win, plugin=plugin_name
        )
    except Exception as e:
        logger.warning(f"[UIPluginRegistry] 插件 {plugin_name} 能力池构建失败: {e}")
        return None


def _services_for(plugin_name: str, pool) -> dict:
    """与回调共用同一授权快照。建池失败时不向插件注入窗口的完整服务。"""
    if pool is None:
        return {}
    try:
        return project_services(pool)
    except Exception as e:
        logger.warning(f"[UIPluginRegistry] 插件 {plugin_name} services 投影失败: {e}")
        return {}


# 各 surface 的投影键表：进程首次遇到某 surface 时按口径
# CATALOG.get(cap) is not None and surface in CATALOG[cap].surfaces
# 过滤 LEGACY_MAP 后冻结为 tuple（顺序即 LEGACY_MAP 顺序）。只缓存 (old, cap)
# 键对、不缓存任何能力值：pool.legacy(old, cap) 与 "cap in pool" 仍每次调用。
_UI_LEGACY_PROJECTION: Dict[str, tuple] = {}


def project_services(pool, surface: str = "ui") -> dict:
    """把能力池投影成旧 services 字典（唯一投影实现，主程序各处共用）。"""
    from drifox_zero.capabilities.catalog import CATALOG, LEGACY_MAP

    keys = _UI_LEGACY_PROJECTION.get(surface)
    if keys is None:
        # 首次遇到该 surface 时冻结键表；同 surface 后续调用直接复用，
        # 消除每次调用的重复静态过滤。键表口径与 tool_resources 同源。
        keys = tuple(
            (old, cap)
            for old, cap in LEGACY_MAP.items()
            if CATALOG.get(cap) is not None
            and surface in CATALOG[cap].surfaces
        )
        _UI_LEGACY_PROJECTION[surface] = keys
    return {
        old: pool.legacy(old, cap)
        for old, cap in keys
        if cap in pool
    }


def callback_context(plugin_name: str, win, extra: dict) -> dict:
    """回调类入口的上下文（输入按钮 / 侧栏项 / 标题栏 tab）。

    与 ``_build_card_context`` 同源：按插件名构建能力池并投影 services，
    避免这三条路径拿到未裁剪的全量服务面。
    """
    ctx = dict(extra or {})
    ctx["plugin_name"] = plugin_name
    if win is None:
        return ctx
    ctx["main_widget"] = win
    ctx["window_id"] = getattr(win, "_window_id", None)
    # 统一会话架构：会话作用域键（session_id 为权威 scope；window_id 过渡期保留）
    try:
        _sm = getattr(win, "session_manager", None)
        _sess = _sm.get_current_session() if _sm is not None else None
        ctx["session_id"] = str(getattr(_sess, "session_id", "") or "") if _sess is not None else ""
    except Exception:
        ctx["session_id"] = ""
    # 同 _build_card_context：登记插件 → 窗口绑定，供无 ctx 的后台调用解析 host
    from .dependencies import extensions_capabilities

    extensions_capabilities.note_host(plugin_name, win)
    pool = _capabilities_for(plugin_name, win)
    if pool is not None:
        ctx["capabilities"] = pool
    else:
        ctx.pop("capabilities", None)
    ctx["services"] = _services_for(plugin_name, pool)
    return ctx


# ═══════════════════════════════════════════════════════════════════════════
# UI 命令快捷键持久化（user-custom/shortcuts.json）
# ═══════════════════════════════════════════════════════════════════════════
# Why 不走 user-custom/commands/*.md 兜底：UI 插件命令名常带冒号
# （如 quick-screenshot:quick-screenshot），写 md 时文件名安全化（: → __），
# 重启后 md 以 stem 注册成孤儿命令，快捷键落不到 UI 命令上。
# 改存名字原样的 JSON 映射，_apply_ui_command 时查表带入 shortcut。
# 注销 UI 命令时映射保留：插件重装后快捷键自动恢复。

_UI_SHORTCUTS_REL = Path("plugins/user-custom/shortcuts.json")
_shortcuts_cache: Optional[Dict[str, str]] = None


def _get_ui_shortcuts_file() -> Path:
    from .dependencies import base_paths

    return base_paths.get_app_data_dir() / _UI_SHORTCUTS_REL


_shortcut_lock = threading.RLock()


def _read_shortcuts(path: Path) -> tuple[bytes | None, dict[str, str]]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, {}
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or not all(isinstance(value, str) for value in data.values()):
        raise ValueError("快捷键配置需要命令名和按键组成的映射")
    return raw, data


def load_ui_command_shortcuts() -> Dict[str, str]:
    """失败时不缓存空映射，修复文件后允许重新加载。"""
    global _shortcuts_cache
    with _shortcut_lock:
        if _shortcuts_cache is None:
            try:
                _, _shortcuts_cache = _read_shortcuts(_get_ui_shortcuts_file())
            except (OSError, ValueError) as exc:
                logger.warning(f"[UIPluginRegistry] 无法读取快捷键配置: {exc}")
                return {}
        return dict(_shortcuts_cache)


def update_ui_command_shortcuts(changes: dict[str, str | None], *, migrating: bool = False) -> bool:
    """一次提交整组改绑。空字符串显式禁用默认键，None 恢复默认键。"""
    import tempfile

    global _shortcuts_cache
    with _shortcut_lock:
        path = _get_ui_shortcuts_file()
        pending = None
        try:
            original, mapping = _read_shortcuts(path)
            if migrating and any(mapping.get(key) != (_shortcuts_cache or {}).get(key) for key in changes):
                _shortcuts_cache = mapping
                return False
            for key, value in changes.items():
                if value is None:
                    mapping.pop(key, None)
                elif isinstance(value, str):
                    mapping[key] = value
                else:
                    raise ValueError("快捷键必须是字符串")
            path.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps(mapping, indent=2, ensure_ascii=False).encode("utf-8")
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                pending = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if _read_shortcuts(path)[0] != original:
                raise OSError("写入期间快捷键配置再次变化，请重试")
            os.replace(pending, path)
            pending = None
            _shortcuts_cache = mapping
            return True
        except (OSError, ValueError) as exc:
            _shortcuts_cache = None
            logger.error(f"[UIPluginRegistry] 快捷键配置保存失败: {exc}")
            return False
        finally:
            if pending is not None:
                try:
                    pending.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning(f"[UIPluginRegistry] 临时文件清理失败: {exc}")


def save_ui_command_shortcut(name: str, shortcut: str) -> bool:
    """单条写入沿用原契约，空串表示移除覆盖。"""
    return update_ui_command_shortcuts({name: shortcut or None})


# ═══════════════════════════════════════════════════════════════════════════
# UI 扩展点槽位声明表（数据驱动，取代散落的硬编码分支）
# ═══════════════════════════════════════════════════════════════════════════
# 背景：早期每加一个 UI 扩展点，就要在卸载判据、热重载门控等多处补硬编码分支。
# 这里改成声明式：一个槽位 = 一行 ``declare_slot``（取值器 + 归属解析器 + 视图域）。
#
# 分层（关键：只有**视图域**是硬概念，**槽位**是数据）：
#   ┌ 槽位 slot_id ────────┐        ┌ 视图域 scope ──────────┐
#   │ content_renderer     │──┐     │ input_area  输入区按钮  │
#   │ input_button         │──┼────▶│ welcome     欢迎卡片    │
#   │ welcome_tab          │──┤     │ workbench   工作台页    │
#   │ workbench_tab        │──┤     │ messages    消息区重绘  │
#   │ … 新增扩展点在此追加  │──┘     │ command     命令面板    │
#   └──────────────────────┘        │ hotkey      全局热键    │
#                                   │ system_cards 系统卡片   │
#                                   └────────────────────────┘
# 视图域 = 界面上真实存在的渲染位置，数量少且长期稳定；
# 槽位 = 插件能挂载的扩展点，会随功能演进而增加。
#
# ★ 新增一个 UI 扩展点只需做一件事：在文件末尾的 ``_declare_builtin_slots()``
#   里追加一条 ``declare_slot(...)``（槽位名 + 从注册表取条目的取值器 + 归属
#   的视图域）。``_has_any_registration`` 与 ``get_plugin_ui_slots`` 均由声明表
#   自动驱动，无需改动。
#
# ⚠️ 本表**不用于热重载门控**（2026-09 教训）：曾用「卸前 ∪ 装后」槽位快照推导
#   该刷哪些视图域，但热重载是异步广播 + 多入口 + 可重入的，跨调用的可变快照
#   必然与真实时序错位 —— 表现为「有时刷新、有时不刷、卸载后残留旧实例」。
#   现在门控一律**无状态**：容器只能依据「此刻注册表 / 此刻已挂载实例」判断，
#   见 ``WorkbenchPanel.sync_plugin_pages(force_plugin=...)``。
#   声明表保留为纯查询与诊断用途。

# ── 视图域：界面渲染位置（稳定，新增扩展点一般不需要动这里）──
SCOPE_INPUT_AREA = "input_area"  # 输入区胶囊上的插件按钮
SCOPE_WELCOME = "welcome"  # 欢迎卡片（QWebEngineView，重建代价最高）
SCOPE_WORKBENCH = "workbench"  # 右侧工作台插件页
SCOPE_MESSAGES = "messages"  # 已渲染消息的 custom / fence / tag 块
SCOPE_COMMAND = "command"  # 命令面板 + 快捷键
SCOPE_HOTKEY = "hotkey"  # 全局热键（托盘 toggle-window 等）
SCOPE_SYSTEM_CARDS = "system_cards"  # 系统卡片容器（浮动卡所在的输入区恢复）


def _owner_of(entry: Any) -> str:
    """默认归属解析：条目自身带 plugin_name（绝大多数 info dataclass）

    例外容器（元素为 tuple，如 _services / _ui_modules）在声明时单独传 owner。
    """
    return getattr(entry, "plugin_name", "") or ""


@dataclass(frozen=True)
class SlotDecl:
    """一个 UI 扩展点槽位的声明（数据驱动，取代散落的硬编码分支）

    Attributes:
        slot_id: 槽位标识，通常与 register_* 方法名对应（register_input_button
            → ``input_button``）。仅用于日志与调试，不参与任何 if 分支。
        entries: ``(registry) -> Iterable[(key, entry)]``，枚举该槽位当前全部
            条目。dict 容器用 ``.items()``，list 容器用 ``enumerate``。延迟求值
            （lambda 内访问 registry 私有属性），故声明可写在类定义之前。
        owner: ``(entry) -> plugin_name``，从条目解析所属插件名。
        scopes: 该槽位命中时需要刷新的视图域集合。**空集表示未归类** →
            溯源结果判为「未知」，调用方回退全量刷新（安全侧）。
    """

    slot_id: str
    entries: Callable[[Any], Iterable[Tuple[Any, Any]]]
    owner: Callable[[Any], str] = _owner_of
    scopes: frozenset = frozenset()

    def plugin_keys(self, registry: Any, plugin_name: str) -> List[Any]:
        """该插件在此槽位占用的条目 key 列表（如工作台 page_id 列表）"""
        if not plugin_name:
            return []
        try:
            return [k for k, e in self.entries(registry) if self.owner(e) == plugin_name]
        except Exception:  # noqa: BLE001
            return []

    def has_plugin(self, registry: Any, plugin_name: str) -> bool:
        """该插件是否占用了此槽位"""
        if not plugin_name:
            return False
        try:
            return any(self.owner(e) == plugin_name for _k, e in self.entries(registry))
        except Exception:  # noqa: BLE001
            return False


# 槽位声明总表：{slot_id: SlotDecl}。新增扩展点 → 往里加一条即可。
UI_SLOT_DECLS: Dict[str, SlotDecl] = {}


def declare_slot(
    slot_id: str,
    entries: Callable[[Any], Iterable[Tuple[Any, Any]]],
    *,
    owner: Optional[Callable[[Any], str]] = None,
    scopes: Iterable[str] = (),
) -> None:
    """声明一个 UI 扩展点槽位（幂等；重复声明以最后一条为准）

    Args:
        slot_id: 槽位标识
        entries: 取值器，返回 ``(key, entry)`` 迭代
        owner: 归属解析器，缺省取 entry.plugin_name
        scopes: 命中该槽位时要刷新的视图域；留空表示暂未归类（回退全量刷新）
    """
    UI_SLOT_DECLS[slot_id] = SlotDecl(
        slot_id=slot_id,
        entries=entries,
        owner=owner or _owner_of,
        scopes=frozenset(scopes),
    )


@dataclass(frozen=True)
class ContentRendererInfo:
    """自定义内容块渲染器

    Attributes:
        plugin_name: 所属插件名
        type_name: 内容块类型名（用于 content 中的 custom_type 字段）
        render_func: 渲染函数，签名 (data: dict, context) -> str(HTML)
        priority: 优先级（同 type_name 时高者覆盖低者）
        metadata: 附加元数据
    """

    plugin_name: str
    type_name: str
    render_func: Callable[[Dict[str, Any], Optional[Any]], str]
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TagRendererInfo:
    """消息文本内联标签渲染器

    LLM 输出文本中的 <tag>...</tag> 块（如 assistant_hub 人格的
    <mood> 内心独白），由插件注册渲染函数转成卡片 HTML 展示。
    未注册的 tag 保持默认行为（当作普通文本）。

    Attributes:
        plugin_name: 所属插件名
        tag_name: 标签名（小写；对应文本中的 <tag_name>...</tag_name>）
        render_func: 渲染函数，签名 (content: str, ctx: dict) -> str(HTML)。
                     content 为标签内文本；ctx 含 tag/completed/compact。
                     输出需双端兼容：QWebEngineView（全 HTML/CSS）与
                     QLabel 富文本（QTextDocument 子集，无 border-radius/flex，
                     卡片建议单格 <table> 写法）。
        priority: 优先级（同 tag_name 时高者覆盖低者）
        metadata: 附加元数据
    """

    plugin_name: str
    tag_name: str
    render_func: Callable[[str, Dict[str, Any]], str]
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FenceRendererInfo:
    """消息正文 fence 代码块渲染器

    让插件注册一种 ```<lang> fence 的渲染方式。宿主内置的 echarts / mermaid /
    svg / html **不迁移**（它们是协议的参考实现），且同名时内置优先——插件
    无法劫持内置类型。

    Attributes:
        plugin_name: 所属插件名
        lang: fence 语言标记（小写规范化）
        render_func: 渲染函数，签名 (code: str, ctx: dict) -> str(HTML 片段)。
                     ctx 含 theme_is_dark / card_id / window_id / message_id /
                     fence_index。须为纯函数（在后台渲染线程调用，禁止触碰
                     Qt widget）。
        streaming_placeholder: 流式半截 fence 的占位；str 或
                     callable(半截源码) -> str。缺省用宿主的通用图表骨架。
        priority: 优先级（同 lang 时高者覆盖低者）
        assets: 相对插件根路径的资源声明，形如
                {"js": "ui/assets/fence/renderer.js", "css": "..."}。
                宿主按卡片实际用到的 fence 按需注入。
        bridge_permissions: 桥权限声明，取值见 FENCE_BRIDGE_PERMISSIONS。
                未声明的方法在页面中为 undefined。
        metadata: 附加元数据
    """

    plugin_name: str
    lang: str
    render_func: Callable[[str, Dict[str, Any]], str]
    streaming_placeholder: Optional[Any] = None
    priority: int = 0
    assets: Dict[str, str] = field(default_factory=dict)
    bridge_permissions: Tuple[str, ...] = ()
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WelcomeTabInfo:
    """欢迎卡片插件 tab 注册信息

    Attributes:
        plugin_name: 所属插件名
        mode_key: tab 唯一标识（同时用作 welcome mode 值）
        label: tab 显示文本
        render_func: 渲染函数，签名 (context: dict) -> str(HTML 片段)
        priority: 优先级（同 mode_key 时高者覆盖低者）
        metadata: 附加元数据
    """

    plugin_name: str
    mode_key: str
    label: str
    render_func: Callable[[Dict[str, Any]], str]
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WelcomeActionInfo:
    """欢迎卡片插件点击动作注册信息

    欢迎卡片 HTML 内的 .context-tag 元素携带自定义 data-type 时，主程序
    handle_recommended_question 把未知 action 派发到此处注册的 handler，
    让欢迎 tab 插件能实现自定义交互（如 marketplace-recommend 的点击安装）。

    Attributes:
        plugin_name: 所属插件名
        action: 动作名（与 .context-tag 的 data-type 一致）
        handler: 回调，签名 (content: str, ctx: dict) -> None；
                 ctx 含 window_id / main_widget 等窗口上下文
        metadata: 附加元数据
    """

    plugin_name: str
    action: str
    handler: Callable[[str, Dict[str, Any]], None]
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class IdentityProviderInfo:
    """消息身份提供者注册信息（name / avatar 两条独立通道）

    主程序渲染每条消息时按优先级询问插件：「这条消息是谁发的、用什么头像」。
    两条通道各自独立解析，插件可只提供其中之一（另一个回落下一优先级/内置默认）。

    Attributes:
        plugin_name: 所属插件名
        provider_id: 提供者唯一标识
        resolve_func: 解析回调 ``(ctx: dict) -> str``，返回空串表示未提供；
                      ctx 含 role / session_id / team_agent / window_id
        priority: 优先级（高者先问）
        metadata: 附加元数据
    """

    plugin_name: str
    provider_id: str
    resolve_func: Callable[[Dict[str, Any]], str]
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MentionProviderInfo:
    """输入框 @ 提及条目提供者注册信息

    提供者向 @ 卡片顶部贡献「非文件」类提及条目（如 assistant_hub 的
    智能体角色）。主程序 file_mention_card 只负责渲染与选中，选中后的
    语义行为（临时切换助手等）由 on_selected 接手。

    Attributes:
        plugin_name: 所属插件名
        provider_id: 提供者唯一标识
        list_func: 条目提供回调 list_func() -> List[dict]，每项含：
                   key(str 唯一键) / name(str 显示名) / description(str 描述，可空)
                   / icon_path(str 头像路径，可空) / color(str 主色，可空)
        on_selected: 选中回调 (entry: dict, ctx: dict) -> None；
                     entry 为 list_func 返回的单项，ctx 含 window_id / main_widget /
                     session_id（当前会话，可能为空）
        metadata: 附加元数据
    """

    plugin_name: str
    provider_id: str
    list_func: Callable[[], List[Dict[str, Any]]]
    on_selected: Optional[Callable[[Dict[str, Any], Dict[str, Any]], None]] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MessageFactoryInfo:
    """消息元素工厂

    Attributes:
        plugin_name: 所属插件名
        name: 工厂名（用于调试）
        condition_func: 判断消息是否由此工厂处理 (message: dict) -> bool
        factory_func: 创建 widget  (message: dict, parent) -> QWidget
        priority: 优先级（高者优先尝试）
    """

    plugin_name: str
    name: str
    condition_func: Callable[[Dict[str, Any]], bool]
    factory_func: Callable[[Dict[str, Any], Any], Any]
    priority: int = 0


_CARD_POSITIONS = ("top", "bottom", "left", "right", "full", "completion")


@dataclass(frozen=True)
class FloatingCardInfo:
    """浮动卡片注册信息

    Attributes:
        plugin_name: 所属插件名
        card_id: 卡片唯一 ID（同时也是自动注册的命令名）
        widget_class: QWidget 子类
        container: 容器位置 "top" | "bottom" | "left" | "right" | "full" | "completion"
                  "completion" 与当前对话的命令、提及面板共用输入补全层
                  "full" 表示完整覆盖对话区（与系统配置卡片一致，走覆盖层）
        title: 卡片标题（用于命令列表显示）
        default_visible: 默认是否可见
        metadata: 附加元数据；支持 hide_sidebar=True（卡片不进 Tab 侧边栏
                  插件列表，仅经命令/输入按钮/代码弹出——如 autoloop 双卡）；
                  sidebar_group="custom"（内置插件也收进「插件扩展」弹窗，
                  不占侧栏常驻区——如快捷键管理/系统清理）
        context_provider: 可选，卡片专属上下文提供者。不传则使用全局 context_provider。
    """

    plugin_name: str
    card_id: str
    widget_class: type | Callable[..., Any]
    container: str
    title: str = ""
    default_visible: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)
    context_provider: Optional[Callable[[], Dict[str, Any]]] = None
    # 原生补全插件按草稿建实例。普通插件拖到同一位置仍沿用自身的实例和会话显隐记录。
    session_bound: bool = False


@dataclass(frozen=True)
class _DockedPlugin(FloatingCardInfo):
    """原页签移出工作台期间的临时挂载记录，不注册命令和插件入口。"""

    origin: str = ""
    source_id: str = ""
    owner_window: str = ""
    scope: Optional[str] = None


def _widget_alive(widget: Any) -> bool:
    """widget 是否存活（None / 已销毁 wrapper 均视为不存活）。"""
    if widget is None:
        return False
    try:
        import sip

        return not sip.isdeleted(widget)
    except Exception:
        return True

@dataclass(frozen=True)
class FileOpenerInfo:
    """本地文件打开接管项

    宿主在「用系统默认程序打开本地文件」之前先问一遍接管项：``can_open``
    命中即调 ``open``，返回 True 表示已接管（宿主不再走系统程序），False
    表示放弃接管、继续问下一家，最终全都没接才交系统默认程序。

    Attributes:
        plugin_name: 所属插件名
        opener_id: 插件内唯一 ID
        can_open: ``(path) -> bool``，能否接管该文件（须为纯判断，不产生副作用；
                  不要在后台线程调用（接管判定常需碰 Qt），宿主入口在主线程）
        open_file: ``(path) -> bool`` 或 ``(path, meta) -> bool``，实际接管
                  （主线程）；返回 True 表示已展示。meta 为可选的第二参：
                  宿主在 ``accepts_meta=True`` 时附带 ``{"tool_call_id", "diff",
                  "line", "tool_name"}``（编辑类工具点路径时带上差异），未声明
                  的旧接管项仍按单参调用，行为不变。
        priority: 同路径多插件可接管时高者优先（降序尝试）
        metadata: 附加元数据
        accepts_meta: 是否接受 ``open_file`` 的第二参 meta（默认 False = 单参）
    """

    plugin_name: str
    opener_id: str
    can_open: Callable[[str], bool]
    open_file: Callable[..., bool]
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)
    accepts_meta: bool = False

@dataclass(frozen=True)
class CardInlinePanelInfo:
    """消息卡片内嵌面板注册信息

    内嵌面板挂在 assistant 气泡布局末尾（正文与内联槽位面板之后，页脚之前），
    与浮动卡的区别：无独立容器/标题/命令，生命周期跟随卡片，由宿主在「新卡出现」
    时迁卡（旧卡摘除、新卡接管）。

    Attributes:
        plugin_name: 所属插件名
        panel_id: 面板唯一 ID
        widget_class: QWidget 子类，构造签名为 ``widget_class(parent)``
        order: 同卡多面板时的排布顺序（升序；缺省 100）
        metadata: 附加元数据
        history_loader: 会话重载时的历史数据提供者（见 ``register_card_inline_panel``）
    """

    plugin_name: str
    panel_id: str
    widget_class: type
    order: int = 100
    metadata: Dict[str, Any] = field(default_factory=dict)
    history_loader: Optional[Callable[..., Any]] = None
    title: str = ""
    icon: str = ""

@dataclass(frozen=True)
class TitlebarTabInfo:
    """标题栏常驻 tab 注册信息

    常驻 tab 显示在无边框窗口标题栏中央 tab 区（「聊天」tab 右侧），
    无 × 关闭钮；点击仅触发插件回调自展示，主程序不接管内容区。
    （full 容器卡片是「非常驻可关闭」tab，走事件同步动态增删，不经过本槽位。）

    Attributes:
        plugin_name: 所属插件名
        tab_id: tab 唯一 ID（与 full 卡片 card_id 共用标题栏 tab 命名空间，勿冲突）
        label: tab 显示文本
        icon_path: 图标资源路径（可选，按钮内左侧 14px）
        on_click: 点击回调（签名 () -> None），由插件自行决定展示方式；
                  card_id 声明式绑定时由框架生成，无需手写
        card_id: 声明式绑定浮动卡（一处注册、多处分发）。非空且未传 on_click 时
                 框架生成「已可见则忽略、否则唤出该卡」回调（tab 语义=切到该页，
                 再点不关闭）；与 on_click 同传时 on_click 优先
        priority: 优先级（同 tab_id 时高者覆盖低者）
        metadata: 附加元数据
    """

    plugin_name: str
    tab_id: str
    label: str
    icon_path: str = ""
    on_click: Optional[Callable[[], None]] = None
    card_id: str = ""
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


def _list_factory_accepts_context(factory: Callable[..., Any]) -> bool:
    """优先双参契约。只有签名明确只接受 parent 时才使用旧调用方式。"""
    try:
        signature = inspect.signature(factory)
    except (TypeError, ValueError):
        return True
    try:
        signature.bind(None, {})
        return True
    except TypeError:
        pass
    try:
        signature.bind(None)
        return False
    except TypeError:
        return True  # 无效签名在创建时记录原始调用异常


@dataclass(frozen=True)
class TitlebarListInfo:
    """标题栏常驻 tab 配套的左侧列表区域。

    插件注册后，点击对应的标题栏 tab 会把列表 widget 挂到当前
    会话列表所在区域。``widget_factory`` 接收 ``(parent, context)``，
    context 与其它 UI 回调一致，包含当前窗口、services 和 capabilities。
    """

    plugin_name: str
    tab_id: str
    widget_factory: Callable[..., Any]
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)
    accepts_context: bool = True
    label: str = ""
    icon_path: str = ""


@dataclass(frozen=True)
class TitlebarWidgetInfo:
    """标题栏内嵌 widget 槽位（slot 装配式，区别于点击型 titlebar_tab）

    窗口 build 时经 get_titlebar_widget(slot) 查询并用 widget_factory(host)
    创建实例（如 worktree-manager 的分支标签 slot="branch"）；
    插件缺失时槽位空置，宿主布局安全降级。

    Attributes:
        plugin_name: 所属插件名
        slot: 预定义槽位名（如 "branch"）
        widget_factory: (host) -> QWidget 工厂，widget 接口契约由槽位约定
        priority: 优先级（同 slot 时高者覆盖低者）
        metadata: 附加元数据
    """

    plugin_name: str
    slot: str
    widget_factory: Callable[[Any], Any]
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkbenchTabInfo:
    """右侧工作台页签注册信息

    插件通过本槽位向右侧工作台（WorkbenchPanel）注册新页签，与内置
    「产物 / 记忆」页签平级展示，避免插件内容挤进已有页签造成混乱。

    Attributes:
        plugin_name: 所属插件名
        page_id: 页签唯一 ID（同时用于 set_current_tab）
        label: 页签显示文本
        widget_class: 页签 widget 类（构造 parent + context，同 WorkspacePageInfo）
        priority: 优先级（同 page_id 时高者覆盖低者）
        metadata: 附加元数据
    """

    plugin_name: str
    page_id: str
    label: str
    widget_class: Any
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SidebarItemInfo:
    """侧边栏插件项注册信息（Phase D：与 floating card 解耦的独立扩展点）

    Attributes:
        plugin_name: 所属插件名
        item_id: 项唯一 ID
        label: 侧边栏显示文本
        icon_path: 图标路径（可选，缺省用 label 首字）
        group: 分组 "system"（系统组，在前）| "custom"（自定义组，在后）
        default_visible: 默认是否可见
        priority: 优先级（同 item_id 时高者覆盖低者）
        on_click: 点击回调，签名 (context: dict) -> None
        metadata: 附加元数据
    """

    plugin_name: str
    item_id: str
    label: str
    icon_path: str = ""
    group: str = "custom"
    default_visible: bool = True
    priority: int = 0
    on_click: Optional[Callable[[Dict[str, Any]], None]] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    card_id: str = ""


@dataclass(frozen=True)
class InputButtonInfo:
    """输入区插件按钮注册信息（Phase D）

    Attributes:
        plugin_name: 所属插件名
        button_id: 按钮唯一 ID
        icon_path: 图标路径（深色主题默认图标）
        icon_light_path: 浅色主题图标路径（可选，缺省回退 icon_path）
        tooltip: 悬停提示
        group: 分组（默认 "plugin"，用于与系统按钮分隔线区分）
        priority: 优先级（同 button_id 时高者覆盖低者）
        on_click: 点击回调，签名 (context: dict) -> None（context 含 window_id 等）
        on_right_click: 右键回调，签名同 on_click（可选；缺省时按钮右键无行为）
        metadata: 附加元数据
    """

    plugin_name: str
    button_id: str
    icon_path: str = ""
    icon_light_path: str = ""
    tooltip: str = ""
    group: str = "plugin"
    priority: int = 0
    on_click: Optional[Callable[[Dict[str, Any]], None]] = None
    on_right_click: Optional[Callable[[Dict[str, Any]], None]] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    position: str = "end"  # "start" | "before:<id>" | "after:<id>" | "end"（默认追加末尾）


@dataclass(frozen=True)
class FooterStatInfo:
    """消息卡片页脚左区信息项注册信息（吞吐量等统计数据由插件注入）

    Attributes:
        plugin_name: 所属插件名
        stat_id: 信息项唯一 ID
        provider: 取值回调，签名 (context: dict) -> Optional[dict]。
            context 含 window_id / main_widget / role / model_name / elapsed /
            token_usage / streaming / live_text / live_gen_s / live_text_delta 等
            （见 MessageCard._footer_stat_context）；返回 None 表示本条消息不显示，
            返回 {"text": str, "color": str(可选), "tooltip": str(可选)} 表示显示。

            streaming=True 时新增 ``live_text_delta``：**上次采样以来的新增片段**
            （``live_text`` 仍是本流累计原文，语义不变）。需要按拍算吞吐/token 的
            provider 应消费 delta 做增量累加，避免每拍对整段（可达数万字）重新
            编码 —— 耗时随流式长度线性增长。老 provider 不消费 delta 也完全兼容。
        priority: 优先级（同 stat_id 时高者覆盖低者；显示顺序同值按注册序）
        metadata: 可选 elide 在空间不足时缩写文本，on_click(ctx) 激活动作，
            tooltip_factory(ctx) 按需返回悬停内容 QWidget。ctx["select_model"]() 请求切换到本条消息的模型。
    """

    plugin_name: str
    stat_id: str
    provider: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FooterActionInfo:
    """消息卡片页脚右区 hover 按钮组注册信息（与内置分支/复制同排）

    Attributes:
        plugin_name: 所属插件名
        action_id: 按钮唯一 ID
        icon_path: 深色主题图标路径
        icon_light_path: 浅色主题图标路径（可选，缺省回退 icon_path）
        tooltip: 悬停提示
        on_click: 点击回调，签名 (context: dict) -> None（context 同 FooterStatInfo）
        priority: 优先级（同 action_id 时高者覆盖低者）
        role: 渲染侧角色 "assistant" | "user" | "both"（assistant=助手页脚按钮组；
              user=用户气泡底部操作行；both=两端都渲染）
        metadata: 附加元数据
    """

    plugin_name: str
    action_id: str
    icon_path: str = ""
    icon_light_path: str = ""
    tooltip: str = ""
    on_click: Optional[Callable[[Dict[str, Any]], None]] = None
    priority: int = 0
    role: str = "assistant"
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WindowInfo:
    """插件独立弹窗注册信息

    Attributes:
        plugin_name: 所属插件名
        window_id: 窗口唯一 ID（open_window/命令联动键）
        widget_class: QWidget 子类或创建窗口内容页的控件工厂
        title: 窗口标题（标题栏显示）
        icon_path: 标题栏图标路径（缺省用 DriFox 图标）
        width / height: 默认窗口几何
        min_width / min_height: 最小尺寸（0 = 不限制）
        context_provider: 可选上下文提供者（对齐 floating_card），
                          无参回调返回 dict；open_window 时写入窗口 context
        group: 左侧插件栏分组覆盖 "" | "system" | "custom"
               （空 = 跟随插件归属：系统插件常驻区、用户插件自定义区）
        metadata: 附加元数据
    """

    plugin_name: str
    window_id: str
    widget_class: type | Callable[..., Any]
    title: str = ""
    icon_path: str = ""
    width: int = 640
    height: int = 480
    min_width: int = 0
    min_height: int = 0
    context_provider: Optional[Callable[[], Dict[str, Any]]] = None
    group: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ContextMenuActionInfo:
    """右键菜单插件项注册信息（Phase D）

    Attributes:
        plugin_name: 所属插件名
        action_id: 菜单项唯一 ID（同 target 内唯一）
        target: 注入目标 "message_card"（消息卡片菜单）| "tab"（tab 标签菜单）
        label: 菜单显示文本
        action_func: 点击处理，签名 (context: dict) -> bool（False=处理完成关菜单）
        enabled_func: 可选置灰判断，签名 (context: dict) -> bool
        separator_before: 是否在本项前插入分隔线
        priority: 优先级（同 target+action_id 时高者覆盖低者）
        metadata: 附加元数据
    """

    plugin_name: str
    action_id: str
    target: str
    label: str
    action_func: Callable[[Dict[str, Any]], bool]
    enabled_func: Optional[Callable[[Dict[str, Any]], bool]] = None
    separator_before: bool = False
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SettingsCardInfo:
    """设置面板插件卡片注册信息（Phase D）

    Attributes:
        plugin_name: 所属插件名
        card_id: 卡片唯一 ID
        title: 卡片标题（分区内显示）
        widget_class: QWidget 子类（构造时无参，或支持 parent 参数）
        group: 分组（默认 "plugin"）
        priority: 优先级（同 card_id 时高者覆盖低者）
        metadata: 附加元数据
    """

    plugin_name: str
    card_id: str
    title: str
    widget_class: type
    group: str = "plugin"
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)
    section: str = "plugins"  # 挂载分区：plugins/llm/common/appearance/update（对应设置面板 tab）

@dataclass(frozen=True)
class SettingsTabInfo:
    """插件独立设置大 tab 注册信息（系统设置左侧导航的一级分页）

    适合复杂插件配置：插件提供完整 QWidget 页面，宿主只负责导航挂载与
    懒实例化；页面内部布局/滚动/主题由插件自主。

    Attributes:
        plugin_name: 所属插件名
        tab_id: 插件内唯一 ID（与 plugin_name 组成全局 key，防跨插件冲突）
        title: 导航显示名
        widget_class: QWidget 子类（构造支持 parent 参数）
        icon: 图标源（资源名字符串 / AppIcon 枚举；None 用默认应用图标）
        priority: 优先级（同 key 时高者覆盖低者；导航内按降序排列）
        metadata: 附加元数据
    """

    plugin_name: str
    tab_id: str
    title: str
    widget_class: type
    icon: Any = None
    priority: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class _DeferredLayoutResult:
    """原生用户布局的同步注册成功不代表延迟 mount 已成功。"""

    ok: bool = True


def _serialized(method):
    """同一注册表实例内的加载/卸载串行化

    load_plugin 与 unload_plugin 会改动注册表状态 + 清写 sys.modules，且卸载
    过程会调插件 unload_ui 回调（可能阻塞数秒）。安装路径与 watchfiles 热重载
    路径并发到达时，交错执行会出现「同一插件连续两次 Load 零 Unload」：旧模块
    的 unload_ui 从未执行，插件单例的 QTimer/线程/子进程永久泄漏（实测
    2026-09-11：进程内并存 3 套调度器，任务卡死后只能重启软件）。
    RLock 可重入：load_plugin 内部会调 unload_plugin。
    """

    @functools.wraps(method)
    def _wrapper(self, *args, **kwargs):
        from drifox_zero.capabilities.injection import defer_injections

        with defer_injections(), self._load_lock:
            result = method(self, *args, **kwargs)
        return result.ok if isinstance(result, _DeferredLayoutResult) else result

    return _wrapper


class UIPluginRegistry:
    """UI 插件注册表（单例）"""

    _instance: Optional["UIPluginRegistry"] = None

    def __init__(self):
        # 加载/卸载互斥锁（见模块级 _serialized）：防安装路径与热重载路径并发
        self._load_lock = threading.RLock()
        from .widgets.custom_refresh import CustomBlockRefresh

        self._custom_refresh = CustomBlockRefresh()
        self._content_renderers: Dict[str, ContentRendererInfo] = {}
        # 消息文本内联标签渲染器：{tag_name(小写): TagRendererInfo}
        self._tag_renderers: Dict[str, TagRendererInfo] = {}
        # 正文 fence 代码块渲染器：{lang(小写): FenceRendererInfo}
        self._fence_renderers: Dict[str, FenceRendererInfo] = {}
        # 已加载插件的根目录：{plugin_name: 目录绝对路径}
        # fence 渲染器的 assets 是相对插件根声明的，宿主注入时需按此解析。
        self._plugin_paths: Dict[str, str] = {}
        self._message_factories: List[MessageFactoryInfo] = []
        self._floating_cards: Dict[str, FloatingCardInfo] = {}
        # 插件注册的消息卡内嵌面板：{panel_id: CardInlinePanelInfo}
        self._card_inline_panels: Dict[str, CardInlinePanelInfo] = {}
        # 内嵌面板当前挂载的卡片（弱引用，避免阻止卡片回收）
        self._inline_panel_cards: Dict[str, Dict[tuple[str, str], Any]] = {}
        self._welcome_tabs: Dict[str, WelcomeTabInfo] = {}
        # 欢迎卡片插件点击动作：{action: WelcomeActionInfo}
        self._welcome_actions: Dict[str, WelcomeActionInfo] = {}
        # @ 提及条目提供者：{provider_id: MentionProviderInfo}
        self._mention_providers: Dict[str, MentionProviderInfo] = {}
        # 消息身份提供者（name / avatar 两条独立通道）
        self._identity_name_providers: List[IdentityProviderInfo] = []
        self._identity_avatar_providers: List[IdentityProviderInfo] = []
        # Phase D：四类新扩展点（键为 item_id/button_id/action_id/card_id）
        self._sidebar_items: Dict[str, SidebarItemInfo] = {}
        self._input_buttons: Dict[str, InputButtonInfo] = {}
        self._context_actions: Dict[str, ContextMenuActionInfo] = {}
        self._settings_cards: Dict[str, SettingsCardInfo] = {}
        # 本地文件打开接管项：{key("{plugin}:{opener_id}"): FileOpenerInfo}
        self._file_openers: Dict[str, FileOpenerInfo] = {}
        # 插件独立设置大 tab：{key("{plugin_name}:{tab_id}"): SettingsTabInfo}
        self._settings_tabs: Dict[str, SettingsTabInfo] = {}
        # 标题栏常驻 tab 槽位：{tab_id: TitlebarTabInfo}
        self._titlebar_tabs: Dict[str, TitlebarTabInfo] = {}
        self._titlebar_widgets: Dict[str, TitlebarWidgetInfo] = {}
        # 标题栏常驻 tab 配套的当前列表区域：{tab_id: TitlebarListInfo}
        self._titlebar_lists: Dict[str, TitlebarListInfo] = {}
        # 消息卡片页脚扩展点：左区信息项 + 右区 hover 按钮
        self._footer_stats: Dict[str, FooterStatInfo] = {}
        self._footer_cards = weakref.WeakSet()
        self._footer_refresh_pending = False
        self._footer_actions: Dict[str, FooterActionInfo] = {}
        # 插件独立弹窗：注册簿 + 已开实例 + 联动命令名
        self._windows: Dict[str, WindowInfo] = {}
        self._open_windows: Dict[str, Any] = {}  # {window_id: PluginWindow}
        self._detached_windows: Dict[str, Any] = {}  # 临时窗口，不注册额外插件入口
        self._window_command_names: Dict[str, str] = {}
        self._sync_directories: dict[str, tuple[str, Any]] = {}
        self._sync_files: dict[str, tuple[str, Any]] = {}
        self._services: Dict[str, tuple] = {}  # name -> (plugin_name, instance)
        # 右侧工作台页签槽位：{page_id: WorkbenchTabInfo}
        self._workbench_tabs: Dict[str, WorkbenchTabInfo] = {}
        self._pending_workbench_registration: Optional[bool] = None
        # right 容器卡片的工作区 tab 登记簿：{card_id: host_window_id}
        # ★ right 容器卡片不再挂对话区右侧停靠区，改挂工作台（WorkbenchPanel）
        #   动态 tab 页。此类卡片不走 CardManager（无互斥/堆叠需求，关闭即摘 tab），
        #   也不参与 per-tab 显隐投影（与产物/记忆页同为宿主级全局页）。
        self._workbench_card_tabs: Dict[str, str] = {}
        # 工作台卡片 tab 的 per-tab 打开集合：{scope(window_id): set(card_id)}
        # 切换对话标签页时按目标集合投影（open/close），实现各标签页工作区内容独立
        self._workbench_card_scopes: Dict[str, set] = {}
        # 主浮动卡片页签的当前标题（插件通过 window.workbench.update_tab 更新）
        self._card_tab_titles: Dict[str, str] = {}
        # 插件动态工作台页签（window.workbench.open_tab）：
        # key = f"plugin-tab:{plugin}:{tab_id}" → {plugin, tab_id, title, widget, on_close, scope, close_cb}
        self._plugin_tabs: Dict[str, Dict[str, Any]] = {}
        self._plugin_tab_owners: Dict[str, set] = {}
        # 动态页签 per-tab 打开集合（有序，恢复时保持打开顺序）：{scope: [key, ...]}
        self._plugin_tab_scopes: Dict[str, list] = {}
        self._plugin_tabs_mounted: set = set()
        # 只在启动命令同步创建首个前台页签时使用，不改变启动器的默认位置。
        self._launcher_drop: tuple[str, str, Any, Any] | None = None
        # 工作区页面槽（Phase G）：{page_id: WorkspacePageInfo}，页面级扩展
        self._workspace_pages: Dict[str, Any] = {}
        # 通用区域挂载模型（Phase E）：宿主声明区域 → 插件挂载条目
        # 结构 {region_id: {"kind": str, "entries": {entry_id: SlotEntry}}}
        self._regions: Dict[str, Dict[str, Any]] = {}
        self._slot_handles = {}
        # UI 模块槽（Phase F）：{module_id: [(plugin_name, priority, factory), ...]}
        # 多实现并存（system + 多个插件 override），胜者 = max(priority)
        self._ui_modules: Dict[str, list] = {}
        # 主程序内置区域（宿主在窗口装配时也可再声明，幂等）
        from .contracts.ui_slots import BADGE, LIST_ITEM, MENU, PANEL, TOOLBAR_BUTTON

        for rid, kind, desc in [
            ("sidebar", LIST_ITEM, "左侧边栏插件项"),
            ("toolbar:input", TOOLBAR_BUTTON, "输入区工具栏按钮"),
            (
                "toolbar:composer_tray",
                TOOLBAR_BUTTON,
                "输入框上沿托盘（payload=(host)->QWidget，metadata.scope 默认 welcome，可选 chat / all）",
            ),
            ("drawer:composer", PANEL, "输入框共享抽屉，payload 为控制器工厂，按优先级匹配"),
            ("menu:message_card", MENU, "消息卡片右键菜单"),
            ("menu:tab", MENU, "Tab 标签右键菜单"),
            ("menu:input_area", MENU, "输入框右键菜单"),
            ("workbench:tab", BADGE, "工作台页签徽标（metadata.tab_id 定位页签，payload=文本）"),
            ("settings:plugins", PANEL, "设置面板插件分区"),
            ("settings:llm", PANEL, "设置面板大模型分区插件卡"),
            ("settings:common", PANEL, "设置面板通用分区插件卡"),
            ("settings:appearance", PANEL, "设置面板外观分区插件卡"),
            ("settings:update", PANEL, "设置面板更新分区插件卡"),
        ]:
            self.declare_region(rid, kind, desc)
        self._loaded_plugins: set = set()
        self._main_widget: Optional[Any] = None  # 注入的主窗口引用（兼容旧代码，优先使用显式传参）
        self._card_widget_instances: Dict[str, Dict[str, Any]] = {}  # {window_id: {card_id: widget}} — per-window 隔离
        # 同一窗口复用输入框。只有当前会话的补全卡挂在窗口里，切走的控件保留编辑状态。
        self._completion_scope: dict[str, str] = {}
        self._parked_completions: dict[tuple[str, str], dict[str, tuple[Any, bool]]] = {}
        self._ui_command_names: set = set()  # 由 UI 插件注册的命令名集合
        # ★ UI 命令账本 {cmd_name: (description, handler, owner_plugin)}
        # 单一数据源：register_all_commands() 会清空 CommandManager 全部命令，
        # 之后只靠 re_register_all_commands() 重放恢复。这里集中登记**所有**具备
        # 「可打开界面」语义的 UI 扩展点（浮动卡 / 工作台页 / 工作区页），
        # 避免「只有浮动卡被重放、其余槽位命令被清空后永久消失」。
        self._ui_commands: Dict[str, tuple] = {}
        # 布局服务（desktop-studio）挂载产生的界面位置：{mount_id: {plugin_name, places}}
        # 由 Studio.mount 按调用插件登记，注销时移除；供插件位置清单聚合。
        self._layout_mounts: Dict[str, Dict[str, Any]] = {}
        # 账本中「确已写入 CommandManager」的命令名。区别于 _ui_commands：
        # 浮动卡遇到外部同名命令时会主动让位（只登记不接管），这类名字不在本
        # 集合中，卸载时也不得去删外部命令（保持「不误删他人同名命令」语义）。
        self._ui_applied_names: set = set()
        # 账本版本号：每次 UI 命令增删 +1。消费端（命令卡片等）缓存列表时
        # 比对该版本号即可判定「是否需要重建」——避免「卡片缓存建立早于插件
        # 加载完成」导致 UI 插件命令永久不出现（无需每次敲键都重扫磁盘）。
        self._ui_commands_version: int = 0
        # 浮动卡 card_id → 实际命令名（含命名空间前缀），卸载时按此反查，
        # 修复「card_id 无 ':' 但注册时被加了 plugin: 前缀 → 卸载注销错名残留」
        self._card_command_names: Dict[str, str] = {}
        # 工作台页 page_id → 实际命令名
        self._workbench_tab_command_names: Dict[str, str] = {}
        self._context_provider: Optional[Callable[[], Dict[str, Any]]] = None  # 向后兼容，单例上下文提供者
        # 多窗口隔离：每个窗口独立上下文提供者 (window_id → provider)
        self._context_providers: Dict[str, Callable[[], Dict[str, Any]]] = {}
        # 多窗口隔离：window_id → main_widget 映射，用于 unload 时正确清理容器
        self._window_main_widgets: Dict[str, Any] = {}
        # 欢迎卡片刷新 debounce：插件批量加载/卸载时合并为一次刷新，
        # 避免 N 个 welcome tab 插件逐个触发 N 次欢迎卡片重建（QWebEngineView
        # 每次 100-500ms 主线程占用）导致启动/热重载卡顿
        self._welcome_refresh_pending: bool = False
        # 本批次变更涉及的插件名（空串=未指定插件，全量口径）
        self._welcome_refresh_plugins: set[str] = set()
        # 热重载恢复队列：unload 时记录「卸载前可见」的浮动卡片 (plugin_name, window_id, card_id)，
        # 重新加载成功后在对应窗口按新 widget_class 重建并恢复显示（否则旧标签页中
        # 已打开的卡片只能等用户手动重开才看到新版）。
        # 条目按 plugin_name 作用域：仅被同插件的 load_plugin 消费——插件删除路径
        # （standalone unload，无后续 load）的过期条目不会泄漏给其他插件的加载。
        self._pending_card_restore: list[tuple[str, str, str]] = []
        # P2-2：UI 目录 mtime 签名（静默写入兑底轮询用）
        self._isolated_ui: dict = {}
        self._native_views: dict = {}
        self._ui_signatures: dict = {}
        self._signature_watch_started = False
        # ── 热重载槽位轨迹（精准刷新溯源）──
        # ── Tab 模式浮动卡片按标签页隔离（per-tab 可见集合）──
        # 卡片 widget 单实例挂 TabManagerWindow 全局容器；CardManager 的
        # GLOBAL 可见记录是「当前活跃标签页可见集合」的投影。切换标签时按
        # 目标标签页的记录 show/hide（走 CardManager 标准路径，互斥/容器
        # 展开/覆盖层切换自动生效）。
        # {tab_window_id: {card_id, ...}}
        self._tab_card_visibility: Dict[str, set] = {}
        # 当前投影的标签页 window_id（None 时按需解析活跃窗口）
        self._active_tab_scope: Optional[str] = None
        # 投影同步中标志：切换标签触发的 hide 不清除当前标签可见集合
        self._tab_sync_in_progress: bool = False
        # 项目 / 工作目录变更订阅（UI 插件可选协议 on_project_changed）
        self._subscribe_project_changed()
        # 主题变更订阅（UI 插件可选协议 refresh_style）
        self._subscribe_theme_changed()
        from .dependencies import base_events, event_bus

        event_bus().subscribe(base_events.EV_SESSION_BOUND, self._on_completion_session_bound)

    @classmethod
    def get_instance(cls) -> "UIPluginRegistry":
        if cls._instance is None:
            cls._instance = cls()
            # 主线程建 UIEventBus 的跨线程中转器：插件后台线程（采集 worker /
            # gateway loop / fetcher）publish 时才能回跳主线程派发。
            # QObject 线程亲和 = 创建线程，若等后台线程首次 publish 时才建，
            # relay 会绑到后台线程，QueuedConnection 投回去仍是后台线程。
            # 故必须在此处（主线程启动路径）建好。
            try:
                from .dependencies import event_bus

                event_bus().bind_relay()
            except Exception:
                # 无 GUI 环境（测试）：不 bind，publish 走同步直调
                pass
        return cls._instance

    # ── 项目 / 工作目录联动（UI 插件可选协议 on_project_changed） ──

    def _subscribe_project_changed(self) -> None:
        """订阅项目 / 工作目录变更：向可见浮动卡派发（幂等）"""
        if getattr(self, "_project_changed_subscribed", False):
            return
        try:
            from .dependencies import base_events, event_bus

            self._project_changed_subscribed = True
            event_bus().subscribe(base_events.EV_PROJECT_CHANGED, self._on_project_changed_event)
        except Exception as e:
            logger.warning(f"[UIPluginRegistry] 项目变更订阅失败: {e}")

    def _on_project_changed_event(self, payload: dict) -> None:
        """项目 / 工作目录变更：对可见且实现协议的浮动卡逐个派发

        - 不可见卡片不派发：再次显示时 ``CardManager.show_card()`` → 卡片
          ``show_card()`` 会重取 ctx（拉模型 provider），天然补刷
        - Tab 模式浮动卡挂 GLOBAL_WINDOW_ID、代表当前活跃窗口，故不做
          「卡片 window_id == payload window_id」的比较，只判活跃性
        """
        if not project_changed.is_active_window(payload.get("window_id", "")):
            return
        project = payload.get("project", "")
        workdir = payload.get("workdir", "")
        window_id = payload.get("window_id", "")
        for wid, instances in list(self._card_widget_instances.items()):
            for cid, widget in list(instances.items()):
                if getattr(self._floating_cards.get(cid), "session_bound", False):
                    # 历史加载先切工作目录再发布会话绑定，别把新项目派给尚未摘下的上一张卡。
                    mw = self._window_main_widgets.get(wid)
                    if self._completion_scope.get(wid) != self._completion_session_id(mw):
                        continue
                try:
                    if not widget.isVisible():
                        continue
                except RuntimeError:
                    continue  # C++ 对象已销毁
                project_changed.dispatch_project_changed(widget, project=project, workdir=workdir, window_id=window_id)

    # ── 主题变更联动（UI 插件可选协议 refresh_style） ──

    def _subscribe_theme_changed(self) -> None:
        """订阅主题变更：向全部已建浮动卡实例派发 refresh_style（幂等）

        与宿主 ``main_widget._apply_runtime_ui_settings`` 尾部的探测派发互补：
        - 宿主路径只刷当前窗口**可见**的卡；本路径全量（含隐藏卡、其他窗口、
          GLOBAL tab 卡）——隐藏卡在再次显示时不会自愈（样式是构造期固化），
          必须在主题切换时一并刷掉。
        - 派发方法名：refresh_style（统一约定）→ _apply_latest_theme 系（兼容旧）。
        """
        if getattr(self, "_theme_changed_subscribed", False):
            return
        try:
            from .dependencies import base_events, event_bus

            self._theme_changed_subscribed = True
            event_bus().subscribe(base_events.EV_THEME_CHANGED, self._on_theme_changed_event)
        except Exception as e:
            logger.warning(f"[UIPluginRegistry] 主题变更订阅失败: {e}")

    def _on_theme_changed_event(self, payload: dict) -> None:
        """主题变更：可见浮动卡立即刷，隐藏卡只置脏（显示时补刷）

        两条互补路径：
        1. ``refresh_style`` 系（约定）—— 卡片自己穷举重设各控件样式；
        2. ``replay_theme_qss``（兜底）—— 重放控件上登记过的 QSS 工厂，覆盖
           渲染期动态创建、未被 ``refresh_style`` 枚举到的控件（空态标签、
           分页按钮等）。旧插件没登记则空转，无副作用。

        [PERF] 可见性分流：卡片样式是构造期 f-string 固化的，隐藏卡在切换时
        刷了也看不见，却要付整棵子树 repolish（历史实测本派发单次 141ms）。
        隐藏卡改为 ``mark_theme_dirty`` 置脏，真正显示时由
        ``_show_floating_card`` / ``CardManager`` 路径的 ``ensure_theme_fresh``
        补刷——正确性由纪元比对保证，不靠插件自觉。
        """
        from time import perf_counter

        from .utils.theme_style import ensure_theme_fresh, mark_theme_dirty

        for _win_id, instances in list(self._card_widget_instances.items()):
            for _card_id, widget in list(instances.items()):
                try:
                    visible = bool(widget.isVisible())
                except RuntimeError:
                    continue  # C++ 对象已销毁
                if not visible:
                    mark_theme_dirty(widget)
                    continue
                _t0 = perf_counter()
                ensure_theme_fresh(widget)
                # [PERF] 慢卡打点：主题切换时整条 publish 是同步的，
                # 单卡几百 ms 就会让用户感知卡顿，必须能指名道姓
                _ms = (perf_counter() - _t0) * 1000
                if _ms >= 100:
                    logger.warning(
                        f"[UIPluginRegistry] 慢插件卡主题刷新: {type(widget).__name__} "
                        f"(card={_card_id}, win={_win_id}) = {_ms:.0f}ms"
                    )

    # ---- 内部注册表操作（Task 2 起填充）----

    def refresh_custom_blocks(self, plugin_name: str) -> None:
        """只刷新该插件现有和刚卸载的内容类型。空插件名代表全量通知。"""
        kinds = {key for key, info in self._content_renderers.items() if info.plugin_name == plugin_name}
        self._custom_refresh.request(kinds if plugin_name else {""})

    def get_content_renderer(self, type_name: str) -> Optional[ContentRendererInfo]:
        return self._content_renderers.get(type_name)

    def register_content_renderer(
        self,
        plugin_name: str,
        type_name: str,
        render_func: Callable[[Dict[str, Any], Optional[Any]], str],
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册自定义内容块渲染器

        Args:
            plugin_name: 所属插件名
            type_name: 内容块类型名
            render_func: 渲染函数
            priority: 优先级（同 type_name 时高者覆盖低者）
            metadata: 附加元数据
        """
        from loguru import logger

        if metadata is None:
            metadata = {}
        # P2-1：UI 回调 watchdog 包装（单次/滑窗超时 degrade → 连续熔断停用；
        # 重新注册即重置计数=修复恢复语义）
        try:
            from .utils import ui_callback_watchdog

            render_func = ui_callback_watchdog.wrap_ui_callback(plugin_name, f"content:{type_name}", render_func)
        except Exception:
            pass
        info = ContentRendererInfo(
            plugin_name=plugin_name,
            type_name=type_name,
            render_func=render_func,
            priority=priority,
            metadata=metadata,
        )
        existing = self._content_renderers.get(type_name)
        if existing is not None and existing.priority > priority:
            # 低优先级注册被忽略
            return
        if existing is not None and existing.plugin_name != plugin_name:
            logger.warning(
                f"[UIPluginRegistry] content renderer '{type_name}' 被插件 {plugin_name!r} 覆盖"
                f"（原注册方: {existing.plugin_name!r}, "
                f"priority {existing.priority} -> {priority}）"
            )
        self._content_renderers[type_name] = info

    def register_tag_renderer(
        self,
        plugin_name: str,
        tag_name: str,
        render_func: Callable[[str, Dict[str, Any]], str],
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册消息文本内联标签渲染器

        Args:
            plugin_name: 所属插件名
            tag_name: 标签名（自动转小写；对应文本中的 <tag_name>...</tag_name>）
            render_func: 渲染函数 (content: str, ctx: dict) -> str(HTML)，
                         需双端兼容 QLabel 富文本与 WebEngine；
                         ctx 含 tag/completed/compact。须为纯函数（可能在
                         后台渲染线程调用，禁止触碰 Qt widget）
            priority: 优先级（同 tag_name 时高者覆盖低者）
            metadata: 附加元数据
        """
        from loguru import logger

        if metadata is None:
            metadata = {}
        key = tag_name.strip().lower()
        if not key or not re.fullmatch(r"[a-z0-9_-]+", key):
            raise ValueError(f"invalid tag_name {tag_name!r}: must match [a-z0-9_-]+")
        # P2-1：UI 回调 watchdog 包装（同 content renderer 口径）
        try:
            from .utils import ui_callback_watchdog

            render_func = ui_callback_watchdog.wrap_ui_callback(plugin_name, f"tag:{key}", render_func)
        except Exception:
            pass
        info = TagRendererInfo(
            plugin_name=plugin_name,
            tag_name=key,
            render_func=render_func,
            priority=priority,
            metadata=metadata,
        )
        existing = self._tag_renderers.get(key)
        if existing is not None and existing.priority > priority:
            # 低优先级注册被忽略
            return
        if existing is not None and existing.plugin_name != plugin_name:
            logger.warning(
                f"[UIPluginRegistry] tag '{key}' 被插件 {plugin_name!r} 覆盖"
                f"（原注册方: {existing.plugin_name!r}, "
                f"priority {existing.priority} -> {priority}）"
            )
        self._tag_renderers[key] = info

    # fence 渲染器：允许的资源键与桥权限白名单
    FENCE_ASSET_KEYS = ("js", "css")
    FENCE_BRIDGE_PERMISSIONS = ("theme", "sendPrompt", "storage")
    # 内置 fence 保留名：这些 lang 在宿主渲染链中位于插件查询之后
    # （见 widgets/message_card.py 的 _render_code_block），一旦被插件注册，
    # 内置实现将永久失效 —— 插件可据此劫持全应用图表/HTML/SVG 渲染。
    # 注册表侧此前只校验 lang 字符正则，未落实该约束，此处补齐。
    RESERVED_FENCE_LANGS = frozenset({"echarts", "mermaid", "svg", "html", "widget"})
    # 单个 asset 文件上限（设计稿 §3 防呆）。插件合计上限由宿主注入时控。
    FENCE_ASSET_MAX_BYTES = 2 * 1024 * 1024

    def register_fence_renderer(
        self,
        plugin_name: str,
        lang: str,
        render_func: Callable[[str, Dict[str, Any]], str],
        streaming_placeholder: Optional[Any] = None,
        priority: int = 0,
        assets: Optional[Dict[str, str]] = None,
        bridge_permissions: Optional[Iterable[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册消息正文 fence 代码块渲染器。

        Args:
            plugin_name: 所属插件名
            lang: fence 语言标记（自动转小写）。与宿主内置 echarts / mermaid /
                  svg / html / widget 同名时内置优先，插件不会覆盖内置行为。
            render_func: (code, ctx) -> HTML 片段，须为纯函数（后台渲染线程调用）
            streaming_placeholder: 流式半截 fence 的占位（str 或 callable），
                           缺省用宿主的通用图表骨架
            priority: 同 lang 时高者覆盖低者
            assets: {"js": 相对插件根路径, "css": ...}。宿主按卡片实际用到的
                    fence 按需注入，未用到的插件不注入。
            bridge_permissions: 桥权限声明，取值 "theme" / "sendPrompt" /
                    "storage"。未声明的桥方法在页面中为 undefined。
            metadata: 附加元数据

        Raises:
            ValueError: lang 非法、assets 键非法或路径不安全、权限名未知
        """
        if metadata is None:
            metadata = {}
        key = lang.strip().lower()
        if not key or not re.fullmatch(r"[a-z0-9_+.-]+", key):
            raise ValueError(f"invalid fence lang {lang!r}: must match [a-z0-9_+.-]+")
        if key in self.RESERVED_FENCE_LANGS:
            raise ValueError(
                f"fence lang {key!r} 为宿主内置保留名，插件不可注册"
                f"（保留名: {sorted(self.RESERVED_FENCE_LANGS)}）"
            )

        safe_assets: Dict[str, str] = {}
        for akey, apath in (assets or {}).items():
            if akey not in self.FENCE_ASSET_KEYS:
                raise ValueError(f"invalid asset key {akey!r}: expected one of {self.FENCE_ASSET_KEYS}")
            if not isinstance(apath, str) or not apath:
                continue
            # 防呆：只接受插件根内的相对路径（体积校验由宿主注入时做，
            # registry 侧拿不到插件根目录）
            norm = apath.replace("\\", "/").lstrip("/")
            if not norm or norm.startswith("../") or "/../" in norm or os.path.isabs(apath):
                raise ValueError(f"unsafe asset path {apath!r}: must be relative to plugin root")
            safe_assets[akey] = norm

        perms: Tuple[str, ...] = tuple(bridge_permissions or ())
        unknown = [p for p in perms if p not in self.FENCE_BRIDGE_PERMISSIONS]
        if unknown:
            raise ValueError(
                f"unknown bridge_permissions {unknown}: expected subset of {list(self.FENCE_BRIDGE_PERMISSIONS)}"
            )

        info = FenceRendererInfo(
            plugin_name=plugin_name,
            lang=key,
            render_func=render_func,
            streaming_placeholder=streaming_placeholder,
            priority=priority,
            assets=safe_assets,
            bridge_permissions=perms,
            metadata=metadata,
        )
        existing = self._fence_renderers.get(key)
        if existing is not None and existing.priority > priority:
            # 低优先级注册被忽略（与 register_content_renderer / register_tag_renderer 同范式）
            return
        self._fence_renderers[key] = info

    def get_fence_renderer(self, lang: str) -> Optional[FenceRendererInfo]:
        """按 fence 语言标记取渲染器；未注册返回 None。

        宿主分发时先查表，命中走插件路径，未命中走内置硬编码链。
        """
        return self._fence_renderers.get((lang or "").strip().lower())

    def get_all_fence_renderers(self) -> Dict[str, FenceRendererInfo]:
        """返回全部已注册 fence 渲染器（副本）。

        宿主用它做按需注入扫描：只有卡片里真的出现了该 lang 的 fence，
        才把对应插件的 assets 注入这张卡片的骨架。
        """
        return dict(self._fence_renderers)

    def get_plugin_path(self, plugin_name: str) -> Optional[str]:
        """已加载插件的根目录绝对路径；未加载 / 未知插件返回 None。"""
        return self._plugin_paths.get(str(plugin_name))

    def resolve_fence_assets(self, plugin_name: str, assets: Dict[str, str]) -> Dict[str, str]:
        """把插件声明的 assets 相对路径解析为绝对路径（含三重校验）。

        校验项：① 键必须在 FENCE_ASSET_KEYS 内；② 解析后必须仍在插件根内
        （防路径穿越，注册时已挡一道，这里再挡一道——插件目录可能被外部改动）；
        ③ 文件存在且不超过 FENCE_ASSET_MAX_BYTES。

        任一条不满足就静默丢弃该条目（插件的一部分能力失效，但不影响卡片其余渲染）。
        """
        return {key: path for key, (path, _) in self.fence_asset_metadata(plugin_name, assets).items()}

    def fence_asset_metadata(self, plugin_name: str, assets: Dict[str, str]) -> Dict[str, tuple[str, int]]:
        """一次 stat 同时校验文件类型、大小并取得骨架缓存所需的修改时间。"""
        out: Dict[str, tuple[str, int]] = {}
        root = self._plugin_paths.get(str(plugin_name))
        if not root or not assets:
            return out
        root_norm = os.path.normpath(root)
        prefix = root_norm + os.sep
        for key, rel in assets.items():
            if key not in self.FENCE_ASSET_KEYS or not isinstance(rel, str) or not rel:
                continue
            try:
                path = os.path.normpath(os.path.join(root_norm, rel.replace("\\", "/")))
            except Exception:
                continue
            if not path.startswith(prefix):
                continue
            try:
                info = os.stat(path)
            except OSError, ValueError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_size <= self.FENCE_ASSET_MAX_BYTES:
                out[key] = (path, int(info.st_mtime))
        return out

    def get_tag_renderer(self, tag_name: str) -> Optional[TagRendererInfo]:
        """按标签名查询渲染器（未注册返回 None，调用方回退默认渲染）"""
        return self._tag_renderers.get(tag_name.strip().lower())

    def get_registered_tag_names(self) -> List[str]:
        """全部已注册标签名（小写）"""
        return list(self._tag_renderers.keys())

    def register_welcome_tab(
        self,
        plugin_name: str,
        mode_key: str,
        label: str,
        render_func: Callable[[Dict[str, Any]], str],
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册欢迎卡片插件 tab

        Args:
            plugin_name: 所属插件名
            mode_key: tab 唯一标识（同时用作 welcome mode 值，需避免与
                      系统内置 mode 冲突：sessions / projects）
            label: tab 显示文本（SegmentedWidget 上展示）
            render_func: 渲染函数，签名 (context: dict) -> str(HTML 片段)，
                         片段会拼进欢迎卡片 body 的 markdown 管线渲染
            priority: 优先级（同 mode_key 时高者覆盖低者）
            metadata: 附加元数据
        """
        if metadata is None:
            metadata = {}
        info = WelcomeTabInfo(
            plugin_name=plugin_name,
            mode_key=mode_key,
            label=label,
            render_func=render_func,
            priority=priority,
            metadata=metadata,
        )
        existing = self._welcome_tabs.get(mode_key)
        if existing is not None and existing.priority > priority:
            # 低优先级注册被忽略
            return
        self._welcome_tabs[mode_key] = info

    def get_welcome_tabs(self) -> Dict[str, WelcomeTabInfo]:
        """获取所有已注册的欢迎卡片插件 tab（插入序）"""
        return dict(self._welcome_tabs)

    def register_welcome_action(
        self,
        plugin_name: str,
        action: str,
        handler: Callable[[str, Dict[str, Any]], None],
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册欢迎卡片插件点击动作

        欢迎 tab HTML 中 .context-tag 的自定义 data-type 经
        handle_recommended_question 派发到此 handler（后注册覆盖先注册）。

        Args:
            plugin_name: 所属插件名
            action: 动作名（建议带插件前缀避免冲突，如 "mkr-install"）
            handler: 回调，签名 (content: str, ctx: dict) -> None
            metadata: 附加元数据
        """
        if metadata is None:
            metadata = {}
        self._welcome_actions[action] = WelcomeActionInfo(
            plugin_name=plugin_name,
            action=action,
            handler=handler,
            metadata=metadata,
        )

    def dispatch_welcome_action(self, action: str, content: str, ctx: Optional[Dict[str, Any]] = None) -> bool:
        """派发欢迎卡片点击动作到注册插件

        Args:
            action: 动作名（.context-tag 的 data-type）
            content: 内容（.context-tag 的 data-content）
            ctx: 窗口上下文（window_id / main_widget 等）

        Returns:
            True 已派发（action 有注册 handler）；False 无人处理
        """
        info = self._welcome_actions.get(action)
        if info is None:
            return False
        if ctx is None:
            ctx = {}
        info.handler(content, ctx)
        return True

    def register_identity_name_provider(
        self,
        plugin_name: str,
        provider_id: str,
        resolve_func: Callable[[Dict[str, Any]], str],
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册消息身份的「显示名」提供者。

        Args:
            plugin_name: 所属插件名
            provider_id: 提供者唯一标识（同 id 重复注册视为同一插件刷新，去重）
            resolve_func: 回调 ``(ctx) -> str``，返回空串/None 表示未提供。
                          ctx 含 role（user/assistant）/ session_id / team_agent / window_id。
                          ⚠️ 渲染期高频调用，须为纯函数、禁止 I/O 与阻塞
            priority: 优先级（高者先问）
            metadata: 附加元数据
        """
        self._register_identity_provider(
            self._identity_name_providers, plugin_name, provider_id, resolve_func, priority, metadata
        )

    def register_identity_avatar_provider(
        self,
        plugin_name: str,
        provider_id: str,
        resolve_func: Callable[[Dict[str, Any]], str],
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册消息身份的「头像」提供者。

        Args:
            resolve_func: 回调 ``(ctx) -> str``，返回头像**引用**：
                - 本地图片绝对路径
                - 内置图标引用（``builtin:drifox``）
                - 空串 → 渲染层用显示名派生色块 + 首字母
                其余约束同 ``register_identity_name_provider``
        """
        self._register_identity_provider(
            self._identity_avatar_providers, plugin_name, provider_id, resolve_func, priority, metadata
        )

    def _register_identity_provider(
        self,
        bucket: List[IdentityProviderInfo],
        plugin_name: str,
        provider_id: str,
        resolve_func: Callable[[Dict[str, Any]], str],
        priority: int,
        metadata: Optional[Dict[str, Any]],
    ) -> None:
        """身份 provider 通用注册（去重 + 按优先级排序）。"""
        try:
            from .utils import ui_callback_watchdog

            resolve_func = ui_callback_watchdog.wrap_ui_callback(plugin_name, f"identity:{provider_id}", resolve_func)
        except Exception:
            pass
        info = IdentityProviderInfo(
            plugin_name=plugin_name,
            provider_id=provider_id,
            resolve_func=resolve_func,
            priority=priority,
            metadata=metadata or {},
        )
        bucket[:] = [p for p in bucket if not (p.plugin_name == plugin_name and p.provider_id == provider_id)]
        bucket.append(info)
        bucket.sort(key=lambda p: -p.priority)

    def get_identity_name_providers(self) -> List[IdentityProviderInfo]:
        """全部身份显示名提供者（按优先级降序）"""
        return list(self._identity_name_providers)

    def get_identity_avatar_providers(self) -> List[IdentityProviderInfo]:
        """全部身份头像提供者（按优先级降序）"""
        return list(self._identity_avatar_providers)

    def register_mention_provider(
        self,
        plugin_name: str,
        provider_id: str,
        list_func: Callable[[], List[Dict[str, Any]]],
        on_selected: Optional[Callable[[Dict[str, Any], Dict[str, Any]], None]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册 @ 提及条目提供者（条目渲染在 @ 卡片顶部）

        Args:
            plugin_name: 所属插件名
            provider_id: 提供者唯一标识（重复注册覆盖）
            list_func: 条目提供回调，同步、主线程调用，禁止耗时 I/O
            on_selected: 选中回调 (entry, ctx)；ctx 含 window_id/main_widget/session_id
            metadata: 附加元数据
        """
        if metadata is None:
            metadata = {}
        self._mention_providers[provider_id] = MentionProviderInfo(
            plugin_name=plugin_name,
            provider_id=provider_id,
            list_func=list_func,
            on_selected=on_selected,
            metadata=metadata,
        )

    def get_mention_providers(self) -> List[MentionProviderInfo]:
        """获取所有 @ 提及条目提供者（插入序）"""
        return list(self._mention_providers.values())

    def dispatch_mention_selected(
        self, provider_id: str, entry: Dict[str, Any], ctx: Optional[Dict[str, Any]] = None
    ) -> bool:
        """派发 @ 提及条目选中事件到提供者插件

        Returns:
            True 已派发；False 无该 provider 或未注册选中回调
        """
        info = self._mention_providers.get(provider_id)
        if info is None or info.on_selected is None:
            return False
        info.on_selected(entry, ctx or {})
        return True

    def register_message_factory(
        self,
        plugin_name: str,
        name: str,
        condition_func: Callable[[Dict[str, Any]], bool],
        factory_func: Callable[[Dict[str, Any], Any], Any],
        priority: int = 0,
    ) -> None:
        """注册消息元素工厂

        Args:
            plugin_name: 所属插件名
            name: 工厂名（用于调试）
            condition_func: 判断消息是否由此工厂处理
            factory_func: 创建 widget  (message, parent) -> QWidget
            priority: 优先级（高者优先尝试）
        """
        self._message_factories.append(
            MessageFactoryInfo(
                plugin_name=plugin_name,
                name=name,
                condition_func=condition_func,
                factory_func=factory_func,
                priority=priority,
            )
        )

    # ── 消息卡内嵌面板（与浮动卡互补：无独立容器，随卡片迁卡） ──

    def register_card_inline_panel(
        self,
        plugin_name: str,
        panel_id: str,
        widget_class: type,
        order: int = 100,
        metadata: Optional[Dict[str, Any]] = None,
        history_loader: Optional[Callable[..., Any]] = None,
        *,
        title: str = "",
        icon: str = "",
    ) -> None:
        """注册消息卡片内嵌面板（同 panel_id 后注册覆盖）。

        面板实例由 MessageCard 在 attach 时懒创建并缓存；同一卡片重复 attach 幂等。
        面板若定义 ``heightChanged`` 信号，宿主会自动接线到卡片高度锚定补偿
        （契约同 ``InlineTodoPanel``：必须报「实际占高」而非 sizeHint）。

        ``history_loader(batch, host) -> items``：会话重载时的历史数据通道。
        会话重载会把消息批次重渲成新卡，运行态投影（插件桥接层）此时没有数据；
        面板要能回看历史，只能从落库的 tool 消息侧重建——形如成果栏
        （``ToolResult.artifacts`` 随消息落库后由 ``render_batch_to_assistant_card``
        灌回卡片）。loader 返回非空列表时宿主会 ``ensure_inline_panel`` 并调用面板的
        ``restore_items(items)``；面板自带去重，重复渲染幂等。插件不实现该约定则
        历史卡上不出现该面板（运行态投影不受影响）。
        """
        self._card_inline_panels[panel_id] = CardInlinePanelInfo(
            plugin_name=plugin_name,
            panel_id=panel_id,
            widget_class=widget_class,
            order=order,
            metadata=metadata or {},
            history_loader=history_loader,
            title=title,
            icon=icon,
        )

    def get_card_inline_panel(self, panel_id: str) -> Optional[CardInlinePanelInfo]:
        """按 panel_id 取注册信息；未注册返回 None。"""
        return self._card_inline_panels.get(panel_id)

    def get_card_inline_panels(self) -> List[CardInlinePanelInfo]:
        """全部内嵌面板注册（order 升序）。"""
        return sorted(self._card_inline_panels.values(), key=lambda i: i.order)

    def attach_card_inline_panel(
        self, panel_id: str, main_widget=None, *, card=None, session_id: Optional[str] = None
    ) -> Optional[Any]:
        """把内嵌面板挂到宿主最新 assistant 卡片（同会话内跨卡迁移：旧卡摘除、新卡接管）。

        （运行态是「当前状态」型面板时，每轮跟随最新卡）。宿主优先序：
        调用方传入的 main_widget → Tab 全局宿主 → 注册时的主窗口。

        ⚠️ 迁卡按 ``(window_id, session_id)`` 分桶：多窗口共用一个 panel_id，同窗口
        多会话也各自一桶——只按窗口分桶时，切会话会把另一会话卡片上的实例摘掉并把
        面板挂到当前会话卡（待办/运行区这类「当前状态」面板会跨会话串数据）。

        Args:
            card: 显式目标卡片（事件投影路径传入结果所属卡片）；缺省走宿主当前/最新卡
            session_id: 目标会话；缺省取 ``mw._current_session_id``

        Returns:
            面板实例；注册缺失 / 宿主无卡 / 卡片不支持槽位 / 创建失败返回 None。
        """
        info = self._card_inline_panels.get(panel_id)
        if info is None:
            return None
        mw = main_widget or self._resolve_global_host() or self._main_widget
        if mw is None:
            return None
        if not _widget_alive(mw):
            return None
        target = card if _widget_alive(card) else None
        if target is None:
            target = getattr(mw, "_current_assistant_card", None)
            if not _widget_alive(target):
                finder = getattr(mw, "_find_latest_assistant_card", None)
                target = finder() if callable(finder) else None
        if not _widget_alive(target):
            return None
        # 旧卡摘除：同 (窗口, 会话) 桶内只保留最新卡片上的实例
        host_wid = str(getattr(mw, "_window_id", "") or "")
        sid = str(session_id if session_id is not None else getattr(mw, "_current_session_id", "") or "")
        bucket = (host_wid, sid)
        win_refs = self._inline_panel_cards.setdefault(panel_id, {})
        prev = win_refs.get(bucket)
        prev_card = prev() if isinstance(prev, weakref.ref) else prev
        if _widget_alive(prev_card) and prev_card is not target:
            try:
                prev_card.remove_inline_panel(panel_id)
            except (RuntimeError, AttributeError):
                pass
        ensure = getattr(target, "ensure_inline_panel", None)
        if not callable(ensure):
            return None
        panel = ensure(panel_id)
        if panel is not None and prev_card is not target:
            owner = weakref.ref(self)

            def forget(dead):
                # 旧卡可能晚于迁卡、卸载或重装才回收，只移除它自己的登记。
                registry = owner()
                refs = registry._inline_panel_cards.get(panel_id) if registry is not None else None
                if refs is not None and refs.get(bucket) is dead:
                    refs.pop(bucket, None)

            try:
                win_refs[bucket] = weakref.ref(target, forget)
            except TypeError:
                win_refs[bucket] = target
        return panel

    def hydrate_inline_panels(self, card, batch: Any, main_widget=None) -> None:
        """会话重载：按落库的 tool 消息把历史数据灌回卡片的对应内嵌面板。

        loader 可直接返回行列表，或返回接收 complete(rows) 的函数，在主线程异步交付结果。
        与 ``attach_card_inline_panel``（运行态投影，恒迁到最新卡）互补：本方法
        **不迁卡**，只为「产生该数据的那张卡」重建面板——语义同成果栏
        （``push_inline_items`` 增量追加到所属卡片）。面板缺失时不创建无数据的空面板：
        loader 返回空即跳过。

        Args:
            card: 目标 assistant 卡片（由批次渲染方传入，宿主不猜）
            batch: 该卡片对应的消息批次（含 tool 消息）
            main_widget: 宿主窗口（插件 loader 取窗口级服务用；可缺省）
        """
        if not self._card_inline_panels or not _widget_alive(card):
            return
        # 同卡新批次使所有旧回执失效，后台任务不持有卡片或整段会话。
        ticket = card._panel_history_ticket = object()
        for info in self.get_card_inline_panels():
            loader = getattr(info, "history_loader", None)
            if not callable(loader):
                continue
            try:
                items = loader(batch, main_widget)
                if callable(items):
                    target = weakref.ref(card)

                    def complete(rows, target=target, info=info):
                        current = target()
                        if (
                            rows and _widget_alive(current)
                            and getattr(current, "_panel_history_ticket", None) is ticket
                            and self.get_card_inline_panel(info.panel_id) is info
                        ):
                            self._restore_panel_rows(current, info, rows)

                    items(complete)
                elif items:
                    self._restore_panel_rows(card, info, items)
            except Exception as e:  # noqa: BLE001 - 插件 loader 异常不打断会话渲染
                logger.debug(f"[UIPluginRegistry] 内嵌面板历史回填失败 {info.panel_id}: {e}")
                continue

    @staticmethod
    def _restore_panel_rows(card, info, items):
        ensure = getattr(card, "ensure_inline_panel", None)
        if not callable(ensure):
            return
        panel = ensure(info.panel_id, collapsed=True) if info.title else ensure(info.panel_id)
        if panel is None:
            return
        restore = getattr(panel, "restore_items", None)
        if not callable(restore):
            return
        try:
            restore(items)
        except (RuntimeError, AttributeError):
            pass

    def detach_card_inline_panel(self, panel_id: str) -> None:
        """从所有窗口的当前卡片摘除该内嵌面板（不注销注册；插件卸载路径用）"""
        win_refs = self._inline_panel_cards.pop(panel_id, None) or {}
        for ref in list(win_refs.values()):
            card = ref() if isinstance(ref, weakref.ref) else ref
            if not _widget_alive(card):
                continue
            try:
                card.remove_inline_panel(panel_id)
            except (RuntimeError, AttributeError):
                pass

    def register_floating_card(
        self,
        plugin_name: str,
        card_id: str,
        widget_class: type | Callable[..., Any],
        container: str,
        title: str = "",
        default_visible: bool = False,
        metadata: Optional[Dict[str, Any]] = None,
        context_provider: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> None:
        """注册浮动卡片

        Args:

        Args:
            plugin_name: 所属插件名
            card_id: 卡片唯一 ID
            widget_class: QWidget 子类或接受 parent 关键字的控件工厂
            container: "top" | "bottom" | "left" | "right" | "full" | "completion"
                       completion 挂在当前对话的输入框上方，与 / 和 @ 互斥。
                       （Tab 模式下卡片挂在 Tab 窗口级全局容器的对应方位；
                         "full" 表示完整覆盖对话区，与系统配置卡片一致）
            title: 卡片标题
            default_visible: 默认是否可见
            metadata: 附加元数据
            context_provider: 可选，卡片专属上下文提供者。
                             不传则在显示时使用全局 context_provider。

        Side Effects:
            自动注册对应命令 /{card_id}（用户插件带命名空间前缀）
        """
        if container == "completion" and card_id in {"command", "file_mention"}:
            raise ValueError(f"Reserved completion card id: {card_id}")
        if container not in _CARD_POSITIONS:
            raise ValueError(f"Unsupported floating card container: {container!r}")
        if metadata is None:
            metadata = {}
        info = FloatingCardInfo(
            plugin_name=plugin_name,
            card_id=card_id,
            widget_class=widget_class,
            container=container,
            title=title,
            default_visible=default_visible,
            metadata=metadata,
            context_provider=context_provider,
            session_bound=container == "completion",
        )
        self._floating_cards[card_id] = info
        # 联动注册命令
        self._register_command_for_card(info)
        # 主入口声明（一处注册、多处分发）：primary_entry 非空时自动派生常驻
        # 入口（标题栏 tab / 侧栏项），插件无需再手写入口注册 + 绑定回调。
        self._derive_primary_entry(info)

    def _derive_primary_entry(self, info: FloatingCardInfo) -> None:
        """按 metadata.primary_entry 自动派生常驻入口。

        取值：
        - dict: {"kind": "titlebar" | "sidebar", "label": str, "priority": int,
                 "icon_path": str}（label 缺省用卡 title）
        - str: "titlebar" / "sidebar"（label 用卡 title，priority 0）
        - 其余（含缺省）: 不派生，行为与旧版一致

        派生入口的 plugin_name = 卡插件名，插件卸载时随 unload_plugin 的
        标题栏 tab / 侧栏项清理路径自动注销，无需额外清理代码。
        """
        entry = info.metadata.get("primary_entry")
        if not entry:
            return
        if isinstance(entry, str):
            entry = {"kind": entry}
        kind = entry.get("kind")
        label = entry.get("label") or info.title
        priority = int(entry.get("priority", 0))
        icon_path = entry.get("icon_path", "")
        if kind == "titlebar":
            self.register_titlebar_tab(
                plugin_name=info.plugin_name,
                tab_id=info.card_id,
                label=label,
                icon_path=icon_path,
                card_id=info.card_id,
                priority=priority,
            )
        elif kind == "sidebar":
            self.register_sidebar_item(
                plugin_name=info.plugin_name,
                item_id=info.card_id,
                label=label,
                icon_path=icon_path,
                priority=priority,
                card_id=info.card_id,
            )
        else:
            logger.warning(
                f"[UIPluginRegistry] primary_entry.kind 非法: {kind!r}（card={info.card_id}，跳过派生）"
            )

    def register_sidebar_item(
        self,
        plugin_name: str,
        item_id: str,
        label: str,
        icon_path: str = "",
        group: str = "custom",
        default_visible: bool = True,
        priority: int = 0,
        on_click: Optional[Callable[[Dict[str, Any]], None]] = None,
        card_id: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册侧边栏插件项（Phase D 独立扩展点，与 floating card 解耦）

        card_id 声明式绑定：非空且未传 on_click 时，框架生成 toggle 语义回调
        （已显示则关闭、未显示则打开，对齐侧栏按钮的开关直觉；right 容器卡
        即「再点关闭页签并收起工作台」的既有行为）。on_click 同传时优先。
        """
        if metadata is None:
            metadata = {}
        # 自定义点击仍优先。保留显式绑定，拖放时移动页面，无须模拟点击。
        if card_id and on_click is None:
            on_click = self._make_card_sidebar_callback(card_id)
        info = SidebarItemInfo(
            card_id=card_id,
            plugin_name=plugin_name,
            item_id=item_id,
            label=label,
            icon_path=icon_path,
            group=group,
            default_visible=default_visible,
            priority=priority,
            on_click=on_click,
            metadata=metadata,
        )
        existing = self._sidebar_items.get(item_id)
        if existing is not None and existing.priority > priority:
            return
        self._sidebar_items[item_id] = info
        # 写入 region 存储（Phase E 单源化）
        self.register_slot_entry("sidebar", item_id, plugin_name, priority=priority, payload=info, metadata=metadata)
        # 联动命令：注册即获得「等价于点击该项」的命令（有回调时）
        self._register_command_for_sidebar_item(info)

    def _make_card_sidebar_callback(self, card_id: str) -> Callable[[Dict[str, Any]], None]:
        """生成「侧栏语义」的卡片 toggle 回调：已显示则关闭、未显示则打开。

        与 tab 回调（show-only）刻意不同：侧栏按钮的直觉是开关，right 容器卡
        沿用「再点关闭页签并收起工作台」的既有行为。
        """

        def _on_item_click(_ctx: Dict[str, Any]) -> None:
            self.toggle_floating_card(card_id)

        return _on_item_click

    def sidebar_card_id(self, item_id: str) -> str:
        """只允许移动入口明确绑定且仍归同一插件的卡片。"""
        item = self._sidebar_items.get(item_id)
        if item is None or not item.card_id:
            return ""
        card = self._floating_cards.get(item.card_id)
        return item.card_id if card and card.plugin_name == item.plugin_name else ""

    def get_sidebar_items(self) -> List[SidebarItemInfo]:
        """获取全部侧边栏插件项（group 排序：system 在前，custom 在后；同组按 priority 降序 → 注册序）

        数据源：region 存储（Phase E 单源化）"""
        items = [e.payload for e in self.get_region_entries("sidebar") if isinstance(e.payload, SidebarItemInfo)]
        system = [v for v in items if v.group == "system"]
        custom = [v for v in items if v.group != "system"]
        return system + custom

    # ── 标题栏常驻 tab 槽位 ──

    def register_titlebar_tab(
        self,
        plugin_name: str,
        tab_id: str,
        label: str,
        icon_path: str = "",
        on_click: Optional[Callable[[], None]] = None,
        card_id: str = "",
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
        list_factory: Optional[Callable[[Any, Dict[str, Any]], Any]] = None,
    ) -> None:
        """注册标题栏常驻 tab（无 × 关闭钮；点击自展示）

        card_id 声明式绑定（推荐）：传卡 ID 且未传 on_click 时，框架生成
        「已可见则忽略、否则唤出该卡」回调，插件无需手写绑定样板（懒创建、
        可见性检查、宿主解析均在框架层处理）。允许先注册 tab 后注册卡的顺序，
        card_id 暂未注册仅告警不阻断。
        """
        if metadata is None:
            metadata = {}
        if card_id and on_click is not None:
            logger.warning(
                f"[UIPluginRegistry] tab {tab_id}: on_click 与 card_id 同传，on_click 优先（card_id 仅记录）"
            )
        elif card_id:
            on_click = self._make_card_tab_callback(card_id)
            if card_id not in self._floating_cards:
                logger.warning(
                    f"[UIPluginRegistry] tab {tab_id}: card_id={card_id!r} 尚未注册"
                    "（若随后 register_floating_card 可忽略；永不注册则点击无效果）"
                )
        info = TitlebarTabInfo(
            plugin_name=plugin_name,
            tab_id=tab_id,
            label=label,
            icon_path=icon_path,
            on_click=on_click,
            card_id=card_id,
            priority=priority,
            metadata=metadata,
        )
        existing = self._titlebar_tabs.get(tab_id)
        if existing is not None and existing.priority > priority:
            return
        self._titlebar_tabs[tab_id] = info
        if list_factory is None:
            self._titlebar_lists.pop(tab_id, None)
        else:
            list_info = TitlebarListInfo(
                plugin_name=plugin_name,
                tab_id=tab_id,
                widget_factory=list_factory,
                accepts_context=_list_factory_accepts_context(list_factory),
                label=label,
                icon_path=icon_path,
                priority=priority,
                metadata=metadata,
            )
            existing_list = self._titlebar_lists.get(tab_id)
            if existing_list is None or existing_list.priority <= priority:
                self._titlebar_lists[tab_id] = list_info
        # 联动命令：注册即获得「等价于点击该 tab」的命令（有回调时）
        self._register_command_for_titlebar_tab(info)

    @staticmethod
    def _completion_session_id(mw) -> str:
        sid = getattr(mw, "_current_session_id", None)
        if not sid and (manager := getattr(mw, "session_manager", None)) is not None:
            sid = getattr(manager.get_current_session(), "session_id", None)
        return str(sid or "")

    def _on_completion_session_bound(self, payload: dict) -> None:
        wid = payload.get("window_id")
        if wid in self._completion_scope:
            mw = self._window_main_widgets.get(wid)
            if self._widget_alive(mw):
                self._sync_completion_session(mw)

    def _sync_completion_session(self, mw) -> None:
        """只把当前会话的插件补全卡接到输入框。/ 和 @ 仍由输入框管理。"""
        wid = getattr(mw, "_window_id", None)
        previous = self._completion_scope.get(wid)
        if previous is None:
            return
        sid = self._completion_session_id(mw)
        if previous == sid:
            return
        self._completion_scope[wid] = sid
        self._park_completions(mw, previous)
        cards = self._parked_completions.pop((wid, sid), {})
        if not cards:
            return

        from .utils.theme_style import ensure_theme_fresh
        from .widgets.cards.card_manager import ContainerType

        manager = mw._card_manager
        for cid, (widget, opened) in cards.items():
            if not self._widget_alive(widget):
                continue
            self._card_widget_instances[wid][cid] = widget
            mw._completion_container.add_card(cid, widget)
            manager.register_card(wid, ContainerType.COMPLETION, cid, widget, layer="completion")
            if opened:
                # 恢复时绕过首次打开的初始化逻辑，避免插件拿输入框原稿覆盖编辑中的内容。
                self._dismiss_input_popups(mw, manager, wid)
                manager.show_card(cid, wid, resume=True)
                ensure_theme_fresh(widget)

    def _park_completions(self, mw, sid: str) -> None:
        wid = mw._window_id
        mounted = self._card_widget_instances[wid]
        manager, container = mw._card_manager, mw._completion_container
        for cid, widget in list(mounted.items()):
            if not getattr(self._floating_cards.get(cid), "session_bound", False):
                continue
            opened = manager.is_card_visible(cid, wid)
            mounted.pop(cid)
            manager.unregister_card(cid, wid)
            # 切走只隐藏，不调用插件的 hide_card（可能清空内容或发出 closed）。
            if self._widget_alive(widget):
                widget.hide()
                container.remove_card(cid)
                self._parked_completions.setdefault((wid, sid), {})[cid] = (widget, opened)

    def _discard_completions(self, *, session_id=None, window_id=None, card_id=None) -> None:
        """会话关闭、窗口关闭或插件卸载时清理缓存，不触碰前台同名卡。"""
        for (wid, sid), cards in list(self._parked_completions.items()):
            if (window_id is not None and wid != window_id) or (session_id is not None and sid != session_id):
                continue
            for cid in list(cards):
                if card_id is not None and cid != card_id:
                    continue
                widget, _ = cards.pop(cid)
                if self._widget_alive(widget):
                    widget.close()
                    widget.deleteLater()
            if not cards:
                del self._parked_completions[wid, sid]

    def _composer_host(self, main_widget=None):
        """抓手可能来自全局宿主，输入框始终在对话窗口内。"""
        if getattr(main_widget, "_completion_container", None) is not None:
            return main_widget
        return self._active_host_window() or main_widget or self._main_widget

    def _floating_card_hosts(self, card_id, main_widget):
        """返回负责标签页投影的宿主和实际挂载卡片的窗口。"""
        info = self._floating_cards.get(card_id)
        if info and info.container == "completion":
            mw = self._composer_host(main_widget)
            # 绑定通知之前同步调用的插件也只能访问目标会话。
            self._sync_completion_session(mw)
            return (None if info.session_bound else self._resolve_global_host()), mw
        host = self._resolve_global_host()
        return host, host or main_widget or self._main_widget

    def reveal_floating_card(self, card_id: str, main_widget=None) -> None:
        """显示浮动卡片（幂等）：已真可见则拉到前台，否则显示。

        与 ``toggle_floating_card`` 的区别是「不关闭」：用于欢迎卡片里的
        「编辑助手 ›」这类单向入口。原先插件自己写 ``if not w.isVisible(): toggle``，
        而 widget 可见性与 CardManager 记账会不一致，判成不可见后 toggle 反而
        把它关掉，用户视角就是「点了没反应」。

        三条路径都要覆盖，缺一条就是「点了没反应」：
        1. 未建卡 / 已关闭 → 走 ``_show_floating_card``（含懒创建 + toggle 显示）；
        2. 记账可见但覆盖层停在对话页 → 把 ``_content_stack`` 切回覆盖层页；
        3. 记账可见但容器已折叠（切页断链）→ 先清假状态再显示。
        """
        _, mw = self._floating_card_hosts(card_id, main_widget)
        key = self._completion_key(card_id, mw)
        win = self._detached_windows.get(self._detached_card_key(key, mw))
        if win is not None:
            win.present()
            return
        if key != card_id:
            # 右侧已激活的页签再次 toggle 会关闭，左侧也无须切到覆盖层。
            current = self.get_floating_card_widget(key)
            if current is not None and current.isVisible():
                return
            return self.reveal_floating_card(key)
        if mw is None:
            return
        container = getattr(self._floating_cards.get(card_id), "container", None)
        if container == "right" and card_id in self._workbench_card_tabs:
            panel = getattr(mw, "workbench_panel", None)
            if panel is not None and panel.current_tab_id() == card_id and mw.is_workbench_shown():
                return
        card_manager = getattr(mw, "_card_manager", None)
        window_id = getattr(mw, "_window_id", None)

        visible = False
        if card_manager is not None and window_id:
            try:
                visible = card_manager.is_card_visible(card_id, window_id)
            except Exception:
                visible = False
            if visible and self._card_state_visually_broken(card_manager, mw, window_id, card_id):
                # 记账可见但视觉不可见（容器折叠/切页断链）：先清假状态再显示。
                try:
                    card_manager.hide_card(card_id, window_id)
                except Exception:
                    pass
                visible = False

        if not visible:
            self._show_floating_card(card_id, main_widget=mw)
            return

        if container not in ("top", "full"):
            return

        # 已可见：卡片记账在前台，但用户可能停在对话页（切页后容器被隐藏而
        # 记账未翻转）。这里把覆盖层拉回来，否则与「没反应」无法区分。
        stack = getattr(mw, "_content_stack", None)
        if stack is None or not callable(getattr(stack, "currentIndex", None)):
            return
        try:
            if stack.currentIndex() != 1:
                stack.setCurrentIndex(1, direction=1)
        except Exception:
            pass

    def _make_card_tab_callback(self, card_id: str) -> Callable[[], None]:
        """生成「tab 语义」的卡片唤出回调：已可见则忽略（不关闭），否则显示。

        框架单点承载三件样板事：宿主解析（Tab 模式全局容器 / 单窗口回退）、
        可见性检查（再点不关闭，对齐「切到该页」直觉）、懒创建显示（必须走
        ``_show_floating_card``；直接 CardManager.show_card 会在 widget 未创建时
        静默 return——历史上各插件手写回调各自踩过一遍的坑）。
        """

        def _on_tab_click() -> None:
            self.reveal_floating_card(card_id)

        return _on_tab_click

    @staticmethod
    def _card_state_visually_broken(card_manager, mw, window_id: str, card_id: str) -> bool:
        """状态层可见但视觉不可见（真死锁）判定，仅覆盖 TOP 容器卡。

        死锁 = CardManager.visible_cards 已置位，但 TOP 覆盖层容器本身不可见
        （容器折叠或 stack 未切页）。非 TOP 卡（dock/共存）无法用 top 容器
        判定，一律按正常处理（维持忽略语义）。
        """
        try:
            from .widgets.cards.card_manager import ContainerType

            win_data = card_manager._window_data.get(window_id, {})
            if win_data.get("containers", {}).get(card_id) != ContainerType.TOP:
                return False
            cont = getattr(mw, "_top_card_container", None)
            return cont is not None and not cont.isVisible()
        except Exception:
            return False

    def unregister_titlebar_tabs(self, plugin_name: str) -> None:
        """注销某插件的全部常驻 tab（插件卸载时调用）"""
        for tab_id in [tid for tid, v in self._titlebar_tabs.items() if v.plugin_name == plugin_name]:
            self.unregister_titlebar_tab(plugin_name, tab_id)

    def unregister_titlebar_tab(self, plugin_name: str, tab_id: str) -> None:
        """精确注销单个常驻 tab（校验归属防误删同 id 他插件 tab；联动命令同步注销）

        供 WorkspacePageHost 等宿主层做「按声明重建」的幂等清理：整插件注销
        （unregister_titlebar_tabs）会误删同插件 floating card 派生的 tab。
        """
        info = self._titlebar_tabs.get(tab_id)
        if info is None or info.plugin_name != plugin_name:
            return
        del self._titlebar_tabs[tab_id]
        listing = self._titlebar_lists.pop(tab_id, None)
        if info.on_click is not None or listing is not None:
            name = self._ui_command_name(info.tab_id, info.plugin_name)
            if name != self._card_command_names.get(tab_id):
                self.unregister_ui_command(name)

    def get_titlebar_tabs(self) -> List[TitlebarTabInfo]:
        """获取全部常驻 tab（按注册序返回，tab 栏位置即注册顺序）"""
        return list(self._titlebar_tabs.values())

    # ── 右侧工作台页签槽位 ──

    def register_workbench_tab(
        self,
        plugin_name: str,
        page_id: str,
        label: str,
        widget_class: Any,
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册右侧工作台页签（同 page_id 高优先级覆盖低优先级）

        Side Effects:
            联动注册「打开该页」命令 ``/{page_id}``（同名外部命令已存在时让位），
            用户可在命令面板直接跳到该插件页。
        """
        if metadata is None:
            metadata = {}
        info = WorkbenchTabInfo(
            plugin_name=plugin_name,
            page_id=page_id,
            label=label,
            widget_class=widget_class,
            priority=priority,
            metadata=metadata,
        )
        existing = self._workbench_tabs.get(page_id)
        if existing is not None and existing.priority > priority:
            return
        self._workbench_tabs[page_id] = info
        # 联动命令：与浮动卡一致，页面注册即获得直达命令
        self._register_command_for_workbench_tab(info)
        if getattr(self, "_pending_workbench_registration", None) is None:
            self._notify_workbench_tabs()
        else:
            self._pending_workbench_registration = True

    @staticmethod
    def _notify_workbench_tabs() -> None:
        from .dependencies import base_events, event_bus

        event_bus().publish(base_events.EV_WORKBENCH_TABS_CHANGED)

    @contextmanager
    def _batch_workbench_registration(self):
        """同一入口可连续注册多页。查询和命令立即可用，成功后再同步一次面板。"""
        if getattr(self, "_pending_workbench_registration", None) is not None:
            yield
            return
        self._pending_workbench_registration = False
        try:
            yield
            changed = self._pending_workbench_registration
        finally:
            self._pending_workbench_registration = None
        if changed:
            self._notify_workbench_tabs()

    def unregister_workbench_tabs(self, plugin_name: str) -> None:
        """注销某插件的全部工作台页签（插件卸载时调用）"""
        removed = [pid for pid, v in self._workbench_tabs.items() if v.plugin_name == plugin_name]
        for page_id in removed:
            del self._workbench_tabs[page_id]
            cmd_name = self._workbench_tab_command_names.pop(page_id, None)
            if cmd_name is not None:
                self.unregister_ui_command(cmd_name)
        if removed:
            # 卸载仍要同步摘掉旧页，避免旧组件在下一代注册时继续处理事件。
            self._notify_workbench_tabs()

    def get_workbench_tabs(self) -> List[WorkbenchTabInfo]:
        """获取全部工作台页签（按注册序返回）"""
        return list(self._workbench_tabs.values())

    # ── 工作台页实例定向投递（插件向插件页送内容的统一出口） ──

    def _workbench_panel(self):
        """当前工作台面板单例（不可用时返回 None）"""
        try:
            from .widgets.tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
            return getattr(tm, "workbench_panel", None) if tm is not None else None
        except Exception:
            return None

    def get_workbench_page(self, page_id: str) -> Optional[Any]:
        """取**已挂载**的插件页实例（未展开过工作台时返回 None，不产生副作用）

        面板只在其可见时 reconcile 页集合，故「工作台从未打开过」时页面尚未
        构建。需要强制拿到实例时用 ``open_workbench_page``。
        """
        panel = self._workbench_panel()
        if panel is None:
            return None
        try:
            return panel.get_plugin_page(page_id) or self.docked_workbench_page(page_id)
        except Exception:
            return None

    def open_workbench_page(self, page_id: str) -> Optional[Any]:
        """展开右侧工作台、定位到指定插件页，返回该页实例（不可用返回 None）

        与 ``open_workbench_tab`` 的差别：后者只做「展开 + 切页」，本方法额外
        返回页面 widget，供插件向**别的插件的页**投递内容（如把文件交给文件树
        页预览）。展开路径复用宿主既有入口，不做任何页面语义特判。

        ★ 必须先 reconcile 再展开：``set_workbench_visible(True)`` 默认走 200ms
          展开动画，而 ``sync_plugin_pages`` 挂在动画收尾才跑 —— 工作台首次
          打开时页面此刻还没构建，调用方拿到 None 会静默降级成系统程序。
          ``sync_plugin_pages`` 幂等（签名未变只重算页签条），提前调无副作用。

        ★ reconcile **无条件**先跑（不只「页缺失时」）：``sync_plugin_pages``
          里的「残缺 context 自愈」会销毁重建插件页，而展开动画收尾还会再跑一次
          ``refresh_workbench``。若自愈落在调用方投递内容**之后**（如把文件交给
          文件树页预览），刚渲染的内容会被重建吃掉 —— 表现为「首击只打开文件树、
          再点一次才预览」。提前 reconcile 让自愈先于投递发生。
        """
        panel = self._workbench_panel()
        if panel is None:
            return None
        try:
            panel.sync_plugin_pages(self.get_workbench_tabs())
        except Exception as e:
            logger.warning(f"[UIPluginRegistry] 工作台页 reconcile 失败（{page_id}）: {e}")
        try:
            from .widgets.tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
            if tm is not None:
                tm.open_workbench_tab(page_id)
        except Exception as e:
            logger.warning(f"[UIPluginRegistry] open_workbench_page({page_id}) 失败: {e}")
        return self.get_workbench_page(page_id)

    # ── 本地文件打开接管（系统默认程序之前的插件优先链） ──

    def register_file_opener(
        self,
        plugin_name: str,
        opener_id: str,
        can_open: Callable[[str], bool],
        open_file: Callable[..., bool],
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
        accepts_meta: bool = False,
    ) -> bool:
        """注册本地文件打开接管项

        宿主在把文件交系统默认程序之前，按 priority 降序询问各接管项的
        ``can_open``，命中即调其 ``open_file``；后者返回 False 视为放弃接管，
        继续问下一家，全都没接才走系统默认程序。

        ★ 授权门控：接管项位于宿主的打开路径上（priority 高 + can_open 恒真
          就能静默接管所有文件打开），故要求插件在 manifest 里声明能力
          ``file.open``。兼容期语义与能力池一致：未写 capabilities 清单的旧
          插件（api_version < 2）按全量放行，空清单（api_version >= 2）收紧。
          拒绝时返回 False 并记 warning，不抛异常打崩插件加载。

        Args:
            plugin_name: 所属插件名
            opener_id: 插件内唯一 ID（同 ID 重复注册即覆盖，热重载幂等）
            can_open: ``(path) -> bool`` 是否接管（纯判断，无副作用）
            open_file: ``(path) -> bool``（或声明 accepts_meta 后 ``(path, meta) -> bool``）
                实际接管（主线程，True=已展示）
            priority: 高者优先
            metadata: 附加元数据
            accepts_meta: True = 接管项接受第二参 meta（差异 / 行号），宿主投递时带上；
                False（默认）= 旧单参语义，宿主只传 path

        Returns:
            True = 已登记；False = 未声明 file.open 能力，拒绝登记。
        """
        if not self.declared_allows(plugin_name, "file.open"):
            logger.warning(
                f"[UIPluginRegistry] 插件 {plugin_name} 未声明能力 file.open，"
                f"拒绝注册文件打开接管项 {opener_id}（在 .drifox-plugin/plugin.json "
                f'的 capabilities 数组加入 "file.open" 后重载插件）'
            )
            return False
        key = f"{plugin_name}:{opener_id}"
        self._file_openers[key] = FileOpenerInfo(
            plugin_name=plugin_name,
            opener_id=opener_id,
            can_open=can_open,
            open_file=open_file,
            priority=priority,
            metadata=metadata or {},
            accepts_meta=bool(accepts_meta),
        )
        return True

    def declared_allows(self, plugin_name: str, cap_id: str) -> bool:
        """插件是否获授权某能力（沿用能力池的声明口径，不另立一套）。

        返回 True 的三种情况：内置调用方（plugin_name 为空）、旧插件未写清单
        （declared is None，兼容期全量放行）、清单里含该能力。解析异常时按
        最严口径拒绝，避免能力模块故障静默放大权限。
        """
        if not plugin_name:
            return True
        try:
            from drifox_zero.capabilities.registry import CapabilityRegistry

            declared = CapabilityRegistry.get_instance().resolve_declared(plugin_name)
        except Exception as e:
            logger.warning(f"[UIPluginRegistry] 解析 {plugin_name} 能力声明失败，按最严口径拒绝: {e}")
            return False
        if declared is None:
            return True
        return cap_id in declared

    def unregister_file_opener(self, plugin_name: str, opener_id: str) -> bool:
        """注销单个接管项（能力面 file.open 的 unregister_opener 用）"""
        return self._file_openers.pop(f"{plugin_name}:{opener_id}", None) is not None

    def unregister_file_openers(self, plugin_name: str) -> None:
        """注销某插件的全部文件打开接管项（插件卸载时调用）"""
        for key in [k for k, v in self._file_openers.items() if v.plugin_name == plugin_name]:
            del self._file_openers[key]

    def get_file_openers(self) -> List[FileOpenerInfo]:
        """全部接管项（priority 降序 → 注册序），供诊断与降级排障"""
        return sorted(self._file_openers.values(), key=lambda i: -i.priority)

    def try_open_local_file(self, path: str, meta: Optional[Dict[str, Any]] = None) -> bool:
        """按优先级尝试让插件接管打开本地文件

        Args:
            path: 目标文件绝对路径
            meta: 附加投递信息（``{"tool_call_id", "diff", "line", "tool_name"}``）；
                仅对声明 ``accepts_meta=True`` 的接管项附带，其余按旧单参调用。

        Returns:
            True 表示已有接管方展示成功，调用方不要再交系统程序；
            False 表示无人接管（调用方按原逻辑走 QDesktopServices）。

        ★ 单个接管项抛异常只让它自己出局，不影响后续接管项，也不影响最终
          降级 —— 插件 bug 不该把「点一下文件打不开」升级成完全失效。
        """
        if not path:
            return False
        for info in self.get_file_openers():
            try:
                if not info.can_open(path):
                    continue
            except Exception as e:
                logger.warning(
                    f"[UIPluginRegistry] file opener {info.plugin_name}:{info.opener_id} "
                    f"can_open 异常，跳过: {e}"
                )
                continue
            try:
                if info.accepts_meta:
                    opened = bool(info.open_file(path, dict(meta or {})))
                else:
                    opened = bool(info.open_file(path))
                if opened:
                    return True
            except Exception as e:
                logger.warning(
                    f"[UIPluginRegistry] file opener {info.plugin_name}:{info.opener_id} "
                    f"open 失败，继续降级: {e}"
                )
                continue
        return False

    # ── 标题栏常驻 tab 配套列表槽位 ──

    def register_titlebar_list(
        self,
        plugin_name: str,
        tab_id: str,
        label: str,
        widget_factory: Callable[[Any, Dict[str, Any]], Any],
        icon_path: str = "",
        on_click: Optional[Callable[[], None]] = None,
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
        card_id: str = "",
    ) -> None:
        """注册标题栏常驻 tab 及其配套的左侧列表区域。

        ``widget_factory`` 在列表首次打开时惰性调用，签名为
        ``(parent, context) -> QWidget``。列表 widget 由宿主负责挂载和销毁，
        插件卸载后会自动摘除。
        """
        metadata = dict(metadata or {})
        self.register_titlebar_tab(
            plugin_name=plugin_name,
            tab_id=tab_id,
            label=label,
            icon_path=icon_path,
            on_click=on_click,
            card_id=card_id,
            priority=priority,
            metadata={**metadata, "titlebar_list": True},
            list_factory=widget_factory,
        )

    def unregister_titlebar_lists(self, plugin_name: str) -> None:
        """注销某插件的全部标题栏配套列表。"""
        for tab_id in [tid for tid, v in self._titlebar_lists.items() if v.plugin_name == plugin_name]:
            del self._titlebar_lists[tab_id]

    def get_titlebar_lists(self) -> List[TitlebarListInfo]:
        """获取标题栏常驻 tab 配套列表，按注册序返回。"""
        return list(self._titlebar_lists.values())

    # ── 标题栏内嵌 widget 槽位 ──

    def register_titlebar_widget(
        self,
        plugin_name: str,
        slot: str,
        widget_factory: Callable[[Any], Any],
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册标题栏内嵌 widget（同 slot 高优先级覆盖低优先级；窗口 build 时装配）"""
        info = TitlebarWidgetInfo(
            plugin_name=plugin_name,
            slot=slot,
            widget_factory=widget_factory,
            priority=priority,
            metadata=metadata or {},
        )
        existing = self._titlebar_widgets.get(slot)
        if existing is not None and existing.priority > priority:
            return
        self._titlebar_widgets[slot] = info

    def unregister_titlebar_widgets(self, plugin_name: str) -> None:
        """注销某插件的全部标题栏 widget（插件卸载时调用）"""
        removed = [slot for slot, info in self._titlebar_widgets.items() if info.plugin_name == plugin_name]
        for slot in removed:
            del self._titlebar_widgets[slot]
        if removed:
            self._sync_titlebar_widgets()

    def _mount_titlebar_after_injection(self, plugin_name: str) -> None:
        # 分支控件挂载时会立即消费同一插件发布的服务。在注册锁内服务尚未生效，
        # 即使稍后绑定成功，控件也会因错过首次检测而一直隐藏。只同步提交后的当前注册表。
        from drifox_zero.capabilities.injection import after_deferred_injections

        if any(info.plugin_name == plugin_name for info in self._titlebar_widgets.values()):
            after_deferred_injections(plugin_name, self._sync_titlebar_widgets)

    def _sync_titlebar_widgets(self) -> None:
        """直接加载、卸载和失败回滚也要同步窗口，避免下次点击进入已失效的插件包。"""
        from PyQt5.QtCore import QThread, QTimer

        for window in tuple(self._window_main_widgets.values()):
            try:
                if "_branch_widget_info" not in vars(window) or window.__dict__.get("_is_destroyed"):
                    continue
                if QThread.currentThread() == window.thread():
                    window._install_titlebar_widgets()
                else:
                    QTimer.singleShot(0, window._install_titlebar_widgets)
            except (RuntimeError, AttributeError, TypeError):
                # 窗口可能正在关闭，其他窗口仍需更新。
                continue

    def get_titlebar_widget(self, slot: str) -> Optional[TitlebarWidgetInfo]:
        """按 slot 精确查询"""
        return self._titlebar_widgets.get(slot)

    # ── 通用服务槽 ──

    def publish_service(self, cap_id, pool, instance, *, methods, properties=()) -> None:
        """插件持自己的 UI 池发布操作，表内只留旧名称到受控接口的映射。"""
        from drifox_zero.capabilities.catalog import service_owner

        from .ui_services import PublishedService

        owner = service_owner(cap_id)
        if not owner:
            raise ValueError(f"无效的服务 ID {cap_id}")
        published = PublishedService.publish(pool, cap_id, instance, methods, properties)
        self._services[cap_id] = (owner, published)

    def get_service(self, name: str) -> Optional[Any]:
        """按调用方自己的清单获取可撤销视图，同时兼容旧插件短名称。"""
        from .ui_services import PublishedService

        entry = self._services.get(name)
        if entry is None and not name.startswith("service."):
            candidates = [e for key, e in self._services.items() if key.endswith(":" + name)]
            entry = candidates[0] if len(candidates) == 1 else None
        if entry is None or not isinstance(entry[1], PublishedService):
            return None
        service = entry[1]
        import sys

        from .dependencies import extensions_capabilities

        # 与 SDK 的 caps_for 使用同样的帧深度，禁止借 Qt 前端的权限代查。
        try:
            caller, surface = extensions_capabilities.caller_target("", "ui")
            if not caller:
                return None
            namespace = sys._getframe(1).f_globals
            return service.bind(extensions_capabilities.pool_for_caller(caller, surface, namespace))
        except PermissionError:
            return None

    def _remove_services(self, plugin_name=None) -> None:
        from .ui_services import PublishedService

        for name, (owner, service) in list(self._services.items()):
            if plugin_name is None or plugin_name == owner:
                self._services.pop(name)
                if isinstance(service, PublishedService):
                    service.withdraw()

    def register_sync_directory(self, plugin_name: str, provider: Any) -> bool:
        if not self.declared_allows(plugin_name, "sync.register"):
            return False
        self._sync_directories[provider.provider_id] = (plugin_name, provider)
        return True

    @classmethod
    def registered_sync_directories(cls) -> list:
        if cls._instance is None:
            return []
        return [provider for _, provider in cls._instance._sync_directories.copy().values()]

    def register_sync_file(self, plugin_name: str, provider_id: str, adapter: Any) -> None:
        """登记文件路径和合并策略，所有权随插件生命周期。"""
        if self.declared_allows(plugin_name, "sync.register"):
            self._sync_files[f"file:{provider_id}"] = (plugin_name, adapter)

    @classmethod
    def registered_sync_files(cls) -> dict[str, Any]:
        """后台同步线程只读取已加载的策略，UI 单例由主线程初始化。"""
        if cls._instance is None:
            return {}
        return {name: entry[1] for name, entry in cls._instance._sync_files.copy().items()}

    def subscribe_event(self, plugin_name: str, event: str, callback: Callable) -> None:
        """订阅宿主事件，随插件卸载退订。"""
        from .dependencies import event_bus

        if self.declared_allows(plugin_name, "ui.events"):
            event_bus().subscribe(event, callback, plugin_name)

    # ── Phase G：WorkspacePage 页面槽 ──

    def register_workspace_page(
        self,
        plugin_name: str,
        page_id: str,
        title: str,
        widget_class: Any,
        icon_path: str = "",
        icon_light_path: str = "",
        order_hint: int = 500,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册工作区页面（同 page_id 后注册覆盖；order_hint 升序排布）"""
        from .contracts.ui_page import WorkspacePageInfo

        self._workspace_pages[page_id] = WorkspacePageInfo(
            plugin_name=plugin_name,
            page_id=page_id,
            title=title,
            widget_class=widget_class,
            icon_path=icon_path,
            icon_light_path=icon_light_path,
            order_hint=order_hint,
            metadata=metadata or {},
        )

    def get_workspace_pages(self) -> List[Any]:
        """全部工作区页面（order_hint 升序 → 注册序）"""
        # 字典按注册顺序迭代，稳定排序会保留同权重页面的位置（包括同 ID 覆盖）。
        return sorted(self._workspace_pages.values(), key=lambda page: page.order_hint)

    def get_workspace_page(self, page_id: str) -> Optional[Any]:
        """按 page_id 精确查询"""
        return self._workspace_pages.get(page_id)

    def register_input_button(
        self,
        plugin_name: str,
        button_id: str,
        icon_path: str = "",
        icon_light_path: str = "",
        tooltip: str = "",
        group: str = "plugin",
        priority: int = 0,
        on_click: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_right_click: Optional[Callable[[Dict[str, Any]], None]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        position: str = "end",
    ) -> None:
        """注册输入区插件按钮（Phase D）

        icon_path 为深色主题默认图标；icon_light_path 为浅色主题图标
        （可选，缺省时浅色主题回退 icon_path）。主题切换时主程序自动刷新。

        on_right_click: 右键点击回调（可选，签名同 on_click）；注册后按钮右键
        不再弹系统菜单，改为派发本回调。上下文中的 ``anchor_rect`` 是按钮在
        Qt 全局逻辑坐标中的 ``(x, y, width, height)``，供插件定位弹窗。

        position: "start" | "before:<button_id>" | "after:<button_id>" | "end"
        （Phase E：允许插件声明按钮位置——锚定系统按钮 memory/history/new_session
        或其他插件按钮 id；锚点缺失降级末尾追加）
        """
        import re

        if position not in ("start", "end") and not re.fullmatch(r"(before|after):[\w:-]+", position):
            raise ValueError(f"invalid position {position!r}: use 'start'/'end'/'before:<id>'/'after:<id>'")
        if metadata is None:
            metadata = {}
        info = InputButtonInfo(
            plugin_name=plugin_name,
            button_id=button_id,
            icon_path=icon_path,
            icon_light_path=icon_light_path,
            tooltip=tooltip,
            group=group,
            priority=priority,
            on_click=on_click,
            on_right_click=on_right_click,
            metadata=metadata,
            position=position,
        )
        existing = self._input_buttons.get(button_id)
        if existing is not None and existing.priority > priority:
            return
        self._input_buttons[button_id] = info
        # 写入 region 存储（Phase E 单源化）
        self.register_slot_entry(
            "toolbar:input", button_id, plugin_name, priority=priority, payload=info, metadata=metadata
        )
        # 联动命令：注册即获得「等价于点击该按钮」的命令（有回调时）
        self._register_command_for_input_button(info)

    def get_input_buttons(self) -> List[InputButtonInfo]:
        """获取全部输入区插件按钮（priority 降序 → 注册序）

        数据源：region 存储（Phase E 单源化）"""
        return [e.payload for e in self.get_region_entries("toolbar:input") if isinstance(e.payload, InputButtonInfo)]

    def register_footer_stat(
        self,
        plugin_name: str,
        stat_id: str,
        provider: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]],
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册消息卡片页脚左区信息项（吞吐量等统计数据由插件注入）

        provider 在卡片构建 / 回合落定 / 流式计时节拍时被回调（主线程），
        要求纯内存快速计算，不得阻塞或弹 UI。
        """
        if metadata is None:
            metadata = {}
        info = FooterStatInfo(
            plugin_name=plugin_name,
            stat_id=stat_id,
            provider=provider,
            priority=priority,
            metadata=metadata,
        )
        existing = self._footer_stats.get(stat_id)
        if existing is not None and existing.priority > priority:
            return
        self._footer_stats[stat_id] = info
        self.schedule_footer_refresh()

    def watch_footer(self, card):
        # 热补丁会沿用旧单例，不能依赖新版 __init__ 已执行。
        if not hasattr(self, "_footer_cards"):
            self._footer_cards = weakref.WeakSet()
        self._footer_cards.add(card)
        return self.get_footer_stats()

    def schedule_footer_refresh(self):
        if not getattr(self, "_footer_cards", None) or getattr(self, "_footer_refresh_pending", False):
            return
        from PyQt5.QtCore import QTimer

        self._footer_refresh_pending = True
        QTimer.singleShot(0, self._refresh_footers)

    def _refresh_footers(self):
        from PyQt5 import sip

        self._footer_refresh_pending = False
        entries = self.get_footer_stats()
        for card in tuple(self._footer_cards):
            if not sip.isdeleted(card):
                card.reload_footer_stats(entries)

    def get_footer_stat(self, stat_id: str) -> Optional[FooterStatInfo]:
        return self._footer_stats.get(stat_id)

    def get_footer_stats(self) -> List[FooterStatInfo]:
        """获取全部页脚信息项（priority 降序 → 注册序）"""
        items = sorted(self._footer_stats.values(), key=lambda i: -i.priority)
        return items

    def register_footer_action(
        self,
        plugin_name: str,
        action_id: str,
        icon_path: str = "",
        icon_light_path: str = "",
        tooltip: str = "",
        on_click: Optional[Callable[[Dict[str, Any]], None]] = None,
        priority: int = 0,
        role: str = "assistant",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册消息卡片页脚右区 hover 按钮组按钮（与内置分支/复制同排）

        role: "assistant" 渲染在助手卡片页脚按钮组；"user" 渲染在用户气泡
        底部操作行；"both" 两端都渲染。非法值回退 "assistant"。
        """
        if metadata is None:
            metadata = {}
        if role not in ("assistant", "user", "both"):
            role = "assistant"
        info = FooterActionInfo(
            plugin_name=plugin_name,
            action_id=action_id,
            icon_path=icon_path,
            icon_light_path=icon_light_path,
            tooltip=tooltip,
            on_click=on_click,
            priority=priority,
            role=role,
            metadata=metadata,
        )
        existing = self._footer_actions.get(action_id)
        if existing is not None and existing.priority > priority:
            return
        self._footer_actions[action_id] = info

    def get_footer_action(self, action_id: str) -> Optional[FooterActionInfo]:
        return self._footer_actions.get(action_id)

    def get_footer_actions(self) -> List[FooterActionInfo]:
        """获取全部页脚插件按钮（priority 降序 → 注册序）"""
        items = sorted(self._footer_actions.values(), key=lambda i: -i.priority)
        return items

    # ── 插件独立弹窗扩展点（register_window） ──

    def register_window(
        self,
        plugin_name: str,
        window_id: str,
        widget_class: type | Callable[..., Any],
        title: str = "",
        icon_path: str = "",
        width: int = 640,
        height: int = 480,
        min_width: int = 0,
        min_height: int = 0,
        context_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        register_command: bool = True,
        group: str = "",
    ) -> None:
        """注册插件独立弹窗（顶级窗口，壳复用主程序 FramelessWindow + CustomTitleBar）

        窗口生命周期：随应用退出（aboutToQuit）或插件卸载（unload_plugin）销毁；
        用户手动关闭同一并销毁实例。同 window_id 重复注册按后注册覆盖。
        注册后自动出现在左侧自定义插件栏（TabPanel），点击开/关切换。

        Args:
            register_command: 是否联动注册 /<window_id> 命令
                              （popout_card 合成窗口传 False 避免命令噪音）
            group: 左侧插件栏分组覆盖 "system"（常驻区）| "custom"（自定义折叠区）|
                   空字符串（跟随插件归属：系统插件→常驻，用户插件→自定义）

        Side Effects:
            register_command=True 时自动注册对应命令 /<window_id>（用户插件带命名空间前缀）
        """
        if metadata is None:
            metadata = {}
        if group not in ("", "system", "custom"):
            group = ""
        info = WindowInfo(
            plugin_name=plugin_name,
            window_id=window_id,
            widget_class=widget_class,
            title=title,
            icon_path=icon_path,
            width=width,
            height=height,
            min_width=min_width,
            min_height=min_height,
            context_provider=context_provider,
            group=group,
            metadata=metadata,
        )
        self._windows[window_id] = info
        if register_command:
            self._register_command_for_window(info)

    def get_window_info(self, window_id: str) -> Optional[WindowInfo]:
        """查询弹窗注册信息（不存在返回 None）"""
        return self._windows.get(window_id)

    def _register_command_for_window(self, info: WindowInfo) -> None:
        """为插件弹窗注册「打开该窗」命令（命名空间对齐浮动卡）"""
        cmd_name = self._ui_command_name(info.window_id, info.plugin_name)

        def _handler(args: str, wid=info.window_id):
            self.open_window(wid)

        self._window_command_names[info.window_id] = cmd_name
        self.register_ui_command(
            cmd_name,
            f"打开 {info.title or info.window_id}",
            _handler,
            owner=info.plugin_name,
        )

    def open_window(self, window_id: str, main_widget=None, *, position=None) -> Optional[Any]:
        """打开插件独立弹窗（单例：同 id 已存在 → 前置 + 显示）

        Args:
            window_id: 已注册的窗口 ID
            main_widget: 可选宿主窗口（仅用于 context 组装，不绑定窗口生命周期）
            position: 拖到窗口外时的全局落点；其他调用沿用原有窗口位置。

        Returns:
            窗口实例；未注册或无法创建（无 QApplication 等）返回 None
        """
        info = self._windows.get(window_id)
        if info is None:
            win = self._detached_windows.get(window_id)
            if self._widget_alive(win):
                win.present(position)
                return win
            return None
        win = self._open_windows.get(window_id)
        if win is not None:
            try:
                content = getattr(win, "_content", None)
                if content is not None and self.take_docked_widget(content):
                    win.attach_content(content)
                win.present(position)
                return win
            except RuntimeError:
                # 窗口已被 C++ 侧销毁但摘除失败（极端路径）：重建
                self._open_windows.pop(window_id, None)
                win = None
        win = self._create_plugin_window(info, main_widget)
        if win is not None:
            if position is None:
                win.show()
            else:
                win.present(position)
        return win

    def _create_plugin_window(self, info: WindowInfo, main_widget=None):
        """只创建窗口壳。入口拖到主窗时直接挂载内容，不弹出独立窗口再隐藏。"""
        from collections.abc import Mapping

        window_id = info.window_id
        try:
            from .widgets.plugin_window import PluginWindow

            # 调用方可能传入当前对话 QWidget。窗口壳只接受上下文字典。
            context = dict(main_widget) if isinstance(main_widget, Mapping) else None
            win = PluginWindow(info, context=context, registry=self)
        except Exception as exc:
            logger.warning(f"[UIPluginRegistry] 创建插件窗口 {window_id} 失败: {exc}")
            return None
        self._open_windows[window_id] = win
        self.bind_plugin_handle(getattr(win, "_content", None), "window", window_id, title=info.title)
        return win

    def get_window_infos(self) -> List[WindowInfo]:
        """已注册的全部弹窗（注册序，供左侧自定义插件栏展示）"""
        return list(self._windows.values())

    def toggle_window(self, window_id: str) -> bool:
        """左侧栏点击语义：未开 → 打开；已开 → 关闭。返回窗口中是否已开"""
        if window_id in self._open_windows:
            win = self._open_windows[window_id]
            if self._dock_key(getattr(win, "_content", None)) in self._floating_cards:
                return self.open_window(window_id) is not None
            self.close_window(window_id)
            return False
        win = self.open_window(window_id)
        return win is not None

    def popout_card(self, card_id: str) -> Optional[Any]:
        """把浮动卡片内容弹出为独立窗口（右键「弹出」）

        首次弹出时以 card 的 widget_class/context_provider 合成一个临时
        WindowInfo 注册进 _windows（window_id=popout:<card_id>，不注册命令）；
        再次弹出走单例前置。关闭窗口保留注册（可再弹）。卸载插件时
        按 plugin_name 一并清理。

        context 对齐浮动卡激活路径：用 ``_make_context_provider``（含
        project_root / session_id / plugin_icon 的动态解析）——直接拿
        ``card_info.context_provider``（多数卡片为 None）会让弹窗内容
        拿不到 project_root，数据与主题双失败（2026-09-17 git-panel 实测）。
        """
        info = self._floating_cards.get(card_id)
        if info is None:
            return None
        if self._detached_windows:
            _, mw = self._floating_card_hosts(card_id, None)
            key = self._detached_card_key(self._completion_key(card_id, mw), mw)
            if key in self._detached_windows:
                return self.open_window(key)
        popout_wid = f"popout:{card_id}"
        if popout_wid in self._windows:
            return self.open_window(popout_wid)
        host = self._resolve_global_host()
        window_id = getattr(host, "_window_id", None) if host is not None else None
        ctx_provider = self._make_context_provider(info, window_id)
        self.register_window(
            plugin_name=info.plugin_name,
            window_id=popout_wid,
            widget_class=info.widget_class,
            title=info.title or card_id,
            context_provider=ctx_provider,
            metadata=dict(info.metadata or {}),
            register_command=False,
        )
        return self.open_window(popout_wid)

    def hide_window(self, window_id: str) -> bool:
        """隐藏插件弹窗（不销毁实例）；未打开返回 False"""
        detached = self._detached_windows.get(window_id)
        if self._widget_alive(detached):
            detached.hide()
            return True
        win = self._open_windows.get(window_id)
        if win is None:
            return False
        try:
            content = getattr(win, "_content", None)
            if content is not None and self.take_docked_widget(content):
                win.attach_content(content)
            win.hide()
        except RuntimeError:
            self._open_windows.pop(window_id, None)
        return True

    def close_window(self, window_id: str) -> bool:
        """关闭并销毁插件弹窗实例；未打开返回 False（幂等）"""
        win = self._open_windows.pop(window_id, None)
        if win is None:
            info = self._floating_cards.get(window_id)
            if window_id in self._detached_windows and isinstance(info, _DockedPlugin):
                return self._destroy_docked_plugin(window_id, info)
            return False
        try:
            content = getattr(win, "_content", None)
            if content is not None and self.take_docked_widget(content):
                content.deleteLater()
            win.close()
            win.deleteLater()
        except RuntimeError:
            pass
        return True

    def get_open_windows(self) -> Dict[str, Any]:
        """当前已打开的插件弹窗映射：{window_id: PluginWindow}"""
        return {**self._open_windows, **self._detached_windows}

    def destroy_all_windows(self) -> None:
        """销毁全部插件弹窗（应用退出统一调用，幂等）"""
        for wid in list(self._open_windows):
            self.close_window(wid)
        for key in list(self._detached_windows):
            self._discard_docked_page(key)

    def _unregister_command_for_window(self, window_id: str) -> None:
        """卸载插件弹窗对应的命令（按注册时记录的实际命令名反查，避免前缀错配）"""
        cmd_name = self._window_command_names.pop(window_id, None)
        if cmd_name is not None:
            self.unregister_ui_command(cmd_name)

    def register_context_menu_action(
        self,
        plugin_name: str,
        action_id: str,
        target: str,
        label: str,
        action_func: Callable[[Dict[str, Any]], bool],
        enabled_func: Optional[Callable[[Dict[str, Any]], bool]] = None,
        separator_before: bool = False,
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册右键菜单插件项（Phase D，target ∈ {"message_card", "tab"}）"""
        if metadata is None:
            metadata = {}
        key = f"{target}:{action_id}"
        info = ContextMenuActionInfo(
            plugin_name=plugin_name,
            action_id=action_id,
            target=target,
            label=label,
            action_func=action_func,
            enabled_func=enabled_func,
            separator_before=separator_before,
            priority=priority,
            metadata=metadata,
        )
        existing = self._context_actions.get(key)
        if existing is not None and existing.priority > priority:
            return
        self._context_actions[key] = info
        # 写入 region 存储（Phase E 单源化）：按 menu:<target> 分区
        self.register_slot_entry(
            f"menu:{target}", action_id, plugin_name, priority=priority, payload=info, metadata=metadata
        )

    def get_context_actions(self, target: str) -> List[ContextMenuActionInfo]:
        """获取指定 target 的菜单插件项（priority 降序 → 注册序；separator_before 为渲染标记）

        数据源：region 存储（Phase E 单源化）。target 开放：宿主声明新 menu:<target> 区域即可消费。"""
        return [
            e.payload for e in self.get_region_entries(f"menu:{target}") if isinstance(e.payload, ContextMenuActionInfo)
        ]

    def register_settings_card(
        self,
        plugin_name: str,
        card_id: str,
        title: str,
        widget_class: type,
        group: str = "plugin",
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
        section: str = "plugins",
    ) -> None:
        """注册设置面板插件卡片（Phase D + E）

        section 对应前端声明的 settings:<section> 区域。
        """
        if f"settings:{section}" not in self._regions:
            raise ValueError(f"invalid section {section!r}")
        if metadata is None:
            metadata = {}
        info = SettingsCardInfo(
            plugin_name=plugin_name,
            card_id=card_id,
            title=title,
            widget_class=widget_class,
            group=group,
            priority=priority,
            metadata=metadata,
            section=section,
        )
        existing = self._settings_cards.get(card_id)
        if existing is not None and existing.priority > priority:
            return
        self._settings_cards[card_id] = info
        # 写入 region 存储（Phase E 单源化：按 section 分区）
        self.register_slot_entry(
            f"settings:{section}", card_id, plugin_name, priority=priority, payload=info, metadata=metadata
        )

    def get_settings_cards(self) -> List[SettingsCardInfo]:
        """获取全部设置面板插件卡片（全 section 合集，按 priority 降序）

        数据源：region 存储（Phase E 单源化，按 section 聚合）"""
        infos = []
        for region_id, region in self._regions.items():
            if not region_id.startswith("settings:"):
                continue
            infos.extend(e.payload for e in region["entries"].values() if isinstance(e.payload, SettingsCardInfo))
        infos.sort(key=lambda i: -i.priority)
        return infos

    def register_settings_tab(
        self,
        plugin_name: str,
        tab_id: str,
        title: str,
        widget_class: type,
        icon: Any = None,
        priority: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """注册系统设置独立大 tab（插件完整自定义配置页）

        与 register_settings_card 的区别：card 挂进已有分区的卡片流；tab 是
        左侧导航一级分页，插件页面自主布局，适合复杂配置界面。

        Args:
            plugin_name: 所属插件名
            tab_id: 插件内唯一 ID（注册表 key 为 {plugin_name}:{tab_id}，防跨插件冲突）
            title: 导航显示名
            widget_class: QWidget 子类（构造支持 parent 参数；懒实例化，首次进入该页才构造）
            icon: 图标源（资源名字符串 / AppIcon 枚举；None 用默认应用图标）
            priority: 优先级（同 key 高者覆盖；导航内降序排列）
            metadata: 附加元数据
        """
        if not tab_id or ":" in tab_id:
            raise ValueError(f"invalid tab_id {tab_id!r}: must be non-empty and contain no ':'")
        if metadata is None:
            metadata = {}
        info = SettingsTabInfo(
            plugin_name=plugin_name,
            tab_id=tab_id,
            title=title,
            widget_class=widget_class,
            icon=icon,
            priority=priority,
            metadata=metadata,
        )
        key = f"{plugin_name}:{tab_id}"
        existing = self._settings_tabs.get(key)
        if existing is not None and existing.priority > priority:
            return
        self._settings_tabs[key] = info

    def get_settings_tabs(self) -> List[SettingsTabInfo]:
        """获取全部插件设置大 tab（priority 降序，同序按 key 稳定排列）"""
        return sorted(self._settings_tabs.values(), key=lambda i: (-i.priority, i.plugin_name, i.tab_id))

    def unregister_auto_config_cards(self, plugin_name: str) -> None:
        """移除插件的 config_schema 自动设置卡（E1，metadata.auto_config_card）。

        与 unload_plugin 分离：自动卡的清理只由 manifest 层触发
        （PluginManager._unregister_config_schema，插件真正卸载/schema 删除时）；
        ui 组件的 unload/load 不触碰它，避免热重载误杀 rescan 刚注册的卡。
        """
        self._settings_cards = {
            k: v
            for k, v in self._settings_cards.items()
            if not (v.plugin_name == plugin_name and v.metadata.get("auto_config_card"))
        }
        for region in self._regions.values():
            region["entries"] = {
                k: v
                for k, v in region["entries"].items()
                if not (
                    v.plugin_name == plugin_name
                    and (getattr(v.payload, "metadata", None) or {}).get("auto_config_card")
                )
            }

    # ── Phase E：Region 通用挂载模型 ──

    def declare_region(self, region_id: str, kind: str, description: str = "") -> None:
        """宿主声明 UI 区域（幂等；重复声明覆盖 description/kind）

        region_id 命名约定：
        - "menu:<target>"     右键/下拉菜单（如 "menu:input_area"）
        - "toolbar:<name>"    工具栏（如 "toolbar:input"）
        - 简单名              列表/面板区域（如 "sidebar"、"settings:plugins"）
        """
        from .contracts.ui_slots import VALID_REGION_KINDS

        if kind not in VALID_REGION_KINDS:
            raise ValueError(f"invalid region kind {kind!r}, must be one of {sorted(VALID_REGION_KINDS)}")
        region = self._regions.setdefault(region_id, {"entries": {}})
        region.update(kind=kind, description=description)

    def register_slot_entry(
        self,
        region_id: str,
        entry_id: str,
        plugin_name: str,
        priority: int = 0,
        payload: Any = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """向已声明区域挂载条目；同 entry_id 高 priority 覆盖低者"""
        region = self._regions.get(region_id)
        if region is None:
            raise ValueError(f"undeclared region {region_id!r}; call declare_region() first")
        from .contracts.ui_slots import SlotEntry

        existing = region["entries"].get(entry_id)
        if existing is not None and existing.priority > priority:
            return
        region["entries"][entry_id] = SlotEntry(
            entry_id=entry_id,
            plugin_name=plugin_name,
            region_id=region_id,
            priority=priority,
            payload=payload,
            metadata=metadata or {},
        )
        self._notify_region_changes({region_id})

    @staticmethod
    def _notify_region_changes(changed):
        from .dependencies import base_events, event_bus

        if "workbench:tab" in changed:
            event_bus().publish(base_events.EV_WORKBENCH_BADGES_CHANGED)
        if changed.intersection(("toolbar:composer_tray", "drawer:composer")):
            event_bus().publish(base_events.EV_COMPOSER_ENTRIES_CHANGED)

    def get_region_entries(self, region_id: str) -> list:
        """获取区域条目（priority 降序 → 注册序；未声明区域返回空列表）"""
        region = self._regions.get(region_id)
        if region is None:
            return []
        entries = sorted(region["entries"].values(), key=lambda e: -e.priority)
        return list(entries)

    def get_region_entry(self, region_id: str, entry_id: str):
        """按 entry_id 精确查条目（未声明区域/无条目返回 None）"""
        region = self._regions.get(region_id)
        if region is None:
            return None
        return region["entries"].get(entry_id)

    # ── Phase F：UIModule 模块槽 ──

    SYSTEM_MODULE_PRIORITY = 0  # 系统模块基线；插件覆盖须 >= 100

    def register_output_mode(self, mode_id, name, description, *, groups=None, css='', summary=None, plan=None,
                             view_factory=None, streaming_layout=None, plugin_name):
        from .contracts.message_layout import PREFIX, OutputMode, register_output_mode

        live = None
        if streaming_layout is not None:
            live = self.get_ui_module(PREFIX + streaming_layout)
            if not isinstance(live, OutputMode) or live.streaming_layout is not None or live.view_factory is not None:
                raise ValueError(f"流式分组须引用已注册的单阶段排版方式：{streaming_layout}")
        mode = OutputMode(mode_id, name, description, groups, css, summary, plan, view_factory, live)
        register_output_mode(self, mode, plugin_name=plugin_name)

    def output_mode_choices(self):
        from .contracts.message_layout import output_modes

        return tuple((m.id, m.name, m.description) for m in output_modes(self))

    def register_ui_module(
        self,
        module_id: str,
        factory,
        plugin_name: str = "system",
        priority: int = 0,
    ) -> None:
        """注册 UI 模块实现（factory 延迟构造；多实现并存，胜者=最高 priority）

        Args:
            module_id: 模块槽 ID（与 UIModule.module_id 一致）
            factory: 无参可调用，返回 UIModule 实例（延迟到 get_ui_module 时构造）
            plugin_name: 所属插件名（unload 时按此清理）
            priority: 同 id 时高者胜；系统基线 = SYSTEM_MODULE_PRIORITY (0)，
                     插件覆盖建议 >= 100
        """
        self._ui_modules.setdefault(module_id, []).append((plugin_name, priority, factory))

    def get_ui_module(self, module_id: str):
        """取胜者模块实例（高 priority 胜；同 priority 后注册胜；无注册返回 None）"""
        slot = self._ui_modules.get(module_id)
        if not slot:
            return None
        # 胜者 = max(priority, 注册索引) — 索引作 tiebreaker 让后注册胜
        _idx, (_name, _priority, factory) = max(enumerate(slot), key=lambda x: (x[1][1], x[0]))
        return factory()

    def list_ui_module_ids(self) -> List[str]:
        """按注册序返回所有 module_id（供 compose 排序验证）"""
        return list(self._ui_modules.keys())

    # ── UI 命令账本（单一登记入口 + 全量重放） ──

    def register_ui_command(
        self,
        name: str,
        description: str,
        handler: Callable[[str], None],
        owner: str = "",
        *,
        override_external: bool = True,
    ) -> None:
        """登记一条 UI 命令（唯一登记入口）

        所有「点击后打开某个界面」的 UI 扩展点（浮动卡 / 工作台页 / 工作区页）
        都经此登记，写入 ``_ui_commands`` 账本并同步 CommandManager。

        Why 需要账本：``builtin_commands.register_all_commands()`` 会清空
        CommandManager 的**全部**命令，随后只调 ``re_register_all_commands()``
        恢复 UI 命令。若某类扩展点只往 CommandManager 写、不进账本，清空后
        便永久丢失（症状：热重载/重启后插件命令不再出现在命令面板）。
        账本即重放数据源，保证清空后能原样重建。

        Args:
            name: 命令名（不含前导 "/"）
            description: 命令描述（命令面板展示）
            handler: (args: str) -> None，主线程执行
            owner: 归属插件名（卸载时按 owner 批量注销）
            override_external: False 时若已存在同名**外部**命令（非本账本所有）
                则让位不抢占（浮动卡沿用此语义，避免插件覆盖内置 /history 等
                系统命令）。该标记随账本持久化，重放 re_register_all_commands
                时按原语义执行。
        """
        # ★ 同插件同 id 重复登记 → 保留**首个**（先注册的界面优先）。
        #   场景：agent_trace / assistant_hub 等插件把 floating_card 与
        #   titlebar_tab 共用同一 id，两处都会尝试登记同名命令；若后注册者
        #   覆盖，命令语义会从「打开浮动卡（带 per-window context）」漂移成
        #   「点标题栏 tab」。热重载时 unload_plugin 已清空账本，本条不阻碍重载。
        existing = self._ui_commands.get(name)
        if existing is not None and owner:
            if existing[2] != owner:
                raise ValueError(f"界面命令已被占用 {name}")
            return
        self._ui_commands[name] = (description or "", handler, owner, override_external)
        self._ui_commands_version += 1
        self._apply_ui_command(name)

    def get_ui_commands_version(self) -> int:
        """账本版本号（每次 UI 命令增删 +1；供消费端缓存失效判定）"""
        return self._ui_commands_version

    def _resolve_ui_command_shortcut(self, name: str, owner: str, cmd_mgr) -> str:
        """解析 UI 命令应使用的快捷键（shortcuts.json 为最高优先级）

        来源优先级：
        1. ``shortcuts.json[name]`` —— 用户在快捷键管理器为 UI 命令设的键
        2. 旧名迁移：旧版把同插件的 UI 入口命名为 ``<owner>:<base_id>``，
           用户键存在旧名下。合并成短名后该键会失配 → 一次性搬到新名并删旧键
           （幂等：迁完旧键即不存在）
        3. 同源 md frontmatter —— UI 入口与本插件 ``commands/*.md`` 同名合并时，
           用户可能把键设在 md 那条上，沿用之，否则合并后键凭空消失
        """
        mapping = load_ui_command_shortcuts()
        if name in mapping:
            return mapping[name]
        if owner and ":" not in name:
            legacy_key = f"{owner}:{name}"
            if legacy_key in mapping:
                legacy = mapping[legacy_key]
                if update_ui_command_shortcuts({name: legacy, legacy_key: None}, migrating=True):
                    logger.info(f"[UIPluginRegistry] 快捷键迁移: {legacy_key} → {name} ({legacy})")
                return legacy
        existing = cmd_mgr.get_command(name)
        if existing is not None and owner and existing.source == f"plugin:{owner}":
            return existing.shortcut
        return ""

    def _rebind_shortcuts_if_alive(self, name: str) -> None:
        """UI 命令快捷键变动后重建 QShortcut（环境守卫：无 QApplication / 无活窗口跳过）

        _rebind 会惰性创建 TrayManager 单例，启动早期/无头环境（测试）拉起托盘
        会 native crash；冷启动场景由主窗口初始化的 _register_command_shortcuts 兜底。
        """
        try:
            from PyQt5.QtWidgets import QApplication

            from . import window_registry

            if QApplication.instance() is not None and window_registry.alive_window_instances():
                from .dependencies import builtin_commands

                logger.debug(f"[UIPluginRegistry] UI 命令 /{name} 快捷键变动，重建 QShortcut 绑定")
                builtin_commands.rebind_command_shortcuts()
        except Exception:
            logger.warning(f"[UIPluginRegistry] /{name} 快捷键重绑失败", exc_info=True)

    def _apply_ui_command(self, name: str) -> None:
        """把账本中的一条命令落到 CommandManager + FunctionCommandHandlers（幂等）

        override_external=False 且已存在同名外部命令（非本账本所有）时主动跳过，
        保持「不抢占系统命令」语义；此时该名不进 ``_ui_applied_names``，
        卸载也不会误删外部命令。
        """
        spec = self._ui_commands.get(name)
        if spec is None:
            return
        description, handler = spec[0], spec[1]
        owner = spec[2] if len(spec) > 2 else ""
        override_external = spec[3] if len(spec) > 3 else True
        try:
            from .dependencies import builtin_commands
            from .dependencies import engine_commands, command_parser
        except Exception:
            return
        cmd_mgr = engine_commands()
        # 让位分支：同名外部命令存在且本入口声明不抢占（浮动卡/输入按钮等）。
        # 同源特例：该外部命令正是**本插件自己的 commands/*.md**（source=plugin:<owner>）
        # 时，两者是同一动作的两种入口（md 提供描述与稳健 handler，UI 入口提供
        # 上下文）。此处不接管 handler（卸载 UI 组件后命令仍需由 commands 组件
        # 维持），只把用户快捷键同步过去，并在 _ui_command_names 里登记——这样
        # 快捷键管理器把该名按 UI 命令处理，键写入 shortcuts.json（而不是再抄一份
        # md 到 user-custom 造成双写）。
        if cmd_mgr.has_command(name) and name not in self._ui_applied_names and not override_external:
            existing_cmd = cmd_mgr.get_command(name)
            if existing_cmd is not None and owner and existing_cmd.source == f"plugin:{owner}":
                self._ui_command_names.add(name)
                synced = self._resolve_ui_command_shortcut(name, owner, cmd_mgr)
                if existing_cmd.shortcut != synced:
                    cmd_mgr.register(
                        name=name,
                        command_type=existing_cmd.type,
                        description=existing_cmd.description or description,
                        argument_hint=existing_cmd.argument_hint,
                        prompt_text=existing_cmd.prompt_text,
                        parameters=existing_cmd.parameters,
                        shortcut=synced,
                        prompt_sections=existing_cmd.prompt_sections,
                        source=existing_cmd.source,
                    )
                    self._rebind_shortcuts_if_alive(name)
            return
        # handler 始终刷新：命令可能被 register_all_commands 清空后由本账本重建，
        # 且热重载后闭包指向新实例
        builtin_commands.FunctionCommandHandlers.register(name, handler)
        # 快捷键来源见 _resolve_ui_command_shortcut。同名外部命令已注册时（如旧版
        # 兜底 md 残留，先于 UI 注册且带过期 shortcut），也重注册覆盖；register
        # 同名同类型时保留旧 parameters/prompt_text，此处覆盖只影响 shortcut/description。
        saved_shortcut = self._resolve_ui_command_shortcut(name, owner, cmd_mgr)
        explicit_clear = not saved_shortcut and name in (_shortcuts_cache or {})
        if not cmd_mgr.has_command(name) or saved_shortcut or explicit_clear:
            cmd_mgr.register(
                name=name,
                command_type=command_parser.CommandType.FUNCTION,
                description=description,
                argument_hint="",
                shortcut=saved_shortcut,
                source=f"plugin:{owner}" if owner else "",
            )
        self._ui_applied_names.add(name)
        self._ui_command_names.add(name)
        if saved_shortcut or explicit_clear:
            self._rebind_shortcuts_if_alive(name)

    def unregister_ui_command(self, name: str) -> None:
        """注销单条 UI 命令（账本 + CommandManager + 处理器三处同步）

        仅删除「本账本确已接管」的命令；外部同名命令（曾被让位）不动。
        让位但同源（插件的 md 命令）的场景须摘掉 ``_ui_command_names`` 标记：
        否则卸载 UI 组件后该 md 命令仍被当成 UI 命令，快捷键会被写进
        shortcuts.json 而非 md，重启后与本插件 md 的 frontmatter 打架。
        """
        spec = self._ui_commands.pop(name, None)
        if name not in self._ui_applied_names:
            # 让位分支只登记了 _ui_command_names，未接管命令本体
            if spec is not None and name in self._ui_command_names:
                try:
                    from .dependencies import engine_commands

                    existing = engine_commands().get_command(name)
                    owner = spec[2] if len(spec) > 2 else ""
                    if existing is not None and owner and existing.source == f"plugin:{owner}":
                        self._ui_command_names.discard(name)
                        self._ui_commands_version += 1
                except Exception:
                    pass
            return
        self._ui_commands_version += 1
        self._ui_applied_names.discard(name)
        self._ui_command_names.discard(name)
        try:
            from .dependencies import builtin_commands
            from .dependencies import engine_commands

            engine_commands().unregister(name)
            builtin_commands.FunctionCommandHandlers._handlers.pop(name, None)
        except Exception:
            pass
        # 注销带快捷键的 UI 命令后重建 QShortcut，清掉幽灵绑定（环境守卫同 _apply_ui_command）
        if load_ui_command_shortcuts().get(name, ""):
            self._rebind_shortcuts_if_alive(name)

    def unregister_ui_commands(self, owner: str) -> None:
        """按归属插件批量注销其全部 UI 命令（含浮动卡 / 工作台页 / 工作区页）"""
        from .session_events import batch_command_shortcuts

        with batch_command_shortcuts():
            for name in [n for n, spec in self._ui_commands.items() if spec[2] == owner]:
                self.unregister_ui_command(name)

    def get_ui_commands(self) -> Dict[str, tuple]:
        """返回账本快照（诊断/测试用）"""
        return dict(self._ui_commands)

    # ── 布局服务挂载位置（desktop-studio）──

    def note_layout_mount(self, mount_id: str, plugin_name: str, places: list) -> None:
        """登记插件经布局服务产生的界面位置，供全量插件位置清单使用。"""
        key = str(mount_id or "").strip()
        if not key or not plugin_name:
            return
        # 旧实例在热重载后不会重跑 __init__；按需建表，避免卸载清理报 AttributeError。
        table = getattr(self, "_layout_mounts", None)
        if table is None:
            table = self._layout_mounts = {}
        table[key] = {
            "plugin_name": str(plugin_name),
            "places": [dict(p) for p in places or () if isinstance(p, dict)],
        }

    def remove_layout_mount(self, mount_id: str) -> None:
        """撤掉一条布局挂载位置登记（挂载层卸载/工坊关闭时）。"""
        table = getattr(self, "_layout_mounts", None)
        if table is not None:
            table.pop(str(mount_id or ""), None)

    def get_layout_mounts(self) -> List[Dict[str, Any]]:
        """当前存活的布局挂载位置清单（副本）。"""
        table = getattr(self, "_layout_mounts", None) or {}
        return [{"mount_id": key, **value} for key, value in table.items()]

    def _register_command_for_card(self, card_info: FloatingCardInfo) -> None:
        """为浮动卡片自动注册对应 FUNCTION 命令"""
        # 命名空间规则：
        # - card_id 已含 ":"（如 "plug-a:mycard"）→ 直接使用
        # - card_id 是简单名且 plugin_name == "system" → 使用短名
        # - card_id 是简单名且不等于 plugin_name → 使用 plugin_name:card_id 形式
        # - card_id == plugin_name（如 "plugin-marketplace" 插件的 card_id 也是这个名字）→ 短名
        if ":" in card_info.card_id:
            cmd_name = card_info.card_id
        elif card_info.plugin_name == "system" or card_info.card_id == card_info.plugin_name:
            cmd_name = card_info.card_id
        else:
            cmd_name = f"{card_info.plugin_name}:{card_info.card_id}"

        def _handler(args: str, cid=card_info.card_id):
            listing = self._titlebar_lists.get(cid)
            if listing is not None and listing.plugin_name == card_info.plugin_name:
                self.invoke_titlebar_tab(cid)
            else:
                self._show_floating_card(cid)

        self._card_command_names[card_info.card_id] = cmd_name
        self.register_ui_command(
            cmd_name,
            card_info.title or f"打开 {card_info.card_id}",
            _handler,
            owner=card_info.plugin_name,
            # 保持既有语义：同名系统命令优先，浮动卡不抢占
            override_external=False,
        )

    # ── 工作台页命令（register_workbench_tab 联动） ──

    def _ui_command_name(self, base_id: str, plugin_name: str) -> str:
        """UI 命令名：优先短名（base_id）

        已在账本中被**其它插件**占用、或与系统/内置命令同名时，加
        ``<plugin>:`` 前缀（避免让位后命令消失，也避免抢占系统命令）。

        例外：同名命令的 source 恰是**本插件自己**（``plugin:<plugin_name>``，
        即该插件自己的 commands/*.md），说明两者是同一动作的两种入口 →
        复用短名合并成一条，不再出现 ``/x`` 与 ``/plug:x`` 双行（用户会以为
        是两个可分别设键的命令，设成同键后 Qt 判 ambiguous 直接全失效）。
        """
        if ":" in base_id:
            return base_id
        existing = self._ui_commands.get(base_id)
        if existing is not None and existing[2] not in ("", plugin_name):
            return f"{plugin_name}:{base_id}"
        if base_id not in self._ui_applied_names:
            try:
                from .dependencies import engine_commands

                cmd = engine_commands().get_command(base_id)
                if cmd is not None and not (plugin_name and cmd.source == f"plugin:{plugin_name}"):
                    return f"{plugin_name}:{base_id}"
            except Exception:
                pass
        return base_id

    def _active_host_window(self):
        """当前活跃对话窗口（UI 命令派发上下文用）；不可用时 None"""
        try:
            from .widgets.tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
            return tm.get_current_window() if tm is not None else None
        except Exception:
            return None

    def _register_command_for_workbench_tab(self, info: WorkbenchTabInfo) -> None:
        """为工作台页注册「打开该页」命令（对齐浮动卡语义）"""
        cmd_name = self._ui_command_name(info.page_id, info.plugin_name)

        def _handler(args: str, pid=info.page_id):
            self.open_workbench_tab(pid)

        self._workbench_tab_command_names[info.page_id] = cmd_name
        self.register_ui_command(
            cmd_name,
            f"打开工作台页 · {info.label or info.page_id}",
            _handler,
            owner=info.plugin_name,
        )

    # ── 输入区按钮 / 侧边栏项 / 标题栏 tab 联动命令 ──

    def _register_command_for_input_button(self, info: "InputButtonInfo") -> None:
        """为输入区插件按钮注册命令（等价于点击该按钮）"""
        if getattr(info, "on_click", None) is None:
            return
        cmd_name = self._ui_command_name(info.button_id, info.plugin_name)

        def _handler(args: str, bid=info.button_id):
            self.invoke_input_button(bid)

        self.register_ui_command(
            cmd_name,
            f"输入区按钮 · {info.tooltip or info.button_id}",
            _handler,
            owner=info.plugin_name,
            override_external=False,
        )

    def invoke_input_button(self, button_id: str) -> None:
        """命令处理器：等价点击输入区插件按钮（主线程，派发 on_click(context)）"""
        info = self._input_buttons.get(button_id)
        win = self._active_host_window()
        if info is None or getattr(info, "on_click", None) is None or win is None:
            return
        try:
            info.on_click(callback_context(info.plugin_name, win, {"button_id": info.button_id}))
        except Exception as e:
            logger.warning(f"[UIPluginRegistry] 输入按钮 {button_id} 命令派发失败: {e}")

    def _register_command_for_sidebar_item(self, info: "SidebarItemInfo") -> None:
        """为侧边栏插件项注册命令（等价于点击该项）"""
        if getattr(info, "on_click", None) is None:
            return
        cmd_name = self._ui_command_name(info.item_id, info.plugin_name)

        def _handler(args: str, iid=info.item_id):
            self.invoke_sidebar_item(iid)

        self.register_ui_command(
            cmd_name,
            f"侧边栏 · {info.label or info.item_id}",
            _handler,
            owner=info.plugin_name,
            override_external=False,
        )

    def invoke_sidebar_item(self, item_id: str) -> None:
        """命令处理器：等价点击侧边栏插件项（主线程，派发 on_click(context)）"""
        info = self._sidebar_items.get(item_id)
        win = self._active_host_window()
        if info is None or getattr(info, "on_click", None) is None or win is None:
            return
        try:
            info.on_click(callback_context(info.plugin_name, win, {"item_id": info.item_id}))
        except Exception as e:
            logger.warning(f"[UIPluginRegistry] 侧边栏项 {item_id} 命令派发失败: {e}")

    def _register_command_for_titlebar_tab(self, info: "TitlebarTabInfo") -> None:
        """为标题栏常驻 tab 注册命令（等价于点击该 tab）"""
        if info.on_click is None and info.tab_id not in self._titlebar_lists:
            return
        cmd_name = self._ui_command_name(info.tab_id, info.plugin_name)

        def _handler(args: str, tid=info.tab_id):
            if tid in self._titlebar_tabs:
                self.invoke_titlebar_tab(tid)
            elif self._card_command_names.get(tid) == cmd_name:
                # tab 先于同名卡注册时，两者共用本处理器。单独移除 tab 后保留卡片命令。
                self._show_floating_card(tid)

        self.register_ui_command(
            cmd_name,
            f"标题栏 · {info.label or info.tab_id}",
            _handler,
            owner=info.plugin_name,
            override_external=False,
        )

    def invoke_titlebar_tab(self, tab_id: str) -> None:
        """命令处理器：等价点击标题栏常驻 tab（主线程，on_click() 无参）"""
        info = self._titlebar_tabs.get(tab_id)
        if info is None:
            return
        from .widgets.tab_manager_window import TabManagerWindow

        window = TabManagerWindow.get_instance()
        if window is not None:
            window.activate_registered_titlebar_tab(tab_id)
        elif info.on_click is not None:
            self.dispatch_titlebar_callback(info)

    @staticmethod
    def dispatch_titlebar_callback(info: TitlebarTabInfo) -> None:
        try:
            if info.on_click is not None:
                info.on_click()
        except Exception:
            logger.exception(f"[UIPluginRegistry] {info.plugin_name}/{info.tab_id} 标题栏回调失败")

    def open_workbench_tab(self, page_id: str) -> None:
        """命令处理器：展开右侧工作台并定位到指定插件页（主线程）"""
        try:
            from .widgets.tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
            if tm is not None:
                tm.open_workbench_tab(page_id)
        except Exception as e:
            logger.warning(f"[UIPluginRegistry] open_workbench_tab({page_id}) 失败: {e}")

    def _resolve_global_host(self):
        """获取 Tab 管理器全局卡片宿主（Tab 模式下浮动卡片统一挂这里）

        Returns:
            TabManagerWindow 实例（具备 _card_manager/_window_id/四向容器属性），
            不可用时返回 None（回退到 per-window 模式）。

        探测顺序：协议优先（实现 as_ui_host）→ 鸭子属性兜底（legacy 路径）。
        """
        try:
            from .widgets.tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
            if tm is not None:
                # 协议优先：宿主实现 as_ui_host() 即直接采用（二期 UIModule 全走此路径）
                if callable(getattr(tm, "as_ui_host", None)):
                    return tm.as_ui_host()
            if tm is not None and getattr(tm, "_card_manager", None) is not None:
                return tm
        except Exception:
            pass
        return None

    @staticmethod
    def _dock_key(widget) -> str:
        # 相同插件可以同时打开多个页面，例如不同会话的草稿。
        return f"docked:{id(widget)}"

    def draft_plugin_edit(self, plugin: str, title: str, entry: str, position: str = "", *, host=None) -> None:
        from .qt.info_bar import InfoBar

        from .widgets.cards.card_dock_handle import write_plugin_edit_draft

        host = host or self._resolve_global_host() or self._active_host_window()
        if host is None or not plugin:
            return
        try:
            write_plugin_edit_draft(host, plugin, title, entry=entry, position=position)
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning(f"[UIPluginRegistry] 无法准备插件修改草稿: {exc}")
            InfoBar.warning(title="无法准备插件修改草稿", content=str(exc), parent=host)

    def begin_entry_drag(self, host, kind: str, key: str, start) -> bool:
        """Use a registration as the source; create nothing until a position is chosen."""
        from PyQt5.QtWidgets import QWidget

        from .widgets.cards import card_dock_handle as dock

        if not isinstance(host, QWidget) or kind not in ("card", "window", "sidebar", "workbench"):
            return False
        panel = getattr(host, "workbench_panel", None)
        if kind == "workbench" and panel is None:
            return False
        catalog = {
            "card": self._floating_cards,
            "window": self._windows,
            "sidebar": self._sidebar_items,
            "workbench": self._workbench_tabs,
        }[kind]
        registered = catalog.get(key)
        if registered is None:
            return False
        card_id = key if kind == "card" else ""
        if kind == "sidebar":
            card_id = self.sidebar_card_id(key)
        card = self._floating_cards.get(card_id)
        plugin = registered.plugin_name
        allow_move = kind in ("window", "workbench") or card is not None
        title = getattr(registered, "title", None) or getattr(registered, "label", None) or key

        def drop(target, position=None):
            if catalog.get(key) is not registered:
                return
            current_window = getattr(host, "get_current_window", lambda: None)()
            if target == "modify":
                position = "right" if kind == "workbench" else self.card_placement(card_id)
                if kind == "window":
                    position = self.window_placement(key) or "window"
                self.draft_plugin_edit(plugin, title, key, position, host=host)
            elif kind == "workbench":
                if target == "right":
                    panel.open_plugin_page(key, activate=True)
                    return
                widget = self.docked_workbench_page(key)
                if target == "destroy":
                    if widget is not None:
                        self.destroy_floating_card(self._dock_key(widget), main_widget=current_window)
                    else:
                        panel.close_plugin_page(key)
                    return
                if widget is not None:
                    self.move_and_reveal_card(self._dock_key(widget), target, current_window, position=position)
                    return
                already_open = panel.get_plugin_page(key) is not None
                if panel.open_plugin_page(key, activate=False):
                    widget = panel.get_plugin_page(key)
                    if widget is not None and not self._dock_plugin_widget(
                        widget, self._dock_key(widget), target, "page", key, current_window, position=position
                    ) and not already_open:
                        panel.close_plugin_page(key, user=False)
            elif kind == "window":
                if target == "destroy":
                    if key in self._open_windows:
                        self.close_window(key)
                elif target == "window" and position is not None:
                    self.open_window(key, position=position)
                else:
                    self.move_window_to(key, target, main_widget=current_window)
            elif card is not None and self._floating_cards.get(card_id) is card:
                if target == "destroy":
                    self.destroy_floating_card(card_id, main_widget=current_window)
                else:
                    self.move_and_reveal_card(card_id, target, current_window, position=position)

        dock.PluginEntryDrag(
            host,
            start,
            title,
            drop,
            home="window" if kind == "window" else "",
            allow_move=allow_move,
            on_detach=(lambda point: drop("window", point)) if allow_move else None,
        )
        return True

    def window_placement(self, window_id: str) -> str:
        widget = getattr(self._open_windows.get(window_id), "_content", None)
        if widget is None:
            return ""
        return self.card_placement(self._dock_key(widget))

    def move_window_to(self, window_id: str, target: str, main_widget=None) -> bool:
        """独立窗口从菜单和拖放均可直接进入停靠区，已有页面沿用原窗口壳。"""
        info = self._windows.get(window_id)
        if info is None:
            return False
        if target == "window":
            return self.open_window(window_id) is not None
        if target not in _CARD_POSITIONS:
            return False
        win = self._open_windows.get(window_id)
        created = win is None
        if created:
            win = self._create_plugin_window(info)
        widget = getattr(win, "_content", None)
        if widget is not None:
            key = self._dock_key(widget)
            if key in self._floating_cards:
                return self.move_and_reveal_card(key, target, main_widget)
            if self._dock_plugin_widget(widget, key, target, "window", window_id, main_widget):
                return True
        if created:
            self.close_window(window_id)
        return False

    def move_and_reveal_card(self, card_id: str, target: str, main_widget=None, *, position=None) -> bool:
        """拖放或选择菜单位置后只打开一次。启动器的落点只作用于本次新页。"""
        card = self._floating_cards.get(card_id)
        if card is None or (target not in _CARD_POSITIONS and target != "window"):
            return False
        launcher = (card.metadata or {}).get("launcher_command")
        if launcher:
            command = self._ui_commands.get(launcher)
            if not command or command[2] != card.plugin_name:
                return False
            previous = self._launcher_drop
            self._launcher_drop = (card.plugin_name, target, main_widget, position)
            try:
                self._show_floating_card(card_id, main_widget=main_widget)
                return self._launcher_drop is None
            finally:
                self._launcher_drop = previous
        if target == "window":
            return self._detach_floating_card(card_id, main_widget, position=position)
        if not self.move_floating_card(card_id, target, main_widget=main_widget):
            return False
        self.reveal_floating_card(card_id, main_widget=main_widget)
        return True

    def bind_plugin_handle(
        self, widget: Any, origin: str, source_id: str, *, window_id: str = "", title: str = ""
    ) -> Any:
        """非浮动卡入口也使用同一个抓手。只在离开原宿主时临时登记卡片。"""
        from PyQt5.QtWidgets import QWidget

        if not isinstance(widget, QWidget):
            return
        from .widgets.cards.card_dock_handle import CardDockHandle

        source = weakref.ref(widget)

        def move(side: str) -> None:
            current = source()
            if current is None:
                return
            key = source_id if origin == "tab" else self._dock_key(current)
            if key in self._floating_cards:
                if self.get_floating_card_widget(key) is current:
                    self.move_floating_card(key, side)
            elif origin == "completion":
                self.move_floating_card(source_id, side, self._window_main_widgets.get(window_id))
            else:
                self._dock_plugin_widget(current, key, side, origin, source_id)

        def detach(position) -> None:
            current = source()
            if not self._widget_alive(current):
                return
            key = source_id if origin == "tab" else self._dock_key(current)
            if origin == "window":
                win = self._open_windows.get(source_id)
                if getattr(win, "_content", None) is current:
                    self.open_window(source_id, position=position)
            elif key in self._floating_cards:
                self._detach_floating_card(key, position=position)
            elif origin == "completion":
                mw = self._window_main_widgets.get(window_id)
                if self.get_floating_card_widget(source_id, mw) is current:
                    self._detach_floating_card(source_id, mw, position=position)
            else:
                self._dock_plugin_widget(current, key, "window", origin, source_id, position=position)

        def destroy() -> None:
            current = source()
            if current is None:
                return
            self.destroy_bound_card(current, origin, source_id, window_id=window_id)

        home = origin if origin in ("completion", "window") else ""
        info = {
            "window": self._windows,
            "completion": self._floating_cards,
            "page": self._workbench_tabs,
        }.get(origin, {}).get(source_id)
        if origin == "workspace":
            info = self.get_workspace_page(source_id)
        plugin = self._plugin_tabs.get(source_id, {}).get("plugin", "") if origin == "tab" else getattr(info, "plugin_name", "")
        handle = CardDockHandle(widget, home=home, title=title, allow_modify=bool(plugin))
        handle.moveRequested.connect(move)
        handle.detachRequested.connect(detach)
        handle.destroyRequested.connect(destroy)
        if plugin:
            def modify():
                current = source()
                if current is None:
                    return
                key = source_id if origin == "tab" else self._dock_key(current)
                current_info = self._floating_cards.get(key)
                self.draft_plugin_edit(plugin, handle.title, source_id, getattr(current_info, "container", origin))

            handle.modifyRequested.connect(modify)
        return handle

    def destroy_bound_card(self, widget: Any, origin: str, source_id: str, *, window_id: str = "") -> bool:
        """销毁 bind_plugin_handle 绑定的页面/窗口/卡片实例（拖动到垃圾桶或 Delete）。

        Returns:
            True 表示已销毁或已交由关闭确认处理；插件 on_close 否决时返回 False。
        """
        key = source_id if origin == "tab" else self._dock_key(widget)
        info = self._floating_cards.get(key)
        if isinstance(info, _DockedPlugin):
            return self._destroy_docked_plugin(key, info)
        owner = self._window_main_widgets.get(window_id) if window_id else None
        if origin == "tab":
            return bool(self._on_plugin_tab_close_requested(source_id))
        if origin == "page":
            panel = self._workbench_panel()
            if panel is None:
                return False
            try:
                if panel.get_plugin_page(source_id) is not widget:
                    return False
            except Exception:
                return False
            closer = getattr(panel, "close_plugin_page", None)
            return bool(closer(source_id, user=True)) if callable(closer) else False
        if origin == "window":
            win = self._open_windows.get(source_id)
            if win is None or getattr(win, "_content", None) is not widget:
                return False
            return self.close_window(source_id)
        if origin == "workspace":
            return self._destroy_workspace_page(source_id)
        if origin == "completion":
            return self.destroy_floating_card(source_id, main_widget=owner)
        return False

    def destroy_floating_card(self, card_id: str, main_widget=None) -> bool:
        """关闭插件卡片并销毁控件实例（下次打开重新创建）。

        拖到换位落点的垃圾桶或抓手按 Delete 时使用，给没有关闭按钮的插件
        一条关闭途径。动态插件页签的 on_close 返回 False 时取消。
        """
        info = self._floating_cards.get(card_id)
        if info is None:
            return False
        if getattr(info, "container", None) == "completion":
            key = self._completion_key(card_id, main_widget)
            if key != card_id:
                card_id = key
                info = self._floating_cards.get(card_id)
                if info is None:
                    return False
        if not isinstance(info, _DockedPlugin) and self._detached_windows:
            _, mw = self._floating_card_hosts(card_id, main_widget)
            key = self._detached_card_key(card_id, mw)
            if key != card_id:
                return self.close_window(key)
        if isinstance(info, _DockedPlugin):
            return self._destroy_docked_plugin(card_id, info)
        return self._destroy_floating_card_instance(card_id, main_widget)

    def _destroy_docked_plugin(self, key: str, info: _DockedPlugin) -> bool:
        """销毁已拖出的页面/页签/窗口实例，不保留缓存。"""
        if info.origin in ("tab", "page"):
            return bool(self.close_docked_workbench_tab(key))
        if info.origin == "window":
            return self.close_window(info.source_id)
        if info.origin == "workspace" and self._destroy_workspace_page(info.source_id):
            self._discard_docked_page(key)
            return True
        self._discard_docked_page(key)
        return True

    def _destroy_workspace_page(self, page_id: str) -> bool:
        host = self._resolve_global_host()
        pages = getattr(host, "_workspace_page_host", None)
        destroy = getattr(pages, "destroy_page", None)
        return bool(destroy(page_id)) if callable(destroy) else False

    def _destroy_floating_card_instance(self, card_id: str, main_widget=None) -> bool:
        """关闭并销毁浮动卡片缓存实例（保留注册，下次打开重建）。"""
        if card_id not in self._floating_cards:
            return False
        if card_id in self._workbench_card_tabs:
            self._close_workbench_card_tab(card_id)
        for window_id, instances in list(self._card_widget_instances.items()):
            widget = instances.pop(card_id, None)
            if widget is None:
                continue
            mw = self._window_main_widgets.get(window_id) or main_widget
            if mw is not None:
                self._unmount_card(mw, window_id, card_id, widget)
            if self._widget_alive(widget):
                try:
                    widget.hide()
                    widget.setParent(None)
                    widget.deleteLater()
                except Exception:
                    pass
        for groups in (self._tab_card_visibility, self._workbench_card_scopes):
            for cards in groups.values():
                cards.discard(card_id)
        self._card_tab_titles.pop(card_id, None)
        return True

    def _dock_plugin_widget(
        self, widget, key, side, origin, source_id, mw=None, *, new_tab=False, position=None
    ) -> bool:
        """摘下原页面并交给目标容器或弹窗。保留原实例、作用域和信号。"""
        host = self._resolve_global_host()
        panel = getattr(host, "workbench_panel", None)
        if host is None or panel is None or getattr(host, "_card_manager", None) is None:
            return False
        destination = self._composer_host(mw) if side == "completion" else host
        if side == "completion" and not self._can_dock_at_composer(destination, key):
            return False
        if side in ("full", "top") and host._card_manager.is_card_visible("question", host._window_id):
            return False
        scope = self._resolve_tab_scope()
        owner_window = ""
        unmount = None
        fresh_completion = origin == "completion" and widget is None
        if origin == "completion":
            if mw is None or getattr(mw, "_completion_container", None) is None:
                return False
            info = self._floating_cards[source_id]
            owner, title = info.plugin_name, info.title
            owner_window = mw._window_id
            scope = self._completion_session_id(mw) or scope
            if fresh_completion:
                # 初次从入口拖出时直接挂到目标，不闪开输入框，也不挤掉另一份补全。
                self._window_main_widgets[owner_window] = mw
                self._completion_scope[owner_window] = self._completion_session_id(mw)
                self._card_widget_instances.setdefault(owner_window, {})
                widget = self._create_plugin_card(info, mw._completion_container, owner_window)
                key = self._dock_key(widget)
            else:
                def unmount_completion():
                    self._card_widget_instances[owner_window].pop(source_id)
                    self._unmount_card(mw, owner_window, source_id, widget)
                    if hasattr(widget, "set_completion_budget"):
                        widget.set_completion_budget(None)

                unmount = unmount_completion
        elif origin == "window":
            win = self._open_windows.get(source_id)
            if win is None or win._content is not widget or side == "window":
                return False
            owner, title = win._info.plugin_name, win._info.title
            unmount = win.hide
        elif origin == "workspace":
            page = self.get_workspace_page(source_id)
            if page is None or side == "full" or host._content_area.currentWidget() is not widget:
                return False
            owner, title = page.plugin_name, page.title

            def unmount_workspace():
                host._show_conversation_view()
                host._content_area.removeWidget(widget)

            unmount = unmount_workspace
        elif origin == "page":
            page = self._workbench_tabs.get(source_id)
            if page is None or side == "right" or panel.get_plugin_page(source_id) is not widget:
                return False
            owner, title = page.plugin_name, page.label

            def unmount_page():
                panel.detach_plugin_page(source_id)

            unmount = unmount_page
        else:
            entry = self._plugin_tabs.get(key)
            if (
                side == "right"
                or entry is None
                or entry["widget"] is not widget
                or (not new_tab and key not in self._plugin_tabs_mounted)
            ):
                return False
            owner, title = entry["plugin"], entry["title"]
            if not new_tab:
                def unmount_tab():
                    self._plugin_tabs_mounted.discard(key)
                    panel.close_card_tab(key, user=True)

                unmount = unmount_tab
        info = _DockedPlugin(
            owner,
            key,
            type(widget),
            side,
            title or source_id,
            metadata={"hide_sidebar": True},
            origin=origin,
            source_id=source_id,
            scope=scope,
            owner_window=owner_window,
        )
        if side == "window":
            opened = self._open_detached_window(info, widget, unmount, position, initialize=fresh_completion)
            if not opened and fresh_completion:
                widget.deleteLater()
            return opened
        if unmount is not None:
            unmount()
        if side in ("full", "top", "bottom") and host.is_workbench_fullscreen():
            host.set_workbench_fullscreen(False)
        self._floating_cards[key] = info
        self._card_widget_instances.setdefault(destination._window_id, {})[key] = widget
        widget._drifox_pending_mount = True
        self._show_floating_card(key, main_widget=destination, resume=True)
        if fresh_completion and callable(getattr(widget, "show_card", None)):
            try:
                widget.show_card()
            except Exception:
                logger.exception("[UIPluginRegistry] 输入框插件 %s 初始化失败", source_id)
        return True

    def _open_detached_window(self, info, widget, unmount, position, *, initialize=False) -> bool:
        """先准备窗口壳，成功后迁入原控件，避免建窗失败时把页面摘丢。"""
        from PyQt5.QtWidgets import QWidget

        if not isinstance(widget, QWidget) or not self._widget_alive(widget):
            return False
        key = info.card_id
        window_info = WindowInfo(info.plugin_name, key, type(widget), title=info.title or info.source_id)
        try:
            from .widgets.plugin_window import PluginWindow

            win = PluginWindow(window_info, on_close=lambda: self.close_window(key))
        except Exception:
            logger.exception("[UIPluginRegistry] 创建拖出的插件窗口失败: {}", info.source_id)
            return False
        if unmount is not None:
            unmount()
        self._floating_cards[key] = info
        self._detached_windows[key] = win
        win.attach_content(widget)
        if initialize and callable(getattr(widget, "show_card", None)):
            try:
                widget.show_card()
            except Exception:
                logger.exception("[UIPluginRegistry] 初始化拖出的插件卡片失败: {}", info.source_id)
        win.present(position)
        return True

    def _detached_card_key(self, card_id, mw) -> str:
        """普通卡片的注册位置不变，单独查找当前宿主已经弹出的实例。"""
        window_id = getattr(mw, "_window_id", None)
        for key in self._detached_windows:
            info = self._floating_cards.get(key)
            if (
                isinstance(info, _DockedPlugin)
                and info.origin == "card"
                and info.source_id == card_id
                and info.owner_window == window_id
            ):
                return key
        return card_id

    def _detach_floating_card(self, card_id, main_widget=None, *, position=None) -> bool:
        from dataclasses import replace

        info = self._floating_cards.get(card_id)
        if info is None:
            return False
        _, mw = self._floating_card_hosts(card_id, main_widget)
        key = self._completion_key(card_id, mw) if info.session_bound else self._detached_card_key(card_id, mw)
        if key != card_id:
            return self._detach_floating_card(key, position=position)
        win = self._detached_windows.get(card_id)
        if win is not None:
            win.present(position)
            return True
        if isinstance(info, _DockedPlugin) and info.origin == "window":
            return self.open_window(info.source_id, position=position) is not None
        widget = self.get_floating_card_widget(card_id, mw)
        if isinstance(info, _DockedPlugin):
            detached = replace(info, container="window", title=self._card_tab_titles.get(card_id) or info.title)
            return self._open_detached_window(detached, widget, lambda: self._take_docked_page(card_id), position)
        if info.session_bound:
            return self._dock_plugin_widget(
                widget, self._dock_key(widget), "window", "completion", card_id, mw, position=position
            )
        window_id = getattr(mw, "_window_id", None)
        if not window_id or getattr(mw, "_card_manager", None) is None:
            return False
        fresh = widget is None
        if fresh:
            self._window_main_widgets[window_id] = mw
            widget = self._create_plugin_card(info, mw, window_id)
        detached = _DockedPlugin(
            info.plugin_name,
            self._dock_key(widget),
            type(widget),
            "window",
            self._card_tab_titles.get(card_id) or info.title or card_id,
            metadata={"hide_sidebar": True},
            origin="card",
            source_id=card_id,
            owner_window=window_id,
        )

        def unmount():
            self._card_widget_instances[window_id].pop(card_id)
            if self._workbench_card_tabs.get(card_id) == window_id:
                self._close_workbench_card_tab(card_id)
            else:
                if info.container == "full" and callable(getattr(mw, "detach_replace_tab", None)):
                    mw.detach_replace_tab(card_id)
                self._unmount_card(mw, window_id, card_id, widget)
            if info.container == "completion" and callable(getattr(widget, "set_completion_budget", None)):
                widget.set_completion_budget(None)
            # 同一个卡片实例已在独立窗，不再从其他对话的打开记录重建一份。
            for groups in (self._tab_card_visibility, self._workbench_card_scopes):
                for cards in groups.values():
                    cards.discard(card_id)

        opened = self._open_detached_window(detached, widget, None if fresh else unmount, position, initialize=fresh)
        if not opened and fresh:
            widget.deleteLater()
        return opened

    def _redock_detached_window(self, info, container, destination) -> bool:
        from dataclasses import replace

        window_id = getattr(destination, "_window_id", None)
        if not window_id or getattr(destination, "_card_manager", None) is None:
            return False
        key = info.card_id
        widget = self._take_docked_page(key)
        if widget is None:
            return False
        if info.origin == "card":
            key = info.source_id
            if not self.move_floating_card(key, container, destination):
                self._open_detached_window(info, widget, None, None)
                return False
        else:
            self._floating_cards[key] = replace(info, container=container)
        if container in ("full", "top", "bottom"):
            host = self._resolve_global_host()
            if host is not None and host.is_workbench_fullscreen():
                host.set_workbench_fullscreen(False)
        self._card_widget_instances.setdefault(window_id, {})[key] = widget
        widget._drifox_pending_mount = True
        self._show_floating_card(key, destination, resume=True)
        return True

    def _completion_key(self, card_id, mw) -> str:
        """选择当前草稿的停靠实例，不让同名插件遮盖其他会话的编辑内容。"""
        if not getattr(self._floating_cards.get(card_id), "session_bound", False):
            return card_id
        scope = self._completion_session_id(mw) or self._resolve_tab_scope()
        for key, info in self._floating_cards.items():
            if (
                isinstance(info, _DockedPlugin)
                and info.origin == "completion"
                and info.source_id == card_id
                and info.owner_window == getattr(mw, "_window_id", None)
                and info.scope == scope
            ):
                return key
        return card_id

    def docked_workbench_page(self, page_id: str, *, take: bool = False) -> Any:
        """工作台页面按会话查找。显式移回时才解除停靠，定向投递仅取实例。"""
        scope = self._resolve_tab_scope()
        for key, info in self._floating_cards.items():
            if (
                isinstance(info, _DockedPlugin)
                and info.origin == "page"
                and info.source_id == page_id
                and info.scope == scope
            ):
                return self._take_docked_page(key) if take else self.get_floating_card_widget(key)
        return None

    def take_docked_widget(self, widget) -> bool:
        """原独立窗口或工作区重新接管自己的页面。"""
        return self._take_docked_page(self._dock_key(widget)) is not None

    def _take_docked_page(self, key: str) -> Any:
        info = self._floating_cards.get(key)
        if not isinstance(info, _DockedPlugin):
            return None
        self._floating_cards.pop(key)
        win = self._detached_windows.pop(key, None)
        if win is not None:
            if not self._widget_alive(win):
                return None
            widget = win._content
            win._content = None
            win.hide()
            if self._widget_alive(widget):
                win.layout().removeWidget(widget)
                widget.hide()
                widget.setParent(None)
            win.deleteLater()
            return widget if self._widget_alive(widget) else None
        self._card_tab_titles.pop(key, None)
        if key in self._workbench_card_tabs:
            self._close_workbench_card_tab(key)
        for groups in (self._tab_card_visibility, self._workbench_card_scopes):
            for cards in groups.values():
                cards.discard(key)
        for window_id, instances in self._card_widget_instances.items():
            widget = instances.pop(key, None)
            if widget is None:
                continue
            host = self._window_main_widgets.get(window_id)
            if info.container == "full" and host is not None:
                host.detach_replace_tab(key)
            if host is not None and info.container != "right":
                self._unmount_card(host, window_id, key, widget)
            return widget
        return None

    def close_docked_workbench_tab(self, key: str) -> Optional[bool]:
        """聊天区 × 仍由原工作台页签决定是否允许关闭。其他卡交回宿主处理。"""
        info = self._floating_cards.get(key)
        if not isinstance(info, _DockedPlugin):
            return None
        if info.origin == "tab":
            return self._on_plugin_tab_close_requested(key)
        if info.origin == "page":
            self._discard_docked_page(key)
            return True
        return None

    def _discard_docked_page(self, key: str) -> None:
        widget = self._take_docked_page(key)
        if self._widget_alive(widget):
            widget.deleteLater()

    def _return_hidden_tab(self, info: _DockedPlugin) -> None:
        """同侧其他卡片挤走工作台页时，放回后台页签，避免丢失再次打开的入口。"""
        key = info.card_id
        if self._floating_cards.get(key) is not info or info.scope != self._resolve_tab_scope():
            return
        if key in self._tab_card_visibility.get(info.scope or "", set()):
            return
        panel = self._workbench_panel()
        if panel is None:
            return
        if info.origin == "page":
            panel._append_plugin_tab(info.source_id)
        elif info.origin == "tab" and info.scope:
            self._take_docked_page(key)
            self._sync_workbench_plugin_tabs_to(info.scope, panel)

    def _restore_completion(self, info: _DockedPlugin) -> bool:
        mw = self._window_main_widgets.get(info.owner_window)
        if mw is None or self._completion_key(info.source_id, mw) != info.card_id:
            return False
        widget = self._take_docked_page(info.card_id)
        if widget is None:
            return False
        host = self._resolve_global_host()
        if host is not None:
            if host.is_workbench_fullscreen():
                host.set_workbench_fullscreen(False)
            host._show_conversation_view()
        self._card_widget_instances[info.owner_window][info.source_id] = widget
        widget._drifox_pending_mount = True
        self._show_floating_card(info.source_id, main_widget=mw, resume=True)
        return True

    @staticmethod
    def _unmount_card(host, window_id, card_id, widget):
        cm = host._card_manager
        if cm.is_card_visible(card_id, window_id):
            # 只隐藏 Qt 控件。插件的 hide_card 可能清空草稿或终止任务。
            cm.hide_card(card_id, window_id, from_widget=True)
        if hasattr(cm, "unregister_card"):
            cm.unregister_card(card_id, window_id)
            # unregister_card 同时摘除了系统卡回调，再挂载时允许重新绑定。
            getattr(host, "_system_card_ids", set()).discard(card_id)
        if UIPluginRegistry._widget_alive(widget):
            parent = widget.parent() if callable(getattr(widget, "parent", None)) else None
            if parent is not None and hasattr(parent, "remove_card"):
                parent.remove_card(card_id)

    @staticmethod
    def _can_dock_at_composer(mw, card_id):
        # 先确认目的地可用，再摘下原窗口或工作台页面。
        return (
            card_id not in ("command", "file_mention")
            and getattr(mw, "_completion_container", None) is not None
            and getattr(mw, "_card_manager", None) is not None
            and not mw._card_manager.is_card_visible("question", mw._window_id)
        )

    def move_floating_card(self, card_id: str, container: str, main_widget=None) -> bool:
        """保留每个窗口的卡片实例，只迁移布局和可见性。隐藏卡片等下次打开时再挂载。"""
        from dataclasses import replace

        info = self._floating_cards.get(card_id)
        if info is None:
            return False
        if info.session_bound:
            if container not in _CARD_POSITIONS:
                return False
            _, mw = self._floating_card_hosts(card_id, main_widget)
            key = self._completion_key(card_id, mw)
            if key != card_id:
                return self.move_floating_card(key, container)
            if container == "completion":
                return True
            widget = self.get_floating_card_widget(card_id, mw)
            key = self._dock_key(widget) if widget is not None else card_id
            return self._dock_plugin_widget(widget, key, container, "completion", card_id, mw)
        host, fallback = self._floating_card_hosts(card_id, main_widget)
        detached = self._detached_card_key(card_id, fallback)
        if detached != card_id:
            return self.move_floating_card(detached, container, main_widget)
        if info.container == container:
            return True

        if (
            container in ("full", "top")
            and host is not None
            and host._card_manager.is_card_visible("question", host._window_id)
        ):
            return False
        panel = getattr(host, "workbench_panel", None)
        to_workbench = container == "right" and panel is not None
        if isinstance(info, _DockedPlugin):
            if info.container == "window" and info.scope:
                if info.origin == "completion":
                    if self._completion_key(info.source_id, self._composer_host(main_widget)) != card_id:
                        return False
                elif info.scope != self._resolve_tab_scope():
                    return False
            if info.origin == "completion" and container == "completion":
                return self._restore_completion(info)
            if info.origin == "window" and container == "window":
                return self.open_window(info.source_id) is not None
            if info.origin == "workspace" and container == "full" and host is not None:
                host._workspace_page_host.show_page(info.source_id)
                return card_id not in self._floating_cards
            if info.origin == "page" and container == "right":
                return bool(host and host.open_workbench_tab(info.source_id))
            if info.origin == "tab" and container == "right":
                entry = self._plugin_tabs.get(card_id)
                return bool(entry and self.open_workbench_plugin_tab(entry["plugin"], entry["tab_id"], entry["title"]))
        if container not in _CARD_POSITIONS:
            return False
        destination = self._composer_host(main_widget) if container == "completion" else host
        if container == "completion" and not self._can_dock_at_composer(destination, card_id):
            return False
        if isinstance(info, _DockedPlugin) and info.container == "window":
            return self._redock_detached_window(info, container, destination or fallback)
        if info.container == "full" and host is not None and hasattr(host, "detach_replace_tab"):
            host.detach_replace_tab(card_id)
        title = self._plugin_tabs[card_id]["title"] if card_id in self._plugin_tabs else info.title
        self._floating_cards[card_id] = replace(info, container=container, title=title)
        # 位置属于插件，打开记录属于对话。跨越工作台边界时也要带走后台对话的记录。
        if panel is not None and (info.container == "right" or to_workbench):
            source, target = self._tab_card_visibility, self._workbench_card_scopes
            if not to_workbench:
                source, target = target, source
            for scope, cards in source.items():
                if card_id in cards:
                    cards.remove(card_id)
                    target.setdefault(scope, set()).add(card_id)

        # 固定源窗口集合，避免迁入已存在的目标缓存后又把同一控件迁移一次。
        sources = [(wid, cards) for wid, cards in self._card_widget_instances.items() if card_id in cards]
        for window_id, instances in sources:
            widget = instances[card_id]
            mw = self._window_main_widgets.get(window_id) or fallback
            cm = getattr(mw, "_card_manager", None)
            in_workbench = self._workbench_card_tabs.get(card_id) == window_id
            visible = in_workbench or (cm is not None and cm.is_card_visible(card_id, window_id))
            if in_workbench:
                self._workbench_card_tabs.pop(card_id)
                if host is not None and panel is not None:
                    # 更新当前页记忆，并让自动展开的空工作台收起，手动展开的仍保留。
                    panel.close_card_tab(card_id, user=True)
                    fullscreen = getattr(host, "is_workbench_fullscreen", None)
                    if container in ("full", "top", "bottom") and callable(fullscreen) and fullscreen():
                        host.set_workbench_fullscreen(False)
            elif cm is not None:
                self._unmount_card(mw, window_id, card_id, widget)

            # 普通卡进入/离开输入框时，缓存和 CardManager 必须一起迁移到实际窗口。
            if info.container == "completion" and hasattr(widget, "set_completion_budget"):
                widget.set_completion_budget(None)
            if (
                "completion" in (info.container, container)
                and destination is not None
                and destination._window_id != window_id
            ):
                instances.pop(card_id)
                self._card_widget_instances.setdefault(destination._window_id, {})[card_id] = widget
                mw = destination
            widget._drifox_pending_mount = True
            if visible:
                self._show_floating_card(card_id, main_widget=mw, resume=True)

        if isinstance(info, _DockedPlugin):
            return True  # 临时挂载没有侧栏入口，避免拖动时无效刷新插件列表。
        # 拖动其他插件时，「插件扩展」可能同时开着，让位置标记同步更新。
        from .dependencies import base_events, event_bus

        event_bus().publish(base_events.EV_PLUGIN_ENTRIES_CHANGED, window_id=getattr(fallback, "_window_id", None))
        return True

    def _create_plugin_card(self, info, parent, window_id):
        """实例、上下文和关闭信号只初始化一次，关闭时再判断卡片当前挂在哪里。"""
        card_id = info.card_id
        widget = _create_floating_card(info.widget_class, parent)
        if views := getattr(self, "_native_views", {}).get(info.plugin_name):
            try:
                views.restore(window_id, card_id, widget)
            except (Exception, SystemExit) as exc:
                widget.deleteLater()
                raise RuntimeError("插件视图恢复失败") from exc
        if info.metadata.get("stack") and hasattr(widget, "setProperty"):
            widget.setProperty("stackInDock", True)
            if info.title and not widget.windowTitle():
                widget.setWindowTitle(info.title)

        provider = self._make_context_provider(info, window_id)
        if callable(getattr(widget, "set_context_provider", None)):
            widget.set_context_provider(provider)
        elif callable(getattr(widget, "set_context", None)):
            widget.set_context(provider())
        else:
            widget._card_context = provider()
            widget._card_context_provider = provider

        from PyQt5.QtWidgets import QWidget

        if info.session_bound:
            self.bind_plugin_handle(widget, "completion", card_id, window_id=window_id, title=info.title)
            if hasattr(widget, "closed"):
                source = weakref.ref(widget)

                def _close_completion(*_):
                    current = source()
                    if self._hide_detached_content(current):
                        return
                    mw = self._window_main_widgets.get(window_id)
                    if mw is None or current is None or self.get_floating_card_widget(card_id, mw) is not current:
                        return
                    key = self._completion_key(card_id, mw)
                    if key in self._workbench_card_tabs:
                        self._close_workbench_card_tab(key)
                        return
                    _, owner = self._floating_card_hosts(key, mw)
                    if owner is not None and owner._card_manager.is_card_visible(key, owner._window_id):
                        owner._card_manager.hide_card(key, owner._window_id, from_widget=True)

                widget.closed.connect(_close_completion)
            return widget

        if isinstance(widget, QWidget):
            from .widgets.cards.card_dock_handle import CardDockHandle

            source = weakref.ref(widget)

            def _placement_key() -> str:
                key = self._dock_key(source())
                return key if key in self._detached_windows else card_id

            def _move(side: str) -> None:
                self.move_floating_card(_placement_key(), side, self._window_main_widgets.get(window_id))

            def _detach(point) -> None:
                self._detach_floating_card(_placement_key(), self._window_main_widgets.get(window_id), position=point)

            def _destroy() -> None:
                self.destroy_floating_card(_placement_key(), self._window_main_widgets.get(window_id))

            handle = CardDockHandle(widget, title=info.title, allow_modify=True)
            handle.moveRequested.connect(_move)
            handle.detachRequested.connect(_detach)
            handle.destroyRequested.connect(_destroy)
            handle.modifyRequested.connect(
                lambda: self.draft_plugin_edit(
                    info.plugin_name, info.title, card_id,
                    getattr(self._floating_cards.get(_placement_key()), "container", ""),
                )
            )

        if hasattr(widget, "closed"):
            source = weakref.ref(widget)

            def _close(*_):
                if self._hide_detached_content(source()):
                    return
                _, mw = self._floating_card_hosts(card_id, self._window_main_widgets.get(window_id))
                wid = getattr(mw, "_window_id", None)
                current = self._card_widget_instances.get(wid, {}).get(card_id)
                if current is None or current is not source():
                    return
                if self._workbench_card_tabs.get(card_id) == wid:
                    self._close_workbench_card_tab(card_id)
                else:
                    cm = getattr(mw, "_card_manager", None)
                    if cm is not None and cm.is_card_visible(card_id, wid):
                        cm.hide_card(card_id, wid, from_widget=True)

            widget.closed.connect(_close)
        return widget

    def _hide_detached_content(self, widget) -> bool:
        win = self._detached_windows.get(self._dock_key(widget))
        if win is None or win._content is not widget:
            return False
        win.hide()
        return True

    def toggle_floating_card(self, card_id: str, main_widget=None, *, repair_visibility=False) -> None:
        """切换浮动卡片显示（公开的窗口级入口，供 Launcher / 外部触发器调用）

        内部直接复用 ``_show_floating_card()`` 的创建 + toggle 逻辑，
        不改变现有卡片缓存、互斥、关闭行为。已有斜杠命令继续走原 handler。

        Args:
            card_id: 卡片唯一 ID（与 ``FloatingCardInfo.card_id`` 一致）
            main_widget: 目标主窗口（多窗口隔离用）。None 时退回到
                         ``self._main_widget``（单例兼容路径）。
        """
        if repair_visibility:
            _, host = self._floating_card_hosts(card_id, main_widget)
            manager = getattr(host, "_card_manager", None)
            window_id = getattr(host, "_window_id", None)
            if manager and window_id and self._card_state_visually_broken(manager, host, window_id, card_id):
                if manager.is_card_visible(card_id, window_id):
                    manager.hide_card(card_id, window_id)
        self._show_floating_card(card_id, main_widget=main_widget)

    def chat_window_snapshot(self):
        """提供当前会话窗口快照，不共享注册表的可变索引。"""
        return dict(self._window_main_widgets)

    def accepts_layout_token(self, token):
        return token is not None and token is getattr(self, "_atomic_layout_token", None)

    def view_command_names(self, owner):
        return tuple(name for name, spec in self._ui_commands.items() if spec[2] == owner)

    def invoke_view_command(self, name, args="", *, owner):
        command = self.get_ui_commands().get(name)
        if not command or command[2] != owner:
            raise LookupError(name)
        return command[1](args)

    def floating_card_instances(self, card_id):
        return tuple(cards[card_id] for cards in self._card_widget_instances.values() if card_id in cards)

    def discard_orphaned_cards(self, card_id, widget_class):
        """仅回收旧代初始化失败、尚未进入实例索引的同类工作台控件。"""
        from PyQt5.QtCore import Qt
        from PyQt5.QtWidgets import QWidget

        panel = self._workbench_panel()
        if panel is None:
            return
        live = self.floating_card_instances(card_id)
        for widget in panel.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            cls = type(widget)
            if (cls.__module__, cls.__name__) != (widget_class.__module__, widget_class.__name__):
                continue
            if any(widget is item for item in live):
                continue
            widget.hide()
            widget.setParent(None)
            QWidget.deleteLater(widget)

    def get_floating_card_widget(self, card_id: str, main_widget=None):
        """取已创建的浮动卡片 widget 实例（不触发创建，未创建返回 None）

        给「带数据展示」的卡片用：调用方先 ``toggle_floating_card`` 建卡，
        再取实例灌数据（卡片的加载接口由插件自己定义，注册表不参与）。

        Args:
            card_id: 卡片唯一 ID
            main_widget: 目标主窗口（None 时与显示路径一致地解析全局宿主）
        """
        _, mw = self._floating_card_hosts(card_id, main_widget)
        key = self._completion_key(card_id, mw)
        win = self._detached_windows.get(self._detached_card_key(key, mw))
        if win is not None:
            return win._content
        if key != card_id:
            return self.get_floating_card_widget(key)
        window_id = getattr(mw, "_window_id", None) if mw is not None else None
        if window_id is None:
            return None
        return self._card_widget_instances.get(window_id, {}).get(card_id)

    def hide_floating_card_globally(self, card_id: str) -> bool:
        """隐藏浮动卡片（公开 API — EP6 公开面，给插件调用）

        插件（尤其是 ``full`` 容器卡片，如 autoloop config/running）需要从
        自身业务逻辑隐藏卡片时，不应触碰 main_widget 私有属性
        ``_card_manager`` / ``_window_id``，而应调用此方法。

        行为：
            - Tab 模式：经 ``_resolve_global_host()`` 取 TabManagerWindow，
              调 ``CardManager.hide_card(card_id, host_wid)``。
            - 回退模式：无 host 时返回 ``False``，由调用方决定后续
              （例如 fallback 到 services["hide_card"]）。
            - 已注册到本注册表的 card_id 才会被处理；未注册的 card_id
              不报错，但返回 ``False`` 以便调用方判断。

        Args:
            card_id: 卡片唯一 ID（与 ``FloatingCardInfo.card_id`` 一致）

        Returns:
            True 隐藏成功（Tab host 路径）；False 不可用或卡片未注册。
        """
        host, mw = self._floating_card_hosts(card_id, None)
        key = self._completion_key(card_id, mw)
        win = self._detached_windows.get(self._detached_card_key(key, mw))
        if win is not None:
            win.hide()
            return True
        if key != card_id:
            return self.hide_floating_card_globally(key)
        if getattr(self._floating_cards.get(card_id), "container", None) == "completion":
            host = mw
        if host is None:
            return False
        # right 工作台卡：不在 CardManager 登记，关 tab 即隐藏
        if card_id in self._workbench_card_tabs:
            if card_id not in self._floating_cards:
                return False
            self._close_workbench_card_tab(card_id)
            return True
        card_manager = getattr(host, "_card_manager", None)
        host_wid = getattr(host, "_window_id", None)
        if card_manager is None or not host_wid:
            return False
        if card_id not in self._floating_cards:
            return False
        try:
            card_manager.hide_card(card_id, host_wid)
        except Exception:
            return False
        return True

    @staticmethod
    def _dismiss_input_popups(mw, card_manager, window_id):
        """命令卡和提及卡还维护内部可见状态，单独隐藏控件不会重置它们。"""
        for cid in ("command", "file_mention"):
            if card_manager.is_card_visible(cid, window_id):
                card_manager.hide_card(cid, window_id)
            popup = getattr(mw, f"_{cid}_card", None)
            if popup is not None and popup.is_card_visible:
                popup.dismiss()

    def _show_floating_card(self, card_id: str, main_widget=None, *, resume: bool = False) -> None:
        """显示浮动卡片

        首次调用时自动创建 widget 实例、加入容器布局并注册到 CardManager。

        Tab 模式：卡片统一挂在 TabManagerWindow 的四向全局容器
        （GLOBAL_WINDOW_ID 作用域），不再绑定单个对话窗口；
        上下文通过 provider 动态解析到当前活跃对话窗口。
        TabManagerWindow 不可用时回退到 per-window 模式（main_widget）。

        Args:
            card_id: 卡片唯一 ID
            main_widget: 回退模式的目标主窗口实例（多窗口隔离用）。
        """
        host, mw = self._floating_card_hosts(card_id, main_widget)
        key = self._completion_key(card_id, mw)
        win = self._detached_windows.get(self._detached_card_key(key, mw))
        if win is not None:
            win.present()
            return
        if key != card_id:
            return self._show_floating_card(key, resume=resume)
        if mw is None:
            return
        card_info = self._floating_cards.get(card_id)
        if card_info is None:
            return
        # 启动器卡片（metadata.launcher_command）：入口点击只执行插件命令
        # （如浏览器每次都开一个新的独立浏览器页签），不创建/复用主卡片 tab
        launcher = str((getattr(card_info, "metadata", None) or {}).get("launcher_command") or "")
        if launcher:
            spec = self._ui_commands.get(launcher)
            handler = spec[1] if spec else None
            if callable(handler):
                try:
                    handler("")
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[UIPluginRegistry] 启动器命令执行失败 ({launcher}): {e}")
                return

        # right 容器卡片 → 工作台动态 tab 页（Tab 模式；宿主无工作台时回退旧路径）
        panel = getattr(host, "workbench_panel", None) if host is not None else None
        if card_info.container == "right" and panel is not None:
            self._show_floating_card_in_workbench(card_info, panel, host, resume=resume)
            return

        card_manager = getattr(mw, "_card_manager", None)
        window_id = getattr(mw, "_window_id", None)
        if card_manager is None or window_id is None:
            return

        # 记录 window_id → main_widget 映射，供 unload 时清理容器使用
        self._window_main_widgets[window_id] = mw

        # 获取或创建 widget 实例（per-window 隔离缓存）
        win_instances = self._card_widget_instances.setdefault(window_id, {})
        widget = win_instances.get(card_id)
        if widget is None or getattr(widget, "_drifox_pending_mount", False):
            from .widgets.cards.card_manager import ContainerType

            # 确定容器类型：
            # - "full" 表示完整覆盖对话区：映射到 TOP 覆盖层容器（Tab 模式下
            #   _top_card_container 即 _global_top_container，已启用 overlay
            #   覆盖层模式，与系统配置卡片行为一致）；per-window 模式回退到 top。
            # - 其余 top/bottom/left/right 与 ContainerType 值一一对应。
            if card_info.container == "full":
                container_type = ContainerType.TOP
            else:
                try:
                    container_type = ContainerType(card_info.container)
                except ValueError:
                    container_type = ContainerType.TOP
            # 获取对应方位的容器控件（命名约定：_{方位}_card_container）
            if container_type == ContainerType.COMPLETION:
                container = getattr(mw, "_completion_container", None)
                if container is None:
                    return
            else:
                container = getattr(mw, f"_{container_type.value}_card_container", None)
            if container is None:
                # 回退：旧对话窗口没有 left/right 容器时挂到 top
                container_type = ContainerType.TOP
                container = getattr(mw, "_top_card_container", None)
            if container is None:
                return
            if widget is None:
                if card_info.session_bound:
                    self._completion_scope[window_id] = self._completion_session_id(mw)
                widget = self._create_plugin_card(card_info, container, window_id)
                win_instances[card_id] = widget

            # add_card 的布局负责把存活的控件迁到新父级。
            container.add_card(card_id, widget)
            widget._drifox_pending_mount = False
            if container_type == ContainerType.COMPLETION:
                card_manager.register_card(
                    window_id,
                    container_type,
                    card_id,
                    widget,
                    layer="completion",
                    preserve_state=isinstance(card_info, _DockedPlugin),
                )
            elif isinstance(card_info, _DockedPlugin):
                card_manager.register_card(window_id, container_type, card_id, widget, system_card=True, preserve_state=True)
            else:
                card_manager.register_card(window_id, container_type, card_id, widget, system_card=True)

            # Tab 模式 per-tab 隔离：卡片被关闭（用户点关闭 / 全局系统卡互斥）时，
            # 从当前标签页的可见集合移除（切回该标签不再自动恢复）；切换标签
            # 投影期间触发的 hide 是「其他标签的状态切换」，不清除集合。
            if host is not None:

                def _on_hidden_for_tab(cid=card_id):
                    if self._tab_sync_in_progress:
                        return
                    scope = self._active_tab_scope or self._resolve_tab_scope()
                    if scope:
                        self._tab_card_visibility.get(scope, set()).discard(cid)
                    current = self._floating_cards.get(cid)
                    if (
                        isinstance(current, _DockedPlugin)
                        and current is card_info
                        and current.origin in ("tab", "page")
                        and current.container in ("left", "bottom", "completion")
                    ):
                        from PyQt5.QtCore import QTimer

                        QTimer.singleShot(0, lambda: self._return_hidden_tab(current))

                card_manager.on_card_hidden(window_id, card_id, _on_hidden_for_tab)

            # 注册为系统卡片：显示时自动隐藏输入区域（与系统配置卡片行为一致）。
            # 仅当 main_widget 暴露该 API 时调用（旧版本/测试 stub 可安全降级）。
            # 幂等：register_system_card 内部用 set 去重，重复注册不会重复绑定回调。
            if container_type != ContainerType.COMPLETION and hasattr(mw, "register_system_card"):
                mw.register_system_card(card_id)

        if card_info.container == "completion" and host is not None and not self._tab_sync_in_progress:
            if host.is_workbench_fullscreen():
                host.set_workbench_fullscreen(False)
            host._show_conversation_view()
        self._dismiss_input_popups(mw, card_manager, window_id)

        if resume:
            card_manager.show_card(card_id, window_id, resume=True)
        else:
            card_manager.toggle_card(card_id, window_id)

        # ★ dock 类卡（left/bottom）显示时确保对话页在前台（2026-11-02 排查）：
        # full 卡（覆盖层页）打开时 setCurrentIndex(1) 会把对话页整页 hide，
        # 而 dock 容器住对话页里——卡片 show_card 正常执行、CardManager 记账
        # 正常翻转，但父链不可见导致容器展开尺寸算 0（隐藏页布局不真算，
        # 重试 2 次放弃），用户视角「点了打不开」；且 dock 容器不发
        # overlayStateChanged，没有任何机制自动切回对话页，此后每次点击
        # 只在记账与视觉错位间翻转。
        # ★ 2026-11-16 收窄：该兜底只对 bottom 保留。left 卡片宿主已从对话区
        #   左停靠区迁到侧边栏内部（_sidebar_splitter ⊂ #tabFrame，见
        #   TabManagerWindow._complete_setup_ui），不再住对话页里，切页前提
        #   不成立。无条件切页反而制造「卡片页 → 对话页」整页滑动：用户在
        #   full 卡页时打开侧边栏卡，对话区先滑回对话，随后覆层容器因对话区
        #   被挤窄重发 overlayStateChanged 又滑回去，表现为来回切换。（回归：
        #   tools/debug/probe_left_card_switch.py）
        # 仅在底栏确实从隐藏页切回时补测尺寸。正常显隐已由 CardManager 通知对应容器。
        if card_info.container == "bottom" and host is not None:
            stack = getattr(host, "_content_stack", None)
            if stack is not None and callable(getattr(stack, "currentIndex", None)) and stack.currentIndex() != 0:
                stack.setCurrentIndex(0, direction=-1)
                bottom = getattr(host, "_bottom_card_container", None)
                if callable(getattr(bottom, "_schedule_expand", None)):
                    bottom._schedule_expand()

        # 显示补刷：本次 toggle 若让卡片变可见（且此前隐藏期已置脏），
        # 补刷到当前外观纪元。主题切换时隐藏卡只置脏不刷（省一次整树
        # repolish），正确性靠这里兜住——不依赖插件在自己的 show_card()
        # 里记得重设样式。
        widget_now = win_instances.get(card_id)
        if widget_now is not None:
            try:
                is_visible = getattr(widget_now, "isVisible", None)
                if callable(is_visible) and is_visible():
                    from .utils.theme_style import ensure_theme_fresh

                    ensure_theme_fresh(widget_now)
            except RuntimeError:
                pass

        # Tab 模式：按标签页记录可见状态（切换标签时投影恢复/隐藏）
        if host is not None:
            self._record_tab_card_state(card_id, card_manager, window_id)

    def _show_floating_card_in_workbench(
        self, card_info: Any, panel, host, auto_expand: bool = True, activate: bool = True, *, resume: bool = False
    ) -> None:
        """right 容器卡片 → 工作台动态 tab 页（v2：对话区右侧停靠区移除）

        与旧路径的差异：
        - 不走 CardManager（无互斥/堆叠/压制需求；关闭 = 摘 tab）
        - 不注册系统卡（tab 页不覆盖对话区，不隐藏输入区）
        - 不参与 per-tab 显隐投影（与产物/记忆页同为宿主级全局页）
        - 保留实例缓存与上下文注入（热重载/卸载清理路径与旧卡片一致）

        Args:
            auto_expand: 工作台隐藏时是否自动展开（用户打开=True；投影恢复=False）
            activate: 是否激活为当前工作台页签（用户打开=True；投影恢复=False，
                只挂载不抢当前页签——切换对话标签页时恢复卡片 tab 不应把用户
                停留的工作台页签带走）
        """
        card_id = card_info.card_id
        # toggle 关闭路径（仅用户主动打开 activate=True 生效；投影恢复
        # activate=False 不受影响）：页签已打开且正是当前激活页、工作台可见
        # → 再次点击侧边栏按钮 = 关闭该页签并收起工作台，对齐标题栏
        # 「右侧边栏」按钮的 toggle 直觉。工作台隐藏时保持打开语义
        #（重新展开并激活该页），不做 toggle。
        if activate:
            cur_id = None
            try:
                cur_id = panel._tab_id_at(panel.current_tab())
            except Exception:
                cur_id = None
            if cur_id == card_id and panel.has_card_tab(card_id):
                wb_visible = False
                try:
                    wb_visible = host.is_workbench_visible()
                except Exception:
                    wb_visible = False
                if wb_visible:
                    self._close_workbench_card_tab(card_id)
                    try:
                        host.set_workbench_visible(False)
                    except Exception:
                        pass
                    return
        window_id = getattr(host, "_window_id", None)
        if not window_id:
            from .widgets.cards.card_manager import GLOBAL_WINDOW_ID

            window_id = GLOBAL_WINDOW_ID
        # 记录 window_id → 宿主映射，供 unload 时清理容器使用
        self._window_main_widgets[window_id] = host

        # tab × 关闭钮 → registry 同步清理卡片状态并摘 tab。
        # ★ 幂等标志必须挂在 panel 上：registry 是全局单例、panel 每宿主一份，挂在 self 上
        #   会让第二个 panel 永远接不上线；接线也必须留在 if widget is None 之外——
        #   卡片实例复用路径此前会整段跳过接线。
        # ★ 不用 type=Qt.UniqueConnection：本方法多次进入时标志已防重，
        #   UniqueConnection 与普通函数组合在各绑定下语义不一（PyQt5 重复连会抛 TypeError）。
        #   （同步 pyside6 ad524790）
        if not getattr(panel, "_drifox_card_close_wired", False):
            panel.card_tab_close_requested.connect(self._close_workbench_card_tab)
            panel._drifox_card_close_wired = True

        win_instances = self._card_widget_instances.setdefault(window_id, {})
        widget = win_instances.get(card_id)
        if widget is None:
            widget = self._create_plugin_card(card_info, panel, window_id)
            win_instances[card_id] = widget
        widget._drifox_pending_mount = False

        self._workbench_card_tabs[card_id] = window_id
        # per-tab 归属：记录到当前活跃对话标签页的打开集合（切 tab 投影用）
        scope = self._resolve_tab_scope() or window_id
        self._workbench_card_scopes.setdefault(scope, set()).add(card_id)
        # 插件可通过 window.workbench.update_tab 覆盖卡片页签标题（如浏览器显示页面标题）
        tab_title = self._card_tab_titles.get(card_id) or card_info.title or card_id
        panel.open_card_tab(card_id, tab_title, widget, activate=activate)
        # ★ 卡片数据加载入口：旧路径经 CardManager.show_card 调 widget.show_card()，
        #   工作台路径必须显式补调，否则卡片只建骨架不拉数据（表现为 tab 空白）。
        # ★ 仅激活路径调用：插件模板的 show_card() 末尾普遍带 setVisible(True)，
        #   投影恢复路径（activate=False，切对话 tab 回来只挂载不激活）误调会把
        #   QStackedWidget 的非当前页强行 show 出来——幽灵可见页被常驻页 raise
        #   后压在背景层，与常驻页内容重叠且不可点击。恢复时数据此前已加载。
        if activate and not resume and not isinstance(card_info, _DockedPlugin):
            show_card = getattr(widget, "show_card", None)
            if callable(show_card):
                try:
                    show_card()
                except Exception:
                    pass
        # 工作台隐藏时自动展开（否则用户点插件按钮无可见反馈）；
        # 投影恢复路径（auto_expand=False）不抢焦点也不强开面板。
        # 悬浮预览浮层算作已显示（is_workbench_shown），不让自动展开顶掉预览
        if auto_expand:
            try:
                shown_fn = getattr(host, "is_workbench_shown", None)
                if callable(shown_fn):
                    shown = bool(shown_fn())
                else:
                    shown = bool(host.is_workbench_visible())
                if not shown:
                    host.set_workbench_visible(True)
            except Exception:
                pass

    def _close_workbench_card_tab(self, card_id: str) -> None:
        """摘除工作台卡片 tab（tab × / 卡片内部关闭按钮 / hide_floating_card_globally 共用）"""
        self._workbench_card_tabs.pop(card_id, None)
        self._card_tab_titles.pop(card_id, None)
        # 从所有对话标签页的打开集合移除（用户关闭 = 任何标签页都不再恢复）
        for cards in self._workbench_card_scopes.values():
            cards.discard(card_id)
        host = self._resolve_global_host()
        panel = getattr(host, "workbench_panel", None) if host is not None else None
        if panel is None:
            # 静默 return 会让「点了没反应」永远查不到证据，必须留痕（同步 pyside6 ad524790）
            logger.warning(
                "[UIPluginRegistry] 关闭卡片页签时拿不到工作台面板，tab 不会被摘除 (card_id=%s, host=%s)",
                card_id,
                type(host).__name__ if host is not None else None,
            )
            return
        try:
            closed = panel.close_card_tab(card_id, user=True)
        except Exception:
            logger.exception(
                "[UIPluginRegistry] panel.close_card_tab 异常，页签摘除中断 (card_id=%s)", card_id
            )
            return
        if not closed:
            logger.warning(
                "[UIPluginRegistry] 面板回应该页签不存在，可能已与实际显示脱节 (card_id=%s)", card_id
            )

    def adopt_draft_workbench(self, previous: str, session_id: str) -> None:
        """草稿转成新会话，保持工作台卡片与动态插件页签的挂载和顺序。"""
        if not previous or not session_id or previous == session_id:
            return
        if self._active_tab_scope == previous:
            self._active_tab_scope = session_id
        from dataclasses import replace

        for key, info in self._floating_cards.items():
            if isinstance(info, _DockedPlugin) and info.origin != "completion" and info.scope == previous:
                self._floating_cards[key] = replace(info, scope=session_id)
                if key in self._tab_card_visibility.get(previous, set()):
                    self._tab_card_visibility[previous].discard(key)
                    self._tab_card_visibility.setdefault(session_id, set()).add(key)
        cards = self._workbench_card_scopes.pop(previous, None)
        if cards:
            self._workbench_card_scopes.setdefault(session_id, set()).update(cards)
        for key in self._plugin_tab_scopes.pop(previous, ()):
            entry = self._plugin_tabs.get(key)
            if entry is not None and entry.get("scope") == previous:
                entry["scope"] = session_id
                self._plugin_tab_scopes.setdefault(session_id, []).append(key)

    def sync_workbench_cards_to_tab(self, scope: Optional[str]) -> None:
        """切换对话标签页时按目标标签页投影工作台卡片 tab（per-tab 隔离）

        卡片 widget 单实例；切换时摘除不属于目标标签页的卡片 tab、恢复
        目标标签页曾打开的卡片 tab（auto_expand=False，不强开工作台）。
        """
        panel = None
        try:
            host = self._resolve_global_host()
            panel = getattr(host, "workbench_panel", None) if host is not None else None
        except Exception:
            return
        if panel is None or not scope:
            return
        target = self._workbench_card_scopes.get(scope, set())
        # 摘除/恢复前后保持当前页签（按 tab_id）：投影只是页签集合的增减，
        # 不应把用户当前停留的工作台页签带走（per-window 页签记忆 restore
        # 是另一层兜底；这里保证不可见期间/无记忆窗口也不跳页）
        prev_id = None
        try:
            prev_id = panel._tab_id_at(panel.current_tab())
        except Exception:
            prev_id = None
        with getattr(panel, "batch_tab_updates", nullcontext)():
            self._project_workbench_tabs(scope, panel, target)
        # 还原摘除前所在页签（若摘除的正是当前卡片页，则保持 Qt 选定的邻近页）
        if prev_id is not None:
            try:
                restore_idx = panel._tab_id_index(prev_id)
                if restore_idx is not None and panel.current_tab() != restore_idx:
                    panel.set_current_tab(restore_idx)
            except Exception:
                pass

    def _project_workbench_tabs(self, scope: str, panel, target: set) -> None:
        # 关：当前挂载但不属于目标标签页的卡片 tab。
        # ★ 只摘 tab 不清 scopes 集合——这是「临时隐藏」（其他标签页仍保留打开记录），
        #   走 _close_workbench_card_tab 会把用户关闭语义混进来误清其他标签页的集合。
        for card_id in list(self._workbench_card_tabs.keys()):
            if card_id not in target:
                self._workbench_card_tabs.pop(card_id, None)
                try:
                    panel.close_card_tab(card_id)
                except Exception:
                    pass
        # 开：目标标签页曾打开但当前未挂载的卡片 tab（只挂载不激活——恢复
        # 卡片不应抢走当前页签；该标签页的页签记忆由宿主的 restore 负责定稿）
        for card_id in target:
            if card_id in self._workbench_card_tabs:
                continue
            card_info = self._floating_cards.get(card_id)
            if card_info is None:
                continue
            self._show_floating_card_in_workbench(
                card_info, panel, self._resolve_global_host(), auto_expand=False, activate=False
            )
        # 动态插件页签（window.workbench.open_tab）同口径投影：不属目标标签页的
        # 临时摘挂（widget 保留，切回恢复），恢复时只挂载不抢当前页签
        try:
            self._sync_workbench_plugin_tabs_to(scope, panel)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[UIPluginRegistry] 同步动态页签投影失败: {e}")

    # ── 插件动态工作台页签（window.workbench.open_tab / close_tab / update_tab） ──

    @staticmethod
    def _plugin_tab_key(plugin_name: str, tab_id: str) -> str:
        return f"plugin-tab:{plugin_name or ''}:{tab_id}"

    @staticmethod
    def _widget_alive(widget: Any) -> bool:
        if widget is None:
            return False
        try:
            from PyQt5 import sip

            return not sip.isdeleted(widget)
        except Exception:
            return True

    def _show_workbench_for_plugin_tab(self):
        """取全局工作台面板并按需展开（无 Tab 宿主返回 None）

        预览浮层算作已显示（``is_workbench_shown``）：悬浮预览里点浏览器、
        文件树开新页签时保持预览态，不把浮层顶成常驻展开。
        """
        try:
            from .widgets.tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
        except Exception:
            tm = None
        if tm is None:
            return None
        panel = getattr(tm, "workbench_panel", None)
        if panel is None:
            return None
        try:
            shown_fn = getattr(tm, "is_workbench_shown", None)
            if callable(shown_fn):
                shown = bool(shown_fn())
            elif hasattr(tm, "is_workbench_visible"):
                shown = bool(tm.is_workbench_visible())
            else:
                shown = True
            if not shown:
                tm.set_workbench_visible(True, auto=True)
        except Exception:
            pass
        return panel

    def open_workbench_plugin_tab(
        self,
        plugin_name: str,
        tab_id: str,
        title: str,
        widget: Any = None,
        *,
        activate: bool = True,
        on_close: Any = None,
        opener_tab_id: str = "",
    ) -> bool:
        """在工作台打开/激活插件自己的动态页签（window.workbench.open_tab）

        - 已存在同名页签：激活并更新标题（忽略本次传入的 widget）
        - 首次打开：挂载 widget 为卡片式页签（当前是开始页且 activate=True 时
          原位替换开始页，与插件页/卡片页同一浏览器语义）
        - on_close：用户点 × 前的确认回调，返回 False 可取消关闭
        - 按对话标签页作用域隔离；插件卸载时统一清理
        """
        plugin_name = str(plugin_name or "")
        tab_id = str(tab_id or "").strip()
        if not plugin_name or not tab_id:
            return False
        key = self._plugin_tab_key(plugin_name, tab_id)
        entry = self._plugin_tabs.get(key)
        if entry is not None and self._widget_alive(entry.get("widget")):
            if title:
                entry["title"] = str(title)
                if self._widget_alive(entry.get("handle")):
                    entry["handle"].title = entry["title"]
            if on_close is not None:
                entry["on_close"] = on_close
            if activate:
                panel = self._show_workbench_for_plugin_tab()
                if panel is None:
                    return False
                self._take_docked_page(key)
                panel.open_card_tab(
                    key,
                    entry["title"],
                    entry["widget"],
                    activate=True,
                    on_close=entry["close_cb"],
                    plugin_name=plugin_name,
                    icon=entry.get("icon"),
                )
                self._plugin_tabs_mounted.add(key)
            return True
        if entry is not None:
            # widget 已被销毁（外部 deleteLater）：丢弃旧记录重建
            self._plugin_tabs_mounted.discard(key)
            self._dispose_plugin_tab(key)
        if widget is None or not self._widget_alive(widget):
            return False
        drop = self._launcher_drop
        if drop is not None and activate and drop[0] == plugin_name:
            self._launcher_drop = None
        else:
            drop = None
        if activate and (drop is None or drop[1] == "right"):
            panel = self._show_workbench_for_plugin_tab()
        else:
            panel = self._workbench_panel()
        if panel is None:
            return False
        scope = self._resolve_tab_scope()
        close_cb = lambda k=key: self._on_plugin_tab_close_requested(k)
        entry = {
            "plugin": plugin_name,
            "tab_id": tab_id,
            "title": str(title or tab_id),
            "widget": widget,
            "on_close": on_close,
            "scope": scope,
            "close_cb": close_cb,
        }
        self._inject_plugin_tab_context(widget, panel, plugin_name)
        entry["handle"] = self.bind_plugin_handle(widget, "tab", key, title=entry["title"])
        self._plugin_tabs[key] = entry
        self._plugin_tab_owners.setdefault(plugin_name, set()).add(key)
        if scope:
            scoped = self._plugin_tab_scopes.setdefault(scope, [])
            if key not in scoped:
                scoped.append(key)
        # 直接把新页面交给目标容器。跨插件、后台页和原有页面不受此次拖放影响。
        if drop is None or drop[1] == "right" or not self._dock_plugin_widget(
            widget, key, drop[1], "tab", key, drop[2], new_tab=True, position=drop[3]
        ):
            if drop is not None and drop[1] != "right":
                self._show_workbench_for_plugin_tab()
            panel.open_card_tab(
                key,
                entry["title"],
                widget,
                activate=activate,
                on_close=close_cb,
                plugin_name=plugin_name,
                opener_id=self._plugin_tab_key(plugin_name, opener_tab_id) if opener_tab_id else None,
            )
            self._plugin_tabs_mounted.add(key)
        if activate:
            show_card = getattr(widget, "show_card", None)
            if callable(show_card):
                try:
                    show_card()
                except Exception:
                    pass
        return True

    def _inject_plugin_tab_context(self, widget: Any, panel: Any, plugin_name: str) -> None:
        """动态页签 widget 按面板页上下文注入 provider（对齐插件页/卡片页）"""
        try:
            builder = getattr(panel, "_build_page_context", None)
            ctx = builder(plugin_name) if callable(builder) else {}
            if not isinstance(ctx, dict):
                ctx = {}
        except Exception:
            ctx = {}
        if not ctx:
            return
        provider = ctx.get("context_provider")
        try:
            setter = getattr(widget, "set_context_provider", None)
            if callable(setter) and callable(provider):
                setter(provider)
                return
            set_context = getattr(widget, "set_context", None)
            if callable(set_context):
                set_context(ctx)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[UIPluginRegistry] 动态页签上下文注入失败 ({plugin_name}): {e}")

    def close_workbench_plugin_tab(self, plugin_name: str, tab_id: str) -> bool:
        """关闭插件自己的动态页签（plugin 主动调用，如预览页返回钮）"""
        key = self._plugin_tab_key(plugin_name, tab_id)
        if key not in self._plugin_tabs:
            return False
        self._close_plugin_tab_now(key, user=True)
        return True

    def update_workbench_plugin_tab(
        self,
        plugin_name: str,
        tab_id: str,
        *,
        title: Optional[str] = None,
        icon: Any = None,
    ) -> bool:
        """更新动态页签标题/图标；也接受本插件名下已挂到工作台的浮动卡片页签"""
        if title is None and icon is None:
            return False
        tab_id = str(tab_id or "")
        key = self._plugin_tab_key(plugin_name, tab_id)
        entry = self._plugin_tabs.get(key)
        if entry is not None:
            changed = False
            if title is not None:
                new_title = str(title)
                if new_title != entry["title"]:
                    entry["title"] = new_title
                    if self._widget_alive(entry.get("handle")):
                        entry["handle"].title = new_title
                    changed = True
            if icon is not None:
                entry["icon"] = icon
                changed = True
            if changed and key in self._plugin_tabs_mounted:
                panel = self._workbench_panel()
                if panel is not None:
                    panel.open_card_tab(
                        key,
                        entry["title"],
                        entry["widget"],
                        activate=False,
                        on_close=entry["close_cb"],
                        plugin_name=entry["plugin"],
                        icon=entry.get("icon"),
                    )
            return True
        info = self._floating_cards.get(tab_id)
        if info is not None and info.plugin_name == plugin_name and tab_id in self._workbench_card_tabs:
            panel = self._workbench_panel()
            window_id = self._workbench_card_tabs.get(tab_id)
            widget = self._card_widget_instances.get(window_id, {}).get(tab_id)
            if title is not None:
                self._card_tab_titles[tab_id] = str(title)
            shown_title = self._card_tab_titles.get(tab_id) or info.title or tab_id
            if panel is not None and self._widget_alive(widget):
                panel.open_card_tab(
                    tab_id,
                    shown_title,
                    widget,
                    activate=False,
                    icon=icon if icon is not None else None,
                )
            return True
        return False

    def _on_plugin_tab_close_requested(self, key: str) -> bool:
        """面板 × 点击回调：先走插件确认（可取消），再真正关闭"""
        entry = self._plugin_tabs.get(key)
        if entry is None:
            panel = self._workbench_panel()
            if panel is not None:
                panel.close_card_tab(key, user=True)
            return True
        confirm = entry.get("on_close")
        if callable(confirm):
            try:
                if confirm() is False:
                    return False
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[UIPluginRegistry] 动态页签关闭确认失败 ({key}): {e}")
        self._close_plugin_tab_now(key, user=True)
        return True

    def _close_plugin_tab_now(self, key: str, *, user: bool = True) -> None:
        entry = self._plugin_tabs.get(key)
        if entry is None:
            return
        panel = self._workbench_panel()
        if panel is not None and panel.has_card_tab(key):
            try:
                panel.close_card_tab(key, user=user)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[UIPluginRegistry] 摘下动态页签失败 ({key}): {e}")
        self._dispose_plugin_tab(key)

    def _dispose_plugin_tab(self, key: str):
        """从账本移除动态页签并销毁其 widget（不触碰面板）"""
        self._take_docked_page(key)
        entry = self._plugin_tabs.pop(key, None)
        if entry is None:
            return None
        self._plugin_tabs_mounted.discard(key)
        owner = entry.get("plugin") or ""
        owned = self._plugin_tab_owners.get(owner)
        if owned is not None:
            owned.discard(key)
            if not owned:
                self._plugin_tab_owners.pop(owner, None)
        scope = entry.get("scope")
        if scope:
            scoped = self._plugin_tab_scopes.get(scope)
            if scoped and key in scoped:
                scoped.remove(key)
            if scoped is not None and not scoped:
                self._plugin_tab_scopes.pop(scope, None)
        widget = entry.get("widget")
        if self._widget_alive(widget):
            try:
                widget.deleteLater()
            except Exception:
                pass
        return entry

    def close_plugin_tabs_for_plugin(self, plugin_name: str) -> None:
        """插件卸载：关闭并清理其名下全部动态页签"""
        keys = list(self._plugin_tab_owners.get(plugin_name, ()))
        if not keys:
            return
        panel = self._workbench_panel()
        with getattr(panel, "batch_tab_updates", nullcontext)():
            for key in keys:
                self._close_plugin_tab_now(key, user=False)

    def _sync_workbench_plugin_tabs_to(self, scope: str, panel: Any) -> None:
        """切换对话标签页：按目标作用域摘挂动态插件页签（widget 保留，切回恢复）"""
        if panel is None or not scope:
            return
        for key in list(self._plugin_tabs_mounted):
            entry = self._plugin_tabs.get(key)
            if entry is None:
                self._plugin_tabs_mounted.discard(key)
                continue
            entry_scope = entry.get("scope")
            if entry_scope and entry_scope != scope:
                try:
                    panel.close_card_tab(key)
                except Exception:
                    pass
                self._plugin_tabs_mounted.discard(key)
        for key in list(self._plugin_tab_scopes.get(scope, ())):
            entry = self._plugin_tabs.get(key)
            if entry is None or key in self._plugin_tabs_mounted or isinstance(self._floating_cards.get(key), _DockedPlugin):
                continue
            widget = entry.get("widget")
            if not self._widget_alive(widget):
                continue
            if panel.has_card_tab(key):
                self._plugin_tabs_mounted.add(key)
                continue
            panel.open_card_tab(
                key,
                entry["title"],
                widget,
                activate=False,
                on_close=entry["close_cb"],
                plugin_name=entry["plugin"],
                icon=entry.get("icon"),
            )
            self._plugin_tabs_mounted.add(key)

    def _record_tab_card_state(self, card_id: str, card_manager, host_window_id: str) -> None:
        """把卡片当前可见状态记录到活跃标签页的可见集合（Tab 模式）

        toggle 后调用：可见 → 加入集合；不可见 → 移出。
        """
        scope = self._resolve_tab_scope()
        if scope is None:
            return
        try:
            visible = card_manager.is_card_visible(card_id, host_window_id)
        except Exception:
            return
        cards = self._tab_card_visibility.setdefault(scope, set())
        if visible:
            cards.add(card_id)
        else:
            cards.discard(card_id)

    def _resolve_tab_scope(self) -> Optional[str]:
        """解析浮动卡片可见状态的当前作用域（活跃视图的 session_id，回退 window_id）"""
        if self._active_tab_scope is not None:
            return self._active_tab_scope
        try:
            from .widgets.tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
            if tm is not None:
                sid = ""
                resolver = getattr(tm, "_current_view_session_id", None)
                if callable(resolver):
                    sid = str(resolver() or "")
                if sid:
                    return sid
                active = tm.get_current_window()
                wid = getattr(active, "_window_id", None)
                if wid:
                    return wid
        except Exception:
            pass
        return None

    @contextmanager
    def tab_sync_guard(self) -> Iterator[None]:
        """Tab 切换投影保护（上下文管理器，公开面）

        切换标签页期间对浮动卡片的 show/hide 属于「per-tab 状态投影」——
        被隐藏的卡片仍是其归属标签页的打开卡片（open 集合保留），仅暂时
        不可见。此期间触发的 on_card_hidden 回调（_on_hidden_for_tab）必须
        跳过 per-tab 可见集合的清除，否则卡片从集合丢失后，下次切换回来
        sync_floating_cards_to_tab 会因 want=False & now=True 误执行
        hide_card，进而触发 TabManagerWindow 的 120ms 关闭去抖判定，
        导致 full 卡片被误关。

        使用方：本类的 sync_floating_cards_to_tab，以及 TabManagerWindow
        的 _sync_overlay_cards_to_active_window（覆盖层投影的另一条路径）。
        """
        self._tab_sync_in_progress = True
        try:
            yield
        finally:
            self._tab_sync_in_progress = False

    def sync_floating_cards_to_tab(self, scope: str) -> None:
        """切换标签页时把浮动卡片显隐投影到目标标签页（Tab 模式 per-tab 隔离）

        卡片 widget 单实例挂全局容器；CardManager 的 GLOBAL 可见记录
        视为「当前活跃标签页可见集合」的投影。切换标签时按目标标签页的
        记录 show/hide（走 CardManager 标准路径：互斥、容器展开/折叠、
        覆盖层 QStackedWidget 切换自动生效）。

        Args:
            scope: 目标标签页（对话窗口）的 window_id
        """
        host = self._resolve_global_host()
        if host is None:
            return
        cm = getattr(host, "_card_manager", None)
        host_wid = getattr(host, "_window_id", None)
        if cm is None or host_wid is None or not scope:
            return
        self._active_tab_scope = scope
        # 工作台卡片 tab 投影（per-tab 独立）：先于 CardManager 卡片投影执行，
        # 随后的 refresh_workbench 会按新活跃窗口拉取任务/产物/项目数据
        try:
            self.sync_workbench_cards_to_tab(scope)
        except Exception:
            pass
        target = self._tab_card_visibility.get(scope, set())
        instances = self._card_widget_instances.get(host_wid, {})
        with self.tab_sync_guard():
            # 非当前页仍然属于旧会话。先移除无需保留的后台页，避免关掉当前页时
            # 先唤醒一个即将被关闭的 Web 页面，或把它留在新会话的侧栏。
            opened = set()
            if hasattr(cm, "get_visible_cards"):
                from .widgets.cards.card_manager import DOCK_CONTAINER_TYPES

                for side in DOCK_CONTAINER_TYPES:
                    opened.update(cm.get_visible_cards(host_wid, side))
                for cid in opened.difference(target):
                    if cid in instances and not cm.is_card_visible(cid, host_wid):
                        cm.hide_card(cid, host_wid)
            for card_id, info in list(self._floating_cards.items()):
                if info.session_bound:
                    continue
                # 拖到输入框的普通卡仍按标签页投影，实际显隐在对话窗口登记。
                in_composer = info.container == "completion"
                mw = self._composer_host() if in_composer else host
                wid = getattr(mw, "_window_id", None)
                widget = self._card_widget_instances.get(wid, {}).get(card_id)
                if widget is None:
                    continue
                if card_id in self._workbench_card_tabs:
                    # 工作台卡片 tab：宿主级全局页，不参与 per-tab 显隐投影
                    continue
                try:
                    want = card_id in target
                    now = cm.is_card_visible(card_id, wid)
                    if want and not now and card_id not in opened:
                        if in_composer or getattr(widget, "_drifox_pending_mount", False):
                            self._show_floating_card(card_id, main_widget=mw, resume=True)
                        else:
                            cm.show_card(card_id, wid)
                    elif not want and now:
                        if in_composer:
                            cm.hide_card(card_id, wid, from_widget=True)
                        else:
                            cm.hide_card(card_id, wid)
                except Exception:
                    continue

    @_serialized
    def ensure_plugin_loaded(self, plugin_name: str, plugin_path) -> bool:
        """普通启用复用已成功注册的同目录插件；显式热重载仍重新执行模块。"""
        if plugin_path is not None and self.is_loaded(plugin_name) and plugin_name in self._ui_signatures:
            loaded_path = self._plugin_paths.get(plugin_name)
            if loaded_path and Path(loaded_path) == plugin_path and (
                plugin_name in self._isolated_ui or (plugin_path / "ui" / "__init__.py").is_file() or (plugin_path / "ui" / "pyqt5" / "__init__.py").is_file()
            ):
                return True
        return self.load_plugin(plugin_name, plugin_path)

    @_serialized
    def load_plugin(self, plugin_name: str, plugin_path) -> bool | _DeferredLayoutResult:
        """加载插件的 ui 组件

        Args:
            plugin_name: 插件名
            plugin_path: 插件根目录 Path

        Returns:
            True 加载成功；False 失败（不影响其他插件）
        """
        from loguru import logger

        if plugin_path is None:
            return False
        # 记录插件根路径：fence 渲染器的 assets 以插件根为基准声明，
        # 宿主注入时要按此拼成 file:// URL（见 resolve_fence_assets）。
        old_path = self._plugin_paths.get(plugin_name)
        try:
            from .dependencies import plugin_catalog

            info = plugin_catalog.get_plugin(plugin_name)
            if info is not None and info.path == plugin_path:
                manifest = info.manifest
            else:
                import json
                from drifox_zero.loaders._source_file import read_manifest_bytes

                path = plugin_path / ".drifox-plugin/plugin.json"
                manifest = json.loads(read_manifest_bytes(path)) if path.exists() else {}
            from .dependencies import frontend_compat

            if not frontend_compat.evaluate(manifest, "pyqt5")["load_ui"]:
                self.unload_plugin(plugin_name)
                logger.info(f"[UIPluginRegistry] {plugin_name}: no compatible Qt presentation")
                return True
            from drifox_zero.loaders.stdio_ui import uses_stdio_ui

            if uses_stdio_ui(manifest):
                from .loaders.stdio_ui import mount as mount_stdio

                owner = info if info is not None and info.path == plugin_path else None
                return mount_stdio(self, plugin_name, plugin_path, manifest, owner)
            ui_dir = frontend_compat.pyqt5_directory(plugin_path)
            ui_init = ui_dir / "__init__.py"
            if not ui_init.is_file():
                if ui_init.exists():
                    logger.error(f"[UIPluginRegistry] UI 入口不是普通文件，保留原注册: {ui_init}")
                    return False
                if ui_dir != plugin_path / "ui":
                    logger.warning(f"[UIPluginRegistry] 新版 PyQt5 入口尚不完整，保留上一版: {ui_init}")
                    return False
                # 普通 Python 入口被移除，释放该插件的注册和已挂载实例。
                self.unload_plugin(plugin_name)
                return False
            if "ui.slots" in (manifest.get("capabilities") or ()) and self.is_loaded(plugin_name):
                from drifox_zero.capabilities import catalog

                if catalog.get("ui.slots") is None:
                    logger.warning(f"{plugin_name} 需要重启加载新版 UI 能力目录，保留原界面")
                    return False
            atomic = manifest.get("ui_atomic_layout", False)
            if atomic is not False or plugin_name in self.__dict__.get("_atomic_layouts", {}):
                from .loaders.atomic_layout import LAYOUT

                if (
                    atomic is not True
                    or set(manifest.get("capabilities") or ()) != {LAYOUT}
                    or {"ui_worker", "ui_process", "service_process"}.intersection(manifest)
                ):
                    raise ValueError("事务布局要求 ui_atomic_layout=true、仅 layout 能力且无独立进程入口")
            if "ui_worker" in manifest and {"ui_process", "service_process"}.intersection(manifest):
                raise ValueError("ui_worker 与完整进程隔离入口互斥")
            if "ui_process" in manifest:
                from .loaders.isolated_ui import mount

                return mount(self, plugin_name, plugin_path, manifest["ui_process"], getattr(info, "runtime", None))
            import os

            if os.environ.get("DRIFOX_REQUIRE_ISOLATED_UI") == "1" and not (
                info is not None and info.path == plugin_path and getattr(info, "is_system", False)
            ):
                raise PermissionError("严格模式拒绝在主进程加载第三方 UI")
            if plugin_name in self._isolated_ui:
                raise PermissionError("不能在重载期间取消 UI 进程隔离")
            # 旧进程的注册表单例可能在加入业务进程支持前就已创建。
            previous_views = self.__dict__.setdefault("_native_views", {}).get(plugin_name)
            views = None
            if "ui_worker" in manifest:
                from .loaders.native_ui import NativeViews

                views = NativeViews(self, plugin_name, plugin_path, manifest["ui_worker"], getattr(info, "runtime", None))
                if previous_views:
                    previous_views.capture()
                    views.states.update(previous_views.states)
            elif previous_views or "service_process" in manifest:
                raise PermissionError("不能在重载期间取消业务进程隔离")
        except (Exception, SystemExit) as exc:
            logger.error(f"[UIPluginRegistry] {plugin_name} 无法确认 UI 隔离配置，保留原版本 {exc}")
            return False

        from drifox_zero.loaders._entrypoint import call_entry, execute_entry
        from .loaders.webview_imports import preflight_children, ui_package

        # 先校验并编译同一份源码。编辑中间态不得触发卸载、断连、销毁窗口或执行旧字节码。
        try:
            import importlib.util

            module_name, previous = ui_package(plugin_name, validate=True)
            old_module = previous.get(module_name)
            spec = importlib.util.spec_from_file_location(module_name, ui_init)
            if spec is None or spec.loader is None:
                logger.error(f"[UIPluginRegistry] Failed to load spec for {plugin_name}")
                return False
            # A1：exec 前 AST 安全网——ui loader 原先全裸奔（恶意模块级代码在
            # exec 时已执行，事后 getattr 检查为时已晚）。此处拒绝 sys.modules
            # 污染 + 强制 register_ui 入口，拒载语义与 tool/runtime loader 对齐。
            try:
                from drifox_zero.loaders._source_file import read_entry_text

                ui_source = read_entry_text(ui_init)
            except OSError as e:
                logger.error(f"[UIPluginRegistry] 读取 {ui_init} 失败: {e}")
                return False
            from drifox_zero.contracts.manifest_schema import read_manifest_module_prefixes
            from drifox_zero.loaders._ast_guard import guard_plugin_module
            from .dependencies import tool_preflight

            prepared = tool_preflight.take_code(ui_init, ui_source)

            # 声明式放行：插件在 plugin.json 的 module_prefixes 里声明自有模块命名空间后，
            # 允许其按文件路径 importlib 注册共享模块（assistant_hub 的 assistant_hub_manager
            # 属此类）。未声明 → 任何 sys.modules 写入仍拒载（默认最严）。
            if not guard_plugin_module(
                ui_source,
                ui_init,
                require_register=True,
                component="UIPluginRegistry",
                entry_names=("register_ui",),
                allowed_sys_modules=read_manifest_module_prefixes(plugin_path),
                plugin_dir=plugin_path,
            ):
                logger.error(
                    f"[UIPluginRegistry] 插件 {plugin_name} ui/__init__.py 未通过 AST 安全网，拒载: {ui_init}"
                )
                return False
            from .loaders.webview_imports import compile_ui_entry

            entry_code = compile_ui_entry(spec, ui_source, ui_init, prepared)
            # 入口未变，先检查已导入的子模块，避免保存中间态把窗口和订阅拆掉。
            # 入口更新时可能已经移除对旧文件的依赖，不能用旧导入表阻止升级。
            if old_module is not None and getattr(old_module.__spec__, "loader_state", None) is entry_code:
                _checked_children = preflight_children(previous)
        except Exception as e:
            logger.error(f"[UIPluginRegistry] 插件 {plugin_name} 源码预检失败，保留原注册: {e}")
            return False

        # 纯布局入口可显式选择独立试载。一般 UI 注册点/进程隔离仍走原装卸路径。
        if atomic:
            try:
                from .loaders.atomic_layout import load

                return load(self, plugin_name, plugin_path, spec, entry_code, previous)
            except Exception as exc:
                logger.error(f"[UIPluginRegistry] {plugin_name} 事务布局试载失败，保留原版本: {exc}")
                return False

        # 丢弃本插件残留的过期恢复条目（上一轮 standalone unload / 回滚失败的残留），
        # 仅保留其他插件的条目——避免跨插件泄漏导致已删除卡片的错误恢复。
        self._pending_card_restore = [e for e in self._pending_card_restore if e[0] != plugin_name]
        # 刷新欢迎卡片：只要该插件注册过/注册着 welcome tab 就失效缓存——
        # 仅改渲染函数实现（tab 集合不变）也须刷新已打开窗口的快照，
        # 否则「热重载前打开的标签页」永远显示旧 tab 内容。
        # 必须在 unload 前取快照：unload_plugin 会把本插件注册的 tab 清掉，
        # 之后再算 before 恒为空集（reload 场景就只剩 after_tabs 起作用）。
        prior_welcome_tabs = {k for k, v in self._welcome_tabs.items() if v.plugin_name == plugin_name}
        if previous or self.is_loaded(plugin_name):
            self.unload_plugin(plugin_name)

        import sys

        try:
            importlib.invalidate_caches()
            module = importlib.util.module_from_spec(spec)
            self._plugin_paths[plugin_name] = str(plugin_path)
            if sys.modules.setdefault(module_name, module) is not module:
                raise RuntimeError(f"模块名 {module_name} 已被占用")
            from .loaders.webview_imports import bind_ui_webview_imports

            bind_ui_webview_imports(module, ui_init.parent, owner=plugin_name)
            execute_entry(entry_code, module)
            register_func = getattr(module, "register_ui", None)
            if register_func is None:
                raise ValueError(f"Plugin {plugin_name} ui/__init__.py missing register_ui(registry) function")
            if views:
                self._native_views[plugin_name] = views.activate()
            with self._batch_workbench_registration():
                from .capabilities.ui_entry import UIEntry

                call_entry(register_func, UIEntry(self, plugin_name, views))
                if sys.modules.get(module_name) is not module:
                    raise RuntimeError("UI 入口在注册期间被替换或卸载")
            self._loaded_plugins.add(plugin_name)
            self._mount_titlebar_after_injection(plugin_name)
            logger.debug(f"[UIPluginRegistry] Loaded UI components for plugin: {plugin_name}")
            # P2-2：记录 ui/ 目录 mtime 签名（静默写入兑底轮询基准）
            try:
                self._ui_signatures[plugin_name] = self._compute_ui_signature(plugin_path)
            except Exception:
                pass
            after_tabs = {k for k, v in self._welcome_tabs.items() if v.plugin_name == plugin_name}
            if prior_welcome_tabs or after_tabs:
                self._schedule_welcome_refresh(plugin_name)
            # 热重载恢复：卸载前可见的浮动卡片 → 按新 widget_class 重建并恢复显示
            # （旧实例已在 unload 中销毁，_show_floating_card 会创建新实例 + toggle 显示）
            restore = [(win_id, cid) for (pname, win_id, cid) in self._pending_card_restore if pname == plugin_name]
            self._pending_card_restore = [e for e in self._pending_card_restore if e[0] != plugin_name]
            for win_id, cid in restore:
                try:
                    mw = self._window_main_widgets.get(win_id)
                    if mw is None:
                        continue
                    self._show_floating_card(cid, main_widget=mw)
                except Exception as re:
                    logger.warning(f"[UIPluginRegistry] 恢复可见卡片 {cid} 失败: {re}")
            if "service.desktop-studio:layout" in (manifest.get("capabilities") or ()):
                from drifox_zero.capabilities.injection import after_deferred_injections

                verdict = _DeferredLayoutResult()

                def validate_layout():
                    from drifox_zero.capabilities.registry import CapabilityRegistry

                    # 依赖尚未发布时 waiting 是正常的；只裁决本次注册中实际失败的布局。
                    if sys.modules.get(module_name) is not module:
                        return
                    bindings = CapabilityRegistry.get_instance().dependency_snapshot(plugin_name)["bindings"]
                    if not any(
                        item["surface"] == "ui"
                        and item["status"] == "failed"
                        and "service.desktop-studio:layout" in item["required"]
                        for item in bindings
                    ):
                        return
                    verdict.ok = False
                    logger.error(f"[UIPluginRegistry] {plugin_name} 原生布局激活失败，回滚 UI")
                    # 回调在加载锁释放后执行。重新验证模块身份，避免撤销随后已生效的更新。
                    self._rollback_layout_activation(
                        plugin_name, module_name, module, old_module, previous, old_path, previous_views
                    )

                after_deferred_injections(plugin_name, validate_layout)
                return verdict
            return True
        except Exception as e:
            logger.error(f"[UIPluginRegistry] Failed to load UI for {plugin_name}: {e}")
            self._restore_previous_ui(plugin_name, module_name, old_module, previous, old_path, previous_views)
            return False

    @_serialized
    def _rollback_layout_activation(self, plugin_name, module_name, module, old_module, previous, old_path, previous_views):
        import sys

        if sys.modules.get(module_name) is module:
            self._restore_previous_ui(plugin_name, module_name, old_module, previous, old_path, previous_views)

    def _restore_previous_ui(self, plugin_name, module_name, old_module, previous, old_path, previous_views):
        import sys

        from loguru import logger
        from drifox_zero.loaders._entrypoint import call_entry
        from .loaders.webview_imports import restore_ui_package

        # exec/register 或延迟布局 mount 失败；清理候选，再按原模块重新注册。
        self.unload_plugin(plugin_name)
        if old_module is not None:
            try:
                restore_ui_package(plugin_name, old_module, previous)
                if old_path is not None:
                    self._plugin_paths[plugin_name] = old_path
                reg = getattr(old_module, "register_ui", None)
                if not callable(reg):
                    raise RuntimeError("旧 UI 入口不可用")
                if previous_views:
                    self._native_views[plugin_name] = previous_views.activate()
                with self._batch_workbench_registration():
                    from .capabilities.ui_entry import UIEntry

                    call_entry(reg, UIEntry(self, plugin_name, previous_views))
                    if sys.modules.get(module_name) is not old_module:
                        raise RuntimeError("旧 UI 入口在回滚期间被替换或卸载")
                self._loaded_plugins.add(plugin_name)
                self._mount_titlebar_after_injection(plugin_name)
                logger.warning(f"[UIPluginRegistry] 已回滚 {plugin_name} 至上一版本 UI 注册")
            except Exception as re:
                from drifox_zero.capabilities.registry import CapabilityRegistry

                CapabilityRegistry.get_instance().release_plugin(plugin_name, surface="ui")
                self.unload_plugin(plugin_name)
                logger.error(f"[UIPluginRegistry] 回滚失败 {plugin_name}（{re}），等待下一次更新")
        else:
            logger.warning(
                f"[UIPluginRegistry] {plugin_name} 首次加载失败且无旧版本可回滚，"
                f"用户修复文件后下次 watchfiles 重载将自动重试"
            )

    def reload_plugin(self, plugin_name: str, plugin_path) -> bool:
        """重新加载插件 UI（先卸载后加载）"""
        return self.load_plugin(plugin_name, plugin_path)

    def _has_any_registration(self, plugin_name: str) -> bool:
        """该插件是否在任何 UI 扩展点注册表中留有条目。

        用于 unload_plugin 的幂等判定：无 ui/ 组件但注册过 config_schema
        自动设置卡的插件（如 gateway 平台插件）不在 _loaded_plugins，
        但其 settings card 须能被卸载清理，故不能仅凭 _loaded_plugins 拦截。

        ★ 遍历 UI_SLOT_DECLS 声明表，新增扩展点无需改动此处。
        """
        return any(decl.has_plugin(self, plugin_name) for decl in UI_SLOT_DECLS.values())

    def get_plugin_ui_slots(self, plugin_name: str) -> frozenset:
        """该插件**当前**占用的 UI 扩展点槽位集合（纯查询，无副作用）

        ⚠️ 只反映「此刻」的注册表状态，**不可**用于推导热重载该清理什么：
        插件卸载后其条目已从注册表消失，这份快照查不到它，而旧实例仍挂在
        界面上。清理必须走按归属的就地记账（见 WorkbenchPanel._page_owner）。

        ★ 遍历 UI_SLOT_DECLS 声明表，新增扩展点无需改动此处。

        Returns:
            frozenset[slot_id]；插件无任何注册时为空集。
        """
        if not plugin_name:
            return frozenset()
        return frozenset(decl.slot_id for decl in UI_SLOT_DECLS.values() if decl.has_plugin(self, plugin_name))

    def refresh_sidebar_launcher(self, *, badge_card_id: str = "") -> None:
        """刷新侧栏插件启动器与标题栏 tab（插件启用/禁用/装卸后调用）。

        公开入口，替代插件直接调 ``TabManagerWindow._update_shared_launcher()``。
        窗口未就绪时静默跳过（与旧的 get_instance() is None 语义一致）。
        """
        try:
            from .widgets.tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
            if tm is None:
                return
            if badge_card_id:
                from .contracts.ui_slots import parse_sidebar_badge

                # 更新角标时不重扫插件、图标路径和历史列表。未挂载的入口创建时读最新元数据。
                card = self._floating_cards.get(badge_card_id)
                if card is not None:
                    badge = parse_sidebar_badge(card.metadata)
                    tm._tab_panel.set_card_badge(badge_card_id, badge)
                    if any(badge_card_id in tabs for tabs in (tm._replace_open or {}).values()):
                        tm.titleBar.set_tab_badge(badge_card_id, badge)
                return
            tm._update_shared_launcher()
        except Exception as e:
            logger.warning(f"[UIPluginRegistry] 刷新侧栏启动器失败: {e}")

    def _remove_cards(self, plugin_name, cards_to_remove, *, restore):
        for cid in cards_to_remove:
            if restore:
                self._unregister_command_for_card(cid)
            else:
                self._card_command_names.pop(cid, None)
            if self._floating_cards[cid].container == "completion":
                self._discard_completions(card_id=cid)
            self._floating_cards.pop(cid, None)
            self._card_tab_titles.pop(cid, None)
            # per-tab 可见集合同步清理（插件卸载后卡片不再存在，残留条目
            # 会在重新安装同名插件时误恢复显示）
            for tab_cards in self._tab_card_visibility.values():
                tab_cards.discard(cid)
            # 清理所有窗口中该 card_id 的 widget 实例（含容器布局移除 + CardManager 注销）
            for win_id, win_instances in list(self._card_widget_instances.items()):
                widget = win_instances.pop(cid, None)
                if widget is not None:
                    # 记录卸载前可见状态：热重载（unload→load）后按新 widget_class 重建恢复，
                    # 避免「已打开标签页中的卡片视图不更新，必须重开标签页」
                    mw = self._window_main_widgets.get(win_id)
                    cm = getattr(mw, "_card_manager", None) if mw is not None else None
                    was_visible = cid in self._workbench_card_tabs
                    if not was_visible and cm is not None:
                        try:
                            was_visible = cm.is_card_visible(cid, win_id)
                        except (RuntimeError, AttributeError):
                            was_visible = False
                    # CardManager 侧同步注销（审计 #3 P2-1 + #19 问题 3）：
                    # unload 只清了 UIPluginRegistry 的 _card_widget_instances，
                    # _window_data 里该 card_id 的 cards/containers/system_cards/
                    # 压制关系/dock 列表残留 → 重装同名插件时 register_card 打
                    # 「已注册，将被覆盖」warning 且旧容器映射干扰新卡容器判定。
                    # 必须早于 _remove_widget_from_container：后者已 pop
                    # containers[card_id]，晚一步调会取不到 container_type 而
                    # 跳过 visible_cards 复位分支。
                    if cm is not None:
                        try:
                            cm.unregister_card(cid, win_id)
                        except (RuntimeError, AttributeError):
                            pass
                    self._remove_widget_from_container(win_id, cid, widget)
                    # 显式销毁旧实例：_remove_widget_from_container 仅 UI 清理不触发删除，
                    # 不 deleteLater 会残留旧模块闭包/信号槽引用（Qt 父对象引用链）
                    try:
                        widget.deleteLater()
                    except RuntimeError:
                        pass
                    if was_visible and restore:
                        self._pending_card_restore.append((plugin_name, win_id, cid))

    @_serialized
    def unload_plugin(self, plugin_name: str) -> bool:
        """卸载插件 UI，清理所有该插件的注册

        支持插件可选卸载回调：若插件模块定义了 ``unload_ui(registry)``，
        在清理注册表前调用，用于释放子进程/线程/资源（如代理池子进程）。
        热重载路径（load_plugin → unload_plugin → 重新加载）中，
        旧模块此时仍在 sys.modules，回调可访问旧模块的单例与子进程句柄。
        """
        from loguru import logger

        self.__dict__.get("_atomic_layouts", {}).pop(plugin_name, None)
        if views := getattr(self, "_native_views", {}).pop(plugin_name, None):
            views.close()
        if controller := self._isolated_ui.pop(plugin_name, None):
            controller.close()
        # 原逻辑以 ``not in _loaded_plugins`` 为前置拦截；但 config_schema 的
        # 自动设置卡（E1）在扫描阶段即注册，独立于 ui/ 组件加载——gateway 平台
        # 插件无 ui/ 目录、从不在 _loaded_plugins，卸载时若仅凭此拦截会零清理，
        # 残留空卡片「插件配置」。故改为：仅当确无任何注册项且未 loaded 时才
        # 视为已卸载（幂等返回 False）。
        from .loaders.webview_imports import retire_ui_package, ui_package

        module_name, owned = ui_package(plugin_name)
        if plugin_name not in self._loaded_plugins and not self._has_any_registration(plugin_name) and not owned:
            # 确无任何注册：返回 False（幂等）。
            return False
        # 丢弃本插件的待恢复条目：卸载前可见的浮动卡会被下方记入
        # _pending_card_restore（供热重载 load_plugin 恢复），但**删除路径**
        # （卸载后不再 load）没有消费方——残留条目会让重装同名插件时错误
        # 恢复一个已删除的卡片视图。此处与 load_plugin 入口的清理对称。
        self._pending_card_restore = [e for e in self._pending_card_restore if e[0] != plugin_name]
        # 0) 调用插件可选 unload_ui 回调（先于注册表清理，便于释放外部资源）
        try:
            old_module = owned.get(module_name)
            if old_module is not None:
                unload_ui = getattr(old_module, "unload_ui", None)
                if callable(unload_ui):
                    from drifox_zero.loaders._entrypoint import call_entry

                    from .capabilities.ui_entry import UIEntry

                    call_entry(unload_ui, UIEntry(self, plugin_name, views))
        except Exception as e:
            logger.warning(f"[UIPluginRegistry] unload_ui 回调失败 ({plugin_name}): {e}")
        # 清理前记录被移除的类型。新版本删掉渲染器时，已显示的块也要回到默认展示。
        self._custom_refresh.retire(k for k, v in self._content_renderers.items() if v.plugin_name == plugin_name)
        self._content_renderers = {k: v for k, v in self._content_renderers.items() if v.plugin_name != plugin_name}
        # 清理 tag renderers
        self._tag_renderers = {k: v for k, v in self._tag_renderers.items() if v.plugin_name != plugin_name}
        # 清理 message factories
        self._message_factories = [f for f in self._message_factories if f.plugin_name != plugin_name]
        # 记录该插件是否注册过欢迎卡片 tab（决定卸载后是否刷新欢迎卡片）
        had_welcome_tabs = any(v.plugin_name == plugin_name for v in self._welcome_tabs.values())
        # 清理 welcome tabs
        self._welcome_tabs = {k: v for k, v in self._welcome_tabs.items() if v.plugin_name != plugin_name}
        # 清理 welcome actions
        self._welcome_actions = {k: v for k, v in self._welcome_actions.items() if v.plugin_name != plugin_name}
        self._mention_providers = {k: v for k, v in self._mention_providers.items() if v.plugin_name != plugin_name}
        # 清理消息身份 provider（name / avatar 两条通道）
        self._identity_name_providers = [
            p for p in self._identity_name_providers if p.plugin_name != plugin_name
        ]
        self._identity_avatar_providers = [
            p for p in self._identity_avatar_providers if p.plugin_name != plugin_name
        ]
        # 清理该插件的动态工作台页签（window.workbench.open_tab）
        self.close_plugin_tabs_for_plugin(plugin_name)
        # 临时挂载不进入热重载重建队列（只能由原入口创建）。
        for key, info in list(self._floating_cards.items()):
            if isinstance(info, _DockedPlugin) and info.plugin_name == plugin_name:
                self._discard_docked_page(key)
        # 清理 floating cards + 对应命令
        cards_to_remove = [cid for cid, info in self._floating_cards.items() if info.plugin_name == plugin_name]
        self._remove_cards(plugin_name, cards_to_remove, restore=True)
        # 清理消息卡内嵌面板：先摘除已挂实例（面板可能含 QTimer/线程），再注销注册
        for pid in [k for k, v in self._card_inline_panels.items() if v.plugin_name == plugin_name]:
            self.detach_card_inline_panel(pid)
            self._card_inline_panels.pop(pid, None)
        # 清理 fence 渲染器注册
        self._fence_renderers = {k: v for k, v in self._fence_renderers.items() if v.plugin_name != plugin_name}
        self._plugin_paths.pop(plugin_name, None)
        # 清理 Phase D 四类扩展点注册
        self._sidebar_items = {k: v for k, v in self._sidebar_items.items() if v.plugin_name != plugin_name}
        self._input_buttons = {k: v for k, v in self._input_buttons.items() if v.plugin_name != plugin_name}
        self._context_actions = {k: v for k, v in self._context_actions.items() if v.plugin_name != plugin_name}
        # 清理消息卡片页脚扩展点
        if any(v.plugin_name == plugin_name for v in self._footer_stats.values()):
            self._footer_stats = {k: v for k, v in self._footer_stats.items() if v.plugin_name != plugin_name}
            self.schedule_footer_refresh()
        self._footer_actions = {k: v for k, v in self._footer_actions.items() if v.plugin_name != plugin_name}
        # 清理本地文件打开接管项：插件卸载后其接管能力已不存在，
        # 残留条目会让「打开文件」静默失败（open_file 里全是旧模块引用）
        self.unregister_file_openers(plugin_name)
        # 清理插件独立弹窗：销毁已开实例 + 移除注册 + 注销联动命令（幂等）
        for wid in [k for k, v in self._windows.items() if v.plugin_name == plugin_name]:
            self.close_window(wid)
            self._unregister_command_for_window(wid)
            self._windows.pop(wid, None)
        # config_schema 自动设置卡（metadata.auto_config_card）保留：其生命周期归
        # manifest 层（PluginManager._unregister_config_schema），ui 组件的 unload/load
        # 不得误伤——否则 targeted 热重载「rescan 注册卡 → ui 卸载清卡」会让插件配置卡
        # 从设置页消失，直到下一次全量扫描才回来（2026-09-14 安装/更新后配置卡不刷新回归）。
        self._settings_cards = {
            k: v
            for k, v in self._settings_cards.items()
            if v.plugin_name != plugin_name or v.metadata.get("auto_config_card")
        }
        # 清理插件独立设置大 tab（无 auto 语义，直接按归属清）
        self._settings_tabs = {k: v for k, v in self._settings_tabs.items() if v.plugin_name != plugin_name}
        # 清理工作区页面槽（Phase G）
        self._workspace_pages = {k: v for k, v in self._workspace_pages.items() if v.plugin_name != plugin_name}
        # 清理右侧工作台页签槽位（含其联动命令）
        self.unregister_workbench_tabs(plugin_name)
        # 兜底：注销该插件登记进账本的其余 UI 命令（工作区页等）
        self.unregister_ui_commands(plugin_name)
        # 清理标题栏常驻 tab 槽位
        self.unregister_titlebar_tabs(plugin_name)
        # 清理标题栏配套列表与内嵌 widget 槽位
        self.unregister_titlebar_lists(plugin_name)
        self.unregister_titlebar_widgets(plugin_name)
        # 清理服务槽
        self._sync_directories = {k: v for k, v in self._sync_directories.items() if v[0] != plugin_name}
        self._sync_files = {k: v for k, v in self._sync_files.items() if v[0] != plugin_name}
        self._remove_services(plugin_name)
        # 清理进程内 MCP gateway 中该插件登记的 handler
        try:
            from .dependencies import local_mcp_gateway
            if (gateway := local_mcp_gateway.get_gateway(create=False)) is not None:
                gateway.unregister_plugin(plugin_name)
        except Exception as e:
            logger.debug(f"[UIPluginRegistry] MCP handler 清理失败: {e}")
        # 清理通用区域条目（Phase E）；settings: 分区中 auto_config_card 条目保留（同上）
        changed = set()
        for region_id, region in self._regions.items():
            kept = {
                k: v
                for k, v in region["entries"].items()
                if v.plugin_name != plugin_name
                or (getattr(v.payload, "metadata", None) or {}).get("auto_config_card")
            }
            if len(kept) != len(region["entries"]):
                changed.add(region_id)
            region["entries"] = kept
        self._notify_region_changes(changed)
        # 先按宿主顺序清理控件，再释放插槽句柄，避免重复通知。
        for (owner, _, _), (_, _, release) in tuple(getattr(self, "_slot_handles", {}).items()):
            if owner == plugin_name:
                release()
        # 清理 UI 模块槽（Phase F）：仅移除该 plugin 的实现，其余保留
        for module_id, impls in list(self._ui_modules.items()):
            kept = [s for s in impls if s[0] != plugin_name]
            if kept:
                self._ui_modules[module_id] = kept
            else:
                self._ui_modules.pop(module_id, None)
        # 事件总线退订：防止悬挂回调引用已卸载的旧模块闭包
        from .dependencies import event_bus

        event_bus().unsubscribe_plugin(plugin_name)
        # 能力池订阅释放：断开 stream.subscribe / window.events 建立的连接，
        # 防止插件卸载后回调仍引用旧模块闭包（与 UIEventBus 退订同源需求）。
        try:
            from drifox_zero.capabilities.registry import CapabilityRegistry

            CapabilityRegistry.get_instance().release_plugin(plugin_name, surface="ui")
        except Exception as e:
            logger.warning(f"[UIPluginRegistry] 释放能力订阅失败 ({plugin_name}): {e}")
        self._loaded_plugins.discard(plugin_name)
        # 静默写入兜底轮询的签名条目：不清会留下脏 key（插件路径已 pop，
        # 下一轮 poll_silent_ui_changes 拿着失效路径空转）。
        self._ui_signatures.pop(plugin_name, None)
        # unload_ui 可能还会导入子模块，按最新归属摘除。
        retire_ui_package(plugin_name)
        logger.debug(f"[UIPluginRegistry] Unloaded UI components for plugin: {plugin_name}")
        if had_welcome_tabs:
            self._schedule_welcome_refresh(plugin_name)
        return True

    # ── P2-2：热重载 last-known-good——静默写入兜底轮询 ──────────────

    @staticmethod
    def _compute_ui_signature(plugin_path) -> float:
        """ui/ 目录 mtime 签名（全部文件 mtime 最大值；目录不存在返回 -1）。

        遍历用 os.scandir 手工递归而非 Path.rglob，签名语义与旧实现一致：
        - 目录判定 entry.is_dir(follow_symlinks=False)：软链接目录不递归
          （同 rglob 默认行为），目录条目零 stat；
        - 文件判定 entry.is_file()（跟随软链接，同 Path.is_file），随后
          entry.stat() 复用枚举阶段已拿到的 DirEntry 信息，不再为每个
          条目单独发起一次 stat（Windows 上 stat 直接来自 FindFirstFile
          的 WIN32_FIND_DATA，POSIX 上命中 d_type/stat 缓存）；
        - 不可读目录或条目静默跳过，与 rglob 对 PermissionError 的处理一致。
        """
        ui_dir = Path(plugin_path) / "ui"
        if not ui_dir.is_dir():
            return -1.0
        latest = -1.0
        pending = [str(ui_dir)]
        while pending:
            current = pending.pop()
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                pending.append(entry.path)
                            elif entry.is_file():
                                latest = max(latest, entry.stat().st_mtime)
                        except OSError:
                            continue
            except OSError:
                continue
        return latest

    def poll_silent_ui_changes(self) -> list:
        """比对 ui/ 目录 mtime 签名，静默写入（错过 watchfiles 事件）触发重载。

        重载复用 load_plugin（失败走既有回滚恢复旧注册，即 last-known-good）。
        Returns: 本轮触发重载的插件名列表。
        """
        from loguru import logger

        reloaded: list = []
        for name, sig in list(self._ui_signatures.items()):
            plugin = self._plugin_paths.get(name)
            if not plugin:
                continue
            current = self._compute_ui_signature(Path(plugin))
            if current == sig:
                continue
            logger.warning(
                f"[UIPluginRegistry] 插件 '{name}' ui 目录签名变化（静默写入兜底触发重载）"
            )
            ok = self.reload_plugin(name, Path(plugin))
            if ok:
                reloaded.append(name)
            self._ui_signatures[name] = self._compute_ui_signature(Path(plugin))
        return reloaded


    def _schedule_welcome_refresh(self, plugin_name: str = "") -> None:
        """延迟合并欢迎卡片刷新（debounce）

        插件批量加载/卸载（load_all_enabled_plugins / 插件市场批量操作）会逐个
        触发 load_plugin/unload_plugin，若每个注册 welcome tab 的插件都立即
        _refresh_welcome_cards，会对所有窗口执行 N 次欢迎卡片重建
        （QWebEngineView 每次 100-500ms 主线程占用）→ 启动/热重载卡顿。

        用 QTimer.singleShot(0) 把同一事件循环批次内的多次请求合并为一次刷新：
        同步 for 循环全部跑完后，事件循环才执行单次刷新回调。

        ``plugin_name``：本次变更的插件。仅该插件的 tab 集合变化才重建整卡；
        tab 集合不变（同 key 热重载换渲染函数）只就地重渲染该插件当前显示的卡片。
        省略 / 空串 = 未指定插件，保持全量刷新口径（旧调用方兼容）。
        """
        pending_plugins = getattr(self, "_welcome_refresh_plugins", None)
        if pending_plugins is None:
            pending_plugins = self._welcome_refresh_plugins = set()
        pending_plugins.add(str(plugin_name or ""))
        if self._welcome_refresh_pending:
            return
        self._welcome_refresh_pending = True
        try:
            from PyQt5.QtCore import QTimer

            QTimer.singleShot(0, self._flush_welcome_refresh)
        except Exception:
            # 无 Qt 事件循环环境（测试等）：同步兜底刷新
            self._flush_welcome_refresh()

    def _flush_welcome_refresh(self) -> None:
        """执行合并后的欢迎卡片刷新（singleShot 回调 / 同步兜底）"""
        from loguru import logger

        self._welcome_refresh_pending = False
        plugins = getattr(self, "_welcome_refresh_plugins", None) or set()
        self._welcome_refresh_plugins = set()
        # 空集 / 含空串（未指定插件）→ None = 全量口径（沿用旧行为）
        target_plugins = None if (not plugins or "" in plugins) else set(plugins)
        try:
            self._refresh_welcome_cards(target_plugins)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[UIPluginRegistry] _flush_welcome_refresh failed: {e}")

    def _refresh_welcome_cards(self, target_plugins: Optional[set[str]] = None) -> None:
        """插件 UI 加载/卸载后刷新所有窗口的欢迎卡片

        欢迎卡片的 tabs 在卡片创建时从 registry 一次性构建（
        MessageCard._build_welcome_mode_tabs）；若卡片先于插件 UI 加载
        创建（插件热重载 / 启用 / 加载顺序变化），tabs 不会自动更新。
        此处对已缓存卡片的窗口：失效缓存（下次显示重建），当前正显示
        欢迎卡片的窗口立即重建。尚无缓存卡片的窗口（正常启动路径：
        卡片在插件加载后才创建）无需处理。

        定向优化：``target_plugins``（flush 传入的变更插件集合）非空且卡片
        的 tab 集合没有变化（``_welcome_card_tabs_stale()`` 为假）时，不销毁
        整张卡 / 不重建 QWebEngineView——仅当当前 mode 属于变更插件时调用
        ``_rerender_welcome_card()`` 就地换 body（返回 False 则回退整卡重建）。
        tab 集合/文案变了则先尝试 ``_sync_welcome_card_tabs()`` 就地重建 tab 栏
        （不销毁卡片；插件热重载 unload 阶段的短暂缺席不再触发整卡闪烁），
        仅当窗口不支持就地同步或同步失败才走 invalidate + 重建兜底。

        🛡️ DEBUG 日志（2026-08-23 bug fix）：原 except: pass 完全静默，
        invalidate 后重建链任何一环崩溃（QWebEngineView 初始化 / Settings 单例
        异常 / 窗口契约属性缺失）都无法从日志追踪。改为 DEBUG 输出每步决策，
        异常时 WARNING 暴露堆栈，便于排查「欢迎卡片消失 / 新建会话不出现」。
        """
        from loguru import logger

        total = len(self._window_main_widgets)
        skipped_no_method = 0
        skipped_no_cache = 0
        skipped_unchanged = 0
        invalidated = 0
        rerendered = 0
        resynced = 0
        deferred = 0
        rescheduled = 0
        for mw in list(self._window_main_widgets.values()):
            try:
                # 🛡️ 窗口 C++ 对象已析构（窗口关闭与插件热重载竞态）时，其缓存的
                # 欢迎卡片必然已随父容器被 Qt 递归删除，而 Python 引用仍悬垂。
                # sip.isdeleted() 对「ownership 在 C++ 侧」的 widget 返回 False，
                # 只有显式检查宿主窗口本身才能拦下（否则 hide() → access violation）。
                try:
                    from PyQt5 import sip

                    if sip.isdeleted(mw):
                        skipped_no_method += 1
                        continue
                except Exception:
                    pass
                if not hasattr(mw, "_invalidate_welcome_card"):
                    skipped_no_method += 1
                    logger.debug(
                        f"[UIPluginRegistry] _refresh_welcome_cards: window={getattr(mw, '_window_id', '?')} "
                        f"缺 _invalidate_welcome_card 方法，跳过"
                    )
                    continue
                window_id = getattr(mw, "_window_id", None)
                cache = getattr(mw, "_welcome_card_cache", {})
                if window_id is None or window_id not in cache:
                    skipped_no_cache += 1
                    continue  # 尚无缓存卡片，正常启动路径无需刷新
                # tab 集合没变（同 key 热重载换渲染函数）：不销毁整卡，避免
                # QWebEngineView 重建闪一下；只有当前显示的 mode 属于本次变更插件
                # 才就地重渲染该卡 body，其他 tab 保持不动（切过去自然用新代码渲染）。
                stale = True
                stale_check = getattr(mw, "_welcome_card_tabs_stale", None)
                if callable(stale_check):
                    try:
                        stale = bool(stale_check())
                    except Exception:
                        stale = True
                card = cache.get(window_id)
                if not stale and target_plugins is not None:
                    mode = str(getattr(card, "_welcome_mode", "") or "")
                    info = self._welcome_tabs.get(mode)
                    owner = str(getattr(info, "plugin_name", "") or "")
                    if owner not in target_plugins:
                        skipped_unchanged += 1
                        continue
                # 后台窗口/普通对话隐藏的窗口级欢迎页只记录注册表变更；
                # 实际 showEvent 再同步最新版，连续更新合并为一次。
                defer = getattr(card, "_defer_welcome_registry_refresh", None)
                if callable(defer) and defer(mw) is True:
                    deferred += 1
                    continue
                # 旧版或无法延迟的隐藏卡片按既有失效路径处理。
                if getattr(mw, "_displayed_session_id", None) is not None:
                    mw._invalidate_welcome_card()
                    invalidated += 1
                    continue
                if not stale:
                    rerender = getattr(mw, "_rerender_welcome_card", None)
                    ok = False
                    if callable(rerender):
                        try:
                            ok = bool(rerender())
                        except Exception:
                            ok = False
                    if ok:
                        card._welcome_registry_dirty = False
                        rerendered += 1
                        continue
                    # _rerender_welcome_card 返回 False（异常/无有效卡片）→ 回退整卡重建
                    stale = True
                if stale:
                    # tab 集合/文案变了：先尝试就地同步 tab 栏（不销毁整卡）。
                    # 插件热重载/更新走 unload→install→load，unload 一卸载插件 tab
                    # 就短暂缺席；直接 invalidate + 重建会让欢迎卡片肉眼闪一下。
                    sync_tabs = getattr(mw, "_sync_welcome_card_tabs", None)
                    if callable(sync_tabs):
                        try:
                            if bool(sync_tabs()):
                                card._welcome_registry_dirty = False
                                resynced += 1
                                continue
                        except Exception:
                            pass
                mw._invalidate_welcome_card()
                invalidated += 1
                if getattr(mw, "_displayed_session_id", None) is None:
                    # 当前正显示欢迎卡片（无会话上下文）→ 立即重建，避免空白。
                    # 走交错时间片调度（_schedule_initial_welcome），避免 N 个窗口
                    # 的 QWebEngineView 重建（100-500ms/个）在同一事件批次连续
                    # 同步执行卡死 UI（对齐 _create_new_session 的 C2 优化）。
                    if hasattr(mw, "_schedule_initial_welcome"):
                        mw._schedule_initial_welcome()
                        rescheduled += 1
                    else:
                        mw._show_initial_welcome()
                        rescheduled += 1
            except Exception as e:  # noqa: BLE001
                wid = getattr(mw, "_window_id", "<unknown>")
                logger.warning(f"[UIPluginRegistry] _refresh_welcome_cards: window={wid} 处理失败: {e}")
        logger.debug(
            f"[UIPluginRegistry] _refresh_welcome_cards: total={total} "
            f"skipped_no_method={skipped_no_method} skipped_no_cache={skipped_no_cache} "
            f"skipped_unchanged={skipped_unchanged} invalidated={invalidated} "
            f"rerendered={rerendered} resynced={resynced} deferred={deferred} rescheduled={rescheduled}"
        )

    def _remove_widget_from_container(self, window_id: str, card_id: str, widget) -> None:
        """从容器布局和 CardManager 中移除指定 widget（不触发删除，仅 UI 清理）

        Args:
            window_id: 窗口 ID
            card_id: 卡片 ID
            widget: 要移除的 widget 控件
        """
        try:
            # 0. 工作台卡片 tab：从工作台页签条摘除（widget 由下方统一销毁）
            if card_id in self._workbench_card_tabs:
                self._workbench_card_tabs.pop(card_id, None)
                for cards in self._workbench_card_scopes.values():
                    cards.discard(card_id)
                host = self._resolve_global_host()
                panel = getattr(host, "workbench_panel", None) if host is not None else None
                if panel is not None:
                    try:
                        panel.close_card_tab(card_id)
                    except Exception:
                        pass

            # 1. 从 CardManager 隐藏并解除注册
            mw = self._window_main_widgets.get(window_id)
            if mw is not None:
                card_manager = getattr(mw, "_card_manager", None)
                if card_manager is not None:
                    # 如果卡片当前可见，先隐藏
                    if card_manager.is_card_visible(card_id, window_id):
                        card_manager.hide_card(card_id, window_id)
                    # 移动卡片时一并摘掉旧页签和回调。卸载路径可能已先注销。
                    if hasattr(card_manager, "unregister_card"):
                        card_manager.unregister_card(card_id, window_id)

            # 2. 从容器布局移除
            # 🛡️ 热重载防崩（2026-11-03 crash_20261103_152810）：先 hide 再脱父树。
            # QWebEngineView 是原生 HWND：可见态直接 setParent(None) 会变独立顶层
            # 窗口白闪，且可见性变化会同步联动 Chromium renderer——摘除若发生在
            # 该联动栈内会走进 Qt5WebEngineWidgets 销毁链读 0x0 崩溃。收敛顺序
            # 必须为 hide → 容器摘除 → setParent(None) → deleteLater。
            hide = getattr(widget, "hide", None)
            if callable(hide):
                try:
                    hide()
                except RuntimeError:
                    pass
            parent_getter = getattr(widget, "parent", None)
            parent_container = parent_getter() if callable(parent_getter) else None
            if parent_container is not None and hasattr(parent_container, "remove_card"):
                try:
                    parent_container.remove_card(card_id)
                except Exception:
                    pass

            # 3. 标记为待删除
            set_parent = getattr(widget, "setParent", None)
            if callable(set_parent):
                set_parent(None)
            delete_later = getattr(widget, "deleteLater", None)
            if callable(delete_later):
                delete_later()

            # ── 兜底恢复：强制检查并恢复输入区 ──
            # 场景：上述 hide_card 可能因 RuntimeError（widget 已被销毁）提前返回
            # 而未触发 hidden_callbacks（_on_system_card_closed），导致输入区永久隐藏。
            # 此处主动调用恢复逻辑，确保无论回调链是否断裂，输入区都能正确恢复。
            try:
                from loguru import logger

                if mw is not None and hasattr(mw, "_on_system_card_closed"):
                    # 先检查是否还有其他系统卡片可见
                    card_manager = getattr(mw, "_card_manager", None)
                    wnd_id = window_id
                    if card_manager is not None and wnd_id is not None:
                        all_closed = True
                        # 通过 mw._system_card_ids 获取系统卡片 ID 集合
                        sys_card_ids = getattr(mw, "_system_card_ids", None)
                        if sys_card_ids is not None:
                            for cid in sys_card_ids:
                                if card_manager.is_card_visible(cid, wnd_id):
                                    all_closed = False
                                    break
                        else:
                            all_closed = not card_manager.is_card_visible(card_id, wnd_id)
                        if all_closed and getattr(mw, "_system_cards_open", False):
                            mw._on_system_card_closed(card_id)
                            logger.debug(f"[UIPluginRegistry] 兜底恢复输入区（card={card_id}, window={window_id}）")
            except Exception:
                pass
        except RuntimeError:
            # widget 已被销毁，忽略
            pass

    def _unregister_command_for_card(self, card_id: str) -> None:
        """卸载浮动卡片对应的命令（按注册时记录的实际命令名反查，避免前缀错配）"""
        cmd_name = self._card_command_names.pop(card_id, None)
        if cmd_name:
            self.unregister_ui_command(cmd_name)

    def load_all_enabled_plugins(self, plugin_dirs) -> int:
        """批量加载所有已启用的 UI 插件

        Args:
            plugin_dirs: List[Tuple[plugin_name, plugin_path]]

        Returns:
            成功加载的数量
        """
        count = 0
        for name, path in plugin_dirs:
            if self.ensure_plugin_loaded(name, path):
                count += 1
        return count

    def get_message_factories(self) -> List[MessageFactoryInfo]:
        """按 priority 降序返回"""
        return sorted(self._message_factories, key=lambda f: -f.priority)

    def card_placement(self, card_id: str) -> str:
        """读取当前会话的位置，不唤起插件或切换输入框会话。"""
        info = self._floating_cards.get(card_id)
        if info is None:
            return ""
        if info.session_bound:
            key = self._completion_key(card_id, self._composer_host())
            return self._floating_cards[key].container
        if self._detached_windows:
            if info.container == "completion":
                mw = self._composer_host()
            else:
                mw = self._resolve_global_host() or self._main_widget
            if self._detached_card_key(card_id, mw) != card_id:
                return "window"
        return info.container

    def get_floating_cards(self) -> Dict[str, FloatingCardInfo]:
        return dict(self._floating_cards)


    def is_loaded(self, plugin_name: str) -> bool:
        return plugin_name in self._loaded_plugins

    def list_loaded_plugins(self) -> List[str]:
        return sorted(self._loaded_plugins)

    def get_ui_command_names(self) -> set:
        """获取所有由 UI 插件注册的命令名集合"""
        return self._ui_command_names.copy()

    def set_main_widget(self, widget: Any) -> None:
        self._main_widget = widget
        # 注册到窗口映射（_refresh_welcome_cards 等遍历依赖）。_window_main_widgets
        # 语义为"所有窗口"（unregister_window 按 window_id 清理，见其 docstring），
        # 但历史上唯一注册点是 _show_floating_card——仅显示过浮动卡片的窗口在册，
        # 导致 Tab 子窗口 / 未显示浮动卡片的窗口在插件 UI 加载/卸载时欢迎卡片不刷新。
        # 窗口 __init__ 即注册（main_widget L3166 调用点），生命周期仍由
        # unregister_window（closeEvent）清理。
        try:
            wid = getattr(widget, "_window_id", None)
            if wid:
                self._window_main_widgets[wid] = widget
        except Exception:
            pass

    def set_context_provider(
        self, provider: Callable[[], Dict[str, Any]], window_id: str = None, *, scope: str = None
    ) -> None:
        """设置上下文提供者（按作用域存储：scope=session_id 权威，window_id 兼容别名）

        UI 浮动卡片首次显示时，会调用此 provider 获取上下文 dict，
        然后通过 ``widget.set_context(context)`` 传递给卡片。

        Args:
            provider: 无参可调用对象，返回包含上下文键值对的 dict。
                      建议至少提供：project_root, project_name, session_id, window_id。
            window_id: 兼容别名（旧窗口唯一标识）。
            scope: 统一会话作用域键（session_id）或 GLOBAL_SCOPE。
                   window_id 与 scope 都传且不同时双写（先双写后切读）；都不传则设全局兼容 provider。
        """
        scope_key = str(scope or "")
        wid_key = str(window_id or "")
        if scope_key:
            self._context_providers[scope_key] = provider
        if wid_key and wid_key != scope_key:
            self._context_providers[wid_key] = provider
        if not scope_key and not wid_key:
            self._context_provider = provider

    def _build_card_context(
        self, card_info: FloatingCardInfo, window_id: str = None, *, scope: str = None
    ) -> Dict[str, Any]:
        """构建卡片上下文 dict

        优先级：卡片专属 context_provider > 作用域级 provider > 全局兼容 provider。
        最后叠加卡片元信息（plugin_name, card_id），不会被覆盖。
        ``scope`` 为权威作用域键（session_id），``window_id`` 兼容别名。

        Returns:
            上下文 dict（可能为空）
        """
        ctx: Dict[str, Any] = {}
        global_scope = False
        scope_key = str(scope or window_id or "")
        try:
            if card_info.context_provider is not None:
                ctx.update(card_info.context_provider())
            elif scope_key and scope_key in self._context_providers:
                ctx.update(self._context_providers[scope_key]())
            else:
                # 全局作用域（Tab 级卡片）：动态解析当前活跃对话窗口的 provider，
                # 切 Tab 后卡片拉到的是新活跃窗口的 project_root/session_id
                global_scope = True
                active_provider = self._resolve_active_window_provider()
                if active_provider is not None:
                    ctx.update(active_provider())
                elif self._context_provider is not None:
                    ctx.update(self._context_provider())
        except Exception:
            pass
        # 卡片元信息始终注入
        ctx.setdefault("plugin_name", card_info.plugin_name)
        ctx.setdefault("card_id", card_info.card_id)
        # 统一会话架构：session_id 是插件作用域的权威键（window_id 过渡期保留）。
        # provider 未提供时从宿主当前会话补，保证 ctx 必有 session_id 键。
        if not ctx.get("session_id"):
            try:
                _sess_host = ctx.get("main_widget")
                _sm = getattr(_sess_host, "session_manager", None) if _sess_host is not None else None
                _sess = _sm.get_current_session() if _sm is not None else None
                ctx["session_id"] = str(getattr(_sess, "session_id", "") or "") if _sess is not None else ""
            except Exception:
                ctx["session_id"] = ""

        # 能力池按插件名重建：窗口级 ctx 是共享的，声明裁剪必须在知道插件身份后做。
        # 这里是所有浮动卡/工作台页/设置卡 ctx 的唯一出口，一处覆盖全部路径。
        _host = ctx.get("main_widget")
        if _host is not None:
            # ★ 全局作用域（Tab 级卡片）不登记插件 → 窗口绑定：其宿主不是某个
            # 具体窗口，绑到「构建 ctx 时的活跃窗口」会把插件后续全部 caps_for
            # 调用冻结在那个窗口。回归：历史会话页（左侧全局卡）在标签 B 建卡，
            # 切回标签 A 点会话仍加载进 B——session.manage 的 host 来自这里。
            # 全局卡的 host 必须每次动态解析（resolve.active_main_widget）。
            if not global_scope:
                # 登记插件 → 窗口绑定：后台线程（无 ctx）经 caps_for 取能力时用它
                # 解析 host，否则 window.current / session.read 这类能力在后台必然拿到空。
                from .dependencies import extensions_capabilities

                extensions_capabilities.note_host(card_info.plugin_name, _host)
            _pool = _capabilities_for(card_info.plugin_name, _host)
            if _pool is not None:
                ctx["capabilities"] = _pool
            else:
                ctx.pop("capabilities", None)
            if "services" in ctx:
                ctx["services"] = _services_for(card_info.plugin_name, _pool)

        # 注入插件图标路径（供卡片在头部/标题等位置展示）
        try:
            from .dependencies import plugin_catalog

            pm = plugin_catalog
            pi = pm.get_plugin(card_info.plugin_name)
            if pi and pi.icon_config:
                icon_info = {}
                for theme in ("light", "dark"):
                    p = pi.icon_config.get(theme)
                    if p:
                        icon_info[theme] = str(p)
                if icon_info:
                    ctx["plugin_icon"] = icon_info
        except Exception:
            pass

        # 临时投影隐藏与用户关闭卡片的语义不同，调用时按当前状态生成快照。
        ctx["tab_sync_in_progress"] = self._tab_sync_in_progress
        return ctx

    def _resolve_active_window_provider(self) -> Optional[Callable[[], Dict[str, Any]]]:
        """解析当前活跃对话窗口的上下文 provider（全局卡片作用域用）

        Returns:
            活跃窗口的 provider；Tab 管理器不可用或无对应 provider 时返回 None
        """
        try:
            from .widgets.tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
            if tm is None:
                return None
            active = tm.get_current_window()
            if active is None:
                return None
            wid = getattr(active, "_window_id", None)
            if wid and wid in self._context_providers:
                return self._context_providers[wid]
        except Exception:
            pass
        return None

    def _make_context_provider(
        self, card_info: FloatingCardInfo, window_id: str = None, *, scope: str = None
    ) -> Callable[[], Dict[str, Any]]:
        """创建一个上下文提供函数（闭包），供卡片按需拉取最新上下文

        当前窗口的卡片每次调用时通过 _build_card_context 更新项目、会话和主题信息。
        输入补全卡绑定到创建时的会话，切走后仅保留所属身份信息。

        作用域隔离：``scope``（session_id）/ ``window_id`` 用于查找对应作用域的
        专属 context_provider。

        新卡片应实现 ``set_context_provider(provider)`` 接口，
        在 showEvent / show_card 等时机自行调用 provider 获取最新上下文。
        """

        if card_info.session_bound and window_id in self._completion_scope:
            sid = self._completion_scope[window_id]

            def _completion_provider() -> Dict[str, Any]:
                mw = self._window_main_widgets.get(window_id)
                if mw is None or self._completion_session_id(mw) != sid:
                    # 后台任务仍可识别所属会话，但不能从另一会话拉到输入框和项目。
                    return {
                        "plugin_name": card_info.plugin_name,
                        "card_id": card_info.card_id,
                        "window_id": window_id,
                        "session_id": sid,
                    }
                ctx = self._build_card_context(card_info, window_id)
                ctx["session_id"] = sid
                return ctx

            return _completion_provider

        def _provider() -> Dict[str, Any]:
            return self._build_card_context(card_info, window_id, scope=scope)

        return _provider

    def re_register_all_commands(self) -> None:
        """重放账本中的全部 UI 命令到 CommandManager

        用于 register_all_commands / reload_all_commands 之后恢复 UI 插件命令
        （这些命令会被 reload 清空）。★ 全量重放：覆盖浮动卡 + 工作台页 +
        工作区页 + 侧边栏项 + 输入区按钮 + 标题栏 tab 等一切登记进账本的 UI 命令。
        """
        from .session_events import batch_command_shortcuts

        with batch_command_shortcuts():
            for name in list(self._ui_commands):
                self._apply_ui_command(name)
        # 诊断留档（支持排查「命令没出现在命令卡片 / 快捷键管理」）：
        # 命中此日志说明命令确已进命令表，问题在消费端；看不到此日志说明账本为空。
        if self._ui_commands:
            logger.debug(
                f"[UIPluginRegistry] UI 命令已重放 {len(self._ui_commands)} 条 → CommandManager: "
                f"{sorted(self._ui_commands)}"
            )


    def drop_scope_state(self, scope: str) -> None:
        """会话关闭/删除/归档：释放该作用域的工作台与浮动卡占用（对齐 codefox）。

        - 清浮动卡可见集合与工作台卡片打开集合；
        - 销毁该作用域的动态插件页签 widget；
        - 卡片实例在无任何作用域引用且当前未挂载时销毁（下次打开重建）。
        """
        scope = str(scope or "")
        if not scope:
            return
        for wid, sid in list(self._completion_scope.items()):
            if sid == scope:
                mw = self._window_main_widgets.get(wid)
                if self._widget_alive(mw):
                    self._park_completions(mw, sid)
        self._discard_completions(session_id=scope)
        for key, info in list(self._floating_cards.items()):
            if isinstance(info, _DockedPlugin) and info.scope == scope:
                if info.origin in ("completion", "page"):
                    self._discard_docked_page(key)
                elif info.origin == "window":
                    self.close_window(info.source_id)
        self._tab_card_visibility.pop(scope, None)
        removed_cards = self._workbench_card_scopes.pop(scope, None) or set()
        for card_id in removed_cards:
            if card_id in self._workbench_card_tabs:
                continue
            if any(card_id in cards for cards in self._workbench_card_scopes.values()):
                continue
            self._dispose_card_instance(card_id)
        for key in [k for k, e in list(self._plugin_tabs.items()) if e.get("scope") == scope]:
            self._close_plugin_tab_now(key, user=False)
        self._plugin_tab_scopes.pop(scope, None)
        if self._active_tab_scope == scope:
            self._active_tab_scope = None

    def _dispose_card_instance(self, card_id: str) -> None:
        """销毁某张卡片在各宿主窗口的缓存实例（下次打开重建）。"""
        card_id = str(card_id or "")
        if not card_id:
            return
        for instances in list(self._card_widget_instances.values()):
            widget = instances.pop(card_id, None)
            if widget is None:
                continue
            try:
                if self._widget_alive(widget):
                    widget.hide()
                    widget.setParent(None)
                    widget.deleteLater()
            except Exception:
                pass

    def unregister_window(self, window_id: str, *, scope: str = None) -> None:
        """窗口关闭时注销该作用域的全部 UI 插件状态，释放引用（泄漏修复 P0）。

        窗口 __init__ 会调用 set_main_widget(self) + set_context_provider(
        self._build_ui_context, self._window_id)——provider 闭包持有窗口引用，
        且 _window_main_widgets / _card_widget_instances 也按 window_id 缓存
        窗口引用。closeEvent 若不清理，这些注册表会持续强引用已关闭的窗口
        对象树，导致 C++ deleteLater 后 Python 对象无法回收。

        清理项：
        - _context_providers[scope]：上下文提供者闭包（持有窗口引用）
        - _window_main_widgets[scope]：窗口主 widget 引用
        - _card_widget_instances[scope]：该窗口的浮动卡片 widget 实例
        - _main_widget：单例兼容路径，若指向该窗口则置 None

        Args:
            window_id: 窗口 ID（OpenAIChatToolWindow._window_id）
            scope: 统一会话作用域键（session_id）；与 window_id 都给时两者都清理。
        """
        keys: list[str] = []
        for key in (window_id, scope):
            key = str(key or "")
            if key and key not in keys:
                keys.append(key)
        if not keys:
            return
        for cid, info in list(self._floating_cards.items()):
            if isinstance(info, _DockedPlugin) and info.owner_window in keys:
                self._discard_docked_page(cid)
        for key in keys:
            self._completion_scope.pop(key, None)
            self._discard_completions(window_id=key)
            self._context_providers.pop(key, None)
            self._window_main_widgets.pop(key, None)
            self._card_widget_instances.pop(key, None)
        # 兼容不能创建弱引用的自定义卡片。按窗口精确清理，保留其他窗口的同名会话。
        for refs in list(self._inline_panel_cards.values()):
            for bucket in list(refs):
                if bucket[0] == window_id:
                    refs.pop(bucket, None)
        # 插件 → 作用域绑定里指向该作用域的条目一并清掉（后台线程会拿它解析 host）
        from .dependencies import extensions_capabilities

        for _plugin, _host in list(extensions_capabilities.plugin_hosts.items()):
            if _host is self._main_widget or str(getattr(_host, "_window_id", None) or "") in keys:
                extensions_capabilities.forget_host(_plugin, _host)
        for key in keys:
            # per-tab 可见集合随作用域销毁清理；若被关闭的是当前投影标签，重置作用域
            self._tab_card_visibility.pop(key, None)
            # 工作台卡片 per-tab 打开集合：按作用域索引，关窗清理（其他作用域保留）
            self._workbench_card_scopes.pop(key, None)
            # 该作用域下的动态插件页签随作用域销毁一起销毁
            for tab_key in [k for k, e in list(self._plugin_tabs.items()) if e.get("scope") == key]:
                self._close_plugin_tab_now(tab_key, user=False)
            self._plugin_tab_scopes.pop(key, None)
            if self._active_tab_scope == key:
                self._active_tab_scope = None
        if self._main_widget is not None:
            try:
                wid = str(getattr(self._main_widget, "_window_id", None) or "")
                if wid in keys:
                    self._main_widget = None
            except Exception:
                pass

    def reset(self) -> None:
        """清空所有状态（仅供测试使用）"""
        for _, _, release in tuple(self._slot_handles.values()):
            release()
        self.destroy_all_windows()
        # reset 也要执行宿主级事件退订。这里的订阅没有 plugin_name，
        # 不能依赖 unload_plugin 的 unsubscribe_plugin 清理，否则旧 registry
        # 会继续被 UIEventBus 持有，重建单例后仍会收到事件。
        try:
            from .dependencies import base_events, event_bus

            bus = event_bus()
            bus.unsubscribe(base_events.EV_SESSION_BOUND, self._on_completion_session_bound)
            bus.unsubscribe(base_events.EV_PROJECT_CHANGED, self._on_project_changed_event)
            bus.unsubscribe(base_events.EV_THEME_CHANGED, self._on_theme_changed_event)
        except Exception:
            pass
        # UI 注册表是 UI 命令的账本，清空账本前先注销已实际接管的命令，
        # 否则 CommandManager 会留下指向旧插件闭包的命令。
        for command_name in list(self._ui_commands):
            self.unregister_ui_command(command_name)
        self._custom_refresh.close()
        self._custom_refresh = type(self._custom_refresh)()
        self._content_renderers.clear()
        self._tag_renderers.clear()
        self._fence_renderers.clear()
        self._plugin_paths.clear()
        self._message_factories.clear()
        self._floating_cards.clear()
        self._card_inline_panels.clear()
        self._inline_panel_cards.clear()
        self._welcome_tabs.clear()
        self._welcome_actions.clear()
        self._mention_providers.clear()
        self._identity_name_providers.clear()
        self._identity_avatar_providers.clear()
        self._sidebar_items.clear()
        self._input_buttons.clear()
        self._context_actions.clear()
        self._settings_cards.clear()
        self._file_openers.clear()
        self._settings_tabs.clear()
        self._titlebar_tabs.clear()
        self._titlebar_lists.clear()
        self._titlebar_widgets.clear()
        self._footer_stats.clear()
        self._footer_actions.clear()
        self._sync_directories.clear()
        self._sync_files.clear()
        self._remove_services()
        self._workbench_tabs.clear()
        self._workbench_card_tabs.clear()
        self._workbench_card_scopes.clear()
        self._card_tab_titles.clear()
        self._plugin_tabs.clear()
        self._plugin_tab_owners.clear()
        self._plugin_tab_scopes.clear()
        self._plugin_tabs_mounted.clear()
        self._workspace_pages.clear()
        for region in self._regions.values():
            region.get("entries", {}).clear()
        self._ui_modules.clear()
        self._loaded_plugins.clear()
        self._main_widget = None
        self._ui_command_names.clear()
        self._ui_commands.clear()
        self._ui_applied_names.clear()
        self._card_command_names.clear()
        self._workbench_tab_command_names.clear()
        self._card_widget_instances.clear()
        self._completion_scope.clear()
        self._discard_completions()
        self._context_provider = None
        self._window_main_widgets.clear()
        self._context_providers.clear()
        self._welcome_refresh_pending = False
        self._welcome_refresh_plugins = set()
        for controller in self._isolated_ui.values():
            controller.close()
        self._isolated_ui.clear()
        groups = getattr(self, "_native_views", {})
        for views in groups.values():
            views.close()
        groups.clear()
        self._ui_signatures.clear()
        self._signature_watch_started = False
        self._pending_card_restore.clear()
        self._tab_card_visibility.clear()
        self._active_tab_scope = None
        self._tab_sync_in_progress = False
        self._windows.clear()
        self._window_command_names.clear()
        # 重置单例本身（建议）——让下一次 get_instance() 重新创建，
        # 避免测试间残留 _instance 上的实例属性
        UIPluginRegistry._instance = None


# ═══════════════════════════════════════════════════════════════════════════
# UI 扩展点槽位声明表
# ═══════════════════════════════════════════════════════════════════════════
# ★★ 新增一个 UI 扩展点时，**只需要在这里加一条 declare_slot** ★★
#
#   declare_slot(
#       "<槽位名>",                       # 一般与 register_* 方法名对应
#       lambda r: r._容器.items(),        # 枚举 (key, entry)
#       scopes=(SCOPE_XXX, ...),          # 命中时该刷哪些界面位置
#   )
#
# 之后下面这些能力全部自动获得，无需任何额外改动：
#   - _has_any_registration()  卸载幂等判据
#   - get_plugin_ui_slots()    槽位占用面查询（诊断/日志）
#
# scopes 仅作标注用途（说明该槽位影响哪些界面位置），**不参与热重载门控**——
# 门控一律无状态，见 WorkbenchPanel.sync_plugin_pages(force_plugin=...)。
#
# 取值器写成 lambda 延迟求值（模块导入时 UIPluginRegistry 尚未实例化），
# 因此本表必须位于类定义之后调用、但可安全引用其私有属性名。


def _declare_builtin_slots() -> None:
    """声明全部内置 UI 扩展点槽位（模块导入时执行一次，幂等）"""

    # ── 消息区：已渲染消息的 custom / fence / tag 内容块 ──
    declare_slot(
        "content_renderer",
        lambda r: r._content_renderers.items(),
        scopes=(SCOPE_MESSAGES,),
    )
    declare_slot(
        "fence_renderer",
        lambda r: r._fence_renderers.items(),
        scopes=(SCOPE_MESSAGES,),
    )
    declare_slot(
        "tag_renderer",
        lambda r: r._tag_renderers.items(),
        scopes=(SCOPE_MESSAGES,),
    )
    declare_slot(
        "message_factory",
        lambda r: enumerate(r._message_factories),
        scopes=(SCOPE_MESSAGES,),
    )

    # ── 输入区胶囊上的插件按钮 ──
    declare_slot(
        "input_button",
        lambda r: r._input_buttons.items(),
        scopes=(SCOPE_INPUT_AREA, SCOPE_COMMAND),
    )

    # ── 欢迎卡片（QWebEngineView，重建代价最高，务必精准）──
    declare_slot(
        "welcome_tab",
        lambda r: r._welcome_tabs.items(),
        scopes=(SCOPE_WELCOME,),
    )
    declare_slot(
        "welcome_action",
        lambda r: r._welcome_actions.items(),
        scopes=(SCOPE_WELCOME,),
    )

    # ── 右侧工作台：注册页 + right 容器卡片（动态 tab）──
    declare_slot(
        "workbench_tab",
        lambda r: r._workbench_tabs.items(),
        scopes=(SCOPE_WORKBENCH, SCOPE_COMMAND),
    )
    declare_slot(
        "workbench_card",
        # right 容器的浮动卡片会被挂到工作台动态 tab 上，故归同一视图域
        lambda r: ((k, v) for k, v in r._floating_cards.items() if getattr(v, "container", "") == "right"),
        scopes=(SCOPE_WORKBENCH, SCOPE_COMMAND),
    )

    # ── 其余方位的浮动卡片（top/bottom/left/full）──
    declare_slot(
        "floating_card",
        lambda r: ((k, v) for k, v in r._floating_cards.items() if getattr(v, "container", "") != "right"),
        scopes=(SCOPE_SYSTEM_CARDS, SCOPE_COMMAND),
    )

    # ── 命令可触达的其它槽位 ──
    declare_slot(
        "workspace_page",
        lambda r: r._workspace_pages.items(),
        scopes=(SCOPE_COMMAND,),
    )
    declare_slot(
        "titlebar_tab",
        lambda r: r._titlebar_tabs.items(),
        scopes=(SCOPE_COMMAND, SCOPE_HOTKEY),
    )
    declare_slot(
        "titlebar_list",
        lambda r: r._titlebar_lists.items(),
        scopes=(SCOPE_COMMAND, SCOPE_HOTKEY),
    )
    declare_slot(
        "sidebar_item",
        lambda r: r._sidebar_items.items(),
        scopes=(SCOPE_COMMAND,),
    )

    # ── 其余扩展点：改动后不牵动上述视图，仅登记占位（未归类 → 回退全量）──
    # 这些槽位目前没有对应的「热重载后必须重建」视图；若将来出现，补上 scopes 即可。
    declare_slot("titlebar_widget", lambda r: r._titlebar_widgets.items())
    declare_slot("context_menu", lambda r: r._context_actions.items())
    # 本地文件打开接管：无独立界面（接管结果是其它视图），仅登记占位
    declare_slot("file_opener", lambda r: r._file_openers.items())
    declare_slot("settings_card", lambda r: r._settings_cards.items())
    declare_slot("settings_tab", lambda r: r._settings_tabs.items())
    declare_slot("mention_provider", lambda r: r._mention_providers.items())
    # 消息卡片页脚：左区信息项 / 右区 hover 按钮（改动后不牵动既有视图，仅登记）
    declare_slot("footer_stat", lambda r: r._footer_stats.items())
    declare_slot("footer_action", lambda r: r._footer_actions.items())
    # 插件独立弹窗：改动后旧实例已由 unload 销毁，仅登记占位（未归类 → 回退全量）
    declare_slot("plugin_window", lambda r: r._windows.items())
    # 消息身份 provider：命中时需重渲染消息区（身份行随插件变化）
    declare_slot(
        "identity_name_provider",
        lambda r: enumerate(r._identity_name_providers),
        scopes=(SCOPE_MESSAGES,),
    )
    declare_slot(
        "identity_avatar_provider",
        lambda r: enumerate(r._identity_avatar_providers),
        scopes=(SCOPE_MESSAGES,),
    )
    declare_slot("sync_directory", lambda r: r._sync_directories.items(), owner=lambda e: e[0])
    declare_slot("sync_file", lambda r: r._sync_files.items(), owner=lambda e: e[0])
    declare_slot("service", lambda r: r._services.items(), owner=lambda e: e[0])
    declare_slot(
        "ui_module",
        lambda r: ((f"{mid}:{i}", impl) for mid, impls in r._ui_modules.items() for i, impl in enumerate(impls)),
        owner=lambda e: e[0],
    )
    declare_slot(
        "region",
        lambda r: ((f"{rid}:{eid}", e) for rid, reg in r._regions.items() for eid, e in reg.get("entries", {}).items()),
    )


_declare_builtin_slots()
