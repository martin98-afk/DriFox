# -*- coding: utf-8 -*-
"""
内置命令管理器

管理三类内置命令：
1. 函数型命令（FUNCTION）- 选中/发送时执行指定函数
2. 提示词替换命令（PROMPT）- 选中/发送时将命令替换为指定提示词文本，然后继续发送
3. 智能体命令（AGENT/SUBAGENT）- 选中/发送时替换为智能体提示词，或通过 --subagent 启动子智能体

使用方式：
    from plugins.session_backend.core.commands.command_manager import CommandManager, CommandType
    
    manager = CommandManager.get_instance()
    manager.register("new", CommandType.FUNCTION, description="新建会话")
    manager.register("init", CommandType.PROMPT, description="项目笔记初始化",
                     prompt_text="请分析此代码库...")

# 获取所有命令（供 CommandCard 显示）
    commands = manager.get_all_commands()

# 在发送前拦截
    result = manager.execute(text)
    if result is not None:
        match result.type:
            case CommandType.FUNCTION:
                handler_map[result.command_name]()
                return  # 已处理，不发送给 AI
            case CommandType.PROMPT | CommandType.AGENT:
                # 用替换文本继续发送
                text = result.replacement
"""
import re
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Dict, List, Optional, Set


class CommandNeedDegrade(Exception):
    """handler 抛出此异常表示需要降级到 prompt 层；分发器自动捕获。

    业务降级语义：命令处理器在执行过程中识别到"无法继续正常执行"的状态
    （如团队模板加载时存在缺失成员），主动抛出本异常，由 `_execute_command`
    统一捕获并转走 `prompt_sections` 注入流程（select_prompt 按参数匹配段），
    避免在 UI 层硬编码参数名判断。
    """

    def __init__(self, command_name: str, remainder: str = "", degrade_section: str = ""):
        self.command_name = command_name
        self.remainder = remainder
        self.degrade_section = degrade_section
        super().__init__(f"Command {command_name} needs degrade to {degrade_section}")


@dataclass
class CommandParameter:
    """命令参数定义（用于 detail 模式交互式参数列表）"""
    name: str                # 显示名称，如 "--with-context", "--model="
    description: str = ""    # 说明文字
    param_type: str = "flag" # "flag" | "value" | "positional"
    required: bool = False   # 是否必填（选填参数在 UI 上显示为灰色/标记）
    value_options: list = field(default_factory=list)  # value 类型的可选值列表（硬编码）
    mutex_group: str = ""    # 互斥组名，同组参数只能选其一（空字符串表示不参与互斥）


class CommandType(Enum):
    """命令类型枚举"""
    FUNCTION = auto()   # 函数型命令：执行指定函数
    PROMPT = auto()     # 提示词替换命令：替换为提示词后继续发送
    AGENT = auto()      # 智能体命令：替换为智能体提示词后继续发送
    SUBAGENT = auto()   # 子智能体命令：智能体命令 + --subagent 参数，启动子智能体任务


_DISPLAY_TYPES = {
    CommandType.FUNCTION: "command",
    CommandType.PROMPT: "prompt",
    CommandType.AGENT: "agent",
    CommandType.SUBAGENT: "agent",
}


@dataclass
class CommandResult:
    """命令执行结果"""
    type: CommandType            # 命令类型
    command_name: str = ""       # 匹配到的命令名
    replacement: str = ""        # 提示词替换文本（仅 PROMPT/AGENT 命令）
    subagent_task: str = ""      # 子智能体任务描述（仅 SUBAGENT 命令）
    subagent_with_context: bool = False  # --with-context 是否传递主智能体上下文
    subagent_model_value: str = ""      # --model=xxx 原始值（如 "OpenAI:gpt-4o"）
    remainder: str = ""          # 命令后的用户输入（保留部分）


@dataclass
class CommandDefinition:
    """单个命令的定义"""
    name: str
    type: CommandType            # 命令类型枚举
    description: str = ""
    argument_hint: str = ""      # 参数提示（显示在命令卡片 detail 模式）
    prompt_text: str = ""        # PROMPT/AGENT 命令使用
    parameters: List[CommandParameter] = field(default_factory=list)  # 可交互参数列表
    shortcut: str = ""           # 快捷键，如 "Ctrl+Shift+B"
    prompt_sections: Dict[str, str] = field(default_factory=dict)  # 参数→提示词分段映射（按需加载）
    source: str = ""              # 归属来源：""=主程序内置；"plugin:<name>"=插件提供（按来源精准卸载用）
    from_agent_file: bool = False  # agents/ 来源。commands/ 中 type: agent 仍归命令目录重载。

    def to_display_dict(self) -> Dict[str, str]:
        """返回供 CommandCard 显示用的字典"""
        display_type = _DISPLAY_TYPES.get(self.type, "command")
        result = {
            "name": self.name,
            "description": self.description,
            "type": display_type,
        }
        if self.shortcut:
            result["shortcut"] = self.shortcut
        return result


def _pick_first_entry(entries: Dict[CommandType, "CommandDefinition"]) -> "CommandDefinition":
    """按优先级 AGENT > PROMPT > FUNCTION 从 entries 中选一个，兜底取第一个"""
    for t in (CommandType.AGENT, CommandType.PROMPT, CommandType.FUNCTION):
        if t in entries:
            return entries[t]
    # 兜底：取第一个注册的类型
    return next(iter(entries.values()))


# 同一参数边界供编辑提示、分段选择和执行使用。允许输入时尚未闭合的引号。
_OPTION = re.compile(r"""(?<!\S)(--[\w-]+)(?:=("[^"]*"?|'[^']*'?|\S*))?(?!\S)""")


def _option_value(raw: str) -> str:
    if raw.startswith(("'", '"')):
        return raw[1:].removesuffix(raw[0])
    return raw.rstrip("'\"")


def _command_remainder(text: str) -> str:
    text = text.strip()
    separator = re.search(r"\s", text)
    return text[separator.end() :] if separator else ""


class CommandManager:
    """
    内置命令管理器（单例）

    负责命令的注册、查询和解析执行。
    不持有 UI 方法引用，执行时由调用方提供 handler 映射。
    """

    _instance: Optional["CommandManager"] = None

    @classmethod
    def get_instance(cls) -> "CommandManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls):
        """重置单例（主要用于测试）"""
        cls._instance = None

    def __init__(self):
        # 按 (名称 → {类型 → 定义}) 组织，同名不同类型可共存
        self._commands: Dict[str, Dict[CommandType, CommandDefinition]] = {}

    # ---- 注册 / 注销 ----

    def register(
        self,
        name: str,
        command_type: CommandType,
        description: str = "",
        argument_hint: str = "",
        prompt_text: str = "",
        parameters: Optional[List[CommandParameter]] = None,
        shortcut: str = "",
        prompt_sections: Optional[Dict[str, str]] = None,
        source: str = "",
        *,
        from_agent_file: bool = False,
    ):
        """注册一个内置命令

        Args:
            name: 命令名（不含 /）
            command_type: CommandType 枚举
            description: 描述文本（显示在命令卡片中）
            argument_hint: 参数提示（如 "<system-dir> | --portfolio <parent-dir>"）
            prompt_text: PROMPT/AGENT 命令使用，替换后的提示词文本
            parameters: 可交互参数列表（用于 detail 模式参数补全）
            shortcut: 快捷键，如 "Ctrl+Shift+B"
            prompt_sections: 参数→提示词分段映射（用于按需加载，如 {"--create=": "提示词模板", "common": "通用提示词"}）
            from_agent_file: 是否来自 agents/ 目录，决定单目录重载时的清理范围。
            source: 归属来源（""=内置，"plugin:<name>"=插件提供）。同名覆盖时
                **不**沿用旧值——热重载场景旧 source 会让新条目查不到归属。

        同源同类型的快捷键更新保留原参数和提示词。不同插件同名时不混用两份定义。
        这确保用户通过 ShortcutManager 分配自定义快捷键时不会丢失原始的 parameters/argument_hint。
        """
        existing = self._commands.get(name, {}).get(command_type)
        if existing and (not source or existing.source == source):
            if not parameters:
                parameters = existing.parameters
            if not argument_hint:
                argument_hint = existing.argument_hint
            if not prompt_text:
                prompt_text = existing.prompt_text
            if not prompt_sections:
                prompt_sections = existing.prompt_sections

        if name not in self._commands:
            self._commands[name] = {}
        self._commands[name][command_type] = CommandDefinition(
            name=name,
            type=command_type,
            description=description,
            argument_hint=argument_hint,
            prompt_text=prompt_text,
            parameters=parameters or [],
            shortcut=shortcut,
            prompt_sections=prompt_sections or {},
            source=source,
            from_agent_file=from_agent_file,
        )

    def unregister(self, name: str):
        """取消注册一个命令（移除该名称下的所有类型）"""
        self._commands.pop(name, None)

    def unregister_typed(
        self, name: str, command_type, *, source: str | None = None, agent_files_only: bool = False
    ) -> bool:
        """取消注册指定名称+类型的命令（同名其他类型/来源保留）

        细项级停用智能体时精准摘 /agent 命令用：unregister 粒度太粗，
        会连同名其他类型的命令一起删。

        Returns:
            是否确有该类型条目被移除
        """
        entries = self._commands.get(name)
        if not entries or command_type not in entries:
            return False
        command = entries[command_type]
        if (source is not None and command.source != source) or (agent_files_only and not command.from_agent_file):
            return False
        del entries[command_type]
        if not entries:
            del self._commands[name]
        return True

    def names_by_source(self, source: str) -> List[str]:
        """返回指定 source 注册的全部命令名（按名称去重，稳定顺序）

        用于插件热重载的精准清理：只摘该来源的条目，不动同名其他来源的
        （如插件命令与内置命令同名时，删插件不应顺手删掉内置那条）。
        """
        names: List[str] = []
        for name, entries in self._commands.items():
            if any(cmd.source == source for cmd in entries.values()):
                names.append(name)
        return names

    def unregister_source(self, source: str, *, keep_agent_files: bool = False) -> List[str]:
        """取消注册某个 source 的全部命令，返回被移除的命令名列表。

        只删该 source 的类型条目：同名命令还有其他来源时保留剩余条目
        （整个 name 下无条目时才删 name 键）。
        """
        removed: List[str] = []
        for name in self.names_by_source(source):
            entries = self._commands.get(name)
            if entries is None:
                continue
            kept = {
                kind: cmd
                for kind, cmd in entries.items()
                if cmd.source != source or (keep_agent_files and cmd.from_agent_file)
            }
            if len(kept) == len(entries):
                continue
            if kept:
                self._commands[name] = kept
            else:
                self._commands.pop(name, None)
            removed.append(name)
        return removed

    def has_command(self, name: str) -> bool:
        """检查命令是否已注册（任一类型）"""
        entries = self._commands.get(name, {})
        return len(entries) > 0

    def get_command(self, name: str) -> Optional[CommandDefinition]:
        """获取命令定义（同名多类型时返回第一个）"""
        entries = self._commands.get(name, {})
        if not entries:
            return None
        # 返回第一个注册的类型（稳定顺序：按 CommandType 枚举值排序）
        for cmd in entries.values():
            return cmd

    # ---- 查询 ----

    def get_all_commands(self) -> List[Dict[str, str]]:
        """获取所有命令的显示列表（供 CommandCard 使用）

        同名不同类型的命令都会返回（如 /review 命令和 /review 智能体同时存在）。
        """
        result = []
        for entries in self._commands.values():
            for cmd in entries.values():
                result.append(cmd.to_display_dict())
        return result

    def get_command_names(self) -> List[str]:
        """获取所有命令名"""
        return list(self._commands.keys())

    # ---- 解析 ----

    # 显示后缀 → 显示类型映射
    _SUFFIX_TO_TYPE = {
        "-skill": "skill",
        "-prompt": "prompt",
        "-cmd": "command",
        "-agent": "agent",
    }

    @staticmethod
    def parse_suffixed_name(name: str):
        """解析带后缀的命令名，返回 (原始名, 显示类型)

        如 "tdd-skill" → ("tdd", "skill")
        如 "tdd" → ("tdd", None)
        """
        for suffix, dtype in CommandManager._SUFFIX_TO_TYPE.items():
            if name.endswith(suffix) and len(name) > len(suffix):
                return name[:-len(suffix)], dtype
        return name, None

    @staticmethod
    def parse_command_name(text: str) -> Optional[str]:
        """从输入文本中提取命令名（去掉 / 前缀）

        "/new" -> "new"
        "/init some text" -> "init"
        "hello" -> None
        """
        text = text.strip()
        if text.startswith("/"):
            parts = text[1:].split(maxsplit=1)
            return parts[0] if parts else None
        return None

    @staticmethod
    def parse_active_params(text: str) -> Set[str]:
        """提取独立的 --flag 或 --name=，带值参数覆盖同名开关。"""
        result: Set[str] = set()
        if text and "--" in text:
            for match in _OPTION.finditer(text):
                name, value = match.groups()
                if value is not None:
                    result.discard(name)
                    result.add(name + "=")
                elif name + "=" not in result:
                    result.add(name)
        return result

    @staticmethod
    def parse_param_value(text: str, param_name: str) -> Optional[str]:
        """按参数名提取首个值，保留单引号和双引号内的空格。"""
        if text and param_name:
            name = param_name.rstrip("=")
            for match in _OPTION.finditer(text):
                if match[1] == name and match[2]:
                    return _option_value(match[2])
        return None

    def is_known_command_name(self, name: str) -> bool:
        """根据命令名判断是否为内置命令（不含 /，任一类型存在即可）"""
        base_name, suffix_type = self.parse_suffixed_name(name)
        if suffix_type == "skill":
            return False
        return self.has_command(base_name or name)

    # ---- 执行 ----

    # 显示类型 → CommandType 映射（来自 CommandCard 的 display_type）
    _DISPLAY_TYPE_MAP = {
        "command": CommandType.FUNCTION,
        "prompt": CommandType.PROMPT,
        "agent": CommandType.AGENT,
    }

    def execute(self, text: str,
                preferred_display_type: Optional[str] = None) -> Optional[CommandResult]:
        """解析并执行命令

        Args:
            text: 用户输入的完整文本
            preferred_display_type: 可选，来自 CommandCard 的 display_type
                （"command"/"prompt"/"agent"/"skill"），按此类型优先匹配执行

        Returns:
            Optional[CommandResult]:
            - None: 不是内置命令（或指定为 skill 类型）
            - CommandResult(type=FUNCTION): 函数命令，调用方需执行对应 handler
            - CommandResult(type=PROMPT): 提示词替换命令，使用 replacement 作为发送文本
            - CommandResult(type=AGENT): 智能体命令，使用 replacement 作为发送文本
            - CommandResult(type=SUBAGENT): 智能体命令 + --subagent，触发子智能体任务

        同名不同类型同时存在时执行策略：
        1. 如果命令名带后缀（如 "tdd-skill"），提取原始名+目标类型，优先匹配
        2. 如果提供了 preferred_display_type（来自卡片选中），优先匹配该类型
        3. 否则按优先级：AGENT > PROMPT > FUNCTION
           （保持与原有"智能体覆盖命令"行为一致）
        """
        cmd_name = self.parse_command_name(text)
        if not cmd_name:
            return None

        # 解析后缀：如 "tdd-skill" → base="tdd", type="skill"
        base_name, suffix_type = self.parse_suffixed_name(cmd_name)

        # skill 类型不由 CommandManager 处理，返回 None 由主流程走技能替换
        if suffix_type == "skill":
            return None

        # 有后缀时优先使用后缀推断的类型
        if suffix_type:
            preferred_display_type = preferred_display_type or suffix_type
            cmd_name = base_name

        if cmd_name not in self._commands:
            return self._execute_contrib(text, cmd_name)

        entries = self._commands[cmd_name]
        if not entries:
            return None

        # 选取匹配类型：优先卡片选中/后缀推断 → 回落默认优先级
        if preferred_display_type:
            preferred = self._DISPLAY_TYPE_MAP.get(preferred_display_type)
            if preferred and preferred in entries:
                cmd = entries[preferred]
            else:
                cmd = _pick_first_entry(entries)
        else:
            cmd = _pick_first_entry(entries)

        # 提取命令后的用户输入（保留部分）
        remainder = _command_remainder(text)

        if cmd.type == CommandType.FUNCTION:
            return CommandResult(
                type=CommandType.FUNCTION,
                command_name=cmd_name,
                remainder=remainder,
            )

        # PROMPT / AGENT：检查 --subagent 参数
        if cmd.type in (CommandType.AGENT, CommandType.PROMPT) and "--subagent" in remainder:
            subagent_match = next((match for match in _OPTION.finditer(remainder) if match[0] == "--subagent"), None)
            if subagent_match:
                before_subagent = remainder[: subagent_match.start()].rstrip()
                after_subagent = remainder[subagent_match.end() :].lstrip()

                # 解析子智能体 flag：--with-context, --model=xxx
                text_for_task, subagent_with_context, subagent_model_value = (
                    self._parse_subagent_flags(after_subagent)
                )

                if cmd.type == CommandType.AGENT:
                    # AGENT 命令：用自己作为子智能体执行
                    # 找到下一个 -- 参数的位置（从任务描述中分离后续 -- 参数）
                    next_flag_match = re.search(r"(?:^|\s)(--)", text_for_task)
                    if next_flag_match:
                        split_pos = next_flag_match.start(1)
                        subagent_task = text_for_task[:split_pos].strip()
                        remainder_after_subagent = text_for_task[split_pos:].strip()
                    else:
                        subagent_task = text_for_task.strip()
                        remainder_after_subagent = ""

                    # 重新组装 remainder
                    parts = [p for p in (before_subagent, remainder_after_subagent) if p]
                    remainder = " ".join(parts)

                    return CommandResult(
                        type=CommandType.SUBAGENT,
                        command_name=cmd_name,
                        subagent_task=subagent_task,
                        subagent_with_context=subagent_with_context,
                        subagent_model_value=subagent_model_value,
                        remainder=remainder,
                    )
                else:
                    # PROMPT 命令：使用统一任务执行智能体（task-executor）
                    # 合并所有用户参数（--subagent 之前 + 移除 --with-context/--model= 之后）
                    user_params_parts = [p for p in (before_subagent, text_for_task) if p]
                    user_params = " ".join(user_params_parts) if user_params_parts else ""

                    # 构造子智能体任务：命令提示词 + 用户参数
                    task = f"请执行 /{cmd_name} 命令。"
                    task += f"\n\n命令提示词：\n---\n{cmd.prompt_text}\n---"
                    if user_params:
                        task += f"\n\n用户参数：\n{user_params}"

                    return CommandResult(
                        type=CommandType.SUBAGENT,
                        command_name="task-executor",
                        subagent_task=task,
                        subagent_with_context=subagent_with_context,
                        subagent_model_value=subagent_model_value,
                        remainder="",
                    )

        # 正常的 PROMPT / AGENT 提示词替换
        return CommandResult(
            type=cmd.type,  # PROMPT or AGENT
            command_name=cmd_name,
            replacement=cmd.prompt_text,
            remainder=remainder,
        )

    def _execute_contrib(self, text: str, cmd_name: str) -> Optional[CommandResult]:
        """贡献命令回落：注册表有 prompt 型定义时按 PROMPT 语义执行

        贡献定义字段：display_type（仅支持 "prompt"）、prompt_text、description。
        FUNCTION/AGENT 型贡献需注册运行时 handler，暂不支持（P1）。
        """
        try:
            from ...dependencies import contribution_registry

            d = contribution_registry.ContributionRegistry.get_instance().get_command(cmd_name)
        except Exception:
            return None
        if not d:
            return None
        if (d.get("display_type") or "prompt") != "prompt":
            return None
        remainder = _command_remainder(text)
        replacement = str(d.get("prompt_text") or "")
        if remainder:
            replacement = f"{replacement}\n\n用户参数：\n{remainder}"
        return CommandResult(
            type=CommandType.PROMPT,
            command_name=cmd_name,
            remainder=remainder,
            replacement=replacement,
        )

    # ---- 提示词分段装配 ----

    def select_prompt(self, command_name: str, remainder: str) -> Optional[str]:
        """根据参数从 body 中过滤出匹配的段落，返回精简后的提示词

        工作方式：
        - prompt_sections 定义参数→标记 ID 的映射
          - 扁平映射：{--list: "list", --all: "all"}
          - 嵌套枚举映射：{--language=: {python: "lang-python", rust: "lang-rust"}}
            此时从 remainder 中提取 --language= 的实际值，按值查表
        - body 中用 `<!-- section:id -->` / `<!-- end -->` 标记段落
        - 匹配的参数只取对应的标记段，不匹配的段被滤除
        - 无 prompt_sections 时返回 None，调用方使用完整 body（向后兼容）

        Args:
            command_name: 命令名
            remainder: 命令后的用户参数文本

        Returns:
            过滤后的提示词文本，或 None（无 prompt_sections / 无匹配）
        """
        entries = self._commands.get(command_name, {})
        if not entries:
            return None
        cmd = _pick_first_entry(entries)
        if not cmd.prompt_sections:
            return None

        active_params = self.parse_active_params(remainder)

        # 构建参数 → mutex_group 映射
        param_to_mg: Dict[str, str] = {}
        for p in cmd.parameters:
            if p.mutex_group:
                param_to_mg[p.name] = p.mutex_group

        # 找出要保留的标记 ID（按参数定义顺序，同组互斥）
        matched_groups: set = set()
        want_markers: set = set()

        for param in cmd.parameters:
            if param.name not in active_params:
                continue
            marker_raw = cmd.prompt_sections.get(param.name)
            if not marker_raw:
                continue
            mg = param_to_mg.get(param.name, "")
            if mg:
                if mg in matched_groups:
                    continue
                matched_groups.add(mg)

            # 支持嵌套枚举映射：{--language=: {python: "lang-python", ...}}
            if isinstance(marker_raw, dict) and param.param_type == "value":
                param_value = self.parse_param_value(remainder, param.name)
                if param_value and param_value in marker_raw:
                    want_markers.add(marker_raw[param_value])
                # else: 值不匹配 → 跳过此参数（不添加任何 section）
            else:
                want_markers.add(str(marker_raw))

        # 从 body 中过滤出需要的段落
        # 即使 want_markers 为空也执行过滤——移除所有 section 标记块，只保留公共内容
        # 修复：之前 want_markers 为空时 return None，导致传参但无匹配 section 时
        # 完整 body（含所有 section）被发送给 AI
        return self._build_filtered_body(cmd.prompt_text, want_markers)

    @staticmethod
    def _build_filtered_body(body: str, want_markers: set) -> str:
        """从 body 保留公共内容 + 匹配的标记段，移除不匹配的段落"""
        lines = body.splitlines()
        result: List[str] = []
        skip = False  # 是否跳过当前段

        for line in lines:
            s = line.strip()

            # 段开始标记：<!-- section:id -->
            if s.startswith("<!--") and "section:" in s:
                section_id = s[len("<!--"):-len("-->")].strip()
                section_id = section_id.removeprefix("section:").strip()
                skip = section_id not in want_markers
                continue  # 不输出标记行本身

            # 段结束标记：<!-- end -->
            if s == "<!-- end -->":
                skip = False
                continue  # 不输出标记行本身

            if not skip:
                result.append(line)

        return "\n".join(result).strip()

    @staticmethod
    def _parse_subagent_flags(text: str):
        """从文本开头解析 --with-context 和 --model=xxx 标志

        支持 --model="Azure OpenAI:gpt-4o" 带引号值的格式。
        返回 (剩余文本, with_context, model_value)。
        """
        with_context = False
        model_value = ""

        pos = 0
        while pos < len(text):
            if text[pos].isspace():
                pos += 1
                continue
            match = _OPTION.match(text, pos)
            if match is None:
                break
            if match[0] == "--with-context":
                with_context = True
            elif match[1] == "--model" and match[2] is not None:
                model_value = _option_value(match[2])
            else:
                break
            pos = match.end()

        return text[pos:], with_context, model_value


@dataclass(frozen=True)
class CommandDetail:
    type: CommandType
    description: str
    argument_hint: str
    parameters: list[CommandParameter]


def detail(name, kind="", *, require_params=False):
    """Project the selected variant without exposing registered prompts, sources or live parameters."""
    from copy import deepcopy

    entries = CommandManager.get_instance()._commands.get(name, {})
    candidates = [entry for entry in entries.values() if entry.parameters or not require_params]
    if not candidates:
        return None
    entry = next((c for c in candidates if _DISPLAY_TYPES.get(c.type) == kind), candidates[0])
    return CommandDetail(entry.type, entry.description, entry.argument_hint, deepcopy(entry.parameters))


def has_parameters(name):
    entry = CommandManager.get_instance().get_command(name)
    return bool(entry and entry.parameters)


def fallback_prompt(name, remainder):
    manager = CommandManager.get_instance()
    selected = manager.select_prompt(name, remainder)
    if selected:
        return selected
    entry = manager._commands.get(name, {}).get(CommandType.FUNCTION)
    return entry.prompt_text if entry else ""


def clear_turn_prompt(session):
    meta = getattr(session, "metadata", None)
    if isinstance(meta, dict):
        meta.pop("_pending_command", None)
        meta.pop("_pending_skill", None)


def stage_command(session, name, remainder, *, prompt=None):
    """普通命令和函数降级复用同一轮提示词契约。"""
    from ...services.session_actions import _turn

    if session:
        text = fallback_prompt(name, remainder) if prompt is None else prompt
        _turn(session, command={"prompt_text": text, "command_name": name, "remainder": remainder or ""})


def stage_skill(session, text, project_dir):
    """仅在命令未命中时调用。完整技能名优先，开关操作交回原来的交互入口。"""
    from loguru import logger

    from ...dependencies import base_resources
    from ...services.session_actions import _turn

    parts = text[1:].split(maxsplit=1) if text.startswith("/") else []
    if not parts:
        return None
    name = parts[0]
    if not base_resources.get_skill_by_name(name, project_dir=project_dir):
        raw, _ = CommandManager.parse_suffixed_name(name)
        if not raw or raw == name or not base_resources.get_skill_by_name(raw, project_dir=project_dir):
            return None
        name = raw
    remainder = parts[1] if len(parts) > 1 else ""
    if remainder in ("--enable", "--disable"):
        return {"name": name, "enable": remainder == "--enable"}
    success, content, workspace = base_resources.load_skill(name, project_dir=project_dir)
    if not success:
        logger.warning(f"[Skill] load_skill failed for '{name}': content={len(content)}")
    elif session:
        _turn(session, skill={"name": name, "content": content, "workspace": workspace, "remainder": remainder})
    return None


def take_turn_prompt(session, text):
    """排队前摘下本条命令或技能，避免后续输入覆盖。"""
    from copy import deepcopy

    meta = getattr(session, "metadata", None)
    if not isinstance(meta, dict) or not text.startswith("/"):
        return {}
    return {
        key: deepcopy(meta.pop(field))
        for key, field in (("command", "_pending_command"), ("skill", "_pending_skill"))
        if field in meta
    }


def restore_turn_prompt(session, prompt):
    """拒绝或取消时只恢复原来的命令或技能，不覆盖新输入。"""
    from ...services.session_actions import _turn

    meta = getattr(session, "metadata", None)
    if not isinstance(meta, dict) or "_pending_command" in meta or "_pending_skill" in meta:
        return
    if isinstance(prompt, dict) and set(prompt) in ({"command"}, {"skill"}):
        _turn(session, **prompt)


def parse_input(text, preferred_display_type=None, *, select_section=False):
    """Produce a dispatch plan only. The caller retains all confirmation and permission checks."""
    manager = CommandManager.get_instance()
    result = manager.execute(text, preferred_display_type=preferred_display_type)
    if select_section and result and result.type in (CommandType.PROMPT, CommandType.AGENT):
        result.replacement = manager.select_prompt(result.command_name, result.remainder) or result.replacement
    return result


def resolve_token(name):
    from ...dependencies import base_resources

    manager = CommandManager.get_instance()
    raw, suffix = CommandManager.parse_suffixed_name(name)
    for candidate in (name, raw if raw != name else None):
        if candidate and (manager.has_command(candidate) or base_resources.get_skill_by_name(candidate)):
            return candidate, suffix
    return "", None


parse_suffixed_name = CommandManager.parse_suffixed_name
parse_command_name = CommandManager.parse_command_name
parse_active_params = CommandManager.parse_active_params
