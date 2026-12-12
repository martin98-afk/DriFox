# -*- coding: utf-8 -*-
"""欢迎页 tab 渲染函数 — ui/_render.py

参照自系统插件 welcome_changelog 的 _render.py。

render_func 契约：
- 签名 (ctx: dict) -> str，返回完整 HTML 片段
- ctx 由主程序注入（主题色 colors 等，具体键见 ui-plugin-creator references/）
- 可含 <style> / <script>；主程序拼接后渲染，不会二次转义

数据获取惯例（welcome_changelog 分层）：
- 纯静态/本地数据：直接在本文件拼 HTML
- 需要网络/耗时数据：放 _fetcher.py 后台拉取 + 进程内缓存，
  **render_func 只读缓存**；未命中时返回「加载中」占位并触发 start_fetch，
  采集完成后由 _fetcher.py 的 GUI 线程桥接器通知刷新
  （线程模型与单次通知见 templates-welcome-tab.md §8.6）
"""
from html import escape

from ._fetcher import get_cached_state, start_fetch


def render_example(ctx: dict) -> str:
    colors = (ctx or {}).get("colors", {})
    text = colors.get("text_primary", "#888")

    state = get_cached_state()
    data = state.get("data")
    if isinstance(data, dict):
        body = (
            "<ul>"
            f"<li>采集时间：{escape(str(data.get('generated_at', '')))}</li>"
            f"<li>Python：{escape(str(data.get('python', '')))}</li>"
            f"<li>进程运行：{escape(str(data.get('uptime_s', '')))} 秒</li>"
            "</ul>"
        )
    elif state.get("last_error"):
        body = f'<p class="wte-error">采集失败：{escape(str(state["last_error"]))}</p>'
    else:
        # 首次渲染：占位 + 触发后台采集（render_func 自身绝不阻塞）
        start_fetch(str((ctx or {}).get("window_id") or ""))
        body = '<p class="wte-loading">正在采集…（后台线程，不阻塞界面）</p>'

    return f"""
<style>
.wte-wrap {{ font-family: inherit; color: {text}; padding: 8px 4px; }}
.wte-wrap h3 {{ margin: 0 0 8px; }}
.wte-wrap li {{ margin: 4px 0; }}
.wte-loading {{ opacity: 0.7; }}
.wte-error {{ color: #e5484d; }}
</style>
<div class="wte-wrap">
  <h3>👋 欢迎页示例 tab</h3>
  {body}
</div>
"""
