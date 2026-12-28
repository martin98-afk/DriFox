"""新增配载及分阶段计价任务。每阶段固定一次交付，第二阶段恢复同一 DriFox 会话。"""

import argparse
import hashlib
import json
import tempfile
from functools import partial
from pathlib import Path
from unittest.mock import patch

from tools.eol_guard import write_text_keep_eol as write

from . import cross_clients
from .challenge_transfer import transfer
from .cross_runtime import score
from .long_runtime import checkpoint, deliver


def prepare_extra(case):
    task = transfer(case)
    prompt = (
        task.work
        + "请阅读"
        + "、".join(task.files)
        + "，将完整实现写入 solution.js。只定义纯函数 function solve(input)，同步返回 JSON 兼容值。"
        "执行环境为 QuickJS，无外部依赖。不要修改输入文件。仅在当前项目内工作，不联网、不委派。"
        "可以在本地运行命令和脚本，完成后简要说明验证情况。"
    )
    digest = hashlib.sha256(json.dumps([prompt, task.files], sort_keys=True).encode()).hexdigest()
    return task, prompt, digest


def run_extra(out: Path, case: str):
    if case not in ("tariff", "packing"):
        raise ValueError("续做阶段必须接在同一会话首轮之后")
    chain = {}
    out.mkdir(exist_ok=True, parents=True)
    cases = ("tariff", "revision") if case == "tariff" else ("packing",)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        root = Path(tmp)
        work = root / "work/hanako"
        work.mkdir(parents=True)
        for stage in cases:
            path = out / f"{stage}-fox.json"
            if path.exists():
                raise FileExistsError(path)
            task, prompt, digest = prepare_extra(stage)
            for k, v in task.files.items():
                target = work / k
                if target.is_symlink():
                    raise RuntimeError("测试文件被替换")
                write(target, v)
            with patch.object(cross_clients, "fox", partial(cross_clients.fox, chain=chain)):
                r = deliver(root, work, "fox", prompt)
            file = work / task.artifact
            source = ""
            if file.is_file() and not file.is_symlink() and file.stat().st_size <= 48000:
                source = file.read_bytes().decode("utf-8", "replace")
            intact = all(
                (work / k).is_file() and not (work / k).is_symlink() and (work / k).read_bytes() == v.encode()
                for k, v in task.files.items()
            )
            grade = score(task, source)
            closed = bool(
                r["done"] and r["metered"] and r["records"][-1].get("finish") == "stop" and chain.get("session")
            )
            r.update(
                turn=1,
                retry=0,
                network_retry=False,
                source=source,
                complete=closed,
                intact=intact,
                passed=closed and intact and grade["valid"] and grade["score"] == 32,
                **grade,
            )
            checkpoint(path, dict(case=stage, digest=digest, rounds=[r], closed=closed, client="fox"))
            print("GRADE", stage, r["score"], r["requests"], r["elapsed_s"], closed, flush=True)
            if not (closed and intact):
                break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--case", choices=["packing", "tariff"], required=True)
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args()
    run_extra(args.out, args.case)
