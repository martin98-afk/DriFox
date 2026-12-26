"""从用户明确要求和已执行工具的契约生成宿主验收条件，不调用模型、不执行命令。"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass

from app.tools.capability_index import CapabilityIndex
from app.tools.capability_semantics import coding_intent

_TEST_RUNNERS = {"pytest", "py.test", "unittest"}
_TEST_TASK = re.compile(r"测试|单测|回归|用例|\b(?:pytest|unittest|tests?|vitest|jest)\b", re.I)
_PATH = re.compile(r"(?<![\w./-])([./\w-]+\.[a-zA-Z0-9]{1,10})(?![a-zA-Z0-9_-])", re.ASCII)
_ANSWER = re.compile(
    r"(?:返回|给出|输出|报告|告诉我|return|report)\s*(?:JSON\s*)?(?:字段\s*)?[\x60\"“]?"
    r"(total|count|amount|price|version|status|score|size|duration|percent)\b",
    re.I | re.ASCII,
)
_LITERAL = re.compile(r"(内容(?:必须)?(?:为|是|包含)|写入内容|must contain)\s*[“\"]([^\"”\n]{1,120})[”\"]", re.I)


@dataclass(frozen=True)
class Goal:
    intent: str = ""
    path: str = ""
    literal: str = ""
    answer: str = ""
    tests: bool = False
    exact: bool = False


def task_steps(text):
    """拆分操作，保留文件内容中的标点和紧跟目标的内容约束。"""
    if len(text) > 512 or "\x60\x60\x60" in text:
        return [text[:513]]
    literals = []

    def hold(match):
        literals.append(match[0])
        return f"\x00{len(literals) - 1}\x00"

    if "\x00" in text:
        return []
    masked = _LITERAL.sub(hold, text)
    masked = re.sub(r"[，,]\s*(?=\x00)", " ", masked)
    parts = CapabilityIndex.intents([masked])
    if len(parts) > 8:
        return [text]
    return [re.sub(r"\x00(\d+)\x00", lambda m: literals[int(m[1])], part) for part in parts]


def answer_target(text: str):
    """显式字段交付要同时匹配查询对象和字段，保留来源、时间等限定词。仅用于生成散列。"""
    match = _ANSWER.search(text)
    if not match:
        return None
    before = re.sub(r"^(?:请|帮我|给我|查询|查一下|查看|获取|读取|\s)+", "", text[: match.start()])
    before = re.sub(r"(?:并|后|然后|的|\s)+$", "", before)
    after = text[match.end() :].strip(' `"”。，!！.？?')
    if after in ("的原值", "原值"):
        after = ""
    return before, match[1], after


def goal(text):
    """只从短用户请求提取封闭的条件，不能让工具输出或模型参数自行声明达标。"""
    if len(text) > 512 or re.search(r"\x60{3}|不要|禁止|无需|不用|\b(?:avoid|without|don't|do not)\b", text, re.I):
        return Goal()
    intent = coding_intent(text)
    paths = _PATH.findall(_LITERAL.sub("", text))
    literal = _LITERAL.search(text)
    field = _ANSWER.search(text)
    return Goal(
        intent,
        os.path.normpath(paths[0]) if len(paths) == 1 else "",
        literal[2] if literal and intent == "file_create" else "",
        field[1] if field else "",
        intent == "command" and bool(_TEST_TASK.search(text)),
        bool(literal and literal[1].endswith(("为", "是"))),
    )


@dataclass(frozen=True)
class Condition:
    kind: str
    expected: str = ""
    targeted: bool = False

    def evaluate(self, result, answers):
        from app.core.services.capability_quality import evaluate

        data = result.data if isinstance(getattr(result, "data", None), dict) else {}
        if self.kind == "test":
            summary = data.get("test_summary")
            if summary == "failed":
                return "tests_failed"
            if summary == "empty":
                return "tests_empty"
        if not result or not result.success:
            return "error"
        if self.kind == "mcp_status":
            return _connection_status(getattr(result, "content", None))
        if self.kind == "answer":
            return evaluate(("answer", "/" + self.expected, None), ("tool", ""), result, answers)
        if self.kind == "test":
            if type(data.get("exit_code")) is not int or data["exit_code"] != 0:
                return "mismatch"
            if data.get("test_summary") != "passed":
                return "no_evidence"
        elif self.kind == "exit":
            if type(data.get("exit_code")) is not int:
                return "no_evidence"
            if data["exit_code"] != 0:
                return "mismatch"
        elif self.kind == "write":
            if data.get("write_verified") is False:
                return "write_mismatch"
            if data.get("write_verified") is not True:
                return "no_evidence"
            if self.expected:
                return self.expected
        elif self.kind == "image":
            if not getattr(result, "image_data", None):
                return "no_image"
        elif self.kind == "read":
            if not data.get("text") and not getattr(result, "image_data", None):
                return "unchecked"
        elif self.kind == "script":
            if data.get("child_failures") or data.get("result_budget_exhausted"):
                return "partial"
            return "unchecked"
        elif self.kind == "page":
            return "partial" if data.get("truncated") else "unchecked"
        # 达成操作契约比返回 success 更强，但未覆盖用户目标时不能宣称已完成。
        return "verified" if self.targeted else "observed"


def _connection_status(text):
    """只核对明确的目标连接状态，不能用状态正常证明主任务完成。"""
    import orjson

    if not isinstance(text, str) or len(text) > 8192:
        return "unchecked"
    if text.strip().lower() in ("connected", "ready", "healthy"):
        return "observed"
    try:
        status = orjson.loads(text)
    except ValueError:
        return "unchecked"
    if isinstance(status, dict) and type(status.get("connected")) is bool:
        return "observed" if status["connected"] else "mcp_unavailable"
    return "unchecked"


def simple_test(command: str) -> bool:
    return len(command) <= 2048 and not re.search(r"[;&|\x60$<>\r\n]", command)


def is_test_command(command: str) -> bool:
    return _command_runner(command) in _TEST_RUNNERS


def _command_runner(command: str) -> str:
    """只解析首个程序的启动参数。脚本参数、解释器代码和日志中的模块名不能冒充测试。"""
    if not command or len(command) > 16384:
        return ""
    tokens = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
    tokens.whitespace_split = True
    tokens.escape = ""  # Windows 路径分隔符
    tokens.commenters = ""

    return _test_runner(tokens)


def _test_runner(tokens):
    def executable(word):
        return word.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")

    try:
        word = next(tokens)
        while re.match(r"[A-Za-z_][A-Za-z_0-9]*=", word):
            word = next(tokens)
        program = executable(word)
        if program in ("uv", "poetry") and next(tokens) == "run":
            program = executable(next(tokens))
        if program in _TEST_RUNNERS:
            return program
        if not re.fullmatch(r"python[\d.]*|py", program):
            return ""
        for flag in tokens:
            if flag == "-m":
                return next(tokens)
            if flag in ("-W", "-X", "--check-hash-based-pycs"):
                next(tokens)
            elif not re.fullmatch(r"-(?:[bBdEiIOPqRsStuvVx]+|[WX].+|\d[\d.]*)", flag):
                return ""
    except ValueError, StopIteration:
        return ""
    return ""


def pytest_scope(command: str):
    """保守解析显式 pytest 目标。仅在启动方式、环境和选项一致时比较复测范围。"""
    if not command or not simple_test(command) or any(c in command for c in "*?[]{}#"):
        return None
    lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        return None
    tokens = iter(words)
    if _test_runner(tokens) not in ("pytest", "py.test"):
        return None
    args = list(tokens)
    launch = words[: len(words) - len(args)]
    targets = set()
    options = []
    remaining = iter(args)
    for arg in remaining:
        if arg == "-p" and next(remaining, "") == "no:cacheprovider":
            options.extend(("-p", "no:cacheprovider"))
        elif re.fullmatch(
            r"-[qsvx]+|--(?:disable-warnings|exitfirst|quiet|verbose|tb=(?:auto|long|short|line|native|no))", arg
        ):
            options.append(arg)
        elif not arg.startswith(("-", "@")) and re.fullmatch(r"[^:]+\.py(?:::[\w.]+)*", arg):
            path, sep, node = arg.partition("::")
            if ".." in path.replace("\\", "/").split("/"):
                return None
            targets.add(os.path.normpath(path) + sep + node)
        else:
            # 未知选项、筛选、目录及动态展开都不能证明具体用例被重新执行。
            return None
    return (launch + options, targets) if targets else None


def retest_scope(command: str, data: dict, *, passed: bool):
    """学习和交付共用。None 仅按相同命令关联，空目标集禁止核销原失败。"""
    scope = pytest_scope(command)
    if not passed:
        return scope
    count = data.get("pytest_clean_passes")
    if count is None:
        return None
    if type(count) is not int or count < (len(scope[1]) if scope else 1):
        if scope or _command_runner(command) in ("pytest", "py.test"):
            return [], set()
    return scope


def infer(target, key, args, source, workdir):
    if key[0] not in ("tool", "mcp"):
        return None
    name = key[1]
    if source == "plugin:system-core":
        if name == "bash":
            command = str(args.get("command") or "")
            if is_test_command(command):
                simple = simple_test(command)
                scope_matches = not target.path or target.path in command.split()
                return Condition("test", targeted=target.tests and simple and scope_matches)
            return Condition("exit")
        if name in ("write", "edit", "multi_edit", "read"):
            path = os.path.normpath(str(args.get("path") or ""))
            matched = bool(
                target.path
                and os.path.normcase(os.path.abspath(os.path.join(workdir, target.path)))
                == os.path.normcase(os.path.abspath(os.path.join(workdir, path)))
            )
            if name == "read":
                image = path.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"))
                return Condition("image" if image else "read")
            if name == "write" and target.literal:
                if not matched:
                    return Condition("write", "wrong_target" if target.path else "")
                content = str(args.get("content") or "")
                if (target.exact and target.literal != content) or target.literal not in content:
                    return Condition("write", "mismatch")
                return Condition("write", targeted=True)
            return Condition("write")
        if name in ("grep", "glob", "list"):
            return Condition("page")
    if name == "programmatic" and source == "plugin:system-ptc":
        return Condition("script")
    if target.answer:
        return Condition("answer", target.answer)
    if key[0] == "mcp" and name.split("__", 2)[-1] in (
        "get_addon_status",
        "get_connection_status",
        "get_status",
        "get_health",
        "health_check",
    ):
        return Condition("mcp_status")
    return None
