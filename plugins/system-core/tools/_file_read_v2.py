"""文件符号大纲和快照行读取。"""

import ast
import io


def symbols(content: str, suffix: str):
    if suffix.lower() != ".py":
        return [(1, max(1, len(content.splitlines())), "全文")]
    try:
        root = ast.parse(content)
    except SyntaxError:
        return [(1, max(1, len(content.splitlines())), "全文（语法未完整）")]
    out = []

    def visit(node, prefix=""):
        for child in getattr(node, "body", ()):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}.{child.name}" if prefix else child.name
                # 装饰器会改变调用方式和结果，按名读定义时需一并展示。
                start = child.decorator_list[0].lineno if child.decorator_list else child.lineno
                out.append((start, child.end_lineno or child.lineno, name))
                if isinstance(child, ast.ClassDef):
                    visit(child, name)

    visit(root)
    return out


def outline(content: str, suffix: str, *, spans=None) -> str:
    items = symbols(content, suffix) if spans is None else spans
    return "\n".join(f"{a}-{b} {name}" for a, b, name in items) or "无可定位的函数或类"


def read_range(content: str, start: int, end: int) -> str:
    lines = io.StringIO(content, newline="").readlines()
    if start < 1 or end < start or start > len(lines) + 1:
        raise ValueError(f"行区间无效：{start}-{end}")
    return "".join(lines[start - 1 : end])


def select_symbols(spans, names, *, explicit=False):
    """仅索引请求的定义，正文和可编辑区间使用同一份定位结果。"""
    wanted = set(names)
    selected = {}
    for first, last, name in spans:
        if name not in wanted:
            continue
        if name in selected:
            if explicit:
                raise ValueError(f"指定的 Python 定义不唯一：{name}，请按行号读取")
            ranges = [f"{a}-{b}" for a, b, key in spans if key == name]
            hint = "、".join(ranges[:6]) + ("…" if len(ranges) > 6 else "")
            raise ValueError(f"符号不唯一：{name}，候选行 {hint}。用 read(startline=起始行,endline=末行) 指定范围")
        selected[name] = (first, last)
    missing = [name for name in names if name not in selected]
    if missing:
        if explicit:
            raise ValueError("指定的 Python 定义未找到，按需用 grep 或 outline 定位。")
        # 未限定的方法名优先提示同名候选，不自动选择或签发引用。
        short = {n.rsplit(".", 1)[-1] for n in missing}
        nearby = [f"{key}({a}-{b})" for a, b, key in spans if key.rsplit(".", 1)[-1] in short]
        if nearby:
            hint = "同名候选：" + "、".join(nearby[:8])
        elif spans:
            hint = "可用符号：" + ", ".join(key for _, _, key in spans[:20]) + (", …" if len(spans) > 20 else "")
        else:
            hint = "文件中没有可定位的函数或类"
        raise ValueError(f"symbols 未找到：{', '.join(missing)}。{hint[:512]}。可用 mode=outline 校正名称")
    return [selected[name] for name in names]


def render_symbols(content, names, ranges, *, skip_lines=None):
    """少量定义按需切片，批量读取只拆一次行，保持请求顺序和原始换行。"""
    blocks = []
    if skip_lines is not None and len(names) <= 8 and "\r" not in content:
        for name, (a, b) in zip(names, ranges, strict=True):
            start = skip_lines(content, 0, a - 1)
            stop = skip_lines(content, start, b - a + 1)
            blocks.append(f"[{name} · {a}-{b}]\n{content[start:stop].rstrip()}")
    else:
        rows = io.StringIO(content, newline="").readlines()
        for name, (a, b) in zip(names, ranges, strict=True):
            body = "".join(rows[a - 1 : b]).rstrip()
            blocks.append(f"[{name} · {a}-{b}]\n{body}")
    return "\n\n".join(blocks)


def read_symbols(content: str, suffix: str, names: list[str], *, spans=None):
    items = symbols(content, suffix) if spans is None else spans
    return render_symbols(content, names, select_symbols(items, names))
