"""工作台浏览器。Web 外框只控制当前卡片，网页与控制通道隔离。"""

import base64
import json
import secrets
from pathlib import Path
from urllib.parse import quote

from PyQt5 import sip
from PyQt5.QtCore import QBuffer, QIODevice, QStandardPaths, Qt, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QIcon, QImage, QPixmap
from PyQt5.QtWidgets import QApplication, QStackedWidget, QWidget

from drifox_zero.sdk import caps_for, theme_manager

from . import data
from .redirect_config import DEFAULT_CONFIG, get_config
from .theme import theme_colors
from .url_bar import is_blank_page, normalize_url

_CURRENT_CARD = None
_OPEN_CARDS: list = []  # 所有存活的非隐身浏览器卡片（一个卡片 = 一个工作台页签）
_PASSWORD_SCRIPT = (Path(__file__).parent / "password_manager.js").read_text(encoding="utf-8")
_PAGE_EVENTS = """((probe) => {
    const events = {
        candidate: window.__drifoxPasswordCandidate || null,
        lookup: window.__drifoxPasswordLookup || null,
    };
    window.__drifoxPasswordCandidate = null;
    window.__drifoxPasswordLookup = null;
    if (probe && "turnstile" in window) {
        // 只检查顶层文档中的组件标记，不读取验证结果或访问子框架。
        try {
            events.turnstile = !!document.querySelector('input[type="hidden"][name="cf-turnstile-response"],.cf-turnstile');
        } catch {}
    }
    return events;
})"""
_FAVICON_FORMATS = {
    "rgba8": (QImage.Format_RGBA8888, 4),
    "bgra8": (QImage.Format_ARGB32, 4),
    "rgb8": (QImage.Format_RGB888, 3),
    "k8": (QImage.Format_Grayscale8, 1),
}

def _favicon_data_uri(event):
    """Servo favicon 事件（原始像素 base64）→ PNG data URI，无有效图标返回空串。"""
    if not isinstance(event, dict) or event.get("empty"):
        return ""
    try:
        width = int(event.get("width") or 0)
        height = int(event.get("height") or 0)
        raw = base64.b64decode(str(event.get("data") or ""), validate=True)
    except (ValueError, TypeError):
        return ""
    if not (0 < width <= 512 and 0 < height <= 512):
        return ""
    spec = _FAVICON_FORMATS.get(str(event.get("format") or ""))
    if spec is None:
        return ""
    image_format, channels = spec
    if len(raw) < width * height * channels:
        return ""
    image = QImage(raw, width, height, width * channels, image_format)
    if image.isNull():
        return ""
    if image.width() > 32 or image.height() > 32:
        image = image.scaled(32, 32, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    else:
        image = image.copy()
    buffer = QBuffer()
    if not buffer.open(QIODevice.WriteOnly) or not image.save(buffer, "PNG"):
        return ""
    return "data:image/png;base64," + base64.b64encode(bytes(buffer.data())).decode("ascii")


def _alive(widget):
    return widget is not None and not sip.isdeleted(widget)


def _forget_open_card(card):
    global _CURRENT_CARD
    # 父窗口销毁子控件时不会调用 Python 的 deleteLater。
    if _CURRENT_CARD is card:
        _CURRENT_CARD = None
    try:
        _OPEN_CARDS.remove(card)
    except ValueError:
        pass


def _workbench_api():
    try:
        return caps_for("window.workbench", plugin="system-browser", surface="ui")
    except Exception:
        return None


def _get_current_card():
    global _CURRENT_CARD
    if _alive(_CURRENT_CARD):
        return _CURRENT_CARD
    _CURRENT_CARD = None
    for card in reversed(_OPEN_CARDS):
        if _alive(card) and (not card.isWindow() or card.isVisible()):
            _CURRENT_CARD = card
            break
    return _CURRENT_CARD


def browser_cards():
    """当前打开的浏览器页签卡片（工作台页签 / 独立窗口），按创建顺序"""
    cards = []
    for card in _OPEN_CARDS:
        if not _alive(card):
            continue
        if card.isWindow() and not card.isVisible():
            continue
        cards.append(card)
    return cards


def open_browser_tab(url="", provider=None, *, opener_tab_id=""):
    """打开一个新的独立浏览器页签（工作台动态页签，不复用现有页签）；失败返回 None"""
    wb = _workbench_api()
    if wb is None:
        return None
    tab_id = f"page-{secrets.token_hex(4)}"
    card = BrowserWindowCard(tab_id=tab_id, url=url or "")
    if provider is not None:
        card.set_context_provider(provider)
    try:
        ok = bool(wb["open_tab"](tab_id, card.tab_title(), card, activate=True, opener_tab_id=opener_tab_id))
    except Exception:
        ok = False
    if not ok:
        card.deleteLater()
        return None
    return card


def reveal_browser():
    """取当前可见/可激活的浏览器页签；没有则新开一个独立页签"""
    global _CURRENT_CARD
    card = _get_current_card()
    if card is not None:
        if card.isVisible():
            return card
        if card.activate() and _alive(card) and card.isVisible():
            return card
        if _CURRENT_CARD is card:
            _CURRENT_CARD = None
    return open_browser_tab("")


class BrowserWindowCard(QWidget):
    closed = pyqtSignal()

    def __init__(self, parent=None, *, private=False, url="", tab_id=""):
        # 注册命令和恢复最近页面只依赖卡片类型。创建浏览器时才载入网页外壳与调试组件。
        from .design_mode import DesignMode
        from .devtools import Inspector
        from .shell import BrowserNotice, BrowserShell
        from .shortcuts import install_shortcuts

        super().__init__(parent)
        global _CURRENT_CARD
        self.private = private
        self._wb_tab_id = str(tab_id or "")
        self._last_tab_title = None
        self._last_tab_favicon = None
        self.manual = False
        self.reason = ""
        self.activity = []
        self._pending_passwords = {}
        self._active_password_prompt = None
        self._page_poll_pending = False
        self._page_poll_generation = 0
        self._page_poll_timer = QTimer(self)
        self._page_poll_timer.setInterval(100)
        self._page_poll_timer.timeout.connect(self._poll_page_events)
        if not private:
            self._page_poll_timer.start()
        self._h264_checked = False
        self.control_epoch = 0
        self.running = 0
        self.busy = QTimer(self)
        self.busy.setSingleShot(True)
        self.busy.timeout.connect(self._changed)
        self._context_provider = None
        self._view = None
        self._entry = {"url": "about:blank", "title": "新标签页", "loading": False, "favicon": ""}
        self._loader = data.AsyncDataLoader(self)
        self._requests = {}
        self._records = {}
        self._panel = ""
        self._tools = False
        self._header = 84
        self._dock = 0
        self._design_mode = DesignMode(self)
        # 工作台可以收窄至 320px，卡片比宿主宽会裁掉最右侧的菜单和关闭按钮。
        self.setMinimumSize(320, 320)
        self._stack = QStackedWidget(self)
        self._shell = BrowserShell(self)
        # 外框和网页是分别合成的两个 WebView。提示单独浮在两者上方，不参与高度计算。
        self._notice = BrowserNotice(self, theme_colors(self))
        self._inspector = Inspector(self._shell)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._sync)
        self._setup_view(url)
        install_shortcuts(self)
        theme_manager.register_refresh_target(self)
        if not private:
            _CURRENT_CARD = self
            _OPEN_CARDS.append(self)
            self.destroyed.connect(lambda *_, c=self: _forget_open_card(c))

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if not self.private:
            global _CURRENT_CARD
            _CURRENT_CARD = self
            QTimer.singleShot(0, lambda: None if sip.isdeleted(self) else self._sync_workbench_title())

    def set_context_provider(self, provider):
        self._context_provider = provider
        self.refresh_theme()

    def show_card(self):
        self.show()
        self.refresh_theme()
        self.refresh_records()

    def refresh_theme(self):
        palette = theme_colors(self)
        self._shell.send("theme", palette)
        self._notice.apply_theme(palette)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_views()

    def _layout_views(self):
        # 外框为整页透明 WebView。正常浏览时网页在上层，菜单弹出时交换层级。
        self._shell.setGeometry(self.rect())
        self._stack.setGeometry(0, self._header, self.width(), max(1, self.height() - self._header - self._dock))
        if self._panel or self.home:
            self._shell.raise_()
        else:
            self._stack.raise_()
        self._notice.reposition()
        player = getattr(self._current_view(), "_view", None)
        if hasattr(player, "clip_popups"):
            player.clip_popups([self._shell] if self._panel else [])

    @property
    def home(self):
        return self._view is None or is_blank_page(self.current_url())

    def _changed(self):
        self._timer.start(0)

    def _sync(self):
        view = self._current_view()
        if view is None:
            return
        self._layout_views()
        entry = self._entry
        self._shell.send(
            "state",
            {
                "url": entry["url"],
                "title": entry["title"],
                "loading": entry["loading"],
                "turnstile": entry.get("turnstile", False),
                "favicon": entry["favicon"],
                "home": self.home,
                "private": self.private,
                "back": view.history().canGoBack(),
                "forward": view.history().canGoForward(),
                "zoom": round(view.zoomFactor() * 100),
                "tools": self._tools,
                "picking": self._design_mode.is_active(),
                "manual": self.manual,
                "reason": self.reason,
                "activity": self.activity,
                "busy": not self.manual and bool(self.running or self.busy.isActive()),
            },
        )
        self._sync_workbench_title()

    def tab_title(self):
        title = (self._entry.get("title") or "").strip()
        if title:
            return title
        url = self._entry.get("url") or ""
        if not url or is_blank_page(url):
            return "新标签页"
        return url

    def _tab_icon_from_favicon(self):
        """当前网页 favicon data URI → QIcon；无图标时返回空 QIcon（回退插件图标）"""
        uri = self._entry.get("favicon") or ""
        prefix = "data:image/png;base64,"
        if not uri.startswith(prefix):
            return QIcon()
        try:
            raw = base64.b64decode(uri[len(prefix):])
            pixmap = QPixmap()
            if not pixmap.loadFromData(raw, "PNG") or pixmap.isNull():
                return QIcon()
            return QIcon(pixmap)
        except Exception:
            return QIcon()

    def _sync_workbench_title(self):
        """页面标题/favicon → 工作台页签标题与图标"""
        if self.private or sip.isdeleted(self):
            return
        title = self.tab_title()
        favicon = self._entry.get("favicon") or ""
        title_changed = title != self._last_tab_title
        favicon_changed = favicon != self._last_tab_favicon
        if not title_changed and not favicon_changed:
            return
        self._last_tab_title = title
        self._last_tab_favicon = favicon
        wb = _workbench_api()
        if wb is None:
            return
        kwargs = {}
        if title_changed:
            kwargs["title"] = title
        if favicon_changed:
            kwargs["icon"] = self._tab_icon_from_favicon()
        try:
            wb["update_tab"](self._wb_tab_id or "browser", **kwargs)
        except Exception:
            pass

    def activate(self):
        """切到本页签（工作台页签激活 / 隐身窗口抬窗）"""
        if self.private:
            self.show()
            self.raise_()
            self.activateWindow()
            return True
        if self.isVisible():
            return True
        if not self._wb_tab_id:
            # 所有浏览器页签都是动态页签（无 _wb_tab_id 的旧主卡片不再走直连注册表）
            return False
        wb = _workbench_api()
        if wb is None:
            return False
        try:
            return bool(wb["open_tab"](self._wb_tab_id, self.tab_title(), self, activate=True))
        except Exception:
            return False

    def _current_view(self):
        view = getattr(self, "_view", None)
        return view if _alive(view) else None

    def current_url(self):
        return self._entry["url"]

    def _setup_view(self, url=""):
        from .browser_view import BrowserView

        view = BrowserView(self._stack, private=self.private)
        self._view = view
        self._entry = {"url": "about:blank", "title": "新标签页", "loading": False, "favicon": ""}
        self._stack.addWidget(view)
        view.openLinkRequested.connect(self._new_tab)
        view.linkMenuRequested.connect(lambda href, x, y: self._link_menu(view, href, x, y))
        view.urlChanged.connect(lambda u: self._url_changed(view, u))
        view.titleChanged.connect(
            lambda title: self._update(view, title=title or view.url().host() or "新标签页")
        )
        view.faviconChanged.connect(lambda event: self._favicon_changed(view, event))
        view.loadStarted.connect(lambda: self._started(view))
        view.loadFinished.connect(lambda ok: self._loaded(view, ok))
        view.renderProcessTerminated.connect(lambda *_: self._loaded(view, False))
        view.controlWheel.connect(lambda *_: self._changed())
        if is_blank_page(url or ""):
            view.show_start_page()
        else:
            self._navigate_to_url(url)

    def _new_tab(self, url=""):
        """新建浏览器标签页：在工作台开一个独立页签（无工作台/隐身窗口时当前页打开）"""
        if not self.private:
            child = open_browser_tab(url or "", provider=self._context_provider, opener_tab_id=self._wb_tab_id)
            if child is not None:
                return True
        return self._open_in_place(url)

    def _open_in_place(self, url=""):
        """回退路径：没有工作台能力时在当前页面里打开（隐身窗口单页模式）"""
        view = self._current_view()
        if view is None:
            return False
        if url and not is_blank_page(url):
            self._navigate_to_url(url)
            return True
        self.dismiss()
        self._design_mode.stop()
        self._entry.update(url="about:blank", title="新标签页", loading=False, favicon="", turnstile=False)
        view.show_start_page()
        self._changed()
        return True

    def _update(self, view, **values):
        if view is not self._current_view():
            return
        if values.get("loading") or ("url" in values and values["url"] != self.current_url()):
            self._entry.pop("turnstile", None)
        self._entry.update(values)
        self._changed()

    def _url_changed(self, view, url):
        self._update(view, url=view.display_url(url).toString())

    def _favicon_changed(self, view, event):
        if not isinstance(event, dict):
            return
        uri = _favicon_data_uri(event)
        if uri or event.get("empty"):
            self._update(view, favicon=uri)

    def _started(self, view):
        if view is not self._current_view():
            return
        self._design_mode.stop()
        self._update(view, loading=True)

    def _loaded(self, view, ok):
        if view is not self._current_view():
            return
        url = view.url().toString()
        self._update(view, loading=False, url=url)
        if ok and not self.private and self._origin(url):
            view.page().runJavaScript(_PASSWORD_SCRIPT)
        if view is self._current_view():
            if not ok:
                self._set_status("加载失败，请检查网址或刷新")
            if self._tools:
                self._inspector.refresh()
            if ok and view._remote is True and not self._h264_checked:
                view.page().runJavaScript(
                    """(() => {
                        const video = document.querySelector("video");
                        return video ? !!video.canPlayType('video/mp4; codecs="avc1.42E01E"') : null;
                    })()""",
                    self._video_support,
                )
        if ok and not self.private and not is_blank_page(url):
            def failed(_error):
                if view is self._current_view() and view.url().toString() == url:
                    self._set_status("历史记录保存未确认")

            try:
                self._loader.record_visit(url, view.title(), lambda _ok: self._query("history"), on_error=failed)
            except RuntimeError as exc:
                failed(str(exc))

    @staticmethod
    def _origin(url):
        from .credentials import normalize_origin

        return normalize_origin(url)

    @staticmethod
    def _credentials_saved(origin, username, password):
        """该站点已保存同用户名同密码时不重复弹保存提示。"""
        from .credentials import get_password, matching_passwords

        needle = username.casefold().strip()
        for row in matching_passwords(origin, username):
            if needle and row["username"].casefold().strip() != needle:
                continue
            _, saved = get_password(row["id"])
            if saved and saved == password:
                return True
        return False

    def _poll_page_events(self):
        if self.private or self._page_poll_pending or sip.isdeleted(self):
            return
        view = self._current_view()
        if view is None or sip.isdeleted(view):
            return
        page_url = view.url().toString()
        origin = self._origin(page_url)
        if not origin:
            return
        self._page_poll_pending = True
        self._page_poll_generation += 1
        generation = self._page_poll_generation

        def reset_pending():
            if generation == self._page_poll_generation:
                self._page_poll_pending = False

        QTimer.singleShot(1500, reset_pending)

        def receive(events):
            if generation != self._page_poll_generation:
                return
            self._page_poll_pending = False
            if sip.isdeleted(self) or view is not self._current_view():
                return
            if self._origin(view.url().toString()) != origin or not isinstance(events, dict):
                return
            if probe and not self._entry["loading"] and page_url == self.current_url():
                self._show_verification_hint(view, events.get("turnstile") is True)
            candidate = events.get("candidate")
            if isinstance(candidate, dict) and candidate.get("type") == "save":
                if self._origin(candidate.get("origin", "")) == origin:
                    username = str(candidate.get("username") or "").strip()
                    password = candidate.get("password")
                    if isinstance(password, str) and password and len(password) <= 4096:
                        if not self._credentials_saved(origin, username, password):
                            self._show_password_prompt(view, origin, username, password)
                            return
            lookup = events.get("lookup")
            if isinstance(lookup, dict) and lookup.get("type") == "lookup":
                if self._origin(lookup.get("origin", "")) == origin:
                    from .credentials import matching_passwords

                    username = str(lookup.get("username") or "")[:512]
                    rows = matching_passwords(origin, username)
                    if rows:
                        self._panel = "passwordFill"
                        self._layout_views()
                        self._shell.send("passwordMatches", [origin, rows])

        # 沿用现有消息往返，约每秒检查一次组件。普通页面不扫描 DOM。
        probe = generation % 10 == 1 and not self._entry["loading"] and self.isVisible()
        view.page().runJavaScript(_PAGE_EVENTS + ("(true)" if probe else "(false)"), receive)

    def _show_verification_hint(self, view, visible):
        if visible == self._entry.get("turnstile", False):
            return
        self._update(view, turnstile=visible)
        if visible:
            self._set_status("验证遇到问题时，点地址栏右侧图标用系统浏览器打开")

    def _show_password_prompt(self, view, origin, username, password):
        if self._active_password_prompt is not None:
            self._discard_password_prompt(self._active_password_prompt)
        prompt_id = secrets.token_urlsafe(18)
        expiry = QTimer(self)
        expiry.setSingleShot(True)
        expiry.timeout.connect(lambda key=prompt_id: self._expire_password_prompt(key))
        self._pending_passwords[prompt_id] = {
            "origin": origin,
            "username": username[:512],
            "password": password,
            "view": view,
            "expiry": expiry,
        }
        expiry.start(60000)
        self._active_password_prompt = prompt_id
        self._panel = "passwordSave"
        self._layout_views()
        self._shell.send("passwordPrompt", [prompt_id, origin, username[:512]])

    def _discard_password_prompt(self, prompt_id):
        candidate = self._pending_passwords.pop(prompt_id, None)
        if candidate is not None:
            candidate["expiry"].stop()
            candidate["expiry"].deleteLater()

    def _expire_password_prompt(self, prompt_id):
        candidate = self._pending_passwords.pop(prompt_id, None)
        if candidate is not None:
            candidate["expiry"].deleteLater()
        if self._active_password_prompt == prompt_id:
            self._active_password_prompt = None
            if self._panel == "passwordSave":
                self.dismiss()

    def _save_password(self, prompt_id):
        candidate = self._pending_passwords.get(str(prompt_id))
        if candidate is not None:
            self._discard_password_prompt(str(prompt_id))
        if candidate is None or candidate["view"] is not self._current_view():
            self._set_status("保存提示已过期")
            return
        from .credentials import available, save_password

        if not available():
            self._set_status("系统钥匙串不可用，网页密码未保存")
            self.dismiss()
            return
        if not save_password(candidate["origin"], candidate["username"], candidate["password"]):
            self._set_status("无法将密码安全保存到系统钥匙串")
            self.dismiss()
            return
        self._active_password_prompt = None
        self.dismiss()
        self._set_status("密码已安全保存")

    def _fill_password(self, identifier):
        from .credentials import get_password

        row, password = get_password(str(identifier))
        if row is None or not password:
            self._set_status("无法从系统钥匙串读取该密码")
            self.dismiss()
            return
        if self._origin(self.current_url()) != row["origin"]:
            self._set_status("网站地址已变化，请重新选择已保存的密码")
            self.dismiss()
            return
        username = json.dumps(row["username"])
        secret = json.dumps(password)

        def done(filled):
            if sip.isdeleted(self):
                return
            self._set_status("未找到可填充的登录框" if filled is False else "已填入登录信息")

        self._current_view().page().runJavaScript(
            f"window.__drifoxFillCredentials?.({username},{secret})", done
        )
        self.dismiss()

    def _refresh_passwords(self):
        from .credentials import available, list_passwords

        rows = list_passwords()
        self._shell.send("passwords", [rows, available()])

    def _copy_password(self, identifier):
        from .credentials import get_password

        _row, password = get_password(str(identifier))
        if not password:
            self._set_status("无法从系统钥匙串读取该密码")
            return
        QApplication.clipboard().setText(password)
        self._set_status("密码已复制到剪贴板")

    def _remove_password(self, identifier):
        from .credentials import remove_password

        if remove_password(str(identifier)):
            self._set_status("已删除保存的密码")
        else:
            self._set_status("无法删除该密码")
        self._refresh_passwords()

    def _video_support(self, supported):
        if supported is None or sip.isdeleted(self):
            return
        self._h264_checked = True
        if not supported:
            self._set_status("当前内核不支持 H.264，可在菜单中用系统浏览器打开")

    def _navigate_to_url(self, text):
        text = text.strip()
        if not text:
            return
        target = normalize_url(text) or f"https://www.bing.com/search?q={quote(text)}"
        url = QUrl(target)
        if not url.isValid() or url.scheme() not in {"http", "https", "file"}:
            self._set_status("不支持此地址")
            return
        self.dismiss()
        view = self._current_view()
        self._design_mode.stop()
        self._update(view, url=url.toString(), loading=True)
        view.setUrl(url)
        view.setFocus()

    def _reload(self):
        if not self.home:
            self._current_view().reload()
        else:
            self.refresh_records()

    def stop(self):
        view = self._current_view()
        view.page().runJavaScript("window.stop()")
        self._update(view, loading=False)

    def escape(self):
        view = self._current_view()
        if self._panel:
            self.dismiss()
        elif view._page_fullscreen:
            view._leave_page_fullscreen()
        elif self._design_mode.is_active():
            self._design_mode.stop()
        elif self._entry["loading"]:
            self.stop()
        elif self._tools:
            self.open_devtools()
        else:
            self._shell.send("escape")

    def zoom(self, step):
        view = self._current_view()
        factor = max(0.25, min(5, view.zoomFactor() + step / 10)) if step else 1
        view.setZoomFactor(factor)
        self._set_status(f"缩放 {round(factor * 100)}%")
        self._changed()

    def focus_address(self):
        self.dismiss()
        self._shell.setFocus()
        self._shell.send("focus")

    def _set_status(self, text):
        self._notice.show_message(text)

    def dismiss(self):
        for prompt_id in tuple(self._pending_passwords):
            self._discard_password_prompt(prompt_id)
        self._active_password_prompt = None
        if self._panel:
            self._panel = ""
            self._shell.send("panel", "")
            self._layout_views()

    def open_panel(self, name):
        if self.private and name in {
            "history",
            "downloads",
            "settings",
            "agent",
            "passwords",
            "passwordFill",
        }:
            return
        self._panel = name
        self._layout_views()
        self._shell.setFocus()
        self._shell.send("panel", name)
        if name in {"history", "downloads"}:
            self._query(name)
        elif name == "settings":
            self._shell.send("settings", get_config().get_all())
        elif name == "passwords":
            self._refresh_passwords()

    def _link_menu(self, view, href, x, y):
        if view is self._current_view():
            self.open_panel("link")
            self._shell.send("link", [href, x, y + self._header])

    def open_devtools(self):
        self.dismiss()
        self._tools = not self._tools
        if self._tools:
            self._inspector.attach(self._current_view())
        else:
            self._inspector.detach()
        self._changed()

    def open_incognito(self):
        from .incognito import open_incognito_window

        open_incognito_window(self)

    def refresh_records(self):
        if not self.private:
            self._query("history")

    def _query(self, kind):
        if self.private:
            return
        # 每种面板只允许一项在途查询。刷新期间再有更新，旧结果照常丢弃，
        # 完成时重新读最新状态，避免慢盘上积压查询和捕获整个卡片的回调。
        if kind in self._requests:
            self._requests[kind] = True
            return
        self._requests[kind] = False

        def receive(rows, error=""):
            if kind not in self._requests or sip.isdeleted(self):
                return
            if self._requests.pop(kind):
                self._query(kind)
                return
            # 历史和下载查询只返回展示字段，直接交给面板，省去主线程逐行复制。
            if kind == "bookmarks":
                rows = [{k: v for k, v in row.items() if k != "icon"} for row in rows]
            self._records[kind] = rows
            self._shell.send("records", [kind, rows, error])

        try:
            self._loader.load(kind, receive, on_error=lambda e: receive([], f"读取失败 · {e}"))
        except Exception:
            self._requests.pop(kind, None)
            raise

    def _refresh_download_panel(self):
        if self._panel == "downloads":
            self._query("downloads")

    def _toggle_design_mode(self, note=""):
        if not self.home and not self.private:
            self.dismiss()
            if note:
                self._design_mode.stop()
                self._design_mode.start(note)
            else:
                self._design_mode.toggle()

    def takeover(self, reason=""):
        self.control_epoch += 1
        self.busy.stop()
        self.manual = True
        self.reason = reason[:500]
        self._changed()
        if reason:
            self.open_panel("agent")

    def resume(self):
        self.manual = False
        self.reason = ""
        self.dismiss()
        self._changed()

    def _share(self, options):
        if self.private or self.home:
            return
        view = self._current_view()
        url = self.current_url()
        title = view.title()
        note = options.get("note", "").strip()

        def finish(selection):
            if sip.isdeleted(self) or view is not self._current_view() or self.current_url() != url:
                return
            text = f"网页 · {title}\n{url}"
            if selection:
                text += f"\n选中文本\n{str(selection)[:12000]}"
            if options.get("shot"):
                from .control_server import capture

                result = capture(view)
                if not result["ok"]:
                    self._set_status(result["error"])
                    return
                text += "\n视口截图 " + result["path"]
            label = "选文" if selection else "网页"
            self.attach_context(f"{label} · {title or view.url().host()}", text, note)

        view.page().runJavaScript("String(window.getSelection() || '').slice(0,12000)", finish)

    def attach_context(self, title, text, note=""):
        try:
            write = caps_for("input.write", plugin="system-browser", surface="ui")
            write(
                note,
                append=True,
                focus=not self._design_mode.is_active(),
                context_title=title,
                context_text=text,
            )
        except Exception:
            self._set_status("添加引用失败，请检查聊天窗口和应用版本")
            return False
        self.dismiss()
        self._set_status("已添加引用，可在输入框上方移除")
        return True

    def _find(self, options):
        query = json.dumps(options["query"][:500])
        direction = -1 if options.get("previous") else 1
        self._current_view().page().runJavaScript(
            f"""(() => {{
                const q={query}.toLowerCase(), hits=[];
                const walker=document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                for(let n; q && (n=walker.nextNode()) && hits.length<2000;) {{
                    if (!n.parentElement.getClientRects().length) continue;
                    const text=n.data.toLowerCase();
                    for(let i=text.indexOf(q);i>=0 && hits.length<2000;i=text.indexOf(q,i+q.length))
                        hits.push([n,i]);
                }}
                const sel=getSelection();
                const i=hits.findIndex(([n,p])=>sel.anchorNode===n && sel.anchorOffset===p);
                if(!hits.length) return '0 / 0';
                const next=i<0 ? 0 : (i+{direction}+hits.length)%hits.length;
                const [n,p]=hits[next], range=document.createRange();
                range.setStart(n,p);range.setEnd(n,p+q.length);
                sel.removeAllRanges();sel.addRange(range);
                n.parentElement.scrollIntoView({{block:'center'}});
                return (next+1)+' / '+hits.length;
            }})()""",
            lambda result: self._shell.send("matches", result or "0 / 0") if not sip.isdeleted(self) else None,
        )

    def handle_action(self, action, value):
        if action == "ready":
            self._ready()
        elif action == "layout":
            self._header = max(0, min(160, int(value[0])))
            self._dock = min(self.height() // 2, max(0, int(value[1])))
            self._layout_views()
        elif action == "panel":
            if value:
                self.open_panel(value)
            else:
                self.dismiss()
        elif action == "find":
            self._find(value)
        elif action == "share":
            self._share(value)
        elif action == "savePassword":
            self._save_password(value)
        elif action == "dismissPassword":
            prompt_id = str(value)
            self._discard_password_prompt(prompt_id)
            if self._active_password_prompt == prompt_id:
                self._active_password_prompt = None
                self.dismiss()
                self._set_status("未保存网页密码")
        elif action == "fillPassword":
            self._fill_password(value)
        elif action == "passwordRemove":
            self._remove_password(value)
        elif action == "passwordCopy":
            self._copy_password(value)
        elif action == "zoom":
            self.zoom(value)
        elif action == "clearSite":
            self._inspector.clear(value)
        elif action in {"settings", "clear", "folder"}:
            if not self.private:
                self._manage_data(action, value)
        else:
            if action != "save" or self._panel != "downloads":
                self.dismiss()
            self._browser_action(action, value)

    def _ready(self):
        self._shell.ready = True
        self.refresh_theme()
        self._sync()
        self.refresh_records()
        if self._panel:
            self.open_panel(self._panel)

    def _manage_data(self, action, value):
        if action == "settings":
            self.dismiss()
            get_config().update({key: bool(value[key]) for key in DEFAULT_CONFIG})
            self._set_status("拦截设置已保存")
        elif action == "clear" and value in {"history", "downloads"}:
            if value == "history":
                def failed(_error):
                    self._set_status("历史清空未确认")

                try:
                    self._loader.clear_history(lambda _count: self._query("history"), on_error=failed)
                except RuntimeError as exc:
                    failed(str(exc))
            else:
                data.clear_downloads()
                self._query(value)
        elif action == "folder":
            from .downloads import open_folder

            folder = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
            if value:
                folder = next((r["path"] for r in self._records.get("downloads", []) if r["id"] == value), "")
            if not open_folder(folder):
                self._set_status("无法打开文件夹")

    def _browser_action(self, action, value):
        view = self._current_view()
        if action == "external" and not self.home:
            from .external_open import open_url_external

            if not open_url_external(self.current_url()):
                self._set_status("系统浏览器打开失败")
        elif action == "copy":
            QApplication.clipboard().setText(value or self.current_url())
            self._set_status("链接已复制")
        elif action == "save" and not self.private:
            from .downloads import save_link

            save_link(self, value or self.current_url())
        elif action == "screenshot" and not self.private and not self.home:
            from .control_server import capture

            result = capture(view)
            self._set_status(result.get("error", "截图已保存"))
            if result["ok"]:
                from .downloads import open_folder

                open_folder(result["path"])
        else:
            handlers = {
                "navigate": lambda: self._navigate_to_url(value),
                "new": lambda: self._new_tab(value or ""),
                "back": view.back,
                "forward": view.forward,
                "reload": self._reload,
                "stop": self.stop,
                "pick": lambda: self._toggle_design_mode(value or ""),
                "inspect": self.open_devtools,
                "refreshTools": self._inspector.refresh,
                "private": self.open_incognito,
                "quit": self._close_card,
                "takeover": self.takeover,
                "resume": self.resume,
            }
            if handler := handlers.get(action):
                handler()

    def _close_card(self):
        self.dismiss()
        if self.private:
            self.close()
        elif self._wb_tab_id:
            wb = _workbench_api()
            try:
                if wb is not None and wb["close_tab"](self._wb_tab_id):
                    return
            except Exception:
                pass
            self.closed.emit()
        else:
            self.hide()
            self.closed.emit()

    def deleteLater(self):
        was_current = _CURRENT_CARD is self
        _forget_open_card(self)
        if was_current and not self._wb_tab_id:
            from .incognito import close_all_incognito_windows

            close_all_incognito_windows()
        try:
            self._design_mode.stop()
        except Exception:
            pass
        self._requests.clear()
        self._loader.cleanup()
        self._timer.stop()
        self._page_poll_timer.stop()
        self._page_poll_generation += 1
        self._page_poll_pending = False
        self._pending_passwords.clear()
        self.busy.stop()
        self._inspector.detach()
        theme_manager.unregister_refresh_target(self)
        super().deleteLater()

    @staticmethod
    def handle_browser_command(args):
        url = args or ""
        if open_browser_tab(url) is not None:
            return
        card = _get_current_card()
        if card is not None:
            card._navigate_to_url(url)

    @staticmethod
    def handle_browser_new(args):
        return open_browser_tab(args or "")

    @staticmethod
    def handle_browser_devtools(args):
        if card := reveal_browser():
            card.open_devtools()

    @staticmethod
    def handle_browser_passwords(args):
        if card := reveal_browser():
            card.open_panel("passwords")

    @staticmethod
    def handle_browser_incognito(args):
        if card := reveal_browser():
            card.open_incognito()
