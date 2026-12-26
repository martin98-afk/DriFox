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
                out.append((child.lineno, child.end_lineno or child.lineno, name))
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
    return "".join(lines[start - 1:end])

def read_symbols(content: str, suffix: str, names: list[str], *, spans=None):
    """整次调用只建一次符号表、切一次行，重复定义不能默选最后一处。"""
    entries = {}
    for a, b, name in symbols(content, suffix) if spans is None else spans:
        entries[name] = None if name in entries else (a, b)
    rows = io.StringIO(content, newline="").readlines()
    blocks = []
    for name in names:
        span = entries.get(name)
        if not span:
            raise ValueError(f"符号未找到或不唯一：{name}，请按行号读取")
        a, b = span
        body = "".join(rows[a - 1:b]).rstrip()
        blocks.append(f"[{name} · {a}-{b}]\n{body}")
    return "\n\n".join(blocks)
