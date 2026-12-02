# -*- coding: utf-8 -*-
"""
内置命令注册

从 app/commands/ 目录动态加载命令文件，替代原来的硬编码方式。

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
    from app.core.commands.builtin_commands import register_all_commands
    register_all_commands()

对于 function 类型命令的执行，由 main_widget.py 调用 FunctionCommandHandlers.get(name) 获取处理器。
"""

import json
import time
from hashlib import md5
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import yaml
from loguru import logger

from app.core.infra import window_registry
from app.core.commands.command_manager import CommandManager, CommandParameter, CommandType
from app.tools.tool_name_mapper import ToolNameMapper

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

# 上一次成功重载时的源文件签名（(path, mtime) 列表的 md5）。
# 仅供 reload_all_commands(only_if_changed=True) 的“没变就不重扫”短路用；
# None 表示本进程还没成功扫过一次。
_last_source_key: Optional[str] = None


def _get_cache_dir() -> Path:
    """获取缓存目录"""
    from app.utils.utils import get_app_data_dir

    cache_dir = get_app_data_dir() / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _get_cache_file() -> Path:
    return _get_cache_dir() / "commands_cache.json"


def _collect_all_source_files() -> List[Tuple[str, float]]:
    """收集所有命令和智能体文件的 (绝对路径, mtime) 列表

    用于生成 cache_key：任一文件变更即触发重新解析。
    """
    files: List[Tuple[str, float]] = []
    seen: set = set()

    for src in _get_command_sources():
        abspath = str(src.resolve())
        if abspath not in seen:
            seen.add(abspath)
            try:
                mtime = src.stat().st_mtime
            except OSError:
                mtime = 0
            files.append((abspath, mtime))

    for src in _get_agent_files():
        abspath = str(src.resolve())
        if abspath not in seen:
            seen.add(abspath)
            try:
                mtime = src.stat().st_mtime
            except OSError:
                mtime = 0
            files.append((abspath, mtime))

    files.sort(key=lambda x: x[0])  # 稳定排序保证一致性
    return files


def _compute_cache_key(files: List[Tuple[str, float]]) -> str:
    """根据文件路径和修改时间计算缓存 key"""
    h = md5()
    h.update(str(_CACHE_VERSION).encode())
    for path, mtime in files:
        h.update(f"{path}:{mtime}\n".encode())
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
        if data.get("cache_key") == key:
            return data
    except (json.JSONDecodeError, OSError):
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
    """将 CommandParameter 列表序列化为可 JSON 序列化的 dict 列表"""
    result = []
    for p in params:
        if hasattr(p, "name"):
            result.append(
                {
                    "name": p.name,
                    "description": getattr(p, "description", ""),
                    "param_type": getattr(p, "param_type", "flag"),
                    "required": getattr(p, "required", False),
                    "mutex_group": getattr(p, "mutex_group", ""),
                    "value_options": list(getattr(p, "value_options", []) or []),
                }
            )
        elif isinstance(p, dict):
            result.append(
                {
                    "name": p.get("name", ""),
                    "description": p.get("description", ""),
                    "param_type": p.get("param_type", "flag"),
                    "required": p.get("required", False),
                    "mutex_group": p.get("mutex_group", ""),
                    "value_options": list(p.get("value_options", []) or []),
                }
            )
        else:
            result.append(
                {
                    "name": str(p),
                    "description": "",
                    "param_type": "flag",
                    "required": False,
                    "mutex_group": "",
                    "value_options": [],
                }
            )
    return result


def _deserialize_params(params: list) -> list:
    """从 JSON 反序列化 CommandParameter 列表"""
    result = []
    for p in params:
        result.append(
            CommandParameter(
                name=p.get("name", ""),
                description=p.get("description", ""),
                param_type=p.get("param_type", "flag"),
                required=p.get("required", False),
                mutex_group=p.get("mutex_group", ""),
                value_options=p.get("value_options", []),
            )
        )
    return result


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


def _register_from_cached_agents(cmd_mgr: CommandManager, cached_agents: list) -> int:
    """从缓存数据注册智能体命令，返回注册数"""
    # D10 细项过滤：缓存条目是「注册时刻」的快照，细项停用不 touch 文件、
    # 不 bump 缓存版本 → 重启缓存命中会把已停用的 /agent 命令复活。
    # 注册前按缓存自带的 source 复核禁用集（与实时解析路径对齐）。
    from app.plugins.loaders.runtime_component_loader import _is_item_enabled

    agent_params = [
        CommandParameter("--subagent", "启动子智能体任务（触发 detail 模式）", required=False),
        CommandParameter("--with-context", "传递当前会话历史给子智能体", required=False),
        CommandParameter(
            "--model=", "覆盖模型/服务商，支持: 模型名 / 服务商名 / 服务商:模型名", param_type="value", required=False
        ),
        CommandParameter("<task-desc>", "子智能体任务描述", param_type="positional", required=False),
    ]
    count = 0
    for ag in cached_agents:
        source = ag.get("source", "")
        if source.startswith("plugin:"):
            try:
                if not _is_item_enabled(source[len("plugin:") :], "agents", ag["name"]):
                    logger.debug(f"[BuiltinCommands] Skip disabled agent command from cache: /{ag['name']}")
                    continue
            except Exception as e:
                logger.warning(f"[BuiltinCommands] 缓存注册细项检查失败，默认注册 /{ag['name']}: {e}")
        cmd_mgr.register(
            name=ag["name"],
            command_type=CommandType.AGENT,
            description=ag.get("description", ""),
            prompt_text=ag.get("prompt_text", ""),
            parameters=agent_params,
            source=source,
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


def _parse_raw_params_to_command_params(raw: any, mutex_groups: dict = None) -> list:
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


def _load_command_file(file_path: Path) -> Optional[Dict[str, Any]]:
    """加载单个命令文件"""
    try:
        content = file_path.read_text(encoding="utf-8")

        if not content.startswith("---"):
            return None

        # 按行分割 frontmatter，只认「行首的 ---」
        # ⚠️ content.split("---", 2) 会误匹配 markdown 表格中的 |---|
        lines = content.splitlines()
        if len(lines) < 2 or lines[0].strip() != "---":
            return None
        close_idx = None
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                close_idx = i
                break
        if close_idx is None:
            return None

        frontmatter = "\n".join(lines[1:close_idx])
        body = "\n".join(lines[close_idx + 1 :]).strip()

        meta = yaml.safe_load(frontmatter)
        if not meta:
            return None

        # 生成工具限制说明（有 tools/permission 限制时追加到提示词第一行）
        restriction_text = _generate_tool_restriction_text(meta)
        enhanced_body = restriction_text + body if restriction_text else body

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


def register_all_commands():
    """注册所有内置命令：动态加载 app/commands/ 目录 + agents 目录智能体

    支持缓存加速：首次启动时解析所有 .md 文件并缓存结果，
    后续启动若文件未变更则直接加载缓存，避免重复 YAML 解析和文件 IO。
    """
    global _registered
    if _registered:
        return

    cmd_mgr = CommandManager.get_instance()

    # 首次注册前清空（确保干净状态）
    for name in list(cmd_mgr.get_command_names()):
        cmd_mgr.unregister(name)

    # ---- 尝试从缓存加载 ----
    source_files = _collect_all_source_files()
    cache_key = _compute_cache_key(source_files)
    cached = _try_load_cache(cache_key)

    if cached is not None:
        # 缓存命中：直接注册，跳过文件解析
        cmd_count = _register_from_cached_commands(cmd_mgr, cached.get("commands", []))
        agent_count = _register_from_cached_agents(cmd_mgr, cached.get("agents", []))
        logger.info(f"[BuiltinCommands] 缓存命中，注册 {cmd_count} 命令 + {agent_count} 智能体")
        # 🛡️ 防御：缓存返回 0 命令时忽略缓存（如 PluginManager 未初始化时写入的空缓存）
        # 重新走完整解析路径以重建正确的缓存
        if cmd_count == 0 and agent_count == 0:
            logger.warning("[BuiltinCommands] 缓存包含 0 命令/0 智能体，忽略缓存，重新解析")
            # 先清掉刚刚注册的 0 条命令
            for name in list(cmd_mgr.get_command_names()):
                cmd_mgr.unregister(name)
        else:
            # 🛡️ 恢复 UI 插件命令（register_all_commands 清空了所有命令）
            try:
                from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

                UIPluginRegistry.get_instance().re_register_all_commands()
            except Exception:
                pass
            _registered = True
            return

    # ---- 缓存未命中：逐文件解析 ----
    t0 = time.perf_counter()
    commands = _load_commands_from_plugins(cmd_mgr)
    agents = _register_builtin_agents_as_commands(cmd_mgr)
    elapsed = time.perf_counter() - t0

    logger.info(f"[BuiltinCommands] 解析注册完成: {len(commands)} 命令 + {len(agents)} 智能体 ({elapsed * 1000:.0f}ms)")

    # ---- 写回缓存 ----
    serialized_commands = []
    for cmd in commands:
        serialized_commands.append(
            {
                "name": cmd["name"],
                "type": cmd["type"],
                "description": cmd.get("description", ""),
                "argument_hint": cmd.get("argument_hint", ""),
                "prompt_text": cmd.get("prompt_text", ""),
                "parameters": _serialize_params(cmd.get("parameters", [])),
                "shortcut": cmd.get("shortcut", ""),
                "prompt_sections": cmd.get("prompt_sections", {}),
                "source": cmd.get("source", ""),
            }
        )
    serialized_agents = []
    for ag in agents:
        serialized_agents.append(
            {
                "name": ag["name"],
                "description": ag.get("description", ""),
                "prompt_text": ag.get("prompt_text", ""),
                "source": ag.get("source", ""),
            }
        )
    _save_cache(cache_key, serialized_commands, serialized_agents)

    # 🛡️ 恢复 UI 插件命令
    try:
        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        UIPluginRegistry.get_instance().re_register_all_commands()
    except Exception:
        pass

    _registered = True


# 重载防抖：500ms 内重复调用跳过（避免前端手动触发 + 后端 watcher 重复加载）
_last_reload_time: float = 0.0
_RELOAD_DEBOUNCE_MS: float = 500.0


def reload_all_commands(only_if_changed: bool = False) -> bool:
    """强制重新加载所有内置命令（重置 _registered 标志，用于运行时重载）

    内置 500ms 防抖：短时间内重复调用跳过，避免 shortcut-manager 手动触发
    与 backend watcher 异步热更新叠加导致重复加载。

    Args:
        only_if_changed: True 时，若命令/智能体源文件签名（路径+mtime）与上次
            成功重载时一致，直接返回 False 不重扫。用于「加载历史会话」这类
            与命令定义无关的路径——那里每次切会话都全量重解析 60+ .md + 写缓存，
            实测 30~150ms 白花在主线程。插件装载/热重载路径必须保持默认 False。

    Returns:
        True = 真的重载了；False = 防抖/签名未变/无源文件而跳过。
    """
    global _registered, _last_reload_time, _last_source_key

    now = time.time() * 1000
    if now - _last_reload_time < _RELOAD_DEBOUNCE_MS:
        logger.debug(f"[BuiltinCommands] 防抖跳过 reload_all_commands（距上次 {(now - _last_reload_time):.0f}ms）")
        return False
    _last_reload_time = now

    _registered = False

    cmd_mgr = CommandManager.get_instance()

    # 🛡️ 0 条防御（review C4）：源文件为空（如 PluginManager 未初始化、
    # 插件目录暂不可用）时不清空现有命令，避免注册表被清成空。
    # 对齐 register_all_commands 的 0 条防御语义。
    source_files = _collect_all_source_files()
    if not source_files:
        logger.warning("[BuiltinCommands] reload_all_commands: 无命令/智能体源文件，跳过重载")
        _registered = True
        return False

    # 按需短路：源文件（路径+mtime）没变就不重扫（调用方要求“脏了才重载”时）
    cache_key = _compute_cache_key(source_files)
    if only_if_changed and _last_source_key == cache_key:
        logger.debug("[BuiltinCommands] 源文件签名未变，跳过 reload_all_commands")
        _registered = True
        return False

    # 清空旧命令
    for name in list(cmd_mgr.get_command_names()):
        cmd_mgr.unregister(name)

    # 重新注册（重新解析 + 更新缓存）
    t0 = time.perf_counter()
    commands = _load_commands_from_plugins(cmd_mgr)
    agents = _register_builtin_agents_as_commands(cmd_mgr)
    elapsed = time.perf_counter() - t0

    logger.info(f"[BuiltinCommands] Reloaded {len(commands)} commands + {len(agents)} agents ({elapsed * 1000:.0f}ms)")

    serialized_commands = []
    for cmd in commands:
        serialized_commands.append(
            {
                "name": cmd["name"],
                "type": cmd["type"],
                "description": cmd.get("description", ""),
                "argument_hint": cmd.get("argument_hint", ""),
                "prompt_text": cmd.get("prompt_text", ""),
                "parameters": _serialize_params(cmd.get("parameters", [])),
                "shortcut": cmd.get("shortcut", ""),
                "prompt_sections": cmd.get("prompt_sections", {}),
                "source": cmd.get("source", ""),
            }
        )
    serialized_agents = []
    for ag in agents:
        serialized_agents.append(
            {
                "name": ag["name"],
                "description": ag.get("description", ""),
                "prompt_text": ag.get("prompt_text", ""),
                "source": ag.get("source", ""),
            }
        )
    _save_cache(cache_key, serialized_commands, serialized_agents)

    # 🛡️ 恢复 UI 插件命令（reload 会清空所有命令，UI 插件使用独立注册表）
    try:
        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        UIPluginRegistry.get_instance().re_register_all_commands()
    except (ImportError, Exception):
        pass

    _registered = True

    # 记下本次成功的源文件签名，供 only_if_changed 下次短路判定
    _last_source_key = cache_key

    # ── 快捷键绑定同步 ──────────────────────────────────
    # reload 会重新注册命令定义（含 shortcut），但 Qt 的 QShortcut 绑定未自动更新。
    # 旧 QShortcut 仍绑定旧按键序列，新按键序列无对应 QShortcut 创建。
    # 此处遍历所有窗口实例，重新注册快捷键绑定，与 _on_plugin_hot_reload 一致。
    _rebind_command_shortcuts()
    return True


def _rebind_command_shortcuts():
    """命令重载后重建全部窗口快捷键绑定 + 全局热键

    抽自 reload_all_commands 尾部，供全量/局部命令重载共用：
    - reload_all_commands（命令定义含 shortcut 变更时）
    - reload_agent_commands（agent 命令删除/更新后，保证移除残留快捷键绑定）
    """
    # 无 GUI 进程（测试/headless）守卫：TrayManager.get_instance() 会构造
    # QSystemTrayIcon，无 QApplication 时是 **native crash**（C 层直接崩进程），
    # try/except 拦不住——必须在任何 Qt 对象构造前返回。
    from PyQt5.QtWidgets import QApplication

    if QApplication.instance() is None:
        logger.debug("[Commands] 无 QApplication（headless 环境），跳过快捷键重绑定")
        return
    try:
        from app.main_widget import OpenAIChatToolWindow

        # ⚠️ 不能只 clear() 去重缓存：那只丢 Python 引用，QShortcut 的 Qt 父对象是
        # 顶层窗口，C++ 对象仍留在 QShortcutMap 中；重新注册即产生同键序列多套
        # QShortcut → Qt 判 ambiguous → activated() 永不触发 → 命令快捷键全灭。
        OpenAIChatToolWindow._destroy_all_command_shortcuts()

        for win in window_registry.alive_window_instances():
            if win._is_destroyed:
                continue
            try:
                win._register_command_shortcuts(force=True)
            except (RuntimeError, AttributeError):
                pass
    except Exception:
        pass
    # toggle-window 等全局热键可能被用户插件覆盖，也要同步更新
    try:
        from app.tray_manager import TrayManager

        tray = TrayManager.get_instance()
        tray._setup_global_hotkey()
    except Exception:
        pass


def reload_agent_commands() -> int:
    """只重新注册 agent 命令（不清空其他命令）

    与 reload_all_commands 的区别：
    - 不清空 CommandManager 中已有的 function/prompt 等其他类型命令
    - 只移除并重新注册 AGENT 类型命令（agent 源文件即 /agent_name 命令）

    用于插件 agents 目录变更后的局部重载：保证新增 agent 的 /xxx 命令立即可用，
    同时不影响其他插件的命令。

    Returns:
        已注册的 agent 命令数量
    """
    cmd_mgr = CommandManager.get_instance()

    # 1. 只移除 AGENT 类型的命令（其余类型原样保留）
    for name in list(cmd_mgr._commands.keys()):
        entries = cmd_mgr._commands[name]
        entries.pop(CommandType.AGENT, None)
        if not entries:
            del cmd_mgr._commands[name]

    # 2. 重新注册所有 agent 命令（覆盖/更新，含新增）
    t0 = time.perf_counter()
    agents = _register_builtin_agents_as_commands(cmd_mgr)
    elapsed = time.perf_counter() - t0
    logger.info(f"[BuiltinCommands] Reloaded {len(agents)} agent commands ({elapsed * 1000:.0f}ms)")

    # 3. 重建快捷键绑定（agent 命令删除后旧 QShortcut 需移除；无 agent 时无副作用）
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
    if not enabled:
        removed = cmd_mgr.unregister_typed(agent_name, CommandType.AGENT)
        logger.debug(f"[BuiltinCommands] Unregistered agent command: /{agent_name}")
        return removed

    # 启用方向：细项状态复核（组件级停用时明确拒绝，不靠调用方保证）
    try:
        from app.plugins.loaders.runtime_component_loader import _is_item_enabled

        if not _is_item_enabled(plugin_name, "agents", agent_name):
            logger.debug(f"[BuiltinCommands] /{agent_name} 细项仍处停用态，跳过注册")
            return False
    except Exception as e:
        logger.warning(f"[BuiltinCommands] 细项启停检查失败，默认注册 /{agent_name}: {e}")

    for md_file in _get_agent_files():
        if md_file.stem != agent_name:
            continue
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
    cmd_mgr = CommandManager.get_instance()
    source = f"plugin:{plugin_name}"

    # 1. 只摘该 source 的条目（同名其他来源保留）
    removed = cmd_mgr.unregister_source(source)
    if removed:
        logger.info(f"[BuiltinCommands] 精准卸载插件命令 {sorted(removed)} ({plugin_name})")

    # 2. 只扫该插件的命令文件重注册
    from app.plugins.managers.plugin_manager import PluginManager

    pm = PluginManager.get_instance()
    cmd_files = pm.get_command_files_for_plugin(plugin_name) if pm.is_initialized() else []
    count = 0
    for md_file in cmd_files:
        cmd = _load_command_file(md_file)
        if cmd:
            cmd_mgr.register(
                name=cmd["name"],
                command_type=_parse_command_type(cmd["type"]),
                description=cmd["description"],
                argument_hint=cmd["argument_hint"],
                prompt_text=cmd["prompt_text"],
                parameters=cmd.get("parameters", []),
                shortcut=cmd.get("shortcut", ""),
                prompt_sections=cmd.get("prompt_sections", {}),
                source=source,
            )
            count += 1

    # 3. 局部重载也需同步快捷键（该插件命令的 shortcut 增删）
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
    from app.plugins.managers.plugin_manager import PluginManager

    pm = PluginManager.get_instance()
    if pm.is_initialized():
        cmd_files = pm.get_command_files()
        if cmd_files:
            return cmd_files
    logger.warning("[BuiltinCommands] PluginManager not available, no commands loaded")
    return []


def _get_agent_files() -> list:
    """获取智能体文件列表"""
    from app.plugins.managers.plugin_manager import PluginManager

    pm = PluginManager.get_instance()
    if pm.is_initialized():
        agent_files = pm.get_agent_files()
        if agent_files:
            return agent_files
    logger.warning("[BuiltinCommands] PluginManager not available, no agents loaded")
    return []


def _load_commands_from_plugins(cmd_mgr: CommandManager) -> list:
    """加载所有命令文件到 CommandManager"""
    cmd_files = _get_command_sources()
    commands = []
    for md_file in cmd_files:
        cmd = _load_command_file(md_file)
        if cmd:
            source = _plugin_name_of_md(md_file)
            cmd_mgr.register(
                name=cmd["name"],
                command_type=_parse_command_type(cmd["type"]),
                description=cmd["description"],
                argument_hint=cmd["argument_hint"],
                prompt_text=cmd["prompt_text"],
                parameters=cmd.get("parameters", []),
                shortcut=cmd.get("shortcut", ""),
                prompt_sections=cmd.get("prompt_sections", {}),
                source=source,
            )
            # source 注入元数据 dict：缓存序列化从 dict 取值，不注入则落盘恒空
            cmd["source"] = source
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
            allowed_list = [t.strip() for t in tools.split(",") if t.strip() and ToolNameMapper.is_known(t.strip())]
        elif isinstance(tools, list):
            allowed_list = [str(t) for t in tools if ToolNameMapper.is_known(t)]
        elif isinstance(tools, dict):
            allowed_list = [str(k) for k, v in tools.items() if v and ToolNameMapper.is_known(k)]
        else:
            allowed_list = []
        if allowed_list:
            mapped = [ToolNameMapper.to_native(t) for t in allowed_list]
            lines.append(f"[工具限制] 仅允许以下工具: {', '.join(mapped)}")
            whitelist_active = True

    # 白名单模式（allowed-tools，来自 Claude Code 等插件格式）
    if allowed_tools and isinstance(allowed_tools, list):
        known = [str(t) for t in allowed_tools if ToolNameMapper.is_known(t)]
        if known:
            mapped = [ToolNameMapper.to_native(t) for t in known]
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
                    mapped = [ToolNameMapper.to_native(t) for t in allowed]
                    lines.append(f"[工具限制] 仅允许以下工具: {', '.join(mapped)}")
                else:
                    lines.append("[工具限制] 已禁用: 全部工具")
            else:
                mapped_denied = [ToolNameMapper.to_native(d) for d in denied]
                lines.append(f"[工具限制] 已禁用: {', '.join(mapped_denied)}")

    # 返回：空时返回空字符串（与 agent.py 保持一致，空字符串拼接不产生多余换行）
    return ("\n".join(lines) + "\n\n") if lines else ""


def _register_one_agent_command(cmd_mgr: CommandManager, md_file) -> Optional[dict]:
    """注册单个智能体命令文件（供全量枚举与细项级精准启用复用）

    Returns:
        注册元数据 dict（供缓存）；跳过/失败返回 None
    """
    try:
        content = md_file.read_text(encoding="utf-8")
        if not content.startswith("---"):
            return None

        # 按行分割 frontmatter，只认「行首的 ---」
        lines = content.splitlines()
        if len(lines) < 2 or lines[0].strip() != "---":
            return None
        close_idx = None
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                close_idx = i
                break
        if close_idx is None:
            return None

        frontmatter = "\n".join(lines[1:close_idx])
        body = "\n".join(lines[close_idx + 1 :]).strip()

        try:
            meta = yaml.safe_load(frontmatter)
        except Exception as e:
            logger.warning(f"[BuiltinCommands] YAML parse failed for {md_file}: {e}")
            return None
        if not meta:
            return None

        description = meta.get("description", "")

        # 有工具限制时，在提示词第一行追加限制说明
        restriction_text = _generate_tool_restriction_text(meta)
        enhanced_body = restriction_text + body if restriction_text else body

        cmd_mgr.register(
            name=md_file.stem,
            command_type=CommandType.AGENT,
            description=description,
            prompt_text=enhanced_body,
            parameters=agent_params_shared(),
            source=_plugin_name_of_md(md_file),
        )
        logger.debug(
            f"[BuiltinCommands] Registered agent command: /{md_file.stem}"
            f"{' (with tool restrictions)' if restriction_text else ''}"
        )
        return {
            "name": md_file.stem,
            "description": description,
            "prompt_text": enhanced_body,
            # source 必须随行进缓存：否则重启走缓存路径后 agent 命令
            # source 恒空，unregister_source("plugin:x") 清不到它们
            "source": _plugin_name_of_md(md_file),
        }

    except Exception as e:
        logger.warning(f"[BuiltinCommands] Failed to register agent command from {md_file}: {e}")
        return None


def agent_params_shared() -> list:
    """所有智能体命令共享的参数定义（单条注册与全量枚举共用）"""
    return [
        CommandParameter("--subagent", "启动子智能体任务（触发 detail 模式）", required=False),
        CommandParameter("--with-context", "传递当前会话历史给子智能体", required=False),
        CommandParameter(
            "--model=", "覆盖模型/服务商，支持: 模型名 / 服务商名 / 服务商:模型名", param_type="value", required=False
        ),
        CommandParameter("<task-desc>", "子智能体任务描述", param_type="positional", required=False),
    ]


def _register_builtin_agents_as_commands(cmd_mgr: CommandManager) -> List[dict]:
    """加载智能体命令：优先 PluginManager 路径，回退到 app/agents/

    Returns:
        已注册的智能体元数据列表，供缓存使用
    """
    agent_files = _get_agent_files()
    registered: List[dict] = []
    if not agent_files:
        logger.warning("[BuiltinCommands] No agent files found from any source")
        return registered

    # 所有智能体命令共享的参数定义
    # D10 细项过滤：被单独停用的智能体不注册命令（与 AgentManager 注册期
    # 过滤对齐），否则 /agent-name 还能调起已停用的智能体
    from app.plugins.loaders.runtime_component_loader import _is_item_enabled

    for md_file in agent_files:
        source = _plugin_name_of_md(md_file)
        if source.startswith("plugin:"):
            try:
                if not _is_item_enabled(source[len("plugin:") :], "agents", md_file.stem):
                    logger.debug(f"[BuiltinCommands] Skip disabled agent command: /{md_file.stem}")
                    continue
            except Exception as e:
                logger.warning(f"[BuiltinCommands] 细项启停检查失败，默认注册 /{md_file.stem}: {e}")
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
