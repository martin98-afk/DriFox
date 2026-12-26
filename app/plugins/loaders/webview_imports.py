"""为插件 UI 包内的普通 Qt WebView 导入选择 Servo 宿主。"""

import builtins
from functools import cached_property
from hashlib import sha256
from importlib.machinery import PathFinder, SourceFileLoader
from pathlib import Path
import sys
from types import CodeType, ModuleType
from weakref import WeakValueDictionary

_WIDGETS = "PyQt5.QtWebEngineWidgets"
_POLICY = "__drifox_webview_imports__"


class WebViewImports:
    def __init__(self, ui_path):
        self.ui_path = Path(ui_path)
        self.builtins = {**vars(builtins), "__import__": self.import_module}

    @cached_property
    def package(self):
        import PyQt5
        from app.widgets.plugin_webview import WebView

        widgets = ModuleType(_WIDGETS)
        widgets.__dict__["QWebEngineView"] = WebView
        package = ModuleType("PyQt5")
        package.__dict__["QtWebEngineWidgets"] = widgets
        package.__getattr__ = lambda name: getattr(PyQt5, name)
        return package

    def import_module(self, name, globals=None, locals=None, fromlist=(), level=0):
        if level:
            return builtins.__import__(name, globals, locals, fromlist, level)
        if name == _WIDGETS:
            for symbol in fromlist or ():
                if symbol not in {"QWebEngineView", "*"}:
                    raise self.unsupported(symbol)
            return self.package.QtWebEngineWidgets if fromlist else self.package
        if name.startswith("PyQt5.QtWebEngine"):
            raise self.unsupported(name)
        if name == "PyQt5" and fromlist:
            other = []
            for symbol in fromlist:
                if symbol.startswith("QtWebEngine") and symbol != "QtWebEngineWidgets":
                    raise self.unsupported(symbol)
                if symbol != "QtWebEngineWidgets":
                    other.append(symbol)
            if len(other) != len(fromlist):
                builtins.__import__(name, globals, locals, tuple(other), level)
                return self.package
        return builtins.__import__(name, globals, locals, fromlist, level)

    def unsupported(self, name):
        return ImportError(f"插件 {self.ui_path.parent.name} 使用了尚未适配 Servo 的接口 {name}。"
                           "插件网页视图请使用 app.plugins.sdk.WebView。")

    def bind(self, module):
        module.__dict__[_POLICY] = self
        module.__dict__["__builtins__"] = self.builtins


class _PluginSourceLoader(SourceFileLoader):
    # 缓存只弱引用不可变代码，不保留插件模块、窗口、源码或实例。每次导入仍执行新模块的顶层代码。
    _compiled: WeakValueDictionary[tuple[str, str, bytes], CodeType] = WeakValueDictionary()

    def get_code(self, fullname):
        # 相同时间戳、相同长度的文件也可能已改变。以实际读取的内容判断，同时避免递归删除 pyc。
        path = self.get_filename(fullname)
        source = self.get_data(path)
        key = (fullname, path, sha256(source).digest())
        code = self._compiled.get(key)
        if code is None:
            code = self.source_to_code(source, path)
            self._compiled[key] = code
        # 存活的 loader 持有本次代码，下一次重载备份旧模块时即可命中。
        self._code = code
        return code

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
