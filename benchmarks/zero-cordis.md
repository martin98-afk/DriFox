# drifox-zero 与 Cordis 4 对照验证

2026-12-27，macOS arm64，CPython 3.14.6，Node.js 25.8.1，npm 包 `cordis@4.0.0-rc.16`。原版引擎取自 `9d2d73e61`。同一台机器、同一套场景，分别运行 Python 和 Node 实现。计时包含服务发布、消费方实际执行和清理。各场景都检查结果或执行顺序。样本不含进程启动、插件下载、网络请求、模型推理或界面绘制。

**结果**　独立 Context 四个场景的 P50 较旧版下降 14.3% 至 45.3%。独立 Context 与应用能力池的八项同步测试中，Zero 的 P50 均低于 Cordis 4。应用能力池本来就有优势，与旧版相比这四项 P50 在 −0.4% 至 +2.1% 之间，不能归为本次提速。默认异步循环仍落后。macOS 的可选独立循环在两个异步场景的 P50 和 P95 均领先，加入本机 TCP 往返后领先幅度缩小。

## 同步调用

每个场景各运行 6 组，轮换三方进程启动顺序。每组预热 20 轮后记录 100 轮。表内是各组 P50、P95 的中位数，单位均为毫秒。每次计时覆盖整组消费者。百分比按未舍入的 P50 计算。最后一列统计当前 Zero 在 6 组中的 P50 领先次数。

| 接口与消费者数 | 旧 Zero P50 / P95 | 当前 Zero P50 / P95 | Cordis 4 P50 / P95 | 较 Cordis 耗时降低 | 领先组数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 独立 Context · 双依赖 1 | 0.04598 / 0.05129 | 0.02517 / 0.02905 | 0.03180 / 0.04918 | 20.9% | 6/6 |
| 独立 Context · 三级链 1 | 0.07465 / 0.08328 | 0.05339 / 0.05794 | 0.06805 / 0.10736 | 21.6% | 6/6 |
| 独立 Context · 双依赖 128 | 1.72882 / 1.89156 | 1.39586 / 1.58026 | 1.69826 / 1.99559 | 17.8% | 6/6 |
| 独立 Context · 三级链 128 | 1.41236 / 1.55447 | 1.21090 / 1.26075 | 1.61879 / 2.06588 | 25.2% | 6/6 |
| 能力池 · 双依赖 1 | 0.01540 / 0.01644 | 0.01558 / 0.01690 | 0.04183 / 0.06530 | 62.7% | 6/6 |
| 能力池 · 三级链 1 | 0.05896 / 0.06282 | 0.05873 / 0.06627 | 0.08617 / 0.12609 | 31.8% | 6/6 |
| 能力池 · 双依赖 128 | 0.67211 / 0.76051 | 0.67591 / 0.75557 | 2.83346 / 3.55587 | 76.1% | 6/6 |
| 能力池 · 三级链 128 | 0.88172 / 0.99465 | 0.90038 / 1.16170 | 2.75236 / 3.44202 | 67.3% | 6/6 |

独立 Context 使用相同的服务名、可调用的服务和返回清理函数的订阅回调。双依赖场景固定提供其中一项，发布另一项、调用两项服务、拼接结果并撤销。三级链路先转换字符串，再交给末端消费。旧版的断言明确记录了中间层先清理的原始行为。新版和 Cordis 4 都要求末端先清理。

应用能力池沿用 [双依赖测试](bench_capability_cycles.py) 和 [三级服务测试](bench_plugin_service_chain.py)。双依赖测撤销及重新提供其中一个值。三级链路测派生服务的发布和撤销。Cordis 4 侧使用 `provide` 并等待相关 Fiber 和撤销动作完成。不同接口的工作量不同，只在同一行比较。能力池的三级链 128 人场景 P95 由 0.995 毫秒升到 1.162 毫秒，值得继续观察。

## 异步挂载和释放

同一个异步入口经过一次挂起，启动一个等待退出信号的任务并注册异步资源。每次挂载和卸载都要求按“收到退出信号、任务完成、资源释放”的顺序结束。每个实现各 6 组，每组预热 20 轮后记录 100 次。原版没有这个异步入口。

| 场景 | 默认 Zero P50 / P95 | 独立循环 Zero P50 / P95 | Cordis 4 P50 / P95 | 独立循环较 Cordis 耗时降低 |
| --- | ---: | ---: | ---: | ---: |
| 仅异步生命周期 | 0.10379 / 0.13118 | 0.02084 / 0.02509 | 0.04541 / 0.08260 | 54.1% |
| 每次挂载增加一次本机 TCP 往返 | 0.19306 / 0.22687 | 0.09308 / 0.11256 | 0.10940 / 0.17635 | 14.9% |

同一个版本分别使用默认 asyncio 和可选独立循环。默认循环的 P50 分别是 Cordis 4 的 2.29 和 1.76 倍。TCP 场景复用提前建立的连接，每次挂载发送 1 字节并等待回显。两种 Zero 设置与 Cordis 4 各自在同一个事件循环内同时运行本机服务端和客户端。只应对照相同行内的数值。

第一版独立循环只优化单个待读描述符，本机 TCP 对照测得 0.21156 毫秒，Cordis 4 为 0.11696 毫秒。最终实现改为使用标准库的 SelectSelector，登记超过 32 个描述符或遇到不支持的描述符时，保留原登记并切换到系统默认选择器。32 是本次选定的迁移阈值，未测定所有机器的最佳值。迁移测试使用 36 对套接字，检查已有的读写回调。另用编号 1100 的描述符实测自动切换到 KqueueSelector 并接收数据。

该选项由创建独立事件循环的宿主显式选择。Qt 和已有 asyncio 循环不受影响，其他系统沿用默认策略。没有测 Windows、Linux、高并发网络负载或远端服务。使用方式见[独立宿主用法](../drifox-zero/README.md#可选的独立事件循环)。

## 逐项行为对照

| 检查 | 当前 Zero | Cordis 4 |
| --- | --- | --- |
| 入口发布新服务后抛错 | 无依赖和已有就绪依赖两种情况都保留旧服务。旧引用和新查询均返回 1，修复后切换到 3 | 两种组件替换均进入 FAILED。重新查询无结果，原普通函数仍返回 1 |
| 三级清理 | 末端先于中间层 | 相同 |
| 共享隔离标签、调整依赖 | 指定服务独立，其余共享。只换顺序保留实例，缺服务时等待 | 同样的值和释放顺序 |
| 并发配置 | 后到的有效配置取代较早的待验证配置。新配置无效时保留有效结果 | 对照中的有效启动序列同为 0、2 |
| 原位配置更新 | 1 到 2 保留服务，3 需要重启，实际挂载 1、3 | 相同 |
| 事件 | 等待并发监听器、聚合异常、保留 False 和 0、控制下一层至多调用一次 | 相同 |
| 连续更新 1,000 次 | 逐次核对返回值。释放后服务、绑定和异步挂载清空，旧上下文弱引用被回收 | 逐次核对返回值。释放后状态为 DISPOSED，服务和副作用列表清空 |

故障对照使用 Zero 的目录管理器和 Cordis 的 `Context.components.replace`，没有启动 Cordis 的文件监听器。Zero 的试载保证覆盖同批次且依赖已就绪的 Context 入口。未就绪回调、底层 `pool.inject`、批次外的订阅者和插件自行产生的外部副作用均有各自的生命周期。异步原位更新失败保留旧配置，重启后新入口失败不恢复已释放的旧资源。

## 验证范围

- 干净的 Python 3.14 虚拟环境离线安装 wheel，使用隔离模式运行 119 个标准库测试，全部通过。包内含 `py.typed`，README 异步示例执行通过。
- 实际运行 Cordis 4 和 Zero 的行为探针，Zero 侧 32 项测试通过。两种 Python 循环在干净环境中分别执行三组 1,000 次服务更新，同时通过真实套接字收发并核对 1,000 个字节。每组结束后检查服务、订阅和挂载，三组前后打开的描述符数量均为 4。
- 离屏 Qt 和本机回环模型的 4 个桌面场景通过。覆盖输入框现场刷新、流式回复与 IM 并行、替换前端后继续同一会话、热更新及回滚后的历史点击。未验证实体桌面、外部 IM 平台或真实模型的端到端延迟。
- 新旧引擎首次全目录对照中，`tests/plugins` 各有 60 个相同的失败或报错。后续同步了离线制作工具和 `agent_runtimes` 组件清单，给测试子进程配置虚拟环境的 Python 和本机回环地址的代理例外。相关测试单独复跑均通过。
- 原始测试引用的 `self-evolver`、`gemini-oauth` 文件在本仓库缺失。将本机社区仓库的 `self-evolver` 日志工具原文件放入隔离用户目录，通过宿主的旧版导入适配器加载，日志查询 23 项全部通过。没有取得 `gemini-oauth` 对应文件。
- 较大范围的复跑合计 4,988 项通过，16 项跳过，8 项失败，39 项报错，另有 18 个子测试通过。两组缺失文件涉及 46 项。另有一项 UI 能力池源码检查读到了无关代码片段，单独复跑和最终定向回归均通过。
- 最终定向回归包含独立引擎、服务、能力池、制作工具、MCP 和脚本执行等测试。1,016 项通过，1 项跳过，18 个子测试通过。各批次用例有重叠，不能简单相加。

## 复测

在 DriFox 项目根目录运行。需要本机的 Python 3.14 环境和 Node。npm 安装仅使用临时目录。所有基准支持传入已有 Cordis 项目。

```bash
export QT_QPA_PLATFORM=offscreen
export PATH="$PWD/.venv/bin:$PATH"
BASE="$(mktemp -d)"
CORDIS="$(mktemp -d)"
git archive 9d2d73e61 drifox-zero | tar -xf - -C "$BASE"
npm install --prefix "$CORDIS" --ignore-scripts --no-save --no-audit --no-fund cordis@4.0.0-rc.16
python -m benchmarks.bench_zero_parity --cordis-project "$CORDIS"
python -m benchmarks.bench_zero_context --cordis-project "$CORDIS" --baseline "$BASE" --rounds 6
python -m benchmarks.bench_zero_context --cordis-project "$CORDIS" --baseline "$BASE" --rounds 6 --pool
python -m benchmarks.bench_zero_async --cordis-project "$CORDIS" --standalone --baseline "$PWD" --rounds 6
python -m benchmarks.bench_zero_async --cordis-project "$CORDIS" --standalone --baseline "$PWD" --rounds 6 --tcp
python -m pytest -q drifox-zero/tests
python -m pytest -q -m ui tests/ui/test_zero_live_reload.py::test_desktop_live_reload tests/ui/test_zero_live_reload.py::test_desktop_and_im_continue_while_editing_qt tests/ui/test_zero_live_reload.py::test_same_session_survives_frontend_replacement tests/ui/test_zero_live_reload.py::test_desktop_history_clicks_survive_reload_and_rollback
```

两个计时脚本添加 `--json` 可输出逐次样本。数据按实现、进程组、场景和样本排列。同步脚本的场景顺序与表中每组四行相同。两个异步命令用同一个目录分别测试两种循环，此时 `baseline` 为原生 asyncio，`zero` 为可选独立循环。去掉 `--standalone` 和 `--baseline` 可只测默认循环与 Cordis 4。
