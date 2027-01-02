"""为插件 UI 包内的普通 Qt WebView 导入选择 Servo 宿主。"""

import builtins
from functools import cached_property
from hashlib import sha256
from importlib.machinery import FileFinder, PathFinder, SourceFileLoader
from pathlib import Path
import sys
from types import CodeType, ModuleType
from weakref import WeakValueDictionary, ref

_WIDGETS = "PyQt5.QtWebEngineWidgets"
_POLICY = "__drifox_webview_imports__"


class WebViewImports:
    def __init__(self, ui_path):
        self.ui_path = Path(ui_path)
        self.plugin_root = (self.ui_path.parent.parent if self.ui_path.name == "pyqt5" and self.ui_path.parent.name == "ui" else self.ui_path.parent)
        self.root_name = ""
        self.owner = ""
        self.members = WeakValueDictionary()
        self.namespaces = WeakValueDictionary()
        self.finders = {}
        self.builtins = {**vars(builtins), "__import__": self.import_module}

    @cached_property
    def package(self):
        import PyQt5
        from ..widgets import plugin_webview

        widgets = ModuleType(_WIDGETS)
        widgets.__dict__["QWebEngineView"] = plugin_webview.WebView
        package = ModuleType("PyQt5")
        package.__dict__["QtWebEngineWidgets"] = widgets
        package.__getattr__ = lambda name: getattr(PyQt5, name)
        return package

    def import_module(self, name, globals=None, locals=None, fromlist=(), level=0):
        if level:
            # 卸载时仍可能有排队的回调。它们不能从同名新包里取到新一代的对象。
            root = sys.modules.get(self.root_name)
            if root is None or self.members.get(self.root_name) is not root:
                raise ImportError(f"插件包 {self.root_name} 已失效")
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
        return ImportError(
            f"插件 {self.plugin_root.name} 使用了尚未适配 Servo 的接口 {name}。"
            "插件网页视图请使用 drifox_zero.sdk.WebView。"
        )

    def snapshot(self):
        """按对象身份备份本次实际导入的包，保留后来占用同名键的其它模块。"""
        result = {key: obj for key, obj in list(self.members.items()) if sys.modules.get(key) is obj}
        for key, spec in list(self.namespaces.items()):
            obj = sys.modules.get(key)
            if obj is not None and getattr(obj, "__spec__", None) is spec:
                result[key] = obj
        return result

    def bind(self, module):
        self.members[module.__name__] = module
        module.__dict__[_POLICY] = self
        module.__dict__["__drifox_service_origin__"] = (self.owner, "ui")
        module.__dict__["__builtins__"] = self.builtins
        from ..dependencies import bind_imports

        bind_imports(module, self.plugin_root)


class _PluginSourceLoader(SourceFileLoader):
    # 缓存只弱引用不可变代码，不保留插件模块、窗口、源码或实例。每次导入仍执行新模块的顶层代码。
    _compiled: WeakValueDictionary[tuple[str, str, bytes, type], CodeType] = WeakValueDictionary()

    def get_code(self, fullname):
        from drifox_zero.loaders._source_file import read_source

        path = self.get_filename(fullname)
        source = Path(path)
        # 预检与真正导入都要验证，避免检查后重定向到另一插件的目录。
        policy = getattr(sys.modules.get(fullname.partition(".")[0]), _POLICY, None)
        if policy is not None:
            relative = source.absolute().relative_to(policy.ui_path.absolute())
            if ".." in relative.parts or any((policy.ui_path / part).is_symlink() for part in relative.parents):
                raise ImportError(f"UI 子模块目录不可信: {path}")
        return self.compile_source(fullname, path, read_source(source))

    def compile_source(self, fullname, path, source, prepared: CodeType | None = None):
        # UI 入口传入已审计的 str，子模块读取原始 bytes。编码声明对两者的处理方式不同。
        raw = source.encode("utf-8") if isinstance(source, str) else source
        key = (fullname, path, sha256(raw).digest(), type(source))
        code = self._compiled.get(key)
        if code is None:
            if isinstance(source, bytes):
                from ..dependencies import tool_preflight

                prepared = tool_preflight.take_child_code(Path(path), source)
            code = prepared if prepared is not None else self.source_to_code(source, path)
            self._compiled[key] = code
        # 存活的 loader 持有本次代码，下一次重载备份旧模块时即可命中。
        self._code = code
        return code

    def exec_module(self, module):
        root = sys.modules[module.__name__.split(".", 1)[0]]
        getattr(root, _POLICY).bind(module)
        super().exec_module(module)


def compile_ui_entry(spec, source: str, path: Path, prepared: CodeType | None = None) -> CodeType:
    """只编译同一份已检查源码。包还没创建，不能走子模块的 exec_module。"""
    loader = _PluginSourceLoader(spec.name, str(path))
    code = loader.compile_source(spec.name, str(path), source, prepared)
    spec.loader_state = code
    return code


class _PluginUiFinder:
    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith("ui_plugin_"):
            return None
        root, separator, child = fullname.partition(".")
        policy = getattr(sys.modules.get(root), _POLICY, None)
        if not separator or policy is None:
            return None
        # PathFinder 会把目录中的文件名集合留在全局缓存。只跟踪本次导入新建的
        # 标准目录查找器，排除插件扩展 __path__ 引入的其它搜索根。
        parts = child.split(".")[:-1]
        directory = str(policy.ui_path.absolute().joinpath(*parts))
        track = all(p.isidentifier() for p in parts) and directory not in sys.path_importer_cache
        spec = PathFinder.find_spec(fullname, path, target)
        if track:
            finder = sys.path_importer_cache.get(directory)
            if type(finder) is FileFinder:
                policy.finders[directory] = ref(finder)
        if spec is not None and isinstance(spec.loader, SourceFileLoader):
            spec.loader = _PluginSourceLoader(fullname, spec.loader.path)
            return spec
        if spec is not None and spec.loader is None and spec.submodule_search_locations is not None:
            # 命名空间包没有 exec_module。按这次查得的 spec 区分同名但不同代的目录。
            policy.namespaces[fullname] = spec
            return spec
        return None


_finder = _PluginUiFinder()


_packages: WeakValueDictionary[str, WebViewImports] = WeakValueDictionary()


def ui_package(name: str, *, validate: bool = False):
    """首选历史模块名。a-b、a_b 等折叠到同名时，各自持有独立包和相对导入。"""
    policy = _packages.get(name)
    if policy is not None:
        modules = policy.snapshot()
        if validate:
            # 已替换的子模块会被 Python 直接复用，无法依靠 finder 拦截。
            for key in (*policy.members, *policy.namespaces):
                if key in sys.modules and key not in modules:
                    raise ImportError(f"插件模块 {key} 被其他来源占用")
        return policy.root_name, modules
    base = "ui_plugin_" + name.replace("-", "_").replace(":", "_").replace(".", "_")
    candidate = base
    index = 0
    while candidate in sys.modules:
        index += 1
        candidate = f"{base}@{index}"
    return candidate, {}


def loaded_ui_packages() -> tuple[WebViewImports, ...]:
    """按包实例区分启动时的模块和热更新后同名的新模块。"""
    return tuple(_packages.values())


def retire_ui_package(name: str):
    policy = _packages.pop(name, None)
    if policy is not None:
        from ..utils.memory_governor import release_frozen_package

        release_frozen_package(policy)
        for key, obj in policy.snapshot().items():
            if sys.modules.get(key) is obj:
                del sys.modules[key]
        for directory, reference in tuple(policy.finders.items()):
            finder = reference()
            if finder is not None and sys.path_importer_cache.get(directory) is finder:
                sys.path_importer_cache.pop(directory, None)
        policy.finders.clear()


def restore_ui_package(name: str, root: ModuleType, modules: dict):
    """回滚只填本次腾出的空位，不能覆盖卸载期间生成的新模块。"""
    if name in _packages or any(sys.modules.get(key, obj) is not obj for key, obj in modules.items()):
        raise RuntimeError(f"插件 {name} 的模块已被替换，放弃恢复")
    _packages[name] = getattr(root, _POLICY)
    restored = object()
    for module in modules.values():
        module.__dict__["__drifox_service_restore__"] = restored
    sys.modules.update(modules)


def preflight_children(modules: dict) -> list[CodeType]:
    """保持编译结果到加载完成。即使检查后再次编辑，导入器仍按实际字节选用代码。"""
    codes = []
    for key, child in modules.items():
        loader = getattr(child, "__loader__", None)
        if isinstance(loader, _PluginSourceLoader):
            try:
                # 使用独立 loader，不能改写当前版本持有的 _code。
                codes.append(_PluginSourceLoader(key, loader.path).get_code(key))
            except FileNotFoundError:
                # 删除和重命名后，交给正常的导入流程决定是否仍需该模块。
                continue
    return codes


def bind_ui_webview_imports(module, ui_path, *, owner: str = ""):
    if _finder not in sys.meta_path:
        index = sys.meta_path.index(PathFinder) if PathFinder in sys.meta_path else len(sys.meta_path)
        sys.meta_path.insert(index, _finder)
    policy = WebViewImports(ui_path)
    policy.root_name = module.__name__
    policy.owner = owner
    policy.bind(module)
    if owner:
        _packages[owner] = policy
