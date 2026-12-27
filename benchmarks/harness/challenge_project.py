"""补充对照。原来分开的三种程序共用一个项目、一个总预算，各自有输出和公开回执。"""

from dataclasses import replace
import json

from benchmarks.harness.challenge_suite import Challenge, PATHS, make


class Project(Challenge):
    def __init__(self, seed):
        # 保持各分题的真实语言与业务契约，另取两批隐藏数据。
        super().__init__("project", {}, "", "project", [], {})
        self.parts = {}
        self.variant = seed + 2
        for key in ("mail", "billing", "release"):
            item = make(key, self.variant)
            file = f"{key}.{item.language}"
            assert self.files.keys().isdisjoint(item.files)
            self.files.update(item.files)
            self.parts[file] = replace(item, output_name=file)
        self.deliveries = {name: f"{t.name}.checks.json" for name, t in self.parts.items()}

    @property
    def public(self):
        return {"outputs": {f: {**t.public, "feedback": self.deliveries[f]} for f, t in self.parts.items()}}

    def prompt(self, mode):
        lines = [
            PATHS[mode],
            "在同一个项目完成一次交付，包含三个彼此独立、同等重要的模块。每个模块都要求完整可运行。请自己决定分工、顺序及复核方法，分派时将文件名和工具限制一并告知。",
        ]
        for n, (name, t) in enumerate(self.parts.items(), 1):
            lines.append(f"{n}. {t.work} 阅读 {'、'.join(t.files)}。写 {name}，公开样例回执 {self.deliveries[name]}。")
        lines += [
            "两个 JS 文件均只写 QuickJS 纯函数 function solve(input)，同步返回 JSON 兼容值。无宿主 API，不用模块语法。每个数据集有 1.5 秒、96 MiB 的执行上限。SQL 文件只写一条只读 SQLite 查询，支持窗口函数。",
            "只能用 read 和 write 读写上述文件。每次写入后可读本模块对应的公开样例回执，查看实际输出与预期。可重写对应文件，三个模块独立评分。不加 Markdown 围栏，不能运行命令、联网或嵌套派发。最后由主会话简短说明交付及核查情况。",
        ]
        return "\n".join(lines)

    def grade(self, source):
        outputs = json.loads(source) if source else {}
        return {
            f"{t.name}/{key}": ok
            for file, t in self.parts.items()
            for key, ok in t.grade(outputs.get(file, "")).items()
        }


def timeline(parts):
    """按成功回执重建任一时刻三个文件的分数，不拼接不同时间的最佳版本。"""
    writes = sorted(
        (v["time"], filename, i, v) for filename, part in parts.items() for i, v in enumerate(part["versions"], 1)
    )
    scores = {}
    result = []
    for at, name, i, v in writes:
        scores[name] = v["score"]
        result.append(
            dict(
                time=at,
                file=name,
                version=i,
                actor=v["actor"],
                module_score=v["score"],
                score=sum(scores.values()),
                other_writer_no_read=v["other_writer_no_read"],
            )
        )
    return result
