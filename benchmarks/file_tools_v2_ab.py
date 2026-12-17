"""旧版 vs V2 文件编辑基准：模型侧输出量、失败行为、本地耗时。

用法：python benchmarks/file_tools_v2_ab.py
旧实现从 git HEAD 取（不读工作树），新实现读工作树当前文件。
"""
import importlib.util
import json
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _old_source():
    return subprocess.check_output(
        ["git", "show", "HEAD:plugins/system-core/tools/file_tools.py"], cwd=ROOT
    )


def _old_kernel(name):
    """HEAD 版 `file_tools` 的 `_load_v2` 从 `Path(__file__).parent` 找同目录内核：

    只拷 `file_tools.py` 会在 import 阶段 `FileNotFoundError`（T-019）。
    内核与 `file_tools.py` 同取 HEAD，保证两版对照只差一个变量。
    """
    return subprocess.check_output(
        ["git", "show", f"HEAD:plugins/system-core/tools/_{name}.py"], cwd=ROOT
    )


def _fixture():
    blocks = []
    for i in range(40):
        body = "".join(f"    step{i}_{j} = {j}\n" for j in range(8))
        blocks.append(f"def task{i}(value):\n{body}    return value\n\n\n")
    return "".join(blocks)


def _ctx(tmp, session="s"):
    return {"workdir": str(tmp), "window_id": "w", "session_id": session, "services": {}}


TARGET_FUNC = 10
INSERT_BEFORE = 20
DELETE_FUNC = 30
APPEND_LINE = 200


def _old_edits(text):
    rows = text.splitlines(keepends=True)
    target_start = TARGET_FUNC * 12
    body = "".join(rows[target_start + 1:target_start + 9])
    new_body = "".join(f"    cached{j} = {j * 2}\n" for j in range(8))
    insert_anchor = rows[INSERT_BEFORE * 12]
    delete_body = "".join(rows[DELETE_FUNC * 12 + 1:DELETE_FUNC * 12 + 3])
    last_anchor = "".join(rows[-4:-2])
    return [
        {"oldString": body, "newString": new_body},
        {"oldString": insert_anchor, "newString": "INSERTED_A = 1\nINSERTED_B = 2\nINSERTED_C = 3\n" + insert_anchor},
        {"oldString": delete_body, "newString": ""},
        {"oldString": "    step0_3 = 3\n", "newString": "    step0_3 = 33\n"},
        {"oldString": last_anchor, "newString": last_anchor + "# appended\n"},
    ]


def _new_edits():
    target_start = TARGET_FUNC * 12 + 1
    return [
        {"action": "replace", "start_line": target_start + 1, "end_line": target_start + 8,
         "text": "".join(f"    cached{j} = {j * 2}\n" for j in range(8))},
        {"action": "insert_before", "line": INSERT_BEFORE * 12 + 1,
         "text": "INSERTED_A = 1\nINSERTED_B = 2\nINSERTED_C = 3\n"},
        {"action": "replace", "start_line": DELETE_FUNC * 12 + 2, "end_line": DELETE_FUNC * 12 + 3, "text": ""},
        {"action": "replace", "start_line": 5, "end_line": 5, "text": "    step0_3 = 33\n"},
        {"action": "insert_after", "line": len(_fixture().splitlines()), "text": "# appended\n"},
    ]


def _estimate_tokens(chars):
    return round(chars / 3.6, 1)  # 中英混合保守估计


def run_old(workdir, text):
    module, ctx = workdir
    lines = text.splitlines(keepends=True)
    total = 0
    for edit in _old_edits(text):
        total += len(edit["oldString"]) + len(edit["newString"])
        result = module._edit_impl(ctx, path="bench.py", **edit)
        if not result.success:
            return False, total, result.error
    return True, total, ""


def run_new(workdir, text):
    module, ctx = workdir
    read = module._read_impl(ctx, path="bench.py")
    ref = (read.data or {}).get("ref")
    edits = _new_edits()
    total = sum(len(item.get("text", "")) + 16 for item in edits)
    result = module._multi_edit_impl(ctx, path="bench.py", ref=ref, edits=edits)
    return result.success, total, result.error or ""


def timed(fn, rounds=20):
    samples = []
    for _ in range(rounds):
        start = time.perf_counter()
        ok, chars, _ = fn()
        samples.append((time.perf_counter() - start) * 1000)
        if not ok:
            return None, chars
    return statistics.median(samples), chars


def main():
    old_bytes = _old_source()
    with tempfile.TemporaryDirectory() as tmp:
        old_path = Path(tmp) / "old_file_tools.py"
        old_path.write_bytes(old_bytes)
        # `_load_v2` 用 `Path(__file__).resolve().parent` 找同目录内核模块
        # （`_file_edit_v2.py` / `_file_read_v2.py`）：临时目录必须一并带上。
        for _name in ("file_edit_v2", "file_read_v2"):
            (Path(tmp) / f"_{_name}.py").write_bytes(_old_kernel(_name))
        OLD = _load("ft_old_ab", old_path)
    NEW = _load("ft_new_ab", ROOT / "plugins/system-core/tools/file_tools.py")
    text = _fixture()

    def prepare(module):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "bench.py").write_text(text, encoding="utf-8", newline="")
        return module, _ctx(tmp)

    # 1) 模型侧编辑参数输出量
    old_chars = sum(len(e["oldString"]) + len(e["newString"]) for e in _old_edits(text))
    new_chars = sum(len(item.get("text", "")) + 16 for item in _new_edits())
    payload = {
        "old_edit_chars": old_chars,
        "new_edit_chars": new_chars,
        "old_tokens_est": _estimate_tokens(old_chars),
        "new_tokens_est": _estimate_tokens(new_chars),
    }

    # 2) 正常路径：成功率与本地耗时
    ok_old, chars_old, err_old = run_old(prepare(OLD), text)
    ok_new, chars_new, err_new = run_new(prepare(NEW), text)
    med_old, _ = timed(lambda: run_old(prepare(OLD), text), rounds=15)
    med_new, _ = timed(lambda: run_new(prepare(NEW), text), rounds=15)
    payload["normal"] = {
        "old_success": ok_old, "old_error": err_old, "old_median_ms": med_old,
        "new_success": ok_new, "new_error": err_new, "new_median_ms": med_new,
    }

    # 3) 无关外部插入
    def unrelated(module):
        module, ctx = prepare(module)
        target = Path(ctx["workdir"]) / "bench.py"
        read = module._read_impl(ctx, path="bench.py")
        ref = (read.data or {}).get("ref")
        padded = "".join(f"pad{i} = {i}\n" for i in range(50)) + text
        target.write_text(padded, encoding="utf-8")
        if module is OLD:
            result = module._edit_impl(ctx, path="bench.py", oldString="    step0_3 = 3\n",
                                      newString="    step0_3 = 33\n")
        else:
            result = module._multi_edit_impl(ctx, path="bench.py", ref=ref, edits=[
                {"action": "replace", "start_line": 5, "end_line": 5, "text": "    step0_3 = 33\n"}])
        return result.success, result.error or ""

    payload["unrelated_external_edit"] = {"old": unrelated(OLD), "new": unrelated(NEW)}

    # 4) 目标区域冲突
    def conflict(module):
        module, ctx = prepare(module)
        target = Path(ctx["workdir"]) / "bench.py"
        read = module._read_impl(ctx, path="bench.py")
        ref = (read.data or {}).get("ref")
        target.write_text(text.replace("    step0_3 = 3\n", "    step0_3 = 999\n"), encoding="utf-8")
        if module is OLD:
            result = module._edit_impl(ctx, path="bench.py", oldString="    step0_3 = 3\n",
                                      newString="    step0_3 = 33\n")
        else:
            result = module._edit_impl(ctx, path="bench.py", ref=ref, edits=[
                {"action": "replace", "start_line": 5, "end_line": 5, "text": "    step0_3 = 33\n"}])
        return result.success, result.error or ""

    payload["target_conflict"] = {"old": conflict(OLD), "new": conflict(NEW)}

    # 5) 未读取区间编辑（安全边界）
    def unread(module):
        module, ctx = prepare(module)
        target = Path(ctx["workdir"]) / "bench.py"
        read = module._read_impl(ctx, path="bench.py", startline=1, endline=20)
        ref = (read.data or {}).get("ref")
        if module is OLD:
            result = module._edit_impl(ctx, path="bench.py", oldString="    step29_7 = 7\n",
                                      newString="    step29_7 = 777\n")
        else:
            result = module._edit_impl(ctx, path="bench.py", ref=ref, edits=[
                {"action": "replace", "start_line": 300, "end_line": 300, "text": "    step29_7 = 777\n"}])
        return result.success, result.error or ""

    payload["edit_unread_range"] = {"old": unread(OLD), "new": unread(NEW)}
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
