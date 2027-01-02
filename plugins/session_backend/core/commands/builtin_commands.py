# -*- coding: utf-8 -*-
"""
内置命令注册

从 各插件的 commands/ 目录动态加载命令文件，替代原来的硬编码方式。

命令文件格式（Markdown + Frontmatter）:
```markdown
---
description: 命令描述
type: function|prompt|agent
---

prompt 类型的命令内容作为提示词文本
function 类型仅使用 frontmatter，内容可为空
```

用法：
    from plugins.session_backend.core.commands.builtin_commands import register_all_commands
    register_all_commands()

对于 function 类型命令的执行，由 main_widget.py 调用 FunctionCommandHandlers.get(name) 获取处理器。
"""

import json
import time
from copy import deepcopy
from functools import lru_cache
from hashlib import md5
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import yaml
from loguru import logger

from ...dependencies import event_bus
from .command_manager import CommandManager, CommandParameter, CommandType
from ...dependencies import tool_names
from .shortcuts import (
    load_ui_command_shortcuts as load_ui_command_shortcuts,
    save_ui_command_shortcut as save_ui_command_shortcut,
    update_ui_command_shortcuts as update_ui_command_shortcuts,
)


def global_hotkey():
    """Only a missing, not yet loaded command can use the shipped fallback."""
    toggle = CommandManager.get_instance().get_command("toggle-window")
    if toggle is not None:
        return (toggle.shortcut or "").strip()
    if commands_registered():
        return ""
    # 兜底：直接从系统文件读取
    try:
        cmd_path = Path(__file__).resolve().parents[3] / "system-commands" / "commands" / "toggle-window.md"
        if not cmd_path.exists():
            return ""
        content = cmd_path.read_text(encoding="utf-8")
        if not content.startswith("---"):
            return ""
        lines = content.splitlines()
        close_idx = None
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                close_idx = i
                break
        if close_idx is None:
            return ""
        frontmatter = "\n".join(lines[1:close_idx])
        meta = yaml.safe_load(frontmatter)
        if not meta:
            return ""
        return (meta.get("shortcut", "") or "").strip()
    except Exception:
        return ""


def shortcut_plan():
    """Snapshot once so a UI replay never iterates a live command map."""
    bindings, owners = [], {}
    for row in command_directory():
        key = row.get("shortcut")
        if key:
            bindings.append((row["name"], key))
            owners.setdefault(key.lower(), []).append(row["name"])
    return bindings, {key: sorted(names) for key, names in owners.items() if len(names) > 1}


def register_card(name, description):
    manager = CommandManager.get_instance()
    if not manager.has_command(name):
        manager.register(name=name, command_type=CommandType.FUNCTION, description=description)


def command_origin(name, owner):
    command = CommandManager.get_instance().get_command(name)
    if command is None:
        return "missing"
    return "same" if owner and command.source == f"plugin:{owner}" else "external"


def resolve_binding(name, owner, mapping):
    """Prefer an explicit binding, then migrate a namespaced key, then use same-owner defaults."""
    if name in mapping:
        return mapping[name], True
    legacy = f"{owner}:{name}"
    if owner and ":" not in name and legacy in mapping:
        key = mapping[legacy]
        update_ui_command_shortcuts({name: key, legacy: None}, migrating=True)
        return key, True
    existing = CommandManager.get_instance().get_command(name)
    if owner and existing and existing.source == f"plugin:{owner}":
        return existing.shortcut, False
    return "", False


def bind_ui_command(name, description, owner, override, applied, mapping):
    """Return ownership and whether the desktop needs to recreate its shortcuts."""
    manager = CommandManager.get_instance()
    existing = manager.get_command(name)
    if existing is not None and not applied and not override:
        if not owner or existing.source != f"plugin:{owner}":
            return "external", False
        key, _ = resolve_binding(name, owner, mapping)
        changed = existing.shortcut != key
        if changed:
            existing.shortcut = key
        return "shared", changed
    key, explicit = resolve_binding(name, owner, mapping)
    if existing is None or key or explicit:
        manager.register(name=name, command_type=CommandType.FUNCTION, description=description,
                         shortcut=key, source=f"plugin:{owner}" if owner else "")
    return "owned", bool(key or explicit)


def unbind_ui_command(name, owner):
    manager = CommandManager.get_instance()
    manager.unregister_typed(name, CommandType.FUNCTION, source=f"plugin:{owner}" if owner else "")
    FunctionCommandHandlers._handlers.pop(name, None)


def command_directory():
    """Only display records, including distinct commands with the same name."""
    return CommandManager.get_instance().get_all_commands()


def label_catalog(items):
    """Disambiguate display names with the same suffixes accepted by the parser."""
    first = {}
    conflicts = set()
    for item in items:
        name, kind = item["name"], item["type"]
        if first.setdefault(name, kind) != kind:
            conflicts.add(name)
    suffixes = {kind: suffix for suffix, kind in CommandManager._SUFFIX_TO_TYPE.items()}
    for item in items:
        name = item["name"]
        suffix = suffixes.get(item["type"], "") if name in conflicts else ""
        item["display_name"] = name + suffix


def shortcut_directory(ui_names):
    """Only bindable commands, with UI-owned entries grouped after builtins."""
    rows = []
    for row in command_directory():
        if row.get("type") == "command":
            rows.append(dict(row, subtype="ui_plugin") if row["name"] in ui_names else row)
    return sorted(rows, key=lambda row: (row.get("subtype") == "ui_plugin", row["name"]))



# ============================================================
# function 命令的处理器注册表
# ============================================================


class FunctionCommandHandlers:
    """
    function 类型命令的处理器映射表

    用于解耦命令定义和命令执行：
    - builtin_commands.py: 定义命令（从 .md 文件加载）
    - main_widget.py: 注册处理器并执行
    """

    _handlers: Dict[str, Callable] = {}

    @classmethod
    def register(cls, name: str, handler: Callable[[str], None]):
        """注册处理器

        Args:
            name: 命令名
            handler: 处理函数，接受 args 参数 (str)
        """
        cls._handlers[name] = handler
        logger.debug(f"[FunctionHandlers] Registered handler: {name}")

    @classmethod
    def get(cls, name: str) -> Optional[Callable]:
        """获取处理器"""
        return cls._handlers.get(name)

    @classmethod
    def has(cls, name: str) -> bool:
        """检查是否有该命令的处理器"""
        return name in cls._handlers

    @classmethod
    def unregister(cls, name: str) -> None:
        """注销处理器（插件热重载 / 卸载路径用，避免闭包指向已销毁实例）"""
        cls._handlers.pop(name, None)


# ============================================================
# 解析结果缓存（避免每次启动重解析 60+ .md 文件）
# ============================================================

_CACHE_VERSION = 6
_cache_disabled = False  # 调试用，设为 True 跳过缓存

# 按加载顺序记录上一次成功重载时的命令和智能体文件版本。
# 仅供 reload_all_commands(only_if_changed=True) 的“没变就不重扫”短路用；
# None 表示本进程还没成功扫过一次。
_last_source_key: Optional[str] = None


def _get_cache_dir() -> Path:
    """获取缓存目录"""
    from ...dependencies import base_paths

    cache_dir = base_paths.get_app_data_dir() / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _get_cache_file() -> Path:
    return _get_cache_dir() / "commands_cache.json"


def _source_file_version(path: Path) -> tuple[int, ...]:
    # 编辑器和插件安装器可保留原修改时间。同名替换还要比较文件身份。
    stamp = path.stat()
    return stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns


def _collect_all_source_files(command_files: list[Path], agent_files: list[Path]):
    """同名命令按加载次序覆盖。保留逻辑路径、类别和优先级，不能排序或按真实路径去重。"""
    files = []
    for kind, sources in (("command", command_files), ("agent", agent_files)):
        for path in sources:
            try:
                version = _source_file_version(path)
            except OSError:
                version = ()
            files.append((kind, str(path.absolute()), version))
    return files


def _compute_cache_key(files: list[tuple[str, str, tuple[int, ...]]]) -> str:
    h = md5(str(_CACHE_VERSION).encode())
    for item in files:
        h.update(repr(item).encode("utf-8"))
    return h.hexdigest()


def _try_load_cache(key: str) -> Optional[dict]:
    """尝试加载缓存，key 不匹配时返回 None"""
    if _cache_disabled:
        return None
    cache_file = _get_cache_file()
    if not cache_file.exists():
        return None
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("cache_key") == key:
            return data
    except (ValueError, OSError):
        pass
    return None


def _save_cache(key: str, commands: list, agents: list):
    """保存缓存"""
    try:
        data = {
            "cache_key": key,
            "version": _CACHE_VERSION,
            "ts": time.time(),
            "commands": commands,
            "agents": agents,
        }
        cache_file = _get_cache_file()
        cache_file.write_text(
            json.dumps(data, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning(f"[BuiltinCommands] 缓存写入失败: {e}")


def _serialize_params(params: list) -> list:
    """命令参数与旧版字典参数统一写入缓存。"""
    result = []
    for param in params:
        if isinstance(param, CommandParameter):
            data = vars(param)
        elif isinstance(param, dict):
            data = param
        else:
            data = {"name": str(param)}
        result.append(
            {
                "name": data.get("name", ""),
                "description": data.get("description", ""),
                "param_type": data.get("param_type", "flag"),
                "required": data.get("required", False),
                "mutex_group": data.get("mutex_group", ""),
                "value_options": list(data.get("value_options") or []),
            }
        )
    return result


def _deserialize_params(params: list) -> list:
    """缺失的可选字段使用 CommandParameter 默认值，异常记录交上层重建。"""
    return [CommandParameter(**data) for data in params]


def _register_from_cached_commands(cmd_mgr: CommandManager, cached_commands: list) -> int:
    """从缓存数据注册命令，返回注册数"""
    count = 0
    for cmd in cached_commands:
        cmd_mgr.register(
            name=cmd["name"],
            command_type=_parse_command_type(cmd["type"]),
            description=cmd.get("description", ""),
            argument_hint=cmd.get("argument_hint", ""),
            prompt_text=cmd.get("prompt_text", ""),
            parameters=_deserialize_params(cmd.get("parameters", [])),
            shortcut=cmd.get("shortcut", ""),
            prompt_sections=cmd.get("prompt_sections", {}),
            source=cmd.get("source", ""),
        )
        count += 1
    return count


def _agent_command_enabled(source: str, name: str) -> bool:
    """缓存回灌和增量注册都要复核当前启停状态。"""
    if not source.startswith("plugin:"):
        return True
    try:
        from ...dependencies import extensions_components

        return extensions_components.is_item_enabled(source.removeprefix("plugin:"), "agents", name)
    except Exception as e:
        logger.warning(f"[BuiltinCommands] 细项启停检查失败，默认注册 /{name}: {e}")
        return True


def _enabled_agent_files(files: list[Path]) -> list[Path]:
    # 文件签名必须随细项启停而变化，防止停用期间生成的缓存遗漏已恢复的命令。
    return [path for path in files if _agent_command_enabled(_plugin_name_of_md(path), path.stem)]


def _register_from_cached_agents(cmd_mgr: CommandManager, cached_agents: list) -> int:
    """从缓存数据注册智能体命令，返回注册数"""
    count = 0
    for ag in cached_agents:
        source = ag.get("source", "")
        if not _agent_command_enabled(source, ag["name"]):
            continue
        cmd_mgr.register(
            name=ag["name"],
            command_type=CommandType.AGENT,
            description=ag.get("description", ""),
            prompt_text=ag.get("prompt_text", ""),
            parameters=agent_params_shared(),
            source=source,
            from_agent_file=True,
        )
        count += 1
    return count


# ============================================================
# 命令文件加载器
# ============================================================


def _parse_param_name(name_raw: str) -> dict:
    """解析参数名，提取 [] 包裹的可选标记

    Args:
        name_raw: 原始参数名，如 "--branch" 或 "[--verbose]"

    Returns:
        {"name": 清理后的参数名, "required": bool}
    """
    name = name_raw.strip()
    if name.startswith("[") and name.endswith("]"):
        return {"name": name[1:-1].strip(), "required": False}
    return {"name": name, "required": True}


def _parse_raw_params_to_command_params(raw: Any, mutex_groups: dict | None = None) -> list:
    """将 YAML frontmatter 中的参数描述统一转为 CommandParameter 列表

    支持格式：
      1. 数组：parameters: [{name: --branch, desc: ..., mutex: mode}, ...]
      2. 字典：parameters: {--branch: desc, [--verbose]: desc}
      3. 字典：argument-hint: {--branch: desc, [--verbose]: desc}（复用旧字段）

    Args:
        raw: 参数原始数据（dict/list/None）
        mutex_groups: 互斥组定义 dict，如 {"mode": ["--quick", "--thorough", "--deep"]}
                      当 raw 为 dict 格式时，通过此参数注入互斥关系
    """
    if not raw:
        return []

    params = []
    mutex_map = {}  # param_name -> mutex_group
    if mutex_groups:
        for group_name, param_names in mutex_groups.items():
            for pn in param_names:
                mutex_map[pn] = group_name

    if isinstance(raw, dict):
        # 格式 2/3：字典 {参数名: 描述}
        for key, value in raw.items():
            parsed = _parse_param_name(key)
            name = parsed["name"]
            desc = str(value) if value else ""
            # 自动推断 param_type
            if name.startswith("--") and name.endswith("="):
                ptype = "value"
            elif name.startswith("--"):
                ptype = "flag"
            else:
                ptype = "positional"
            params.append(
                CommandParameter(
                    name=name,
                    description=desc,
                    param_type=ptype,
                    required=parsed["required"],
                    mutex_group=mutex_map.get(name, ""),
                )
            )
    elif isinstance(raw, list):
        # 格式 1：数组 [{name, desc, mutex, enum/value_options, ...}]
        for p in raw:
            if isinstance(p, str):
                # 列表元素是纯字符串 → 视为 positional 参数名
                parsed = _parse_param_name(p)
                params.append(
                    CommandParameter(
                        name=parsed["name"],
                        description="",
                        param_type="positional",
                        required=parsed["required"],
                    )
                )
                continue
            name = p.get("name", "")
            if not name:
                continue
            parsed = _parse_param_name(name)
            name = parsed["name"]
            desc = p.get("desc", p.get("description", ""))
            # 显式 param_type 优先，否则自动推断
            ptype = p.get("param_type", "")
            if not ptype:
                if name.startswith("--") and name.endswith("="):
                    ptype = "value"
                elif name.startswith("--"):
                    ptype = "flag"
                else:
                    ptype = "positional"
            # 显式 required 优先，否则从 [] 推断
            required = p.get("required", parsed["required"])
            # 互斥组：优先使用数组格式中的 mutex 字段，回退到 mutex_groups 映射
            mg = p.get("mutex", mutex_map.get(name, ""))
            # 提取 value_options：优先 value_options，回退到 enum
            value_options = p.get("value_options", p.get("enum", []))
            if not isinstance(value_options, list):
                value_options = []
            params.append(
                CommandParameter(
                    name=name,
                    description=desc,
                    param_type=ptype,
                    required=required,
                    mutex_group=mg,
                    value_options=value_options,
                )
            )

    return params


@lru_cache(maxsize=128)
def _parse_frontmatter(source: str):
    return yaml.safe_load(source)


def _load_frontmatter(source: str):
    """仅复用短 YAML 的解析结果。文件、正文和工具授权每次都按当前状态读取。"""
    # 含锚点或显式标签的复杂对象交由原解析器直接处理，不保留跨次引用。
    if len(source) > 4096 or "&" in source or "!" in source:
        return yaml.safe_load(source)
    # 参数、互斥组和提示词分段可能被调用方修改，不能让一个命令污染其它命令。
    return deepcopy(_parse_frontmatter(source))


def _read_definition(path: Path):
    """命令和智能体共用 Markdown 读取规则。只认独占一行的 frontmatter 边界。"""
    content = path.read_text(encoding="utf-8")
    if not content.startswith("---"):
        return None
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            meta = _load_frontmatter("\n".join(lines[1:i]))
            if not meta:
                return None
            body = "\n".join(lines[i + 1 :]).strip()
            return meta, _generate_tool_restriction_text(meta) + body
    return None


def _load_command_file(file_path: Path) -> Optional[Dict[str, Any]]:
    """加载单个命令文件"""
    try:
        definition = _read_definition(file_path)
        if definition is None:
            return None
        meta, enhanced_body = definition

        # 统一解析参数：优先级 parameters > argument-hint（dict）
        raw_params = meta.get("parameters")
        if raw_params is None:
            raw_params = meta.get("argument-hint")
        # 解析互斥组定义（可选 frontmatter 字段）
        mutex_groups = meta.get("mutex_groups")
        if mutex_groups and not isinstance(mutex_groups, dict):
            mutex_groups = None  # 格式不正确时忽略
        params = _parse_raw_params_to_command_params(raw_params, mutex_groups=mutex_groups)

        # 参数来源决定 argument_hint 回退：dict 来源表示已被解析为 params，不再做静态 hint
        raw_argument_hint = meta.get("argument-hint")
        if isinstance(raw_argument_hint, dict):
            argument_hint = ""  # 已被 `argument-hint` 字典解析为参数，不回退到静态文本
        elif isinstance(raw_argument_hint, str):
            argument_hint = raw_argument_hint
        else:
            argument_hint = ""

        # 解析 prompt_sections（参数→提示词分段映射，支持按需加载）
        prompt_sections = meta.get("prompt_sections", {})
        if not isinstance(prompt_sections, dict):
            prompt_sections = {}

        return {
            "name": file_path.stem,  # 文件名作为命令名
            "description": meta.get("description", ""),
            "argument_hint": argument_hint,
            "type": meta.get("type", "prompt"),
            "prompt_text": enhanced_body,  # 已包含工具限制说明（如有）
            "parameters": params,
            "shortcut": meta.get("shortcut", ""),
            "prompt_sections": prompt_sections,
        }
    except Exception as e:
        logger.error(f"[BuiltinCommands] Failed to load command {file_path}: {e}")
        return None


def _parse_command_type(type_str: str) -> CommandType:
    """将 YAML/配置中的字符串类型映射为 CommandType 枚举"""
    mapping = {
        "function": CommandType.FUNCTION,
        "prompt": CommandType.PROMPT,
        "agent": CommandType.AGENT,
    }
    return mapping.get(type_str, CommandType.PROMPT)


# ============================================================
# 注册主入口
# ============================================================

_registered = False  # 模块级标志，避免多窗口重复注册


def commands_registered() -> bool:
    return _registered


def _replace_commands(command_files, agent_files, cache_key: str, *, read_cache: bool):
    """启动和完整重载共用注册、缓存及 UI 命令恢复路径。"""
    global _registered, _last_source_key

    manager = CommandManager.get_instance()
    _registered = False
    for name in manager.get_command_names():
        manager.unregister(name)

    complete = True
    cached = _try_load_cache(cache_key) if read_cache else None
    if cached is not None:
        try:
            if len(cached["commands"]) != len(command_files) or len(cached["agents"]) != len(agent_files):
                raise ValueError("命令或智能体缓存与启用文件不一致")
            count = _register_from_cached_commands(manager, cached["commands"])
            agent_count = _register_from_cached_agents(manager, cached["agents"])
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            # 损坏的缓存可能已经注册部分旧命令，重新扫源文件前先清空。
            logger.warning(f"[BuiltinCommands] 命令缓存无效，重新加载: {e}")
            for name in manager.get_command_names():
                manager.unregister(name)
            cached = None
        else:
            if count or agent_count:
                logger.info(f"[BuiltinCommands] 缓存命中，注册 {count} 命令 + {agent_count} 智能体")
            else:
                # 插件管理器尚未就绪时可能生成空缓存。
                cached = None

    if cached is None:
        start = time.perf_counter()
        commands = _load_commands_from_plugins(manager, command_files)
        agents = _register_builtin_agents_as_commands(manager, agent_files)
        elapsed = (time.perf_counter() - start) * 1000
        logger.info(f"[BuiltinCommands] 解析注册完成: {len(commands)} 命令 + {len(agents)} 智能体 ({elapsed:.0f}ms)")
        # 暂时不可读的文件下次仍要重试，不能把缺项列表当作完整缓存。
        complete = len(commands) == len(command_files) and len(agents) == len(agent_files)
        if complete:
            serialized = [{**cmd, "parameters": _serialize_params(cmd.get("parameters", []))} for cmd in commands]
            _save_cache(cache_key, serialized, agents)

    event_bus().publish("command.definitions.changed")
    _last_source_key = cache_key if complete else None
    _registered = True


def register_all_commands():
    """首次注册内置命令与智能体，优先使用与本次扫描匹配的缓存。"""
    if _registered:
        return
    command_files, agent_files = _get_command_sources(), _enabled_agent_files(_get_agent_files())
    cache_key = _compute_cache_key(_collect_all_source_files(command_files, agent_files))
    _replace_commands(command_files, agent_files, cache_key, read_cache=True)


# 防止前端手动重载和后端 watcher 重复注册同一批定义。
_last_reload_time: float = 0.0
_RELOAD_DEBOUNCE_MS: float = 500.0


def reload_all_commands(only_if_changed: bool = False) -> bool:
    """重新解析内置命令。切换历史时可按文件签名跳过未变化的定义。"""
    global _last_reload_time

    now = time.monotonic() * 1000
    if _last_reload_time and now - _last_reload_time < _RELOAD_DEBOUNCE_MS:
        return False

    command_files, agent_files = _get_command_sources(), _get_agent_files()
    if not command_files and not agent_files:
        # 只保护插件暂不可用的情况。用户停用最后一个智能体时仍需清空命令。
        logger.warning("[BuiltinCommands] reload_all_commands: 无命令/智能体源文件，跳过重载")
        return False

    agent_files = _enabled_agent_files(agent_files)
    cache_key = _compute_cache_key(_collect_all_source_files(command_files, agent_files))
    if only_if_changed and _registered and _last_source_key == cache_key:
        return False

    # 无变化的会话切换不能阻止随后真正的插件更新。
    _last_reload_time = now
    _replace_commands(command_files, agent_files, cache_key, read_cache=False)
    if _last_source_key is None:
        _last_reload_time = 0.0
    _rebind_command_shortcuts()
    return True


def _rebind_command_shortcuts():
    event_bus().publish("command.bindings.changed")


def reload_agent_commands() -> int:
    """只重新注册 agent 命令（不清空其他命令）

    与 reload_all_commands 的区别：
    - 不清空 CommandManager 中已有的 function/prompt 等其他类型命令
    - 只移除并重新注册 agents/ 来源的命令，保留 commands/ 中声明 type: agent 的命令

    用于插件 agents 目录变更后的局部重载：保证新增 agent 的 /xxx 命令立即可用，
    同时不影响其他插件的命令。

    Returns:
        已注册的 agent 命令数量
    """
    global _last_source_key
    cmd_mgr = CommandManager.get_instance()

    for name in cmd_mgr.get_command_names():
        cmd_mgr.unregister_typed(name, CommandType.AGENT, agent_files_only=True)

    t0 = time.perf_counter()
    agent_files = _enabled_agent_files(_get_agent_files())
    agents = _register_builtin_agents_as_commands(cmd_mgr, agent_files)
    if not agent_files or len(agents) != len(agent_files):
        _last_source_key = None
    elapsed = time.perf_counter() - t0
    logger.info(f"[BuiltinCommands] Reloaded {len(agents)} agent commands ({elapsed * 1000:.0f}ms)")

    # 重建快捷键绑定（agent 命令删除后旧 QShortcut 需移除；无 agent 时无副作用）
    _rebind_command_shortcuts()

    return len(agents)


def set_agent_command_enabled(agent_name: str, plugin_name: str, enabled: bool) -> bool:
    """细项开关后精准增删单个 agent 命令（替代全量 reload_agent_commands）

    全量重建要重注册全部智能体命令并重建全窗口快捷键（37 行 DEBUG 日志 + 24ms）；
    细项开关只影响一条，走单条路径。

    Args:
        agent_name: 智能体名（md 文件 stem，即命令名）
        plugin_name: 来源插件名（细项 key 前缀）
        enabled: True=启用（单条注册），False=停用（单条摘除）

    Returns:
        是否成功处理
    """
    cmd_mgr = CommandManager.get_instance()
    source = f"plugin:{plugin_name}"
    if not enabled:
        return cmd_mgr.unregister_typed(agent_name, CommandType.AGENT, source=source, agent_files_only=True)

    if not _agent_command_enabled(source, agent_name):
        return False

    for md_file in _get_agent_files():
        if md_file.stem == agent_name and _plugin_name_of_md(md_file) == source:
            return _register_one_agent_command(cmd_mgr, md_file) is not None
    logger.warning(f"[BuiltinCommands] 启用 /{agent_name} 失败：未在插件 agents 目录找到对应文件")
    return False


def reload_plugin_commands(plugin_name: str) -> int:
    """只重载指定插件的命令（不清空其他插件的命令）。

    替代热重载链里的 ``reload_all_commands``：原先改任一插件都会清空全表再
    全量重注册 + 全窗口重建 QShortcut（~2500ms 级主线程阻塞），本方法按
    source 精准摘除该插件的条目后只重扫它的命令文件。

    插件目录已删除时天然只清不注册（``get_command_files_for_plugin`` 返回空），
    无需调用方特判删除路径。

    Returns:
        该插件重新注册的命令数。
    """
    global _last_source_key
    from ...dependencies import extensions_manager

    cmd_mgr = CommandManager.get_instance()
    source = f"plugin:{plugin_name}"
    pm = extensions_manager()
    ready = pm.is_initialized()
    cmd_files = pm.get_command_files_for_plugin(plugin_name) if ready else []

    # 命令目录单独变化时保留同插件 agents/ 目录的定义，插件卸载时则一并清理。
    keep_agents = bool(cmd_files) or (ready and pm.has_plugin(plugin_name) and pm.is_enabled(plugin_name))
    removed = cmd_mgr.unregister_source(source, keep_agent_files=keep_agents)
    if removed:
        logger.info(f"[BuiltinCommands] 精准卸载插件命令 {sorted(removed)} ({plugin_name})")

    count = len(_load_commands_from_plugins(cmd_mgr, cmd_files, source=source))
    if count != len(cmd_files) or (removed and not cmd_files):
        _last_source_key = None

    # 局部重载也需同步快捷键（该插件命令的 shortcut 增删）
    _rebind_command_shortcuts()

    logger.info(f"[BuiltinCommands] 精准重载插件命令: {plugin_name} → {count} 条")
    return count


# ============================================================
# PluginManager 集成
# ============================================================


def _plugin_name_of_md(md_path) -> str:
    """从命令/智能体 .md 路径推导插件 source。

    路径结构：<root>/<plugin>/commands/<name>.md 或 <root>/<plugin>/agents/<name>.md
    → 返回 ``plugin:<plugin>``；其余（主程序内置等）返回 ""。

    用于热重载的精准清理：只有 source 能告诉 CommandManager「这条命令归谁」。
    """
    try:
        parts = Path(md_path).parts
    except Exception:
        return ""
    if len(parts) < 3:
        return ""
    if parts[-2] in ("commands", "agents"):
        return f"plugin:{parts[-3]}"
    return ""


def _get_command_sources() -> list:
    """获取命令文件源列表"""
    from ...dependencies import extensions_manager

    pm = extensions_manager()
    if pm.is_initialized():
        cmd_files = pm.get_command_files()
        if cmd_files:
            return cmd_files
    logger.warning("[BuiltinCommands] PluginManager not available, no commands loaded")
    return []


def _get_agent_files() -> list:
    """获取智能体文件列表"""
    from ...dependencies import extensions_manager

    pm = extensions_manager()
    if pm.is_initialized():
        agent_files = pm.get_agent_files()
        if agent_files:
            return agent_files
    logger.warning("[BuiltinCommands] PluginManager not available, no agents loaded")
    return []


def _load_commands_from_plugins(
    cmd_mgr: CommandManager, cmd_files: list[Path] | None = None, *, source: str | None = None
) -> list:
    """加载所有命令文件到 CommandManager"""
    if cmd_files is None:
        cmd_files = _get_command_sources()
    commands = []
    for md_file in cmd_files:
        cmd = _load_command_file(md_file)
        if cmd:
            cmd["source"] = source if source is not None else _plugin_name_of_md(md_file)
            cmd_mgr.register(
                name=cmd["name"],
                command_type=_parse_command_type(cmd["type"]),
                description=cmd["description"],
                argument_hint=cmd["argument_hint"],
                prompt_text=cmd["prompt_text"],
                parameters=cmd.get("parameters", []),
                shortcut=cmd.get("shortcut", ""),
                prompt_sections=cmd.get("prompt_sections", {}),
                source=cmd["source"],
            )
            commands.append(cmd)
    return commands


# ============================================================
# agents 目录加载（通过 PluginManager）
# ============================================================


def _generate_tool_restriction_text(meta: dict) -> str:
    """从 frontmatter 生成工具限制说明文本（放在提示词第一行）

    支持三种限制字段：
    - tools: 工具白名单列表（仅允许列出的工具）
    - permission: 工具权限配置（deny 表示禁用）
    - allowed-tools: 显式允许的工具列表（来自 Claude Code 等插件格式）

    Args:
        meta: YAML frontmatter 解析结果

    Returns:
        限制说明文本（空字符串表示无限制），格式如：
        "[工具限制] 仅允许以下工具: read, write, edit\n"
    """
    tools = meta.get("tools", None)
    permission = meta.get("permission", None)
    allowed_tools = meta.get("allowed-tools", None)

    lines = []

    # 白名单模式（tools / allowed-tools）与 deny 模式互斥
    # 白名单已隐式拒绝所有不在列表中的工具，无需再输出 deny 行
    whitelist_active = False

    # 白名单模式（tools 字段）
    if tools:
        if isinstance(tools, str):
            # "Read, Glob, Grep, Bash" → ["Read", "Glob", "Grep", "Bash"]
            allowed_list = [t.strip() for t in tools.split(",") if t.strip() and tool_names.ToolNameMapper.is_known(t.strip())]
        elif isinstance(tools, list):
            allowed_list = [str(t) for t in tools if tool_names.ToolNameMapper.is_known(t)]
        elif isinstance(tools, dict):
            allowed_list = [str(k) for k, v in tools.items() if v and tool_names.ToolNameMapper.is_known(k)]
        else:
            allowed_list = []
        if allowed_list:
            mapped = [tool_names.ToolNameMapper.to_native(t) for t in allowed_list]
            lines.append(f"[工具限制] 仅允许以下工具: {', '.join(mapped)}")
            whitelist_active = True

    # 白名单模式（allowed-tools，来自 Claude Code 等插件格式）
    if allowed_tools and isinstance(allowed_tools, list):
        known = [str(t) for t in allowed_tools if tool_names.ToolNameMapper.is_known(t)]
        if known:
            mapped = [tool_names.ToolNameMapper.to_native(t) for t in known]
            lines.append(f"[工具限制] 仅允许以下工具: {', '.join(mapped)}")
            whitelist_active = True

    # deny 模式（仅当没有白名单时才有意义）
    if permission and isinstance(permission, dict) and not whitelist_active:
        denied = [k for k, v in permission.items() if v == "deny"]
        if denied:
            if "*" in denied:
                # 通配符 deny = "除显式 allow 外全部禁用"，转为白名单语义输出
                # （与 PermissionResolver 通配符兜底语义一致，避免把字面 "*" 当工具名输出）
                allowed = [k for k, v in permission.items() if v != "deny"]
                if allowed:
                    mapped = [tool_names.ToolNameMapper.to_native(t) for t in allowed]
                    lines.append(f"[工具限制] 仅允许以下工具: {', '.join(mapped)}")
                else:
                    lines.append("[工具限制] 已禁用: 全部工具")
            else:
                mapped_denied = [tool_names.ToolNameMapper.to_native(d) for d in denied]
                lines.append(f"[工具限制] 已禁用: {', '.join(mapped_denied)}")

    # 返回：空时返回空字符串（与 agent.py 保持一致，空字符串拼接不产生多余换行）
    return ("\n".join(lines) + "\n\n") if lines else ""


def _register_one_agent_command(cmd_mgr: CommandManager, md_file) -> Optional[dict]:
    """注册单个智能体命令文件（供全量枚举与细项级精准启用复用）

    Returns:
        注册元数据 dict（供缓存）；跳过/失败返回 None
    """
    try:
        definition = _read_definition(md_file)
        if definition is None:
            return None
        meta, prompt = definition
        agent = {
            "name": md_file.stem,
            "description": meta.get("description", ""),
            "prompt_text": prompt,
            "source": _plugin_name_of_md(md_file),
        }
        cmd_mgr.register(command_type=CommandType.AGENT, parameters=agent_params_shared(), from_agent_file=True, **agent)
        return agent
    except Exception as e:
        logger.warning(f"[BuiltinCommands] Failed to register agent command from {md_file}: {e}")
        return None


def agent_params_shared() -> list:
    """所有智能体命令共享的参数定义（单条注册与全量枚举共用）"""
    return [
        CommandParameter("--subagent", "启动子代理任务（触发 detail 模式）", required=False),
        CommandParameter("--with-context", "传递当前会话历史给子代理", required=False),
        CommandParameter(
            "--model=", "覆盖模型/供应商，支持: 模型名 / 供应商名 / 供应商:模型名", param_type="value", required=False
        ),
        CommandParameter("<task-desc>", "子代理任务描述", param_type="positional", required=False),
    ]


def _register_builtin_agents_as_commands(cmd_mgr: CommandManager, agent_files: list[Path] | None = None) -> List[dict]:
    """从插件管理器收集已启用的智能体并注册为命令。

    Returns:
        已注册的智能体元数据列表，供缓存使用
    """
    if agent_files is None:
        agent_files = _enabled_agent_files(_get_agent_files())
    registered: List[dict] = []
    if not agent_files:
        logger.warning("[BuiltinCommands] No agent files found from any source")
        return registered

    for md_file in agent_files:
        meta = _register_one_agent_command(cmd_mgr, md_file)
        if meta:
            registered.append(meta)

    return registered


# ============================================================
# 导出
# ============================================================

__all__ = [
    "register_all_commands",
    "FunctionCommandHandlers",
]
