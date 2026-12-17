# -*- coding: utf-8 -*-
"""模型能力声明编辑弹窗（P1-9 声明层 UI）。

在「服务商 → 编辑 → 模型列表」每行的齿轮按钮打开，编辑该模型的六项能力声明：

    声明_上下文长度 / 声明_最大输出 / 声明_支持图像 /
    声明_支持思考 / 声明_思考参数 / 声明_思考强度

语义（与 ``model_capabilities.resolve_model_capabilities`` 的 L0 层一致）：
留空 = 未声明，走自动链（插件 per-model 声明 → models.dev → 硬编码 → family
→ 默认）。每个字段右侧标出「自动值 + 来源」，让用户看清自己覆盖的是什么。

另有一行「接口入口」：模型级协议路由（自动 / 已注册协议插件，
Responses API 由 system-transports 插件枚举，不在 UI 层内置），
与六键同表落盘（``LLM.ModelOverrides`` 同条目），发送链 chat_worker 单点消费。
模型参数卡不渲染该键（PARAM_SCHEMA.hide_in_card），这里是唯一编辑入口。

弹窗只负责编辑与校验，落盘由调用方（模型列表编辑器）写 ``LLM.ModelOverrides``。
"""

from typing import Any, Dict, Tuple

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QHBoxLayout, QPushButton, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, ComboBox, LineEdit, MaskDialogBase, PrimaryPushButton, PushButton

from app.utils.design_tokens import Colors, font_size_css
from app.utils.utils import get_font_family_css

# 三态字段选项：(显示文案, 落盘值)；None = 不声明
_TRI_STATE = (("自动", None), ("是", True), ("否", False))
# 思考参数字段选项（与 MODEL_CAPABILITIES.thinking_param 取值一致）
# 思考档位的标准顺序（自定义值排在后面）；用于标签自动排序
_EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
# 思考参数字段选项（与 MODEL_CAPABILITIES.thinking_param 取值一致）
_THINKING_PARAM = (
    ("自动", None),
    ("thinking", "thinking"),
    ("thinking_budget", "thinking_budget"),
    ("reasoning_effort", "reasoning_effort"),
)

# 自动链生效层 → 展示文案（与模型列表共用同一口径）
from app.core.modelmeta.model_declarations import describe_source

_DECL_KEYS = {
    "context": "声明_上下文长度",
    "max_output": "声明_最大输出",
    "vision": "声明_支持图像",
    "thinking": "声明_支持思考",
    "thinking_param": "声明_思考参数",
    "effort": "声明_思考强度",
}


def _fmt_limit(value: Any) -> str:
    """上下文/输出上限 → 紧凑显示（1024K 而非 1048576）"""
    try:
        num = int(value)
    except (TypeError, ValueError):
        return "未知"
    if num <= 0:
        return "未知"
    if num >= 1000:
        return f"{num // 1000}K"
    return str(num)


def _fmt_bool(value: Any) -> str:
    if value is True:
        return "是"
    if value is False:
        return "否"
    return "未知"


def _fmt_effort(values: Any) -> str:
    if isinstance(values, (list, tuple)) and values:
        return "/".join(str(v) for v in values)
    return "未知"


class ModelCapabilityEditDialog(MaskDialogBase):
    """单模型能力声明编辑弹窗。

    Usage::

        dialog = ModelCapabilityEditDialog("hy4-preview", "CodeBuddy", parent=self.window())
        dialog.exec_()
        if dialog.saved:
            declared = dialog.declared   # 只含已声明键；空 dict = 全部自动
    """

    DEFAULT_WIDTH = 560
    MIN_HEIGHT = 320

    def __init__(self, model_name: str, provider_name: str = "", parent=None):
        super().__init__(parent)
        self.model_name = str(model_name or "")
        self.provider_name = str(provider_name or "")
        self.saved = False
        self.declared: Dict[str, Any] = {}
        # 接口入口手选值（"" = 自动）；保存时由调用方写 ModelOverrides
        self.protocol_entry = ""
        self._auto: Dict[str, Any] = {}
        self._sources: Dict[str, Any] = {}
        self._load_auto_caps()
        self._init_ui()

    # ── 数据 ───────────────────────────────────────────────

    def _load_auto_caps(self):
        """查自动链生效值 + 来源（不含声明层，供占位提示）"""
        try:
            from app.core.modelmeta.model_capabilities import resolve_model_capabilities

            sources: Dict[str, Any] = {}
            cfg = {"模型名称": self.model_name, "provider_name": self.provider_name}
            self._auto = resolve_model_capabilities(cfg, self.provider_name, sources) or {}
            self._sources = sources
        except Exception:
            self._auto = {}
            self._sources = {}

    def _load_declared(self):
        """读当前已保存的声明（来自 ModelOverrides）"""
        try:
            from app.core.modelmeta.model_declarations import read_declarations
            from app.utils.config import Settings

            overrides = Settings.llm_model_overrides.value or {}
            return read_declarations(overrides, self.provider_name, self.model_name)
        except Exception:
            return {}

    def _load_protocol_entry(self) -> str:
        """读当前已保存的接口入口（来自 ModelOverrides 同条目；"" = 自动）。

        存量值 ``responses``（插件化前内置项的落盘格式）归一为
        ``transport:openai_responses`` 显示与保存；消费端
        protocol_dispatch 对旧值的映射保留不动，落盘不用改数据。
        """
        try:
            from app.core.modelmeta.model_declarations import read_protocol_entry
            from app.utils.config import Settings

            overrides = Settings.llm_model_overrides.value or {}
            saved = read_protocol_entry(overrides, self.provider_name, self.model_name)
        except Exception:
            return ""
        if saved == "responses":
            from app.core.workers.protocol_dispatch import RESPONSES_TRANSPORT_ID

            saved = f"transport:{RESPONSES_TRANSPORT_ID}"
        return saved

    def _protocol_options(self) -> Tuple:
        """接口入口选项：自动 / 已注册协议插件（实时枚举，不缓存）。

        Responses API 已插件化（Phase 3），不再内置固定项——内置
        ("Responses API", "responses") 与插件 openai_responses 在消费端
        完全等价，同时出现会让下拉出现两个同名项（2026-11-08 用户报告）。
        """
        options = [("自动", "")]
        try:
            from app.plugins.registries.transport_registry import TransportRegistry

            for tid, transport in TransportRegistry.get_instance().transports().items():
                options.append((getattr(transport, "display_name", None) or tid, f"transport:{tid}"))
        except Exception:
            pass
        return tuple(options)

    def _source_text(self, field: str) -> str:
        """字段来源提示文案：自动值 + 生效层"""
        source = self._sources.get(field)
        if source is None:
            return ""
        label = describe_source(source) or str(source)
        return f"自动: {label}"

    # ── UI ─────────────────────────────────────────────────

    def _init_ui(self):
        Colors.refresh()
        self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
        self.setClosableOnMaskClicked(True)
        self.setDraggable(True)
        self.setMaskColor(QColor(0, 0, 0, 76))

        self.widget.setObjectName("capabilityDialogWidget")
        self.widget.setStyleSheet(f"""
            #capabilityDialogWidget {{
                background-color: {Colors.CONTENT_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
            }}
        """)

        layout = QVBoxLayout(self.widget)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(10)

        title = BodyLabel(self.widget)
        title.setText(f"模型能力：{self.model_name}")
        title.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(16)}; font-weight: 600;"
        )
        layout.addWidget(title)

        hint = BodyLabel(self.widget)
        hint.setText(f"供应商: {self.provider_name or '未指定'} · 留空 = 跟随自动识别，括号内为当前自动值")
        hint.setWordWrap(True)
        hint.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(11)};"
        )
        layout.addWidget(hint)
        layout.addSpacing(4)

        declared = self._load_declared()

        # 接口入口：模型级协议路由（自动 / Responses API / 已注册协议插件）。
        # 与六键同表落盘，chat_worker._resolve_use_responses 单点消费。
        _saved_protocol = self._load_protocol_entry()
        sec = layout
        self.protocol_combo = self._add_choice_row(
            sec,
            "接口入口",
            "protocol_entry",
            self._protocol_options(),
            _saved_protocol or None,
            "自动（按模型名判定）",
        )
        if _saved_protocol and self.protocol_combo.findData(_saved_protocol) < 0:
            # 手选的协议插件被禁用/卸载：保留原值单独成项，避免下次保存
            # 静默回退「自动」把用户的配置改掉
            self.protocol_combo.addItem(f"{_saved_protocol}（未注册）", userData=_saved_protocol)
            self.protocol_combo.setCurrentIndex(self.protocol_combo.count() - 1)
        layout.addSpacing(2)

        layout.addSpacing(6)
        sec = layout
        # 上下文长度 / 最大输出：整数输入，空 = 自动
        self.context_edit = self._add_int_row(
            sec,
            "上下文长度",
            "context",
            declared.get(_DECL_KEYS["context"]),
            _fmt_limit(self._auto.get("context_limit")),
        )
        self.max_output_edit = self._add_int_row(
            sec,
            "最大输出",
            "max_output_tokens",
            declared.get(_DECL_KEYS["max_output"]),
            _fmt_limit(self._auto.get("max_output_tokens")),
        )
        # 支持多模态 / 支持思考：三态
        layout.addSpacing(6)
        sec = layout
        self.vision_combo = self._add_choice_row(
            sec,
            "支持多模态",
            "supports_vision",
            _TRI_STATE,
            declared.get(_DECL_KEYS["vision"]),
            _fmt_bool(self._auto.get("supports_vision")),
        )
        self.thinking_combo = self._add_choice_row(
            sec,
            "支持思考",
            "supports_thinking",
            _TRI_STATE,
            declared.get(_DECL_KEYS["thinking"]),
            _fmt_bool(self._auto.get("supports_thinking")),
        )
        # 思考参数字段：决定请求体带哪个字段
        layout.addSpacing(6)
        sec = layout
        self.param_combo = self._add_choice_row(
            sec,
            "思考参数字段",
            "thinking_param",
            _THINKING_PARAM,
            declared.get(_DECL_KEYS["thinking_param"]),
            str(self._auto.get("thinking_param") or "未知"),
        )
        # 思考强度等级：逗号分隔文本，可一键填入自动值
        self.effort_edit = self._add_effort_row(
            sec,
            _fmt_effort(self._auto.get("reasoning_effort_values")),
        )

        layout.addSpacing(6)
        self.error_label = BodyLabel(self.widget)
        self.error_label.setText("")
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(
            f"color: {Colors.ERROR}; background: transparent; {get_font_family_css()} {font_size_css(11)};"
        )
        self.error_label.setVisible(False)
        layout.addWidget(self.error_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        reset_btn = PushButton("全部重置为自动", self.widget)
        reset_btn.setCursor(Qt.PointingHandCursor)
        reset_btn.setStyleSheet(f"""
            PushButton {{
                background-color: transparent;
                color: {Colors.TEXT_MUTED};
                border: 1px solid {Colors.BORDER};
                border-radius: 6px;
                padding: 4px 14px;
                {font_size_css(12)}
            }}
            PushButton:hover {{
                background-color: {Colors.HOVER_BG};
                color: {Colors.TEXT_PRIMARY};
            }}
        """)
        reset_btn.clicked.connect(self._on_reset)
        btn_row.addWidget(reset_btn)
        btn_row.addStretch(1)

        cancel_btn = PushButton("取消", self.widget)
        cancel_btn.setStyleSheet(f"""
            PushButton {{
                background-color: {Colors.CARD_BG.format(alpha=180)};
                color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER};
                border-radius: 6px;
                padding: 4px 20px;
                {font_size_css(12)}
            }}
            PushButton:hover {{
                background-color: {Colors.HOVER_BG};
                border-color: {Colors.BORDER_ACCENT};
            }}
        """)
        cancel_btn.clicked.connect(self.close)
        btn_row.addWidget(cancel_btn)

        save_btn = PrimaryPushButton("保存", self.widget)
        save_btn.setStyleSheet(f"""
            PrimaryPushButton {{
                background-color: {Colors.INFO};
                color: white;
                border: none;
                border-radius: 6px;
                padding: 4px 20px;
                {font_size_css(12)}
            }}
            PrimaryPushButton:hover {{
                background-color: {Colors.SEND_BTN_END};
            }}
        """)
        save_btn.clicked.connect(self._on_save)
        self.save_btn = save_btn
        btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

        # MaskDialogBase 会把 widget 拉伸到全屏 → 摘出来按内容定尺寸并居中
        self.layout().removeWidget(self.widget)
        self.widget.setParent(self)
        self.widget.setMinimumWidth(self.DEFAULT_WIDTH)
        self.widget.setMaximumWidth(self.DEFAULT_WIDTH + 120)
        self.widget.setMinimumHeight(self.MIN_HEIGHT)
        self.widget.adjustSize()
        self._center_widget()

    def _add_int_row(self, layout, label: str, field: str, current, auto_text: str):
        """整数输入行（上下文长度 / 最大输出）；返回输入框"""
        return self._add_row(layout, label, field, LineEdit(self.widget), current, auto_text)

    def _add_text_row(self, layout, label: str, field: str, current, auto_text: str):
        """自由文本输入行（思考强度等级）；返回输入框"""
        return self._add_row(layout, label, field, LineEdit(self.widget), current, auto_text, is_text=True)

    def _add_effort_row(self, layout, auto_text: str):
        """思考强度：逗号分隔文本 + 一键填入自动值（不许手敲也不强推 chip）"""
        row = QWidget(self.widget)
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(10)

        name = BodyLabel(row)
        name.setText("思考强度等级")
        name.setFixedWidth(128)
        name.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        name.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(12)};"
        )
        lay.addWidget(name)

        edit = LineEdit(row)
        edit.setPlaceholderText(f"自动（当前 {auto_text}）")
        edit.setToolTip(f"当前自动值：{auto_text}；留空 = 自动")
        edit.setFixedHeight(30)
        edit.setStyleSheet(f"""
            LineEdit {{
                background-color: {Colors.INPUT_BG_START};
                border: 1px solid {Colors.INPUT_BORDER};
                color: {Colors.INPUT_TEXT};
                padding: 4px 10px;
                border-radius: 6px;
                {get_font_family_css()} {font_size_css(12)}
            }}
            LineEdit:focus {{ border-color: {Colors.INFO}; }}
        """)
        lay.addWidget(edit, 1)

        fill = PushButton("填入自动", row)
        fill.setFixedHeight(30)
        fill.setCursor(Qt.PointingHandCursor)
        fill.setEnabled(bool(auto_text) and auto_text != "未知")
        fill.setStyleSheet(f"""
            PushButton {{
                background-color: transparent;
                color: {Colors.TEXT_SECONDARY};
                border: 1px solid {Colors.BORDER};
                border-radius: 6px;
                padding: 2px 10px;
                {font_size_css(11)}
            }}
            PushButton:hover {{ background-color: {Colors.HOVER_BG}; color: {Colors.TEXT_PRIMARY}; }}
            PushButton:disabled {{ color: {Colors.TEXT_MUTED}; }}
        """)
        fill.clicked.connect(lambda: edit.setText(str(auto_text).replace("/", ", ")))
        lay.addWidget(fill)

        layout.addWidget(row)
        return edit

    def _add_choice_row(self, layout, label: str, field: str, options: Tuple, current, auto_text: str):
        """下拉选项行；返回下拉框"""
        combo = ComboBox(self.widget)
        for text, value in options:
            combo.addItem(text, userData=value)
        idx = 0
        for i, (_text, value) in enumerate(options):
            if current is not None and value == current:
                idx = i
                break
        combo.setCurrentIndex(idx)
        combo.setFixedHeight(32)
        return self._add_row(layout, label, field, combo, current, auto_text)

    def _add_row(
        self, layout, label: str, field: str, control: QWidget, current, auto_text: str, is_text: bool = False
    ):
        """一行：右对齐标签 + 控件 + 来源提示"""
        row = QWidget(self.widget)
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(10)

        name = BodyLabel(row)
        name.setText(label)
        name.setFixedWidth(128)
        name.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        name.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; background: transparent; border: none; "
            f"{get_font_family_css()} {font_size_css(12)};"
        )
        lay.addWidget(name)

        if isinstance(control, LineEdit):
            # 顶部说明已讲「留空 = 自动」，这里只给当前自动值
            control.setPlaceholderText(f"自动（当前 {auto_text}）")
            control.setFixedHeight(32)
            control.setStyleSheet(f"""
                LineEdit {{
                    background-color: {Colors.INPUT_BG_START};
                    border: 1px solid {Colors.INPUT_BORDER};
                    color: {Colors.INPUT_TEXT};
                    padding: 4px 10px;
                    border-radius: 6px;
                    {get_font_family_css()} {font_size_css(12)}
                }}
                LineEdit:focus {{ border-color: {Colors.INFO}; }}
            """)
            if current is not None:
                text = _fmt_effort(current) if is_text else str(current)
                control.setText(text)
        control.setMaximumWidth(320)
        lay.addWidget(control, 1)

        layout.addWidget(row)
        return control

    def _center_widget(self):
        x = max(0, (self.width() - self.widget.width()) // 2)
        y = max(0, (self.height() - self.widget.height()) // 2)
        self.widget.move(x, y)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._center_widget()

    # ── 交互 ───────────────────────────────────────────────

    def _read_int(self, edit: LineEdit, label: str):
        """读整数输入：空 → None（自动）；非法 → 抛 ValueError"""
        text = edit.text().strip()
        if not text:
            return None
        try:
            value = int(text.replace(",", "").replace("_", ""))
        except ValueError:
            raise ValueError(f"{label} 需要填正整数（留空 = 自动）") from None
        if value <= 0:
            raise ValueError(f"{label} 需要填正整数（留空 = 自动）")
        return value

    def _show_error(self, message: str):
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))

    def _on_save(self):
        declared: Dict[str, Any] = {}
        try:
            context = self._read_int(self.context_edit, "上下文长度")
            max_output = self._read_int(self.max_output_edit, "最大输出")
        except ValueError as exc:
            self._show_error(str(exc))
            return
        if context is not None:
            declared[_DECL_KEYS["context"]] = context
        if max_output is not None:
            declared[_DECL_KEYS["max_output"]] = max_output

        vision = self.vision_combo.currentData()
        if vision is not None:
            declared[_DECL_KEYS["vision"]] = bool(vision)

        thinking = self.thinking_combo.currentData()
        if thinking is not None:
            declared[_DECL_KEYS["thinking"]] = bool(thinking)

        thinking_param = self.param_combo.currentData()
        if thinking_param:
            declared[_DECL_KEYS["thinking_param"]] = str(thinking_param)

        effort_text = self.effort_edit.text().strip()
        if effort_text:
            levels = [
                part.strip()
                for part in effort_text.replace("，", ",").replace("/", ",").split(",")
                if part.strip()
            ]
            if levels:
                declared[_DECL_KEYS["effort"]] = levels

        self.declared = declared
        # 接口入口与六键分开返回：语义不同（路由 vs 能力），调用方分别落盘
        self.protocol_entry = str(self.protocol_combo.currentData() or "")
        self.saved = True
        self.accept()

    def _on_reset(self):
        """清空全部声明（回到自动链），可继续修改；点保存才生效"""
        self.protocol_combo.setCurrentIndex(0)
        self.context_edit.clear()
        self.max_output_edit.clear()
        self.vision_combo.setCurrentIndex(0)
        self.thinking_combo.setCurrentIndex(0)
        self.param_combo.setCurrentIndex(0)
        self.effort_edit.clear()
        self._show_error("")

