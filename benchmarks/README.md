# DriFox 性能基线基准套件

可复现基线，用于优化前后对照。所有脚本用 `uv run python benchmarks/bench_xxx.py` 运行。

## 环境与纪律

- 每次运行自动 chdir 到独立临时目录（`.drifox` 用户数据隔离，不污染真实 sessions.db/配置）
- 关闭本机正在运行的 DriFox 主程序后测试（避免资源争抢干扰数据）
- 结果 JSON 落盘 `benchmarks/results/`，环境信息（python/平台/CPU/内存/时间戳）自动附上；文件名防同名覆盖：`--tag` 指定可选举名，未传自动加时间戳后缀（YYYYmmdd_HHMMSS）

## 脚本清单

| 脚本 | 测量项 | 复跑命令 |
|---|---|---|
| [`bench_refactor.py`](refactor-20261231.md) | 任务与群聊查询、首窗就绪、进程树内存与交互 CPU | `.venv/bin/python benchmarks/bench_refactor.py` |
| [`edit_reliability.py`](edit-reliability.md) | 编辑故障回放、分页快照、行号漂移和多模型用量对照。默认离线 | `.venv/bin/python benchmarks/edit_reliability.py --perf --rounds 7` |
| [`bench_edit_tokens.py`](edit-retry.md) | 编辑冲突恢复、历史短串回放与多模型用量对照 | `.venv/bin/python -m benchmarks.bench_edit_tokens`（默认离线） |
| `bench_common.py` | 公共工具（隔离/采样/斜率/判定），被其余脚本 import | — |
| `bench_startup.py` | GUI 全链路启动耗时（python→主窗 show）+ 稳态 RSS/tracemalloc + Top20 大对象 | `uv run python benchmarks/bench_startup.py --runs 3` |
| `bench_importtime.py` | `-X importtime` 导入耗时 Top20（累计/自身/一级包聚合） | `uv run python benchmarks/bench_importtime.py --top 20` |
| `bench_session_leak.py` | 会话"新建→关闭"循环 N 轮内存斜率（引擎层 ChatBackend + HistoryManager + SessionStore 全链路） | `uv run python benchmarks/bench_session_leak.py --rounds 40 --msgs 20` |
| `bench_chat_pipeline.py` | 对话管线一轮（MessageCard 流式渲染 + messages_to_api 序列化 + 历史持久化 + 释放）| `uv run python benchmarks/bench_chat_pipeline.py --rounds 30 --chunks 40` |
| | 同上对照组：只建卡不走渲染 | `uv run python benchmarks/bench_chat_pipeline.py --rounds 30 --chunks 40 --no-render`（注意会覆盖 chat_pipeline.json，跑完手动另存） |
| `bench_longrun.py` | Phase A 渲染累积 M 卡线性度；Phase B K 会话 × N 次切换泄漏 | `uv run python benchmarks/bench_longrun.py --cards 60 --sessions 8 --switches 40` |
| `bench_block_render_stream.py` | 活动 text 块流式渲染每批成本曲线（纯段落 / 含列表代码块），末批成本决定收尾是否掉帧 | `uv run python benchmarks/bench_block_render_stream.py --chars 96000 --mode both` |
| `bench_scene_fluency.py` | 真实主窗全场景流畅性：主线程 8ms 心跳 + 后台抓阻塞栈，输出每场景长任务/卡顿计数、帧间隔分位、阻塞来源栈 | `uv run python benchmarks/bench_scene_fluency.py --live --repeat 3`（`--live` 可省略则走 offscreen） |
| `bench_concurrent_history_switch.py` | 600 轮历史贴底／离底切换、首屏放行和实际滚动；离屏运行，双流使用本地模拟事件 | `uv run python benchmarks/bench_concurrent_history_switch.py --rounds 3 --session-rounds 600` |
| `bench_idle_burn.py` | 空闲燃烧：静置 N 秒的 CPU%、按类/按实例的 Paint 频率、`update()` 调用栈指纹、主线程心跳 p95 | `uv run python benchmarks/bench_idle_burn.py --seconds 15 --live --trace-update`；加 `--stream-index 0` 复现状态环动画 |
| `bench_mention_open.py` | @ 文件提及卡片打开路径：主线程阻塞栈 + `QFileSystemWatcher.addPath` 次数/耗时 | `uv run python benchmarks/bench_mention_open.py --rounds 3` |
| `bench_log_burn.py` | 日志写入路径：pty 模拟真实终端，对比「默认 stderr sink + 全部 sink 同步」与「无 stderr sink + 仅 all.log」 | `uv run python benchmarks/bench_log_burn.py --lines 2000` |
| `bench_gc_cost.py` | GC 全代/年轻代耗时 + `gc.freeze()` 收益（启动期常驻对象移出扫描范围） | `uv run python benchmarks/bench_gc_cost.py --cards 30 --rounds 3` |
| `bench_window_ops.py` | 窗口最大化/还原：调用耗时、主线程阻塞栈、标题栏重设调用次数 | `uv run python benchmarks/bench_window_ops.py --rounds 5`（`--no-patch` 走对照） |
| `bench_typing.py` | 输入框逐键插入：单键 p50/p95/max + @ 提及卡过滤成本 | `uv run python benchmarks/bench_typing.py --chars 200 --with-mention` |
| `bench_degradation.py` | 长时间使用退化：反复切换/滚动/工作台 N 轮，输出延迟与 RSS 的**斜率**（ms/百轮）、QWidget 计数、Python 堆 Top 增量 | `uv run python benchmarks/bench_degradation.py --cycles 600 --sample-every 150`；`--only switch` 隔离来源 |
| `bench_soak.py` | **综合验收**：按真实操作序列（切会话→滚动→打字→工作台→设置卡→@ 提及→主题切换→空闲）循环驱动，输出稳态每小时卡顿率与最长单次阻塞；预热期与主题切换单列（均为一次性/低频成本） | `uv run python benchmarks/bench_soak.py --minutes 5` |
| `bench_report.py` | 汇总 results/*.json → summary.txt | `uv run python benchmarks/bench_report.py` |

## 一键全量复跑

```powershell
uv run python benchmarks/bench_startup.py --runs 3
uv run python benchmarks/bench_importtime.py --top 20
uv run python benchmarks/bench_session_leak.py --rounds 40 --msgs 20
uv run python benchmarks/bench_chat_pipeline.py --rounds 30 --chunks 40   # 渲染组
uv run python benchmarks/bench_longrun.py --cards 60 --sessions 8 --switches 40
uv run python benchmarks/bench_report.py
```

## 验收基线（2026-12-13，Python 3.14 / macOS arm64）

`bench_soak.py --minutes 5`（326 轮混合操作，offscreen）：

| 指标 | 数值 | 判据 |
|---|---|---|
| 稳态长任务（>50ms） | 0 次 | ≤120/小时 |
| 稳态卡顿（>100ms） | 0 次 | ≤10/小时 |
| 稳态最长阻塞 | 25.7ms | ≤200ms |
| 主线程心跳 p95 | 12.1ms | — |
| 预热期（前 30s）最长 | 96.3ms（首次 provider 模块加载，一次性） | — |
| RSS | 235 → 310 MB（收敛） | — |

单项修复的前后对照（各自探针）：

| 路径 | 修复前 | 修复后 | 探针 |
|---|---|---|---|
| @ 卡片 `QFileSystemWatcher.addPath` | 383 次 / 42.6ms | 2 次 / 1.4ms | `bench_mention_open.py` |
| 日志写入（pty 真实终端） | 18.3us/条 | 8.3us/条 | `bench_log_burn.py` |
| GC 全代（13 万对象） | 10.8ms | 0.8ms（freeze 后） | `bench_gc_cost.py` |
| 窗口最大化/还原 | 350ms | 350ms（Qt/AppKit 固有，不可优化） | `bench_window_ops.py` |

## 历史基线（2026-08-20，Python 3.14 / Win11）

1. **启动**：python→主窗 show 中位 **6.865s**；主窗口构造段 677ms；稳态 RSS **607MB**（show+6s），tracemalloc 157.6MB
2. **导入**：总 self 3128ms；Top 包 openai 1054ms(34%)、app 266ms、lsprotocol 181ms、mcp 164ms
3. **会话生命周期**：40 轮×20 条，tracemalloc **+1.98 KB/轮**（R²=0.948）RSS 不涨 → 无泄漏
4. **会话切换**：8 会话×40 次，0 KB/次 → 干净
5. **对话渲染链**：MessageCard 构造→deleteLater 每轮 **RSS +556~576 KB（R²=0.99）**，Python 堆仅 3.4KB/轮 → Qt C++ 侧累积（疑样式/字体/tooltip 缓存），渲染管线本身只贡献 ~20KB/轮 → **优化重点**

## 已知坑

- `QT_QPA_PLATFORM=offscreen` 会触发 design_tokens 0xC0000005 崩溃，不要用
- WebEngine 相关脚本必须 QApplication 创建前 `import PyQt5.QtWebEngineWidgets` 且 `AA_ShareOpenGLContexts`
- 懒加载 batch 需要 `init_shared_web_profile(parent=app)`（缺则 qFatal）
- **`app.processEvents()` 不投递 DeferredDelete**：`deleteLater()` 排队的对象永不销毁，探针会把「待删除」误测成每轮 +1 控件的泄漏。泵事件循环必须补 `QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)`（见 `bench_degradation.py::_pump`）。实测同一场景修正前 RSS +251MB/百轮、修正后 +12MB/百轮且控件数恒定
- **macOS 上 `QFileSystemWatcher.addPath` 约 30ms/个**：为每个子目录注册监视器会让主线程冻结秒级（真实日志 1228ms）。只监听根目录 + TTL 重扫即可
- **loguru 默认 stderr sink 从未被移除**：源码版从终端启动时 stderr 是 tty，每条日志同步写会阻塞主线程（真实日志 542ms/5131ms）。`setup_logging` 里必须 `logger.remove()`
- **POSIX semaphore 耗尽时 loguru 全部 sink 降级为同步写盘**：`kern.posix.sem.max` 打满后 `enqueue=True` 抛 Errno 28，10 个 sink 全同步 = 每条日志 10 次文件写。降级只应保留 all.log
- **`gc.collect()` 全代成本与扫描对象数成正比**：启动后 13 万对象 10.8ms，长时间使用后百万级实测 524ms。`gc.freeze()` 把启动期常驻对象移出扫描范围（10.8ms → 0.8ms）
- **`FluentIconBase.icon(color=...)` 每次都 `QDomDocument` 解析整个 SVG**：主题切换时每个彩色图标重走一遍（实测单次 52.6ms）。`patch_qfluentwidgets_icon_cache()` 按 (图标, 主题, 颜色) 缓存 QIcon，主题切换长任务降 16%
- **图标缓存键的两个致命坑**（都真实踩过，`tests/core/test_icon_cache_patch.py` 锁住）：
  1. `str(QColor)` 返回 `<QColor object at 0x...>` 对象地址而非颜色值。地址会被回收复用 → 红/绿拿到同一个 QIcon（像素完全相同）。必须用 `rgba()` 整数。
  2. `Theme.AUTO` 的 SVG 路径由 `getIconColor → isDarkTheme()` 动态决定（深色 `:/icons` 白图标 / 浅色 `:/icons_light` 黑图标）。缓存键若只有 `Theme.AUTO` 这个固定值，主题切换后仍返回旧主题的图标 —— 实测胶囊图标在深色主题下隐形。键里必须带 `isDarkTheme()` 的当前值。
- **主题切换是低频操作，不能混进稳态卡顿率**：首次切到某主题必然要渲染该配色的全部图标 + 加载该主题背景图（一次性）。`bench_soak` 按场景拆分统计，theme 单列

## 本地工具交替对照

单独运行 `QT_QPA_PLATFORM=offscreen .venv/bin/python benchmarks/bench_tool_hotpaths.py --baseline e555966a4`。仅指定可信的本地提交，脚本会加载该提交的文件工具和执行器模块。样本均在临时目录创建，直接在终端输出耗时，不生成结果 JSON。

同一进程交替测量基线和工作区，每侧预热 2 次后取 11 次中位数，日志摘要取 101 次。包括大纲与符号读取、分页、目录遍历、密集搜索、无引用批量替换 500 处和嵌套参数日志。使用相同宿主依赖，结果限于本地工具实现。脚本编排及子进程开销另用 `bench_ptc.py` 测量。
