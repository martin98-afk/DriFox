"""模型选择卡片：Qt 管理配置与生命周期，Servo 负责列表交互。"""

import json

from PyQt5 import sip
from PyQt5.QtCore import (
    QEasingCurve, QElapsedTimer, QEvent, QObject, QPoint, Qt, QTimer, QVariantAnimation, pyqtSignal, pyqtSlot,
)
from PyQt5.QtGui import QRegion
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ....dependencies import model_metadata
from ....utils.motion import Animations, retarget
from ...capability_badges import build_capability_tooltip, effort_values_of
from ...servo_channel import LocalDocumentTransport
from ...servo_view import ServoView, chat_servo_owner


def _provider_icon_uri(name: str) -> str:
    # 输入区初始化时不提前加载整套供应商编辑页。
    from .provider_display import provider_icon_uri

    return provider_icon_uri(name, 32)


def _format_cost_number(value) -> str:
    """输入栏和选择卡共用，最多三位小数。"""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return f"{value:.3f}".rstrip("0").rstrip(".") or "0"
    return str(value)


def _model_row(model, provider, selected, index, resolve=None, previous=None):
    caps = (resolve or model_metadata.resolve_capabilities_for_model)(model, provider)
    cost = caps.get("cost") or {}
    note = (caps.get("note") or "").strip()
    # 私有网关的长目录常只有名称。仍逐项查询最新能力，但跳过空提示和价格格式化。
    if not (
        cost
        or note
        or caps.get("supports_thinking")
        or caps.get("reasoning_effort_values")
        or caps.get("supports_vision")
    ):
        if previous is not None and previous["tip"] == model and previous["name"] == model and previous["id"] == index:
            return previous if previous["selected"] == selected else previous | {"selected": selected}
        return {
            "id": index,
            "name": model,
            "selected": selected,
            "prices": ["—"] * 3,
            "flags": [False] * 3,
            "note": False,
            "tip": model,
        }
    prices = [_format_cost_number(cost.get(k)) or "—" for k in ("input", "output", "cache_read")]
    details = [model, build_capability_tooltip(caps)]
    if cost:
        details.append("输入 / 输出 / 缓存读：" + " / ".join(prices) + " 美元 / 百万 Token")
        if cost.get("cache_write") is not None:
            details.append(f"缓存写：{_format_cost_number(cost['cache_write'])} 美元 / 百万 Token")
    row = {
        "id": index,
        "name": model,
        "selected": selected,
        "prices": prices,
        "flags": [bool(caps.get("supports_thinking")), bool(effort_values_of(caps)), bool(caps.get("supports_vision"))],
        "note": bool(note),
        "tip": "\n".join(filter(None, [*details, note])),
    }
    return previous if previous == row else row


# 与 ModelConfigCard 同源的分组顺序：二级页由同一份 schema 驱动，
# 两边字段顺序不一致会让人以为配置丢了。
_GROUP_ORDER = [
    ("上下文", ("最大Token", "上下文长度", "最大输出")),
    ("思考", ("思考模式", "思考预算", "思考等级")),
    ("采样", ("温度", "temp", "top_p", "max_new_tokens")),
]
# 数值字段的可编辑下拉档位（2 的幂，另补 200K 这种整数档）
# 两套档位都只留够用的：8K~128K 这种短上下文现在没人配，
# 留着只会把菜单撑长、把当前档顶出可视区。
_CONTEXT_PRESETS = [200000, 500000, 1000000, 2000000, 4000000]
_OUTPUT_PRESETS = [4096, 8192, 16384, 32768, 65536]
_INT_PRESETS = {
    "最大Token": _CONTEXT_PRESETS,
    "上下文长度": _CONTEXT_PRESETS,
    "最大输出": _OUTPUT_PRESETS,
}

def _infer_ui_type(key, value):
    """schema 未收录时的兜底类型判断（与 ModelConfigCard 同规则）。"""
    key_lower = key.lower()
    if "key" in key_lower or ("token" in key_lower and key not in ("最大Token", "上下文长度")):
        return "password"
    # bool 必须排在 int 之前：bool 是 int 子类，True 会落在 slider 的 0~2 区间
    if isinstance(value, bool):
        return "checkbox"
    if isinstance(value, (int, float)):
        return "slider" if 0 <= value <= 2 else "spinbox"
    return "line"

def _param_field(key, value, meta, provider, model_name):
    ui_type = meta.get("ui_type") or _infer_ui_type(key, value)
    label = meta.get("display_name", key)
    if ui_type == "slider":
        info = meta.get("range") or {"min": 0.0, "max": 1.0, "step": 0.01, "type": "float"}
        current = float(value) if value not in (None, "") else info["min"]
        return {
            "key": key, "label": label, "type": "range", "value": current,
            "min": info["min"], "max": info["max"], "step": info["step"],
            "float": info.get("type") == "float",
        }
    if ui_type == "checkbox":
        return {"key": key, "label": label, "type": "switch", "value": bool(value)}
    if ui_type == "combobox":
        options = list(meta.get("options") or [])
        # 思考等级的候选值以 models.dev 该模型的实际能力为准
        if key == "思考等级" and model_name:
            caps = model_metadata.resolve_capabilities_for_model(model_name, provider)
            options = list(caps.get("reasoning_effort_values") or options)
        current = str(value) if value else (options[0] if options else "")
        return {"key": key, "label": label, "type": "select", "value": current, "options": options}
    if ui_type in ("spinbox", "lineedit_int"):
        try:
            text = "" if value in (None, "") else str(int(value))
        except (TypeError, ValueError):
            text = str(value or "")
        return {
            "key": key, "label": label, "type": "int", "value": text,
            # 空值给「自动」占位：兜底补出来的最大输出本来就没有值，
            # 光秃秃一个空框看不出是「没配」还是「坏了」
            "placeholder": "自动" if (ui_type == "lineedit_int" or not text) else "",
            "presets": _INT_PRESETS.get(key, []),
        }
    if ui_type == "password":
        return {"key": key, "label": label, "type": "password", "value": str(value or "")}
    return {"key": key, "label": label, "type": "text", "value": str(value or "")}

def _param_groups(config, provider, model_name):
    """把配置快照转成网页可渲染的分组字段列表。"""
    from ....dependencies import constants

    items, seen = [], set()
    for key, value in config.items():
        meta = constants.PARAM_SCHEMA.get(key, {})
        if meta.get("hide_in_card"):
            continue
        if key == "思考等级" and model_name:
            caps = model_metadata.resolve_capabilities_for_model(model_name, provider)
            if caps.get("thinking_param") != "reasoning_effort" or not caps.get("reasoning_effort_values"):
                continue
        display = meta.get("display_name", key)
        if display in seen:
            continue
        seen.add(display)
        items.append((meta.get("order", 999), key, value, meta))
    items.sort(key=lambda item: item[0])
    # 「最大输出」不在 DEFAULT_MODEL_PARAMS 里，配置可能压根没这个键；但对用户
    # 它是和上下文长度并列的常用参数，缺了像是功能被砍了 → 补一个空值项。
    if not any(key == "最大输出" for _o, key, _v, _m in items):
        meta = constants.PARAM_SCHEMA.get("最大输出", {})
        items.append((meta.get("order", 101), "最大输出", "", meta))
        items.sort(key=lambda item: item[0])

    groups, used = [], set()
    for group_name, keys in _GROUP_ORDER:
        fields = [_param_field(k, v, m, provider, model_name) for _o, k, v, m in items if k in keys]
        used.update(k for _o, k, _v, _m in items if k in keys)
        if fields:
            groups.append({"name": group_name, "fields": fields})
    rest = [_param_field(k, v, m, provider, model_name) for _o, k, v, m in items if k not in used]
    if rest:
        groups.append({"name": "其他", "fields": rest})
    return groups


class _PickerBridge(QObject):
    def __init__(self, card, channel):
        super().__init__(channel)
        self.card = card

    @pyqtSlot()
    def ready(self):
        if self is self.card._bridge:
            # 预热完成和点击同拍时，首个 renderPicker 也必须拿到本次的目录。
            if self.card._catalog_timer.isActive():
                self.card._catalog_timer.stop()
                self.card.providersRequested.emit()
            self.card._ready = True
            if not self.card.isVisible():
                # 仅悬停预热或加载途中已收起，显示时由 ServoView 自动恢复。
                self.card._view.setFramesPaused(True)
            self.card._push(reset=True)
            self.card._flush_params()

    @pyqtSlot(int, int)
    def choose(self, revision, index):
        card = self.card
        if self is card._bridge and revision == card._revision and 0 <= index < len(card._choices):
            card.modelSelected.emit(*card._choices[index])

    @pyqtSlot(str)
    def edit(self, provider):
        if self is self.card._bridge:
            self.card.editRequested.emit(str(provider))

    @pyqtSlot()
    def create(self):
        if self is self.card._bridge:
            self.card.addRequested.emit()

    @pyqtSlot()
    def params(self):
        if self is self.card._bridge:
            self.card.paramsRequested.emit()

    @pyqtSlot(str, str)
    def runtimeChosen(self, session_id, runtime_id):
        if self is self.card._bridge and self.card.showing_params:
            self.card.runtimeSelected.emit(session_id, runtime_id)

    @pyqtSlot(str)
    def paramsChanged(self, text):
        if self is self.card._bridge:
            self.card._on_params_changed(text)

    @pyqtSlot()
    def paramsBack(self):
        if self is self.card._bridge:
            self.card._on_params_back()

    @pyqtSlot()
    def dismiss(self):
        if self is self.card._bridge:
            self.card.closeRequested.emit()

    @pyqtSlot(int, int)
    def height(self, epoch, value):
        """恢复视口时可能先收到旧搜索结果的高度，仅接受本次展开后的测量。"""
        if self is self.card._bridge and epoch == self.card._show_epoch:
            self.card._on_web_height(int(value))


def _same_catalog(previous, current):
    """仅选中状态可增量下发。价格、能力、顺序或图标变化都需要新快照。"""
    if len(previous) != len(current):
        return False
    for old, new in zip(previous, current):
        if old["name"] != new["name"] or old["icon"] != new["icon"] or len(old["models"]) != len(new["models"]):
            return False
        for before, after in zip(old["models"], new["models"]):
            if before != after and before | {"selected": after["selected"]} != after:
                return False
    return True


class ModelSelectorCardContent(QWidget):
    providersRequested = pyqtSignal()
    modelSelected = pyqtSignal(str, str)
    editRequested = pyqtSignal(str)
    addRequested = pyqtSignal()
    paramsRequested = pyqtSignal()
    paramsApplied = pyqtSignal(dict)
    runtimeSelected = pyqtSignal(str, str)
    closeRequested = pyqtSignal()
    heightChanged = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._params_open = False
        self._params_payload = None
        self._view = self._bridge = None
        self._ready = False
        self._revision = 0
        self._catalog_revision = 0
        self._show_epoch = 0
        self._sent = -1
        self._web_height = 0
        self._groups = []
        self._empty_provider = ""
        self._loading = False
        self._choices = []
        self._icons = []
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self._release)
        self._catalog_timer = QTimer(self)
        self._catalog_timer.setSingleShot(True)
        self._catalog_timer.timeout.connect(self.providersRequested)

    def request_providers(self):
        if self._ready:
            self.providersRequested.emit()
        else:
            self._catalog_timer.start(0)

    def set_providers_data(
        self, provider_models, current_provider, current_model, display_to_provider_name=None, *, loading=False
    ):
        self._catalog_timer.stop()
        with model_metadata.model_display_batch() as resolve:
            groups, choices, self._icons, empty_provider = self._build_catalog(
                provider_models, current_provider, current_model, display_to_provider_name, resolve
            )
        if groups:
            empty_provider = ""
        state_changed = loading != self._loading or empty_provider != self._empty_provider
        if groups != self._groups or state_changed:
            self._revision += 1
            self._loading = loading
            if state_changed or not _same_catalog(self._groups, groups):
                self._catalog_revision = self._revision
            self._empty_provider = empty_provider
            self._groups, self._choices = groups, choices
            self._push(reset=False)

    def _build_catalog(self, provider_models, current_provider, current_model, display_to_provider_name, resolve):
        names = display_to_provider_name or {}
        current_key = current_model.strip().casefold() if current_model else ""
        groups, choices, icons = [], [], []
        empty_provider = ""
        for display, models, _ in provider_models:
            if not empty_provider or display == current_provider:
                empty_provider = display
            provider = names.get(display, display)
            rows, seen = [], set()
            old = self._groups[len(groups)]["models"] if len(groups) < len(self._groups) else ()
            for model in models:
                key = model.strip().casefold()
                if not key or key in seen:
                    continue
                seen.add(key)
                selected = display == current_provider and key == current_key
                previous = old[len(rows)] if len(rows) < len(old) else None
                rows.append(_model_row(model, provider, selected, len(choices), resolve, previous))
                choices.append((display, model))
            if rows:
                groups.append({"name": display, "icon": _provider_icon_uri(provider), "models": rows})
                icons.append(provider)
        return groups, choices, icons, empty_provider

    def _push(self, *, reset):
        if not self._ready or not self.isVisible():
            return
        changed = self._sent != self._revision
        if not changed and not reset:
            return
        # 隐藏期允许多次更新。只要有未发送的目录变更，就不能只发勾选项。
        full = self._sent < self._catalog_revision
        payload = json.dumps(self._groups, ensure_ascii=False) if full else "null"
        selection = "null"
        if changed and not full:
            selection = json.dumps([m["id"] for group in self._groups for m in group["models"] if m["selected"]])
        provider = json.dumps(self._empty_provider)
        self._view.runJavaScript(
            f"window.renderPicker({self._revision},{payload},{json.dumps(reset)},"
            f"{provider},{self._show_epoch},{selection},{json.dumps(self._loading)})"
        )
        self._sent = self._revision

    def prepare_view(self):
        """悬停时可提前启动本地页面，模型数据仍在显示时下发。"""
        if self._view is not None:
            return
        from .web_pages import model_selector

        view = self._view = ServoView(self, transparent=True, chat_owner=chat_servo_owner(self))
        view.enableDocumentWheel()
        # 独立浮窗不随主窗分栏拉伸，不能用分栏预览的旧图覆盖首帧。
        view._preview_splitter_resize = False
        self._layout.addWidget(view)
        view.resize(self.size())
        channel = QWebChannel(view)
        self._bridge = _PickerBridge(self, channel)
        channel.registerObject("picker", self._bridge)
        self._transport = LocalDocumentTransport(view, channel, "connectPicker")
        view.setHtml(model_selector.document())
        self._transport.bind_document(view.url())
        if not self.isVisible():
            # 仅悬停未打开时，短暂保留即可。
            self._idle.start(15000)

    def showEvent(self, event):
        super().showEvent(event)
        self._show_epoch += 1
        self._idle.stop()
        self._web_height = 0
        self.prepare_view()
        self._view.setFocus()
        self._push(reset=True)

    def hideEvent(self, event):
        self._catalog_timer.stop()
        # 浮层常驻时也要结束二级页，避免重开时焦点在被遮住的搜索框。
        if self._params_open:
            self._params_open = False
            if self._ready and self._view is not None:
                self._view.runJavaScript("window.showList(true)")
        super().hideEvent(event)
        # 保活 5 分钟：Servo 进程冷启动到出首帧约 250ms，30s 就回收会让
        # 用户每次点开模型选择都重走一遍「点了没内容」。空闲期仍会按时释放。
        self._idle.start(300000)

    def _release(self):
        if self._view is not None and not self.isVisible():
            self._ready = False
            self._sent = -1
            self._layout.removeWidget(self._view)
            self._view.deleteLater()
            self._view = self._bridge = self._transport = None

    def refresh_style(self):
        if not self._view:
            return
        from .web_pages import model_selector

        if self._ready:
            css = json.dumps(model_selector.theme())
            self._view.runJavaScript(f"document.getElementById('theme').textContent={css};layout()")
        for group, provider in zip(self._groups, self._icons):
            icon = _provider_icon_uri(provider)
            if group["icon"] != icon:
                group["icon"] = icon
                self._revision += 1
                self._catalog_revision = self._revision
        self._push(reset=False)

    def _on_web_height(self, value: int):
        """网页内容高度 → 浮层收缩。

        列表自带 max-height，这里拿到的是最终可视高度；只做安全钳制，
        避免布局中途量到 0 或整页高度把浮层顶出屏幕。
        """
        value = max(120, min(int(value), 720))
        if not self.isVisible() or value == self._web_height:
            return
        self._web_height = value
        self.heightChanged.emit(value)

    # ── 二级页：模型参数（网页渲染，Qt 只构造并下发字段描述） ──────

    def show_params(self, title: str, config: dict, model_name: str, *, runtime=None):
        payload = {
            "subtitle": f"{title} · {model_name}" if model_name else title,
            "groups": _param_groups(config, title, model_name),
        }
        if runtime:
            payload["groups"].insert(0, {"name": "当前会话", "fields": [runtime]})
        self._params_payload = json.dumps(payload, ensure_ascii=False)
        self._params_open = True
        self._flush_params()

    def _flush_params(self):
        """网页就绪后下发参数页；未就绪则等 ready 回调补发。"""
        if not self._params_open or self._params_payload is None:
            return
        if not self._ready or self._view is None:
            return
        self._view.runJavaScript(f"window.renderParams({self._params_payload})")

    def show_list(self):
        self._params_open = False
        if self._ready and self._view is not None:
            self._view.runJavaScript("window.showList()")
            self._view.setFocus()

    def _on_params_back(self):
        """网页自己已经切回列表，这里只同步状态，不再回推一次切换。"""
        self._params_open = False

    def _on_params_changed(self, text: str):
        """网页把改动整体回传（含空值/删除），交给宿主写回配置。"""
        try:
            values = json.loads(text)
        except (TypeError, ValueError):
            return
        if isinstance(values, dict):
            self.paramsApplied.emit(values)

    @property
    def showing_params(self) -> bool:
        return self._params_open


class ModelSelectorPopup(QWidget):
    """选模浮层：锚定模型按钮上方，点外部或切走即收。

    与项目菜单同构（Qt.Tool + 自绘圆角面）：不再占对话区槽位，
    高度跟网页内容走，打开时盖在消息之上。
    """

    WIDTH = 562
    MIN_HEIGHT = 160
    MAX_HEIGHT = 760
    _loading_hint: QLabel | None = None
    _opens_below = False
    _geo_top = 0

    def __init__(self, anchor=None, parent=None):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setObjectName("modelPickerPopup")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._anchor = anchor
        self._content_height = 0
        # 只裁剪子控件：原生窗口与 Servo 视口在展开期间都保持不动。
        self.surface = QFrame(self)
        self.surface.setObjectName("modelPickerSurface")
        self._surface_layout = QVBoxLayout(self.surface)
        self._surface_layout.setContentsMargins(1, 1, 1, 1)
        self.content = None
        self._pending_height = 0
        # 页面失联时也要能展开，露出 Servo 的错误提示。
        self._waiting_frame = False
        self._open_timer = QTimer(self)
        self._open_timer.setSingleShot(True)
        self._open_timer.timeout.connect(self._on_open_timeout)
        self._height_timer = QTimer(self)
        self._height_timer.setSingleShot(True)
        self._height_timer.timeout.connect(self._apply_height)
        # 内容高度变化（首次排版才有真值 / 换宽窄档）时用它平滑长高
        self._full_anim = QVariantAnimation(self)
        self._full_anim.valueChanged.connect(self._on_full_height)
        self._reveal_progress = 0.0
        self._full_height = 0
        self._pending_full = False
        self._geo_x = 0
        self._geo_bottom = 0
        self._dismissing = False
        self._reveal = QVariantAnimation(self)
        self._reveal.setStartValue(0.0)
        self._reveal.setEndValue(0.0)
        self._reveal.valueChanged.connect(self._on_reveal)
        self._init_frame_timer()
        self.refresh_style()

    def _init_frame_timer(self):
        self._frame_clock = QElapsedTimer()
        self._frame_timer = QTimer(self)
        self._frame_timer.setTimerType(Qt.PreciseTimer)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.timeout.connect(self._advance_reveal)

    def migrate_live(self, *, changes, undo):
        # 旧实例只自动补字面量，QTimer 和信号连接不会随 __init__ 的更新重放。
        if not hasattr(self, "_frame_timer"):
            self._init_frame_timer()
            undo.callback(self._frame_timer.deleteLater)
            undo.callback(delattr, self, "_frame_timer")
            undo.callback(delattr, self, "_frame_clock")
            if self.isVisible():
                undo.after_commit(self._recover_reveal)
        return True

    def _recover_reveal(self):
        # 已经卡在零进度或关闭途中时，透明 Tool 窗仍在全局过滤鼠标按下。
        if self._dismissing or self._reveal_progress <= 0:
            self._dismissing = False
            self.hide()
        else:
            self._sync_geometry()

    def attach_content(self, content):
        self.content = content
        content.heightChanged.connect(self.set_content_height)
        self._surface_layout.addWidget(content)

    def refresh_style(self):
        from ....utils.design_tokens import Colors

        self.setStyleSheet(
            "QWidget#modelPickerPopup { background: transparent; border: none; }"
            f"QFrame#modelPickerSurface {{ background: {Colors.CARD_BG.format(alpha=255)};"
            f" border: 1px solid {Colors.BORDER}; border-radius: 12px; }}"
            f"QLabel#pickerLoading {{ background: {Colors.CARD_BG.format(alpha=255)}; color: {Colors.TEXT_SECONDARY};"
            f" border: 1px solid {Colors.BORDER}; border-radius: 10px; padding: 8px 14px; }}"
        )
        if self.content is not None:
            self.content.refresh_style()

    def prepare_view(self):
        if not self.isVisible() and self.content is not None and self.content._view is None:
            self._sync_geometry()
            self._surface_layout.activate()
            self.content.prepare_view()

    def set_content_height(self, height):
        """展开前直接采用列表实测高度，展开后的搜索、折叠和翻页仍去抖 60ms。"""
        height = max(self.MIN_HEIGHT, min(int(height), self.MAX_HEIGHT))
        self._pending_height = height
        if self._open_timer.isActive():
            # 此时浮层完全透明，直接定好最终视口，避免展开后再跑一次高度动画。
            self._content_height = height
            self._sync_geometry()
            # 网页量到高度时，Servo 可能还在画旧视口。等新帧再揭开窗口。
            view = self.content._view
            if view is None:
                self._start_reveal()
            elif not self._waiting_frame:
                self._waiting_frame = True
                view.framePresented.connect(self._on_open_frame)
                # 慢启动提示已经显示时，保留原来的失联期限。
                if self._loading_hint is None:
                    self._open_timer.start(250)
            return
        if not self.isVisible():
            self._content_height = height
            return
        self._height_timer.start(60)

    def _apply_height(self):
        height = self._pending_height
        if height == self._content_height:
            return
        self._content_height = height
        if self._reveal.state() != QVariantAnimation.Stopped and self._reveal_progress < 1.0:
            # 展开动画正在跑：此时改全高会让可见区域中途回缩，
            # 观感是「弹到一半又缩回去」。先记账，动画收尾再应用。
            self._pending_full = True
            return
        if self.isVisible():
            self._sync_geometry()
        self._pending_full = False

    def show_at(self, anchor=None):
        """锚定到按钮并展开。关闭动画中途再来一次会从当前进度续回全开。"""
        if anchor is not None and anchor is not self._anchor:
            self._sync_anchor(0.0)
            self._anchor = anchor
        self._dismissing = False
        was_visible = self.isVisible()
        self._sync_geometry()
        if not was_visible:
            self._reveal.stop()
            self._reveal_progress = 0.0
            self._apply_reveal()
            if self.content is not None:
                self._open_timer.start(500 if self.content._ready else 180)
            self.show()
        self.raise_()
        self.activateWindow()
        if not self._open_timer.isActive():
            self._start_reveal()

    def _on_open_timeout(self):
        # 高度回报只说明排版完成。等待首帧期间也沿用轻量提示，避免露出空白底栏。
        if (
            self._loading_hint is None
            and self.content is not None
            and self.content._view is not None
            and (self._waiting_frame or not self.content._web_height)
            and self.isVisible()
            and not self._dismissing
        ):
            hint = self._loading_hint = QLabel("正在加载模型…", self)
            hint.setObjectName("pickerLoading")
            hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            hint.adjustSize()
            self._place_loading_hint()
            hint.show()
            self._open_timer.start(1200)  # 页面失联仍按原路径显示宿主错误。
            return
        self._start_reveal()

    def _place_loading_hint(self):
        hint = self._loading_hint
        if hint is not None:
            anchor = self._anchor
            above = anchor is None or self.y() < anchor.mapToGlobal(QPoint()).y()
            hint.move(0, self.height() - hint.height() if above else 0)

    def _on_open_frame(self):
        view = self.content._view
        image = view._image
        scale = view.devicePixelRatioF()
        if image.width() != round(view.width() * scale) or image.height() != round(view.height() * scale):
            return
        # 同尺寸首帧可能是透明图或旧版面被截短。底边须同时有背景和圆角。
        bottom = image.height() - 1
        if image.pixelColor(image.width() // 2, bottom).alpha() and not image.pixelColor(0, bottom).alpha():
            self._start_reveal()

    def _stop_waiting(self):
        self._open_timer.stop()
        if self._loading_hint is not None:
            self._loading_hint.hide()
            self._loading_hint.deleteLater()
            self._loading_hint = None
        if self._waiting_frame:
            self.content._view.framePresented.disconnect(self._on_open_frame)
            self._waiting_frame = False

    def _start_reveal(self):
        try:
            self._stop_waiting()
            if self.isVisible() and not self._dismissing:
                self._animate_reveal(1.0)
        except Exception:
            self.hide()
            raise

    def _sync_geometry(self):
        point = QPoint(0, 0)
        screen = None
        if self._anchor is not None:
            point = self._anchor.mapToGlobal(QPoint(0, 0))
            screen = QApplication.screenAt(point)
        screen = screen or self.screen() or QApplication.primaryScreen()
        bounds = screen.availableGeometry()
        width = min(self.WIDTH, max(320, bounds.width() - 24))
        height = min(self._content_height or 380, max(self.MIN_HEIGHT, bounds.height() - 80)) + 2
        x = min(max(point.x(), bounds.left() + 8), bounds.right() - width + 1)
        above = point.y() - height - 8
        below = point.y() + (self._anchor.height() if self._anchor is not None else 0) + 8
        # 搜索缩短列表时保持当前展开方向，避免浮层从按钮的一侧跳到另一侧。
        keep_below = self.isVisible() and self._opens_below and below + height <= bounds.bottom() + 1
        y = below if above < bounds.top() + 8 or keep_below else above
        y = min(max(y, bounds.top() + 8), bounds.bottom() - height + 1)
        self.setFixedWidth(width)
        self._geo_x = x
        self._geo_bottom = y + height
        self._geo_top = y
        self._opens_below = y >= below and self._anchor is not None and self._anchor.isVisible()
        # 仅对已展开后的内容变化做过渡，首次测量时直接定高。
        if self._full_height <= 0 or not self.isVisible() or self._dismissing or self._reveal_progress <= 0.01:
            self._full_anim.stop()
            self._full_height = height
        elif abs(height - self._full_height) >= 2:
            if not retarget(
                self._full_anim,
                self._full_height,
                height,
                duration=Animations.SLOW_MS,
                curve=Animations.EASE_ENTER,
                epsilon=1.0,
            ):
                self._full_height = height
        else:
            self._full_anim.stop()
            self._full_height = height
        self._place_surface()

    def _on_full_height(self, value):
        self._full_height = float(value)
        self._place_surface()

    def _place_surface(self):
        # 顶层窗只在排版时定位。分数缩放下逐帧改 y 和高度会导致底边跳 1px。
        full = round(self._full_height)
        y = self._geo_top if self._opens_below else self._geo_bottom - full
        self.setGeometry(self._geo_x, y, self.width(), full)
        self.surface.setGeometry(self.rect())
        if self._loading_hint is not None:
            self._place_loading_hint()
        self._apply_reveal()

    def _on_reveal(self, value):
        was = self._reveal_progress
        self._reveal_progress = max(0.0, min(1.0, float(value)))
        self._apply_reveal()
        if was < 1.0 <= self._reveal_progress and self._pending_full:
            self._pending_full = False
            if self.isVisible():
                self._sync_geometry()

    def _sync_anchor(self, progress):
        if self._anchor is not None and not sip.isdeleted(self._anchor):
            update = getattr(self._anchor, "set_popup_progress", None)
            if update is not None:
                update(progress)

    def _apply_reveal(self):
        """从靠近入口的一侧揭开。零进度的裁剪区放在窗外，空 mask 代表完全展开。"""
        self._sync_anchor(self._reveal_progress)
        full = self.surface.height()
        height = round(full * self._reveal_progress)
        if height < full:
            top = 0 if self._opens_below and height else full - height
            self.surface.setMask(QRegion(0, top, self.width(), max(1, height)))
        else:
            self.surface.clearMask()

    def _advance_reveal(self):
        # Qt5 的全局动画时钟约 16ms 一拍。高刷屏按实际耗时推进，迟到不补旧帧。
        if self._reveal.state() != QVariantAnimation.Paused:
            return
        ms = self._frame_clock.nsecsElapsed() / 1e6
        self._reveal.setCurrentTime(round(ms))
        if self._reveal.state() == QVariantAnimation.Paused:
            next_ms = (round(ms / self._frame_ms) + 1) * self._frame_ms
            self._frame_timer.start(max(1, round(next_ms - self._frame_clock.nsecsElapsed() / 1e6)))

    def _animate_reveal(self, target):
        self._frame_timer.stop()
        rising = target > self._reveal_progress
        duration = Animations.ENTER_MS if rising else Animations.EXIT_MS
        # 连点反向只走剩余距离，避免几像素的收尾继续占住整个退出时长。
        duration = round(duration * max(1 / 3, abs(target - self._reveal_progress)))
        started = retarget(
            self._reveal,
            self._reveal_progress,
            target,
            duration=duration,
            curve=QEasingCurve.InOutSine,
            epsilon=0.001,
            on_finished=self._on_reveal_finished if target <= 0.0 else None,
        )
        if started:
            hz = min(self.screen().refreshRate(), 120)
            if hz > 65:
                self._reveal.pause()
                self._frame_ms = 1000 / hz
                self._frame_clock.start()
                self._frame_timer.start(round(self._frame_ms))
            return
        # 减少动态效果或已到位：直接定格，保留状态变化、去掉运动过程
        self._reveal_progress = target
        self._apply_reveal()
        if target <= 0.0:
            self._on_reveal_finished()

    def _on_reveal_finished(self):
        if self._dismissing:
            self._dismissing = False
            self.close()

    @property
    def is_closing(self) -> bool:
        """收起动画进行中：窗口仍可见，但已在离场。"""
        return self._dismissing

    def dismiss(self):
        """反向展开再关闭：点外部、Esc、切走 app 都走这里。"""
        if self._dismissing or not self.isVisible():
            return
        try:
            self._stop_waiting()
            self._full_anim.stop()
            self._dismissing = True
            self._animate_reveal(0.0)
        except Exception:
            self.hide()
            raise

    def showEvent(self, event):
        super().showEvent(event)
        # Tool 窗口没有 popup grab：点外部关闭、切到别的 app 关闭都在 app 级过滤器里补。
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def hideEvent(self, event):
        # 先释放应用级拦截；动画清理失败也不能让整个窗口失去鼠标响应。
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._dismissing = False
        self._stop_waiting()
        self._height_timer.stop()
        self._frame_timer.stop()
        self._reveal.stop()
        self._reveal_progress = 0.0
        self._sync_anchor(0.0)
        self._full_anim.stop()
        self._pending_full = False
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        kind = event.type()
        if not self.isVisible() or self._dismissing:
            return super().eventFilter(watched, event)
        if kind == QEvent.MouseButtonPress:
            pos = self.surface.mapFromGlobal(event.globalPos())
            mask = self.surface.mask()
            if not self.surface.rect().contains(pos) or (not mask.isEmpty() and not mask.contains(pos)):
                self.dismiss()
                # 吞掉这次按下：等价 popup 的 WA_NoMouseReplay，禁止下层控件
                # 在浮层关闭后「接力」响应（否则点模型按钮会关掉又立刻重开）。
                return True
        elif kind == QEvent.ApplicationDeactivate:
            self.dismiss()
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.dismiss()
        else:
            super().keyPressEvent(event)
