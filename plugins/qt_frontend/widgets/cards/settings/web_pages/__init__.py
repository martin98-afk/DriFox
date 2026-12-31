# -*- coding: utf-8 -*-
"""设置页前端资源按页拆分：schema 用到的类型决定加载哪些模块

每个模块导出 STYLE（CSS）与 SCRIPT（JS），脚本通过 registerPage 注册
自己的行渲染器；base 必须最先加载（el/registerPage/通用控件都在这里）。
"""


def _page_for_row(row_type: str):
    # 选模浮层也从本包导入文档。仅在设置页用到对应行时才加载脚本与样式。
    # 显式导入使打包工具仍能发现各页模块。
    if row_type == "personal":
        from . import personal

        return personal
    if row_type == "groups":
        from . import groups

        return groups
    if row_type == "plugins":
        from . import plugins

        return plugins
    if row_type == "hooks":
        from . import hooks

        return hooks
    if row_type == "mcp":
        from . import mcp

        return mcp
    if row_type == "providers":
        from . import providers

        return providers
    if row_type in ("input", "models"):
        from . import models

        return models
    if row_type == "update_hero":
        from . import update_info

        return update_info
    return None


def build_document_parts(schema: dict) -> tuple:
    """按 schema 里出现的行类型拼出 (style, script)

    未注册的类型只加载 base（未知类型不渲染，不影响其余行）。
    """
    from .... import web_drag_sort

    from . import base

    types = set()
    for section in schema.get("sections", []) or []:
        for row in section.get("rows", []) or []:
            types.add(row.get("type"))
    styles = [base.STYLE, web_drag_sort.STYLE]
    scripts = [base.SCRIPT, web_drag_sort.SCRIPT]
    if types.intersection(("plugins", "groups", "hooks", "mcp")):
        from . import search_list

        scripts.append(search_list.SCRIPT)
        if "plugins" in types or "groups" in types:
            styles.append(search_list.COMPACT_STYLE)
    seen = {base.NAME}
    for row_type in sorted(t for t in types if t):
        module = _page_for_row(row_type)
        if module is None or module.NAME in seen:
            continue
        seen.add(module.NAME)
        styles.append(module.STYLE)
        scripts.append(module.SCRIPT)
    # 供应商页的添加/编辑表单在同一个文档里动态渲染，复用 input/models 渲染器
    if "providers" in seen and "models" not in seen:
        from . import models

        styles.append(models.STYLE)
        scripts.append(models.SCRIPT)
    return "\n".join(styles), "\n".join(scripts)
