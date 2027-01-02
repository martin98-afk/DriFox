"""制作中的 UI 只在本地容器实例化，不在正式注册表登记组件或命令。

这里隔离的是插件发现、模块名和 SDK 能力。与其它原生控件相同，Python 在主进程执行。
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
import importlib.util
import inspect
import json
from pathlib import Path
import re
import runpy
import shutil
import sys
import tempfile
import traceback
from uuid import uuid4

from PyQt5.QtCore import QProcess, QProcessEnvironment, QTimer
from PyQt5.QtGui import QPainter
from PyQt5.QtWidgets import QWidget

from drifox_zero.capabilities import catalog
from drifox_zero.loaders._ast_guard import guard_plugin_module
from .loaders.webview_imports import bind_ui_webview_imports, compile_ui_entry
from .dependencies import plugin_catalog, ui_sources
from .ui_plugin_registry import UIPluginRegistry
from .dependencies import base_paths
from .dependencies import safe_mode


def _check_name(name: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name) or name.startswith("system-"):
        raise ValueError(f"不支持的插件目录名 {name!r}")


def _tree(root: Path) -> dict[Path, bytes]:
    """比对实际内容而非 mtime。拒绝链接和特殊文件，避免把试制目录之外的内容带入安装包。"""
    if root.is_symlink() or root.is_junction() or not root.is_dir():
        raise ValueError(f"无效的插件目录 {root}")
    result = {}
    total = 0
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"不能试用含链接的插件 {rel}")
        if path.is_dir() or "__pycache__" in rel.parts or path.suffix == ".pyc":
            continue
        if not path.is_file() or ".git" in rel.parts:
            raise ValueError(f"请移除版本库或特殊文件 {rel}")
        total += path.stat().st_size
        if total > 32 * 1024 * 1024:
            raise ValueError("试用包超过 32 MiB，请先移除构建产物和非必要资源")
        result[rel] = path.read_bytes()
    return result


def _fingerprint(files: dict[Path, bytes]) -> dict[Path, bytes]:
    """非活跃项目只保留原插件的内容摘要，避免长时间持有整份文件和真实配置。"""
    return {path: sha256(data).digest() for path, data in files.items()}


def _materialize(files: dict[Path, bytes], dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=False)
    for rel, data in files.items():
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


class _Entries:
    """按正式签名绑定参数，仅收集本次试用的页面工厂。"""

    _keys = ("card:floating", "window", "workbench:page", "workspace:page")

    def __init__(self, name: str):
        self.name = name
        self.pages: dict[str, type] = {}
        self.details: dict[str, tuple[str, str]] = {}

    def __getitem__(self, key):
        if key != "ui.slots":
            raise KeyError(key)
        return self.slots

    def slots(self, action, *, slot="", entry_id="", **options):
        from .capabilities.slots import _catalog, _describe

        live = UIPluginRegistry.get_instance()
        bindings = _catalog(live, self.name)
        if action == "list":
            return [_describe(key, bindings[key]) for key in self._keys]
        if action != "register" or slot not in bindings:
            raise ValueError("不支持的试用槽位")
        binding = bindings[slot]
        inspect.signature(binding.register).bind(self.name, entry_id, **dict(binding.fixed), **options)
        if slot not in self._keys:
            return False
        if not isinstance(entry_id, str) or not entry_id or entry_id in self.pages:
            raise ValueError(f"无效或重复的试用入口 {entry_id}")
        if slot == "card:floating":
            if options["container"] not in ("top", "bottom", "left", "right", "full", "completion"):
                raise ValueError(f"入口 {entry_id} 的显示位置无效")
            if options["container"] == "completion" and entry_id in {"command", "file_mention"}:
                raise ValueError(f"入口 {entry_id} 为系统保留名称")
        current = binding.index.get(entry_id)
        if current is not None and current.plugin_name != self.name:
            raise ValueError(f"入口 {entry_id} 已由 {current.plugin_name} 使用，请另取标识")
        self.pages[entry_id] = options["widget_class"]
        self.details[entry_id] = (str(options.get("title") or self.name), str(options.get("container") or slot))
        return True


_CHOICE = Path("ui/studio-choice.json")


def _check_paint(widget: QWidget, module: str, on_error) -> None:
    """只包裹本次试用自己定义的绘制方法。Qt 不会把虚函数异常传回 load。"""
    failed = False
    checking = True
    first_error = None

    def protect(paint):
        def draw(view, event):
            nonlocal failed, first_error
            if failed:
                return
            try:
                paint(view, event)
            except (Exception, SystemExit) as exc:
                # 在 Qt 收回绘图设备之前结束画笔。异常栈持有的 QPainter 延迟析构可能令宿主崩溃。
                for frame, _ in traceback.walk_tb(exc.__traceback__):
                    for value in tuple(frame.f_locals.values()):
                        if isinstance(value, QPainter):
                            with suppress(RuntimeError):
                                if value.isActive() and value.device() is view:
                                    value.end()
                traceback.clear_frames(exc.__traceback__)
                failed = True
                if checking:
                    first_error = exc
                elif on_error:
                    on_error(exc)

        return draw

    classes = {cls for view in [widget, *widget.findChildren(QWidget)] for cls in type(view).__mro__}
    guarded = False
    for cls in classes:
        if cls.__module__.partition(".")[0] == module and "paintEvent" in vars(cls):
            cls.paintEvent = protect(cls.paintEvent)
            guarded = True
    if guarded:
        # 真实首帧通过后再记版。后续动画失败由面板在绘制事件返回后处理。
        widget.grab()
        checking = False
        if first_error is not None:
            error, first_error = first_error, None
            raise error


class StudioChoicePending(ValueError):
    """选项已经写入，但页面还没有实现切换。保留文件监听，等下一次保存。"""

    studio_pending = True


@dataclass
class StudioChoice:
    question: str
    options: list[str]
    selected: str

    @classmethod
    def parse(cls, raw: bytes) -> StudioChoice:
        if len(raw) > 4096:
            raise ValueError("ui/studio-choice.json 超过 4 KB")
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"ui/studio-choice.json 格式有误，{exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("ui/studio-choice.json 需要一个对象")
        question, options, selected = data.get("question"), data.get("options"), data.get("selected")
        if not isinstance(question, str) or not question.strip() or len(question) > 45 or not question.isprintable():
            raise ValueError("ui/studio-choice.json 的 question 需要 1 到 45 个可见字符")
        if (
            not isinstance(options, list)
            or not 2 <= len(options) <= 3
            or not all(isinstance(s, str) and 0 < len(s) <= 6 and s.isprintable() and s.strip() == s for s in options)
            or len(set(options)) != len(options)
            or not isinstance(selected, str)
            or selected not in options
        ):
            raise ValueError("ui/studio-choice.json 需要 2 到 3 个不同的短选项，每项最多 6 字，selected 须在其中")
        return cls(question, options, selected)


@dataclass
class Revision:
    root: Path
    files: dict[Path, bytes]
    entry: str
    capabilities: list[str]
    title: str = ""
    placement: str = ""
    choice: StudioChoice | None = None

    def describe_access(self) -> str:
        labels = []
        for key in self.capabilities:
            spec = catalog.get(key)
            if key == "storage.data_dir":
                labels.append("获取本地数据目录")
            elif spec:
                labels.append(spec.summary)
            else:
                labels.append("全部能力" if key == "*" else key)
        return "、".join(labels) or "未申请宿主能力"


def _studio_api() -> str:
    """只公开本版本的签名和授权目录，不依赖可读的宿主源文件。"""
    from drifox_zero import sdk

    rows = [
        "# 当前 DriFox 的 UI 插件公开接口",
        "",
        "在 ui/__init__.py 里定义 register_ui(registry)。清单申请 ui.slots，使用 registry['ui.slots']('register', slot=槽位, entry_id=标识, widget_class=页面类, ...) 。",
        "浮动卡通过 container 选择 left、right、bottom、full、completion。浮动卡使用 card:floating，独立窗口使用 window。",
        "页面为 PyQt5 QWidget，接受 parent=None。保留生成入口、closed 信号、show_card、set_context_provider 和主题刷新。",
        "主题颜色从上下文 colors 或 theme_manager.get_current_colors() 取，使用 theme_manager.is_light_theme() 判断主题。",
        "Web 页面保留生成的 webui 桥。页面 build 用 self.emit 发送状态，JS 用 drifox.on 接收，drifox.rpc 调用 rpc_ 方法。",
        "长列表可用 ui=web-list 创建示例。用稳定键和定高滚动容器，排序或筛选改变时 list.update，原位更新用 list.patch。",
        "新模板的 emit_rows 按 ID 合并连续版本的完整行。忽略旧版本，缺口取快照。挂起重建时从 Python 恢复。",
        "复用行的事件从当前节点读取 ID，测试快滚后点击、离屏行更新和切回。旧插件先核对自带 webui 的方法。",
        "",
    ]
    from .capabilities.slots import _catalog, _describe

    bindings = _catalog(UIPluginRegistry.get_instance(), "")
    for key in _Entries._keys:
        desc = _describe(key, bindings[key])
        rows.append(f"- {key} 必填 {desc['required']}，选填 {desc['optional']}")
    rows.extend(
        [
            "",
            "## 允许从 drifox_zero.sdk 导入的公开符号",
            "、".join(sorted(sdk.__all__)),
            "",
            "## 当前版本支持 UI 的能力",
            "只在 .drifox-plugin/plugin.json 的 capabilities 列出实际所需的 ID，不需要时用 []。",
            '从 drifox_zero.sdk 导入 caps_for。用 caps_for("能力ID", plugin=插件名, surface="ui") 取值。',
            "试用时没有正式能力，请处理 None 和 context 中的 preview 标记。没有公开用法时不要推测或绕过权限。",
        ]
    )
    for key, spec in sorted(catalog.CATALOG.items()):
        if "ui" in spec.surfaces:
            rows.append(f"- {key} ({spec.value_style})  {spec.summary}")
    return "\n".join(rows) + "\n"


def _studio_write(folder: Path, name: str, data: dict) -> None:
    temporary = folder / (".studio-" + uuid4().hex)
    temporary.write_bytes(json.dumps(data, ensure_ascii=False).encode())
    temporary.replace(folder / name)


def _read_record(path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("制作记录无效")
    item = json.loads(path.read_bytes())
    if not isinstance(item, dict):
        raise ValueError("制作记录格式错误")
    return item


# 仅跨插件热重载保留显式导出的试玩状态，退出进程即释放，不写入记录或安装目录。
_play_cache: dict[Path, tuple[str, str, bytes]] = {}


class UITrial:
    """每个制作任务各有一份工作区、试用快照与可回滚的安装记录。"""

    def __init__(self, plugin: str = "", *, _resume: str = ""):
        self.base = base_paths.get_app_data_dir().resolve()
        if _resume and not re.fullmatch("[0-9a-f]{32}", _resume):
            raise ValueError("制作记录编号无效")
        self.folder = self.base / "plugin-studio" / (_resume or uuid4().hex)
        self.work = self.folder / "work"
        self.plugin = plugin
        self.baseline: dict[Path, bytes] | None = None
        self.revisions: list[Path] = []
        self.ready: Revision | None = None
        self._pending: Revision | None = None
        self._scratch: Path | None = None
        self._chosen: dict[str, str] = {}
        self.installed = False
        self.liked = 0
        self._module = ""
        if self.folder.parent.is_symlink() or self.folder.parent.is_junction():
            raise ValueError("试制根目录不能是链接")
        self._last_save = None
        self._passed = None
        self._checking_copy = False
        self._request_id = 0
        self.record: dict = {}
        if _resume:
            if not self.work.is_dir() or self.work.resolve() != self.work:
                raise ValueError("工作目录已移除或变为链接")
            self._restore()
            return
        self.folder.mkdir(mode=0o700, parents=True)
        self.work.mkdir(mode=0o700)
        self.prepare()
        if plugin:
            _check_name(plugin)
            live = self._target(plugin)
            info = plugin_catalog.get_plugin(plugin)
            originals = self._installed_files(info, live)
            self.baseline = _fingerprint(originals)
            # 真实配置只在确认更新时原样带回，不复制进试制区。
            _materialize({k: v for k, v in originals.items() if k != Path("config.json")}, self.work / plugin)

    def prepare(self) -> None:
        if self.work.resolve() != self.work:
            raise ValueError("试制目录不能是链接")
        api = self.folder / "API.md"
        text = _studio_api().encode()
        if api.is_symlink() or not api.is_file() or api.stat().st_size != len(text) or api.read_bytes() != text:
            tmp = self.folder / (".api-" + uuid4().hex)
            tmp.write_bytes(text)
            tmp.replace(api)
        if not (self.work / "request.json").exists():
            _studio_write(self.work, "request.json", {"id": self._request_id})
        # 让首次读取回执也有明确的起点。id 0 不是提交，不能用作加载成功的凭据。
        if self._request_id == 0 and not (self.folder / "reply.json").exists():
            _studio_write(self.folder, "reply.json", {"id": 0, "ok": True, "status": "ready"})

    @classmethod
    def restore_all(cls) -> list[UITrial]:
        """按最近使用时间恢复元数据。打开列表不会导入、执行或自动安装旧代码。"""
        root = base_paths.get_app_data_dir().resolve() / "plugin-studio"
        if not root.is_dir() or root.resolve() != root:
            return []
        rows = []
        for folder in root.iterdir():
            if not re.fullmatch("[0-9a-f]{32}", folder.name):
                continue
            try:
                trial = cls(_resume=folder.name)
                path = folder / "record.json"
                rows.append(((path if path.exists() else folder).stat().st_mtime_ns, trial))
            except OSError, ValueError, TypeError, RecursionError, KeyError, AttributeError, OverflowError:
                continue
        rows.sort(key=lambda item: item[0])
        return [s for _, s in rows]

    def _restore(self) -> None:
        record = self.folder / "record.json"
        if record.exists() or record.is_symlink():
            data = _read_record(record)
            if data.get("schema") != 1 or data.get("dismissed"):
                raise ValueError("已移除的制作记录")
            self.plugin = data["plugin"]
            if self.plugin:
                _check_name(self.plugin)
            if data.get("baseline") is not None:
                self.baseline = {Path(key): bytes.fromhex(value) for key, value in data["baseline"].items()}
            self.installed = bool(data.get("installed"))
            self._chosen = dict(data.get("chosen", {}))
            self.record = dict(data["track"])
            for rid in data.get("versions", []):
                if not re.fullmatch("[0-9a-f]{32}", rid) or not self.plugin:
                    continue
                path = self.folder / "versions" / rid / self.plugin
                if path.is_dir() and path.resolve() == path:
                    self.revisions.append(path)
                    if data.get("liked") == rid:
                        self.liked = len(self.revisions)
        else:
            # 兼容只有 work、progress.json 或 ready.json 的旧版。未提交的文件也能继续制作。
            roots = [p for p in self.work.iterdir() if p.is_dir() and not p.name.startswith(".")]
            if len(roots) != 1 or roots[0].resolve() != roots[0]:
                raise ValueError("未找到可恢复的工作副本")
            _check_name(roots[0].name)
            self.plugin = roots[0].name
            self.record = {"brief": self.plugin, "title": self.plugin, "started": True}
        reply = self.folder / "reply.json"
        if reply.is_file():
            self._request_id = int(_read_record(reply).get("id", 0))

    def remember(self, track: dict) -> None:
        if self.folder.resolve() != self.folder:
            raise ValueError("试制目录已改变")
        self.record = track
        ids = [p.parent.name for p in self.revisions]
        _studio_write(
            self.folder,
            "record.json",
            {
                "schema": 1,
                "plugin": self.plugin,
                "track": track,
                "versions": ids,
                "liked": ids[self.liked - 1] if 0 < self.liked <= len(ids) else "",
                "chosen": self._chosen,
                "installed": self.installed,
                "baseline": None if self.baseline is None else {str(k): v.hex() for k, v in self.baseline.items()},
            },
        )

    @staticmethod
    def _trash_root() -> Path:
        root = base_paths.get_app_data_dir().resolve() / "plugin-studio" / ".trash"
        if root.resolve() != root or root.is_junction() or root.parent.is_junction():
            raise ValueError("回收站路径已改变")
        return root

    @classmethod
    def deleted(cls) -> list[dict]:
        root = cls._trash_root()
        if not root.is_dir():
            return []
        rows = []
        for folder in root.iterdir():
            if not re.fullmatch("[0-9a-f]{32}", folder.name) or folder.is_symlink() or folder.is_junction():
                continue
            try:
                record = _read_record(folder / "record.json")
                track = record["track"]
                rows.append(
                    {
                        "id": folder.name,
                        "name": track.get("alias") or track.get("title") or track.get("brief") or "未命名作品",
                    }
                )
            except OSError, ValueError, AttributeError, KeyError, TypeError, RecursionError:
                continue
        return rows

    def trash(self) -> None:
        root = self._trash_root()
        if self.folder != root.parent / self.folder.name or self.folder.resolve() != self.folder:
            raise ValueError("制作记录路径已改变")
        root.mkdir(exist_ok=True, mode=0o700)
        target = root / self.folder.name
        if target.exists() or target.is_symlink():
            raise ValueError("回收站已有同名记录")
        self.folder.rename(target)
        _play_cache.pop(self.folder, None)

    @classmethod
    def recover(cls, key: str, *, erase: bool = False):
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
            raise ValueError("记录编号无效")
        root = cls._trash_root()
        path = root / key
        if path.resolve() != path or path.is_junction() or not path.is_dir():
            raise ValueError("记录不存在")
        if erase:
            shutil.rmtree(path)
            return None
        dest = root.parent / key
        if dest.exists() or dest.is_symlink():
            raise ValueError("原位置已有作品，请保留两份并检查")
        path.rename(dest)
        try:
            return cls(_resume=key)
        except Exception:
            dest.rename(path)
            raise

    def checkpoint(self, state) -> None:
        """只存插件主动导出的数值进度。草稿文字、密钥等字符串不自动写盘。"""
        if not state or self.installed or self.folder.resolve() != self.folder or not self.folder.is_dir():
            return
        name, entry, payload = state
        if name != self.plugin or len(payload) > 32768:
            return
        if self._last_save == state:
            return
        data = json.loads(payload)
        if not isinstance(data, dict):
            return

        def numeric(value, depth=0):
            if type(value) in (int, float, bool):
                return True
            return (
                depth < 2
                and isinstance(value, list)
                and len(value) <= 512
                and all(numeric(v, depth + 1) for v in value)
            )

        kept = {
            key: value
            for key, value in data.items()
            if isinstance(key, str)
            and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,40}", key)
            and not re.search("pass|^pin$|token|key|secret|phone|otp|account|card|code", key, re.I)
            and not re.search("address|email|input|text|credential|auth|cookie|private", key, re.I)
            and numeric(value)
        }
        if not kept:
            (self.folder / "play.json").unlink(missing_ok=True)
            self._last_save = state
            return
        record = {"name": name, "entry": entry, "data": kept}
        _studio_write(self.folder, "play.json", record)
        self._last_save = state

    def discard_empty(self) -> None:
        if self.folder.resolve() == self.folder and not self.revisions and not self.record and not self._request_id:
            if not any(path.name != "request.json" for path in self.work.iterdir()) or (
                self.plugin and self.baseline is not None and not (self.folder / "record.json").exists()
            ):
                shutil.rmtree(self.folder)

    def dismiss(self) -> None:
        if self.folder.resolve() != self.folder:
            raise ValueError("试制目录已改变")
        _studio_write(self.folder, "record.json", {"schema": 1, "dismissed": True})
        _play_cache.pop(self.folder, None)

    def keep_play(self, state: tuple[str, str, bytes] | None) -> None:
        _play_cache.pop(self.folder, None)
        if state is not None:
            _play_cache[self.folder] = state
            while len(_play_cache) > 32:
                _play_cache.pop(next(iter(_play_cache)))

    def take_play(self) -> tuple[str, str, bytes] | None:
        state = _play_cache.pop(self.folder, None)
        if state is not None or self.installed:
            return state
        try:
            path = self.folder / "play.json"
            if path.stat().st_size <= 65536:
                saved = _read_record(path)
                if saved["name"] == self.plugin and isinstance(saved["data"], dict):
                    return self.plugin, saved["entry"], json.dumps(saved["data"], allow_nan=False).encode()
        except OSError, ValueError, KeyError, TypeError, RecursionError:
            pass
        return None

    @staticmethod
    def _resource(relative: str) -> Path:
        return ui_sources.studio_resource(relative)

    def _create_draft(self, data: dict) -> None:
        name, title = data.get("name"), data.get("title")
        position, mode = data.get("position"), data.get("ui", "native")
        if not isinstance(name, str) or not isinstance(title, str) or len(title) > 60:
            raise ValueError("请提供插件目录名 name 和不超过 60 字的 title")
        _check_name(name)
        if self.plugin or any(p.is_dir() for p in self.work.iterdir()):
            raise ValueError("工作区已有插件，请直接修改已有副本")
        script = self._resource("ui-plugin-creator/scripts/scaffold_ui.py")
        helpers = runpy.run_path(str(script))
        if position not in helpers["POSITIONS"] or mode not in helpers.get("UI_MODES", ("native", "web")):
            raise ValueError("请指定有效的 position 和 ui 类型 native、web 或 web-list")
        if self._target(name).exists() or plugin_catalog.get_plugin(name):
            raise ValueError("插件名已占用，请另取名称")
        helpers["scaffold"](self.work / name, title.strip(), position, mode)

    def _accept_first(self) -> None:
        """首版只需一次完整写入。尾标到达前不创建目录，也不执行半截代码。"""
        path = self.work / "first.py"
        if self.plugin or self._request_id or path.is_symlink() or not path.is_file():
            return
        if path.stat().st_size > 65536:
            return
        raw = path.read_bytes()
        if raw == getattr(self, "_invalid_first", None) or not raw.rstrip().endswith(b"\n# play"):
            return
        first = raw.splitlines()[0]
        if not first.startswith(b"# "):
            return
        try:
            meta = json.loads(first[2:])
            if not isinstance(meta, dict):
                raise ValueError("首行需要 name、title 和 position")
            self._create_draft({**meta, "ui": "native"})
        except (ValueError, RuntimeError, OSError) as exc:
            self._invalid_first = raw
            _studio_write(self.folder, "reply.json", {"id": 0, "ok": False, "error": str(exc)[:300]})
            return
        name = meta["name"]
        dest = self.work / name / "ui/page.py"
        dest.write_bytes(raw)
        self._request_id = 1
        self.plugin = name
        _studio_write(self.work, "request.json", {"id": 1})
        _studio_write(self.folder, "ready.json", {"revision": "1", "hint": str(meta.get("hint", ""))[:70]})
        _studio_write(
            self.folder,
            "reply.json",
            {"id": 1, "ok": True, "revision": "1", "plugin": name, "page": str(dest)},
        )

    def accept_request(self) -> None:
        """处理当前试制任务的文件请求。模型只需读写文件，不必启动本地解释器。"""
        path = self.work / "request.json"
        if self.folder.resolve() != self.folder or self.work.resolve() != self.work or path.is_symlink():
            return
        try:
            if not path.is_file() or path.stat().st_size > 8192:
                return
            data = json.loads(path.read_bytes())
        except OSError, ValueError, RecursionError:
            return  # 编辑器可能先截断再写入，等完整的下一次通知。
        if data == {"id": 0}:
            self._accept_first()
            return
        number = data.get("id") if isinstance(data, dict) else None
        if type(number) is not int or not self._request_id < number <= 2**53 - 1:
            return
        self._request_id = number
        action = data.get("action")
        reply = {"id": number, "ok": True}
        try:
            if action == "create":
                self._create_draft(data)
                reply["plugin"] = data["name"]
            elif action == "progress":
                ready = self.folder / "ready.json"
                base = ""
                if ready.is_file() and not ready.is_symlink() and ready.stat().st_size <= 8192:
                    base = json.loads(ready.read_bytes()).get("revision", "")
                _studio_write(
                    self.folder,
                    "progress.json",
                    {
                        "base": base,
                        "id": str(number),
                        "message": str(data.get("message", ""))[:60],
                        "decision": str(data.get("decision", ""))[:45],
                    },
                )
            elif action == "stage":
                revision = str(number)
                _studio_write(
                    self.folder,
                    "ready.json",
                    {
                        "revision": revision,
                        "entry": str(data.get("entry", ""))[:128],
                        "hint": str(data.get("hint", ""))[:90],
                        "changes": str(data.get("changes", ""))[:90],
                    },
                )
                reply["revision"] = revision
            else:
                raise ValueError("action 仅支持 create、progress、stage。安装由用户在灵感位确认")
        except (ValueError, RuntimeError, OSError, AttributeError) as exc:
            reply.update(ok=False, error=str(exc)[:500])
        _studio_write(self.folder, "reply.json", reply)

    def _target(self, name: str) -> Path:
        root = self.base / "plugins"
        if root.is_symlink() or root.is_junction():
            raise ValueError("用户插件根目录不能是链接")
        return root / name

    def _installed_files(self, info, target: Path) -> dict[Path, bytes]:
        if not info or info.plugin_type != "user" or info.overridden_by == "system" or info.path.resolve() != target:
            raise ValueError("只能复制当前启用的用户插件")
        originals = _tree(target)
        if self.baseline is not None and _fingerprint(originals) != self.baseline:
            raise ValueError("原插件已改变，请保留当前修改并重新核对")
        return originals

    def matches_installation(self) -> bool:
        """继续标注前核对安装来源，避免把新版插件的意见发给过期副本。"""
        if not self.plugin or self.baseline is None:
            return False
        try:
            self._installed_files(plugin_catalog.get_plugin(self.plugin), self._target(self.plugin))
            return True
        except OSError, ValueError:
            return False

    def has_update(self) -> bool:
        """安装版的原样副本不用重装。用户试选的选项也属于改动。"""
        if self.ready is None:
            return False
        if self.baseline is None:
            return True
        files = self.ready.files
        if _fingerprint(files) != {k: v for k, v in self.baseline.items() if k != Path("config.json")}:
            return True
        choice = self.ready.choice
        return bool(choice and choice.selected != StudioChoice.parse(files[_CHOICE]).selected)

    def matches_work(self, entry: str = "") -> bool:
        """相同内容的重复保存或随后到达的交付通知不需要销毁实例。"""
        current = self.ready or self._pending
        if not current or (entry and current.entry != entry):
            return False
        try:
            if self.work.resolve() != self.work:
                return False
            roots = [p for p in self.work.iterdir() if p.is_dir() and not p.name.startswith(".")]
            return roots == [self.work / self.plugin] and _tree(roots[0]) == current.files
        except OSError, ValueError:
            return False

    def _snapshot(self, entry: str, reuse_previous: bool = False) -> Revision:
        if self.work.is_symlink() or self.work.resolve() != self.work:
            raise ValueError("试制目录不能是链接")
        roots = [p for p in self.work.iterdir() if p.is_dir() and not p.name.startswith(".")]
        if len(roots) != 1:
            raise ValueError(f"请在 {self.work} 下准备一个插件目录，当前找到 {len(roots)} 个")
        source = roots[0]
        _check_name(source.name)
        if self.plugin and self.plugin != source.name:
            raise ValueError("试制目录与目标插件名不符")
        files = _tree(source)
        if Path("config.json") in files:
            raise ValueError("config.json 是运行时配置，请使用清单的 config_schema")
        manifest = json.loads(files.get(Path(".drifox-plugin/plugin.json"), b"{}"))
        if manifest.get("name") != source.name or manifest.get("api_version") != 2:
            raise ValueError(".drifox-plugin/plugin.json 的 name 应与目录同名，api_version 应为 2")
        if not manifest.get("components", {}).get("ui") or Path("ui/__init__.py") not in files:
            raise ValueError("缺少 components.ui 或 ui/__init__.py")
        capabilities = manifest.get("capabilities")
        if not isinstance(capabilities, list) or catalog.unknown_declared(capabilities):
            raise ValueError("请在清单中显式声明所需的有效 capabilities，无需权限时使用 []")
        root = self.folder / "versions" / uuid4().hex / source.name
        if root.parent.parent.resolve() != root.parent.parent:
            raise ValueError("版本目录不能是链接")
        # 重新打开同一份代码复用上次快照，单纯重载不能增加版本号或改变收藏。
        previous = self.revisions[-1] if self.revisions else None
        if (
            reuse_previous
            and previous
            and previous.resolve() == previous
            and previous.is_dir()
            and _tree(previous) == files
        ):
            root = previous
        else:
            self._scratch = root.parent
            _materialize(files, root)
        checker = self._resource("plugin-creator/scripts/check_plugin_imports.py")
        problems = runpy.run_path(str(checker))["check"](root)
        if problems:
            raise ValueError("\n".join(problems[:8]))
        ui_sources.validate_trial(root)
        self.plugin = source.name
        choice = StudioChoice.parse(files[_CHOICE]) if _CHOICE in files else None
        return Revision(root, files, entry, capabilities, choice=choice)

    def preflight(self, parent, entry, done):
        """安装版先在短命进程构造和绘制快照。仅同一份通过的内容可在主进程加载。"""
        if not getattr(sys, "frozen", False):
            return None
        if self.work.resolve() != self.work:
            raise ValueError("试制目录已改变")
        roots = [p for p in self.work.iterdir() if p.is_dir() and not p.name.startswith(".")]
        if len(roots) != 1:
            raise ValueError("请先完成一个插件目录")
        source = roots[0]
        _check_name(source.name)
        if self.plugin and self.plugin != source.name:
            raise ValueError("试制目录与目标插件名不符")
        files = _tree(source)
        identity = (source.name, entry, _fingerprint(files))
        if identity == self._passed:
            return None
        temporary = tempfile.TemporaryDirectory(prefix="drifox-probe-", ignore_cleanup_errors=True)
        base = Path(temporary.name)
        _materialize(files, base / "candidate" / source.name)
        _studio_write(base, "entry.json", {"entry": entry, "plugin": source.name})
        proc = QProcess(parent)
        proc.setWorkingDirectory(str(base))
        proc.setStandardOutputFile(QProcess.nullDevice())
        proc.setStandardErrorFile(QProcess.nullDevice())
        env = QProcessEnvironment.systemEnvironment()
        env.insert("DRIFOX_DATA_DIR", str(base))
        env.insert("QT_QPA_PLATFORM", "offscreen")
        env.insert("DRIFOX_TRIAL_PROBE", "1")
        proc.setProcessEnvironment(env)
        timeout = QTimer(proc)
        timeout.setSingleShot(True)
        timeout.timeout.connect(proc.kill)
        finished = False

        def finish(*_):
            nonlocal finished
            if finished or proc.state() != QProcess.ProcessState.NotRunning:
                return
            finished = True
            expired = not timeout.isActive()
            timeout.stop()
            problem = None
            try:
                if expired:
                    raise ValueError("试运行超过 12 秒，已停止加载。请检查耗时操作。")
                if proc.exitStatus() != QProcess.ExitStatus.NormalExit or proc.exitCode() != 0:
                    raise ValueError("插件在试运行时意外退出，请检查初始化和绘图。")
                result = _read_record(base / "checked.json")
                if result.get("ok") is not True:
                    kind = StudioChoicePending if result.get("pending") else ValueError
                    raise kind(str(result.get("message") or "首次加载未完成")[:3500])
                self._passed = identity
            except Exception as exc:
                problem = exc
            finally:
                temporary.cleanup()
                proc.deleteLater()
            done(problem)

        proc.finished.connect(finish)
        proc.errorOccurred.connect(finish)
        timeout.start(12000)
        proc.start(sys.executable, ["--drifox-trial-check"])
        return proc

    def load(
        self, parent: QWidget, entry: str = "", *, reuse_previous: bool = False, live: bool = False, on_paint_error=None
    ) -> QWidget:
        self.close()
        revision = self._snapshot(entry, reuse_previous)
        if getattr(sys, "frozen", False) and not self._checking_copy:
            if self._passed != (revision.root.name, entry, _fingerprint(revision.files)):
                raise ValueError("预览文件已改变，请重载最新版本。")
        path = revision.root / "ui/__init__.py"
        if _tree(revision.root) != revision.files:
            raise ValueError("试用快照被改动，请重新加载工作区")
        source = path.read_text(encoding="utf-8")
        compile(source, str(path), "exec")
        if not guard_plugin_module(
            source, path, component="UITrial", entry_names=("register_ui",), plugin_dir=revision.root
        ):
            raise ValueError("ui/__init__.py 未通过宿主检查，请检查 register_ui 和模块写入")
        name = "ui_plugin_trial_" + uuid4().hex
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None:
            raise ImportError(str(path))
        self._module = name
        try:
            code = compile_ui_entry(spec, source, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            bind_ui_webview_imports(module, path.parent)
            module.__drifox_webview_imports__.trial = True
            exec(code, module.__dict__)
            if "ui.slots" not in catalog.expand(revision.capabilities):
                raise ValueError("试用页面需要声明 ui.slots")
            registry = _Entries(self.plugin)
            module.register_ui(registry)
            if not revision.entry and len(registry.pages) == 1:
                revision.entry = next(iter(registry.pages))
            if revision.entry not in registry.pages:
                raise ValueError(f"请指定可试用的卡片、窗口或页面入口，可选 {list(registry.pages)}")
            revision.title, revision.placement = registry.details[revision.entry]
            factory = registry.pages[revision.entry]
            # 老版入口在 __init__ 里直接调用回调。先识别未完成的选项，避免运行到一半抛 AttributeError。
            if (
                revision.choice
                and isinstance(factory, type)
                and not callable(getattr(factory, "apply_studio_choice", None))
            ):
                raise StudioChoicePending(
                    "ui/studio-choice.json 已就位。请在 ui/page.py 的 PluginPage 类中实现 "
                    "apply_studio_choice(self, value)，让选项改变当前界面。不需要试选时移除该选项文件。"
                )
            widget = factory(parent=parent)
            if not isinstance(widget, QWidget):
                raise TypeError("试用页面必须是 QWidget")
            choice = revision.choice
            if choice:
                if not callable(getattr(widget, "apply_studio_choice", None)):
                    raise ValueError("ui/studio-choice.json 需要页面实现 apply_studio_choice(value)")
                previous = self._chosen.get(choice.question)
                if previous and previous in choice.options and previous != choice.selected:
                    widget.apply_studio_choice(previous)
                    choice.selected = previous
            provider = getattr(widget, "set_context_provider", None)
            if callable(provider):
                provider(lambda: {"colors": {}, "preview": True})
            if callable(getattr(widget, "show_card", None)):
                widget.show_card()
            self._pending = revision
            if not (hasattr(widget, "_ready") and hasattr(widget, "view")):
                _check_paint(widget, name, on_paint_error)
                self.mark_ready(live=live)
            return widget
        except Exception, SystemExit:
            self.close()
            raise

    def choose(self, widget: QWidget, value: str) -> None:
        """只在活跃实例切换效果。用户确认安装前不改工作区和快照。"""
        choice = self.ready.choice if self.ready else None
        if not choice or self.installed or value not in choice.options:
            raise ValueError("当前版本没有此选项")
        if value != choice.selected:
            widget.apply_studio_choice(value)
            choice.selected = value
        self._chosen[choice.question] = value

    def mark_ready(self, *, live: bool = False) -> None:
        """Web 页面握手后才能安装。实时编辑只保留当前快照，交付或收藏时再计版。"""
        if self._pending is not None:
            self.ready, self._pending = self._pending, None
        if self.ready and self._scratch is not None:
            self.installed = False
            if not live:
                self.revisions.append(self.ready.root)
                self._scratch = None

    def close(self) -> None:
        self._pending = None
        self.ready = None
        name, self._module = self._module, ""
        try:
            self._unload(name)
        finally:
            # 仅清理本实例生成且从未提交或收藏的临时版本。
            old, self._scratch = self._scratch, None
            if old is not None:
                with suppress(OSError):
                    if old.parent == self.folder / "versions" and old.resolve() == old:
                        shutil.rmtree(old)

    @staticmethod
    def _unload(name: str) -> None:
        if not name:
            return
        module = sys.modules.get(name)
        cleanup = getattr(module, "unload_ui", None)
        if callable(cleanup):
            with suppress(Exception):
                cleanup()
        for key in list(sys.modules):
            if key == name or key.startswith(name + "."):
                sys.modules.pop(key, None)

    def _prepare_install(self, check_access):
        """审核只绑定当前试用快照。确认动作由插件扩展的原生按钮独占，不写入草稿。"""
        revision = self.ready
        if not revision or self.installed or not self.has_update():
            raise ValueError("请先试用待安装的版本")

        def details():
            return (
                self.plugin,
                self.folder,
                self.work,
                self.base,
                None if self.baseline is None else self.baseline.copy(),
                revision.root,
                revision.entry,
                revision.title,
                revision.placement,
                tuple(revision.capabilities),
                revision.choice.selected if revision.choice else None,
                _fingerprint(revision.files),
            )

        reviewed = details()
        used = False

        def confirm(session):
            nonlocal used
            if used:
                raise ValueError("请重新确认安装")
            used = True
            check_access()
            if session is not self or self.installed or self.ready is not revision or details() != reviewed:
                raise ValueError("试用版本已改变，请重新确认安装")
            self._install()

        return confirm

    def _install(self) -> None:
        """只安装用户正在试用的快照。安装时重新检查两边有无外部改动。"""
        from .dependencies import ui_control

        from .dependencies import builtin_reloaders
        from drifox_zero.kernel import get_reloader_registry

        revision = self.ready
        if safe_mode.is_safe_mode() or revision is None:
            raise ValueError("请在正常模式下先成功试用插件")
        name = self.plugin
        _check_name(name)
        if self.folder.resolve() != self.folder or revision.root.resolve() != revision.root:
            raise ValueError("试制目录已改变")
        if _tree(revision.root) != revision.files or _tree(self.work / name) != revision.files:
            raise ValueError("源码已改变，重新加载并试用后才能安装")
        target = self._target(name)
        pm = plugin_catalog
        info = pm.get_plugin(name)
        update = self.baseline is not None
        originals = {}
        if update:
            originals = self._installed_files(info, target)
        elif info or target.exists() or target.is_symlink() or ui_sources.bundled_exists(name):
            raise ValueError("已有同名插件，请另取名称")
        if pm.is_safe_mode() or not pm.is_initialized():
            raise RuntimeError("插件管理器尚未就绪")
        target.parent.mkdir(parents=True, exist_ok=True)
        backup = self.folder / ("backup-" + uuid4().hex)
        pending = self.folder / ("install-" + uuid4().hex)
        install_files = dict(revision.files)
        if choice := revision.choice:
            settings = json.loads(install_files[_CHOICE])
            if settings["selected"] != choice.selected:
                settings["selected"] = choice.selected
                install_files[_CHOICE] = (json.dumps(settings, ensure_ascii=False, indent=2) + "\n").encode()
        config = Path("config.json")
        if config in originals:
            install_files[config] = originals[config]
        _materialize(install_files, pending)
        reload_plugin = ui_control.reload_plugin_targeted
        builtin_reloaders.register_builtin_reloaders(get_reloader_registry())
        resume = ui_control.watcher_pause()
        moved = False
        try:
            if update:
                target.rename(backup)
            pending.rename(target)
            moved = True
            result = reload_plugin(name, action="updated" if update else "installed")
            if not result.get("ui") or not UIPluginRegistry.get_instance().is_loaded(name):
                raise RuntimeError("正式 UI 注册失败，已撤销此次安装")
        except Exception, SystemExit:
            if moved:
                target.rename(pending)
            if backup.exists():
                backup.rename(target)
            if moved:
                reload_plugin(name, action="updated" if update else "uninstalled")
            raise
        finally:
            resume()
        self.mark_ready()
        self.baseline = _fingerprint(install_files)
        self.installed = True


def run_trial_check() -> int:
    """只用于安装包内部子进程。使用独立数据根，绝不进入单实例、聊天和正式安装流程。"""
    from PyQt5.QtWidgets import QApplication

    base = Path.cwd().resolve()
    if not base.name.startswith("drifox-probe-") or base_paths.get_app_data_dir().resolve() != base:
        return 2
    app = QApplication([])
    parent = QWidget()
    result = {"ok": True}
    try:
        args = _read_record(base / "entry.json")
        name = args["plugin"]
        _check_name(name)
        trial = UITrial()
        trial._checking_copy = True
        (base / "candidate" / name).rename(trial.work / name)
        widget = trial.load(parent, entry=args["entry"])
        if trial.ready is not None:
            widget.resize(330, 490)
            widget.grab()
            app.processEvents()
        trial.close()
    except (Exception, SystemExit) as exc:
        frames = []
        for frame in traceback.extract_tb(exc.__traceback__):
            path = Path(frame.filename)
            if path.is_relative_to(base) and "ui" in path.parts:
                rel = "/".join(path.parts[path.parts.index("ui") :])
                frames.append(f"{rel} · 第 {frame.lineno} 行 · {frame.name}")
        detail = "".join(traceback.format_exception_only(exc)).strip()
        result = {
            "ok": False,
            "pending": isinstance(exc, StudioChoicePending),
            "message": "\n".join([*reversed(frames), detail])[:3500],
        }
    _studio_write(base, "checked.json", result)
    return 0
