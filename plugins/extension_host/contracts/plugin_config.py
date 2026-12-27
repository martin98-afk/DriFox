# -*- coding: utf-8 -*-
"""插件配置契约 — plugin.json 声明式配置 schema 的数据结构与解析。

设计（万物即插件 E1）：插件在 plugin.json 里声明 "config_schema"：
    "config_schema": {
        "title": "网页搜索 API Key",
        "fields": [
            {"key": "tavily_api_key", "label": "Tavily 搜索", "type": "password",
             "default": "<内置默认>", "env": "TAVILY_API_KEY", "placeholder": "TAVILY_API_KEY"}
        ]
    }
主程序据此自动提供：统一存储（PluginConfigStore）+ 设置面板渲染（PluginConfigCard）。
插件不再手写存储与 UI 样板（参照 websearch 迁移前 ~164 行手写代码 → 0 行）。

字段类型（渲染映射见 plugin_config_card.py）：
    text      单行输入
    password  密码输入（PasswordLineEdit）
    bool      开关（SwitchButton）
    select    下拉选择（ComboBox），必须声明 options
    number    整数输入（SpinBox），可选 min/max/step
    textarea  多行文本（TextEdit），可选 rows（显示行数）
    link      外链按钮（可点击超链接，必须声明 url；无存储值，纯展示）
    action    动作按钮（必须声明 action 对象；无存储值）。
              声明式工具编排：点击 → 调注册工具（args）→ image_data 弹窗展示 +
              content 作状态文案 → 可选 poll 声明按模板轮询至终止条件。通用机制，
              宿主不含任何平台/插件专属逻辑。
    model     模型选择（服务商下拉 + 模型下拉两级，首项「跟随当前会话模型」= 空值）。
              选项由宿主经 provider.list × model.enumerate 能力动态填充，
              存储值「display_name:模型名」（与 model.config_for 同语义）；
              插件需在 capabilities 声明这两个能力。

类型别名（向前兼容，社区插件可能误用：解析时归一化后再校验）：
    int / integer  →  number

action 对象结构（全部声明在插件 plugin.json，宿主零硬编码）：
    {"tool": "<注册工具名>",
     "args": {…工具参数…},
     "poll": {                          # 可选：不声明则单击单次调用
       "args": {…},                    # 轮询参数模板，支持 {data.<key>} 占位
                                        #   （取上一次结果 data 字段的值）
       "interval_ms": 3000,            # 轮询间隔（默认 3000）
       "max_rounds": 60,               # 最大轮次（默认 60）
       "stop_when": {"data.status": ["confirmed", "expired"]}
                                        # 终止条件：key 为结果寻址路径
                                        #   （data.<key> / error），值为命中集合
     }}

select 的 options 声明（value 为存储值，label 为显示名）：
    "options": {"a": "选项A", "b": "选项B"}            # dict: value → label
    "options": ["a", "b"]                              # list[str]: value=label
    "options": [{"value": "a", "label": "选项A"}, ...]  # list[dict]
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

# P1-2：config_schema 资源上限
_CONFIG_MAX_FIELDS = 50
_CONFIG_MAX_DESC = 2048  # 字段 description ≤ 2KB
_CONFIG_MAX_DEFAULT_BYTES = 8192  # 字段 default 序列化后 ≤ 8KB

# 支持的字段类型（渲染映射见 plugin_config_card.py）
FIELD_TYPES = ("text", "password", "bool", "select", "number", "textarea", "link", "action", "model")

# 类型别名：非标准写法 → 标准 type（解析时归一化，老插件不被打回整个 schema）
# 仅做容错；新插件仍应按 FIELD_TYPES 书写
TYPE_ALIASES = {
    "int": "number",
    "integer": "number",
}

# number 默认范围（SpinBox 默认 0~2^31-1，与设置表单配置一致）


@dataclass(frozen=True)
class PluginConfigField:
    """单个配置字段声明

    Attributes:
        key: 存储键（插件内唯一；对应 config.json 的顶层键）
        label: 设置面板显示名
        type: text / password / bool / select / number / textarea
        default: 默认值（bool 为 bool；number 为 int；select 为 str(value)；其余为 str）
        env: 环境变量名（非空时环境变量优先级高于存储值）
        placeholder: 输入框占位文本
        description: 字段说明（渲染为卡片 content）
        options: select 专用，有序 (value, label) 列表（value 为存储值）
        min: number 专用，最小值（None=默认 0）
        max: number 专用，最大值（None=默认 2^31-1）
        step: number 专用，步长（默认 1）
        rows: textarea 专用，显示行数（默认 3）
        url: link 专用，点击跳转的外部地址（必填）
        action: action 专用，ToolActionSpec 声明（必填；tool+args+可选 poll）
        required: 必填标记（默认 False）。true 时设置表单显示星号，
            当前生效值为空即计入「待配置」（插件条目置顶 + 导航提示）。
        compact: model 字段未指定服务商和模型时收起空白模型下拉。
        hidden: 仅供插件读写，不进入设置表单和搜索。
        collapsed_group: 同名字段放入默认折叠的分组，空值直接显示。
        pipeline: 可选上下文流水线声明（role/scale/of/group/style 等），
            带此声明的字段会出现在上下文流水线的预算触发页。
    """

    key: str
    label: str
    type: str = "text"
    default: Any = ""
    env: str = ""
    placeholder: str = ""
    description: str = ""
    options: Tuple[Tuple[str, str], ...] = ()
    min: Optional[int] = None
    max: Optional[int] = None
    step: int = 1
    rows: int = 3
    url: str = ""
    action: Optional["ToolActionSpec"] = None
    required: bool = False
    pipeline: Optional[Dict[str, Any]] = None
    hidden: bool = False
    collapsed_group: str = ""
    compact: bool = False


@dataclass(frozen=True)
class ToolActionPoll:
    """action 字段轮询声明（宿主通用编排消费，无平台知识）

    Attributes:
        args: 轮询参数模板。字符串值支持 {data.<key>} 占位符，
              运行时取上一次 ToolResult.data 的对应键值替换
        interval_ms: 轮询间隔毫秒（默认 3000，下限 1000 防打爆）
        max_rounds: 最大轮次（默认 60）
        stop_when: 终止条件 {路径: 命中集合}。路径支持 data.<key> 与 error
    """

    args: Dict[str, Any] = field(default_factory=dict)
    interval_ms: int = 3000
    max_rounds: int = 60
    stop_when: Dict[str, Tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolActionSpec:
    """action 字段声明：点击设置卡按钮时执行的工具编排

    Attributes:
        tool: 注册工具名（ToolRegistry.get 查得；未注册则按钮报错提示）
        args: 初始调用参数（原样传给工具 impl）
        poll: 可选轮询声明（不声明则单击单次调用）
        image_width: 弹窗图片展示宽度 px（默认 340；插件按二维码可扫性声明更大值）
        dialog_width: 弹窗最小宽度 px（默认 420）
        dialog_height: 弹窗最小高度 px（默认 0=自适应）
    """

    tool: str
    args: Dict[str, Any] = field(default_factory=dict)
    poll: Optional[ToolActionPoll] = None
    image_width: int = 340
    dialog_width: int = 420
    dialog_height: int = 0


class PluginConfigValues(dict[str, Any]):
    """一次 plugin.config.read() 的结果。数字控件的值也可能是字符串。"""

    def get_int(self, key: str, default: int) -> int:
        try:
            return int(self.get(key, default))
        except TypeError, ValueError, OverflowError:
            return default


@dataclass(frozen=True)
class PluginConfigSchema:
    """一个插件的完整配置声明"""

    plugin_name: str
    title: str
    fields: List[PluginConfigField] = field(default_factory=list)

    @property
    def form_fields(self) -> List[PluginConfigField]:
        """只影响自动生成的设置页，读写与默认值仍使用全部字段。"""
        return [f for f in self.fields if not f.hidden]

    def get_field(self, key: str) -> Optional[PluginConfigField]:
        for f in self.fields:
            if f.key == key:
                return f
        return None


def _parse_select_options(raw: Any) -> Tuple[Tuple[str, str], ...]:
    """解析 select 的 options 声明 → 有序 (value, label) 列表。

    支持三种形态（value 为存储值，label 为显示名）：
      dict[str, str]            {"a": "选项A"}            → [("a", "选项A")]
      list[str]                 ["a", "b"]                → [("a", "a")]
      list[dict[str, str]]      [{"value": "a", "label": "A"}] → [("a", "A")]
    解析失败返回空元组（调用方据此忽略整个 schema）。
    """
    result: List[Tuple[str, str]] = []
    if isinstance(raw, dict):
        for value, label in raw.items():
            result.append((str(value), str(label)))
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                result.append((item, item))
            elif isinstance(item, dict) and "value" in item:
                value = str(item.get("value") or "")
                if not value:
                    return ()
                label = str(item.get("label") or value)
                result.append((value, label))
            else:
                return ()
    else:
        return ()
    return tuple(result)


def _parse_optional_int(raw: Any, default: Optional[int]) -> Optional[int]:
    """宽容解析可选整数属性（min/max/step/rows）：非法时回退默认，不炸整个 schema。"""
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        logger.warning(f"[PluginConfig] 可选整数属性非法({raw!r})，使用默认 {default}")
        return default


def parse_config_schema(plugin_name: str, raw: Optional[dict]) -> Optional[PluginConfigSchema]:
    """解析 plugin.json 的 config_schema 对象。

    容错原则：关键属性（key/type/select.options）非法 → 整个 schema 返回 None
    （记 warning，不抛异常）；非关键属性（min/max/step/rows）非法 → 宽容回退默认。
    插件照常加载，只是没有配置 UI。
    """
    if not isinstance(raw, dict):
        return None
    # P1-2：资源上限（超限截断/丢弃 + warning，不崩不炸不拒载）
    title = str(raw.get("title") or plugin_name)
    raw_fields = raw.get("fields")
    if not isinstance(raw_fields, list) or not raw_fields:
        logger.warning(f"[PluginConfig] {plugin_name} config_schema.fields 为空或缺失，忽略")
        return None
    if len(raw_fields) > _CONFIG_MAX_FIELDS:
        logger.warning(
            f"[PluginConfig] {plugin_name} fields {len(raw_fields)} 条超过上限 {_CONFIG_MAX_FIELDS}，已截断"
        )
        raw_fields = raw_fields[:_CONFIG_MAX_FIELDS]
    fields: List[PluginConfigField] = []
    for item in raw_fields:
        if not isinstance(item, dict):
            logger.warning(f"[PluginConfig] {plugin_name} 字段非对象，忽略整个 schema: {item!r}")
            return None
        key = str(item.get("key") or "").strip()
        if not key:
            logger.warning(f"[PluginConfig] {plugin_name} 字段缺 key，忽略整个 schema: {item!r}")
            return None
        ftype = str(item.get("type") or "text")
        ftype = TYPE_ALIASES.get(ftype, ftype)  # 兼容老插件误用 int/integer 等
        if ftype not in FIELD_TYPES:
            logger.warning(f"[PluginConfig] {plugin_name} 字段 {key} 类型未知({ftype})，忽略整个 schema")
            return None
        default = item.get("default", "" if ftype != "bool" else False)
        if ftype == "bool" and not isinstance(default, bool):
            default = bool(default)
        # P1-2：default 序列化后 ≤8KB，超限丢弃回退类型默认（防巨量默认值拖垮设置卡/配置写盘）
        try:
            _default_size = len(json.dumps(default, ensure_ascii=False, default=str))
        except Exception:
            _default_size = 0
        if _default_size > _CONFIG_MAX_DEFAULT_BYTES:
            logger.warning(
                f"[PluginConfig] {plugin_name} 字段 {key} default 约 {_default_size} 字节超过 8KB，已丢弃回退默认"
            )
            default = "" if ftype != "bool" else False
        options: Tuple[Tuple[str, str], ...] = ()
        if ftype == "select":
            options = _parse_select_options(item.get("options"))
            if not options:
                logger.warning(f"[PluginConfig] {plugin_name} 字段 {key} select 缺 options，忽略整个 schema")
                return None
        url = ""
        if ftype == "link":
            url = str(item.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                logger.warning(f"[PluginConfig] {plugin_name} 字段 {key} link 缺合法 url(http/https)，忽略整个 schema")
                return None
        action_spec: Optional[ToolActionSpec] = None
        if ftype == "action":
            action_spec = _parse_tool_action(plugin_name, key, item.get("action"))
            if action_spec is None:
                return None
        # P1-2：description ≤ 2KB，超限截断 + warning
        desc = str(item.get("description") or "")
        if len(desc) > _CONFIG_MAX_DESC:
            logger.warning(f"[PluginConfig] {plugin_name} 字段 {key} description 长度 {len(desc)} 超过 2KB，已截断")
            desc = desc[:_CONFIG_MAX_DESC]
        fields.append(
            PluginConfigField(
                key=key,
                label=str(item.get("label") or key),
                type=ftype,
                default=default,
                env=str(item.get("env") or ""),
                placeholder=str(item.get("placeholder") or ""),
                description=desc,
                options=options,
                min=_parse_optional_int(item.get("min"), None) if ftype == "number" else None,
                max=_parse_optional_int(item.get("max"), None) if ftype == "number" else None,
                step=_parse_optional_int(item.get("step"), 1) if ftype == "number" else 1,
                rows=_parse_optional_int(item.get("rows"), 3) if ftype == "textarea" else 3,
                url=url,
                action=action_spec,
                # 非布尔真值按 bool() 归一化：社区插件常写 "true"/1
                required=bool(item.get("required", False)),
                pipeline=_parse_pipeline(item.get("pipeline")),
                hidden=item.get("hidden") is True,
                compact=item.get("compact") is True,
                collapsed_group=str(item.get("collapsed_group") or "").strip()[:80],
            )
        )
    return PluginConfigSchema(plugin_name=plugin_name, title=title, fields=fields)


def _parse_pipeline(raw: Any) -> Optional[Dict[str, Any]]:
    """解析字段的上下文流水线声明；role 必须是 capacity/line/plain 之一。"""
    if not isinstance(raw, dict):
        return None
    if raw.get("role") not in ("capacity", "line", "plain"):
        return None
    return dict(raw)

def _parse_tool_action(plugin_name: str, key: str, raw: Any) -> Optional[ToolActionSpec]:
    """解析 action 字段的工具编排声明（通用契约，无平台知识）。

    非法声明 → None（整个 schema 忽略，记 warning）。轮询参数模板不在此处校验
    占位符（运行时未命中占位即按字面量传，由工具自行报错）。"""
    if not isinstance(raw, dict):
        logger.warning(f"[PluginConfig] {plugin_name} 字段 {key} action 非对象，忽略整个 schema: {raw!r}")
        return None
    tool = str(raw.get("tool") or "").strip()
    if not tool:
        logger.warning(f"[PluginConfig] {plugin_name} 字段 {key} action 缺 tool，忽略整个 schema")
        return None
    args = raw.get("args") if isinstance(raw.get("args"), dict) else {}

    poll_spec: Optional[ToolActionPoll] = None
    raw_poll = raw.get("poll")
    if raw_poll is not None:
        if not isinstance(raw_poll, dict):
            logger.warning(f"[PluginConfig] {plugin_name} 字段 {key} action.poll 非对象，忽略整个 schema")
            return None
        raw_stop = raw_poll.get("stop_when") if isinstance(raw_poll.get("stop_when"), dict) else {}
        stop_when: Dict[str, Tuple[str, ...]] = {}
        for path, hits in raw_stop.items():
            if isinstance(hits, (list, tuple)):
                stop_when[str(path)] = tuple(str(h) for h in hits)
            else:
                stop_when[str(path)] = (str(hits),)
        poll_spec = ToolActionPoll(
            args=raw_poll.get("args") if isinstance(raw_poll.get("args"), dict) else {},
            interval_ms=max(_parse_optional_int(raw_poll.get("interval_ms"), 3000) or 3000, 1000),
            max_rounds=max(_parse_optional_int(raw_poll.get("max_rounds"), 60) or 60, 1),
            stop_when=stop_when,
        )

    return ToolActionSpec(
        tool=tool,
        args=dict(args),
        poll=poll_spec,
        image_width=max(_parse_optional_int(raw.get("image_width"), 340) or 340, 120),
        dialog_width=max(_parse_optional_int(raw.get("dialog_width"), 420) or 420, 200),
        dialog_height=max(_parse_optional_int(raw.get("dialog_height"), 0) or 0, 0),
    )
