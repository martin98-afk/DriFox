# -*- coding: utf-8 -*-
"""WebUI 资源包：把设计令牌、组件库、桥接、页面基类一次供给插件。

用法（复制到 `plugins/<你的插件>/ui/webui/` 后）：

    from .webui import WebUIPage

    class MyPage(WebUIPage):
        def rpc_list(self, keyword: str = "") -> dict:
            return {"items": self._query(keyword)}

        def build(self):
            self.emit("data", self.rpc_list(""))

前端写 `ui/view.js` + `ui/view.css`，拿 `shell.mount()` 与 `kit.*`：

    const app = shell.mount({title: '我的插件', search: {onInput: load}});
    drifox.on('data', (payload) => list.update(payload.items));
    function load(keyword) { drifox.rpc('list', {keyword}).then(...); }

**这份代码属于你的插件**，可以任意修改：颜色、间距、组件、交互全在你手里。
它不 import 主程序内部模块，通过 `app.plugins.sdk` 访问控件和令牌。WebView 属临时接口，发布前需在目标版本验证。
"""

from . import kit_css as kit_css
from . import kit_js as kit_js
from . import tokens as tokens
from .page import WebUIPage

__all__ = ["WebUIPage"]
