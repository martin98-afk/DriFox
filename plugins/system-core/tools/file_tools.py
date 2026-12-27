# -*- coding: utf-8 -*-
"""
系统工具插件 — 文件操作工具（自包含实现）

工具逻辑完全自包含：不依赖主程序 BuiltinTools/FileTools，纯标准库实现。
运行环境仅从 tool_ctx 获取（workdir 工作目录）。impl 返回 ToolResult 协议对象
（仅类型依赖，用于携带 diff/image_data 等扩展字段）。

核心行为对齐主程序原实现：
- read：行区间读取 + 图片 base64 + mtime 外部修改检测
- write：自动建目录
- edit：oldString 唯一性校验 + unified diff 产出
- grep/glob/list/scan_repo：排除目录集合与主程序一致
"""
import base64
import difflib
import hashlib
import fnmatch
import importlib.util
import io
import json
import threading
import stat
import os
import re
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import operator
from itertools import islice, takewhile
from pathlib import Path
from typing import Dict, Optional

from drifox_zero.sdk import ToolResult, check_restricted_write

def _edit_fields(item):
    """只折叠含义唯一的别名，冲突值和混用两种定位方式一律拒绝。"""
    item = dict(item)
    for key, aliases in (
        ("oldString", ("old_string", "oldstring", "oldText")),
        ("newString", ("new_string", "newstring", "newText")),
        ("replaceAll", ("replace_all",)),
    ):
        for alias in aliases:
            if alias in item:
                value = item.pop(alias)
                if key in item and (type(item[key]) is not type(value) or item[key] != value):
                    raise ValueError(f"{key} 与 {alias} 冲突")
                item[key] = value
    if "line" in item and item.get("action", "replace") in ("replace", "delete"):
        # 一些模型把替换的起始行也写成 line。两个字段同时出现时，仍按冲突处理。
        if "start_line" not in item:
            item["start_line"] = item.pop("line")
    if "oldString" in item:
        if item.get("action") == "replace":
            item.pop("action")
        if any(k in item for k in ("action", "start_line", "end_line", "line", "text", "anchor")):
            raise ValueError("短串与行参数不可混用")
    elif "start_line" in item and "newString" in item and item.get("action", "replace") == "replace":
        if "text" in item and item["text"] != item["newString"]:
            raise ValueError("text 与 newString 冲突")
        item["text"] = item.pop("newString")
    return item


def _normalize_edits(raw):
    """兼容宿主 JSON 文本，但禁止丢弃坏项后部分提交。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, list):
        raise ValueError("edits/corrections 必须为数组")
    items = [json.loads(item) if isinstance(item, str) else item for item in raw]
    if not all(isinstance(item, dict) for item in items):
        raise ValueError("每项必须是对象")
    return [_edit_fields(item) for item in items]


_V2_CACHE = {}


def _load_v2(name):
    """加载同目录 V2 私有模块（不写 sys.modules，避免 AST 守卫拒载）。"""
    if name in _V2_CACHE:
        return _V2_CACHE[name]
    path = Path(__file__).resolve().parent / f"_{name}.py"
    spec = importlib.util.spec_from_file_location(f"_system_core_{name}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载文件工具模块：{name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _V2_CACHE[name] = module
    return module


_edit_engine = _load_v2("file_edit_v2")
_read_engine = _load_v2("file_read_v2")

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


GROUP_READ = "文件读取"
GROUP_WRITE = "文件写入"

# ========== 常量（与主程序对齐） ==========

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})

# 图片 magic number 校验表：扩展名 → [(偏移, 魔数), ...]
_IMAGE_MAGICS = {
    ".png": ((0, b"\x89PNG\r\n\x1a\n"),),
    ".jpg": ((0, b"\xff\xd8\xff"),),
    ".jpeg": ((0, b"\xff\xd8\xff"),),
    ".gif": ((0, b"GIF87a"), (0, b"GIF89a")),
    ".bmp": ((0, b"BM"),),
    ".webp": ((0, b"RIFF"), (8, b"WEBP")),
}


def _looks_like_image(data: bytes, ext: str) -> bool:
    """按 magic number 校验文件内容与图片扩展名是否相符。

    背景：伪装图（如 HTML 错误页存成 .png）若按扩展名标注 mime 发给视觉 API，
    服务端解析失败报「图片输入格式/解析错误」（智谱 1210）。内容不符时按文本处理。
    """
    magics = _IMAGE_MAGICS.get(ext)
    if not magics:
        return False
    # WebP 是 RIFF 容器，两个标记必须同时存在。GIF 的两种版本号则是互斥选项。
    matches = (data.startswith(m, off) for off, m in magics)
    return all(matches) if ext == ".webp" else any(matches)
_MAX_GREP_CONTENT_LENGTH = 15000

# 无命中上限的 grep 是否走线程池并行扫描。实测并行 72.55ms vs 串行 59.28ms
# （4 线程 + GIL 下 pool.map 开销高于预期），默认关闭；置 True 可回退到并行分支。
_GREP_PARALLEL = False

_GREP_EXCLUDE_DIRS = frozenset(
    {
        ".drifox*", ".worktrees", ".mypy_cache", ".git", "node_modules", "__pycache__",
        "venv", ".venv", "dist", "build", ".idea", ".vscode", "logs",
    }
)

_SCAN_EXCLUDE_DIRS = frozenset(
    {
        ".drifox", ".worktrees", ".mypy_cache*", ".git*", "node_modules*", "__pycache__",
        "venv*", ".venv*", "dist*", "build*", ".idea*", ".vscode*",
        ".pytest_cache*", ".tox*", "site-packages*", ".eggs*",
        ".ipynb_checkpoints*", "htmlcov*", ".ruff_cache*",
        ".next*", ".nuxt*", ".svelte-kit*", ".cache*", ".parcel-cache*",
        ".turbo*", ".nyc_output*", "coverage*", ".vercel*",
        "target*", "cmake-build-debug*", "cmake-build-release*",
        ".gradle*", "out*",
    }
)

_BINARY_EXTENSIONS = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".pdf", ".zip",
     ".tar", ".gz", ".7z", ".exe", ".dll", ".so", ".dylib", ".pyc", ".pyo",
     ".woff", ".woff2", ".ttf", ".otf", ".eot", ".bin", ".dat", ".db", ".sqlite"}
)

_TEXT_EXTENSIONS = frozenset(
    {".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".scss", ".json",
     ".md", ".txt", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".sh",
     ".bat", ".cmd", ".ps1", ".c", ".h", ".cpp", ".hpp", ".java", ".kt", ".go",
     ".rs", ".rb", ".php", ".swift", ".m", ".sql", ".xml", ".svg", ".vue", ".svelte"}
)

_BINARY_NULL_LIMIT = 8192

# 模块级 mtime 缓存（外部修改检测；无 window_state 时降级使用）
_file_mtimes: Dict[str, float] = {}

# 🐛 内存治理：mtime 记录表必须设上限。
# 每次文件读写都会 `_record_mtime(路径)`，长会话中 LLM 可能操作成百上千个
# 文件（尤其遍历目录、批量重构时），旧实现无任何淘汰 → 字典单调增长，
# 是长时间运行内存缓慢爬升的隐蔽来源之一。
# Python 3.7+ dict 保持插入顺序，超限时弹出最早插入项即为 FIFO 淘汰。
_FILE_MTIMES_MAX = 2000
_MTIME_LOCK = threading.Lock()


def _mtimes_state(tool_ctx=None) -> Dict[str, float]:
    """获取 mtime 状态字典：有 window_state → 窗口隔离；无 → 模块级降级。

    注意：window_state.get 返回内部引用——共享同一 dict 引用原地修改，
    勿新建替换（否则隔离失效）。首次取到 None 时创建并 set 一次，
    后续读写共用同一 dict。
    """
    try:
        ws = (tool_ctx or {}).get("services", {}).get("window_state")
        if ws is not None:
            d = ws["get"]("file_mtimes")
            if d is None:
                d = {}
                ws["set"]("file_mtimes", d)
            return d
    except Exception:
        pass
    return _file_mtimes


def _record_mtime(tool_ctx, full_path: Path) -> None:
    """记录文件 mtime（窗口隔离感知）

    写入后施加 FIFO 上限（_FILE_MTIMES_MAX）：超出时淘汰最早记录的路径，
    避免长会话中大量文件操作导致缓存无界增长。

    注意：对 _mtimes_state() 返回的字典**原地修改**，绝不重新赋值替换
    （window_state 场景下外部持有同一引用，替换会导致窗口隔离失效）。
    """
    try:
        mtime = full_path.stat().st_mtime
        with _MTIME_LOCK:
            d = _mtimes_state(tool_ctx)
            d[str(full_path)] = mtime
            overflow = len(d) - _FILE_MTIMES_MAX
            if overflow > 0:
                for _ in range(overflow):
                    d.pop(next(iter(d)), None)
    except OSError:
        pass


# ========== 内部 helper（自包含） ==========

def _resolve(workdir: Optional[Path], path: str) -> Path:
    """解析路径：绝对路径直接用；环境变量展开（Win %VAR% / POSIX $VAR）；~ 展开；相对路径基于 workdir"""
    if not path:
        return Path(workdir or Path.cwd())
    p = Path(os.path.expandvars(path)).expanduser()
    if p.is_absolute():
        return p
    base = workdir or Path.cwd()
    return base / p


def _display_path(workdir: Optional[Path], full_path: Path, original: str) -> str:
    """显示路径：workdir 内用相对路径，外部回退原始路径"""
    if workdir is not None:
        try:
            return str(full_path.relative_to(workdir))
        except ValueError:
            pass
    return original


def _check_modified(tool_ctx, workdir: Optional[Path], full_path: Path, original: str) -> Optional[ToolResult]:
    """外部修改检测：read 后文件被外部改动则拒绝编辑"""
    key = str(full_path)
    recorded = _mtimes_state(tool_ctx).get(key)
    if recorded is not None:
        try:
            current = full_path.stat().st_mtime
        except OSError:
            return None
        if abs(current - recorded) > 1e-6:
            return ToolResult(
                False,
                error=(
                    f"[错误] 文件自上次读取后已被外部修改：{_display_path(workdir, full_path, original)}。"
                    f"当前编辑基于过期内容，可能覆盖最新变更。"
                    f"请先用 read 工具重新读取该文件，拿到最新内容后再重试编辑。"
                ),
            )
    return None


def _is_binary(file_path: Path) -> bool:
    """二进制文件检测：扩展名 + NUL 字节启发式"""
    ext = file_path.suffix.lower()
    if ext in _BINARY_EXTENSIONS:
        return True
    if ext in _TEXT_EXTENSIONS:
        return False
    try:
        with open(file_path, "rb") as f:
            head = f.read(_BINARY_NULL_LIMIT)
        return b"\x00" in head
    except OSError:
        return True


@lru_cache(maxsize=8)
def _exclude_matchers(patterns: frozenset) -> tuple[frozenset, tuple]:
    """拆分排除模式：无通配项归入 normcase 归一集合，其余保留通配元组。"""
    exact, globs = set(), []
    for pat in patterns:
        if any(ch in pat for ch in "*?["):
            globs.append(pat)
        else:
            exact.add(os.path.normcase(pat))
    return frozenset(exact), tuple(globs)


def _excluded_dir(name: str, patterns: frozenset) -> bool:
    """目录排除判断：精确集合先短路，剩余模式再走 fnmatch。"""
    exact, globs = _exclude_matchers(patterns)
    if os.path.normcase(name) in exact:
        return True
    return any(fnmatch.fnmatch(name, pat) for pat in globs)


def _compile_grep_pattern(pattern: str) -> re.Pattern:
    """编译 grep 正则：支持 (?i) 等内联标志"""
    if pattern.startswith("(?i)"):
        return re.compile(pattern[4:], re.IGNORECASE)
    return re.compile(pattern)


def _snapshot_bytes(path: Path) -> bytes | None:
    """快照、预览与短指纹共用同一版字节，超出上限的文件按行读取。"""
    size = path.stat().st_size
    if size > _edit_engine.MAX_BYTES:
        return None
    with path.open("rb") as stream:
        raw = stream.read(size + 1)
    if len(raw) > size:
        return None
    return raw


def _fingerprint(raw: bytes | None) -> str:
    return hashlib.blake2s(raw, digest_size=2).hexdigest() if raw is not None else ""


# ========== read ==========


_READ_SCHEMA = {
    "type": "function",
    "function": {
        "name": "read",
        "description": (
            "读取文件或本地图片（PNG/JPG 等）。#File 行仅含路径、指纹和编辑用 ref，取值只看下一行起的正文。"
            "Python 已知名称直接用 mode=symbols 一次读多个函数或方法（A.b），未知再查 outline。筛选行用 grep。"
            "range 默认 500 行，has_more=true 表示未读完，需全量时用 next_startline 续读。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
                "mode": {"type": "string", "enum": ["range", "outline", "symbols"], "description": "正文（默认）/仅函数和类索引/按名读取"},
                "symbols": {"type": "array", "items": {"type": "string"}, "description": "Python 符号名列表"},
                "startline": {"type": "integer", "description": "起始行（从 1 起）", "default": 1},
                "endline": {"type": "integer", "description": "末行（含）"},
                "show_line_numbers": {"type": "boolean", "description": "显示行号", "default": False},
            },
            "required": ["path"],
        },
    },
}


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


def _read_impl(tool_ctx, **kwargs):
    workdir = Path(tool_ctx["workdir"]) if tool_ctx.get("workdir") else None
    path = kwargs.get("path", "")
    show_line_numbers = kwargs.get("show_line_numbers", False)
    try:
        full_path = _resolve(workdir, path)
        if not full_path.exists():
            # 模型可能在用户给的相对路径前猜测目录。只提示核对，不自动试读其他文件。
            hint = ""
            if not tool_ctx.get("structured_result") and not Path(path).is_absolute() and Path(path).parent != Path("."):
                hint = "（请核对用户给出的原路径，勿自行添加目录。路径不详时可用 glob 查文件名）"
            return ToolResult(False, error=f"File not found: {path}{hint}")
        if full_path.is_dir():
            if tool_ctx.get("structured_result"):
                return ToolResult(False, error="目录请用 list 读取")
            return _list_impl(tool_ctx, path=str(full_path))
        display = _display_path(workdir, full_path, path)

        # 图片：base64 返回（视觉模型注入）；magic 校验不符的伪图回退按文本读
        ext = full_path.suffix.lower()
        if ext in IMAGE_EXTENSIONS:
            if tool_ctx.get("structured_result"):
                return ToolResult(False, error="程序化读取仅支持文本文件")
            img_bytes = full_path.read_bytes()
            if _looks_like_image(img_bytes, ext):
                mime_map = {
                    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
                }
                mime = mime_map.get(ext, "image/png")
                img_b64 = base64.b64encode(img_bytes).decode("utf-8")
                size_kb = len(img_bytes) / 1024
                preview = f"[图片: {display} ({size_kb:.1f} KB, {ext.upper()})]"
                _record_mtime(tool_ctx, full_path)
                return ToolResult(True, content=preview, image_data={"mime": mime, "data": img_b64})
            # 内容与扩展名不符（伪装图，如 HTML 存成 .png）：按文本读取，避免污染视觉注入链路

        engine, owner = _edit_engine.state(tool_ctx)
        mode = kwargs.get("mode", "range")
        if mode in ("outline", "symbols"):
            raw = full_path.read_bytes()
            try:
                text = _edit_engine.decode(raw)
            except (UnicodeDecodeError, ValueError) as exc:
                return ToolResult(False, error=f"结构读取需要合法 UTF-8：{exc}")
            spans = _read_engine.symbols(text, full_path.suffix)
            if mode == "outline":
                body = _read_engine.outline(text, full_path.suffix, spans=spans)
                if not spans and text.strip() and not tool_ctx.get("structured_result"):
                    body += "。文件仍有正文，查变量用 grep 或 read(mode=range)。"
                visible = [(a, b) for a, b, _ in spans]
            else:
                names = kwargs.get("symbols") or []
                index = {name: (a, b) for a, b, name in spans}
                if not names:
                    return ToolResult(False, error="symbols 模式需要非空 symbols 数组；先用 mode=outline 获取符号名")
                missing = [name for name in names if name not in index]
                if missing:
                    if tool_ctx.get("explicit_symbol_limit"):
                        return ToolResult(False, error="指定的 Python 定义未找到，按需用 grep 或 outline 定位。")
                    available = ", ".join(index) if len(index) <= 20 else ", ".join(list(index)[:20]) + ", …"
                    suffix = f"；可用符号：{available}" if available else "；文件中没有可定位的函数或类"
                    return ToolResult(
                        False, error=f"symbols 未找到：{', '.join(missing)}。先用 mode=outline 校正名称{suffix}"
                    )
                try:
                    body = _read_engine.read_symbols(text, full_path.suffix, names, spans=spans)
                except ValueError as exc:
                    return ToolResult(False, error=str(exc))
                # 自动定位只交付小段正文。超限不签发可编辑引用，也不将部分内容当成完整定义。
                if (cap := tool_ctx.get("explicit_symbol_limit")) and len(body.encode("utf-8")) > cap:
                    return ToolResult(False, error="指定定义过长，请按需用 read 读取行区间或用 grep 定位。")
                visible = [index[name] for name in names]
            ref = engine.issue(owner, full_path, raw, visible)
            tag = f" [ref={ref}]" if ref else ""
            return ToolResult(True, content=f"#File: {display}{tag}\n{body}",
                              data={"ref": ref, "path": str(full_path), "text": body})
        startline = max(1, int(kwargs.get("startline") or 1))
        endline = kwargs.get("endline")
        read_end = startline + 499 if endline is None else int(endline)
        if read_end < startline:
            return ToolResult(False, error="endline 必须大于或等于 startline")
        _record_mtime(tool_ctx, full_path)
        raw = _snapshot_bytes(full_path)
        editable = False
        if raw is None:
            stream = full_path.open("r", encoding="utf-8-sig", errors="replace")
        else:
            try:
                # 引用需要整份文本合法。预览只解码目标页，避免 StringIO 复制整份宽字符文本。
                _edit_engine.decode(raw)
                editable = True
            except ValueError:
                pass
            stream = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", errors="replace")
        with stream as f:
            content_slice = list(islice(f, startline - 1, read_end))
            has_more = bool(f.read(1))
        if not content_slice:
            data = {"text": "", "line_count": 0, "next_startline": None} if tool_ctx.get("structured_result") else None
            return ToolResult(True, content=f"#File: {display} (EOF, startline={startline}) has_more=false", data=data)
        end_idx = startline + len(content_slice) - 1
        total_lines = f"{end_idx}+" if has_more else str(end_idx)
        page = f"has_more=true next_startline={end_idx + 1}" if has_more else "has_more=false"
        ref = engine.issue(owner, full_path, raw, [(startline, end_idx)]) if editable else None
        tag = f" [ref={ref}]" if ref else ""
        # 嵌套 read 只交付 data。保留完整快照与可编辑 ref，跳过仅用于展示的全文哈希。
        fingerprint = _fingerprint(raw) if ref and not tool_ctx.get("structured_result") else ""
        fingerprint_tag = f"#{fingerprint}" if fingerprint else ""
        header = f"#File: {display}{fingerprint_tag}{tag} (Lines {startline}-{end_idx} of {total_lines}) {page}"
        if show_line_numbers:
            body = "\n".join(
                f"{lineno}:{line.rstrip(chr(10))}" for lineno, line in enumerate(content_slice, startline)
            )
        elif tool_ctx.get("structured_result"):
            # 分页文本只去掉末行自身的换行符，保留页尾所有空行。
            body = "".join(content_slice).removesuffix("\n")
        else:
            body = "".join(content_slice).rstrip(chr(10))
        data = {"ref": ref, "path": str(full_path), "text": body, "next_startline": end_idx + 1 if has_more else None}
        if tool_ctx.get("structured_result"):
            data["line_count"] = len(content_slice)
        return ToolResult(True, content=f"{header}\n{body}", data=data)
    except Exception as e:
        return ToolResult(False, error=f"Read error: {str(e)}")


# ========== write ==========

_WRITE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "write",
        "description": "创建或覆盖完整文件，自动建目录。已有文件先 read，小改用 edit，禁占位符。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件相对路径"},
                "content": {"type": "string", "description": "完整的文件内容"},
                **_desc_param("新增 token 估算缓存模块"),
            },
            "required": _desc_required(["path", "content"]),
        },
    },
}


def _write_impl(tool_ctx, **kwargs):
    workdir = Path(tool_ctx["workdir"]) if tool_ctx.get("workdir") else None
    path = kwargs.get("path", "")
    content = kwargs.get("content")
    try:
        full_path = check_restricted_write(workdir, _resolve(workdir, path))
        # 校验、写入前比对及 diff 均使用锁内读取的同一版原文。
        if not isinstance(content, str) or "\0" in content:
            return ToolResult(False, error="content 必须是不含 NUL 的字符串")
        with _edit_engine.lock(full_path):
            check = _check_modified(tool_ctx, workdir, full_path, path)
            if check:
                return check
            raw_before = full_path.read_bytes() if full_path.exists() else None
            old_content = _edit_engine.decode(raw_before) if raw_before else ""
            _edit_engine._validate(full_path, old_content, content)
            payload = _edit_engine._decode_write(content, raw_before, original=old_content)
            if raw_before == payload:
                # 重连、跨轮重发或并发同内容写入。沿用锁内实际读到的全文，保留文件身份与修改时间。
                tool_ctx["write_verified"] = True
            else:
                _edit_engine._write(full_path, raw_before, payload)
                _edit_engine.verify_payload(tool_ctx, full_path, payload)
            # write 提供了完整正文，后续行编辑可直接沿用这个版本。
            ref = None
            if len(payload) <= _edit_engine.MAX_BYTES and tool_ctx.get("write_verified", True) is True:
                store, owner = _edit_engine.state(tool_ctx)
                ref = store.issue(owner, full_path, payload, [], full=True)
        _record_mtime(tool_ctx, full_path)
        diff_str = "\n".join(_unified_diff_fast(old_content.splitlines(), content.splitlines(), path, path))
        display = _display_path(workdir, full_path, path)
        message = (f"{display} 内容已经一致，未重复写入" if raw_before == payload
                   else f"已写入 {display} ({len(content)} 字符)")
        if ref:
            message += f" [ref={ref}] 可直接 edit"
        return _write_result(tool_ctx, message, diff_str, ref=ref)
    except Exception as e:
        return ToolResult(False, error=f"Write error: {str(e)}")


# ========== edit ==========


_LINE_BREAK = re.compile(r"\r\n?|\n")


def _legacy_parts(search, old, new, many=False):
    """无快照的兼容入口也按逻辑换行判重，不增加已读权限或返回原文。"""
    current = search.current
    old = old.replace("\r\n", "\n").replace("\r", "\n")
    new = new.replace("\r\n", "\n").replace("\r", "\n")
    found = False
    line_end = None
    fallback = None
    for start, stop in search.matches(old, [(0, len(current))], many):
        if found and not many:
            raise ValueError("oldString 不唯一，请补充上下文")
        found = True
        replacement = new
        if "\n" in new:
            if fallback is None and (line_end is None or line_end.start() < start):
                line_end = _LINE_BREAK.search(current, start)
                if line_end is None:
                    first = _LINE_BREAK.search(current)
                    fallback = first[0] if first else "\n"
            replacement = _edit_engine._local_endings(new, current[start:stop], fallback or line_end[0])
        yield start, stop, replacement
    if not found:
        raise ValueError("oldString 未找到，请 grep 查独特片段")


def _format_range_unified(start: int, stop: int) -> str:
    """与 ``difflib._format_range_unified`` 等价（不依赖私有 API）"""
    beginning = start + 1
    length = stop - start
    if length == 1:
        return str(beginning)
    if not length:
        beginning -= 1
    return f"{beginning},{length}"


def _unified_diff_fast(a, b, fromfile: str, tofile: str, lineterm: str = "", n: int = 3):
    """先剥离公共前后缀再匹配的 unified diff（比 ``difflib.unified_diff`` 快 50+ 倍）。

    ``SequenceMatcher`` 对 12 万行 × 12 万行做全表比较是 O(n²)（实测单次
    184.6ms，占 legacy edit 端到端 84%），而真实编辑通常只动几行。剥离公共
    前后缀后只对中间段匹配，成本降到 O(改动行数²)（同场景 3.1ms）。

    输出格式严格复刻 ``difflib.unified_diff``：``n`` 行上下文、hunk 头
    ``@@ -x,y +u,v @@``、行前缀与 ``lineterm``；hunk 头行号按剥离偏移补回。

    ⚠️ 已知差异（语义等价，非逐字节）：剥离前后缀会改变 ``SequenceMatcher``
    的最长匹配块选择——全段匹配可能选中一段含尾部公共行的 equal 块，剥离后
    只能选中更短的中段块，对齐点不同。因此**重复行跨剥离边界时，输出行序
    可能与 stdlib 不同**（hunk 头与行集合一致，把 diff 应用到原文的结果相同）。
    4 符号字母表随机 20000 组实测 14 组（0.07%）行序不同；真实代码里空行、
    ``}``、``return`` 等重复行常见。唯一行场景仍逐字节一致（tests 守）。
    换剥离侧（仅前缀/仅后缀）实测同样失配（4/20000、13/20000），无法两全。
    """
    limit = min(len(a), len(b))
    # C 级短路扫描：Python while 逐行比较 12 万行实测 ~12ms（占优化后 diff 的 80%），
    # takewhile+map(operator.eq) 全程在 C 层跑，同一场景 ~1ms。
    prefix = len(list(takewhile(bool, map(operator.eq, a, b))))
    suffix = len(list(takewhile(
        bool,
        map(
            operator.eq,
            islice(reversed(a), 0, limit - prefix),
            islice(reversed(b), 0, limit - prefix),
        ),
    )))

    # 中间段两端各留 n 行上下文，hunk 的上下文行才与全段匹配一致
    start = max(0, prefix - n)
    a_mid = a[start:len(a) - max(0, suffix - n)]
    b_mid = b[start:len(b) - max(0, suffix - n)]

    lines = []
    started = False
    for group in difflib.SequenceMatcher(None, a_mid, b_mid).get_grouped_opcodes(n):
        if not started:
            started = True
            lines.append(f"--- {fromfile}{lineterm}")
            lines.append(f"+++ {tofile}{lineterm}")
        first, last = group[0], group[-1]
        file1_range = _format_range_unified(first[1] + start, last[2] + start)
        file2_range = _format_range_unified(first[3] + start, last[4] + start)
        lines.append(f"@@ -{file1_range} +{file2_range} @@{lineterm}")
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for line in a_mid[i1:i2]:
                    lines.append(" " + line)
                continue
            if tag in ("replace", "delete"):
                for line in a_mid[i1:i2]:
                    lines.append("-" + line)
            if tag in ("replace", "insert"):
                for line in b_mid[j1:j2]:
                    lines.append("+" + line)
    return lines

_SHORT_FIELDS = {
    "oldString": {"type": "string", "description": "可见范围内唯一的原文"},
    "newString": {"type": "string", "description": "替换文本，空串删除"},
    "replaceAll": {"type": "boolean", "description": "仅替换 ref 可见范围内全部匹配"},
    "identifier": {"type": "boolean", "description": "仅匹配 Python 标识符，排除注释和字符串"},
}


def _write_result(ctx, content, diff, **data):
    """写入已提交，回读结果只证明落盘字节，不能代替行为测试。"""
    if "write_verified" in ctx:
        verified = data["write_verified"] = ctx["write_verified"]
        if verified is True:
            content += "（回读字节一致，无需重复 read）"
        elif verified is False:
            content += "（回读不一致，可能有外部修改，请先核对现状，勿重复写入）"
        else:
            content += "（无法回读验证，请核对现状）"
    return ToolResult(True, content=content, diff=diff, data=data or None)


def _reference_edit(ctx, path, ref, kwargs):
    short = {k: kwargs[k] for k in _SHORT_FIELDS if k in kwargs}
    resume = kwargs.get("resume", "")
    items = _normalize_edits(kwargs.get("edits"))
    corrections = _normalize_edits(kwargs.get("corrections"))
    if sum(map(bool, (short, items, resume))) != 1 or bool(corrections) != bool(resume):
        return ToolResult(False, error='未提交。传 oldString 和 newString，或 edits=[{"start_line":行号,"text":"整行"}]。续改只传 resume 和 corrections。')
    suggested = []
    ok, _, note, token, details = _edit_engine.execute(
        ctx, path, [(ref, item) for item in ([short] if short else items)],
        resume=resume, correction_ref=ref, corrections=corrections, suggested=suggested, diff_fn=_unified_diff_fast,
    )
    if not ok:
        failed = [number for number, _ in details if number]
        if len(details) > 3:
            note = "\n".join(message for _, message in details[:3]) + f"\n另有 {len(details) - 3} 项失败"
        hint = f"未提交。resume={token}，corrections 只传修改项（id=原序号）"
        if suggested and len(suggested) == len(failed):
            params = json.dumps({"resume": token, "corrections": suggested}, ensure_ascii=False, separators=(",", ":"))
            step = "补读并核对" if any("oldString" not in item for item in suggested) else "核对"
            hint = f"未提交。{step}后用原工具，保留 path 和 description，加 {params}。已缓存替换文本，勿重发"
        elif len(failed) == 1 and not resume:
            number = failed[0]
            failed_item = (items or [short])[number - 1]
            if set(failed_item) == {"oldString", "newString"} and "未找到 oldString" in note:
                hint = (
                    f'未提交。保留 path 和 description，加 "resume":"{token}",'
                    f'"corrections":[{{"id":{number},"oldString":"正确原文"}}]。只改原片段，勿扩大到注释等上下文。若扩大须同时传完整 newString'
                )
        return ToolResult(False, content=hint, error=f"{note}\n{hint}",
                          data={"transaction": token, "failed_edits": failed, "suggested_corrections": suggested})
    diff, new_ref, count = (entry[1] for entry in details)
    _record_mtime(ctx, path)
    tag = f" [ref={new_ref}]" if new_ref else "（超出快照上限）"
    content = f"已修改 {count} 处{tag}" + (f"（{note}）" if note else "")
    return _write_result(ctx, content, diff, ref=new_ref, path=str(path), count=count)


_EDIT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "edit",
        "description": (
            "改现有文件。传唯一原文 oldString 和 newString，或按已读行号传 edits。省略 ref 合并已读范围，连续改无需重读。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
                "ref": {"type": "string", "description": "可选，工具头 ref 限定范围"},
                **_SHORT_FIELDS,
                "edits": {"type": "array", "items": {"type": "object"},
                          "description": "整行 start_line+text，可加 end_line 或原文 anchor。action 默认 replace，删除 delete，insert_before/insert_after 用 line+text"},
                "resume": {"type": "string", "description": "失败事务号"},
                "corrections": {"type": "array", "items": {"type": "object"},
                                "description": "单次替换补读后仅传 id，纠错加 oldString；其他项传 id 和完整修正"},
                **_desc_param("修掉空列表导致的崩溃"),
            },
            "required": _desc_required(["path"]),
        },
    },
}


def _edit_impl(tool_ctx, **kwargs):
    workdir = Path(tool_ctx["workdir"]) if tool_ctx.get("workdir") else None
    path = kwargs.get("path", "")
    try:
        kwargs = _edit_fields(kwargs)
        old_string = kwargs.get("oldString", "")
        new_string = kwargs.get("newString", "")
        replace_all = kwargs.get("replaceAll", False)
        full_path = check_restricted_write(workdir, _resolve(workdir, path))
        if not full_path.exists():
            return ToolResult(False, error=f"File not found: {path}")
        ref = kwargs.get("ref") or kwargs.get("correction_ref") or None
        store, owner = _edit_engine.state(tool_ctx)
        if ref or store.latest(owner, full_path) or any(k in kwargs for k in ("ref", "resume", "corrections", "identifier")):
            return _reference_edit(tool_ctx, full_path, ref, kwargs)
        if not old_string or "edits" in kwargs or "newString" not in kwargs:
            return ToolResult(False, error="请先 read 或 grep 获取 ref")
        check = _check_modified(tool_ctx, workdir, full_path, path)
        if check:
            return check
        # 原始字节留作原子写的 expected：提交前再比对一次，兜住「读取后到落盘前」
        # 的外部改动（旧 write_text 直接覆写，无此窗口保护）。
        raw_bytes = full_path.read_bytes()
        old_content = _edit_engine.decode(raw_bytes)
        if type(replace_all) is not bool or not isinstance(new_string, str) or "\0" in new_string:
            return ToolResult(False, error="replaceAll 必须为布尔值，newString 必须是不含 NUL 的字符串")
        if not isinstance(old_string, str):
            return ToolResult(False, error="oldString 必须为字符串")
        if replace_all and not any(c in old_string or c in new_string for c in "\r\n"):
            count = old_content.count(old_string)
            if not count:
                return ToolResult(False, error="oldString 未找到，请 grep 查独特片段")
            new_content = old_content.replace(old_string, new_string)
        else:
            search = _edit_engine.TextSearch(old_content)
            parts = [(a, b, text, 1) for a, b, text in _legacy_parts(search, old_string, new_string, replace_all)]
            count = len(parts)
            new_content = _edit_engine._render(old_content, parts)
        if new_content == old_content:
            return ToolResult(False, error="无有效修改")
        _edit_engine._validate(full_path, old_content, new_content)
        encoding = "utf-8-sig" if raw_bytes.startswith(b"\xef\xbb\xbf") else "utf-8"
        payload = new_content.encode(encoding)
        with _edit_engine.lock(full_path):
            _edit_engine._write(full_path, expected=raw_bytes, data=payload)
            _edit_engine.verify_payload(tool_ctx, full_path, payload)
        _record_mtime(tool_ctx, full_path)
        diff_lines = _unified_diff_fast(
            old_content.splitlines(), new_content.splitlines(),
            fromfile=path, tofile=path, lineterm="",
        )
        diff_str = "\n".join(diff_lines) if diff_lines else ""
        display = _display_path(workdir, full_path, path)
        content = f"已编辑 {display}（{count} 处匹配，替换 {1 if not replace_all else count} 处）"
        return _write_result(tool_ctx, content, diff_str)
    except Exception as e:
        return ToolResult(False, error=f"Edit error: {str(e)}")


# ========== multi_edit ==========

_MULTI_EDIT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "multi_edit",
        "description": (
            "同文件多处修改传 edits。按原文定位，不可重叠，全部成功才写入。省略 ref 合并已读范围。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
                "ref": {"type": "string", "description": "可选，工具头 ref 限定范围"},
                "resume": {"type": "string", "description": "失败事务号"},
                "corrections": {"type": "array", "items": {"type": "object"},
                                "description": "单次替换补读后仅传 id，纠错加 oldString；其他项传 id 和完整修正"},
                "edits": {
                    "type": "array",
                    "description": "短串 oldString+newString 或单行 start_line+text，多行加 end_line",
                    "items": {
                        "type": "object",
                        "properties": {
                            **_SHORT_FIELDS,
                            "action": {"type": "string", "enum": ["replace", "insert_before", "insert_after", "delete"]},
                            "start_line": {"type": "integer", "description": "替换/删除起始行"},
                            "end_line": {"type": "integer", "description": "替换/删除末行"},
                            "line": {"type": "integer", "description": "插入位置行号"},
                            "text": {"type": "string", "description": "新内容"},
                            "anchor": {"type": "string", "description": "可选：目标行原文片段，行号漂移时据此重定位"},
                        },
                    },
                },
                **_desc_param("把 token 估算抽成独立函数并加缓存"),
            },
            "required": _desc_required(["path"]),
        },
    },
}


def _multi_edit_impl(tool_ctx, **kwargs):
    """同文件多处编辑（全有或全无 + 原文定位 + 重叠拒绝 + 原子写 + 落盘自校验）。

    语义（2026-11-08 重构，修复「部分失败静默写入」与「流式替换锚点漂移」）：
    - 全有或全无：任何一条失败（未找到 / 不唯一 / oldString 为空）→ 整体不写盘
    - 基于原文定位：所有 oldString 在原文上查找并要求唯一；两两区间重叠 → 整体
      拒绝并报出冲突序号。按原文区间一次拼接，消除流式替换的锚点漂移
    - 原子写：临时文件 + os.replace，其他进程不会读到中间态
    - 落盘前检测语法、只读属性及原始字节是否变化，失败时不覆盖

    匹配忽略换行表示差异，写入保留替换区域的局部行尾。

    读取使用 errors="strict"：非 UTF-8 字节直接报错，不再静默替换为 U+FFFD
    （旧实现会把坏字节写回文件，属数据损坏）。
    """
    workdir = Path(tool_ctx["workdir"]) if tool_ctx.get("workdir") else None
    path = kwargs.get("path", "")
    try:
        kwargs = _edit_fields(kwargs)
        full_path = check_restricted_write(workdir, _resolve(workdir, path))
        if not full_path.exists():
            return ToolResult(False, error=f"File not found: {path}")
        ref = kwargs.get("ref") or kwargs.get("correction_ref") or None
        store, owner = _edit_engine.state(tool_ctx)
        if ref or store.latest(owner, full_path) or any(k in kwargs for k in ("ref", "resume", "corrections", "identifier")):
            return _reference_edit(tool_ctx, full_path, ref, kwargs)
        edits = _normalize_edits(kwargs.get("edits"))
        if any(k in kwargs for k in _SHORT_FIELDS):
            return ToolResult(False, error="批量编辑只传 edits 数组")
        if not edits or any(not isinstance(e, dict) or "start_line" in e or "line" in e for e in edits):
            return ToolResult(False, error="请先 read 或 grep 获取 ref")
        check = _check_modified(tool_ctx, workdir, full_path, path)
        if check:
            return check
        raw_bytes = full_path.read_bytes()
        # UTF-8 BOM 兼容：按 utf-8 读时首字符是 U+FEFF，会混进 diff 与
        # oldString 匹配。读时剥离，写回时按原样补回。
        file_has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        old_content = _edit_engine.decode(raw_bytes)

        # ── 第一步：全部 edit 在原文上定位（全有或全无：任何失败整体拒绝）──
        errors = []
        prepared = []  # (start, end, new_s, 序号)
        search = _edit_engine.TextSearch(old_content)
        for i, edit in enumerate(edits or []):
            # 键名兼容：camelCase（schema 声明）/ 全小写 / snake_case
            # （上游某些参数规范化路径会把嵌套 dict 键折叠为全小写，历史 bug 免疫）
            old_s = edit.get("oldString") or edit.get("oldstring") or edit.get("old_string") or ""
            new_s = edit.get("newString", edit.get("newstring", edit.get("new_string")))
            if not isinstance(new_s, str) or "\0" in new_s:
                errors.append(f"Edit #{i + 1}: 必须提供不含 NUL 的 newString，删除请显式传空串")
                continue
            if edit.get("identifier", False) is not False or edit.get("replaceAll", False) is not False:
                errors.append(f"Edit #{i + 1}: identifier 和 replaceAll 需要先 read 或 grep 获取 ref")
                continue
            if not isinstance(old_s, str) or not old_s:
                # 空串 in 任意内容恒真，会把 replace("", x, 1) 伪装成成功——必须显式失败
                errors.append(f"Edit #{i + 1}: oldString 为空（键名或内容缺失）")
                continue
            try:
                [(start, stop, replacement)] = _legacy_parts(search, old_s, new_s)
                prepared.append((start, stop, replacement, i + 1))
            except ValueError as exc:
                errors.append(f"Edit #{i + 1}: {exc}")

        if errors:
            return ToolResult(
                False,
                error="批量编辑未执行（全有或全无：任一条失败即整体不写）：\n"
                + "\n".join(errors),
            )

        # 跨拼接点可能再次形成 oldString，不能用全文计数来验证局部替换。
        # 按原文坐标校验区间后一次拼接，复用带版本检查的原子写。
        try:
            current = _edit_engine._render(old_content, _edit_engine._ordered(prepared))
            if current == old_content:
                return ToolResult(False, error="无有效修改")
            span_note = _edit_engine._validate(full_path, old_content, current)
        except ValueError as exc:
            return ToolResult(False, error=f"自校验失败（整体未写盘）：{exc}")
        payload = current.encode("utf-8-sig" if file_has_bom else "utf-8")
        with _edit_engine.lock(full_path):
            _edit_engine._write(full_path, expected=raw_bytes, data=payload)
            _edit_engine.verify_payload(tool_ctx, full_path, payload)
        _record_mtime(tool_ctx, full_path)
        diff_str = "\n".join(_unified_diff_fast(old_content.splitlines(), current.splitlines(), path, path))
        display = _display_path(workdir, full_path, path)
        content = f"已批量编辑 {display}（{len(edits)} 处全部成功）"
        if span_note:
            content += f"\n⚠️ {span_note}"
        return _write_result(tool_ctx, content, diff_str)
    except UnicodeDecodeError as e:
        return ToolResult(
            False,
            error=f"MultiEdit error: 文件不是合法 UTF-8（{e}）。"
            "旧实现会静默把坏字节替换为 U+FFFD 再写回（数据损坏），现已改为报错。",
        )
    except Exception as e:
        return ToolResult(False, error=f"MultiEdit error: {e}")

# ========== grep ==========

_GREP_SCHEMA = {
    "type": "function",
    "function": {
        "name": "grep",
        "description": "查变量、定义或日志，直接用 grep 搜正文。查标识符只传 pattern=原名，默认全项目递归。已知文件加 path。返回命中行号和内容，截断会标注。ref 可编辑命中行，长行仅限可见窗口。",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "正则表达式"},
                "path": {"type": "string", "description": "文件或目录，默认整个项目", "default": "."},
                "include": {"type": "string", "description": "文件过滤模式 (如 '*.py')"},
                "recursive": {"type": "boolean", "description": "默认递归。false 只查当前层普通文件，跳过链接"},
                "context": {"type": "integer", "minimum": 0, "maximum": 50, "description": "每处匹配前后各取几行，默认 0"},
                "files_only": {"type": "boolean", "description": "仅需路径时启用，无正文和 ref"},
                "max_files": {"type": "integer", "minimum": 1, "description": "默认省略以免漏查。设为 N 仅扫描前 N 个候选文件"},
                "max_matches": {"type": "integer", "minimum": 1, "description": "最多返回的命中行数，files_only 时按文件计"},
            },
            "required": ["pattern"],
        },
    },
}


_GREP_CHUNK = 64 * 1024


def _grep_literal(pattern: re.Pattern) -> str | None:
    """仅加速普通文本及转义标点；内联标志、字符类、零宽匹配等走原正则。"""
    if re.search(r"[\ud800-\udfff]", pattern.pattern):
        return None
    if pattern.flags != re.UNICODE or not re.fullmatch(r"(?:[^\\.^$*+?{}\[\]|()\r\n]|\\[^\w\r\n])+", pattern.pattern):
        return None
    return re.sub(r"\\([^\w])", r"\1", pattern.pattern)


def _contains_literal(stream, needle: str | bytes) -> bool:
    """只查路径时无需补齐超长行。保留可能跨块的匹配前缀。"""
    carry = needle[:0]
    size = max(_GREP_CHUNK, len(needle))
    while block := stream.read(size):
        block = carry + block
        if needle in block:
            return True
        carry = block[1 - len(needle) :] if len(needle) > 1 else needle[:0]
    return False


def _literal_rows(stream, needle: str):
    """整行分块，稀疏命中不拆分整块。"""
    offset = 0
    while block := stream.read(_GREP_CHUNK):
        if not block.endswith("\n"):
            block += stream.readline()
        hit = block.find(needle)
        if hit >= 0:
            # 密集命中批量拆行。稀疏时跳过未命中区间，用换行数恢复原始行号。
            if block.find(needle, hit + len(needle), hit + 256) >= 0:
                for number, line in enumerate(block.removesuffix("\n").split("\n"), offset + 1):
                    if needle in line:
                        yield number, line
            else:
                start = 0
                while hit >= 0:
                    left = block.rfind("\n", start, hit) + 1
                    end = block.find("\n", hit)
                    offset += block.count("\n", start, hit) + 1
                    yield offset, block[max(start, left) : end if end >= 0 else None]
                    if end < 0:
                        return
                    start = end + 1
                    hit = block.find(needle, start)
                offset += block.count("\n", start)
                continue
        offset += block.count("\n")


def _grep_window(line, pattern):
    if len(line) <= 200:
        return line, 0, len(line)
    hit = pattern.search(line)
    start = min(max(0, hit.start() - 72), len(line) - 200) if hit else 0
    end = start + 200
    return ("…" if start else "") + line[start:end] + ("…" if end < len(line) else ""), start, end


def _grep_ref(ctx, fp, block, pattern, raw):
    """只签发已展示的命中，不包含上下文；重新校对磁盘与预览，防止并发改写。"""
    try:
        rows = _edit_engine.lines(_edit_engine.decode(raw))
    except (OSError, ValueError):
        return None
    visible, windows = [], []
    offset = index = 0
    for entry in block.split("\n")[1:]:
        label, _, preview = entry.partition(":")
        if not label.isdecimal():
            continue
        number = int(label)
        if not 1 <= number <= len(rows):
            return None
        line = rows[number - 1].rstrip("\r\n")
        shown, left, right = _grep_window(line, pattern)
        if preview != shown or not pattern.search(line):
            return None
        if len(line) <= 200:
            if visible and visible[-1][1] + 1 == number:
                visible[-1] = (visible[-1][0], number)
            else:
                visible.append((number, number))
        else:
            while index < number - 1:
                offset += len(rows[index])
                index += 1
            windows.append((offset + left, offset + right))
    if visible or windows:
        store, owner = _edit_engine.state(ctx)
        return store.issue(owner, fp, raw, visible, windows=windows)
    return None


def _grep_file(file_path: Path, display: str, pattern: re.Pattern, context: int, files_only: bool, limit: int | None, needle=None):
    """逐行扫描，返回命中数、文本和是否截断。文本为 None 表示跳过或无法读取。"""
    if _is_binary(file_path):
        return 0, None, False
    before = deque(maxlen=context)
    lines = [f"匹配文件: {display}"]
    size = len(lines[0])
    hits = 0
    trailing_end = 0
    omitted = False
    try:
        with file_path.open("rb") as source:
            # 对稀疏字面量先在字节流中排除未命中文件。命中仍按原来的 BOM、换行和行号
            # 规则解码；替换字符可能由非法 UTF-8 产生，不能按字节排除。
            if needle and "\ufffd" not in needle and source.seekable():
                if not _contains_literal(source, needle.encode("utf-8")):
                    return 0, "", False
                # 除开头可能被移除的 BOM 外，UTF-8 的精确字节命中也足以确认路径。
                if files_only and "\ufeff" not in needle:
                    return (0, "", True) if limit == 0 else (1, display, False)
                source.seek(0)
            if context:
                needle = None
            stream = io.TextIOWrapper(source, encoding="utf-8-sig", errors="replace")
            if files_only and needle:
                if not _contains_literal(stream, needle):
                    return 0, "", False
                return (0, "", True) if limit == 0 else (1, display, False)
            rows = _literal_rows(stream, needle) if needle else enumerate(stream, 1)
            for number, raw in rows:
                line = raw.rstrip("\n")
                match = needle is not None or pattern.search(line) is not None
                if match and files_only:
                    return (0, "", True) if limit == 0 else (1, display, False)
                if match and limit is not None and hits >= limit:
                    omitted = True
                    match = False
                if match:
                    hits += 1
                    trailing_end = number + context
                    lines.extend(before)
                    size += sum(len(entry) + 1 for entry in before)
                    before.clear()
                    entry = f"{number}:{_grep_window(line, pattern)[0]}"
                elif number <= trailing_end:
                    entry = f"{number}-{line[:200]}"
                elif omitted:
                    break
                else:
                    if context:
                        before.append(f"{number}-{line[:200]}")
                    continue
                lines.append(entry)
                size += len(entry) + 1
                if size > _MAX_GREP_CONTENT_LENGTH or (omitted and number >= trailing_end):
                    omitted = True
                    break
    except OSError:
        return 0, None, False
    return hits, "\n".join(lines) if hits else "", omitted


def _grep_impl(tool_ctx, **kwargs):
    workdir = Path(tool_ctx["workdir"]) if tool_ctx.get("workdir") else None
    pattern_str = kwargs.get("pattern", "")
    path = kwargs.get("path", "") or "."
    include = kwargs.get("include")
    try:
        context = int(kwargs.get("context", 0))
        if not 0 <= context <= 50:
            return ToolResult(False, error="context 必须在 0 到 50 之间")
        max_files = kwargs.get("max_files")
        if max_files is not None and (type(max_files) is not int or max_files < 1):
            return ToolResult(False, error="max_files 必须是正整数")
        limit = kwargs.get("max_matches")
        if limit is not None:
            limit = int(limit)
            if limit < 1:
                return ToolResult(False, error="max_matches 至少为 1")
        files_only = kwargs.get("files_only", False)
        recursive = kwargs.get("recursive", True)
        if not isinstance(recursive, bool):
            return ToolResult(False, error="recursive 必须是布尔值")
        search_root = _resolve(workdir, path)
        if not search_root.exists():
            return ToolResult(False, error=f"Path not found: {path}")
        pattern = _compile_grep_pattern(pattern_str)
        needle = _grep_literal(pattern)
        single_file = search_root.is_file()
        files_truncated = False
        skipped = False

        def candidates():
            nonlocal files_truncated, skipped
            if single_file:
                yield search_root
                return
            scanned = 0
            for root, dirs, names in os.walk(search_root):
                dirs[:] = sorted(d for d in dirs if not _excluded_dir(d, _GREP_EXCLUDE_DIRS)) if recursive else []
                for name in sorted(names):
                    if include and not fnmatch.fnmatch(name, include):
                        continue
                    candidate = Path(root) / name
                    if not recursive:
                        try:
                            info = candidate.lstat()
                            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                                skipped = True
                                continue
                        except OSError:
                            skipped = True
                            continue
                    if max_files is not None:
                        if scanned >= max_files:
                            files_truncated = True
                            return
                        scanned += 1
                    yield candidate

        def search_file(fp, remaining=None):
            display = _display_path(workdir, fp, path if single_file else str(fp))
            # 预览已满且未设命中上限时，只需确认后续文件有无命中，仍精确统计文件数。
            count_only = files_only or (limit is None and not room)
            return (*_grep_file(fp, display, pattern, context, count_only, remaining, needle), fp, display)

        def results():
            if limit is None and not single_file and _GREP_PARALLEL:
                # 无命中上限时保留并行扫描和精确的命中文件总数。
                with ThreadPoolExecutor(max_workers=4) as pool:
                    yield from pool.map(search_file, candidates(), buffersize=16)
                return
            remaining = limit
            for fp in candidates():
                result = search_file(fp, remaining)
                yield result
                if remaining is not None:
                    remaining -= result[0]

        count = 0
        chunks = []
        room = _MAX_GREP_CONTENT_LENGTH
        truncated = False
        refs = {}
        marker = "\n…（结果未全部展示，请缩小 path 或 pattern）"
        cut_marker = (
            f"\n…（候选文件超过 max_files={max_files}，已扫描前 {max_files} 个，结果不完整。请去掉 max_files 重查或缩小 path 或 include）"
            if max_files is not None and not single_file
            else ""
        )
        scanned_files = matched_lines = 0
        for hits, block, omitted, fp, display in results():
            if block is None:
                skipped = True
                continue
            scanned_files += 1
            matched_lines += hits
            if hits:
                count += 1
                if not room:
                    truncated = True
                    if limit is not None:
                        break
                    continue
                try:
                    raw = None if files_only else _snapshot_bytes(fp)
                except OSError:
                    raw = None
                fingerprint = _fingerprint(raw)
                if fingerprint:
                    first_line, separator, remainder = block.partition("\n")
                    block = f"{first_line}#{fingerprint}{separator}{remainder}"
                # 预留截断提示，绝不为被裁掉的命中签发权限。
                if raw is not None and len(block) + 20 + len(marker) + len(cut_marker) <= room and len(refs) < 128:
                    ref = _grep_ref(tool_ctx, fp, block, pattern, raw)
                    if ref:
                        refs[display] = ref
                        first_line, separator, remainder = block.partition("\n")
                        block = f"{first_line} [ref={ref}]{separator}{remainder}"
                chunk = ("\n" if chunks else "") + block
                if len(chunk) > room:
                    truncated = True
                if room:
                    chunks.append(chunk[:room])
                    room -= len(chunks[-1])
            truncated |= omitted
            if limit is not None and truncated:
                break
        if not count:
            if not files_truncated:
                return ToolResult(True, content="无匹配" if single_file else f"无匹配（pattern: {pattern_str}）")
            content = f"已扫描前 {max_files} 个候选文件，未找到匹配" + cut_marker
            return ToolResult(True, content=content, data={"text": content, "truncated": True})
        preview = "".join(chunks)
        tail = ((marker if truncated else "") + (cut_marker if files_truncated else ""))[:_MAX_GREP_CONTENT_LENGTH]
        if tail:
            available = max(0, _MAX_GREP_CONTENT_LENGTH - len(tail))
            if files_only and len(preview) > available:
                # 路径要能直接用于下一次 read，保留整条。
                preview = preview[: available + 1].rpartition("\n")[0]
            preview = preview[:available] + tail
        if not single_file and not (limit is not None and truncated):
            # 明确检索范围和实际覆盖，避免把 max_matches 当成“只搜了几个文件”。
            complete = not (recursive or files_only or skipped or files_truncated or truncated)
            if complete and not tool_ctx.get("structured_result"):
                preview = f"本层已查完 {scanned_files} 个文本文件，{count} 个文件命中 {matched_lines} 行:\n" + preview
            else:
                preview = f"搜索到 {count} 个文件:\n" + preview
        data = {"text": preview, "refs": refs} if refs else None
        if files_truncated:
            data = {**(data or {"text": preview}), "truncated": True}
        return ToolResult(True, content=preview, data=data)
    except re.error as e:
        return ToolResult(False, error=f"无效正则: {e}")
    except Exception as e:
        return ToolResult(False, error=f"Grep error: {str(e)}")


# ========== list ==========

_LIST_SCHEMA = {
    "type": "function",
    "function": {
        "name": "list",
        "description": "列目录。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "目录路径", "default": "."},
                "offset": {"type": "integer", "minimum": 0, "description": "跳过条数，续页用 next_offset"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "每页条数，默认 100"},
            },
        },
    },
}


def _path_page(entries, label, kwargs, *, structured=False):
    offset = int(kwargs.get("offset", 0))
    limit = int(kwargs.get("limit", 100))
    if offset < 0 or not 1 <= limit <= 500:
        return ToolResult(False, error="offset ≥ 0，limit 范围为 1–500")
    page = list(islice(entries, offset, offset + limit + 1))
    more = len(page) > limit
    marker = f"next_offset={offset + limit}" if more else "has_more=false"
    data = {"items": page[:limit], "next_offset": offset + limit if more else None} if structured else None
    return ToolResult(True, content="\n".join([f"{label} ({marker})", *page[:limit]]), data=data)


def _list_impl(tool_ctx, **kwargs):
    workdir = Path(tool_ctx["workdir"]) if tool_ctx.get("workdir") else None
    path = kwargs.get("path", "") or "."
    try:
        target = _resolve(workdir, path)
        if not target.exists():
            return ToolResult(False, error=f"Path not found: {path}")
        if not target.is_dir():
            return ToolResult(False, error=f"Not a directory: {path}")
        display = _display_path(workdir, target, path)
        # DirEntry 复用目录枚举提供的类型信息，排序和当前页展示不再对每项单独 stat。
        with os.scandir(target) as iterator:
            items = sorted(iterator, key=lambda p: (p.is_file(), p.name.casefold(), p.name))
        entries = (("[DIR] " if p.is_dir() else "") + p.name for p in items)
        return _path_page(entries, f"目录: {display}", kwargs, structured=tool_ctx.get("structured_result"))
    except Exception as e:
        return ToolResult(False, error=f"List error: {str(e)}")


# ========== glob ==========

_GLOB_SCHEMA = {
    "type": "function",
    "function": {
        "name": "glob",
        "description": "仅按路径通配符找文件。查变量、配置或文本直接用 grep。",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "文件名模式，如 *.py、**/*.ts"},
                "include_hidden": {"type":"boolean", "description":"通配符也匹配点文件和点目录；保留默认排除项"},
                "max_entries": {"type":"integer", "minimum":1, "description":"扫描目录项上限；超出时返回已扫描部分并标注不完整"},
                "path": {"type": "string", "description": "搜索起始路径 (默认当前目录)", "default": "."},
                "offset": {"type": "integer", "minimum": 0, "description": "跳过条数，续页用 next_offset"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "每页条数，默认 100"},
            },
            "required": ["pattern"],
        },
    },
}


def _glob_paths(root: Path, pattern: str, *, include_hidden=False, max_entries=None, state=None):
    """按路径段遍历，排除目录在进入前剪枝；同一路径只返回一次。"""
    pat = Path(pattern.replace("\\", "/"))
    if pat.is_absolute():
        try:
            pat = pat.relative_to(root)
        except ValueError:
            return
    parts = pat.parts
    dirs_only = pattern.replace("\\", "/").endswith("/")
    if not parts:
        if pattern:
            yield root
        return
    if ".." in parts:
        return
    # 多个 ** 才可能重复到达同一状态；普通递归只缓存最近读取的目录。
    seen = set() if parts.count("**") > 1 else None

    remaining = max_entries
    if remaining is not None and (type(remaining) is not int or remaining < 1):
        raise ValueError("max_entries 必须是正整数")
    cut = state if state is not None else {}

    @lru_cache(maxsize=8)
    def entries_of(folder):
        nonlocal remaining
        # scandir 一次拿目录项，is_dir/is_symlink 走 DirEntry 的 stat 缓存；
        # 返回 DirEntry 而非 Path，命中判定与递归判断都不再重复 stat。
        # 目录项预算用尽即停止扩展并置截断标记，结果按已扫描部分返回。
        if cut.get("truncated"):
            return ()
        try:
            with os.scandir(folder) as it:
                if remaining is None:
                    items = list(it)
                else:
                    items = list(islice(it, remaining + 1))
                    if len(items) > remaining:
                        cut["truncated"] = True
                        items = items[:remaining]
                    remaining -= len(items)
        except OSError:
            return ()
        return sorted(items, key=lambda e: (e.name.casefold(), e.name))

    def visit(folder, index):
        if seen is not None:
            state = (folder, index)
            if state in seen:
                return
            seen.add(state)
        part = parts[index]
        last = index + 1 == len(parts)
        if part == "**" and not last:
            yield from visit(folder, index + 1)
        for entry in entries_of(folder):
            if entry.name.startswith(".") and not include_hidden and not part.startswith("."):
                continue
            # 插件清单目录不是宿主数据目录；仅对这个精确名称豁免 .drifox*。
            if entry.name != ".drifox-plugin" and _excluded_dir(entry.name, _GREP_EXCLUDE_DIRS):
                continue
            if not fnmatch.fnmatch(entry.name, part):
                continue
            if last and (not dirs_only or entry.is_dir()):
                yield Path(entry.path)
            if (not last or part == "**") and entry.is_dir():
                if part == "**" and (entry.is_symlink() or entry.is_junction()):
                    continue
                # 递归入参必须是 Path：seen 去重与 entries_of 缓存都以路径值
                # 为键，DirEntry 按对象身份比较，多 ** 模式会去重失效并重复遍历。
                yield from visit(Path(entry.path), index if part == "**" else index + 1)

    yield from visit(root, 0)


def _glob_impl(tool_ctx, **kwargs):
    workdir = Path(tool_ctx["workdir"]) if tool_ctx.get("workdir") else None
    pattern = kwargs.get("pattern", "")
    path = kwargs.get("path", "") or "."
    try:
        search_path = _resolve(workdir, path)
        if not search_path.exists():
            return ToolResult(False, error=f"Path not found: {path}")
        if not search_path.is_dir():
            return ToolResult(False, error=f"Not a directory: {path}")
        state = {}
        matches = _glob_paths(search_path, pattern, include_hidden=kwargs.get("include_hidden", False),
                              max_entries=kwargs.get("max_entries"), state=state)
        paths = (_display_path(workdir, p, str(p)).replace("\\", "/") for p in matches)
        page = _path_page(paths, "匹配路径:", kwargs, structured=tool_ctx.get("structured_result"))
        if not page.success:
            return page
        empty = "\n" not in page.content and not kwargs.get("offset")
        if state.get("truncated"):
            note = f"…（扫描目录项超过 max_entries={kwargs.get('max_entries')}，结果不完整，请缩小 path 或 pattern）"
            head = f"未找到匹配: {pattern}" if empty else page.content
            return ToolResult(True, content=f"{head}\n{note}", data={**(page.data or {}), "truncated": True})
        if empty:
            return ToolResult(True, content=f"未找到匹配: {pattern}（只查路径，查正文用 grep）", data=page.data)
        return page
    except Exception as e:
        return ToolResult(False, error=f"Glob error: {str(e)}")



_SCAN_REPO_SCHEMA = {
    "type": "function",
    "function": {
        "name": "scan_repo",
        "description": "扫描仓库，返回结构化摘要。编码前快速建模上下文。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "扫描路径"},
                "max_depth": {"type": "integer", "minimum": 0, "maximum": 32, "description": "深度，根为 0，默认 2"},
                "max_entries": {"type": "integer", "minimum": 1, "maximum": 1000, "description": "总条数，默认 150"},
            },
        },
    },
}


def _scan_repo_impl(tool_ctx, **kwargs):
    workdir = Path(tool_ctx["workdir"]) if tool_ctx.get("workdir") else None
    path = kwargs.get("path") or ""
    try:
        target = _resolve(workdir, path) if path else (workdir or Path.cwd())
        if not target.exists():
            return ToolResult(False, error=f"Path not found: {target}")
        display = _display_path(workdir, target, path or str(target))

        if not target.is_dir():
            return ToolResult(False, error=f"Not a directory: {path}")
        depth_limit = int(kwargs.get("max_depth", 2))
        budget = int(kwargs.get("max_entries", 150))
        if not 0 <= depth_limit <= 32 or not 1 <= budget <= 1000:
            return ToolResult(False, error="max_depth 范围为 0–32，max_entries 范围为 1–1000")
        # 广度优先，先展示根层；限制整个扫描的返回量。
        pending = deque([(target, 0)])
        lines = [f"# {display}"]
        while pending:
            folder, depth = pending.popleft()
            if depth == depth_limit:
                continue
            try:
                with os.scandir(folder) as iterator:
                    entries = sorted(iterator, key=lambda p: (p.name.casefold(), p.name))
            except OSError:
                continue
            for entry in entries:
                directory = entry.is_dir()
                if directory and _excluded_dir(entry.name, _SCAN_EXCLUDE_DIRS):
                    continue
                if len(lines) > budget:
                    lines.append("… 达到 max_entries，请指定子目录继续扫描")
                    return ToolResult(True, content="\n".join(lines))
                entry_path = Path(entry.path)
                lines.append(entry_path.relative_to(target).as_posix() + ("/" if directory else ""))
                if directory and depth + 1 < depth_limit and not entry.is_symlink() and not entry.is_junction():
                    pending.append((entry_path, depth + 1))
        return ToolResult(True, content="\n".join(lines))
    except Exception as e:
        return ToolResult(False, error=f"ScanRepo error: {str(e)}")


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
            mode = tool_args.get("mode") or "range"
            if mode == "outline":
                desc = label + " (符号大纲)"
            elif mode == "symbols":
                names = tool_args.get("symbols")
                count = len(names) if isinstance(names, list) else 0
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
        metadata={"legacy_services": ("window_state",), "permission_arg": "filePath", "discovery_intent": "file_create"},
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
        metadata={"legacy_services": ("window_state",), "permission_arg": "filePath", "reconstruct_diff": True, "discovery_intent": "file_patch"},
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
        metadata={"legacy_services": ("window_state",), "permission_arg": "filePath", "discovery_intent": "file_batch"},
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
