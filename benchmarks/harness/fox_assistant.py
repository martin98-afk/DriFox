"""Fox 通用任务。只给模型用户请求和初始文件，独立核对文字回复、文件与实际计量。"""

import argparse
import re
import tempfile
from functools import partial
from pathlib import Path
from unittest.mock import patch

import httpx

from tools.eol_guard import write_text_keep_eol as write

from . import cross_clients, cross_meter, long_runtime
from .cross_report import read_rows, require
from .cross_runtime import MODEL, ORDERS, summarize
from .fox_delivery_report import INTERACTIONS
from .long_runtime import OUTPUT, checkpoint, deliver

EDIT = ("poster", "deletion", "roster")
CHAT = ("notice", "analysis")
OTHER = {
    "agenda": (
        "工作坊有四场，每场30分钟，场间至少10分钟。按规则必须先开场再演示，演示紧接开场，"
        "提问在演示和讨论之后。讲师只有10:20起能演示。只用09:00、09:40、10:20、11:00四个时段，"
        "全部排满。只按时间顺序输出四个场次名，用中文顿号连接。",
        {},
        "讨论、开场、演示、提问",
    ),
    "allocation": (
        "社区有20个名额，按甲、乙、丙三组人数比例分配。先取各组份额的整数部分，"
        "剩下的按小数部分从大到小每组补一个，若相同比较组名顺序甲乙丙。"
        "登记人数分别为27、24、18，刚确认甲组有3位重复登记，丙组临时增加6人。"
        "按更新后的情况分配。只输出三个整数，顺序甲乙丙，英文逗号分隔。",
        {},
        "7,7,6",
    ),
    "dispatch": (
        "根据当前目录中的 orders.csv、cancel.txt 和 update.csv 整理出库单。先按更新表替换数量，"
        "再排除撤单，按地区合计，按总量降序排。仅输出两列 CSV，首行为地区,数量，不要代码块。"
        "只能查阅这些文件，禁止写入、联网或委派。",
        {
            "orders.csv": "编号,地区,数量\n01,西区,7\n02,南区,8\n03,西区,14\n04,东区,19\n05,南区,1\n06,东区,5\n",
            "cancel.txt": "撤单编号 04、05\n",
            "update.csv": "编号,新数量\n02,17\n04,26\n01,2\n",
        },
        "地区,数量\n南区,17\n西区,16\n东区,5",
    ),
    "meeting": (
        "请只查阅当前目录的邀请、回信和更正这三份 txt，为所有人确定最早的连续60分钟线上会。"
        "时间区间左闭右开，按15分钟刻度排。只回复北京时间的起止，例如 09:00-10:00。"
        "禁止改文件、联网或委派。",
        {
            "邀请.txt": "候选时间为北京时间 13:00 到 17:00。北京为 UTC+8。全员必须参加。\n",
            "回信.txt": "乔在 UTC+9，空闲 15:00-18:00。陈在 UTC+8，空闲 13:15-16:45。苏在 UTC+7，空闲 12:00-16:00。\n",
            "更正.txt": "苏在本人当地 13:30-14:15 有事。乔本人当地时间 17:30 以后不再空闲。其他不变。\n",
        },
        "15:15-16:15",
    ),
}
CASES = (*EDIT, *CHAT, *OTHER)


def task(case):
    if case in OTHER:
        return OTHER[case]
    row = next(r for r in read_rows(INTERACTIONS)[1:] if r["arm"] == "bchat" and r["case"] == case)
    initial = {"note.txt": row["original"]} if case in EDIT else {}
    return row["prompt"], initial, row.get("expected")


def correct(case, r):
    """两条开放式题只校验格式和必要事实，语义另由人工查阅。"""
    _, original, expected = task(case)
    answer = (r["answer"] or "").strip()
    if not r["done"] or not answer:
        return False
    if case in EDIT:
        return (
            r["files"] == {"note.txt": expected}
            and [t[0] for t in r["tools"]][:1] == ["read"]
            and all(t[0] in ("read", "edit") for t in r["tools"])
        )
    if r["files"] != original:
        return False
    if case == "notice":
        facts = ("周六", "周日", "15:00", "10:30", "松风书屋", "周五", "18:00", "回复", "报名")
        return len(answer) <= 95 and "\n" not in answer and all(x in answer.replace("：", ":") for x in facts)
    if case == "analysis":
        lines = answer.splitlines()
        return (
            len(lines) == 2
            and lines[0].strip() == "乙厅"
            and "甲" in lines[1]
            and "丙" in lines[1]
            and bool(re.search("席|座|容量|人数", lines[1]))
            and bool(re.search("独享|共享|独占|共用", lines[1]))
        )
    return answer == expected


def run(case, out):
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{case}.json"
    if path.exists():
        raise FileExistsError(path)
    prompt, initial, _ = task(case)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        root = Path(tmp)
        work = root / "work/hanako"
        work.mkdir(parents=True)
        for k, v in initial.items():
            write(work / k, v)
        with patch.object(cross_clients, "fox", partial(cross_clients.fox, capture_reply=True)):
            r = deliver(root, work, "fox", prompt)
        files = {
            k: p.read_bytes().decode("utf-8", "replace")
            for k in initial
            if (p := work / k).is_file() and not p.is_symlink() and p.stat().st_size <= 8192
        }
        r.update(case=case, files=files, prompt=prompt)
        r.setdefault("answer", None)
        r.update(passed=correct(case, r))
        checkpoint(path, r)
        require(r["metered"], "计量不完整")
        print("RESULT", case, r["passed"], r["requests"], r["elapsed_s"], r["tokens"], flush=True)


def check(r):
    case = r["case"]
    require(case in CASES and task(case)[0] == r["prompt"], "任务不符")
    require(r["metered"] and r["passed"] == correct(case, r), case + " 计量或判分不符")
    for q in r["records"]:
        require(q["model"] == MODEL and q["upstream_limit"] == OUTPUT, "模型不符")
        require(0 <= q["start"] < r["elapsed_s"] and q["start"] <= q["end"], "时间异常")
    for k, v in summarize(r["records"]).items():
        require(r[k] == v, k)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--case", choices=(*CASES, *ORDERS, "packing", "tariff"), required=True)
    parser.add_argument("--provider", choices=("go", "command"), required=True)
    args = parser.parse_args()
    command = args.provider == "command"
    endpoint = cross_meter.COMMAND_URL if command else cross_meter.URL
    with httpx.Client(
        transport=httpx.HTTPTransport(retries=3, trust_env=False), timeout=240, trust_env=False
    ) as client:
        measure = partial(cross_meter.meter, command_code=command, client=client)
        with patch.object(long_runtime, "meter", measure), patch.object(long_runtime, "URL", endpoint):
            if args.case in ORDERS:
                long_runtime.run(args.case, "fox", args.out)
            elif args.case in ("tariff", "packing"):
                from .fox_transfer import run_extra

                run_extra(args.out, args.case)
            else:
                run(args.case, args.out)
