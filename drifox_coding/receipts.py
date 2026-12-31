"""Classify uncompressed test output without relying on process exit alone."""

import re


_PYTEST_RESULT = re.compile(
    r"^[= ]*([1-9]\d{0,8}) passed((?:, \d+ \w+)*) in [\d.]+s(?: \([:\d]+\))?[ =]*$", re.M
)


def _pytest_clean_passes(tail: str) -> int:
    """只允许无跳过、无筛除的独立 pytest 通过摘要作为扩大复测的依据。"""
    tail = re.sub(r"\x1b\[[0-9;]*m", "", tail)
    rows = _PYTEST_RESULT.findall(tail)
    if len(rows) != 1 or not re.fullmatch(r"(?:, \d+ warnings?)?", rows[0][1]):
        return 0
    return int(rows[0][0])


def _test_summary(tail: str) -> str:
    """只返回结果类别。没有识别到测试摘要时，退出码不能代替测试通过。"""
    tail = re.sub(r"\x1b\[[0-9;]*m", "", tail)
    if re.search(r"\b[1-9]\d* (?:failed|errors?)\b|^FAILED\b|^FAIL(?:\s|$)|^test result: FAILED", tail, re.M):
        return "failed"
    if re.search(r"\bno tests (?:ran|collected|found)|\bcollected 0 items|\bRan 0 tests\b", tail, re.I):
        return "empty"
    if _PYTEST_RESULT.search(tail) or re.search(r"^Ran [1-9]\d* tests? in [\d.]+s\s+OK\b", tail, re.M):
        return "passed"
    return "unknown"
