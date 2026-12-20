"""从旧 CodeWebViewer 骨架抽取 CSS，生成单页消息列表的样式函数。

源：``app/widgets/card_viewers.py`` 的 ``_load_skeleton`` 中主 ``<style>`` 段
（逐行照抄，保证卡片正文视觉与旧版一致）。

目标：``app/widgets/transcript/style.py`` 的 ``build_transcript_css(...)``。

用法：在仓库根执行 ``python tools/gen_transcript_style.py``。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "app" / "widgets" / "card_viewers.py"
DST = ROOT / "app" / "widgets" / "transcript" / "style.py"

# 旧骨架里的单卡文档 id → 单页里的卡片类选择器
_ID_REPLACEMENTS = (
    ("#content-placeholder", ".tcard__body"),
    ("#tool-content", ".tcard__tools"),
    ("#tool-section", ".tcard__tool-section"),
    ("#tool-separator", ".tcard__tool-separator"),
)

_HEADER = '''"""单页消息列表正文 CSS —— 逐行来自旧 CodeWebViewer 骨架的 <style> 段。

由 ``tools/gen_transcript_style.py`` 生成（源：app/widgets/card_viewers.py
``_load_skeleton``）。不要手改；改生成脚本后重跑。
"""

from __future__ import annotations


def build_transcript_css(*, font_family: str = "", light_skeleton: bool = False) -> str:
    import base64

    from app.utils.design_tokens import (
        Colors,
        current_theme,
        readable_text_on,
        scale_font_size,
        scale_icon_size,
    )
    from app.widgets.card_render_core import (
        ACTION_COLOR_MAP,
        TOOL_RESULT_APPEAR_MS,
        TOOL_SWEEP_CYAN,
        TOOL_SWEEP_DELAY_MS,
        TOOL_SWEEP_MS,
        TOOL_SWEEP_PERIOD_MS,
        TOOL_SWEEP_VIOLET,
        _BORDER_RADIUS_CSS_VARS,
        _STREAMING_DOCK_CSS,
        _accent_rgba,
    )
    from app.widgets.render.group_dom import GROUP_CSS

    theme = current_theme()
    try:
        from app.utils.theme_manager import theme_manager

        _is_light = theme_manager.is_light_theme()
    except Exception:
        _is_light = False
    _is_light_diff = _is_light
    if not font_family:
        try:
            from app.utils.design_tokens import chat_font_family

            font_family = chat_font_family()
        except Exception:
            font_family = "Microsoft YaHei UI"
    body_font_size = scale_font_size(14)
    code_font_size = scale_font_size(13)
    tag_font_size = scale_font_size(12)
    small_font_size = scale_font_size(11)
    tiny_font_size = scale_font_size(10)
    intro_font_size = scale_font_size(20)
    mono_font = "Consolas, Menlo, monospace"

    if _is_light:
        scrollbar_css = """
            ::-webkit-scrollbar { width: 6px; height: 6px; }
            ::-webkit-scrollbar-track { background: transparent; border-radius: 3px; margin: 2px 0; }
            ::-webkit-scrollbar-track:hover { background: rgba(0, 0, 0, 0.04); }
            ::-webkit-scrollbar-thumb { background: rgba(0, 0, 0, 0.18); border-radius: 3px; min-height: 24px; }
            ::-webkit-scrollbar-thumb:hover { background: rgba(0, 0, 0, 0.28); }
            ::-webkit-scrollbar-thumb:active { background: rgba(0, 0, 0, 0.35); }
            ::-webkit-scrollbar-corner { background: transparent; }
            * { scrollbar-width: thin; scrollbar-color: rgba(0, 0, 0, 0.18) transparent; }
        """
    else:
        scrollbar_css = """
            ::-webkit-scrollbar { width: 6px; height: 6px; }
            ::-webkit-scrollbar-track { background: #1a1f2e; border-radius: 3px; margin: 2px 0; }
            ::-webkit-scrollbar-track:hover { background: #1e2435; }
            ::-webkit-scrollbar-thumb { background: #3a3f50; border-radius: 3px; min-height: 24px; }
            ::-webkit-scrollbar-thumb:hover { background: #4a4f62; }
            ::-webkit-scrollbar-thumb:active { background: #5a5f72; }
            ::-webkit-scrollbar-corner { background: #1a1f2e; }
            * { scrollbar-width: thin; scrollbar-color: #3a3f50 #1a1f2e; }
        """

    tag_css = []
    for act, col in ACTION_COLOR_MAP.items():
        tag_css.append(
            f'.context-tag[data-type="{act}"] {{ background: {col}15; border-color: {col}60; color: {col}; }}'
        )
        tag_css.append(f'.context-tag[data-type="{act}"]:hover {{ background: {col}30; border-color: {col}; }}')

    try:
        from app.widgets.card_viewers import _code_icon_mask_uri
    except Exception:  # pragma: no cover - 测试环境缺依赖时退化为空图标

        def _code_icon_mask_uri(_filename):
            return ""

    icon_files = {"save": "导入.svg", "copy": "复制.svg", "max": "最大化.svg", "think": "思考过程.svg"}

    def icon_variables(color):
        declarations = []
        for key, filename in icon_files.items():
            uri = _code_icon_mask_uri(filename)
            if uri:
                svg = base64.b64decode(uri.partition(",")[2]).replace(b"#ffffff", color.encode())
                data = base64.b64encode(svg).decode("ascii")
                declarations.append(f'--dfx-icon-{key}: url("data:image/svg+xml;base64,{data}");')
        return " ".join(declarations)

    class _Self:
        MAX_HEIGHT = 16000
        _light_skeleton = light_skeleton

    self = _Self()
    return f"""'''


def _extract_style() -> str:
    lines = SRC.read_text(encoding="utf-8").splitlines()
    start = None
    for i, line in enumerate(lines):
        if line == "            <style>":
            start = i + 1
            break
    if start is None:
        raise SystemExit("找不到 _load_skeleton 的 <style> 段起点")
    end = None
    for j in range(start, len(lines)):
        if lines[j].strip() == "</style>":
            end = j
            break
    if end is None:
        raise SystemExit("找不到 _load_skeleton 的 </style> 段终点")
    seg = "\n".join(lines[start:end])
    if '"""' in seg:
        raise SystemExit("CSS 段含三引号，拒绝生成")
    for old, new in _ID_REPLACEMENTS:
        seg = seg.replace(old, new)
    return seg


def main() -> None:
    seg = _extract_style()
    css = _HEADER + seg + '\n"""\n'
    # 语法自检（只编译不执行）
    compile(css, str(DST), "exec")
    DST.write_text(css, encoding="utf-8", newline="\n")
    print(f"wrote {DST} ({len(css)} chars, css lines={seg.count(chr(10))})")


if __name__ == "__main__":
    main()
