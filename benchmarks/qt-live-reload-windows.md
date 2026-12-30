# Windows 上的 Qt 热更新和服务换代

在 Windows、CPython 3.14.2、Qt offscreen、Node 24.14.0 和 Cordis 4.0.0-rc.16 上验证。以下数字来自开发机，后台还有开发任务。桌面延迟、刷新函数耗时与独立服务换代分别测量。

## 桌面保存与回滚

临时应用副本发现 60 个插件、529 个服务。桌面压力脚本通过真实文件事件改动运行中的输入区和工具栏。20 次大模块保存均命中预编译，保存到可见结果的中位数为 124.35 ms，P95 为 137.32 ms。主线程提交中位数为 4.78 ms，P95 为 6.66 ms，最大 15.84 ms。工具栏 50 次有效修改、50 次单击、10 次故障回滚，更新中位数为 39 ms，P95 为 49 ms。每 10 次采样，5 次均为 287 个控件、0 个被检测到的旧按钮、229.5 MiB 进程驻留内存。短时采样不能证明长时间运行完全没有泄漏。

另在同一临时桌面依次回放了 `7d78557bd` 到 `d275a5925` 的 7 份真实源码差异。启动时只将表内文件设为旧版，等待监听就绪、载入目标模块后，按表中顺序逐份写入新版，通过 `source_revision` 核对磁盘与运行中版本。7 份均为 `current`。此处各只测一次，主窗口的提交仍可能超过 60 Hz 的一帧。

| 相对 plugins 的路径 | 更新定义数 | 事务用时，ms |
| --- | ---: | ---: |
| qt_frontend/widgets/card_render_core.py | 28 | 12.36 |
| qt_frontend/main_widget.py | 6 | 24.52 |
| conversation_engine/core/workers/chat_worker.py | 6 | 1.34 |
| session_storage/store/session_repository.py | 3 | 1.65 |
| extension_host/loaders/_code_cache.py | 4 | 1.36 |
| qt_frontend/widgets/render_helpers.py | 3 | 1.51 |
| qt_frontend/widgets/markdown_block_viewer.py | 18 | 3.18 |

## Qt 刷新成本

构建 5,000 个无关标签，仅调用普通模块函数发生变化后的 `live_ui.refresh`。预热 6 次，计时 60 次，再单独用 `tracemalloc` 测一次 Python 新增分配峰值。旧版在相同测试进程配置中载入 `7d78557bd` 的 `live_ui.py`。这组测试不含编译、监听、实际绘制或原生 Qt 分配。

| 版本 | 中位数，ms | P95，ms | 峰值，字节 |
| --- | ---: | ---: | ---: |
| 旧版 | 1.8867 | 2.8648 | 84,208 |
| 跳过无关控件 | 0.0048 | 0.0056 | 3,600 |

## 独立引擎与 Cordis 4

使用 [bench_zero_restart.py](bench_zero_restart.py) 轮换启动 5 组独立进程。每组预热 20 次、计时 100 次，取各组中位数和 P95 的中位数。配置重启包括旧任务退出。磁盘换代从源码写完后计到新服务可调用，不包括文件监听。Zero 会核对清单、授权、文件一致性并执行事务试载，Cordis 使用 ESM 导入和组件替换。两者检查范围不同。

| 场景 | Zero 中位数 / P95，ms | Cordis 中位数 / P95，ms |
| --- | ---: | ---: |
| 异步配置重启 | 0.04960 / 0.09755 | 0.05780 / 0.17885 |
| 单插件磁盘换代 | 1.88165 / 2.61937 | 0.88525 / 1.21326 |

故障注入另跑 1,000 次磁盘换代，每 10 次拒绝一个候选。Zero 在 100 次失败后均能调用上一版，关闭后共释放 1,001 个作用域，旧上下文弱引用存活数为 0。Cordis 在该脚本选用的组件替换路径中，100 次失败后均无法调用上一版。这项结果只适用于脚本中的具体接入方式。

## 复测

在项目根目录运行以下 PowerShell 命令。桌面脚本使用临时用户目录和应用副本。

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
$env:PYTHONUTF8 = "1"
$python = ".venv\Scripts\python.exe"
& $python -m pytest -q -s tests/perf/test_qt_module_refresh.py
& $python -m tools.verify_zero_reload --stress
& $python -m pytest -q -m ui tests/ui/test_zero_live_reload.py
$cordis = Join-Path $env:TEMP "drifox-reload-cordis-20261230"
npm install --prefix $cordis --ignore-scripts --no-save --no-audit --no-fund cordis@4.0.0-rc.16
& $python -m benchmarks.bench_zero_restart --cordis-project $cordis --runner --rounds 5
& $python -m benchmarks.bench_zero_restart --cordis-project $cordis --runner --disk --rounds 5
& $python -m benchmarks.bench_zero_restart --cordis-project $cordis --runner --stress
```
