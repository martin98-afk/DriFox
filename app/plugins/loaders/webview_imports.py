"""为插件 UI 包内的普通 Qt WebView 导入选择 Servo 宿主。"""

import ast
import builtins
from functools import cached_property
from importlib.machinery import PathFinder, SourceFileLoader
from pathlib import Path
import sys
from types import ModuleType

from loguru import logger

_WIDGETS = "PyQt5.QtWebEngineWidgets"
_POLICY = "__drifox_webview_imports__"
_PAGE_METHODS = {"runJavaScript", "toHtml", "toPlainText"}
# 方法名与其他 Qt 控件重名时，仅跳过能识别出具体控件的调用。
_VIEW_METHODS = {
    "icon",
    "stop",
    "back",
    "forward",
    "settings",
    "history",
    "selectedText",
    "hasSelection",
    "findText",
    "setContent",
    "setPage",
    "setZoomFactor",
    "zoomFactor",
    "pageAction",
    "triggerPageAction",
    "iconUrl",
    "iconChanged",
    "iconUrlChanged",
    "loadProgress",
    "selectionChanged",
    "renderProcessTerminated",
}
_ENGINE_METHODS = {
    "setWebChannel",
    "webChannel",
    "setDevToolsPage",
    "devToolsPage",
    "setUrlRequestInterceptor",
    "printToPdf",
    "setFeaturePermission",
    "setLifecycleState",
    "renderProcessTerminated",
}


def _name(node):
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


def _unsupported_api(tree):
    nodes = list(ast.walk(tree))
    view_classes = {"QWebEngineView"}
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            module = getattr(node, "module", None)
            for alias in node.names:
                if module == _WIDGETS:
                    if alias.name != "QWebEngineView":
                        return alias.name
                    view_classes.add(alias.asname or alias.name)
                if "QtWebEngineCore" in (module or "") or "QtWebEngineCore" in alias.name:
                    return "QtWebEngineCore"
        name = _name(node) or ""
        if name.startswith("QWebEngine") and name != "QWebEngineView":
            return name

    other_qt_objects = set()
    pages = set()
    for node in nodes:
        if isinstance(node, ast.ClassDef) and any(_name(base) in view_classes for base in node.bases):
            # 原生事件重载和 createWindow 的语义依赖 Qt 子类。
            return node.name
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
            constructor = _name(node.value.func) or ""
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if constructor == "page":
                pages.update(ast.unparse(target) for target in targets)
            elif constructor not in view_classes and constructor.startswith("Q") and constructor[1:2].isupper():
                other_qt_objects.update(ast.unparse(target) for target in targets)

    for node in nodes:
        if isinstance(node, ast.Attribute):
            receiver = node.value
            if node.attr in _ENGINE_METHODS:
                return node.attr
            is_page = isinstance(receiver, ast.Call) and _name(receiver.func) == "page"
            if (is_page or ast.unparse(receiver) in pages) and node.attr not in _PAGE_METHODS:
                return node.attr
            if node.attr in _VIEW_METHODS and ast.unparse(receiver) not in other_qt_objects:
                return node.attr
        if isinstance(node, ast.Call) and _name(node.func) == "runJavaScript":
            if len(node.args) > 2 or (
                len(node.args) == 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, int)
            ):
                return "runJavaScript(worldId)"
    return None


class WebViewImports:
    def __init__(self, ui_path):
        self.ui_path = Path(ui_path)
        self.builtins = {**vars(builtins), "__import__": self.import_module}

    @cached_property
    def compatible(self):
        from app.widgets.servo_view import servo_host_path

        if servo_host_path() is None:
            return self._legacy(self.ui_path, "缺少 Servo 宿主")
        # 首次旧式导入才读源码，热重载时重新判定整个 UI 包。
        try:
            for path in self.ui_path.rglob("*.py"):
                reason = _unsupported_api(ast.parse(path.read_bytes(), filename=str(path)))
                if reason:
                    return self._legacy(path, reason)
        except (SyntaxError, OSError, UnicodeError) as exc:
            return self._legacy(self.ui_path, str(exc))
        return True

    def _legacy(self, path, reason):
        self.legacy_reason = f"{path.name}，{reason}"
        logger.info(f"[插件 WebView] {self.ui_path.parent.name} 需要旧 Qt 后端（{self.legacy_reason}）")
        return False

    @cached_property
    def package(self):
        import PyQt5
        from app.widgets.plugin_webview import WebView

        widgets = ModuleType(_WIDGETS)
        widgets.QWebEngineView = WebView
        package = ModuleType("PyQt5")
        package.QtWebEngineWidgets = widgets
        package.__getattr__ = lambda attr: getattr(PyQt5, attr)
        return package

    def import_module(self, name, globals=None, locals=None, fromlist=(), level=0):
        if not level and name == _WIDGETS and self.compatible:
            return self.package.QtWebEngineWidgets if fromlist else self.package
        if not level and name == "PyQt5" and fromlist and "QtWebEngineWidgets" in fromlist and self.compatible:
            other = tuple(item for item in fromlist if item != "QtWebEngineWidgets")
            builtins.__import__(name, globals, locals, other, level)
            return self.package
        try:
            return builtins.__import__(name, globals, locals, fromlist, level)
        except ImportError as exc:
            if not level and (name.startswith("PyQt5.QtWebEngine") or
                              name == "PyQt5" and any(s.startswith("QtWebEngine") for s in fromlist or ())):
                reason = getattr(self, "legacy_reason", name)
                raise ImportError(f"插件 {self.ui_path.parent.name} 需要旧 Qt 接口（{reason}）。"
                                  "请迁移到 app.plugins.sdk.WebView；源码环境可运行 uv sync --extra legacy-webengine。") from exc
            raise

    def bind(self, module):
        module.__dict__[_POLICY] = self
        module.__dict__["__builtins__"] = self.builtins


class _PluginSourceLoader(SourceFileLoader):
    def exec_module(self, module):
        root = sys.modules[module.__name__.split(".", 1)[0]]
        getattr(root, _POLICY).bind(module)
        super().exec_module(module)


class _PluginUiFinder:
    def find_spec(self, fullname, path=None, target=None):
        root, separator, _ = fullname.partition(".")
        if not separator or not root.startswith("ui_plugin_") or not getattr(sys.modules.get(root), _POLICY, None):
            return None
        spec = PathFinder.find_spec(fullname, path, target)
        if spec is not None and isinstance(spec.loader, SourceFileLoader):
            spec.loader = _PluginSourceLoader(fullname, spec.loader.path)
            return spec
        return None


_finder = _PluginUiFinder()


def bind_ui_webview_imports(module, ui_path):
    if _finder not in sys.meta_path:
        index = sys.meta_path.index(PathFinder) if PathFinder in sys.meta_path else len(sys.meta_path)
        sys.meta_path.insert(index, _finder)
    WebViewImports(ui_path).bind(module)
