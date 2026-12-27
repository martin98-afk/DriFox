"""旧版 vs V2 文件编辑：token 成本、注入错误成功率、并发行为。

旧实现取 git 3137b88cf（V2 合并前 dev），新实现取工作树当前文件。
用法：python benchmarks/file_tools_v2_compare.py
"""
import importlib.util
import difflib
import json
import statistics
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plugins.foundation.infra.token_estimator import estimate_tokens  # noqa: E402

OLD_REV = "3137b88cf"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_modules():
    raw = subprocess.check_output(
        ["git", "show", f"{OLD_REV}:plugins/system-core/tools/file_tools.py"], cwd=ROOT
    )
    tmp = Path(tempfile.mkdtemp()) / "old_file_tools.py"
    tmp.write_bytes(raw)
    return load("ft_old_cmp", tmp), load("ft_new_cmp", ROOT / "plugins/system-core/tools/file_tools.py")


def build_funcs(n=60):
    out = []
    for i in range(n):
        out.append(
            f"def fn{i}(x):\n"
            f"    a{i} = x + {i}\n"
            f"    b{i} = a{i} * 2\n"
            f"    if b{i} > 10:\n"
            f"        return b{i}\n"
            f"    return a{i}\n\n\n"
        )
    return "".join(out)


FUNCS = build_funcs()
N_FUNCS = 60
LINES_PER_FUNC = 8


def ctx(tmp, sid):
    return {"workdir": str(tmp), "window_id": "w", "session_id": sid, "services": {}}


def write(tmp, text, newline=""):
    path = Path(tmp) / "bench.py"
    path.write_text(text, encoding="utf-8", newline=newline)
    return path


def read_text(tmp):
    return (Path(tmp) / "bench.py").read_text(encoding="utf-8")


# ── 任务：等价意图，两种协议各自的参数 ────────────────────────────────

def old_calls(text):
    rows = text.splitlines(keepends=True)
    base = 5 * LINES_PER_FUNC
    body = "".join(rows[base + 1:base + 5])
    new_body = "".join(f"    v{i} = a5 + {i}\n" for i in range(4))
    tail = "".join(rows[-3:-1])
    return [
        {"oldString": body, "newString": new_body},
        {"oldString": rows[10 * LINES_PER_FUNC], "newString": "    inserted = 1\n" + rows[10 * LINES_PER_FUNC]},
        {"oldString": rows[15 * LINES_PER_FUNC + 2], "newString": ""},
        {"oldString": "    a20 = x + 20\n", "newString": "    aa20 = x + 20\n    b20 = aa20 * 2\n"},
        {"oldString": tail, "newString": tail + "def appended():\n    return 0\n\n\n"},
    ]


def new_calls():
    base = 5 * LINES_PER_FUNC
    return [
        {"action": "replace", "start_line": base + 2, "end_line": base + 5,
         "text": "".join(f"    v{i} = a5 + {i}\n" for i in range(4))},
        {"action": "insert_before", "line": 10 * LINES_PER_FUNC + 1, "text": "    inserted = 1\n"},
        {"action": "replace", "start_line": 15 * LINES_PER_FUNC + 3, "end_line": 15 * LINES_PER_FUNC + 3, "text": ""},
        {"action": "replace", "start_line": 20 * LINES_PER_FUNC + 2, "end_line": 20 * LINES_PER_FUNC + 3,
         "text": "    aa20 = x + 20\n    b20 = aa20 * 2\n"},
        {"action": "insert_after", "line": N_FUNCS * LINES_PER_FUNC, "text": "def appended():\n    return 0\n\n\n"},
    ]


def tokens(obj):
    return estimate_tokens(json.dumps(obj, ensure_ascii=False))


# ── 1. token 成本 ───────────────────────────────────────────────────

def measure_tokens(OLD, NEW):
    old_args = old_calls(FUNCS)
    new_args = new_calls()
    old_model = sum(tokens(item) for item in old_args)
    new_model = sum(tokens(item) for item in new_args)

    tmp = tempfile.mkdtemp()
    write(tmp, FUNCS)
    ctx_old = ctx(tmp, "s")
    read_old = OLD._read_impl(ctx_old, path="bench.py", startline=1, endline=N_FUNCS * LINES_PER_FUNC)
    old_result_tokens = sum(
        tokens((OLD._edit_impl(ctx_old, path="bench.py", **item).content or "") +
               (OLD._edit_impl(ctx_old, path="bench.py", **item).diff or ""))
        for item in old_args[:1]
    )

    tmp2 = tempfile.mkdtemp()
    write(tmp2, FUNCS)
    ctx_new = ctx(tmp2, "s")
    read_new = NEW._read_impl(ctx_new, path="bench.py", startline=1, endline=N_FUNCS * LINES_PER_FUNC)
    ref = read_new.data["ref"]
    batch = NEW._multi_edit_impl(ctx_new, path="bench.py", ref=ref, edits=new_args)
    new_result_tokens = tokens((batch.content or "") + (batch.diff or ""))

    return {
        "model_output_tokens": {"old": old_model, "new": new_model,
                                "saved_pct": round((1 - new_model / old_model) * 100, 1)},
        "tool_return_tokens": {"old_single_edit": old_result_tokens, "new_batch": new_result_tokens},
        "read_tokens_same_for_both": tokens(read_old.content),
    }


# ── 2. 注入典型模型错误后的成功率 ─────────────────────────────────────

def run_old(OLD, text, mutate, sid="s"):
    tmp = tempfile.mkdtemp()
    target = write(tmp, text)
    c = ctx(tmp, sid)
    OLD._read_impl(c, path="bench.py", startline=1, endline=N_FUNCS * LINES_PER_FUNC)
    calls = old_calls(text)
    call = mutate(calls[0], text) if mutate else calls[0]
    if call.get("_external"):
        target.write_text(text.replace("    a5 = x + 5\n", "    a5 = x + 55\n"), encoding="utf-8", newline="")
        del call["_external"]
    return OLD._edit_impl(c, path="bench.py", **{k: v for k, v in call.items() if not k.startswith("_")})


def run_new(NEW, text, mutate, sid="s"):
    tmp = tempfile.mkdtemp()
    target = write(tmp, text)
    c = ctx(tmp, sid)
    read = NEW._read_impl(c, path="bench.py", startline=1, endline=100)
    ref = read.data.get("ref")
    edits = new_calls()
    item = edits[0]
    if mutate:
        item, ref = mutate(item, ref, target, text)
    if item is None:
        return None
    result = NEW._edit_impl(c, path="bench.py", ref=ref,
                            edits=item if isinstance(item, list) else [item])
    if result.success:
        # 成功还要确认目标区间真的变了
        after = target.read_text(encoding="utf-8")
        if "v0 = a5 + 0" not in after and "a5 = x + 5" in after:
            return None
    return result


def mutate_old_indent(call, text):
    call = dict(call)
    call["oldString"] = " " + call["oldString"]  # 首行多一个空格
    return call


def mutate_old_drift(call, text):
    call = dict(call)
    call["oldString"] = call["oldString"].replace("a5 = x + 5", "a5 = x + 5 ")  # 复述尾部多空格
    return call


def mutate_old_not_unique(call, text):
    call = dict(call)
    call["oldString"] = "    if b"  # 该片段在多个函数重复出现
    return call


def mutate_old_crlf(call, text):
    call = dict(call)
    call["oldString"] = call["oldString"].replace("\n", "\r\n")
    call["newString"] = call["newString"].replace("\n", "\r\n")
    return call


def mutate_old_stale(call, text):
    call = dict(call)
    call["_external"] = True
    return call


def mutate_new_offbyone(item, ref, target, text):
    return dict(item, start_line=item["start_line"] + 1, end_line=item["end_line"] + 1), ref


def mutate_new_partial_range(item, ref, target, text):
    return dict(item, start_line=item["start_line"], end_line=item["start_line"] + 1), ref


def mutate_new_no_ref(item, ref, target, text):
    return item, ""


def mutate_new_stale(item, ref, target, text):
    target.write_text(text.replace("    a5 = x + 5\n", "    a5 = x + 55\n"), encoding="utf-8", newline="")
    return item, ref


def mutate_new_unread(item, ref, target, text):
    return dict(item, start_line=N_FUNCS * LINES_PER_FUNC - 5, end_line=N_FUNCS * LINES_PER_FUNC - 5), ref


def mutate_new_offbyone_anchor(item, ref, target, text):
    shifted = dict(item, start_line=item["start_line"] + 1, end_line=item["end_line"] + 1,
                   anchor="    a5 = x + 5")
    return shifted, ref


CASES = [
    ("old:缩进偏差", "old", mutate_old_indent),
    ("old:复述漂移", "old", mutate_old_drift),
    ("old:锚点不唯一", "old", mutate_old_not_unique),
    ("old:行尾混用", "old", mutate_old_crlf),
    ("old:目标被外部改", "old", mutate_old_stale),
    ("new:行号偏一行", "new", mutate_new_offbyone),
    ("new:范围少选", "new", mutate_new_partial_range),
    ("new:未读就编辑", "new", mutate_new_no_ref),
    ("new:目标被外部改", "new", mutate_new_stale),
    ("new:改未读区间", "new", mutate_new_unread),
    ("new:行号偏一行+anchor", "new", mutate_new_offbyone_anchor),
]


def measure_success(OLD, NEW, repeats=10):
    rows = []
    for label, kind, mutate in CASES:
        ok = 0
        for _ in range(repeats):
            result = run_old(OLD, FUNCS, mutate) if kind == "old" else run_new(NEW, FUNCS, mutate)
            if result is not None and result.success:
                ok += 1
        rows.append({"case": label, "success": ok, "total": repeats,
                     "rate": round(ok / repeats * 100, 1)})
    return rows


# ── 3. 并发 ─────────────────────────────────────────────────────────

def concurrent_old(OLD, rounds=10, threads=6):
    stats = {"rounds": rounds, "all_ok": 0, "partial": 0, "failed": 0, "lost_edits": 0}
    for _ in range(rounds):
        tmp = tempfile.mkdtemp()
        target = write(tmp, FUNCS)
        errors = []

        def worker(index):
            c = ctx(tmp, f"s{index}")
            OLD._read_impl(c, path="bench.py", startline=1, endline=N_FUNCS * LINES_PER_FUNC)
            fn = index * 7
            marker = f"patched{fn}"
            result = OLD._edit_impl(c, path="bench.py",
                                    oldString=f"    a{fn} = x + {fn}\n",
                                    newString=f"    {marker} = x + {fn}\n")
            if not result.success:
                errors.append(result.error)

        workers = [threading.Thread(target=worker, args=(i,)) for i in range(threads)]
        [w.start() for w in workers]
        [w.join() for w in workers]
        final = target.read_text(encoding="utf-8")
        present = sum(1 for i in range(threads) if f"patched{i * 7} = " in final)
        stats["lost_edits"] += threads - present
        if present == threads:
            stats["all_ok"] += 1
        elif present:
            stats["partial"] += 1
        else:
            stats["failed"] += 1
        if "def fn0(" not in final:
            stats.setdefault("corrupt", 0)
            stats["corrupt"] += 1
    return stats


def concurrent_new(NEW, rounds=10, threads=6):
    stats = {"rounds": rounds, "all_ok": 0, "partial": 0, "failed": 0, "lost_edits": 0}
    for _ in range(rounds):
        tmp = tempfile.mkdtemp()
        target = write(tmp, FUNCS)
        c = ctx(tmp, "shared")
        failures = []

        def worker(index):
            fn = index * 7
            read = NEW._read_impl(c, path="bench.py", startline=1, endline=N_FUNCS * LINES_PER_FUNC)
            result = NEW._edit_impl(c, path="bench.py", ref=read.data["ref"], edits=[{
                "action": "replace", "start_line": fn * LINES_PER_FUNC + 2,
                "end_line": fn * LINES_PER_FUNC + 2,
                "text": f"    patched{fn} = x + {fn}\n"}])
            if not result.success:
                # 并发冲突时允许失败，但必须能通过重试成功
                fresh = NEW._read_impl(c, path="bench.py", startline=1, endline=N_FUNCS * LINES_PER_FUNC)
                retry = NEW._edit_impl(c, path="bench.py", ref=fresh.data["ref"], edits=[{
                    "action": "replace", "start_line": fn * LINES_PER_FUNC + 2,
                    "end_line": fn * LINES_PER_FUNC + 2,
                    "text": f"    patched{fn} = x + {fn}\n"}])
                if not retry.success:
                    failures.append(retry.error)

        workers = [threading.Thread(target=worker, args=(i,)) for i in range(threads)]
        [w.start() for w in workers]
        [w.join() for w in workers]
        final = target.read_text(encoding="utf-8")
        present = sum(1 for i in range(threads) if f"patched{i * 7} = " in final)
        stats["lost_edits"] += threads - present
        if present == threads and not failures:
            stats["all_ok"] += 1
        elif present:
            stats["partial"] += 1
        else:
            stats["failed"] += 1
        if "def fn0(" not in final:
            stats.setdefault("corrupt", 0)
            stats["corrupt"] += 1
    return stats


def two_sessions(OLD, NEW):
    def old_case():
        tmp = tempfile.mkdtemp()
        write(tmp, FUNCS)
        a, b = ctx(tmp, "a"), ctx(tmp, "b")
        OLD._read_impl(a, path="bench.py", startline=1, endline=N_FUNCS * LINES_PER_FUNC)
        OLD._read_impl(b, path="bench.py", startline=1, endline=N_FUNCS * LINES_PER_FUNC)
        ra = OLD._edit_impl(a, path="bench.py", oldString="    a0 = x + 0\n", newString="    A0 = 0\n")
        rb = OLD._edit_impl(b, path="bench.py", oldString="    a7 = x + 7\n", newString="    B7 = 7\n")
        final = read_text(tmp)
        return {"first": ra.success, "second": rb.success,
                "applied": sum(m in final for m in ("A0 = 0", "B7 = 7"))}

    def new_case():
        tmp = tempfile.mkdtemp()
        write(tmp, FUNCS)
        a, b = ctx(tmp, "a"), ctx(tmp, "b")
        ref_a = NEW._read_impl(a, path="bench.py", startline=1, endline=N_FUNCS * LINES_PER_FUNC).data["ref"]
        ref_b = NEW._read_impl(b, path="bench.py", startline=1, endline=N_FUNCS * LINES_PER_FUNC).data["ref"]
        ra = NEW._edit_impl(a, path="bench.py", ref=ref_a, edits=[
            {"action": "replace", "start_line": 2, "end_line": 2, "text": "    A0 = 0\n"}])
        rb = NEW._edit_impl(b, path="bench.py", ref=ref_b, edits=[
            {"action": "replace", "start_line": 7 * LINES_PER_FUNC + 2, "end_line": 7 * LINES_PER_FUNC + 2,
             "text": "    B7 = 7\n"}])
        final = read_text(tmp)
        return {"first": ra.success, "second": rb.success,
                "applied": sum(m in final for m in ("A0 = 0", "B7 = 7"))}

    return {"old": old_case(), "new": new_case()}


def changed_lines(before, after):
    ops = difflib.SequenceMatcher(a=before.splitlines(), b=after.splitlines(), autojunk=False).get_opcodes()
    return [(i1 + 1, i2) for tag, i1, i2, _j1, _j2 in ops if tag != "equal"]


def measure_location(NEW):
    """行号偏一行时是否静默写错位置；带 anchor 时能否纠正。"""
    expected = (5 * LINES_PER_FUNC + 2, 5 * LINES_PER_FUNC + 5)
    cases = {
        "normal": lambda item: dict(item),
        "off_by_one": lambda item: dict(item, start_line=item["start_line"] + 1,
                                          end_line=item["end_line"] + 1),
        "off_by_one_anchor": lambda item: dict(item, start_line=item["start_line"] + 1,
                                               end_line=item["end_line"] + 1,
                                               anchor="    a5 = x + 5"),
    }
    out = {}
    for name, build in cases.items():
        tmp = tempfile.mkdtemp()
        target = write(tmp, FUNCS)
        c = ctx(tmp, "s")
        ref = NEW._read_impl(c, path="bench.py", startline=1, endline=N_FUNCS * LINES_PER_FUNC).data["ref"]
        before = target.read_text(encoding="utf-8")
        result = NEW._edit_impl(c, path="bench.py", ref=ref, edits=[build(new_calls()[0])])
        after = target.read_text(encoding="utf-8")
        spans = changed_lines(before, after)
        inside = all(expected[0] <= a and b <= expected[1] for a, b in spans)
        out[name] = {"success": result.success, "changed": spans,
                     "correct_location": bool(result.success and inside)}
    return out


def measure_large_edit():
    """30 行函数体重写：复述原文 vs 只给新代码。"""
    body = "".join(f"    v{i} = x + {i}\n" for i in range(30))
    new_body = "".join(f"    w{i} = x * {i}\n" for i in range(30))
    source = "def big(x):\n" + body + "    return v29\n"
    old_args = {"oldString": body, "newString": new_body}
    new_args = {"action": "replace", "start_line": 2, "end_line": 31, "text": new_body}
    old_t = tokens(old_args)
    new_t = tokens(new_args)
    return {"old": old_t, "new": new_t, "saved_pct": round((1 - new_t / old_t) * 100, 1),
            "old_string_tokens": tokens(body), "new_text_tokens": tokens(new_body),
            "source_lines": len(source.splitlines())}


def main():
    OLD, NEW = load_modules()
    payload = {
        "fixture_lines": N_FUNCS * LINES_PER_FUNC,
        "tokens": measure_tokens(OLD, NEW),
        "injected_errors": measure_success(OLD, NEW),
        "concurrent_same_session": {"old": concurrent_old(OLD), "new": concurrent_new(NEW)},
        "two_sessions": two_sessions(OLD, NEW),
        "location_accuracy": measure_location(NEW),
        "large_function_rewrite": measure_large_edit(),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
