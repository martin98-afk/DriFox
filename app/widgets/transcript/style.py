"""单页消息列表正文 CSS —— 逐行来自旧 CodeWebViewer 骨架的 <style> 段。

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
    return f"""                :root {{
                    --bg: transparent;
                    --panel: {theme["card_bg_solid"]};
                    --panel-elevated: {theme["card_bg_solid"]};
                    --panel-soft: {theme["content_bg"]};
                    --border: {theme["border"]};
                    --border-strong: {theme["border_accent"]};
                    --text: {theme["text_primary"]};
                    --text-secondary: {theme["text_secondary"]};
                    --text-muted: {theme["text_muted"]};
                    --accent: {theme["accent"]};
                    --accent-warm: {theme["accent_warm"]};
                    /* 工具标题三色：已渲染 HTML 用 var() 引用，主题切换只改这三个
                       变量（refresh_theme 注入），无需重渲卡片 */
                    --dfx-tool-title: {Colors.TOOL_TITLE};
                    --dfx-tool-title-mcp: {Colors.TOOL_TITLE_MCP};
                    --dfx-tool-title-subagent: {Colors.TOOL_TITLE_SUBAGENT};
                    --code-bg: {"var(--panel-soft)" if _is_light_diff else "transparent"};
                    --code-toolbar: {"rgba(0,0,0,0.03)" if _is_light_diff else "rgba(255, 255, 255, 0.03)"};
                    --code-border: {"var(--border)" if _is_light_diff else "#2a3447"};
                    --success: #5fd18c;
                    --danger: #ff7b7b;
                    /* 语义派生层：欢迎卡/表格等组件用，浅/深主题通吃（P0 去硬编码） */
                    --accent-text: {theme["accent"]};
                    --accent-soft: {theme["hover_bg"]};
                    --accent-soft-strong: {theme["selected_bg"]};
                    --accent-border-weak: {_accent_rgba(theme["accent"], 0.22)};
                    --accent-glow: {_accent_rgba(theme["accent"], 0.10)};
                    /* 主色实心底上的前景文字：按主题 accent 亮度选白/深色，
                       避免 true-black 这类浅 accent 主题出现白底白字 */
                    --accent-on: {readable_text_on(theme["accent"])};
                    --row-alt: {"rgba(15, 23, 42, 0.03)" if _is_light else "rgba(255, 255, 255, 0.02)"};
                    --row-hover: {"rgba(15, 23, 42, 0.05)" if _is_light else "rgba(255, 255, 255, 0.05)"};
                    /* 表头底色：比 --row-hover 更实一层，浅色主题下用深色叠加而非白叠加，
                       否则白底上叠白 = 表头与表体完全无分界（此前的硬编码缺陷）。 */
                    --row-header: {"rgba(15, 23, 42, 0.06)" if _is_light else "rgba(255, 255, 255, 0.04)"};
                    /* 圆角节奏（与 design_tokens.BorderRadius 同源，4/6/10/14/18/全圆） */
                    {_BORDER_RADIUS_CSS_VARS}
                    /* 字体族：运行时可变（refresh_font 注入）。骨架 HTML 按字体
                       分桶缓存且池化复用会保留骨架，若字体值写死在 <style> 里，
                       用户切字体后已建好的卡片永远停在旧字体（必须重建骨架才生效）
                       —— 故字体一律走 CSS 变量，见 CodeWebViewer.refresh_font。 */
                    --dfx-font-family: '{font_family}', sans-serif;
                    --dfx-font-mono: {mono_font};
                }}
                html {{
                    overflow: hidden;
                    /* 🛡️ 阻止 Chromium 视口创建滚动条。
                       卡片内容完全展开，由父级滚动容器处理滚动。
                       流式渲染期间内容可能暂时超出视口，
                       但 opacity transition 遮盖了短暂裁剪。 */
                }}
                html, body {{
                    background: var(--bg) !important;
                    color: var(--text);
                    font-family: var(--dfx-font-family);
                    font-size: var(--dfx-font-size, {scale_font_size(14)}px);
                    margin: 0; 
                    padding: 0;
                }}
                /* [UX] 宽度连续变化（拖窗口 / 侧栏动画）期间冻结文档内过渡与动画：
                   逐帧宽度变化会让元素自带的 transition 每帧被重启（拖尾、抖动），
                   CSS 动画同理。静态占位只在此类存在时生效，不影响正常渲染。 */
                html.dfx-resizing *,
                html.dfx-resizing *::before,
                html.dfx-resizing *::after {{
                    transition: none !important;
                    animation-duration: 0s !important;
                    animation-delay: 0s !important;
                }}
                /* 重元素在 resize 期隔离出主文档重排范围（只隔离绘制/布局，不改尺寸语义） */
                html.dfx-resizing iframe,
                html.dfx-resizing svg,
                html.dfx-resizing canvas {{
                    contain: layout paint;
                }}
                html.dfx-resizing img {{
                    contain: paint;
                }}
                /* [UX] resize 恢复时的一次性淡入：只由 Python 侧 _dfxRestoreFade 触发，
                   避免占位→真实内容的硬切。opacity 是合成层动画，不触发重排。 */
                html.dfx-restore-fade {{
                    transition: opacity 160ms cubic-bezier(0.22, 0.61, 0.36, 1);
                }}
                body {{
                    /* 右侧 8px = 14px 视觉边距 - 6px 常驻滚动轨道：轨道占位使
                       内容右视觉边距比左侧多 6px，扣减后左右对称 */
                    padding: 6px 8px 0 14px;
                    /* 上限包含内边距，使滚到底时正文尾部仍在 Qt 视口内。 */
                    box-sizing: border-box;
                    max-height: var(--dfx-body-max-h, {self.MAX_HEIGHT}px);
                    /* 🛡️ 稳定性修复：滚动条轨道常驻，内容可用宽度恒定。
                       overflow-y:auto 时滚动条出现/消失会使内容宽度 ±6px 波动 →
                       长行换行变化 → scrollHeight 波动 → 高度报告 → setFixedHeight
                       → 滚动条再切换 → 反馈振荡（流式"一抖一抖"的主因之一）。
                       scroll 常驻轨道后宽度恒定，斩断反馈环。track 透明无视觉噪点。 */
                    overflow-y: scroll;
                    overflow-x: hidden;
                    overflow-anchor: auto;
                }}
                html.dfx-full-card body {{
                    max-height: none;
                    overflow: hidden;
                    /* 整卡由 Qt 滚动。阻止聚焦、自动置底再移动 body，叠加到绘制带偏移。 */
                    overflow: clip;
                    /* 限定整卡的绘制起点。聚焦折叠标题时，根滚动不能叠加到 Qt 分段偏移上。 */
                    position: fixed;
                    left: 0;
                    right: 0;
                    top: var(--dfx-page-top, 0px);
                    padding-right: 14px;
                }}
                html.dfx-full-card :is(.think-content,.result-content,.dfx-group-body[data-live]),
                html.dfx-full-card .table-scroll-wrapper td,
                html.dfx-full-card .tcard__tool-section:not([data-collapsed="true"]) .tcard__tools {{
                    max-height: none;
                    overflow-y: hidden;
                }}
                body.welcome-page {{
                    box-sizing: border-box;
                    height: 100vh;
                    display: flex;
                    flex-direction: column;
                    max-height: none;
                    padding: 2px 16px 4px;
                    --accent-soft: var(--panel-soft);
                    --accent-soft-strong: var(--row-hover);
                    overflow: auto;
                }}
                /* 垂直居中：内容不足一屏时上下留白对称；超出一屏时 auto 边距自动归零，
                   从顶部开始正常滚动，不会裁掉首屏。 */
                .welcome-page .tcard__body {{
                    flex: 0 0 auto;
                    margin: auto 0;
                    min-width: 0;
                    /* 悬停位移与阴影可画入 body 留白，滚动统一由 body 承担。 */
                    display: flow-root;
                    overflow-wrap: anywhere;
                }}
                .welcome-page img, .welcome-page video, .welcome-page iframe, .welcome-page .echarts-container {{
                    box-sizing: border-box;
                    max-width: 100%;
                }}
                /* body 滚动轨道常驻但视觉隐形（覆盖全局 6px 滚动条样式的 track 底色） */
                body::-webkit-scrollbar-track {{
                    background: transparent;
                }}
                /* 内层滚动容器（工具区/思考体/工具结果）轨道同样隐形：
                   常驻轨道(scroll) + 右 padding 扣减 6px，消除滚动条带来的右侧加宽 */
                .tcard__tools::-webkit-scrollbar-track,
                .think-content::-webkit-scrollbar-track,
                .result-content::-webkit-scrollbar-track {{
                    background: transparent;
                }}
                {scrollbar_css}

                .tcard__body {{
                    color: var(--text);
                    /* 平滑过渡：全量渲染时内容以轻微透明度淡入替代生硬闪烁 */
                    transition: opacity 150ms ease;
                    will-change: opacity;
                }}
                /* 插件页面的头像、图标使用插件自身的尺寸和圆角。 */
                .welcome-page .context-tag > :first-child:not(:last-child) {{ margin-inline-end: 8px; }}
                body:not(.welcome-page) .tcard__body img {{
                    max-width: 100%;
                    height: auto;
                    border-radius: var(--r-md);
                    display: block;
                    margin: 8px 0;
                    object-fit: contain;
                }}
                /* 工具/思考块内的图标小图不应用圆角裁剪，保持原样显示。
                   必须带 body:not(.welcome-page) 前缀：上方正文图规则是
                   (1,1,2)，本条原本只有 (1,1,1)，被压过后 18px 图标仍吃到
                   margin:8px 与 border-radius:8px，四角被容器裁掉。 */
                body:not(.welcome-page) .tcard__body .tool-block img,
                body:not(.welcome-page) .tcard__body .think-block img,
                body:not(.welcome-page) .tcard__body .think-compact img,
                body:not(.welcome-page) .tcard__body .think-streaming img {{
                    border-radius: 0;
                    display: inline;
                    margin: 0;
                    max-width: none;
                }}
                /* 排版优化：标题改用负字距（-0.01em）——字号越大越需收紧字距，
                   这是通行排版实践；正字距会让大标题显得松散。
                   同时统一标题行高 1.3，避免大字号下默认行高过松。 */
                h1, h2, h3, h4, h5, h6 {{
                    color: var(--text) !important;
                    font-weight: 700;
                    letter-spacing: -0.01em;
                    line-height: 1.3;
                }}
                /* 上边距 > 下边距：标题在视觉上归属于其后的内容（格式塔接近原则） */
                h1 {{ font-size: 1.45em; margin: 18px 0 8px; }}
                h2 {{ font-size: 1.25em; margin: 16px 0 6px; }}
                h3 {{ font-size: 1.1em; margin: 14px 0 4px; }}
                /* 正文使用主文字色，段落和列表共享阅读行高。 */
                p {{ margin: 0.65em 0; color: var(--text); line-height: 1.75; }}
                a {{ color: var(--accent) !important; text-decoration: none; }}
                a:hover {{ text-decoration: underline; }}
                ul, ol {{ margin: 8px 0; padding-left: 24px; line-height: 1.75; }}
                li {{ margin: 4px 0; color: var(--text); }}
                /* Servo 0.8 的列表 marker 不递增（<ol> 全显示 0.，counter() 也不支持）：
                   序号由 Python number_ordered_lists 写进 data-n，这里画出来。 */
                ol {{ list-style: none; }}
                ol > li {{ position: relative; }}
                ol > li::before {{ content: attr(data-n) ". "; position: absolute; left: -20px; width: 20px; color: var(--text-muted); }}
                strong {{ color: var(--text) !important; font-weight: 600; }}
                em {{ color: var(--text-secondary) !important; font-style: italic; }}
                code:not(.code-content *):not(pre code) {{ 
                    background: var(--panel-soft) !important;
                    color: var(--text) !important;
                    padding: 2px 6px; 
                    border-radius: var(--r-sm); 
                    font-family: var(--dfx-font-mono, {mono_font});
                    font-size: {code_font_size}px;
                }}
                hr {{ border: none; border-top: 1px solid var(--border); margin: 14px 0; }}

                /* 优化：移除首尾元素的边距，彻底消除多余空白 */
                .tcard__body > :first-child {{ margin-top: 0 !important; }}
                .tcard__body > :last-child {{ margin-bottom: 0 !important; }}
                /* v2：block wrapper 是直系子节点，真实内容块在其内层 —— 首末块
                   margin 归零需穿透 wrapper（旧路径无 wrapper，不受影响） */
                .tcard__body > [data-block-wrapper]:first-child > :first-child {{ margin-top: 0 !important; }}
                .tcard__body > [data-block-wrapper]:last-child > :last-child {{ margin-bottom: 0 !important; }}
                /* v2 流式纯文本尾态：活动块新增文本以纯文本节点追加（不跑 markdown），
                   pre-wrap 保住换行与缩进，视觉上等同正文段落 */
                .tcard__body .v2-live-text {{
                    white-space: pre-wrap;
                    word-break: break-word;
                    margin: 0;
                    color: var(--text);
                    line-height: 1.65;
                }}
                /* 独立 reasoning 块和正文中的思考标签使用同一个限高预览窗口。 */
                .tcard__body .think-streaming-live,
                .tcard__tools .think-streaming-live,
                .tcard__body .v2-live-text.think-compact,
                .tcard__tools .v2-live-text.think-compact {{
                    white-space: pre-wrap;
                    word-break: break-word;
                    margin: 0;
                    /* 原先 padding:0，文字直接贴到面板左右边缘，与上下工具行/思考行
                       的 10px 内边距对不上。取与内容行同规格的 4px 10px。 */
                    padding: 4px 10px;
                    color: var(--text-secondary);
                    /* 无底色：思考预览不再铺灰底条，分区交给左侧竖线。 */
                    background: transparent;
                    border-radius: 4px;
                    font-family: var(--dfx-font-family, '{font_family}', sans-serif);
                    font-size: {code_font_size}px;
                    font-style: italic;
                    line-height: 1.6;
                    max-height: 96px;
                    overflow-y: hidden;
                    overflow-x: hidden;
                    -webkit-mask-image: linear-gradient(180deg, transparent 0, #000 30%);
                    mask-image: linear-gradient(180deg, transparent 0, #000 30%);
                }}
                /* 分组内的流式思考正文：文字与组内各行同一竖线
                   （行 padding 10px + 图标槽 22px + 槽到文字 6px = 38px）。
                   必须带 .tcard__body / .tcard__tools 前缀：上方基础规则是
                   (1,2,0)，纯 class 选择器（0,3,0）特异性不够会被压过。
                   图标用 ::before 绝对定位，不进文本流 —— 流式期 JS 会持续
                   `tailNode.appendData()`，插入子元素会打断纯文本追加。 */
                .tcard__body .dfx-group-items .think-streaming-live,
                .tcard__tools .dfx-group-items .think-streaming-live,
                .tcard__body .dfx-group-items .v2-live-text.think-compact,
                .tcard__tools .dfx-group-items .v2-live-text.think-compact {{
                    position: relative;
                    padding-left: 38px;
                }}
                .tcard__body .dfx-group-items .think-streaming-live::before,
                .tcard__tools .dfx-group-items .think-streaming-live::before,
                .tcard__body .dfx-group-items .v2-live-text.think-compact::before,
                .tcard__tools .dfx-group-items .v2-live-text.think-compact::before {{
                    content: '';
                    position: absolute;
                    left: 14px;
                    top: 50%;
                    width: {scale_icon_size(14)}px;
                    height: {scale_icon_size(14)}px;
                    margin-top: {-scale_icon_size(14) // 2}px;
                    background: var(--dfx-icon-think) center / contain no-repeat;
                    pointer-events: none;
                }}
                /* v2 前缀切片产物：已闭合段落的 markdown 正式渲染结果。
                   与相邻的 .v2-live-text 之间要留出正常段落间距（tail 是续写段落） */
                .tcard__body .v2-live-part {{ display: block; }}
                .tcard__body .v2-live-part > :first-child {{ margin-top: 0; }}
                .tcard__body .v2-live-part + .v2-live-text {{ margin-top: 8px; }}
                /* 尾部行内渲染产物：结构由 HTML 自带，不需要 pre-wrap 保留空白 */
                .tcard__body .v2-live-text.v2-live-html {{
                    white-space: normal;
                }}
                .tcard__body .v2-live-text.v2-live-html > :first-child {{ margin-top: 0; }}
                .tcard__body .v2-live-text.v2-live-html > :last-child {{ margin-bottom: 0; }}
                /* 解决 Chromium 滚动容器 padding-bottom 不生效的 bug */
                .tcard__body::after {{
                    content: '';
                    display: block;
                    height: 5px;
                }}

                /* 优化：紧凑的段落间距 */
                p {{ margin: 8px 0; }}

                /* ── 原生 <table> 样式（保留 display:table，自动拉伸填满） ── */
                table:not(.code-table):not(.layout-table) {{
                    width: 100%;
                    border-collapse: collapse;
                    margin: 10px 0;
                    background: transparent;
                    border: 1px solid var(--border);
                    border-radius: var(--r-md);
                    overflow: hidden;
                    font-family: var(--dfx-font-family, '{font_family}', sans-serif);
                    font-size: {body_font_size}px;
                }}
                table:not(.code-table):not(.layout-table) th {{
                    /* 原为硬编码 rgba(255,255,255,0.04)：浅色主题下白叠白，表头
                       与表体完全无分界。改用主题感知的 --row-header。 */
                    background: var(--row-header);
                    padding: 8px 12px;
                    text-align: left;
                    font-weight: 600;
                    color: var(--text) !important;
                    border-bottom: 1px solid var(--border-strong);
                }}
                table:not(.code-table):not(.layout-table) td {{
                    padding: 8px 12px;
                    border-bottom: 1px solid var(--border);
                    color: var(--text-secondary) !important;
                }}
                /* 原为硬编码白色叠加，浅色主题不可见 → 改用已定义的语义变量 */
                table:not(.code-table):not(.layout-table) tr:nth-child(even) {{ background: var(--row-alt); }}
                table:not(.code-table):not(.layout-table) tr:hover {{ background: var(--row-hover); }}
                /* 表体行 hover 时文字提亮，增强可扫描性 */
                table:not(.code-table):not(.layout-table) tr:hover td {{ color: var(--text) !important; }}

                /* ── 表格滚动容器（JS 在 updateContent 中自动包裹每个 <table>） ── */
                .table-scroll-wrapper {{
                    overflow-x: auto;
                    overflow-y: hidden;
                    margin: 10px 0;
                    border: 1px solid var(--border);
                    border-radius: var(--r-md);
                }}
                .table-scroll-wrapper::-webkit-scrollbar {{
                    height: 8px;
                }}
                .table-scroll-wrapper::-webkit-scrollbar-thumb {{
                    background: var(--border);
                    border-radius: var(--r-xs);
                }}
                .table-scroll-wrapper::-webkit-scrollbar-thumb:hover {{
                    background: var(--border-strong);
                }}
                .table-scroll-wrapper::-webkit-scrollbar-track {{
                    background: transparent;
                }}
                .table-scroll-wrapper > table {{
                    width: 100%;
                    border-collapse: collapse;
                    background: transparent;
                    font-family: var(--dfx-font-family, '{font_family}', sans-serif);
                    font-size: {body_font_size}px;
                    margin: 0;
                    border: none !important;
                    border-radius: 0 !important;
                }}
                .table-scroll-wrapper > table th,
                .table-scroll-wrapper > table td {{
                    white-space: normal;
                    word-break: break-word;
                }}
                /* 继承 wrapper 内部表格的行样式 */
                .table-scroll-wrapper > table th {{
                    /* 与上方 table th 同步：改用主题感知变量，修复浅色主题白叠白 */
                    background: var(--row-header);
                    padding: 8px 12px;
                    text-align: left;
                    font-weight: 600;
                    color: var(--text) !important;
                    border-bottom: 1px solid var(--border-strong);
                }}
                .table-scroll-wrapper > table td {{
                    padding: 8px 12px;
                    border-bottom: 1px solid var(--border);
                    color: var(--text-secondary) !important;
                    max-height: 3.8em;
                    overflow-y: auto;
                    vertical-align: top;
                }}
                .table-scroll-wrapper > table tr:nth-child(even) {{ background: var(--row-alt); }}
                .table-scroll-wrapper > table tr:hover {{ background: var(--row-hover); }}

                .context-tag {{
                    display: inline-block;
                    padding: 2px 8px;
                    margin: 0 2px;
                    border: 1px solid transparent;
                    border-radius: 999px;
                    font-size: {tag_font_size}px;
                    font-weight: {400 if self._light_skeleton else 700};
                    cursor: pointer;
                    transition: 0.18s ease;
                    vertical-align: middle;
                }}
                {"".join(tag_css)}
                /* SVG 图形节点（<g> / <rect> / <circle> …）复用 .context-tag
                   点击链。SVG 不支持 background / border，悬停反馈只能用
                   opacity —— 没有它用户看不出图节点可点。 */
                svg .context-tag {{
                    cursor: pointer;
                }}
                svg .context-tag:hover {{
                    opacity: 0.78;
                }}

                /* 追问区块：正文里的 <ask> 由 _inject_context_links 摘除去重后，
                   统一渲染在文末。整行 hover 点亮 + 右侧「发送」提示，弱化原来
                   高饱和红胶囊的存在感。 */
                .ask-suggest {{
                    margin: 16px 0 2px;
                    padding-top: 12px;
                    border-top: 1px solid var(--border);
                }}
                .ask-suggest-title {{
                    display: flex;
                    align-items: center;
                    gap: 6px;
                    margin-bottom: 8px;
                    font-size: {small_font_size}px;
                    font-weight: 600;
                    color: var(--text-muted);
                }}
                .ask-suggest-dot {{
                    width: 6px;
                    height: 6px;
                    border-radius: 50%;
                    background: var(--accent);
                    flex: none;
                }}
                .ask-suggest-list {{
                    display: flex;
                    flex-direction: column;
                    gap: 2px;
                }}
                .ask-suggest .context-tag {{
                    display: flex;
                    align-items: center;
                    justify-content: space-between;
                    gap: 10px;
                    padding: 6px 10px;
                    margin: 0;
                    border: 1px solid transparent;
                    border-radius: 8px;
                    background: transparent;
                    color: var(--text-secondary);
                    font-weight: 400;
                    transition: 0.18s ease;
                }}
                .ask-suggest .context-tag::after {{
                    content: "发送 ›";
                    flex: none;
                    font-size: {tiny_font_size}px;
                    color: var(--accent-text);
                    opacity: 0;
                    transform: translateX(-4px);
                    transition: 0.18s ease;
                }}
                .ask-suggest .context-tag:hover {{
                    background: var(--accent-soft);
                    border-color: var(--accent-border-weak);
                    color: var(--accent-text);
                }}
                .ask-suggest .context-tag:hover::after {{
                    opacity: 1;
                    transform: translateX(0);
                }}

                /* session 历史会话标签样式（胶囊按内容宽度自然展开） */
                .session-tag {{
                    background: var(--accent-soft);
                    border-color: var(--accent-border-weak);
                    color: var(--accent-text);
                    margin: 4px 6px 4px 0;
                    max-width: 100%;
                }}
                .session-tag:hover {{
                    background: var(--accent-soft-strong);
                    border-color: var(--accent);
                }}
                /* session 时间显示在标题下方 */
                .session-tag .session-time {{
                    display: block;
                    font-size: {tiny_font_size}px;
                    font-weight: normal;
                    opacity: 0.6;
                    margin-top: 4px;
                    color: var(--accent-text);
                }}

                /* 欢迎页：载入区域与引用按钮共用边框，各自处理点击。 */
                #welcome-sessions-root {{
                    max-width: 900px;
                    margin: 0 auto;
                }}
                .welcome-sessions-intro, .welcome-sessions-head, .welcome-sessions-heading,
                .welcome-sessions-tools, .welcome-seg {{
                    display: flex;
                    align-items: center;
                }}
                .welcome-sessions-intro {{
                    justify-content: space-between;
                    flex-wrap: wrap;
                    gap: 12px;
                    margin-bottom: 20px;
                }}
                .welcome-sessions-title {{
                    font-size: {intro_font_size}px;
                    font-weight: 500;
                    line-height: 1.35;
                    color: var(--text);
                }}
                .welcome-session-search {{
                    width: 184px;
                    max-width: 100%;
                    box-sizing: border-box;
                    padding: 6px 10px;
                    border: 1px solid var(--border);
                    border-radius: 6px;
                    background: var(--panel-elevated);
                    color: var(--text);
                    font: inherit;
                    font-size: {tag_font_size}px;
                }}
                .welcome-session-search::placeholder {{ color: var(--text-muted); }}
                .welcome-sessions-head {{
                    justify-content: space-between;
                    gap: 8px 14px;
                    flex-wrap: wrap;
                    margin-bottom: 10px;
                }}
                .welcome-sessions-section-title {{
                    font-size: {body_font_size}px;
                    font-weight: 500;
                    color: var(--text-secondary);
                }}
                .welcome-sessions-tools {{
                    margin-left: auto;
                    max-width: 100%;
                    flex-wrap: wrap;
                    justify-content: flex-end;
                }}
                .welcome-sort-input {{
                    position: absolute;
                    width: 1px;
                    height: 1px;
                    opacity: 0;
                }}
                .welcome-seg-item, .welcome-sessions-more.context-tag {{
                    margin: 0;
                    padding: 4px 0;
                    border: 0;
                    border-bottom: 1px solid transparent;
                    border-radius: 0;
                    background: transparent;
                    color: var(--text-muted);
                    font-size: {tag_font_size}px;
                    font-weight: 400;
                    white-space: nowrap;
                    cursor: pointer;
                }}
                .welcome-seg {{ column-gap: 1em; }}
                .welcome-sessions-heading .welcome-sessions-more {{
                    display: inline-flex;
                    align-items: center;
                    margin-left: 0;
                    padding: 4px 7px;
                    border: 0;
                    border-radius: 5px;
                    font-family: inherit;
                }}
                /* 无分区标题时按钮就是行首元素，相邻选择器只在搜索态补间距。 */
                .welcome-sessions-section-title + .welcome-sessions-more {{ margin-left: .8em; }}
                .welcome-more-collapse {{ display: none; }}
                .welcome-history-open .welcome-more-expand {{ display: none; }}
                .welcome-history-open .welcome-more-collapse {{ display: inline; }}
                .welcome-panel-icon {{ width: 1.1em; height: 1.1em; }}
                .welcome-history-open .welcome-sessions-more.context-tag {{
                    color: var(--accent-text);
                    background: var(--panel-elevated);
                    box-shadow: inset 0 0 0 1px var(--accent-border-weak);
                }}
                .welcome-seg-item:hover, .welcome-sessions-more.context-tag:hover {{ color: var(--text); }}
                #welcome-sort-recent:checked ~ .welcome-sessions-head label[for="welcome-sort-recent"],
                #welcome-sort-top:checked ~ .welcome-sessions-head label[for="welcome-sort-top"] {{
                    color: var(--text);
                    border-bottom-color: currentColor;
                }}
                #welcome-sort-recent:focus-visible ~ .welcome-sessions-head label[for="welcome-sort-recent"],
                #welcome-sort-top:focus-visible ~ .welcome-sessions-head label[for="welcome-sort-top"],
                #welcome-sessions-root .context-tag:focus-visible,
                .welcome-session-search:not(.pointer-focus):focus-visible {{
                    outline: 2px solid var(--accent);
                    outline-offset: 1px;
                }}
                #welcome-sessions-root .welcome-session-card:focus.pointer-focus,
                #welcome-sessions-root .welcome-hero:focus.pointer-focus {{
                    outline: none;
                }}
                .welcome-session-list {{
                    display: grid;
                    grid-template-columns: repeat(2, minmax(0, 1fr));
                    gap: 8px 10px;
                }}
                #welcome-sort-recent:checked ~ .welcome-session-list[data-sort="top"],
                #welcome-sort-top:checked ~ .welcome-session-list[data-sort="recent"] {{ display: none; }}
                .welcome-session-entry, .welcome-hero-entry {{
                    display: flex;
                    align-items: center;
                    min-width: 0;
                    padding-right: 8px;
                }}
                .welcome-session-entry {{
                    border: 1px solid var(--border);
                    border-radius: 8px;
                    background: var(--panel-elevated);
                }}
                .welcome-session-entry:hover {{ border-color: var(--text-muted); }}
                .welcome-session-card.context-tag, .welcome-hero.context-tag {{
                    display: flex;
                    align-items: center;
                    align-self: stretch;
                    flex: 1;
                    min-width: 0;
                    gap: 10px;
                    margin: 0;
                    padding: 11px 12px;
                    border: 0;
                    border-radius: 7px;
                    background: transparent;
                    color: var(--text);
                    font-weight: 400;
                }}
                .welcome-session-icon {{
                    display: grid;
                    place-items: center;
                    width: 29px;
                    height: 29px;
                    flex: none;
                    border-radius: 7px;
                    background: var(--panel-soft);
                    color: var(--text-secondary);
                }}
                .welcome-session-glyph {{ width: 15px; height: 15px; }}
                .welcome-session-body, .welcome-hero-info {{ flex: 1; min-width: 0; }}
                .welcome-session-title, .welcome-hero-title, .welcome-session-meta {{
                    display: block;
                    overflow: hidden;
                    white-space: nowrap;
                    text-overflow: ellipsis;
                }}
                .welcome-session-title, .welcome-hero-title {{
                    font-size: {body_font_size}px;
                    line-height: 1.5;
                    color: var(--text);
                }}
                .welcome-session-meta, .welcome-hero-meta, .welcome-hero-kicker {{
                    font-size: {small_font_size}px;
                    color: var(--text-muted);
                    line-height: 1.5;
                }}
                .welcome-session-meta, .welcome-hero-meta {{ margin-top: 3px; }}
                .welcome-session-quote.context-tag, .welcome-hero-quote.context-tag {{
                    flex: none;
                    margin: 0;
                    padding: 5px 7px;
                    border: 0;
                    border-radius: 4px;
                    background: transparent;
                    color: var(--text-secondary);
                    font: inherit;
                    font-size: {tag_font_size}px;
                    opacity: 0;
                    transition: opacity 0.15s ease;
                }}
                .welcome-session-entry:hover .welcome-session-quote.context-tag,
                .welcome-hero-entry:hover .welcome-hero-quote.context-tag,
                .welcome-session-quote.context-tag:focus,
                .welcome-hero-quote.context-tag:focus {{
                    opacity: 1;
                }}
                .welcome-session-quote.context-tag:hover, .welcome-hero-quote.context-tag:hover {{
                    background: var(--row-hover);
                    color: var(--text);
                }}
                .welcome-hero-entry {{
                    margin-top: 16px;
                    border-left: 2px solid var(--accent-border-weak);
                    background: var(--panel-soft);
                }}
                .welcome-hero-main, .welcome-hero-meta {{
                    display: flex;
                    align-items: center;
                    min-width: 0;
                }}
                .welcome-hero-main {{ flex: 1; gap: 12px; }}
                .welcome-hero-meta {{ gap: 5px; }}
                .welcome-hero-meta-icon {{ display: inline-flex; }}
                .welcome-hero-meta-glyph {{ width: 12px; height: 12px; }}
                .welcome-hero-meta-lead {{
                    max-width: 50%;
                    white-space: nowrap;
                    overflow: hidden;
                    text-overflow: ellipsis;
                }}
                .welcome-hero-continue {{
                    display: inline-block;
                    padding: 5px 9px;
                    border-radius: 5px;
                    background: var(--accent);
                    color: var(--accent-on);
                    white-space: nowrap;
                    font-size: {tag_font_size}px;
                }}
                .welcome-hero-continue-arrow {{ margin-left: 4px; }}
                .welcome-session-empty {{
                    grid-column: 1 / -1;
                    padding: 14px 0;
                    color: var(--text-muted);
                    font-size: {tag_font_size}px;
                }}
                @media (max-width: 540px) {{
                    .welcome-session-list {{ grid-template-columns: minmax(0, 1fr); }}
                }}
                @media (max-width: 360px) {{
                    .welcome-session-search {{ width: 100%; }}
                    .welcome-hero-main {{ flex-direction: column; align-items: stretch; gap: 6px; }}
                }}
                .welcome-empty {{
                    opacity: 0.55;
                    font-size: {tag_font_size}px;
                    padding: 8px 0;
                }}

                /* 代码块通用样式 */
                .code-table {{ width: 100%; border-collapse: collapse; }}
                .code-table td {{ padding: 0; vertical-align: top; }}
                .lineno {{ width: 32px; text-align: right; padding-right: 8px !important; color: #606060; border-right: 1px solid #404040; user-select: none; font-size: {
        small_font_size
    }px; line-height: 1.5; }}
                /* 优化后的代码块布局：行号固定，代码可横向滚动 */
                .code-container {{
                    display: flex;
                    overflow-x: auto;
                    overflow-y: hidden;
                    background: transparent;
                    font-family: var(--dfx-font-mono, {mono_font});
                    font-size: {code_font_size}px;
                    line-height: 1.5;
                    padding: 0 10px 8px 0;
                    margin: 0;
                }}
                .line-numbers {{
                    flex: 0 0 auto;
                    text-align: right;
                    padding-right: 12px;
                    color: var(--text-muted);
                    border-right: 1px solid var(--code-border);
                    user-select: none; /* 关键：禁止复制行号 */
                    white-space: pre;
                    min-width: 32px;
                    overflow: hidden;
                }}
                .code-content {{
                    flex: 1;
                    overflow-x: auto;
                    overflow-y: hidden;
                    padding-left: 12px;
                }}
                .code-content pre {{
                    margin: 0 !important;
                    white-space: pre;
                    word-wrap: normal;
                    overflow: visible;
                    background: transparent !important;
                    font-family: var(--dfx-font-mono, {mono_font}) !important;
                    font-size: {code_font_size}px !important;
                    line-height: 1.5 !important;
                }}
                .code-line {{ padding-left: 12px !important; white-space: pre; font-family: var(--dfx-font-mono, {
        mono_font
    }); }}

                /* Pygments 高亮主题（class 化，noclasses=False）：内容 HTML 只带
                   span class，颜色全由独立的 #hl-css 样式块决定（在本块之后）。
                   主题切换只替换那段 CSS，无需重跑 markdown + 高亮。 */

                :root {{ {icon_variables("#596779")} }}
                :root.chart-dark {{ {icon_variables("#aebaca")} }}
                .ci {{
                    display: inline-block;
                    width: 22px;
                    height: 22px;
                    background: transparent center / contain no-repeat;
                    pointer-events: none;
                }}
                .ci-save {{ background-image: var(--dfx-icon-save); }}
                .ci-copy {{ background-image: var(--dfx-icon-copy); }}
                .ci-max {{ background-image: var(--dfx-icon-max); }}
                .ci-think {{
                    background-image: var(--dfx-icon-think);
                    vertical-align: middle;
                }}

                /* 代码工具按钮 hover：原为硬编码白色叠加，浅色主题下几乎不可见。
                   改为按主题取反色叠加，保证两种主题下都有明确反馈。 */
                .code-btn:hover {{
                    background: {"rgba(15, 23, 42, 0.08)" if _is_light_diff else "rgba(255,255,255,0.08)"} !important;
                }}

                .cm-collapsible {{
                    overflow: hidden;
                    /* 每个工具块都创建 GPU layer 会让长工具序列占用大量显存，
                       这里用布局/绘制隔离替代逐块合成层，展开大结果更稳定。 */
                    contain: layout paint style;
                }}
                .cm-collapsible__summary {{
                    width: 100%;
                    display: flex;
                    align-items: center;
                    gap: 6px;
                    background: transparent;
                    border: none;
                    text-align: left;
                    cursor: pointer;
                    outline: none;
                    -webkit-tap-highlight-color: transparent;
                }}
                .cm-collapsible__summary:focus {{
                    box-shadow: inset 0 0 0 1px rgba(102, 198, 255, 0.28);
                }}
                /* 工具卡里的文件地址：点击→系统程序打开。默认不加装饰（虚下划线
                   在密集工具卡里太吵）；hover 变主题强调色 + 实线下划线，与正文
                   链接（a）同色系，可点语义直接。 */
                .tool-path-link {{
                    cursor: pointer;
                    text-decoration: none;
                }}
                .tool-path-link:hover {{
                    color: var(--accent);
                    text-decoration: underline;
                }}
                .cm-collapsible__chevron {{
                    flex: 0 0 auto;
                    width: 6px;
                    height: 6px;
                    border-right: 1.5px solid currentColor;
                    border-bottom: 1.5px solid currentColor;
                    transform: rotate(45deg);
                    transform-origin: center;
                    transition: transform 180ms ease;
                    margin-left: 2px;
                    opacity: 0.85;
                }}
                .cm-collapsible[data-expanded="true"] .cm-collapsible__chevron {{
                    transform: rotate(225deg);
                }}
                .cm-collapsible__body {{
                    height: 0;
                    opacity: 0;
                    overflow: hidden;
                    /* height 不可合成，will-change: height 只会提示起层、每帧重绘整层；
                       动画期间 height 由 JS 逐帧写，只有 opacity 真正走合成。 */
                    will-change: opacity;
                    transition: height 250ms cubic-bezier(0.4, 0, 0.2, 1), opacity 200ms ease;
                }}
                .cm-collapsible[data-expanded="true"] .cm-collapsible__body {{
                    opacity: 1;
                }}

                .think-block {{
                    margin: 4px 0;
                    /* 无底色：左侧竖线承担分区，与工具块左对齐（用户要求）。 */
                    background: transparent;
                }}
                .think-compact {{
                    background: transparent;
                }}
                .think-compact[data-block-key] {{
                    display: flex;
                    align-items: flex-start;
                    box-sizing: border-box;
                    /* 预览行是整行条：背景铺满可用宽度，不随文字长短收缩 */
                    width: 100%;
                    max-width: 100%;
                    margin: 2px 0;
                    /* 与 .tool-block__summary 同度量：padding 4px 10px + 22px 图标框 +
                       22px 行高 → 行高 30px，图标右缘到文字 6px，文字左缘与工具行同一竖线。
                       */
                    padding: 4px 10px;
                    color: var(--text-secondary);
                    font-family: var(--dfx-font-family);
                    font-size: {tag_font_size}px;
                    line-height: 22px;
                }}
                /* 固定宽图标框：图标无论多大都占同一格，文字左缘才稳定在同一竖线。
                   14px 图标居中在 22px 框内，与工具行 18px 图标同框宽。 */
                .think-compact__icon {{
                    flex: 0 0 22px;
                    width: 22px;
                    height: 22px;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                }}
                .think-compact__icon > .ci-think {{
                    flex: none;
                }}
                /* 历史 DOM 兜底：旧渲染没有 .think-compact__icon 包裹，
                   图标是直系子节点，仍按旧规则贴首行（重渲染后走上面的框）。 */
                .think-compact > .ci-think {{
                    flex: none;
                    margin-top: calc(0.5em - {scale_icon_size(14) / 2}px);
                }}
                .think-preview-text {{
                    display: -webkit-box;
                    -webkit-box-orient: vertical;
                    -webkit-line-clamp: 2;
                    flex: 1 1 auto;
                    min-width: 0;
                    margin-left: 6px;
                    overflow: hidden;
                    white-space: normal;
                    overflow-wrap: anywhere;
                }}
                .think-block__summary {{
                    padding: 5px 10px;
                    color: var(--text-secondary);
                    font-weight: 600;
                }}
                /* 静态预览使用主题辅助文字色。 */
                .tool-streaming-preview {{
                    color: var(--text-secondary);
                }}
                .think-content {{
                    /* 右 4px = 10px - 6px 滚动轨道：轨道常驻后内容宽度稳定，右侧视觉边距与左对称 */
                    padding: 8px 4px 8px 10px;
                    border-top: 1px solid var(--border);
                    background: transparent;
                    color: var(--text-secondary) !important;
                    font-style: italic;
                    font-size: {code_font_size + 2}px;
                    font-family: var(--dfx-font-family, '{font_family}', sans-serif);
                    line-height: 1.6;
                    max-height: 500px;
                    overflow-y: scroll;
                    /* 🐛 修复（偶发横向滚动条）：CSS 规范规定一轴非 visible 时另一轴 visible
                       会被自动计算为 auto，未显式声明会导致内部 .code-container / .table-scroll-wrapper
                       等 overflow-x:auto 的子容器在内容超宽时撑出整个折叠框的横向滚动条 */
                    overflow-x: hidden;
                    transition: opacity 200ms ease;
                }}
                /* 思考内容加载骨架屏动画
                   原为硬编码白色渐变：浅色主题下白叠白，骨架屏完全看不见
                   （用户会误以为内容没加载）。改为按主题选择反色叠加。 */
                .think-content.loading {{
                    background-image: linear-gradient(
                        90deg,
                        {"rgba(15, 23, 42, 0.03)" if _is_light_diff else "rgba(255, 255, 255, 0.02)"} 25%,
                        {"rgba(15, 23, 42, 0.07)" if _is_light_diff else "rgba(255, 255, 255, 0.05)"} 50%,
                        {"rgba(15, 23, 42, 0.03)" if _is_light_diff else "rgba(255, 255, 255, 0.02)"} 75%
                    );
                    background-size: 200% 100%;
                    animation: think-shimmer 1.5s ease-in-out infinite;
                }}
                @keyframes think-shimmer {{
                    0% {{ background-position: 200% 0; }}
                    100% {{ background-position: -200% 0; }}
                }}
                /* 思考流式预览 — 默认静态色 */
                .think-streaming-preview {{
                    position: relative;
                    color: var(--text-secondary);
                }}
                /* 流式状态：::after 伪元素叠加流动光效，不触碰文字层 */
                .think-block[data-streaming="true"] .think-streaming-preview::after {{
                    content: '';
                    position: absolute;
                    inset: 0;
                    pointer-events: none;
                    background: linear-gradient(
                        90deg,
                        transparent 0%,
                        rgba(255, 200, 50, 0.05) 45%,
                        rgba(255, 200, 50, 0.10) 50%,
                        rgba(255, 200, 50, 0.05) 55%,
                        transparent 100%
                    );
                    background-size: 250% 100%;
                    animation: think-shimmer 3s ease-in-out infinite;
                }}
                /* 思考中蛇形爬行动画 */
                .think-block .think-block__summary {{
                    transition: background-color 220ms ease;
                }}
                /* 流式思考中的标题底色：原为硬编码白色叠加，浅色主题下不可见
                   （用户感知不到"思考中"的状态反馈）。改为主题感知反色叠加。 */
                .think-block[data-streaming="true"] .think-block__summary {{
                    background: {"rgba(15, 23, 42, 0.05)" if _is_light_diff else "rgba(255, 255, 255, 0.04)"};
                }}
                .tool-streaming-preview {{ position: relative; }}
                body[data-tool-activity] .tool-streaming-preview {{
                    --sweep-violet: color-mix(in srgb, {TOOL_SWEEP_VIOLET} 72%, var(--text));
                    --sweep-cyan: color-mix(in srgb, {TOOL_SWEEP_CYAN} 72%, var(--text));
                    --sweep-core: color-mix(in srgb, {TOOL_SWEEP_CYAN} 14%, var(--text));
                    color: color-mix(in srgb, var(--text-secondary) 65%, transparent);
                }}
                .tool-block[data-just-completed] :is(.tool-preview-incoming,.tool-result-title[data-changed],
                    .tool-diff-stats,.tool-block__body) {{
                    animation: tool-result-appear {TOOL_RESULT_APPEAR_MS}ms ease-out backwards;
                }}
                .tool-block[data-just-completed] .tool-status-badge {{
                    animation: tool-badge-appear 280ms ease-out backwards;
                }}
                [data-freeze-collapse] :is(.cm-collapsible,.think-block,.tool-block,.think-streaming,.tool-streaming-block,.think-compact),
                [data-freeze-collapse] :is(.cm-collapsible,.think-block,.tool-block,.think-streaming,.tool-streaming-block,.think-compact) * {{
                    transition: none !important;
                }}
                .tool-image-preview {{
                    display: block; max-width: min(178px, 100%); padding: 0; background: transparent;
                    border: 1px solid var(--border); border-radius: 8px; cursor: zoom-in;
                }}
                .tool-image-preview:hover, .tool-image-preview:focus-visible {{
                    outline: 2px solid var(--accent); outline-offset: 1px;
                }}
                .tool-result-preview {{ position: relative; }}
                .tool-preview-incoming {{ display: inline-block; max-width: 100%; overflow: hidden; text-overflow: ellipsis; vertical-align: top; }}
                .tool-preview-outgoing {{
                    position: absolute; inset: 0; overflow: hidden; text-overflow: ellipsis;
                    pointer-events: none; user-select: none;
                    animation: tool-preview-depart 200ms ease-out both;
                }}
                .tool-preview-outgoing::after {{ content: attr(data-text); }}
                @keyframes tool-preview-depart {{
                    from {{ opacity: 0.65; }}
                    to {{ opacity: 0; }}
                }}
                @media (prefers-reduced-motion: reduce) {{
                    .tool-block[data-just-completed] * {{ animation: none !important; }}
                }}
                @keyframes tool-result-appear {{
                    from {{ opacity: 0.45; transform: translateY(2px); }}
                    to {{ opacity: 1; transform: translateY(0); }}
                }}
                @keyframes tool-badge-appear {{
                    from {{ opacity: 0; transform: scale(0.55); }}
                    to {{ opacity: 1; transform: scale(1); }}
                }}
                .tool-sweep-band {{ display: none; }}
                body[data-tool-activity] .tool-sweep-band {{
                    display: block;
                    position: absolute;
                    inset: 0;
                    pointer-events: none;
                    user-select: none;
                    color: var(--text);
                    overflow: hidden;
                    text-overflow: inherit;
                    clip-path: inset(0 100% 0 0);
                    animation: tool-preview-sweep {TOOL_SWEEP_PERIOD_MS}ms linear infinite;
                    animation-delay: var(--tool-sweep-delay, {TOOL_SWEEP_DELAY_MS}ms);
                }}
                .tool-sweep-band::after {{ content: attr(data-text); }}
                @keyframes tool-preview-sweep {{
                    0% {{
                        clip-path: inset(0 calc(125% - var(--end)) 0 calc(-25% + var(--start)));
                        animation-timing-function: steps(48, end);
                    }}
                    {100 * TOOL_SWEEP_MS / TOOL_SWEEP_PERIOD_MS:.4f}%, 100% {{
                        clip-path: inset(0 calc(-50% - var(--end)) 0 calc(150% + var(--start)));
                    }}
                }}
                @media (prefers-reduced-motion: reduce) {{
                    body[data-tool-activity] .tool-streaming-preview {{ color: var(--text-secondary); }}
                    body[data-tool-activity] .tool-sweep-band {{ display: none; animation: none; }}
                }}

                .tool-block {{
                    margin: 4px 0;
                    background: transparent;
                    border: none;
                    border-radius: 6px;
                    box-shadow: none;
                    contain: layout paint;
                }}
                .tool-block[data-expanded="true"] {{
                    border: none;
                }}
                .tool-block[data-tool-success="false"] {{
                    border-left: 2px solid var(--danger);
                    border-radius: 0 7px 7px 0;
                }}
                .tool-block__summary {{
                    padding: 5px 10px;
                    color: var(--accent);
                    font-weight: 600;
                    font-size: {code_font_size}px;
                    font-family: var(--dfx-font-family, '{font_family}', sans-serif);
                    white-space: normal;
                    border-radius: 6px;
                    /* 完成块整行可点（展开/收起），但原先零 hover 反馈；
                       与 .think-block__summary 同口径加浅底，读不出可点语义时也不喧哗。 */
                    transition: background-color 160ms ease;
                }}
                .tool-block__summary:hover {{
                    background: {"rgba(15, 23, 42, 0.03)" if _is_light_diff else "rgba(255, 255, 255, 0.035)"};
                }}
                .tool-block[data-lazy-loading="1"] .tool-block__summary {{
                    cursor: progress;
                    opacity: 0.72;
                    background: {"rgba(15, 23, 42, 0.045)" if _is_light_diff else "rgba(255, 255, 255, 0.05)"};
                }}
                .tool-expanded-content {{
                    padding: 0 0 2px;
                    contain: content;
                    overflow: hidden;
                }}
                .tool-body-heading {{
                    display: flex;
                    align-items: center;
                    gap: 8px;
                    min-height: 26px;
                    padding: 5px 12px 3px;
                    color: var(--text-muted);
                    font-size: {small_font_size}px;
                    font-weight: 600;
                    letter-spacing: 0.02em;
                    text-transform: uppercase;
                }}
                .tool-body-heading::before {{
                    content: '';
                    width: 3px;
                    height: 14px;
                    border-radius: 999px;
                    background: var(--accent);
                    opacity: 0.7;
                }}
                .tool-body-heading__detail {{
                    color: var(--text-muted);
                    font-size: 0.92em;
                    font-weight: 500;
                    letter-spacing: 0;
                    text-transform: none;
                    font-variant-numeric: tabular-nums;
                }}
                @media (prefers-reduced-motion: reduce) {{
                    .cm-collapsible__body,
                    .cm-collapsible__chevron,
                    .tool-block__summary,
                    .tcard__tool-section > div[id="tool-content"] {{
                        transition-duration: 1ms !important;
                    }}
                    .tcard__tools > .tool-block:not([data-tool-call-id]):not([data-restored]),
                    .tcard__tools > .think-block:not([data-restored]),
                    .tcard__tools > .think-streaming:not([data-restored]) {{
                        animation: none !important;
                    }}
                }}
                /* 展开后的内容区不再补浅底：无底色 + 左侧竖线（参考 codex）。 */
                .tool-block[data-expanded="true"] > .cm-collapsible__body > .tool-expanded-content,
                .think-block[data-expanded="true"] > .cm-collapsible__body > .think-content {{
                    background: transparent;
                }}
                .tool-result-icon {{
                    position: relative;
                    display: inline-flex;
                    align-items: center;
                    justify-content: center;
                    width: 22px;
                    height: 22px;
                    flex: none;
                    align-self: flex-start;
                }}
                /* 工具图标与主题解耦（主题切换零重渲）：
                   单色图标只嵌深色版（纯白）一张 img.dfx-ti-mono，浅色主题用
                   invert(0.8) 把 white 变 #333333（0.2*255）——与 icons_light 同色；
                   多色图标 HTML 带深浅两张 <img>（当前主题在前），随 html.chart-dark
                   （_applyChartTheme 维护）切显隐。display 规则必须 !important：
                   上方 .tool-block img 系列规则带 display:inline 会压过普通规则。 */
                :root:not(.chart-dark) img.dfx-ti-mono {{ filter: invert(0.8); }}
                :root:not(.chart-dark) img.dfx-ti-dark {{ display: none !important; }}
                :root.chart-dark img.dfx-ti-light {{ display: none !important; }}
                .tool-result-labels {{
                    display: flex;
                    flex: 1 1 0%;
                    min-width: 0;
                    flex-wrap: wrap;
                    align-items: center;
                    gap: 2px 12px;
                    margin-left: 6px;
                }}
                .tool-result-labels > .tool-result-title {{
                    min-width: 0;
                    max-width: 100%;
                    white-space: normal;
                    overflow-wrap: anywhere;
                    line-height: 22px;
                }}
                .tool-result-meta {{
                    display: inline-flex;
                    align-items: center;
                    gap: 8px;
                    min-width: 0;
                    max-width: 100%;
                }}
                .tool-result-meta > .tool-result-preview {{ min-width: 0; }}
                /* 路径超长时从目录一端省略，文件名和增删数字仍可辨认。 */
                .tool-result-meta .tool-result-preview:has(.tool-path-link) {{ direction: rtl; }}
                .tool-result-meta .tool-path-link {{ direction: ltr; unicode-bidi: isolate; }}
                .tool-result-meta > .tool-diff-stats {{ flex: none; margin-left: 0; }}
                .tool-diff-stats {{
                    display: inline-flex;
                    align-items: center;
                    gap: 3px;
                    margin-left: 4px;
                    padding: 1px 6px;
                    border: 1px solid rgba(139, 148, 158, 0.2);
                    border-radius: 999px;
                    background: rgba(139, 148, 158, 0.08);
                    font-weight: 700;
                    white-space: nowrap;
                }}
                .tool-diff-stats__add {{
                    color: #3fb950;
                }}
                .tool-diff-stats__del {{
                    color: #ff7b72;
                }}
                .tool-diff-stats__sep {{
                    color: {"var(--text-muted)" if _is_light_diff else "#6e7681"};
                }}
                .tool-diff-inline {{
                    margin: 0;
                    background: {"var(--panel-soft)" if _is_light_diff else "rgba(13,17,23,0.40)"};
                    border: 1px solid {"var(--border)" if _is_light_diff else "rgba(48,54,61,0.25)"};
                    border-radius: 8px;
                    overflow: hidden;
                }}
                .tool-diff-inline__header {{
                    display: flex;
                    align-items: center;
                    gap: 8px;
                    min-width: 0;
                    padding: 4px 10px;
                    background: {"rgba(0,0,0,0.03)" if _is_light_diff else "rgba(22,27,34,0.40)"};
                    border-bottom: 1px solid {"var(--border)" if _is_light_diff else "rgba(48,54,61,0.25)"};
                    color: {"var(--text-secondary)" if _is_light_diff else "#8b949e"};
                    font-size: {small_font_size}px;
                    font-weight: 600;
                }}
                .tool-diff-inline__title {{
                    flex: 0 0 auto;
                    color: {"var(--text)" if _is_light_diff else "#d0d7de"};
                    letter-spacing: 0;
                }}
                .tool-diff-inline__file {{
                    flex: 1 1 auto;
                    min-width: 0;
                    overflow: hidden;
                    text-overflow: ellipsis;
                    white-space: nowrap;
                    color: {"var(--text-secondary)" if _is_light_diff else "#8b949e"};
                    font-weight: 500;
                }}
                .tool-diff-inline__summary {{
                    display: inline-flex;
                    align-items: center;
                    gap: 6px;
                    flex: 0 0 auto;
                    padding: 2px 7px;
                    border-radius: 999px;
                    /* 早先写死 rgba(13,17,23,.42)，浅色主题下是一枚深色药丸；与相邻规则一样按主题取色 */
                    background: {"rgba(0,0,0,0.04)" if _is_light_diff else "rgba(13,17,23,0.42)"};
                    border: 1px solid rgba(139, 148, 158, 0.18);
                    font-weight: 800;
                }}
                .tool-diff-inline__add {{
                    color: #56d364;
                }}
                .tool-diff-inline__del {{
                    color: #ff7b72;
                }}
                .tool-diff-inline__body {{
                    line-height: 1.55;
                    overflow-x: auto;
                }}
                .tool-diff-inline .diff-line {{
                    display: flex;
                    align-items: stretch;
                    min-height: 23px;
                    font-size: {tag_font_size}px;
                    line-height: 1.55;
                    border-bottom: 1px solid transparent;
                }}
                .tool-diff-inline .diff-ctx:hover {{
                    background: {"rgba(0,0,0,0.04)" if _is_light_diff else "rgba(255,255,255,0.035)"};
                }}
                .tool-diff-inline .diff-add:hover {{
                    background-color: {"rgba(63, 185, 80, 0.15)" if _is_light_diff else "rgba(63, 185, 80, 0.18)"};
                }}
                .tool-diff-inline .diff-del:hover {{
                    background-color: {"rgba(248, 81, 73, 0.15)" if _is_light_diff else "rgba(248, 81, 73, 0.18)"};
                }}
                .tool-diff-inline .line-num {{
                    flex: none;
                    min-width: 38px;
                    padding: 0 8px;
                    text-align: right;
                    color: {"var(--text-muted)" if _is_light_diff else "#6e7681"};
                    user-select: none;
                    font-size: {tag_font_size - 1}px;
                    box-sizing: border-box;
                    background: {"rgba(0,0,0,0.03)" if _is_light_diff else "rgba(13,17,23,0.18)"};
                    border-right: 1px solid {"var(--border)" if _is_light_diff else "rgba(139,148,158,0.16)"};
                }}
                .tool-diff-inline .line-sign {{
                    flex: none;
                    width: 20px;
                    text-align: center;
                    color: #6e7681;
                    user-select: none;
                    font-weight: 700;
                }}
                .tool-diff-inline .line-code {{
                    flex: 1;
                    padding: 0 10px;
                    white-space: pre-wrap;
                    min-width: 0;
                }}
                .tool-diff-inline .diff-add {{
                    background-color: rgba(63, 185, 80, 0.095);
                    box-shadow: inset 3px 0 0 rgba(63, 185, 80, 0.65);
                }}
                .tool-diff-inline .diff-add .line-sign {{
                    color: #56d364;
                }}
                .tool-diff-inline .diff-add .line-code {{
                    color: {"#1a7f37" if _is_light_diff else "#aff5b4"};
                }}
                .tool-diff-inline .diff-del {{
                    background-color: rgba(248, 81, 73, 0.095);
                    box-shadow: inset 3px 0 0 rgba(248, 81, 73, 0.62);
                }}
                .tool-diff-inline .diff-del .line-sign {{
                    color: #ff7b72;
                }}
                .tool-diff-inline .diff-del .line-code {{
                    color: {"#cf222e" if _is_light_diff else "#ffdcd7"};
                }}
                .tool-diff-inline .diff-ctx {{
                    color: {"var(--text-secondary)" if _is_light_diff else "#adbac7"};
                }}
                .tool-diff-inline .diff-hunk {{
                    color: {"var(--text)" if _is_light_diff else "#79c0ff"};
                    background: {"rgba(37, 99, 235, 0.06)" if _is_light_diff else "rgba(56, 139, 253, 0.075)"};
                }}
                .tool-diff-inline .diff-hunk .line-code {{
                    color: {"var(--text)" if _is_light_diff else "#79c0ff"};
                }}
                .tool-diff-inline .diff-file-header .line-code {{
                    color: {"var(--text)" if _is_light_diff else "#c9d1d9"};
                    font-weight: 600;
                }}
                .tool-diff-inline .diff-truncated {{
                    color: {"var(--text-muted)" if _is_light_diff else "#6e7681"};
                    background: {"rgba(0,0,0,0.03)" if _is_light_diff else "rgba(139, 148, 158, 0.055)"};
                }}
                .tool-diff-inline .diff-truncated .line-code {{
                    text-align: center;
                }}
                /* 空白上下文行（源文件空行）：折叠为紧凑空隙，避免单列模式下
                   段落差异之间出现 bulky 空行；连续空行只渲染一条。 */
                .tool-diff-inline .diff-line.diff-ctx-blank {{
                    min-height: 0;
                    height: 9px;
                }}
                .tool-diff-inline .diff-line.diff-ctx-blank .line-code {{
                    color: transparent;
                }}
                /* === 差异段：单列默认为"删除→新增"分组，双列(split-view)为配对行左右对照 === */
                .tool-diff-inline .diff-segment {{
                    display: block;
                }}
                /* 单列模式（默认）：所有删除先、所有新增后，连续堆叠 */
                .tool-diff-inline .diff-seg-col {{
                    display: block;
                }}
                .tool-diff-inline .diff-seg-col > .diff-line {{
                    border-bottom: 1px solid transparent;
                }}
                /* 配对行视图（双列模式用）：默认隐藏 */
                .tool-diff-inline .diff-seg-paired {{
                    display: none;
                }}
                /* 双列模式：隐藏单列视图，显示配对视图 */
                .tool-diff-inline.split-view .diff-seg-col {{
                    display: none;
                }}
                .tool-diff-inline.split-view .diff-seg-paired {{
                    display: block;
                }}
                /* 配对行：左右对照（始终 row，因为仅在 split-view 中出现） */
                .tool-diff-inline .diff-seg-row {{
                    display: flex;
                    flex-direction: row;
                    align-items: stretch;
                }}
                .tool-diff-inline .diff-seg-row > .diff-line {{
                    flex: 1 1 50%;
                    width: auto;
                    border-bottom: 1px solid transparent;
                }}
                /* 空栏占位（纯删/纯增段在双列模式中的空白占位列） */
                .tool-diff-inline .diff-seg-empty {{
                    display: flex;
                    background: transparent !important;
                    box-shadow: none !important;
                }}
                .tool-diff-inline .diff-seg-empty .line-code {{
                    color: transparent;
                }}

                /* 元信息行（文件头/hunk头/截断）：行号列与符号列隐形，避免空列割裂视觉 */
                .tool-diff-inline .diff-meta .line-num {{
                    background: transparent;
                    border-right-color: transparent;
                    min-width: 0;
                    padding: 0;
                }}
                .tool-diff-inline .diff-meta .line-sign {{
                    width: 0;
                }}
                .tool-diff-inline .word-add {{
                    background: rgba(63, 185, 80, 0.28);
                    border-radius: 3px;
                    box-shadow: inset 0 -1px 0 rgba(63, 185, 80, 0.65);
                }}
                .tool-diff-inline .word-del {{
                    background: rgba(248, 81, 73, 0.28);
                    border-radius: 3px;
                    box-shadow: inset 0 -1px 0 rgba(248, 81, 73, 0.65);
                }}
                .tool-params-section,
                .tool-result-section {{
                    padding: 0;
                }}
                .tool-section-label {{
                    color: var(--text-muted);
                    font-size: {small_font_size}px;
                    font-weight: 500;
                    padding: 8px 12px 4px;
                    text-transform: uppercase;
                    letter-spacing: 0.5px;
                }}
                .args-table {{
                    display: flex;
                    flex-direction: column;
                    gap: 0;
                    margin: 0;
                }}
                .args-row {{
                    display: flex;
                    align-items: flex-start;
                    padding: 6px 12px;
                    /* 参数行分隔线降到主题弱对比：原先 var(--border) 硬线在折叠区里
                       与围栏叠成多层表格感，读起来比内容本身重。 */
                    border-bottom: 1px solid {
        "rgba(15, 23, 42, 0.06)" if _is_light_diff else "rgba(255, 255, 255, 0.06)"
    };
                    font-size: {tag_font_size}px;
                }}
                .args-row:last-child {{
                    border-bottom: none;
                }}
                .args-row.empty {{
                    color: var(--text-muted);
                    font-style: italic;
                    padding: 8px 12px;
                }}
                .args-key {{
                    flex: 0 0 auto;
                    min-width: 80px;
                    max-width: 120px;
                    color: var(--text-secondary);
                    font-weight: 500;
                    margin-right: 12px;
                    word-break: break-word;
                }}
                .args-row.result-success {{
                    border-top: 1px solid {"rgba(34, 197, 94, 0.3)" if _is_light_diff else "rgba(95, 209, 140, 0.3)"};
                    background: {"rgba(34, 197, 94, 0.05)" if _is_light_diff else "rgba(95, 209, 140, 0.05)"};
                }}
                .args-row.result-fail {{
                    /* 早先写死 rgba(244,67,54,.3)，浅色主题下过艳；与 result-success 一样按主题取色 */
                    border-top: 1px solid {"rgba(220, 38, 38, 0.3)" if _is_light_diff else "rgba(248, 81, 73, 0.3)"};
                    background: {"rgba(220, 38, 38, 0.05)" if _is_light_diff else "rgba(248, 81, 73, 0.05)"};
                }}
                .args-value {{
                    flex: 1 1 auto;
                    color: var(--text);
                    word-break: break-all;
                    font-family: var(--dfx-font-mono, {mono_font});
                    font-size: {small_font_size}px;
                }}
                .result-content {{
                    /* 右 6px = 12px - 6px 滚动轨道：同 .think-content，右侧视觉边距与左对称 */
                    padding: 6px 6px 10px 12px;
                    color: var(--text);
                    font-size: {tag_font_size}px;
                    line-height: 1.5;
                    word-break: break-word;
                    font-family: var(--dfx-font-mono, {mono_font});
                    max-height: 400px;
                    overflow-y: scroll;
                    /* 🐛 修复（偶发横向滚动条）：显式 hidden 避免一轴非 visible
                       导致另一轴 visible 被自动计算为 auto 而撑出横向滚动条 */
                    overflow-x: hidden;
                }}
                .result-empty {{
                    padding: 6px 12px 10px;
                    color: var(--text-muted);
                    font-style: italic;
                    font-size: {tag_font_size}px;
                }}
                .tool-content {{
                    padding: 10px 12px;
                    border-top: 1px solid {"rgba(15, 23, 42, 0.06)" if _is_light_diff else "rgba(255, 255, 255, 0.06)"};
                    background: transparent;
                }}
                .tool-content pre {{
                    margin: 0;
                    color: #d8b68d;
                    font-size: {tag_font_size}px;
                    font-family: var(--dfx-font-mono, {mono_font});
                    white-space: pre-wrap;
                    word-break: break-word;
                }}

                .hook-block {{
                    margin: 8px 0;
                    background: transparent;
                    border: 1px solid rgba(0, 188, 212, 0.2);
                    border-left: 3px solid #00BCD4;
                    border-radius: 10px;
                    box-shadow: none;
                    transition: border-color 220ms ease;
                }}
                .hook-block[data-expanded="true"] {{
                    border-color: rgba(0, 188, 212, 0.5);
                }}
                .hook-block__summary {{
                    padding: 8px 12px;
                    color: #00BCD4;
                    font-weight: 600;
                    font-size: {code_font_size}px;
                    font-family: var(--dfx-font-family, '{font_family}', sans-serif);
                    white-space: normal;
                }}
                .hook-content {{
                    padding: 10px 12px;
                    border-top: 1px solid rgba(0, 188, 212, 0.2);
                    background: transparent;
                    font-family: var(--dfx-font-mono, {mono_font});
                    font-size: {tag_font_size}px;
                    color: #e0e0e0;
                    white-space: pre-wrap;
                    word-break: break-word;
                    line-height: 1.5;
                }}

                blockquote {{
                    border-left: 3px solid var(--accent-warm);
                    background: rgba(255,182,92,0.08);
                    margin: 10px 0;
                    padding: 8px 12px;
                    border-radius: 0 10px 10px 0;
                    color: var(--text-secondary) !important;
                }}

                /* ===== ECharts 图表容器 ===== */
                .echarts-container {{
                    position: relative;
                    width: 100%;
                    min-height: 300px;
                    height: auto;
                    margin: 12px 0;
                    border-radius: 10px;
                    background: {"rgba(255, 255, 255, 0.75)" if _is_light_diff else "rgba(22, 27, 34, 0.6)"};
                    border: 1px solid var(--code-border, rgba(58, 63, 71, 0.6));
                }}
                /* ===== 图表 hover 浮动工具栏（放大 / 导出）；按钮底色与 icon 目录由 _CHART_IS_DARK 同源驱动 ===== */
                .chart-toolbar {{
                    position: absolute;
                    top: 8px;
                    right: 24px;
                    display: flex;
                    gap: 6px;
                    opacity: 0;
                    transition: opacity 150ms ease;
                    z-index: 10;
                }}
                .echarts-container:hover .chart-toolbar,
                .mermaid-block:hover .chart-toolbar,
                .widget-toolbar-host:hover .chart-toolbar,
                .widget-toolbar-host:focus-within .chart-toolbar {{
                    opacity: 1;
                }}
                .chart-toolbar button {{
                    position: relative;
                    width: 28px;
                    height: 28px;
                    border-radius: 6px;
                    border: 1px solid var(--code-border, rgba(58, 63, 71, 0.6));
                    background: {"rgba(255, 255, 255, 0.92)" if _is_light_diff else "rgba(22, 27, 34, 0.85)"};
                    cursor: pointer;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    padding: 0;
                    color: var(--text-secondary, #d0d7de);
                    font-size: 17px;
                    line-height: 1;
                }}
                .chart-toolbar button:hover {{
                    background: {"rgba(228, 233, 240, 1)" if _is_light_diff else "rgba(40, 46, 56, 0.95)"};
                }}
                /* 自绘 tooltip（代替 HTML title，避免 Chromium 原生 tooltip 黑块）；向下弹避免被容器 overflow:hidden 裁剪 */
                .chart-toolbar button::after {{
                    content: attr(data-tooltip);
                    position: absolute;
                    top: calc(100% + 6px);
                    right: 0;
                    white-space: nowrap;
                    background: var(--panel, rgba(30,30,32,250));
                    color: var(--text, #ffffff);
                    font-size: 11px;
                    padding: 4px 8px;
                    border-radius: 6px;
                    border: 1px solid var(--border, rgba(128,128,128,0.15));
                    box-shadow: 0 2px 8px rgba(0,0,0,0.2);
                    pointer-events: none;
                    z-index: 100;
                    line-height: 1.4;
                    opacity: 0;
                    transition: opacity 140ms ease;
                }}
                .chart-toolbar button:hover::after {{
                    opacity: 1;
                    z-index: 100;
                }}
                :root:not(.chart-dark) .chart-toolbar button img {{ filter: invert(1); }}
                .chart-toolbar button img {{
                    width: 16px;
                    height: 16px;
                    pointer-events: none;
                }}

                /* ===== Mermaid 图表容器 ===== */
                .mermaid-block {{
                    position: relative;
                    width: 100%;
                    margin: 12px 0;
                    padding: 12px 10px;
                    border-radius: 10px;
                    background: transparent;
                    border: 1px solid var(--code-border, rgba(58, 63, 71, 0.6));
                    overflow-x: auto;
                    text-align: center;
                }}
                /* mermaid 输出的 svg 自带固定 width，需放开以便窄卡片内自适应 */
                .mermaid-block svg {{
                    max-width: 100%;
                    height: auto;
                }}
                svg text[data-dfx-outlined] {{ display: none !important; }}
                .mermaid-block.mermaid-outlined > svg {{ display: none; }}
                .mermaid-preview {{ height: auto; vertical-align: middle; }}
                .mermaid-block.mermaid-pending {{
                    min-height: 42px;
                    color: var(--text-muted, #8b949e);
                    font-size: 12px;
                }}
                /* 渲染失败：退回源码，保证内容不丢 */
                .mermaid-error {{
                    text-align: left;
                    margin: 0;
                    padding: 10px 12px;
                    white-space: pre-wrap;
                    word-break: break-word;
                    font-size: 12px;
                    color: var(--text-secondary, #c9d1d9);
                }}

                /* ===== 流式图表骨架 ===== */
                /* 半截 ```echarts / ```mermaid fence 期间占位。原实现把残缺 JSON 也包成
                   .echarts-container，JS 侧 JSON.parse 失败后只 console.error，容器留
                   400px 空洞 → 用户看到"图表区空一块"或上一版内容闪现。骨架用柱状图
                   拟态 + 扫光明确传达"图表正在生成"，且高度与真图一致（min-height 300px），
                   fence 闭合切换成真图时零布局跳动。 */
                .chart-skeleton {{
                    position: relative;
                    width: 100%;
                    min-height: 300px;
                    margin: 12px 0;
                    border-radius: 10px;
                    background: {"rgba(255, 255, 255, 0.75)" if _is_light_diff else "rgba(22, 27, 34, 0.6)"};
                    border: 1px solid var(--code-border, rgba(58, 63, 71, 0.6));
                    display: flex;
                    flex-direction: column;
                    align-items: center;
                    justify-content: center;
                    gap: 16px;
                    overflow: hidden;
                }}
                .chart-skeleton__bars {{
                    display: flex;
                    align-items: flex-end;
                    gap: 9px;
                    height: 104px;
                }}
                .chart-skeleton__bars i {{
                    display: block;
                    width: 15px;
                    border-radius: 3px;
                    background: var(--accent, #4C8DFF);
                    transform-origin: bottom;
                    animation: chartSkPulse 1.15s ease-in-out infinite;
                }}
                .chart-skeleton__bars i:nth-child(1) {{ height: 38%; animation-delay: 0ms; }}
                .chart-skeleton__bars i:nth-child(2) {{ height: 64%; animation-delay: 110ms; }}
                .chart-skeleton__bars i:nth-child(3) {{ height: 96%; animation-delay: 220ms; }}
                .chart-skeleton__bars i:nth-child(4) {{ height: 54%; animation-delay: 330ms; }}
                .chart-skeleton__bars i:nth-child(5) {{ height: 78%; animation-delay: 440ms; }}
                @keyframes chartSkPulse {{
                    0%, 100% {{ transform: scaleY(0.42); opacity: 0.32; }}
                    50%      {{ transform: scaleY(1);    opacity: 0.72; }}
                }}
                .chart-skeleton__label {{
                    font-size: 12px;
                    color: var(--text-muted, #8b949e);
                    letter-spacing: 0.3px;
                }}
                /* 顶部扫光：强化"持续生成中"的连续感，避免静态骨架看着像卡死 */
                .chart-skeleton::after {{
                    content: "";
                    position: absolute;
                    inset: 0;
                    background: linear-gradient(100deg, transparent 18%, rgba(128,128,128,0.10) 50%, transparent 82%);
                    animation: chartSkSweep 1.7s linear infinite;
                }}
                @keyframes chartSkSweep {{
                    from {{ transform: translateX(-100%); }}
                    to   {{ transform: translateX(100%); }}
                }}
                /* 流式占位提示（渲染型 fence 未闭合）：弱化斜体 + 纯 CSS 呼吸，
                   禁 JS 定时器（流式热路径不新增 update() 源） */
                .dfx-stream-note {{
                    opacity: .55;
                    font-style: italic;
                    animation: dfxNote 1.6s ease-in-out infinite;
                }}
                @keyframes dfxNote {{
                    0%, 100% {{ opacity: .35; }}
                    50%      {{ opacity: .75; }}
                }}
                /* ── 减少动态效果：停掉所有**无限循环**的装饰性 CSS 动画 ──
                   这些动画（骨架脉冲/扫光、工具预览流光）会一直
                   重绘直到元素被移除；流式期间与逐字渲染叠加会明显加剧掉帧与
                   图表闪烁。关掉后仍有静态骨架与文字，状态反馈不受影响。 */
                @media (prefers-reduced-motion: reduce) {{
                    .chart-skeleton__bars i,
                    .chart-skeleton::after,
                    .dfx-stream-note,
                    .think-content.loading,
                    .think-block[data-streaming="true"] .think-streaming-preview::after,
                    .tool-streaming-block .tool-streaming-preview {{ animation: none !important; }}
                }}
                /* 图表不可用兜底：两类失败共用同一 class —— ① fence 已闭合但 JSON
                   畸形（option 解析失败，流式补齐后重试）；② echarts vendor 加载失败
                   （打包版缺本地文件 + CDN 不通）。成功渲染时 JS 移除该 class。 */
                .echarts-container.echarts-failed {{
                    min-height: 120px;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                }}
                .echarts-container.echarts-failed::before {{
                    content: "图表暂不可用：数据生成中或组件加载失败";
                    font-size: 12px;
                    color: var(--text-muted, #8b949e);
                }}
                '''

                /* 内容区图片可点击打开 */
                .tcard__body img {{
                    cursor: pointer;
                }}
                /* 工具/思考块内的图标小图不应用圆角裁剪和指针样式。
                   同样需要 body:not(.welcome-page) 前缀，否则被正文图规则 (1,1,2) 压过。 */
                body:not(.welcome-page) .tcard__body .tool-block img,
                body:not(.welcome-page) .tcard__body .think-block img,
                body:not(.welcome-page) .tcard__body .think-compact img,
                body:not(.welcome-page) .tcard__body .think-streaming img {{
                    border-radius: 0;
                    display: inline;
                    margin: 0;
                    max-width: none;
                    cursor: default;
                }}

                /* 工具/思考区域 - 高度自适应 + 可折叠（正文上方，左对齐进程条形态）
                   不套外框：外层消息卡本身已有边界，再叠一层圆角边框会形成「卡中卡」
                   双圆角错位；分区感改由标题行 + .tcard__tools 左侧竖线承担。 */
                /* ── 性能优化：contain: layout paint 让浏览器把此容器视为独立渲染作用域，
                   父布局变化不会让其子树重排 ── */
                .tcard__tool-section {{
                    margin: 0 0 8px 0;
                    contain: layout paint;
                    border: none;
                    padding: 0;
                }}
                .tcard__tool-separator {{
                    display: flex;
                    align-items: center;
                    gap: 6px;
                    font-size: 13px;
                    font-weight: 600;
                    color: var(--text-secondary);
                    user-select: none;
                    padding: 5px 8px 5px 0;
                    cursor: pointer;
                    border-radius: 7px;
                    transition: background-color 120ms ease, color 120ms ease;
                }}
                .tcard__tool-separator:hover {{
                    background: var(--row-hover);
                    color: var(--text);
                }}
                .tcard__tool-separator:focus {{
                    outline: 2px solid var(--accent);
                    outline-offset: 2px;
                }}
                /* 计项药丸：与标题拆成独立 span，计数变化不再改写标题字符串
                   （旧实现把「· N 项」拼进标题 textContent，1→10 项时整行重新量宽）。
                   nowrap：分项计数（3 次思考 · 5 次操作 · 1 次失败操作）文字更长，
                   窄卡片下不允许换行把标题行撑成两行。 */
                .tcard__tool-separator .ts-count {{
                    font-size: 10.5px;
                    font-weight: 600;
                    line-height: 1.5;
                    padding: 0 6px;
                    border-radius: 999px;
                    background: var(--row-hover);
                    color: var(--text-muted);
                    font-variant-numeric: tabular-nums;
                    white-space: nowrap;
                }}
                /* 自绘 tooltip：hover 时在分隔条下方显示说明 */
                .tcard__tool-separator {{
                    position: relative;
                }}
                .tool-separator-tooltip {{
                    position: absolute;
                    left: 8px;
                    top: 100%;
                    margin-top: 6px;
                    white-space: nowrap;
                    background: var(--panel, rgba(30,30,32,250));
                    color: var(--text, #ffffff);
                    font-size: 11px;
                    padding: 4px 8px;
                    border-radius: 6px;
                    border: 1px solid var(--border, rgba(128,128,128,0.15));
                    box-shadow: 0 2px 8px rgba(0,0,0,0.2);
                    pointer-events: none;
                    z-index: 100;
                    line-height: 1.4;
                    opacity: 0;
                    transition: opacity 140ms ease;
                }}
                .tcard__tool-separator:hover .tool-separator-tooltip {{
                    opacity: 1;
                }}
                /* 子代理日志按钮自绘 tooltip（代替 HTML title，避免 Chromium 原生 tooltip 在深色模式下显示为黑块） */
                .tool-subagent-log-btn::after {{
                    content: attr(data-tooltip);
                    position: absolute;
                    bottom: calc(100% + 6px);
                    left: 50%;
                    transform: translateX(-50%);
                    white-space: nowrap;
                    background: var(--panel, rgba(30,30,32,250));
                    color: var(--text, #ffffff);
                    font-size: 11px;
                    padding: 4px 8px;
                    border-radius: 6px;
                    border: 1px solid var(--border, rgba(128,128,128,0.15));
                    box-shadow: 0 2px 8px rgba(0,0,0,0.2);
                    pointer-events: none;
                    z-index: 100;
                    line-height: 1.4;
                    opacity: 0;
                    transition: opacity 140ms ease;
                }}
                .tool-subagent-log-btn:hover::after {{
                    opacity: 1;
                }}
                /* 折叠时让 chevron 旋转 */
                .tcard__tool-section[data-collapsed="true"] .tcard__tool-separator .chevron {{
                    transform: rotate(-90deg);
                }}
                .tcard__tool-separator .chevron {{
                    display: inline-block;
                    width: 10px;
                    text-align: center;
                    transition: transform 160ms ease;
                    font-size: 10px;
                    opacity: 1;
                }}

                .tcard__tools {{
                    /* 固定最大高度，超出时显示滚动条。
                       不设动态大小（不依赖 body 高度比例）。 */
                    max-height: 600px;
                    /* 轨道常驻：出现/消失切换不再使内容宽度 ±6px 波动；
                       右 padding 扣减 6px，右侧视觉边距与左基本对称 */
                    overflow-y: scroll;
                    /* 🐛 修复（偶发横向滚动条）：CSS 规范规定一轴非 visible 时另一轴 visible
                       会被自动计算为 auto，未显式声明会让内部 .tool-diff-inline__body /
                       .code-container / .table-scroll-wrapper 等 overflow-x:auto 的子容器
                       在内容超宽时撑出整个"工具与思考"区的横向滚动条 */
                    overflow-x: hidden;
                    overflow-anchor: none;  /* 禁用 scroll anchoring，防止浏览器在 reorganizeContent 后调整 scrollTop 覆盖 JS 设置的滚底位置 */
                    background: transparent;
                    border: none;
                    /* 左侧竖线承担分区：内容整体缩进到标题文字右侧，形成从属层级 */
                    border-left: 1.5px solid var(--border);
                    border-radius: 0;
                    margin-left: 7px;
                    padding: 1px 0 1px 11px;
                    /* 折叠过渡：高度 0 时禁用滚动，避免用户看到残留滚动条 */
                    transition: max-height 200ms ease, opacity 160ms ease;
                }}
                .tcard__tool-section[data-collapsed="true"] .tcard__tools {{
                    max-height: 0;
                    opacity: 0;
                    padding-top: 0;
                    padding-bottom: 0;
                    overflow: hidden;
                }}

                /* 新工具块入场动效 — 仅对"真正新"的块生效
                   （无 data-tool-call-id 且非 restore 的块）。
                   流式/恢复的块已有 data-tool-call-id 或 data-restored，跳过动画避免闪烁。 */
                @keyframes _toolBlockEnter {{
                    from {{ opacity: 0; transform: translateY(4px); }}
                    to {{ opacity: 1; transform: translateY(0); }}
                }}
                .tcard__tools > .tool-block:not([data-tool-call-id]):not([data-restored]),
                .tcard__tools > .think-block:not([data-restored]),
                .tcard__tools > .think-streaming:not([data-restored]) {{
                    animation: _toolBlockEnter 160ms ease-out;
                }}
                .tcard__tools > .tool-block:first-child,
                .tcard__tools > .think-block:first-child,
                .tcard__tools > .think-streaming:first-child {{
                    margin-top: 0;
                }}
                .tcard__tools > .tool-block:last-child,
                .tcard__tools > .think-block:last-child,
                .tcard__tools > .think-streaming:last-child {{
                    margin-bottom: 0;
                }}
                /* v2：block wrapper 是直系子节点，首末块 margin 归零需穿透 wrapper。
                   入场动效规则**故意不**补 wrapper 版本：v2 活动块每批重建，
                   补了会让工具/思考块在流式期间反复播动画（闪烁）。 */
                .tcard__tools > [data-block-wrapper]:first-child .tool-block:first-child,
                .tcard__tools > [data-block-wrapper]:first-child .think-block:first-child,
                .tcard__tools > [data-block-wrapper]:first-child .think-streaming:first-child {{
                    margin-top: 0;
                }}
                .tcard__tools > [data-block-wrapper]:last-child .tool-block:last-child,
                .tcard__tools > [data-block-wrapper]:last-child .think-block:last-child,
                .tcard__tools > [data-block-wrapper]:last-child .think-streaming:last-child {{
                    margin-bottom: 0;
                }}
                {_STREAMING_DOCK_CSS}
                /* 简洁模式只保留阅读所需的层次；活动段与完成段使用同一度量。 */
                .compact-reading .tcard__body p,
                .compact-reading .tcard__body .v2-live-text:not(.think-compact),
                .compact-reading .tcard__body li {{
                    line-height: 1.7;
                    color: var(--text);
                    overflow-wrap: break-word;
                }}
                .compact-reading .tcard__body h1,
                .compact-reading .tcard__body h2,
                .compact-reading .tcard__body h3 {{ line-height: 1.35; }}
                /* 图表占位沿用 chartSkPulse / chartSkSweep；减少动态效果由媒体查询统一处理。 */
                .compact-reading .dfx-stream-note {{ animation: none; opacity: 1; color: var(--text-muted); }}
                .chart-failure {{
                    display: flex; align-items: center; justify-content: space-between;
                    margin: 10px 0; padding: 10px 14px; border: 1px solid var(--border);
                    border-radius: var(--r-md); color: var(--text-secondary); font-size: .9em;
                }}
                .chart-failure .code-btn {{ background: transparent; border: 0; cursor: pointer; }}
                {GROUP_CSS}
                .compact-reading .chart-toolbar:focus-within {{ opacity: 1; }}
"""
