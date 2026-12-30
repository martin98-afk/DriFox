"""DriFox 文件工具的注册、预览与热更新。算法共用 Fox 的独立工具包。"""
import importlib.util
import re
import threading
from pathlib import Path

from drifox_zero.sdk import ToolResult, check_restricted_write
from fox_runtime.coding import files


_V2_CACHE = {}
_V2_LOCK = threading.RLock()


class _LazyEngine:
    """冷启动只固定本代源码。延迟初始化时不能读到下一次保存的实现。"""

    def __init__(self, name, target):
        self.name = name
        self.target = target
        self.path = Path(__file__).resolve().with_name(f"_{name}.py")
        if self.path.is_symlink() or not self.path.is_file():
            raise ImportError(f"无法加载文件工具模块：{name}")
        raw = self.path.read_bytes()
        compiler = getattr(globals().get("__loader__"), "source_to_code", None)
        self.code = (
            compiler(raw, str(self.path))
            if compiler is not None
            else compile(raw, str(self.path), "exec", dont_inherit=True)
        )

    def load(self):
        with _V2_LOCK:
            if self.name not in _V2_CACHE:
                spec = importlib.util.spec_from_file_location(f"_system_core_{self.name}", self.path)
                if spec is None or spec.loader is None:
                    raise ImportError(f"无法加载文件工具模块：{self.name}")
                module = importlib.util.module_from_spec(spec)
                exec(self.code, vars(module))
                _V2_CACHE[self.name] = module
                globals()[self.target] = module
                del self.code
            return _V2_CACHE[self.name]

    def __getattr__(self, name):
        return getattr(self.load(), name)


_edit_engine = _LazyEngine("file_edit_v2", "_edit_engine")
_read_engine = _LazyEngine("file_read_v2", "_read_engine")


def __drifox_health__():
    # 热更必须先验证两个候选，语法或初始化失败时保留仍在工作的入口。
    for engine in (_edit_engine, _read_engine):
        if isinstance(engine, _LazyEngine):
            engine.load()
    return True


# ========== 共享路径工具（同目录 _path_utils.py，下划线前缀 → loader 跳过） ==========
_path_utils_module = None


def _to_rel_path_loader():
    """加载共享路径工具（进程级缓存一次；失败回退原样返回）"""
    global _path_utils_module
    if _path_utils_module is not None:
        return _path_utils_module
    import importlib.util

    plugin_path = Path(__file__).resolve().parent / "_path_utils.py"
    spec = importlib.util.spec_from_file_location("_plugin_path_utils", plugin_path)
    if spec is None or spec.loader is None or not plugin_path.exists():
        def _fallback(path: str) -> str:
            return path
        _path_utils_module = _fallback
        return _path_utils_module
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        _path_utils_module = mod.to_rel_path
    except Exception:
        def _fallback(path: str) -> str:
            return path
        _path_utils_module = _fallback
    return _path_utils_module


# ========== 共享 description 参数约定（同目录 _tool_desc.py，下划线前缀 → loader 跳过） ==========
_tool_desc_module = None


def _tool_desc_loader():
    """加载共享的 description 参数约定（进程级缓存一次；失败返回 None，调用方走原预览）"""
    global _tool_desc_module
    if _tool_desc_module is not None:
        return _tool_desc_module
    import importlib.util

    plugin_path = Path(__file__).resolve().parent / "_tool_desc.py"
    spec = importlib.util.spec_from_file_location("_plugin_tool_desc", plugin_path)
    if spec is None or spec.loader is None or not plugin_path.exists():
        _tool_desc_module = False
        return _tool_desc_module
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        _tool_desc_module = mod
    except Exception:
        _tool_desc_module = False
    return _tool_desc_module


def _desc_param(example: str) -> dict:
    """生成 description 参数的 schema 片段（模块缺失时返回空 dict，schema 退化为原样）
    编辑类工具一律 required=True：参数可选时模型会成批省略（实测 deepseek 系
    编辑调用近乎全空），折叠头退回原始文件路径，用户看不出这一步在做什么。
    """
    mod = _tool_desc_loader()
    if not mod:
        return {}
    return mod.description_param(example, required=True)


def _desc_required(base: list) -> list:
    """required 数组按 description 参数是否真的注入来决定是否追加
    （共享模块缺失时 schema 里没有该参数，required 里就不能点名它）"""
    return [*base, "description"] if _tool_desc_loader() else list(base)


def _desc_preview(preview_fn, tail_fn=None):
    """包装 preview 闭包：优先展示大模型填写的 description（模块缺失时原样返回）

    tail_fn 非空时拼成 "description (tail)"——编辑类工具用它把文件路径留在折叠头上。
    """
    mod = _tool_desc_loader()
    if not mod:
        return preview_fn
    return mod.prefer_description(preview_fn, tail_fn)


def _file_path_tail(tool_args: dict) -> str:
    """编辑类工具的 tail：相对路径（与 _make_file_preview 取路径的键一致）"""
    tool_args = tool_args or {}
    raw = tool_args.get("path") or tool_args.get("file_path") or ""
    if not raw:
        return ""
    return _to_rel_path_loader()(raw)



# 每次装载独立绑定本代 SDK 和热更新助手，不修改 Fox 全局或其他会话的实现。
_spec = importlib.util.find_spec(files.__name__)
_ops = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ops)
_ops.ToolResult = ToolResult
_ops.check_restricted_write = check_restricted_write
_ops._edit_engine, _ops._read_engine = _edit_engine, _read_engine
_ops._V2_CACHE = _V2_CACHE
_resolve = _ops._resolve
_ops._resolve = lambda *args: _resolve(*args)
_snapshot_bytes = _ops._snapshot_bytes
_ops._snapshot_bytes = lambda path: _snapshot_bytes(path)
_grep_ref = _ops._grep_ref
_ops._grep_ref = lambda *args: _grep_ref(*args)
_unified_diff_fast = _ops._unified_diff_fast



GROUP_READ = _ops.GROUP_READ
GROUP_WRITE = _ops.GROUP_WRITE
IMAGE_EXTENSIONS = _ops.IMAGE_EXTENSIONS
_requested_symbols = _ops._requested_symbols
_CORRECTIONS = _ops._CORRECTIONS
_EDIT_COMPAT = _ops._EDIT_COMPAT
_EDIT_SCHEMA = _ops._EDIT_SCHEMA
_GLOB_SCHEMA = _ops._GLOB_SCHEMA
_GREP_SCHEMA = _ops._GREP_SCHEMA
_LEGACY_EDIT = _ops._LEGACY_EDIT
_LIST_SCHEMA = _ops._LIST_SCHEMA
_LinePreview = _ops._LinePreview
_MULTI_EDIT_SCHEMA = _ops._MULTI_EDIT_SCHEMA
_READ_SCHEMA = _ops._READ_SCHEMA
_SCAN_REPO_SCHEMA = _ops._SCAN_REPO_SCHEMA
_WRITE_SCHEMA = _ops._WRITE_SCHEMA


def _edit_impl(tool_ctx, **kwargs):
    return _ops._edit_impl(tool_ctx, **kwargs)


def _glob_impl(tool_ctx, **kwargs):
    return _ops._glob_impl(tool_ctx, **kwargs)


def _grep_impl(tool_ctx, **kwargs):
    return _ops._grep_impl(tool_ctx, **kwargs)


def _list_impl(tool_ctx, **kwargs):
    return _ops._list_impl(tool_ctx, **kwargs)


def _multi_edit_impl(tool_ctx, **kwargs):
    return _ops._multi_edit_impl(tool_ctx, **kwargs)


def _read_impl(tool_ctx, **kwargs):
    return _ops._read_impl(tool_ctx, **kwargs)


def _scan_repo_impl(tool_ctx, **kwargs):
    return _ops._scan_repo_impl(tool_ctx, **kwargs)


def _write_impl(tool_ctx, **kwargs):
    return _ops._write_impl(tool_ctx, **kwargs)





def __getattr__(name):
    if name.startswith("__"):
        raise AttributeError(name)
    return getattr(_ops,name)


def _read_result_view(ctx):
    """仅接管成功的图片读取，文本、伪图和缺失文件保持默认单行。"""
    if not ctx["success"] or not ctx["result"].startswith("[图片: "):
        return None
    args = ctx["arguments"]
    key = "path" if args.get("path") else "file_path"
    if Path(args.get(key) or "").suffix.lower() not in IMAGE_EXTENSIONS:
        return None
    info = ctx["image_info"](key)
    if not info:
        return None
    label = "{width} × {height} · {kb:.1f} KB · {format}".format(kb=info["bytes"] / 1024, **info)
    return {
        "version": 1,
        "items": [
            {"kind": "image", "arg": key, "width": 176, "height": 120, "action": "preview_image"},
            {"kind": "text", "text": label, "muted": True},
        ],
    }


_FAILURE_WORD_RE = re.compile(r"失败|failed|error", re.IGNORECASE)


def _render_edit_diff_body(result, tool_name, tool_args, success):
    """编辑类工具（edit/multi_edit）完成框渲染闭包：inline diff 预览

    从主程序 render_helpers 的 diff 分支迁出，渲染逻辑随工具插件定义。
    主程序 diff 分支只渲染 diff、丢弃 result 文本 → 失败/部分失败场景
    （multi_edit 部分失败 success=True + content 含失败详情）错误信息会被
    吞掉只剩 diff。这里把失败详情作为提示块输出在 diff 上方。
    """
    import os


    from drifox_zero.sdk import (
        global_font_family,
        get_font_family_css,
        html_escape,
        render_diff_preview,
        scale_font_size,
        summarize_diff,
    )

    diff = getattr(result, "diff", None) or ""
    if not diff:
        return None  # 无 diff → 回退默认
    diff_summary = summarize_diff(diff)
    diff_body = render_diff_preview(diff)
    diff_files = diff_summary["files"]
    file_label = diff_files[0] if diff_files else "文件变更"
    file_label = os.path.basename(file_label) if file_label else "文件变更"
    if len(diff_files) > 1:
        file_label = f"{file_label} 等 {len(diff_files)} 个文件"
    added = diff_summary["added"]
    deleted = diff_summary["deleted"]
    _gf = global_font_family()

    # 失败/部分失败信息：diff 存在时主程序只渲染 diff，result 文本（错误详情）
    # 会被丢弃 → 这里检测 success=False 或 content 含失败关键词，输出提示块。
    # 失败时错误信息在 error 字段（content 可能为 None），一并兜底。
    content = getattr(result, "content", None) or getattr(result, "error", None) or ""
    note_html = ""
    if content and (success is False or _FAILURE_WORD_RE.search(content)):
        note_html = (
            f'<div class="tool-diff-inline__note" '
            f'style="margin:0 0 8px;padding:8px 10px;background:rgba(248,81,73,0.10);'
            f'border:1px solid rgba(248,81,73,0.35);border-radius:6px;'
            f'color:#f85149;font-family:\'{_gf}\',Consolas,monospace;'
            f'font-size:{scale_font_size(12)}px;line-height:1.5;white-space:pre-wrap;'
            f'word-break:break-all;">{html_escape(content)}</div>'
        )

    return f"""
    <div class="tool-diff-inline">
        <div class="tool-diff-inline__header" style="{get_font_family_css()}">
            <span class="tool-diff-inline__file" title="{html_escape(file_label)}">{html_escape(file_label)}</span>
            <span class="tool-diff-inline__summary">
                <span class="tool-diff-inline__add" style="color: #56d364;">+{added}</span>
                <span class="tool-diff-inline__del" style="color: #ff7b72;">-{deleted}</span>
            </span>
        </div>
        {note_html}
        <div class="tool-diff-inline__body" style="font-family: '{_gf}', Consolas, 'Courier New', monospace; font-size: {scale_font_size(12)}px;">
            {diff_body}
        </div>
    </div>"""


def _make_file_preview(tool_name: str):
    """生成文件工具的自然语言预览闭包（绑定工具名，渲染逻辑随插件定义）

    从主程序 render_helpers._format_natural_preview 的文件工具分支迁出。
    """

    def _preview(tool_args: dict) -> str:
        to_rel_path = _to_rel_path_loader()

        tool_args = tool_args or {}
        if not tool_args:
            return ""
        desc = ""
        if tool_name == "read":
            raw = tool_args.get("path") or tool_args.get("file_path") or ""
            path = to_rel_path(raw.rstrip("/").rstrip("\\")) if raw else ""
            label = f'读取 "{path}"' if path else "读取文件"
            mode = tool_args.get("mode") or ("symbols" if tool_args.get("symbols") else "range")
            if mode == "outline":
                desc = label + " (符号大纲)"
            elif mode == "symbols":
                count = len(_requested_symbols(tool_args.get("symbols")))
                desc = label + (f" ({count} 个符号)" if count else " (按符号)")
            else:
                desc = label
                startline = tool_args.get("startline")
                endline = tool_args.get("endline")
                if startline is not None and endline is not None:
                    desc += f" (第 {startline}-{endline} 行)"
                elif startline is not None and startline > 1:
                    desc += f" (从第 {startline} 行)"
                elif endline is not None:
                    desc += f" (前 {endline} 行)"
        elif tool_name == "grep":
            pattern = tool_args.get("pattern", "")
            path = to_rel_path(tool_args.get("path", ""))
            include = tool_args.get("include", "")
            desc = f'搜索 "{pattern}"'
            parts = []
            if path:
                parts.append(path)
            if include:
                parts.append(include)
            if parts:
                desc += " (" + ", ".join(parts) + ")"
        elif tool_name == "glob":
            pattern = tool_args.get("pattern", "")
            path = to_rel_path(tool_args.get("path", ""))
            desc = f'匹配 "{pattern}"' if pattern else "文件匹配"
            if path:
                desc += f" ({path})"
        elif tool_name == "list":
            path = to_rel_path(tool_args.get("path", "."))
            desc = f"{path}"
        elif tool_name == "scan_repo":
            path = to_rel_path(tool_args.get("path", "."))
            desc = f"扫描仓库 {path}" if path != "." else "扫描仓库"
            max_depth = tool_args.get("max_depth")
            if max_depth is not None:
                desc += f" (深度 {max_depth})"
        elif tool_name in ("write", "edit", "multi_edit"):
            raw = tool_args.get("path") or tool_args.get("file_path") or ""
            path = to_rel_path(raw) if raw else ""
            fname = path or "文件"
            if tool_name == "write":
                desc = f'写入 "{fname}"'
            elif tool_name == "edit":
                desc = f'编辑 "{fname}"'
            else:
                edits = tool_args.get("edits", [])
                count = len(edits) if isinstance(edits, list) else 0
                desc = f'批量编辑 "{fname}"' + (f" ({count}处)" if count else "")
        return desc

    return _preview


def _make_file_summarize(tool_name: str):
    """生成文件工具的压缩摘要闭包（从 history_compactor 迁出）"""

    def _summarize(name, tool_args, tool_content):
        import re as _re

        args = tool_args or {}
        content = tool_content or ""
        content_len = len(content)
        if name == "read":
            path = args.get("path", "?")
            startline = args.get("startline", 1)
            return f"[{name}] read {path} from line {startline} ({content_len:,} chars)"
        if name in ("write", "edit", "multi_edit"):
            path = args.get("path", "?")
            written_lines = args.get("content", "").count("\n") + 1 if args.get("content") else "?"
            # 有自然语言描述时以描述为主，路径作为事实留档（压缩后仍需知道改的是哪个文件）
            _desc_mod = _tool_desc_loader()
            desc = _desc_mod.get_description(args) if _desc_mod else ""
            label = f"{desc} ({path})" if desc else path
            return f"[{name}] wrote to {label} ({written_lines} lines)"
        if name == "grep":
            pattern = args.get("pattern", "?")
            path = args.get("path", ".")
            match_count = _re.search(r'"total_count"\s*:\s*(\d+)', content)
            count = match_count.group(1) if match_count else "?"
            return f"[{name}] content search for '{pattern}' in {path} -> {count} matches"
        # glob/list/scan_repo：预览 + 长度
        preview_fn = _make_file_preview(name)
        label = preview_fn(args) if preview_fn else ""
        return f"[{name}] {label} ({content_len:,} chars)"

    return _summarize


def register(registry):
    registry.register(
        "read", _READ_SCHEMA, impl=_read_impl,
        danger="safe", icon="read", cn_name="读取",
        group=GROUP_READ, description="读取文件内容或查看本地图片",
        aliases=["Read", "ReadFile", "ReadFiles", "cat", "view_image"],
        render_mode="inline",
        preview=_make_file_preview("read"),
        summarize=_make_file_summarize("read"),
        # provides_image：读取图片时返回 image_data（协议 B），供 chat_worker 视觉模型注入
        result_view=_read_result_view,
        metadata={"legacy_services": ("window_state",), "permission_arg": "filePath", "provides_image": True, "ptc_parallel": True, "discovery_intent": "file_read"},
    )
    registry.register(
        "write", _WRITE_SCHEMA, impl=_write_impl,
        danger="dangerous", icon="编辑", cn_name="写入",
        group=GROUP_WRITE, description="覆盖/创建文件",
        aliases=["Write", "WriteFile", "CreateFile", "create_file"],
        preview=_desc_preview(_make_file_preview("write"), _file_path_tail),
        summarize=_make_file_summarize("write"),
        render=_render_edit_diff_body,  # 全部 diff 渲染走插件闭包（主程序无兜底）
        keep_in_content=True,  # diff 卡常驻正文，不迁入工具折叠区
        metadata={"legacy_services": ("window_state",), "permission_arg": "filePath", "discovery_intent": "file_create", "line_preview": _LinePreview.create, "versioned_write": True},
    )
    registry.register(
        "edit", _EDIT_SCHEMA, impl=_edit_impl,
        danger="dangerous", icon="编辑", cn_name="编辑",
        group=GROUP_WRITE, description="精确文本替换",
        aliases=["Edit", "TextEdit", "ReplaceInFile", "replace"],
        render=_render_edit_diff_body,
        keep_in_content=True,
        preview=_desc_preview(_make_file_preview("edit"), _file_path_tail),
        summarize=_make_file_summarize("edit"),
        # reconstruct_diff：历史消息 diff 缺失时，渲染层按 operations 参数重建伪 diff
        # （仅 edit 的 operations/anchor/lines 结构支持重建）
        metadata={"legacy_services": ("window_state",), "permission_arg": "filePath", "reconstruct_diff": True, "discovery_intent": "file_patch", "required_alternatives": _EDIT_COMPAT, "legacy_parameters": _LEGACY_EDIT, "line_preview": _LinePreview.create, "versioned_write": True},
    )
    registry.register(
        "multi_edit", _MULTI_EDIT_SCHEMA, impl=_multi_edit_impl,
        danger="dangerous", icon="编辑", cn_name="批量编辑",
        group=GROUP_WRITE, description="同一文件多处批量编辑",
        aliases=["MultiEdit", "MultiEditTool"],
        render=_render_edit_diff_body,
        keep_in_content=True,
        preview=_desc_preview(_make_file_preview("multi_edit"), _file_path_tail),
        summarize=_make_file_summarize("multi_edit"),
        metadata={"legacy_services": ("window_state",), "permission_arg": "filePath", "discovery_intent": "file_batch", "required_alternatives": {"edits": (("resume", "corrections"),)}, "legacy_parameters": {"corrections": _CORRECTIONS}, "line_preview": _LinePreview.create, "versioned_write": True},
    )
    registry.register(
        "grep", _GREP_SCHEMA, impl=_grep_impl,
        danger="safe", icon="Search", cn_name="搜索",
        group=GROUP_READ, description="查找项目代码，正则搜索文件内容",
        aliases=["Grep", "Search", "SearchFiles", "Find"],
        render_mode="inline",
        preview=_make_file_preview("grep"),
        summarize=_make_file_summarize("grep"),
        metadata={"legacy_services": ("window_state",), "ptc_parallel": True, "discovery_intent": "source_text"},
    )
    registry.register(
        "list", _LIST_SCHEMA, impl=_list_impl,
        danger="safe", icon="folder", cn_name="列出文件",
        group=GROUP_READ, description="列出目录内容",
        aliases=["List", "LS", "Ls", "ListDir", "list_directory"],
        render_mode="inline",
        preview=_make_file_preview("list"),
        summarize=_make_file_summarize("list"),
        metadata={"legacy_services": ("window_state",), "ptc_parallel": True, "discovery_intent": "directory"},
    )
    registry.register(
        "glob", _GLOB_SCHEMA, impl=_glob_impl,
        danger="safe", icon="Search", cn_name="匹配",
        group=GROUP_READ, description="通配符查找文件",
        aliases=["Glob", "ListFiles", "list_files"],
        render_mode="inline",
        preview=_make_file_preview("glob"),
        summarize=_make_file_summarize("glob"),
        metadata={"legacy_services": ("window_state",), "ptc_parallel": True, "discovery_intent": "file_pattern"},
    )
    registry.register(
        "scan_repo", _SCAN_REPO_SCHEMA, impl=_scan_repo_impl,
        danger="safe", icon="Search", cn_name="扫描仓库",
        group=GROUP_READ, description="扫描仓库生成摘要",
        aliases=["ScanRepo", "scan_repo"],
        render_mode="inline",
        preview=_make_file_preview("scan_repo"),
        summarize=_make_file_summarize("scan_repo"),
        metadata={"legacy_services": ("window_state",), "discovery_intent": "repository"},
    )
