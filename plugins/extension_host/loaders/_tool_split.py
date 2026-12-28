"""只分析已编译的工具源码，独立编译器内不得导入插件。"""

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


def split(tree, code):
    """仅分离直接传给 register 的普通同步函数及其较大私有辅助函数。"""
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
    payloads = {name: zlib.compress(marshal.dumps(body), 1) for name, body in selected.items()}
    return code.replace(co_consts=constants), payloads
