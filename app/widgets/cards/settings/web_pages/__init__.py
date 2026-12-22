# -*- coding: utf-8 -*-
"""设置页前端资源按页拆分：schema 用到的类型决定加载哪些模块

每个模块导出 STYLE（CSS）与 SCRIPT（JS），脚本通过 registerPage 注册
自己的行渲染器；base 必须最先加载（el/registerPage/通用控件都在这里）。
"""

from app.widgets.cards.settings.web_pages import base, hooks, mcp, models, personal, plugins, providers
from app.widgets import web_drag_sort

# 行类型 → 模块（同模块的多个类型只加载一次）
PAGES = {
    "personal": personal,
    "plugins": plugins,
    "groups": plugins,
    "hooks": hooks,
    "mcp": mcp,
    "providers": providers,
    "input": models,
    "models": models,
}


def build_document_parts(schema: dict) -> tuple:
    """按 schema 里出现的行类型拼出 (style, script)

    未注册的类型只加载 base（未知类型不渲染，不影响其余行）。
    """
    types = set()
    for section in schema.get("sections", []) or []:
        for row in section.get("rows", []) or []:
            types.add(row.get("type"))
    styles = [base.STYLE, web_drag_sort.STYLE]
    scripts = [base.SCRIPT, web_drag_sort.SCRIPT]
    seen = {base.NAME}
    for row_type in sorted(t for t in types if t):
        module = PAGES.get(row_type)
        if module is None or module.NAME in seen:
            continue
        seen.add(module.NAME)
        styles.append(module.STYLE)
        scripts.append(module.SCRIPT)
    # 供应商页的添加/编辑表单在同一个文档里动态渲染，复用 input/models 渲染器
    if providers.NAME in seen and models.NAME not in seen:
        seen.add(models.NAME)
        styles.append(models.STYLE)
        scripts.append(models.SCRIPT)
    return "\n".join(styles), "\n".join(scripts)
