# Windows 上的 Qt 热更新与 Cordis 4 对照

本机使用 Windows、CPython 3.14.2、PyQt5、Node 24.14.0 和 `cordis@4.0.0-rc.16`。测试使用开发工作区和隔离的离屏 Qt 副本。以下三项分别测量分组、真实桌面事件和独立插件换代，计时范围不同。

## 一个模块保存失败后继续改输入区

[分组基准](../tests/perf/test_reload_group_cache.py)使用当前 `qt_frontend` 的真实源码和清单，模拟 `main_widget.py` 仍有待修复变更，单独保存 `widgets/bottom_input_area.py`。两种情况下都核对了待处理组和提交候选文件。每组测量 9 次，再单独用 `tracemalloc` 测一次峰值。

| 导入关系 | 分组中位耗时 | Python 临时分配峰值 |
| --- | ---: | ---: |
| 每次清空缓存 | 61.049 ms | 18,839,353 字节 |
| 复用已分析的源码 | 1.031 ms | 632,406 字节 |

缓存键包含完整源码的摘要。新的源文件版本仍需分析，监听线程可提前完成此工作。该基准不包括文件事件合并、代码安装、Qt 重绘，也不能用于推算整个进程节省的内存。

## 已打开的窗口

[桌面验证](../tools/verify_zero_reload.py)装入 60 个插件和 529 个服务。工具栏连续更新 50 次，校验 50 次点击并注入 10 次失败，均成功回滚。每 10 次采样，5 次均为 287 个控件，被跟踪的旧控件存活数均为 0。采样时常驻内存为 227.3 至 227.4 MiB。短测无法排除长时间使用中的其他泄漏。

| 操作 | P50 | P95 |
| --- | ---: | ---: |
| 工具栏保存到生效 | 30.00 ms | 37.00 ms |
| 输入区大文件保存到生效，20 次 | 109.35 ms | 122.09 ms |
| 其中主线程提交，20 次均命中预处理 | 4.56 ms | 13.77 ms |

## 独立插件换代

[同机对照脚本](bench_zero_restart.py)各跑 5 组。内存重启的中位耗时 DriFox 较低，单入口磁盘重载仍是 Cordis 较快。磁盘组计时从写入完毕到服务可调用，DriFox 包括目录发现、授权和复读检查，Cordis 使用带版本的 ESM 导入和组件替换。两者不含桌面渲染，也没有对齐所有校验开销。

| 操作 | DriFox P50 / P95，ms | Cordis 4 P50 / P95，ms |
| --- | ---: | ---: |
| 内存配置重启 | 0.06035 / 0.09988 | 0.06785 / 0.12986 |
| 单入口磁盘重载 | 1.77375 / 2.16018 | 0.90475 / 1.16946 |

再各连续替换 1,000 次，每 10 次注入一次失败。通过脚本中的服务注册表查询，DriFox 有 100 次能继续调用旧版本，关闭后存活实例为 0。Cordis 在该替换路径下有 0 次能从注册表取到旧版本。结果仅适用于脚本选择的生命周期和查询方式。

## 复测

在仓库根目录的已激活虚拟环境中运行。`$CordisProject` 指向已安装上述 Cordis 版本的独立 Node 项目。

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
$env:PYTHONUTF8 = "1"
python -m pytest -qs tests/perf/test_reload_group_cache.py -m perf
python -m tools.verify_zero_reload --stress
python -m tools.verify_zero_reload --stream
python -m tools.verify_zero_reload --history
python -m benchmarks.bench_zero_restart --cordis-project $CordisProject --rounds 5
python -m benchmarks.bench_zero_restart --cordis-project $CordisProject --rounds 5 --disk
python -m benchmarks.bench_zero_restart --cordis-project $CordisProject --stress
```
