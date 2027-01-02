# -*- coding: utf-8 -*-
"""ShortcutManagerCard 浮动卡片 — 管理系统命令的快捷键

基于 PluginManagerCard 骨架，注入快捷键管理逻辑。
"""

import re
from pathlib import Path
from typing import Callable, NamedTuple, Optional

from drifox_zero.sdk import (
    AppIcon,
    IconWidget,
    ScrollArea,
    StrongBodyLabel,
    TransparentToolButton,
    caps_for,
    isDarkTheme,
    use,
)
from loguru import logger
from PyQt5.QtCore import QEvent, QIODevice, QPoint, QRect, QRectF, QSize, QSaveFile, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QFont, QFontMetrics, QKeyEvent, QKeySequence, QPainter, QPen
from PyQt5.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

extensions_manager = use("service.extension_host:manager")

icons = caps_for("ui.icons", plugin="shortcut-manager", surface="ui") or AppIcon


# ── 路径常量 ──────────────────────────────────────────────

_USER_CUSTOM_CMD_REL = "plugins/user-custom/commands"


def _caps(cap_id):
    """取某能力（无 ctx 场景统一走 sdk 的 caps_for，host 由宿主解析）。

    原实现自建 host=None 池并自报 declared={cap_id, ...}：等于插件给
    自己发权限，manifest 声明永不生效。
    """
    from drifox_zero.sdk import caps_for

    return caps_for(cap_id)


def _safe_filename(cmd_name: str) -> str:
    """将命令名转换为安全文件名（: → __，解决 Windows 文件名非法字符问题）"""
    return cmd_name.replace(":", "__")


def _get_user_custom_cmd_dir() -> Path:
    from drifox_zero.sdk import get_app_data_dir

    return get_app_data_dir() / _USER_CUSTOM_CMD_REL


def _ensure_user_custom_plugin():
    """确保 user-custom 插件有有效的 plugin.json 清单并被 PluginManager 发现

    ShortcutManager 写入自定义快捷键文件到 user-custom/commands/，
    但如果 user-custom 插件没有 .drifox-plugin/plugin.json 清单，
    PluginManager._scan_plugins 不会发现该插件，导致自定义文件不被加载。

    本函数在首次保存时自动创建最小清单并触发插件发现，
    配合 watchfiles 热重载机制使自定义快捷键立即生效。
    """
    import json

    from drifox_zero.sdk import get_app_data_dir

    custom_dir = get_app_data_dir() / "plugins" / "user-custom"
    manifest_dir = custom_dir / ".drifox-plugin"
    manifest_path = manifest_dir / "plugin.json"

    if manifest_path.exists():
        return

    try:
        manifest_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "name": "user-custom",
            "description": "用户自定义配置（命令、MCP、Hooks 等）",
            "version": "1.0.0",
            "type": "user",
        }
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

        pm = extensions_manager()
        if pm.is_initialized() and not pm.has_plugin("user-custom"):
            pm._discover_user_plugins(get_app_data_dir())
            try:
                pm.enable_plugin("user-custom")
            except Exception:
                pass
            logger.info("[ShortcutManager] user-custom 插件清单已自动创建并注册")
    except Exception as e:
        logger.warning(f"[ShortcutManager] 创建 user-custom 插件清单失败: {e}")
        raise


def _find_original_cmd_file(cmd_name: str) -> Optional[Path]:
    """查找命令的原始 .md 文件（排除 user-custom 目录中的覆盖文件）

    Windows 兼容：同时尝试原始命令名和安全文件名（: → __）进行匹配。
    """

    pm = extensions_manager()
    if not pm.is_initialized():
        return None

    # get_command_files 已经按文件名去重，看不到被 user-custom 遮住的默认命令。
    # 从优先级最高的目录倒查，避免把用户自己写的命令当成可删除的副本。
    for owner, folder in reversed(pm.get_plugin_dirs_named("commands")):
        if owner == "user-custom":
            continue
        for name in dict.fromkeys((_safe_filename(cmd_name), cmd_name)):
            candidate = folder / f"{name}.md"
            if candidate.is_file():
                return candidate
    return None


def _is_ui_plugin_command(cmd_name: str) -> bool:
    """判断是否 UI 插件命令（快捷键走 shortcuts.json 持久化，不走 md 兜底）

    UI 命令名常带冒号（如 quick-screenshot:quick-screenshot），写 md 兜底时
    文件名安全化（: → __）会导致重启后注册出孤儿命令，快捷键落不到 UI 命令上。
    """
    return cmd_name in _caps("command.read")()["ui_names"]()


def _cleanup_legacy_shortcut_md(cmd_name: str) -> None:
    """清理旧版为 UI 命令写的兜底 md（历史遗留，防孤儿命令）"""
    cmd_dir = _get_user_custom_cmd_dir()
    if not cmd_dir.exists():
        return
    safe_name = _safe_filename(cmd_name)
    for name in {safe_name, cmd_name}:
        cmd_file = cmd_dir / f"{name}.md"
        if cmd_file.exists():
            try:
                # UI 命令可能与用户写的命令同名，只清理由旧版生成的最小模板。
                text = cmd_file.read_text(encoding="utf-8")
                if not re.fullmatch(r"---\ndescription: [^\n]*\ntype: function\n(?:shortcut: [^\n]*\n)?---\s*", text):
                    continue
                cmd_file.unlink()
                logger.info(f"[ShortcutManager] 已清理旧兜底文件: {cmd_file.name}")
            except (OSError, UnicodeError) as e:
                logger.warning(f"[ShortcutManager] 清理旧兜底文件失败: {cmd_file.name}: {e}")


def _make_minimal_cmd_file(name: str, description: str, shortcut: str) -> str:
    """生成最小化命令文件（仅用作兜底，当找不到原始文件时）"""
    lines = ["---"]
    lines.append(f"description: {description}")
    lines.append("type: function")
    if shortcut:
        lines.append(f"shortcut: {shortcut}")
    lines.append("---")
    lines.append("")
    return "\n".join(lines)


def _shortcut_field(content: str) -> tuple[list[str], int, str]:
    """保留原始行尾、正文和其他字段。仅检查最外层命令头。"""
    lines = content.splitlines(keepends=True)
    if lines and lines[0].strip() == "---":
        for end, line in enumerate(lines[1:], 1):
            if line.strip() == "---":
                for i in range(1, end):
                    if re.match(r"^shortcut\s*:", lines[i]):
                        return lines, i, lines[i].split(":", 1)[1].strip()
                return lines, end, ""
    return lines, -1, ""


def _upsert_frontmatter_shortcut(content: str, shortcut: str) -> str:
    lines, index, _ = _shortcut_field(content)
    if index < 0:
        return content
    if lines[index].strip() != "---":
        del lines[index]
    if shortcut:
        eol = "\r\n" if lines[0].endswith("\r\n") else "\n"
        lines.insert(index, f"shortcut: {shortcut}{eol}")
    return "".join(lines)


def _restore_command_shortcut(cmd_name: str, path: Path) -> None:
    """仅移除纯快捷键副本。自建命令和有其他编辑的覆盖文件保留原文。"""
    content = path.read_text(encoding="utf-8", newline="")
    original = _find_original_cmd_file(cmd_name)
    shortcut = ""
    if original is not None:
        default = original.read_text(encoding="utf-8")
        local = _upsert_frontmatter_shortcut(content, "").replace("\r\n", "\n")
        if local == _upsert_frontmatter_shortcut(default, ""):
            path.unlink()
            return
        _, _, shortcut = _shortcut_field(default)
    restored = _upsert_frontmatter_shortcut(content, shortcut)
    if restored != content:
        _write_command(path, restored.encode("utf-8"))


def _write_command(path: Path, data: bytes):
    output = QSaveFile(str(path))
    output.setDirectWriteFallback(False)
    if not output.open(QIODevice.WriteOnly):
        raise OSError(output.errorString())
    if output.write(data) != len(data):
        output.cancelWriting()
        raise OSError(output.errorString())
    if not output.commit():
        raise OSError(output.errorString())


def _save_bindings(bindings: list[tuple[str, str, str]]) -> bool:
    """先准备所有命令，最后一次提交 UI 快捷键。失败时只撤回本次写入的内容。"""
    written = []
    try:
        folder = _get_user_custom_cmd_dir()
        folder.mkdir(parents=True, exist_ok=True)
        _ensure_user_custom_plugin()
        files, ui = {}, {}
        for name, description, shortcut in bindings:
            if _is_ui_plugin_command(name):
                ui[name] = shortcut
                continue
            path = folder / f"{_safe_filename(name)}.md"
            if path in files:
                raise ValueError(f"命令覆盖文件重名: {path.name}")
            before = path.read_bytes() if path.exists() else None
            source = path if before is not None else _find_original_cmd_file(name)
            if source:
                content = (before if before is not None else source.read_bytes()).decode("utf-8")
                if _shortcut_field(content)[1] < 0:
                    raise ValueError(f"命令头不完整: {source.name}")
                content = _upsert_frontmatter_shortcut(content, shortcut)
            else:
                content = _make_minimal_cmd_file(name, description, shortcut)
            files[path] = before, content.encode("utf-8")

        for path, (before, data) in files.items():
            if (path.read_bytes() if path.exists() else None) != before:
                raise OSError(f"{path.name} 已被修改")
            _write_command(path, data)
            written.append((path, before, data))
        if ui:
            api = _caps("command.reload")()
            if len(ui) == 1 and next(iter(ui.values())):
                ok = api["save_shortcut"](*next(iter(ui.items())))
            else:
                ok = api["save_shortcuts"](ui)
            if ok is False:
                raise OSError("无法保存 UI 快捷键")
    except Exception as exc:
        logger.error(f"[ShortcutManager] 快捷键保存失败: {exc}")
        for path, before, data in reversed(written):
            try:
                if path.read_bytes() != data:
                    logger.warning(f"[ShortcutManager] 已保留其他编辑: {path.name}")
                elif before is None:
                    path.unlink()
                else:
                    _write_command(path, before)
            except OSError as error:
                logger.error(f"[ShortcutManager] 无法恢复 {path.name}: {error}")
        return False
    for name in ui:
        _cleanup_legacy_shortcut_md(name)
    return True


# ── 冲突 / 作用域判定 ──


def _portable_keys(shortcut: str) -> str:
    """与宿主 QShortcut 使用同一解析器，兼容旧配置里保存的本机符号。"""
    return QKeySequence(shortcut).toString(QKeySequence.PortableText) or shortcut


def _display_keys(shortcut: str) -> str:
    return (QKeySequence(shortcut).toString(QKeySequence.NativeText) or shortcut).replace("+", " + ")


def _search_text(text: str) -> str:
    # 侧栏用「对话」，命令说明里也有「聊天」和「会话」。
    return "".join(text.casefold().split()).replace("对话", "会话").replace("聊天", "会话")


def _key_chord(text: str) -> str:
    """按整组键匹配，避免搜索 ⌘N 同时命中 ⇧⌘N。保留单个修饰键的文本搜索。"""
    text = text.translate(str.maketrans({"⇧": "shift+", "⌘": "cmd+", "⌥": "alt+", "⌃": "ctrl+"}))
    parts = text.casefold().split("+")
    if len(parts) < 2 or not parts[-1]:
        return ""
    aliases = {"command": "cmd", "option": "alt", "control": "ctrl"}
    mods = sorted(aliases.get(key, key) for key in parts[:-1])
    if not all(key in {"cmd", "ctrl", "alt", "shift", "meta"} for key in mods):
        return ""
    return "+".join([*mods, parts[-1]])


def _search_index(cmd: dict) -> str:
    shortcut = cmd.get("shortcut") or ""
    native = _display_keys(shortcut)
    aliases = native.replace("⇧", "Shift+").replace("⌘", "Cmd+").replace("⌥", "Option+").replace("⌃", "Ctrl+")
    return _search_text(f"/{cmd['name']} {cmd.get('description', '')} {_portable_keys(shortcut)} {native} {aliases}")


def _find_conflicts(shortcut: str, all_commands: list, exclude_cmd: str = "") -> list:
    """查找已分配相同快捷键的命令列表

    Args:
        shortcut: 要检测的快捷键
        all_commands: 所有命令列表（dict，含 name / shortcut 字段）
        exclude_cmd: 排除的命令名（当前正在编辑的命令，不与自己冲突）

    Returns:
        冲突的命令 dict 列表
    """
    conflicts = []
    key = _portable_keys(shortcut).casefold()
    for cmd in all_commands:
        if cmd["name"] == exclude_cmd:
            continue
        if cmd.get("shortcut", "") and _portable_keys(cmd["shortcut"]).casefold() == key:
            conflicts.append(cmd)
    return conflicts


def _collect_conflict_names(all_commands: list) -> set:
    """返回被多条命令共用的快捷键 → 涉及的全部命令名（用于列表标红）

    Qt 的 QShortcutMap 对同窗口同键序列判 ambiguous，只发
    activatedAmbiguously，命令一律不触发。列表里必须让用户看见，
    否则现象只有「按了没反应」。
    """
    by_key: dict = {}
    for cmd in all_commands:
        key = _portable_keys(cmd.get("shortcut") or "").casefold()
        if key:
            by_key.setdefault(key, []).append(cmd["name"])
    names: set = set()
    for key, owners in by_key.items():
        if len(owners) > 1:
            names.update(owners)
    return names


# 全局热键命令（进程外也生效，走 Win32 RegisterHotKey）。
# 与 plugins/qt_frontend/tray_manager.py 的 TrayManager._setup_global_hotkey（唯一读取 toggle-window）
# 保持一致；将来若支持更多全局热键命令，两边同步扩这张表。
_GLOBAL_SCOPE_COMMANDS = frozenset({"toggle-window"})


def _is_single_key(shortcut: str) -> bool:
    """是否无修饰键的单键快捷键（如 "Q"）"""
    return bool(shortcut) and "+" not in shortcut.strip()


# ── 数据加载 ──────────────────────────────────────────────


def _load_all_items() -> list:
    """获取系统内建命令 + UI 插件命令列表"""
    reader = _caps("command.read")
    return reader()["bindings"]() if reader is not None else []


# ── 命令分类 ──────────────────────────────────────────────

_CATEGORY_ORDER = ("会话", "界面", "浏览器", "编程", "智能体", "工具", "其他")

# 已知系统命令直接归类，避免描述调整后落进错误分区。
_EXACT_CATEGORY = {
    "new": "会话",
    "clear": "会话",
    "history": "会话",
    "share": "会话",
    "team": "会话",
    "wordcloud": "会话",
    "settings": "界面",
    "toggle-sidebar": "界面",
    "toggle-workbench": "界面",
    "toggle-window": "界面",
    "tool_control": "界面",
    "model_selector": "界面",
    "project_selector": "界面",
    "browser": "浏览器",
    "browser-new": "浏览器",
    "browser-devtools": "浏览器",
    "browser-passwords": "浏览器",
    "browser-incognito": "浏览器",
    "branch": "编程",
    "release": "编程",
    "subagents": "智能体",
    "todos": "工具",
    "selftest": "工具",
}


def _command_category(cmd: dict) -> str:
    """按命令名/说明归类；未知插件命令走关键词兜底，最终落「其他」。"""
    name = str(cmd.get("name") or "")
    description = str(cmd.get("description") or "")
    if name in _EXACT_CATEGORY:
        return _EXACT_CATEGORY[name]
    text = f"{name} {description}".casefold()
    if name.startswith(("browser", "web")) or any(k in text for k in ("浏览器", "网页", "网址", "隐身", "devtools")):
        return "浏览器"
    if any(k in text for k in ("子代理", "智能体", "subagent", "agent")):
        return "智能体"
    if any(k in text for k in ("分支", "发布", "版本", "代码", "编程", "git", "tag", "commit", "终端")): 
        return "编程"
    if any(k in text for k in ("截图", "截屏", "截取", "screenshot", "待办", "todo", "自测", "selftest", "工具", "tool")):
        return "工具"
    if any(k in text for k in ("会话", "对话", "聊天", "消息", "历史", "分享", "词云", "团队")):
        return "会话"
    if any(k in text for k in ("设置", "侧栏", "侧边栏", "工作台", "面板", "窗口", "显示", "隐藏", "模型", "项目")):
        return "界面"
    return "其他"


# ── 主题色 ──────────────────────────────────────────────


def _text_color(secondary: bool = False) -> str:
    if isDarkTheme():
        return "rgba(255,255,255,0.55)" if secondary else "rgba(255,255,255,0.9)"
    return "rgba(0,0,0,0.45)" if secondary else "rgba(0,0,0,0.85)"


def _ctx_text_color(ctx: dict, secondary: bool = False) -> str:
    colors = ctx.get("colors", {})
    key = "text_secondary" if secondary else "text_primary"
    val = colors.get(key, "")
    return val if val else _text_color(secondary)


def _ctx_border_color(ctx: dict) -> str:
    return ctx.get("colors", {}).get("border", "rgba(128,128,128,0.15)")


def _global_font_family() -> str:
    try:
        from drifox_zero.sdk import global_font_family

        family = global_font_family() or ""
        if family:
            return family
    except Exception:
        pass
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    return QFont(app.font()).family() if app is not None else QFont().family()


def _system_theme_colors() -> tuple[str, str, str, str]:
    """嵌入设置页无 context_provider 时直接从主题快照取色，列表面板与按钮 hover 同源。"""
    try:
        from drifox_zero.sdk import Colors, theme_manager

        Colors.refresh()
        colors = theme_manager.get_current_colors()
        border = colors.get("border") or (
            "rgba(255,255,255,0.14)" if isDarkTheme() else "rgba(0,0,0,0.12)"
        )
        return (
            colors.get("text_primary") or _text_color(False),
            colors.get("text_secondary") or _text_color(True),
            border,
            colors.get("accent") or getattr(Colors, "TEXT_ACCENT", "") or "",
        )
    except Exception:
        border = "rgba(255,255,255,0.14)" if isDarkTheme() else "rgba(0,0,0,0.12)"
        return _text_color(False), _text_color(True), border, ""


def _ctx_font(ctx: dict) -> tuple:
    ff = ctx.get("font_family") or _global_font_family()
    fs = ctx.get("font_size") or 14
    return ff, fs


def _to_qcolor(value: str, fallback: QColor) -> QColor:
    """把主题里的 #hex / rgba() 文本解析成 QColor，键帽自绘需要真实颜色。"""
    text = (value or "").strip()
    match = re.fullmatch(r"rgba?\(([^)]+)\)", text)
    if match:
        try:
            parts = [part.strip() for part in match.group(1).split(",")]
            red, green, blue = (int(round(float(part))) for part in parts[:3])
            alpha = int(round(float(parts[3]) * 255)) if len(parts) > 3 else 255
            return QColor(max(0, min(255, red)), max(0, min(255, green)), max(0, min(255, blue)), max(0, min(255, alpha)))
        except (ValueError, TypeError):
            return fallback
    color = QColor(text)
    return color if color.isValid() else fallback


def _shortcut_palette(tc: str, tcs: str, border_c: str, accent: str, dark: bool) -> dict:
    text = _to_qcolor(tc, QColor(255, 255, 255, 230) if dark else QColor(0, 0, 0, 216))
    secondary = _to_qcolor(tcs, QColor(255, 255, 255, 140) if dark else QColor(0, 0, 0, 115))
    border = _to_qcolor(border_c, QColor(255, 255, 255, 38) if dark else QColor(0, 0, 0, 30))
    return {
        "text": text,
        "secondary": secondary,
        "border": border,
        "accent": _to_qcolor(accent, text),
        "chip_bg": QColor(255, 255, 255, 22) if dark else QColor(128, 128, 128, 20),
        "chip_border": QColor(255, 255, 255, 46) if dark else QColor(0, 0, 0, 34),
        "conflict_fg": QColor("#ff9393") if dark else QColor("#b63030"),
        "conflict_bg": QColor(224, 82, 82, 28 if dark else 20),
        "conflict_border": QColor(224, 82, 82, 120),
    }


# ── 按键捕获弹窗 ─────────────────────────────────────


class _KeyCapturePopup(QWidget):
    """弹出按键捕获窗口"""

    key_captured = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None, font_size: int = 14, command: str = ""):
        super().__init__(parent)
        self._finished = False
        self._command = command
        self._setup_ui()
        self.update_font_size(font_size)

    def _setup_ui(self):
        flags = Qt.WindowFlags(Qt.WindowType.Popup)
        flags |= Qt.WindowType.FramelessWindowHint
        flags |= Qt.WindowType.WindowStaysOnTopHint
        flags |= Qt.WindowType.NoDropShadowWindowHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        frame = QFrame(self)
        frame.setObjectName("captureFrame")
        frame.setStyleSheet("""
            #captureFrame {
                background: rgba(26, 27, 36, 0.97);
                border: 1px solid rgba(120, 148, 255, 0.75);
                border-radius: 14px;
            }
        """)
        fl = QVBoxLayout(frame)
        fl.setContentsMargins(16, 12, 16, 12)
        fl.setSpacing(5)

        # 覆盖层始终深色背景，白色文字；与深浅主题无关
        self._hint = QLabel(frame)
        self._hint.setObjectName("captureHint")
        self._hint.setTextFormat(Qt.TextFormat.PlainText)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        fl.addWidget(self._hint)

        self._esc = QLabel("按下组合键，Esc 取消", frame)
        self._esc.setObjectName("captureEsc")
        self._esc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        fl.addWidget(self._esc)
        layout.addWidget(frame)

    def update_font_size(self, font_size: int):
        self._hint.setStyleSheet(
            f"color: white; font-size: {font_size + 1}px; font-weight: 600; background: transparent;"
        )
        esc_fs = max(11, font_size - 2)
        self._esc.setStyleSheet(f"color: #b8bccb; font-size: {esc_fs}px; background: transparent;")
        self.ensurePolished()
        title = f"设置 /{self._command} 的快捷键" if self._command else "设置快捷键"
        title_width = self._hint.fontMetrics().horizontalAdvance(title) + 40
        width = max(240, self._esc.sizeHint().width() + 40, min(360, title_width))
        if parent := self.parentWidget():
            width = min(width, max(160, parent.width() - 16))
        self._hint.setText(self._hint.fontMetrics().elidedText(title, Qt.TextElideMode.ElideMiddle, width - 36))
        self._hint.setAccessibleName(title)
        self.setFixedSize(width, max(68, self.sizeHint().height()))

    def showEvent(self, a0):
        event = a0
        super().showEvent(event)
        self._finished = False
        self.grabKeyboard()

    def hideEvent(self, a0):
        event = a0
        self.releaseKeyboard()
        super().hideEvent(event)
        if not self._finished:
            self._finished = True
            self.key_captured.emit("")

    def keyPressEvent(self, a0):
        event = a0
        if event is None:
            return
        key = event.key()
        mods = event.modifiers()
        if key in (Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt, Qt.Key.Key_Meta):
            return
        if event.isAutoRepeat():
            return
        self._finished = True
        shortcut = "" if key == Qt.Key.Key_Escape else QKeySequence(int(mods) | key).toString(QKeySequence.PortableText)
        # 先释放键盘，再由冲突确认框接管回车和 Esc。
        self.hide()
        self.key_captured.emit(shortcut)
        self.close()


# ── 命令行控件 ─────────────────────────────────────────


def _shortcut_tokens(display: str) -> list[str]:
    """把显示文本拆成键帽：macOS 原生写法（⇧⌘N）也要逐个修饰键分开。"""
    modifiers = "⇧⌘⌥⌃"
    tokens: list[str] = []
    for part in (display.split(" + ") if " + " in display else [display]):
        part = part.strip()
        if not part:
            continue
        index = 0
        while index < len(part) - 1 and part[index] in modifiers:
            tokens.append(part[index])
            index += 1
        rest = part[index:]
        if rest:
            tokens.append(rest)
    return tokens


class _ShortcutLabel(QLabel):
    """快捷键徽标：普通组合键拆成独立键帽自绘。

    text() 保持纯文本（搜索与无障碍读屏依赖它），只有绘制层负责键帽造型。
    """

    _GAP = 4
    _PAD = 6
    _MIN_KEY_WIDTH = 22

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("cmdRowShortcut")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._kind = "empty"
        self._tokens: list[str] = []
        self._colors: Optional[dict] = None

    def set_shortcut(self, text: str, kind: str):
        super().setText(text)
        self._kind = kind
        if kind == "normal":
            self._tokens = _shortcut_tokens(text)
        else:
            self._tokens = []
        self.updateGeometry()
        self.update()

    def apply_theme(self, colors: Optional[dict]):
        if not colors:
            return
        self._colors = colors
        self.update()

    def _shape_metrics(self) -> tuple[int, int, list[int]]:
        fm = self.fontMetrics()
        height = fm.height() + 8
        if self._kind == "normal" and self._tokens:
            widths = [max(self._MIN_KEY_WIDTH, fm.horizontalAdvance(token) + self._PAD * 2) for token in self._tokens]
            width = sum(widths) + self._GAP * (len(widths) - 1)
            return width, height, widths
        width = max(self._MIN_KEY_WIDTH, fm.horizontalAdvance(self.text()) + (20 if self._kind == "conflict" else 8))
        return width, height, []

    def sizeHint(self):
        width, height, _ = self._shape_metrics()
        return QSize(width + 2, height)

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, a0):
        event = a0
        colors = self._colors or {}
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        fm = self.fontMetrics()
        rect = self.rect()
        text_color = colors.get("text", self.palette().windowText().color())
        secondary = colors.get("secondary", text_color)
        border = colors.get("border", QColor(128, 128, 128, 60))

        if self._kind == "empty":
            painter.setPen(secondary)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())
            painter.end()
            return

        _width, height, widths = self._shape_metrics()
        top = rect.center().y() - height / 2.0
        if self._kind == "conflict":
            width = max(widths) if widths else self._shape_metrics()[0]
            box = QRectF(rect.right() - width - 0.5, top + 0.5, width, height - 1)
            painter.setPen(QPen(colors.get("conflict_border", border), 1))
            painter.setBrush(QBrush(colors.get("conflict_bg", QColor(224, 82, 82, 20))))
            painter.drawRoundedRect(box, 6, 6)
            painter.setPen(colors.get("conflict_fg", text_color))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, self.text())
            painter.end()
            return

        tokens = self._tokens or [self.text()]
        total = sum(widths) + self._GAP * (len(widths) - 1) if widths else self.sizeHint().width()
        x = rect.right() - total + 1.5
        for index, token in enumerate(tokens):
            chip_width = widths[index] if index < len(widths) else max(self._MIN_KEY_WIDTH, fm.horizontalAdvance(token) + self._PAD * 2)
            box = QRectF(x + 0.5, top + 0.5, chip_width - 1, height - 1)
            painter.setPen(QPen(colors.get("chip_border", border), 1))
            painter.setBrush(QBrush(colors.get("chip_bg", QColor(128, 128, 128, 24))))
            painter.drawRoundedRect(box, 5, 5)
            painter.setPen(text_color)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, token)
            x += chip_width + self._GAP
        painter.end()


class _RowData(NamedTuple):
    name: str
    shortcut: str
    description: str
    customized: bool
    conflict: bool
    category: str


class _CommandRow(QFrame):
    """单个命令的展示行"""

    edit_clicked = pyqtSignal(str)
    restore_clicked = pyqtSignal(str)

    def __init__(self, data: _RowData, parent):
        super().__init__(parent)
        self.data = data
        self._cmd_name = data.name
        self._shortcut = data.shortcut
        self.category = data.category
        self.setObjectName("cmdRow")
        self.setProperty("conflict", "true" if data.conflict else "false")
        self.ready = False

    def _scope_badge(self) -> tuple:
        """返回 (徽标文字, tooltip)

        只标注**例外**：全局热键能在应用外触发，属于稀缺能力，值得标出来；
        「应用内」是所有普通命令的默认行为，逐行标注等于噪声（一屏十几条
        「应用内」反而看不出哪条特殊）。默认项的说明走 tooltip。
        """
        if not self._shortcut:
            return "", ""
        if self._cmd_name in _GLOBAL_SCOPE_COMMANDS:
            return "全局", "全局热键：DriFox 在后台或失焦时也能触发（系统级注册）"
        return "", "应用内快捷键：仅当 DriFox 窗口有焦点时生效"

    def _setup_ui(self):
        self.ready = True
        self.setMinimumHeight(0)

        # 垂直主布局：上行=中文标题+快捷键+按钮，下行=命令名小字
        vly = QVBoxLayout(self)
        vly.setContentsMargins(14, 8, 8, 8)
        vly.setSpacing(1)

        # ── 上行 ──
        hly = QHBoxLayout()
        hly.setContentsMargins(0, 0, 0, 0)
        hly.setSpacing(8)

        self._secondary_labels = []
        # 主标题优先用中文说明；没有说明的命令才把 /命令名 提上来
        title_text = self.data.description or f"/{self._cmd_name}"
        name_lb = QLabel(title_text, self)
        self._name_lb = name_lb
        name_lb.setObjectName("cmdRowName")
        name_lb.setTextFormat(Qt.TextFormat.PlainText)
        name_lb.setMinimumWidth(140)
        name_lb.setWordWrap(bool(self.data.description))
        name_lb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        if self.data.customized:
            name_lb.setToolTip("自定义命令或快捷键")
        hly.addWidget(name_lb)

        # 作用域徽标：全局热键在应用外也生效，应用内快捷键只在 DriFox 有焦点时生效。
        # 不标注会让用户误以为所有键都能全局呼出。
        scope_text, scope_tooltip = self._scope_badge()
        if scope_text:
            scope_lb = QLabel(scope_text, self)
            self._secondary_labels.append(scope_lb)
            scope_lb.setObjectName("cmdRowScope")
            scope_lb.setToolTip(scope_tooltip)
            hly.addWidget(scope_lb)

        # 用样式选择器区分冲突和未配置状态，主题变更不需要逐个读写标签。
        shortcut_lb = _ShortcutLabel(self)
        if self.data.conflict:
            shortcut_lb.set_shortcut(f"冲突 · {_display_keys(self._shortcut)}", "conflict")
            shortcut_lb.setToolTip("快捷键冲突：多条命令共用同一按键，全部不会触发")
        elif self._shortcut:
            shortcut_lb.set_shortcut(_display_keys(self._shortcut), "normal")
            shortcut_lb.setToolTip(scope_tooltip)
        else:
            shortcut_lb.set_shortcut("—", "empty")
        hly.addWidget(shortcut_lb)
        self._shortcut_lb = shortcut_lb

        # 编辑按钮
        self.edit_btn = TransparentToolButton(icons.EDIT, self)
        self.edit_btn.setToolTip("设置自定义快捷键")
        self.edit_btn.setAccessibleName(f"设置 /{self._cmd_name} 的快捷键")
        self.edit_btn.setFixedSize(28, 28)
        self.edit_btn.clicked.connect(lambda: self.edit_clicked.emit(self._cmd_name))
        hly.addWidget(self.edit_btn)

        # 恢复按钮
        if self.data.customized:
            self.restore_btn = TransparentToolButton(icons.RETURN, self)
            self.restore_btn.setToolTip("恢复默认快捷键")
            self.restore_btn.setAccessibleName(f"恢复 /{self._cmd_name} 的默认快捷键")
            self.restore_btn.setFixedSize(28, 28)
            self.restore_btn.clicked.connect(lambda: self.restore_clicked.emit(self._cmd_name))
            hly.addWidget(self.restore_btn)

        vly.addLayout(hly)

        # ── 下行：/命令名 小字 ──
        if self.data.description:
            cmd_text = f"✦ /{self._cmd_name}" if self.data.customized else f"/{self._cmd_name}"
            cmd_lb = QLabel(cmd_text, self)
            cmd_lb.setObjectName("cmdRowCommand")
            cmd_lb.setTextFormat(Qt.TextFormat.PlainText)
            if self.data.customized:
                cmd_lb.setToolTip("自定义命令或快捷键")
            vly.addWidget(cmd_lb)
            self._secondary_labels.append(cmd_lb)

    def apply_colors(self, tc: str, secondary_c: str):
        from PyQt5.QtGui import QPalette

        secondary_set = set(self._secondary_labels)
        for label in (self._name_lb, *self._secondary_labels):
            target = _to_qcolor(secondary_c if label in secondary_set else tc, QColor(0, 0, 0, 217))
            lpal = label.palette()
            lpal.setColor(QPalette.ColorRole.WindowText, target)
            label.setPalette(lpal)
            if label.objectName() == "cmdRowScope":
                label.setStyleSheet("background: rgba(128,128,128,0.10); border-radius: 5px; padding: 1px 7px;")
            else:
                label.setStyleSheet("background: transparent;")

    def apply_fonts(self, name: QFont, shortcut: QFont, secondary: QFont):
        self._name_lb.setFont(name)
        self._shortcut_lb.setFont(shortcut)
        self._shortcut_lb.updateGeometry()
        for label in self._secondary_labels:
            label.setFont(secondary)

    def apply_theme(self, palette: Optional[dict]):
        self._shortcut_lb.apply_theme(palette)
        tc = self.property("_tc") or _text_color(False)
        tcs = self.property("_tcs") or _text_color(True)
        self.apply_colors(tc, tcs)


class _CategoryBar(QWidget):
    """分类胶囊条：宽度不够时按行自动换行，右侧保留命令计数。"""

    _MARGIN_LEFT = 12
    _MARGIN_RIGHT = 12
    _MARGIN_BOTTOM = 8
    _GAP_H = 6
    _GAP_V = 6
    # 含 1px 边框：CSS min/max-height 27 是内容高度，总高 29 才能保持半圆胶囊
    _ROW_HEIGHT = 29

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("shortcutCategoryBar")
        self._buttons: list[QPushButton] = []
        self._count_lb: Optional[QLabel] = None
        self._layout_height = 0

    def set_count_label(self, label: QLabel):
        self._count_lb = label
        label.setParent(self)
        self._relayout()

    def add_button(self, button: QPushButton):
        button.setParent(self)
        self._buttons.append(button)
        self._relayout()

    def remove_button(self, button: QPushButton):
        if button in self._buttons:
            self._buttons.remove(button)
        self._relayout()

    def refresh_layout(self):
        self._relayout()

    def resizeEvent(self, a0):
        super().resizeEvent(a0)
        self._relayout()

    def _relayout(self):
        if not self._buttons:
            if self._layout_height != 0:
                self._layout_height = 0
                self.setFixedHeight(0)
            self.updateGeometry()
            return
        width = self.width()
        if width <= 0:
            parent = self.parentWidget()
            width = parent.width() if parent is not None and parent.width() > 0 else 420
        count_width = 0
        if self._count_lb is not None:
            self._count_lb.ensurePolished()
            if self._count_lb.text():
                count_width = self._count_lb.fontMetrics().horizontalAdvance(self._count_lb.text()) + 4
            self._count_lb.setGeometry(0, 0, count_width, self._ROW_HEIGHT)
        reserved = count_width + 10 if count_width else 0
        available = max(88, width - self._MARGIN_LEFT - self._MARGIN_RIGHT - reserved)
        x = self._MARGIN_LEFT
        y = 0
        for button in self._buttons:
            button.ensurePolished()
            # 不取 sizeHint().width()：QSS 的 min/max-height 和 padding 会让 Qt5 样式表引擎
            # 把按钮 sizeHint 宽撑成上百像素，导致胶囊变成长条且圆角边框/选中填充画错。
            text_width = button.fontMetrics().horizontalAdvance(button.text())
            button_width = max(44, text_width + 30)
            if x > self._MARGIN_LEFT and x + button_width > self._MARGIN_LEFT + available:
                x = self._MARGIN_LEFT
                y += self._ROW_HEIGHT + self._GAP_V
            button.setFixedSize(button_width, self._ROW_HEIGHT)
            button.move(x, y)
            button.show()
            x += button_width + self._GAP_H
        if self._count_lb is not None:
            self._count_lb.adjustSize()
            label_h = self._count_lb.sizeHint().height()
            self._count_lb.move(
                max(self._MARGIN_LEFT, width - self._MARGIN_RIGHT - count_width),
                max(0, (self._ROW_HEIGHT - label_h) // 2),
            )
        total_height = y + self._ROW_HEIGHT + self._MARGIN_BOTTOM
        if self._layout_height != total_height:
            self._layout_height = total_height
            self.setFixedHeight(total_height)
        self.updateGeometry()

    def sizeHint(self):
        return QSize(super().sizeHint().width(), self._layout_height)


# ── 主卡片 ──────────────────────────────────────────────


class ShortcutManagerCard(QWidget):
    """快捷键管理器浮动卡片"""

    closed = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None, embedded: bool = False):
        super().__init__(parent)
        self._embedded = embedded
        self._context_provider: Optional[Callable[[], dict]] = None
        self._all_commands: list = []
        self._rows: list[_CommandRow] = []
        self._pending_rows: list[_CommandRow] = []
        self._fill_timer = QTimer(self)
        self._fill_timer.setSingleShot(True)
        # 每批结束把控制权交回事件循环，允许搜索、关窗或滚动抢先处理。
        self._fill_timer.setInterval(1)
        self._fill_timer.timeout.connect(self._fill_batch)
        self._scroll_host = None
        self._capture_popup: Optional[_KeyCapturePopup] = None
        self._pending_cmd: str = ""
        self._header_icon: Optional[IconWidget] = None
        self._scroll = None
        # 当前分类筛选与视觉分组（_rows 保持原始顺序供定位/测试，_layout_rows 为界面顺序）
        self._active_category: str = "全部"
        self._layout_rows: list[_CommandRow] = []
        self._category_order: list[str] = []
        self._section_headers: dict[str, QLabel] = {}
        # UI 插件命令账本版本号（变化即重载列表，见 showEvent）
        self._ui_cmds_version: int = -1
        self._setup_ui()
        self._apply_latest_theme()

    # ── 拉模型上下文注入 ──

    def set_context_provider(self, provider: Callable[[], dict]):
        self._context_provider = provider

    def refresh_style(self):
        self._apply_content_surface()
        self._apply_latest_theme()
        self._apply_plugin_icon()

    def _apply_content_surface(self):
        """给列表内容层设置底色。

        独立浮动卡刷浮动卡等价实底以启用 Qt 滚动 blit；嵌入系统设置页时直接透明叠加在
        宿主外层已刷实底的滚动面板上，既保留外层滚动 blit，又保证与搜索/分类栏底色完全
        一致（原先用 230 alpha 公式另算一版实底，会出现上下两块灰白不一致）。
        """
        if self._scroll is None:
            return
        content = self._content
        if self._embedded:
            # 必须清掉非嵌入路径或主题重放写入的 autoFillBackground 与 palette 实底
            content.setAutoFillBackground(False)
            self._scroll.viewport().setAutoFillBackground(False)
            return
        from drifox_zero.sdk import Colors, make_card_content_opaque

        Colors.refresh()
        make_card_content_opaque(content, 246)

    def show_card(self):
        self.refresh_style()
        self._refresh()
        self.setVisible(True)

    def _apply_plugin_icon(self):
        if self._context_provider is None or self._header_icon is None:
            return
        try:
            from PyQt5.QtGui import QIcon

            ctx = self._context_provider()
            icon_info = ctx.get("plugin_icon", {})
            theme = "dark" if isDarkTheme() else "light"
            icon_path = icon_info.get(theme, "")
            if icon_path:
                self._header_icon.setIcon(QIcon(icon_path))
        except Exception:
            pass

    def _apply_latest_theme(self):
        ctx: dict = {}
        if self._context_provider is not None:
            try:
                ctx = self._context_provider() or {}
            except Exception:
                return
        font_family, font_size = _ctx_font(ctx)
        if self._context_provider is None:
            # 设置页内嵌时无宿主上下文：字族对齐系统全局字体（否则 QFont("") 在 Windows Qt5 解析成宋体），
            # 字号走 SDK 统一标尺（scale_font_size / font_size_css），不再二次乘主字号派生放大。
            try:
                from drifox_zero.sdk import get_ui_font_size, global_font_family, scale_font_size

                font_family = global_font_family() or font_family
                font_size = scale_font_size(get_ui_font_size())
            except Exception:
                pass
        tc, tcs, border_c, theme_accent = _system_theme_colors()
        tc = _ctx_text_color(ctx) if ctx.get("colors", {}).get("text_primary") else tc
        tcs = _ctx_text_color(ctx, secondary=True) if ctx.get("colors", {}).get("text_secondary") else tcs
        border_c = _ctx_border_color(ctx) if ctx.get("colors", {}).get("border") else border_c

        accent = (ctx.get("colors") or {}).get("accent") or theme_accent
        if not accent:
            accent = self.palette().highlight().color().name()
        theme = (tc, tcs, border_c, accent, font_family, font_size, isDarkTheme())
        if theme == getattr(self, "_theme", None):
            return
        self._theme = theme
        self._tc = tc
        self._tcs = tcs
        self._font_family = font_family
        self._font_size = font_size
        self._cached_font_size = font_size
        self._shortcut_palette = _shortcut_palette(tc, tcs, border_c, accent, isDarkTheme())
        # 换字号只更新文字，不让所有行和按钮重新解析样式表。
        if (font_family, font_size) != getattr(self, "_font_key", None):
            self._font_key = (font_family, font_size)
            name = QFont(font_family)
            shortcut = QFont(font_family)
            secondary = QFont(font_family)
            # 主标题比基准大 1px 用中黑体，副说明小 4px 常规体，分组头小 6px 粗体弱色，层级对齐设置页。
            name.setPixelSize(font_size + 1)
            name.setWeight(QFont.Weight.Medium)
            shortcut = QFont(font_family)
            shortcut.setPixelSize(font_size)
            shortcut.setWeight(QFont.Weight.Normal)
            secondary = QFont(font_family)
            secondary.setPixelSize(max(11, font_size - 3))
            secondary.setWeight(QFont.Weight.Normal)
            section_font = QFont(font_family)
            section_font.setPixelSize(max(11, font_size - 5))
            section_font.setWeight(QFont.Weight.Bold)
            self._row_fonts = (name, shortcut, secondary)
            self._section_title_font = section_font
            # 先按单行说明保留位置，未轮到的行也可滚动定位。布局完成后由实际换行撑高。
            line = max(24, QFontMetrics(name).height())
            self._row_heights = (14 + line, 16 + line + QFontMetrics(secondary).height())
            for row in self._rows:
                if row.ready:
                    row.apply_fonts(*self._row_fonts)
                else:
                    row.setMinimumHeight(self._row_heights[bool(row.data.description)])
        for row in self._rows:
            row.setProperty("_tc", tc)
            row.setProperty("_tcs", tcs)
            if row.ready:
                row.apply_theme(self._shortcut_palette)
        for header in self._section_headers.values():
            self._style_section_header(header)
        family = f"font-family: '{font_family}';" if font_family else ""
        hint_size = max(11, font_size - 6)
        hint_style = f"color: {tcs}; font-size: {hint_size}px; background: transparent;"
        for label, sz in ((self._edit_hint, hint_size), (self._count_lb, hint_size), (self._empty, font_size - 2)):
            f = QFont(font_family)
            f.setPixelSize(max(11, sz))
            label.setFont(f)
        self._edit_hint.setStyleSheet(hint_style)
        self._count_lb.setStyleSheet(hint_style)
        self._empty.setStyleSheet(hint_style + f" font-size: {max(11, font_size - 2)}px; padding: 28px 12px;")
        if not self._embedded:
            title_font = QFont(font_family)
            title_font.setPixelSize(font_size)
            self._title.setFont(title_font)
            self._title.setStyleSheet(f"color: {tc}; background: transparent;")
        search_secondary = QColor(255, 255, 255, 150) if isDarkTheme() else QColor(0, 0, 0, 120)
        self._search_action.setIcon(icons.SEARCH.icon(color=search_secondary))
        search_font = QFont(font_family)
        search_font.setPixelSize(max(12, font_size - 2))
        self._search.setFont(search_font)
        search_css = f"""
            QLineEdit {{ {family} background: rgba(128,128,128,0.06); border: 1px solid {border_c};
                border-radius: 17px; padding: {self._search_padding}; color: {tc}; font-size: {search_font.pixelSize()}px;
                selection-background-color: {accent}; }}
            QLineEdit:hover {{ border-color: {accent}; }}
            QLineEdit:focus {{ border-color: {accent}; background: rgba(128,128,128,0.03); }}
        """
        if self._search.styleSheet() != search_css:
            self._search.setStyleSheet(search_css)
        pill_active_bg = "#f2f2f7" if isDarkTheme() else "#1c1c1e"
        pill_active_fg = "#1c1c1e" if isDarkTheme() else "#ffffff"
        pill_px = max(12, font_size - 5)
        pill_css = f"""
            QPushButton#categoryPill {{ background: transparent; border: 1px solid {border_c};
                border-radius: 14px; padding: 0 6px; color: {tcs}; {family} font-size: {pill_px}px; }}
            QPushButton#categoryPill:hover {{ background: rgba(128,128,128,0.08); color: {tc}; }}
            QPushButton#categoryPill:focus {{ border-color: {accent}; }}
            QPushButton#categoryPill:checked {{ background: {pill_active_bg};
                border-color: {pill_active_bg}; color: {pill_active_fg}; }}
        """
        if self._category_bar.styleSheet() != pill_css:
            self._category_bar.setStyleSheet(pill_css)
        self._separator.setStyleSheet(f"background: {border_c}; border: none;")
        for button in self._category_buttons.values():
            self._apply_pill_font(button)
        self._category_bar.refresh_layout()
        # 只有内容区接收行样式，录入浮层与标题栏不受影响。文字字族/字号/字重全部走 QFont.apply_fonts，
        # 此处只给样式选择器所需的背景色，避免 QSS QLabel {{ font-family }} 在 windowsvista 样式下回落宋体。
        style = """
            QFrame#cmdRow { background: transparent; border: 1px solid transparent; border-radius: 10px; }
            QFrame#cmdRow:hover { background: rgba(128,128,128,0.07); }
            QFrame#cmdRow[conflict="true"] { background: rgba(224,82,82,0.055);
                border-color: rgba(224,82,82,0.16); }
            QFrame#cmdRow[conflict="true"]:hover { background: rgba(224,82,82,0.09); }
        """
        if self._content.styleSheet() != style:
            self._content.setStyleSheet(style)

    # ── 界面 ──

    def _setup_ui(self):
        self.setMinimumHeight(0)
        if not self._embedded:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet("ShortcutManagerCard { background: transparent; }")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 头部
        header = QWidget(self)
        header.setStyleSheet("background: transparent;")
        hly = QHBoxLayout(header)
        if self._embedded:
            # 设置页上方已有宿主标题与间距，这里贴紧标题、左右对齐列表
            hly.setContentsMargins(12, 8, 12, 6)
        else:
            hly.setContentsMargins(16, 12, 16, 8)
        hly.setSpacing(8)

        if not self._embedded:
            ic = IconWidget(icons.COMMAND_PROMPT, header)
            ic.setFixedSize(22, 22)
            hly.addWidget(ic)
            self._header_icon = ic

            self._title = StrongBodyLabel("快捷键管理器", header)
            hly.addWidget(self._title)
            hly.addSpacing(8)

        self._edit_hint = QLabel("回车修改", header)
        self._edit_hint.hide()
        hly.addWidget(self._edit_hint)
        self._search = QLineEdit(header)
        self._search.setPlaceholderText("搜索快捷键")
        self._search.setAccessibleName("搜索命令或快捷键")
        self._search.setClearButtonEnabled(True)
        self._search.setMinimumHeight(36)
        self._search_padding = "6px 12px 6px 6px" if self._embedded else "7px 12px 7px 6px"
        self._search.textChanged.connect(self._on_search)
        self._search.installEventFilter(self)
        self._search.returnPressed.connect(self._edit_unique_match)
        self._search.setToolTip("搜索命令、说明、快捷键、冲突或自定义。上下键选择，回车修改，Esc 返回搜索或清空。")
        self._search_action = self._search.addAction(icons.SEARCH.icon(), QLineEdit.LeadingPosition)
        hly.addWidget(self._search, 1)

        self._refresh_btn = TransparentToolButton(icons.SYNC, header)
        self._refresh_btn.setToolTip("刷新")
        self._refresh_btn.clicked.connect(self._refresh)
        hly.addWidget(self._refresh_btn)

        if not self._embedded:
            close_btn = TransparentToolButton(icons.CLOSE, header)
            close_btn.setFixedSize(24, 24)
            close_btn.setToolTip("关闭")
            close_btn.clicked.connect(self._on_close)
            hly.addWidget(close_btn)

            from drifox_zero.sdk import install_title_drag

            install_title_drag(header, excluded=(self._search, close_btn))
        root.addWidget(header)

        # 分类快捷筛选条（宽度不够时胶囊自动换行）
        self._category_bar = _CategoryBar(self)
        self._category_bar.setStyleSheet("background: transparent;")
        self._category_group = QButtonGroup(self._category_bar)
        self._category_group.setExclusive(True)
        self._category_buttons: dict[str, QPushButton] = {}
        self._count_lb = QLabel("", self._category_bar)
        self._count_lb.setObjectName("shortcutCount")
        self._count_lb.setTextFormat(Qt.TextFormat.PlainText)
        self._category_bar.set_count_label(self._count_lb)
        root.addWidget(self._category_bar)

        # 分隔线
        sep = QFrame(self)
        self._separator = sep
        sep.setFixedHeight(1)
        sep.setStyleSheet("background: rgba(128,128,128,0.15); max-height: 1px;")
        root.addWidget(sep)

        # 内容：仅列表在 _scroll 内滚动；搜索框、分类条和计数都留在 root 上方，不随列表滚动。
        self._scroll = ScrollArea(self)
        self._scroll.setWidgetResizable(True)
        if self._embedded:
            self._scroll.setStyleSheet("ScrollArea { background: transparent; border: none; }")
        else:
            self._scroll.setStyleSheet(
                "ScrollArea { background: transparent; border: none; }"
                "ScrollArea > QWidget > QWidget { background: transparent; }"
            )
        content_parent = self._scroll
        self._content = QWidget(content_parent)
        self._content.setStyleSheet("background: transparent;")
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(12, 4, 12, 10)
        self._content_layout.setSpacing(2)
        self._content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._scroll.setWidget(self._content)
        self._apply_content_surface()
        if self._embedded:
            # 与宿主其他设置页一致的滚轮手感（install_fast_wheel 内部同时接管统一滚动条样式），
            # 并把列表自身设为透明让外层设置页的承托底色完整透出，上下不偏色。
            from drifox_zero.sdk import install_fast_wheel

            install_fast_wheel(self._scroll)
            self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        root.addWidget(self._scroll, 1)

        # 空状态
        self._empty = StrongBodyLabel("", self)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setVisible(False)
        root.addWidget(self._empty)

    # ── 高度模式 ──

    def sizeHint(self):
        from PyQt5.QtCore import QSize

        base = super().sizeHint()
        if self._embedded:
            return base
        win = self.window()
        if win and win.height() > 0:
            return QSize(max(base.width(), 200), int(win.height() * 0.85))
        return base

    def showEvent(self, a0):
        event = a0
        super().showEvent(event)
        if not self._embedded:
            win = self.window()
            if win:
                win.installEventFilter(self)
                self.updateGeometry()
        self.refresh_style()
        # ★ 账本版本变化 → 重载列表：卡片实例可能在本会话早期就已构建（缓存了
        #   当时还没有 UI 插件命令的列表），而宿主非激活路径显示卡片时不会调
        #   show_card()，导致列表永久陈旧（症状：UI 插件命令在快捷键管理里不出现）。
        try:
            ver = _caps("command.read")()["ui_version"]()
            if ver != self._ui_cmds_version:
                self._refresh()
        except Exception:
            pass
        if self._scroll_host is not self._scroll:
            self._scroll_host = self._scroll
            self._scroll.verticalScrollBar().valueChanged.connect(self._fill_viewport)
        if self._pending_rows:
            self._fill_timer.start()

    def hideEvent(self, a0):
        self._fill_timer.stop()
        if self._scroll_host is not None:
            self._scroll_host.verticalScrollBar().valueChanged.disconnect(self._fill_viewport)
            self._scroll_host = None
        super().hideEvent(a0)

    def eventFilter(self, a0, a1):
        obj, event = a0, a1
        if event is None:
            return False
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
        ):
            key = event.key()
            if obj is self._search:
                if key == Qt.Key.Key_Escape and self._search.text().strip():
                    self._search.clear()
                    return True
                if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                    rows = self._layout_rows if key == Qt.Key.Key_Down else reversed(self._layout_rows)
                    for row in rows:
                        if not row.isHidden():
                            self._prepare_row(row)
                            row.edit_btn.setFocus(Qt.FocusReason.TabFocusReason)
                            self._focus_row_in_viewport(row)
                            return True
            elif isinstance(obj, QPushButton) and obj in self._category_buttons.values():
                if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                    buttons = list(self._category_buttons.values())
                    step = 1 if key == Qt.Key.Key_Right else -1
                    index = (buttons.index(obj) + step) % len(buttons)
                    buttons[index].setChecked(True)
                    self._set_category(buttons[index].text())
                    buttons[index].setFocus(Qt.FocusReason.TabFocusReason)
                    return True
                if key in (Qt.Key.Key_Home, Qt.Key.Key_End):
                    buttons = list(self._category_buttons.values())
                    target = buttons[0 if key == Qt.Key.Key_Home else -1]
                    target.setChecked(True)
                    self._set_category(target.text())
                    target.setFocus(Qt.FocusReason.TabFocusReason)
                    return True
            elif isinstance(obj, QAbstractButton) and isinstance(obj.parentWidget(), _CommandRow):
                if key == Qt.Key.Key_Escape:
                    self._search.setFocus(Qt.FocusReason.ShortcutFocusReason)
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    if not event.isAutoRepeat():
                        obj.click()
                    return True
                if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                    row = obj.parentWidget()
                    step = 1 if key == Qt.Key.Key_Down else -1
                    if row not in self._layout_rows:
                        return False
                    index = self._layout_rows.index(row) + step
                    while 0 <= index < len(self._layout_rows):
                        if not self._layout_rows[index].isHidden():
                            self._prepare_row(self._layout_rows[index])
                            self._layout_rows[index].edit_btn.setFocus(Qt.FocusReason.TabFocusReason)
                            self._focus_row_in_viewport(self._layout_rows[index])
                            return True
                        index += step
                    if step < 0:
                        self._search.setFocus(Qt.FocusReason.BacktabFocusReason)
                    return True
        if not self._embedded and obj is self.window() and event.type() == QEvent.Type.Resize:
            self.updateGeometry()
        return super().eventFilter(obj, event)

    # ── 数据加载 ──

    def _refresh(self):
        self._refresh_btn.setEnabled(False)

        try:
            self._all_commands = _load_all_items()
            # 保留搜索框过滤词：保存/恢复快捷键后延迟刷新时列表不重置为全量
            self._render_list(self._search.text())
            # 记录本次加载对应的 UI 命令账本版本（showEvent 据此判定是否需重载）
            try:
                self._ui_cmds_version = _caps("command.read")()["ui_version"]()
            except Exception:
                pass
        except Exception as e:
            logger.error(f"[ShortcutManager] 加载失败: {e}")
        finally:
            self._refresh_btn.setEnabled(True)

    # ── 搜索过滤 ──

    def _edit_unique_match(self):
        if not self._search.text().strip() or self._capture_popup is not None:
            return
        matches = [row for row in self._rows if not row.isHidden()]
        if len(matches) == 1:
            self._on_edit(matches[0]._cmd_name)

    def _set_category(self, category: str):
        if category not in self._category_buttons:
            category = "全部"
        self._active_category = category
        for name, button in self._category_buttons.items():
            button.setChecked(name == category)
        self._on_search(self._search.text(), reorder=True)
        self._scroll.verticalScrollBar().setValue(0)

    def _apply_pill_font(self, button: QPushButton):
        font_family = getattr(self, "_font_family", "") or _global_font_family()
        theme = getattr(self, "_theme", None)
        base = theme[5] if theme and len(theme) > 5 and theme[5] else 14
        pill_font = QFont(font_family)
        pill_font.setPixelSize(max(12, base - 5))
        pill_font.setWeight(QFont.Weight.Normal)
        button.setFont(pill_font)

    def _refresh_categories(self):
        """按当前命令重新生成分类胶囊；只保留实际有命令的分类。"""
        present = {row.category for row in self._rows}
        categories = ["全部"] + [category for category in _CATEGORY_ORDER if category in present]
        if self._active_category not in categories:
            self._active_category = "全部"
        self._category_bar.setVisible(bool(self._rows))
        if categories == getattr(self, "_category_order", None):
            for name, button in self._category_buttons.items():
                button.setChecked(name == self._active_category)
                self._apply_pill_font(button)
            self._category_bar.refresh_layout()
            return
        self._category_order = categories
        for button in self._category_buttons.values():
            self._category_group.removeButton(button)
            self._category_bar.remove_button(button)
            button.deleteLater()
        self._category_buttons.clear()
        for category in categories:
            button = QPushButton(category, self._category_bar)
            button.setObjectName("categoryPill")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip("显示全部分类" if category == "全部" else f"只看「{category}」分类")
            button.setChecked(category == self._active_category)
            button.clicked.connect(lambda _checked=False, name=category: self._set_category(name))
            button.installEventFilter(self)
            self._category_group.addButton(button)
            self._apply_pill_font(button)
            self._category_bar.add_button(button)
            self._category_buttons[category] = button

    def _style_section_header(self, header: QLabel):
        from PyQt5.QtGui import QPalette

        theme = getattr(self, "_theme", None)
        family = getattr(self, "_font_family", "") or (theme[0] if theme else "") or _global_font_family()
        tcs = getattr(self, "_tcs", "") or _text_color(True)
        border_c = theme[2] if theme else "rgba(128,128,128,0.18)"
        font = QFont(getattr(self, "_section_title_font", QFont(family, 14)))
        header.setFont(font)
        pal = header.palette()
        pal.setColor(QPalette.WindowText, _to_qcolor(tcs, QColor(tcs)))
        header.setPalette(pal)
        px = font.pixelSize() if font.pixelSize() > 0 else max(11, (theme[5] if theme else 14) - 5)
        header.setStyleSheet(
            f"font-family: '{family}'; font-size: {px}px; font-weight: bold; "
            f"background: transparent; padding: 12px 10px 5px 10px; border-bottom: 1px solid {border_c};"
        )

    def _rebuild_content_layout(self):
        """按分类插入分组标题并排列行，顺序变化只在结构刷新时重建。"""
        while self._content_layout.count():
            self._content_layout.takeAt(0)
        categories = []
        for row in self._layout_rows:
            if row.category not in categories:
                categories.append(row.category)
        for category in list(self._section_headers):
            if category not in categories:
                header = self._section_headers.pop(category)
                header.hide()
                header.deleteLater()
        for category in categories:
            header = self._section_headers.get(category)
            if header is None:
                header = QLabel(category, self._content)
                header.setObjectName("cmdSectionTitle")
                header.setTextFormat(Qt.TextFormat.PlainText)
                self._section_headers[category] = header
            self._style_section_header(header)
            self._content_layout.addWidget(header)
            for row in self._layout_rows:
                if row.category == category:
                    row.setProperty("_tc", getattr(self, "_tc", _text_color(False)))
                    row.setProperty("_tcs", getattr(self, "_tcs", _text_color(True)))
                    self._content_layout.addWidget(row)

    def _on_search(self, text: str, *, reorder=False):
        self._edit_hint.setText("回车修改")
        # 搜索覆盖完整索引，优先构建命中项。已经生成的行仅切换可见性。
        query = _search_text(text)
        chord = _key_chord(query)
        matches = 0
        prepared = 0
        first_page = 16
        if self._scroll_host is not None:
            first_page = max(first_page, self._scroll_host.viewport().height() // self._row_heights[0] + 1)
        self._fill_timer.stop()
        self._pending_rows.clear()
        visible_categories = set()
        for row in self._rows:
            in_category = self._active_category == "全部" or row.category == self._active_category
            match = in_category and (chord in row.key_chords if chord else query in row.search_index)
            matches += match
            if match:
                visible_categories.add(row.category)
            if not row.ready and (match or len(self._rows) <= first_page):
                if prepared < first_page:
                    self._prepare_row(row)
                    prepared += 1
                else:
                    self._pending_rows.append(row)
            if row.isHidden() == match:
                row.setVisible(match)
        for category, header in self._section_headers.items():
            header.setVisible(category in visible_categories)
        if reorder or prepared:
            self._sync_tab_order()
        if self._pending_rows and self.isVisible():
            self._fill_timer.start()
        total = len(self._rows)
        filtered = bool(query.strip()) or self._active_category != "全部"
        self._count_lb.setText(f"{matches} / {total} 条" if filtered else f"{total} 条命令")
        self._count_lb.setVisible(total > 0)
        self._category_bar.refresh_layout()
        self._edit_hint.setVisible(bool(query) and matches == 1)
        if query:
            empty_text = "没有匹配的命令或快捷键"
        elif self._active_category != "全部":
            empty_text = f"「{self._active_category}」分类下没有命令"
        else:
            empty_text = "暂无命令数据"
        self._empty.setText(empty_text)
        self._empty.setVisible(not matches)

    # ── 渲染列表 ──

    def _prepare_row(self, row: _CommandRow):
        if row.ready:
            return
        row._setup_ui()
        row.apply_fonts(*self._row_fonts)
        row.setProperty("_tc", getattr(self, "_tc", _text_color(False)))
        row.setProperty("_tcs", getattr(self, "_tcs", _text_color(True)))
        row.apply_theme(getattr(self, "_shortcut_palette", None))
        row.edit_clicked.connect(self._on_edit)
        row.restore_clicked.connect(self._on_restore)
        row.edit_btn.installEventFilter(self)
        # 允许在同一轮事件里搜索后立即键入方向键，避免等待布局异步显示按钮。
        row.edit_btn.show()
        if row.data.customized:
            row.restore_btn.installEventFilter(self)
            row.restore_btn.show()

    def _focus_row_in_viewport(self, row):
        if self._scroll is None or row is None or not row.isVisible():
            return

        def _place():
            from PyQt5 import sip

            try:
                if sip.isdeleted(self) or sip.isdeleted(row) or sip.isdeleted(self._scroll) or not row.isVisible():
                    return
                self._content_layout.activate()
                self._content.updateGeometry()
                viewport = self._scroll.viewport()
                bar = self._scroll.verticalScrollBar()
                top = row.mapTo(self._content, QPoint(0, 0)).y()
                bottom = top + row.height()
                current = bar.value()
                if top < current:
                    bar.setValue(max(0, top - 4))
                elif bottom > current + viewport.height():
                    bar.setValue(max(0, bottom - viewport.height() + 4))
                self._fill_viewport()
            except RuntimeError:
                return

        _place()
        QTimer.singleShot(0, _place)

    def _fill_viewport(self):
        # 拖动滚动条时优先创建目标区域，不必等前面的批次。
        if not self._pending_rows or self._scroll_host is None:
            return
        viewport = self._scroll_host.viewport()
        rect = QRect(self._content.mapFrom(viewport, QPoint()), viewport.size())
        for row in self._pending_rows:
            if not row.ready and rect.intersects(row.geometry()):
                self._prepare_row(row)

    def _fill_batch(self):
        if not self.isVisible():
            return
        self._fill_viewport()
        for row in self._pending_rows[:12]:
            self._prepare_row(row)
        del self._pending_rows[:12]
        if self._pending_rows:
            self._fill_timer.start()
        else:
            self._sync_tab_order()

    def _sync_tab_order(self):
        previous = self._refresh_btn
        for row in self._layout_rows:
            if not row.ready:
                continue
            QWidget.setTabOrder(previous, row.edit_btn)
            previous = row.edit_btn
            if row.data.customized:
                QWidget.setTabOrder(previous, row.restore_btn)
                previous = row.restore_btn

    def _render_list(self, filter_text: str = ""):
        customized = self._get_customized_names()
        conflicts = _collect_conflict_names(self._all_commands)
        # 以渲染值为键。命令可能原地更新，冲突也会影响未编辑的另一行。
        available: dict[_RowData, list[_CommandRow]] = {}
        for row in reversed(self._rows):
            available.setdefault(row.data, []).append(row)
        rows = []
        for cmd in self._all_commands:
            name = cmd["name"]
            data = _RowData(
                name,
                cmd.get("shortcut") or "",
                cmd.get("description") or "",
                name in customized,
                name in conflicts,
                _command_category(cmd),
            )
            if reusable := available.get(data):
                row = reusable.pop()
            else:
                row = _CommandRow(data, self._content)
                row.setMinimumHeight(self._row_heights[bool(data.description)])
                row.search_index = _search_index(cmd) + _search_text(data.category)
                row.key_chords = {
                    _key_chord(_search_text(_display_keys(data.shortcut))),
                    _key_chord(_search_text(_portable_keys(data.shortcut))),
                }
                if data.conflict:
                    row.search_index += "冲突·" + "".join(_display_keys(data.shortcut).casefold().split())
                if data.customized:
                    row.search_index += "自定义"
            rows.append(row)

        if rows != self._rows:
            old_focus = self.focusWidget()
            restore = None
            for row in (item for unused in available.values() for item in unused):
                if old_focus and row.isAncestorOf(old_focus):
                    restore = row._cmd_name
                self._content_layout.removeWidget(row)
                row.hide()
                row.deleteLater()
            self._rows = rows
            category_rank = {category: index for index, category in enumerate(_CATEGORY_ORDER)}
            self._layout_rows = sorted(rows, key=lambda row: category_rank.get(row.category, len(category_rank)))
            self._refresh_categories()
            self._rebuild_content_layout()
            self._on_search(filter_text, reorder=True)
            if restore:
                target = self._find_edit_button(restore)
                if target is None or target.parentWidget().isHidden():
                    target = self._search
                target.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self._on_search(filter_text)

    def _get_customized_names(self) -> set:
        """获取已自定义的命令名集合（将安全文件名反向映射为命令名）"""
        cmd_dir = _get_user_custom_cmd_dir()
        result: set = set()
        if cmd_dir.exists():
            # 安全文件名中的 __ 映射回命令名中的 :
            result |= {p.stem.replace("__", ":") for p in cmd_dir.glob("*.md")}
        # UI 插件命令快捷键存 shortcuts.json（键 = 命令名原样），也计入
        try:
            result |= set(_caps("command.read")()["shortcuts"]().keys())
        except Exception:
            pass
        return result

    # ── 编辑快捷键 ──

    def _on_edit(self, cmd_name: str):
        cmd_info = None
        for c in self._all_commands:
            if c["name"] == cmd_name:
                cmd_info = c
                break
        if cmd_info is None:
            return

        self._pending_cmd = cmd_name
        edit_btn = self._find_edit_button(cmd_name)

        popup = _KeyCapturePopup(self.window(), font_size=getattr(self, "_cached_font_size", 14), command=cmd_name)
        popup.key_captured.connect(self._on_key_captured)

        # 靠右的编辑按钮常贴着窗口边缘。首行上方空间不足时在按钮下方录入。
        host = self.window() or self
        bounds = QRect(host.mapToGlobal(QPoint()), host.size()).adjusted(8, 8, -8, -8)
        anchor = edit_btn or self._search
        rect = QRect(anchor.mapToGlobal(QPoint()), anchor.size())
        x = rect.right() - popup.width() + 1
        y = rect.top() - popup.height() - 6
        if y < bounds.top():
            y = rect.bottom() + 6
        popup.move(
            max(bounds.left(), min(x, bounds.right() - popup.width() + 1)),
            max(bounds.top(), min(y, bounds.bottom() - popup.height() + 1)),
        )
        self._capture_popup = popup
        popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        popup.show()

    def _find_edit_button(self, cmd_name: str):
        for row in self._rows:
            if row._cmd_name == cmd_name:
                self._prepare_row(row)
                return row.edit_btn
        return None

    def _on_key_captured(self, key_str: str):
        self._capture_popup = None
        cmd_name, self._pending_cmd = self._pending_cmd, ""
        if not key_str:
            return

        cmd_info = None
        for c in self._all_commands:
            if c["name"] == cmd_name:
                cmd_info = c
                break
        if cmd_info is None:
            return

        # ── 单键快捷键警告 ──
        # 无修饰键的键（如 Q）会被本窗口内所有焦点区域争用：输入框里打字通常
        # 被 QLineEdit 的 ShortcutOverride 吃掉，但在消息区/卡片/侧栏按一下就会
        # 直接触发命令（截图遮罩、打开面板等），很容易被当成误触。
        if _is_single_key(key_str):
            from drifox_zero.sdk import ConfirmDialog

            dlg = ConfirmDialog(
                title="单键快捷键",
                content=(
                    f"「{key_str}」没有修饰键。\n\n"
                    f"它只在 DriFox 窗口有焦点时生效，但在消息区、卡片、侧栏等非输入区域"
                    f"按一下就会直接触发 /{cmd_name}，容易误触。\n\n"
                    f"推荐改为 Ctrl/Alt + 字母的组合键。仍要使用「{key_str}」吗？"
                ),
                confirm_text="仍要使用",
                cancel_text="重新设置",
                parent=self.window(),
            )
            single_ok = False

            def _on_single_confirm():
                nonlocal single_ok
                single_ok = True

            dlg.confirmed.connect(_on_single_confirm)
            dlg.exec_()
            if not single_ok:
                return

        # ── 快捷键冲突检测 ──
        conflicts = _find_conflicts(key_str, self._all_commands, exclude_cmd=cmd_name)
        if conflicts:
            conflict_names = "\n".join(f"  • /{c['name']}" for c in conflicts)
            from drifox_zero.sdk import ConfirmDialog

            dialog = ConfirmDialog(
                title="快捷键冲突",
                content=(
                    f"快捷键「{_display_keys(key_str)}」已被以下命令占用：\n{conflict_names}\n\n"
                    f"同一快捷键绑定多个命令会导致它们都无法触发。\n"
                    f"仍要分配给 /{cmd_name} 吗？（将清空对方的绑定）"
                ),
                confirm_text="覆盖",
                cancel_text="取消",
                parent=self.window(),
            )
            confirmed = False

            def _on_confirm():
                nonlocal confirmed
                confirmed = True

            dialog.confirmed.connect(_on_confirm)
            dialog.exec_()
            if not confirmed:
                return

        if conflicts:
            changes = [(item["name"], item.get("description", ""), "") for item in conflicts]
            changes.append((cmd_name, cmd_info.get("description", ""), key_str))
            saved = _save_bindings(changes)
        else:
            saved = self._save_custom_shortcut(cmd_name, cmd_info.get("description", ""), key_str)
        if not saved:
            self._edit_hint.setText("保存失败，请检查快捷键配置后重试")
            self._edit_hint.show()
            return
        self._edit_hint.setText("回车修改")
        reloader = _caps("command.reload")
        if reloader is not None:
            reloader()["reload"]()
        QTimer.singleShot(300, self._refresh)

    def _save_custom_shortcut(self, cmd_name: str, description: str, shortcut: str) -> bool:
        return _save_bindings([(cmd_name, description, shortcut)])

    # ── 恢复系统配置 ──

    def _on_restore(self, cmd_name: str):
        try:
            # UI 插件命令：从 shortcuts.json 删除（并清理历史兜底 md）
            if _is_ui_plugin_command(cmd_name):
                if _caps("command.reload")()["save_shortcut"](cmd_name, "") is False:
                    raise OSError("无法恢复 UI 快捷键")
                _cleanup_legacy_shortcut_md(cmd_name)
                logger.info(f"[ShortcutManager] 已恢复: /{cmd_name}")
                _reloader = _caps("command.reload")
                if _reloader is not None:
                    _reloader()["reload"]()
                QTimer.singleShot(300, self._refresh)
                return
            cmd_dir = _get_user_custom_cmd_dir()
            safe_name = _safe_filename(cmd_name)
            # 尝试安全文件名和原始名（不同时才分别尝试，兼容旧文件）
            candidates = dict.fromkeys((safe_name, cmd_name))
            for name in candidates:
                cmd_file = cmd_dir / f"{name}.md"
                if cmd_file.exists():
                    _restore_command_shortcut(cmd_name, cmd_file)
                    logger.info(f"[ShortcutManager] 已恢复: /{cmd_name}")
                    # 强制立即重载命令缓存，不依赖 watchfiles 异步热更新
                    _reloader = _caps("command.reload")
                    if _reloader is not None:
                        _reloader()["reload"]()
                    break
            QTimer.singleShot(300, self._refresh)
        except Exception as e:
            logger.error(f"[ShortcutManager] 恢复失败: {e}")
            self._edit_hint.setText("恢复失败，请检查快捷键配置后重试")
            self._edit_hint.show()

    # ── 关闭 ──

    def _on_close(self):
        self.setVisible(False)
        self.closed.emit()


class ShortcutManagerPage(QWidget):
    """快捷键管理设置页（系统设置独立主 tab）"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setStyleSheet("ShortcutManagerPage { background: transparent; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._card = ShortcutManagerCard(self, embedded=True)
        layout.addWidget(self._card, 1)

    @staticmethod
    def search_items():
        yield {"key": "search", "path": ["搜索命令或快捷键"], "keywords": ["快捷键冲突", "自定义快捷键"]}
        for command in _load_all_items():
            name = command["name"]
            keys = command.get("shortcut") or ""
            yield {
                "key": "/" + name,
                "path": ["/" + name],
                "keywords": [command.get("description", ""), keys, _display_keys(keys)],
            }

    def reveal_setting(self, key):
        if key == "search":
            return self._card._search
        self._card._search.clear()
        for row in self._card._rows:
            if "/" + row._cmd_name == key:
                self._card._prepare_row(row)
                return row
        return None

    def refresh_style(self):
        self._card.refresh_style()
