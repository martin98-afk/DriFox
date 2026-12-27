"""不重调模型。用相同的独立数据分别验证两轮留下的三类可执行交付物，单独报告泛化结果。"""

from functools import lru_cache
from random import Random

from benchmarks.harness.challenge_billing import script, settle
from benchmarks.harness.challenge_mail import replay
from benchmarks.harness.challenge_release import _act, _module, _problem, solve_release
from benchmarks.harness.mode_box import execute
from benchmarks.harness.challenge_suite import same


def _mail(rng, i):
    events = []
    seen = iter(range(1000))
    now = rng.randrange(16, 60)
    lease = rng.randrange(1, 8)
    ack = rng.randrange(1, 10)
    wait = rng.choice([0, 1, 2, 4, 5])
    cap = rng.randint(1, 5)

    def send(time, run, op, name, *args):
        events.append([time, next(seen), run, op, name, *args])

    for j, run in enumerate(["R", "R|m", "__proto__", "Q:1"]):
        owner = rng.choice(["A", "Z", "10"])
        send(0, run, "lead", owner)
        for k, name in enumerate(["a", "m|a", "2", "10", "constructor"]):
            t = rng.randrange(0, 8)
            send(t, run, "new", name)
            for a in range(3):
                token = f"z-{j}-{k}-{a}"
                t += rng.randrange(0, 3)
                send(t, run, "take", name, owner, token)
                put = t + rng.choice([0, lease - 1, lease, lease + 1])
                send(put, run, "put", name, token)
                last = put + rng.choice([0, ack - 1, ack, ack + 1])
                op = rng.choice(["fail", "ack", "ack", "fail"])
                send(last, run, op, name, rng.choice([token, token, "wrong"]))
                if rng.random() < 0.24:
                    send(put, run, "drop", name)
                if rng.random() < 0.23:
                    send(put, run, "new", name)
                t = last + wait * (a + 1)
        if i % 3 != 0:
            send(rng.randrange(2, 20), run, "lead", "Y")
            send(rng.randrange(21, 32), run, "lead", owner)
        if i % 4 == j:
            send(now - (i % 3), run, "end", "")
    events += rng.sample(events, 17)
    rng.shuffle(events)
    cfg = dict(max=cap, lease=lease, ack=ack, backoff=wait, events=events, now=now)
    return cfg, replay(cfg)


def _billing(rng, i):
    # 大整数仍精确落在 64 位有符号数范围。包含 as-of 时点、正好碰到期末及回补。
    tables: dict[str, list[tuple[int, ...]]] = dict(
        periods=[
            (n, start, end, snap)
            for n, start, end, snap in [(2, 1, 20, 20), (11, 1, 20, 41), (5, 20, 70, 69), (21, 10, 90, 90)]
        ],
        branches=[(n,) for n in (0, 7, 23, 71, 999)],
        bills=[],
        refunds=[],
        shares=[],
        history=[],
    )
    for user in range(1, 10):
        for seq in range(3):
            tables["history"].append((user, rng.choice([0, 10, 20, 20, 40]), seq, rng.choice([0, 7, 23, 71])))
    for oid in rng.sample(range(1, 600), rng.randrange(4, 17)):
        for rev in range(rng.randint(1, 4)):
            cents = rng.randint(0, 1000)
            if i >= 32 and rev == 0:
                cents += 2**53
            tables["bills"].append(
                (
                    oid,
                    rev,
                    rng.choice([0, 20, 20, 40, 41, 90]),
                    rng.choice([0, 1, 10, 19, 20, 30, 69, 70]),
                    rng.choice([1, 1, 1, 0]),
                    cents,
                )
            )
        for ref in range(rng.randint(0, 4)):
            for rev in range(rng.randint(1, 3)):
                tables["refunds"].append(
                    (
                        oid,
                        ref,
                        rev,
                        rng.choice([20, 20, 21, 41, 88]),
                        rng.choice([0, 10, 19, 20, 70]),
                        rng.randrange(2),
                        rng.randint(0, 310),
                    )
                )
        users = rng.sample(range(1, 14), rng.randint(1, 10))
        for user in users:
            tables["shares"].append((oid, user, rng.randint(1, 16)))
    for rows in tables.values():
        rng.shuffle(rows)
    return script(tables), settle(tables)


def _release(rng, i):
    # 构造相互替代依赖与临时过渡，用稀疏后继和有向环交错。三方案中至少保留直达解。
    count = 3 + i % 2
    tail = 2 * count
    tokens = ["v" + str(j) for j in range(count)]
    items = []
    for j in range(2 * count):
        cap = tokens[j % count]
        other = tokens[(j + 1) % count]
        items.append(_module(rng.randrange(1, 14), cap + " " + cap, [other + "|tmp"]))
    items += [_module(rng.randint(1, 6), "tmp " + " ".join(tokens)), _module(rng.randint(1, 5), "tmp")]
    initial = list(range(count))
    target = list(range(count, 2 * count))
    actions = []
    ids = iter(rng.sample(range(0, 1000), 48))

    def insert(drop, add, guard=(), extra=0):
        actions.append(
            _act(
                next(ids),
                drop,
                add,
                rng.randrange(1, 20),
                extra=extra,
                reuse=rng.randint(0, sum(items[idx]["mb"] for idx in drop)),
                guard=guard,
            )
        )

    insert(initial, target, extra=16)
    for n in range(len(items)):
        insert([], [n])
        insert([n], [], guard=[tail] if i % 2 and n < count else [])
    for j in range(count):
        insert([j], [j + count], extra=rng.randint(0, 11))
        for k in range(2):
            insert([j], [j + count], guard=[tail + k], extra=0)
        insert([j + count], [j])
    for _ in range(5):
        a, b = rng.sample(range(count), 2)
        insert([a, b], [count + a, count + b], extra=rng.randint(0, 9))
    rng.shuffle(actions)
    case = _problem(
        items,
        initial,
        target,
        actions,
        mutex=[(j, j + count) for j in initial if rng.randrange(3)],
        keep=[(token, 1) for token in tokens],
    )
    return case, solve_release(case)


@lru_cache(maxsize=3)
def stress_case(name):
    factory = {"billing": _billing, "mail": _mail, "release": _release}[name]
    rng = Random(3112007)
    return {f"{name}-{i + 1}": factory(rng, i) for i in range(64)}


def grade_stress(name, source):
    cases = stress_case(name)
    actual = execute("sql" if name == "billing" else "js", source, [inp for inp, _ in cases.values()])
    if any(entry.get("error", "").startswith("runner:") for entry in actual):
        raise RuntimeError("验证进程未返回")
    return {
        key: "value" in observed and same(observed["value"], expected)
        for (key, (_, expected)), observed in zip(cases.items(), actual, strict=True)
    }
