# Qt 渲染器通道流畅性优化报告（2026-12-12）

> 范围：`DRIFOX_QT_RENDERER=1`（普通无图表消息默认走的纯 Qt 块级渲染器）
> 口径：主线程心跳 8ms，间隔 ≥50ms 记长任务，≥100ms 记卡顿；数字均来自 `benchmarks/bench_scene_fluency.py` 实跑
> 台账（逐条实验与否证）：`docs/perf/perf-ledger.md` 2026-12-12 条目

## 一、结论

| 场景（live，48k 流式 / 24 轮历史） | 优化前 | 优化后 |
|---|---:|---:|
| 流式 48k：长任务 / 累计阻塞 | 10 次 / 627.6ms | **0 / 0ms** |
| 流式 96k：长任务 | 未测（同量级更差） | **0** |
| 历史加载 48k 单卡：长任务 / 阻塞 | 2 次 / 1350.6ms | **2 次 / 308.2ms**（max 255.8） |
| 会话切换（24 轮历史）：长任务 | 0 | **0** |
| 长会话滚动：长任务 | 0 | **2 次 / 116.5ms**（max 58.8） |
| 首屏：长任务 | 0 | **0** |

流式（用户感知最强的场景）主线程阻塞已归零；历史加载从 1.35s 级降到 0.3s 级。剩余 50~59ms 边缘项见第五节。

## 二、根因（按贡献排序）

1. **`QLabel.heightForWidth` 不缓存，且每次全量重排 QTextDocument。**
   Qt 的 C++ 实现同宽重复调用也重排（微基准 84µs/次，换宽 83.6µs/次），而布局链一次重排会对同一块查询 2~3 次。48k 卡流式期实测 **271,358 次 / 14,272ms**，是单次容器重排 2.3ms 的主体。消融实验证明布局成本由**块数**驱动、与文本长度无关（全部块 hide 后布局 0ms；正文改短文本不降）。
2. **首帧一次性建块。** 377 块同步 `_reconcile` 385~434ms（`_build_block_widget` 209ms/377 块），打开含超长单卡的旧会话直接 405~1242ms 阻塞。
3. **代码块冷启动。** 首个 `CodeBlockWidget` 构造 53ms（pygments 高亮编译、QTextEdit 首次创建、SVG 图标渲染、字体发现），不预热会在首帧计入一次长任务。

## 三、改动

| commit | 内容 | 文件 |
|---|---|---|
| `64c6a4a9f` | `RichTextLabel.heightForWidth` 按宽度缓存，`set_html`/`FontChange`/`StyleChange` 失效 | `app/widgets/markdown_block_viewer.py`、`tests/perf/test_richtext_height_cache.py` |
| `693edbb26` | 探针：块控件虚方法子类插桩、函数级插桩、`layout` 拆解与消融、`history` 场景、`--no-paged-render`/`--warmup` | `benchmarks/bench_scene_fluency.py` |
| `41d13d087` | 首帧建块分片（时间预算 16ms/拍），回收器等待分片完成 | `markdown_block_viewer.py`、`message_card.py`、`tests/perf/test_paged_first_render.py` |
| `1579904b2` | 分片门槛降到 40 块/4000 字符；启动空闲预热代码块冷路径 | `markdown_block_viewer.py`、`main_widget.py` |

关键实现细节：

- **高度缓存**：缓存 key 为宽度，>16 个宽度整体清空；`changeEvent(FontChange/StyleChange)` 与 `set_html` 失效。数值与 `QLabel.heightForWidth` 的 C++ 真实值逐宽度一致（360 组 0 偏差）。
- **分片建块**：仅「非流式 + 首帧 + 正文 ≥4000 字符且 ≥40 块」进入。每拍构建到累计 16ms 即让出；追加语义与 `reconcile_widgets` 空表分支一致（slot/fp 直接 append）。任何整段 `_reconcile`（主题切换、流式拍）先取消分片。
- **回收器协同**：`MessageCard.is_layout_height_settled` 对分片未完成的 Qt viewer 判 False，避免取到偏矮的中间高度造成滚轮跳动。
- **预热**：`warmup_qt_renderer()` 在 deferred queue 的 idle 任务（1500ms）执行，预热 238ms 不阻塞可见首屏；`_qt_renderer_enabled()` 关闭时不执行。

## 四、验证

- 数值等价：`tests/perf/test_richtext_height_cache.py`（缓存值 vs C++ 真实值、内容/字号失效路径）。
- 最终形态：48k 卡离屏实拍，同步版与缓存版/分片版 PNG **MD5 完全相同**（39333 高、377 块）。
- 分片结构：`tests/perf/test_paged_first_render.py`（块序列与每块文本严格一致、预热幂等）。
- 回归：`tests/perf/` 相关 8 passed / 2 skipped（含回收、流式几何）。
- 基准复跑命令：
  - 流式：`bench_scene_fluency.py --scenes stream --stream-chars 48000 --chunk-interval-ms 30 --session-rounds 24 --live`
  - 历史：`--scenes history --stream-chars 48000 --rounds 2 --session-rounds 24 --live`
  - 全场景：`--scenes first_paint,switch,scroll,stream,history --rounds 2 --stream-chars 48000 --chunk-interval-ms 30 --session-rounds 24 --live`

## 五、剩余项（未归零的 50~59ms 边缘）

下轮靶点，均在 50ms 阈值边缘、需单独工作面：

1. **单块冷构造仍 52ms**：预热只覆盖第一条代码块路径；滚动重建时个别块仍触发一次性冷路径（`CodeBlockWidget.__init__` 栈）。
2. **`_cache_current_session_cards` 50ms**：切换会话时同步缓存当前卡内容，属切换固有成本。
3. **`_recycle_out_of_view_batches` / `delete_widgets_from_layout` 54ms**：回收批删除卡片。
4. **首次模块冷导入 60ms**：`lsprotocol`/attrs 类生成、`importlib.metadata.entry_points`，属启动期模块加载策略。
5. **pytest 环境缺字体目录**：分片/同步的代码块高度差 6px（水平滚动条判定时序），真实主题下不存在（MD5 一致）。

场景覆盖缺口：`panels`（侧栏/面板切换）无独立场景，`first_paint` 仅测首帧时序。
