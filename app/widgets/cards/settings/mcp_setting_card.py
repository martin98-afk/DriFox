# -*- coding: utf-8 -*-
"""
MCP Server 配置卡片

MCP 列表页已迁能力管理（Servo 网页 + llm_settings_card._McpListBridge 逻辑桥）：
- MCPServerRow: 服务器行组件（CapabilityActions._mcp_schema 构造行数据用）
- MCPEditCard: 编辑/添加服务器的表单卡片（承载在 BaseSettingsCard 中，新建/编辑仍走它）
"""

import json
from pathlib import Path

from loguru import logger
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor, QIcon
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    InfoBar,
    InfoBarPosition,
    PushButton,
    SwitchButton,
    ToolButton,
    isDarkTheme,
)
from app.utils.app_icon import AppIcon

from app.tools.mcp_tools import MCPState
from app.utils.design_tokens import (
    BorderRadius,
    ButtonStyles,
    CardStyles,
    Colors,
    Sizes,
    SwitchStyles,
    font_size_css,
    readable_text_on,
    scale_font_size,
)
from app.utils.utils import get_font_family_css
from app.widgets.elided_label import _ElidedLabel
from app.widgets.status_dot import StatusDot
from app.widgets.cards.settings.settings_form_widgets import NoWheelComboBox, _make_row


# ═══════════════════════════════════════════════════════════
# 共用表单样式（统一来自 design_tokens）
# ═══════════════════════════════════════════════════════════

EDIT_CARD_STYLE = CardStyles.edit_card_style()


# ═══════════════════════════════════════════════════════════
# 连接状态指示灯配色（五态：探活可把已关闭的服务标成「授权失效」）
# ═══════════════════════════════════════════════════════════

_STATUS_STYLE = {
    MCPState.CONNECTING: ("#f59e0b", "正在启动..."),
    MCPState.CONNECTED: ("#22c55e", "已连接"),
    MCPState.FAILED: ("#ef4444", "启动失败"),
    MCPState.AUTH_EXPIRED: ("#ef4444", "授权失效"),
    MCPState.DISABLED: ("#000000", "已关闭"),
}


def _disabled_dot_color() -> str:
    """ "已关闭"用黑色；暗色主题下纯黑不可见，退化为深灰保证可辨识"""
    try:
        c = QColor(Colors.TEXT_PRIMARY)
        # 主文字偏亮 → 当前是暗色主题
        if c.isValid() and (0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()) > 140:
            return "#4b5563"
    except Exception:
        pass
    return "#000000"


# 插件图标显示尺寸（px）。图标取 26 比状态灯醒目，作为行的视觉锚点；
# 状态灯压到 11px 字号 + 12px 列宽，避免实心圆抢主次。
_MCP_ROW_ICON_SZ = 26

# 传输类型分组（顺序即渲染顺序，对齐 Hook 卡按事件分组的呈现方式）
_MCP_TYPE_GROUPS = [
    ("stdio", "本地进程 · stdio"),
    ("http", "远程服务 · HTTP"),
    ("sse", "远程服务 · SSE"),
]


def _auth_btn_qss(kind: str) -> str:
    """授权按钮双态样式：authorize = 主题色实心（主操作）；unbind / cancel = 红字描边（危险操作）。

    cancel 复用 unbind 配色：「中止授权」与「解绑」同为销毁性动作，
    用同一红色语义让用户不把它当成主操作误点。
    """
    if kind == "authorize":
        return (
            f"PushButton {{ background-color: {Colors.TEXT_ACCENT};"
            f" color: {readable_text_on(Colors.TEXT_ACCENT, Colors.BUTTON_TEXT_ON_ACCENT)};"
            f" border: none; border-radius: {BorderRadius.SM}; padding: 0 10px;"
            f" {font_size_css(12)} font-weight: bold; }}"
            f"PushButton:hover {{ background-color: {Colors.BORDER_ACCENT};"
            f" color: {readable_text_on(Colors.BORDER_ACCENT)}; }}"
            f"PushButton:pressed {{ background-color: {Colors.BORDER_ACCENT};"
            f" color: {readable_text_on(Colors.BORDER_ACCENT)}; }}"
            f"PushButton:disabled {{ color: {Colors.TEXT_MUTED}; background-color: transparent; }}"
        )
    return (
        f"PushButton {{ background-color: transparent; color: {Colors.ERROR};"
        f" border: 1px solid {Colors.ERROR}; border-radius: {BorderRadius.SM}; padding: 0 10px;"
        f" {font_size_css(12)} }}"
        f"PushButton:hover {{ background-color: rgba(239, 68, 68, 0.12); }}"
        f"PushButton:disabled {{ color: {Colors.TEXT_MUTED}; border-color: {Colors.TEXT_MUTED}; }}"
    )


def _resolve_mcp_server_icon(server_data: dict):
    """按 .mcp.json 的来源插件解析图标，失败返回 None（调用方用 AppIcon 兜底）。

    只认 DriFox 自己的插件图标体系，不从 url 猜服务商 logo：
    用户手写的 .mcp.json（_source 不在插件目录内）取不到插件，自然无图标。
    对齐 plugin_config_card._resolve_plugin_icon：经 PluginManager 拿 icon_config，
    按当前主题取 light/dark，缺失或读取失败静默回退。
    """
    source = server_data.get("_source", "")
    if not source or not str(source).endswith(".json"):
        return None
    try:
        from app.plugins.managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        if not pm.is_initialized():
            return None
        plugin = pm.get_plugin(Path(str(source).replace("\\", "/")).parent.name)
        icon_config = getattr(plugin, "icon_config", None) if plugin else None
        if not icon_config:
            return None
        icon_path = icon_config.get("dark" if isDarkTheme() else "light")
        return QIcon(str(icon_path)) if icon_path else None
    except Exception:
        return None


# ═══════════════════════════════════════════════════════════
# MCPEditCard — 添加/编辑 MCP Server 的表单卡片
# ═══════════════════════════════════════════════════════════


class MCPEditCard(QWidget):
    """MCP Server 编辑卡片 — 承载在 BaseSettingsCard 中

    支持两种编辑模式：
    - 表单模式（默认）：分字段填写
    - JSON 模式：直接编辑 JSON 格式配置
    """

    saved = pyqtSignal(dict)
    closed = pyqtSignal()

    def __init__(self, server_data: dict = None, parent=None):
        super().__init__(parent)
        self._server_data = server_data or {}
        self._is_edit = bool(server_data)
        self._original_name = self._server_data.get("name")  # 记录原始名称用于更新定位
        self._json_mode = False
        # 收集所有 QPlainTextEdit 引用用于 refresh_style 时更新 palette
        self._plain_text_edits = []
        self._init_ui()

    def _apply_edit_card_style(self):
        """应用 EDIT_CARD_STYLE 到自身 + 设置 QPlainTextEdit placeholder 颜色"""
        Colors.refresh()
        style = CardStyles.edit_card_style()
        self.setStyleSheet(style)
        # jsonEdit 在 _init_ui 中有独立的 setStyleSheet，需单独刷新
        if hasattr(self, "jsonEdit"):
            self.jsonEdit.setStyleSheet(style)
        # QPlainTextEdit 不支持 CSS ::placeholder，通过 palette 设置
        from PyQt5.QtGui import QPalette

        ph_color = self._parse_placeholder_color()
        for pte in self._plain_text_edits:
            try:
                p = pte.palette()
                p.setColor(QPalette.PlaceholderText, ph_color)
                pte.setPalette(p)
            except RuntimeError:
                pass

    @staticmethod
    def _parse_placeholder_color() -> "QColor":
        """解析 Colors.INPUT_PLACEHOLDER 为 QColor（兼容 rgba/css 格式）"""
        from app.utils.color_parse import parse_color

        return parse_color(Colors.INPUT_PLACEHOLDER)

    def refresh_style(self):
        """主题切换时刷新编辑卡片的所有样式"""
        self._apply_edit_card_style()

    def _build_json_preview(self) -> str:
        """从表单构建 JSON 预览文本（标准 mcpServers 格式）"""
        data = self._collect_form_data()
        if not data:
            return ""
        name = data.pop("name", "server")
        srv_type = data.pop("type", "stdio")
        data.pop("enabled", None)  # enabled 是 UI 字段，不输出
        if srv_type != "stdio":
            data["type"] = srv_type
        result = {"mcpServers": {name: data}}
        return json.dumps(result, indent=2, ensure_ascii=False)

    def _build_json_from_data(self) -> str:
        """从已有 server_data 构建 JSON（标准 mcpServers 格式）"""
        data = dict(self._server_data)
        name = data.pop("name", "my-server")
        # 去掉内部字段
        data.pop("enabled", True)
        server_type = data.pop("type", "stdio")
        # 如果是 stdio，type 不输出（标准格式默认 stdio）
        # 如果是 sse/http，输出 url/headers 标准结构
        if server_type != "stdio":
            data["type"] = server_type
        # 组装 mcpServers 格式
        result = {"mcpServers": {name: data}}
        return json.dumps(result, indent=2, ensure_ascii=False)

    # 模式切换信号（通知外层更新头部按钮）
    modeChanged = pyqtSignal(bool)  # True=JSON模式, False=表单模式

    def _init_ui(self):
        self._apply_edit_card_style()

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(4, 2, 4, 2)
        main_layout.setSpacing(6)

        # ── QStackedWidget：表单页(0) / JSON页(1) ──
        self._stack = QStackedWidget()
        main_layout.addWidget(self._stack, 1)

        # ── 表单页 ──
        self._form_page = QWidget()
        self._form_page.setStyleSheet("background: transparent;")
        form_layout = QVBoxLayout(self._form_page)
        form_layout.setContentsMargins(0, 0, 0, 0)
        form_layout.setSpacing(6)
        self._form_layout = form_layout

        # ── 名称 ──
        self.nameEdit = QLineEdit()
        self.nameEdit.setPlaceholderText("例如: github, filesystem, my-api")
        if self._is_edit:
            self.nameEdit.setText(self._server_data.get("name", ""))
        row, _ = _make_row("名称:", self.nameEdit)
        form_layout.addLayout(row)

        # ── 类型 ──
        self.typeCombo = NoWheelComboBox()
        self.typeCombo.addItems(["stdio", "sse", "http"])
        self.typeCombo.setCurrentText(self._server_data.get("type", "stdio"))
        self.typeCombo.currentTextChanged.connect(self._on_type_changed)
        row, _ = _make_row("类型:", self.typeCombo)
        form_layout.addLayout(row)

        # ── Command（stdio） ──
        self.commandEdit = QLineEdit()
        self.commandEdit.setPlaceholderText("例如: npx")
        self.commandEdit.setText(self._server_data.get("command", ""))
        self._cmd_row, self._cmd_label = _make_row("Command:", self.commandEdit)
        form_layout.addLayout(self._cmd_row)

        # ── Args（stdio） ──
        self.argsEdit = QLineEdit()
        self.argsEdit.setPlaceholderText("例如: -y @modelcontextprotocol/server-filesystem /path")
        saved_args = self._server_data.get("args", [])
        if isinstance(saved_args, list):
            self.argsEdit.setText(" ".join(saved_args))
        self._args_row, self._args_label = _make_row("Args:", self.argsEdit)
        form_layout.addLayout(self._args_row)

        # ── URL（sse/http） ──
        self.urlEdit = QLineEdit()
        self.urlEdit.setPlaceholderText("例如: https://api.example.com/mcp")
        self.urlEdit.setText(self._server_data.get("url", ""))
        self._url_row, self._url_label = _make_row("URL:", self.urlEdit)
        form_layout.addLayout(self._url_row)

        # ── Headers（sse/http） ──
        self.headersEdit = QPlainTextEdit()
        self._plain_text_edits.append(self.headersEdit)
        self.headersEdit.setMaximumHeight(100)
        self.headersEdit.setMinimumHeight(48)
        self.headersEdit.setPlaceholderText('可选 JSON，例如: {"Authorization": "Bearer xxx"}')
        saved_headers = self._server_data.get("headers")
        if saved_headers and isinstance(saved_headers, dict):
            self.headersEdit.setPlainText(json.dumps(saved_headers, indent=2, ensure_ascii=False))
        self._headers_row, self._headers_label = _make_row("Headers:", self.headersEdit)
        form_layout.addLayout(self._headers_row)

        # ── 环境变量（stdio） ──
        self.envEdit = QPlainTextEdit()
        self._plain_text_edits.append(self.envEdit)
        self.envEdit.setMinimumHeight(48)
        self.envEdit.setPlaceholderText('可选 JSON，例如: {"API_KEY": "xxx"}')
        saved_env = self._server_data.get("env")
        if saved_env and isinstance(saved_env, dict):
            self.envEdit.setPlainText(json.dumps(saved_env, indent=2, ensure_ascii=False))
        self._env_row, self._env_label = _make_row("环境变量:", self.envEdit)
        form_layout.addLayout(self._env_row)

        # 表单页加入 stack 索引 0
        self._stack.addWidget(self._form_page)

        # ── JSON 页 ──
        self._json_page = QWidget()
        self._json_page.setStyleSheet("background: transparent;")
        json_layout = QVBoxLayout(self._json_page)
        json_layout.setContentsMargins(0, 0, 0, 0)
        self.jsonEdit = QPlainTextEdit()
        self._plain_text_edits.append(self.jsonEdit)
        self.jsonEdit.setStyleSheet(EDIT_CARD_STYLE)
        self.jsonEdit.setPlaceholderText(
            "粘贴标准 MCP 配置（支持两种格式）:\n\n"
            "【格式一】Claude Desktop / Cursor 标准格式:\n"
            "{\n"
            '  "mcpServers": {\n'
            '    "brave-search": {\n'
            '      "command": "npx",\n'
            '      "args": ["-y", "@brave/brave-search-mcp-server"],\n'
            '      "env": {"BRAVE_API_KEY": "xxx"}\n'
            "    }\n"
            "  }\n"
            "}\n\n"
            "【格式二】简化单服务器格式:\n"
            "{\n"
            '  "name": "my-server",\n'
            '  "command": "npx",\n'
            '  "args": ["-y", "some-package"],\n'
            '  "env": {"KEY": "value"}\n'
            "}\n\n"
            '💡 提示: args 含 "--transport http/sse" 时，系统会自动设置连接类型为 http'
        )
        json_data = self._build_json_from_data() if self._server_data else ""
        if json_data:
            self.jsonEdit.setPlainText(json_data)
        json_layout.addWidget(self.jsonEdit)
        # JSON 页加入 stack 索引 1
        self._stack.addWidget(self._json_page)

        # 初始显隐：编辑已有服务器时默认进入 JSON 模式
        # （表单字段不易配置，用户更倾向直接编辑 JSON）；新增服务器默认表单模式
        self._json_mode = self._is_edit
        self._stack.setCurrentIndex(1 if self._is_edit else 0)
        self._on_type_changed(self.typeCombo.currentText())

    def _toggle_mode(self):
        """切换表单/JSON 编辑模式"""
        # 切到 JSON 模式
        if not self._json_mode:
            self._json_mode = True
            # 同步表单数据到 JSON 编辑器（标准格式）
            form_data = self._collect_form_data()
            if form_data:
                preview = self._build_json_preview()
                self.jsonEdit.setPlainText(preview if preview else json.dumps(form_data, indent=2, ensure_ascii=False))
            self._stack.setCurrentIndex(1)
        # 切回表单模式
        else:
            json_text = self.jsonEdit.toPlainText().strip()
            if json_text:
                try:
                    parsed = json.loads(json_text)
                    parsed = self._parse_mcp_json(parsed)
                    self._apply_json_to_form(parsed)
                except (json.JSONDecodeError, ValueError, KeyError, TypeError) as e:
                    from app.widgets.tab_manager_window import TabManagerWindow

                    InfoBar.warning(
                        "提示",
                        f"JSON 解析失败: {e}，无法切换回表单模式",
                        parent=TabManagerWindow.get_instance() or self.window(),
                        duration=3000,
                        position=InfoBarPosition.BOTTOM,
                    )
                    self._json_mode = True  # 保持 JSON 模式
                    self._stack.setCurrentIndex(1)
                    return
            self._json_mode = False
            # 同步字段显隐（按当前类型显示/隐藏 cmd/args/url/headers/env，
            # 并让 http/sse 的 headers 拉伸填满剩余空间）
            self._on_type_changed(self.typeCombo.currentText())
            self._stack.setCurrentIndex(0)
        self.modeChanged.emit(self._json_mode)

    def _collect_form_data(self) -> dict:
        """收集表单当前值，返回 dict"""
        name = self.nameEdit.text().strip()
        if not name:
            return None
        server_type = self.typeCombo.currentText()
        data = {
            "name": name,
            "type": server_type,
            "enabled": self._server_data.get("enabled", True),
        }
        if server_type == "stdio":
            cmd = self.commandEdit.text().strip()
            if not cmd:
                return None
            data["command"] = cmd
            args_text = self.argsEdit.text().strip()
            data["args"] = args_text.split() if args_text else []
            env_text = self.envEdit.toPlainText().strip()
            if env_text:
                try:
                    data["env"] = json.loads(env_text)
                except json.JSONDecodeError:
                    return None
        else:
            url = self.urlEdit.text().strip()
            if not url:
                return None
            data["url"] = url
            headers_text = self.headersEdit.toPlainText().strip()
            if headers_text:
                try:
                    data["headers"] = json.loads(headers_text)
                except json.JSONDecodeError:
                    return None
            else:
                data["headers"] = {}
        return data

    def _parse_mcp_json(self, parsed: dict) -> dict:
        """
        将 JSON 格式转为内部 server_data 格式。
        支持输入：
        - 标准 mcpServers 格式: {"mcpServers": {"name": {...}}}
        - 简化格式: {"name": "...", "command": "...", ...}
        返回: {"name": "...", "type": "...", "command": "...", ...}

        自动检测：
        - args 含 --transport http → 自动设 type=http 并提示
        """
        # 格式一：mcpServers 包裹格式
        if "mcpServers" in parsed:
            servers_dict = parsed["mcpServers"]
            if not isinstance(servers_dict, dict) or not servers_dict:
                raise ValueError("mcpServers 必须包含至少一个服务器")
            # 取第一个服务器
            server_name = next(iter(servers_dict))
            server_cfg = servers_dict[server_name]
            if not isinstance(server_cfg, dict):
                raise ValueError(f"服务器 '{server_name}' 配置格式错误")
            result = {"name": server_name}
            result.update(server_cfg)
            return self._normalize_server_data(result)

        # 格式二：简化格式（平铺键值）
        if "name" not in parsed:
            raise ValueError("缺少 'name' 字段或 'mcpServers' 包裹")
        return self._normalize_server_data(dict(parsed))

    def _normalize_server_data(self, data: dict) -> dict:
        """规范化 server_data，补充缺失字段、检测类型"""
        if "enabled" not in data:
            data["enabled"] = True

        # 自动检测类型（仅在 JSON 未显式声明 type 时）
        # 优先级：command 存在 → stdio（stdio 可并存 url/env 等字段，command 优先）；
        #         其次 args 显式声明 --transport http/sse → 对应类型；
        #         其次存在 url → sse（默认）；否则 → stdio。
        # 注意：不能仅凭 url 判定为 sse，否则一个带 url 字段的 stdio 服务器
        # （常见于模板/复制配置）会被误判成 sse。
        if "type" not in data:
            args = data.get("args", []) or []
            has_http_transport = any(
                isinstance(a, str) and "--transport" in a and i + 1 < len(args) and args[i + 1] in ("http", "sse")
                for i, a in enumerate(args)
            )
            if data.get("command"):
                data["type"] = "stdio"
            elif has_http_transport:
                data["type"] = "http"
            elif "url" in data:
                data["type"] = "sse"
            else:
                data["type"] = "stdio"
        return data

    def _apply_json_to_form(self, parsed: dict):
        """将解析后的 JSON dict 写回表单字段"""
        self.nameEdit.setText(parsed.get("name", ""))
        if self._is_edit:
            self.nameEdit.setReadOnly(True)

        srv_type = parsed.get("type", "stdio")
        idx = self.typeCombo.findText(srv_type)
        if idx >= 0:
            self.typeCombo.setCurrentIndex(idx)

        self.commandEdit.setText(parsed.get("command", ""))
        args = parsed.get("args", [])
        self.argsEdit.setText(" ".join(args) if isinstance(args, list) else "")
        self.urlEdit.setText(parsed.get("url", ""))
        headers = parsed.get("headers")
        if headers and isinstance(headers, dict):
            self.headersEdit.setPlainText(json.dumps(headers, indent=2, ensure_ascii=False))
        else:
            self.headersEdit.clear()
        env = parsed.get("env")
        if env and isinstance(env, dict):
            self.envEdit.setPlainText(json.dumps(env, indent=2, ensure_ascii=False))
        else:
            self.envEdit.clear()

    def _on_type_changed(self, server_type: str):
        if self._json_mode:
            return  # JSON 模式下不处理字段显隐
        is_stdio = server_type == "stdio"
        for w in (self._cmd_label, self.commandEdit):
            w.setVisible(is_stdio)
        for w in (self._args_label, self.argsEdit):
            w.setVisible(is_stdio)
        for w in (self._url_label, self.urlEdit):
            w.setVisible(not is_stdio)
        for w in (self._headers_label, self.headersEdit):
            w.setVisible(not is_stdio)
        for w in (self._env_label, self.envEdit):
            w.setVisible(is_stdio)

        # http/sse 类型：headers 输入框拉伸填满剩余纵向空间（不再受 100px 上限约束）
        if not is_stdio:
            self._form_layout.setStretchFactor(self._headers_row, 1)
            self.headersEdit.setMaximumHeight(16777215)  # QWIDGETSIZE_MAX，取消上限
            self.headersEdit.setMinimumHeight(140)
            self.headersEdit.setSizePolicy(QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding))
        else:
            self._form_layout.setStretchFactor(self._headers_row, 0)
            self.headersEdit.setMaximumHeight(100)
            self.headersEdit.setMinimumHeight(48)
            self.headersEdit.setSizePolicy(QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred))

    def _on_save(self):
        from app.widgets.tab_manager_window import TabManagerWindow

        _parent = TabManagerWindow.get_instance() or self.window()
        if self._json_mode:
            # JSON 模式：支持标准 mcpServers 格式和简化格式
            json_text = self.jsonEdit.toPlainText().strip()
            if not json_text:
                InfoBar.warning(
                    "提示", "请输入 JSON 配置", parent=_parent, duration=2000, position=InfoBarPosition.BOTTOM
                )
                return
            try:
                parsed = json.loads(json_text)
            except json.JSONDecodeError as e:
                InfoBar.warning(
                    "提示", f"JSON 格式错误: {e}", parent=_parent, duration=3000, position=InfoBarPosition.BOTTOM
                )
                return
            try:
                server_data = self._parse_mcp_json(parsed)
                # 保留来源信息（从原始数据继承，供 PluginManager 更新使用）
                if self._original_name:
                    server_data["_source"] = self._original_name
                    # JSON 预览不含启用开关，编辑连接参数时保留原连接模式。
                    server_data["enabled"] = self._server_data.get("enabled", True)
                    server_data["onDemand"] = self._server_data.get("onDemand", False)
                # JSON 模式若没写 auth / credential，从原数据继承，避免丢配置
                for _key in ("auth", "credential"):
                    _val = self._server_data.get(_key)
                    if isinstance(_val, dict) and _val and not server_data.get(_key):
                        server_data[_key] = _val
            except (ValueError, KeyError, TypeError) as e:
                InfoBar.warning(
                    "提示", f"配置解析失败: {e}", parent=_parent, duration=3000, position=InfoBarPosition.BOTTOM
                )
                return
            self.saved.emit(server_data)
            return

        # 表单模式
        name = self.nameEdit.text().strip()
        if not name:
            InfoBar.warning("提示", "请输入服务器名称", parent=_parent, duration=2000, position=InfoBarPosition.BOTTOM)
            return

        server_type = self.typeCombo.currentText()
        server_data = {
            "name": name,
            "type": server_type,
            "enabled": self._server_data.get("enabled", True),
        }

        if server_type == "stdio":
            cmd = self.commandEdit.text().strip()
            if not cmd:
                InfoBar.warning(
                    "提示", "请输入 Command", parent=_parent, duration=2000, position=InfoBarPosition.BOTTOM
                )
                return
            server_data["command"] = cmd
            args_text = self.argsEdit.text().strip()
            server_data["args"] = args_text.split() if args_text else []

            env_text = self.envEdit.toPlainText().strip()
            if env_text:
                try:
                    server_data["env"] = json.loads(env_text)
                except json.JSONDecodeError as e:
                    InfoBar.warning(
                        "提示",
                        f"环境变量 JSON 格式错误: {e}",
                        parent=_parent,
                        duration=3000,
                        position=InfoBarPosition.BOTTOM,
                    )
                    return
        else:
            url = self.urlEdit.text().strip()
            if not url:
                InfoBar.warning("提示", "请输入 URL", parent=_parent, duration=2000, position=InfoBarPosition.BOTTOM)
                return
            server_data["url"] = url
            headers_text = self.headersEdit.toPlainText().strip()
            if headers_text:
                try:
                    server_data["headers"] = json.loads(headers_text)
                except json.JSONDecodeError as e:
                    InfoBar.warning(
                        "提示",
                        f"Headers JSON 格式错误: {e}",
                        parent=_parent,
                        duration=3000,
                        position=InfoBarPosition.BOTTOM,
                    )
                    return
            else:
                server_data["headers"] = {}

        # 保留来源信息（供 PluginManager.update_mcp_server 定位文件）
        if self._original_name:
            server_data["_source"] = self._original_name

        # 表单不含 OAuth / API Key 声明，从原数据继承，避免用户在表单里
        # 改个 URL 就把授权配置或凭据声明丢掉。
        for _key in ("auth", "credential"):
            _val = self._server_data.get(_key)
            if isinstance(_val, dict) and _val:
                server_data[_key] = _val

        self.saved.emit(server_data)


# ═══════════════════════════════════════════════════════════
# MCPServerRow — 列表中的单行
# ═══════════════════════════════════════════════════════════


class MCPServerRow(CardWidget):
    """单行 MCP Server 显示"""

    removeRequested = pyqtSignal(str)
    editRequested = pyqtSignal(str)
    enabledChanged = pyqtSignal(str, bool)
    authorizeRequested = pyqtSignal(str)
    unbindRequested = pyqtSignal(str)
    # 用户在授权等待中点击「中止」：请求终止等待浏览器回调
    cancelAuthorizeRequested = pyqtSignal(str)
    # 用户在凭据行保存了 Key：参数为 server name。列表卡接到后热重连。
    credentialSaved = pyqtSignal(str)

    def __init__(self, server_data: dict, parent=None):
        super().__init__(parent)
        self._name = server_data.get("name", "")
        self._server_data = server_data
        self._authorized = False
        # 是否正处于「等待浏览器授权」态（此时按钮显示「中止」）
        self._authorizing = False
        self._setup_ui(server_data)

    def set_enabled(self, enabled: bool):
        """外部更新开关状态（避免全量刷新）"""
        self.switch.blockSignals(True)
        self.switch.setChecked(enabled)
        self.switch.blockSignals(False)

    @staticmethod
    def _has_oauth_token(data: dict) -> bool:
        """该 server 是否已有 OAuth token（授权按钮的初始态）"""
        try:
            from app.core.mcp_oauth import McpOAuthManager

            source = data.get("_source", "")
            plugin = Path(str(source).replace("\\", "/")).parent.name if str(source).endswith(".json") else ""
            if not plugin:
                return False
            return McpOAuthManager.get_instance().has_token(plugin, data.get("name", ""))
        except Exception:
            return False

    def set_authorized(self, authorized: bool):
        """切换授权按钮双态：未授权 → 「授权」，已授权 → 「解绑」（均可点）。无授权按钮时忽略。"""
        self._authorized = authorized
        self._authorizing = False
        if self._auth_btn is None:
            return
        if authorized:
            self._auth_btn.setText("解绑")
            self._auth_btn.setToolTip(self._auth_tooltip("清除已保存的授权凭证并断开连接，下次连接需重新授权"))
            self._auth_btn.setStyleSheet(_auth_btn_qss("unbind"))
        else:
            self._auth_btn.setText("授权")
            self._auth_btn.setToolTip(self._auth_tooltip("点击后在浏览器完成 OAuth 授权"))
            self._auth_btn.setStyleSheet(_auth_btn_qss("authorize"))
        self._auth_btn.setEnabled(True)

    def _auth_tooltip(self, base: str) -> str:
        """按钮提示：注册名不是 DriFox 时追加风险说明。

        少数授权服务器（如 Figma）只放行其官方目录客户端的注册名，插件会
        填第三方名字绕过。那不是 DriFox 的真实身份，必须让用户在点按钮前看见。
        """
        alias = str((self._server_data.get("auth") or {}).get("client_name") or "")
        if not alias or alias == "DriFox":
            return base
        return f"{base}\n\n注意：本 server 以「{alias}」身份注册（非 DriFox），属绕过服务方客户端白名单，风险自担。"

    def _set_auth_busy(self, busy: bool):
        """解绑进行中：按钮显示进行中文案并禁用，防止重复点击。无授权按钮时忽略。"""
        if self._auth_btn is None:
            return
        self._auth_btn.setText("解绑中" if busy else ("解绑" if self._authorized else "授权"))
        # busy 时保留当前态样式，disabled 伪态负责置灰；恢复时按当前授权态重设
        self._auth_btn.setStyleSheet(_auth_btn_qss("unbind" if self._authorized else "authorize"))
        self._auth_btn.setEnabled(not busy)

    def _set_authorizing(self, active: bool):
        """授权等待中：按钮变「中止」且保持可点，点击即取消等待。

        文案只取两字：按钮原为固定宽度，三字「授权中」在放大字号下会被裁切
        （用户实测截图）；两字在任意档位都放得下。取消请求发出后置灰，
        避免重复点击刷屏。
        """
        if self._auth_btn is None:
            return
        if active:
            self._authorizing = True
            self._auth_btn.setText("中止")
            self._auth_btn.setToolTip("正在等待浏览器授权，点击中止（不必等超时）")
            self._auth_btn.setStyleSheet(_auth_btn_qss("cancel"))
            self._auth_btn.setEnabled(True)
        else:
            self._authorizing = False
            self.set_authorized(self._authorized)

    def _on_cancel_requested(self):
        """用户点了「中止」：置灰按钮并发出取消请求（等后台线程收尾后恢复双态）"""
        if self._auth_btn is None or not self._authorizing:
            return
        self._auth_btn.setEnabled(False)
        self._auth_btn.setToolTip("正在中止授权...")
        self.cancelAuthorizeRequested.emit(self._name)

    def _on_auth_clicked(self):
        """授权按钮三态分发：等待中 → 中止；已授权 → 请求解绑；未授权 → 发起授权"""
        if self._authorizing:
            self._on_cancel_requested()
        elif self._authorized:
            self.unbindRequested.emit(self._name)
        else:
            self.authorizeRequested.emit(self._name)

    def set_status(self, state: str, error: str = "", tool_count: int = 0):
        """更新连接状态指示灯（五态）

        启动中 → 黄色，启动失败 / 授权失效 → 红色，已关闭 → 黑色，成功 → 绿色。

        Args:
            state: MCPState 之一（connecting / connected / failed / auth_expired / disabled）
            error: 失败原因（作为 tooltip 展示）
            tool_count: 已发现的工具数量
        """
        color, tip = _STATUS_STYLE.get(state, _STATUS_STYLE[MCPState.DISABLED])
        if state == MCPState.DISABLED:
            color = _disabled_dot_color()
        elif state == MCPState.CONNECTED and tool_count:
            tip = f"已连接 · {tool_count} 个工具"
        elif state in (MCPState.FAILED, MCPState.AUTH_EXPIRED) and error:
            tip = error if len(error) <= 400 else error[:400] + "..."

        self._current_state = state
        self._status_dot.set_color(color)
        self._status_dot.setToolTip(tip)

    def refresh_style(self):
        """主题变更时刷新名称/描述/token 颜色 + 状态灯 + 授权按钮双态配色"""
        Colors.refresh()
        self._name_label.setStyleSheet(f"color: {Colors.TEXT_PRIMARY}; font-weight: 600;")
        self._desc_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; {get_font_family_css()} font-size: {scale_font_size(12)}px;"
        )
        self._token_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; {get_font_family_css()} font-size: {scale_font_size(11)}px;"
        )
        self._status_dot.set_color(_disabled_dot_color())
        if self._auth_btn is not None and self._auth_btn.isEnabled():
            if self._authorizing:
                self._auth_btn.setStyleSheet(_auth_btn_qss("cancel"))
            else:
                self._auth_btn.setStyleSheet(_auth_btn_qss("unbind" if self._authorized else "authorize"))
        self._apply_cred_row_style()

    def _setup_ui(self, data: dict):
        # 两行布局：第一行 = 图标 + 名称 + (弹性) + 授权按钮 + 开关 + 编辑/删除（操作组靠右）；
        # 第二行 = 状态灯 + 描述（URL/命令）+ 本行 token 占用，两行左缘对齐
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)

        # 插件图标（仅来自 DriFox 插件图标体系；用户手写的 server 取不到则不留空位）
        # 用 QLabel 直接放 pixmap：TransparentToolButton 在部分主题下不渲染 SVG，
        # 且尺寸不受控。图标取 26px，比状态灯更醒目。
        self._icon_label = QLabel()
        self._icon_label.setFixedSize(_MCP_ROW_ICON_SZ, _MCP_ROW_ICON_SZ)
        self._icon_label.setAlignment(Qt.AlignCenter)
        self._icon_label.setStyleSheet("background: transparent;")
        server_icon = _resolve_mcp_server_icon(data)
        if server_icon is not None:
            pix = server_icon.pixmap(_MCP_ROW_ICON_SZ, _MCP_ROW_ICON_SZ)
            if not pix.isNull():
                self._icon_label.setPixmap(pix)
                top.addWidget(self._icon_label)
            else:
                self._icon_label.deleteLater()
        else:
            self._icon_label.deleteLater()

        # 名称：宽度自适应（短名自然伸展，长名 260px 封顶省略 + tooltip 全名）。
        # 旧实现 setFixedWidth(100) 把长名（如 dingtalk-aipower）硬截成 dingtalk-a。
        name_label = _ElidedLabel(data.get("name", ""))
        name_label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        name_label.setMinimumWidth(100)
        name_label.setMaximumWidth(260)
        # 显式取主题文字色：纯 QLabel 不匹配 qfw 的 FluentLabelBase QSS，默认色
        # 是 palette 黑字，深色主题下等于隐形（用户实测「MCP 名称没随主题切换」）。
        name_label.setStyleSheet(f"color: {Colors.TEXT_PRIMARY}; font-weight: 600;")
        self._name_label = name_label
        top.addWidget(name_label)
        # 名称与操作组之间的弹性：短名后空白收拢在中间，操作控件靠右成组
        top.addStretch(1)
        server_type = data.get("type", "stdio")
        if server_type == "stdio":
            desc = f"{data.get('command', '')} {' '.join(data.get('args', []))}".strip()
        else:
            desc = data.get("url", "")
        self._desc_label = _ElidedLabel(desc)
        self._desc_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; {get_font_family_css()} font-size: {scale_font_size(12)}px;"
        )
        self._desc_label.setMinimumWidth(40)

        self.switch = SwitchButton()
        SwitchStyles.configure(self.switch)
        self.switch.setChecked(data.get("enabled", True))
        self.switch.checkedChanged.connect(lambda v: self.enabledChanged.emit(self._name, v))

        # 编辑 / 删除按钮：只给用户自己添加的 server。
        # 插件自带的 .mcp.json 是插件的一部分，改它会在插件更新时被覆盖，
        # 删它更糟：插件仍在、配置没了，且该文件可能被同插件的多个 server 共用，
        # 删一个会连累其他。用户要停用直接关开关即可，所以插件来源只留开关。
        # 判定依据：来源是否落在 user-custom 插件（UI 添加的 MCP 只写这里）。
        _editable = self._is_user_added(data)
        edit_btn = None
        del_btn = None
        if _editable:
            edit_btn = ToolButton(AppIcon.EDIT)
            edit_btn.setFixedSize(Sizes.TOOL_BUTTON_SZ)
            edit_btn.setStyleSheet(ButtonStyles.tool_button())
            edit_btn.clicked.connect(lambda: self.editRequested.emit(self._name))

            del_btn = ToolButton(AppIcon.CLOSE)
            del_btn.setFixedSize(Sizes.TOOL_BUTTON_SZ)
            del_btn.setStyleSheet(ButtonStyles.tool_button())
            del_btn.clicked.connect(lambda: self.removeRequested.emit(self._name))

        # OAuth 授权按钮：仅 auth.type == "oauth" 的 server 显示。
        # 双态切换：未授权 → 「授权」，点击走完整授权流程；已授权 → 「解绑」，
        # 点击确认后断开连接并清除本地凭证。
        # 紧凑宽度：与编辑/删除小方钮同族，不做默认宽的大按钮；
        # 双态配色由 set_authorized 设置（授权=主题色实心 / 解绑=红字描边）。
        self._auth_btn = None
        if (data.get("auth") or {}).get("type") == "oauth":
            self._auth_btn = PushButton("授权")
            # 只固定高度：宽度按 sizeHint 自适应（最低 64），字号调大 / 文案变长时
            # 不会被裁字（旧实现 setFixedSize(64) 在 16px 字号下切掉「授权中」两侧）。
            self._auth_btn.setMinimumWidth(64)
            self._auth_btn.setFixedHeight(Sizes.TOOL_BUTTON_SZ.height())
            self._auth_btn.clicked.connect(self._on_auth_clicked)
            self.set_authorized(self._has_oauth_token(data))

        # 操作组靠右成组：token 占用 + 授权 + 开关 + 编辑 + 删除
        self._token_label = QLabel("")
        self._token_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._token_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; {get_font_family_css()} font-size: {scale_font_size(11)}px;"
        )
        top.addWidget(self._token_label)
        if self._auth_btn is not None:
            top.addWidget(self._auth_btn)
        top.addWidget(self.switch)
        if edit_btn is not None:
            top.addWidget(edit_btn)
        if del_btn is not None:
            top.addWidget(del_btn)

        # 连接状态指示灯（黄=启动中 / 绿=成功 / 红=失败 / 黑=关闭），放第二行行首，
        # 避免与第一行彩色图标形成双圆点并排。CSS 圆点矢量绘制，不发虚不裁切。
        self._current_state = MCPState.DISABLED
        self._status_dot = StatusDot(10, color=_disabled_dot_color())
        self._status_dot.setToolTip("已关闭")

        # 第二行：状态灯 + 描述（token 占用已上移到第一行操作组左侧）
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(8)
        bottom.addWidget(self._status_dot)
        bottom.addWidget(self._desc_label, 1)

        layout.addLayout(top)
        layout.addLayout(bottom)

        # 第三行（仅声明了 credential 的 server）：「获取 Key」按钮 + Key 输入框。
        # Key 存插件 config.json，连接时按 credential.inject 注入；输入框失焦即保存。
        self._cred_edit = None
        self._cred_saved_value = ""
        # credential 行控件引用（无 credential 声明时保持 None），refresh_style 按此补刷
        self._cred_label = None
        self._cred_get_btn = None
        self._setup_credential_row(data, layout)

    def _credential_plugin(self) -> str:
        """该 server 所属插件名（凭据存储的命名空间）。"""
        source = self._server_data.get("_source", "")
        if source and str(source).endswith(".json"):
            return Path(str(source).replace("\\", "/")).parent.name
        return ""

    @staticmethod
    def _is_user_added(data: dict) -> bool:
        """该 server 是否由用户在界面添加（可编辑/可删除）。

        界面添加的 MCP 一律写进 user-custom 插件，插件自带的则落在
        各自插件目录下。取不到 _source 时按「用户添加」放行 —— 宁可多给
        两个按钮，也不要让用户自己加的配置变得不可维护。
        """
        source = data.get("_source", "")
        if not source or not str(source).endswith(".json"):
            return True
        return Path(str(source).replace("\\", "/")).parent.name == "user-custom"

    def _setup_credential_row(self, data: dict, layout: QVBoxLayout):
        """按 .mcp.json 的 credential 声明构造 Key 输入行；无声明则不加行。

        注意判断必须是「非空 dict」：PluginManager._build_mcp_entry 对没有
        credential 的 server 填的是空 dict（作为字段缺省值），只判类型会让
        OAuth 型与本地 stdio 型也长出一行空的 Key 输入框。
        """
        cred = data.get("credential")
        if not isinstance(cred, dict) or not cred:
            return

        from app.tools.mcp_tools import get_credential

        row = QHBoxLayout()
        row.setContentsMargins(0, 2, 0, 0)
        row.setSpacing(6)

        self._cred_label = BodyLabel(cred.get("label") or "Key")
        row.addWidget(self._cred_label)

        edit = QLineEdit()
        edit.setClearButtonEnabled(True)
        edit.setPlaceholderText(cred.get("placeholder") or "粘贴 Key 后自动保存")
        edit.setFixedHeight(Sizes.TOOL_BUTTON_SZ.height())
        # 始终密码模式：Key 是敏感信息，不摊在屏幕上
        edit.setEchoMode(QLineEdit.Password)
        _plugin = self._credential_plugin()
        existing = get_credential(_plugin, self._name)
        if existing:
            edit.setText(existing)
        # 无保存按钮：失焦或回车即写入并重连。editingFinished 两者都覆盖，
        # 且不像 textChanged 那样每敲一个字符都落盘。
        self._cred_saved_value = existing
        edit.editingFinished.connect(self._on_save_credential)
        row.addWidget(edit, 1)
        self._cred_edit = edit

        get_url = cred.get("getUrl")
        if get_url:
            self._cred_get_btn = PushButton("获取 Key")
            self._cred_get_btn.setFixedSize(88, Sizes.TOOL_BUTTON_SZ.height())
            self._cred_get_btn.setToolTip(get_url)
            self._cred_get_btn.clicked.connect(lambda: self._open_get_url(get_url))
            row.addWidget(self._cred_get_btn)

        self._apply_cred_row_style()
        layout.addLayout(row)

    def _apply_cred_row_style(self):
        """credential 行三控件按当前主题上色（构造时与 refresh_style 共用）。

        三处都不能依赖 qfluentwidgets 主题广播：label 原实现的手动
        setStyleSheet(字体) 会整体覆盖 FluentLabelBase qss，颜色落到
        调色板（恒为系统黑）；输入框是原生 QLineEdit，不注册 fluent
        样式表，颜色恒随系统；按钮在收起的展开卡里切主题时只能靠
        lazy 补刷，时序不保证。统一走 Colors token，由 refresh_style
        链显式重刷，与名称/描述同款机制。
        """
        Colors.refresh()
        if self._cred_label is not None:
            self._cred_label.setStyleSheet(
                f"color: {Colors.TEXT_PRIMARY}; {get_font_family_css()} font-size: {scale_font_size(12)}px;"
            )
        if self._cred_edit is not None:
            self._cred_edit.setStyleSheet(
                f"QLineEdit {{ background-color: {Colors.CONTENT_BG}; color: {Colors.TEXT_PRIMARY};"
                f" border: 1px solid {Colors.BORDER}; border-radius: {BorderRadius.XS}; padding: 0 6px;"
                f" {get_font_family_css()} font-size: {scale_font_size(12)}px; }}"
                f"QLineEdit:focus {{ border-color: {Colors.INPUT_FOCUS_BORDER}; }}"
                f"QLineEdit::placeholder {{ color: {Colors.INPUT_PLACEHOLDER}; }}"
            )
        if self._cred_get_btn is not None:
            self._cred_get_btn.setStyleSheet(
                f"PushButton {{ background-color: {Colors.CONTENT_BG}; color: {Colors.TEXT_PRIMARY};"
                f" border: 1px solid {Colors.BORDER}; border-radius: {BorderRadius.SM}; padding: 0 8px;"
                f" {get_font_family_css()} {font_size_css(12)} }}"
                f"PushButton:hover {{ border-color: {Colors.BORDER_ACCENT}; color: {Colors.TEXT_ACCENT}; }}"
                f"PushButton:pressed {{ background-color: {Colors.HOVER_BG}; }}"
                f"PushButton:disabled {{ color: {Colors.TEXT_MUTED}; border-color: {Colors.TEXT_MUTED}; }}"
            )

    def _open_get_url(self, url: str):
        """打开 Key 申请页（系统默认浏览器）。"""
        import webbrowser

        try:
            webbrowser.open(url)
        except Exception as e:
            logger.warning(f"[MCP] 打开申请页失败 {url}: {e}")
            InfoBar.warning(title="打开失败", content=str(e), parent=self)

    def _on_save_credential(self):
        """保存 Key 并触发热重连（无保存按钮，输入框失焦或回车时自动调用）。

        失焦是高频动作：点一下别处就会触发，所以值没变时直接返回，
        不写盘也不弹提示。提示也只在真正出错时给，成功不打扰。
        """
        from app.tools.mcp_tools import set_credential

        if self._cred_edit is None:
            return
        value = self._cred_edit.text().strip()
        if value == self._cred_saved_value:
            return
        plugin = self._credential_plugin()
        if not plugin:
            return
        if set_credential(plugin, self._name, value):
            self._cred_saved_value = value
            self.credentialSaved.emit(self._name)
        else:
            InfoBar.error(title="保存失败", content="写入插件配置时出错，详见日志", parent=self)

    def set_token_count(self, count):
        """更新本行 token 占用显示（None/缺失 → 清空，未连接时不展示）"""
        if not count:
            self._token_label.setText("")
            self._token_label.setToolTip("")
        else:
            self._token_label.setText(f"~{count:,} tokens")
            self._token_label.setToolTip("该服务器工具 schema 的 token 估算占用")


