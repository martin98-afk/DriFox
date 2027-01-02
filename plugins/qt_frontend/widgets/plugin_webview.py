"""插件 WebView。宿主生成的本地页和 HTTP(S) 网页使用各自的 Servo 进程。"""

from html import escape
import re
import time
from typing import TYPE_CHECKING

from PyQt5 import sip
from PyQt5.QtCore import QObject, Qt, QTimer, QUrl, pyqtSignal
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from .servo_view import ServoView
from .web_title_bar import install_web_title_bar


class WebHistory(QObject):
    if TYPE_CHECKING:

        def parent(self) -> "WebView": ...

    def clear(self):
        self.parent()._servo_request("clear_history")

    def canGoBack(self):
        return self.parent()._view.can_go_back

    def canGoForward(self):
        return self.parent()._view.can_go_forward

    def back(self):
        self.parent().back()

    def forward(self):
        self.parent().forward()


class WebPage(QObject):
    if TYPE_CHECKING:

        def parent(self) -> "WebView": ...

    def __init__(self, view):
        super().__init__(view)
        self._channel = None
        self._transport = None

    def webChannel(self):
        if self._channel is not None and sip.isdeleted(self._channel):
            self._channel = None
        return self._channel

    def setWebChannel(self, channel, worldId=0):
        if worldId != 0:
            raise ValueError("Servo WebChannel 仅支持主世界")
        if self.webChannel() is not channel:
            self.disconnect_document()
            self._channel = channel

    def disconnect_document(self):
        transport, self._transport = self._transport, None
        if transport is not None and not sip.isdeleted(transport):
            transport.bind_document(QUrl())
            if channel := self.webChannel():
                channel.disconnectFrom(transport)
            transport.deleteLater()

    def bind_document(self, view):
        from .servo_channel import LocalDocumentTransport

        channel = self.webChannel()
        if channel is not None:
            self._transport = LocalDocumentTransport(view, channel, "__drifoxConnectChannel")
            self._transport.setParent(view)
            self._transport.bind_document(view.url())

    def runJavaScript(self, source, callback=None):
        self.parent()._view.runJavaScript(source, callback)

    def history(self):
        return self.parent().history()

    def setZoomFactor(self, factor):
        self.parent().setZoomFactor(factor)

    def zoomFactor(self):
        return self.parent().zoomFactor()

    def toHtml(self, callback):
        self.runJavaScript("document.documentElement.outerHTML", callback)

    def toPlainText(self, callback):
        self.runJavaScript("document.body?.innerText ?? ''", callback)

    def setUserContent(self, scripts=(), styles=(), *, remote=False):
        """替换指定页面类型下次导航时注入的用户脚本和样式。"""
        if isinstance(scripts, str) or isinstance(styles, str):
            raise TypeError("scripts 和 styles 需要字符串列表")
        scripts, styles = list(scripts), list(styles)
        if not all(isinstance(value, str) for value in scripts + styles):
            raise TypeError("用户脚本和样式必须为字符串")
        owner = self.parent()
        owner._user_content[bool(remote)] = (scripts, styles)
        if isinstance(owner._view, ServoView) and owner._remote == bool(remote):
            owner._view.setUserContent(scripts, styles)

    def siteData(self, callback):
        """列举当前宿主中的 Cookie、本地存储和会话存储站点。"""
        self.parent()._servo_request("site_data", callback)

    def clearSiteData(self, site, callback=None):
        self.parent()._servo_request("clear_site_data", callback, site=site)

    def cacheEntries(self, callback):
        self.parent()._servo_request("cache_entries", callback)

    def clearHttpCache(self):
        self.parent()._servo_request("clear_cache")

    def setNetworkOnline(self, online):
        self.parent()._servo_request("set_online", online=bool(online))

    def getCookies(self, url, callback, source="http"):
        """读取该地址的 cookie。回调收到列表或 None，每项含 name、value、domain、path、
        secure、http_only、same_site、expires（Unix 秒）、max_age（秒）、partitioned。
        source="http" 返回含 HttpOnly 的全部 cookie；"non_http" 按 document.cookie 语义过滤 HttpOnly。

        仅对 HTTP(S) 页面有意义：本地文档视图使用独立进程，没有 cookie。
        """
        self.parent()._view.getCookies(QUrl(url), callback, source=source)

    def setCookie(self, url, cookie, callback=None):
        """写入 cookie。cookie 为 Set-Cookie 字符串或属性字典，字段见 ServoView.setCookie。
        回调收到 True（成功）或 False（参数无效）。
        """
        self.parent()._view.setCookie(QUrl(url), cookie, callback)

    def deleteCookie(self, url, name, callback=None, *, domain=None, path=None):
        """删除该地址下的指定 cookie。回调收到 True（成功）或 False（参数无效）。"""
        self.parent()._view.deleteCookie(QUrl(url), name, callback, domain=domain, path=path)

    def clearCookies(self, callback=None):
        """清空当前进程中的全部 cookie。回调收到 True。"""
        self.parent()._view.clearCookies(callback)

    def clearSessionCookies(self, callback=None):
        """清空会话 cookie（无 Max-Age/Expires）。回调收到 True。"""
        self.parent()._view.clearSessionCookies(callback)


class WebView(QWidget):
    supportsLocalHtmlChannel = True
    loadStarted = pyqtSignal()
    loadFinished = pyqtSignal(bool)
    urlChanged = pyqtSignal(QUrl)
    titleChanged = pyqtSignal(str)
    renderProcessTerminated = pyqtSignal(int, int)
    framePresented = pyqtSignal()
    controlWheel = pyqtSignal(float, float, float)
    popupRequested = pyqtSignal(str)
    diagnosticMessage = pyqtSignal(str, str)
    accessibilityTreeUpdated = pyqtSignal(object)
    mediaSessionChanged = pyqtSignal(object)
    fullScreenChanged = pyqtSignal(bool)
    statusTextChanged = pyqtSignal(str)
    faviconChanged = pyqtSignal(object)
    consoleMessage = pyqtSignal(str)
    consoleEvents = pyqtSignal(object)

    def __init__(self, parent=None, *, storage_dir=None, isolated=False, owner_factory=None, title_bar=False):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._remote = False
        self._zoom = 1.0
        self._user_content = {False: ([], []), True: ([], [])}
        self._inspectors = 0
        self._accessibility_active = False
        self._input_method_persistent = False
        self._storage_dir = storage_dir
        self._isolated = bool(isolated)
        self._owner_factory = owner_factory
        # 本地页可声明自己的标题区；不要同时触发宿主覆盖整棵控件树的顶部拖动。
        self._exclude_title_drag = self._local_title_bar = bool(title_bar)
        self._pool_idle_since = 0.0
        self._history = WebHistory(self)
        self._select_style_source = None
        self._view = self._create_view(False)
        self._page = WebPage(self)
        self._layout_check = QTimer(self)
        self._layout_check.setSingleShot(True)
        self._layout_check.setInterval(60)
        self._layout_check.timeout.connect(self._check_local_layout)

    def showEvent(self, a0):
        super().showEvent(a0)
        if not self._remote:
            self._layout_check.start()

    def resizeEvent(self, a0):
        super().resizeEvent(a0)
        if not self._remote and self.isVisible():
            self._layout_check.start()

    def _check_local_layout(self):
        # Servo 恢复挂载时，页面的 resize 回调若同时改写子节点高度，根盒可能
        # 仍停在收起动画的 1px。等布局稳定后只校正本地页，不重载或重发 resize。
        if self._remote or not self.isVisible() or not self._view.url().isValid():
            return
        self._view.runJavaScript("""
            (() => {
                const root = document.documentElement;
                if (!root || innerHeight < 2 || innerWidth < 2) return;
                const box = root.getBoundingClientRect();
                if (Math.abs(box.height - innerHeight) <= 2 && Math.abs(box.width - innerWidth) <= 2) return;
                // 临时规则触发整页重排，保留页面的内联样式、输入值和焦点。
                for (const sheet of document.styleSheets) {
                    let i;
                    try { i = sheet.insertRule(':root { min-height: 0.1px }', sheet.cssRules.length); }
                    catch { continue; }
                    try { void root.offsetHeight; } finally { sheet.deleteRule(i); }
                    break;
                }
            })()
        """)

    def _create_view(self, remote):
        owner = None
        if not self._isolated and self._storage_dir is None:
            # 本地文档与远程页面都共用插件宿主：每个独立 Servo 进程要占
            # 20~100MB 且冷启动 100~500ms，插件页一多就是几十个进程。
            # 共享宿主接受「本地透明页」与「远程页」，但两者类型不同必须分进程，
            # 所以取哪一类由 remote 决定（同一个 owner 下 remote 类型一致）。
            if self._owner_factory is not None:
                owner = self._owner_factory(remote)
            else:
                from .servo_view import plugin_servo_owner

                owner = plugin_servo_owner(remote=remote)
        # 本地文档一律透明：底色由宿主 QWidget 提供。
        # 不透明时 Servo 会按自身默认背景先出一帧白（实测 transparent=False
        # 有 7 帧浅色、True 为 0），宿主打开插件页时表现为闪白。
        # 远程网页必须不透明（白底网页需要自己的底），保持原行为。
        view = ServoView(
            self,
            remote=remote,
            transparent=not remote,
            storage_dir=self._storage_dir,
            chat_owner=owner,
            user_zoom=True,
        )
        view._smooth_web_wheel = True
        if not remote:
            view._local_ui_wheel = True
            install_web_title_bar(view, local_header=self._local_title_bar)
        view._select_style_source = self._select_style_source
        view.setPageZoom(self._zoom)
        view.setUserContent(*self._user_content[remote])
        view.controlWheel.connect(self._on_zoom_gesture)
        view.popupRequested.connect(self.popupRequested)
        view.diagnosticMessage.connect(self.diagnosticMessage)
        view.consoleMessage.connect(self.consoleMessage)
        view.consoleEvents.connect(self.consoleEvents)
        view.accessibilityTreeUpdated.connect(self.accessibilityTreeUpdated)
        view.mediaSessionChanged.connect(self.mediaSessionChanged)
        view.fullScreenChanged.connect(self.fullScreenChanged)
        view.statusTextChanged.connect(self.statusTextChanged)
        view.faviconChanged.connect(self.faviconChanged)
        view.loadStarted.connect(self.loadStarted)
        view.loadStarted.connect(self._apply_inspector)
        view.loadFinished.connect(self.loadFinished)
        view.framePresented.connect(self.framePresented)
        view.urlChanged.connect(self.urlChanged)
        view.titleChanged.connect(self.titleChanged)
        view.renderProcessTerminated.connect(self.renderProcessTerminated)
        self._layout.addWidget(view)
        # 后台标签中途换成远程视图时，子控件从未显示，不会收到首次 hideEvent。
        # 在导航前同步父页初态，后续切换仍由 ServoView 的显隐事件驱动。
        if remote and not self.isVisible():
            view.setFramesPaused(True)
        self.setFocusProxy(view)
        if self._input_method_persistent:
            view._hold_input_method = True
            view.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)
        return view

    def setInputMethodPersistent(self, enabled: bool = True) -> None:
        """让该页面常开 Qt 输入法通道。

        Servo 对脚本聚焦的 input / 部分弹窗文本框不会发 InputMethod control
        （ServoView 只在收到该 control 时才打开 WA_InputMethodEnabled），系统
        输入法不激活导致中文打不了字。开启后 ServoView 始终保持输入法启用，
        由 inputMethodEvent 把组合串转发给 host；无文本焦点时 Servo 侧忽略。
        """
        self._input_method_persistent = bool(enabled)
        view = self._view
        if isinstance(view, ServoView):
            view._hold_input_method = self._input_method_persistent
            if self._input_method_persistent:
                view.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)
                from PyQt5.QtGui import QGuiApplication

                if method := QGuiApplication.inputMethod():
                    method.update(Qt.InputMethodQuery.ImQueryAll)

    def _on_zoom_gesture(self, factor, x, y):
        if self.receivers(self.controlWheel):
            self.controlWheel.emit(factor, x, y)
        else:
            self.setZoomFactor(min(5.0, max(0.25, self.zoomFactor() * factor)))

    def _servo_request(self, command, callback=None, **fields):
        if isinstance(self._view, ServoView):
            self._view._request(command, callback, **fields)
        elif callback is not None:
            callback(None)

    def setAccessibilityActive(self, active):
        self._accessibility_active = bool(active)
        self._servo_request("accessibility", active=self._accessibility_active)

    def accessibilityAction(self, action):
        self._servo_request("accessibility_action", action=action)

    def _apply_inspector(self):
        if self._accessibility_active:
            self._servo_request("accessibility", active=True)
        if self._inspectors:
            self._servo_request("inspector", enabled=True)

    def attachInspector(self):
        self._inspectors += 1
        self._apply_inspector()

    def detachInspector(self):
        self._inspectors = max(0, self._inspectors - 1)
        if not self._inspectors:
            self._servo_request("inspector", enabled=False)

    def exitFullScreen(self):
        self._servo_request("exit_fullscreen")

    def _select_view(self, remote):
        if remote != self._remote:
            self._page.disconnect_document()
            old = self._view
            old.loadStarted.disconnect(self.loadStarted)
            if isinstance(old, ServoView):
                old.loadStarted.disconnect(self._apply_inspector)
                old.diagnosticMessage.disconnect(self.diagnosticMessage)
                old.consoleMessage.disconnect(self.consoleMessage)
                old.consoleEvents.disconnect(self.consoleEvents)
                old.accessibilityTreeUpdated.disconnect(self.accessibilityTreeUpdated)
                old.mediaSessionChanged.disconnect(self.mediaSessionChanged)
                old.fullScreenChanged.disconnect(self.fullScreenChanged)
                old.statusTextChanged.disconnect(self.statusTextChanged)
                old.faviconChanged.disconnect(self.faviconChanged)
            old.loadFinished.disconnect(self.loadFinished)
            old.framePresented.disconnect(self.framePresented)
            old.urlChanged.disconnect(self.urlChanged)
            old.titleChanged.disconnect(self.titleChanged)
            old.renderProcessTerminated.disconnect(self.renderProcessTerminated)
            self._layout.removeWidget(old)
            old.hide()
            old.deleteLater()
            self._view = self._create_view(remote)
            self._remote = remote
            if old.title():
                self.titleChanged.emit("")
        return self._view

    def page(self):
        return self._page

    def setSelectPopupStyle(self, combo) -> None:
        """单选菜单沿用指定 SDK ComboBox 的字体与样式；传 None 恢复默认。"""
        from weakref import ref

        self._select_style_source = ref(combo) if combo is not None else None
        self._view._select_style_source = self._select_style_source

    def reset_for_reuse(self):
        """归还插件池前清空页面状态。

        与聊天卡片的 ``reset_for_reuse`` 不同：插件页面是远程网页，没有可
        保留的骨架，只能导航到 about:blank；同时清掉上一插件注入的用户脚本，
        避免串到下一个页面。视图类型（local/remote）保持不变，同类型复用
        无需重建进程。
        """
        self.setSelectPopupStyle(None)
        self._page.disconnect_document()
        self._inspectors = 0
        self._accessibility_active = False
        self._user_content = {False: ([], []), True: ([], [])}
        self._zoom = 1.0
        try:
            self._view.setUserContent([], [])
            self._view.setUrl(QUrl("about:blank"))
        except (RuntimeError, ValueError):
            pass
        self._pool_idle_since = time.time()

    def setHtml(self, html, baseUrl=QUrl()):
        self._page.disconnect_document()
        channel = self._page.webChannel()
        prefix = ""
        if channel is not None:
            from ..utils.web_channel_client import web_channel_script

            # 页面解析期间 Qt 客户端可立即握手，当前文档加载成功后再送给宿主。
            prefix = """<script>(() => {
                const pending = [];
                const transport = {send: message => pending.push(message)};
                window.qt = {webChannelTransport: transport};
                window.__drifoxConnectChannel = host => {
                    host.onmessage = event => transport.onmessage?.(event);
                    transport.send = host.send;
                    pending.splice(0).forEach(host.send);
                };
            })();</script>"""
            # 放在页面首段脚本前，使 head 中先声明的 CSP 同样约束启动脚本。
            first_script = re.search(r"<script\b", html, flags=re.IGNORECASE)
            offset = first_script.start() if first_script else len(html)
            html = html[:offset] + prefix + html[offset:]
            prefix = ""
            html = re.sub(
                r"""<script\s+src=["']qrc:///qtwebchannel/qwebchannel\.js["']\s*>\s*</script>""",
                lambda _: "<script>" + web_channel_script() + "</script>", html, flags=re.IGNORECASE,
            )
        if not baseUrl.isEmpty():
            base = '<base href="' + escape(bytes(baseUrl.toEncoded()).decode("ascii"), quote=True) + '">'
            prefix = base + prefix
        if prefix:
            head = re.search(r"<head(?:\s[^>]*)?>", html, flags=re.IGNORECASE)
            if head:
                html = html[: head.end()] + prefix + html[head.end() :]
            else:
                start = re.match(r"\s*(?:<!doctype[^>]*>\s*)?(?:<html(?:\s[^>]*)?>\s*)?", html, flags=re.IGNORECASE)
                index = start.end() if start else 0
                html = html[:index] + prefix + html[index:]
        view = self._select_view(False)
        view.setHtml(html or "<!doctype html><html></html>")
        if channel is not None:
            self._page.bind_document(view)

    def setUrl(self, url):
        self._page.disconnect_document()
        remote = url.scheme() in {"http", "https"} or (url.toString() == "about:blank" and self._remote)
        self._select_view(remote).setUrl(url)

    def load(self, url):
        self.setUrl(url)

    def history(self):
        return self._history

    def back(self):
        self._view.back()

    def forward(self):
        self._view.forward()

    def setZoomFactor(self, factor):
        if 0.25 <= factor <= 5.0 and self._zoom != factor:
            self._zoom = float(factor)
            self._view.setPageZoom(self._zoom)

    def setViewportResizePreview(self, enabled: bool) -> None:
        self._view.setViewportResizePreview(enabled)

    def zoomFactor(self):
        return self._zoom

    def reload(self):
        self._view.reload()

    def title(self):
        return self._view.title()

    def url(self):
        return self._view.url()
