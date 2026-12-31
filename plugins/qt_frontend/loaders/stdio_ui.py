"""独立 UI 逻辑和原生视图。后台试载与协议处理，主线程只做已校验的增量更新。"""

import os
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from weakref import ref

from PyQt5 import sip
from PyQt5.QtCore import QObject, Qt, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from drifox_zero.loaders._stdio_service import StdioLifetime
from drifox_zero.loaders.process_service import ServiceError
from drifox_zero.loaders.stdio_ui import ViewProcess, ViewSpec, bindings, key

from .stdio_controls import render


class Session(QObject):
    finished = pyqtSignal(object)

    def __init__(self, card, group):
        super().__init__()
        self.card, self.group = ref(card), group
        self.lifetime = StdioLifetime()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stdio-ui")
        self.state, self.rows = {}, {}
        self.input_keys = set()
        self.dirty = set()
        self.current = self.candidate = self.native = None
        self.closed = self.busy = False
        self.ticket = self.generation = 0
        self.queue = deque()
        self.paused = False
        self.error = ""
        self.reload_error = ""
        self.finished.connect(self.receive)
        card.destroyed.connect(self.close)
        group.sessions.add(self)
        self.reload()

    def reload(self):
        if self.closed:
            return
        self.ticket += 1
        self.queue = deque(item for item in self.queue if item["type"] != "mount")
        self.queue.append({"type": "mount", "ticket": self.ticket})
        self.dispatch()

    def send_event(self, name, event, patch):
        if self.closed or self.current is None:
            return
        card = self.card()
        if not card or sip.isdeleted(card):
            return
        if event not in ("change", "click", "submit"):
            raise ValueError("未知事件")
        tail = self.queue[-1] if self.queue else {}
        merge = event == "change" and tail.get("event") == "change" and tail["id"] == name
        if not merge and len(self.queue) >= 32:
            self.fail("Busy")
            return
        try:
            item = {"type": "event", "id": key(name), "event": event, "patch": bindings(patch)}
            if patch:
                state = bindings(self.state | patch)
                if self.native is None:
                    render(card, self, self.rows, state, patch, mount=False)
                self.dirty.update(patch)
                self.state = state
        except ValueError:
            self.fail("InvalidBinding")
            return
        # 排队时冻结用户输入，不能把后一个输入冒充为前一次点击的值。
        if self.native:
            self.input_keys.update(patch)
        item["inputs"] = {k: self.state[k] for k in self.input_keys if k in self.state}
        if merge:
            self.queue[-1] = item
        else:
            self.queue.append(item)
        if len(self.queue) >= 32:
            self.paused = True
            card.setEnabled(False)
        self.dispatch()

    def dispatch(self):
        if self.closed or self.busy or not self.queue:
            return
        self.busy = True
        item = self.queue.popleft()
        ticket = item.pop("ticket", None)
        self.dirty = {k for pending in self.queue for k in pending.get("patch", {})}
        item["state"] = self.state | item.pop("inputs", {})
        self.executor.submit(self.run, ticket, item)

    def run(self, ticket, item):
        group = self.group
        image = result = error = None
        try:
            process = self.current
            if ticket is not None:
                if group.spec.view == "appkit" and self.native is None:
                    from .appkit_view import approved_image

                    image = approved_image(group.path)
                self.candidate = process = ViewProcess(
                    group.path, group.name, group.spec, self.lifetime, authorize=group.authorize
                )
            if process is None:
                raise RuntimeError("尚无可用视图进程")
            if self.native is not None:
                self.native.check_grant(group.path)
            result = process.send(item)
        except ServiceError as exc:
            error = type(exc).__name__
        except Exception as exc:
            error = type(exc).__name__
            if ticket is None and process is not None:
                # 超时、协议错位或授权撤回之后，不能再读该连接，也不能重放有副作用的点击。
                process.close()
        if not self.closed:
            self.finished.emit((ticket, result, image, error))
        elif image is not None:
            image[1].cleanup()

    def fail(self, error):
        self.error = error
        card = self.card()
        if card is not None and not sip.isdeleted(card):
            hint = "已保留原界面" if self.current else "请检查入口和运行时授权"
            card.status.setText(f"界面更新失败 · {error} · {hint}")
            card.status.show()

    @pyqtSlot(object)
    def receive(self, outcome):
        ticket, result, image, error = outcome
        card = self.card()
        if self.closed or card is None or sip.isdeleted(card):
            if image is not None:
                image[1].cleanup()
            self.close()
            return
        mount = ticket is not None
        try:
            if mount and ticket != self.ticket:
                return
            if error:
                if mount:
                    self.reload_error = error
                elif error != ServiceError.__name__:
                    self.current = None
                    self.queue = deque(item for item in self.queue if item["type"] == "mount")
                    card.setEnabled(False)
                    self.paused = False
                self.fail(error)
                return
            self.group.check_live()
            before = self.state
            patch = {k: v for k, v in result.get("patch", {}).items() if k not in self.dirty}
            state = bindings(result.get("defaults", {}) | before | patch)
            changed = {
                k: v for k, v in state.items() if k not in before or v != before[k] or type(v) is not type(before[k])
            }
            if self.group.spec.view == "appkit":
                if self.native is None:
                    from .appkit_view import AppKitView

                    native = AppKitView(card, self, image)
                    try:
                        native.patch(state)
                    except Exception:
                        native.close()
                        raise
                    self.native = native
                elif changed:
                    self.native.patch(changed)
            else:
                rows = {r["id"]: r for r in result["controls"]} if mount else self.rows
                render(card, self, rows, state, changed, mount=mount)
                self.rows = rows
                self.input_keys = {
                    r["bind"] for r in rows.values() if r["type"] in ("input", "textarea", "number", "checkbox")
                }
            self.state = state
            if mount:
                prior, self.current, self.candidate = self.current, self.candidate, None
                if prior:
                    self.executor.submit(prior.close)
                if prior is None:
                    card.setEnabled(not self.paused)
                self.generation = ticket
                self.reload_error = ""
            if mount or not self.reload_error:
                self.error = ""
                card.status.hide()
        except Exception as exc:
            if mount:
                self.reload_error = type(exc).__name__
            self.fail(type(exc).__name__)
        finally:
            if image is not None:
                self.executor.submit(image[1].cleanup)
            if self.candidate:
                self.executor.submit(self.candidate.close)
                self.candidate = None
            if self.paused and len(self.queue) < 16:
                self.paused = False
                card.setEnabled(True)
            self.busy = False
            self.dispatch()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.queue.clear()
        self.lifetime.close()
        self.group.sessions.discard(self)
        if self.native is not None:
            self.native.close()

        # 已在启动的进程可能稍后才返回，回收排在它之后，Qt 不 join。
        def retire():
            for process in (self.current, self.candidate):
                if process:
                    process.close()
            self.current = self.candidate = None

        self.executor.submit(retire)
        self.executor.shutdown(wait=False)


class Card(QWidget):
    closed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        if self.group.closed:
            raise RuntimeError("界面已卸载")
        self.widgets = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        self.status = QLabel("正在连接插件…", self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        if self.group.spec.view == "controls":
            layout.addStretch()
        self.session = Session(self, self.group)

    def show_card(self):
        self.show()


class Views:
    def __init__(self, name, path, spec, info):
        self.name, self.path, self.spec, self.info = name, path, spec, info
        self.sessions = set()
        self.closed = False
        if app := QApplication.instance():
            app.aboutToQuit.connect(self.close)

    def check_live(self):
        if self.closed or (self.info is not None and (self.info.load_blocked or self.info.disabled_by_user)):
            raise PermissionError("插件已停用")

    def authorize(self):
        self.check_live()
        if verify := getattr(self.info, "verify_ui_grant", None):
            verify()
        if getattr(self.info, "_manifest_revision", None) and not self.info.manifest_matches_disk():
            raise PermissionError("界面清单已改变")

    def snapshot(self):
        sessions = tuple(self.sessions)
        return {
            "pending": any(s.busy for s in sessions),
            "dormant": not sessions,
            "ready": any(s.current is not None for s in sessions),
            "generation": max((s.generation for s in sessions), default=0),
            "error": next((s.error for s in sessions if s.error), ""),
        }

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if app := QApplication.instance():
                app.aboutToQuit.disconnect(self.close)
        except RuntimeError, TypeError, AttributeError:
            pass
        for session in tuple(self.sessions):
            session.close()


def mount(registry, name, path, manifest, info):
    spec = ViewSpec.parse(manifest)
    if manifest.get("capabilities") or (info is not None and (info.load_blocked or info.disabled_by_user)):
        raise PermissionError("独立界面不接受宿主能力")
    if spec.view == "appkit" and os.environ.get("DRIFOX_REQUIRE_ISOLATED_UI") == "1":
        raise PermissionError("严格隔离模式不允许进程内原生库")
    prior = registry._isolated_ui.get(name)
    if prior:
        if not isinstance(prior, Views) or prior.path != path or prior.spec != spec:
            raise PermissionError("界面声明改变时须重新启用")
        group = prior
        group.info = info
        for session in tuple(group.sessions):
            session.reload()
    else:
        if registry.is_loaded(name) or any(
            name in table
            for table in (registry._windows, registry._floating_cards, registry._sidebar_items, registry._welcome_tabs)
        ):
            raise ValueError("视图标识冲突")
        group = registry._isolated_ui[name] = Views(name, path, spec, info)
        try:
            widget = type("StdioCard", (Card,), {"group": group})
            from ..capabilities.slots import mount_proxy

            mount_proxy(
                registry, name, "card:floating", name, widget_class=widget, container="right",
                title=spec.title, metadata={"primary_entry": "sidebar"},
            )
            registry._loaded_plugins.add(name)
            registry._plugin_paths[name] = str(path)
        except Exception:
            registry.unload_plugin(name)
            raise
    if observe := getattr(getattr(info, "runtime", None), "observe_process", None):
        observe(group)
    registry._ui_signatures[name] = registry._compute_ui_signature(path)
    return True
