"""投递状态回放。规格分散在版本记录、路由契约和定时器文档，按最终状态逐例精确比较。"""

import json
from dataclasses import dataclass
from random import Random

from benchmarks.harness.challenge_suite import Challenge


@dataclass
class Entry:
    owner: str
    at: int
    status: str = "ready"
    attempts: int = 0
    key: str = ""

    def finish(self, state):
        self.status = state
        self.key = ""
        self.at = 0
        if state != "done":
            self.owner = ""


def replay(cfg):
    queues = {}
    leaders = {}
    closed = set()

    def lose(e, run, time):
        if e.attempts >= cfg["max"]:
            e.finish("dead")
        else:
            e.owner = leaders[run]
            e.key = ""
            e.status = "ready"
            e.at = time + cfg["backoff"] * e.attempts

    def tick(now):
        for (run, _), e in queues.items():
            if e.status in {"held", "posted"} and e.at <= now:
                lose(e, run, e.at)

    for t, serial, run, kind, name, *args in sorted(cfg["events"], key=lambda row: (row[0], row[1])):
        if t > cfg["now"]:
            break
        tick(t)
        if run in closed:
            continue
        if kind == "end":
            closed.add(run)
            for (r, _), e in queues.items():
                if r == run and e.status in {"ready", "held", "posted"}:
                    e.finish("cancel")
        elif kind == "lead":
            if leaders.get(run) == name:
                continue
            leaders[run] = name
            for (r, _), e in queues.items():
                if r != run:
                    continue
                if e.status == "held":
                    lose(e, run, t)
                elif e.status == "ready":
                    e.owner = name
        elif run in leaders:
            if kind == "new":
                queues.setdefault((run, name), Entry(leaders[run], t))
                continue
            e = queues.get((run, name))
            if not e:
                continue
            if kind == "take":
                if e.status == "ready" and t >= e.at and args[0] == e.owner:
                    e.status = "held"
                    e.attempts += 1
                    e.key = args[1]
                    e.at = t + cfg["lease"]
            elif kind == "drop" and e.status in {"ready", "held"}:
                e.finish("cancel")
            elif args and args[0] == e.key and e.status in {"posted", "held"}:
                if kind == "fail":
                    lose(e, run, t)
                elif kind == "put" and e.status == "held":
                    e.status = "posted"
                    e.at = t + cfg["ack"]
                elif kind == "ack" and e.status == "posted":
                    e.finish("done")
    tick(cfg["now"])
    return [[run, msg, e.status, e.owner, e.attempts, e.at, e.key] for (run, msg), e in sorted(queues.items())]


def _config(rng, idx, steps, now, *, shuffle=True):
    rows = []
    for j, item in enumerate(steps):
        t, op, *rest = item
        run, op = op.split("/") if "/" in op else ("R", op)
        rows.append([t, j + 1, run, op, *rest])
    # 平移时间和替换不具语义的名字。绝对时间非零时必须按真实到期点回退。
    if shuffle:
        offset = rng.randrange(1, 70)
        for row in rows:
            row[0] += offset
        now += offset
        if idx % 2:
            rows.extend([row[:] for row in rows[1::3]])
        rng.shuffle(rows)
    return dict(now=now, max=2 + idx % 2, lease=4, ack=6, backoff=2, events=rows)


def _scenarios():
    begin = [(0, "lead", "A"), (1, "new", "m")]
    held = [*begin, (2, "take", "m", "A", "p")]
    sent = [*held, (3, "put", "m", "p")]
    success = [*sent, (5, "ack", "m", "p")]
    retry = [*held, (8, "take", "m", "A", "q"), (9, "put", "m", "q")]
    specs = {
        "顺序去重": [
            ([(1, "new", "x"), (1, "lead", "A"), (1, "new", "y"), (1, "take", "y", "A", "p")], 1),
            ([*held, (2, "new", "m"), (3, "take", "m", "A", "q"), (4, "ack", "m", "p")], 4),
            ([*success, (6, "new", "m"), (7, "take", "m", "A", "q")], 10),
            ([*held, (3, "fail", "m", "p"), (3, "new", "m"), (6, "take", "m", "A", "q")], 3),
        ],
        "租约时钟": [
            ([*held, (6, "put", "m", "p")], 6),
            ([*held, (40, "take", "m", "A", "q")], 41),
            ([*sent, (9, "ack", "m", "p")], 9),
            ([*sent, (4, "put", "m", "p"), (9, "ack", "m", "p")], 10),
        ],
        "交接路由": [
            ([*held, (3, "lead", "B"), (4, "put", "m", "p"), (4, "take", "m", "B", "q")], 4),
            ([*held, (3, "lead", "A"), (4, "put", "m", "p")], 5),
            ([*held, (5, "lead", "B"), (5, "lead", "C"), (7, "take", "m", "B", "q"), (7, "take", "m", "C", "r")], 8),
            ([*held, (6, "lead", "B"), (9, "lead", "C")], 11),
        ],
        "跨代确认": [
            ([*sent, (4, "lead", "B"), (5, "ack", "m", "p"), (6, "lead", "C")], 11),
            ([*sent, (4, "lead", "B"), (8, "drop", "m")], 8),
            ([*sent, (4, "lead", "B"), (9, "lead", "C"), (11, "take", "m", "C", "q")], 12),
            ([*sent, (4, "lead", "B"), (6, "fail", "m", "p"), (7, "ack", "m", "p")], 7),
        ],
        "重试封顶": [
            ([*retry, (15, "ack", "m", "q")], 15),
            ([*retry, (12, "fail", "m", "q"), (15, "take", "m", "A", "x"), (16, "take", "m", "A", "z")], 17),
            ([*held, (8, "take", "m", "A", "q"), (8, "lead", "B")], 8),
            ([*retry, (10, "ack", "m", "p"), (11, "lead", "A"), (13, "ack", "m", "q")], 17),
        ],
        "终态隔离": [
            ([*sent, (4, "end", ""), (5, "ack", "m", "p"), (6, "lead", "B"), (6, "new", "n")], 20),
            ([*success, (5, "new", "n"), (5, "end", ""), (6, "new", "q")], 20),
            ([*held, (6, "drop", "m"), (7, "new", "m"), (7, "lead", "B")], 12),
            ([*sent, (8, "drop", "m"), (9, "drop", "m"), (10, "ack", "m", "p")], 10),
        ],
        "复合键": [
            ([*held, (1, "Q/lead", "X"), (1, "Q/new", "m"), (2, "Q/take", "m", "X", "p"), (3, "end", "")], 5),
            ([(0, "R:x/lead", "Y"), (0, "R:x/new", "m"), (0, "lead", "A"), (0, "new", "x:m"), (1, "lead", "B")], 5),
            (
                [
                    (0, "__proto__/lead", "X"),
                    (1, "__proto__/new", "constructor"),
                    (1, "__proto__/new", "2"),
                    (1, "__proto__/new", "10"),
                ],
                4,
            ),
            (
                [
                    *success,
                    (2, "Q/lead", "A"),
                    (4, "Q/new", "m"),
                    (5, "Q/new", "y"),
                    (5, "Q/take", "y", "A", "p"),
                    (7, "Q/lead", "B"),
                ],
                9,
            ),
        ],
    }
    return specs, begin, success


def mail(seed):
    rng = Random(13920 + seed)
    specs, begin, success = _scenarios()
    tests = {}
    for section, scenarios in specs.items():
        for i, (steps, now) in enumerate(scenarios):
            cfg = _config(rng, i, steps, now)
            if i == 3:
                cfg["backoff"] = rng.choice([0, 1, 3])
            tests[f"{section}-{i + 1}"] = (cfg, replay(cfg))
    for k in range(4):
        cfg = _config(rng, k, [], 0)
        rows = []
        for i in range(6):
            case = rng.choice(list(specs.values()))
            seq, _ = rng.choice(case)
            for t, op, *rest in seq:
                row = [t + rng.randrange(2), len(rows) + 1, str(i) + op[: op.find("/") + 1], op.split("/")[-1], *rest]
                rows.append(row)
        rng.shuffle(rows)
        cfg.update(now=9 + k, events=rows, lease=2 + k, ack=3 + k, max=1 + k, backoff=k)
        tests[f"混合压力-{k + 1}"] = (cfg, replay(cfg))
    samples = [
        _config(rng, 0, success, 6, shuffle=False),
        _config(rng, 1, [*begin, (2, "lead", "B")], 3, shuffle=False),
    ]
    visible = [dict(input=c, expected=replay(c)) for c in samples]
    return Challenge(
        "mail",
        {
            "wire.md": """V3 格式。输入 {now,max,lease,ack,backoff,events}，时间均为非负整数，max、lease、ack 为正。
事件 [t,seq,run,op,name,...] 先按 t 再按 seq 数字升序。seq 全局唯一但可能重传相同记录，只处理一次。只回放 t<=now，不能依赖输入的顺序。
run 是团队批次。lead 的 name 是队长身份，end 的 name 为空串，其他操作的 name 是邮件 ID。每条邮件仅在 (run,ID) 内唯一。所有标识符都是非空 ASCII 字符串，可能含标点。receipt 为本邮件各次成功领取的唯一字符串。
输出所有曾建立的邮件，每行严格为 [run,ID,状态,owner,累计领取次数,at,receipt]，先 run 后 ID 均按 ASCII 字符串升序。at=下一次可领的绝对时刻（ready，已到期也保留原值）或截止时刻（held、posted）；终态固定 0。仅 held/posted 保留 receipt，其他为空串。owner 规则见路由。""",
            "routing.md": """V3 路由。各 run 初始无队长，第一次 lead 前仅识别 lead/end。end 永久关闭该 run，所有非终态转 cancel，后续事件一律忽略。终态 done/dead/cancel 不变。不存在的邮件只响应 new。同一 run 内再次 new 同一 ID 永远忽略。
new 建 ready，owner 为当时队长，at=t，累计 0。take 后面追加 owner,receipt，仅当 ready 且已到可领时刻且 owner 是当前队长才转 held，累计加一，截止 t+lease。
put/ack/fail 各追加 receipt，必须等于当前有效 receipt。put 只允许 held 转 posted，截止 t+ack。重复 put 不续期。ack 只允许 posted 转 done，done 保留领取的 owner。fail 可让 held/posted 失败。drop 无额外参数，只取消 ready 或 held。dead 与 cancel 的 owner 为空串。其他不满足条件的操作忽略。
lead 换人时所有 ready 改 owner 而不改 at；已经 held 的立刻失败，posted 按修订处理。队长同名重申无影响。""",
            "timers.md": """定时器 V2，冲突处以更新的补丁为准。旧行为为队长切换时收回所有 held 和 posted。
任何操作之前先处理截止时刻 <= t 的所有 held/posted 超时，再执行该操作。末尾推进到 now。超时按原始截止时刻失败，即使之后很久没有事件。
失败时若累计领取次数已达到 max，进入 dead。否则回到 ready，目标为当前队长，保持已领取次数，at=失败时刻 + backoff * 累计领取次数。""",
            "patch.md": """V3 生效补丁。切换时 posted 继续由原队长持有，原 receipt 可继续确认。它之后若失败或超时，重新排队给届时在任者。换人导致 held 失败时，新队长已经生效。lease 和 ack 截止时刻绝不含端点。""",
            "samples.json": json.dumps(visible, separators=(",", ":")),
        },
        "按当前版本的跨团队投递契约写一个可重复回放的纯函数。历史记录会乱序，旧文档有已作废条款，生成截止 now 的完整队列表。",
        "js",
        visible,
        tests,
    )
