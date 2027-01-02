"""宿主管理的可见插件偏好。桌面表单与对话助手共用校验和事务，助手使用更小的字段集。"""

import re
from collections import Counter

from ..dependencies import event_bus
from ..managers.plugin_config_store import PluginConfigStore
from .desktop_plugins import get_schema

_TEXT = {"title", "subtitle", "label", "display_name", "caption", "placeholder", "greeting", "keywords"}
_PRIVATE = re.compile(
    r"password|secret|token|private|session_id|passwd|cookie|credential|authorization|api.?key|"
    r"密码|密钥|令牌|凭证|授权码|口令|webhook|proxy|endpoint|server_url|executable|command|shell|permission",
    re.I,
)


def _visible_field(field):
    if field.hidden or field.env or field.type not in ("bool", "number", "select", "text", "textarea", "model"):
        return False
    return "key" not in field.key.lower() and not _PRIVATE.search(field.key + " " + field.label)


def _typed(field, value):
    # 插件存储沿用字符串约定。表单协议让数值读回和写入使用同一类型。
    if field.type == "number" and isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            pass
    return value


def _validate(field, value):
    if field.type == "bool":
        if type(value) is not bool:
            raise ValueError("开关必须是布尔值")
    elif field.type == "number":
        if type(value) is not int or not (field.min if field.min is not None else 0) <= value <= (
            field.max if field.max is not None else 2147483647
        ):
            raise ValueError("数值超出范围")
    elif not isinstance(value, str) or len(value) > 65536:
        raise ValueError("需要有效文本")
    elif field.type == "select" and value not in dict(field.options):
        raise ValueError("选项不存在")
    if field.required and value == "":
        raise ValueError("必填项不能为空")


def _assistant_allowed(field):
    if not _visible_field(field):
        return False
    if field.type in ("number", "bool"):
        return True
    if field.type == "select":
        return len(field.options) <= 64
    return field.type == "text" and field.key in _TEXT


def _assistant_row(f, raw):
    current = _typed(f, raw)
    default = f.default
    if f.type == "number" and isinstance(default, str) and default.lstrip("-").isdigit():
        default = int(default)
    if type(current) not in (int, str, bool) or len(str(current)) > 240:
        raise ValueError("当前值不适合对话展示，请在插件设置页调整")
    if f.type == "select" and current and current not in dict(f.options):
        raise ValueError("原选项已失效，请在插件设置页调整")
    result = dict(key=f.key, title=f.label[:80], type=f.type, value=current, required=f.required)
    if f.type == "number":
        result["range"] = [0 if f.min is None else f.min, 2147483647 if f.max is None else f.max]
        result["step"] = f.step
    if f.type == "select":
        result["options"] = dict(f.options)
    try:
        _validate(f, default)
    except ValueError:
        pass
    else:
        result["default"] = default
    return result


def _integer(value):
    # 只接受无歧义的十进制整数，不能把 True、浮点数或带单位的文本当作数值。
    if isinstance(value, str) and re.fullmatch(r"-?(?:0|[1-9][0-9]{0,9})", value):
        return int(value)
    return value


def _fields(schema, *, assistant=False):
    # 同名声明可能混有隐藏项，不能按首个或最后一个声明推断可见性。
    counts = Counter(f.key for f in schema.fields)
    allowed = _assistant_allowed if assistant else _visible_field
    return {f.key: f for f in schema.form_fields if counts[f.key] == 1 and allowed(f)}


def assistant_keys(plugin):
    schema = get_schema(plugin)
    return frozenset(_fields(schema, assistant=True)) if schema else frozenset()


def _field(plugin, key, *, assistant=False):
    schema = get_schema(plugin)
    field = _fields(schema, assistant=assistant).get(key) if schema else None
    if not field:
        raise ValueError("未知的可编辑设置")
    return schema, field


def _read(store, schema, field):
    raw = store.get(schema.plugin_name, field.key)
    if get_schema(schema.plugin_name) is not schema:
        raise ValueError("声明已变化，请重新查询")
    return raw


def assistant_row(plugin, key):
    schema, field = _field(plugin, key, assistant=True)
    return _assistant_row(field, _read(PluginConfigStore(), schema, field))


def _commit(schema, field, expected, value, *, assistant=False):
    plugin = schema.plugin_name
    store = PluginConfigStore()
    raw = _read(store, schema, field)
    key = field.key
    current = _typed(field, raw)
    if type(current) is not type(expected) or current != expected:
        raise ValueError("插件配置已变化，请重新查询")
    _validate(field, value)
    if assistant:
        _assistant_row(field, raw)
        if field.type == "text" and (len(value) > 240 or value != value.strip()):
            raise ValueError("文本须在 240 字内且首尾不留空格")
        if value == current:
            return current
    # 数字在协议中是 int，存储层比较的却可能是字符串。两次检查使用同一次读取。
    if not store.set_values(plugin, {key: value}, expected={key: raw}, expected_schema=schema):
        raise RuntimeError("未保存插件配置")
    actual = _typed(field, _read(store, schema, field))
    metadata = {"source": "assistant"} if assistant else {}
    event_bus().publish("plugin.config.changed", plugin_name=plugin, key=key, keys=(key,), **metadata)
    return actual


def save_assistant(plugin, key, expected, value):
    schema, field = _field(plugin, key, assistant=True)
    if field.type == "number":
        expected, value = _integer(expected), _integer(value)
    actual = _commit(schema, field, expected, value, assistant=True)
    return actual, expected, value


def preferences(action, *, plugin, key="", expected=None, value=None):
    if action == "list":
        store = PluginConfigStore()
        schema = get_schema(plugin)
        if not schema:
            return []
        fields = _fields(schema)
        return [
            dict(
                key=f.key,
                title=f.label,
                type=f.type,
                description=f.description,
                options=list(f.options),
                min=f.min,
                max=f.max,
                step=f.step,
                required=f.required,
                value=_typed(f, _read(store, schema, f)),
            )
            for f in fields.values()
        ]
    if action != "set":
        raise ValueError("未知的设置操作")
    schema, field = _field(plugin, key)
    return _commit(schema, field, expected, value)
