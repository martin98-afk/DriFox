# Pulse 请求回放台

Pulse 把一批请求日志做成可在本地打开的单文件 HTML 报告。报告支持按接口筛选、在延迟与失败率之间切换、点异常时段定位峰值、用方向键逐窗检查和导出完整汇总 JSON。报告不引用外部资源。

## 独立运行

需要 Python 3.14+、支持 TypeScript 原生类型擦除的 Node.js（建议 24+）和可运行 Foundation 脚本的 Swift 工具链。先确认这两套本机工具可信。从 DriFox 仓库根目录执行下列命令，或在只装有 `drifox-zero` 的环境中把脚本路径换成示例所在位置。示例在源码的 `examples/pulse/` 中，需要与发行包分开复制。

```bash
uv pip install ./drifox-zero
python drifox-zero/examples/pulse/replay.py \
  --node "$(command -v node)" --swift "$(command -v swift)" \
  --out pulse.html
```

只检查或运行单个请求时，可在安装后进入本目录，使用 Zero CLI。下列命令只为本次执行使用可信 PATH 中的 Node.js 和 Swift。

```bash
zero inspect pulse-report --with-deps --json
zero test pulse-report --with-deps --use-path --strict
zero run pulse-report analyze --with-deps --use-path --args '[[{"id":"a","route":"/chat","at":100,"ms":1200,"status":429}]]' --json
```

用浏览器打开 `pulse.html`。默认使用固定种子的模拟数据，7,019 条输入有 19 条重复、3 条无效。6,997 条有效请求中有 157 次失败，全局 P95 为 1,097 ms，按阈值识别出三段异常。页面按 UTC+8 展示时间。

加上 `--watch` 后，程序每 0.8 秒核对已选择的服务源码、清单、报告模板和输入文件，成功后替换输出文件。刷新浏览器即可看到结果。试载失败时保留上次报告。要增加或移除必需服务，核对清单后重启。修改宿主脚本本身也需要重启。

## 读取自己的请求日志

使用 `--input requests.jsonl --p95 800 --error-pct 5`。每行一条请求，空行忽略。下面三行可以直接存入 JSONL 文件。

```jsonl
{"id":"a","at":1798506000,"route":"/v1/chat","ms":320,"status":200}
{"id":"b","at":1798506060,"route":"/v1/search","ms":450,"status":429}
{"id":"c","at":1798506120,"route":"/v1/chat","ms":1100,"status":503}
```

- `id` 为非空字符串，最长 96 个 UTF-16 码元。相同 ID 保留输入顺序中的第一条有效记录。
- `at` 为 1970 至 2099 年的 Unix 整秒，`ms` 为 0 到 3,600,000 的整数，`status` 为 100 到 599 的整数。失败按 429 和 5xx 统计。
- `route` 使用已去掉参数的接口名，允许 1 到 64 个 ASCII 字母、数字、下划线、点、冒号、短横线或斜线。报告和导出保留接口名，不包含请求 ID 和请求正文。
- 每批至多 10,000 行非空记录、24 个不同接口。输入文件和每条进程消息分别受 4 MiB 限制。全部无效时不生成报告。
- 窗口起点向下对齐到分钟，自动选择整分钟宽度，最多 60 窗。分位数取升序第 `ceil(p × n)` 个值。汇总直接使用全部请求。窗口 P95 或失败率严格超过阈值时记为异常，相邻异常窗合并，空窗打断连续性。

## 四个插件怎样协作

| 插件 | 入口 | 责任 |
| --- | --- | --- |
| pulse-report | Python · `analyze(rows, limits=None)` | 校验阈值，依次调用清洗与判定服务，组合报告 |
| pulse-ingest | TypeScript · `normalize(rows)` | 校验、去重、按时间排序，移除 ID 和额外字段 |
| pulse-policy | Python · `evaluate(events, limits)` | 注入统计服务，判定超限，合并连续异常 |
| pulse-stats | Swift · `aggregate(events)` | 按全局、接口和时间窗计算 P50、P95、P99 与失败量 |

入口只直接依赖 ingest 和 policy。policy 再依赖 stats。清单的 `dependencies.plugins` 给出加载关系，`capabilities` 声明可使用与可发布的服务，Python 入口的 `inject` 负责在服务就绪后绑定。Node 和 Swift 经标准输入输出收发 JSON，不反向调用宿主。服务在可信的本机环境执行，运行时路径由调用方明确传入。子进程继承当前用户的操作系统权限。

下面的 Python 代码直接调用四个插件，无需 DriFox 应用、Qt、npm 包或全局环境变量。

```python
import asyncio
from pathlib import Path
from shutil import which
from drifox_zero import ServiceProject

async def main():
    target = Path("drifox-zero/examples/pulse/pulse-report")
    runtimes = {("pulse-ingest", "node"): which("node"), ("pulse-stats", "swift"): which("swift")}
    async with ServiceProject(target, runtimes=runtimes) as project:
        rows = [{"id": "a", "route": "/chat", "at": 100, "ms": 1200, "status": 429}]
        result = await project.call("analyze", rows)
        print(result["series"][0]["incidents"])

asyncio.run(main())
```

## 可选的 DriFox 宿主开发命令

下面的命令需要 DriFox 源码和宿主开发环境。先检查依赖，再做真实试载，最后调用业务。默认只检查目标目录，显式加 `--with-deps` 会递归选择必需的同级服务。

```bash
app=drifox-zero/examples/pulse/pulse-report
python cli.py plugin check "$app" --with-deps --strict
python cli.py plugin test "$app" --with-deps --strict \
  --runtime-for pulse-ingest="$(command -v node)" --runtime-for pulse-stats="$(command -v swift)"
python cli.py plugin run "$app" analyze --with-deps \
  --runtime-for pulse-ingest="$(command -v node)" --runtime-for pulse-stats="$(command -v swift)" \
  --args '[[{"id":"a","route":"/chat","at":100,"ms":1200,"status":429}]]'
```
