"""Qt 与网页供应商编辑器共用的请求生命周期和保存流程。"""

import inspect
import threading
import weakref
from typing import TYPE_CHECKING

from loguru import logger
from PyQt5.QtCore import pyqtBoundSignal, pyqtSignal
from PyQt5.QtWidgets import QWidget

from ....dependencies import constants, provider_catalog
from ....utils.provider_ui_meta import recover_provider_login


class ProviderForm(QWidget):
    """后台只读请求参数，所有表单状态变更都回到界面线程。"""

    if TYPE_CHECKING:
        saved: pyqtBoundSignal
        closed: pyqtBoundSignal
        _fetchDone: pyqtBoundSignal
        fetchSuccess: pyqtBoundSignal
        fetchFailed: pyqtBoundSignal
        _loginDone: pyqtBoundSignal
        loginSuccess: pyqtBoundSignal
        loginFailed: pyqtBoundSignal
    else:
        saved = pyqtSignal(str, dict)
        closed = pyqtSignal()
        _fetchDone = pyqtSignal(int, object, object, str)
        fetchSuccess = pyqtSignal(list)
        fetchFailed = pyqtSignal(str)
        _loginDone = pyqtSignal(int, str, str)
        loginSuccess = pyqtSignal(str, str)
        loginFailed = pyqtSignal(str)

    def __init__(self, provider_name, provider_info, is_new, parent, preset_provider):
        super().__init__(parent)
        self._disposed = False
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
        self._login_key = ""
        self._login_generation = 0
        self._login_running = False
        self._login_cancel = None
        self._fetchDone.connect(self._accept_fetch)
        self._loginDone.connect(self._accept_login)
        self.fetchSuccess.connect(self._on_fetch_success)
        self.fetchFailed.connect(self._on_fetch_failed)
        self.loginSuccess.connect(self._on_login_success)
        self.loginFailed.connect(self._on_login_failed)

    def _start_worker(self, worker, *args, **kwargs):
        # 钩子可能长时间阻塞，线程不能通过绑定方法留住整个设置窗口。
        owner = weakref.proxy(self)

        def run():
            try:
                worker(owner, *args, **kwargs)
            except ReferenceError:
                pass  # 已关闭，表单被释放

        threading.Thread(target=run, daemon=True).start()

    def _invalidate_fetch(self):
        self._fetch_generation += 1
        self._set_fetch_running(False)
        self._fetch_meta = {}
        self._fetched_models = []
        self._filtered_out_models = []

    def _request_models(self, provider_name, api_url, api_key, auth, capability):
        if self._disposed or self._fetch_running:
            return
        provider = provider_catalog.get(provider_name)
        hook = provider.capabilities.get("models_hook") if provider else None
        if hook is not None:
            config = {
                "API_URL": api_url,
                "API_KEY": api_key,
                "模型名称": str(self.provider_info.get("模型名称", "") or ""),
                "认证方式": auth,
            }
            args = (hook, config)
        else:
            if not api_url or (not api_key and auth.lower() != "none"):
                self._missing_fetch_field("API URL" if not api_url else "API Key")
                return
            from .provider_edit_card import fetch_provider_models

            args = (fetch_provider_models, api_url, api_key, provider_name, auth, capability)

        self._fetch_generation += 1
        self._set_fetch_running(True)
        self._start_worker(type(self)._do_fetch_thread, *args, generation=self._fetch_generation)

    def _do_fetch_thread(self, fetch_func, *args, generation=None):
        if generation is None:
            generation = self._fetch_generation
        try:
            result = fetch_func(*args)
            # 内置接口返回 (models, filtered_out, status)，插件可只返回模型列表。
            models, removed = result, ()
            if isinstance(result, tuple):
                models = result[0]
                if len(result) > 1:
                    removed = result[1]
            # 防止把接口错误文本拆成单个字符，或把错误对象的键装进模型目录。
            if any(isinstance(items, (str, bytes, dict)) for items in (models, removed)):
                raise ValueError("模型接口未返回有效列表")
            models, removed = list(models), list(removed)
        except Exception as exc:
            logger.warning(f"获取模型列表失败（{type(exc).__name__}）")
            self._emit_if_alive("_fetchDone", generation, [], [], str(exc))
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

    def _open_register_url(self):
        cfg = constants.provider_default_config(self._provider_def_name())
        url = (cfg or {}).get("获取地址")
        if url:
            from ....links import open_link

            open_link(url)

    def _notify(self, level: str, title: str, content: str, duration: int):
        from ....qt.info_bar import InfoBar, InfoBarPosition
        from ...tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or self.window()
        getattr(InfoBar, level)(title, content, parent=parent, duration=duration, position=InfoBarPosition.BOTTOM)

    def _connection_changed(self):
        self._invalidate_fetch()
        if self._login_running:
            self._abort_login()

    def _on_auto_login(self):
        if self._disposed:
            return
        if self._login_running:
            self._abort_login()
            return
        provider = provider_catalog.get(self._provider_def_name())
        hook = provider.capabilities.get("login_hook") if provider else None
        if hook is None:
            return
        self._login_generation += 1
        gen = self._login_generation
        self._login_running = True
        # 每次登录持有自己的取消事件，旧线程不会中止下一次授权。
        cancel = self._login_cancel = threading.Event()
        self._set_login_busy(True)
        self._set_login_result("正在等待授权结果。浏览器完成后，请等此处显示授权成功再保存。")
        hint = str(provider.capabilities.get("login_hint") or "") or (
            "已打开浏览器等待授权，完成后自动回填（可点「中止」退出，最长等待 5 分钟）"
        )
        self._notify("info", "登录", hint, 10000)
        self._start_worker(type(self)._do_login_thread, hook, gen, cancel)

    def _abort_login(self):
        self._login_generation += 1
        if self._login_cancel is not None:
            self._login_cancel.set()
        self._reset_login_btn()
        self._set_login_result("登录已中止，未更新凭据。")
        self._notify("info", "已中止登录", "登录已中止，可随时重新发起。", 3000)

    def _reset_login_btn(self):
        self._login_running = False
        self._login_cancel = None
        self._set_login_busy(False)

    def _on_login_success(self, api_key: str, info: str):
        if self._disposed or not self._login_running:
            return
        self._reset_login_btn()
        self._fill_login_key(api_key)
        self._login_key = api_key
        self._set_login_result("授权成功，DriFox 已收到新凭据。请点击「保存」使其生效。")
        self._notify("success", "登录成功", info or "API Key 已回填，请保存配置", 4000)

    def _on_login_failed(self, reason: str):
        if self._disposed:
            return
        self._reset_login_btn()
        self._set_login_result(f"登录失败，未更新凭据。{reason[:120]}")
        self._notify("error", "登录失败", reason[:120], 5000)

    @staticmethod
    def _hook_accepts_cancel(hook) -> bool:
        # 不能以捕获 TypeError 后重试来判断，避免重复发起授权。
        try:
            params = inspect.signature(hook).parameters
        except TypeError, ValueError:
            return False
        return "cancel_event" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

    def _do_login_thread(self, hook, gen=0, cancel_event=None):
        try:
            result = hook(cancel_event=cancel_event) if self._hook_accepts_cancel(hook) else hook()
            key = str((result or {}).get("api_key") or "")
            info = str(result.get("info") or "") if key else "登录结果为空"
        except Exception as exc:
            key, info = "", str(exc)
        if self._disposed or gen != self._login_generation:
            return
        if threading.current_thread() is threading.main_thread():
            self._publish_login(key, info)
        else:
            self._emit_if_alive("_loginDone", gen, key, info)

    def _accept_login(self, generation: int, api_key: str, info: str):
        # 旧授权可能已排入 Qt 事件队列，此时用户已中止或切换供应商。
        if not self._disposed and self._login_running and generation == self._login_generation:
            self._publish_login(api_key, info)

    def _publish_login(self, api_key, info):
        if api_key:
            self.loginSuccess.emit(api_key, info)
        else:
            self.loginFailed.emit(info)

    def _save_plan(self, provider_name, plan):
        if plan["confirm_clear"]:
            # 用户清空了列表但旧列表非空：确认后才允许存空（旧逻辑会静默恢复旧数据）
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
                recover_provider_login(provider_name, self._original_info, plan["payload"], self._login_key)
            except Exception as exc:
                from ....qt.info_bar import InfoBar

                logger.warning(f"保存授权失败（{type(exc).__name__}）")
                InfoBar.error("未保存", "无法更新本机授权，请检查存储后重试。", parent=self.window())
                return
        self.provider_info = plan["payload"]
        self.saved.emit(provider_name, self.provider_info)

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
