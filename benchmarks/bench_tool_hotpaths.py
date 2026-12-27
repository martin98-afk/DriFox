"""交替对照本地工具实现。仅使用可信的本地基线提交，历史模块会在当前进程中执行。"""

import argparse
import importlib.util
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def source(revision, path):
    return subprocess.check_output(["git", "show", f"{revision}:{path.as_posix()}"], cwd=ROOT)


def load(path, name="file_tools_bench"):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    from drifox_zero import configure

    configure(ROOT)
    from loguru import logger
    from plugins.tool_runtime.execution.tool_executor import _brief_args
    from tools.eol_guard import write_text_keep_eol as save

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, help="可信本地 Git 提交")
    args = parser.parse_args()
    baseline = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", args.baseline + "^{commit}"], cwd=ROOT, text=True
    ).strip()
    print("baseline", baseline)
    logger.remove()
    rel = Path("plugins/system-core/tools")
    with tempfile.TemporaryDirectory() as td:
        old = Path(td) / "old"
        old.mkdir()
        for name in ("file_tools.py", "_file_read_v2.py", "_file_edit_v2.py", "_path_utils.py", "_tool_desc.py"):
            f = rel / name
            save(old / f.name, source(baseline, f).decode())
        a = load(old / "file_tools.py")
        b = load(ROOT / rel / "file_tools.py")
        ctx = {"workdir": td, "session_id": "s"}
        sym = Path(td) / "sample.py"
        sym.write_bytes("".join(f"def f{i}():\n    return {i}\n\n" for i in range(2500)).encode())
        src = Path(td) / "widget.py"
        src.write_bytes(source(baseline, Path("plugins/qt_frontend/main_widget.py")))
        print("sample.py", sym.stat().st_size, "widget.py", src.stat().st_size, flush=True)
        files = Path(td) / "files"
        files.mkdir()
        for i in range(3000):
            (files / f"file{i:04}.txt").touch()
        grep = Path(td) / "grep"
        grep.mkdir()
        for i in range(120):
            (grep / f"match{i:04}.txt").write_bytes(b"needle\n" * 4096)

        sparse = Path(td) / "sparse"
        sparse.mkdir()
        for i in range(60):
            save(sparse / f"part{i:03}.txt", "other\n" * 6800 + "needle\n" + "other\n" * 3980)

        def bench(label, action, n=11, prepare=None):
            ts = [[], []]
            for j in range(n + 2):
                for k in (j % 2, 1 - j % 2):
                    if prepare:
                        prepare()
                    start = time.perf_counter_ns()
                    res = action((a, b)[k])
                    ts[k].append((time.perf_counter_ns() - start) / 1e6)
                    assert getattr(res, "success", True), getattr(res, "error", "")
            v, w = (statistics.median(t[2:]) for t in ts)
            print(f"{label:24s}  {v:8.4f}ms -> {w:8.4f}ms  {(w / v - 1) * 100:+.1f}%", flush=True)

        def cold_symbols(module, *, outline=False):
            # 每个样本独立窗口状态，保留操作系统文件缓存，分开测首次解析和同一快照内的复用。
            state = {}
            isolated = {**ctx, "services": {"window_state": {"get": state.get, "set": state.__setitem__}}}
            if outline:
                index = module._read_impl(isolated, path="sample.py", mode="outline")
                assert index.success and "f2499" in index.content
            result = module._read_impl(isolated, path="sample.py", mode="symbols", symbols=["f2499"])
            assert result.success and result.data["ref"] and result.content.endswith("return 2499")
            return result

        bench("cold_symbols_1", cold_symbols)
        bench("cold_outline_then_symbol", lambda m: cold_symbols(m, outline=True))
        for count in (0, 1, 100, 300):
            names = [f"f{x}" for x in range(count)]
            bench(
                f"symbols_{count}" if count else "outline",
                lambda m: m._read_impl(ctx, path="sample.py", mode="symbols" if count else "outline", symbols=names),
            )
        for start in [1, 15000]:
            bench(f"read_{start}", lambda m: m._read_impl(ctx, path="widget.py", startline=start))
        bench("list_3000", lambda m: m._list_impl(ctx, path="files"))
        bench("scan_repo_3000", lambda m: m._scan_repo_impl(ctx, path="files"))
        bench("glob_3000", lambda m: m._glob_impl(ctx, path="files", pattern="*.txt"))
        bench("grep_dense_120", lambda m: m._grep_impl(ctx, path="grep", pattern="needle"))
        bench("grep_files_only_120", lambda m: m._grep_impl(ctx, path="grep", pattern="needle", files_only=True))
        bench("grep_sparse_60", lambda m: m._grep_impl(ctx, path="sparse", pattern="needle"))
        bench("grep_sparse_paths_60", lambda m: m._grep_impl(ctx, path="sparse", pattern="needle", files_only=True))
        bench("grep_nomatch_60", lambda m: m._grep_impl(ctx, path="sparse", pattern="missing"))
        bench("grep_alternatives_60", lambda m: m._grep_impl(ctx, path="sparse", pattern="missing|needle|absent"))
        bench("grep_alt_dense_120", lambda m: m._grep_impl(ctx, path="grep", pattern="missing|needle"))
        bench("grep_word_60", lambda m: m._grep_impl(ctx, path="sparse", pattern=r"\bneedle\b"))
        bench("grep_regex_miss_60", lambda m: m._grep_impl(ctx, path="sparse", pattern=r"^\s*missing\s+"))
        target = Path(td) / "edit.txt"
        before = "".join(f"line{i:04}=original\n" for i in range(500)).encode()
        edits = [dict(oldString=f"line{i:04}=original", newString=f"line{i:04}=changed") for i in range(500)]

        def prepare_edit():
            target.write_bytes(before)
            for mod in (a, b):
                mod._mtimes_state().pop(str(target), None)

        bench("multi_edit_500", lambda m: m._multi_edit_impl(ctx, path=target.name, edits=edits), prepare=prepare_edit)
        assert target.read_bytes() == before.replace(b"original", b"changed")
        log_args = {"edits": [{"oldString": "A" * 1000, "newString": "B" * 1000} for _ in range(500)]}
        oldexec = old / "oldexec.py"
        save(oldexec, source(baseline, Path("plugins/tool_runtime/execution/tool_executor.py")).decode())
        a = load(oldexec, "plugins.tool_runtime.execution._bench_old")._brief_args
        b = _brief_args
        bench("batch_log_preview_500", lambda f: f(log_args), 101)


if __name__ == "__main__":
    main()
