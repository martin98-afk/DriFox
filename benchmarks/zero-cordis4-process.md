# 独立服务、异步装卸与大型入口重载对照

2026-12-28，Darwin 27.2.0 arm64，CPython 3.14.6，Node 25.8.1。参考包为 [cordis@4.0.0-rc.16](https://www.npmjs.com/package/cordis/v/4.0.0-rc.16)，行为探针确认实际加载版本。包安装在项目外的临时目录。引擎侧使用默认 asyncio 循环。

## 直接对照

三组独立进程轮换启动顺序，每组正式计时 100 次，分别取三组 P50、P95 的中位数。下表均为毫秒，左值 P50，右值 P95。

| 工作负载 | DriFox | Cordis 4 |
| --- | ---: | ---: |
| Context 双依赖，1 个消费者 | 0.02656 / 0.05097 | 0.03185 / 0.04786 |
| Context 依赖链，1 个消费者 | 0.05675 / 0.09690 | 0.06919 / 0.10750 |
| Context 双依赖，128 个消费者 | 1.55771 / 1.94316 | 1.76723 / 2.11262 |
| Context 依赖链，128 个消费者 | 1.25983 / 1.48937 | 1.64758 / 2.16434 |
| 能力池双依赖换代，1 个消费者 | 0.01604 / 0.02305 | 0.04058 / 0.05806 |
| 能力池依赖链换代，1 个消费者 | 0.05894 / 0.06299 | 0.08623 / 0.11825 |
| 能力池双依赖换代，128 个消费者 | 0.72140 / 0.82495 | 2.79035 / 3.41691 |
| 能力池依赖链换代，128 个消费者 | 0.90919 / 1.07969 | 2.72171 / 3.23780 |
| 单个异步插件装卸 | 0.02242 / 0.03113 | 0.04502 / 0.06886 |
| 并发装卸 32 个异步插件 | 0.60963 / 0.70586 | 1.31423 / 2.22592 |
| 异步装卸加一次本机 TCP 往返 | 0.10096 / 0.13927 | 0.11469 / 0.16691 |
| 异步配置重启 | 0.03087 / 0.04108 | 0.03931 / 0.09267 |
| 单插件磁盘换代 | 0.27517 / 0.45020 | 0.09375 / 0.14988 |
| 磁盘换代，另有 128 个插件常驻 | 0.27113 / 0.36288 | 0.08150 / 0.10788 |

DriFox 在上述 14 项的 12 项 P50 更低。单消费者 Context 双依赖的 P95 仍略高。磁盘换代 P50 约为对照的 2.94 与 3.33 倍。该场景从写完一个小文件开始计时，到新版本可调用结束。DriFox 包含发现、清单、授权、注册和提交前复读，Cordis 使用 ESM 导入与 Context.components.replace。这里衡量实际接入路径，不能由此推出两者编译器或完整桌面体验的快慢。

两侧分别执行 1000 次磁盘替换，每十次拒绝一个版本。DriFox 在全部 100 次拒绝后仍能从当前服务入口取得旧版本，最终释放 1001 次，探针追踪的活动实例归零。Cordis 在这组替换路径的 100 次拒绝后，当前服务入口均为空。已保存的旧函数与注册表当前对外暴露的服务分开判断。该结果只涵盖这一替换路径。

## 大型工具插件在本机的前后对照

[test_multi_entry_preflight.py](../tests/perf/test_multi_entry_preflight.py) 使用同一组真实写盘、工具加载器、注册表、Qt 离屏事件循环，固定投递一次监听批次，9 次保存逐个核验新工具的返回值。两侧各运行一个独立进程，包含初次创建编译器的开销。旧版两个新增场景均通过返回值检查，未通过预编译全命中断言。每格为优化前 → 优化后，单位毫秒。

| 入口与每文件函数数 | 预编译命中 | 主线程 P50 | Qt 最大心跳间隔 P50 | 心跳间隔 P95 | 事件到交付 P50 |
| --- | --- | ---: | ---: | ---: | ---: |
| 12 × 550 | 108 → 108 / 108 | 4.43 → 4.70 | 5.05 → 6.25 | 14.22 → 14.78 | 75.82 → 76.64 |
| 32 × 550 | 0 → 288 / 288 | 172.39 → 11.76 | 173.60 → 12.20 | 207.03 → 33.54 | 179.04 → 120.29 |
| 1 × 8500 | 0 → 9 / 9 | 212.32 → 2.80 | 213.53 → 4.01 | 252.21 → 8.63 | 219.83 → 115.51 |

32 入口的 Qt 心跳间隔 P95 仍超过 16.7 ms。12 入口的本次中位数略升。结果不包含真实编辑器保存和系统事件聚合时间，也不覆盖耗时的插件顶层执行、注册或健康检查。超过预编译预算仍会走常规加载。此表是 DriFox 自身的前后对照。

另用临时分发目录启动实际 Qt 离屏桌面并通过原文件监听器验证。20 次大模块更新均命中预编译，提交 P95 为 2.39 ms，心跳间隔 P95 为 5.97 ms。50 次布局更新、10 次故意失败的回滚、50 次点击通过，五个采样点旧控件留存均为零。流式场景另验桌面和 IM 会话、并行版本、服务进程崩溃、原生视图业务进程异常、崩溃与挂起。未验证实体屏幕合成、Windows、Linux 或打包产物。

## 回归范围

独立引擎、插件装卸、进程 UI、权限、服务商、运行时组件和选定性能用例的最终合并回归通过 1474 项、22 个子测试，跳过 1 个仅限 Windows 的清单元数据用例。原生扩展原地重建曾在同时运行桌面验证时触发一次 1500 ms 握手超时。没有放宽超时。单独复测、整组重跑及随后连续三次单独运行均通过，仍需关注高负载时的启动尾延迟。

## 复测

在仓库根使用项目虚拟环境的 Python，先设置 QT_QPA_PLATFORM=offscreen。

```bash
ref=$(mktemp -d)
npm install --prefix "$ref" --ignore-scripts --no-audit --no-fund cordis@4.0.0-rc.16
python -m benchmarks.bench_zero_parity --cordis-project "$ref"
python -m benchmarks.bench_zero_context --cordis-project "$ref" --rounds 3
python -m benchmarks.bench_zero_context --cordis-project "$ref" --rounds 3 --pool
python -m benchmarks.bench_zero_async --cordis-project "$ref" --rounds 3
python -m benchmarks.bench_zero_async --cordis-project "$ref" --rounds 3 --concurrency 32
python -m benchmarks.bench_zero_async --cordis-project "$ref" --rounds 3 --tcp
python -m benchmarks.bench_zero_restart --cordis-project "$ref" --rounds 3
python -m benchmarks.bench_zero_restart --cordis-project "$ref" --rounds 3 --disk
python -m benchmarks.bench_zero_restart --cordis-project "$ref" --rounds 3 --disk --resident 128
python -m benchmarks.bench_zero_restart --cordis-project "$ref" --stress
python -m pytest -q -s tests/perf/test_multi_entry_preflight.py
python tools/verify_zero_reload.py --stress
python tools/verify_zero_reload.py --stream
```
