"""只分析已编译的工具源码，独立编译器内不得导入插件。"""

import __future__
import ast
import inspect
import marshal
import zlib
from types import CodeType


def _forward(node):
    # 保留函数原有签名、默认值、注解和文档。默认表达式只在原模块执行一次。
    args = node.args

    def load(name):
        return ast.Name(id=name, ctx=ast.Load())

    values: list[ast.expr] = [load(p.arg) for p in (*args.posonlyargs, *args.args)]
    if args.vararg:
        values.append(ast.Starred(value=load(args.vararg.arg), ctx=ast.Load()))
    keywords = [ast.keyword(arg=p.arg, value=load(p.arg)) for p in args.kwonlyargs]
    if args.kwarg:
        keywords.append(ast.keyword(arg=None, value=load(args.kwarg.arg)))
    resolve = ast.Call(func=load("__drifox_demand__"), args=[ast.Constant(value=node.name)], keywords=[])
    call = ast.Return(value=ast.Call(func=resolve, args=values, keywords=keywords))
    doc = node.body[:1] if ast.get_docstring(node, clean=False) is not None else []
    node.body = [*doc, ast.copy_location(call, node)]
    return node


# 只移动静态、稳定的标准库绑定。第三方导入、相对导入和 SDK 仍在原授权上下文中完成。
_SAFE_IMPORTS = {
    "os": set(),
    "sys": set(),
    "time": {"monotonic"},
    "math": set(),
    "re": set(),
    "runpy": set(),
    "json": set(),
    "pathlib": {"Path"},
    "datetime": {"datetime", "timedelta", "timezone"},
    "contextlib": {"ExitStack"},
    "threading": {"Event"},
    "tempfile": set(),
    "subprocess": set(),
}


def _references(body):
    names = set(body.co_names)
    for part in body.co_consts:
        if isinstance(part, CodeType):
            names.update(_references(part))
    return names


def _module_plan(tree, bodies, handlers):
    """计算执行闭包，保留声明、签名、预览和共享辅助函数用到的绑定。"""
    imports = {}
    bound = set()
    eager = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            if node.name not in bodies or node.name.startswith("__"):
                return None
            names = {node.name}
            for expr in (node.args, node.returns):
                if expr:
                    eager.update(n.id for n in ast.walk(expr) if isinstance(n, ast.Name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                continue
            names = {a.asname or a.name.partition(".")[0] for a in node.names}
            if "*" in names or len(names) != len(node.names):
                return None
            if isinstance(node, ast.Import):
                safe = all(a.name in _SAFE_IMPORTS for a in node.names)
            else:
                safe = (
                    not node.level
                    and node.module in _SAFE_IMPORTS
                    and all(a.name in _SAFE_IMPORTS[node.module] for a in node.names)
                )
            if safe:
                imports[node] = names
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            names = {node.targets[0].id}
            for part in ast.walk(node.value):
                if isinstance(part, ast.Name):
                    eager.add(part.id)
                elif isinstance(part, (ast.Call, ast.Lambda, ast.NamedExpr, ast.comprehension)):
                    return None
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        else:
            return None
        if names & bound:
            return None
        bound.update(names)
    if not imports or not handlers.issubset(bodies):
        return None
    refs = {name: _references(body) for name, body in bodies.items()}
    dynamic = {"globals", "eval", "exec", "vars", "__globals__", "_getframe", "modules", "__dict__"}
    if any(dynamic & deps for deps in refs.values()) or any(isinstance(n, ast.Global) for n in ast.walk(tree)):
        return None
    # 从执行入口走到所有私有辅助函数（含嵌套函数和推导式），环只访问一次。
    selected = set()
    pending = list(handlers)
    while pending:
        name = pending.pop()
        if name in selected or name == "register":
            continue
        selected.add(name)
        pending.extend(x for x in refs[name] if x.startswith("_") and x in bodies)
    # 共享辅助函数留在声明模块。每个依赖只需访问一次。
    pending = list(bodies.keys() - selected)
    pending.extend((eager & selected) - handlers)
    while pending:
        name = pending.pop()
        selected.discard(name)
        pending.extend((refs[name] - eager) & selected - handlers)
        eager.update(refs[name])
    used = set().union(*(refs[name] for name in selected))
    moved = [node for node, names in imports.items() if names <= used and not names & eager]
    if moved and len(selected) <= 128:
        return selected, moved
    return None


def _pack(code):
    return zlib.compress(marshal.dumps(code), 1)


def split(tree, code):
    """优先提取独立执行模块。无法证明导入仅供执行时，保留原命名空间，单独延迟函数体。"""
    if "__drifox_demand__" in code.co_names:
        return code
    functions = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            if node.name in functions:
                return code
            functions[node.name] = node
    entry = functions.get("register")
    if not entry or entry.decorator_list or not entry.args.args:
        return code
    handlers = set()
    for stmt in entry.body:
        if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
            continue
        call = stmt.value
        fn = call.func
        if not (
            isinstance(fn, ast.Attribute)
            and fn.attr == "register"
            and isinstance(fn.value, ast.Name)
            and fn.value.id == entry.args.args[0].arg
        ):
            continue
        impl = next((kw.value for kw in call.keywords if kw.arg == "impl"), None)
        if impl is None and len(call.args) > 2:
            impl = call.args[2]
        if isinstance(impl, ast.Name):
            handlers.add(impl.id)
    if not handlers:
        return code
    bodies = {}
    for part in code.co_consts:
        if isinstance(part, CodeType) and part.co_name in functions:
            node = functions[part.co_name]
            if (
                not node.decorator_list
                and not node.type_params
                and not part.co_freevars
                and part.co_firstlineno == node.lineno
                and "__drifox_demand__" not in part.co_varnames
                and not part.co_flags & (inspect.CO_GENERATOR | inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR)
            ):
                bodies[node.name] = part
    # 不动工具预览、生命周期、异步函数、动态分发和模块级状态。
    pending = list(handlers.intersection(bodies))
    plan = _module_plan(tree, bodies, handlers) if pending and bodies.keys() == functions.keys() else None
    if plan:
        names, moved = plan
        # 复用已校验的执行体，启动时不执行移动的导入。只重编译声明与转发签名。
        declarations = [
            _forward(n) if isinstance(n, ast.FunctionDef) and n.name in names else n
            for n in tree.body
            if n not in moved
        ]
        flags = code.co_flags & __future__.annotations.compiler_flag

        def build(nodes):
            module = ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[]))
            return compile(module, code.co_filename, "exec", flags=flags, dont_inherit=True)

        payloads = {name: _pack(bodies[name]) for name in names}
        payloads["<module>"] = _pack(build(moved))
        return build(declarations), payloads
    selected = {}
    while pending:
        name = pending.pop()
        if name in selected or name == "register" or name.startswith("__"):
            continue
        body = bodies[name]
        selected[name] = body
        for other in body.co_names:
            if other.startswith("_") and other in bodies and len(bodies[other].co_code) >= 512:
                pending.append(other)
    if not selected or len(selected) > 128:
        return code
    stubs = ast.Module(body=[_forward(functions[name]) for name in selected], type_ignores=[])
    compiled = compile(ast.fix_missing_locations(stubs), code.co_filename, "exec", dont_inherit=True)
    replacements = {x.co_name: x for x in compiled.co_consts if isinstance(x, CodeType) and x.co_name in selected}
    if replacements.keys() != selected.keys():
        return code
    # 替换函数体常量，不改变原模块的定义顺序、默认值构建、授权或注册调用。
    constants = tuple(
        replacements[c.co_name] if isinstance(c, CodeType) and selected.get(c.co_name) is c else c
        for c in code.co_consts
    )
    payloads = {name: _pack(body) for name, body in selected.items()}
    return code.replace(co_consts=constants), payloads
