# -*- coding: utf-8 -*-
"""服务商编辑卡片（Servo 渲染）。

原 ProviderEditCard 是整页 Qt 表单 + QListWidget 模型列表（每行一个 QWidget），
超长模型列表（1000+）时内存与布局开销显著。本卡把表单与模型列表都交给 Servo，
对外保留同名信号与 ``_on_save`` 接口，controller 侧无需改动调用方式。
"""

import threading

from loguru import logger
from PyQt5.QtCore import QTimer, pyqtSignal
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from app.constants import get_merged_provider_models, provider_default_config
from app.plugins.registries.provider_registry import ProviderRegistry
from app.utils.provider_ui_meta import get_auth_type, get_preset_urls
from app.widgets.cards.settings.web_settings_page import SettingsWebPage

_PROVIDER_ICON_CACHE: dict = {}


def _provider_icon_uri(provider_name: str) -> str:
    """服务商图标 → PNG data URI（取不到返回空，网页不渲染图标）"""
    try:
        from qfluentwidgets import isDarkTheme

        key = (provider_name, bool(isDarkTheme()))
    except Exception:  # noqa: BLE001
        key = (provider_name, False)
    if key in _PROVIDER_ICON_CACHE:
        return _PROVIDER_ICON_CACHE[key]
    uri = ""
    try:
        from app.utils.provider_icons import get_provider_icon

        icon = get_provider_icon(provider_name)
        if icon is not None and not icon.isNull():
            import base64

            from PyQt5.QtCore import QBuffer, QIODevice

            pix = icon.pixmap(32, 32)
            if not pix.isNull():
                buf = QBuffer()
                buf.open(QIODevice.WriteOnly)
                if pix.save(buf, "PNG"):
                    uri = "data:image/png;base64," + base64.b64encode(bytes(buf.data())).decode("ascii")
                buf.close()
    except Exception:  # noqa: BLE001
        uri = ""
    _PROVIDER_ICON_CACHE[key] = uri
    return uri


class _EmbeddedProviderSection:
    """嵌入供应商网页时的表单宿主代理（不再创建独立 WebView/页面）。

    统一供应商页把列表、供应商墙与添加/编辑表单放进同一个 SettingsWebPage；
    本代理把表单 schema/值推给该页的 __setProviderForm，其余 JS 推送直接转发。
    """

    def __init__(self, page, form) -> None:
        self._page = page
        self._form = form
        self.schema = None

    @property
    def _view(self):
        return getattr(self._page, "_view", None)

    @property
    def _loading(self) -> bool:
        return bool(getattr(self._page, "_loading", False))

    @property
    def _suspended(self) -> bool:
        return bool(getattr(self._page, "_suspended", False))

    def call_js(self, fn: str, *args) -> None:
        self._page.call_js(fn, *args)

    def push_value(self, key: str, value) -> None:
        self._page.push_value(key, value)

    def refresh_style(self) -> None:
        pass

    def set_schema(self, schema: dict) -> None:
        self.schema = schema
        self._page.call_js("__setProviderForm", self._payload(schema))

    def _payload(self, schema: dict) -> dict:
        form = self._form
        if form.is_new:
            title = f"添加: {form.preset_provider}" if form.preset_provider else "添加供应商"
            back_to = "wall"
        else:
            display = (
                form.provider_info.get("name")
                or form.provider_name
                or form._provider_def_name()
            )
            title = f"编辑: {display}"
            back_to = "list"
        return {
            "title": title,
            "back_to": back_to,
            "back_label": "返回供应商墙" if back_to == "wall" else "返回供应商",
            "sections": schema.get("sections", []),
            "values": form._values(),
        }


class ProviderEditWebCard(QWidget):
    """服务商编辑卡片（WebView 版）"""

    saved = pyqtSignal(str, dict)  # provider_name, provider_info
    closed = pyqtSignal()
    fetchSuccess = pyqtSignal(list)
    fetchFailed = pyqtSignal(str)
    fetchFinished = pyqtSignal(int, bool, object)  # seq, auto, (models, removed, status, error)
    loginSuccess = pyqtSignal(str, str)  # api_key, info
    loginFailed = pyqtSignal(str)

    def __init__(
        self,
        provider_name: str = "",
        provider_info: dict = None,
        is_new: bool = True,
        parent=None,
        preset_provider: str = "",
        embedded_page=None,
    ):
        super().__init__(parent)
        self._disposed = False
        self._embedded_page = embedded_page
        self.provider_name = provider_name
        self.provider_info = (provider_info or {}).copy()
        self.is_new = is_new
        self.preset_provider = str(preset_provider or "")
        self._original_info = (provider_info or {}).copy()
        self._fetched_models = []
        self._filtered_out_models = []
        self._fetch_meta = {}
        self._login_generation = 0
        self._login_running = False
        self._login_cancel = None
        self._caps_cache = {}
        self._fetch_seq = 0
        self._discovery_status = "idle"
        self._discovery_error = ""
        self._last_auto_fetch_sig = ""
        self._auto_fetch_timer = QTimer(self)
        self._auto_fetch_timer.setSingleShot(True)
        self._auto_fetch_timer.timeout.connect(self._run_auto_fetch)
        self._save_flush_token = ""
        self._save_flush_seq = 0
        self._save_flush_timer = QTimer(self)
        self._save_flush_timer.setSingleShot(True)
        self._save_flush_timer.timeout.connect(self._finish_save_after_flush)

        self._init_state()

        if embedded_page is not None:
            self._section = _EmbeddedProviderSection(embedded_page, self)
        else:
            layout = QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
            self._section = SettingsWebPage(
                self._schema(),
                values_provider=self._values,
                writers={"*": self._write_value},
                actions={"*": self._dispatch},
                parent=self,
            )
            layout.addWidget(self._section)

        self.fetchSuccess.connect(self._on_fetch_success)
        self.fetchFailed.connect(self._on_fetch_failed)
        self.fetchFinished.connect(self._on_fetch_finished)
        self.loginSuccess.connect(self._on_login_success)
        self.loginFailed.connect(self._on_login_failed)

    def activate_embedded(self) -> None:
        """内嵌到统一供应商页后：推送当前表单并安排自动探测。"""
        if self._embedded_page is None or self._disposed:
            return
        self._section.set_schema(self._schema())
        self._schedule_auto_fetch(150)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._disposed:
            self._schedule_auto_fetch(150)

    # ── 初始状态 ────────────────────────────────────

    def _init_state(self) -> None:
        if self.is_new:
            if self.preset_provider:
                self._provider_type = self.preset_provider
                from app.widgets.cards.settings.provider_picker_card import preset_provider_summary

                summary = preset_provider_summary(self.preset_provider) or {}
                self.provider_info = {
                    "API_URL": summary.get("API_URL", ""),
                    "API_KEY": self.provider_info.get("API_KEY", ""),
                    "模型名称": summary.get("模型名称", ""),
                    "认证方式": summary.get("认证方式", ""),
                }
                template = dict(self.provider_info)
            else:
                names = ProviderRegistry.get_instance().names()
                self._provider_type = names[0] if names else ""
                template = provider_default_config(self._provider_type) or {}
        else:
            self._provider_type = str(
                self.provider_info.get("provider_name") or self.provider_name or ""
            )
            template = provider_default_config(self.provider_name) or self.provider_info

        self._template = template or {}
        current_model = self.provider_info.get("模型名称", self._template.get("模型名称", ""))
        saved_models = self.provider_info.get("模型列表", [])
        models = list(saved_models) if isinstance(saved_models, list) else []
        if not models:
            merged = get_merged_provider_models()
            key = self._provider_type
            if key in merged:
                models = list(merged[key])
            elif not self.is_new and provider_default_config(self.provider_name) is not None:
                dm = (provider_default_config(self.provider_name) or {}).get("模型名称", "")
                if dm:
                    models = [dm]
        if current_model and current_model not in models:
            models.append(current_model)
        self._models = [str(m) for m in models if m]

        self._form = {
            "provider_type": self._provider_type,
            "config_name": (
                self.provider_info.get("name", "")
                if not self.is_new and "name" in self.provider_info
                else (self._provider_type if self.is_new else self.provider_name)
            ),
            "api_url": self.provider_info.get("API_URL", self._template.get("API_URL", "")),
            "api_key": self.provider_info.get("API_KEY", self._template.get("API_KEY", "")),
            "capability": str(
                self.provider_info.get("capability_type", "")
                or (self._provider_capability() if self.preset_provider else "chat")
            ),
            "auto_refresh": bool(self.provider_info.get("自动刷新模型", False)),
            "health_check": bool(self.provider_info.get("健康检查", False)),
            "extra": {},
        }
        # 套餐用量字段初值（插件声明）
        for f in self._extra_fields_of(self._provider_type):
            self._form["extra"][f.key] = str(self.provider_info.get(f.key, "") or "")

    def _provider_capability(self) -> str:
        p = ProviderRegistry.get_instance().get(self._provider_type)
        return str((p.capability_type if p else "") or "chat")

    def _provider_def_name(self) -> str:
        if self.is_new:
            return self._provider_type
        return str(self.provider_info.get("provider_name") or self.provider_name or "")

    def _extra_fields_of(self, provider_name: str) -> list:
        p = ProviderRegistry.get_instance().get(provider_name)
        return list(p.extra_quota_fields) if p is not None else []

    def _has_login(self) -> bool:
        p = ProviderRegistry.get_instance().get(self._provider_type)
        return bool(p and p.capabilities.get("login_hook"))

    # ── schema ──────────────────────────────────────

    def _schema(self) -> dict:
        rows = []
        if self.is_new and not self.preset_provider:
            rows.append(
                {
                    "type": "input",
                    "key": "pe:field:provider_type",
                    "title": "供应商",
                    "options": [
                        {"value": n, "label": n}
                        for n in ProviderRegistry.get_instance().names()
                    ],
                }
            )
        else:
            rows.append(
                {
                    "type": "input",
                    "key": "pe:field:provider_type",
                    "title": "供应商",
                    "plain": True,
                    "icon": _provider_icon_uri(self._provider_type),
                    "desc": "预置供应商" if self.preset_provider else "",
                }
            )
        rows.append(
            {
                "type": "input",
                "key": "pe:field:config_name",
                "title": "配置名称",
                "placeholder": "用于区分同服务商的多个配置",
            }
        )
        preset_urls = get_preset_urls(self._provider_type)
        rows.append(
            {
                "type": "input",
                "key": "pe:field:api_url",
                "title": "API URL",
                "placeholder": (preset_urls or [""])[0],
                "mono": True,
                # 多端点（国内/国际/编码套餐）从下拉直接切换；单端点或无声明仍是普通输入框
                "suggestions": preset_urls if len(preset_urls) > 1 else [],
            }
        )
        key_buttons = []
        if self._has_login():
            key_buttons.append(
                {
                    "label": "中止" if self._login_running else "登录",
                    "action": "pe:abort" if self._login_running else "pe:login",
                }
            )
        else:
            key_buttons.append({"label": "获取 API KEY", "action": "pe:getkey"})
        rows.append(
            {
                "type": "input",
                "key": "pe:field:api_key",
                "title": "API Key",
                "password": True,
                "placeholder": "粘贴 Key 或点右侧登录",
                "buttons": key_buttons,
            }
        )
        if not self.preset_provider:
            cap_types = ["chat"] + ProviderRegistry.get_instance().capability_types()
            rows.append(
                {
                    "type": "input",
                    "key": "pe:field:capability",
                    "title": "能力类型",
                    "options": [{"value": c, "label": c} for c in cap_types],
                }
            )

        sections = [{"title": "基础连接", "pe": True, "rows": rows}]

        extra_fields = self._extra_fields_of(self._provider_type)
        if extra_fields:
            extra_rows = [
                {
                    "type": "input",
                    "key": f"pe:extra:{f.key}",
                    "title": f.label,
                    "placeholder": f.placeholder,
                }
                for f in extra_fields
            ]
            sections.append(
                {
                    "title": "套餐用量查询（可选）",
                    "collapsed": True,
                    "rows": extra_rows,
                }
            )

        sections.append(
            {
                "title": "模型",
                "pe": True,
                "rows": [
                    {
                        # 模型管理行：自动刷新 / 健康检查开关（获取列表在左栏头部）
                        "type": "input",
                        "key": "pe:field:auto_refresh",
                        "title": "模型管理",
                        "toggles": [
                            {"key": "pe:field:auto_refresh", "label": "自动刷新模型"},
                            {"key": "pe:field:health_check", "label": "健康检查"},
                        ],
                    },
                    {
                        "type": "models",
                        "key": "pe_models",
                        "items": self._model_items(),
                        "available": self._available_items(),
                        "discovery": self._discovery_payload(),
                        "search_placeholder": "搜索已绑定模型",
                        "available_search_placeholder": "搜索服务模型",
                        "available_empty": "暂无服务模型，填写地址后自动获取",
                        "add_action": "pe:model:add",
                        "add_placeholder": "输入模型 ID 添加（支持逗号/换行分隔）",
                        "empty": "尚未绑定模型，从左侧勾选或手动添加",
                    },
                ],
            }
        )
        return {"sections": sections}

    def _model_items(self) -> list:
        items = []
        for name in self._models:
            caps = self._caps_for(name)
            cost = caps.get("cost") if isinstance(caps.get("cost"), dict) else {}

            def fmt(v):
                if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                    return ""
                return f"${v:.2f}"

            items.append(
                {
                    "name": name,
                    "meta": self._model_meta(caps),
                    "prices": {
                        k: fmt(cost.get(k))
                        for k in ("input", "output", "cache_read", "cache_write")
                    },
                    # 排序用数值（prices 是格式化字符串，拿它比大小永远是 null）
                    "cost": cost,
                    "badges": self._model_badges(caps),
                    "adv": self._model_advanced(name),
                    "dup": False,
                    "caps_action": f"pe:model:caps:{name}",
                }
            )
        return items

    def _caps_for(self, name: str) -> dict:
        if name not in self._caps_cache:
            try:
                from app.core.modelmeta.model_capabilities import resolve_capabilities_for_model

                self._caps_cache[name] = (
                    resolve_capabilities_for_model(name, self._provider_def_name()) or {}
                )
            except Exception:  # noqa: BLE001 - 能力查询失败不影响列表
                self._caps_cache[name] = {}
        return self._caps_cache[name]

    @staticmethod
    def _short_tokens(value) -> str:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            return ""
        if value >= 1_000_000:
            text = f"{value / 1_000_000:.2f}".rstrip("0").rstrip(".")
            return f"{text}M"
        if value >= 1000:
            return f"{int(value // 1000)}K"
        return str(int(value))

    @classmethod
    def _model_meta(cls, caps: dict) -> str:
        parts = []
        ctx = caps.get("context_limit")
        if isinstance(ctx, int) and ctx > 0:
            parts.append(f"上下文 {cls._short_tokens(ctx)}")
        max_out = caps.get("max_output_tokens")
        if isinstance(max_out, int) and max_out > 0:
            parts.append(f"输出 {cls._short_tokens(max_out)}")
        return " · ".join(parts)

    @staticmethod
    def _model_badges(caps: dict) -> list:
        badges = []
        if caps.get("supports_think_toggle"):
            badges.append({"text": "开关思考", "tone": "think"})
        try:
            from app.widgets.capability_badges import effort_values_of

            values = effort_values_of(caps)
            if values:
                badges.append({"text": "/".join(values), "tone": "effort"})
        except Exception:  # noqa: BLE001
            pass
        if caps.get("supports_vision"):
            badges.append({"text": "多模态", "tone": "vision"})
        return badges

    def _service_available_models(self) -> list:
        """服务模型候选：实时获取结果 ∪ 内置/目录默认 ∪ 被过滤项 ∪ 配置默认。"""
        merged = get_merged_provider_models().get(self._provider_type, []) or []
        template = provider_default_config(self._provider_type) or {}
        defaults = [template.get("模型名称", ""), self.provider_info.get("模型名称", "")]
        names = []
        for group in (self._fetched_models, merged, self._filtered_out_models, defaults):
            for raw in group or []:
                name = str(raw or "")
                if name and name not in names:
                    names.append(name)
        return names

    def _custom_bound_models(self) -> list:
        """已绑定但不在当前服务模型目录里的自定义/历史模型。"""
        known = set(self._service_available_models())
        return [m for m in self._models if m and m not in known]

    def _available_models(self) -> list:
        """左侧候选 = 已绑定的自定义模型（置顶） + 服务模型。

        自定义模型若只存在于右栏，左栏会整片未勾选、右栏却有绑定内容，
        看起来像「没选模型右边却有东西」。把它们补进左栏并保持勾选，两边状态一致。
        """
        return self._custom_bound_models() + self._service_available_models()

    def _available_items(self) -> list:
        custom = set(self._custom_bound_models())
        items = []
        for name in self._available_models():
            caps = self._caps_for(name)
            item = {"name": name, "meta": self._model_meta(caps)}
            if name in custom:
                item["custom"] = True
            items.append(item)
        return items

    def _discovery_payload(self) -> dict:
        status = str(self._discovery_status or "idle")
        error = str(self._discovery_error or "")
        if status == "loading":
            text = "正在获取模型列表…"
        elif status == "ready":
            text = "模型列表已更新，可在左侧勾选绑定"
        elif status == "error":
            text = error[:160] if error else "获取模型列表失败，可手动添加模型 ID"
        else:
            text = "填写 API URL 后自动获取模型，或点击「获取列表」"
        return {"status": status, "text": text, "error": error[:160]}

    @staticmethod
    def _protocol_options() -> list:
        """接口入口选项：自动 / 已注册协议插件（与能力弹窗同源）。"""
        options = [["", "自动"]]
        try:
            from app.plugins.registries.transport_registry import TransportRegistry

            for tid, transport in TransportRegistry.get_instance().transports().items():
                options.append(
                    [f"transport:{tid}", getattr(transport, "display_name", None) or tid]
                )
        except Exception:  # noqa: BLE001 - 注册表未就绪时仅保留自动
            pass
        return options

    def _model_advanced(self, name: str) -> dict:
        """单模型高级参数的已声明值 + 自动链提示（行内展开使用）。"""
        provider = self._provider_def_name()
        declared: dict = {}
        protocol = ""
        default_effort = ""
        auto: dict = {}
        try:
            from app.core.modelmeta.model_capabilities import resolve_model_capabilities
            from app.core.modelmeta.model_declarations import (
                read_declarations,
                read_default_effort,
                read_protocol_entry,
            )
            from app.utils.config import Settings

            overrides = Settings.get_instance().llm_model_overrides.value or {}
            declared = read_declarations(overrides, provider, name)
            protocol = read_protocol_entry(overrides, provider, name)
            default_effort = read_default_effort(overrides, provider, name)
            if protocol == "responses":
                try:
                    from app.core.workers.protocol_dispatch import RESPONSES_TRANSPORT_ID

                    protocol = f"transport:{RESPONSES_TRANSPORT_ID}"
                except Exception:  # noqa: BLE001
                    pass
            sources: dict = {}
            auto = resolve_model_capabilities(
                {"模型名称": name, "provider_name": provider}, provider, sources
            ) or {}
        except Exception:  # noqa: BLE001 - 声明读失败按自动值展示
            declared = {}
            protocol = ""
            default_effort = ""
            auto = {}
        effort_auto = ""
        auto_effort_values: list = []
        try:
            from app.widgets.capability_badges import effort_values_of

            auto_effort_values = effort_values_of(auto)
            effort_auto = "/".join(auto_effort_values)
        except Exception:  # noqa: BLE001
            pass
        declared_effort = declared.get("声明_思考强度")
        if isinstance(declared_effort, (list, tuple)):
            effort_text = "/".join(str(v) for v in declared_effort)
        else:
            effort_text = str(declared_effort or "")
        # 自动默认思考等级：与运行时 apply_model_defaults 同口径（含 provider
        # 默认参数与声明档位），用于「默认思考强度」的自动提示。
        auto_default_effort = ""
        default_effort_fixed = False
        try:
            from app.core.modelmeta.model_capabilities import apply_model_defaults

            template_cfg = (
                dict(self._template) if isinstance(getattr(self, "_template", None), dict) else {}
            )
            if template_cfg.get("思考等级") not in (None, ""):
                default_effort_fixed = True
            template_cfg["模型名称"] = name
            template_cfg["provider_name"] = provider
            resolved_defaults = apply_model_defaults(
                template_cfg, name, declared=declared, provider=provider
            )
            auto_default_effort = str(resolved_defaults.get("思考等级") or "")
        except Exception:  # noqa: BLE001 - 默认值计算失败按未知展示
            auto_default_effort = ""

        def _yes_no(value) -> str:
            if value is True:
                return "是"
            if value is False:
                return "否"
            return "未知"

        # 上下文窗口与最大输出：输入框始终显示有效值（用户声明优先，否则回填
        # 模型目录自动值）；只有用户手动修改/点档位才固定成声明。
        auto_context = self._positive_int(auto.get("context_limit"))
        auto_max_output = self._positive_int(auto.get("max_output_tokens"))
        declared_context = self._positive_int(declared.get("声明_上下文长度"))
        declared_max_output = self._positive_int(declared.get("声明_最大输出"))
        context_value = declared_context if declared_context is not None else auto_context
        max_output_value = declared_max_output if declared_max_output is not None else auto_max_output
        return {
            "context": context_value if context_value is not None else "",
            "context_pinned": declared_context is not None,
            "max_output": max_output_value if max_output_value is not None else "",
            "max_output_pinned": declared_max_output is not None,
            "vision": declared.get("声明_支持图像"),
            "thinking": declared.get("声明_支持思考"),
            "thinking_param": str(declared.get("声明_思考参数") or ""),
            "effort": effort_text,
            "effort_pinned": bool(declared_effort),
            "default_effort": default_effort,
            "protocol": protocol,
            "auto": {
                "context": self._short_tokens(auto_context),
                "max_output": self._short_tokens(auto_max_output),
                "context_raw": auto_context if auto_context is not None else "",
                "max_output_raw": auto_max_output if auto_max_output is not None else "",
                "vision": _yes_no(auto.get("supports_vision")),
                "thinking": _yes_no(auto.get("supports_thinking")),
                "thinking_param": str(auto.get("thinking_param") or "未知"),
                "effort": effort_auto or "未知",
                "effort_values": auto_effort_values,
                "default_effort": auto_default_effort,
                "default_effort_fixed": default_effort_fixed,
            },
            "protocol_options": self._protocol_options(),
        }

    def _candidates(self) -> list:
        """候选模型：词典 ∪ 拉取结果 ∪ 被过滤项，排除已在主列表的"""
        merged = get_merged_provider_models().get(self._provider_type, []) or []
        names = []
        for group in (merged, self._fetched_models, self._filtered_out_models):
            for name in group or []:
                if name and name not in self._models and name not in names:
                    names.append(name)
        return [{"name": n, "reason": ""} for n in names]

    # ── 表单读写 ────────────────────────────────────

    def _values(self) -> dict:
        values = {
            "pe:field:provider_type": self._form["provider_type"],
            "pe:field:config_name": self._form["config_name"],
            "pe:field:api_url": self._form["api_url"],
            "pe:field:api_key": self._form["api_key"],
            "pe:field:capability": self._form["capability"],
            "pe:field:auto_refresh": self._form["auto_refresh"],
            "pe:field:health_check": self._form["health_check"],
        }
        for key, value in self._form["extra"].items():
            values[f"pe:extra:{key}"] = value
        return values

    def _write_value(self, key: str, value: str) -> None:
        if key.startswith("pe:field:"):
            field = key.split(":", 2)[2]
            if field == "provider_type":
                self._on_provider_type_changed(value)
                return
            if field in ("auto_refresh", "health_check"):
                self._form[field] = str(value).lower() == "true"
                return
            old_value = str(self._form.get(field, "") or "")
            self._form[field] = value
            if field in ("api_url", "capability") and str(value or "") != old_value:
                # 端点/能力类型变化：旧发现结果不再属于当前配置（对齐 codefox）
                self._fetched_models = []
                self._filtered_out_models = []
                self._fetch_meta = {}
                self._discovery_status = "idle"
                self._discovery_error = ""
                self._last_auto_fetch_sig = ""
                if self.__dict__.get("_section") is not None:
                    try:
                        self._refresh_models_js()
                    except Exception:  # noqa: BLE001 - 页面未就绪时忽略，加载后会补推
                        pass
            if field in ("api_url", "api_key", "capability"):
                self._schedule_auto_fetch()
            return
        if key.startswith("pe:extra:"):
            self._form["extra"][key.split(":", 2)[2]] = value
            return

    def _on_provider_type_changed(self, name: str) -> None:
        """新建卡切换服务商：预填 URL / 能力 / 模型，并重建整页"""
        if not name or name == self._provider_type:
            return
        self._provider_type = name
        self._form["provider_type"] = name
        template = provider_default_config(name) or {}
        self._form["api_url"] = template.get("API_URL", "")
        self._form["config_name"] = name
        self._form["capability"] = self._provider_capability()
        self._form["extra"] = {
            f.key: str(self.provider_info.get(f.key, "") or "")
            for f in self._extra_fields_of(name)
        }
        merged = get_merged_provider_models().get(name, []) or []
        models = list(merged)
        default_model = template.get("模型名称", "")
        if default_model and default_model not in models:
            models.append(default_model)
        self._models = [str(m) for m in models if m]
        self._caps_cache.clear()
        self._fetched_models = []
        self._filtered_out_models = []
        self._fetch_meta = {}
        self._discovery_status = "idle"
        self._discovery_error = ""
        self._last_auto_fetch_sig = ""
        self._section.set_schema(self._schema())
        self._schedule_auto_fetch()

    # ── 动作分发 ────────────────────────────────────

    def _dispatch(self, action: str) -> None:
        if action == "pe:fetch":
            self._on_fetch_models()
        elif action == "pe:login":
            self._on_auto_login()
        elif action == "pe:abort":
            self._abort_login()
        elif action == "pe:getkey":
            self._open_register_url()
        elif action.startswith("pe:model:add:"):
            self._add_models(action.split(":", 3)[3])
        elif action.startswith("pe:model:bind:"):
            self._toggle_model_binding(self._action_json(action, "pe:model:bind:"))
        elif action.startswith("pe:model:batchbind:"):
            self._batch_bind_payload(self._action_json(action, "pe:model:batchbind:"))
        elif action.startswith("pe:model:move:"):
            self._move_model_payload(self._action_json(action, "pe:model:move:"))
        elif action.startswith("pe:model:adv_flushed:"):
            self._on_model_adv_flushed(action[len("pe:model:adv_flushed:"):])
        elif action.startswith("pe:model:adv:"):
            self._apply_model_advanced(self._action_json(action, "pe:model:adv:"))
        elif action.startswith("pe:model:remove:"):
            self._remove_model(self._action_json(action, "pe:model:remove:"))
        elif action.startswith("pe:model:delete:"):
            self._remove_model(action.split(":", 3)[3])
        elif action.startswith("pe:model:restore:"):
            self._restore_model(action.split(":", 3)[3])
        elif action.startswith("pe:model:caps:"):
            self._edit_caps(action.split(":", 3)[3])
        elif action.startswith("pe:model:batch:"):
            self._batch_models(action)

    @staticmethod
    def _action_json(action: str, prefix: str):
        import json

        try:
            return json.loads(action[len(prefix):])
        except Exception:  # noqa: BLE001 - 坏载荷按无操作处理
            return None

    def _refresh_models_js(self) -> None:
        """推送服务模型 + 已绑定模型 + 发现状态，保留 JS 侧搜索/展开态。"""
        self._section.call_js(
            "__setModelWorkspace",
            self._model_items(),
            self._available_items(),
            self._discovery_payload(),
        )

    def _add_models(self, raw: str) -> None:
        from app.widgets.model_list_edit_dialog import _split_model_input

        added = 0
        for name in _split_model_input(raw):
            if name in self._models:
                continue
            # 绑定顺序即保存顺序；新添加的自定义模型追加到末尾，不抢默认首项
            self._models.append(name)
            added += 1
        if added:
            self._refresh_models_js()

    def _remove_model(self, name) -> None:
        if not isinstance(name, str) or name not in self._models:
            return
        self._models.remove(name)
        self._refresh_models_js()

    def _restore_model(self, name: str) -> None:
        if name and name not in self._models:
            self._models.append(name)
            self._refresh_models_js()

    def _toggle_model_binding(self, name) -> None:
        if not isinstance(name, str) or not name:
            return
        if name in self._models:
            self._remove_model(name)
            return
        self._models.append(name)
        self._refresh_models_js()

    def _batch_bind_payload(self, payload) -> None:
        if not isinstance(payload, dict):
            return
        names = payload.get("names")
        if not isinstance(names, list):
            names = []
        bind = bool(payload.get("bind"))
        changed = False
        if bind:
            for raw in names:
                name = str(raw or "")
                if name and name not in self._models:
                    self._models.append(name)
                    changed = True
        else:
            drop = {str(raw or "") for raw in names if str(raw or "")}
            before = len(self._models)
            self._models = [m for m in self._models if m not in drop]
            changed = len(self._models) != before
        if changed:
            self._refresh_models_js()

    def _move_model_payload(self, payload) -> None:
        if not isinstance(payload, dict):
            return
        name = str(payload.get("name") or "")
        if name not in self._models:
            return
        target = str(payload.get("target") or "")
        if target and target != name and target in self._models:
            before = bool(payload.get("before", True))
            self._models.remove(name)
            target_idx = self._models.index(target)
            self._models.insert(target_idx if before else target_idx + 1, name)
            self._refresh_models_js()
            return
        try:
            delta = int(payload.get("delta") or 0)
        except (TypeError, ValueError):
            return
        if not delta:
            return
        idx = self._models.index(name)
        new_idx = max(0, min(len(self._models) - 1, idx + delta))
        if new_idx == idx:
            return
        self._models.pop(idx)
        self._models.insert(new_idx, name)
        self._refresh_models_js()

    @staticmethod
    def _positive_int(raw):
        if isinstance(raw, bool):
            return None
        if isinstance(raw, (int, float)):
            value = int(raw)
            return value if value > 0 else None
        text = str(raw or "").strip().replace(",", "").replace("_", "")
        if not text:
            return None
        try:
            value = int(text)
        except ValueError:
            return None
        return value if value > 0 else None

    @staticmethod
    def _tri_state(raw):
        if isinstance(raw, bool):
            return raw
        text = str(raw if raw is not None else "").strip().lower()
        if text == "true":
            return True
        if text == "false":
            return False
        return None

    def _apply_model_advanced(self, payload) -> None:
        """行内高级参数 → LLM.ModelOverrides（与能力弹窗同一落盘链）。"""
        if not isinstance(payload, dict):
            return
        name = str(payload.get("name") or "")
        if not name or name not in self._models:
            return
        declared: dict = {}
        context = self._positive_int(payload.get("context"))
        if context is not None:
            declared["声明_上下文长度"] = context
        max_output = self._positive_int(payload.get("max_output"))
        if max_output is not None:
            declared["声明_最大输出"] = max_output
        vision = self._tri_state(payload.get("vision"))
        if vision is not None:
            declared["声明_支持图像"] = vision
        thinking = self._tri_state(payload.get("thinking"))
        if thinking is not None:
            declared["声明_支持思考"] = thinking
        thinking_param = str(payload.get("thinking_param") or "").strip()
        if thinking_param in ("thinking", "thinking_budget", "reasoning_effort"):
            declared["声明_思考参数"] = thinking_param
        effort_text = str(payload.get("effort") or "").strip()
        if effort_text:
            effort_text = (
                effort_text.replace("，", ",")
                .replace("、", ",")
                .replace("；", ";")
                .replace(";", ",")
                .replace("/", ",")
            )
            levels = [part.strip() for part in effort_text.split(",") if part.strip()]
            if levels:
                declared["声明_思考强度"] = levels
        has_default_effort = "default_effort" in payload
        default_effort = str(payload.get("default_effort") or "").strip()
        protocol = str(payload.get("protocol") or "").strip()
        try:
            from app.core.modelmeta.model_declarations import (
                apply_declarations,
                apply_default_effort,
                apply_protocol_entry,
            )
            from app.utils.config import Settings

            settings = Settings.get_instance()
            overrides = dict(settings.llm_model_overrides.value or {})
            updated = apply_declarations(overrides, self._provider_def_name(), name, declared)
            updated = apply_protocol_entry(updated, self._provider_def_name(), name, protocol)
            if has_default_effort:
                updated = apply_default_effort(
                    updated, self._provider_def_name(), name, default_effort
                )
            settings.set(settings.llm_model_overrides, updated, save=True)
            self._caps_cache.pop(name, None)
            caps = self._caps_for(name)
            self._section.call_js(
                "__setModelMeta", name, self._model_meta(caps), self._model_badges(caps)
            )
        except Exception as e:  # noqa: BLE001
            logger.opt(exception=True).warning(f"[ProviderEditWeb] 行内高级参数保存失败: {e}")

    def _batch_models(self, action: str) -> None:
        import json

        # JS 发的是 pe:model:batch:<op>:<names JSON>（如 enable:["a","b"]）
        tail = action.split(":", 3)[3] if action.count(":") >= 3 else ""
        op, _, raw_names = tail.partition(":")
        try:
            names = [str(n) for n in json.loads(raw_names)] if raw_names else []
        except Exception:  # noqa: BLE001
            return
        if not op or not names:
            return
        if op == "delete":
            for n in names:
                if n in self._models:
                    self._models.remove(n)
        self._refresh_models_js()

    def _edit_caps(self, name: str) -> None:
        """能力声明编辑：沿用 Qt 弹窗，保存后只刷新该行 meta"""
        try:
            from app.core.modelmeta.model_declarations import apply_declarations, apply_protocol_entry
            from app.utils.config import Settings
            from app.widgets.model_capability_edit_dialog import ModelCapabilityEditDialog

            dialog = ModelCapabilityEditDialog(name, self._provider_def_name(), parent=self.window())
            dialog.exec_()
            if not dialog.saved:
                return
            settings = Settings.get_instance()
            overrides = dict(settings.llm_model_overrides.value or {})
            updated = apply_declarations(overrides, self._provider_def_name(), name, dialog.declared)
            updated = apply_protocol_entry(updated, self._provider_def_name(), name, dialog.protocol_entry)
            settings.set(settings.llm_model_overrides, updated, save=True)
            self._caps_cache.pop(name, None)
            self._refresh_models_js()
        except Exception as e:  # noqa: BLE001
            logger.opt(exception=True).warning(f"[ProviderEditWeb] 能力声明编辑失败: {e}")

    # ── 获取模型 ────────────────────────────────────

    def _auth_type_for_fetch(self) -> str:
        return get_auth_type(
            self._provider_type, str(self.provider_info.get("认证方式", "") or "")
        )

    def _auto_fetch_sig(self) -> str:
        return "|".join(
            (
                str(self._provider_type or ""),
                str(self._form.get("api_url", "") or "").strip(),
                str(self._form.get("api_key", "") or "").strip(),
                str(self.provider_info.get("认证方式", "") or ""),
                str(self._form.get("capability", "") or ""),
            )
        )

    def _schedule_auto_fetch(self, delay_ms: int = 600) -> None:
        if self._disposed:
            return
        timer = self.__dict__.get("_auto_fetch_timer")
        if timer is None:
            return
        timer.stop()
        timer.start(max(0, int(delay_ms)))

    def _run_auto_fetch(self) -> None:
        """表单地址/密钥变化或打开已有配置时自动探测模型列表（600ms 防抖）。"""
        if self._disposed or not self.isVisible():
            return
        section = self.__dict__.get("_section")
        if section is not None and getattr(section, "_suspended", False):
            return
        if section is not None and getattr(section, "_loading", False):
            # 页面尚未落地时推送状态会被吞：等加载完成再探测
            self._schedule_auto_fetch(180)
            return
        api_url = str(self._form.get("api_url", "") or "").strip()
        api_key = str(self._form.get("api_key", "") or "").strip()
        if not api_url:
            return
        auth = self._auth_type_for_fetch()
        if auth != "none" and not api_key:
            return
        sig = self._auto_fetch_sig()
        if not sig or sig == self._last_auto_fetch_sig:
            return
        self._last_auto_fetch_sig = sig
        self._start_fetch_models(auto=True)

    def _on_fetch_models(self) -> None:
        self._start_fetch_models(auto=False)

    def _start_fetch_models(self, *, auto: bool = False) -> None:
        from qfluentwidgets import InfoBar, InfoBarPosition
        from app.widgets.tab_manager_window import TabManagerWindow

        if self._disposed:
            return
        timer = self.__dict__.get("_auto_fetch_timer")
        if timer is not None:
            timer.stop()
        parent = TabManagerWindow.get_instance() or self.window()
        api_url = str(self._form.get("api_url", "") or "").strip()
        api_key = str(self._form.get("api_key", "") or "").strip()
        provider_name = self._provider_type
        auth = self._auth_type_for_fetch()
        if not api_url or (auth != "none" and not api_key):
            if not auto:
                InfoBar.warning(
                    "提示", "请先填写 API URL 和 Key", parent=parent, duration=2000,
                    position=InfoBarPosition.BOTTOM,
                )
            return
        if not auto:
            self._last_auto_fetch_sig = self._auto_fetch_sig()

        self._fetch_seq += 1
        seq = self._fetch_seq
        self._discovery_status = "loading"
        self._discovery_error = ""
        self._refresh_models_js()
        if not auto:
            InfoBar.info(
                "获取中", "正在获取模型列表...", parent=parent, duration=3000,
                position=InfoBarPosition.BOTTOM,
            )

        p = ProviderRegistry.get_instance().get(provider_name)
        hook = p.capabilities.get("models_hook") if p else None
        fetch_capability = str(self._form.get("capability") or "chat")
        hook_config = {
            "API_URL": api_url,
            "API_KEY": api_key,
            "模型名称": str(self.provider_info.get("模型名称", "") or ""),
            "认证方式": auth,
        }

        def worker():
            import time

            # 轻微让出线程：避免自动探测紧跟输入事件串行执行
            time.sleep(0.02 if auto else 0.08)
            models = []
            removed = []
            status = "unreachable"
            err = ""
            try:
                if hook is not None:
                    result = hook(hook_config)
                else:
                    from app.widgets.cards.settings.provider_edit_card import fetch_provider_models

                    result = fetch_provider_models(
                        api_url, api_key, provider_name, auth, fetch_capability
                    )
                if isinstance(result, tuple):
                    models = list(result[0] or [])
                    removed = list(result[1] or []) if len(result) > 1 else []
                    if len(result) > 2 and result[2]:
                        status = str(result[2])
                else:
                    models = list(result or [])
                models = [str(m) for m in models if m]
                removed = [str(m) for m in removed if m]
                if models or removed:
                    status = "ok"
                else:
                    if status not in ("auth_failed", "unreachable", "empty"):
                        status = "empty"
                    err = {
                        "auth_failed": "鉴权失败（401/403）",
                        "unreachable": "网络不通或请求失败",
                        "empty": "服务未返回可用模型",
                    }.get(status, "未获取到模型")
            except Exception as e:  # noqa: BLE001
                err = str(e) or "获取模型列表失败"
                status = "unreachable"
            if self._disposed:
                return
            try:
                self.fetchFinished.emit(seq, bool(auto), (models, removed, status, err))
            except RuntimeError:
                pass

        threading.Thread(
            target=worker, daemon=True, name="provider-model-fetch"
        ).start()

    def _on_fetch_finished(self, seq: int, auto: bool, payload) -> None:
        """主线程接收发现结果：更新左侧服务模型，不自动改写已绑定列表。"""
        if self._disposed or seq != self._fetch_seq:
            return
        try:
            models, removed, status, err = payload
        except Exception:  # noqa: BLE001
            return
        models = [str(m) for m in (models or []) if m]
        removed = [str(m) for m in (removed or []) if m]
        from app.core.modelmeta.model_refresh_service import (
            STATUS_OK,
            STATUS_UNREACHABLE,
            now_ts_str,
        )

        if models or removed:
            self._fetched_models = models
            self._filtered_out_models = removed
            self._discovery_status = "ready"
            self._discovery_error = ""
            self._fetch_meta = {"ts": now_ts_str(), "status": STATUS_OK}
        else:
            self._discovery_status = "error"
            self._discovery_error = str(err or "未获取到模型")
            fail_status = "auth_failed" if status == "auth_failed" else STATUS_UNREACHABLE
            self._fetch_meta = {"ts": now_ts_str(), "status": fail_status}
        self._refresh_models_js()
        if auto:
            return
        from qfluentwidgets import InfoBar, InfoBarPosition
        from app.widgets.tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or self.window()
        if self._discovery_status == "ready":
            InfoBar.success(
                "已获取",
                f"获取到 {len(models) + len(removed)} 个模型，可在左侧勾选绑定",
                parent=parent,
                duration=3000,
                position=InfoBarPosition.BOTTOM,
            )
        else:
            InfoBar.error(
                "失败",
                self._discovery_error[:150],
                parent=parent,
                duration=5000,
                position=InfoBarPosition.BOTTOM,
            )

    def _do_fetch_thread(self, fetch_func, *args) -> None:
        import time

        time.sleep(0.1)
        try:
            result = fetch_func(*args)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[ProviderEditWeb] 获取模型列表失败: {e}")
            self._emit_if_alive("fetchFailed", str(e))
            return
        if self._disposed:
            return
        if isinstance(result, tuple):
            models, removed = (list(result[0]), list(result[1]) if len(result) > 1 else [])
        else:
            models, removed = list(result), []
        self._fetched_models = models
        self._filtered_out_models = removed
        if models:
            self._emit_if_alive("fetchSuccess", models)
        else:
            self._emit_if_alive("fetchFailed", "")

    def _on_fetch_success(self, models: list) -> None:
        if self._disposed:
            return
        self._fetched_models = [str(m) for m in (models or []) if m]
        from app.core.modelmeta.model_refresh_service import STATUS_OK, now_ts_str

        self._fetch_meta = {"ts": now_ts_str(), "status": STATUS_OK}
        added = 0
        for name in self._fetched_models:
            if name not in self._models:
                self._models.insert(0, name)
                added += 1
        self._refresh_models_js()
        from qfluentwidgets import InfoBar, InfoBarPosition
        from app.widgets.tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or self.window()
        InfoBar.success(
            "已获取",
            f"{len(self._fetched_models)} 个模型已加入列表（新增 {added} 个，已置顶）",
            parent=parent,
            duration=3000,
            position=InfoBarPosition.BOTTOM,
        )

    def _on_fetch_failed(self, reason: str = "") -> None:
        if self._disposed:
            return
        from app.core.modelmeta.model_refresh_service import STATUS_UNREACHABLE, now_ts_str

        self._fetch_meta = {"ts": now_ts_str(), "status": STATUS_UNREACHABLE}
        from qfluentwidgets import InfoBar, InfoBarPosition
        from app.widgets.tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or self.window()
        InfoBar.error(
            "失败",
            reason[:150] if reason else "获取模型列表失败，请检查配置",
            parent=parent,
            duration=5000,
            position=InfoBarPosition.BOTTOM,
        )

    # ── 登录（OAuth 类）─────────────────────────────

    def _open_register_url(self) -> None:
        cfg = provider_default_config(self._provider_type)
        url = (cfg or {}).get("获取地址", "")
        if url:
            import webbrowser

            webbrowser.open(url)

    def _on_auto_login(self) -> None:
        if self._login_running:
            self._abort_login()
            return
        p = ProviderRegistry.get_instance().get(self._provider_type)
        hook = p.capabilities.get("login_hook") if p else None
        if hook is None:
            logger.warning(
                f"[ProviderEditWeb] provider={self._provider_type!r} 无 login_hook，登录不可用"
            )
            return
        logger.info(f"[ProviderEditWeb] 发起登录 provider={self._provider_type}")
        self._login_generation += 1
        gen = self._login_generation
        self._login_running = True
        cancel_event = threading.Event()
        self._login_cancel = cancel_event
        self._section.call_js("__setLoginState", True)
        from qfluentwidgets import InfoBar, InfoBarPosition
        from app.widgets.tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or self.window()
        hint = (
            str(p.capabilities.get("login_hint", "") or "")
            or "已打开浏览器等待授权，完成后自动回填（可点「中止」退出，最长等待 5 分钟）"
        )
        InfoBar.info(
            "登录", hint, parent=parent, duration=10000, position=InfoBarPosition.BOTTOM
        )
        threading.Thread(
            target=self._do_login_thread, args=(hook, gen, cancel_event), daemon=True
        ).start()

    def _abort_login(self) -> None:
        self._login_generation += 1
        self._login_running = False
        if self._login_cancel is not None:
            self._login_cancel.set()
            self._login_cancel = None
        self._reset_login_btn()
        from qfluentwidgets import InfoBar, InfoBarPosition
        from app.widgets.tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or self.window()
        InfoBar.info(
            "已中止登录", "登录已中止，可随时重新发起。", parent=parent, duration=3000,
            position=InfoBarPosition.BOTTOM,
        )

    def _reset_login_btn(self) -> None:
        self._login_running = False
        self._login_cancel = None
        self._section.call_js("__setLoginState", False)

    @staticmethod
    def _hook_accepts_cancel(hook) -> bool:
        import inspect

        try:
            params = inspect.signature(hook).parameters
        except (TypeError, ValueError):
            return False
        if "cancel_event" in params:
            return True
        return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())

    def _do_login_thread(self, hook, gen: int = 0, cancel_event=None) -> None:
        logger.info(
            f"[ProviderEditWeb] 登录钩子开始 provider={self._provider_type} "
            f"accepts_cancel={self._hook_accepts_cancel(hook)}"
        )
        try:
            if self._hook_accepts_cancel(hook):
                result = hook(cancel_event=cancel_event)
            else:
                result = hook()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[ProviderEditWeb] 登录钩子失败: {e}")
            if gen == self._login_generation:
                self._emit_if_alive("loginFailed", str(e))
            return
        if gen != self._login_generation:
            return
        if not result or not result.get("api_key"):
            logger.warning(f"[ProviderEditWeb] 登录结果为空: {result!r}")
            self._emit_if_alive("loginFailed", "登录结果为空")
            return
        logger.info("[ProviderEditWeb] 登录成功，回填 API Key")
        self._emit_if_alive("loginSuccess", result["api_key"], result.get("info", ""))

    def _on_login_success(self, api_key: str, info: str) -> None:
        if self._disposed:
            return
        self._reset_login_btn()
        self._form["api_key"] = api_key
        self._section.push_value("pe:field:api_key", api_key)
        from qfluentwidgets import InfoBar, InfoBarPosition
        from app.widgets.tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or self.window()
        InfoBar.success(
            "登录成功", info or "API Key 已回填，请保存配置", parent=parent, duration=4000,
            position=InfoBarPosition.BOTTOM,
        )

    def _on_login_failed(self, reason: str) -> None:
        if self._disposed:
            return
        self._reset_login_btn()
        from qfluentwidgets import InfoBar, InfoBarPosition
        from app.widgets.tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or self.window()
        InfoBar.error(
            "登录失败", reason[:120], parent=parent, duration=5000,
            position=InfoBarPosition.BOTTOM,
        )

    # ── 保存 / 关闭 ─────────────────────────────────

    def _on_save(self) -> None:
        """保存前先冲刷网页侧防抖中的高级参数，回执后再落盘。

        DOM 页没有对应对象则直接同步保存（测试替身/旧文档）。
        """
        section = self.__dict__.get("_section")
        if section is None or getattr(section, "_view", None) is None:
            self._do_save()
            return
        if self._save_flush_token:
            return
        self._save_flush_seq += 1
        token = str(self._save_flush_seq)
        self._save_flush_token = token
        self._save_flush_timer.start(300)
        try:
            section.call_js("__flushModelAdv", token)
        except Exception:  # noqa: BLE001 - JS 不可用时超时回退
            self._finish_save_after_flush()

    def _on_model_adv_flushed(self, token: str) -> None:
        if not self._save_flush_token or str(token) != self._save_flush_token:
            return
        self._finish_save_after_flush()

    def _finish_save_after_flush(self) -> None:
        if self._disposed:
            self._save_flush_token = ""
            return
        if not self._save_flush_token:
            return
        self._save_flush_token = ""
        self._save_flush_timer.stop()
        self._do_save()

    def _do_save(self) -> None:
        """保存：取值/判空/组字典交给 provider_save_plan（与原卡同一链路）"""
        from app.core.modelmeta.provider_save_plan import build_provider_save_plan

        plan = build_provider_save_plan(
            form_values={
                "api_url": self._form["api_url"],
                "api_key": self._form["api_key"],
                "model": str(self.provider_info.get("模型名称", "") or "").strip(),
                "auth_type": get_auth_type(
                    self._provider_type, self.provider_info.get("认证方式", "")
                ),
                "capability_type": str(self._form["capability"] or "chat"),
                "name": self._form["config_name"],
                "models": list(self._models),
                "auto_refresh": bool(self._form["auto_refresh"]),
                "health_check": bool(self._form["health_check"]),
                "fetch_meta": self._fetch_meta,
            },
            old_info=self.provider_info,
            extra_fields=dict(self._form["extra"]),
            disabled_models=[],
        )

        if plan["confirm_clear"]:
            from app.widgets.common_dialogs import ConfirmDialog
            from app.widgets.tab_manager_window import TabManagerWindow

            parent = TabManagerWindow.get_instance() or self.window()
            dialog = ConfirmDialog(
                title="清空模型列表",
                content="模型列表已清空。保存后该供应商将没有可选模型，确定继续？",
                confirm_text="清空并保存",
                cancel_text="返回修改",
                parent=parent,
            )
            confirmed = {}
            dialog.confirmed.connect(lambda: confirmed.update(yes=True))
            dialog.exec_()
            if not confirmed.get("yes"):
                return

        self.provider_info = plan["payload"]
        self.saved.emit(self._provider_type, self.provider_info)

    def refresh_after_catalog_update(self) -> None:
        """模型目录缓存更新：清能力缓存并刷新行内模型能力展示。"""
        if self._disposed:
            return
        self._caps_cache.clear()
        self._refresh_models_js()

    def get_original_data(self) -> dict:
        return dict(self._original_info)

    def refresh_style(self) -> None:
        section = self.__dict__.get("_section")
        if section is not None:
            section.refresh_style()

    def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        self._login_generation += 1
        self._fetch_seq += 1
        self._save_flush_token = ""
        for attr in ("_auto_fetch_timer", "_save_flush_timer"):
            timer = self.__dict__.get(attr)
            if timer is not None:
                timer.stop()
        if self._login_cancel is not None:
            self._login_cancel.set()
        self.deleteLater()

    def _emit_if_alive(self, signal_name: str, *args) -> None:
        if self._disposed:
            return
        try:
            getattr(self, signal_name).emit(*args)
        except RuntimeError:
            pass
