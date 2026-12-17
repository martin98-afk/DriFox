"""通过宿主 LocalMcpGateway 操作普通浏览器窗口。"""

import json
from typing import Any, Dict, List

from .control_server import perform


def _schema(props: Dict[str, Dict[str, Any]], required: List[str] | None = None) -> dict:
    schema = {"type": "object", "properties": props}
    if required:
        schema["required"] = required
    return schema


MCP_TOOLS: List[dict] = [
    {
        "name": "browser_status",
        "description": "查询浏览器控制服务器状态（是否可用、浏览器是否已打开）",
        "inputSchema": _schema({}),
    },
    {
        "name": "browser_navigate",
        "description": "在插件浏览器中打开/导航到指定 URL（浏览器未开时自动打开）",
        "inputSchema": _schema(
            {
                "url": {"type": "string", "description": "完整 URL"},
                "wait": {"type": "boolean", "description": "等待页面加载完成，默认 True"},
            },
            ["url"],
        ),
    },
    {
        "name": "browser_read",
        "description": "读取插件浏览器当前页面的内容（正文或完整 HTML）",
        "inputSchema": _schema({"mode": {"type": "string", "description": "text 或 html，默认 text"}}),
    },
    {
        "name": "browser_execute_js",
        "description": "在当前页面执行任意 JavaScript（点击/输入/滚动/查询状态）",
        "inputSchema": _schema({"js": {"type": "string", "description": "要执行的 JS 代码"}}, ["js"]),
    },
    {
        "name": "browser_click",
        "description": "点击页面中匹配 CSS 选择器的元素",
        "inputSchema": _schema(
            {
                "selector": {"type": "string", "description": "CSS 选择器"},
                "index": {"type": "integer", "description": "匹配元素序号，默认 0"},
            },
            ["selector"],
        ),
    },
    {
        "name": "browser_type",
        "description": "在匹配 CSS 选择器的输入框中输入文本（模拟原生 input 事件）",
        "inputSchema": _schema(
            {
                "selector": {"type": "string", "description": "CSS 选择器"},
                "text": {"type": "string", "description": "要输入的文本"},
                "index": {"type": "integer", "description": "匹配元素序号，默认 0"},
            },
            ["selector", "text"],
        ),
    },
    {
        "name": "browser_scroll",
        "description": "滚动当前页面",
        "inputSchema": _schema(
            {
                "direction": {"type": "string", "description": "down/up/top/bottom"},
                "amount": {"type": "integer", "description": "像素数，down/up 时有效"},
            }
        ),
    },
    {
        "name": "browser_screenshot",
        "description": "截取插件浏览器当前页面截图（返回本地 PNG 路径）",
        "inputSchema": _schema({}),
    },
    {"name": "browser_back", "description": "浏览器后退到上一页", "inputSchema": _schema({})},
    {"name": "browser_forward", "description": "浏览器前进到下一页", "inputSchema": _schema({})},
    {"name": "browser_reload", "description": "刷新当前页面", "inputSchema": _schema({})},
    {"name": "browser_tabs", "description": "列出插件浏览器的全部标签页", "inputSchema": _schema({})},
    {
        "name": "browser_switch_tab",
        "description": "切换到指定索引的标签页",
        "inputSchema": _schema({"index": {"type": "integer", "description": "标签索引（从 0 开始）"}}, ["index"]),
    },
    {
        "name": "browser_new_tab",
        "description": "新建标签页（可带 URL）",
        "inputSchema": _schema({"url": {"type": "string", "description": "可选，新标签要打开的 URL"}}),
    },
    {
        "name": "browser_close_tab",
        "description": "关闭指定索引的标签页",
        "inputSchema": _schema({"index": {"type": "integer", "description": "标签索引（从 0 开始）"}}, ["index"]),
    },
]


_TARGET = {"selector": {"type": "string"}, "index": {"type": "integer", "minimum": 0}}
_COORD = {"type": "number", "description": "视口 CSS 像素"}
MCP_TOOLS.extend(
    [
        {
            "name": "browser_snapshot",
            "description": "读取网页正文、视口和交互元素的名称、CSS 选择器及中心点",
            "inputSchema": _schema({}),
        },
        {
            "name": "browser_wait",
            "description": "等待指定元素可见，默认 5 秒，最多 10 秒",
            "inputSchema": _schema(
                {**_TARGET, "timeout": {"type": "number", "minimum": 0, "maximum": 10}}, ["selector"]
            ),
        },
        {
            "name": "browser_hover",
            "description": "将网页内指针移到指定元素",
            "inputSchema": _schema(_TARGET, ["selector"]),
        },
        {
            "name": "browser_select",
            "description": "按 value 选择下拉框选项",
            "inputSchema": _schema({**_TARGET, "value": {"type": "string"}}, ["selector", "value"]),
        },
        {
            "name": "browser_press",
            "description": "向网页当前焦点发送按键",
            "inputSchema": _schema(
                {
                    "key": {
                        "type": "string",
                        "enum": [
                            "Enter",
                            "Tab",
                            "Escape",
                            "Backspace",
                            "Delete",
                            "ArrowUp",
                            "ArrowDown",
                            "ArrowLeft",
                            "ArrowRight",
                            "Space",
                        ],
                    },
                    "shift": {"type": "boolean"},
                },
                ["key"],
            ),
        },
        {
            "name": "browser_pointer",
            "description": "在网页视口内悬停、点击、双击或拖动，拖动需提供 end_x、end_y",
            "inputSchema": _schema(
                {
                    "action": {"type": "string", "enum": ["hover", "click", "double_click", "drag"]},
                    "x": _COORD,
                    "y": _COORD,
                    "end_x": _COORD,
                    "end_y": _COORD,
                },
                ["action", "x", "y"],
            ),
        },
        {
            "name": "browser_takeover",
            "description": "请求用户手动接管，例如登录。接管期间仅可查状态，只有用户能恢复访问",
            "inputSchema": _schema({"reason": {"type": "string", "description": "请用户完成的操作"}}, ["reason"]),
        },
    ]
)


def mcp_handle(params: dict) -> dict:
    """网关回调只返回文本，错误显式标记，接管期间不返回任何网页数据。"""
    name = params.get("name", "")
    if not any(tool["name"] == name for tool in MCP_TOOLS):
        return {"text": f"未知工具 {name}", "isError": True}
    op = name.removeprefix("browser_")
    try:
        data = perform(op, params.get("arguments") or {})
        if not data.get("ok"):
            return {"text": data.get("error", "操作失败"), "isError": True}
        if op == "status":
            if data["manual"]:
                return {"text": "用户已手动接管，请等待用户恢复 AI 访问"}
            return {"text": "浏览器已打开" if data["opened"] else "浏览器未打开，可用 browser_navigate 打开"}
        if op == "takeover":
            return {"text": "已请求用户手动接管，请等待用户恢复 AI 访问"}
        if op == "read":
            return {"text": f"URL: {data['url']}\n标题: {data['title']}\n\n{data['content'][:200000]}"}
        if op == "screenshot":
            return {"text": data["path"]}
        result = data.get("result", data)
        return {"text": result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)}
    except Exception as exc:
        return {"text": f"调用失败 {exc}", "isError": True}
