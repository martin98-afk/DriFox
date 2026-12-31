"""本地测试命令识别和复测范围核对，不执行命令。"""

from __future__ import annotations

import os
import re
import shlex

_TEST_RUNNERS = {"pytest", "py.test", "unittest"}


def simple_test(command: str) -> bool:
    return len(command) <= 2048 and not re.search(r"[;&|\x60$<>\r\n]", command)


def is_test_command(command: str) -> bool:
    return _command_runner(command) in _TEST_RUNNERS


def is_test_inspection(command: str) -> bool:
    """只查询版本、帮助、收集项等的命令不能证明执行了测试。"""
    if not is_test_command(command):
        return False
    tokens = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
    tokens.whitespace_split = True
    tokens.escape = ""
    tokens.commenters = ""
    if _test_runner(tokens) not in _TEST_RUNNERS:
        return False
    try:
        return any(arg.partition("=")[0] in {
            "--collect-only", "--collectonly", "--co", "--version", "--help", "-h", "--fixtures",
            "--funcargs", "--fixtures-per-test", "--setup-plan", "--setup-only",
        } for arg in tokens)
    except ValueError:
        return False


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
    """None 仅按相同命令关联，空目标集禁止核销原失败。"""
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
