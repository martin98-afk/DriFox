"""消息页面模板、主题与插件资源。仅在骨架缓存未命中时拼装文档。"""

import base64
from functools import lru_cache
from typing import TYPE_CHECKING

import orjson as json
from loguru import logger
from PyQt5.QtCore import (
    QUrl,
)

from ..utils.design_tokens import (
    Animations,
    Colors,
    current_theme,
    readable_text_on,
    scale_font_size,
    scale_icon_size,
)
from ..utils.appearance import get_font_family_css
from .chart_svg import CHART_SVG_SCRIPT, svg_motion_script
from .render.group_dom import GROUP_CSS, GROUP_JS
from .render.web_skeleton import WebSkeleton, cache_skeleton
from .card_render_core import (
    TOOL_SWEEP_CYAN,
    TOOL_RESULT_APPEAR_MS,
    TOOL_SWEEP_DELAY_MS,
    TOOL_SWEEP_MS,
    TOOL_SWEEP_PERIOD_MS,
    TOOL_SWEEP_VIOLET,
    ACTION_COLOR_MAP,
    AUTO_SCROLL_THRESHOLD,
    TOOL_SECTION_REPORT_MS,
    _BODY_HEIGHT_CAP_JS,
    _BORDER_RADIUS_CSS_VARS,
    _BUILTIN_FENCE_PERMS,
    _CONTENT_AUTOSCROLL_JS,
    _FLIP_JS,
    _SKELETON_CACHE_MAX,
    _SKELETON_CACHE_VERSION,
    _STREAM_APPEND_HELPERS_JS,
    _STREAMING_DOCK_CSS,
    _STREAMING_DOCK_JS,
    _TYPEWRITER_JS,
    _WIDGET_BASE_CSS_JS,
    _WIDGET_CSP_JS,
    _WIDGET_PRELUDE_JS,
    _accent_rgba,
    _get_echarts_vendor_urls,
    _get_katex_urls,
    _get_mermaid_vendor_urls,
    _js_literal,
    _skeleton_cache,
    _stream_follow_js,
    get_pygments_css,
)


_CODE_ICONS = {"save": "导入.svg", "copy": "复制.svg", "max": "最大化.svg", "think": "思考过程.svg", "down": "展开.svg"}


def preheat_code_icons() -> None:
    for filename in _CODE_ICONS.values():
        _code_icon_mask_uri(filename)


@lru_cache(maxsize=16)
def _code_icon_mask_uri(icon_file: str) -> str:
    """把 qrc 图标转成 data URI，供骨架 CSS 的 mask-image 使用。

    WebEngine 把 ``qrc:`` 当非白名单 scheme：file:// 源页面加载它会被
    CORS 拦截（"Cross origin requests are only supported for protocol
    schemes: http, data, ..."），CSS mask 取图失败 → 元素不绘制，代码块
    右上角按钮变成两个空白热区（用户报「看不到 icon」）。``data:`` 在
    白名单里，故把图标字节内联进样式，颜色仍由 CSS 变量控制。

    读不到资源时返回空串，调用方需跳过 mask 声明（宁可无图标也不要
    一个实心方块）。
    """
    if not icon_file:
        return ""
    try:
        try:  # qrc 资源注册（幂等）：部分单测入口不经过主程序启动链
            from ..utils import icons_rc as _icons_rc  # noqa: F401
        except Exception:
            pass
        from PyQt5.QtCore import QFile, QIODevice

        f = QFile(f":/icons/{icon_file}")
        if not f.open(QIODevice.OpenModeFlag.ReadOnly):
            logger.warning(f"[code-icon] qrc 缺少图标 {icon_file}，mask 降级为无图标")
            return ""
        data = bytes(f.readAll())
        f.close()
        if not data:
            return ""
        return "data:image/svg+xml;base64," + base64.b64encode(data).decode("ascii")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[code-icon] 读取 qrc 图标 {icon_file} 失败：{e}")
        return ""


def _fence_assets_for_skeleton() -> tuple:
    """收集当前已注册 fence 渲染器的 assets（file:// URL）与权限声明。

    Returns:
        (assets_json, perms_json, cache_sig)
        assets_json: {lang: {"js": file_url, "css": file_url}} 的 JSON
        perms_json:  {lang: ["theme", ...]} 的 JSON
        cache_sig:   骨架缓存 key 用的签名（路径 + mtime），vendor 热替换即失效

    插件系统未就绪或任何异常都返回空表 —— 骨架构建不能被插件拖垮。
    """

    # 内置 fence（当前只有 ```widget）没有插件替它声明权限，在此兜底合入；
    # 插件系统未就绪时也必须带上，否则 widget 桥会全空。
    def _builtin_only() -> tuple:
        return ("{}", _js_literal(_BUILTIN_FENCE_PERMS), ())

    try:
        from ..ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()
        renderers = reg.get_all_fence_renderers()
    except Exception:
        return _builtin_only()
    if not renderers:
        return _builtin_only()

    assets: dict = {}
    perms: dict = {_lang: list(_ps) for _lang, _ps in _BUILTIN_FENCE_PERMS.items()}
    sig: list = []
    for lang in sorted(renderers):
        info = renderers[lang]
        try:
            resolved = reg.fence_asset_metadata(info.plugin_name, info.assets)
        except Exception:
            resolved = {}
        entry: dict = {}
        for key in sorted(resolved):
            path, mtime = resolved[key]
            try:
                url = QUrl.fromLocalFile(path).toString()
            except Exception:
                continue
            entry[key] = url
            sig.append((lang, key, path, mtime))
        if entry:
            assets[lang] = entry
        if info.bridge_permissions:
            perms[lang] = list(info.bridge_permissions)

    # 本模块的 json 是 orjson（`import orjson as json`）：dumps 返回 bytes，
    # 且不接受 ensure_ascii 关键字 —— 这里统一归一化成 str。
    def _dump_js(obj) -> str:
        raw = json.dumps(obj)
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8")
        # </ 会提前闭合骨架的 <script> 块，必须转义
        return str(raw).replace("</", "<\\/")

    assets_js = _dump_js(assets)
    perms_js = _dump_js(perms)
    return (assets_js, perms_js, tuple(sig))


def _scrollbar_css(light: bool) -> str:
    if light:
        track, track_hover = "transparent", "rgba(0, 0, 0, 0.04)"
        thumb, hover, active = "rgba(0, 0, 0, 0.18)", "rgba(0, 0, 0, 0.28)", "rgba(0, 0, 0, 0.35)"
    else:
        track, track_hover = "#1a1f2e", "#1e2435"
        thumb, hover, active = "#3a3f50", "#4a4f62", "#5a5f72"
    return f"""
                ::-webkit-scrollbar {{
                    width: 6px;
                    height: 6px;
                }}
                ::-webkit-scrollbar-track {{
                    background: {track};
                    border-radius: 3px;
                    margin: 2px 0;
                }}
                ::-webkit-scrollbar-track:hover {{
                    background: {track_hover};
                }}
                ::-webkit-scrollbar-thumb {{
                    background: {thumb};
                    border-radius: 3px;
                    min-height: 24px;
                }}
                ::-webkit-scrollbar-thumb:hover {{
                    background: {hover};
                }}
                ::-webkit-scrollbar-thumb:active {{
                    background: {active};
                }}
                ::-webkit-scrollbar-corner {{
                    background: {track};
                }}
                /* Firefox 滚动条 */
                * {{
                    scrollbar-width: thin;
                    scrollbar-color: {thumb} {track};
                }}
            """


class CardSkeletonMixin:
    """为 CodeWebViewer 装配初始文档和复用缓存，导航仍由查看器执行。"""

    if TYPE_CHECKING:
        _light_skeleton: bool
        MAX_HEIGHT: int

        def _thaw_page_if_frozen(self) -> None: ...
        def _v2_reset_live(self) -> None: ...
        def _show_skeleton(self, document: WebSkeleton) -> None: ...
        def _current_viewer_font_family(self) -> str: ...

    def _load_skeleton(self):
        self._pending_stream_patch = None
        self._tool_body_pending = {}
        # [B5] 骨架重载 = DOM 整体重建：v2 落地基线（_v2_last）失效，必须复位。
        # 否则崩溃恢复 / 池化补载后 diff 判"无变化" → 不重灌内容 → 空白卡。
        self._v2_last = None
        # 同理：骨架重建后 data-collapsed 回到初始值，折叠标记必须失效，
        # 否则崩溃自愈 / 池化补载后的历史卡不会重新折叠。
        self._history_collapse_applied = False
        self._v2_reset_live()
        # [UX] 重载骨架 = 新文档：页面侧冻结态归零，Python 记录同步复位
        # （否则下次置位会因「状态未变」短路，dfx-resizing 再也不会下发）。
        self._doc_resizing_state = False
        _drq = getattr(self, "_doc_resize_quiet_timer", None)
        if _drq is not None:
            _drq.stop()
        # 获取系统字体
        font_family = self._current_viewer_font_family()
        self._viewer_font_family = font_family
        self._viewer_font_css = (
            f"{get_font_family_css()} font-family: {font_family}, sans-serif; font-size: {scale_font_size(14)}px;"
        )

        # ── 骨架全局缓存：多张卡片共享同一份 HTML 模板 ──
        # 模板缓存同时限制条目数与页面、脚本的总字节数。
        theme = current_theme()
        body_font_size = scale_font_size(14)
        code_font_size = scale_font_size(13)
        tag_font_size = scale_font_size(12)
        small_font_size = scale_font_size(11)
        tiny_font_size = scale_font_size(10)

        theme_fp = json.dumps(theme, option=json.OPT_SORT_KEYS)
        # mermaid vendor URL 进 key：热替换 vendor 文件后能让旧骨架缓存失效
        _mmd_metrics_url, _mmd_lib_url = _get_mermaid_vendor_urls()
        # KaTeX vendor URL 进 key：与 mermaid 同策略，热替换后骨架缓存失效
        _katex_css_url, _katex_js_url = _get_katex_urls()
        # ECharts vendor URL 进 key：同策略。echarts 改懒加载后只在真正有图表时才
        # 加载，但 URL 变化仍需让旧骨架失效（否则旧骨架里的旧 URL 被复用）。
        _echarts_lib_url, _echarts_wordcloud_url = _get_echarts_vendor_urls()
        # 插件 fence 渲染器的 assets 表（file:// URL + 权限）内联进骨架；
        # 签名（路径 + mtime）进 key，插件 assets 热替换后旧骨架自动失效。
        _fence_assets_js, _fence_perms_js, _fence_assets_sig = _fence_assets_for_skeleton()
        # mermaid 主题联动：取 Colors 而非硬编码，避免浅色主题下白叠白
        # （MEMORY.md 记录的反复出现的缺陷模式）。Colors 大写属性由主题 YAML 自动填充。
        mmd_text_color = Colors.TEXT_PRIMARY
        mmd_line_color = Colors.TEXT_SECONDARY
        mmd_node_bg = Colors.CONTENT_BG
        mmd_border = Colors.BORDER
        # 检测浅色/深色模式：滚动条、行内差异框、骨架内嵌的高亮 CSS 都按它取色
        # （必须先于 cache_key 求值——高亮风格进 key）。
        try:
            from ..utils.theme_manager import theme_manager

            _is_light = theme_manager.is_light_theme()
        except Exception:
            _is_light = False
        svg_motion_enabled = Animations.motion_enabled()
        cache_key = (
            # 🆕 方案 A（#33）：骨架缓存版本号——骨架 JS/DOM 结构变更时递增，
            # 防止旧版骨架缓存与新代码混合导致 JS 行为不一致（卡片空白根因之一）。
            _SKELETON_CACHE_VERSION,
            svg_motion_enabled,
            self._light_skeleton,
            # 高亮风格进 key：骨架内嵌的 #hl-css 按构建期主题生成，
            # 不进 key 会让「深色期建好的骨架」在浅色期直接命中复用。
            _is_light,
            theme_fp,
            font_family,
            body_font_size,
            code_font_size,
            tag_font_size,
            small_font_size,
            tiny_font_size,
            _mmd_metrics_url,
            _mmd_lib_url,
            _katex_css_url,
            _katex_js_url,
            _echarts_lib_url,
            _echarts_wordcloud_url,
            _fence_assets_sig,
            mmd_text_color,
            mmd_line_color,
            mmd_node_bg,
            mmd_border,
        )
        cached = _skeleton_cache.get(cache_key)
        if cached is not None:
            _skeleton_cache.move_to_end(cache_key)  # LRU：命中提升为最新
            # [MEM] 池化复用的 view 可能仍处于 Frozen：导航前先恢复 Active
            self._thaw_page_if_frozen()
            self._show_skeleton(cached)
            return

        _widget_grants_js = _js_literal({_p: True for _p in _BUILTIN_FENCE_PERMS.get("widget", [])})
        tag_css = []
        for act, col in ACTION_COLOR_MAP.items():
            tag_css.append(
                f'.context-tag[data-type="{act}"] {{ background: {col}15; border-color: {col}60; color: {col}; }}'
            )
            tag_css.append(f'.context-tag[data-type="{act}"]:hover {{ background: {col}30; border-color: {col}; }}')

        # 图表和公式库在首次遇到对应围栏时按需加载。
        scrollbar_css = _scrollbar_css(_is_light)
        mono_font = "Consolas, Menlo, monospace"
        # 代码块工具栏 / 思考图标：mask 图统一内联为 data URI（qrc: 会被
        # WebEngine 的 CORS 策略拦掉，图标整片不绘制，见 _code_icon_mask_uri）
        from .message_search import FIND_COLORS_CSS
        from ..utils.theme_refresh import welcome_icon_css

        def icon_variables(color):
            declarations = []
            for key, filename in _CODE_ICONS.items():
                uri = _code_icon_mask_uri(filename)
                if uri:
                    svg = base64.b64decode(uri.partition(",")[2]).replace(b"#ffffff", color.encode())
                    data = base64.b64encode(svg).decode("ascii")
                    declarations.append(f'--dfx-icon-{key}: url("data:image/svg+xml;base64,{data}");')
            return " ".join(declarations)

        html = f"""
        <!DOCTYPE html>
        <html{"" if svg_motion_enabled else " data-reduce-motion"}>
        <head>
            <meta charset="utf-8">

            <style id="dfx-find-colors">{FIND_COLORS_CSS}</style>
            <style id="welcome-icon-css">{welcome_icon_css(theme["text_secondary"], theme["text_muted"]) if self._light_skeleton else ""}</style>
            <style>
                :root {{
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
                    --code-bg: {"var(--panel-soft)" if _is_light else "transparent"};
                    --code-toolbar: {"rgba(0,0,0,0.03)" if _is_light else "rgba(255, 255, 255, 0.03)"};
                    --code-border: {"var(--border)" if _is_light else "#2a3447"};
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
                html.dfx-full-card #tool-section:not([data-collapsed="true"]) #tool-content {{
                    max-height: none;
                    overflow-y: hidden;
                }}
                body.welcome-page {{
                    box-sizing: border-box;
                    height: 100vh;
                    display: flex;
                    flex-direction: column;
                    max-height: none;
                    padding: 2px 16px;
                    --accent-soft: var(--panel-soft);
                    --accent-soft-strong: var(--row-hover);
                    overflow: auto;
                }}
                /* 插件卡片靠近输入区。长页的自动上边距归零，仍能从头滚动。 */
                .welcome-page #content-placeholder {{
                    flex: 0 0 auto;
                    margin: auto 0 0;
                    min-width: 0;
                    /* 悬停位移与阴影可画入 body 留白，滚动统一由 body 承担。 */
                    display: flow-root;
                    overflow-wrap: anywhere;
                }}
                .welcome-page #content-placeholder > #char-count:empty {{ display: none; }}
                .welcome-page #welcome-plugin-root > p:last-child {{ margin-bottom: 0; }}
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
                #tool-content::-webkit-scrollbar-track,
                .think-content::-webkit-scrollbar-track,
                .result-content::-webkit-scrollbar-track {{
                    background: transparent;
                }}
                {scrollbar_css}

                #content-placeholder {{
                    color: var(--text);
                    /* 平滑过渡：全量渲染时内容以轻微透明度淡入替代生硬闪烁 */
                    transition: opacity 150ms ease;
                    will-change: opacity;
                }}
                /* 插件页面的头像、图标使用插件自身的尺寸和圆角。 */
                .welcome-page .context-tag > :first-child:not(:last-child) {{ margin-inline-end: 8px; }}
                body:not(.welcome-page) #content-placeholder img {{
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
                body:not(.welcome-page) #content-placeholder .tool-block img,
                body:not(.welcome-page) #content-placeholder .think-block img,
                body:not(.welcome-page) #content-placeholder .think-compact img,
                body:not(.welcome-page) #content-placeholder .think-streaming img {{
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
                a.dfx-video-link {{
                    display: inline-block;
                    max-width: 100%;
                    box-sizing: border-box;
                    overflow-wrap: anywhere;
                    padding: 3px 10px;
                    border-radius: var(--r-md);
                    background: var(--accent-soft, rgba(128, 128, 128, .12));
                    font-weight: 500;
                }}
                a.dfx-video-link::before {{
                    content: "";
                    display: inline-block;
                    border: 5px solid transparent;
                    border-right: 0;
                    border-left: 8px solid currentColor;
                    margin-right: 7px;
                }}
                ul, ol {{ margin: 8px 0; padding-left: 24px; line-height: 1.75; }}
                li {{ margin: 4px 0; color: var(--text); }}
                /* Servo 0.8 的列表 marker 不递增（<ol> 全显示 0.，counter() 也不支持）：
                   序号由 Python number_ordered_lists 写进 data-n，这里画出来。 */
                ol {{ list-style: none; padding-left: 2.65em; }}
                ol > li {{ position: relative; }}
                /* 编号从正文向左展开，位数增加不会遮住首字或推动已经显示的列表。 */
                ol > li::before {{
                    content: attr(data-n) "."; position: absolute; right: 100%; margin-right: .5em;
                    white-space: nowrap; color: var(--text-muted); font-variant-numeric: tabular-nums;
                }}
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
                #content-placeholder > :first-child {{ margin-top: 0 !important; }}
                #content-placeholder > :last-child {{ margin-bottom: 0 !important; }}
                /* v2：block wrapper 是直系子节点，真实内容块在其内层 —— 首末块
                   margin 归零需穿透 wrapper（旧路径无 wrapper，不受影响） */
                #content-placeholder > [data-block-wrapper]:first-child > :first-child {{ margin-top: 0 !important; }}
                #content-placeholder > [data-block-wrapper]:last-child > :last-child {{ margin-bottom: 0 !important; }}
                /* v2 流式纯文本尾态：活动块新增文本以纯文本节点追加（不跑 markdown），
                   pre-wrap 保住换行与缩进，视觉上等同正文段落 */
                #content-placeholder .v2-live-text {{
                    white-space: pre-wrap;
                    word-break: break-word;
                    margin: 0;
                    color: var(--text);
                    line-height: 1.65;
                }}
                /* 独立 reasoning 块和正文中的思考标签使用同一个限高预览窗口。 */
                #content-placeholder .think-streaming-live,
                #tool-content .think-streaming-live,
                #content-placeholder .v2-live-text.think-compact,
                #tool-content .v2-live-text.think-compact {{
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
                   必须带 #content-placeholder / #tool-content 前缀：上方基础规则是
                   (1,2,0)，纯 class 选择器（0,3,0）特异性不够会被压过。
                   图标用 ::before 绝对定位，不进文本流 —— 流式期 JS 会持续
                   `tailNode.appendData()`，插入子元素会打断纯文本追加。 */
                #content-placeholder .dfx-group-items .think-streaming-live,
                #tool-content .dfx-group-items .think-streaming-live,
                #content-placeholder .dfx-group-items .v2-live-text.think-compact,
                #tool-content .dfx-group-items .v2-live-text.think-compact {{
                    position: relative;
                    padding-left: 38px;
                }}
                #content-placeholder .dfx-group-items .think-streaming-live::before,
                #tool-content .dfx-group-items .think-streaming-live::before,
                #content-placeholder .dfx-group-items .v2-live-text.think-compact::before,
                #tool-content .dfx-group-items .v2-live-text.think-compact::before {{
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
                #content-placeholder .v2-live-part {{ display: block; }}
                #content-placeholder .v2-live-part > :first-child {{ margin-top: 0; }}
                #content-placeholder .v2-live-part + .v2-live-text {{ margin-top: 8px; }}
                /* 普通工具块只有 4px 下边距。流式正文与图表前缀先保留最终段落的 8px，
                   后续转成正式 Markdown 时仍按原来的折叠外边距排列。 */
                #content-placeholder > [data-block-kind="tool"] + [data-block-kind="text"] > .v2-live-text:not(.think-compact):first-child,
                #content-placeholder > [data-block-kind="tool"] + [data-block-kind="text"] > .v2-live-part:first-child {{
                    margin-top: 8px;
                }}
                /* 尾部行内渲染产物：结构由 HTML 自带，不需要 pre-wrap 保留空白 */
                #content-placeholder .v2-live-text.v2-live-html {{
                    white-space: normal;
                }}
                #content-placeholder .v2-live-text.v2-live-html > :first-child {{ margin-top: 0; }}
                #content-placeholder .v2-live-text.v2-live-html > :last-child {{ margin-bottom: 0; }}
                /* 解决 Chromium 滚动容器 padding-bottom 不生效的 bug */
                body:not(.welcome-page) #content-placeholder::after {{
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
                    border-bottom: 1px solid var(--border);
                }}
                .table-scroll-wrapper > table td {{
                    padding: 8px 12px;
                    border-bottom: 1px solid var(--border);
                    border-bottom-color: color-mix(in srgb, var(--border) 70%, transparent);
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
                .dfx-code {{
                    position: relative; margin: 12px 0;
                    border: 1px solid var(--code-border); border-radius: 10px;
                    font-family: var(--dfx-font-mono, {mono_font});
                    box-shadow: 0 2px 6px rgba(0,0,0,0.07);
                }}
                .dfx-code-bar {{
                    position: relative; padding: 6px 86px 6px 10px; height: 30px; line-height: 30px;
                    background: var(--code-toolbar); border-bottom: 1px solid var(--code-border);
                    border-radius: 10px 10px 0 0;
                }}
                .dfx-code-lang, .dfx-code-plain {{
                    display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
                    color: var(--text-muted);
                }}
                .dfx-code-lang {{ color: var(--accent-text); font-weight: bold; }}
                .dfx-code-bar .code-btn {{
                    position: absolute; top: 6px; right: 14px;
                    width: 30px; height: 30px; padding: 0; border: 0; border-radius: 6px;
                    background-color: transparent; background-position: center;
                    background-size: 22px 22px; background-repeat: no-repeat; cursor: pointer;
                }}
                .dfx-code-bar .ci-save {{ right: 56px; }}
                @media (prefers-reduced-motion: no-preference) {{
                    .dfx-code-bar .code-btn {{
                        transition: background-color {Animations.HOVER_MS if svg_motion_enabled else 0}ms ease-out,
                            background-size {Animations.PRESS_MS if svg_motion_enabled else 0}ms ease-out;
                    }}
                }}
                .dfx-code-bar .code-btn:active {{
                    background-color: var(--accent-soft-strong) !important;
                    background-size: 19px 19px;
                }}
                .dfx-code-bar .code-btn:focus-visible {{ outline: 2px solid var(--accent); }}
                .dfx-code > .code-container {{ padding-top: 8px; }}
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
                .code-line {{ padding-left: 12px !important; white-space: pre; font-family: var(--dfx-font-mono, {mono_font}); }}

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
                    background-color: {"rgba(15, 23, 42, 0.08)" if _is_light else "rgba(255,255,255,0.08)"} !important;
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
                    width: 14px;
                    height: 14px;
                    background: var(--dfx-icon-down) center / contain no-repeat;
                    transition: transform 180ms ease;
                    margin-left: 2px;
                }}
                .cm-collapsible[data-expanded="true"] .cm-collapsible__chevron {{
                    transform: rotate(180deg);
                }}
                .cm-collapsible__body {{
                    height: 0;
                    opacity: 0;
                    overflow: hidden;
                    /* 高度由 stepFolds 与 Qt 页脚同步。撤掉 data-fold-motion 后，
                       CSS 再从末个中间值补间一次会把正文尾行推离已落位的页脚。 */
                    /* 透明度也由同一帧提交，避免结束后再补一轮淡入。 */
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
                .think-preview-text > strong {{
                    color: var(--text-secondary);
                    font-weight: 500;
                }}
                .think-sections[data-block-key] {{
                    display: block;
                    padding: 0;
                    margin: 2px 0;
                    font-size: {tag_font_size}px;
                    line-height: 22px;
                    color: var(--text-secondary);
                }}
                .think-sections > .cm-collapsible__summary {{
                    box-sizing: border-box;
                    padding: 4px 10px;
                    gap: 0;
                    font: inherit;
                    color: inherit;
                }}
                .think-section-latest, .think-section-expanded {{
                    flex: 1 1 auto;
                    min-width: 0;
                    margin-left: 6px;
                    white-space: nowrap;
                    overflow: hidden;
                    text-overflow: ellipsis;
                }}
                .think-section-expanded, .think-sections[data-expanded="true"] .think-section-latest {{
                    display: none;
                }}
                .think-sections[data-expanded="true"] .think-section-expanded {{ display: block; }}
                .think-section-count {{
                    flex: none;
                    margin: 0 6px 0 10px;
                    font-size: .88em;
                    color: var(--text-muted);
                }}
                .think-section-list {{ padding: 0 10px 6px 38px; }}
                .think-section {{
                    padding: 2px 0;
                    line-height: 1.55;
                    overflow-wrap: anywhere;
                }}
                .think-section > span {{ color: var(--text); font-weight: 500; }}
                .think-section-body {{ white-space: pre-wrap; margin: 2px 0 4px; }}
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
                        {"rgba(15, 23, 42, 0.03)" if _is_light else "rgba(255, 255, 255, 0.02)"} 25%,
                        {"rgba(15, 23, 42, 0.07)" if _is_light else "rgba(255, 255, 255, 0.05)"} 50%,
                        {"rgba(15, 23, 42, 0.03)" if _is_light else "rgba(255, 255, 255, 0.02)"} 75%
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
                    background: {"rgba(15, 23, 42, 0.05)" if _is_light else "rgba(255, 255, 255, 0.04)"};
                }}
                .tool-streaming-preview {{ position: relative; }}
                head[data-tool-activity] ~ body .tool-streaming-preview {{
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
                head[data-tool-activity] ~ body .tool-sweep-band {{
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
                    head[data-tool-activity] ~ body .tool-streaming-preview {{ color: var(--text-secondary); }}
                    head[data-tool-activity] ~ body .tool-sweep-band {{ display: none; animation: none; }}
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
                    background: {"rgba(15, 23, 42, 0.03)" if _is_light else "rgba(255, 255, 255, 0.035)"};
                }}
                .tool-block[data-lazy-loading="1"] .tool-block__summary {{
                    cursor: progress;
                    opacity: 0.72;
                    background: {"rgba(15, 23, 42, 0.045)" if _is_light else "rgba(255, 255, 255, 0.05)"};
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
                    #tool-section > div[id="tool-content"] {{
                        transition-duration: 1ms !important;
                    }}
                    #tool-content > .tool-block:not([data-tool-call-id]):not([data-restored]),
                    #tool-content > .think-block:not([data-restored]),
                    #tool-content > .think-streaming:not([data-restored]) {{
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
                    color: {"var(--text-muted)" if _is_light else "#6e7681"};
                }}
                .tool-diff-inline {{
                    margin: 0;
                    background: {"var(--panel-soft)" if _is_light else "rgba(13,17,23,0.40)"};
                    border: 1px solid {"var(--border)" if _is_light else "rgba(48,54,61,0.25)"};
                    border-radius: 8px;
                    overflow: hidden;
                }}
                .tool-diff-inline__header {{
                    display: flex;
                    align-items: center;
                    gap: 8px;
                    min-width: 0;
                    padding: 4px 10px;
                    background: {"rgba(0,0,0,0.03)" if _is_light else "rgba(22,27,34,0.40)"};
                    border-bottom: 1px solid {"var(--border)" if _is_light else "rgba(48,54,61,0.25)"};
                    color: {"var(--text-secondary)" if _is_light else "#8b949e"};
                    font-size: {small_font_size}px;
                    font-weight: 600;
                }}
                .tool-diff-inline__title {{
                    flex: 0 0 auto;
                    color: {"var(--text)" if _is_light else "#d0d7de"};
                    letter-spacing: 0;
                }}
                .tool-diff-inline__file {{
                    flex: 1 1 auto;
                    min-width: 0;
                    overflow: hidden;
                    text-overflow: ellipsis;
                    white-space: nowrap;
                    color: {"var(--text-secondary)" if _is_light else "#8b949e"};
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
                    background: {"rgba(0,0,0,0.04)" if _is_light else "rgba(13,17,23,0.42)"};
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
                    background: {"rgba(0,0,0,0.04)" if _is_light else "rgba(255,255,255,0.035)"};
                }}
                .tool-diff-inline .diff-add:hover {{
                    background-color: {"rgba(63, 185, 80, 0.15)" if _is_light else "rgba(63, 185, 80, 0.18)"};
                }}
                .tool-diff-inline .diff-del:hover {{
                    background-color: {"rgba(248, 81, 73, 0.15)" if _is_light else "rgba(248, 81, 73, 0.18)"};
                }}
                .tool-diff-inline .line-num {{
                    flex: none;
                    min-width: 38px;
                    padding: 0 8px;
                    text-align: right;
                    color: {"var(--text-muted)" if _is_light else "#6e7681"};
                    user-select: none;
                    font-size: {tag_font_size - 1}px;
                    box-sizing: border-box;
                    background: {"rgba(0,0,0,0.03)" if _is_light else "rgba(13,17,23,0.18)"};
                    border-right: 1px solid {"var(--border)" if _is_light else "rgba(139,148,158,0.16)"};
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
                    color: {"#1a7f37" if _is_light else "#aff5b4"};
                }}
                .tool-diff-inline .diff-del {{
                    background-color: rgba(248, 81, 73, 0.095);
                    box-shadow: inset 3px 0 0 rgba(248, 81, 73, 0.62);
                }}
                .tool-diff-inline .diff-del .line-sign {{
                    color: #ff7b72;
                }}
                .tool-diff-inline .diff-del .line-code {{
                    color: {"#cf222e" if _is_light else "#ffdcd7"};
                }}
                .tool-diff-inline .diff-ctx {{
                    color: {"var(--text-secondary)" if _is_light else "#adbac7"};
                }}
                .tool-diff-inline .diff-hunk {{
                    color: {"var(--text)" if _is_light else "#79c0ff"};
                    background: {"rgba(37, 99, 235, 0.06)" if _is_light else "rgba(56, 139, 253, 0.075)"};
                }}
                .tool-diff-inline .diff-hunk .line-code {{
                    color: {"var(--text)" if _is_light else "#79c0ff"};
                }}
                .tool-diff-inline .diff-file-header .line-code {{
                    color: {"var(--text)" if _is_light else "#c9d1d9"};
                    font-weight: 600;
                }}
                .tool-diff-inline .diff-truncated {{
                    color: {"var(--text-muted)" if _is_light else "#6e7681"};
                    background: {"rgba(0,0,0,0.03)" if _is_light else "rgba(139, 148, 158, 0.055)"};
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
                    border-bottom: 1px solid {"rgba(15, 23, 42, 0.06)" if _is_light else "rgba(255, 255, 255, 0.06)"};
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
                    border-top: 1px solid {"rgba(34, 197, 94, 0.3)" if _is_light else "rgba(95, 209, 140, 0.3)"};
                    background: {"rgba(34, 197, 94, 0.05)" if _is_light else "rgba(95, 209, 140, 0.05)"};
                }}
                .args-row.result-fail {{
                    /* 早先写死 rgba(244,67,54,.3)，浅色主题下过艳；与 result-success 一样按主题取色 */
                    border-top: 1px solid {"rgba(220, 38, 38, 0.3)" if _is_light else "rgba(248, 81, 73, 0.3)"};
                    background: {"rgba(220, 38, 38, 0.05)" if _is_light else "rgba(248, 81, 73, 0.05)"};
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
                    border-top: 1px solid {"rgba(15, 23, 42, 0.06)" if _is_light else "rgba(255, 255, 255, 0.06)"};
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
                    background: {"rgba(255, 255, 255, 0.75)" if _is_light else "rgba(22, 27, 34, 0.6)"};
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
                    background: {"rgba(255, 255, 255, 0.92)" if _is_light else "rgba(22, 27, 34, 0.85)"};
                    cursor: pointer;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    padding: 0;
                }}
                .chart-toolbar button:hover {{
                    background: {"rgba(228, 233, 240, 1)" if _is_light else "rgba(40, 46, 56, 0.95)"};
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
                    box-sizing: border-box;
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
                    background: {"rgba(255, 255, 255, 0.75)" if _is_light else "rgba(22, 27, 34, 0.6)"};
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
                #content-placeholder img {{
                    cursor: pointer;
                }}
                /* 工具/思考块内的图标小图不应用圆角裁剪和指针样式。
                   同样需要 body:not(.welcome-page) 前缀，否则被正文图规则 (1,1,2) 压过。 */
                body:not(.welcome-page) #content-placeholder .tool-block img,
                body:not(.welcome-page) #content-placeholder .think-block img,
                body:not(.welcome-page) #content-placeholder .think-compact img,
                body:not(.welcome-page) #content-placeholder .think-streaming img {{
                    border-radius: 0;
                    display: inline;
                    margin: 0;
                    max-width: none;
                    cursor: default;
                }}

                /* 工具/思考区域 - 高度自适应 + 可折叠（正文上方，左对齐进程条形态）
                   不套外框：外层消息卡本身已有边界，再叠一层圆角边框会形成「卡中卡」
                   双圆角错位；分区感改由标题行 + #tool-content 左侧竖线承担。 */
                /* ── 性能优化：contain: layout paint 让浏览器把此容器视为独立渲染作用域，
                   父布局变化不会让其子树重排 ── */
                #tool-section {{
                    margin: 0 0 8px 0;
                    contain: layout paint;
                    border: none;
                    padding: 0;
                }}
                #tool-separator {{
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
                #tool-separator:hover {{
                    background: var(--row-hover);
                    color: var(--text);
                }}
                #tool-separator:focus {{
                    outline: 2px solid var(--accent);
                    outline-offset: 2px;
                }}
                /* 计项药丸：与标题拆成独立 span，计数变化不再改写标题字符串
                   （旧实现把「· N 项」拼进标题 textContent，1→10 项时整行重新量宽）。
                   nowrap：分项计数（3 次思考 · 5 次操作 · 1 次失败操作）文字更长，
                   窄卡片下不允许换行把标题行撑成两行。 */
                #tool-separator .ts-count {{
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
                #tool-separator {{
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
                #tool-separator:hover .tool-separator-tooltip {{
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
                #tool-section[data-collapsed="true"] #tool-separator .chevron {{
                    transform: rotate(-90deg);
                }}
                #tool-separator .chevron {{
                    display: inline-block;
                    width: 14px;
                    height: 14px;
                    background: var(--dfx-icon-down) center / contain no-repeat;
                    transition: transform 160ms ease;
                }}

                #tool-content {{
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
                #tool-section[data-collapsed="true"] #tool-content {{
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
                #tool-content > .tool-block:not([data-tool-call-id]):not([data-restored]),
                #tool-content > .think-block:not([data-restored]),
                #tool-content > .think-streaming:not([data-restored]) {{
                    animation: _toolBlockEnter 160ms ease-out;
                }}
                #tool-content > .tool-block:first-child,
                #tool-content > .think-block:first-child,
                #tool-content > .think-streaming:first-child {{
                    margin-top: 0;
                }}
                #tool-content > .tool-block:last-child,
                #tool-content > .think-block:last-child,
                #tool-content > .think-streaming:last-child {{
                    margin-bottom: 0;
                }}
                /* v2：block wrapper 是直系子节点，首末块 margin 归零需穿透 wrapper。
                   入场动效规则**故意不**补 wrapper 版本：v2 活动块每批重建，
                   补了会让工具/思考块在流式期间反复播动画（闪烁）。 */
                #tool-content > [data-block-wrapper]:first-child .tool-block:first-child,
                #tool-content > [data-block-wrapper]:first-child .think-block:first-child,
                #tool-content > [data-block-wrapper]:first-child .think-streaming:first-child {{
                    margin-top: 0;
                }}
                #tool-content > [data-block-wrapper]:last-child .tool-block:last-child,
                #tool-content > [data-block-wrapper]:last-child .think-block:last-child,
                #tool-content > [data-block-wrapper]:last-child .think-streaming:last-child {{
                    margin-bottom: 0;
                }}
                {_STREAMING_DOCK_CSS}
                /* 简洁模式只保留阅读所需的层次；活动段与完成段使用同一度量。 */
                .compact-reading #content-placeholder p,
                .compact-reading #content-placeholder .v2-live-text:not(.think-compact),
                .compact-reading #content-placeholder li {{
                    line-height: 1.7;
                    color: var(--text);
                    overflow-wrap: break-word;
                }}
                .compact-reading #content-placeholder h1,
                .compact-reading #content-placeholder h2,
                .compact-reading #content-placeholder h3 {{ line-height: 1.35; }}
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
            </style>
            <!-- 代码高亮主题（Pygments class 化）：单独一个 style 便于运行时
                 整段替换；内容 HTML 与主题无关，切主题不再重渲正文 -->
            <style id="hl-css">{get_pygments_css("friendly" if _is_light else "dracula")}</style>
        </head>
        <body class="{'welcome-page' if self._light_skeleton else ''}">
            <div id="tool-section" style="display: none;" data-collapsed="false">
              <div id="tool-separator" role="button" tabindex="0" aria-expanded="true">
                <span class="chevron" aria-hidden="true"></span>
                <span class="ts-label">工具与思考</span>
                <span class="ts-count" style="display: none;"></span>
                <span class="tool-separator-tooltip">点击折叠/展开工具与思考区</span>
              </div>
              <div id="tool-content"></div>
            </div>
            <div id="content-placeholder"></div>
            <script>
                {GROUP_JS}
                const collapsibleState = new Map();
                // 简洁模式标志：由 Python 在 _load_skeleton 后通过 JS 同步更新
                window._toolCompactMode = true;

                // 折叠态的稳定身份键：data-block-key 是**内容指纹**（思考块用
                // 内容 sha1，见 _render_think_block），流式期间内容一变 key 就变 →
                // 展开态在节点重建后失配、回落到 HTML 写死的 data-expanded="false"，
                // 表现为「已展开的折叠框又折叠回去 / 重放一次展开」。
                // data-flip-key（思考块，消息内序号）与 data-tool-call-id（工具块）
                // 才是跨重建稳定的身份，优先用它们，都没有才回退内容指纹。
                function _collapseKeyOf(block) {{
                    if (!block || !block.getAttribute) return '';
                    // 工具块：tool-call-id 是真身份，优先级最高（思考块不带它）
                    var tid = block.getAttribute('data-tool-call-id');
                    if (tid) return 'tid:' + tid;
                    var fk = block.getAttribute('data-flip-key');
                    if (fk) return 'fk:' + fk;
                    return 'bk:' + (block.getAttribute('data-block-key') || '');
                }}

                function syncExpandedAttrs(block, expanded) {{
                    block.dataset.expanded = expanded ? 'true' : 'false';
                    const summary = block.querySelector('.cm-collapsible__summary');
                    if (summary) summary.setAttribute('aria-expanded', expanded ? 'true' : 'false');
                    const key = _collapseKeyOf(block);
                    if (key) collapsibleState.set(key, expanded);
                }}

                // 折叠态 + 已加载 body 的跨重建携带（patchBlocks 局部替换与 force_full
                // 整页清空共用）。流式思考块 key 含内容指纹，内容每涨一批就整块替换；
                // 新节点带默认折叠态与空 lazy body → 用户展开的卡每批「折叠→展开」
                // （body 还要走一次 Python 往返才回灌）。按稳定身份（flip-key /
                // tool-call-id）把展开态与 body HTML 带到新节点，插入时即终态。
                window._carryCollapseState = function (roots) {{
                    var out = {{}};
                    var scope = roots || [document];
                    for (var i = 0; i < scope.length; i++) {{
                        var root = scope[i];
                        if (!root || !root.querySelectorAll) continue;
                        var cbs = root.querySelectorAll('.cm-collapsible');
                        for (var j = 0; j < cbs.length; j++) {{
                            var cb = cbs[j];
                            var k = _collapseKeyOf(cb);
                            if (!k) continue;
                            var cbody = cb.querySelector('.cm-collapsible__body');
                            out[k] = {{
                                exp: cb.getAttribute('data-expanded') === 'true',
                                html: cbody ? (cbody.innerHTML || '') : ''
                            }};
                        }}
                    }}
                    return out;
                }};
                window._restoreCarriedCollapse = function (roots, carried) {{
                    if (!carried) return;
                    var scope = roots || [document];
                    for (var i = 0; i < scope.length; i++) {{
                        var root = scope[i];
                        if (!root || !root.querySelectorAll) continue;
                        var cbs = root.querySelectorAll('.cm-collapsible');
                        for (var j = 0; j < cbs.length; j++) {{
                            var cb = cbs[j];
                            var k = _collapseKeyOf(cb);
                            var st = k ? carried[k] : null;
                            if (!st) continue;
                            syncExpandedAttrs(cb, !!st.exp);
                            var cbody = cb.querySelector('.cm-collapsible__body');
                            if (cbody && st.html) {{
                                cbody.innerHTML = st.html;
                                cbody.style.height = st.exp ? 'auto' : '0px';
                                cbody.style.opacity = st.exp ? '1' : '0';
                                // 内容已随节点带过来：清懒加载标记，restoreCollapsibleStates
                                // 的懒注入分支不会再清空重灌（那是一次可见的塌陷-回弹）
                                cb.removeAttribute('data-lazy-body');
                            }}
                        }}
                    }}
                }};

                function animateCollapsible(block, expand) {{
                    const body = block.querySelector('.cm-collapsible__body');
                    if (!body) return;
                    const instant = window._streamingActive === true ||
                        document.body.classList.contains('streaming-dock') || reduceFoldMotion();
                    const from = instant ? 0 : body.getBoundingClientRect().height;
                    const previous = foldFrames.get(body);
                    cancelFold(body);
                    syncExpandedAttrs(block, expand);
                    body.style.transition = 'none';
                    body.style.height = expand ? 'auto' : '0px';
                    body.style.opacity = expand ? '1' : '0';
                    body.style.overflow = expand ? '' : 'hidden';
                    // 流式期间外层 Qt 卡片也在跟随网页高度增长。逐帧播放工具
                    // body 的开合动画会把中间高度交给 Qt，下一帧新内容又会改写
                    // 这个高度，导致页面内容跑到视口上方，卡片底部留下空白。
                    // 整卡立即上报终态，两帧后再复测，避免外层追踪动画中间值。
                    if (instant) {{
                        if (document.documentElement.classList.contains('dfx-full-card')) reportHeight(true);
                        reportGroupHeightAfterLayout();
                        return;
                    }}
                    const to = body.getBoundingClientRect().height;
                    // 反向点击沿用原始展开高度计算透明度，避免半途突然变亮。
                    startFold(body, from, to, expand, function() {{
                        body.style.transition = '';
                    }}, expand ? to : (previous?.extent || from));
                }}

                // ===== 工具块 body 懒注入（折叠态 / 工具区整体折叠时的全部块）=====
                // 不可见的工具块 body 只留空占位，内容不构造：折叠/隐藏态下这些节点
                // 纯占内存（pygments 高亮实测膨胀 12~13 倍：12KB diff → 154KB HTML）。
                // 展开时经 console 通道请求该块内容（Python 侧 _serve_tool_body 反查
                // markdown 重渲染），回调用 window._fillToolBody 注入。
                var _toolBodyRequestNodes = new Map();
                window._requestToolBodyFor = function (block, expand) {{
                    if (!block) return;
                    var cid = block.dataset.toolCallId || '';
                    if (!cid) return;
                    var pending = _toolBodyRequestNodes.get(cid);
                    if (expand) syncExpandedAttrs(block, true);
                    if (pending === block && block.dataset.lazyLoading === '1') return;
                    if (block.dataset.lazyLoading === '1') return;
                    _toolBodyRequestNodes.set(cid, block);
                    block.dataset.lazyLoading = '1';
                    block.setAttribute('aria-busy', 'true');
                    console.log('pywebview_action:tool_body:' + cid);
                }};
                window._requestLazyToolBodiesIn = function (root) {{
                    if (!root || typeof window._requestToolBodyFor !== 'function') return;
                    var blocks = root.querySelectorAll('.tool-block--no-collapse[data-lazy-body="1"], .tool-block[data-expanded="true"][data-lazy-body="1"]');
                    for (var i = 0; i < blocks.length; i++) {{
                        window._requestToolBodyFor(blocks[i], false);
                    }}
                }};
                // 工具区当前可见时，确保区内所有惰注入块都拿到内容。
                // 触发场景不止用户手动展开：流式新工具自动展开（_updateToolSectionHeader）、
                // 进入流式坞态（_setStreamingDock）、历史卡初始可见（sessionStorage 恢复）。
                // 折叠态直接跳过。rAF 合并，避开 reorganizeContent 每轮全量扫。
                var _ensureVisibleToolBodiesPending = false;
                window._ensureVisibleToolBodies = function () {{
                    if (_ensureVisibleToolBodiesPending) return;
                    _ensureVisibleToolBodiesPending = true;
                    requestAnimationFrame(function () {{
                        _ensureVisibleToolBodiesPending = false;
                        var ts = document.getElementById('tool-section');
                        if (!ts || ts.getAttribute('data-collapsed') === 'true') return;
                        if (ts.style.display === 'none') return;
                        window._requestLazyToolBodiesIn(document.getElementById('tool-content'));
                    }});
                }};
                window._fillToolBody = function (callId, b64) {{
                    var block = null;
                    var nodes = document.querySelectorAll('.tool-block[data-tool-call-id]');
                    var requested = _toolBodyRequestNodes.get(callId);
                    if (requested && requested.isConnected && requested.dataset.lazyLoading === '1') {{
                        block = requested;
                    }}
                    // 简洁模式搬移期间，同一完成工具可能暂时同时存在于正文和
                    // 「工具与思考」区。展开请求只会给实际点击的节点打
                    // data-lazy-loading，优先按该标记回填，避免把 body 注入隐藏副本。
                    for (var i = 0; !block && i < nodes.length; i++) {{
                        if (nodes[i].dataset.toolCallId === callId &&
                            nodes[i].dataset.lazyLoading === '1') {{
                            block = nodes[i];
                            break;
                        }}
                    }}
                    // 兼容旧骨架或宿主主动回填的路径，仍保留按 id 的兜底。
                    if (!block) for (var i = 0; i < nodes.length; i++) {{
                        if (nodes[i].dataset.toolCallId === callId) {{ block = nodes[i]; break; }}
                    }}
                    if (!block) return;
                    _toolBodyRequestNodes.delete(callId);
                    if (!block.dataset.lazyLoading) return;
                    delete block.dataset.lazyLoading;
                    block.removeAttribute('aria-busy');
                    var html = '';
                    try {{ html = b64 ? _b64DecodeUtf8(b64) : ''; }} catch (err) {{ html = ''; }}
                    if (!html) {{
                        // 反查失败（Python 侧源不可用）：清 lazyBody 让下次点击走
                        // 普通展开路径。留着标记会无限重试空请求（请求→空→return，
                        // 2s 兜底又被上面 lazyLoading 删除杀死）→ 永远展不开。
                        if (block.classList.contains('cm-collapsible')) {{
                            syncExpandedAttrs(block, false);
                        }} else {{
                            delete block.dataset.lazyBody;
                        }}
                        return;
                    }}
                    var isCollapsible = block.classList.contains('cm-collapsible');
                    var wantExpand = block.dataset.expanded === 'true';
                    delete block.dataset.lazyBody;
                    var body = block.querySelector('.cm-collapsible__body') ||
                               block.querySelector('.tool-block__body');
                    if (!body) return;
                    body.innerHTML = html;
                    // 大 body 标记：展开前不必再测 scrollHeight（一次完整布局）。
                    body.dataset.bodyBytes = String(html.length);
                    // 注入内容的后处理：表格滚动包裹 / 图表初始化 / svg 工具栏
                    try {{ if (window._wrapTablesIn) window._wrapTablesIn([body]); }} catch (err) {{}}
                    try {{ if (window._initEchartsIn) window._initEchartsIn([body]); }} catch (err) {{}}
                    try {{ if (typeof renderWidgetToolbars === 'function') renderWidgetToolbars([body]); }} catch (err) {{}}
                    if (isCollapsible && wantExpand) {{
                        animateCollapsible(block, true);
                    }} else if (!isCollapsible) {{
                        reportHeightDebounced();
                    }}
                }};

                // 折叠动画期间暂停高度报告，避免卡片抖动
                let toolSectionTransitionActive = false;

                // ===== tool-section 折叠/展开过渡的高度报告 =====
                // #tool-content 有 max-height 200ms CSS 过渡：transition 期间逐帧
                // 上报会把 viewer setFixedHeight 打成锯齿（流式抖动主因之二），
                // 因此 debounced 通道整体抑制，只留「过渡期间按拍节流直报 +
                // transitionend（260ms 兜底）终值单报」两条出口。
                // 定时器和监听器只属于这一轮过渡。归还池时撤销，不向下一张卡发送终值。
                function _beginToolSectionTransition(userToggle) {{
                    window._dfxCancelToolTransition?.();
                    const section = document.getElementById('tool-section');
                    const content = document.getElementById('tool-content');
                    if (!section || section.style.display === 'none' || !content) return;
                    toolSectionTransitionActive = true;
                    function cancel() {{
                        clearInterval(_tsTransitionMidTimer);
                        clearTimeout(fallback);
                        content.removeEventListener('transitionend', finish);
                        toolSectionTransitionActive = false;
                        window._dfxCancelToolTransition = null;
                    }}
                    function finish(ev) {{
                        if (ev && (ev.target !== content || ev.propertyName !== 'max-height')) return;
                        if (window._dfxCancelToolTransition !== cancel) return;
                        cancel();
                        reportHeight(userToggle);
                    }}
                    // 按固定节拍跟随真实的折叠高度，避免每帧重排。隐藏后可能不触发 transitionend。
                    const _tsTransitionMidTimer = setInterval(() => reportHeight(userToggle), {TOOL_SECTION_REPORT_MS});
                    const fallback = setTimeout(finish, 260);
                    window._dfxCancelToolTransition = cancel;
                    content.addEventListener('transitionend', finish);
                }}

                // ===== 差量渲染的作用域查询 =====
                // 差量路径（updateContentAppend / updateTailHtml）原来每轮都对
                // 整个 #content-placeholder（甚至 document）做 querySelectorAll，
                // 随着正文增长是 O(n)；流式 N 轮累积成 O(n²) —— 长回复越到后面
                // 越卡、"图表更新慢"的机械性根源。差量语义下新内容只可能出现在
                // 新增的那几个顶层节点里，因此把扫描范围限定到新增区间即可：
                // 每轮代价从 O(全文) 降为 O(新增段)，与已渲染长度无关。
                // roots 为 null/undefined 时退化为全文档查询（全量渲染路径）。
                window._scopeQuery = function (roots, sel) {{
                    var out = [];
                    if (!roots) return document.querySelectorAll(sel);
                    if (!roots.length) roots = [roots];
                    for (var i = 0; i < roots.length; i++) {{
                        var r = roots[i];
                        if (!r) continue;
                        if (r.matches && r.matches(sel)) out.push(r);
                        if (r.querySelectorAll) {{
                            var sub = r.querySelectorAll(sel);
                            for (var j = 0; j < sub.length; j++) out.push(sub[j]);
                        }}
                    }}
                    return out;
                }};
                // 取容器中 [fromIdx, end) 区间的顶层节点——差量追加新增的部分。
                // reorganizeContent 可能搬走部分节点导致长度收缩，故取 min 保护。
                window._nodesSince = function (container, fromIdx) {{
                    var out = [];
                    var start = Math.min(fromIdx, container.children.length);
                    for (var i = start; i < container.children.length; i++) out.push(container.children[i]);
                    return out;
                }};
                // 表格包裹（差量路径只处理新增区间）
                window._wrapTablesIn = function (roots) {{
                    var tables = window._scopeQuery(roots, 'table:not(.code-table):not(.layout-table)');
                    for (var i = 0; i < tables.length; i++) {{
                        var table = tables[i];
                        if (table.parentNode && table.parentNode.classList.contains('table-scroll-wrapper')) continue;
                        var wrapper = document.createElement('div');
                        wrapper.className = 'table-scroll-wrapper';
                        table.parentNode.insertBefore(wrapper, table);
                        wrapper.appendChild(table);
                    }}
                }};

                function restoreCollapsibleStates(roots) {{
                    var blocks = window._scopeQuery(roots, '.cm-collapsible');
                    for (var _bi = 0; _bi < blocks.length; _bi++) {{
                        var block = blocks[_bi];
                        const key = _collapseKeyOf(block);
                        const expanded = key && collapsibleState.has(key)
                            ? collapsibleState.get(key)
                            : block.dataset.expanded === 'true';
                        const body = block.querySelector('.cm-collapsible__body');
                        syncExpandedAttrs(block, !!expanded);
                        // 懒注入块：重渲染后 body 又是空占位，展开态需重新请求内容
                        if (expanded && block.dataset.lazyBody === '1') {{
                            window._requestToolBodyFor(block, true);
                            continue;
                        }}
                        if (body) {{
                            body.style.transition = 'none';
                            if (expanded) {{
                                body.style.height = 'auto';
                                body.style.opacity = '1';
                            }} else {{
                                body.style.height = '0px';
                                body.style.opacity = '0';
                            }}
                            body.offsetHeight;
                            body.style.transition = '';
                        }}
                    }};
                }}

                // Mermaid 首次使用时只加载当前引擎缺失的 API。
                var _MMD_METRICS = '{_mmd_metrics_url}';
                var _MMD_LIB = '{_mmd_lib_url}';

                // ===== ECharts 懒加载（与 mermaid / KaTeX 同策略）=====
                // 原先 echarts.min.js(1MB) + wordcloud 常驻骨架 → 每张卡片都背上。
                // 改为首次遇到 .echarts-container 时才加载，见 _echartsEnsure。
                var _ECH_LIB = '{_echarts_lib_url}';
                var _ECH_WORDCLOUD = '{_echarts_wordcloud_url}';

                // ===== 插件 fence 渲染器：assets 与权限映射表 =====
                // 只是"有哪些可用"的清单，真正的加载按卡片实际出现的 fence lang
                // 按需触发（见 _runFenceAssets），未用到的插件零开销。
                window.__fenceAssets = {_fence_assets_js};
                window.__fenceBridgePerms = {_fence_perms_js};

                // ===== KaTeX 公式渲染（懒加载，与 mermaid 同策略；css/js 同源见 _get_katex_urls）=====
                var _KATEX_CSS = '{_katex_css_url}';
                var _KATEX_LIB = '{_katex_js_url}';

                function _mmdLoadScript(src, onOk, onError) {{
                    if (!src) {{ onOk(); return; }}
                    var s = document.createElement('script');
                    s.src = src;
                    s.onload = onOk;
                    s.onerror = onError;
                    document.head.appendChild(s);
                }}

                // mermaid 主题变量随主题取色，抽成可更新变量：原先 initialize 只在
                // 首次懒加载时跑一次且颜色是建卡时插值的常量，主题切换后新渲染的图
                // 沿用旧配色（浅色主题下白叠白）。refresh_theme 会注入新值并调
                // window._mmdApplyTheme() 重设。
                window._MMD_THEME_VARS = {{
                    primaryTextColor: '{mmd_text_color}',
                    lineColor: '{mmd_line_color}',
                    mainBkg: '{mmd_node_bg}',
                    nodeBorder: '{mmd_border}',
                    background: 'transparent',
                    fontSize: '{body_font_size}px'
                }};
                window._mmdApplyTheme = function () {{
                    try {{
                        if (window.mermaid && window.mermaid.initialize) {{
                            window.mermaid.initialize({{
                                startOnLoad: false,
                                // 内容来自 LLM，不可信：strict 会 sanitize 标签、禁用交互
                                securityLevel: 'strict',
                                theme: 'base',
                                flowchart: {{htmlLabels: false}},
                                themeVariables: Object.assign({{fontFamily: '"Microsoft YaHei","微软雅黑","PingFang SC","Noto Sans CJK SC",sans-serif'}}, window._MMD_THEME_VARS)
                            }});
                        }}
                    }} catch (e) {{
                        console.error('[mermaid] initialize failed:', e);
                    }}
                }};

                function _mmdEnsure(cb) {{
                    if (window.mermaid && window.mermaid.render) {{ cb(); return; }}
                    if (window._mmdFailed) {{ cb(); return; }}
                    if (!window._mmdQueue) window._mmdQueue = [];
                    window._mmdQueue.push(cb);
                    if (window._mmdLoading) return;          // 已在加载中，排队即可
                    window._mmdLoading = true;
                    function settle() {{
                        window._mmdLoading = false;
                        window._mmdFailed = !(window.mermaid && window.mermaid.render);
                        var q = window._mmdQueue || []; window._mmdQueue = [];
                        for (var qi = 0; qi < q.length; qi++) {{ q[qi](); }}
                    }}
                    const loadMermaid = () => _mmdLoadScript(_MMD_LIB, function () {{ window._mmdApplyTheme(); settle(); }}, settle);
                    if (!document.createElementNS('http://www.w3.org/2000/svg','text').getBBox)
                        _mmdLoadScript(_MMD_METRICS, loadMermaid, settle);
                    else loadMermaid();
                }}

                // ===== mermaid 渲染并发限制：同时最多 2 个 render =====
                // mermaid render 含 layout 计算，多图（10+）同时全并发会形成长任务阻塞
                // 渲染主线程（"图表一多整卡卡死"）。信号量泵：_mmdActive < 2 时逐个取
                // job 执行，done() 回调释放名额并驱动下一轮。
                var _mmdWait = [];
                var _mmdActive = 0;
                function _pumpMmd() {{
                    while (_mmdActive < 2 && _mmdWait.length) {{
                        (function (job) {{
                            _mmdActive++;
                            job(function () {{ _mmdActive--; _pumpMmd(); }});
                        }})(_mmdWait.shift());
                    }}
                }}

                // roots：差量路径传入新增节点区间，只渲染新增的图（见 _scopeQuery 说明）。
                // 省略时退化为全文档扫描，供全量 updateContent 路径使用。
                let _mermaidPreviewId = 0;
                window._showMermaidOutline = function(token, data) {{
                    const el = document.querySelector('.mermaid-block[data-preview-id="' + token + '"]');
                    const svg = el?.querySelector('svg');
                    if (!svg) return;
                    const image = document.createElement('img');
                    image.className = 'mermaid-preview';
                    image.alt = Array.from(svg.querySelectorAll('text'), t => t.textContent).filter(Boolean).join('，');
                    image.style.width = '100%';
                    image.style.maxWidth = svg.style.maxWidth || '100%';
                    image.onload = function() {{
                        if (!el.isConnected || el.querySelector('svg') !== svg) return;
                        el.insertBefore(image, svg);
                        el.classList.add('mermaid-outlined');
                        reportHeightDebounced();
                    }};
                    image.src = 'data:image/svg+xml;base64,' + data;
                }};
                function renderMermaidBlocks(roots) {{
                    var blocks = window._scopeQuery(roots, '.mermaid-block[data-mermaid-src]');
                    if (!blocks.length) return;
                    _mmdEnsure(function () {{
                        if (!window.mermaid || !window.mermaid.render) {{
                            for (var ei=0; ei<blocks.length; ei++) blocks[ei].textContent='流程图未显示：渲染组件未能加载。';
                            if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                            return;
                        }}
                        for (var i = 0; i < blocks.length; i++) {{
                            (function (el) {{
                                if (el._mmdDone || el._mmdQueued) return;
                                el._mmdQueued = true;           // 入队防重（job 执行前的窗口期）
                                el._mmdDone = true;             // 流式追加不重复渲染
                                _mmdWait.push(function (done) {{
                                var decoded;
                                try {{
                                    // atob 按 ISO-8859-1 解码，直接用于 UTF-8 中文会 mojibake
                                    var bytes = Uint8Array.from(atob(el.getAttribute('data-mermaid-src')),
                                        function (c) {{ return c.charCodeAt(0); }});
                                    decoded = new TextDecoder('utf-8').decode(bytes);
                                }} catch (e) {{
                                    decoded = '';
                                }}
                                if (!decoded) {{ done(); return; }}
                                var rid = (el.id || 'mmd') + '-svg';
                                window.mermaid.render(rid, decoded).then(function (r) {{
                                    var svg = r && r.svg ? r.svg : String(r);
                                    if (svg.indexOf('<svg') < 0) throw new Error('no svg in result');
                                    var wasAtBottom = _dfxNearBottom(document.body);
                                    el.classList.remove('mermaid-pending');
                                    el.innerHTML = svg;
                                    const previewId = String(++_mermaidPreviewId);
                                    el.dataset.previewId = previewId;
                                    console.log('pywebview_action:outline_mermaid:' + previewId + ':' +
                                        _b64EncodeUtf8(new XMLSerializer().serializeToString(el.querySelector('svg'))));
                                    window._chartKeyOf(el); // 清空载荷前保留身份，供后续块级替换复用
                                    el.setAttribute('data-mermaid-src', '');   // 渲染完释放 b64
                                    if (window._attachChartToolbar) window._attachChartToolbar(el, 'mermaid');
                                    _autoScrollAfterAsyncRender(wasAtBottom);
                                    if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                                    done();
                                }})['catch'](function (e) {{
                                    el.classList.remove('mermaid-pending');
                                    el.innerHTML = '<div class="chart-failure"><span>流程图未显示：请检查 Mermaid 语法。</span><button type="button" class="code-btn" aria-label="复制图表源码" data-tooltip="复制图表源码" data-action="copy"><span class="ci ci-copy"></span></button></div>';
                                    el.querySelector('button').setAttribute('data-copy', el.getAttribute('data-mermaid-src'));
                                    // mermaid render 失败时会向 body 追加 error bomb SVG
                                    // （含「Syntax error in text」文案）。它不在卡片容器内，
                                    // innerHTML 全量重建清不掉，会逐轮流式累积，这里顺手移除。
                                    try {{
                                        var bombs = document.querySelectorAll('svg');
                                        for (var bi = 0; bi < bombs.length; bi++) {{
                                            if ((bombs[bi].textContent || '').indexOf('Syntax error in text') >= 0 &&
                                                !bombs[bi].closest('.mermaid-block')) {{
                                                bombs[bi].parentNode.removeChild(bombs[bi]);
                                            }}
                                        }}
                                    }} catch (ignored) {{ }}
                                    if (typeof _autoScrollAfterAsyncRender === 'function') _autoScrollAfterAsyncRender();
                                    if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                                    done();
                                }});
                                }});
                            }})(blocks[i]);
                        }}
                        _pumpMmd();
                    }});
                }}

                // ===== 图表节点暂存区（vault）：全量渲染时保全已渲染图表 =====
                // updateContent 用 innerHTML 整体重建正文，已渲染的 echarts/mermaid/katex
                // 节点被销毁，防重标记（_echartInited/_mmdDone）随节点丢失 → 所有图表重新
                // init/render（流式期间反复闪烁）+ 旧 echarts 实例不 dispose（孤儿实例泄漏，
                // 多图卡片 GPU 内存滚雪球 → 单卡白屏候选根因）。vault 机制：替换前按内容
                // key 把已渲染节点搬进 detached Map，替换后按 key 原节点回插——实例与渲染
                // 产物完整保留，零重建零闪烁。
                // key：ech 用 data-echarts-json（属性永久保留）；mmd/ktx 渲染成功后属性被
                // 清空，故首次 stash 时把 key 缓存在 el._chartKey 上，后续 stash 直接复用。
                window._chartKeyOf = function (el) {{
                    if (el._chartKey) return el._chartKey;
                    var b64 = el.getAttribute('data-echarts-json') || el.getAttribute('data-mermaid-src') || el.getAttribute('data-katex-src') || '';
                    if (!b64) return null;
                    var pfx = el.classList.contains('echarts-container') ? 'ech:' : (el.classList.contains('mermaid-block') ? 'mmd:' : 'ktx:');
                    el._chartKey = pfx + b64;
                    return el._chartKey;
                }};
                // ⚠️ 必须按节点类型分别判定。原实现
                //   `el._echartInited || el._mmdDone || !el.classList.contains('katex-pending')`
                // 对 echarts / mermaid 节点**恒为 true**：这两个 class 都不带
                // `katex-pending`，第三项 `!false` 直接短路为真。
                // 后果（两个 P0）：
                //   ① _restoreCharts 守卫把 innerHTML 重建后的**新**节点也当成
                //      "已回插"跳过 → vault 回插从未发生 → 每轮全量渲染后所有图表
                //      重新 init/render → 流式期间旧图表持续闪烁（用户可见现象）。
                //   ② _stashCharts 把未渲染节点也搬进 vault 并标 _chartStashed，
                //      从而跳过下方 dispose 兜底；节点随即被 innerHTML 销毁 →
                //      echarts 实例 + ResizeObserver 成孤儿。流式 N 轮 × M 图滚雪球
                //      → renderer 进程内存/GPU 资源耗尽 → 图表一多整卡白屏。
                // 仅 katex 路径（带 katex-pending）能走通，形成对照。
                window._chartReady = function (el) {{
                    var cl = el.classList;
                    if (cl.contains('echarts-container')) return !!el._echartInited;
                    if (cl.contains('mermaid-block')) return !!el._mmdDone;
                    // 流式骨架（chart-skeleton）：无内容可渲染，不入 vault
                    if (cl.contains('chart-streaming')) return false;
                    return !cl.contains('katex-pending');
                }};
                window._disposeChartNode = function (el) {{
                    if (!el) return;
                    try {{
                        if (el._chartRO) {{ el._chartRO.disconnect(); el._chartRO = null; }}
                    }} catch (e) {{ }}
                    try {{
                        if (el._chartInstance && typeof el._chartInstance.dispose === 'function') {{
                            el._chartInstance.dispose();
                        }}
                    }} catch (e) {{ }}
                    el._chartInstance = null;
                    el._echartInited = false;
                }};
                window._stashCharts = function (container) {{
                    if (!window.__chartVault) window.__chartVault = new Map();
                    var nodes = container.querySelectorAll('.echarts-container, .mermaid-block, .katex-block, .katex-inline');
                    for (var i = 0; i < nodes.length; i++) {{
                        var el = nodes[i];
                        var key = window._chartKeyOf(el);
                        if (!key) continue;
                        if (window._chartReady(el)) {{
                            var _prev = window.__chartVault.get(key);
                            if (_prev && _prev !== el) {{
                                window._disposeChartNode(_prev);   // 同内容覆盖前先释放旧实例
                            }}
                            el._chartStashed = true;
                            window.__chartVault.set(key, el);
                        }}
                    }}
                    // 未暂存的已 init echarts 节点将被 innerHTML 销毁：主动 dispose 堵孤儿实例泄漏
                    var _echs = container.querySelectorAll('.echarts-container');
                    for (var j = 0; j < _echs.length; j++) {{
                        var _e = _echs[j];
                        if (_e._echartInited && !_e._chartStashed) {{
                            window._disposeChartNode(_e);
                        }}
                    }}
                }};
                window._restoreCharts = function (container) {{
                    if (!window.__chartVault || !window.__chartVault.size) return;
                    var nodes = container.querySelectorAll('.echarts-container, .mermaid-block, .katex-block, .katex-inline');
                    for (var i = 0; i < nodes.length; i++) {{
                        var el = nodes[i];
                        // 已渲染（含本轮刚回插的 saved）→ 跳过；innerHTML 重建出的新节点
                        // 未渲染 → 走下方回插。原守卫对 echarts/mermaid 恒真，导致回插全失效。
                        if (window._chartReady(el)) continue;
                        var key = window._chartKeyOf(el);
                        if (!key || !window.__chartVault.has(key)) continue;
                        var saved = window.__chartVault.get(key);
                        if (!saved || !window._chartReady(saved)) continue;
                        el.parentNode.replaceChild(saved, el);
                        // 一次性回插：同内容多图（b64 相同）时后续节点走正常 init，
                        // 防同一 saved 节点被 replaceChild 挪位导致前一个位置留空白
                        window.__chartVault.delete(key);
                        // 回插的 echarts 实例适配新容器尺寸（detached 期间 RO 不触发，
                        // 重新入 DOM 后虽会恢复，但首帧尺寸可能仍是旧值，这里显式同步一次）
                        if (saved._chartInstance && typeof saved._chartInstance.resize === 'function') {{
                            try {{ saved._chartInstance.resize(); }} catch (e) {{ }}
                        }}
                    }}
                    // vault 上限控制：会话内图表反复改稿场景防 Map 无限涨。
                    // 裁剪必须连带 dispose——原实现只 delete 条目，被淘汰节点上的
                    // echarts 实例与 ResizeObserver 永久驻留（vault 是本进程主要泄漏点）。
                    if (window.__chartVault.size > 48) {{
                        var _vk = window.__chartVault.keys();
                        while (window.__chartVault.size > 24) {{
                            var _k = _vk.next().value;
                            var _drop = window.__chartVault.get(_k);
                            window.__chartVault.delete(_k);
                            window._disposeChartNode(_drop);
                        }}
                    }}
                }};

                // ===== echarts init 排队：rAF + 每帧时间预算，多图不同帧 init 不卡 JS 主线程 =====
                // 多图表回复（如可视化验证场景 10+ 图）同帧批量 init 会形成长任务阻塞渲染
                // 主线程，用户感知"图表一多整卡卡死"。rAF 队列把 init 摊到多帧。
                window._initOneEcharts = function (el) {{
                    try {{
                        var jsonB64 = el.getAttribute('data-echarts-json');
                        if (!jsonB64 || el._echartInited) return;
                        // atob() 默认按 ISO-8859-1 解码字节串，会破坏 UTF-8 中文。
                        // 用 TextDecoder('utf-8') 还原为正确字符串后再 JSON.parse，避免 mojibake。
                        var _bytes = Uint8Array.from(atob(jsonB64), function(c) {{ return c.charCodeAt(0); }});
                        var option = JSON.parse(new TextDecoder('utf-8').decode(_bytes));
                        // 复用同节点上的旧实例（vault 回插 / 重复扫描）：只 setOption，
                        // 不重复 init。echarts.init 对已初始化容器会抛 "There is a chart
                        // instance already initialized on the dom"，旧实现靠 try/catch 吞掉，
                        // 但那样每次都白跑一遍完整 init 开销。
                        var chart = el._chartInstance;
                        if (!chart || chart.isDisposed()) {{
                            chart = echarts.init(el, _CHART_IS_DARK ? 'dark' : undefined);
                            // Servo 0.8 的 offsetX/Y 可能仍是视口坐标。zrender 在冒泡阶段
                            // 读取它们，在图表自己的绘图区捕获事件并换算为图表逻辑像素。
                            var plotRoot = chart.getZr().painter.getViewportRoot();
                            function normalizePlotPointer(event) {{
                                var rect = plotRoot.getBoundingClientRect();
                                if (!rect.width || !rect.height) return;
                                Object.defineProperties(event, {{
                                    offsetX: {{ configurable: true, value: (event.clientX - rect.left) * chart.getWidth() / rect.width }},
                                    offsetY: {{ configurable: true, value: (event.clientY - rect.top) * chart.getHeight() / rect.height }}
                                }});
                            }}
                            ['mousemove','mousedown','mouseup','mouseout','pointermove','pointerdown','pointerup',
                             'pointerout','click','dblclick','contextmenu','wheel','mousewheel'].forEach(function(type) {{
                                plotRoot.addEventListener(type, normalizePlotPointer, true);
                            }});
                            el._chartInstance = chart; // setOption 可能失败，先登记供统一回收
                            // 优化点：原行为 RO 每次触发同步 chart.resize()，拖动窗口/
                            // 布局抖动时一帧内多次全量重排（与放大页已修的同源卡顿，
                            // 单次 74~130ms）。合并到 rAF 一帧一次：同一帧内多次触发
                            // 只跑一次 resize，最终尺寸不变（功能零变化），只消重复重排。
                            var _resizePending = false;
                            var _ro = new ResizeObserver(function() {{
                                if (_resizePending) return;
                                _resizePending = true;
                                requestAnimationFrame(function() {{
                                    _resizePending = false;
                                    try {{ if (chart && !chart.isDisposed()) chart.resize(); }} catch (e) {{ }}
                                }});
                            }});
                            // RO 必须持引用：节点被 innerHTML 销毁时若不 disconnect，
                            // RO 连同 target 常驻（本卡历史上最大的泄漏源之一，见
                            // _disposeChartNode）。
                            _ro.observe(el);
                            el._chartRO = _ro;
                        }}
                        // 欢迎插槽中的横轴常贴近画布边界，端点文字向内排，保留插件显式对齐。
                        if (document.body.classList.contains('welcome-page') && option.xAxis) {{
                            [].concat(option.xAxis).forEach(function(axis) {{
                                if (!axis || (axis.type && axis.type !== 'value') || axis.data) return;
                                var label = axis.axisLabel || (axis.axisLabel = {{}});
                                if (label.align || label.rotate) return;
                                if (!label.alignMaxLabel) label.alignMaxLabel = axis.inverse ? 'left' : 'right';
                                if (!label.alignMinLabel) label.alignMinLabel = axis.inverse ? 'right' : 'left';
                            }});
                        }}
                        // Servo 下 echarts 亮色主题 tooltip 是白底白框浅灰字 + 淡阴影，
                        // 在白色卡片背景上几乎不可见（用户报告「tooltip 显示不出来」）。
                        // 模型未显式指定 tooltip 外观时补高对比度默认值：深底白字，
                        // 深浅主题通用（图表查看器用 dark 主题所以一直正常）。
                        var _tips = option.tooltip ? [].concat(option.tooltip) : [];
                        for (var _ti = 0; _ti < _tips.length; _ti++) {{
                            var _t = _tips[_ti];
                            if (!_t || _t.show === false) continue;
                            if (!_t.backgroundColor) _t.backgroundColor = 'rgba(32,32,38,0.92)';
                            if (!_t.borderColor) _t.borderColor = 'rgba(255,255,255,0.12)';
                            if (!_t.borderWidth) _t.borderWidth = 1;
                            if (!_t.textStyle) _t.textStyle = {{}};
                            if (!_t.textStyle.color) _t.textStyle.color = '#f5f5f7';
                            if (!_t.extraCssText) _t.extraCssText = 'box-shadow:0 4px 16px rgba(0,0,0,0.3);border-radius:6px;';
                        }}
                        chart.setOption(option, true);   // notMerge：避免残留上一轮 series
                        el._echartInited = true;
                        el._chartInstance = chart;
                        el.classList.remove('chart-streaming', 'echarts-failed');
                        if (window._attachChartToolbar && !el._toolbarAttached) {{
                            window._attachChartToolbar(el, 'echarts');
                            el._toolbarAttached = true;
                        }}
                        // 高度回传：echarts 自带的 ResizeObserver 只监听容器自身尺寸，
                        // 不会带动 document.body 高度上报。多图卡片原先只靠
                        // updateContent 末尾 30~50ms 定时上报，而 _pumpEcharts 是 rAF
                        // 分帧的 —— 定时常在队列未排空时就触发，卡片高度偏小、底部
                        // 图表被裁。此处与 mermaid 对齐：单图完成即上报一次，
                        // _pumpEcharts 队列排空时再兜一次。
                        if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                    }} catch(e) {{
                        // JSON 不完整（流式半截）或 option 非法：保留占位骨架，内容补齐后
                        // 下一轮自然重试（b64 变 → key 变 → 新节点重新入队）。
                        // 原实现只 console.error，容器留 400px 空白 → 用户看到"图表区空一块"。
                        window._disposeChartNode(el);
                        el.classList.add('echarts-failed');
                        console.error('ECharts init error:', e);
                        // 与 mermaid 失败路径对齐：降级态也要上报，避免高度停在旧值
                        if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                    }}
                }};
                window.__echQueue = [];
                window.__echPumpBusy = false;
                window._queueEcharts = function (el) {{
                    if (el._echQueued) return;
                    el._echQueued = true;
                    window.__echQueue.push(el);
                    if (!window.__echPumpBusy) window._pumpEcharts();
                }};
                // 每帧固定 1 个 → 每帧 8ms 时间预算：单图延迟不变，但模型连吐数个
                // ```echarts 时可在一帧内 init 完 2~4 个，消掉"图表逐个蹦出"的拖沓感。
                window._ECH_FRAME_BUDGET_MS = 8;
                window._pumpEcharts = function () {{
                    if (window.__echPumpBusy) return;   // 防多个入口并发触发重复 rAF
                    window.__echPumpBusy = true;
                    requestAnimationFrame(function () {{
                        window.__echPumpBusy = false;
                        var wasAtBottom = _dfxNearBottom(document.body);
                        var _t0 = (window.performance && performance.now) ? performance.now() : Date.now();
                        while (window.__echQueue.length) {{
                            var el = window.__echQueue.shift();
                            el._echQueued = false;
                            if (el.isConnected) window._initOneEcharts(el);  // 节点已被后续全量替换销毁则静默跳过
                            var _now = (window.performance && performance.now) ? performance.now() : Date.now();
                            if (_now - _t0 >= window._ECH_FRAME_BUDGET_MS) break;
                        }}
                        _autoScrollAfterAsyncRender(wasAtBottom);
                        if (window.__echQueue.length) window._pumpEcharts();
                        else {{
                            if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                        }}
                    }});
                }};
                // ECharts 懒加载：骨架不再常驻 vendor，首次遇到图表块才加载，
                // 加载完成后回调重跑 _initEchartsIn（此时 window.echarts 已就绪）。
                function _echLoadScript(src, onOk) {{
                    if (!src) {{ onOk(); return; }}
                    var s = document.createElement('script');
                    s.src = src;
                    s.onload = onOk;
                    s.onerror = function () {{
                        // vendor 与 CDN 都不可达时不能只打日志：否则 _echLibLoading
                        // 恒 true、等待队列永不执行，容器永久停在 400px 空框，且后续
                        // 所有图表一起饿死（macOS 打包版实测）。清锁 + 清队列 + 熔断，
                        // 并给容器打失败标记，让用户看到原因而非空白。
                        console.error('[echarts] load failed: ' + src);
                        window._echLibLoading = false;
                        window._echLibQueue = [];
                        window._echLibFailed = true;
                        document.querySelectorAll('.echarts-container').forEach(function (el) {{
                            el.classList.add('echarts-failed');
                        }});
                        if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                    }};
                    document.head.appendChild(s);
                }}
                function _echartsEnsure(cb) {{
                    if (window.echarts) {{ cb(); return; }}
                    if (window._echLibFailed) return;   // 已判失败：不再排队重试（CDN 已断）
                    if (!window._echLibQueue) window._echLibQueue = [];
                    window._echLibQueue.push(cb);
                    if (window._echLibLoading) return;   // 已在加载中，排队即可
                    window._echLibLoading = true;
                    // wordcloud 是 echarts 插件，必须在 echarts 本体之后加载
                    _echLoadScript(_ECH_LIB, function () {{
                        _echLoadScript(_ECH_WORDCLOUD, function () {{
                            window._echLibLoading = false;
                            var q = window._echLibQueue || [];
                            window._echLibQueue = [];
                            for (var qi = 0; qi < q.length; qi++) {{ q[qi](); }}
                        }});
                    }});
                }}
                window._initEchartsIn = function (roots) {{
                    if (!window.echarts) {{
                        if (window._echLibFailed) {{
                            // 库加载失败后新落地的图表容器也要显示失败态，别留空框
                            window._scopeQuery(roots, '.echarts-container').forEach(function (el) {{
                                el.classList.add('echarts-failed');
                            }});
                            return;
                        }}
                        window._echartsEnsure(function () {{ window._initEchartsIn(roots); }});
                        return;
                    }}
                    // [T28] roots 为 null/undefined 时 _scopeQuery 退化全文档（全量路径兼容）
                    window._scopeQuery(roots, '.echarts-container').forEach(function(el) {{
                        var jsonB64 = el.getAttribute('data-echarts-json');
                        if (!jsonB64 || el._echartInited || el._echQueued) return;
                        window._queueEcharts(el);
                    }});
                }};

                function _katexEnsure(cb) {{
                    if (window.katex && window.katex.render) {{ cb(); return; }}
                    if (!window._katexQueue) window._katexQueue = [];
                    window._katexQueue.push(cb);
                    if (window._katexLoading) return;   // 已在加载中，排队即可
                    window._katexLoading = true;
                    if (!document.getElementById('katex-css') && _KATEX_CSS) {{
                        var link = document.createElement('link');
                        link.id = 'katex-css';
                        link.rel = 'stylesheet';
                        link.href = _KATEX_CSS;
                        document.head.appendChild(link);
                    }}
                    var s = document.createElement('script');
                    s.src = _KATEX_LIB;
                    s.onload = function () {{
                        window._katexLoading = false;
                        var q = window._katexQueue || [];
                        window._katexQueue = [];
                        for (var qi = 0; qi < q.length; qi++) {{ q[qi](); }}
                    }};
                    s.onerror = function () {{
                        // 加载失败：清队列，占位保持 pending 原样（流式下一轮可重试）
                        window._katexLoading = false;
                        window._katexQueue = [];
                    }};
                    document.head.appendChild(s);
                }}

                function renderKatexBlocks(roots) {{
                    var nodes = window._scopeQuery(roots, '.katex-pending[data-katex-src]');
                    if (!nodes.length) return;
                    _katexEnsure(function () {{
                        if (!window.katex || !window.katex.render) return;
                        for (var i = 0; i < nodes.length; i++) {{
                            (function (el) {{
                                if (el._katexDone) return;
                                el._katexDone = true;             // 流式重建防重
                                var bytes = Uint8Array.from(atob(el.getAttribute('data-katex-src')),
                                    function (c) {{ return c.charCodeAt(0); }});
                                var decoded = new TextDecoder('utf-8').decode(bytes);
                                var display = el.classList.contains('katex-block');
                                try {{
                                    // throwOnError:false → 非法 LaTeX 输出红色错误样式源码（GitHub 风格）
                                    katex.render(decoded, el, {{ throwOnError: false, displayMode: display }});
                                    el.setAttribute('data-katex-src', '');   // 渲染完释放 b64
                                    el.classList.remove('katex-pending');
                                }} catch (e) {{
                                    // 环境级异常（katex 未定义等）：退纯文本源码
                                    el.textContent = decoded;
                                    el.classList.remove('katex-pending');
                                }}
                                if (typeof _autoScrollAfterAsyncRender === 'function') _autoScrollAfterAsyncRender();
                                if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                            }})(nodes[i]);
                        }}
                    }});
                }}

                // 仅冻结被重建区域的折叠过渡。动态增删全局样式表会让 Servo 重播完成动画。
                function freezeCollapseTransitions(roots) {{
                    for (const root of roots) root.dataset.freezeCollapse = '';
                    requestAnimationFrame(() => {{
                        for (const root of roots) delete root.dataset.freezeCollapse;
                    }});
                }}

                function updateContent(newHtml) {{
                    if (window._dfxStreamNote) window._dfxStreamNote.hide();
                    const container = document.getElementById('content-placeholder');
                    if (container.innerHTML !== newHtml) {{
                        // 🐛 DOM 重建事务：必须在**任何** DOM 操作（_twReset / _stashCharts /
                        // _saveCharts）之前捕获锚点，否则捕获到的已是被钳制的位置。
                        _beginDomUpdate();
                        // 打字机：本次将整体替换增量节点，Python 侧 markdown 已含全部
                        // 文本（含尚未揭示部分）。[方案C] 用 _twFlush 替代 _twReset：
                        // 同一次 IPC 内先把未揭示缓冲立即上屏再整体替换，消除 flush 与
                        // 替换之间的帧间隙（替换前后文字量一致，高度不二段跳）。
                        if (typeof window._twFlush === 'function') window._twFlush();
                        // FLIP：替换前记录工具/思考区与正文容器的视口位置，
                        // 重排后用位移动画补间（消除"结束态弹到最顶上"的瞬移感）。
                        var _flipPrev = (typeof window._flipCapture === 'function') ? window._flipCapture() : null;
                        // 图表保全：替换前暂存已渲染图表节点（防闪烁 + 堵 echarts 孤儿实例泄漏）
                        window._stashCharts(container);
                        // 记录当前展开状态的思考块
                        // [PERF] 简洁模式：completed 思考块是 think-compact（无折叠），跳过 save
                        //       节省 querySelectorAll + Map 构造；非简洁模式行为不变
                        var expandedStates = null;
                        if (!window._toolCompactMode) {{
                            expandedStates = new Map();
                            container.querySelectorAll('.think-block').forEach(function(block) {{
                                expandedStates.set(_collapseKeyOf(block), block.dataset.expanded === 'true');
                            }});
                        }}

                        // ── 冻结折叠框 CSS transition 避免 DOM 重建时边框闪烁 ──
                        // container.innerHTML = newHtml 会销毁所有已有 DOM 节点，
                        // 重建后 restoreCollapsibleStates 设置 data-expanded 会触发
                        // 220ms 的 border-color transition（灰色→蓝色），导致可见闪烁。
                        freezeCollapseTransitions([container]);

                        // 🐛 修复：innerHTML 替换会重置 scrollTop=0 并触发 scroll 事件，
                        // 导致"置顶闪烁"和用户滚动后永久卡顶的问题。
                        // 解决方案：保存 scrollTop 前置位 + _userScrolledWithin 快照，
                        // innerHTML 后立即恢复滚动位置，避免 paint 间隙闪烁。
                        var _scrollThreshold = {AUTO_SCROLL_THRESHOLD};
                        var _prevScrollTop = document.body.scrollTop;
                        var _wasUserScrolled = window._userScrolledWithin;
                        // 🐛 修复（区域独立 II）：同步保存**正文容器**的 scrollTop——
                        // innerHTML 全量重写会把它重置为 0，而下方只恢复了 body 的。
                        // 思考/工具更新同样触发全量渲染，若不恢复，正文阅读位置
                        // 被抹成 0（上滚态卡顶）/被末尾置底拉到固定底部。
                        var _cpEl = document.getElementById('content-placeholder');
                        var _cpPrevTop = _cpEl ? _cpEl.scrollTop : 0;
                        // 🐛 修复（流式滚动位置重置）：同步保存工具区 scrollTop——
                        // reorganizeContent 增删/重排块导致 scrollHeight 变化时
                        // scrollTop 被钳制，位置丢失；恢复点见下方 _tcEl0 块。
                        var _tcEl0 = document.getElementById('tool-content');
                        var _tcPrevTop0 = _tcEl0 ? _tcEl0.scrollTop : 0;
                        // ── 平滑过渡：新内容以轻微透明度淡入，替代生硬闪烁 ──
                        // 在全量 DOM 替换前设 opacity 略低，替换后在 rAF 中恢复全透明，
                        // CSS transition 驱动平滑淡入效果，减轻 innerHTML 重建的视觉突兀感。
                        // 🛡️ 竞态防护：取消上轮残留的清理定时器
                        if (window._fadeCleanupTimer) {{
                            clearTimeout(window._fadeCleanupTimer);
                        }}
                        // 🐛 修复闪烁：有流式块或折叠框时跳过淡入淡出过渡。
                        // 原因：updateContent 全量重建 DOM 后，think-block / tool-block
                        // 短暂出现在 #content-placeholder（reorganizeContent 迁移前），
                        // opacity 0.88→1 的淡入会放大这个视觉跳变，产生闪烁。
                        // 任何"已有折叠框/工具块"的场景都应跳过淡入，保持视觉稳定。
                        var _hasStreaming = document.querySelector(
                            '#tool-content [data-streaming="true"], ' +
                            '#content-placeholder [data-streaming="true"]'
                        ) !== null;
                        var _hasCollapsible = document.querySelector(
                            '#tool-content .think-block, ' +
                            '#tool-content .tool-block, ' +
                            '#tool-content .think-streaming, ' +
                            '#tool-content .think-compact, ' +
                            '#content-placeholder .think-block, ' +
                            '#content-placeholder .tool-block, ' +
                            '#content-placeholder .think-streaming, ' +
                            '#content-placeholder .think-compact'
                        ) !== null;
                        if (_hasStreaming || _hasCollapsible) {{
                            container.style.opacity = '1';
                            container.style.transition = '';
                        }} else {{
                            // 先切 transition=none，强制 opacity 跳变到 0.88（避免上一轮 transition
                            // 未清理时产生 1→0.88 的淡出动画），再立即恢复 transition 用于后续淡入。
                            container.style.transition = 'none';
                            container.style.opacity = '0.88';
                            void container.offsetHeight;  // 强制同步样式，使跳变立即生效
                            container.style.transition = 'opacity 120ms ease';
                        }}
                        window._suppressScrollEvent = true;
                        try {{
                            // 骨架相位保全：常驻骨架节点不参与重建 —— 元素一旦脱离文档，
                            // CSS 动画会被取消并从 0 重播（每轮全量渲染都重置一次，观感
                            // 就是「播一段被重置」）。这里改为「清空其余子节点 + 新内容
                            // 插到骨架之前」，骨架全程留在文档中。
                            var _skelKeep = window._takeSkeleton(container);
                            if (_skelKeep) {{
                                // 本轮新内容是否仍需要骨架（未闭合围栏才会渲染骨架）
                                var _needSkel = newHtml.indexOf('chart-skeleton') >= 0;
                                var _n = container.firstChild;
                                while (_n) {{
                                    var _nx = _n.nextSibling;
                                    if (_n !== _skelKeep) container.removeChild(_n);
                                    _n = _nx;
                                }}
                                _skelKeep.insertAdjacentHTML('beforebegin', newHtml);
                                // 新 html 自带的骨架丢弃（保留常驻节点，动画连续）
                                var _skAll = container.querySelectorAll('.chart-skeleton');
                                for (var _si = 0; _si < _skAll.length; _si++) {{
                                    if (_skAll[_si] !== _skelKeep) _skAll[_si].remove();
                                }}
                                // 围栏已闭合（真图 / 降级代码块）：常驻骨架退场
                                if (!_needSkel && _skelKeep.parentNode) _skelKeep.remove();
                            }} else {{
                                container.innerHTML = newHtml;
                            }}
                        }} catch(e) {{
                            // 🆕 方案 C（#33）：innerHTML 替换异常时**不再 throw**——
                            // 原实现 re-throw 会导致调用方 JS 中断（后续渲染逻辑不执行），
                            // 消息卡片呈现空白（P0 回归根因候选之一）。
                            // 回退为 textContent 纯文本兜底：保证正文永远显示（即使 JS
                            // 异常也不空白），同时恢复透明度避免半透明残影。
                            console.error('updateContent innerHTML failed, fallback to textContent:', e);
                            container.style.opacity = '1';
                            container.style.transition = '';
                            try {{
                                container.textContent = newHtml;
                            }} catch(e2) {{
                                console.error('updateContent textContent fallback also failed:', e2);
                            }}
                        }}
                        // 图表保全：按 key 回插暂存节点（带 _echartInited/_mmdDone，后续 init 扫描天然跳过）
                        window._restoreCharts(container);
                        // 立即恢复滚动位置，防止浏览器在下一次 paint 时呈现 scrollTop=0
                        var _maxScroll = Math.max(0, document.body.scrollHeight - document.body.clientHeight);
                        document.body.scrollTop = Math.min(_prevScrollTop, _maxScroll);

                        // 包裹所有 <table>（不含 .code-table）到可横向滚动的容器中
                        container.querySelectorAll('table:not(.code-table):not(.layout-table)').forEach(function(table) {{
                            // 已被包裹则跳过（如多次调用 updateContent）
                            if (table.parentNode && table.parentNode.classList.contains('table-scroll-wrapper')) return;
                            var wrapper = document.createElement('div');
                            wrapper.className = 'table-scroll-wrapper';
                            table.parentNode.insertBefore(wrapper, table);
                            wrapper.appendChild(table);
                        }});

                        // 恢复展开状态并移除骨架屏动画
                        container.querySelectorAll('.think-content, .think-streaming-preview').forEach(content => {{
                            content.classList.remove('loading');
                        }});

                        restoreCollapsibleStates(container);

                        // 恢复展开状态
                        // [PERF] 简洁模式：expandedStates 为 null，跳过整段（think-compact 无折叠）
                        if (expandedStates) {{
                            container.querySelectorAll('.think-block').forEach(function(block) {{
                                var savedState = expandedStates.get(_collapseKeyOf(block));
                                if (savedState !== undefined) {{
                                    block.dataset.expanded = savedState ? 'true' : 'false';
                                    var body = block.querySelector('.cm-collapsible__body');
                                    if (body) {{
                                        body.style.height = savedState ? 'auto' : '0px';
                                        body.style.opacity = savedState ? '1' : '0';
                                    }}
                                }}
                            }});
                        }}

                        // 初始化 ECharts 图表（rAF 排队：每帧 1 个 init，多图不同帧不卡主线程）
                        window._initEchartsIn(container);

                        // 渲染 Mermaid 图表（内部按需懒加载 polyfill + mermaid）
                        if (typeof renderMermaidBlocks === 'function') renderMermaidBlocks();
                        // 渲染 KaTeX 公式（内部按需懒加载 katex，css 一次性注入）
                        if (typeof renderKatexBlocks === 'function') renderKatexBlocks();

                        // SVG / HTML widget 工具栏挂载（与 mermaid 同时机：全量重建后）
                        if (typeof renderWidgetToolbars === 'function') renderWidgetToolbars();
                        // 插件 fence：按需注入 assets + 按权限装配桥
                        if (typeof window._runFenceAssets === 'function') window._runFenceAssets();
                    if (typeof window._initWidgets === 'function') window._initWidgets();

                        // 将工具/思考块分流到独立滚动容器（仅简洁模式）
                        // 必须在 _suppressScrollEvent=false 之前执行，
                        // 否则移动 DOM 触发的 scroll 事件会错误标记 _userScrolledWithin=true
                        if (window._toolCompactMode) reorganizeContent();
                        document.querySelectorAll('.think-streaming-live').forEach(function(box) {{
                            box.scrollTop = box.scrollHeight;
                        }});

                        // 🐛 修复（区域独立 II）：所有影响正文高度的 DOM 操作（reorganize
                        // 搬移/折叠恢复/ECharts）完成后，恢复重建前的阅读位置。
                        // 钐到新 max（内容变短时不越界）；值实际变化才打 _progScroll
                        // （防 scroll 事件在 _suppressScrollEvent=false 后异步到达被
                        // 误判为用户滚动）；值未变不打标记（避免残留吞掉下次真实滚动）。
                        // 跟随态（_userScrolledUp=false）时下方 _autoScrollStreamingBody
                        // 置底会覆盖此值（正文有新内容需跟随）；上滚态则保持原位。
                        var _cpEl2 = document.getElementById('content-placeholder');
                        if (_cpEl2 && _cpPrevTop > 0) {{
                            var _cpMax = Math.max(0, _cpEl2.scrollHeight - _cpEl2.clientHeight);
                            var _cpTarget = Math.min(_cpPrevTop, _cpMax);
                            if (_cpEl2.scrollTop !== _cpTarget) {{
                                _progScroll(_cpEl2, _cpTarget);
                            }}
                        }}
                        // 🐛 修复（流式滚动位置重置）：恢复工具区滚动位置（钳制补偿）。
                        // save/restore 包裹场景下此处恢复的是中间态（流式块尚未
                        // restore 回来，scrollHeight 偏小），外层 save/restore 会做
                        // 最终恢复，两层取 min 不冲突；裸 updateContent 路径（无活跃
                        // 工具 DOM）此处即最终恢复。
                        if (_tcEl0 && _tcPrevTop0 > 0) {{
                            var _tcMax0 = Math.max(0, _tcEl0.scrollHeight - _tcEl0.clientHeight);
                            var _tcTarget0 = Math.min(_tcPrevTop0, _tcMax0);
                            if (_tcEl0.scrollTop !== _tcTarget0) {{
                                _progScroll(_tcEl0, _tcTarget0);
                            }}
                        }}

                        // 🐛 锚点复位（必须早于下方 auto-scroll）：跟随态由 auto-scroll
                        // 置底覆盖，上滚阅读态保持锚点位置，两者不互相打架。
                        _endDomUpdate();
                        // 🐛 修复：auto-scroll 延后到所有 DOM 操作（table 包裹、折叠框状态恢复、
                        // think-block 展开、ECharts 初始化、reorganizeContent）之后执行，
                        // 确保 scrollHeight 值反映最终渲染结果，避免因 collapsible 展开 /
                        // tool-block restore 等操作在 auto-scroll 后增加高度而导致的
                        // "滚不到底部"问题。
                        // 附加修复：打 auto-scroll 时间戳，让 scroll 事件回调识别
                        // 程序触发的滚动事件（解决 suppress=false 之后异步派发 scroll 的 race）。
                        // 此时 _suppressScrollEvent 仍为 true，所有 scroll 事件仍被抑制。
                        if (!_wasUserScrolled) {{
                            _autoScrollStreamingBody();
                            window._userScrolledWithin = false;
                        }} else {{
                            var _wasAtBottom = Math.abs(document.body.scrollHeight - document.body.scrollTop - document.body.clientHeight) < _scrollThreshold;
                            if (_wasAtBottom) {{
                                _autoScrollStreamingBody();
                                window._userScrolledWithin = false;
                            }}
                        }}
                        // 同步 _prevScrollTop，让 delta 检测有正确基线
                        window._prevScrollTop = document.body.scrollTop;
                        window._autoScrollTime = performance.now();
                        window._suppressScrollEvent = false;

                        // FLIP Play：重排（reorganizeContent 搬移工具/思考块）完成后，
                        // 把位置突变补间成平滑位移；入队串行，避免与归位/折叠动画叠加。
                        if (_flipPrev && typeof window._flipPlay === 'function') window._flipPlay(_flipPrev, 220);

                        // ── 恢复全透明度：在下一帧前 fade in，CSS transition 驱动平滑淡入 ──
                        // 🛡️ 竞态防护：递增 token + 定时器引用，防止连续 updateContent 时
                        // 上轮清理误清本轮 transition，或清理定时器残留导致 transition 提前消失。
                        // 🐛 修复闪烁：有流式块时跳过 fade-in transition（已在上述同步代码中跳过）
                        if (!_hasStreaming) {{
                            window._fadeToken = (window._fadeToken || 0) + 1;
                            var _thisFadeToken = window._fadeToken;
                            requestAnimationFrame(function() {{
                                container.style.opacity = '1';
                                // 动画完成后清理 transition，避免影响后续 resize 等操作
                                window._fadeCleanupTimer = setTimeout(function() {{
                                    if (window._fadeToken === _thisFadeToken) {{
                                        container.style.transition = '';
                                    }}
                                    window._fadeCleanupTimer = null;
                                }}, 130);
                                // 本轮清理定时器已注册，若下一轮 updateContent 在 130ms 内到达，
                                // 会在开头 clearTimeout 取消此定时器，同时 _fadeToken 递增使回调跳过。
                            }});
                        }}

                        // 使用延迟报告，确保浏览器布局完成
                        // [F5+B] 走防抖通道：坞态归位/折叠过渡期间由
                        // _collapsibleHeightReporting 抑制中间态，transitionend 终值
                        // 单报接管；16ms ≈ 1 帧，布局完成后即可上报。
                        setTimeout(() => reportHeightDebounced(), 16);
                    }}
                }}
                // ===== B1 差量渲染：追加闭合段到 DOM（不整块替换） =====
                // 移除所有 data-incremental="true" 的增量纯文本节点，
                // 再把新闭合的格式化 HTML 追加到 #content-placeholder 末尾。
                // 🐛 修复（正文尾部丢失）：tailHtml 参数——移除增量节点时
                // 会连带删除**未闭合的尾部文本**（尚未到 \\n\\n 的段落后半段），
                // 且新闭合段 HTML 不含它 → 尾部永久消失（用户可见"正文显示不全"）。
                // 因此 Python 端把未闭合尾部的**行内渲染 HTML**传进来，
                // 移除后重建增量节点保尾（innerHTML 注入，流式期间 markdown
                // 语法即时格式化，不再字面显示源码）。
                // ===== 流式图表骨架复用：保持 CSS 动画连续 =====
                // 未闭合的图表 fence 每轮都随 tail 重建，骨架节点被销毁又新建 →
                // CSS 动画每 150~500ms 重启一次，用户看到"骨架抖动"而非平滑的生成反馈。
                // 对策：移除增量节点前先把已有骨架摘出，重建后再挂回末尾——流式期间
                // 始终是同一个 DOM 节点，动画相位连续。
                // 取 container **直属**的常驻骨架（不移动节点）。元素一旦被
                // removeChild/appendChild 移出文档，CSS 动画会被取消并从 0 重播——
                // 旧实现每轮「摘出→挂回」正是「骨架播一段被重置」的根因。
                // 首轮骨架随 tailDiv 渲染，由 _reattachSkeleton 提升到直属位置，
                // 之后各轮原位不动 → 动画相位连续。
                window._takeSkeleton = function (container) {{
                    var kids = container.children;
                    for (var i = 0; i < kids.length; i++) {{
                        var el = kids[i];
                        if (el.classList && el.classList.contains('chart-skeleton')) return el;
                    }}
                    return null;
                }};
                // 本轮 HTML 是否已产出真图（fence 闭合）→ 骨架该退场了
                // ```widget 也走异步装配（base64 → 沙箱 iframe），骨架同样必须退场：
                // 只认 echarts/mermaid 时 widget 容器被判成「还没图」，骨架被
                // _reattachSkeleton 挂回末尾常驻，表现为「图表生成中…」永不消失。
                window._hasRealChartIn = function (html) {{
                    return !!html && (html.indexOf('echarts-container') >= 0 || html.indexOf('mermaid-block') >= 0 || html.indexOf('drifox-widget') >= 0 || html.indexOf('html-widget') >= 0);
                }};
                // 骨架落位：常驻节点原位不动（动画连续）；首轮从 tailDiv 提升一次；
                // 真图已出则退场。新内容一律插在骨架**之前**（见 updateContentAppend /
                // updateTailHtml），所以骨架始终是正文末尾那一个。
                window._reattachSkeleton = function (container, sk, newHtml, tailHtml, tailDiv) {{
                    var _inner = (tailDiv || container).querySelector('.chart-skeleton');
                    if (window._hasRealChartIn(newHtml) || window._hasRealChartIn(tailHtml)) {{
                        // 图表已闭合：常驻骨架与本轮新渲染的骨架都退场
                        if (sk && sk.parentNode) sk.parentNode.removeChild(sk);
                        if (_inner && _inner !== sk && _inner.parentNode) _inner.parentNode.removeChild(_inner);
                        return;
                    }}
                    if (sk) {{
                        // 已有常驻骨架：丢弃本轮新渲染的骨架，常驻节点不动
                        if (_inner && _inner !== sk && _inner.parentNode) _inner.parentNode.removeChild(_inner);
                        return;
                    }}
                    if (!_inner) return;
                    // 首轮：骨架随 tailDiv 渲染，提升到 container 直属位置（仅此一次移动）
                    if (_inner.parentNode) _inner.parentNode.removeChild(_inner);
                    container.appendChild(_inner);
                }};

                function updateContentAppend(newHtml, tailHtml) {{
                    if (window._dfxStreamNote) window._dfxStreamNote.hide();
                    const container = document.getElementById('content-placeholder');
                    if (!container) return;
                    // 打字机闸门：与 updateTailHtml 同款——缓冲未排空时挂起，
                    // 防未揭示文本随替换瞬间上屏（成块蹦字）。挂起期间的新文本
                    // 由 _gateExtra 记账，替换后原样补回，顺序天然正确。
                    if (typeof window._twGate === 'function'
                        && window._twGate(function () {{ updateContentAppend(newHtml, tailHtml); }})) return;
                    // 打字机：增量节点即将被移除并以格式化 HTML 重建（含未揭示文本），
                    // 丢弃揭示缓冲防重复追加。
                    if (typeof window._twReset === 'function') window._twReset();
                    // 常驻骨架（不移动）：新内容一律插在它**之前**，骨架始终是正文末尾那一个
                    var _skel = window._takeSkeleton(container);
                    // [T28] 差量基线：_from = 本轮新内容（新段 + tailDiv）的起始下标
                    var _from = container.children.length;
                    if (_skel) {{
                        var _si = Array.prototype.indexOf.call(container.children, _skel);
                        if (_si >= 0) _from = _si;
                    }}
                    // 段落分隔已由本次渲染的 HTML 表达，清掉挂起分段标记
                    container.removeAttribute('data-pending-break');
                    // 追加格式化 HTML（含 table 包裹等后续处理）
                    if (_skel) _skel.insertAdjacentHTML('beforebegin', newHtml);
                    else container.insertAdjacentHTML('beforeend', newHtml);
                    // 🐛 修复（正文尾部丢失）：未闭合尾部重建为增量渲染节点。
                    // ⚠️ 用 <div> 而非 <p> 包裹：tailHtml 是 md.convert 产物
                    // （含 <p>/<h1>/<ul>/<pre> 等块级元素），<p> 内嵌块级会触发
                    // HTML 解析器自动闭合/提升，导致 DOM 结构错乱。
                    if (tailHtml) {{
                        var tailDiv = document.createElement('div');
                        tailDiv.setAttribute('data-incremental', 'true');
                        // [B1] data-rendered 标记：_append_text_incremental 检测到
                        // 该标记时不再 textContent 原地追加（会抹掉已渲染的 HTML），
                        // 改为新建纯文本增量节点。
                        tailDiv.setAttribute('data-rendered', 'true');
                        tailDiv.innerHTML = tailHtml;
                        if (_skel) container.insertBefore(tailDiv, _skel);
                        else container.appendChild(tailDiv);
                    }}
                    // [T28] 在删除旧增量节点**之前**取 roots：旧增量都在 _from 之前
                    // 不在区间内，roots = 本轮新增的顶层节点（新段 + tailDiv），
                    // 且此刻仍挂在文档内（引用有效）。
                    var roots = window._nodesSince(container, _from);
                    // 🐛 修复（阅读位置被钳制）：旧增量节点改为**最后**删除。
                    // 「先删后插」会让容器 scrollHeight 瞬时塌陷，浏览器把 scrollTop 钳到
                    // 更小的 max；先插新内容再删旧的，高度单调不减，没有钳制机会。
                    container.querySelectorAll('[data-incremental="true"]').forEach(function(el) {{
                        if (el !== tailDiv) el.remove();
                    }});
                    // 骨架挂回末尾（图表仍在生成中）→ CSS 动画相位连续，不抖动
                    window._reattachSkeleton(container, _skel, newHtml, tailHtml, typeof tailDiv !== 'undefined' ? tailDiv : null);
                    // 🐛 修复（思考块滞留正文）：与全量 updateContent 对齐——简洁模式下
                    // 差量追加的思考/工具块立即搬移到"工具与思考"区，否则滞留
                    // #content-placeholder，视觉上"思考内容在正文闪现，随后消失回折叠区"。
                    if (window._toolCompactMode) reorganizeContent();
                    // 包裹所有 <table>（不含 .code-table）到可横向滚动的容器中
                    // [T28] 八个后处理全部收窄到 roots 作用域（O(新增段)，替代全文扫描）
                    // 🐛 修复（shimmer 滞留）：差量新增的思考块自带 loading class
                    // （Python 渲染产物），原只在全量渲染清理——流式差量期间
                    // 折叠块 background-position 动画持续逐帧重绘。与全量对齐清理。
                    container.querySelectorAll('.think-content, .think-streaming-preview').forEach(function (content) {{
                        content.classList.remove('loading');
                    }});
                    window._wrapTablesIn(roots);
                    // 恢复展开状态
                    restoreCollapsibleStates(roots);
                    // 同步滚动到底（流式期间通常期望跟到底部）
                    {_stream_follow_js("_autoScrollStreamingBody()")}
                    // 初始化 ECharts 图表（追加的闭合段可能含 echarts 代码块；rAF 排队）
                    window._initEchartsIn(roots);
                    // 渲染 Mermaid 图表（追加的闭合段可能含 ```mermaid 代码块）
                    if (typeof renderMermaidBlocks === 'function') renderMermaidBlocks(roots);
                    // 渲染 KaTeX 公式（追加的闭合段可能含公式）
                    if (typeof renderKatexBlocks === 'function') renderKatexBlocks(roots);
                    // SVG / HTML widget 工具栏挂载（同上时机）
                    if (typeof renderWidgetToolbars === 'function') renderWidgetToolbars(roots);
                    // 插件 fence：追加的闭合段可能带入新的插件 fence
                    if (typeof window._runFenceAssets === 'function') window._runFenceAssets(roots);
                    if (typeof window._initWidgets === 'function') window._initWidgets(roots);
                    // 使用延迟报告，确保浏览器布局完成
                    setTimeout(() => reportHeightDebounced(), 30);
                }}
                // ===== 差量收尾：流式思考块就地定稿 =====
                // 结束这一拍不再整页替换 innerHTML：只把仍处流式态的 .think-streaming
                // 按 data-flip-key 位置键（流式态与完成态共用同一 ordinal）替换成
                // 完成态折叠框。稳定区与正文段落完全不动 → 没有整体重排闪动。
                function finalizeStreamingBlocks(replacements) {{
                    try {{
                        var keys = Object.keys(replacements || {{}});
                        if (!keys.length) return;
                        var cp = document.getElementById('content-placeholder');
                        var tc = document.getElementById('tool-content');
                        for (var i = 0; i < keys.length; i++) {{
                            var idx = keys[i];
                            var el = document.querySelector('.think-streaming[data-streaming="true"][data-flip-key="think-' + idx + '"]');
                            if (!el) continue;
                            var tmp = document.createElement('div');
                            tmp.innerHTML = replacements[idx];
                            var nb = tmp.firstElementChild;
                            if (!nb) continue;
                            // 标记为恢复块：跳过 CSS 入场动画，避免“消失→重现”闪烁
                            nb.setAttribute('data-restored', 'true');
                            el.parentNode.replaceChild(nb, el);
                            // 简洁模式：完成态思考块归属“工具与思考”区（与
                            // _maybe_finish_thinking_for_tool 的处理保持一致）
                            if (window._toolCompactMode && tc && nb.parentNode === cp) {{
                                tc.appendChild(nb);
                            }}
                        }}
                        if (window._toolCompactMode && typeof reorganizeContent === 'function') reorganizeContent();
                        if (typeof reportHeightDebounced === 'function') setTimeout(function () {{ reportHeightDebounced(); }}, 30);
                    }} catch (e) {{
                        if (window.console) console.log('finalize-failed:' + e);
                    }}
                }}
                // ===== B5 块级补丁通道（新渲染管线专用，旧路径不调用） =====
                // Python 侧把消息渲染成 BlockRender 列表，用前缀/后缀 diff 算出
                // splice 指令，这里只做机械替换：从 base 起删 delete 个子节点，
                // 再插入 items。节点一一对应，不做任何"稳定区猜测"。
                //
                // 节点契约（与 widgets/render/blocks.py 对应）：
                //   data-block-index  该容器内的序号，splice 后按序重排
                //   data-block-key    内容指纹；kind/home 变化时 key 不变但节点要重建
                //   data-block-kind   text / reasoning / tool / image / custom
                // 每个 block 包一层 <div data-block-*>，包装层是 patch 的锚点，
                // 因此**不要**把 wrapper 的 display 改成 contents（会让子节点数量
                // 与 block 数脱钩，splice 立即错位）。
                // 起点随调用 ID 保存。只裁剪正在揭示的字形，分组搬移不会重启 CSS 动画。
                const toolEntryClocks = new Map();
                const activeToolLabels = new Map();
                let toolEntryFrame = 0;
                function paintToolLabel(label, entry, now) {{
                    const step = Math.max(0, Math.min(entry.steps, Math.floor((now - entry.start) * entry.steps / entry.ms)));
                    if (step !== entry.shown) {{
                        entry.shown = step;
                        label.style.clipPath = step === entry.steps ? '' : 'inset(0 ' + (100 - 100 * step / entry.steps) + '% 0 0)';
                    }}
                    return step < entry.steps;
                }}
                function paintToolEntries() {{
                    toolEntryFrame = 0;
                    const now = performance.now();
                    for (const [label, entry] of activeToolLabels) {{
                        if (!label.isConnected || !paintToolLabel(label, entry, now)) activeToolLabels.delete(label);
                    }}
                    if (activeToolLabels.size) toolEntryFrame = requestAnimationFrame(paintToolEntries);
                }}
                function revealToolLabel(label, start, now) {{
                    const entry = {{start, shown: -1, ms: parseFloat(label.style.getPropertyValue('--enter-duration')),
                        steps: parseInt(label.style.getPropertyValue('--enter-steps'), 10)}};
                    if (paintToolLabel(label, entry, now)) {{
                        activeToolLabels.set(label, entry);
                        if (!toolEntryFrame) toolEntryFrame = requestAnimationFrame(paintToolEntries);
                    }} else activeToolLabels.delete(label);
                }}
                function revealToolCount(count, preview, clock, now) {{
                    if (!clock || !count?.hasAttribute('data-tool-count')) return;
                    // 计数首次出现时才定起点；节点重建、新数字到达都沿用同一时间线。
                    const previewEnd = clock.preview + parseFloat(preview.style.getPropertyValue('--enter-duration'));
                    clock.countStart = Math.max(clock.countStart ?? now, previewEnd);
                    clock.countMs ??= count.style.getPropertyValue('--enter-duration');
                    clock.countSteps ??= count.style.getPropertyValue('--enter-steps');
                    count.style.setProperty('--enter-duration', clock.countMs);
                    count.style.setProperty('--enter-steps', clock.countSteps);
                    revealToolLabel(count, clock.countStart, now);
                }}
                window._clearToolEntries = function () {{
                    if (toolEntryFrame) cancelAnimationFrame(toolEntryFrame);
                    toolEntryFrame = 0;
                    for (const label of activeToolLabels.keys()) label.style.clipPath = '';
                    activeToolLabels.clear();
                    toolEntryClocks.clear();
                }};
                function updateToolPreview(preview, text, nextPreview) {{
                    const clock = preview.closest('[data-block-wrapper]')?._toolEntry;
                    if (nextPreview && clock?.waiting && !nextPreview.hasAttribute('data-awaiting-args')) {{
                        clock.waiting = false;
                        preview.removeAttribute('data-awaiting-args');
                        if (text !== preview.textContent) {{
                            clock.preview = Math.max(performance.now(), clock.titleEnd);
                            preview.style.setProperty('--enter-duration', nextPreview.style.getPropertyValue('--enter-duration'));
                            preview.style.setProperty('--enter-steps', nextPreview.style.getPropertyValue('--enter-steps'));
                            const now = performance.now();
                            revealToolLabel(preview, clock.preview, now);
                            revealToolCount(preview.parentElement.querySelector('[data-tool-count]'), preview, clock, now);
                        }}
                    }}
                    if (clock) clock.text = text;
                    if (preview.textContent === text) return;
                    preview.firstChild.nodeValue = text;
                    for (const band of preview.children) band.dataset.text = text;
                }}
                function _applyBlockMeta(el, item, index) {{
                    el.setAttribute('data-block-index', String(index));
                    el.setAttribute('data-block-key', item.key || '');
                    el.setAttribute('data-block-kind', item.kind || '');
                }}
                window._blockNodes = function (container) {{
                    // 只认包装层：其它节点（流式占位 / 骨架 / 增量文本 /
                    // JS 注入的工具完成框——它也带 data-block-key，但 key 是
                    // render_tool_block 内层指纹，与 patch 的 key 不同尺度）不参与 splice。
                    var out = [];
                    var kids = container.children;
                    for (var i = 0; i < kids.length; i++) {{
                        if (kids[i].hasAttribute && kids[i].hasAttribute('data-block-wrapper')) out.push(kids[i]);
                        else if (kids[i].classList.contains('dfx-group-body')) {{
                            var items = kids[i].firstElementChild.children;
                            for (var j=0; j<items.length; j++) out.push(items[j]);
                        }}
                    }}
                    return out;
                }};
                const widgetSelector = '.html-widget[data-html-key],.drifox-widget[data-widget-src]';
                const widgetKey = el => el.dataset.htmlKey || el.dataset.widgetSrc;
                // Servo 移动已连接的 iframe 祖先也会重载子页面。流式追加时把已完成的
                // 围栏留在原父节点，只在它们之间更新文字、占位和新图表。
                function updateAroundWidgets(parent, next, includeCharts = false) {{
                    const selector = includeCharts ? widgetSelector + ',.echarts-container,.mermaid-block' : widgetSelector;
                    const keyOf = el => widgetKey(el) || window._chartKeyOf(el);
                    const mounted = Array.from(parent.querySelectorAll(selector));
                    if (!mounted.length || mounted.some(el => el.parentNode !== parent)) return false;
                    const slots = Array.from(next.querySelectorAll(selector));
                    if (!mounted.every((el, i) => slots[i]?.parentNode === next && keyOf(el) === keyOf(slots[i]))) {{
                        return false;
                    }}
                    const anchors = new Set(mounted);
                    const matches = new Map(mounted.map((el, i) => [slots[i], el]));
                    let cursor = parent.firstChild;
                    for (const child of Array.from(next.childNodes)) {{
                        const anchor = matches.get(child);
                        if (anchor) {{
                            while (cursor !== anchor) {{
                                const stale = cursor;
                                cursor = cursor.nextSibling;
                                stale.remove();
                            }}
                            cursor = anchor.nextSibling;
                        }} else if (cursor && !anchors.has(cursor)) {{
                            const old = cursor;
                            cursor = cursor.nextSibling;
                            if (!old.isEqualNode(child)) old.replaceWith(child);
                        }} else {{
                            parent.insertBefore(child, cursor);
                        }}
                    }}
                    while (cursor) {{
                        const stale = cursor;
                        cursor = cursor.nextSibling;
                        stale.remove();
                    }}
                    return true;
                }}
                window._v2WidgetCarry = null;
                window._v2PrepareWidgetCarry = function () {{
                    const roots = [document.getElementById('content-placeholder'), document.getElementById('tool-content')];
                    const nodes = [];
                    for (const root of roots) {{
                        if (!root) continue;
                        for (const widget of root.querySelectorAll('.drifox-widget[data-widget-src],.html-widget[data-html-key]')) {{
                            nodes.push(widget);
                        }}
                    }}
                    if (!nodes.length || typeof document.body.moveBefore !== 'function') return;
                    const content = document.getElementById('content-placeholder');
                    const holder = document.createElement('div');
                    holder.setAttribute('aria-hidden', 'true');
                    holder.style.cssText = 'position:fixed;left:-100000px;top:0;width:'
                        + Math.max(1, content ? content.clientWidth : 1) + 'px;visibility:hidden;pointer-events:none;';
                    document.body.appendChild(holder);
                    const widgets = new Map();
                    for (const widget of nodes) {{
                        const key = widget.dataset.htmlKey || widget.dataset.widgetSrc;
                        if (!key) continue;
                        if (!widgets.has(key)) widgets.set(key, []);
                        widgets.get(key).push(widget);
                        holder.moveBefore(widget, null);
                    }}
                    window._v2WidgetCarry = {{ holder, widgets }};
                }};
                window._v2FinishWidgetCarry = function () {{
                    const carry = window._v2WidgetCarry;
                    if (!carry) return;
                    for (const widgets of carry.widgets.values()) {{
                        for (const widget of widgets) {{
                            if (widget.parentNode === carry.holder) widget.remove();
                        }}
                    }}
                    carry.holder.remove();
                    window._v2WidgetCarry = null;
                }};
                window.patchBlocks = function (containerId, ops) {{
                    var container = document.getElementById(containerId);
                    if (!container || !ops) return;
                    var nodes = window._blockNodes(container);
                    var base = Math.max(0, Math.min(nodes.length, ops.base | 0));
                    var del = Math.max(0, Math.min(nodes.length - base, ops.delete | 0));
                    var items = ops.items || [];
                    // 同一运行行只更新预览文字与徽标，保留预览元素上的脉冲动画。
                    if (del === 1 && items.length === 1 && items[0].kind === 'tool') {{
                        const wrapper = nodes[base];
                        const row = wrapper?.firstElementChild;
                        if (row?.matches('.tool-streaming-block[data-streaming="true"]')) {{
                            const template = document.createElement('template');
                            template.innerHTML = items[0].html;
                            const next = template.content.firstElementChild;
                            if (next?.matches('.tool-streaming-block') &&
                                row.dataset.toolCallId && row.dataset.toolCallId === next.dataset.toolCallId &&
                                row.dataset.toolName === next.dataset.toolName &&
                                row.firstElementChild.firstElementChild.isEqualNode(next.firstElementChild.firstElementChild) &&
                                row.querySelector('.tool-progress-title').textContent === next.querySelector('.tool-progress-title').textContent) {{
                                row.dataset.streaming = next.dataset.streaming;
                                const preview = row.querySelector('.tool-streaming-preview');
                                const nextPreview = next.querySelector('.tool-streaming-preview');
                                updateToolPreview(preview, nextPreview.textContent, nextPreview);
                                const oldBadge = row.querySelector('.tool-streaming-badge');
                                const badge = next.querySelector('.tool-streaming-badge');
                                const clock = wrapper._toolEntry;
                                if (oldBadge?.hasAttribute('data-tool-count') && badge?.hasAttribute('data-tool-count')) {{
                                    oldBadge.firstChild.data = badge.textContent;
                                }} else {{
                                    oldBadge?.remove();
                                    if (badge) {{
                                        row.appendChild(badge);
                                        revealToolCount(badge, preview, clock, performance.now());
                                    }}
                                }}
                                _applyBlockMeta(wrapper, items[0], base);
                                reportHeightDebounced();
                                return;
                            }}
                        }}
                    }}
                    // 删除段：按已存在的 block 节点计（不是 children 下标）。
                    // 按内容匹配已渲染图表，插入后释放未匹配的实例与 ResizeObserver。
                    // 🐛 折叠态 + 已加载 body 迁移（见 _carryCollapseState）：原地删除前
                    // 按稳定身份快照，插入后回填，插入 DOM 时即终态。
                    var _victims = [];
                    for (var vi = 0; vi < del; vi++) {{
                        if (nodes[base + vi]) _victims.push(nodes[base + vi]);
                    }}
                    var carried = (typeof window._carryCollapseState === 'function'
                        && window._carryCollapseState(_victims)) || {{}};
                    const runningRows = new Map();
                    // iframe 即使回插同一节点也会在 detach 时重载。保留旧树到新壳
                    // 接入文档，按围栏内容逐个 moveBefore，以延续子页面和 CSS 动画。
                    const widgets = window._v2WidgetCarry?.widgets || new Map();
                    var reuse = new Map();
                    for (var i = 0; i < del; i++) {{
                        var victim = nodes[base + i];
                        if (victim && victim.parentNode) {{
                            if (victim.firstElementChild?.matches('.tool-streaming-block')) {{
                                const callId = victim.firstElementChild.dataset.toolCallId;
                                if (callId) {{
                                    const preview = victim.querySelector('.tool-streaming-preview');
                                    runningRows.set(callId, {{
                                        title: victim.querySelector('.tool-progress-title')?.textContent,
                                        preview: preview?.textContent,
                                        clip: preview ? getComputedStyle(preview).clipPath : 'none'
                                    }});
                                }}
                            }}
                            if (typeof window._disposeChartNode === 'function') {{
                                var _olds = victim.querySelectorAll('.echarts-container,.mermaid-block');
                                for (var oi = 0; oi < _olds.length; oi++) {{
                                    var old = _olds[oi], id = window._chartKeyOf(old);
                                    if (id && window._chartReady(old)) {{
                                        if (!reuse.has(id)) reuse.set(id, []);
                                        reuse.get(id).push(old);
                                    }} else window._disposeChartNode(old);
                                }}
                            }}
                            for (const widget of victim.querySelectorAll(widgetSelector)) {{
                                const key = widgetKey(widget);
                                if (!widgets.has(key)) widgets.set(key, []);
                                widgets.get(key).push(widget);
                            }}
                        }}
                    }}
                    // 插入段：锚点必须是「删除后仍存活的 wrapper」。
                    // ⚠️ 不能简单用 nodes[base+del] 兜底 append：工具区里还有 JS 注入
                    // 的工具运行框（data-streaming，非 wrapper），append 会把新块排到
                    // 它们之后 → 运行框看起来「跑到思考上面」，下一批 patch 又移回来，
                    // 表现为运行框位置来回跳（2026-10-30 用户实测）。base==0 时插到
                    // 容器最前，保证新块仍在运行框之前。
                    var anchor = null;
                    var _after = nodes[base + del] || null;
                    var dest = container;
                    if (_after && _after.parentNode) {{
                        dest = _after.parentNode;
                        anchor = _after;
                    }} else if (base > 0) {{
                        var _prev = nodes[base - 1];
                        if (_prev && _prev.parentNode) {{ dest = _prev.parentNode; anchor = _prev.nextSibling; }}
                    }} else {{
                        anchor = container.firstChild;
                    }}
                    var frag = document.createDocumentFragment();
                    var made = [];
                    for (var j = 0; j < items.length; j++) {{
                        var item = items[j];
                        var wrap = document.createElement('div');
                        wrap.setAttribute('data-block-wrapper', '1');
                        wrap.innerHTML = item.html || '';
                        // 重建运行行时延续同一明暗周期，避免密集补丁把文字停在起始亮度。
                        if (item.kind === 'tool' && wrap.firstElementChild?.classList.contains('tool-streaming-block')) {{
                            const now = performance.now();
                            const callId = wrap.firstElementChild.dataset.toolCallId;
                            const title = wrap.querySelector('.tool-progress-title');
                            const preview = wrap.querySelector('.tool-streaming-preview');
                            if (document.head.hasAttribute('data-tool-activity') && !matchMedia('(prefers-reduced-motion: reduce)').matches) {{
                                const waiting = preview.hasAttribute('data-awaiting-args');
                                const titleEnd = now + parseFloat(title.style.getPropertyValue('--enter-duration'));
                                const clock = toolEntryClocks.get(callId) ?? {{start: now, titleEnd, preview: titleEnd, waiting}};
                                if (clock.waiting && !waiting && clock.text !== preview.textContent) clock.preview = Math.max(now, clock.titleEnd);
                                clock.waiting = waiting;
                                clock.text = preview.textContent;
                                if (callId) toolEntryClocks.set(callId, clock);
                                wrap._toolEntry = clock;
                                revealToolLabel(title, clock.start, now);
                                revealToolLabel(preview, clock.preview, now);
                                revealToolCount(wrap.querySelector('[data-tool-count]'), preview, clock, now);
                                wrap.style.setProperty('--tool-sweep-delay', (clock.start + {TOOL_SWEEP_DELAY_MS} - now) + 'ms');
                            }}
                        }}
                        const result = wrap.firstElementChild;
                        if (result?.matches('.tool-block:not(.tool-streaming-block)')) toolEntryClocks.delete(result.dataset.toolCallId);
                        if (item.kind === 'tool' && result?.matches('.tool-block:not(.tool-streaming-block)') &&
                            runningRows.has(result.dataset.toolCallId) && !matchMedia('(prefers-reduced-motion: reduce)').matches) {{
                            const prior = runningRows.get(result.dataset.toolCallId);
                            result.dataset.justCompleted = '';
                            requestAnimationFrame(() => setTimeout(() => {{
                                delete result.dataset.justCompleted;
                            }}, {TOOL_RESULT_APPEAR_MS}));
                            const title = result.querySelector('.tool-result-title');
                            if (title && title.textContent !== prior.title) {{
                                title.dataset.changed = '';
                            }}
                            const preview = result.querySelector('.tool-result-preview');
                            if (preview && prior.preview && prior.preview !== preview.textContent.trim()) {{
                                const incoming = document.createElement('span');
                                while (preview.firstChild) incoming.appendChild(preview.firstChild);
                                incoming.className = 'tool-preview-incoming';
                                const outgoing = document.createElement('span');
                                outgoing.className = 'tool-preview-outgoing';
                                outgoing.setAttribute('aria-hidden', 'true');
                                outgoing.dataset.text = prior.preview;
                                outgoing.style.clipPath = prior.clip;
                                preview.append(incoming, outgoing);
                                outgoing.addEventListener('animationend', () => outgoing.remove(), {{once: true}});
                            }}
                        }}
                        if (reuse.size) {{
                            var fresh = wrap.querySelectorAll('.echarts-container,.mermaid-block');
                            for (var ri=0; ri<fresh.length; ri++) {{
                                var slot = fresh[ri], matches = reuse.get(window._chartKeyOf(slot));
                                if (matches && matches.length) slot.parentNode.replaceChild(matches.shift(), slot);
                            }}
                        }}
                        _applyBlockMeta(wrap, item, base + j);
                        frag.appendChild(wrap);
                        made.push(wrap);
                    }}
                    reuse.forEach(function(rest) {{ rest.forEach(window._disposeChartNode); }});
                    if (made.length) freezeCollapseTransitions(made);
                    const prior = _victims[0];
                    if (_victims.length === 1 && made.length === 1 && items[0].kind === 'text' &&
                        prior.dataset.blockKind === 'text' && updateAroundWidgets(prior, made[0])) {{
                        _applyBlockMeta(prior, items[0], base);
                        made[0] = prior;
                        _victims.length = 0;
                    }} else {{
                        dest.insertBefore(frag, anchor);
                    }}
                    if (widgets.size && typeof dest.moveBefore === 'function') {{
                        for (const wrap of made) {{
                            for (const slot of wrap.querySelectorAll(widgetSelector)) {{
                                const saved = widgets.get(widgetKey(slot))?.shift();
                                if (saved && saved !== slot) {{
                                    slot.parentNode.moveBefore(saved, slot);
                                    slot.remove();
                                }}
                            }}
                        }}
                    }}
                    for (const victim of _victims) victim.remove();
                    // 新块已有序号。只更新发生位移的旧后缀，避免重复写祖先属性导致 SVG 重新栅格化。
                    var shift = items.length - del;
                    if (shift) {{
                        for (var k = base + del; k < nodes.length; k++) {{
                            nodes[k].setAttribute('data-block-index', String(k + shift));
                        }}
                    }}
                    // 新节点的后处理：表格包裹 / 图表初始化 / 公式 / 工具块栏 / 折叠态恢复
                    if (made.length && typeof window._wrapTablesIn === 'function') window._wrapTablesIn(made);
                    if (made.length && typeof window._initEchartsIn === 'function') window._initEchartsIn(made);
                    if (made.length && typeof renderMermaidBlocks === 'function') renderMermaidBlocks(made);
                    if (made.length && typeof renderKatexBlocks === 'function') renderKatexBlocks(made);
                    if (made.length && typeof renderWidgetToolbars === 'function') renderWidgetToolbars(made);
                    if (made.length && typeof window._runFenceAssets === 'function') window._runFenceAssets(made);
                    if (made.length && typeof window._initWidgets === 'function') window._initWidgets(made);
                    // 折叠态 / body 回填（必须在 restoreCollapsibleStates 之前：回填后
                    // data-expanded 已是 true 且已清 lazy-body 标记，restore 直接走终态分支，
                    // 不会发起懒注入重请求把 body 清空重灌）
                    if (made.length && typeof window._restoreCarriedCollapse === 'function') {{
                        window._restoreCarriedCollapse(made, carried);
                    }}
                    if (made.length && typeof restoreCollapsibleStates === 'function') restoreCollapsibleStates(made);
                    if (typeof reportHeightDebounced === 'function') setTimeout(function () {{ reportHeightDebounced(); }}, 30);
                }};
                // ===== B5.2 流式纯文本尾态（活动块增量落地） =====
                // Python 侧 _perform_update_v2 对活动 text 块启用：首帧把全量纯文本
                // 灌进 .v2-live-text，之后每批只 append 新增文本；安全边界处整块
                // 正式化（patchBlocks 替换节点，新节点内无 live 尾，下次追加时重建）。
                // 意义：每批从「整块全量 HTML 重传 + Chromium 重排整块」降到
                // 「增量文本追加」，30KB 回答实测 7.9~14.6MB → 约 0.1MB 量级。
                // 小包按最近到达间隔摊到多帧；大包和慢帧按积压量加速追赶。
                window._v2tw = {{
                    buf: "",          // 待揭示文本
                    raf: 0,           // rAF 句柄（0 = 未运行）
                    last: 0,          // 上一帧时间戳
                    cid: "",          // 当前 live 节点所在容器
                    key: "",          // 当前 live 块 key
                    node: null,       // 节点引用缓存（patch 后 isConnected 失效自动重查）
                    reportedAt: 0,    // 上次高度上报时刻
                    reasoning: false, // 当前尾态是否属于思考块（决定 think-compact 类）
                    credit: 0,        // 不足一个字符的本帧时间预算留给下一帧
                    charsPerMs: 0,
                    rampUntil: 0,     // 大包的首几帧平滑起步
                    frameLimit: 0,    // 单个大包在慢帧下的单帧字数上限
                    drainBy: 0,       // 本次突发的追赶截止点
                    arrival: 0,       // 同一块上次入队时间
                    period: 90,       // 正文通常每 80~100ms 一批
                    richTargets: [],  // 已格式化尾部待写入的文本节点，按逆序消费
                    REPORT_MS: 40     // 高度上报节流（与 v1 _twStep 同口径）
                }};
                window._v2LiveNode = function (containerId, key) {{
                    var st = window._v2tw;
                    // 缓存命中判定必须带 isConnected：patchBlocks 会替换 live 节点，
                    // 旧引用成孤儿（append 上去看不见，文本静默丢失）。
                    var c = document.getElementById(containerId);
                    if (!c) return null;
                    // 正文和工具区可复用同一块键。换区后旧节点仍连接在文档上。
                    if (st?.node && c.contains(st.node) && st.node.getAttribute('data-block-key') === key) return st.node;
                    var nodes = window._blockNodes(c);
                    for (var i = 0; i < nodes.length; i++) {{
                        if (nodes[i].getAttribute('data-block-key') === key) {{
                            if (st) st.node = nodes[i];
                            return nodes[i];
                        }}
                    }}
                    return null;
                }};
                // 实际 DOM 追加（揭示队列与 flush 共用）
                // reasoning：思考块尾态要带 think-compact 类。首帧由 Python 侧的
                // _v2_live_html 生成（含该类），但正式化后节点被重建、live 尾要
                // 重新创建时就丢了 → 思考块背景/间距退化成普通正文。
                //
                // [PERF] 2026-11-09：揭示是**逐帧**追加（~60 次/秒），旧实现每帧
                // `createTextNode(text)` 新建一个文本节点并 append。长回答下同一
                // 个 live 容器里会积累上千个兄弟文本节点，Chromium 每次重排/粘连
                // 选择都要线性遍历，布局成本随节点数增长。改为把增量**追加到同一
                // 个文本节点**（`node.appendData`），节点数恒定 1 个，DOM 结构不变、
                // 字符序列与旧实现逐字符相同（只是分批落地而非分节点）。
                // 节点失效/不是文本节点时回退到新建（保证任何情况下都能落地）。
                function clearStreamPlan(live) {{
                    if (live?._dfxPlanEnd) {{
                        live.style.removeProperty('--dfx-stream-plan');
                        live._dfxPlanEnd = 0;
                    }}
                }}
                function planPlainText(live, text, future) {{
                    // 只提示已到达的普通正文。揭示时钟和真实文本节点均沿用原路径。
                    const last = live.lastChild;
                    const shown = (last?.length || 0) + text.length;
                    if (window._dfxLiveTail && !live._dfxLiveTail) {{
                        // 只注册一次。小包不必在每一拍重写全文样式。
                        live.style.setProperty('--dfx-live-tail', '1');
                        live._dfxLiveTail = true;
                    }}
                    if (!future.length || live.childNodes.length > 1 || (last && last.nodeType !== 3)
                        || shown + future.length > 4096) {{
                        clearStreamPlan(live);
                        return;
                    }}
                    if (shown <= (live._dfxPlanEnd || 0) || future.length < 12 || shown + future.length < 32) return;
                    const plan = (last?.data || '') + text + future;
                    if (/^[一-鿿]+$/.test(plan)) {{
                        live.style.setProperty('--dfx-stream-plan', plan);
                        live._dfxPlanEnd = plan.length;
                    }} else clearStreamPlan(live);
                }}
                window._v2LiveAppendNow = function (containerId, key, text, reasoning) {{
                    if (!text) return false;
                    var node = window._v2LiveNode(containerId, key);
                    if (!node) return false;
                    const targets = window._v2tw.richTargets;
                    while (targets.length && text.length) {{
                        const target = targets[targets.length - 1];
                        const count = Math.min(text.length, target.remaining);
                        if (window._dfxFrontier) appendMeasuredText(target.node, text.slice(0, count));
                        else target.node.appendData(text.slice(0, count));
                        target.remaining -= count;
                        text = text.slice(count);
                        if (!target.remaining) targets.pop();
                    }}
                    if (!text) return true;
                    var live = window._v2tw.live;
                    if (!live || live.parentNode !== node || !live.classList.contains('v2-live-text')) {{
                        live = node.querySelector(':scope > .v2-live-text');
                    }}
                    if (!live) {{
                        // 正式化后的节点只有 markdown 产物：新建 live 尾接在其后，
                        // 后续增量继续追加（视觉上等同段落续写）。字符统计占位
                        // 必须留在末尾（#char-count），live 插在它前面。
                        live = document.createElement('div');
                        live.className = 'v2-live-text' + (reasoning ? ' think-compact' : '');
                        var cnt = node.querySelector(':scope > #char-count');
                        if (cnt) node.insertBefore(live, cnt); else node.appendChild(live);
                    }}
                    if (window._dfxFrameBudget) window._v2tw.live = live;
                    // 续写落在最后一个正文段内。strong / a 等行内格式在原边界结束。
                    let dest = live;
                    if (live.classList.contains('v2-live-html')) {{
                        let block = live.lastElementChild;
                        while (block && block.matches('blockquote,ul,ol,li') && block.lastElementChild
                               && block.lastElementChild.matches('blockquote,ul,ol,li,p')) {{
                            block = block.lastElementChild;
                        }}
                        if (block && block.matches('p,li,h1,h2,h3,h4,h5,h6')) dest = block;
                    }}
                    if (window._dfxStreamPlan && !reasoning && containerId === 'content-placeholder'
                        && dest === live && !live.classList.contains('v2-live-html')) {{
                        planPlainText(live, text, window._v2tw.buf);
                    }}
                    var tailNode = dest.lastChild;
                    if (tailNode && tailNode.nodeType === 3) {{
                        if (window._dfxFrontier) appendMeasuredText(tailNode, text);
                        else tailNode.appendData(text);
                    }} else {{
                        dest.appendChild(document.createTextNode(text));
                    }}
                    // 思考尾态是限高窗口（CSS: .v2-live-text.think-compact）：
                    // 追加后必须滚到底，窗口内始终是最新文字（与 .think-streaming-live 同语义）
                    if (reasoning) live.scrollTop = live.scrollHeight;
                    return true;
                }};
                function accrueRevealCredit(st, now) {{
                    // 入队提速前先结算旧速率，避免把上一帧的等待时间算给刚到的大包。
                    if (now <= st.last) return;
                    st.credit += Math.min(64, now - st.last) * st.charsPerMs;
                    st.last = now;
                }}
                window._v2LiveStep = function (ts) {{
                    var st = window._v2tw;
                    if (!st) return;
                    st.raf = 0;
                    if (!st.buf) return;
                    var now = (typeof ts === 'number' && ts > 0) ? ts : performance.now();
                    accrueRevealCredit(st, now);
                    // 启动期不把加载骨架花掉的时间兑成整段文字。之后按实际剩余
                    // 时间还清积压，不给每个后续小包重开一次完整的起步窗口。
                    if (now < st.rampUntil) {{
                        st.credit = Math.min(st.credit, 4);
                    }} else if (st.drainBy) {{
                        // 本帧额度已经结算。按剩余字数调速，避免重复计入本帧文字而提前跳到结尾。
                        const remaining = st.buf.length - st.credit;
                        st.charsPerMs = Math.max(1 / 32, remaining / Math.max(16, st.drainBy - now));
                        if (now >= st.drainBy && remaining < 1) st.credit = st.buf.length;
                    }}
                    var n = Math.min(st.buf.length, Math.floor(st.credit));
                    if (!n) {{
                        st.raf = requestAnimationFrame(window._v2LiveStep);
                        return;
                    }}
                    // 慢帧可能一拍就攒下半段正文的额度。余额留给后续帧，页面长时间挂起后不补播。
                    if (st.frameLimit && now < st.drainBy + 3 * {Animations.HOVER_MS}) n = Math.min(n, st.frameLimit);
                    // 不把 UTF-16 代理对的两半分到相邻两帧。
                    if (n < st.buf.length && st.buf.charCodeAt(n) >= 0xdc00 && st.buf.charCodeAt(n) <= 0xdfff) n++;
                    st.credit = Math.max(0, st.credit - n);
                    var slice = st.buf.slice(0, n);
                    st.buf = st.buf.slice(n);
                    try {{ window._v2LiveAppendNow(st.cid, st.key, slice, st.reasoning); }} catch (e) {{}}
                    // 逐帧追加必须跟上滚底与高度上报：v2 的 body 滚底原本只在
                    // _v2AfterPatch 里做（每批一次），帧级揭示下漏掉就会看到文字
                    // 被 body 上限裁掉、卡片高度憋到下一批才追。
                    if (!document.documentElement.classList.contains('dfx-full-card')) {{
                        window._suppressScrollEvent = true;
                        try {{ if (typeof _autoScrollStreamingBody === 'function') _autoScrollStreamingBody(); }} catch (e) {{}}
                        window._prevScrollTop = document.body.scrollTop;
                        window._autoScrollTime = performance.now();
                        window._suppressScrollEvent = false;
                    }}
                    if (!st.buf || now - (st.reportedAt || 0) >= st.REPORT_MS) {{
                        st.reportedAt = now;
                        // 只追加普通正文时，实体与折叠状态不变。换行由布局后的观察器回报，
                        // 此处仅传内容哨兵，避免在同一帧写入文本后又强制同步排版。
                        const root = window._dfxSparse && !st.reasoning && !st.richTargets.length &&
                            st.cid === 'content-placeholder' && st.live?.isConnected &&
                            !st.live.classList.contains('v2-live-html') && document.getElementById(st.cid);
                        const summary = root && root._dfxSummary;
                        if (summary?.solid && root._blankState === false && window._streamingActive &&
                            window._dfxObservedEpoch === window._dfxGeometryEpoch &&
                            window._dfxGeometryEpoch != null && window._dfxSizeObserver &&
                            document.documentElement.classList.contains('dfx-full-card') &&
                            !_groupHeightSync && !foldFrames.size && !toolSectionTransitionActive &&
                            !root._dfxObserver.takeRecords().length) {{
                            console.log('pywebview_progress:' + window._dfxGeometryEpoch + '|' + summary.length);
                        }} else if (typeof reportHeightDebounced === 'function') {{
                            if (root) root._dfxSummary = null;
                            reportHeightDebounced();
                        }}
                    }}
                    if (st.buf) st.raf = requestAnimationFrame(window._v2LiveStep);
                }};
                // 缓冲排空：patch 前调用。局部 patch 不一定替换 live 节点，
                // 未上屏的增量必须先落地，否则那批文本永久丢失（Python 侧
                // 已把它记入 _v2_live_sent，不会再下发）。
                window._v2LiveFlush = function () {{
                    var st = window._v2tw;
                    if (!st) return;
                    if (st.raf) {{ cancelAnimationFrame(st.raf); st.raf = 0; }}
                    st.credit = 0;
                    st.arrival = 0;
                    if (!st.buf) return;
                    var t = st.buf;
                    st.buf = "";
                    try {{ window._v2LiveAppendNow(st.cid, st.key, t, st.reasoning); }} catch (e) {{}}
                }};
                // 缓冲丢弃：整页清空前调用。force_full 的 patch 自带全量文本，
                // 再补一遍会重复。
                window._v2LiveDrop = function () {{
                    var st = window._v2tw;
                    if (!st) return;
                    if (st.raf) {{ cancelAnimationFrame(st.raf); st.raf = 0; }}
                    st.buf = "";
                    st.credit = 0;
                    st.arrival = 0;
                    st.richTargets = [];
                    clearStreamPlan(st.live);
                    st.live = st.node = null;
                }};
                // Python 侧入口：增量进缓冲，由 _v2LiveStep 按帧揭示
                window._v2LiveAppend = function (containerId, key, text, reasoning, settling = false) {{
                    var st = window._v2tw;
                    if (!st || !text) return false;
                    // 换块（正式化推进 / 首帧）：旧缓冲属于上一个节点，先落地
                    if (st.key !== key || st.cid !== containerId) {{
                        window._v2LiveFlush();
                        st.cid = containerId;
                        st.key = key;
                        st.node = null;
                    }}
                    st.reasoning = !!reasoning;
                    st.buf += text;
                    if (document.documentElement.hasAttribute('data-reduce-motion') ||
                        (window._dfxMotion || matchMedia('(prefers-reduced-motion: reduce)')).matches) {{
                        window._v2LiveFlush();
                        reportHeightDebounced();
                        return true;
                    }}
                    // 同一帧中切片和富文本替换可能多次入队，不把它们当成网络加速。
                    const now = performance.now();
                    if (st.raf) accrueRevealCredit(st, now);
                    const gap = now - st.arrival;
                    if (!st.arrival || gap > 250) {{
                        st.period = 90;
                    }} else if (gap >= 16) {{
                        st.period += (Math.min(gap, 140) - st.period) * 0.35;
                    }}
                    st.arrival = now;
                    // 对孤立突发和连续小包使用不同的时钟。持续到达时根据积压
                    // 自适应赶上输入，单个大段则保留可辨认的前几步。
                    if (settling) {{
                        // 终态替换节点会清空 arrival。正文已经可见时接续当前进度，
                        // 不再让剩余几行经历首包起步和第二次长达 480ms 的追赶。
                        st.rampUntil = 0;
                        st.drainBy = now + Math.min({Animations.HOVER_MS}, st.buf.length * 3);
                    }} else if (!st.raf) {{
                        const burst = st.buf.length >= 48 && (gap > 250 || st.last === 0);
                        st.rampUntil = burst ? now + 85 : 0;
                        st.drainBy = burst ? now + Math.min(480, 160 + Math.sqrt(st.buf.length) * 17) : 0;
                    }} else if (st.drainBy && gap >= 16) {{
                        st.drainBy = Math.max(st.drainBy, now + st.period);
                    }}
                    // 只约束孤立大包。后续分片抵达时恢复连续输入的追赶速度。
                    st.frameLimit = st.buf.length >= 48 && (settling || (!st.raf && st.rampUntil))
                        ? Math.ceil(st.buf.length / (settling ? 4 : 10)) : 0;
                    const span = st.drainBy ? Math.max(16, st.drainBy - now)
                        : Math.min(200, Math.max(st.period * 1.25, st.buf.length * 3));
                    st.charsPerMs = Math.max(1 / 32, st.buf.length / span);
                    if (!st.raf) {{
                        st.credit = st.buf.length === 1 ? 1 : 0.5;
                        st.last = now;
                        st.raf = requestAnimationFrame(window._v2LiveStep);
                    }}
                    return true;
                }};
                // 尾部整体替换为行内渲染 HTML：让 `**加粗**`、`# 标题`、`[链接](url)`
                // 在段落闭合之前就变成格式（v1 的 _render_tail_inline 承担这件事，
                // v2 此前完全没有）。只替换 .v2-live-text 的内容，前缀 part 不动。
                window._replaceLiveTailHtml = function (live, html) {{
                    // 尾部每次降载重渲都会生成一棵新树。先把已经装配好的 widget
                    // 节点迁入新树，再清理旧文本，避免 live.innerHTML 直接销毁 iframe
                    // 后由 _initWidgets 重建，造成前一个图表闪烁、消失再出现。
                    var saved = window._v2WidgetCarry?.widgets || new Map();
                    try {{
                        var oldWidgets = live.querySelectorAll('.drifox-widget[data-widget-src],.html-widget[data-html-key]');
                        for (var i = 0; i < oldWidgets.length; i++) {{
                            var old = oldWidgets[i];
                            var key = old.getAttribute('data-widget-src') || old.getAttribute('data-html-key');
                            if (!key) continue;
                            if (!saved.has(key)) saved.set(key, []);
                            saved.get(key).push(old);
                        }}
                    }} catch (e) {{ saved.clear(); }}
                    var next = document.createElement('div');
                    next.innerHTML = html;
                    if (updateAroundWidgets(live, next, true)) return;
                    live.appendChild(next);
                    if (saved.size && typeof next.moveBefore === 'function') {{
                        try {{
                            var slots = next.querySelectorAll('.drifox-widget[data-widget-src],.html-widget[data-html-key]');
                            for (var j = 0; j < slots.length; j++) {{
                                var slot = slots[j];
                                var key = slot.getAttribute('data-widget-src') || slot.getAttribute('data-html-key');
                                var old = saved.get(key) && saved.get(key).shift();
                                if (old) {{
                                    slot.parentNode.moveBefore(old, slot);
                                    slot.remove();
                                }}
                            }}
                        }} catch (e) {{}}
                    }}
                    for (var child = live.firstChild; child;) {{
                        var following = child.nextSibling;
                        if (child !== next) live.removeChild(child);
                        child = following;
                    }}
                    if (typeof live.moveBefore === 'function') {{
                        while (next.firstChild) live.moveBefore(next.firstChild, next);
                    }} else {{
                        while (next.firstChild) live.appendChild(next.firstChild);
                    }}
                    next.remove();
                }};
                // 替换当前尾段时只撤回它尚未显示的字，已切片段仍按原顺序逐帧写入。
                function beginTailReveal(containerId, key, live) {{
                    const st = window._v2tw;
                    if (st.key !== key || st.cid !== containerId) {{
                        window._v2LiveFlush();
                        st.key = key;
                        st.cid = containerId;
                        st.node = null;
                    }}
                    st.richTargets = st.richTargets.filter(t => t.node.isConnected && !live?.contains(t.node));
                    const retained = st.richTargets.reduce((n, t) => n + t.remaining, 0);
                    st.buf = st.buf.slice(0, retained);
                    return live?.textContent.length || 0;
                }}
                // 消费旧尾段已显示的字数；格式节点保存原位，组件子树完整交给各自的初始化器。
                function revealProse(root, shown, containerId, key, first = root.firstChild, settling = false) {{
                    const allowed = 'p,strong,b,em,i,a,code,br,del,h1,h2,h3,h4,h5,h6,ul,ol,li,blockquote';
                    const targets = [];
                    const pending = [];
                    function visit(node) {{
                        if (node.nodeType === 3) {{
                            let keep = Math.min(shown, node.length);
                            shown -= keep;
                            // 格式化会吃掉 Markdown 标记，旧进度可能刚好落在表情符号中间。
                            if (keep && keep < node.length && /[\\uDC00-\\uDFFF]/.test(node.data[keep])) keep++;
                            if (keep < node.length) {{
                                const rest = node.substringData(keep, node.length - keep);
                                node.deleteData(keep, rest.length);
                                targets.push({{node, remaining: rest.length}});
                                pending.push(rest);
                            }}
                        }} else if (node.nodeType === 1 && node.matches(allowed)
                                   && !node.hasAttribute('class')) {{
                            for (const child of node.childNodes) visit(child);
                        }} else {{
                            shown = Math.max(0, shown - (node.textContent || '').length);
                        }}
                    }}
                    for (let child = first; child; child = child.nextSibling) visit(child);
                    if (pending.length) {{
                        const st = window._v2tw;
                        st.richTargets = targets.reverse().concat(st.richTargets);
                        window._v2LiveAppend(containerId, key, pending.join(''), false, settling);
                    }}
                    return shown;
                }}
                // 只替换独立表格、单层列表的末行。保留前面各行，包括仍在逐字显示的行。
                function updateLiveRows(live, html, body, listTag, rowTag) {{
                    const prefix = body?._stableRows;
                    if (!prefix || !body.lastElementChild || !html.startsWith(prefix)
                        || live.lastChild !== (listTag ? body : body.parentElement?.parentElement)
                        || !html.startsWith(rowTag, prefix.length))
                        return false;
                    const next = document.createElement('div');
                    next.innerHTML = (listTag ? '<' + listTag + '>' : '<table><tbody>') + html.slice(prefix.length);
                    const tail = next.querySelector(listTag || 'tbody');
                    if (!tail?.firstElementChild) return false;
                    // 缩进换行也是文本节点，一并替换，防止逐包累积空行。
                    const last = body.lastElementChild;
                    let shown = 0;
                    while (true) {{
                        const child = body.lastChild;
                        if (listTag) shown += child.textContent.length;
                        child.remove();
                        if (child === last) break;
                    }}
                    const first = tail.firstChild;
                    const roots = Array.from(tail.children);
                    while (tail.firstChild) body.appendChild(tail.firstChild);
                    return {{first, roots, shown}};
                }}
                window._v2LiveTailHtml = function (containerId, key, html, reveal, rows) {{
                    var node = window._v2LiveNode(containerId, key);
                    if (!node) return false;
                    var live = node.querySelector(':scope > .v2-live-text');
                    if (!live) {{
                        live = document.createElement('div');
                        live.className = 'v2-live-text';
                        var cnt = node.querySelector(':scope > #char-count');
                        if (cnt) node.insertBefore(live, cnt); else node.appendChild(live);
                    }}
                    clearStreamPlan(live);
                    if (live._dfxLiveTail) {{
                        live.style.removeProperty('--dfx-live-tail');
                        live._dfxLiveTail = false;
                    }}
                    const table = rows === 'table';
                    const listTag = table ? null : rows === 'ordered' ? 'ol' : 'ul';
                    const rowTag = table ? '<tr>' : rows === 'ordered' ? '<li data-n="' : '<li>';
                    const selector = table ? '.table-scroll-wrapper > table > tbody' : ':scope > ' + listTag;
                    const st = window._v2tw;
                    const canReuse = !st.buf || (reveal && st.key === key && st.cid === containerId);
                    let body = rows && canReuse && live.querySelector(selector);
                    const patch = body && updateLiveRows(live, html, body, listTag, rowTag);
                    // 增量替换后，beginTailReveal 只回收已断开的末行目标。保留前面行的
                    // 待写文字和原有时钟，新尾行从原来的显示进度继续，不重播整个列表。
                    const shown = beginTailReveal(containerId, key, patch ? null : live);
                    if (!patch) {{
                        window._replaceLiveTailHtml(live, html);
                        if (table) window._wrapTablesIn([live]);
                        body = rows && live.querySelector(selector);
                    }}
                    if (body) body._stableRows = html.slice(0, html.lastIndexOf(rowTag));
                    live.classList.add('v2-live-html');
                    st.node = node;
                    const roots = patch ? patch.roots : [live];
                    // 🐛 2026-12-11 流式期间首个 widget 永不初始化：_render_inline_tail
                    // 会把已闭合的 ```widget 围栏升级成 .drifox-widget 容器（
                    // _promote_render_fences_html），但本函数此前只做 innerHTML 注入，
                    // 不跑任何初始化器 → 容器插进 DOM 却没人装配 iframe，直到流式结束
                    // 走全量渲染才出现。用户可见「第一个图表一直空白，回答结束才冒出来」。
                    // 与 _v2LiveSplit / patchBlocks 保持同一套后处理：任一初始化器缺失
                    // 或抛错都不得中断后续（异常域隔离）。
                    try {{
                        if (typeof window._initEchartsIn === 'function') window._initEchartsIn(roots);
                        if (typeof renderMermaidBlocks === 'function') renderMermaidBlocks(roots);
                        if (typeof renderKatexBlocks === 'function') renderKatexBlocks(roots);
                        if (typeof window._runFenceAssets === 'function') window._runFenceAssets(roots);
                        if (typeof window._initWidgets === 'function') window._initWidgets(roots);
                    }} catch (err) {{}}
                    if (reveal && !patch) revealProse(live, shown, containerId, key);
                    else if (reveal && listTag) revealProse(body, patch.shown, containerId, key, patch.first);
                    return true;
                }};
                // 前缀切片结算：把「刚闭合的段」按 markdown 落成节点内的一个
                // .v2-live-part，并把纯文本尾重置为「尚未正式化的部分」。
                // Python 给出闭合段与剩余尾部，Servo 把当前可见进度映射到新节点。
                // tailIsHtml：尾部已由 Python 侧行内渲染（_render_inline_tail），
                // 此时用 innerHTML 注入让 `**加粗**` / `# 标题` 立刻变成格式，
                // 而不是等段落闭合。false 时按纯文本处理（保留换行）。
                window._v2LiveSplit = function (containerId, key, html, tailText, tailIsHtml, reasoning) {{
                    var node = window._v2LiveNode(containerId, key);
                    if (!node) return false;
                    var live = node.querySelector(':scope > .v2-live-text');
                    let shown = beginTailReveal(containerId, key, live);
                    // 🐛 2026-12-11 切片偶尔把已渲染的 widget 闪一下：上次
                    // _v2LiveTailHtml 把 ```widget 容器装进了 live（并已初始化出
                    // iframe），本次切片覆盖 live.innerHTML 会销毁那个 iframe，
                    // 再由 _initWidgets([part]) 在 part 里重建 → 同一帧内先拆后建，
                    // 新 iframe 从 120px 起始高度等 srcdoc 加载，肉眼就是闪一下。
                    // 与 patchBlocks 同策略：先把 live 里已装好的 widget 节点收集起来，
                    // part 建好后再按内容键 moveBefore 迁入，子页面与 CSS 动画一并延续。
                    var _liveWidgets = null;
                    if (html && live) {{
                        try {{
                            var _sel = '.drifox-widget[data-widget-src],.html-widget[data-html-key]';
                            var _found = live.querySelectorAll(_sel);
                            if (_found.length) {{
                                _liveWidgets = new Map();
                                for (var _wi = 0; _wi < _found.length; _wi++) {{
                                    var _w = _found[_wi];
                                    var _k = _w.getAttribute('data-widget-src') || _w.getAttribute('data-html-key');
                                    if (!_k) continue;
                                    if (!_liveWidgets.has(_k)) _liveWidgets.set(_k, []);
                                    _liveWidgets.get(_k).push(_w);
                                }}
                            }}
                        }} catch (_we) {{ _liveWidgets = null; }}
                    }}
                    if (html) {{
                        var part = document.createElement('div');
                        part.className = 'v2-live-part';
                        part.innerHTML = html;
                        if (live && updateAroundWidgets(live, part, true)) {{
                            part = live;
                            part.className = 'v2-live-part';
                            live = null;
                            _liveWidgets = null;
                        }} else if (live) node.insertBefore(part, live); else node.appendChild(part);
                        // 迁移必须先做：_initWidgets 见 data-widget-ready 会跳过，
                        // 先迁入才能让旧 iframe 直接沿用，避免重建。
                        if (_liveWidgets && _liveWidgets.size && typeof part.moveBefore === 'function') {{
                            try {{
                                var _slots = part.querySelectorAll('.drifox-widget[data-widget-src],.html-widget[data-html-key]');
                                for (var _si = 0; _si < _slots.length; _si++) {{
                                    var _slot = _slots[_si];
                                    var _sk = _slot.getAttribute('data-widget-src') || _slot.getAttribute('data-html-key');
                                    var _saved = _liveWidgets.get(_sk) && _liveWidgets.get(_sk).shift();
                                    if (_saved) {{
                                        _slot.parentNode.moveBefore(_saved, _slot);
                                        _slot.remove();
                                    }}
                                }}
                            }} catch (_me) {{}}
                        }}
                        shown = revealProse(part, shown, containerId, key);
                        // 切片段内的图表/公式/插件 fence 就地初始化：
                        // patchBlocks 与 updateTailHtml 都有这四连，切片路径此前
                        // 缺失 → 容器插进 DOM 却没人 init，一直空白到下一次整块
                        // 正式化（用户可见「图表区空一块」）。异常域隔离：任一
                        // 初始化器缺失/抛错不得中断 tail 重置。
                        try {{
                            if (typeof window._initEchartsIn === 'function') window._initEchartsIn([part]);
                            if (typeof renderMermaidBlocks === 'function') renderMermaidBlocks([part]);
                            if (typeof renderKatexBlocks === 'function') renderKatexBlocks([part]);
                            if (typeof window._runFenceAssets === 'function') window._runFenceAssets([part]);
                            if (typeof window._initWidgets === 'function') window._initWidgets([part]);
                        }} catch (err) {{}}
                    }}
                    if (!tailText) {{
                        if (live && live.parentNode) live.parentNode.removeChild(live);
                        return true;
                    }}
                    if (!live) {{
                        live = document.createElement('div');
                        live.className = 'v2-live-text' + (reasoning ? ' think-compact' : '');
                        var cnt = node.querySelector(':scope > #char-count');
                        if (cnt) node.insertBefore(live, cnt); else node.appendChild(live);
                    }}
                    if (tailIsHtml === true) {{
                        // 行内渲染产物：关掉 pre-wrap 的空白保留（HTML 结构自带
                        // 段落语义），避免模板缩进把文本撑出多余空白。
                        window._replaceLiveTailHtml(live, tailText);
                        live.classList.add('v2-live-html');
                        revealProse(live, shown, containerId, key);
                        window._initWidgets([live]);
                    }} else {{
                        live.textContent = tailText;
                        live.classList.remove('v2-live-html');
                    }}
                    if (reasoning) live.scrollTop = live.scrollHeight;
                    var st = window._v2tw;
                    if (st) st.node = node;
                    return true;
                }};
                // ===== B5.1.5 v2 整页清空时的滚动位置保全 =====
                // force_full（首次接管 / ctx 维度变化 / 工具完成指纹变化）会执行
                // `_c1.innerHTML=''` 整页清空：清空瞬间 scrollHeight 归零，浏览器把
                // scrollTop 强制钳到 0，重新灌入后不会自己回来 → 流式期间用户上滚
                // 阅读被弹回顶部。v1 的 updateContent 一直有 save/restore，v2 此前没有。
                // 只还原「清空前已离开底部」的容器（阅读态）：贴底跟随的卡交给
                // _v2AfterPatch / 高度链继续滚底，否则会把跟随位置钉死在旧底部。
                window._v2ScrollSnap = null;
                window._v2ScrollSave = function () {{
                    var s = {{b: 0, bm: 0, c: 0, cm: 0, t: 0, tm: 0}};
                    var b = document.body;
                    s.b = b.scrollTop;
                    s.bm = Math.max(0, b.scrollHeight - b.clientHeight);
                    var c1 = document.getElementById('content-placeholder');
                    if (c1) {{
                        s.c = c1.scrollTop;
                        s.cm = Math.max(0, c1.scrollHeight - c1.clientHeight);
                    }}
                    var c2 = document.getElementById('tool-content');
                    if (c2) {{
                        s.t = c2.scrollTop;
                        s.tm = Math.max(0, c2.scrollHeight - c2.clientHeight);
                    }}
                    window._v2ScrollSnap = s;
                }};
                window._v2ScrollRestore = function () {{
                    var s = window._v2ScrollSnap;
                    window._v2ScrollSnap = null;
                    if (!s) return;
                    var TOL = {AUTO_SCROLL_THRESHOLD};
                    var _restore = function (el, top, max) {{
                        if (!el || top <= 0 || max <= TOL || top >= max - TOL) return;
                        var m = Math.max(0, el.scrollHeight - el.clientHeight);
                        if (m <= 0) return;
                        _progScroll(el, Math.min(top, m));
                    }};
                    _restore(document.body, s.b, s.bm);
                    _restore(document.getElementById('content-placeholder'), s.c, s.cm);
                    _restore(document.getElementById('tool-content'), s.t, s.tm);
                }};
                // ===== B5.1.6 v2 局部 patch 的滚动锚点保持 =====
                // patchBlocks 是定点替换，但替换块在视口上方且高度变化时（思考卡从
                // 流式行变折叠框、工具结果展开、图片落高），浏览器不会替你补偿，
                // 表现为「内容更新时阅读位置跟着漂」。v1 的 updateContent 有锚点恢复
                // （_anchorable/_anchorables），v2 此前没有。
                // 只在容器所属滚动视口**已离开底部**时介入：贴底跟随的卡必须让
                // 浏览器自己滚（内容增长时保持在底部）。
                window._v2ScrollHost = function (el) {{
                    var n = el;
                    while (n && n !== document.body) {{
                        try {{
                            var st = getComputedStyle(n);
                            if ((st.overflowY === 'auto' || st.overflowY === 'scroll')
                                && n.scrollHeight - n.clientHeight > 1) return n;
                        }} catch (e) {{}}
                        n = n.parentNode;
                    }}
                    return document.body;
                }};
                window._v2AnchorCapture = function (container) {{
                    try {{
                        if (!container) return null;
                        var host = window._v2ScrollHost(container);
                        if (!host) return null;
                        var TOL = {AUTO_SCROLL_THRESHOLD};
                        var max = Math.max(0, host.scrollHeight - host.clientHeight);
                        // 不可滚 / 贴底跟随 → 不干预（浏览器行为已正确）
                        if (max <= TOL || host.scrollTop >= max - TOL) return null;
                        var hostTop = host.getBoundingClientRect().top;
                        var nodes = window._blockNodes(container);
                        for (var i = 0; i < nodes.length; i++) {{
                            var r = nodes[i].getBoundingClientRect();
                            if (r.bottom > hostTop + 1) {{
                                return {{
                                    host: host,
                                    key: nodes[i].getAttribute('data-block-key') || '',
                                    idx: i,
                                    delta: r.top - hostTop,
                                    top: host.scrollTop
                                }};
                            }}
                        }}
                        return {{host: host, key: '', idx: -1, delta: 0, top: host.scrollTop}};
                    }} catch (e) {{ return null; }}
                }};
                window._v2AnchorRestore = function (container, a) {{
                    if (!a || !a.host || !container) return;
                    try {{
                        var host = a.host;
                        var nodes = window._blockNodes(container);
                        var target = null;
                        if (a.key) {{
                            for (var i = 0; i < nodes.length; i++) {{
                                if (nodes[i].getAttribute('data-block-key') === a.key) {{ target = nodes[i]; break; }}
                            }}
                        }}
                        // key 随内容变化（指纹）→ 回退「同一个位置序号」
                        if (!target && a.idx >= 0 && nodes[a.idx]) target = nodes[a.idx];
                        var want = a.top;
                        if (target) {{
                            var hostTop = host.getBoundingClientRect().top;
                            want = target.getBoundingClientRect().top - hostTop + host.scrollTop - a.delta;
                        }}
                        var max = Math.max(0, host.scrollHeight - host.clientHeight);
                        want = Math.max(0, Math.min(want, max));
                        if (Math.abs(host.scrollTop - want) >= 1) _progScroll(host, want);
                    }} catch (e) {{}}
                }};
                // ===== B5.1 v2 收尾（block 级渲染通道专用，旧路径不调用） =====
                // Python 侧 _perform_update_v2 每次 patch 后调用：
                // 1) 流式运行框去重：MessageCard 的 JS 注入节点（data-tool-call-id，
                //    无 data-block-key）在真实 tool_result 块落地后成为重复框，按 id 清除；
                // 2) 工具区显隐 + 标题计数：v2 不跑 reorganizeContent，显隐由块数直接决定；
                // 3) 流式期间工具区内部滚底（正文滚底仍由外部高度上报链负责）。
                window._v2AfterPatch = function (streaming, grouped) {{
                    document.body.classList.toggle('dfx-grouped', !!grouped);
                    try {{
                        // 工具与思考区位置（2026-11-02 用户诉求）：流式中放正文下方
                        // （跟着最新输出走），结束后回到顶部（吸顶回看，不藏在长正文
                        // 末尾）。幂等：位置已正确时只多两次属性比较，不做 DOM 操作。
                        if (!grouped && window._toolCompactMode) {{
                            var _tsPos = document.getElementById('tool-section');
                            var _cpPos = document.getElementById('content-placeholder');
                            if (_tsPos && _cpPos && _cpPos.parentNode) {{
                                if (streaming === true) {{
                                    if (_cpPos.nextElementSibling !== _tsPos) {{
                                        _cpPos.parentNode.insertBefore(_tsPos, _cpPos.nextSibling);
                                    }}
                                }} else if (_tsPos.nextElementSibling !== _cpPos) {{
                                    _cpPos.parentNode.insertBefore(_tsPos, _cpPos);
                                }}
                            }}
                        }}
                        // 思考尾态限高窗口滚底：首帧 patch / 节点重建后没有增量
                        // append 可触发滚底，不处理会停在最旧的一段（用户看到的是
                        // 思考开头而非最新）。幂等：通常只有一个节点，O(1)。
                        var _tlvs = document.querySelectorAll('.v2-live-text.think-compact, .think-streaming-live');
                        for (var _ti = 0; _ti < _tlvs.length; _ti++) {{
                            _tlvs[_ti].scrollTop = _tlvs[_ti].scrollHeight;
                        }}
                        var _cids = ['content-placeholder', 'tool-content'];
                        for (var ci = 0; ci < _cids.length; ci++) {{
                            var c = document.getElementById(_cids[ci]);
                            if (!c) continue;
                            // 通常只有正式块。仅当 JS 另外插入了工具框，才扫描正式块里的调用 ID。
                            var injected = [];
                            for (var child = c.firstElementChild; child; child = child.nextElementSibling) {{
                                if (!child.hasAttribute('data-block-wrapper') && child.hasAttribute('data-tool-call-id')) {{
                                    injected.push(child);
                                }}
                            }}
                            if (!injected.length) continue;
                            var ids = new Set();
                            // _blockNodes 与 patchBlocks 共用分组顺序，包括已经收进折叠面板的正式块。
                            window._blockNodes(c).forEach(function(block) {{
                                if (!block.hasAttribute('data-block-wrapper')) return;
                                var id = block.getAttribute('data-tool-call-id');
                                if (id) ids.add(id);
                                block.querySelectorAll('[data-tool-call-id]').forEach(function(tool) {{
                                    var toolId = tool.getAttribute('data-tool-call-id');
                                    if (toolId) ids.add(toolId);
                                }});
                            }});
                            injected.forEach(function(tool) {{
                                if (ids.has(tool.getAttribute('data-tool-call-id'))) tool.remove();
                            }});
                        }}
                        var tc = document.getElementById('tool-content');
                        var ts = document.getElementById('tool-section');
                        // 1.5) 协议块归位：嵌在 text 块 wrapper 内的思考/工具卡
                        //      （_inject_think_cards / _inject_tool_blocks 产物）
                        //      块级 home 管不到；v2 不跑 reorganizeContent，简洁
                        //      模式下在此搬到工具区（最小子集：非块节点不参与
                        //      splice，搬移不破坏 patchBlocks 锚点；编辑类工具
                        //      保留正文，与 _tool_home 的 keep_in_content 一致）。
                        //      🐛 必须「全删重放」而非纯 append：流式活动 text 块
                        //      每批重灌会重新产生协议卡，纯移动会让工具区副本
                        //      随批次累积（每批 +1）。每批先清上次搬入的顶层副本
                        //      再搬，保证工具区搬移类集合 == 正文当前集合。代价：
                        //      搬入卡的折叠展开态每批重置（流式中可接受，完成后
                        //      仅跑一轮不再重置）。运行中的工具流式框（JS 注入、
                        //      data-streaming）不是搬移产物，不清理。
                        if (!grouped && window._toolCompactMode && tc) {{
                            var cpEl = document.getElementById('content-placeholder');
                            if (cpEl) {{
                                // 🐛 搬移改「身份复用」（2026-10-30 用户实测：简洁模式流式
                                // 下完成框/思考卡每批一删一加，内容与高度持续抖动，外层
                                // 滚动条跟着乱跳）。原实现每批先把工具区搬入节点全删、再从
                                // 正文重放：活动 text 块走 live 纯文本尾态时正文并无协议卡
                                // → 工具区被清空；下一次正式化整块重渲又把卡搬回，于是
                                // 每批一删一加。新语义：同身份（data-tool-call-id /
                                // data-flip-key）的节点留在工具区不动，正文里的新副本
                                // （重渲产物）直接丢弃；只有新身份才搬入。删除语义延后到
                                // 非流式终态统一清理（那时正文重渲结果才是完整集合）。
                                function _mvKey(el) {{
                                    var tid = el.getAttribute && el.getAttribute('data-tool-call-id');
                                    if (tid) return 't:' + tid;
                                    var fk = el.getAttribute && el.getAttribute('data-flip-key');
                                    if (fk) return 'k:' + fk;
                                    return '';
                                }}
                                var existing = {{}};
                                var moveds = tc.querySelectorAll(':scope > .think-block, :scope > .think-streaming,'
                                    + ' :scope > .think-compact,'
                                    + ' :scope > [data-tool-call-id]:not([data-streaming="true"])');
                                for (var mi = 0; mi < moveds.length; mi++) {{
                                    var mk = _mvKey(moveds[mi]);
                                    if (mk && !existing[mk]) {{
                                        existing[mk] = moveds[mi];
                                        moveds[mi].setAttribute('data-moved', '1');
                                    }}
                                }}
                                var seen = {{}};
                                // 搬入位置：最后一个正式块 wrapper 之后（而不能 append）。
                                // 工具区末尾常挂着 JS 注入的运行框（非 wrapper），append 会把
                                // 搬入卡排到运行框后面 → 运行框看起来「跑到思考上面」，下批又
                                // 被 patch 挤回去 = 位置来回跳（2026-10-30 用户实测）。
                                var _insPoint = null;
                                var _tcNodes = window._blockNodes(tc);
                                _insPoint = _tcNodes.length
                                    ? _tcNodes[_tcNodes.length - 1].nextSibling
                                    : tc.firstChild;
                                var strays = cpEl.querySelectorAll(
                                    '.think-block, .think-streaming, .think-compact, [data-tool-call-id]'
                                );
                                for (var si = 0; si < strays.length; si++) {{
                                    var sEl = strays[si];
                                    if (sEl.getAttribute && sEl.getAttribute('data-keep-in-content') === 'true') continue;
                                    var sk = _mvKey(sEl);
                                    // 无稳定身份键（flip_idx<0 的极早流式块）：用「类名 + 序位」兜底，
                                    // 同位置的块每批命中同一身份（内容增长走替换），不再累积副本
                                    if (!sk) sk = 'x:' + String(sEl.className || '') + ':' + si;
                                    seen[sk] = true;
                                    var cur = existing[sk];
                                    if (cur) {{
                                        // 同身份：保留节点外壳，只同步变化的内容。
                                        // 旧实现在此 replaceChild 整块替换 → 思考卡每批销毁重建，
                                        // 用户展开的思考/工具卡每批闪一次（2026-10-30 实测
                                        // 「工具与思考里面展开还是会闪烁」）。折叠态、展开 body、
                                        // 滚动位置都挂在外壳/子节点上，整块替换必然丢。
                                        if (cur.matches('.think-compact[data-block-key]') &&
                                            sEl.matches('.think-compact[data-block-key]')) {{
                                            // 新结论可能更短；按内容键同步，保留图标与限行结构。
                                            if (cur.dataset.blockKey !== sEl.dataset.blockKey) {{
                                                cur.innerHTML = sEl.innerHTML;
                                                cur.dataset.blockKey = sEl.dataset.blockKey;
                                            }}
                                        }} else if ((sEl.textContent || '').length > (cur.textContent || '').length) {{
                                            var _exp = cur.getAttribute('data-expanded');
                                            var _oldBody = cur.querySelector('.cm-collapsible__body, .tool-block__body');
                                            var _oldBodyHTML = _oldBody ? _oldBody.innerHTML : '';
                                            cur.innerHTML = sEl.innerHTML;
                                            if (_exp !== null) {{
                                                cur.setAttribute('data-expanded', _exp);
                                                var _sum = cur.querySelector('.cm-collapsible__summary');
                                                if (_sum) _sum.setAttribute('aria-expanded', _exp);
                                            }}
                                            var _newBody = cur.querySelector('.cm-collapsible__body, .tool-block__body');
                                            if (_newBody && _oldBodyHTML) _newBody.innerHTML = _oldBodyHTML;
                                        }}
                                        if (sEl.parentNode) sEl.parentNode.removeChild(sEl);
                                        continue;
                                    }}
                                    if (_insPoint && _insPoint.parentNode === tc) {{
                                        tc.insertBefore(sEl, _insPoint);
                                    }} else {{
                                        tc.appendChild(sEl);
                                    }}
                                    _insPoint = sEl.nextSibling;
                                    sEl.setAttribute('data-moved', '1');
                                    existing[sk] = sEl;
                                }}
                                // 删除语义：仅非流式终态清理工具区里正文已不存在的搬入节点
                                if (window._streamingActive !== true) {{
                                    var olds = tc.querySelectorAll('[data-moved="1"]');
                                    for (var oi = olds.length - 1; oi >= 0; oi--) {{
                                        var ok = _mvKey(olds[oi]);
                                        if (ok && !seen[ok] && olds[oi].parentNode) {{
                                            olds[oi].parentNode.removeChild(olds[oi]);
                                        }}
                                    }}
                                }}
                            }}
                        }}
                        if (tc && ts) {{
                            ts.style.display = tc.children.length > 0 ? '' : 'none';
                            if (tc.children.length > 0 && typeof _updateToolSectionHeader === 'function') _updateToolSectionHeader();
                        }}
                        if (streaming === true && typeof _scrollToolContentToBottom === 'function') _scrollToolContentToBottom();
                        // 图表替换占位块也会撑高正文，即使本批没有逐帧追加的文字。
                        if (!document.documentElement.classList.contains('dfx-full-card') && !window._userScrolledWithin) {{
                            document.body.scrollTop = document.body.scrollHeight;
                        }}
                        if (typeof reportHeightDebounced === 'function') setTimeout(function () {{ reportHeightDebounced(); }}, 0);
                    }} catch (e) {{
                        if (window.console) console.log('v2-after-patch-failed:' + e);
                    }}
                }};
                // ===== B1 差量渲染：未闭合尾部行内渲染（整体替换增量节点） =====
                // 无空行分隔的长段落（`\\n\\n` 缺失）没有闭合段可差量渲染，
                // 尾部长时间以纯文本显示 markdown 源码（**加粗**、`code`、[链接]）。
                // Python 端把尾部整体 convert 成行内 HTML 传入，替换所有增量节点
                // （纯文本 + 已渲染），DOM 尾部始终是**一个** data-rendered 渲染节点，
                // 后续 _append_text_incremental 在其后追加纯文本，差量/全量渲染再整体替换。
                function updateTailHtml(html) {{
                    if (window._dfxStreamNote) window._dfxStreamNote.hide();
                    const container = document.getElementById('content-placeholder');
                    if (!container || !html) return;
                    // 打字机闸门：缓冲未排空时挂起本次替换，等揭示到水位再执行。
                    // 直接执行会让未揭示文本随替换瞬间上屏（成块蹦字），
                    // 闸门内执行时 DOM 文本量已与快照一致 → 替换只升级格式。
                    if (typeof window._twGate === 'function'
                        && window._twGate(function () {{ updateTailHtml(html); }})) return;
                    // 打字机：尾部将被整体行内重渲染（含未揭示文本），丢弃揭示缓冲。
                    if (typeof window._twReset === 'function') window._twReset();
                    // 常驻骨架（不移动）：新内容插在它之前
                    var _skel = window._takeSkeleton(container);
                    // 段落分隔已由本次尾部 HTML 表达，清掉挂起分段标记
                    container.removeAttribute('data-pending-break');
                    // ⚠️ 用 <div> 而非 <p> 包裹：html 是 md.convert 产物（块级元素），
                    // <p> 内嵌块级会触发解析器自动闭合，结构错乱。
                    var tailDiv = document.createElement('div');
                    tailDiv.setAttribute('data-incremental', 'true');
                    tailDiv.setAttribute('data-rendered', 'true');
                    tailDiv.innerHTML = html;
                    if (_skel) container.insertBefore(tailDiv, _skel);
                    else container.appendChild(tailDiv);
                    // [T28] 本路径新增内容恰为 tailDiv 一个顶层节点
                    var roots = [tailDiv];
                    // 🐛 修复（阅读位置被钳制）：同 updateContentAppend，先加后删。
                    container.querySelectorAll('[data-incremental="true"]').forEach(function(el) {{
                        if (el !== tailDiv) el.remove();
                    }});
                    // 骨架挂回末尾（图表仍在生成中）；闭合时 _reattachSkeleton 自动丢弃
                    window._reattachSkeleton(container, _skel, html, '', tailDiv);
                    // 与 updateContentAppend 对齐：loading 清理 + 表格包裹 + 折叠状态恢复 + 滚动
                    // [T28] 八个后处理全部收窄到 roots 作用域（O(新增段)，替代全文扫描）
                    container.querySelectorAll('.think-content, .think-streaming-preview').forEach(function (content) {{
                        content.classList.remove('loading');
                    }});
                    window._wrapTablesIn(roots);
                    restoreCollapsibleStates(roots);
                    {_stream_follow_js("_autoScrollStreamingBody()")}
                    // 与 updateContentAppend 对齐：尾部整段替换同样可能带入刚闭合的
                    // 图表/公式 fence。原先缺这四连 → 走 updateTailHtml 路径（无空行
                    // 分隔的长段落）时 echarts / mermaid / katex / widget 工具栏
                    // 全部静默不初始化。
                    window._initEchartsIn(roots);
                    if (typeof renderMermaidBlocks === 'function') renderMermaidBlocks(roots);
                    if (typeof renderKatexBlocks === 'function') renderKatexBlocks(roots);
                    if (typeof renderWidgetToolbars === 'function') renderWidgetToolbars(roots);
                    // 插件 fence：尾部整段替换同样可能带入新的插件 fence
                    if (typeof window._runFenceAssets === 'function') window._runFenceAssets(roots);
                    if (typeof window._initWidgets === 'function') window._initWidgets(roots);
                    setTimeout(() => reportHeightDebounced(), 30);
                }}
                {_CONTENT_AUTOSCROLL_JS}
                // 保留上一轮已核验的正文长度和实体权重。只有同一个文本节点
                // 的单次追加可以沿用，其余结构、属性、异步图表变化全部重算。
                function contentSummary(root, selector, cap, weight) {{
                    // 长历史在拖宽、折叠和滚动时会反复测高。只复用内容摘要，几何仍逐次实测。
                    const streaming = window._dfxFrontier && window._streamingActive;
                    let observer = root._dfxObserver;
                    if (observer) {{
                        if (observer.takeRecords().length) root._dfxSummary = null;
                        const prior = root._dfxSummary;
                        if (prior && prior.selector === selector && prior.cap === cap && prior.weight === weight
                            && (streaming || prior.length >= 4096)) return prior;
                    }}
                    const value = root.textContent || '';
                    // 实体权重有上限。达到上限后只需确认这几个不同的元素仍在正文内且匹配，
                    // 无须每次输入都遍历已完成的代码块。弱引用不保留移除的图表及其子树。
                    const sample = root._dfxSolidSample;
                    let count = cap;
                    if (!(sample?.length === cap && cap > 0 && sample.every(ref => {{
                        const el = ref.deref();
                        return el && root.contains(el) && el.matches(selector);
                    }}))) {{
                        const hits = root.querySelectorAll(selector);
                        count = hits.length;
                        root._dfxSolidSample = count >= cap && cap > 0 && cap <= 8 && typeof WeakRef === 'function'
                            ? Array.from({{length:cap}}, (_, i) => new WeakRef(hits[i])) : null;
                    }}
                    const result = {{length:value.length + Math.min(count, cap) * weight,
                        solid:!!count || /\\S/.test(value), selector, cap, weight}};
                    if (window.MutationObserver && (streaming || result.length >= 4096)) {{
                        if (!observer) {{
                            observer = root._dfxObserver = new MutationObserver(() => {{ root._dfxSummary = null; }});
                            observer.observe(root, {{childList:true, characterData:true, attributes:true, subtree:true}});
                        }}
                        root._dfxSummary = result;
                    }} else if (observer) {{
                        observer.disconnect();
                        delete root._dfxObserver;
                        delete root._dfxSummary;
                    }}
                    return result;
                }}
                function appendMeasuredText(node, text) {{
                    const root = document.getElementById('content-placeholder');
                    const observer = root?._dfxObserver;
                    const summary = root?._dfxSummary;
                    if (!summary || !observer || !root.contains(node)) {{
                        node.appendData(text);
                        return;
                    }}
                    root._dfxSummary = null;
                    const clean = !observer.takeRecords().length;
                    node.appendData(text);
                    const records = observer.takeRecords();
                    if (clean && records.length === 1 && records[0].type === 'characterData' && records[0].target === node) {{
                        summary.length += text.length;
                        summary.solid = summary.solid || /\\S/.test(text);
                        root._dfxSummary = summary;
                    }}
                }}
                function reportHeight(explicitToggle, interrupted, tailBand) {{
                    // 拼图期间 body 临时受限于视口高度，撤下样式时会重新测量。
                    if (document.getElementById('dfx-export-style')) return;
                    // 正文「实体内容」选择器：本身承载信息但没有可见文本的节点。
                    // 纯图表正文（```widget / echarts / mermaid / 图片 / 公式）的
                    // textContent 近乎 0，只按字符数判定会把它当成白屏（见第 5 字段
                    // 的注释）。cp-blank 折叠与内容哨兵共用这一份口径，避免两处
                    // 白名单漂移（历史上 cp-blank 已加过 iframe，哨兵却没加）。
                    var _CP_SOLID_SEL = 'img,video,canvas,table,pre,svg,.katex,.code-block,'
                        + '[data-fence],iframe,.drifox-widget,.echarts-container,.mermaid-block';
                    // 单个实体节点的等效字符权重：只需越过哨兵 200 字符的「正文健康」
                    // 门槛，一个图表就足以证明正文不空。
                    var _CP_SOLID_WEIGHT = 400;
                    var _CP_SOLID_MAX = 8;
                    // 整卡 body 没有限高，排版高度就是正文占位。scrollHeight 还包括
                    // 绝对定位的溢出和折叠前的缓存，只用于有独立滚动条的查看页。
                    const _b = document.body;
                    if (!_b || (explicitToggle !== true && (foldFrames.size || groupReportFrame))) return;
                    // 高度在 cp-blank / dock-reading 类名落地后读取。
                    // 这些类会改变正文的显示与间距，提前读取会让 Qt 卡片暂时
                    // 停在上一版高度，下一次回报才突然跳到正确值。
                    // 🐛 滚动判据修复：body 才是真正的滚动容器
                    // （CSS body{{overflow-y:scroll; max-height}}），而 Qt 侧的
                    // page().scrollPosition() 是文档级、恒为 0，无法用于边界判定。
                    // 故在高频回传中顺带携带 body 的 scrollTop / clientHeight，
                    // Python 侧据此算出真实可滚动量 = scrollHeight - clientHeight。
                    // 注意保持'|'分隔协议，旧解析器（仅高度）仍可工作。
                    // 🐛 第 4 字段「卡片内阅读标志」：body/cp/tc 任一被用户上滚
                    // 即为 1（语义与各容器自动滚底守卫同源，单一真相）。缺此字段时
                    // 流式每个高度变化都会把卡片拉回「底部对齐」固定姿态。
                    var _rd = (window._userScrolledWithin === true);
                    try {{
                        var _cpR = document.getElementById('content-placeholder');
                        if (_cpR && _cpR._userScrolledUp === true) _rd = true;
                        var _tcR = document.getElementById('tool-content');
                        if (_tcR && _tcR._userScrolledUp === true) _rd = true;
                    }} catch (_e) {{}}
                    if (window._toolCompactMode && window._streamingActive) {{
                        _b.classList.toggle('dock-reading', _rd);
                    }}
                    // [T37] 第 5 字段：正文可见文本长度（内容哨兵数据源）。
                    // Python 侧用它对照 _markdown_text 积压量，检测"DOM 内容丢失"
                    // （池化误清 / 渲染链路停摆 / JS 注入失败等各类根因）并自动补渲。
                    // 查询失败发 -1：Python 侧视作"未知"，哨兵不动作（旧骨架无此字段同效）。
                    // 🐛 2026-12-11 纯图表正文被误判空白：原口径只数 textContent 字符，
                    // 而 ```widget / echarts 围栏的正文全在 iframe/canvas 里，textContent
                    // 近乎 0 → 哨兵每次巡检都判"正文近乎空"→ 强制全量补渲 → force_full
                    // 清空容器销毁 iframe → 重建。一条消息里画第二个图表时，上面已渲染好的
                    // 图表就「出现→消失→再出现」疯狂闪烁（实测日志
                    // "[content-sentinel] 正文近乎空(dom=15)但 markdown 积压 1279 字符"，
                    // 探针 _probe_widget_killer.py 抓到凶手栈为 innerHTML 清空）。
                    // 口径修正：每个实体内容节点按等效字符折算计重，纯图表正文不再判空。
                    // 该字段只用于「是否近乎空」的判据，折算值不影响真实文本语义。
                    var _cl = -1;
                    var _hasSolid = false;
                    try {{
                        var _cpL = document.getElementById('content-placeholder');
                        if (_cpL) {{
                            const summary = contentSummary(_cpL, _CP_SOLID_SEL, _CP_SOLID_MAX, _CP_SOLID_WEIGHT);
                            _cl = summary.length;
                            _hasSolid = summary.solid;
                        }}
                    }} catch (_e2) {{}}
                    // [T38] 空正文折叠：长工具循环期间正文无内容却仍占一块空白，
                    // 被误读为"白屏"。无可见文本且无实体内容（图片/公式/表格/图表/
                    // 代码块）时给 body 打 cp-blank，CSS 在坞态下把正文区收为零高度；
                    // 一旦有内容立即摘除。翻转才改 class，避免高频写 DOM 属性。
                    try {{
                        var _cpE = document.getElementById('content-placeholder');
                        if (_cpE) {{
                            var _blank = !_hasSolid;
                            if (_blank !== _cpE._blankState) {{
                                _cpE._blankState = _blank;
                                document.body.classList.toggle('cp-blank', _blank);
                            }}
                        }}
                    }} catch (_e3) {{}}
                    // [WHEEL-ARM] 第 6 字段：body 之外的滚动容器有无可滚量。
                    // #tool-content / 代码块 / 图表区都是独立 max-height 滚动区，
                    // 它们的滚动**不改变 body 几何**，只靠 body 三个值判不出
                    // "卡内还能不能滚"→ 武装态（点击过正文）的滚轮会被误判给
                    // 外层，折叠框内部滚不动（2026-10-14 修）。
                    // 逐容器累加可滚量，任一 > 0 即发 '1'。查询异常发 '0' 由
                    // Python 侧按"不可滚"处理：真异常时内层同样滚不动，交外层更合理。
                    const fullCard = document.documentElement.classList.contains('dfx-full-card');
                    // 整卡的纵向滚轮始终交给 Qt，跳过每次测高遍历全部代码块、表格和图表。
                    var _ins = 0;
                    if (!fullCard) try {{
                        // ⚠️ `#content-placeholder` 留在名单里：坞态已不再给正文
                        // 限高（[T44]），但正文内嵌的代码块/图表仍可能自带内滚；
                        // 漏掉它 → ins 判 0 → Python 侧把「点击正文优先滚内部」
                        // 误判成「卡内无人消费」→ 滚轮全交外层。
                        var _tcs = document.querySelectorAll(
                            '#content-placeholder, #tool-content, .dfx-group-body[data-live], .code-container, .code-content, .table-scroll-wrapper, .echarts-container'
                        );
                        for (var _ti = 0; _ti < _tcs.length; _ti++) {{
                            var _te = _tcs[_ti];
                            if (_te.scrollHeight - _te.clientHeight > 1) {{ _ins = 1; break; }}
                        }}
                    }} catch (_e4) {{}}
                    var prefix = (explicitToggle === true || _groupHeightSync) ? 'pywebview_group_height:' : 'pywebview_height:';
                    if (_groupHeightSync && !foldFrames.size) _groupHeightSync = false;
                    // 临时导出样式需要在 body 内分段截图，不能改写导出位置。
                    if (fullCard && _b.scrollTop && !document.getElementById('dfx-export-style')) _b.scrollTop = 0;
                    let h = fullCard ? _b.offsetHeight : _b.scrollHeight;
                    // 已展开、绝对定位的详情不占父级布局高度，却确实需要可点击的绘制区域。
                    // 只补实际展开的节点边界，保留折叠后忽略过期 scrollHeight 的行为。
                    if (fullCard && _b.scrollHeight > h) {{
                        for (const detail of _b.querySelectorAll('details[open]')) {{
                            if (!detail.offsetParent || getComputedStyle(detail).position !== 'absolute') continue;
                            const end = detail.getBoundingClientRect().bottom - _b.getBoundingClientRect().top;
                            h = Math.max(h, Math.ceil(end));
                        }}
                    }}
                    if (fullCard && window._dfxSparse) window._dfxObservedEpoch = window._dfxGeometryEpoch;
                    if (fullCard && explicitToggle === true && (foldFrames.size || foldStamp || interrupted)) {{
                        stampFoldHeight(h + 2, tailBand);
                    }}
                    const _vw = Math.round(window.innerWidth || _b.clientWidth || 0);
                    // 仅正文仍在逐帧显示时附加第九字段。保留真实文字长度，思考区独立计量。
                    const tw = window._v2tw;
                    const revealing = tw?.raf && tw.buf && !tw.reasoning && tw.cid === 'content-placeholder'
                        && tw.node?.isConnected;
                    // 嵌套动画只预告一次所需的绘制空间，逻辑高度仍取每拍实际排版。
                    let reserve = 0;
                    if (fullCard && explicitToggle === true && !window._streamingActive) {{
                        for (const motion of foldFrames.values()) {{
                            if (motion.nested) reserve = Math.max(reserve, Math.ceil(motion.to - motion.from), 1);
                        }}
                    }}
                    console.log(prefix + h + '|' + (_b.scrollTop|0) + '|' + (_b.clientHeight|0) +
                        '|' + (_rd ? '1' : '0') + '|' + _cl + '|' + _ins + '|' + _vw + '|' + window._dfxGeometryEpoch +
                        (reserve ? (revealing ? '|1|' : '|0|') + reserve : (revealing ? '|1' : '')));
                }}
                // 批量报告高度：合并同一帧内的多次请求，动画期间仍暂停报告。
                //
                // [T29] rAF ×3 → ×1：原本的"3 帧合并"是为「流式每 chunk 一次 IPC」
                // 设计的，但打字机揭示队列（_twStep）已把上报节流到 ≥80ms 一次
                // （约 12.5Hz），两层节流串联纯属重复 —— 白送 ~33ms 的高度延迟，
                // 与后续 Python 侧 80ms 防抖相加后总延迟达 130~210ms，表现为卡片
                // 高度"憋一下再整块蹦高"的顿挫感。保留单帧合并（同一帧内多次
                // 请求去重）即可，合并语义不变、延迟砍到 ~16ms。
                let _heightReportPending = false;
                function reportHeightDebounced() {{
                    if (toolSectionTransitionActive || foldFrames.size) return;  // 动画期间暂停
                    if (_heightReportPending) return;
                    _heightReportPending = true;
                    requestAnimationFrame(function _batchTick() {{
                        reportHeight();
                        _heightReportPending = false;
                    }});
                }}

                // ===== 正文/非正文分区：将工具块/思考块从内容区移到独立可滚动容器 =====
                // 编辑类工具（write/edit/multi_edit）保留在正文中，不迁移到"工具与思考"区域
                // 子代理/提问类工具（subagent_para/question）与编辑工具类似，
                // 属于 AI 与用户之间的直接交互结果，保留在正文中体验更连贯。
                // 工具名集合由 Python 渲染端派生（registry 声明），经 data-keep-in-content 属性传入，
                // JS 不再硬编码工具名。
                var _EDIT_TOOLS_SELECTOR = ':not([data-keep-in-content="true"])';

                // 更新"工具与思考"标题（分项计数：思考 / 操作 / 失败操作）
                function _updateToolSectionHeader() {{
                    var toolContent = document.getElementById('tool-content');
                    var separator = document.getElementById('tool-separator');
                    if (!separator) return;
                    // 三类分别计数（后代查询：块可能裹在 data-block-wrapper 里）
                    // 思考：折叠思考块 / 流式思考尾 / 简洁模式思考行
                    // 操作：工具块（含运行中的 tool-streaming-block）
                    // 失败操作：Python 渲染时在根节点打了 data-tool-success="false"
                    //   （见 render_helpers._tool_success_attr），运行中块没有该属性
                    var thinkN = 0, toolN = 0, failN = 0;
                    if (toolContent) {{
                        thinkN = toolContent.querySelectorAll(
                            '.think-block, .think-streaming, .think-compact').length;
                        toolN = toolContent.querySelectorAll('.tool-block').length;
                        failN = toolContent.querySelectorAll(
                            '.tool-block[data-tool-success="false"]').length;
                    }}
                    // 计数独立成 pill：标题字符串恒定，计数变化只改药丸内容与显隐
                    var countEl = separator.querySelector(':scope > .ts-count');
                    if (countEl) {{
                        var parts = [];
                        if (thinkN > 0) parts.push(thinkN + ' 次思考');
                        if (toolN > 0) parts.push(toolN + ' 次操作');
                        if (failN > 0) parts.push(failN + ' 次失败操作');
                        var txt = parts.join(' · ');
                        countEl.textContent = txt;
                        countEl.style.display = txt ? '' : 'none';
                    }}
                    // ── 自动展开：流式时有新工具且当前折叠 → 展开 ──
                    // ⚠️ 必须同时满足 window._streamingActive（流式进行中）：流式结束的
                    // 终渲染会再跑一次本函数，此时 DOM 里可能残留 data-streaming="true"
                    // （JS 注入的运行框未转型 / 思考块尚未正式化），而折叠已由
                    // _setStreamingDock(false, collapse_after) 同帧做过 —— 只看 data-streaming
                    // 会把刚折叠好的工具区重新顶开。[T44] 工具区在正文上方，这一收一放 =
                    // 正文先上移再下移数百 px（结束瞬间「文字上下抖动」）。
                    // keep_dock 路径（工具仍在跑）不会调 _setStreamingDock(false)，
                    // _streamingActive 保持 true，自动展开行为不变。
                    var _hasStreaming = window._streamingActive
                        && document.querySelector('#tool-content [data-streaming="true"]');
                    var _tsEl = document.getElementById('tool-section');
                    if (_hasStreaming && _tsEl && _tsEl.getAttribute('data-collapsed') === 'true') {{
                        // 过渡期间抑制中间态高度报告，结束后终值单报
                        _beginToolSectionTransition();
                        _tsEl.setAttribute('data-collapsed', 'false');
                        separator.setAttribute('aria-expanded', 'true');
                    }}
                    // 工具有内容且区可见 → 顶部新出现的惰注入块此刻才需要构造内容
                    if (typeof window._ensureVisibleToolBodies === 'function') window._ensureVisibleToolBodies();
                }}

                function reorganizeContent() {{
                    var container = document.getElementById('content-placeholder');
                    var toolSection = document.getElementById('tool-section');
                    var toolContent = document.getElementById('tool-content');
                    if (!container || !toolContent || !toolSection) return;
                    // 找出容器内所有需要迁移到工具区的块（编辑类工具保留在正文）
                    // 🆕 .think-compact：简洁模式下的思考纯文本行，非折叠框
                    var blocks = container.querySelectorAll(
                        '.tool-block' + _EDIT_TOOLS_SELECTOR + ', ' +
                        '.think-block, .think-streaming, .think-compact, ' +
                        '[data-tool-call-id]' + _EDIT_TOOLS_SELECTOR
                    );
                    if (blocks.length === 0) {{
                        // 容器没有需要迁移的块 —— 若 tool-content 空就隐藏整个区
                        // [#12 R1] display:none 会把节点移出渲染树（scrollTop 强制
                        // 归零），切 none 前快照、恢复 '' 后写回，避免折叠框内滚动
                        // 位置丢失（"折叠框内滚轮置顶"回归修复）。
                        var _r1WasHidden = toolSection.style.display === 'none';
                        if (!_r1WasHidden) toolSection._r1SavedTop = toolContent.scrollTop;
                        if (toolContent.children.length === 0) {{
                            toolSection.style.display = 'none';
                            return;
                        }}
                        // tool-content 仍有 data-tool-injected 流式块 / 旧搬移块
                        // （markdown 被缩短、块被删除），仍需刷新 header
                        toolSection.style.display = '';
                        if (_r1WasHidden) _progScroll(toolContent, toolSection._r1SavedTop || 0);
                        _updateToolSectionHeader();
                        // 坞态（流式中）：自动滚底显示最新活动（尊重用户上滚）
                        if (window._streamingActive && window._toolCompactMode) _scrollToolContentToBottom();
                        return;
                    }}
                    // ── [PERF v2] 单次扫描 blocks：posMap + thinkKeys + toolIds + thinkStreaming ──
                    // 原实现有 4 个独立 forEach 重复遍历，v2 合并为单次，O(n²) → O(n)
                    var posMap = Object.create(null);
                    var _currentThinkKeys = new Set();
                    var _currentToolIds = new Set();
                    // 🐛 修复（工具完成框残留/两份/沉底）：无 tool_call_id 的块也要登记身份。
                    // 【根因】`<tool>` 协议块解析不到 tool_call_id 时产物是 data-tool-call-id=""，
                    // 而下方过期清理分支用 `if (_etid && ...)` 判定 —— **空串为假**，整个条件
                    // 短路 → 这类块永不清理。内容一变 block_key 就变（sha1 of 工具名+参数+结果），
                    // 新块迁入工具区、旧块留在原地，渲染几次就几份（真实 DOM 复现：
                    // tests/debug/unclosed_tool_completed_linger.py 工具区块数 1→2→3→4）。
                    // 【修复】用 data-block-key 作为第二身份判据：无 id 的块按 bk 判过期。
                    // 与 _currentToolIds 同处单次扫描登记（保持 PERF v2 的 O(n) 单遍结构）。
                    var _currentToolBlockKeys = new Set();
                    var _hasNewThinkStreaming = false;
                    var _thinkStreamingEl = null;
                    for (var _bi = 0; _bi < blocks.length; _bi++) {{
                        var _el = blocks[_bi];
                        var _bk = _el.getAttribute('data-block-key');
                        var _tid = _el.getAttribute('data-tool-call-id');
                        if (_bk) posMap['bk:' + _bk] = _bi;
                        if (_tid) {{
                            posMap['tcid:' + _tid] = _bi;
                            _currentToolIds.add(_tid);
                        }}
                        if (_bk && (
                            _el.classList.contains('think-block')
                            || _el.classList.contains('think-streaming')
                            || _el.classList.contains('think-compact')
                        )) {{
                            _currentThinkKeys.add(_bk);
                        }}
                        // 工具块（含空 id）统一登记 block_key，供清理判据使用
                        if (_bk && !_tid && _el.classList.contains('tool-block')) {{
                            _currentToolBlockKeys.add(_bk);
                        }}
                        if (_el.classList.contains('think-streaming')) {{
                            _hasNewThinkStreaming = true;
                            _thinkStreamingEl = _el;
                        }} else if (!_bk && !_tid) {{
                            // 无稳定标识的块（备用扩展）—— 用 blocks 中的序号
                            _el._posIdx = _bi;
                        }}
                    }}
                    // ── [PERF v2] 单次遍历 toolContent 子节点：think-streaming + 过期清理 ──
                    var _oldThinkStreaming = null;
                    var _toolKids = toolContent.children;
                    for (var _ti = 0; _ti < _toolKids.length; _ti++) {{
                        var _tk = _toolKids[_ti];
                        if (_tk.classList.contains('think-streaming') && !_oldThinkStreaming) {{
                            _oldThinkStreaming = _tk;
                        }}
                    }}
                    if (!_hasNewThinkStreaming && _oldThinkStreaming) {{
                        _oldThinkStreaming.remove();
                        _oldThinkStreaming = null;
                    }}
                    // 清理过期 think-block / think-compact + 过期 tool-block
                    var _existingKids = Array.prototype.slice.call(toolContent.children);
                    for (var _ei = 0; _ei < _existingKids.length; _ei++) {{
                        var _eel = _existingKids[_ei];
                        if (!_eel || !_eel.parentNode) continue;
                        var _ebk = _eel.getAttribute('data-block-key');
                        var _etid = _eel.getAttribute('data-tool-call-id');
                        // 过期 think 块
                        if (
                            _ebk
                            && !_currentThinkKeys.has(_ebk)
                            && !_etid
                            && (
                                _eel.classList.contains('think-block')
                                || _eel.classList.contains('think-compact')
                            )
                        ) {{
                            _eel.remove();
                            continue;
                        }}
                        // 过期 tool 块（保留流式进行中的块）
                        // 🐛 修复（工具完成框残留/两份/沉底）：身份判据由「仅 tool_call-id」
                        // 扩为「id 或 block_key」。无 id 的块（data-tool-call-id=""）在旧条件下
                        // 整个短路 → 永不清理 → 每轮渲染追加一份、恒沉底（详见扫描处注释）。
                        // ⚠️ 两个判据互斥使用：有 id 用 id（同一工具多形态块共用 id），
                        // 无 id 才用 bk（避免 id 与 bk 双判据对同一块给出矛盾结论）。
                        if (
                            _eel.getAttribute('data-streaming') !== 'true'
                            && _eel.classList.contains('tool-block')
                            && (
                                (_etid && !_currentToolIds.has(_etid))
                                || (!_etid && _ebk && !_currentToolBlockKeys.has(_ebk))
                            )
                        ) {{
                            _eel.remove();
                            continue;
                        }}
                    }}
                    // 从正文移除已存在稳定标识的重叠块，其余搬移到工具区
                    // 🐛 修复吞内容 + 闪烁：think-streaming 用 replaceChild 原地替换
                    // （保 DOM 位置，更新内容）
                    var moved = false;
                    for (var _mi = 0; _mi < blocks.length; _mi++) {{
                        var _mel = blocks[_mi];
                        var _mbk = _mel.getAttribute('data-block-key');
                        var _mtid = _mel.getAttribute('data-tool-call-id');
                        var _dup = (_mbk && toolContent.querySelector('[data-block-key="' + _mbk + '"]'))
                                || (_mtid && toolContent.querySelector('[data-tool-call-id="' + _mtid + '"]'));
                        if (_dup) {{
                            if (_mel.parentNode === container) _mel.remove();
                        }} else if (_mel.classList.contains('think-streaming') && _oldThinkStreaming) {{
                            if (_mel.parentNode === container && _oldThinkStreaming.parentNode) {{
                                _oldThinkStreaming.parentNode.replaceChild(_mel, _oldThinkStreaming);
                            }}
                        }} else if (_mel.parentNode === container) {{
                            toolContent.appendChild(_mel);
                            moved = true;
                        }}
                    }}
                    // ▓▓ Bug B 方案 D+：把 markdown 渲染块的 data-order 补齐，统一排序/插入的尺度 ▓▓
                    // 根因：flow 结束时 save/restore 会按 data-order 把"仍在流式"的工具块插回，
                    // 但其插入循环只比较带 data-order 的子节点；而 think 块/完成工具块由 markdown
                    // 渲染，只有 posMap（btn-key/tool-call-id）没有 data-order → 插入循环找不到
                    // 目标 → appendChild 沉底 → 折叠框内"所有思考在前、所有工具在后"（容器 posMap
                    // 未含仍在流式、尚未进入 _content_data 的工具块，需用其 floor(data-order) 修正）。
                    // 此处为缺 data-order 的块补上 = posMap 位置 + 排在其前的流式工具数，使 sort
                    // 与 save/restore 插入共用同一把尺子（与 _count_think_tool_prefix 同尺度）。
                    // 🆕 方案 E：_streamFloors 初始化为 save 阶段暂存的流式块 data-order
                    // （window.__pendingStreamFloors）——save 会把所有 data-tool-call-id 块
                    // （含仍在流式的工具块）从 DOM 移除，导致下方从 toolContent.children 收集
                    // 时恒为空、修正失效；暂存数组补回这条信息，使"排在其前的流式工具数"
                    // 在坞态归位瞬间也能正确计入（否则思考块补齐的 data-order 偏小 → restore
                    // 插回的工具块找不到比它大的节点 → 全部 appendChild 沉底）。
                    var _streamFloors = (window.__pendingStreamFloors || []).slice();
                    var _allKids = Array.prototype.slice.call(toolContent.children);
                    for (var _sf = 0; _sf < _allKids.length; _sf++) {{
                        if (_allKids[_sf].getAttribute('data-streaming') === 'true') {{
                            var _sfOd = parseFloat(_allKids[_sf].getAttribute('data-order'));
                            if (!isNaN(_sfOd)) _streamFloors.push(Math.floor(_sfOd));
                        }}
                    }}
                    // 🆕 Bug B 方案 G：标记"是否补齐过 data-order"。save/restore 后
                    // tool-content 的键序列可能与上次相同（__lastOrder diff 误判"顺序未变"
                    // → 跳过 sort），但块物理顺序已被 restore/迁移打乱（data-order 与
                    // 物理顺序不一致）→ 折叠框内"思考在前、工具在后"。凡补齐过
                    // data-order（说明经历 markdown 重渲染 + save/restore），必须强制 sort。
                    var _assignedDataOrder = false;
                    for (var _oa = 0; _oa < _allKids.length; _oa++) {{
                        var _oaKid = _allKids[_oa];
                        if (_oaKid.getAttribute('data-order') !== null) continue;
                        var _oaBk = _oaKid.getAttribute('data-block-key');
                        var _oaTid = _oaKid.getAttribute('data-tool-call-id');
                        var _oaPos = (_oaBk && posMap['bk:' + _oaBk] !== undefined)
                            ? posMap['bk:' + _oaBk]
                            : (_oaTid && posMap['tcid:' + _oaTid] !== undefined)
                                ? posMap['tcid:' + _oaTid]
                                : null;
                        if (_oaPos === null) continue;
                        var _oaBefore = 0;
                        for (var _sf2 = 0; _sf2 < _streamFloors.length; _sf2++) {{
                            if (_streamFloors[_sf2] <= _oaPos) _oaBefore++;
                        }}
                        _oaKid.setAttribute('data-order', String(_oaPos + _oaBefore));
                        _assignedDataOrder = true;
                    }}
                    // ── [PERF v2] 顺序哈希 diff：键序列未变时跳过 sort + appendChild ──
                    // 流式期间大部分 updateContent 走"键序列未变"快路径，避免 sort 抖动
                    var _curKeys = [];
                    var _curKids = toolContent.children;
                    for (var _ci = 0; _ci < _curKids.length; _ci++) {{
                        var _ck = _curKids[_ci];
                        var _ckbk = _ck.getAttribute('data-block-key');
                        var _cktid = _ck.getAttribute('data-tool-call-id');
                        if (_ckbk) {{
                            _curKeys.push('bk:' + _ckbk);
                        }} else if (_cktid) {{
                            _curKeys.push('tcid:' + _cktid);
                        }} else {{
                            _curKeys.push('idx:' + _ci);
                        }}
                    }}
                    var _lastOrder = toolContent.__lastOrder;
                    // 🆕 Bug B 方案 G：补齐过 data-order（markdown 重渲染 + save/restore 路径）
                    // → 键序列 diff 不可靠（键相同但物理顺序已被 restore 打乱），强制 sort。
                    var _orderChanged = _assignedDataOrder || !_lastOrder || _lastOrder.length !== _curKeys.length;
                    if (!_orderChanged) {{
                        for (var _di = 0; _di < _curKeys.length; _di++) {{
                            if (_curKeys[_di] !== _lastOrder[_di]) {{
                                _orderChanged = true;
                                break;
                            }}
                        }}
                    }}
                    // 🐛 修复（完成框沉底）：restore 恒 appendChild 沉底 + append_tool_result
                    // 原地 replaceChild 转换（继承 data-order、物理位置不动）后，完成块
                    // data-order 正确但物理滞留底部；S1（正文先于工具结束）终渲染后无新
                    // markdown 块 → 键集合恒同且无块缺 data-order → 上述 diff 全绿跳过
                    // sort → 沉底固化。按物理顺序检查 data-order 单调性：跳过运行中块
                    // （1e9 沉底语义，data-order 是调用时刻旧快照）与无 data-order 块
                    // （think-streaming 待补齐），发现倒序即强制 sort（getPos 为权威
                    // 排序，物理已正确时 sort 结果不变，零视觉影响）。
                    if (!_orderChanged) {{
                        var _prevOd = -Infinity;
                        for (var _mi = 0; _mi < _curKids.length; _mi++) {{
                            var _mk = _curKids[_mi];
                            if (_mk.classList && _mk.classList.contains('tool-streaming-block')) continue;
                            var _mod = _mk.getAttribute('data-order');
                            if (_mod === null) continue;
                            var _mv = parseFloat(_mod);
                            if (isNaN(_mv)) continue;
                            if (_mv < _prevOd) {{ _orderChanged = true; break; }}
                            _prevOd = _mv;
                        }}
                    }}
                    if (_orderChanged) {{
                        // 顺序变了：用 sort 一次性重排（避免多次 appendChild 抖动）
                        var _sortedChildren = Array.prototype.slice.call(toolContent.children).sort(function(a, b) {{
                            function getPos(el) {{
                                // 🆕 F1：运行中工具块（tool-streaming-block）强制沉底——
                                // 不被调用时刻快照 data-order 排到思考块上方（dock 语义：
                                // 最新活动最下）。be57674d 方案 D 引入 data-order 排序后，
                                // 运行中块 data-order 是工具调用时刻锚点前 think/tool 计数
                                // （固定快照），后续思考块补出更大 data-order → sort 把运行中
                                // 块排到思考块上方。此处对运行中工具块直接返回 1e9（沉底），
                                // 与 be57674d~1 回归前行为一致（无 data-order → 1e9 恒沉底）。
                                // ⚠️ 必须用 class 判定而非 data-streaming 属性——think-streaming
                                // （思考流式块）同样带 data-streaming="true"，但应保持在上方。
                                if (el.classList && el.classList.contains('tool-streaming-block')) {{
                                    return 1e9;
                                }}
                                // 🆕 方案 D：data-order 优先——JS 注入的工具块
                                // （save-restore 恢复块 / append_tool_result
                                // 完成块）不在 #content-placeholder 中，posMap 查不到，
                                // 无 data-order 会返回 1e9 恒沉底 → 折叠框内
                                // "所有思考在前、所有工具在后"（Bug B 第三条路径）。
                                // data-order 与 posMap 同尺度（锚点前 think/tool 块
                                // 计数 + 同锚点序号细分），可直接混合比较排序。
                                var od = el.getAttribute('data-order');
                                if (od !== null) {{
                                    return parseFloat(od);
                                }}
                                var bk = el.getAttribute('data-block-key');
                                var tid = el.getAttribute('data-tool-call-id');
                                if (bk && posMap['bk:' + bk] !== undefined) return posMap['bk:' + bk];
                                if (tid && posMap['tcid:' + tid] !== undefined) return posMap['tcid:' + tid];
                                if (el._posIdx !== undefined) return el._posIdx;
                                return 1e9;
                            }}
                            return getPos(a) - getPos(b);
                        }});
                        for (var _ri = 0; _ri < _sortedChildren.length; _ri++) {{
                            toolContent.appendChild(_sortedChildren[_ri]);
                        }}
                        toolContent.__lastOrder = _curKeys;
                    }}
                    // [#12 R1] display 切换空窗保护：none→'' 恢复时写回快照，
                    // ''→none 前更新快照（同 reorganizeContent 空分支语义）。
                    var _r1WasHidden = toolSection.style.display === 'none';
                    if (!_r1WasHidden) toolSection._r1SavedTop = toolContent.scrollTop;
                    toolSection.style.display = toolContent.children.length > 0 ? '' : 'none';
                    if (_r1WasHidden && toolSection.style.display === '') _progScroll(toolContent, toolSection._r1SavedTop || 0);
                    if (moved || toolContent.children.length > 0) _updateToolSectionHeader();
                    // 坞态（流式中）：新条目进入后自动滚底
                    if (window._streamingActive && window._toolCompactMode) _scrollToolContentToBottom();
                }}
                // 手动开合按工具区自然高度插值，自动开合仍走 CSS 过渡。
                function _toggleToolSection(sep, evt) {{
                    var toolSection = document.getElementById('tool-section');
                    if (!sep || !toolSection) return;
                    if (evt) {{
                        evt.stopPropagation();
                        evt.preventDefault();
                        console.log('pywebview_action:group_toggle');
                    }}
                    var collapsed = toolSection.getAttribute('data-collapsed') === 'true';
                    var toolContent = document.getElementById('tool-content');
                    const from = toolContent.getBoundingClientRect().height;
                    cancelFold(toolContent);
                    toolContent.style.transition = 'none';
                    toolSection.setAttribute('data-collapsed', String(!collapsed));
                    sep.setAttribute('aria-expanded', String(collapsed));
                    if (collapsed) window._requestLazyToolBodiesIn(toolContent);
                    const to = toolContent.getBoundingClientRect().height;
                    startFold(toolContent, from, to, collapsed, function() {{
                        toolContent.style.transition = '';
                    }});
                    try {{ sessionStorage.setItem('_toolSectionCollapsed', collapsed ? '0' : '1'); }} catch(_err) {{}}
                }}
                // SVG 图形节点也要能挂 .context-tag：<g class="context-tag"
                // data-type="ask" data-content="..."> 与 <span> 走同一条点击链。
                document.addEventListener('click', e => {{
                    // 保留 summary 内链接和按钮的原生行为。带 name 的互斥组由浏览器处理。
                    const detailSummary = e.target.closest?.('summary');
                    const detail = detailSummary?.parentElement;
                    if (detail?.localName === 'details' && !e.defaultPrevented &&
                        !e.target.closest('a,button,input,select,textarea,[contenteditable]')) {{
                        console.log('pywebview_action:group_toggle');
                    }}
                    if (!e.defaultPrevented && detail?.localName === 'details' && !detail.hasAttribute('name') &&
                        detail.querySelector(':scope > summary') === detailSummary &&
                        !e.target.closest('a,button,input,select,textarea,[contenteditable]') &&
                        !reduceFoldMotion()) {{
                        const previous = foldFrames.get(detail);
                        const opened = previous ? !previous.opened : !detail.open;
                        const from = detail.getBoundingClientRect().height;
                        cancelFold(detail);
                        e.preventDefault();
                        detail.open = true;
                        const box = detail.getBoundingClientRect();
                        const style = getComputedStyle(detail);
                        const to = opened ? box.height : detailSummary.getBoundingClientRect().bottom - box.top +
                            parseFloat(style.paddingBottom) + parseFloat(style.borderBottomWidth);
                        startFold(detail, from, to, opened, function() {{ detail.open = opened; }});
                        return;
                    }}
                    const sep = e.target.closest('#tool-separator');
                    if (sep) {{
                        _toggleToolSection(sep, e);
                        return;
                    }}
                    const btn = e.target.closest('button[data-action]');
                    if (btn) {{
                        const act = btn.getAttribute('data-action');
                        // 工具和图表的复制按钮仍自带数据。代码栏的保存和复制共用一份原文。
                        const b64 = btn.getAttribute('data-copy') ?? btn.closest('.dfx-code-bar')?.getAttribute('data-copy');
                        const lang = btn.getAttribute('data-lang') || '';
                        // Qt 在解码 UTF-8 后统一写剪贴板，避免浏览器再写入 atob 的二进制字符串。
                        console.log('pywebview_action:' + act + ':' + b64 + ':' + lang);
                        return;
                    }}
                    // 工具卡里的文件地址：点击打开（相对路径由宿主按会话 workdir 解析）。
                    // 必须先于 .cm-collapsible__summary：路径在折叠头 button 内部，
                    // 不抢断就会同时触发展开。
                    const preview = e.target.closest('[data-preview-tool][data-preview-target]');
                    if (preview) {{
                        e.stopPropagation();
                        e.preventDefault();
                        console.log('pywebview_action:tool_preview:' + preview.dataset.previewTool + ':' +
                                    encodeURIComponent(preview.dataset.previewTarget));
                        return;
                    }}
                    const openTarget = e.target.closest('[data-open-path]');
                    if (openTarget) {{
                        e.stopPropagation();
                        e.preventDefault();
                        const callId = openTarget.getAttribute('data-tool-call-id') || '';
                        console.log(
                            'pywebview_action:open_file:' +
                                encodeURIComponent(openTarget.getAttribute('data-open-path') || '') +
                                ':' + encodeURIComponent(callId)
                        );
                        return;
                    }}
                    const summary = e.target.closest('.cm-collapsible__summary');
                    if (summary) {{
                        const block = summary.closest('.cm-collapsible');
                        if (block) {{
                            console.log('pywebview_action:group_toggle');
                            const _expand = block.dataset.expanded !== 'true';
                            // 懒注入块：body 内容还没构造，先向 Python 请求，注入后再展开
                            // （展开动画读 body.scrollHeight，DOM 必须先有内容）。
                            // typeof 守卫：旧骨架（无请求函数）降级为直接展开空 body，
                            // 不能因函数缺失而永远展不开。
                            if (
                                _expand &&
                                block.dataset.lazyBody === '1' &&
                                typeof window._requestToolBodyFor === 'function'
                            ) {{
                                window._requestToolBodyFor(block, true);
                                return;
                            }}
                            animateCollapsible(block, _expand);
                        }}
                        return;
                    }}
                    const tag = e.target.closest?.('.context-tag');
                    if (tag) {{
                        var tagType = tag.getAttribute('data-type') || tag.getAttribute('data-action') || '';
                        var sessionId = tag.getAttribute('data-session-id') || '';
                        var tagContent = sessionId || tag.getAttribute('data-content') || tag.getAttribute('data-title') || '';
                        e.stopPropagation();
                        e.preventDefault();
                        console.log('pywebview_action:context|||' + tagContent + '|||' + tagType);
                        return;
                    }}
                    // 图片点击 → 内置预览（可滚轮缩放）
                    // 原为 'pywebview_action:open_url:' 直接交给系统默认程序打开：
                    // 跳出应用、体验割裂；且 data:/qrc: 的 src 交给 openUrl 后
                    // 实际无响应。改为内置预览，无法预览时由宿主回退 openUrl。
                    const thumb = e.target.closest('.tool-image-preview');
                    const img = thumb ? thumb.querySelector('img') : e.target.closest('#content-placeholder img');
                    if (img) {{
                        e.stopPropagation();
                        e.preventDefault();
                        const source = thumb ? img.src.replace(/[?]dfx_rev=-?[0-9]+$/, '') : img.src;
                        console.log('pywebview_action:preview_image:' + source);
                        return;
                    }}
                    const link = e.target.closest('a');
                    if (link) {{
                        // 本地文件链接只响应用户点击。
                        if (link.href && link.href.startsWith('file://')) {{
                            e.preventDefault();
                            if (!e.isTrusted) return;
                            // link.href 已按骨架资源目录展开，保留正文中原始的相对文件路径。
                            const raw = (link.getAttribute('href') || '').trim();
                            const relative = raw && !/^(?:[a-z][a-z0-9+.-]*:|[/?#\\\\])/i.test(raw);
                            console.log('pywebview_action:open_url:' + (relative ? raw : link.href));
                            return;
                        }}
                        console.log('pywebview_action:link_found:' + link.href);
                    }}
                    if (link && link.href && !link.href.startsWith('file://')) {{
                        e.preventDefault();
                        console.log('pywebview_action:open_url:' + link.href);
                    }}
                }});
                document.addEventListener('DOMContentLoaded', () => {{
                    console.log('pywebview_ready');
                    // 历史会话折叠状态由 _on_js_ready 中的 Python 侧设置
                    // （避免 DOMContentLoaded 时 window._isHistoryCard 尚未就绪的时序问题）。
                    // 此处仅恢复流式会话的 sessionStorage 折叠偏好。
                    try {{
                        var _stored = sessionStorage.getItem('_toolSectionCollapsed');
                        if (_stored === '1') {{
                            var _ts = document.getElementById('tool-section');
                            var _sep = document.getElementById('tool-separator');
                            if (_ts) _ts.setAttribute('data-collapsed', 'true');
                            if (_sep) _sep.setAttribute('aria-expanded', 'false');
                        }}
                    }} catch(_e) {{}}
                    // 无障碍：键盘 Enter / Space 触发折叠切换（WCAG button 模式）
                    var _sepEl = document.getElementById('tool-separator');
                    if (_sepEl) {{
                        _sepEl.addEventListener('keydown', function(kEvt) {{
                            if (kEvt.key === 'Enter' || kEvt.key === ' ') {{
                                _toggleToolSection(_sepEl, kEvt);
                            }}
                        }});
                    }}
                    reportHeight();
                    // 初始即可见的工具区（sessionStorage 恢复展开 / 无记录默认展开）
                    // 里可能有惰注入块，首帧后补一次内容
                    if (typeof window._ensureVisibleToolBodies === 'function') {{
                        requestAnimationFrame(window._ensureVisibleToolBodies);
                    }}
                    var dockSection = document.getElementById('tool-section');
                    function syncDockFooter() {{
                        document.body.classList.toggle('dock-collapsed-footer', dockSection.dataset.collapsed === 'true');
                    }}
                    syncDockFooter();
                    new MutationObserver(syncDockFooter).observe(dockSection, {{attributes:true, attributeFilter:['data-collapsed']}});
                    // 原生 details 会改变滚动范围，即使正文外框的尺寸不变。
                    document.addEventListener('toggle', e => {{
                        if (e.target.localName === 'details' && !foldFrames.size && !groupReportFrame) reportHeight(true);
                    }}, true);
                    // 使用防抖的 ResizeObserver，避免频繁触发高度更新
                    let resizeTimeout = null;
                    const heightObserver = new ResizeObserver(() => {{
                        // 动画期间跳过高度报告
                        if (toolSectionTransitionActive || foldFrames.size) return;
                        if (_groupHeightSync || ((window._toolCompactMode || window._dfxSparse) && window._streamingActive)) {{
                            // RO 在布局后投递；真实换行已发生，不再等 50ms 静默窗和下一帧。
                            if (resizeTimeout) {{ clearTimeout(resizeTimeout); resizeTimeout = null; }}
                            reportHeight();
                            return;
                        }}
                        if (resizeTimeout) clearTimeout(resizeTimeout);
                        resizeTimeout = setTimeout(() => requestAnimationFrame(reportHeight), 50);
                    }});
                    heightObserver.observe(document.body);
                    heightObserver.observe(document.getElementById('content-placeholder'));
                    heightObserver.observe(dockSection);
                    window._dfxSizeObserver = true;

                    // 简洁模式：工具区不再设动态 max-height，
                    // 内容完全展开，由父级卡片统一处理滚动。
                }});
                window.addEventListener('load', () => {{
                    reportHeight();
                }});
                window.addEventListener('webglcontextlost', (e) => {{
                    e.preventDefault();
                    console.log('pywebview_action:context_lost');
                }}, false);
                window.addEventListener('webglcontextrestored', () => {{
                    console.log('pywebview_ready');
                    reportHeight();
                }}, false);
                window.pywebview = {{ reportHeight: reportHeight }};

                // ===== 图表工具栏：echarts / mermaid 放大查看 + 3x PNG 导出 =====
                // 图表主题三件套（明暗判定 / 导出底色 / 图标目录）。
                // 原先是骨架构建期常量：refresh_theme 只注入 CSS 变量、不重 setHtml，
                // 导致切主题后已存在卡片的 echarts 明暗、PNG 导出底色、工具栏图标
                // 永久停留在建卡时的值。改为挂 window 的运行时可变量，
                // refresh_theme 调 window._applyChartTheme() 同步。
                window._applyChartTheme = function (isDark) {{
                    window._CHART_IS_DARK = !!isDark;
                    window._CHART_BG = isDark ? '#1B1E24' : '#FFFFFF';
                    // 沙箱 widget 拿不到宿主 CSS 变量，主题切换后必须重推一次
                    if (typeof window._refreshWidgetVars === 'function') window._refreshWidgetVars();
                    // icon 目录与按钮底色同源（_CHART_IS_DARK），避免主题切换时
                    // prefix 缓存滞后致白底白 icon
                    document.documentElement.classList.toggle('chart-dark', !!isDark);
                    document.querySelectorAll('.svg-widget-host > svg, svg[data-label-request]').forEach(_resolveWidgetSvg);
                }};
                window._applyChartTheme({str(not _is_light).lower()});
                function _b64EncodeUtf8(str) {{
                    return btoa(unescape(encodeURIComponent(str)));
                }}
                function _b64DecodeUtf8(b64) {{
                    return decodeURIComponent(escape(atob(b64)));
                }}
                function _emitChartPng(dataUrl) {{
                    var b64 = (dataUrl || '').split(',', 2)[1] || '';
                    if (!b64 || b64.length > 8 * 1024 * 1024) {{ console.error('[chart] png too large or empty'); return; }}
                    console.log('pywebview_action:save_chart_png:' + _b64EncodeUtf8('chart') + ':' + b64);
                }}
                {svg_motion_script(svg_motion_enabled)}
                {CHART_SVG_SCRIPT}
                window._showWidgetOutline = function(token, data) {{
                    const svg = document.querySelector('svg[data-label-request="' + token + '"]');
                    if (svg) _applyLabelOutlines(svg, data);
                }};
                function _svgIntrinsicSize(svg) {{
                    // mermaid 输出 svg 带 width="100%"：parseFloat 会得 100 导致导出窄条，必须排除百分比、viewBox 优先
                    var vb = svg.viewBox && svg.viewBox.baseVal;
                    var num = function (v) {{ var n = parseFloat(v); return (n && String(v).indexOf('%') === -1) ? n : 0; }};
                    var w = (vb && vb.width) || num(svg.getAttribute('width')) || 800;
                    var h = (vb && vb.height) || num(svg.getAttribute('height')) || 600;
                    return [w, h];
                }}
                function _exportMermaidSvgPng(svg) {{
                    if (svg) console.log('pywebview_action:export_mermaid:' + _b64EncodeUtf8(new XMLSerializer().serializeToString(svg)));
                }}
                window._attachChartToolbar = function (el, type) {{
                    if (!el || el._toolbarAttached) return;
                    el._toolbarAttached = true;
                    // 防御兜底：absolute 定位基准必须是容器自身（历史 CSS 曾被字面 ''' 破坏）
                    if (getComputedStyle(el).position === 'static') el.style.position = 'relative';
                    var bar = document.createElement('div');
                    bar.className = 'chart-toolbar';
                    var btnExpand = document.createElement('button');
                    btnExpand.setAttribute('data-tooltip', '放大查看');
                    btnExpand.innerHTML = '<img src="{_code_icon_mask_uri("最大化.svg")}" />';
                    var btnExport = document.createElement('button');
                    btnExport.setAttribute('data-tooltip', (type === 'svg' || type === 'html') ? '保存源文件' : '导出 PNG（3x）');
                    btnExport.innerHTML = '<img src="{_code_icon_mask_uri("导入.svg")}" />';
                    bar.appendChild(btnExpand);
                    bar.appendChild(btnExport);
                    el.appendChild(bar);
                    btnExpand.addEventListener('click', function (ev) {{
                        ev.stopPropagation();
                        try {{
                            if (type === 'echarts' && el._chartInstance) {{
                                var opt = JSON.stringify(el._chartInstance.getOption());
                                console.log('pywebview_action:chart_expand:echarts:' + _b64EncodeUtf8(opt));
                            }} else if (type === 'mermaid') {{
                                var svg = el.querySelector('svg');
                                if (!svg) return;
                                console.log('pywebview_action:chart_expand:mermaid:' + _b64EncodeUtf8(new XMLSerializer().serializeToString(svg)));
                            }} else if (type === 'svg') {{
                                var node = (el.tagName === 'svg' || el.tagName === 'SVG') ? el : el.querySelector('svg');
                                if (!node) return;
                                console.log('pywebview_action:chart_expand:svg:' + _b64EncodeUtf8(_standaloneChartSvg(node)));
                            }} else if (type === 'html') {{
                                // html widget（```html fence 净化产物）：放大查看走
                                // chart_viewer_card 的独立渲染页。
                                // 取 innerHTML 前先摘除浮动工具栏：查看页无
                                // .chart-toolbar 尺寸约束，按钮 qrc svg 会被渲染成巨大图标
                                var _bar = el.querySelector(':scope > .chart-toolbar');
                                if (_bar) el.removeChild(_bar);
                                console.log('pywebview_action:chart_expand:html:' + _b64EncodeUtf8(el.innerHTML));
                                if (_bar) el.appendChild(_bar);
                            }}
                        }} catch (e) {{ console.error('[chart] expand failed:', e); }}
                    }});
                    btnExport.addEventListener('click', function (ev) {{
                        ev.stopPropagation();
                        try {{
                            if (type === 'echarts' && el._chartInstance) {{
                                el._chartInstance.resize();  // 防实例内部宽度过期导致导出畸形
                                _emitChartPng(el._chartInstance.getDataURL({{ type: 'png', pixelRatio: 3, backgroundColor: _CHART_BG }}));
                            }} else if (type === 'mermaid') {{
                                _exportMermaidSvgPng(el.querySelector('svg'), 3);
                            }} else if (type === 'svg') {{
                                var node = (el.tagName === 'svg' || el.tagName === 'SVG') ? el : el.querySelector('svg');
                                if (!node) return;
                                console.log('pywebview_action:save_widget_file:svg:' + _b64EncodeUtf8(node._chartSource || node.outerHTML));
                            }} else if (type === 'html') {{
                                // 导出源文件同样摘除工具栏，还原纯净净化产物
                                var _bar = el.querySelector(':scope > .chart-toolbar');
                                if (_bar) el.removeChild(_bar);
                                console.log('pywebview_action:save_widget_file:html:' + _b64EncodeUtf8(el.innerHTML));
                                if (_bar) el.appendChild(_bar);
                            }}
                        }} catch (e) {{ console.error('[chart] export failed:', e); }}
                    }});
                }};

                // ===== SVG widget 工具栏挂载 =====
                // 渲染后扫描正文的自由 svg（排除 mermaid/echarts 内部）包 wrapper 挂工具栏。
                // 目标形态三种：① 顶层裸 svg（```svg 围栏透传）；② svg-only 容器（内联 svg
                // 经 _protect_inline_svg_blocks 包 <div> / markdown 段落包 <p>）；③ v2
                // block 级通道的 <div data-block-wrapper> 包装层（内容再沉一层）。
                // 尺寸阈值滤掉装饰小图标（欢迎卡图标、行内 icon）。
                // svg._widgetToolbar 防重挂（innerHTML 全量重建后 DOM 全新，标记自然失效，重扫重挂）。
                window.renderWidgetToolbars = function(roots) {{
                    // [T28] 无参（全量路径）退化为 content-placeholder 顶层集合；
                    // 差量路径传入 roots（恰为新增顶层节点）只遍历新增段
                    if (!roots) {{
                        var _cp = document.getElementById('content-placeholder');
                        if (!_cp) return;
                        roots = _cp.children;
                    }}
                    // v2 block 级通道把每段内容包进 <div data-block-wrapper>，
                    // svg / .html-widget 沉到 wrapper 内层。差量路径 roots 恰为
                    // 这些 wrapper，只扫直接子节点会全部漏挂（右上角按钮消失）。
                    // 先展开包装层再按原语义遍历；tool-content 与正文同口径。
                    var children = [];
                    for (var r = 0; r < roots.length; r++) {{
                        var root = roots[r];
                        if (!root) continue;
                        if (root.hasAttribute && root.hasAttribute('data-block-wrapper')) {{
                            for (var c = 0; c < root.children.length; c++) children.push(root.children[c]);
                        }} else {{
                            children.push(root);
                        }}
                    }}
                    for (var i = 0; i < children.length; i++) {{
                        var el = children[i];
                        var svg = null;
                        if (el.tagName === 'svg' || el.tagName === 'SVG') {{
                            svg = el;
                        }} else if (el.tagName === 'DIV' || el.tagName === 'P') {{
                            // svg-only 容器：唯一子节点是 svg 且内部无图表/代码结构
                            if (!el.querySelector('.mermaid-block, .echarts-container, .katex-block, .code-container') && el.children.length === 1) {{
                                var only = el.children[0];
                                if (only.tagName === 'svg' || only.tagName === 'SVG') svg = only;
                            }}
                        }}
                        if (!svg) {{
                            // HTML widget（```html fence 净化产物）：与自由 svg 同等待遇，
                            // 挂同一套工具栏（放大查看 + 保存源文件）。
                            // 尺寸阈值滤掉小装饰块，_widgetToolbar 防重挂。
                            if (el.classList && el.classList.contains('html-widget') && !el._widgetToolbar) {{
                                if (el.clientWidth < 200 || el.clientHeight < 100) continue;
                                el._widgetToolbar = true;
                                el.classList.add('widget-toolbar-host');
                                window._attachChartToolbar(el, 'html');
                            }}
                            continue;
                        }}
                        if (svg.closest('.mermaid-block') || svg.closest('.echarts-container')) continue;
                        if (svg._widgetToolbar) continue;
                        const animated = svg.querySelector('animate, animateTransform, animateColor') ||
                            Array.from(svg.querySelectorAll('style')).some(node => /@keyframes/i.test(node.textContent));
                        const diagram = animated || svg.getAttribute('role') === 'img' || svg.querySelector('text');
                        if (!diagram && (svg.clientWidth < 200 || svg.clientHeight < 100)) continue;
                        svg._widgetToolbar = true;
                        var wrap = document.createElement('div');
                        wrap.className = 'svg-widget-host widget-toolbar-host';
                        wrap.style.cssText = 'position:relative;margin:12px 0;';
                        el.parentNode.replaceChild(wrap, el);  // svg-only 容器整个替换，避免 div>wrap 双层嵌套
                        wrap.appendChild(svg);
                        _resolveWidgetSvg(svg);
                        window._attachChartToolbar(wrap, 'svg');
                    }}
                }};

                // ===== 插件 fence：assets 按需注入 + 权限桥 =====
                window.__fenceLoaded = {{}};
                function _scanFenceLangs(roots) {{
                    // [T28] roots 为 null/undefined 时退化全文档（全量路径兼容）
                    var out = [], nodes = window._scopeQuery(roots, '[data-fence-renderer]');
                    for (var i = 0; i < nodes.length; i++) {{
                        var l = nodes[i].getAttribute('data-fence-renderer');
                        if (l && out.indexOf(l) < 0) out.push(l);
                    }}
                    return out;
                }}
                function _ensureFenceAssets(langs, cb) {{
                    var list = [], i;
                    for (i = 0; i < langs.length; i++) {{
                        var spec = window.__fenceAssets[langs[i]];
                        if (spec && !window.__fenceLoaded[langs[i]]) list.push([langs[i], spec]);
                    }}
                    if (!list.length) {{ cb(); return; }}
                    var pending = 0, fired = false;
                    function _tick() {{
                        pending--;
                        if (pending <= 0 && !fired) {{ fired = true; cb(); }}
                    }}
                    for (i = 0; i < list.length; i++) {{
                        (function (lang, spec) {{
                            window.__fenceLoaded[lang] = true;
                            if (spec.css) {{
                                var link = document.createElement('link');
                                link.rel = 'stylesheet';
                                link.href = spec.css;
                                document.head.appendChild(link);
                            }}
                            if (spec.js) {{
                                pending++;
                                var s = document.createElement('script');
                                s.src = spec.js;
                                s.onload = _tick;
                                s.onerror = function () {{
                                    console.error('[fence] load failed: ' + spec.js);
                                    _tick();
                                }};
                                document.head.appendChild(s);
                            }}
                        }})(list[i][0], list[i][1]);
                    }}
                    if (pending === 0) cb();
                }}
                // 桥：权限声明制，未声明的方法恒为 undefined。插件 JS 只存活于本
                // 卡片的 QWebEngineView，跨卡 / 跨窗 / 进主进程均不可达。
                window.__drifoxBridge = {{}};
                window._syncFenceBridge = function () {{
                    var langs = _scanFenceLangs(), granted = {{}}, i, j;
                    for (i = 0; i < langs.length; i++) {{
                        var ps = window.__fenceBridgePerms[langs[i]] || [];
                        for (j = 0; j < ps.length; j++) granted[ps[j]] = true;
                    }}
                    var B = window.__drifoxBridge;
                    B.getTheme = granted.theme ? function () {{
                        return {{
                            isDark: !!window._CHART_IS_DARK,
                            chartBg: window._CHART_BG,
                            textColor: getComputedStyle(document.body).color
                        }};
                    }} : undefined;
                    B.sendPrompt = granted.sendPrompt ? function (text) {{
                        console.log('pywebview_action:fence_prompt:' + _b64EncodeUtf8(String(text)));
                    }} : undefined;
                    B.storage = granted.storage ? {{
                        get: function (k) {{
                            try {{
                                return JSON.parse(sessionStorage.getItem('__fence_' + k) || 'null');
                            }} catch (e) {{ return null; }}
                        }},
                        set: function (k, v) {{
                            try {{
                                sessionStorage.setItem('__fence_' + k, JSON.stringify(v));
                            }} catch (e) {{}}
                        }}
                    }} : undefined;
                }};
                function _syncFenceBridgeSafe() {{
                    try {{ window._syncFenceBridge(); }} catch (e) {{
                        console.error('[fence] bridge sync:', e);
                    }}
                }}
                window._runFenceAssets = function (roots) {{
                    // [T28] 首扫收窄到 roots；assets 回调内二次装配保持全文档不动
                    var _flangs = _scanFenceLangs(roots);
                    // 桥必须先于 assets 装配：插件脚本末尾常有"首帧兜底"的主动初始化
                    // （一执行就跑），那时若桥还是空的，插件会把"未授权"状态写死在
                    // 节点上，之后再装配也救不回来（幂等标记已打）。
                    _syncFenceBridgeSafe();
                    _ensureFenceAssets(_flangs, function () {{
                        // 加载完成后再装配一次，覆盖注入期间新增的 fence lang
                        _syncFenceBridgeSafe();
                        // 插件初始化入口约定：插件脚本挂 window.__drifoxFenceInit[lang]，
                        // 宿主在 assets 就绪后调用。会被反复调用（每次渲染），
                        // 插件必须保证幂等 —— 通常用 data-* 标记已处理的节点。
                        try {{
                            var _inits = window.__drifoxFenceInit;
                            if (_inits) {{
                                for (var _fi = 0; _fi < _flangs.length; _fi++) {{
                                    var _fn = _inits[_flangs[_fi]];
                                    if (typeof _fn === 'function') _fn();
                                }}
                            }}
                        }} catch (e) {{ console.error('[fence] init:', e); }}
                        if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                    }});
                }};

                // ===== 内置可交互 widget 围栏（```widget）=====
                // 内容不内联进主文档，而是装进 sandbox="allow-scripts" 的 iframe
                // （不授予 allow-same-origin → 源为 opaque），内部再叠 CSP。
                // 宿主开了 file:// 互访 + 远程访问，脚本内联即任意本地文件读取 +
                // 外传；沙箱把这条链切断。宿主能力经 postMessage 白名单暴露。
                var _WIDGET_HOST_VARS = ['--bg', '--panel', '--panel-elevated', '--panel-soft', '--border', '--border-strong', '--text', '--text-secondary', '--text-muted', '--accent', '--accent-warm', '--code-bg', '--code-toolbar', '--code-border', '--success', '--danger', '--accent-text', '--accent-soft', '--accent-soft-strong', '--accent-border-weak', '--accent-glow', '--row-alt', '--row-hover', '--row-header', '--r-xs', '--r-sm', '--r-md', '--r-lg', '--r-xl', '--r-pill'];
                window.__WIDGET_GRANTS = {_widget_grants_js};
                function _widgetHostVars() {{
                    var cs = getComputedStyle(document.documentElement), out = {{}}, i;
                    for (i = 0; i < _WIDGET_HOST_VARS.length; i++) {{
                        var v = cs.getPropertyValue(_WIDGET_HOST_VARS[i]);
                        if (v) out[_WIDGET_HOST_VARS[i]] = String(v).trim();
                    }}
                    out['--font-family'] = getComputedStyle(document.body).fontFamily;
                    return out;
                }}
                function _widgetPushVars(win) {{
                    if (!win) return;
                    try {{ win.postMessage({{ __drifoxWidgetHost: 1, t: 'vars', v: _widgetHostVars() }}, '*'); }} catch (e) {{}}
                }}
                // 主题切换时重推变量：沙箱拿不到宿主 CSS 变量，只能靠这里同步
                window._refreshWidgetVars = function () {{
                    var fs = document.querySelectorAll('.drifox-widget iframe');
                    for (var i = 0; i < fs.length; i++) _widgetPushVars(fs[i].contentWindow);
                }};
                function _widgetStripShell(h) {{
                    return String(h)
                        .replace(/<!doctype[^>]*>/gi, '')
                        .replace(/<[/]?html[^>]*>/gi, '')
                        .replace(/<[/]?head[^>]*>/gi, '')
                        .replace(/<[/]?body[^>]*>/gi, '');
                }}
                function _widgetBuildDoc(srcHtml) {{
                    return '<!DOCTYPE html><html><head><meta charset="utf-8">'
                        + '<meta http-equiv="Content-Security-Policy" content="' + {_WIDGET_CSP_JS} + '">'
                        + '<style>' + {_WIDGET_BASE_CSS_JS} + '</style></head><body>'
                        + '<script>' + {_WIDGET_PRELUDE_JS} + '</scr' + 'ipt>'
                        + _widgetStripShell(srcHtml)
                        + '</body></html>';
                }}
                function _initOneWidget(node) {{
                    if (!node || node.getAttribute('data-widget-ready') === '1') return;
                    var b64 = node.getAttribute('data-widget-src');
                    if (!b64) return;
                    var src;
                    try {{ src = _b64DecodeUtf8(b64); }} catch (e) {{ return; }}
                    if (!src) return;
                    node.setAttribute('data-widget-ready', '1');
                    node.innerHTML = '';
                    var f = document.createElement('iframe');
                    f.setAttribute('sandbox', 'allow-scripts');
                    f.setAttribute('scrolling', 'no');
                    f.setAttribute('frameborder', '0');
                    f.style.cssText = 'width:100%;height:120px;border:0;display:block;overflow:hidden;background:transparent;user-select:none;-webkit-user-select:none;';
                    f.onload = function () {{ _widgetPushVars(f.contentWindow); }};
                    f.srcdoc = _widgetBuildDoc(src);
                    node.appendChild(f);
                }}
                window._initWidgets = function (roots) {{
                    // [T28] roots 为 null/undefined 时退化全文档（全量路径兼容）
                    var nodes = window._scopeQuery(roots, '.drifox-widget[data-widget-src]');
                    for (var i = 0; i < nodes.length; i++) _initOneWidget(nodes[i]);
                }};
                window.addEventListener('message', function (e) {{
                    var d = e && e.data;
                    if (!d || !d.__drifoxWidget) return;
                    var msg = d.p || {{}};
                    var fs = document.querySelectorAll('.drifox-widget iframe'), i, f = null;
                    for (i = 0; i < fs.length; i++) {{
                        if (fs[i].contentWindow === e.source) {{ f = fs[i]; break; }}
                    }}
                    if (!f) return;
                    if (msg.t === 'h') {{
                        var h = parseInt(msg.v, 10) || 0;
                        if (h > 0) {{
                            f._dfxPendingH = Math.max(48, Math.min(1600, h));
                            if (window._dfxResizing) {{
                                // resize 期只记最新值：逐帧改高度会让整卡跟着抽动。
                                // 静默 120ms 或 _dfxSetResizing(false) 时一次性应用。
                                if (!f._dfxHFlushTimer) {{
                                    f._dfxHFlushTimer = setTimeout(function () {{
                                        f._dfxHFlushTimer = 0;
                                        window._dfxApplyWidgetH(f);
                                    }}, 120);
                                }}
                            }} else {{
                                window._dfxApplyWidgetH(f);
                            }}
                        }}
                        if (typeof _autoScrollAfterAsyncRender === 'function') _autoScrollAfterAsyncRender();
                        if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                        return;
                    }}
                    if (msg.t !== 'call') return;
                    var G = window.__WIDGET_GRANTS || {{}};
                    function _reply(v) {{
                        try {{ f.contentWindow.postMessage({{ __drifoxWidgetHost: 1, t: 'reply', id: msg.id, v: v }}, '*'); }} catch (err) {{}}
                    }}
                    if (msg.m === 'sendPrompt' && G.sendPrompt) {{
                        console.log('pywebview_action:fence_prompt:' + _b64EncodeUtf8(String(msg.a || '')));
                        _reply(true);
                        return;
                    }}
                    if (msg.m === 'getTheme' && G.theme) {{
                        _reply({{ isDark: !!window._CHART_IS_DARK, chartBg: window._CHART_BG, textColor: getComputedStyle(document.body).color, vars: _widgetHostVars() }});
                        return;
                    }}
                    if (msg.m === 'storage.get' && G.storage) {{
                        try {{ _reply(JSON.parse(sessionStorage.getItem('__fence_' + msg.a) || 'null')); }} catch (err) {{ _reply(null); }}
                        return;
                    }}
                    if (msg.m === 'storage.set' && G.storage) {{
                        try {{ sessionStorage.setItem('__fence_' + msg.a[0], JSON.stringify(msg.a[1])); }} catch (err) {{}}
                        _reply(true);
                        return;
                    }}
                    _reply(null);
                }});

                // ===== 用户滚动跟踪：判断用户是否主动滚动卡片内部内容 =====
                // 🐛 修复：当卡片内容超出 MAX_HEIGHT 时，body 出现内部滚动条。
                // 初始状态 scrollTop=0 导致 wasAtBottom 判断失败，auto-scroll 不触发。
                // 跟踪用户主动滚动行为，未滚动时强制 auto-scroll 到底部。
                // 初始即「跟随底部」：未滚动时自动滚底；一旦用户上滚离开，
                // 由下方 scroll 监听按位置判定改为停止跟随，滚回底部附近自动恢复。
                window._userScrolledWithin = false;
                window._suppressScrollEvent = false;
                window._prevScrollTop = 0;  // 历史基线，已不再用于判定
                // body 真实滚动输入时间戳：下方 scroll 监听的置位许可。
                // Chromium 在几何变化（隐藏页切回、body 高度上限变化、innerHTML
                // 重建后的钳制）时也会改 scrollTop 并派发 scroll——那不是用户意图，
                // 据此置位会让卡内自动滚底永久失效（切回后停在旧位置的根因）。
                (function () {{
                    var _b = document.body;
                    var _stamp = function () {{ _b._lastInputAt = performance.now(); }};
                    // 方向语义同 _bindUserScrollIntent：-1 上滚 / 1 下滚。
                    // body 的 scroll 监听只允许上滚置位——下滚途中内容增长被
                    // 记成「上滚阅读」的话，跟随会永久停摆。
                    _b.addEventListener('wheel', function (e) {{
                        _b._lastInputDir = e.deltaY < 0 ? -1 : 1;
                        _stamp();
                        if (e.deltaY > 0) {{
                            // 解封基准：本次下滚时的可滚量（之后内容增长不算离底）
                            _b._downScrollBaseMax = Math.max(0, _b.scrollHeight - _b.clientHeight);
                            if (typeof _dfxReleaseBodyFollowOnDown === 'function') {{
                                _dfxReleaseBodyFollowOnDown({AUTO_SCROLL_THRESHOLD});
                            }}
                            if (typeof _dfxSettleBodyDownScroll === 'function') {{
                                _dfxSettleBodyDownScroll({AUTO_SCROLL_THRESHOLD});
                            }}
                        }}
                    }}, {{passive: true}});
                    _b.addEventListener('touchstart', function () {{
                        _b._lastInputDir = -1;  // 触屏方向未知，按上滚保守处理
                        _stamp();
                    }}, {{passive: true}});
                    _b.addEventListener('keydown', function (e) {{
                        if (e.key === 'ArrowUp' || e.key === 'PageUp' || e.key === 'Home') {{
                            _b._lastInputDir = -1;
                        }} else if (e.key === 'ArrowDown' || e.key === 'PageDown' || e.key === 'End') {{
                            _b._lastInputDir = 1;
                        }}
                        _stamp();
                    }});
                }})();
                document.body.addEventListener('scroll', function() {{
                    var _st = document.body.scrollTop;
                    // 即使被抑制也保持 _prevScrollTop 同步，避免后续用户滚动时
                    // _prevScrollTop 陈旧（该字段仅作历史基线，不再用于任何判定）。
                    if (window._suppressScrollEvent) {{
                        window._prevScrollTop = _st;
                        return;
                    }}
                    window._prevScrollTop = _st;
                    // 🔧 核心修复：用「位置判定」取代脆弱的 delta 阈值。
                    // 靠近底部(_scrollThreshold 内) = 跟随态(_userScrolledWithin=false)，
                    // 离开底部 = 用户主动上滚(_userScrolledWithin=true)。
                    // 程序性滚底同样落在底部 → 自动恢复跟随；用户滚轮上滚 → 立即停止
                    // 跟随；滚回底部附近 → 恢复跟随。彻底消除 delta 竞态导致的
                    // “输出跳到莫名其妙位置 / 滚轮被永久锁死”问题。
                    var _nearBottom = Math.abs(document.body.scrollHeight - _st - document.body.clientHeight) < {
            AUTO_SCROLL_THRESHOLD
        };
                    // 只允许「贴底 → 复位」；置位需近期**上滚**输入证据（见上方方向
                    // 记录）。否则切回标签页 / 高度上限变化引起的 scroll 会把跟随
                    // 永久锁死；下滚输入同样不能置位（朝最新内容滚，不该判成阅读态）。
                    if (_nearBottom) window._userScrolledWithin = false;
                    else if (document.body._lastInputDir === -1 &&
                             document.body._lastInputAt &&
                             (performance.now() - document.body._lastInputAt) < 900) {{
                        window._userScrolledWithin = true;
                    }}
                    // [MEM-2] 卡内滚动改变的是 body 的滚动几何（scrollTop）与「用户正在
                    // 卡内阅读」标志——两者都只随 reportHeight 回传。补一次上报，否则
                    // 用户上滚阅读期间 Python 侧判据与阅读态要等到下一轮内容更新才刷新。
                    // reportHeightDebounced 自带 rAF 合并 + 折叠过渡抑制，代价与流式
                    // 常规上报同量级。
                    if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                }});
                // ======================================================

                // ===== 工具区（#tool-content）自动滚底 =====
                // 当工具/思考区有新内容时，自动滚动到底部，让用户始终看到最新状态。
                // 用户主动上滚后不再打扰（_userScrolledUp），滚回底部附近自动恢复跟随。
                // [#12 R2] v37(45463d9b) 误删工具区滚动保护链，从 77882330 基线恢复；
                // :4142/:4400/:6376 三处残留调用由此复活。todo-content 同款监听不恢复
                // （v37 todo 已迁移内嵌，不回摆）。
                function _scrollToolContentToBottom() {{
                    var tc = document.getElementById('tool-content');
                    if (!tc) return;
                    // 用户主动向上滚动了工具区则不自动滚底。
                    // 自愈：标志与几何矛盾（已贴底）时以几何为准，否则一次误置
                    // 就再没有自动复位的机会（流式内容在 scroll 事件派发前增长
                    // 会让 atBottom 判定失真）。
                    if (tc._userScrolledUp && _dfxNearBottom(tc)) {{
                        tc._userScrolledUp = false;
                        if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                    }}
                    if (tc._userScrolledUp) return;
                    // 抑制本次程序滚底触发的 scroll 事件：异步 scroll 到达时
                    // scrollHeight 可能已增长（流式新块加入），atBottom 误判 false
                    // 会错误置位 _userScrolledUp 导致跟随中断。
                    _progScroll(tc, tc.scrollHeight);
                }}
                // 工具区滚动跟踪：用户主动向上滚动时标记，滚到底部时取消标记
                document.getElementById('tool-content')?.addEventListener('scroll', function() {{
                    var tc = this;
                    // 🐛 修复（流式滚动位置重置）：updateContent / save-restore 的 DOM
                    // 操作窗口内 scrollTop 被钳制产生的程序性 scroll 事件（异步派发
                    // 到达时 _suppressScrollEvent 已复位）不得误判为用户滚动——否则
                    // 钳制位置恰在底部附近时 _userScrolledUp 被误复位 → 跟随重新激活
                    // → 后续每次流式更新强制拉底，用户阅读位置反复丢失。与
                    // #content-placeholder 监听的 _suppressScrollEvent 抑制对称。
                    if (window._suppressScrollEvent) return;
                    // 程序性滚底（_scrollToolContentToBottom / innerHTML 重建）不视为用户行为
                    if (tc._progDepth > 0) {{ tc._progDepth--; return; }}
                    var atBottom = Math.abs(tc.scrollHeight - tc.scrollTop - tc.clientHeight) < 30;
                    // 贴底任何时候都恢复跟随；置位「用户上滚」需近期**上滚**输入证据
                    // （tc 已绑 _bindUserScrollIntent，会记录 _lastInputAt/_lastInputDir）。
                    // 下滚不置位：否则滚向最新内容途中被内容增长卡成阅读态。
                    if (atBottom) {{
                        if (tc._userScrolledUp) {{
                            tc._userScrolledUp = false;
                            if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                        }}
                    }} else if (tc._lastInputDir === -1 && _recentUserScrollInput(tc)) {{
                        tc._userScrolledUp = true;
                    }}
                }});
                // 🐛 修复（流式滚动位置重置）：wheel 事件同步标记上滚意图——scroll
                // 事件异步派发，与流式 JS（_scrollToolContentToBottom）存在竞争窗口：
                // 用户滚轮后 scroll 未派发，流式 JS 判 _userScrolledUp=false 抢先拉底
                // 覆盖阅读位置。对齐 #content-placeholder 的 wheel 修复模式。
                // 用户滚动意图绑定（wheel / 触摸 / 键盘），语义见 _bindUserScrollIntent
                // （定义在 card_render_core 骨架，v37 未删，仅调用侧被误删）。
                _bindUserScrollIntent(document.getElementById('tool-content'));

                {_STREAMING_DOCK_JS}
                {_BODY_HEIGHT_CAP_JS}
                {_TYPEWRITER_JS}
                {_STREAM_APPEND_HELPERS_JS}
                {_FLIP_JS}

                // ===== 流式工具块：移除超时自动标记 ====
                // 原 _cleanupStuckTools 会在 30 秒后标记工具为"超时未返回结果"，
                // 但工具可能仍在执行中，不应急于标记失败。硬等即可。

            </script>
        </body>
        </html>
        """
        # 存入全局骨架缓存，避免后续卡片重复构造同一 HTML 模板
        document = WebSkeleton(html)
        cache_skeleton(_skeleton_cache, cache_key, document, _SKELETON_CACHE_MAX)
        # 以项目根目录为基础 URL，使相对路径图片（如 images/xxx.png）可正确解析
        # [MEM] 离屏冻结过的页先恢复 Active，否则导航会被挂起
        self._thaw_page_if_frozen()
        self._show_skeleton(document)
