# -*- coding: utf-8 -*-
"""服务商编辑卡片（Servo 渲染）。

原 ProviderEditCard 是整页 Qt 表单 + QListWidget 模型列表（每行一个 QWidget），
超长模型列表（1000+）时内存与布局开销显著。本卡把表单与模型列表都交给 Servo，
对外保留同名信号与 ``_on_save`` 接口，controller 侧无需改动调用方式。
"""

import threading

from loguru import logger
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from ....dependencies import constants, provider_profiles
from ....dependencies import provider_catalog
from ....utils.provider_ui_meta import get_auth_type, get_preset_urls, recover_provider_login
from .web_settings_page import SettingsWebPage

_PROVIDER_ICON_CACHE: dict = {}
_CUSTOM_PROVIDER = "自定义（OpenAI 兼容）"


def _provider_icon_uri(provider_name: str) -> str:
    """服务商图标 → PNG data URI（取不到返回空，网页不渲染图标）"""
    try:
        from ....qt.config import isDarkTheme

        key = (provider_name, bool(isDarkTheme()))
    except Exception:  # noqa: BLE001
        key = (provider_name, False)
    if key in _PROVIDER_ICON_CACHE:
        return _PROVIDER_ICON_CACHE[key]
    uri = ""
    try:
        from ....utils.provider_icons import get_provider_icon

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
            "back_label": "返回模板列表" if back_to == "wall" else "返回供应商",
            "sections": schema.get("sections", []),
            "values": form._values(),
        }


class ProviderEditWebCard(QWidget):
    """服务商编辑卡片（WebView 版）"""

    saved = pyqtSignal(str, dict)  # provider_name, provider_info
    closed = pyqtSignal()
    _fetchDone = pyqtSignal(int, list, list, str)
    fetchSuccess = pyqtSignal(list)
    fetchFailed = pyqtSignal(str)
    _loginDone = pyqtSignal(int, str, str)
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
        self._fetch_generation = 0
        self._fetch_running = False
        self._login_result = ""
        self._login_key = ""
        self._login_generation = 0
        self._login_running = False
        self._login_cancel = None
        self._caps_cache = {}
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

        self._fetchDone.connect(self._accept_fetch)
        self.fetchSuccess.connect(self._on_fetch_success)
        self.fetchFailed.connect(self._on_fetch_failed)
        self._loginDone.connect(self._accept_login)
        self.loginSuccess.connect(self._on_login_success)
        self.loginFailed.connect(self._on_login_failed)

    def activate_embedded(self) -> None:
        """内嵌到统一供应商页后：推送当前表单。"""
        if self._embedded_page is None or self._disposed:
            return
        self._section.set_schema(self._schema())

    # ── 初始状态 ────────────────────────────────────

    def _init_state(self) -> None:
        if self.is_new:
            if self.preset_provider:
                self._provider_type = self.preset_provider
                from .provider_picker_card import preset_provider_summary

                summary = preset_provider_summary(self.preset_provider) or {}
                self.provider_info = {
                    "API_URL": summary.get("API_URL", ""),
                    "API_KEY": self.provider_info.get("API_KEY", ""),
                    "模型名称": summary.get("模型名称", ""),
                    "认证方式": summary.get("认证方式", ""),
                }
                template = dict(self.provider_info)
            else:
                # 手动接入不能拿排序第一的服务商充当默认端点。
                self._provider_type = _CUSTOM_PROVIDER
                template = {}
        else:
            self._provider_type = str(
                self.provider_info.get("provider_name") or self.provider_name or ""
            )
            template = constants.provider_default_config(self.provider_name) or self.provider_info

        self._template = template or {}
        current_model = self.provider_info.get("模型名称", self._template.get("模型名称", ""))
        saved_models = self.provider_info.get("模型列表", [])
        models = list(saved_models) if isinstance(saved_models, list) else []
        if not models and self._provider_type != _CUSTOM_PROVIDER:
            merged = constants.get_merged_provider_models()
            key = self._provider_type
            if key in merged:
                models = list(merged[key])
            elif not self.is_new and constants.provider_default_config(self.provider_name) is not None:
                dm = (constants.provider_default_config(self.provider_name) or {}).get("模型名称", "")
                if dm:
                    models = [dm]
        if current_model and current_model not in models:
            models.append(current_model)
        self._disabled = set(str(m) for m in (self.provider_info.get("模型关闭列表") or []))
        self._models = provider_profiles.recent_models(
            [str(m) for m in models if m], self.provider_info.get("模型名称"), self._disabled
        )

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
        p = provider_catalog.get(self._provider_type)
        return str((p.capability_type if p else "") or "chat")

    def _provider_def_name(self) -> str:
        if self.is_new:
            return self._provider_type
        return str(self.provider_info.get("provider_name") or self.provider_name or "")

    def _extra_fields_of(self, provider_name: str) -> list:
        p = provider_catalog.get(provider_name)
        return list(p.extra_quota_fields) if p is not None else []

    def _has_login(self) -> bool:
        p = provider_catalog.get(self._provider_type)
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
                        for n in dict.fromkeys([_CUSTOM_PROVIDER, *provider_catalog.names()])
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
        custom = self._provider_type == _CUSTOM_PROVIDER
        preset_urls = [] if custom else get_preset_urls(self._provider_type)
        rows.append(
            {
                "type": "input",
                "key": "pe:field:api_url",
                "title": "API URL",
                "placeholder": "例如 https://example.com/v1" if custom else (preset_urls or [""])[0],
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
        elif not custom:
            key_buttons.append({"label": "获取 API KEY", "action": "pe:getkey"})
        rows.append(
            {
                "type": "input",
                "key": "pe:field:api_key",
                "title": "API Key",
                "password": True,
                "placeholder": "无需认证的服务可留空" if custom else "粘贴 API Key 或使用右侧操作",
                "buttons": key_buttons,
            }
        )
        if self._has_login():
            rows.append({"type": "status", "key": "pe:login_result", "hideWhenEmpty": True})
        if not self.preset_provider:
            cap_types = ["chat"] + provider_catalog.capability_types()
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
                        # 模型管理行：两个开关 + 获取模型列表（对齐原 Qt 版顶部结构）
                        "type": "input",
                        "key": "pe:field:auto_refresh",
                        "title": "模型管理",
                        "toggles": [
                            {"key": "pe:field:auto_refresh", "label": "自动刷新模型"},
                            {"key": "pe:field:health_check", "label": "健康检查"},
                        ],
                        "buttons": [{"label": "获取模型列表", "action": "pe:fetch"}],
                    },
                    {"type": "status", "key": "pe:fetch_result", "hideWhenEmpty": True},
                    {
                        "type": "models",
                        "key": "pe_models",
                        "items": self._model_items(),
                        "candidates": self._candidates(),
                        "search_placeholder": "搜索模型",
                        "add_action": "pe:model:add",
                        "add_placeholder": "输入模型名，回车添加（支持逗号/换行分隔）",
                        "empty": "暂无模型",
                        "batch_actions": [
                            {"label": "启用所选", "action": "pe:model:batch:enable"},
                            {"label": "停用所选", "action": "pe:model:batch:disable"},
                            {"label": "删除所选", "action": "pe:model:batch:delete", "danger": True},
                        ],
                    },
                ],
            }
        )
        return {"sections": sections}

    def _model_items(self) -> list:
        from ....dependencies import model_metadata

        # 一轮建表共享服务商档案和能力目录，逐项保留模型声明与价格。
        with model_metadata.model_display_batch():
            return self._build_model_rows()

    def _build_model_rows(self) -> list:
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
                    "enabled": name not in self._disabled,
                    "meta": self._model_meta(caps),
                    "prices": {
                        k: fmt(cost.get(k))
                        for k in ("input", "output", "cache_read", "cache_write")
                    },
                    # 排序用数值（prices 是格式化字符串，拿它比大小永远是 null）
                    "cost": cost,
                    "badges": self._model_badges(caps),
                    "dup": False,
                    "caps_action": f"pe:model:caps:{name}",
                }
            )
        return items

    def _caps_for(self, name: str) -> dict:
        if name not in self._caps_cache:
            try:
                from ....dependencies import model_metadata

                self._caps_cache[name] = (
                    model_metadata.resolve_capabilities_for_model(name, self._provider_def_name()) or {}
                )
            except Exception:  # noqa: BLE001 - 能力查询失败不影响列表
                self._caps_cache[name] = {}
        return self._caps_cache[name]

    @staticmethod
    def _model_meta(caps: dict) -> str:
        ctx = caps.get("context_limit")
        if isinstance(ctx, int) and ctx > 0:
            return f"上下文 {ctx // 1000}K" if ctx >= 1000 else f"上下文 {ctx}"
        return ""

    @staticmethod
    def _model_badges(caps: dict) -> list:
        badges = []
        if caps.get("supports_think_toggle"):
            badges.append({"text": "开关思考", "tone": "think"})
        try:
            from ...capability_badges import effort_values_of

            values = effort_values_of(caps)
            if values:
                badges.append({"text": "/".join(values), "tone": "effort"})
        except Exception:  # noqa: BLE001
            pass
        if caps.get("supports_vision"):
            badges.append({"text": "多模态", "tone": "vision"})
        return badges

    def _candidates(self) -> list:
        """候选模型：词典 ∪ 拉取结果 ∪ 被过滤项，排除已在主列表的"""
        merged = constants.get_merged_provider_models().get(self._provider_type, []) or []
        seen = set(self._models)
        candidates = []
        combined = [*self._models, *merged, *self._fetched_models, *self._filtered_out_models]
        for name in provider_profiles.recent_models(combined):
            if name and name not in seen:
                seen.add(name)
                candidates.append({"name": name, "reason": ""})
        return candidates

    # ── 表单读写 ────────────────────────────────────

    def _values(self) -> dict:
        values = {
            "pe:field:provider_type": self._form["provider_type"],
            "pe:field:config_name": self._form["config_name"],
            "pe:field:api_url": self._form["api_url"],
            "pe:field:api_key": self._form["api_key"],
            "pe:login_result": self._login_result,
            "pe:field:capability": self._form["capability"],
            "pe:field:auto_refresh": self._form["auto_refresh"],
            "pe:field:health_check": self._form["health_check"],
        }
        for key, value in self._form["extra"].items():
            values[f"pe:extra:{key}"] = value
        for name in self._models:
            values[f"pe:model_on:{name}"] = name not in self._disabled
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
            if field in ("api_key", "api_url", "capability") and self._form.get(field) != value:
                self._fetch_generation += 1
                self._set_fetch_running(False)
                self._section.call_js("__setStatus", "pe:fetch_result", "")
                self._fetch_meta = {}
                if field in ("api_key", "api_url") and self._login_result and not self._login_running:
                    self._set_login_result("")
            self._form[field] = value
            return
        if key.startswith("pe:extra:"):
            self._form["extra"][key.split(":", 2)[2]] = value
            return
        if key.startswith("pe:model_on:"):
            name = key.split(":", 2)[2]
            if str(value).lower() == "true":
                self._disabled.discard(name)
            else:
                self._disabled.add(name)

    def _on_provider_type_changed(self, name: str) -> None:
        """新建卡切换服务商：预填 URL / 能力 / 模型，并重建整页"""
        if not name or name == self._provider_type:
            return
        self._provider_type = name
        self._form["provider_type"] = name
        custom = name == _CUSTOM_PROVIDER
        template = {} if custom else constants.provider_default_config(name) or {}
        # 选择另一家供应商时，不把上一个端点的密钥带入新的请求。
        if self._login_running:
            self._abort_login()
        self._login_result = ""
        self._form["api_key"] = ""
        self._fetch_generation += 1
        self._set_fetch_running(False)
        self._fetch_meta = {}
        self._form["api_url"] = template.get("API_URL", "")
        self._form["config_name"] = name
        self._form["capability"] = self._provider_capability()
        self._form["extra"] = {
            f.key: str(self.provider_info.get(f.key, "") or "")
            for f in self._extra_fields_of(name)
        }
        merged = [] if custom else constants.get_merged_provider_models().get(name, []) or []
        models = list(merged)
        default_model = template.get("模型名称", "")
        if default_model and default_model not in models:
            models.append(default_model)
        self._models = provider_profiles.recent_models([str(m) for m in models if m])
        self._disabled = set()
        self._caps_cache.clear()
        self._fetched_models = []
        self._filtered_out_models = []
        self._section.set_schema(self._schema())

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
        elif action.startswith("pe:model:delete:"):
            self._remove_model(action.split(":", 3)[3])
        elif action.startswith("pe:model:restore:"):
            self._restore_model(action.split(":", 3)[3])
        elif action.startswith("pe:model:caps:"):
            self._edit_caps(action.split(":", 3)[3])
        elif action.startswith("pe:model:batch:"):
            self._batch_models(action)

    def _refresh_models_js(self, *, update_candidates: bool = True) -> None:
        candidates = self._candidates() if update_candidates else None
        self._section.call_js("__setModels", self._model_items(), candidates)

    def _prepend_models(self, names: list) -> list:
        """保留逐项头插的显示顺序，批量拉取时只移动一次原列表。"""
        existing = set(self._models)
        added = [name for name in dict.fromkeys(names) if name not in existing]
        self._models[:0] = reversed(added)
        return added

    def _add_models(self, raw: str) -> None:
        from ...model_list_edit_dialog import _split_model_input

        added = self._prepend_models(_split_model_input(raw))
        if added:
            self._disabled.difference_update(added)
            self._refresh_models_js()

    def _remove_model(self, name: str) -> None:
        if name in self._models:
            self._models.remove(name)
            self._disabled.discard(name)
            self._refresh_models_js()

    def _restore_model(self, name: str) -> None:
        if name and name not in self._models:
            self._models.insert(0, name)
            self._refresh_models_js()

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
        if op in ("enable", "disable"):
            enabled = op == "enable"
            known = set(self._models)
            targets = [name for name in dict.fromkeys(names) if name in known]
            if enabled:
                self._disabled.difference_update(targets)
            else:
                self._disabled.update(targets)
            # 状态切换不影响价格、能力和候选区，无须重传整份目录。
            self._section.call_js("__setModelStates", targets, enabled)
            return
        if op == "delete":
            # 旧配置可能有同名行，仍按勾选次数删除。
            from collections import Counter

            remaining = Counter(names)
            kept = []
            for name in self._models:
                if remaining[name]:
                    remaining[name] -= 1
                else:
                    kept.append(name)
            self._models[:] = kept
            self._disabled.difference_update(names)
        else:
            return
        self._refresh_models_js()

    def _edit_caps(self, name: str) -> None:
        """能力声明编辑：沿用 Qt 弹窗，保存后只刷新该行 meta"""
        try:
            from ....dependencies import model_declarations
            from ....dependencies import base_settings
            from ...model_capability_edit_dialog import ModelCapabilityEditDialog

            dialog = ModelCapabilityEditDialog(name, self._provider_def_name(), parent=self.window())
            dialog.exec_()
            if not dialog.saved:
                return
            settings = base_settings()
            overrides = dict(settings.llm_model_overrides.value or {})
            updated = model_declarations.apply_declarations(overrides, self._provider_def_name(), name, dialog.declared)
            updated = model_declarations.apply_protocol_entry(updated, self._provider_def_name(), name, dialog.protocol_entry)
            settings.set(settings.llm_model_overrides, updated, save=True)
            self._caps_cache.pop(name, None)
            self._refresh_models_js(update_candidates=False)
        except Exception as e:  # noqa: BLE001
            logger.opt(exception=True).warning(f"[ProviderEditWeb] 能力声明编辑失败: {e}")

    # ── 获取模型 ────────────────────────────────────

    def _auth_type(self) -> str:
        if self._provider_type == _CUSTOM_PROVIDER:
            return "bearer" if str(self._form["api_key"] or "").strip() else "none"
        return get_auth_type(self._provider_type, self.provider_info.get("认证方式", ""))

    def _set_fetch_running(self, busy: bool) -> None:
        if self._fetch_running != busy:
            self._fetch_running = busy
            self._section.call_js("__setActionState", "pe:fetch", busy, "正在获取…" if busy else "获取模型列表")

    def _on_fetch_models(self) -> None:
        if self._disposed or self._fetch_running:
            return
        self._section.call_js("__setStatus", "pe:fetch_result", "")
        api_url = str(self._form["api_url"] or "").strip()
        api_key = str(self._form["api_key"] or "").strip()
        provider_name = self._provider_type
        self._fetch_generation += 1
        generation = self._fetch_generation

        p = provider_catalog.get(provider_name)
        hook = p.capabilities.get("models_hook") if p else None
        if hook is not None:
            self._set_fetch_running(True)
            hook_config = {
                "API_URL": api_url,
                "API_KEY": api_key,
                "模型名称": str(self.provider_info.get("模型名称", "") or ""),
                "认证方式": get_auth_type(provider_name, self.provider_info.get("认证方式", "")),
            }
            threading.Thread(
                target=self._do_fetch_thread, args=(generation, hook, hook_config), daemon=True
            ).start()
            return

        fetch_auth = self._auth_type()
        if not api_url or (not api_key and fetch_auth.lower() != "none"):
            missing = "API URL" if not api_url else "API Key"
            self._section.call_js("__setStatus", "pe:fetch_result", f"请先填写 {missing}，再获取模型列表。")
            return

        self._set_fetch_running(True)
        fetch_capability = str(self._form["capability"] or "chat")

        def do_fetch():
            from .provider_edit_card import fetch_provider_models

            return fetch_provider_models(api_url, api_key, provider_name, fetch_auth, fetch_capability)

        threading.Thread(target=self._do_fetch_thread, args=(generation, do_fetch), daemon=True).start()

    def _do_fetch_thread(self, generation: int, fetch_func, *args) -> None:
        try:
            result = fetch_func(*args)
            if isinstance(result, tuple):
                models, removed = list(result[0]), list(result[1]) if len(result) > 1 else []
            else:
                models, removed = list(result), []
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[ProviderEditWeb] 获取模型列表失败: {e}")
            self._emit_if_alive("_fetchDone", generation, [], [], str(e))
            return
        self._emit_if_alive("_fetchDone", generation, models, removed, "")

    def _accept_fetch(self, generation: int, models: list, removed: list, error: str) -> None:
        # 回到界面线程后再核对，切换供应商或修改连接时丢弃上一请求的结果。
        if self._disposed or generation != self._fetch_generation:
            return
        self._set_fetch_running(False)
        self._filtered_out_models = removed
        if models:
            self.fetchSuccess.emit(models)
        else:
            self.fetchFailed.emit(error)

    def _on_fetch_success(self, models: list) -> None:
        if self._disposed:
            return
        fetched = [str(m) for m in (models or []) if m]
        keep = set(provider_profiles.recent_models(
            self._models + fetched, self.provider_info.get("模型名称"), self._disabled
        ))
        self._models[:] = [m for m in self._models if m in keep]
        self._fetched_models = [m for m in fetched if m in keep]
        from ....dependencies import model_discovery

        self._fetch_meta = {"ts": model_discovery.now_ts_str(), "status": model_discovery.STATUS_OK}
        added = len(self._prepend_models(self._fetched_models))
        self._refresh_models_js()
        detail = f"新增 {added} 个，已置顶" if added else "列表中已有全部模型"
        self._section.call_js("__setStatus", "pe:fetch_result", f"获取到 {len(self._fetched_models)} 个模型，{detail}。")

    def _on_fetch_failed(self, reason: str = "") -> None:
        if self._disposed:
            return
        from ....dependencies import model_discovery

        self._fetch_meta = {"ts": model_discovery.now_ts_str(), "status": model_discovery.STATUS_UNREACHABLE}
        detail = reason[:150] if reason else "请检查供应商配置后重试"
        self._section.call_js("__setStatus", "pe:fetch_result", f"获取失败，{detail}")

    # ── 登录（OAuth 类）─────────────────────────────

    def _open_register_url(self) -> None:
        cfg = constants.provider_default_config(self._provider_type)
        url = (cfg or {}).get("获取地址", "")
        if url:
            from ....links import open_link

            open_link(url)

    def _set_login_result(self, text: str) -> None:
        self._login_result = text
        self._section.call_js("__setStatus", "pe:login_result", text)

    def _on_auto_login(self) -> None:
        if self._login_running:
            self._abort_login()
            return
        p = provider_catalog.get(self._provider_type)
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
        self._set_login_result("正在等待授权结果。浏览器完成后，请等此处显示授权成功再保存。")
        from ....qt.info_bar import InfoBar, InfoBarPosition
        from ...tab_manager_window import TabManagerWindow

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
        self._set_login_result("登录已中止，未更新凭据。")
        from ....qt.info_bar import InfoBar, InfoBarPosition
        from ...tab_manager_window import TabManagerWindow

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
            self._emit_if_alive("_loginDone", gen, "", str(e))
            return
        if gen != self._login_generation:
            return
        if not result or not result.get("api_key"):
            logger.warning("[ProviderEditWeb] 登录结果为空")
            self._emit_if_alive("_loginDone", gen, "", "登录结果为空")
            return
        self._emit_if_alive("_loginDone", gen, result["api_key"], result.get("info") or "")

    def _accept_login(self, generation: int, api_key: str, info: str) -> None:
        # 旧授权可能已排入 Qt 事件队列，此时用户已切换模板并发起新授权。
        if self._disposed or not self._login_running or generation != self._login_generation:
            return
        if api_key:
            self.loginSuccess.emit(api_key, info)
        else:
            self.loginFailed.emit(info)

    def _on_login_success(self, api_key: str, info: str) -> None:
        if self._disposed or not self._login_running:
            return
        self._reset_login_btn()
        self._write_value("pe:field:api_key", api_key)
        self._section.push_value("pe:field:api_key", api_key)
        self._login_key = api_key
        self._set_login_result("授权成功，DriFox 已收到新凭据。请点击「保存」使其生效。")
        from ....qt.info_bar import InfoBar, InfoBarPosition
        from ...tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or self.window()
        InfoBar.success(
            "登录成功", info or "API Key 已回填，请保存配置", parent=parent, duration=4000,
            position=InfoBarPosition.BOTTOM,
        )

    def _on_login_failed(self, reason: str) -> None:
        if self._disposed:
            return
        self._reset_login_btn()
        self._set_login_result(f"登录失败，未更新凭据。{reason[:120]}")
        from ....qt.info_bar import InfoBar, InfoBarPosition
        from ...tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or self.window()
        InfoBar.error(
            "登录失败", reason[:120], parent=parent, duration=5000,
            position=InfoBarPosition.BOTTOM,
        )

    # ── 保存 / 关闭 ─────────────────────────────────

    def _on_save(self) -> None:
        """保存：取值/判空/组字典交给 provider_save_plan（与原卡同一链路）"""
        from ....dependencies import provider_save_plan

        if self._fetch_running:
            self._section.call_js("__setStatus", "pe:fetch_result", "正在获取模型列表，请等列表更新后再保存。")
            return

        if self._login_running:
            self._set_login_result("尚未收到授权结果，未保存。请等待授权成功，或点击「中止」。")
            return

        if self._provider_type == _CUSTOM_PROVIDER and not str(self._form["api_url"] or "").strip():
            from ....qt.info_bar import InfoBar

            InfoBar.warning("尚未保存", "请填写自定义供应商的 API URL。", parent=self.window())
            return

        plan = provider_save_plan.build_provider_save_plan(
            form_values={
                "api_url": self._form["api_url"],
                "api_key": self._form["api_key"],
                "model": str(self.provider_info.get("模型名称", "") or "").strip(),
                "auth_type": self._auth_type(),
                "capability_type": str(self._form["capability"] or "chat"),
                "name": self._form["config_name"],
                "models": list(self._models),
                "auto_refresh": bool(self._form["auto_refresh"]),
                "health_check": bool(self._form["health_check"]),
                "fetch_meta": self._fetch_meta,
            },
            old_info=self.provider_info,
            extra_fields=dict(self._form["extra"]),
            disabled_models=[m for m in self._models if m in self._disabled],
        )

        if plan["confirm_clear"]:
            from ...common_dialogs import ConfirmDialog
            from ...tab_manager_window import TabManagerWindow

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

        if not self.is_new and self._login_key:
            try:
                recover_provider_login(self._provider_type, self._original_info, plan["payload"], self._login_key)
            except Exception as exc:
                from ....qt.info_bar import InfoBar

                logger.warning(f"保存授权失败（{type(exc).__name__}）")
                InfoBar.error("未保存", "无法更新本机授权，请检查存储后重试。", parent=self.window())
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
