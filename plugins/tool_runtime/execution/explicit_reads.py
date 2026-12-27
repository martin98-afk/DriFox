"""把用户明确要求的少量文本读取交给正常的工具调度器，省一次模型往返。"""

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from ..toolkit.registry import DANGER_SAFE, ToolRegistration, ToolRegistry
from ..toolkit.tool_loading import can_discover

# 只解析句首明确列出的文件，不从问题、示例或工具返回里挖路径。
_PATH = (
    r"(?:\./)?(?:[\w-][\w.-]*/)*[\w-][\w.-]*?\.(?:txt|md|csv|ini|py|js|ts|rs|go|java|cpp|h|css|html|json|yaml|yml|toml)"
)
_ITEM = rf"(?:`{_PATH}`|{_PATH})"
_JOIN = r"\s*(?:、|和|与|及|and\s+)\s*"
# 只在读取和比较的宾语中接受逗号列表。避免把“写到”等后续操作的路径算作来源。
_LIST_JOIN = r"\s*(?:[,，]\s*(?:and\s+)?|、|和|与|及|and\s+)\s*(?!写入|写到|另存|输出|保存|生成|覆盖|删除)"
_LIST_END = r"(?=\s*(?:$|[。！!\n]|\.(?:\s|$)|[,，](?!\s*(?:and\s+)?[^\s,，、。！]*[./\\])))"
_FILES = rf"({_ITEM})" + rf"(?:{_JOIN}({_ITEM}))?" * 3
_READ_LIST = rf"({_ITEM})" + rf"(?:{_LIST_JOIN}({_ITEM}))?" * 3
_REQUEST = re.compile(rf"^(?:请\s*)?(?:读取|阅读|查看|(?:please\s+)?read\s+)\s*{_READ_LIST}{_LIST_END}", re.I)
# 路径必须紧跟取数指令。目的文件、示例和后续散文中的路径不参与预读。
_READ_FIELDS = re.compile(
    rf"^(?:请\s*)?(?:查(?:看|询)?|读取|读出|提取|汇总)\s*{_FILES}\s*(?:中|里|内)?的\s*[\w-]+", re.I
)
# 明确要求对照多个已点名文件时，只预读比较对象。单文件和省略路径的情况交给模型。
_COMPARE = re.compile(
    rf"^(?:请|帮我|请帮我)?\s*(?:对比|比较|核对|比对|(?:please\s+)?compare\s+)\s*"
    rf"({_ITEM}){_LIST_JOIN}({_ITEM})(?:{_LIST_JOIN}({_ITEM}))?(?:{_LIST_JOIN}({_ITEM}))?"
    rf"(?:{_LIST_END}|(?=\s*(?:的|中|里)))",
    re.I,
)
_ORDERED = re.compile(rf"^(?:请\s*)?按(?:照)?\s*{_FILES}\s*的?顺序\s*(?:读取|读出|提取|汇总)", re.I)
_TRANSFER = re.compile(
    rf"^(?:请\s*)?(?:将|把)\s*{_FILES}\s*(?:中|里|内)?的\s*[\w-]+[^。！？\n，,]{{0,64}}?(?:写入|写到|保存到)", re.I
)
# 明确要求修改已有文件的某处内容时，首步也只读原文。实际编辑由模型依据快照提出。
_CHANGE = re.compile(
    rf"^(?:请\s*)?(?:在|把|将)\s*({_ITEM})\s*(?:中|里|内)的?[^。！？\n]{{1,80}}?(?:改为|改成|替换为|替换成)"
)
# 明确指向源文件内部的修复先取只读快照，避免先 grep 再因缺少快照而重试 edit。
_FIX_SOURCE = re.compile(
    rf"^(?:请\s*)?(?:修复|修正|修补)\s*({_ITEM})\s*"
    r"(?:(?:中|里|内)的?\s*[\w\x60]|的\s*\x60?[A-Za-z_][\w.]{0,78}\x60?\s*(?:函数|方法|类))",
    re.I,
)
_SOURCE_SUFFIXES = {".py", ".js", ".ts", ".rs", ".go", ".java", ".cpp", ".h", ".css", ".html"}
# 明确限定当前层、文件类型和单个代码标识符时，直接 grep。目录检索不能扩展到子树。
_SCOPE = r"当前(?:目录|文件夹)下?的?\s*\*?\.(py|js|ts|jsx|tsx|java|cpp|rs|go|h|c)\s*文件"
_SEARCH = re.compile(
    rf"^(?:请\s*)?(?:(?:搜索|检索|查找){_SCOPE}[，,]\s*(?:找出|定位|查找|搜索)|"
    rf"在{_SCOPE}(?:中|里|内)(?:查找|搜索|定位|找出))\s*"
    r"(`?)([A-Za-z_][A-Za-z_0-9]{2,79})\3\s*(?:的(?:定义|引用|位置|值|用法)|[，。,\n]|$)"
)
# 配置检索必须指定后缀和完整的键值字面量，不推断键名、不接受正则表达式。
_CONFIG_SEARCH = re.compile(
    r"^(?:请\s*)?在当前(?:目录|文件夹)下?的?\s*\*?\.(cfg|ini|conf|properties)\s*文件"
    r"(?:中|里|内)(?:查找|搜索|检索|找出|定位|找)\s*"
    r"(\x60?)([A-Za-z_][A-Za-z0-9_]{0,39}=[A-Za-z0-9_-]{1,48})\2\s*(?=对应|所在|的|[，。,\n]|$)"
)
# 单层后缀枚举只返回名称，不展开子树，不读文件正文，不接收任意 glob 表达式。
_LISTING = re.compile(
    r"^(?:请\s*)?(?:列出|列举|查找|找出)当前(?:目录|文件夹)下?的?\s*\*?\.([a-zA-Z0-9]{1,12})\s*文件(?:名|列表)?"
    r"(?:[，,]\s*(?:仅|只)(?:返回|列出|回|输出)(?:完整)?(?:文件名|名称|相对路径))?[。！!]?$"
)
_RESTRICTED = re.compile(
    r"同意|征得|稍等|不准|不许|不允许|只有在|才可以|不可读|脱敏|隐私|敏感|密钥|密码|凭据|口令|"
    r"\b(?:consent|approval|redact\w*|masking|sensitive|only the|first line|last line|(?:first|last)\s+\d+\s+lines?|without|don['’]?t)\b|"
    r"权限|创建时间|修改时间|大小|元数据|属性|行号范围|仅限本地|不要联网|先列|先检查|先判断|"
    r"暂缓|等等|等我|别读|别用|别打开|别搜索|别把|不得|仅在|须先|先取得|等一下|稍后|等到|待我|暂不|暂时|禁止|请勿|先征求|限制|只允许|若|否则|仅查看|末尾|"
    r"(?:最后|前|第|后)\s*[\d一二三四五六七八九十]+\s*(?:行|段|页|字|句|列|节|章)|"
    r"取消|先别|先问|先看|确认|授权|除非|仅限|未经|如果|假如|只读|只看|部分内容|"
    r"不(?:要|用|能|可)?(?:访问|读取|打开|使用工具|执行工具|调用工具|发给|上传|发送|外传)|"
    r"(?:只|仅)用\s*(?:grep|bash|搜索|终端|命令|脚本)|[?？]|"
    r"\b(?:if|unless|never|instead|before|after|except|not|wait|stop|hold|permission|only read|only use|first \d+ lines?)\b",
    re.I,
)
_PRIVATE = re.compile(
    r"secret|credential|password|token|(?:api|private)[._-]?key|(^|[./_-])(?:env|passwd|id_rsa)([./_-]|$)", re.I
)
_MAX_BYTES = 4096
# 搜索只交付命中行，限制文件大小和返回条数，不递归目录或预执行用户正则。
_MAX_SEARCH_BYTES = 256 * 1024
_LITERAL = r"(?:[A-Za-z0-9_][A-Za-z0-9_-]{1,79}|`[\w-]{2,80}`)"
_LOOKUP = re.compile(
    rf"^(?:请\s*)?(?:(?:只|仅)?用\s*grep\s*(?:工具)?\s*)?在\s*({_ITEM})\s*(?:里|中|内)?\s*"
    rf"(?:查找|搜索|检索|搜一下)\s*({_LITERAL})[ \t]*(?=$|对应|所在|的|[，。！,!])",
    re.I,
)
_LOOKUP_EN = re.compile(
    rf"^(?:please\s+)?(?:find|search for|grep)\s+({_LITERAL})\s+in\s+({_ITEM})(?=$|[,!]|\.(?:\s|$))",
    re.I,
)


def _non_action(text):
    from ..runtime.capability_delivery import non_action

    # 只有完整的末尾格式要求可去掉。保留“只给方案”“只给示例”等对实际行动的限制。
    return non_action(re.sub(r"[，,。]\s*只给(?:结果|答案|数字|原值)[。！!]?$", "", text))


def requested_search(text):
    """仅接收一个明确路径和一个字面量，歧义、限制或否定交还模型判断。"""
    if not isinstance(text, str) or len(text) > 512:
        return None
    text = text.strip()
    match = _LOOKUP.match(text)
    if match:
        name, term = match.groups()
    elif match := _LOOKUP_EN.match(text):
        term, name = match.groups()
    else:
        return None

    tail = text[match.end() :]
    filename = name.strip("`").removeprefix("./")
    if _non_action(text) or _RESTRICTED.search(tail) or _PRIVATE.search(text) or _PRIVATE.search(filename):
        return None
    if re.search(
        rf"{_ITEM}|示例|假设|禁止|别|等我|正则|大小写|匹配模式|工具|regex|ignore case|case.insensitive|instead|example|don[’']?t",
        tail,
        re.I,
    ):
        return None
    return filename, term.strip("`")


def _request(text, *patterns):
    if not isinstance(text, str) or len(text) > 512:
        return ()
    text = text.strip()
    # 大部分消息不是文件指令。先匹配句首，避免跨多条路径重复扫描整段对话。
    match = next((m for pattern in patterns if (m := pattern.match(text))), None)
    if not match:
        return ()

    # “Return only the …”限定回答格式。单独检查其余限制，不能豁免读取范围或授权条件。
    restricted_text = text
    if match.re is _COMPARE:
        restricted_text = re.sub(r"\b(return|output|reply with)\s+only the\b", r"\1 the", text, flags=re.I)
    if (
        _RESTRICTED.search(restricted_text)
        or _non_action(text)
        or _PRIVATE.search(text)
        or any(_PRIVATE.search(value.strip("`")) for value in match.groups() if value)
    ):
        return ()
    return match.groups()


def requested_paths(text):
    # 用完整解析得到的分组，不能按“和”等字拆文件名，也不能只取多重后缀的前半段。
    names = _request(text, _REQUEST, _READ_FIELDS, _ORDERED, _TRANSFER, _CHANGE)
    if not names and (compared := _request(text, _COMPARE)):
        if not re.search(
            r"文件名|路径|格式|时间|字节数|哈希|摘要值|校验和|属性|不读|别访问|filename|paths?|hash|metadata|timestamps?"
            r"|\b(?:sizes?|names?|modified|headers?|lines?|columns?|bytes?)\b",
            text,
            re.I,
        ):
            names = compared
    if not names and isinstance(text, str) and len(text) <= 512 and _FIX_SOURCE.match(text.strip()):
        # 仅排除独立的禁用 Shell 条款。内置 read 直接读取文本，原指令仍完整送给模型。
        request = re.sub(r"(?<=[，,。])\s*不要(?:运行|执行)(?:任何)?命令(?=[，,。！!]|$)", "", text)
        names = _request(request, _FIX_SOURCE)
        if names and Path(names[0].strip("\x60")).suffix.lower() not in _SOURCE_SUFFIXES:
            return ()
    return tuple(dict.fromkeys(p.strip("`").removeprefix("./") for p in names if p))


# 大文件必须明确点名符号，沿用 read 的 AST 定位、唯一性检查及可编辑区间。
_SYMBOL = r"[A-Za-z_][A-Za-z_0-9]{0,79}(?:\.[A-Za-z_][A-Za-z_0-9]{0,79}){0,3}"
# 限同一文件、2–4 个显式定义。要求名称列表有明确终点，不把后文变量一并送入工具。
_NAMED = rf"(\x60{_SYMBOL}\x60|{_SYMBOL})(?:\(\))?"
_PYTHON_GROUP = re.compile(
    rf"^(?:请|帮我|请帮我)?\s*(?:读取|查看|阅读|检查|比较|对比)\s*({_ITEM})\s*"
    rf"(?:(?:中|里|内)的?|的)\s*(?:函数|方法|类)?\s*{_NAMED}{_JOIN}{_NAMED}"
    rf"(?:{_JOIN}{_NAMED})?(?:{_JOIN}{_NAMED})?\s*"
    r"(?:(?:这?[两二三四234]个)?(?:函数|方法|类|定义))?(?=的|[，。！,!\n]|$)"
)
_PYTHON_TARGET = re.compile(
    rf"^(?:请|帮我|请帮我)?\s*(?:读取|查看|阅读|检查|修复|修正|修补|优化|修改)\s*({_ITEM})\s*"
    rf"(?:(?:中|里|内)的?|的)\s*(?:函数|方法|类)?\s*(`{_SYMBOL}`|{_SYMBOL})(?:\(\))?\s*"
    r"(?=函数|方法|类|的|[，。！,!\n]|$)"
)


_INDIRECT = re.compile("调用方|使用方|引用|调用点|示例|假设|只查|仅查|只搜|仅搜|别访问")


def _python_target(text):
    found = _request(text, _PYTHON_GROUP, _PYTHON_TARGET)
    if not found:
        return None
    path, *names = (v.strip("\x60") for v in found if v)
    if not path.endswith(".py"):
        return None
    # 配置字段、普通变量列表仍按文件请求处理。只有明确要求定义时才改用 AST。
    group = len(found) > 2
    if group and not re.search(r"函数|方法|类|定义|实现|\(\)", text):
        return None
    return path.removeprefix("./"), list(dict.fromkeys(names)), group


def _lookup(text):
    found = _request(text, _SEARCH, _CONFIG_SEARCH)
    if not found or re.search("递归|子目录|子文件夹|排除|忽略|跳过|仅查|范围|正则|不区分大小写", text):
        return None
    if len(found) == 3:
        ext, _, symbol = found
        if re.search(r"auth|key|pass|pwd|签名|密钥|密码", text, re.I):
            return None
    else:
        ext1, ext2, _, symbol = found
        ext = ext1 or ext2
    return {
        "path": ".",
        "include": "*." + ext,
        "pattern": symbol,
        "recursive": False,
        "max_matches": 8,
        "max_files": 128,
    }


def _size(root, name):
    path = root / name
    # 拒绝目录链接、文件链接和指向设备的路径。目录不存在时留给模型定位。
    if path.resolve(strict=True) != path or not path.is_file():
        return None
    info = path.stat()
    return info.st_size if info.st_nlink == 1 else None


def _eligible_directory(root, args):
    """自动目录查找只允许小范围普通文件。隐藏、链接、敏感或过大的集合交还模型。"""
    suffix = args["include"][1:]
    total = count = 0
    with os.scandir(root) as entries:
        for index, item in enumerate(entries):
            if index >= 512:
                return False
            if not item.name.lower().endswith(suffix):
                continue
            if item.name.startswith(".") or _PRIVATE.search(item.name):
                return False
            # 目录已解析到真实路径，单层条目只需一次不跟随链接的 stat。
            info = os.stat(item.path, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return False
            count += 1
            total += info.st_size
            if count > args["max_files"] or total > _MAX_SEARCH_BYTES:
                return False
    return count > 0


@dataclass(frozen=True)
class ReadBatch:
    entry: ToolRegistration
    root: Path
    session_id: str
    calls: dict[str, tuple[dict, int | None]]

    @property
    def symbol_limit(self):
        return _MAX_BYTES

    def matches(self, reg, ctx, call_id, args):
        """审批和 PreToolUse 后重新核对会话、权限、路径和原始工具，拒绝参数改写。"""
        if reg is not self.entry or ctx["session_id"] != self.session_id or call_id not in self.calls:
            return False
        expected, size = self.calls[call_id]
        if args != expected or not ctx["workdir"] or not can_discover(reg.name, self.session_id, ctx["denied_tools"]):
            return False
        try:
            if Path(ctx["workdir"]).resolve(strict=True) != self.root:
                return False
            if size is not None:
                return _size(self.root, expected["path"]) == size
            # glob 只列名称，不需要为每个文件读取元数据。
            return reg.name == "glob" or _eligible_directory(self.root, expected)
        except OSError, ValueError, RuntimeError:
            return False


def verified_readback(worker, path):
    """核对模型申请补读的唯一目标。只允许本轮已核验写入的小文件，审批后再次检查。"""
    try:
        calls = worker._current_tool_calls
        if not path or len(calls) != 1 or not re.fullmatch(_PATH, path, re.I) or _PRIVATE.search(path):
            return None
        call = next(iter(calls.values()))
        fn = call["function"]
        if fn["name"] != "read" or not any(t["function"]["name"] == "read" for t in worker.tools):
            return None
        args = fn["arguments"]
        if isinstance(args, str):
            args = json.loads(args)
        if args != {"path": path}:
            return None
        entry = ToolRegistry.get_instance().get("read")
        if (
            not entry
            or entry.source != "plugin:system-core"
            or entry.metadata.get("_plugin_root_kind") != "system"
            or entry.danger != DANGER_SAFE
            or entry.team_only
        ):
            return None
        sid = worker.session_id
        executor = worker.tool_executor
        if not can_discover("read", sid, executor._denied_tools_for_call(None, sid)):
            return None
        root = Path(executor._resolve_session_workdir(sid)).resolve(strict=True)
        evidence = worker._session_events.evidence
        if not evidence or not evidence.matches_write(root, path):
            return None
        size = _size(root, path)
        if size is not None and size <= _MAX_BYTES:
            return ReadBatch(entry, root, sid, {call["id"]: ({"path": path}, size)})
    except OSError, ValueError, RuntimeError, AttributeError, KeyError, TypeError:
        pass
    return None


# 为运行时提供候选输入。只识别直接宾语，写入目标、目录及文件内容中的路径均不参与。
_MERGE = re.compile(rf"^(?:请\s*)?(?:合并|汇合|联结|拼接|汇总|(?:please\s+)?merge\s+)\s*"
                    rf"({_ITEM}){_JOIN}({_ITEM})(?:{_JOIN}({_ITEM}))?(?:{_JOIN}({_ITEM}))?"
                    r"(?=\s*(?:$|[，,。！!\n]|\.(?:\s|$)))", re.I)
_SOURCE = re.compile(rf"^(?:请\s*)?(?:从\s*({_ITEM})\s*(?:获取|提取|读出|查找|读取)|"
                     rf"(?:用|使用|以)\s*({_ITEM})\s*(?:作为|为依据|为基础|计算|补充|更新)|"
                     rf"(?:按|按照|根据|依据|参考)\s*({_ITEM})\s*(?:把|将|修改|调整|更新|修复|修正|计算|合并|生成))", re.I)
_RELATION = re.compile(rf"(?:[，。；,;]\s*(?:再|然后)?(?:按|根据|依据)\s*({_ITEM})(?=\s|的|中|里)|"
                       rf"(?:修改|调整|更新|修复|修正)\s*({_ITEM})(?=中|里|的|\s)|"
                       rf"(?:计算|读取|合并)(?:修好后|更新后|修改后)?\s*({_ITEM})(?=\s*(?:中|里|的))|"
                       rf"从\s*({_ITEM})\s*(?:转移到|迁移到|移至|转给)\s*({_ITEM})(?=[，。；,;]|\s|$))", re.I)


def compound_paths(text):
    if not isinstance(text, str) or not text or len(text) > 512:
        return ()
    text = text.strip()
    if any(c in text for c in ("\n", "?", "？", "“", '"', "'")) or re.search(
        r"示例|假设|例如|举例|伪代码|方案|思路|演示|只给|计划|等候|不读|排除|跳过|勿|无法|权限|禁止|请先|"
        r"不要(?:读|打开|使用|调|访问)|只需解释|不需(?:要)?读|无需|不应|别|禁止|在此之前|允许|仅处理|仅支持|许可|"
        r"不准|保密|私有|受限|不看|不打开|不触碰|不能|待命|推迟|忽略|不要动|只处理|暂缓|不涉及|"
        r"\b(?:example|skip|omit|exclude|private|ignore|plan)\b(?!\.)", text, re.I
    ):
        return ()
    # 仅放行明确的计算结果分支，保留读取条件、隐私声明和否定祈使句。
    sanitized = re.sub(r"否则(?=返回\s*[a-zA-Z_\d]+[。，,；;\s])", "", text)
    sanitized = re.sub(r"(保留|添加|补上|使用)末尾(?=换行)", r"\1", sanitized)
    sanitized = re.sub(r"不要(?:改|修改|覆盖|更改)(?:输入|源文件|原文件)(?:文件)?(?=[。；，,;]|$)", "", sanitized)
    # 数值条件不得包含工具动作、路径或权限描述，不能把读取条件变为无条件读取。
    sanitized = re.sub(
        r"(?<=[，,。；;])若\s*[a-zA-Z_][a-zA-Z_0-9]*\s*(?:不足|超限|小于\s*\d+|大于\s*\d+|为负|为零)"
        r"则(?:只|仅)?(?:取|返回|计算|设为|置为|保留|转移|分配|扣减)(?:到|至)?(?:剩余?|上限|下限)?\s*-?\d+(?=[。，,；;]|$)",
        "", sanitized
    )
    # 选择范围限制只能缩小候选集。先读句首点名的索引，其余选择由模型依据原始要求完成。
    scoped = re.sub(r"(?<=[。；;])只读取(?:对应|匹配|所选|指定)(?:地区|区域|项目|记录|条目|分区|组|文件)[。；;]", "", sanitized)
    if scoped != sanitized:
        source = _request(scoped, _SOURCE)
        if not source or not source[0] or not re.search(r"索引|目录映射|路由表",text):
            return ()
        if not source[0].isascii() or ".." in source[0]:
            return ()
        return (source[0].strip("\x60").removeprefix("./"),)
    names = _request(sanitized, _MERGE, _SOURCE)
    if not names:
        return ()
    inputs = [p for p in names if p]
    for match in _RELATION.finditer(text):
        inputs.extend(x for x in match.groups() if x)
    paths = tuple(dict.fromkeys(x.strip("\x60").removeprefix("./") for x in inputs))
    if len(paths) > 4 or any(_PRIVATE.search(p) or ".." in p or not p.isascii() for p in paths):
        return ()
    return paths


def test_invocation(args):
    """补测只允许原生工具能验证的测试运行器，不能串接其他命令。"""
    from ..runtime.capability_acceptance import is_test_command

    command = args.get("command")
    if not isinstance(command, str) or not re.fullmatch(r"[a-zA-Z0-9._:/ =-]+", command):
        return False
    return is_test_command(command)


def prepare_reads(worker, messages, *, compound=False):
    """仅准备调用。任何条件不满足时仍由模型决策，不自行打开文件或拼接上下文。"""
    if not worker.session_messages or not worker.tools or not worker.tool_executor or not messages:
        return None
    msg = worker.session_messages[-1]
    if (
        msg.get("role") != "user"
        or not msg.get("_turn_id")
        or any(msg.get(k) for k in ("_hook_event", "_hook_injected", "_image_attachments", "_input_attachments"))
        or msg.get("_raw_input_text", msg.get("content")) != msg.get("content")
        or messages[-1].get("role") != "user"
        or messages[-1].get("content") != msg.get("content")
    ):
        return None
    text = msg.get("content")
    if not isinstance(text, str) or len(text) > 512:
        return None
    search = requested_search(text)
    if compound:
        paths, target = compound_paths(text), None
        if not paths or search:
            return None
    elif search:
        paths, target = (search[0],), None
    else:
        if ".py" in text and _INDIRECT.search(text):
            return None
        target = _python_target(text)
        paths = () if target and target[2] else requested_paths(text)
    symbol_only = bool(target and not paths)
    if target and symbol_only:
        paths = (target[0],)
    lookup = None if paths else _lookup(text)
    tool = "grep" if search or lookup else "read"
    if not paths and not lookup and (listing := _request(text, _LISTING)):
        tool = "glob"
        lookup = {"path": ".", "pattern": "*." + listing[0], "max_entries": 1024, "limit": 64}
    if not (paths or lookup) or not any(t.get("function", {}).get("name") == tool for t in worker.tools):
        return None
    events = worker._session_events
    if (
        events.child
        or events.had_tools
        or events.allowed_tools is not None
        or events.steering
        or worker._has_pending_interject()
        or worker._is_cancelled
        or getattr(worker, "_session_ticket", None)
    ):
        return None
    policy = worker._loop_policy()
    if policy.id != "default" or policy.max_rounds(worker.llm_config or {}) is not None:
        return None
    flags = worker._adapter_flags()
    if flags.is_gemini or flags.requires_reasoning_content:
        return None
    entry = ToolRegistry.get_instance().get(tool)
    if (
        not entry
        or entry.source != "plugin:system-core"
        or entry.metadata.get("_plugin_root_kind") != "system"
        or entry.danger != DANGER_SAFE
        or entry.team_only
    ):
        return None
    executor = worker.tool_executor
    sid = worker.session_id
    if executor._current_agent_name(None, sid) not in ("", "build"):
        return None
    if not sid or not can_discover(tool, sid, executor._denied_tools_for_call(None, sid)):
        return None
    backend = getattr(executor, "_backend", None)
    workdir = backend.get_session_workdir(sid) if backend else executor.get_workdir()
    if not workdir or not Path(workdir).is_absolute():
        return None
    root = Path(workdir).resolve(strict=True)
    if lookup:
        if tool == "grep" and not _eligible_directory(root, lookup):
            return None
        return ReadBatch(entry, root, sid, {f"call_{tool}_" + uuid4().hex[:16]: (lookup, None)})
    calls = {}
    remaining = _MAX_SEARCH_BYTES if search else _MAX_BYTES
    for name in paths:
        size = _size(root, name)
        if size is None:
            return None
        args = {"path": name}
        if target and paths == (target[0],) and (size > remaining or symbol_only):
            if size > _MAX_SEARCH_BYTES:
                return None
            args.update(mode="symbols", symbols=target[1])
        elif size > remaining:
            return None
        elif search:
            args.update(pattern=search[1], max_matches=12)
        remaining -= size
        calls[f"call_{tool}_" + uuid4().hex[:16]] = (args, size)
    return ReadBatch(entry, root, sid, calls)


def queue_reads(worker, messages, *, compound=False):
    try:
        batch = prepare_reads(worker, messages, compound=compound) if compound else prepare_reads(worker, messages)
    except OSError, ValueError, RuntimeError, AttributeError, KeyError, TypeError:
        # 可选工具快照或插件元数据不完整时，不让预读中断原有模型循环。
        return None
    if batch:
        text = messages[-1]["content"].strip()
        # 只对明确的源文件修复或替换且要求短答的任务暂存首个答复，普通读文件仍直接流式返回。
        if (
            batch.entry.name == "read"
            and (
                _FIX_SOURCE.match(text)
                or _CHANGE.match(text)
                or (
                    _PYTHON_TARGET.match(text)
                    and re.match(r"^(?:请|帮我|请帮我)?\s*(?:修复|修正|修补|优化|修改)", text)
                )
            )
            and re.search(r"(?:只|仅)(?:需)?(?:回复|回答|输出|返回)", text)
        ):
            from ..runtime.capability_delivery import DeliveryReview

            events = worker._session_events
            if events.review is None:
                events.review = DeliveryReview(worker.session_messages[-1]["_turn_id"])
            if not (events.review.readback or events.review.field or events.review.raw):
                events.review.pre_edit = True
        for call_id, (args, _) in batch.calls.items():
            worker._current_tool_calls[call_id] = {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": batch.entry.name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            }
            worker._response_content_blocks.append({"type": "tool_call_marker", "tool_call_id": call_id})
    return batch
