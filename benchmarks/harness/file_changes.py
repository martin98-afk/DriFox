"""测量大文件的真实读改写和差异生成。文件构造及独立校验不计时。"""

import json
import time
from importlib import import_module
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from tools.eol_guard import write_text_keep_eol


def measure(tools, root, mode, before, after, old, new):
    samples = []
    for i in range(10):
        path = root / f"{mode}{i}.txt"
        write_text_keep_eol(path, before)
        ctx = {"session_id": f"bench-{mode}-{i}", "workdir": str(root), "services": {}}
        start = time.perf_counter()
        if mode == "read_edit":
            read = tools._read_impl(ctx, path=path.name, startline=59995, endline=60005)
            if not read.success or old not in read.content or not read.data.get("ref"):
                raise RuntimeError("未得到可编辑的原文快照")
            result = tools._edit_impl(ctx, path=path.name, ref=read.data["ref"], oldString=old, newString=new)
        elif mode == "write":
            result = tools._write_impl(ctx, path=path.name, content=after)
        else:
            result = tools._multi_edit_impl(ctx, path=path.name, edits=[{"oldString": old, "newString": new}])
        samples.append((time.perf_counter() - start) * 1000)
        if (
            not result.success
            or path.read_bytes() != after.encode()
            or not all(line in result.diff.splitlines() for line in ("-" + old, "+" + new))
        ):
            raise RuntimeError(f"{mode} 第 {i + 1} 轮未通过文件和差异校验")
        path.unlink()
    return {"tool": mode, "median_ms": round(median(samples[1:]), 2), "samples_ms": [round(t, 2) for t in samples[1:]]}


def main():
    tools = import_module("plugins.system-core.tools.file_tools")
    before = "".join(f"line{i} value-{i}\n" for i in range(120000))
    old, new = "line60000 value-60000", "line60000 fixed-value"
    after = before.replace(old, new)
    with TemporaryDirectory() as tmp:
        for mode in ("read_edit", "write", "multi_edit"):
            print(json.dumps(measure(tools, Path(tmp), mode, before, after, old, new)))


if __name__ == "__main__":
    main()
