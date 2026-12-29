"""使用同一份 rules.js，或等价的 Python 规则。"""

import json
import logging
import sys
from pathlib import Path
from time import perf_counter_ns

from zero_app import DEPS, OUTPUT, checkout, mount

logging.disable(logging.WARNING)


def rules_for(mode):
    if mode == "zero_js":
        import quickjs

        engine = quickjs.Context()
        engine.eval(Path(__file__).with_name("rules.js").read_text())
        return [engine.get(name) for name in ("subtotal", "member", "freight", "promo")]
    return [
        lambda n: (399 + n % 137) * (1 + n % 9),
        lambda cents, n: cents * 90 // 100 if n % 3 == 0 else cents,
        lambda cents, n: cents if cents >= 2500 else cents + (900 if n % 5 == 0 else 500),
        lambda cents, n: cents * 75 // 100 if n % 3 == 0 else cents,
    ]


def sample(func, offset):
    total = 0
    start = perf_counter_ns()
    for i in range(offset, offset + 10000):
        total += func(i)
    return perf_counter_ns() - start, total


def main():
    rules = rules_for(sys.argv[1])
    root, remove, provide = mount(rules)
    target = checkout(*rules[:3])
    fn = root[OUTPUT]
    assert fn(30) == target(30)
    print("ready", flush=True)
    data = {"checksum": [fn(i) for i in range(256)], "swap_us": []}
    try:
        cases = {
            "direct": target,
            "bound": fn,
            "lookup": lambda i: root[OUTPUT](i),
            "leaf_direct": rules[0],
            "leaf_bound": root[DEPS[0]],
        }
        for key in cases:
            data[key] = []
        data["sums"] = []
        for trial in range(36):
            sums = {}
            for key in cases if trial % 2 else reversed(cases):
                elapsed, checksum = sample(cases[key], trial * 7919)
                sums[key] = checksum
                if trial >= 5:
                    data[key].append(elapsed / 10000)
            assert sums["direct"] == sums["bound"] == sums["lookup"]
            assert sums["leaf_direct"] == sums["leaf_bound"]
            data["sums"].append(sums["bound"])
        for i in range(110):
            idx = 1 if i % 2 else 3
            expected = checkout(rules[0], rules[idx], rules[2])(30)
            start = perf_counter_ns()
            remove()
            assert root.get(OUTPUT) is None
            remove = provide(idx)
            result = root[OUTPUT](30)
            elapsed = perf_counter_ns() - start
            assert result == expected
            if i >= 10:
                data["swap_us"].append(elapsed / 1000)
            if i == 0:
                try:
                    fn(30)
                except PermissionError:
                    data["saved_callable"] = False
                else:
                    data["saved_callable"] = True
                data["promo"] = [root[OUTPUT](n) for n in range(256)]
    finally:
        root.dispose()
    print(json.dumps(data))


if __name__ == "__main__":
    main()
