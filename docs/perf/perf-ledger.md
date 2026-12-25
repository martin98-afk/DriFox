# perf 方案台账（perf-ledger）

> **日期**: 2026-11-19
> **维护**: build（E13 立档）；后续 perf 单在「一、实施台账」追加行
> **范围**: 2026-11-19 性能专项批（E1-E12）与调研终表封版（27 项）的权威索引
> **上游**: `docs/perf/` 既有诊断文档（memleak_master_plan / memory-governance 等）记录「为什么」，
> 本台账只记录「做了什么、效果多少、去哪找」。编号体系（B/T/Q/P/R/E/卡X/机X）以本台账为唯一权威表。
> **核对纪律**: 每个 commit hash 与文件清单均经 `git show --stat` 核对（E13），不得凭记忆追加。

---

## 一、实施台账（2026-11-19 性能批）

### 2026-12-26 · macOS 聊天共享画布与局部重绘

本地助手卡片经 `ServoView` 向 `drifox-servo-host` 申请画布。以宿主返回的 `ready.canvas` 为准，不支持分区的组合继续使用原有独立视图。远程网页、Windows 和 Linux 不申请画布。设置 `DRIFOX_SERVO_SHARED_CANVAS=0` 后重新启动即可关闭。配套代码为 Servo `353a7ebb1`、DriFox-Servo `27edf10`，都在 `feat/shared-viewport-compositor` 分支。这里没有升级发行包版本。

同组最多四页，按可见页尺寸排布，共用持久表面。各页仍独立维护 DOM、输入、回执和映射。首次绘制、重排和多帧积压时完整合成，正常更新读回相交脏区并只复制有变化的行。长卡物理绘制带不超过 4000 px，正文保留原尺寸。只有高度已落定、没有流式输出、切带或导出的卡片才能暂停。可视区上下各一屏提前恢复，无需维护帧的卡片在超过一屏半后退出画布。全组暂停时宿主表面缩为 1×1。

Qt 复用已持有的完整静态帧，要求尺寸与代次匹配，单张不超过 3 MiB，进程上限 64 MiB。滚动中唤醒新页后，合并 240 ms 内的回收请求，快速滑过有快照的页面时使用原分辨率静态图，停滚 90 ms 后恢复附近页面。指针交互、内容更新和导出主动唤醒。缓存不足时直接预取。回收复用前解绑旧滚动区。

在 DriFox 目录分别运行以下命令，每项使用新进程。基线用 `DRIFOX_SERVO_HOST` 指向原宿主并设 `DRIFOX_SERVO_SHARED_CANVAS=0`，新版换成配套宿主并设为 1。用 `QT_SCALE_FACTOR=2` 复查高分屏。测试通过进程路径核对实际加载的可执行文件。

```bash
export QT_QPA_PLATFORM=offscreen
export DRIFOX_SERVO_HOST=/path/to/drifox-servo-host
export DRIFOX_SERVO_SHARED_CANVAS=1
DRIFOX_CANVAS_CARDS=32 .venv/bin/python -m pytest -q -s tests/perf/test_servo_shared_canvas.py -k history_scroll
DRIFOX_CANVAS_CARDS=32 .venv/bin/python -m pytest -q -s tests/perf/test_servo_shared_canvas.py -k light_card
DRIFOX_CANVAS_SESSION=1 .venv/bin/python -m pytest -q -s -m ui tests/ui/test_servo_canvas_session.py
```

Apple M5 Pro、macOS 27.2.1、Qt 5.15.14，Rust 调试构建。基线宿主使用第一阶段 Servo 和原宿主代码。因缺少 GStreamer 开发包，两个构建都只在临时清单中去掉媒体功能。以 macOS `phys_footprint` 计内存，CPU 为进程用户态与内核态累计时间之差。以下 Qt 数值均包含 Python 和测试框架。离屏运行覆盖实际 Qt 和 Servo 渲染链，无法测量实体屏幕呈现时间、硬件滚轮事件或发行版功耗。

32 张助手卡片放在 820×660 的 Qt 滚动区，31 张历史卡片各高 185 px，滚动范围 8110 px，向下、返回、再向下共 300 步，步间等待 16 ms，CPU 包含停止后 300 ms 的恢复。流式输出每 35 ms 追加 4 字，共 80 包。校验跨页像素隔离、返回后新帧的代次与颜色、脚本状态和最终 320 个字符。滚动时间是驱动步骤间隔，流式时间是 Qt 收帧信号间隔。读回比例只统计已发布帧的读回面积占其整帧面积的比值，不含比较后丢弃的帧。常规倍率交替运行三轮取中位数，双倍倍率各一次。

完整主窗口另用 50 轮用户与助手对话，保留应用自己的占位和回收机制。发送 120 次向上、135 次向下的 Qt 滚轮事件，每步 96 px、等待 16 ms，停止后等待 450 ms。随后向新助手卡片流式追加 320 字，等待 300 ms，检查实际正文与贴底偏差。每版各运行三次，均恢复贴底。内存和 CPU 的斜线前为聊天宿主，后为 Qt 主进程。滚动内存为阶段内采样中位数，流式内存为阶段末读数。其余独立进程未计入。

| 场景 | 模式 | 滚动内存 MiB | 滚动 CPU ms | 步间隔 P95 ms | 流式末内存 MiB | 流式 CPU ms | 收帧间隔 P95 ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 主窗口 50 轮 | 基线 | 326.86 / 187.86 | 2067 / 867 | 26.99 | 323.32 / 188.14 | 1100 / 278 | 36.86 |
| 主窗口 50 轮 | 共享 | 270.74 / 186.47 | 3176 / 872 | 28.17 | 263.57 / 186.49 | 1663 / 244 | 36.75 |
| 32 卡片 1× | 基线 | 1207.0 / 119.64 | 38 / 370 | 18.53 | 1332.94 / 121.64 | 1217 / 141 | 37.26 |
| 32 卡片 1× | 共享 | 490.78 / 120.41 | 104 / 384 | 18.65 | 618.0 / 121.13 | 1404 / 128 | 37.28 |
| 32 卡片 2× | 基线 | 1490.77 / 190.81 | 20 / 712 | 19.4 | 1665.78 / 207.3 | 1309 / 183 | 39.23 |
| 32 卡片 2× | 共享 | 599.04 / 188.52 | 255 / 709 | 19.36 | 601.28 / 206.22 | 1329 / 146 | 36.56 |

32 卡片常规倍率下，首屏静置后暂停 25 页，三轮都没有检测到可见历史卡片缺图。流式期间当前卡片的收帧数中位数为 226，局部读回帧数中位数为 169，发布帧读回比例 44.1%。双倍倍率的比例为 53.4%。缺图检查只判断 Qt 图像是否为空，另用首卡标记检查实际像素和跨页隔离。主窗口的宿主滚动与流式 CPU 时间分别增加 53.7% 和 51.2%，滚动步间隔 P95 增加 1.18 ms。重排与页面唤醒的各自成本仍需分项测量。主窗口还会卸载历史批次，不能把常驻卡片场景的节省比例外推到整机。

单独启动进程逐张添加 13 张单行轻量回复，每次移到末尾、等待落高并静置 600 ms，计算后 12 次净增量。预算为十进制 10 MB。宿主增量中位数从 17.84 MB 降至 8.36 MB，超标从 12/12 降至 3/12。第 5、9、13 张新建画布组，分别增加 14.812、15.025、17.793 MB。宿主平均增量仍有 10.15 MB。两进程相加后中位数 8.74 MB，最大 18.17 MB，同样 3 次超标。没有降分辨率或以销毁文档来满足预算。

### 2026-12-25 长历史、输入与连续折叠

- 首屏单次建卡预算从 16 ms 降到 7 ms，持续滚动仍为 4 ms，按单张卡片边界让出事件循环。队列有进展才缩短续建间隔。用户滚过长历史占位时，将可见卡片同步计时从 100 ms 缩至 32 ms。切换时停止旧快照淡出和遮罩淡出之间的重复绘制。
- 非流式历史中的单块长文本（至少 12000 字符）先让出一轮布局，再交给渲染池。扩展围栏和协议标签保留原路径。回传时校验任务、序号、内容指纹和渲染配置。卡片回收取消待派发任务，转换异常允许同步回退。输入框复用草稿的 @ 检查结果，只缓存重复绘制的同一轮廓，限 100 万物理像素，隐藏时释放。
- 消息展开时可能收到两种不完整帧。第一种画布尺寸正确，但正文排版高度尚未匹配。第二种尺寸和高度都正确，但正文只画到旧视口的下沿。开合期间用角点传递高度，页面尚未观察到新视口时以零值标记。Qt 保留完整的上一帧并贴住页脚，丢帧后下一张整帧复制。长卡分段仍走绘制带同步。消息淡入完成时由 Qt 槽移除对应的透明度效果，避免回收期间执行悬空回调。
- 侧栏按分区和项目分别记录开合进度，复用按钮、支持途中反向，嵌套时按两级进度的乘积计算行高。关闭动效或使用虚拟列表时直接更新可见行。回归见 `tests/plugins/test_history_section_fold.py`。
- 离屏逐帧复测可运行 `DRIFOX_FOLD_CYCLES=60 python -m pytest tests/ui/test_message_fold_frames.py -m ui`。同时核验末行像素、页脚间距、滚动条贴底误差（≤2 px）和中途反向。超长历史末段到达另由 `tests/ui/test_history_first_paint.py` 验证。

macOS、Qt offscreen、Servo 宿主。用 `bench_scene_fluency.py --scenes first_paint,switch,scroll,history --session-rounds 180 --rounds 4 --repeat 2` 和 `bench_typing.py --chars 500 --with-mention` 比较，两轮主线程最大心跳间隔如下（毫秒）。这是事件循环的间隔，不能换算成完整加载时长或屏幕帧率。

| 场景 | 改前两轮 | 改后两轮 |
| --- | --- | --- |
| 主窗口首显 | 30.1 / 9.2 | 19.5 / 12.0 |
| 会话切换 | 23.9 / 34.1 | 27.3 / 25.3 |
| 长会话往返滚动 | 25.9 / 39.5 | 19.7 / 42.7 |
| 打开含约 9.6 万字符单条回复的历史 | 65.2 / 68.6 | 35.3 / 32.1 |

普通输入单键 P95 从 1.37 到 1.03 ms，500 键合计从 375.4 到 345.5 ms，最慢单键从 5.35 到 6.19 ms。滚动峰值没有稳定下降，额外采样发现垃圾回收、启动期模型目录更新与切换或滚动重叠。同期工作区另有历史侧栏改动，整窗计时只用于观察。折叠诊断在只校验布局高度时 120 次中发现 3 次末行错位，加上视口确认后 4 轮共 480 次未再发现。未覆盖原生桌面合成。

### 2026-12-25 会话搜索、输入与控件动效

会话搜索分批读取历史，约每 4 ms 在批次边界让出事件循环。清空、换词、离开会话均取消旧任务。按消息累计命中再二分定位，Qt 和网页只绘制约 256 处邻近高亮，保留全部计数和逐项导航。单行正文按实际内容和回报高度判断布局完成。输入框减少参数同步与路径解析，历史标题停留后才测量。按钮、设置导航与回复面板共用可中断过渡，隐藏循环动画停表。

macOS 离屏实测，6000 批各含 100 次匹配的搜索索引构建中位数从 21.48 降至 2.30 ms，额外 Python 分配峰值从 46.02 降至 0.87 MiB。单条含表情的 1 万次命中用户消息定位末项从 57.93 降至 0.81 ms。欢迎页小狐狸空闲重绘约从 63 降至 30 次/秒。40 轮会话和 48000 字符模拟输出下，五个场景前后均无 ≥50 ms 心跳停顿，首屏心跳 P95 改前 9.2 ms，改后两次为 14.1 和 10.3 ms。普通输入单键 P95 改前 1.31 ms，改后为 1.65 和 0.82 ms。同期工作区另有滚动和历史栏变更，整窗结果仅作观察。

回归见 `tests/widgets/test_message_search.py`、`tests/widgets/test_motion_unified.py`、`tests/ui/test_message_search_flow.py` 和 `tests/ui/test_left_card_toggle.py`。计时用 `benchmarks/bench_scene_fluency.py` 与 `benchmarks/bench_typing.py`，离屏测试不覆盖原生桌面合成。

### 2026-12-25 消息内折叠框与列表同步

手动开合时，整卡在同一帧更新折叠高度并通知 Qt，间隔至少 16 ms。列表从正文到气泡逐层布局，再根据当前阅读位置贴底或保留锚点。贴底时，若新尺寸的 Servo 画面尚未到达，上一帧的底边跟随页脚。长卡的分段位置仍由绘制带管理。

离屏回归见 `tests/ui/test_message_fold_frames.py`。用 360 px 高的折叠内容和末行色带逐帧检查收起、展开时的页脚间距与滚动条位置，允许 2 px 误差。另用 `tests/ui/test_compact_group_scroll.py` 检查上翻阅读时的标题位置与长卡收起后的高度。

### 2026-12-25 Qt 与 Servo 的空载和长会话物理占用

没有可注入的插件依赖目录时跳过宿主 SDK 预加载。实际注入前仍先加载宿主核心库，避免同名依赖覆盖。查询模块属性不再导入 MCP 传输层。没有启用的服务器且没有现存客户端时，跳过创建事件循环。保留外部插件的首导串行化、已启用服务器的后台预热和已有连接的同步。

聊天页归还复用池后立即暂停帧并释放共享映射，保留文档骨架，重新显示时恢复完整尺寸。macOS 的 Servo 宿主默认启用 `MallocSpaceEfficient=1`，尊重显式配置。构建脚本在应用包的 `LSEnvironment` 中给主进程设置同一默认值，Python 入口清除包注入的变量，避免外部工具继承。该选项有分配耗时与空间的取舍，未修改像素比、布局线程、动画、字体或可见页面的采样频率。

本机 macOS 离屏对照，以 `37b84e16d` 加当时工作区内容为基线，在独立副本中仅应用本轮优化。数据单位为 MiB，读取各进程的 `phys_footprint`。相加可能重复统计共享图形资源。空载走真实主入口，使用隔离空目录，保留可见的历史侧栏。第 16 秒采样，基线和源码默认各两次交替运行，模拟应用包环境三次，表中取中位数。应用包环境通过启动前设置相同变量模拟，未运行完整发行包。

| 场景 | 基线 Qt / Servo | 优化后源码默认 Qt / Servo | 优化后模拟应用包 Qt / Servo |
| --- | ---: | ---: | ---: |
| 空载 16 秒 | 246.5 / 67.5 | 208.6 / 59.3 | 146.3 / 59.7 |
| 第 120 次切换 | 194.4 / 461.5 | 184.0 / 410.3 | 157.4 / 408.5 |
| 停止切换约 7 秒 | 194.4 / 316.9 | 184.0 / 267.8 | 157.4 / 263.8 |
| 返回首页 33 秒 | 195.0 / 212.3 | 184.3 / 142.5 | 155.8 / 139.2 |

长测由 Qt 测试进程加载 8 个合成会话，每个 12 轮长文本，每次等待 1.75 秒，完整一轮约 255 秒。每组运行一次，结束时保留同一个首页视图。该场景不包含联网请求，测试进程的导入和侧栏状态与主入口不同。两种优化配置都另做了 10 次切换的像素核对，每组 40 张 Servo 帧与 10 张聊天视口和基线逐张一致。长测后段仍观察到 Servo 占用随切换次数增加，不能据此推断全天恒定。

单独复测时默认 48 次，下面的命令将次数设为 120。去掉 `MallocSpaceEfficient=1` 可对照源码默认启动。

```bash
QT_QPA_PLATFORM=offscreen MallocSpaceEfficient=1 DRIFOX_MEM_STEADY_WAIT_S=16 \
  .venv/bin/python -m pytest -q -s tests/perf/test_startup_budget.py tests/perf/test_memory_budget.py
QT_QPA_PLATFORM=offscreen MallocSpaceEfficient=1 DRIFOX_MEMORY_SOAK=1 DRIFOX_MEMORY_SOAK_ROUNDS=120 \
  .venv/bin/python -m pytest -q -s -m ui tests/ui/test_history_physical_memory.py
```

### 2026-12-25 消息卡流式显示节奏

默认的 Servo 块渲染器在收到首批正文时立即创建活动块。新块先显示约四分之一的文字，最少 1 个字、最多 8 个字。历史加载和整卡重建保持全文显示。首包和结束信号在同一轮事件循环抵达时，完成态从已显示的位置继续。

后续正文和独立思考块按距上次派发的时间合并，常规补丁间隔为 32 ms。稀疏包在下次事件循环派发，段落闭合等需要立即处理的事件仍可提前派发。内联 `<think>` 标签需要重新解析，单独按 80 ms 合并。

页面按最近到达间隔的移动平均值分配每帧字数，并根据积压加快显示。单个字在下一帧显示，大包目标窗口上限为 200 ms。窗口是调度目标，宿主忙碌或后台暂停时实际耗时可能更长。启用系统减少动态效果设置时，页面直接显示收到的内容。

在已有 Servo 宿主的环境中运行以下命令。

```bash
python -m pytest -q -s tests/perf/test_servo_stream_cadence.py
python -m pytest -q tests/perf/test_servo_prose_frames.py
```

第一个测试每个场景发送 24 批中文内容。通过页面内的 MutationObserver 记录活动块文字发生变化的时刻，检查文本只向前增长、最终内容完整、队列排空。它还覆盖首包与完成信号连发，以及富文本转换期间的表情符号。第二个测试检查原始和简洁两种模式下实际提交的图像帧，覆盖多轮工具调用、图表与正文交替输出。

本机 macOS 离屏对照，以 `3b559ab67` 版本的三个渲染文件为基线，其他环境保持一致，取各场景三轮测量结果的中位数。下表单位为毫秒。间隔 P95 表示 95% 的相邻文字更新间隔不超过该数值，末包耗时从页面记录最后一次投递开始，到显示全部文本为止。数据反映页面更新节奏，不包含网络耗时和桌面合成。

| 内容 | 批次间隔 | 更新间隔 P95 改前 | 改后 | 末包耗时改前 | 改后 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 正文每批 1 字 | 35 | 83.9 | 37.1 | 71.1 | 0.1 |
| 正文每批 4 字 | 90 | 72.7 | 42.8 | 102.7 | 100.5 |
| 正文每批 14 字 | 90 | 10.2 | 10.1 | 338.8 | 108.0 |
| 独立思考每批 4 字 | 90 | 171.9 | 44.0 | 267.8 | 96.1 |

这些时序数值供同机复测，测试不把特定机器的速度作为通过条件。

### 2026-12-25 长会话续写、会话释放和工具卡重绘

macOS arm64，Python 3.14.6，Qt 离屏。对照版本为 `bfb2bd205`，两边运行同一份新增或修正后的基准。时间列取预热后 9 次中位数，堆采样单独运行。下表的 MiB 仅统计 `tracemalloc` 启动后分配的 Python 堆，不可相加推算进程 RSS、网页渲染器或显存。

| 负载与指标 | 原版 | 优化后 |
| --- | ---: | ---: |
| 128 条共 16 MiB 推理字段，轻量重开后连续追加，单次保存 | 22.092 ms | 1.679 ms |
| 上述会话重开后首次追加，额外堆峰值 | 17.831 MiB | 0.561 MiB |
| 8 MiB 正文，估算 token、追加、再估算并释放会话，回收后仍持有 | 8.123 MiB | 0.032 MiB |
| 1,600 条历史失效后重复读取 | 1.124 ms | 0.006 ms |
| 32 段含 144 KiB 代码的 Markdown，渲染后仍持有 | 42.305 MiB | 8.063 MiB |
| 64 个各含 192 KiB 结果的工具块，渲染后仍持有 | 12.152 MiB | 3.992 MiB |
| 48 个各含 32 KiB 结果的工具卡折叠重绘 | 5.913 ms | 0.878 ms |
| 长单行 JSON 工具参数解析及折叠渲染 | 4.280 ms | 1.270 ms |
| 64,000 行日志生成 300 字符工具预览 | 4.743 ms | 0.003 ms |
| 64,000 行差异，摘要和首尾预览 | 4.990 ms | 3.094 ms |
| 上述差异预览额外堆峰值 | 4.383 MiB | 0.710 MiB |

- 保存时在同一事务内分批核对不可变引用和正文。正文未变时沿用原摘要，有编辑时回读扩展字段，缺失引用则回滚。无须迁移已有数据库。最多保留两个会话的摘要快照，单会话按规范化 JSON 计 8 MiB，单条 256 KiB，容器和索引另计。
- 快照上限会增加超大完整历史重复保存的计算量。另测 120 条各 128 KiB 推理文本，连续追加 12 次，完整载入时中位数从 0.61 ms 增至 3.04 ms，轻量重开后从 9.62 ms 降至 0.72 ms。超限部分重新计算摘要，原文和扩展字段完整保留。
- 读入会话时跳过一次性列表的缓存。替换、淘汰和释放时一并移除旧投影的 token 缓存及游标。其他线程在下次规范化入口处理失效记录，错过 256 次以上变动时清理本线程相关缓存。
- Markdown、工具块、代码高亮和差异行高亮分别按输入与输出字符串合计限制为 8、4、4、4 MiB，仍保留条数上限。超大结果直接返回。折叠卡只切取当前段，差异只切分可见首尾，单列与双列复用行 HTML。清空缓存后可重新建立高亮格式化器。
- 历史卡从占位高度恢复时，即使首屏的批量提交器已空闲，也在同一帧更新布局、滚动范围和阅读锚点。短会话 6 轮消息的离屏采样中，原版出现过 182 像素的短暂位移，修复后连续 3 次通过首屏位移检查（允许 4 像素）。普通流式卡沿用原有开关。
- 启动和空载没有测出稳定改善。原版 3 轮启动中位数 878 ms，优化过程中三组中位数分别为 886、923、956 ms。原版空载进程树两次采样 340–348 MiB，优化后各轮 337–343 MiB。在独立目录只应用性能补丁，指定相同的 Servo 宿主复测，启动中位数从 873 ms 变为 849 ms，空载进程树从 308–313 MiB 变为 309–315 MiB。启动和进程树均在现有 1,500 ms 和 1,200 MiB 预算内。

复测命令如下。扩展字段基准改用真实仓储保存和读回，工具历史基准移除已不存在的 `tool_prune` 注册，使用临时数据目录。新增测试包含堆占用断言，耗时只供本机对照。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q -s \
  tests/perf/test_chat_history_cost.py tests/perf/test_context_memory.py
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q -s \
  tests/perf/test_startup_budget.py tests/perf/test_memory_budget.py
```

### 2026-12-17 Servo 内存压力闸门改用物理占用

macOS Servo / Metal 进程的 RSS 会漏计大量图形资源。本机采样中，Python RSS 为 971 MiB、共享 Servo 宿主 RSS 为 645 MiB；对应的 phys_footprint 分别为 1,244 MiB 和 2,401 MiB。此前 RSS 阈值均未达到，内存压力回收不会运行。

压力闸门现在按 macOS 物理占用判定，其它平台保留 RSS，原始 RSS 快照继续提供原有指标。Renderer 占用超过 800 MiB 后，活跃窗口会回收距视口至少 4 批的离屏卡片，非活跃窗口至少 2 批，视口内及流式页面仍受保护。压力采样和 UI 回收检查均从 45 秒缩短至 15 秒。新增采样器和压力闸门回归覆盖跨平台回退、RSS 与 footprint 分离、陈旧快照、超阈值且 RSS 未超阈值的场景。

macOS 按子进程分别读取的 footprint 相加可能重复计入共享图形资源，因此它适合触发保守的离屏回收，不等同于精确的应用树总内存。该改动让压力判据能识别实测到的图形负载，最终可回收量仍取决于视口保护范围及 Servo 是否释放已卸载页面的资源。

### 2026-12-15 消息卡片折叠与切页恢复

聊天列表由 Qt 控制纵向滚动。整卡按没有限高的 `body.offsetHeight` 加 2 个逻辑像素排版，独立查看页仍读 `scrollHeight`。取消长回复的分段绘制时，网页和 Qt 都回到上一次确认的起点。快速切页保留卡片，持续隐藏 500 毫秒后再回收可重建的批次。

离屏 Servo 回放中，在约 3048 像素高的正文后加入 710 像素的隐藏绝对定位元素，原滚动高度升至 3758 像素。修复后卡片按正文高度落位，折叠、改宽和恢复后，最后一条追问与卡片页脚相距约 19 个逻辑像素。回归用例见 `tests/ui/test_compact_group_scroll.py`，同时核对网页坐标、Qt 绘制起点和末行像素。

单独测量页面测高开销时，把 120 个含代码正文的容器追加到合成回复，禁用控制台转发，交替执行保留与跳过内层滚动检查的两版 `reportHeight`。每组 40 次，交错 10 轮，本地每次测量约从 0.22 毫秒降至 0.05 毫秒。此项不含跨进程传输、Qt 布局和屏幕合成。

### 2026-12-12 插件市场打开卡顿：首帧阻塞 279ms → 60.8ms（主仓库实测）

**现象**：点击侧栏打开插件市场（`plugin-marketplace` 浮动卡，full 覆盖层）时主线程一次性阻塞。稳态数据（主仓库 `.drifox` + 用户插件环境，8ms 心跳口径）：
| 项 | 优化前 | 优化后 |
|---|---:|---:|
| 首次打开 max 阻塞 | 279.1ms | **60.8ms** |
| long task（>50ms） | 2 次 | 1 次 |
| 同步段 toggle | 28~36ms | 26.5ms |
| 干净数据环境（工作树） | 49.4ms / 0 次 | **33.9~43.5ms / 0 次** |

**根因（按贡献）**：
1. **超大位图图标主线程解码 258ms**：用户插件 `ponytail/assets/logo.png` 5422×6201 / 567KB，PNG 解码不支持按目标尺寸抽稀，`QImageReader.setScaledSize` 无效。
2. **图标渲染重复**：原 SVG 每次 `QSvgWidget.load` 3.6ms/个（26 个 93ms）；位图每次解码+缩放 2.4ms/个。
3. **一次性建卡**：探索页 18 张 `_ExploreCard` × 2.3ms = 88ms、首批 16 行同步建 43ms；行渲染帧预算原为 60ms（本身就允许一次 60ms 阻塞）。
4. **首次性 C++/QSS 成本**：qfluentwidgets `StyleSheetManager` 首次 `getStyleSheetFromFile` 53ms（polish 时才读）、`StrongBodyLabel` 首建 51ms、首个 `TransparentPushButton`+筛选 QSS 50ms、`QNetworkAccessManager` 首建 55ms。
5. **调试日志**：`[DEBUG-mp]` 每次渲染写盘实测 52.9ms。

**改动**（`plugins/plugin-marketplace/ui/`）：
- `_squircle_avatar.py`：图标渲染统一走 `_render_icon_image`（纯 QImage，可跨线程）+ `_scaled_icon_pixmap` 按 (路径, mtime, 尺寸, dpr) 缓存；SVG 用 QSvgRenderer 一次渲好；>300KB 位图走 `QThreadPool` 后台渲染，先显示缩写头像、完成后 signal 回主线程回填并写缓存。
- `cards.py`：`_RENDER_FRAME_BUDGET_MS` 60→12、新增 `_EXPLORE_FRAME_BUDGET_MS=12`；探索卡填充改**全局队列**（跨分组共享帧预算，原来按分组各自分帧会在同一帧叠加 3×16ms）。
- `ui/__init__.py`：`register_ui` 时挂 1.5s 空闲预热 `_warm_plugin_ui_do`——NAM、QtSvg 图标渲染、`_ExploreCard`/`_PluginRow`（含已安装/更新/搜索高亮三种分支）/`_ExploreGridSection`/`TransparentPushButton+筛选 QSS`，并对全部子控件 `ensurePolished()`（StyleSheetManager 首次读 QSS 在 polish 路径）。
- 删除 `_render_plugins`/ctor/show_card/`_start_load` 的 `[DEBUG-mp]` 计时日志（merge-diff 三条保留）。

**验证**：
- 首次打开（主仓库）：279.1 → 60.8ms；工作树干净数据：49.4 → 33.9/43.5ms、long 0。
- 图标视觉：改动前后 48k 图标渲染 PNG 像素差异 1.37%（仅抗锯齿，形状/尺寸/位置一致）；异步回填验证 303 个可见图标 = 162 真实图标 + 141 头像兜底、pending 0。
- 回归：`tests/perf/test_marketplace_scroll_blit.py`、`tests/core/test_ui_plugin_registry.py`（13 failed 为存量基线，主仓库同数）。

**剩余**：主仓库单次 ~52ms 落在首批行首个 `QProgressBar` 创建（C++ 样式引擎首次，预热构造同一控件未消除，疑为 QSS chunk 首次解析）。下一步可把首批行渲染再延后一拍或把进度条 QSS 改为对象名选择器（走已预热的全局样式）。

### 2026-12-12 超长单卡历史加载：首帧建块分片，1.35s 阻塞降到 79ms（残留为冷导入）

**现象**（`benchmarks/bench_scene_fluency.py --scenes history --live`，48k 单卡会话）：切到该会话时同步 `_reconcile` 一次建 377 块，long task 2 次 / 累计阻塞 **1350.6ms** / 单次 max 1242.6ms。

**首帧拆解**（`--instrument-blocks`，`layout` 场景新增 `first render` 打点）：
| 项 | 次数 | 累计 | 平均 |
|---|---:|---:|---:|
| 首帧 `set_markdown` 总计 | 1 | 385~434ms | — |
| `reconcile_widgets` | 1 | 369ms | — |
| └ `_build_block_widget` | 377 | 209ms | 0.55ms/块 |
| `parse_blocks` | 1 | 15.3ms | — |
| `_md_to_html` | 3 | 14.4ms | — |
| `_block_key` | 754 | 0.6ms | 0.001ms |

**优化**（`MarkdownBlockViewer`）：非流式首帧且正文 ≥4000 字符、≥40 块时进入分片建块——**按时间预算而非固定块数**：每拍构建到累计 16ms（`_PAGED_BUDGET_MS`）即让出事件循环，块大少建、块小多建（固定 12 块/拍时，代码块密集批仍会冲到 53ms）。追加语义与 `reconcile_widgets` 空表分支一致（slot/fp 直接 append），不走 reconcile 避免每拍 O(n) 重扫。`refresh_theme`/`_perform_update` 等任何整段 `_reconcile` 会先取消分片。`MessageCard.is_layout_height_settled` 对分片未完成的 Qt viewer 判 False，避免回收器取到偏矮的中间高度（滚轮跳动）。

**冷启动预热**（`markdown_block_viewer.warmup_qt_renderer`）：首个 `CodeBlockWidget` 构造 53ms（pygments 高亮编译 + QTextEdit 首次创建 + SVG 图标渲染 + 字体发现），不预热会在首帧计一次长任务。`main_widget` 在 deferred queue 注册 idle 任务（1500ms）预热，预热本身 238ms（不阻塞可见首屏）；`_qt_renderer_enabled()` 关闭时不执行。实测预热后 48k 流式场景 **long=0 / blocked=0ms**（未预热时 1 次 87ms）。验证：主窗 show 后 pump 3s 检查 `_WARMUP_DONE=True`、`qt_renderer_warmup` 已入队。

**A/B（同命令、live、rounds 2）**：
| 场景 | 同步建块 | 分片建块 |
|---|---:|---:|
| history long / 阻塞 | 2 次 / 1350.6ms（max 1242.6） | **1 次 / 79.1ms（max 79.1）** |
| history p95 | 19.2ms | 34.4ms（分片期每拍有布局尾随） |
| switch / scroll long | 0 / 0 | **0 / 0** |

分片后残留的 1 次 79ms 阻塞栈为 `_make.py` attrs 类生成与 `importlib.metadata.entry_points`——进程内首次触发的模块冷导入，非渲染成本。

**正确性**：
- 48k 卡离屏实拍（独立脚本，dev 同步版 vs 分片版）：viewer 高度 39333、377 块、PNG **MD5 相同**。
- `tests/perf/test_paged_first_render.py`：分片最终块序列与每块文本内容与同步版严格一致（高度不比绝对值：pytest 缺字体目录，且代码块 6px 滚动条高度受建块时序影响）。
- 回归：分片 + 高度缓存 + 回收 + 流式几何共 7 passed / 5 skipped。

**已知边界**：分片只覆盖「非流式首帧 + 走 body/side 分流路径」；`mode.plan` / `mode.grouped` 分支与主题切换重建仍同步一次性建块（低频，未处理）。

### 2026-12-12 正文块控件拆解：QLabel heightForWidth 全量重排是单次布局主成本

**拆解手段**（`benchmarks/bench_scene_fluency.py` 新增 `--instrument-blocks`、`--layout-iters`、`layout` 场景与消融）：
- 块控件虚方法插桩必须**子类替换模块级类符号**：Qt 的 `sizeHint/heightForWidth/resizeEvent` 由 C++ 虚分派，运行时 `setattr` 进不了 vtable；替换 `markdown_block_viewer` 内类名后 `_build_block_widget` 按全局名取到探针子类（已验证 `{'sizeHint':1,'heightForWidth':2,'resizeEvent':1}`）。
- 函数级插桩（`parse_blocks` / `_parse_blocks_incremental` / `_slot_items` / `reconcile_widgets` / `_block_key` / `_build_block_widget`）+ `layout` 场景消融（逐类 hide/缩短）。

**48k 纯 Qt 卡（377 块 = 189 RichTextLabel + 188 CodeBlockWidget）单次正文布局拆解**：
| 项 | 次数/拍 | 累计/拍 | 说明 |
|---|---:|---:|---|
| 正文布局总耗时（宽 ±1px） | 1 | 6.1ms | 全部块都收到 resize |
| `RichTextLabel.heightForWidth` | 9.4 | 0.35ms | 平均 37µs/次 |
| `CodeBlockWidget.resizeEvent` | 188 | 0.16ms | 平均 0.9µs/次 |
| 0ms 高度定时器尾随（`_update_height`） | 188 | 0.71ms | `document().size()`，代码块内容小 |
| 消融：全部块 hide | — | 0.0ms | 布局成本 = 块数驱动 |
| 消融：正文改短文本 | — | 8.0ms（≈基线） | **文本长度不是布局成本来源**；成本在「每块几何处理」 |

**流式真实路径（48k、30ms/chunk、会话 12 轮）块控件累计**：
- `RichTextLabel.heightForWidth`：**271,358 次 / 14,272ms**（52.6µs/次）——流式期第一大单项。
- 微基准证实根因：QLabel 的 C++ `heightForWidth` **同宽重复调用也每次全量重排 QTextDocument**（98.5µs/次 vs 换宽 83.6µs/次，n=1/189 一致），不按宽度缓存；布局链一次重排会对同一块查 2~3 次。

**优化**（`markdown_block_viewer.RichTextLabel`）：按宽度缓存 `heightForWidth`，`set_html` 与 `changeEvent(FontChange/StyleChange)` 清空，宽度种类 >16 整体清空。

**A/B（48k、30ms/chunk、会话 12 轮、同命令）**：
| 指标 | 优化前 | 优化后 |
|---|---:|---:|
| `heightForWidth` 累计 / 平均 | 14,272ms / 52.6µs | **179ms / 0.73µs（-98.7%）** |
| `ChatMessageLayout.setGeometry` 平均 / max | 2.30ms / 21.0ms | **0.23ms / 2.1ms（-90%）** |
| 流式 p95 / max | 19.6 / 74.6ms | **9.6 / 30.1ms** |
| 长任务（>50ms） / 累计阻塞 | 10 次 / 627.6ms | **0 次 / 0ms** |

96k、30ms/chunk、会话 12 轮：p95 10.1ms、max 32.3ms、**长任务 0**（目标 <5 达成）。`switch`（中位 231ms，含 180ms 等待）与 `scroll`（523ms/42 步）场景长任务均为 0。

**正确性验证**：
- 缓存值与 `QLabel.heightForWidth` C++ 真实值逐宽度一致：360 组 0 偏差（含 795/794/700/320 交替）。
- 失效路径：`set_html` 变长/变短、字号 24px→10px 后均与真实值一致。
- 离屏实拍（同脚本在 dev 与工作树各跑一次 48k 卡，`viewer.grab()`）：PNG **MD5 完全相同**，377 块高度/位置 0 差异。
- 回归用例：`tests/perf/test_richtext_height_cache.py`（3 passed）。

**剩余**（下一步靶点）：`_perform_update` 2.3ms/次（492 次 / 1.15s）：`parse_blocks+_parse_blocks_incremental` ≈0.57ms、`reconcile_widgets` 1.26ms（其中 `_block_key` 全量扫描 378 次/拍 0.34ms、`_build_block_widget` 一次性 287ms）。长任务已归零，此项只影响每批渲染延迟。

### 2026-12-12 Qt 渲染器通道流式布局卡顿基线（待优化）

`DRIFOX_QT_RENDERER=1` 下 96k 字符流式（每批 40 字符、8ms 节拍，`benchmarks/bench_scene_fluency.py --live --scenes stream --stream-chars 96000 --repeat 2`）：

| 指标 | 轮 1 | 轮 2 |
|---|---:|---:|
| 长任务（>50ms） | 265 | 319 |
| 卡顿（>100ms） | 77 | 86 |
| 累计阻塞 | 22,485 ms | 28,115 ms |
| 单次最长 | 173.1 ms | 197.4 ms |

阻塞栈集中在 `ChatMessageLayout.setGeometry`（70.3ms × 114 次）→ 其内部穿透到 `splitter_corners.SplitterCornerController.eventFilter`（全局 app eventFilter，64.0ms × 17 次）与 `MarkdownBlockViewer.resizeEvent → MessageCard._on_qt_viewer_height → _on_message_card_height_changed`。即每次聊天容器重排都要遍历容器内全部卡片（48 卡实测 70ms/次，约 1.45ms/卡），纯 Qt 富文本卡（6k 字符）的重排是主成本。

已有否证实验（不要重复走）：

- 去掉 `setGeometry` 里的同步 `QApplication.sendEvent(area, LayoutRequest)`：长任务 265→247、319→317，无改善。说明成本在 `super().setGeometry()` 内的全量布局，不在那次同步事件。
- 收尾帧（`ctx.streaming=False`）也走拆段：`_v2_finalize_incremental` 帧实测 finish_ms 从 57.7~63.8ms 涨到 114~242ms。原因是流式期间 v2 走 `_emit_v2_live_slice` 行内尾通道，稳定段根本不进 `BlockCache`，收尾拆段只是把一次整块渲染拆成上百次小渲染（每次重复 markdown 实例 reset 与段解析）。已回退。
- 硬边界（`\n\n` / ``` / `</think>`）渲染加 50ms 最小间隔：setGeometry 1269→1301 次、阻塞 3835→3903ms，无改善。段落边界不是主要放大源。
- `_perform_update` 内 `_body_lay.setEnabled(False)` 冻结正文布局再统一重算：setGeometry 1269→1279 次，无改善。失效点不在正文布局层，而在「卡片 sizeHint 变化 → 容器布局」这条父链。
- 关掉卡片高度上报（`_on_qt_viewer_height` 不 emit、不 updateGeometry）：setGeometry 1269→1016 次（-22%）、阻塞 3835→3756ms（-4%）。高度上报只是链条一环，不是主体。

### 2026-12-12 Qt 通道布局链分解（插桩，`--instrument-layout`）

48k 字符流式、每批 40 字符、30ms 节拍（贴近真实模型 20~60ms/chunk），窗口 1000×700，会话 24 轮 × 6k：

| 插桩项 | 次数 | 累计 ms | 平均 | 最大 |
|---|---:|---:|---:|---:|
| `ChatMessageLayout.setGeometry` | 2262 | 4882 | 2.16 | 17.7 |
| `MarkdownBlockViewer._perform_update` / `_reconcile` | 553 | 1125 | 2.03 | 18.3 |
| `MessageCard.append_text` | 1600 | — | 0.1 | 2.7 |
| `SplitterCornerController.eventFilter` | 521,967 | 370 | ~0 | 0.2 |
| `MarkdownBlockViewer.resizeEvent` | 481 | 20 | 0.04 | 0.3 |

关键比例：**一次正文渲染 → 4.3 次容器重排**（2262 / 553）。空转对照（`--stream-no-append`，同样泵 1200 批事件）只有 8 次 setGeometry / 0.1ms，重排完全由内容投递驱动，不是事件循环底噪。

调用栈指纹（`--stack-for ChatMessageLayout.setGeometry`，12k/30ms）：559 次采样中 544 次栈顶是 `card.append_text` 行，其余零星来自 tab 切换与懒加载——重排由「追加文本 → 卡片 sizeHint 失效 → 容器布局」直接触发，没有第三方定时器参与。

投递速率的影响：同一 48k 文本，8ms 节拍长任务 51 次 / 阻塞 3835ms，30ms 节拍 13 次 / 阻塞 851ms（场景时长同时拉长约 4 倍）。探针人为高频会放大次数；按真实速率仍是「每 2~3 秒一次 >50ms 阻塞」，未达卡顿归零。

下一步方向（按证据优先级）：减少一次渲染引发的重排轮次，而非减少渲染次数——`_reconcile` 内 `reconcile_widgets` 造成多次 sizeHint 失效，需要把「内容变化」与「容器布局提交」解耦（例如流式期间用提交高度代替自适应高度）。

### 2026-12-12 Qt 通道重排归因：次数不是瓶颈，单次成本随内容长度走

三条实验（探针 `--instrument-layout` / `--throttle-height-ms` / `--session-rounds`）：

1. **重排间隔分布**（12k/30ms，551 个间隔）：`<5ms` 375 次、`5~20ms` 54、`20~60ms` 20、`>60ms` 102。即六成重排是同一事件循环内的连锁，而非跨渲染周期。
2. **固定高度按窗提交**（`--throttle-height-ms 200`，把 `_on_qt_viewer_height` 改成记账 + 定时 `setFixedHeight`）：12k 场景 `setGeometry` 552→245（-56%）、同帧连锁 375→92（-75%）、`resizeEvent` 187→4。但 48k 场景 **长任务 13→16、累计阻塞 851→980ms**（p95 18.2→14.1）。结论：布局次数不是卡顿瓶颈，固定高度反而让每次提交时 viewer 内部压缩重排更大（单次 max 17.7→31.2ms），且存在内容被裁的视觉风险。该方案已回退。
3. **单次布局成本与会话体量**（同样 12k 流式、30ms 节拍，会话 4/12/24 轮）：`setGeometry` 平均 0.59 / 0.57 / 0.60ms，完全平坦。48k 内容时升到 2.38ms。即**单次重排成本由活动卡当前文本长度决定，与聊天区卡片数无关**。

据此，Qt 通道的优化靶点应为「单张长文本卡每次布局的重排成本」，而不是减少卡片数或重排次数。下一步要拆 `MarkdownBlockViewer` 内部：块控件的 `resizeEvent` / `QTextEdit` 文档重排 / `heightForWidth` 各自占比。

### 2026-12-12 活动文本块拆段渲染去 O(n²)

流式期间活动 `text` 块每批整块重渲：文本逐 chunk 增长 → 块 key 每批变化 → 已定型前缀跟着重跑一遍 markdown 解析，成本随全文线性上升（累计 O(n²)）。`render_blocks` 原本只对「含 think/tool 协议标签」的活动块拆段（稳定段 + 活动尾），普通长正文完全走整块路径。

改法（`app/widgets/render/block_render.py`、`app/widgets/render/cache.py`）：

- `_safe_to_split`：长度 ≥1500 字符的普通正文也走拆段；插件 tag / inline SVG / 渲染型 fence（echarts/mermaid/html/widget/svg + 插件 fence）依赖整段上下文（多 tag 合并、fence 骨架、vault key），一律退回整块。判据用固定行内白名单（`_INLINE_SAFE_TAGS`），不查运行期插件注册表——注册表在插件未加载时为空，会让同一段文本时而拆时而整块。
- `_locate_segments`：段起点用顺序游标而不是全文 `find`，长文本几百段的定位从 O(段数×全文) 降为 O(n)。段内容重复时 `find` 会命中文中另一处同文段，实测出现过同一段渲染两次。
- `_merge_adjacent_spans`：相邻列表/引用段先合并区间再取原文连续切片，保住单个 `<ul>/<ol>/<blockquote>`（`- a\n\n- b` 整串是一个 loose list，拆开成两个会间距翻倍、有序编号重置）。合并必须取原文切片，用 `\n\n` 重新拼接后不再是原文子串，回查必然错位。
- `BlockCache._MAX_ENTRIES` 128 → 1024：96k 纯段落拆出约 820 个稳定段，容量不足时早期段被 LRU 淘汰，O(n²) 原样回来（实测容量 128 时仍是 128ms/批）。

同机测量（`benchmarks/bench_block_render_stream.py`，每批 40 字符）：

| 场景（96k 字符 / 2400 批） | 改动前 | 改动后 |
|---|---:|---:|
| 纯段落累计耗时 | 61,223 ms | 5,353 ms（11.4×） |
| 纯段落末批耗时 | 127.96 ms | 4.20 ms（30×） |
| 含列表+代码块累计 | 82,528 ms | 6,016 ms（13.7×） |
| 含列表+代码块末批 | 70.74 ms | 4.43 ms（16×） |

正确性口径：真实会话库 157 条纯 markdown 长消息（≥1500 字符，累计 2M 字符预算）逐条比对「流式拆段 vs 全量渲染」的可见文本，0 差异；另 472 条含 tag/SVG 的长消息按生产口径走整块，不参与拆段。合成语料覆盖段落/列表/有序列表/引用/代码块/混合七种形态。回归锁在 `tests/widgets/test_block_render_stream_split.py`（等价、缓存命中、特殊内容回退、短文本不拆）。

真实 GUI 复测（新增 `benchmarks/bench_scene_fluency.py`，主线程 8ms 心跳 + 后台 5ms 抓阻塞栈，96k 流式三段文本）：改动前 1 次长任务 62.1 ms（栈落在 `block_render.render_block`），改动后 3 轮均为 0 长任务、0 卡顿，最大帧间隔 45.5 ms 且来自 attrs 首次生成类的 52 ms 一次性开销（不在场景采样窗内）。

### 2026-12-11 Servo 正文逐帧续写

活动正文把新增字符写入当前段落、标题或列表项。闭合段切片、尾部 Markdown 更新和流式收尾沿用已经显示的进度。工具组自动收起时先落实其高度，再排版紧随其后的正文。消息卡上的 ECharts 和 Mermaid 节点在尾部刷新时按内容复用。

Windows 离屏回放经 `MessageCard` 注入三轮共四个工具调用，第一轮并发、逆序返回。两张流式生成的图表之间及图后都有正文，最后一段跨行。原始布局采集 230 帧，简洁布局采集 198 帧。在 12 个续写窗口逐帧将新增字形与该段的最终图像对齐，220 帧内均无错位或已显示字形消失。开始续写后相邻文字变化的间隔，原始布局中位数 16.0 ms、P95 32.2 ms，简洁布局中位数 16.1 ms、P95 34.7 ms。这里记录 Servo 提交给 Qt 的图像。复现入口为 `pytest tests/perf/test_servo_prose_frames.py`，设置 `DRIFOX_PROSE_FRAMES` 可指定截图与时间戳的保留目录。

另用 75 段共 13,800 字符的中文 Markdown 样本（含加粗标记），每批输入 40 字符，单独测量 Python 生成页面补丁的开销。预热一轮后取五轮中位数，累计耗时从 78.6 ms 降至 34.3 ms，累计 JavaScript 载荷从 593,579 字节降至 119,599 字节。

### 2026-12-10 Servo 消息卡片流式更新

原始布局和简洁布局在替换正文块时都按内容复用已渲染的 ECharts 与 Mermaid 节点，并释放已经移除的图表。折叠过渡只在重建区域冻结一帧。工具完成标记在入场动画的时间窗口结束后清除。离屏 Servo 回归通过消息卡片连续追加四段短文本，检查 ECharts 实例、画布身份与工具状态点的动画启动次数，见 `tests/widgets/test_servo_chart.py`。

### 2026-12-08 空白标签页创建与首次发送

空白页复位聊天区时跳过全局渲染缓存清理、堆回收和历史消息释放。后台标签页收到历史刷新通知时只标记欢迎卡数据过期，重新显示时读取最新数据。首条消息与排队续发在对应会话的 SessionStart hook 完成后交给引擎，等待期间 Qt 继续派发输入、切页与停止事件，保留 15 秒的放行上限。

### 2026-12-08 对话预处理与停止收尾

UI 引擎在启动预处理线程前接入完成信号，预处理期间计入繁忙状态。停止操作立即唤醒等待中的发送。旧线程返回的 hook 输出、已经排进 Qt 事件队列的流式信号，以及延迟完成的图片编码，都按发起请求校验归属。

每轮停止独立领取 worker，在后台读取中断快照后清理。用户已开始下一轮时，上一轮的快照不会覆盖新回复。耗时与服务商信息仅补到当前回复的助手消息。离屏回归见 `tests/core/test_presend_timeout_guard.py`、`tests/widgets/test_reply_stop_ownership.py` 和 `tests/widgets/test_deferred_send_busy_guard.py`。

### 2026-12-08 工具迭代期间的消息卡片回收

滚动回收、渲染配额和 RSS 内存闸门都保留当前回复及尚无历史数据可重建的批次。工具执行间隙即使卡片高度已经稳定，后续工具结果与思考块仍写入同一张卡片。RSS 闸门每次扫描只读取一次视口范围，只将实际卸载的批次计入回收数量。

重建已量过高度的长卡片时，网页的首次高度上报按回收前的正文高度做塌缩检查。确认内容确实变短后才解除占位，正常正文到达时直接采用实高。离屏回归见 `tests/widgets/test_recycle_rendered_guard.py` 与 `tests/widgets/test_t42_pin_unpin.py`。

### 2026-12-04 分组内工具详情

展开「工具与思考」后，收起的工具保留空正文。点击某项时优先取该次调用的块数据，由渲染线程池生成详情。组内直接提交最终高度，再次展开时复用本页已有正文。无界面 Chromium 回归覆盖同组 12 个工具、加载期间收起和再次展开，见 `tests/widgets/test_tool_block_lazy_body.py`。

### 2026-11-28 工具结果与会话缓存驻留

Windows、CPython 3.14.2。保留 512 条处理后的历史，每条输入为约 40 KiB 的 JSON 工具日志，逐条送入四层 `ContextPipeline.ingest_tool_results`。预热后到最后一条处理完成并回收 Python 垃圾，三个独立进程的 **RSS 增量中位数从 39.36 MiB 降至 2.90 MiB**。前后整段历史的 SHA-256 相同。此回放测量上下文处理进程，未启动桌面窗口。

以下各行独立运行，用 `tracemalloc` 统计释放测试输入后仍驻留的 Python 堆。

| 场景 | 改动前 | 改动后 |
|---|---:|---:|
| 128 条约 128 KiB 工具日志，去除行尾空格 | 32.04 MiB | 3.76 MiB |
| 同批 JSON 工具日志，提取结构骨架 | 16.09 MiB | 3.90 MiB |
| 当前线程估算四份 2 MiB 消息，执行会话清理 | 8.00 MiB | <0.01 MiB |
| 32 个会话各向 SQLite 写入一个约 256 KiB 的压缩差异字段 | 8.27 MiB | 0.02 MiB |

规范化和骨架化各保留最多 512 项、4 MiB 字符串，超预算结果直接返回。token 估算完成即清空临时原文槽，会话切换同步清理调用线程的消息列表与前缀游标。SQLite 的差异写入基线保存最近 32 个会话的行指纹，短于 32 字节的值直接比较，其余用 SHA-256。冷会话下一次保存会重建基线。数据格式保持兼容，回归测试逐项读回完整字段。

桌面端在卡片高度落定后复用 500 ms 滚动空闲定时器复核配额。两个各 20 轮的历史会话（其中一个含 4K PNG）交替切换 10 次，修复前曾留下 16–17 张已渲染卡片，配额为 12。修复后两个独立 Windows Qt 进程均回到 12/12 张。两次主进程 Private Bytes 分别由 782.9、776.4 MiB 到 821.3、821.9 MiB（切换后 5 秒内逐秒采样的最低值），不含 Chromium 子进程。复测命令为 `python -m pytest tests/ui/test_ui_virtmem.py::test_session_switch_memory_rebounds -q -s`。快速切换时曾在改动前后均观察到 Chromium 原生访问冲突；上述测量在每次切换的末张卡片高度落定后采样。

运行 `python -m pytest tests/perf/test_context_memory.py -q -s` 可复测这些场景。单独运行 `test_tool_history_process_rss` 可隔离同一测试进程中其他场景预先分配的内存。

### 2026-11-28 流式正文扫描、卡片占用与隐藏标签面板

Windows、Python 3.14.2、Qt 5。普通文本批次跳过标签注册表查询；跨批标记从最后一个可能的 `<` 续扫，已完成行只保留围栏检测所需的 32 字符尾部。消息卡在第一次需要时才创建拖动占位和交互选项区。隐藏标签面板时暂停状态动画，面板显示且窗口拖动结束后按当前标签状态恢复。

| 同机测量 | 改动前 | 改动后 |
|---|---:|---:|
| 扫描 12,000 批纯中文正文的累计耗时 | 207.21 ms | 18.06 ms |
| 保留 100 张助手卡片的主进程 RSS 增量 | 17.00 MiB | 15.98 MiB |
| 每张卡片的 Qt 子对象数（其中为控件） | 37（16） | 34（14） |
| 面板隐藏后 400 ms 内的状态动画回调 | 5 次 | 0 次 |

扫描与卡片测量取三个独立离屏进程的中位数。每个进程对 32 字符正文的协议扫描重复五次取中位数，再批量创建尚未挂载浏览器的助手卡，运行事件循环 300 ms 并执行 Python 垃圾回收后读取 RSS。100 张卡片的构造耗时中位数为 149 → 165 ms，本次未观察到构造提速。

真实窗口组合回放覆盖短历史、长历史、欢迎页打开历史、布局变化和流式正文。均匀与突发输入下，可见文字增长间隔中位数在改动前后均为 17 ms，P95 分别为 82 → 84 ms、83 → 83 ms。组合回放首次在 Qt 退出清理时出现访问异常，改动前快照与改动后重跑均正常退出。回放入口为 `tests/ui/test_history_first_paint.py`、`tests/ui/test_chat_layout_preview.py`、`tests/perf/test_visible_text_cadence.py`。

### 2026-11-28 空标签页的欢迎视图

切回时，卡片按重新挂载的 viewer 实际高度重置高度记录。否则会话列表高度与回收前相同时，去重会跳过布局更新，把列表裁在起步高度。真窗回归在切走前先显示最近会话，切回后通过 `elementFromPoint` 检查条目中心是否可见、可点击，再验证发出的会话 ID。

内置会话列表隐藏 1.5 秒后归还轻量 WebEngine 视图，切回时用该页最新的会话列表恢复。短时间内切回保留原视图。插件欢迎页自行持有交互状态，不参与此回收。输入框的 15 秒提示轮播随显隐启停。

Windows 真窗，使用 `tests/perf/test_new_tab_baseline.py` 的 `tab_env`。预热首页后依次新建 4 个空页，每次等待欢迎卡和工作目录就绪，再等待 400 ms；最后静置 3 秒。改动前后各一次，5 页时主进程 RSS 为 467.4 → 441.0 MiB，子进程 RSS 之和为 243.1 → 170.0 MiB（子进程求和可能重复计入共享页）。挂在标签页上的欢迎视图和运行中的提示轮播均由 5 个降为 1 个；池中的空闲视图计入内存。新建同步段分别为 51–65 ms 和 52–81 ms，这次采样没有显示创建提速。

`test_hidden_welcome_releases_and_restores_viewer` 验证快速往返、隐藏后释放、提示轮播恢复、后台列表刷新和点击最近会话信号。`tests/ui/test_history_first_paint.py` 验证实际历史会话打开后的首屏。

### 2026-11-28 动态背景和 UI 插件生命周期

Windows、Python 3.14.2，同机对照改动前快照和工作区。8 个区域共用 640×360 素材和 800×450 输出规格，后台预取 3 帧时，实际缩放调用从 24 次降至 3 次。1 个可见、7 个隐藏的订阅者共享素材时，每帧只向可见图层派发。Qt 已销毁而 Python 仍持有引用的最后一个图层，在下个时钟节拍被摘除，解码线程随源回收退出。

对只含空 `register_ui` 的测试插件，首次装载后连续 20 次请求启用，五轮中位数由 37.07 ms 降至 0.68 ms。同目录复用已注册模块，换目录和显式热重载重新注册。测试覆盖首次注册中途失败后移除模块、侧栏项、设置卡，以及修正后重新启用。

主题可见页即时刷新、隐藏页显示时补刷，以及后台对话的现有回归已运行。短对话、长对话和欢迎页打开历史的三组真实窗口回放通过。双标签页测试创建了两个独立窗口，因缺少历史浮动卡跳过了后续隔离断言。本轮测量不含整窗切主题到稳定绘制的耗时。

### 2026-11-28 简洁模式正文收尾

简洁模式正文保留逐帧显示。最近一次入队后连续 110 ms 没有新文字时，按该批入队时的积压量设置最低显示速度，继续遵守视口宽度和高度同步限制。

Windows、Python 3.14.2、真实 WebEngine 窗口。在同一台机器上分别运行三轮 `tests/perf/test_visible_text_cadence.py`（`QT_QPA_PLATFORM=windows`、`DRIFOX_VISIBLE_CADENCE=1`）。收尾从最后一批送入卡片计到浏览器观察到最后一次文字增长，以下为三轮中位数，跨进程对时误差上界为 31–52 ms。

| 输入节奏 | 收尾等待（改动前 → 后） | 文字增长帧间隔 P95（前 → 后） |
|---|---:|---:|
| 每 25 ms 一段 | 272 → 151 ms | 50 → 51 ms |
| 每 200 ms 八段 | 375 → 245 ms | 67 → 67 ms |

两种输入的文字增长帧间隔中位数均保持在 17 ms。回放同时验证末批内容在流结束前完整显示一次，以及向上阅读时滚动位置稳定。

### 2026-11-28 长回复与连续空行

简洁模式识别 Markdown 时，缩进只在当前行内匹配。判断段尾闭合标记时直接比较后缀，未出现空行的文本也可跳过闭合段解析。下表为 Windows、Python 3.14.2 同机测量，取五轮中位数。

| 负载 | 改动前 | 改动后 |
|---|---:|---:|
| 单个简洁模式正文块，连续追加 500 批、每批 204 个中文字，Python 渲染与补丁生成累计耗时 | 515 ms | 113 ms |
| 两段正文间含 1,500 个连续换行，单次 Markdown 判定 | 23.18 ms | 0.035 ms |

500 批回放复用 `tests/widgets/test_block_render_v2_live.py` 的 viewer 和页面替身，每批追加 `"这是连续输出的中文段落。" * 17` 后调用 `_perform_update_v2()`。计时覆盖补丁生成，不含 Chromium 绘制与模型等待。

另用真实 WebEngine 窗口复测 `tests/perf/test_visible_text_cadence.py`。均匀与突发输入下，可见文字刷新间隔中位数前后均为 17 ms，P95 分别维持 50 ms 和 68 ms。Markdown 段尾、工具混排、滚动定位与正文完整性回放通过。

本次相关控件单测 91 项通过、5 项失败。用 `02982b495` 的干净快照运行相同测试文件，89 项通过，相同 5 项失败，涉及简洁模式判定、补丁调用参数和旧渲染路径的源码断言。

### 2026-11-28 聊天界面复测

Windows、Python 3.14.2、Qt 5。下表为本机离屏微基准，进程预热后取样。历史首屏与流式正文另用真实 WebEngine 窗口回放。

| 场景 | 优化前 | 优化后 |
|---|---:|---:|
| 普通助手消息，每卡子控件数 | 27 | 16 |
| 连续创建并保留 60 张未渲染助手卡片，进程 RSS 增量 | 17.9 MiB | 9.8 MiB |
| 同批卡片，单卡构造中位耗时 | 2.42 ms | 1.32 ms |
| 6000×4000 JPEG 生成 80 px 高缩略图，6 个独立文件取中位数 | 82.0 ms | 9.7 ms |
| 连续追加 12000 个 32 字符片段，延后渲染，3 轮总耗时中位数 | 396 ms | 222 ms |

重试栏和文件差异操作在首次有对应内容时创建。隐藏流式卡片会暂停装饰动画计时器，重新显示时按当前流状态恢复。附件缩略图通过 Qt 解码器请求预览尺寸，点击放大仍从源文件或会话内嵌图片读取。流式边界判断仅读取末尾 128 个字符。

卡片 RSS 只涵盖未创建 viewer 的控件。追加测试以空渲染回调模拟一次积压，测量 Python 端处理耗时。真实窗口验证入口为 `tests/ui/test_history_first_paint.py` 和 `tests/perf/test_visible_text_cadence.py`（后者需设 `DRIFOX_VISIBLE_CADENCE=1`）。

### 2026-11-28 多图历史与长草稿

Windows、Python 3.14.2，真实 Qt 窗口。多图场景用 6 个独立的 4096×3072 PNG 文件，在同一轮事件中请求附件并排入输入与滚动操作。表中给出改动前单次测量和改动后两次测量的范围。

| 场景 | 改动前 | 改动后 |
|---|---:|---:|
| 排队的键盘、滚动操作开始执行 | 520 ms | 2–7 ms |
| 加载期间 8 ms 定时器两次回调的最大间隔 | 522 ms | 16–17 ms |
| 六张缩略图全部显示 | 524 ms | 479–487 ms |
| 2500 行草稿末尾连续输入 60 个字符，单键处理 P95 | 4.75 ms | 0.53–0.58 ms |

附件查找和缩略图解码共用一个后台线程，卡片预留 80 px 图片区和 6 px 边距，按序接收小图。关闭卡片后丢弃在途结果并跳过后续解码。测试覆盖读图时继续输入、关闭及顺序交付。定时器间隔衡量事件循环响应，显示器实际帧率需单独测量。

历史首屏回放还捕捉到短会话在浏览器页面就绪前撤去遮罩，之后可见消息移动最多 66 px。现在从屏内浏览器页面就绪后累计稳定拍数，继续使用原有的用户滚动退出及 1.5 s 硬超时。短会话、长会话、欢迎页入口三组回放均通过。

### 2026-11-28 消息卡片与流式采样内存

Windows、Python 3.14.2、Qt 离屏，预热后交替保留 60 张带短文本的用户卡与 60 张未创建浏览器的助手卡。三次独立进程测量取中位数，RSS 在构造后运行 300 ms 事件循环并回收 Python 垃圾后采样。

| 指标 | 改动前 | 改动后 |
|---|---:|---:|
| 120 张卡片的进程 RSS 增量 | 26.09 MiB | 22.46 MiB |
| 同批卡片构造耗时 | 215.61 ms | 171.09 ms |
| 未悬停纯文字用户卡的 Qt 子对象数（其中为控件） | 53（21） | 42（16） |

图片条与悬停按钮首次使用时创建。按钮区提前预留宽高，包含插件操作。另测 60 张无插件按钮的用户卡，首次进入的处理耗时中位数 0.31 ms，最大 1.49 ms；逐一进入全部卡片后，同批 RSS 增量为 25.70 MiB。

页脚流式原文采样使用 4 万个互不相同的 64 字符 ASCII 片段，每 200 段读取一次快照。最后一次采样后，tracemalloc 测得该缓冲持有的 Python 堆从 6.78 MiB 降至 2.44 MiB，完整快照仍有 256 万字符。这个指标仅覆盖页脚缓冲，单独计量。

### 2026-11-19 历史记录


| commit | 单号 | 内容一句 | 关键验证数字 | 新增测试 |
|---|---|---|---|---|
| `b9c14630` | E2 | context-tier memo：shape/normalize 骨架化产物按 `(id,len)` LRU 512 缓存，命中免 parse+dump | 11 新用例（hit/miss/id 复用防线/LRU 上限） | `test_tier_memo.py` |
| `5e6fca76` | E2 | memory-governor 会话清理摘除两处会话无关的图标缓存（键空间无 session 维度） | 行为断言：清理后图标缓存原样保留、token 缓存照清（对照） | `test_memory_governor_icon_cache_scope.py` |
| `2f29ff63` | E1（顺手批） | quickwins 三连：system-tokens md5 身份短路、charts 逐块标记、orphan-fix 早退 | 8 用例（budget resolver/chart viewer/orphan fix） | `test_builtin_budget_resolver.py` 等 3 文件 |
| `6fe79514` | E7 | PluginConfigStore 读盘进程级缓存（键=path+mtime_ns，写路径失效）+ cfg() 共享 store 实例 | **读盘对照：10 key × 2 轮投影 20 次 parse → 1 次**（同文件多 key 共享一次读盘） | `test_context_cfg_shared_store.py` + store 6 用例 |
| `735009e2` | E7 | skills 缓存 key 动态源签名段（iterdir+stat）纳入既有 30s TTL（原每次现算） | TTL 命中零现算 / 过期重算 / invalidate 清动态段，21 passed（含 reloaders 钩子链） | `test_local_skills_contrib.py` +3 用例 |
| `0c3fe727` | E7 | 启动期 daemon 预热 `resolve_context_limit`（provider 插件惰性 import + AST 审计冷启动） | **首次发送尖峰 106ms → 47.7ms**（E5 实测口径）；不改启动时序（AST 守卫） | `test_main_context_limit_prewarm.py` |
| `cd7cbbee` | E6 | 流式游标化批：pending-parts 块追加、proto-state 扫描、快照实心游标，消除流式 O(n²) | **fuzz 5 种子 × 40 轮零失配**（等价性）；游标位置确定性 | `test_stream_cursor_e6.py` |
| `5fa407f5` | E8 | responses 序列化路径耗时 diag mark（为 [B1] 式增量投影决策供数；源码开/打包关） | 打点输出 `耗时 X.XXms msgs=N items=M`；PROBE=0 零日志；产物逐点等价 | `test_serializer_diag_mark.py` |
| `7056a182` | E8 | EngineSession SessionStart+BuildSystemPrompt 注入会话级缓存 + `invalidate_prompt_injections()` 显式失效 | turn 两次 BuildSystemPrompt 仅触发 1 次、PreUserMessage 每轮实时（含 user 消息） | `test_engine_session_prompt_cache.py` |
| `e0b4dd04` | E8 | 保存链 provider 回填改游标增量 + has_user_message 全量扫改会话级布尔态 | 旧消息兜底回填等价、多匹配跳过语义保持、布尔态切会话重置；既有保存链与基线同数 | `test_session_save_incremental_backfill.py` |
| `3bb285b9` | E9 | LSP 符号操作 sleep(0.3) 改就绪轮询（25ms 步进）+ did_open/close 保活引用计数（延时关闭窗口） | **就绪命中 ~30ms（原固定 300ms）**、兜底 ≈300ms 照常执行、连续操作 1 open / 到期 1 close | `test_lsp_symbol_op_ready.py` |
| `02e025c1` | E10 | session extras 改 (sid,msg_idx) upsert diff 写、未变 tick 零 SQL | **write_extras -94%**（E10 基准口径） | `test_session_extras_upsert.py` |
| `9e0d533d` | E11 | 测试修复：recycle 守卫假设（viewer 桩 + 几何排开双拦截点）与内存基线稳态口径落地 | **recycle verdict 120→12（Δ=-108，原 Δ=0 假象）**；**稳态 12 卡 / 14.5 MB/会话**（对照零回收上界 136.9-146.6 MB/会话） | 两 perf 文件重构（改断言口径） |
| `5f6b25e7` | E12 | 流式拍（尾条 _partial）跳过 extract+write_extras、blob 全量直存，finish 拍自然恢复剥离 | **流式拍 extras 链 122→15ms @16K、513→69ms @64K（净收益 86.6%）**；serialize 膨胀实测可忽略（嵌套计时口径） | `test_session_streaming_offload.py` |
| （进行中） | E14 | 卡Q 读链后台化 + 懒 merge（fix-smith 执行中，碰 session_repository 与 main_widget 打开链） | 完成后补行 | — |

关联背景 commit（同批调研/清账，非本轮实施）：`2761c685`（artifacts 画廊设计记录）、`a867211b`/`830895bb`/`90f3927b`/`e354f313`/`f8a7044a`（更早的 R6/#I3 系列与 perf refactor，见各自 commit message）。

---

## 二、调研终表（27 项封版分组）

封版时间 2026-11-19。分组口径：已实施 / 缓办 / 否决 / 仅登记 / 需确认已裁决。

### 已实施（由一节 13 commit 覆盖）

| 单号 | 项 | commit |
|---|---|---|
| E2 | 项J（shape memo）、项K（normalize memo）、卡R①（图标缓存摘除） | `b9c14630` + `5e6fca76` |
| E1 | 顺手批：system-tokens md5 身份短路、charts 逐块标记、orphan-fix 早退（封版表对应项以素材卡为准） | `2f29ff63` |
| E7 | 卡A（config 读盘缓存 + cfg 共享实例）、项I（skills key TTL）、尖峰预热单 | `6fe79514` + `735009e2` + `0c3fe727` |
| E6 | 项G（流式游标化批） | `cd7cbbee` |
| E8 | 卡E（responses diag）、项H（hook 注入缓存）、机2（provider 回填增量） | `5fa407f5` + `7056a182` + `e0b4dd04` |
| E9 | 卡M（LSP 轮询 + 保活） | `3bb285b9` |
| E10 | extras 写路径 upsert diff（见「仅登记」注） | `02e025c1` |
| E11 | #11/#15 测试侧修复（非优化项，属测试真实性） | `9e0d533d` |

### 缓办（有明确重启条件）

| 单号 | 项 | 缓办理由 / 重启条件 |
|---|---|---|
| — | 卡D：tier 双遍扫描 | 契约级前置（ContextPolicy 契约改动），需单独立项设计 |
| — | 机3：圆环增量 | 浮点等价红线待设计（圆环累计值浮点累加顺序敏感） |
| — | 项4：书账 | R1 弱（收益不足以覆盖改动风险），观察内存治理效果后复议 |

### 否决

| 项 | 否决理由 |
|---|---|
| 项6（主动 XX 设计） | 主动设计被否，维持现状 |
| 卡P（启动线优化） | 用户明确排除启动线（启动时序红线） |

### 仅登记（低优先 / 已由其他单覆盖）

| 单号 | 项 | 状态说明 |
|---|---|---|
| — | 卡B：[T-C] | 已修（历史 commit 覆盖），登记备查 |
| — | 卡L：事实缩水 | 记录在案，无动作 |
| — | 机1：低优先 | 暂不处理 |
| — | 机4 / 机5 | µs 级收益，不实施；extras 写路径大头已由 E10（`02e025c1`）覆盖 |

### 需确认已裁决

| 单号 | 项 | 裁决 |
|---|---|---|
| E7 | 项I：新技能最长 30s 不可见 | 用户已接受 30s 折衷（即时感知由 `invalidate_skills_cache` 钩子承担，插件变更时已接） |

---

## 三、误区排除记录（防未来重复误判）

### ① 「LRU 回收失效」＝ 测试假象

perf 基线曾判「灌入 120 张、配额 12，淘汰 Δ=0，回收未生效」。#11 追因定论：测试卡的构造**不满足回收链守卫**——只置 `_lazy_rendered=True` 而 viewer 为 None，被 `is_layout_height_settled`（viewer None 必判 False）拦下，`_batch_fully_rendered` 恒 False，候选全空；另有第二拦截点：布局未激活时卡片 geometry 全部重叠 (0,0)，viewport 扫描判「全批可见」→ 全批保护。两处均为测试构造缺陷，**业务代码的回收链本身健康**（守卫放行后 verdict 120→12、空槽 108）。教训：性能测试的「零效果」先查测试自身的采集链路是否可达被测代码，再判业务失效；测试侧修复见 `9e0d533d`。

### ② 「多会话 RSS 无平台期」＝ 分配器表观驻留

#4/#15 曾以「多会话 RSS 线性上升无平台期」推断回收未生效。#15 定论：旧口径卡片全部强引用在裸列表、无容器无回收器，量得的是**零回收上界**；且对象真实释放后 RSS 因分配器表观驻留不即时回落，RSS 单独不能作「未回收」证据。正确口径是「容器内 + 配额回收后稳态」：记账卡数恒 12/配额、稳态 ≈14.5 MB/会话（对照上界 136.9-146.6 MB/会话）。判定依据优先级：存活对象数/记账数 > RSS（RSS 只作辅助）。教训：内存判定必须区分「对象是否被引用」「C++ 是否析构」「RSS 是否回落」三层口径；修复见 `9e0d533d`。

### ③ 「send 尖峰 ≠ tiktoken」＝ provider 插件惰性 import + AST 审计

首次发送实测 96~108ms 尖峰，直觉归因 tiktoken 编码。事实：本机未装 tiktoken；真凶是 `resolve_context_limit` 链路的 provider 插件模块惰性加载 + AST 审计 + profile 缓存冷启动。E5 预热实验实证：后台预热一次后降至 47.7ms，已落地（`0c3fe727`，daemon 线程、不改启动时序）。教训：尖峰归因先查「首次调用独有的冷启动路径」（惰性 import/缓存构建），而非默认怀疑热点常客。

---

## 四、遗留与后续

### 方案 α 窗口语义（E12 落定的持久化语义，动 save 链前必读）

流式期间的 blob **自含全量字段（不剥离）**——流式拍（尾条 `_partial`）跳过 extract + write_extras，整拍直接全量直存；崩溃窗口上限 = 一个流式拍周期（25s partial flush 间隔），窗口内强退恢复**零丢失为结构保证**。落定拍（finish）自然恢复轻量 blob（剥离语义回归）。任何未来动 save 链的改动必须维持这条不变式：**流式拍全量、落定拍轻量**，破坏它等于打开崩溃丢失窗口。实施见 `5f6b25e7`。

| 项 | 状态 | 说明 / 核实路径 |
|---|---|---|
| 卡Q / E14：读链后台预取 + 懒 merge | 实施中（fix-smith 执行中） | 完成后在「一、实施台账」补行 |
| C3 / E16：`get_session_messages` 游标不随 configs 变化失效 | 跟进票（e0b4dd04 引入） | 切服务商后游标仍指旧读取态：旧行为可回填、新行为被跳过。后果 = UI 显示级缺 provider_name（非数据丢失）。建议：游标挂 configs 代际号（configs 变更即失效重读） |
| C4 / E16：`invalidate_prompt_injections` 无生产接线 | 跟进票（7056a182 引入） | 长会话内 agent 热切 / 技能 reload 后 prompt 注入 stale。建议：agent 切换点与 builtin_reloaders 挂钩调用失效，或 TTL 兜底 |
| 英文键 `get("model")` 5 处 vs 中文键「模型名称」 | 线索待核实 | 核实路径：查 `_get_model_config` 是否有英文别名读法；若无，统一改双读（先例 `subagent_worker.py:403` 附近的双读形态） |
| 存量失败 6 个（transport 插件注册 / 测试环境类） | 建议另开单 | 本轮多单基线对照反复复现（HEAD 上即失败），与本轮改动无关；集中在 transport 插件注册与测试环境假设 |
| 素材卡规范改进 | 建议采纳 | 出卡附「已核对 commit 范围」+「同函数族 ±30 行 [PERF] 注释」字段——本轮多单实际受益于人工补做这两步 |
| 存量测试债（并行批遗留） | 已登记 | `-k "tier or context..."` 组合下 5 失败（`test_three_tiers_no_full_recount` ×3、`test_tool_result_pruner` ×2）与 TeamMail 过滤点 AST 守卫（期望 12 实际 10）、`test_lsp_gate_source.py` 2 失败（mock 未跟上 `command` kwarg）、`test_serializer_single_entry`/`test_e2e_serializer_plugin` 3 失败——均为 HEAD 基线复现的存量，建议随「存量失败 6 个」一并另开单 |

## 2026-11-28 长回复、会话图片与动画背景内存

Windows、Python 3.14.2，同机同负载。Qt 控件回放按预热后至回放结束的进程 RSS 差值计量，解析缓存与图片保存用 `tracemalloc` 计量，背景用预读队列内 `QImage` 的像素字节数计量。

| 场景 | 计量范围 | 优化前 | 优化后 |
| --- | --- | ---: | ---: |
| 离屏 Qt Markdown 控件，约 3 万字回复追加 180 段并逐次刷新 | 测试进程 RSS 增量 | 65.88 MiB | 33.28 MiB |
| 约 3 万字的 Qt 回复追加 180 段 | 预热后 Python 堆持有量 | 39.99 MiB | 5.96 MiB |
| 保存 24 个不同的 1 MiB 图片块 | 输入已构造，保存期间额外 Python 堆峰值 | 26.68 MiB | 2.69 MiB |
| 3840 × 2160 背景，单视图、无预缩放成品 | 预读队列原帧像素 | 94.92 MiB（3 帧） | 31.64 MiB（1 帧） |

Qt 的 HTML 前缀缓存与段落块缓存分别按 2 MiB 和 4 MiB 预算执行 LRU 淘汰，主题与字号仍参与匹配。图片落盘后只复用文件名，同批重复图片仍只解码一次。每个动画源按上一帧及其缩放成品的大小估算预读深度，目标 24 MiB，保留 1 至 3 帧。当前显示帧、解码器和绘制表面另计。

运行 `python -m pytest tests/perf/test_render_attachment_memory.py -q -s` 可复测 Python 堆与后台队列的三项指标。


## 2026-11-29 历史思考卡、可中断转场与 4K 背景

Windows、Python 3.14.2，同机运行 Qt 控件回放。思考卡数据来自原生 Markdown 渲染器。下表的定时器与动画数量均按存活 Qt 对象统计。

| 场景 | 改动前 | 改动后 |
| --- | ---: | ---: |
| 加载 120 张已完成的思考卡，旋转图标及其定时器 | 各 120 个 | 各 0 个 |
| 8 张生成中的思考卡，窗口隐藏 500 ms 的定时回调 | 80 次 | 0 次 |
| 同一思考卡连续展开、收起 100 次，存活动画对象 | 100 个 | 1 个 |
| 折叠状态下更新 180 次思考正文，每次约 1.6 万至 3 万字，7 轮总耗时中位数 | 1.37 ms | 0.13 ms |
| 背景 cover，4K 原帧输出到同尺寸，单帧处理时间 | 3.820 ms | 0.001 ms |
| 背景 cover，4K 原帧输出到 1080p，单帧处理时间 | 5.968 ms | 2.598 ms |

背景测试使用 3840 × 2160 RGB32 图像，预热 5 次，再取 25 次的中位数。原尺寸输出与当前帧共享像素，每帧少分配 31.64 MiB。裁切仍按窗口比例和对齐方式计算，预读线程和窗口同步绘制均有像素回归覆盖。

工作台快速改选标签时从当前坐标转向，关闭工作台会落定到最后一次选择。插件设置导航从当下宽度反向展开或收起。「回到底部」在滚动条连续发出位置变化时只淡出一次，内容缩短到一屏后会隐藏并释放点击区域。减少动态效果模式保留静态思考图标。高精度滚轮在内层列表到底后可继续滚动外层对话，默认滚轮模式省去每个滚动区的加速时间队列。

回归入口为 `tests/widgets/test_slide_tab_animator.py`、`test_main_widget_scroll_anchor.py`、`test_message_card_think_live_preview.py`、`test_anim_scale_offload.py` 和 `tests/plugins/test_settings_card_extension.py`。真实 WebEngine 窗口的两种输入节奏均通过完整性与滚动位置断言。此次 Windows 空载主进程私有提交量两次约 675–676 MiB，采样期间有另一应用实例，尚无配对数据可归因到整机占用。

窗口状态切换现在在 Qt 开始最大化或还原前保护消息正文。聊天区按宿主窗口宽度辨别内部排版与整窗缩放，侧栏松手后延迟到达的布局事件也保留正文。原先标为预期失败的松手后正文显示用例已通过。未启动页脚计时的助手卡也能接收第一批流式文本并正常归还 WebEngine 视图池。

## 2026-11-29 长历史滚动与阅读位置

Windows、Python 3.14.2、Qt 5。20 轮共 40 个消息批次，上下往返 10 次，原有预算为主进程私有提交量净增低于 50 MiB。原先整页预建时记录到 44、72 MiB 两次净增。改为按估算高度预建阅读位置上方的一屏后，两个独立进程按相同脚本测得以下结果。其余批次先安装占位，首次进入视口再按原下标加载数据和卡片。

| 采样场景 | 第一次 | 第二次 |
| --- | ---: | ---: |
| 主进程起点 → 终点（MiB） | 830 → 846 | 812 → 842 |
| Chromium renderer 合计起点 → 终点（MiB） | 117 → 116 | 118 → 115 |
| 各轮末尾采样中最高的 renderer 合计（MiB） | 129 | 128 |

软硬件、预热和加载时序会影响绝对值。配额淘汰从最远的批次开始，每拍给卸载工作 6 ms，单批允许完整执行。7 个离屏批次同机曾一次耗时 13.4 ms，分两拍时分别为 7.1 和 3.6 ms。连续滚动中定期处理新进入视口的卡片。宽屏拖动回放在连续采样阶段测得间隔中位 9 ms、最长 34 ms，结束后专门等待布局收敛的 500 ms 单列。

另一个真窗回放在翻页后立即滚入延迟创建的助手消息，曾观察到滚动条从 264 跳至 4138。高度批处理现在每拍在修改布局前读取实际阅读位置。修复后该回放连续五个独立进程均读到对应正文并留在视口。入口为 `tests/ui/test_ui_virtmem.py`、`tests/ui/test_workbench_drag_pixels.py` 和 `tests/widgets/test_render_quota_enforcement.py`。

完成同一滚动回放后，待布局与回收结束，各取 5 秒无输入窗口。Windows 的 CPU 时间计数在窗口显示时记录主进程 16 ms，最小化时记录 0 ms，两次均未测到子进程 CPU 时间增量。此项为短时静置采样，受计时精度限制。最后的完整 UI 联跑为 47 项通过、2 项跳过、4 项未选中。

## 2026-11-29 Windows 空白会话启动与淡入反向

同机、独立空数据目录，从桌面入口启动，在第 15 秒读取主进程。工作集采用 psutil 的 RSS，私有提交量采用 Windows Private Bytes，两者分别计量。使用同一份应用代码对照原启动入口，并在优化侧推迟本地 API 依赖加载。每格为一次进程采样。

| 运行方式 | 私有提交量，改前 → 改后 | 工作集，改前 → 改后 |
| --- | ---: | ---: |
| 仓库 Python 入口 | 762.5 → 245.5 MiB | 346.0 → 311.2 MiB |
| 使用锁定依赖构建、执行发布清理后的 Windows 程序 | 273.1 → 241.5 MiB | 340.5 → 308.4 MiB |

打包程序的子进程另计，两个版本在第 15 秒均为一个 QtWebEngine 子进程，私有提交量分别为 7.7 和 7.6 MiB。仓库 Python 入口额外加载 NumPy，默认 OpenBLAS 在此机启动 15 个工作线程；单独加载 NumPy 时，单线程设置使私有提交量从 502.4 MiB 降到约 20 MiB，工作集从 31.9 降到 30.7 MiB。宿主仅在导入 Fluent 控件时给出单线程默认值，导入后恢复环境变量；显式指定 4 线程的独立进程保留了设置和计算结果。Windows 发布清理已移除 NumPy，这部分节省仅出现在加载该依赖的运行方式。

空配置启动不再预热 OpenAI SDK；已配置模型启动仍后台预热，手工回放确认加载了资源子模块。四个冷启动 worker 可同时构建客户端和获取 chat、responses 端点。UI 注册本地 API 会话处理器时延后导入 FastAPI；启动服务后使用测试客户端验证健康检查、未绑定会话时的 503 和流式路由的 OpenAPI 声明。

淡入淡出改用透明度的可见精度判断是否需要续接。旧逻辑按 1 像素阈值提前结束反向动作，上一段淡出仍继续执行。桌面合成像素回放中旧版本反向后最终亮度为 0，新版本从当前透明度平滑回升至 255。此回放的实际采样间隔中位数为 16.7 ms，显示驱动报告的 120 Hz 模式单独记录。测试入口为 `tests/widgets/test_motion_unified.py`。对话布局也可单独挂载在没有主窗口滚动回调的插件宿主中。

本机源码到首个聊天窗口的三次墙钟耗时为 1543、1531、1513 ms，预算线 2200 ms。打包版配置一个测试模型后的独立采样为私有提交量 362.6 MiB、工作集 429.0 MiB（15 秒），QtWebEngine 子进程另占约 37 MiB 私有提交量。该场景包含完整欢迎页与模型 SDK 预热。

本地 API 关闭时原先仅复位标志，两秒后监听仍可连接，服务线程仍存活。现让 uvicorn 退出并关闭事件循环，同端口重启在后台等待前一次退出。Windows 出包保留 uvicorn 的运行时依赖 click。测试插件在隔离的数据目录中通过常规 UI 插件入口启动发布程序内的回环服务，依次验证健康响应、同端口关开及最终端口释放。源码回归入口为 `tests/core/test_local_api_lifecycle.py`。

### 2026-11-29 · 空历史欢迎页、MCP 与长草稿

Windows 发布目录程序，上一轮构建与本轮构建交替启动各 3 次。每次使用新数据目录，配置一个离线测试模型、无历史、无 MCP 连接，保留模型 SDK 预热。下表取启动后第 15 秒的中位数。采样期间同机还在跑回归，CPU 数值用于估计启动工作量。

| 指标 | 上一轮构建 | 本轮构建 |
| --- | ---: | ---: |
| 主进程工作集 | 433.7 MiB | 348.1 MiB |
| 主进程私有提交量 | 367.9 MiB | 281.2 MiB |
| QtWebEngine 子进程数 | 2 | 1 |
| 子进程合计私有提交量 | 37.0 MiB | 7.8 MiB |
| 主进程累计 CPU 时间 | 5.59 s | 3.78 s |

内置会话页只有问候语与空历史提示时由 Qt 原生绘制。真实窗口先显示空页，后台新增历史后通过 DOM 读取到新会话标题，随后注册插件欢迎页并执行页面按钮，点击结果由 1 变为 2。已有历史或插件页面打开网页渲染器后的占用应另行测量。

按需导入 MCP 传输 SDK 的单独源码对照（相同配置，保留网页欢迎页）中，主进程第 15 秒从 372.8 降至 364.8 MiB 私有提交量，已载入的 MCP 模块从 83 降为 0。通过管理器在本机连接真实 HTTP 与 SSE 测试服务，完成工具发现、调用和断开。Windows 打包程序通过一个隔离的用户插件再次验证 SDK 旧名称导入、HTTP 服务发现和工具调用。模型 SDK 的独立对照用本机 HTTP 端点返回固定响应，从创建客户端至完成首个 chat/completions 请求，预热为 28.5 ms，关闭预热为 936.0 ms（各 1 次，排除外部模型推理时间），因此保留已配置模型的预热。

输入框回放在 5000 行含 emoji 和不换行空格的草稿末尾放一个文件胶囊，连续读取并键入 25 次。读出正文的中位耗时从 9.64 降至 1.27 ms，单次键入同步处理从 10.17 降至 1.38 ms，键入第 95 百分位从 11.47 降至 1.72 ms。这些数值为控件调用耗时，屏幕呈现延迟单独测量。换行、表格、未知内联对象和撤销恢复见 `tests/widgets/test_input_history_format_pollution.py`。

同机启动预算回归的三轮首窗墙钟为 1531、1556、1542 ms。启动与内存预算 4 项通过。完整 UI 标记回归 47 项通过、2 项跳过、4 项未选中。UI 测试服务的点击回放以名称定位滚到底部按钮，避免按类型任选按钮时偶发进入模态操作。

### 2026-11-29 · 连续翻阅历史时的输入排队与窗口合成

Windows 源码运行，真实聊天视口，80 轮中英 Markdown。后台线程按绝对时间每秒投递 120 次像素滚轮输入，8 秒内上滚、回滚并再次上滚。每次独立启动进程和测试会话，窗口 1180 × 760。用 Windows Graphics Capture 只采集测试窗口，取正文中央宽 90%、高 88% 的区域，按 8 像素步长计算校验值，过滤相邻重复画面。帧间隔取 Windows 合成时间戳，输入排队从投递截止时间计至 GUI 槽入口。

基线与分帧调度各 3 个进程，按旧、新、新、旧、旧、新顺序交错运行。每一列取三个进程各自指标的中位数。下表的调度对照在翻页位置修正前测得。

| 8 秒回放指标 | 基线 | 分帧调度 |
| --- | ---: | ---: |
| 输入排队 P95 | 20.66 ms | 14.94 ms |
| 输入排队 P99 | 40.64 ms | 25.43 ms |
| 单次占位批次恢复最长耗时 | 29.62 ms | 8.49 ms |
| 单次懒渲染调度最长耗时 | 30.57 ms | 18.85 ms |
| 正文画面间隔 P50 / P95 / P99 | 8.33 / 16.67 / 41.67 ms | 8.33 / 25.00 / 33.34 ms |
| 正文画面间隔超过 33.4 ms 的次数 | 12 | 8 |

滚动时每处理一张懒渲染卡或一个原位恢复批次后检查 4 ms 预算，单项不能中断，下一拍重新取当前视口。试过把同步扫描间隔从 32 拉长到 64 ms，并将首张延后 16 ms，三次回放的输入排队 P95 中位数升至 17.10 ms，正文间隔超过 33.4 ms 的次数中位数升至 12，保留较短间隔。

在不捕获窗口画面的独立交错对照中，基线与加入翻页位置修正的分帧版本各运行三次。输入排队 P95 中位数 22.59 → 14.97 ms，P99 为 38.21 → 26.64 ms。主进程 CPU 时间中位数 10.27 → 11.08 s（含同进程测试驱动），测量窗内私有提交量增量中位数 +43.6 → +38.6 MiB。这个场景缩短了排队，仍有 CPU 代价；短时提交量增量不能用于推断长期驻留。Qt 滚动条回归还复现了翻页期间 25 px 的新输入被旧锚点覆盖，现按补偿执行时的滚动值叠加新增高度。修正后单次独立合成回放正文间隔 P95 为 16.67 ms，P99 为 33.34 ms，最长 83.34 ms。

真机复跑要求 Windows 交互桌面、windows-capture（仅测量依赖）以及环境变量 DRIFOX_SCROLL_CAPTURE=1、QT_QPA_PLATFORM=windows。运行 `pytest tests/ui/test_scroll_frame_pacing.py -m perf -s`。仅统计该窗口正文变化，物理屏幕扫描和输入设备延迟不在测量范围。滚动、回收和锚点相关的 136 项回归通过；完整 UI 标记运行 47 项通过、2 项跳过、5 项未选中。

#### 网页视图复用与布局接续

24 次懒渲染耗时剖析中有 22 次复用池命中。旧路径先把网页视图挂到卡片并显式显示，随后布局将其移到正文容器，导致 WebEngine 再隐藏和显示。22 次同步 show 调用累计占用主线程 196 ms。复用时直接指定最终布局的宿主，先复位高度，再显示视图。页面首次可见的父级由真实 Qt Show 事件验证，继续沿用原有的字体、主题与插件渲染逻辑。

两阶段改动合并后，与本轮开始时的软件交错运行，各三个进程。窗口捕获组的输入排队 P95 中位数 25.62 → 13.12 ms，P99 为 43.60 → 22.36 ms，正文变化间隔 P95 均为 16.67 ms，P99 为 41.67 → 33.33 ms，超过 33.4 ms 的次数 12 → 6。这个对照在下面的尺寸修正之前采集。关闭捕获、加入尺寸修正的另三组测量，输入排队 P95 为 26.21 → 12.64 ms，P99 为 43.50 → 21.89 ms。主进程 CPU 中位数 13.05 → 12.53 秒，基线三次范围为 8.59–13.64 秒。私有提交量增量中位数 +43.8 → +41.8 MiB。资源数据的波动仍大，不能单凭这三次运行判定长期 CPU 或内存收益。

布局回放另复现了两类尺寸回跳。显示网页后，Qt 已把视图从 880 × 600 改排为 740 × 360，排队中的表面同步回调又把它拉回旧尺寸。连续两次显示也可能多缩掉 1 px。现在仅还原本次实际施加的临时尺寸，并合并重复请求。回归入口为 `tests/widgets/test_surface_resync.py`。

同一工作树的 Windows 发布目录构建已启动验证。隔离用户插件加载 65 轮对话，滚到已回收的助手批次后，从当前视口内的 WebEngine 文档读取到预期标题 `History-Test-55-END` 和正文。另一个已配离线模型、无历史的独立发布进程，启动后第 15 秒主进程工作集 335.4 MiB，私有提交量 268.9 MiB；一个 QtWebEngine 子进程另占 7.7 MiB 私有提交量。此项为单次采样。

同一份 65 轮历史，在上一轮发布包及加入滚动调度与视图复用的中间构建各做 10 次连续往返。每次投递 96 次向上和 96 次向下的 80 px 像素滚轮输入，最后一次输入后等待约 1.45 秒，分别读 Windows 的进程树私有提交量。上一版十个停手样本的中位数 821.9 MiB，最高采样值 1095.1 MiB；中间构建中位数 907.1 MiB，最高采样值 1137.8 MiB。每版各一次独立运行；这组数据记录短暂停手时仍在回收的内存，不代表泄漏。另切到空白会话，等待 8 秒后的全树分别为 566.7 和 546.2 MiB。这两个回放的渲染配额、显示缩放及测试驱动与源码用例有差异。

发布包现场读到单窗口配额 6。停手采样时远处已有高度稳定、能被回收的卡片，而视口恢复与内存复检的定时器仍在交替工作。临时把预建范围从约 5 批压成 1 批，在两个十轮回放中仍有超过 1100 MiB 的停手样本，未采用这个改动。完整 UI 标记套件包含真实复用视图首次显示位置的检查，47 项通过、2 项跳过、5 项未选中；本轮相关控件及回收回归 165 项通过。

#### 高度落定后的回收与最终发布包

网页异步上报高度时，之前用整套虚拟滚动空闲处理来复检渲染配额。该路径同时预建邻近卡片，可能刚释放网页便又创建网页。现将这次复检交给专用的单次配额定时器，按当前视口分帧回收。已有的滚动恢复、视觉渲染和插件路径各自照常运行。

65 轮历史的 Windows 发布包回放，每次独立启动。下表中位数和最高值均来自一轮程序内的十次停手采样，最后一列是切到空白会话 8 秒后，单位均为 MiB，口径为整个进程树的 Private Bytes。

| 发布程序 | 十次停手中位数 | 最高采样值 | 切换空白会话后 |
| --- | ---: | ---: | ---: |
| 上一轮发布包 | 821.9 | 1095.1 | 566.7 |
| 中间构建，沿用整套空闲处理 | 907.1 | 1137.8 | 546.2 |
| 最终构建，独立运行一 | 758.2 | 806.8 | 537.4 |
| 最终构建，独立运行二 | 738.2 | 770.9 | 522.7 |

最终构建的两个独立进程均完成十轮往返并切换到空白会话。另一次隔离用户插件运行读到了回收后恢复的正确网页正文和所在视口。首窗预算三轮 1561、1599、1540 ms，启动及内存预算 4 项通过。最终源码相关控件回归 166 项通过，UI 标记套件 47 项通过、2 项跳过、5 项未选中。新增的实机采样脚本单独执行，Pyright 验证通过。

最终源码与本轮开始时的源码，在同一台机器上再次交错回放 80 轮历史（每版三个进程）。输入与合成分位数均先按单进程计算，再取三个进程的中位数。

| 每秒 120 次输入，8 秒 | 本轮开始 | 最终源码 |
| --- | ---: | ---: |
| 输入排队 P95 / P99 | 22.75 / 46.98 ms | 14.08 / 24.03 ms |
| 正文画面间隔 P50 / P95 / P99 | 8.33 / 25.00 / 41.67 ms | 8.33 / 16.67 / 33.33 ms |
| 正文画面间隔最大值的中位数 | 116.67 ms | 58.33 ms |
| 超过 33.4 ms 的画面间隔次数 | 16 | 5 |
| 主进程 CPU 时间（含同进程 Windows 窗口采样） | 11.47 s | 13.00 s |

最终版三次观测到的最大画面间隔为 58.33、58.33、66.67 ms。该回放中卡顿减少，但含捕获器的进程处理了更多变化帧，CPU 时间也增加了。

关闭窗口捕获，用同一测试插件在真实发布程序中另做一对十轮回放。旧版与新版主进程累计 CPU 时间分别为 148.67、148.34 秒，墙钟时间分别 69.95、68.21 秒，未计 Chromium 子进程 CPU。十次停手时的进程树私有提交量中位数分别为 852.1、739.7 MiB，最高采样值分别为 1045.9、851.7 MiB。这组 CPU 样本没有显示出明确降幅。

### 2026-11-29 · 壁纸变体缓存与背景重绘

同一 Windows 机器，两个独立的离屏 Qt 进程。先应用 1920 × 1080 壁纸，再连续应用 24 个透明度设置，每次经 SceneLayer 正常配置入口并处理 Qt 延迟销毁。在保留最后一个图层时采主进程 Private Bytes，与本进程第一次应用后的值相减。

| 指标 | 改动前 | 改动后 |
| --- | ---: | ---: |
| 缓存条目，含原图 | 25 | 5 |
| 私有提交量增量 | 182.4 MiB | 23.8 MiB |
| 已有模糊成品再次请求，55 次中位数 | 1.132 ms | 0.020 ms |

透明度变体和模糊结果在每个图片组内各按最近使用顺序限制到四份、48 MiB，单张本身超限时保留最新一张。预算覆盖缓存持有的变体，界面仍在显示的图像可另有引用。透明度结果与模糊结果的像素 CRC 在两次运行中各自一致。命中模糊结果时省去了一次原图缩放；派生过程递归加载的原图也保留在同组。

默认主题的真实窗口对照中，保留窗口壁纸并移除聊天区和侧栏两个空背景 QLabel，添加和移除空层前后的整窗 Qt 抓图逐像素相同（1180 × 760，DPR 1）。8 秒滚动诊断中，背景 QLabel 的绘制事件由 1824 次降到 898 次，聊天面板 paintEvent 单次中位耗时由 0.11 降到 0.08 ms。这里计量 Qt 绘制事件，屏幕刷新另测。深浅配色、DPR 1 / 1.25 / 1.875 / 2 下的整幅和局部重绘均与原圆角路径逐像素比对。关闭同路径的静态图、区域动画、整个区域后，分别验证旧标签隐藏、动画订阅解除及图层移除。

同机 80 轮历史、8 秒窗口捕获回放，改前与改后分别取三个正常退出的进程。默认软件渲染下，两组正文帧间隔 P99 中位数均为 33.33 ms，输入排队 P95 中位数为 12.64 / 13.29 ms。这个改动缩短了面板本身的绘制时间，整窗滚动的长尾仍在。另一次改后回放输出测量后以 Windows 访问冲突退出，未计入三次样本；重跑正常退出，单次退出异常的根因尚未确定。

### 2026-11-29 · 动画节拍与 Windows 渲染后端

用 8 个不同颜色帧的 GIF 驱动 Qt 背景时钟，在前台可见的模拟订阅者收到帧处打时间戳。每档约 4.2 秒，每版每档一次。旧时钟按固定 66 ms 轮询，12 fps 的 83.3 ms 帧间隔经常要到第二拍才满足。改为按最早到期的可见源设置单一 Qt 定时器，失焦与隐藏仍降频。

| 主题要求 | 改前实际通知率 | 改后实际通知率 | 定时器唤醒，改前 → 改后 |
| --- | ---: | ---: | ---: |
| 3 fps | 2.71 fps | 2.99 fps | 63 → 13 |
| 12 fps | 7.52 fps | 11.84 fps | 63 → 49 |
| 15 fps | 10.42 fps | 14.81 fps | 63 → 62 |

上述是解码帧通知时间。另在 Windows 的 120 Hz 桌面用窗口合成时间戳回放 80 轮长聊天。只在隔离测试进程中选择应用自带的渲染档位，按硬件、软件、硬件顺序启动。分别使用各档位在缺省配置下的 Chromium 参数，包括低端设备模式的档位默认值。

| 8 秒回放 | 硬件一 | 软件 | 硬件二 |
| --- | ---: | ---: | ---: |
| 正文变化帧间隔 P95 / P99 | 8.33 / 16.67 ms | 16.67 / 33.33 ms | 8.33 / 16.67 ms |
| 正文变化帧间隔最大值 | 25.00 ms | 75.00 ms | 33.33 ms |
| 输入排队 P95 / P99 | 7.63 / 11.45 ms | 12.14 / 25.96 ms | 6.25 / 8.83 ms |
| 主进程 CPU 时间，含测试驱动与窗口捕获 | 4.95 s | 10.95 s | 5.55 s |

后端对照依赖机器与驱动。回放入口为 `tests/ui/test_scroll_frame_pacing.py`，使用 `QT_QPA_PLATFORM=windows`、`DRIFOX_SCROLL_CAPTURE=1` 并分别设置 `DRIFOX_UI_RENDER_BACKEND=hardware` 和 `software`。设置仅写入当次测试的临时数据目录。

### 2026-11-29 · 长会话首屏与问题定位

历史首屏优先构建末尾批次，其余位置保留可恢复的占位。此前紧接着用零延时回调把所有屏外批次建成卡片，末尾正文和这些网页争用同一条渲染队列。移除全量补建后，继续复用视口恢复和邻近预建路径。占位安装失败时当场建卡，避免历史消息缺失。跳到指定问题后，只要目标卡仍挂在聊天容器上，就监听其位置变化并校正锚点。手动滚动解锁时同步解除监听。

Windows 硬件渲染，每版三次独立运行长历史首屏用例。改前可见正文耗时 1581.6、1592.9、1519.8 ms，改后 1004.5、932.1、953.2 ms，中位数由 1581.6 降至 953.2 ms。旧版一次揭开后目标位置在一帧内移动 233 px。改后这三次均通过用例中的揭开后位置稳定性检查。这里计时从切入会话起算，不含应用启动和网络生成。

旧会话还可能保留内嵌图片。通过真实消息分组入口，在 960 px 宽的视口对一条含中文说明、4 MiB 内嵌图片编码的用户消息估高，重复 12 次。之前对整个内容列表取字符串，算得 3,460,567 px，单次中位 7.987 ms，Python 临时分配峰值 16.0 MiB。改为按可见块文字估高，带附件路径时另加一行实际缩略图高度，同一无路径样本估高 286 px，中位 0.008 ms，临时峰值约 0.01 MiB。增加说明文字会增加估高，扩大编码不会。这里度量占位估算，不含图片解码或整窗渲染。

实机 120 Hz 桌面，使用上文的 8 秒、960 次输入的窗口合成采样，两种档位各一个独立进程。加入首屏与图片修正后，硬件档的正文间隔 P95 / P99 / 最大值为 8.33 / 16.67 / 41.67 ms，输入排队 P95 为 11.04 ms；软件档为 25.00 / 33.33 / 41.67 ms，输入排队 P95 为 11.80 ms。两次都正常退出。

Windows 目录发布包另以相同 WebGL 关闭、低端设备模式开启的设置，各回放一次 65 轮历史的十次往返。CPU 为主进程跨核累计时间，内存为进程树 Private Bytes。表中位数取十次停手后的采样；切换空白会话后另等 8 秒。

| 档位 | 主进程 CPU / 墙钟 | 十次停手中位数 | 最高采样 | 切空白后 |
| --- | ---: | ---: | ---: | ---: |
| 硬件 D3D11 | 42.02 / 58.07 s | 1017.9 MiB | 1052.8 MiB | 540.1 MiB |
| 软件 WARP | 161.86 / 66.96 s | 749.2 MiB | 851.3 MiB | 473.2 MiB |

两档均另通过临时用户插件调用正式 UI 注册入口，打开含旧格式图片的 65 轮会话，实测图片占位 262 px。随后滚回已回收的回复，在屏内读取其网页标题与正文，并经 QApplication.quit 正常退出，退出码均为 0。现有开发版与安装版的用户渲染首选项均未改写。

历史调整后，真实 Windows UI 标记套件分别在硬件和软件模式下各通过 47 项，各跳过 2 项、未选中 5 项；相关控件与核心回归 291 项通过。随后添加旧图片估高修正，受影响的跳转模块 13 项通过，两档各复跑 5 项首屏与历史导航用例通过。默认全仓的首次失败位于既有插件导入边界检查（5 条非白名单测试导入），停在 186 项通过、2 项跳过；该 pytest 进程随后以 Windows 访问冲突码退出。旧窗口缩放测试另有 5 项在改前源代码上同样失败。工作树涉及的 Python 文件 Ruff 检查通过，全仓 Ruff 另外报告 17 处位于其它文件的已有问题。

启动及空载内存预算门 4 项通过。独立进程首窗三轮墙钟为 1575、1505、1527 ms，中位 1527 ms（Windows 预算 2200 ms）。两次空载预算回放末段主进程分别约 180、190 MiB；这一启动场景采样时没有计到活跃网页子进程，长会话应使用上表的整树数据。

### 2026-11-29 · 跨越长历史跳到指定问题

80 轮会话从底部点击第一问，使用真实历史刻度与滚动条，观察到目标问题挂载且其顶边距预期落点不超过 2 px 的时间。软件渲染下按旧、新、新、旧顺序各起独立进程。旧版逐段创建经过的卡片，每 100 ms 续一段，两次分别耗时 2764.3、2751.2 ms；改用相同批次步长、按原序插入占位、8 ms 让出事件循环后续接，两次分别为 212.7、192.9 ms。落点再等 850 ms，旧版有 83 / 80 个批次持有卡片，新版均为 8 个；四次落点偏差均为 0 px。这组时间含测试轮询，度量的是用户问题到位。目标回复的网页正文另在发布程序检查。

### 2026-11-29 · 分享记录页切页复用与渲染瘦身

分享记录工作台页此前每次切回都会异步重载并全量重建列表。本机 50 条记录、460 px 面板真窗实测：`_render_records` 191.0 ms，主题重刷 `_retheme` 39.4 ms，每次 show 都重复这两项。改为按 `records.json` 的 (mtime_ns, size) 与主题快照签名判脏，签名未变时切回只做复用，实测 6.7~10.1 ms；首次渲染 53.5 ms。行内操作按钮由 Fluent 的 TransparentPushButton / TransparentToolButton 换成 QPushButton / QToolButton，外观仍由既有行内 QSS 承担，余下成本主要是控件构造。

列表区域去掉滚动 blit 用的不透明实底，行背景改透明，标题与辅助信息允许换行并可由布局压缩。320 px 面板下 51 条记录横向溢出 0，卡片最小宽由 370 降至 164 px。相关冒烟 9 项通过；6 项导入按钮用例在基线源码上同样失败（实现未落地）；工作台分享记录页集成用例 1 项通过。

普通向上翻页与点击跳转共用顶部插入逻辑。普通翻页优先构建相邻一屏，跳转只构建落点所需的内容；空批次略过，占位失败时立即回退建卡。新点击、切会话或手动滚动后，上一轮回调按原有令牌失效。

Windows 发布包的隔离插件另以 65 轮会话先滚回第 56 条回复，读取恢复后的真实网页，再跳第一问。以下时间从点击处理开始，分别到问题在正确位置、到屏内回复网页能读到预期标题和正文。每行一个进程，三次均经 Qt 事件循环正常退出。测试驱动以 20 ms 轮询跳转状态。

| 发布包 / 档位 | 第一问到位 | 屏内读到第一条回复 |
| --- | ---: | ---: |
| 跨段跳转优化前 / 软件 | 2714 ms | 5023 ms |
| 最终 / 软件 | 377 ms | 1012 ms |
| 最终 / 硬件 | 248 ms | 528 ms |

最终工作树覆盖此次改动的 30 个控件、核心、插件与工具测试模块，共 442 项通过。完整 Windows UI 标记套件分两次启动，硬件与软件各有 47 项通过、2 项跳过、5 项未选中，包含快速改点另一条问题后检查其回复确实在屏内就绪。构建入口为 build.py，最终可执行文件 SHA-256 为 4577c51888caf4939ec4ca03025edb4f4f506e624c57a246a4176cda3cfee1b3。

默认全仓测试的插件导入边界失败可单独复现，单测进程正常报告失败；运行至该处的完整默认测试进程则在退出时两次发生 Windows 访问冲突。faulthandler 在触发访问冲突的线程上没有捕获到 Python 帧，根因尚未定位。此次抽查的 8 个文件也仍有 Pyright 诊断，包含 PyQt5 事件枚举和可空控件属性。

最终源码的 120 Hz 窗口捕获各回放一次，两档均正常退出。硬件档 8 秒内正文变化帧间隔 P95 / P99 / 最大值为 8.33 / 16.67 / 25.00 ms，超过 33.4 ms 的间隔为 0，输入排队 P95 为 8.96 ms。软件档分别为 25.00 / 33.33 / 50.00 ms，有 7 个间隔超过 33.4 ms，输入排队 P95 为 14.40 ms。性能结论限于本机 Windows、该素材与操作；当前用户首选仍为软件档。工作树已通过改动文件 Ruff lint、EOL guard 与 git diff 空白检查，全仓的类型与格式检查仍有诊断。

### 2026-11-29 · 壁纸减少动态效果、隐藏窗口与帧序

Windows Qt 真窗口，8 帧 GIF、640 × 360、12 fps，前台按同一时钟运行。用项目已有的系统动效偏好入口模拟「减少动态效果」，保留真实主题图层和真实解码器。2.1 秒内，旧版推送 25 帧、唤醒 26 次，新版显示静态首帧、推送 0 帧、唤醒 5 次。最初隐藏的窗口和减少动效的窗口在旧版分别都预读约 2.67 MiB，新版均未启动解码线程，队列像素为 0。已经播放后再暂停时会保留有界的原帧队列以便按序继续。显示窗口后由 showEvent 立即唤醒，关闭或清理主题后原有回收路径负责结束线程。

同一 GIF 供两个 SceneLayer 使用，小窗口 320 × 180，大窗口 2560 × 1440。大窗口隐藏时，旧版仍把两种尺寸各缩放一份，每帧合计 14.282 MiB，新版只生成可见的小图，合计 0.220 MiB。大窗口显示后两份均恢复，再次隐藏后回到一份。这是单帧成品像素的合计，进程还有原帧、图层和其他内存。解码队列暂空时当前完整画面继续显示，下一帧由同一个后台 reader 顺序供应。多色 GIF 回归覆盖首帧、生产者延迟、两次循环边界，以及新帧缺预缩放成品时显示正确像素。

在 4.2 秒的前台事件循环中，3 / 12 / 15 fps 三档实到 2.99 / 11.84 / 14.82 帧通知每秒，唤醒 13 / 49 / 62 次。软件、硬件 Windows 完整 UI 标记回归各有 47 项通过、2 项跳过、5 项未选中。33 个相关模块合计 474 项通过，另单独运行壁纸与图片预算模块 67 项通过，两组有重叠。

上述大小窗口共用素材的场景另按旧、新、新、旧顺序在四个独立进程重放。预热 0.8 秒后记录 4.8 秒的主进程累计 CPU 时间，旧版为 0.891、0.656 秒，新版为 0.109、0.188 秒。各次收到 53–54 份带预缩放图的帧；CPU 计数有波动，缩放目标与输出字节数则四次吻合。

Windows 目录包已按文件逐一校验 SHA-256 后复制到 dist/DriFox-motion-preview，Drifox.exe 的 SHA-256 为 75a3fdf9713d1069b8188fa133af54ff23ef47610ef5f309a1430b82df06f9b1。通过临时用户 UI 插件在软件与硬件档各启动一次：模拟系统减少动态效果后抓取实际壁纸首帧像素，启用应用内覆盖后连续读到第 2、3、4 帧，关闭覆盖后保持当前帧。向本进程主窗口同步发送 WM_SETTINGCHANGE，实际窗口处理了偏好缓存失效、重新检测并恢复推帧。再隐藏、显示、卸载主题，两次均确认解码线程结束且退出码为 0。测试没有改系统辅助功能或用户配置。另在两档启动中观察到历史版本已存在的 quota-setting.md 命令头部 YAML 解析错误，UI 插件装载计数为 19/19。

本轮工作树另复跑 Windows 120 Hz 桌面的 80 轮聊天滚动，每种后端一个独立进程。8 秒内硬件档正文帧间隔 P95 / P99 / 最大为 8.33 / 16.67 / 25.00 ms；软件档为 16.67 / 33.33 / 91.67 ms，有 4 个间隔超过 33.4 ms。输入排队 P95 分别为 9.99 / 12.08 ms。滚动回放采用测试默认主题，不能据此把整窗帧时间变化归因于动态壁纸改动。

### 2026-11-29 · 工作台文件预览与退出

Windows 真实主窗口，软件渲染，独立临时用户目录。按旧、新、新、旧的顺序启动，每版两个进程。两个预览页从工作台注册时构建改为首次打开时各自构建。同一进程内，主题变化会更新已建预览，连续打开文件会复用当前样式。

| 观测点 | 上一版 | 按需创建预览页 |
| --- | ---: | ---: |
| 文件树初始子控件数 | 120 | 56 |
| 工作台隐藏时，同步处理页签注册 | 145、126 ms | 51、37 ms |
| 发布包从打开工作台到可见预览控件读到目标 Markdown 正文 | 71、63 ms | 58、55 ms |

启动样本包含不同的 Python 字节码缓存预热程度。正文就绪由 Qt 查询可见性并读取文档验证，轮询间隔 8 ms。新版第二次测速在读到正确正文后退出异常，退出路径单独核查。

用同一份显示文本长 14,899 字符的 Markdown，连续打开 35 次，每次等待 Qt 的延迟销毁。按旧、新、新、旧交错复跑，每次独立进程。旧版预览控件在第 1、10、20、35 次各持有 2、20、40、70 个 QTextDocument，新版四次均为 1 个。旧版第 35 次相对第一次的进程私有内存增加 24.8、24.9 MiB，新版两次均增加 1.9 MiB。另一次首次抽样分别增加 33.8 和 1.4 MiB。计数器为 Windows Private Bytes，包含 Python、Qt 和分配器保留的内存。另在同一测试素材上移除连续切文件时的重复主题设置，单次同步调用中位数从 3.01 ms 降至 0.79 ms，各测 34 次。

图片预览接受高精度触控板的连续像素输入，Shift 平移到图片边界时停住，普通鼠标每格仍缩放 1.2 倍。工作台只挂一张临时卡片时，空态页原本占着第一个栈索引，导致卡片与页签对不上；现在页签与内容的索引一致，常驻页和临时卡片均已关闭时才恢复空态页。

一次发布包退出冲突的 Windows 转储指向 PyQt5 在解释器退出时清理 QObject 的原生调用。普通托盘关闭会隐藏主窗口，正式退出时现在由 aboutToQuit 在原有收尾之后调用 deleteLater，让 Qt 在最后一轮事件处理中销毁整棵主窗口树。同版发布包上用临时插件做交错对照，原退出路径 4 次有 2 次访问冲突，提前释放 4 次均收到 destroyed 且退出码为 0，另外 4 次单独验证也正常退出。该结果限于本机、该退出场景。

最终目录包位于 dist/DriFox-workbench-verified。使用 uv.lock 的 Windows 依赖在独立环境运行 build.py，复制后 1,097 个文件逐一核对 SHA-256。Drifox.exe 为 b98cb6a31093bb3b0328cf7f331ca4022ba9a0bbc179a6e7a1ad98869f6fc61d，内置文件树的 cards.py 为 d0aceb9b8df278f2a4933fcb0f650df593554555b000809d48cc6fb0dbe8958d，preview.py 为 6aabe5f00591760182528079d9cbde1317c826b5a65bc94e1034d9b79cbc818a。原项目虚拟环境缺 PyQt5 包的 METADATA，uv 的锁文件一致性检查也提示需要更新，故此构建按已有锁文件安装。项目依赖文件没有改动。

正式包在硬件、软件档各跑五个独立进程。每档包含一次连续刷新 12 个版本的 Markdown、快捷预览、插件热重载、像素滚动缩放，一次关闭到托盘再恢复到同一文件并从托盘退出，以及三次从隐藏工作台打开文件。10 次均收到主窗口 destroyed 且退出码为 0。三次首开到读出可见正文，软件档为 55.0、78.2、52.3 ms，硬件档为 56.9、55.2、62.1 ms。文件预览页始终只保留当前渲染文档。15 个文件树、工作台和相关插件测试模块共 225 项通过。

默认测试全集使用独立数据目录复跑，仍在 test_tests_side_no_new_plugins_imports 因 5 处既有的测试导入失败而停止，当时 186 项通过、2 项跳过。随后该 pytest 进程以 Windows 访问冲突退出；本次应用主窗口的退出改动没有覆盖测试进程的退出路径。生产代码中四个本轮涉及的文件仍有 Pyright 诊断。

完整 Windows UI 标记套件硬件与软件档各有 47 项通过、2 项跳过、5 项未选。最终工作树分别再回放 8 秒、960 次触控板输入，两档总位移均为 24,000 px。120 Hz 窗口捕获中，软件档正文变化帧间隔 P95 / P99 / 最大值为 25.00 / 41.67 / 66.66 ms，超过 33.4 ms 的间隔 11 个，输入排队 P95 为 15.84 ms。硬件档分别为 8.33 / 16.67 / 25.00 ms，超过 33.4 ms 的间隔为 0，输入排队 P95 为 7.97 ms。每档一个独立进程，此项回放用于观察长对话的体验边界。

额外在软件档的同一滚动回放中用 cProfile 记录 Python 调用。可见区卡片恢复累计约 299 ms；通知图标的 paintEvent 累计约 211 ms，包含 SVG 处理。记录窗口含回放前后等待，嵌套调用耗时不可相加，单次采样也不能把某个长帧直接归因到这两个调用。

### 2026-11-29 · 长对话滚动时的常驻通知图标

Windows 软件渲染的长对话回放中，未绑定旧账户 的启动提醒常驻在对话上方。首次单独计时，在 8 秒输入的回放窗口内进了 843 次图标 paintEvent，累计耗时 199 ms。原控件每次绘制都解析 XML、修改第一条 SVG 路径的强调色并重新序列化。现在通知持有一份已着色的 SVG 字节，深浅主题或强调色变化时替换，释放随通知销毁。实际绘制仍调用当前 Fluent 绘制函数，已加载的插件可继续在这里处理像素比与位图缓存。未显示提醒的窗口不会加载这个辅助模块。

同一工作树在 120 Hz 桌面用 80 轮对话、960 次像素滚动做旧、新、新、旧四次独立进程对照。旧路径通过恢复通知原本的 InfoBarIcon 绘制，其余行为一致。时间单位为毫秒。

| 软件档回放 | 图标绘制次数 | 图标累计墙钟耗时 | 正文变化帧间隔 P95 / 最大 | 超过 33.4 ms 的间隔 |
| --- | ---: | ---: | ---: | ---: |
| 旧 1 | 831 | 207.8 | 25.00 / 58.33 | 10 |
| 新 1 | 873 | 49.4 | 25.00 / 50.00 | 5 |
| 新 2 | 846 | 47.3 | 25.00 / 58.33 | 8 |
| 旧 2 | 874 | 205.8 | 16.67 / 75.00 | 4 |

图标平均单次从 235–250 µs 降到 56–57 µs。整窗 P95 和长帧数存在波动，这四次回放无法确认整窗帧率有一致提升。各次输入均完整到达，总位移依次为 24,000、24,000、23,976、24,000 px。

发布包 dist/DriFox-scroll-verified 使用 build.py 从工作树构建，复制后逐一核验 1,097 个文件。Drifox.exe 的 SHA-256 为 115d3779943a0603f4182c9f8b63a23eaf5bee34114556cb14b063d37ad5b750。早期原型在完整插件环境绕过了插件市场的画笔，导致深色通知图标边缘 83 个像素与旧版不同。最终包复用实际插件绘制函数，在软件和硬件两档各检查两套主题及强调色，整条通知和旧图逐像素相同。每档在同一进程按旧、新、新、旧渲染 3,600 次/组，UI 线程累计 CPU 时间，软件为 500、78、78、469 ms，硬件为 516、78、94、484 ms。计时含控件 render 开销，Windows 线程计数分辨率约 15.6 ms。两档均点击实际的“不再提醒”按钮，确认通知消失、偏好写入隔离目录、主窗口正常销毁且退出码为 0。独立控件回归覆盖 100%、125%、150%、200% 缩放、主题以及强调色，8 个相关模块中 58 项通过、1 项跳过。

在另一轮软件档回放中，用 Windows 捕获帧的合成时间戳和回调收到帧的时间对齐 GUI 线程计时。最短回调延迟作为偏移基准，中位回调延迟比它多 0.43 ms。7 个超过 33.4 ms 的正文间隔中，4 个与建立消息查看器的 ensure_rendered 重叠 8.9–16.5 ms，另 2 个与网页报告高度的处理重叠 5.8–6.4 ms，1 个未命中所监测调用。这些区间只说明重叠关系。

逐行计时进一步分解 ensure_rendered。在软件档两次独立滚动回放里，复用网页视图的 show() 累计为 282.4 ms / 24 次、190.7 ms / 21 次，单次最大 17.2、19.0 ms。将 show() 延到加入布局后再调用的临时变体，两次各复用 21 次，累计 183.3 和 223.1 ms，最大正文变化帧间隔分别为 50 和 100 ms；正式版继续使用原显示顺序。同一场景硬件档另一次采样的正文 P95 / P99 / 最大为 8.33 / 16.67 / 33.33 ms。

### 2026-11-29 · 离开图片预览时释放像素

文件树全页与快捷预览各自持有一张 QPixmap。先打开 3840 × 2160 的 32 位 PNG，切到文本，再回树页，在快捷预览打开同图并选择目录、收起面板。旧实现此时仍各持有 31.64 MiB 像素，直到窗口销毁。现在替换文件前先释放旧像素，离开全页、选到目录、关快捷预览时也释放，并取消已排队的快捷预览加载。主窗口暂时隐藏仍保留正在查看的内容和缩放位置。

同一台 Windows，独立 Qt 进程按旧、新、新、旧执行。首次读图前与最终收起面板后的进程私有内存相比，旧版增加 67.3、67.7 MiB，新版增加 4.7、4.1 MiB。新旧版本均完整打开原分辨率图片。操作结束后两个预览页仍持有的图片像素从合计 63.28 MiB 降到 0。这里记录的是已退出图片预览的场景，查看图片时仍需容纳它的解码像素。

已将文件树两个运行时插件文件同步进本轮 dist/DriFox-scroll-verified，并按更新后的源文件和原始构建产物核对包内全部 1,097 项。cards.py 的 SHA-256 为 71927a3298b4ea7b0254edeacbcb2bc7d6bb2d4c29bed0ab757ba4f884199087，preview.py 为 a565ba889700f56b81c21c2bb2a200bc3e69a1825e8a3feff7a8ad61094bd7ce。最终发布包硬件、软件档均实际打开 4K 图，缩放、隐藏到托盘再恢复，检查原图像素，切到文本、目录、关闭预览后检查像素已释放，连续刷新 Markdown、热重载、正常退出均通过。

本轮 Windows 完整 UI 标记套件按默认顺序运行，硬件与软件各有 47 项通过、2 项跳过、5 项未选中。单独先跑主题切换再跑首屏、内存测试时，硬件档的短历史出现 75 px 跳动，新旧图标路径均复现。该组合中旧图标对照也曾触发滚动净增 55.7 MB 的 50 MB 内存门限，最终图标复跑未触发。文件树与工作台 15 个相关模块的 226 项断言均通过，但该离屏测试进程随后以 Windows 访问冲突退出，单独取 11 个文件树模块也有同样现象。这与上述正常退出的发布包验证分别记录。

缩小到两个主题测试后立刻打开 6 轮短历史，也能复现。独立逐帧记录中，第 7、5 号卡片各从 136 px 增至 173 px 时，下方四张已显示的卡片整体移动了 37 px。第一次滚动条在 1807、上界 1844，第二次在 1718、上界 1755。后续滚动条追到上界，可见卡片又移回原位。这里已定位到高度变化与贴底时序，首屏位置仍待修复。

### 2026-11-29 · 历史首屏显示后的阅读位置

Windows 短历史场景使用 6 轮问答，先切换明暗主题再打开会话。修复前一份逐帧记录中有 16 次卡片位移超过 4 px，最大 37 px。跟踪发现滚动条上界、容器实际高度分别在不同事件中更新，原有 100 ms 定时器会在中间留下一帧旧的滚动位置。现在任一事件到达时，若应当跟随底部，就贴到实际已落地的内容底。假的未来上界不会提前滚出空白。

延长发布包采样后又发现，离屏占位换成真实卡片时，一次渲染中可见消息曾向上偏移 259 px，随后弹回。此时滚动条数值已经等于上界，但滚动区域还没收到布局请求。换卡后先激活消息布局，再让滚动区同步处理这次布局请求。在 Windows 临时插件对照里，只显示新卡、没有激活布局的变体仍出现 129 px 位移。单独推迟屏外预加载会改变主动翻页时的布局收敛，本次沿用原预加载策略。

短历史 UI 测试现在从点击起至少采样 3.7 秒，覆盖后来才开始的邻近占位重建，再触发实际滚动条的向上翻页动作，增加最后一条消息的高度并验证阅读位置。组件回归另用受控高度验证预抬 37 px 时不跟随，真实高度到达时同步跟随，主动离底后保持位置。

本次构建 dist/DriFox-history-layout 共 1,097 个文件与构建目录一致，Drifox.exe 的 SHA-256 为 9ae933d9e504c6d62fd07ca2e895adbb3678f9e2c7c7d3605f5a940715eba58b。发布包在软件、硬件、硬件、软件四次独立运行中，3.7 秒采样内已显示消息的最大相对位移均为 0 px，首次看见正文分别为 1035、943、966、1057 ms。每次向上翻页后最后一张消息增高 90 px，阅读位置均保持 972 px，主窗口正常销毁，退出码为 0。13 个相关控件模块 194 项通过。

项目完整 Windows UI 套件两档均为 46 通过、2 跳过、5 未选、1 失败。硬件档短历史仍偶发 38 px 跳动。软件档先执行布局预览、折叠组、当前会话操作三个模块后可复现另一种阅读漂移：向上翻页后第 6 号卡最初距视口顶 142 px，约半秒后邻近批次重建时变为 -49 px，接着滚动补偿又移至 -86 px。仍须在用户离底时保护正在阅读的消息。此构建保留为候选。

### 2026-11-29 · 翻页后守住可见正文

复现时第 5 条消息在视口顶以上 37 px，第 6 条距顶 142 px。向上翻页后，屏外占位变成用户卡和网页消息，后续还会收到实际高度。现在重建前记录可见消息与视口的偏移，随该消息实际移动同步修正滚动位置。再次滚动、定位、切会话或卡片隐藏时释放记录。修复后同一软件渲染回放里滚动值从 984 经 919、790 等变为 830，第 5、6 条消息始终在原位。测试逐拍检查可见消息，并验证再向下翻页能立即离开原处。

另一次硬件渲染回放中，第 7 号卡增高 37 px，滚动条已经反映新上界，卡片布局仍临时压缩，导致下方四条消息先移走 38 px 再弹回。高度批量提交现在先激活布局，要求滚动区域处理本次尺寸变化，再按实际几何贴底。新增控件用例在提交返回同一拍检查底部消息位置与真实上界。

完整 Windows UI 套件硬件与软件各 47 项通过、2 项跳过、5 项未选。短历史套件逐帧记录中的最大位移分别为 1、0 px。dist/DriFox-reading-position 的 1,097 个文件与构建目录一致，Drifox.exe SHA-256 为 837befc1c73456e413cbdceeb107e8a096b59a968055d2fc458863f627f7c8eb。两档独立发布进程实际加载 6 轮历史，3.7 秒内各取得 125、130 帧，首屏和随后向上翻页阅读的最大偏移均为 0 px。软件、硬件首次出现正文分别为 1058、925 ms，两者继续向下翻页并正常退出。

下一项内存实验对同一 6 轮纯文本历史做网页、原生、原生、网页四次独立源码回放。默认网页模式主进程私有内存增加约 133–134 MiB，另有 6 个子进程合计 167–169 MiB；临时开启现有自动渲染选项后，主进程增加约 6、38 MiB，两次均无子进程。网页模式首次见正文为 1054、1079 ms，原生模式为 405、724 ms。第二次原生模式出现 6 次超过门限的卡片位移，最大 51 px。该实验仅用于定位后续工作，尚未更改默认渲染选择。

同一工作树的 120 Hz 长历史滚动回放中，硬件档正文变化帧间隔 P50/P95/P99/最大为 8.33/8.33/16.67/25.00 ms，软件档为 8.33/25.00/33.33/66.67 ms。硬件档无超过 33.4 ms 的间隔，软件档 6 次；实际滚动距离 23,991/24,000 px。每档各一次采样。

### 2026-11-29 · 原生渲染与 WebView 简洁模式对照

原生历史卡重建时，先移除占位控件，显示实际正文并解除占位高度，随后让消息布局和滚动区在同一拍接收新尺寸。最终的 6 轮纯文本源码回放中，硬件和软件渲染各一次，3.7 秒内已显示消息的最大位移均为 0 px；进程树均无网页子进程。之前同一场景出现过 51 px 跳动。另修正自动路由识别正文中间插件围栏的问题。真实窗口回归从历史打开普通消息与插件围栏，读取网页 DOM 确认插件回调结果可见；替换为含自定义块的卡片也可在 DOM 中读到插件输出。历史存储归一化仍会将部分助手结构化内容转换为文本，该链路没有得到自定义块往返保证。

分别启用 system-message-output 的 compact 布局并确认消息卡实际采用该模式，再从窗口截取同一条标题、双语段落、列表和 Python 代码。原生正文的弹性间隔原先在正文前，本例开头多出 37 px 空白；已移到正文之后，正文起点对齐至 (14, 6)。原生代码恢复语法高亮，并对齐工具栏高度及按钮区域。浅色正文宽 844 px，深色宽 504 px。两个样本的 WebView 高度均为 263 px，Qt 为 305 px；标题字形、列表缩进、代码框底色和行号仍有区别。样本可见 [浅色对照](compact-rendering-light.png) 与 [深色对照](compact-rendering-dark.png)。生产默认继续使用 WebView。

相关渲染与高亮控件测试 71 项通过。硬件档全套 UI 在实验自动渲染开启时仍有 3 项失败，两项为拖动工作台时的背景像素变化，一项为纯文本场景没有触发网页视图池淘汰。这个结果与默认路径的回归分别记录。


### 2026-11-29 · 简洁模式的工具分组与流式正文

在 Windows 真实聊天窗口加载 system-message-output 的 compact 模式，向网页和强制原生渲染发送相同的两次思考、两次读取与两段正文。第一次读取成功，第二次失败。每个阶段等待 500 ms 后截取正文区域。[七个阶段的并排截图](compact-stream-stages.gif) 按事件播放，适合查看分组、摘要、正文位置和工具预览。动图的播放速度经过调整。

网页在读取参数到达时显示正在读取的文件名。第一段正文出现时第一组自动收起，手动展开后第二次读取和回合结束都保留该组的展开状态。第二组单独显示失败数。强制原生路径只有卡片顶部一个工具与思考区，进行中的文件预览缺失，两次操作在同一区域累计计数。生产默认继续使用 WebView。自动通道现在也识别旧历史中以文本保存的思考与工具标签，围栏内的示例代码仍可走原生通道。

另用每批约 80 ms、共 24 批的短正文回放检查更新节奏。网页在两次运行中各观察到 24 次完整批次变化，改动前原生均为 12 次，同一拍显示两批。原生现在按上次实际刷新时间计算下一次刷新剩余等待，两次均独立显示 24 批，结束文本逐批无丢失或重复。网页通过 requestAnimationFrame 读取 DOM，原生通过 16 ms 定时器读取标签文本。此测量反映文本变化，未测量显示器呈现时间或逐字动画曲线。

网页活动组滚到底后，同一帧内滚动条被向上移动时，旧逻辑可能把这次移动当作程序置底，仍继续跟随。现在仅在位置实际变化时写滚动条，并识别这次写入产生的事件。简洁分组、手动展开后迟到的工具结果、向上阅读后继续追加、混合图表、流式几何和主窗口阅读定位共 13 个真窗用例通过。另外两个旧底部工具栏几何用例仍失败。独立诊断中默认模式是 original，旧工具栏高度为 0；加载 compact 插件并指定旧版渲染后工具栏可见，但位于正文之前，与用例的底部位置假设有差异。

在同一个 844 px 宽的标题、列表和代码样本中，Qt 正文由 305 px 降至 269 px，WebView 为 263 px。原生代码行号按可见文档行绘制，切换主题时就地更新高亮。真实窗口的 print 在亮色为 #007020，切到深色后自动显示 #8be9fd。回归验证了反向选区和横纵滚动位置。普通文本六轮历史在硬件和软件两次源码回放中首次见正文为 718、729 ms，3.7 秒采样内可见消息最大位移均为 0 px；打开历史前后主进程私有内存增加 37.0、38.7 MiB，均无网页子进程。这组内存数字仅对应实验原生路径。


### 2026-11-29 · 纯文本历史的控件开销与分组内工具去重

原生正文卡现在在收到首个工具或思考块时创建对应区域。纯文本卡的后代控件由 26 个降到 2 个，全部后代 QObject 由 57 个降到 10 个。先出正文再开始工具时仍按流式限高展开，回合结束后才到达的首个工具结果按已结束状态收起。原生 Markdown 和代码高亮也直接取共享解析组件，纯 Qt 入口可独立使用格式化。

Windows 真窗环境预热后，每次独立进程构建并保留 80 张双段落原生正文卡，每张均验证粗体已经渲染。使用 87d536ccc 的原生控件源码对照当前源码，各运行三次。构建耗时分别为 274.0、237.4、264.8 ms 和 63.7、69.0、68.5 ms。对应私有内存增量为 21.95、21.09、22.02 MiB 和 1.71、1.65、2.07 MiB。计时只覆盖原生正文构建，不含窗口启动和屏幕绘制。最初的离屏探针因旧版解析器尝试加载 WebEngine 而回退成纯文本，故采用上述真窗复测数字。

默认 WebView 的工具框去重现在覆盖已折叠分组里的正式块，也能保留尚未完成的其他调用。在准备了 100 个正文块的真窗页面，300 次同步更新收尾对各块子树的工具 ID 查询从 30,000 次降至 0 次；每 20 次取均值，15 组的中位耗时由每次 0.103 ms 降至 0.038 ms。折叠面板、正式块及无关临时框保留，同 ID 的临时框移除。另对硬件和软件各做一次六轮纯文本历史源码回放，3.7 秒内可见消息最大位移均为 0 px。


### 2026-11-29 · 工具运行预览、折叠详情与手动开合

用同一组思考、成功读取、第一段正文、失败读取和第二段正文，在 Windows 真实窗口重放七个阶段。Qt 现在能在运行时显示两个文件名，正式结果也使用插件提供的预览。活动区随内容长高，达到 264 px 后内滚；用户往上翻阅后继续追加时保留位置。两边都保留手动展开选择。WebView 在正文到达时按段收起分组，Qt 仍把活动集中在顶部，回合结束时两侧高度分别为 216 和 321 px。Qt 实验渲染器仍需对齐分组、摘要、行距和动画。截图按事件排列，帧时长经过调整。[最新七阶段并排对照](compact-tool-preview.gif)

在有 40 个正式读取结果的消息卡上，连续送入 32 次相同进度，旧版调度 32 次，现在为 0 次。正式结果到达后再发送参数流结束通知，卡片现在只保留正式结果。临时预览也不再令缓存中的历史工具结果重新序列化。默认 WebView 手动开合只更新当前按钮和面板。在已完成的 80 组消息上，连续点击同组 20 次，调用整卡块节点枚举的次数由 20 降至 0。第一次临时探针在退出时异常；等待事件循环处理完毕后，基线和新版复跑均正常退出。

Qt 折叠工具卡延迟到首次展开才构建差异编辑器或结果表格。独立进程预热后，每次构建并保留 40 张已完成的编辑工具卡，每张有 120 行差异。基线 dda7d0ec9 三次为 69.1、75.2、73.6 ms，当前为 15.0、17.4、11.7 ms；私有内存增量中位数由 5.73 MiB 降至 1.68 MiB。折叠时编辑器由 40 个降至 0 个，展开一张后恰有一个编辑器且末行可读。该基准覆盖控件构建，未计入窗口启动或显示器呈现延时。

工具进度与原生折叠控件 22 项测试通过。默认 WebView 的真实分组、动画反转、流式正文与滚动定位等 13 项通过。另有 16 项旧回归断言在扩展测试中失败，在基线源码上复现了同样的 16 项。此次改动在源码上验证，便携包待更新。


### 2026-11-29 · WebView 的流式追加与并行工具预览缓存

Windows 真实聊天窗口先显示一次思考和读取结果，再输出长正文，随后每隔约 85 ms 追加 24 批、每批 8 字。以 e5aa4439a 的 WebView 为基线，原始和简洁两种模式都调用了 13 次整卡收尾。直接追加文本的批次现在沿用逐帧揭示的滚动和高度上报，结尾一帧补报高度。结构补丁、图表和分组变化仍执行相应收尾。复测两种模式分别执行 1 次和 0 次整卡收尾，结束的 1127 字均与输入相同，且仅出现一次。此处记录调用次数，未测量显示器帧率。基线简洁模式一次临时回放在退出时异常，保留事件循环完成清理后复跑正常。

两个并行读取调用交替更新参数预览共 160 次，检查每批 HTML 中均有对应最新预览，随后逆序交付正式结果。每个调用现在只占一个渲染缓存位置，缓存命中仍检查完整渲染指纹。在结果到达前，缓存条目由 128 个降为 2 个，Python 持有的缓存 HTML 字符串大小由 1,976,304 字节降为 30,884 字节；结果落定后分别为 1,973,416 与 27,988 字节。使用 sys.getsizeof 对缓存中的 HTML 求和，未测整机或整进程内存。

114 项相关控件用例和 13 项 WebView 真窗用例通过，覆盖结束定型、图文混排、工具折叠、滚动阅读位置及并行调用。图表回归已指向当前实现模块，并通过一次真实 Qt 事件循环验证延迟派发的信号。

### 2026-11-29 · WebView 长消息续写与思考折叠

Windows 真实窗口中，同一条消息先显示 144 个带粗体的历史段落，再向末尾追加 12 批文字。基线简洁模式每批重新渲染 144 个历史段落，共 1728 次。现在从当前消息的上一批渲染结果复用已定型块，按内容和思考序号核对，沿用原有 128 项缓存上限。原始、简洁两种模式均为 0 次历史重渲，收尾后仍查到全部 144 个粗体节点和最后一批正文。简洁模式 Python 更新耗时的中位数由 11.86 ms 降至 0.38 ms，原始模式本次各批为 0.26 至 0.46 ms。这里计时截至 Python 发出页面更新。

同一条消息重复两次结构化思考并重复两次内联思考，旧缓存产出的动画序号为 0、0、2、2，修复后为 0、1、2、3。代码围栏里的示例与空思考不占序号。两种模式都在实际窗口打开第二个思考，追加八批正文并收尾，第二个保持展开，第一个保持收起。带 30 个代码块的独立渲染回放中，缓存里已有约 603 kB HTML，七组各 80 批，单批 Python 渲染时间的中位数由 0.055 ms 降至 0.016 ms。

同批到达的工具完成更新和正文段落边界现在一起提交。缺调用 ID 的旧工具结果按实际显示内容区分，可识别同名的不同结果和原位改写的参数。172 项控件与渲染测试通过。另在 Windows 硬件渲染档滚动 80 轮对话，960 次输入共移动 24,000 px。此次合成画面变化间隔 P50、P95、P99、最长为 8.33、16.67、25.00、66.67 ms，3 次超过 33.4 ms。该采样覆盖整窗滚动，无法将卡顿归因于单个组件。

默认 WebView 的真实窗口回归 13 项通过，包括用户手动开合、连续流式混排和向上翻阅时的定位。独立调用消息卡的工具开始、工具完成和续写入口，也查到正式工具的文件名，运行框已移除，最终文字只有一份。扩展运行的两个旧版底部分隔栏几何用例在等待旧工具区域出现时超时，在 f1625e868 的渲染源码上重复运行得到相同结果。

### 2026-11-29 · 长历史滚动、网页归还和独立到期回收

Windows 硬件渲染档，同一条 80 轮合成会话打开三次，每次上下往返两轮，再切到空会话。旧版 32 次成功归还期间观测到 47 次网页脱离父窗口（含被挤出池的页面），现版 31 次归还均直接移到隐藏宿主，期间脱离父窗口 0 次。两次独立运行中，单次归还的中位数为 0.75、0.72 ms，最大为 2.59、3.67 ms。未据此判定归还耗时下降。

网页复用池按每页独立的短时保留窗口运行，默认 5 秒，可用 `DRIFOX_WEBVIEW_POOL_IDLE_SECONDS` 调整，最大 300 秒。归还一页不会推迟其他页面的清理，最早到期的页面单独释放，仍可复用的页面等到自己的期限。短窗口让隐藏标签页和已卸载消息尽快释放 Servo WebView，避免共享宿主的工作集长期保持高水位。需要专门测量复用命中率时再提高该变量。

另用 Windows 窗口捕获与 Python 调用计时对照长帧。两次各滚动 24,000 px，正文变化间隔 P95 均为 16.67 ms，最长 33.33、41.67 ms。第二次最长间隔之一与新建网页的 setHtml 重叠，该次调用占用主线程 15.9 ms，另一个同长间隔跨越了两次恢复占位和多次批次回收。缩短页面首次导航是下一项待验证的方向。

61 项池、历史跳转和回收单测通过。真实窗口的首屏与内存两组共 12 项通过，1 项未过：上下滚动十轮后主进程私有内存净增 50.6 MiB，门限 50 MiB。按相同顺序单独重跑池生命周期、会话切换和滚动三项，旧版净增 83.3 MiB，当前版净增 59.5 MiB，均超过原门限。该项与上述子进程按期退出分别计量。

### 2026-11-29 · 长历史用右侧滑块定位

Windows 真实窗口打开 600 轮、1,200 条合成消息，左键按住原生滚动条滑块，从底部连续移动 64 次到顶端后松开。原实现初始只覆盖末尾 12 条，抵达顶端触发逐页前插和滚动补偿，松手后可见下标 1139 至 1141。现在长历史在首屏建立整个会话的估算高度，远处的消息共享布局槽。连续拖动时直接绘制经过的消息文字摘录，约 90 ms 未移动或松开时，原位构建落点的完整消息卡。松手后可见下标 0、1、2，等待 1.2 秒后滚动值仍为 0。另一次拖至中段，可见 582 至 584，均已完成渲染。两次在轨道中段采样的鼠标位置与滑块中心偏差最大均为 0 逻辑像素，端点按滑块半高自然限位。此处测量位置，未测端到端输入延迟。

20 轮会话也复现过首次按下才延长轨道的问题。64 次移动回放中，第一次上移 8 px 时滑块中心从 512 跳到了 138，之后持续与指针相差 29 px。现在任何有未挂载前缀的历史都在首屏确定轨道，同一回放中轨道中段最大偏差为 0 px。单个摘录的估算高度最多为半个视口，避免长代码块把摘录之间的间隔撑到屏幕外。

Windows 硬件渲染，600 轮，120 Hz 投递 480 次左键移动，4 秒内从底部向上拖再反向拖回。按窗口捕获的正文区域像素变化计，末版一次回放中 462 个采样帧均有变化，间隔 P50/P95/P99 和最长均为 8.33 ms，输入排队 P99 为 4.81 ms。122 项相关控件用例和 15 项首屏、内存及真实窗口回归通过。含中段删除回归，按需展开下一用户卡作为删除边界后，剩余历史仍能按新下标恢复，100 轮会话的已挂载批次少于 30。扩展运行整个控件目录时发生 Windows 访问冲突；单独复跑正文高度和 JS 补丁两组有 6 项失败，在 0a3ff3ba0 的独立源码副本上也复现了相同的 6 项。

### 2026-11-29 · WebView 导航脚本复用

同一版程序切换整页内联和共享脚本，以内联、共享、共享、内联顺序在四个独立 Windows 硬件渲染进程回放 80 轮历史。合成页面约 405 KB，脚本约 304 KB。每个模板首次生成时将脚本写到进程私有临时目录，各消息卡沿用原始页面地址；脚本文件不可用时回退到内联页。四次每张新卡 setHtml 的同步耗时中位数依次为 13.47、3.93、4.42、12.47 ms。滚动合成帧最长分别为 41.67、16.67、25.00、33.33 ms，P99 均为 16.67 ms。这四次采样在滑块改动之前完成。十次滚动的内存测试中主进程净增 31.7 MiB，低于原有 50 MiB 门限。两项脚本加载路径及简洁模式真实窗口共 15 项通过。


### 2026-11-29 · 拖回已回收的长回复

Windows 真实窗口，100 轮会话中的第 61 条回复高 3,096 px。离开后回收该回复，再左键拖动滑块回到回复内部。修改前，三个取样位置的占位均绘出 0 个文字像素。松手 1 秒后视口已回到消息下标 196–199。现在按实测卡高保留位置，拖过时绘制正文摘录，过滤工具结果和思考块。受测回复内部从 237 px 拖到 1,703 px 的 22 次位置采样，窗口捕获的文字区均含前景文字。在另一趟回放中，松手并恢复完整网页后，1 秒内每 20 ms 读取一次，消息下标为 121，卡内位置保持在放手处的 512 px。这里测量的是采样时刻的阅读位置。布局计算期间仍能观察到瞬时滚动值变化。

148 项相关控件用例通过，16 项真实窗口用例同进程复测通过。20 轮会话十次上下往返的主进程私有内存净增在两次运行中分别为 53.6 MiB 和 17.0 MiB，第一次超过原 50 MiB 门限；第二次已渲染的卡片从 3 增至 7，此后 10 个往返采样均为 7 张，第六至第十次私有内存读数在 809.5–809.6 MiB。该项仍有进程间波动。


### 2026-11-29 · 多会话切换后的历史正文

Windows 硬件 WebView 独立进程对照。连续新建聊天并打开 7 份已保存的 60 轮会话，每份含 55 段互不相同的约 15 万字符正文。第七次打开后，SessionManager 已释放 3 份旧正文。以前全局历史列表仍持有这 3 份，共 24,754,308 字符；从磁盘打开的正文现在只交给聊天窗口，全局列表仅保留此前已有的一份，共 8,251,436 字符。两次运行末次主进程私有提交量分别为 865.6、848.0 MiB，首个会话时分别为 800.2、796.1 MiB。各次采样窗口内均有两个 WebView，两边重开首个会话都逐条核对了 55 段长回复。实际内存差值取自各一次进程回放。

历史面板检查本地是否已有正文时，直接按会话 ID 读取。5000 行合成历史、目标位于第 3457 行，同进程各 60 次交错读取，原先整表去重排序的耗时中位数为 1.048 ms，直接读取为 0.076 ms。88 项存储、历史与消息释放回归通过，包含列表内外冷读的工具参数追加保存往返。

另复现从欢迎页直接插入首张回复时，欢迎卡仍占据可伸缩的布局位置。收拢思考分组时它临时增长 33 px，使下方头像移动一帧。现在首张消息插入时从布局摘除欢迎卡。首屏与分组折叠联合复跑 10 项通过；将内存套件也加入同一进程时发生过一次 Windows 访问冲突。600 轮会话在中段（消息下标 584–586）切走并重开，仍会落到末尾；跨会话阅读位置另待处理。

### 2026-11-29 · 切回长历史的阅读位置

Windows 硬件 WebView，600 轮、1,200 条合成消息。修复前，在右侧滑块拖到中段后切换会话，再返回会显示末尾下标 1197–1199。现在每个窗口最多保存最近 10 个阅读位置，只记录消息批次下标、身份摘要和视口内偏移。恢复中段时先用分段占位覆盖远处历史，待阅读处正文和布局就绪后揭示首屏。

两次独立回放中，切走前后的三张可见卡坐标逐一相同。末版下标 583、584、585 的卡顶分别距视口顶 -193、182、325 px，恢复时实际只为 583、585 两张回复创建网页。从历史面板返回也复现了相同坐标。点击「回到底部」后切换再返回，或切走期间替换原位置的消息正文，再打开都显示末尾 1197–1199。现有采样不足以判断首屏耗时的变化。

116 项相关控件测试通过。末版首屏、思考折叠和滚动内存三组真实窗口测试在同一进程中 17 项全部通过（79.20 秒）。此前一次 Windows 访问冲突在本轮两次联合运行中均未复现，原因尚未确定。 另复核工具完成态、思考预览和流式显示的 62 项控件用例。修正旧测试读取的源码位置，并让测试替身接受网页回调和工具正文设置后，原有行为断言全部通过。

### 2026-11-29 · WebView 模板的常驻副本与滚动内存

Windows 硬件 WebView。每个独立进程依次执行网页池生命周期、带图片会话切换和 20 轮文字历史的十次滚动往返。修改前 3 个进程的主进程 Private Bytes 净增分别为 56.1、80.0、50.2 MiB，均越过 50 MiB 门限。其中一次十次采样均为 7 个已挂载批次、6 个 WebEngine 子进程，Private Bytes 继续增长。另一次带 tracemalloc 的回放净增 5.1 MiB，静置 10 秒后与起点相差 0.3 MiB，该回放中的 Python 分配增长主要来自新生成的网页模板。按相同测试顺序可得到不同的增长曲线。

网页脚本正常从临时文件加载。现在模板只保留页面、回退所需的 UTF-8 脚本和插入位置，加载失败时才重建内联页。对同一份 352,151 字符的真实模板比较，两版模板对象直接持有的字符串和 bytes 合计为 1,789,547 和 685,629 字节，减少 61.7%。删除外部脚本后重建的完整 HTML 逐字符相同。20 项控件测试和 4 项真实窗口的简洁模式混合流式输出、脚本加载回放通过。

改后按原顺序在三个独立进程复测十次滚动往返，主进程净增为 15.0、7.3、40.9 MiB，均低于既有 50 MiB 门限。其中第三次在已挂载批次与子进程数均未变时，单次采样增长 31.0 MiB。模板数据的实测节省只适用于每份模板，全进程跨次差异仍需定位。

### 2026-11-29 · 滚动采样期间的模型目录同步

上节第三次滚动回放中，单次增长 31.0 MiB 的采样间隔是 12:54:04.859 至 12:54:05.880。此间后台于 12:54:05.301 收到 models.dev 镜像响应，随后完成服务商注册。为分离这段开销，用项目配置的官方备用源取得 6,899,649 字节、10,130 个模型条目的快照；镜像复取超时，故此次回放无法逐字复现先前镜像响应。

过去 HTTP 响应会展开成整个目录的 Python 对象，再选择插件启用的服务商。现在用标准库逐项解码，每个未选服务商的对象在继续读取下一项前释放。插件注册表决定本次同步的映射，同一份映射用于筛选、别名和按服务商分区的能力索引。窗口外的六个交错独立进程对照中，旧路径耗时 74.4、73.7、60.8 ms，新路径 53.5、54.9、53.4 ms。相对读入字节后的进程峰值私有提交量增量，旧路径 40.60–40.66 MiB，新路径三次均为 19.78 MiB。三类输出索引逐次摘要一致，覆盖 299 个去重模型、8 个服务商分区和共享分区的服务商别名。

四个硬件 WebView 测试进程先在 20 轮历史中恢复顶部正文，再保持读点和输入静止，放行同一份目录的后台刷新。按旧、新、新、旧顺序，相对放行前的主进程 Private Bytes，三秒后分别增加 35.4、11.2、9.9、33.8 MiB，四次消息可见下标均保持 0–2。可确认模型同步本身能产生同量级的增长；此前不同进程里其余内存波动需分别定位。

模型同步、缓存、服务商和上下文预热回归共 137 项通过。最后在真实窗口以常规后台同步运行池生命周期、带图会话切换、十次滚动和 600 轮滑块拖动，4 项通过。该次十次往返由 815.6 增至 818.9 MiB（+3.3 MiB）。

### 2026-11-29 · 长历史首屏、滑块连续拖动与思考预览

Windows 硬件 WebView，600 轮、1,200 条消息。打开会话和从另一会话切回中段时，各自的消息分组由两遍减为一遍。默认隐藏的旧时间线从构建 600 个节点变为零个，右侧问题刻度继续显示。同步显示方法首次打开和切回的单次样本分别从 38.05、20.01 ms 变为 31.17、15.09 ms。该计时不含后续网页首绘。独立暖分组各取九次中位数，在每条回复含 240、12,000、120,000 个字符时，旧版为 1.029、7.067、52.790 ms，新版为 0.279、0.819、6.026 ms。

左键拖右侧滑块，底部到中段、中段到顶部各发送 32 次移动。两段滑块在轨道内部的中心与指针最大偏差均为 0 逻辑像素，鼠标事件同步处理耗时中位数分别为 1.11、0.96 ms。停在中段后切走再返回，首张可见消息恢复至切走前的像素偏移；拖到顶部后第一轮正文成功渲染。

新增可复跑的窗口合成采样，在 600 轮历史中以 120 Hz 投递 960 次移动，每 1.6 秒拖过全程，五趟累计滚动约 168 万逻辑像素。末次输入排队 P50/P95/P99/最大值为 4.99/6.04/6.73/52.27 ms，正文变化帧间隔为 8.33/8.33/8.33/58.33 ms，超过 33.4 ms 一次。另两次快速往返的帧间隔峰值为 25.00、8.34 ms。单向缓慢拖动的探针另录得 100、108.33 ms 的正文变化间隔，其中一段到达滑块端点后继续向外发送坐标。合成采样只计正文像素有变化的帧，静止时长和实际输入卡顿需分别核查。

72 轮会话点击中段问题后，一次回放中增加上方控件高度后偏移 165 px。诊断回放观察到异步布局多次移动目标，然后零延迟定时器才移动滚动条。单独将目标移动 24 px 可以稳定复现这拍偏移。现在在目标 Move 事件内补正位置，布局改变滚动上界后再复核。末版测试保留 2 px 容差，并要求单独移动目标后立即成立。

简洁 WebView 的通用正文颜色规则曾盖过工具组标题和内联思考预览，导致内联思考与独立 reasoning 流的计算颜色不同。现在正文和流式正文使用主文字色，思考与工具组使用各自的主题色。旧版简洁 WebView 在强制关闭分块渲染时使用独立工具栏，当前默认分组模式使用正文中的分组按钮。旧工具栏底部定位的两个几何用例仍有差异。尝试在流式开始时将其移到底部后，展开状态的截图中标题仍偶尔消失，折叠状态也有超过 2 px 的抖动，未采用该实现。

### 2026-11-29 · 拖动滑块期间的模型目录刷新

把 Windows 硬件 WebView 的 600 轮滑块回放、后台模型目录解析和 Python GC 放在同一时间线上。一次普通启动回放出现 50 ms 长帧，期间有多次 GC。随后在独立测试进程的第 450 次鼠标移动时放行同一份 6,899,649 字节官方目录。服务商尚未初始化的一次旧版回放中，能分别观察到后台插件源码 AST 解析和未选服务商 JSON 解码造成的停顿。

模型同步现在用 msgspec 的 Raw 类型读取顶层条目的范围，只为启用的服务商展开值。未选条目的 UTF-8 仍按块验证，错误响应仍走备用源。带 BOM、UTF-16/32 和标准库支持的特殊数值等旧输入沿用原解码路径。六个指定服务商的独立进程回放按旧、新、新、旧执行，展开结果摘要一致。含首次导入的解码耗时为 37.80、18.31、16.92、40.51 ms；相对输入已读入时的进程峰值私有提交量增量为 19.78、2.45、2.77、19.77 MiB。本次新路径执行后的私有提交量净增 2.49–2.80 MiB，旧路径为 1.02 MiB，峰值与常驻口径分列。

在四个真实窗口进程中先加载服务商注册表，再按旧、新、新、旧顺序在相同拖动位置放行目录。目录解析至能力索引完成分别用时 58.00、19.76、22.23、62.02 ms，四次均得到 299 个模型。八秒拖动期间输入排队峰值为 54.06、12.34、10.73、54.48 ms；正文变化帧间隔峰值分别为 58.33、16.67、16.67、75.00 ms。旧版两次长帧均与目录解析重合。冷注册表的原型回放仍有 41.67 ms 长帧，慢帧与服务商插件首次 AST 检查重合。末版另一次冷注册表回放最长帧 25.00 ms，两个耗时最多的模块检查分别为 buddy_auth.py 10.87 ms、codebuddy.py 10.18 ms。当前样本不能说明其他硬件、其他后台任务下的长帧均已消除。

同一滑块回放以前触发 960 次分栏角点扫描，累计 13.34 ms。当原生滚动条实际覆盖横纵分栏交点时，旧版左键按下会启动分栏拖动，滑块的 isSliderDown 为假。修正后由滚动条接收按下及移动，回放中角点扫描为零；分栏交点周围的留白仍支持双轴拖动。模型目录、服务商分区和分栏交互共 75 项回归通过，首屏、长历史定位和简洁分组滚动的 11 项真实窗口用例通过。

### 2026-11-29 · 服务商首次加载时的源码检查与编译

服务商和运行时组件首次加载时，现将刚检查过的语法树交给编译器，编译后即释放。注册函数与模块写入的检查合并为一次完整遍历。内存及磁盘缓存仅存源码检查结果，下次加载仍按当前环境判断并用当前源码编译。对仓库 26 个服务商和运行时组件源文件逐一比较，编译所得代码对象、嵌套函数的异常表和行号表相同。

独立进程内对 13 个内置服务商目录文件测量首次解析、检查和有入口模块的编译，七次取中位数，按旧、新、新、旧分组，耗时为 44.46、35.82、36.28、47.65 ms。该项只测解析、检查及编译，不含模块执行、注册和窗口绘制。

Windows 硬件 WebView、600 轮，八秒滑块往返，第 450 次移动时放行同一模型目录。四个隔离进程从空服务商注册表和空检查缓存开始。按旧、新、新、旧顺序，CodeBuddy 的编译分别占 7.92、4.07、4.46、7.53 ms；认证辅助文件只有源码检查，无注册入口，其检查耗时为 9.86、8.47、8.45、10.50 ms。窗口合成最长帧分别为 25.00、25.00、33.33、25.00 ms，输入最长排队分别为 21.56、19.17、23.95、20.03 ms。样本支持首次编译耗时下降，尚未测出稳定的拖动帧间隔改善。

源码检查、服务商注册表、热重载、运行时组件与插件冒烟测试共 55 项通过。更新两处旧测试：组件重载从实际的 PluginHostService 进入；缓存隔离在强制落盘前后检查工作区文件的时间戳与内容，已有缓存也可复测。

### 2026-11-29 · 长历史滑块松手后的阅读位置与正文

Windows 硬件 WebView、600 轮合成会话，左键拖右侧滑块到中段。旧版松手时视口上沿在批次 602 内 33 px，卡片重建后首次采到其顶部在视口内 +83 px，随后到 +200 px，约 773 ms 才回到 −33 px。另一次追踪显示占位按字典插入顺序从视口下方开始重建，先给下方回复建起阅读锚点。即便改为从上往下恢复，屏外卡异步落高也可能在松手与重建之间改变布局。现在松手当拍保存批次和偏移，下一拍先还原该位置。上沿恰落在间距时保留下一条消息与上沿的距离，新滚动输入取消待恢复的位置。

起始回复已排版时，对同一手势按关闭、开启、开启、关闭远端网页复用在四个独立进程回放。松手至首次读到中段回复 DOM 正文分别为 477.3、221.6、219.0、624.8 ms。复用开启的两次中段采样均取池 3 次、命中 3 次，落点卡从出现到约 1.3 s 的采样均保持在目标位置。复用走既有等高回收和 WebViewPool，只借保留区外已落高的历史回复。刚打开会话时原位置的页面可能尚未就绪，冷页面实测仍可超过 1 s。该时间取自合成正文首次可读的 DOM 回调，不是桌面合成帧时间。

真实窗口另以 120 Hz 回放 960 次滑块输入，600 轮总位移 1,776,466 px，输入排队 p95 为 6.33 ms，最大 11.33 ms。新增开场尚在排版与开场已排版两种回归，检查卡片重建中途的位置，并等候回复排版落定。历史管理页另修复一处独立的 1 px 偏移：选中项标题变粗后 Windows 字体行高从 20 变 19 px，列表滚动上界随之收缩；两种字重现在共用同一最小行高。

### 2026-11-29 · 滑块松手后摘录与网页正文的交接

Windows 硬件 WebView，临时数据目录生成 600 轮会话，左键模拟拖动右侧滑块，分别在中段和第 1 轮松手。进入中段后先切换到 8 轮短会话再切回，覆盖 WebView 池中仍有上一会话合成帧的情况。为测量等待正文的交接，本组回放关闭跨保留区借页，正常使用仍可借页。Windows Graphics Capture 仅采集测试窗口 HWND，以卡片正文左上角最多 320 × 110 逻辑像素为采样区，采样位置按窗口尺寸转换为捕获图像坐标。每次松手后采约 1.3 秒，亮度与中值相差超过 70 的像素少于 15 个计作近空帧。此计数只覆盖采样区建立之后、系统实际交付的帧。

对照进程恢复历史卡淡入并关闭摘录。按对照、修复、修复、修复、对照的顺序启动五个独立进程。两次对照在中段分别有 8/46、7/40 张近空帧，顶部 8/50、3/54 张。修复后三次中段为 0/20、0/18、0/19，顶部为 0/26、0/27、0/27。修复后首次采到可读摘录在松手后 41–52 ms，首次采到最终正文在中段为 143–159 ms、顶部为 84–109 ms。中段的视口上沿在这三次采样中均保持在原消息内 98 px 处。上述时间是这个合成样本的窗口帧时间，会随硬件与桌面负载变化。

仅等待网页 DOM 更新时，曾在截图中同时看到目标第 1 轮摘录和旧第 8 轮正文。透明 WebEngine 的合成子控件带有 `WA_AlwaysStackOnTop`，会盖过普通 Qt 摘录。现在重建历史卡跳过淡入，沿用拖动时的摘录及正文配置字体，在摘录显示期间暂时撤下该合成标志。网页写入内容并报告高度后，跨后续动画帧恢复原合成顺序。原生摘录随首个正文帧交接，页面归还复用池也清理摘录；旧页面的迟到通知不能移除新页面的摘录。本组逐帧测量使用静态主题，壁纸主题背景未做逐像素对照。

最终回归覆盖 174 个相关组件用例、3 个真实 WebView 重建用例、硬件和软件 WebView 各 12 个历史首屏与简洁折叠用例，以及旧版渲染管线的超长回复回收用例。另在硬件 WebView 独立回放 960 次滑块输入，输入排队 p95 为 0.61 ms、最大 8.54 ms，正文变化帧间隔最大 16.67 ms。录制和复测入口在内置 drifox-dev 技能的《真实窗口调试、录制与回放》。

### 2026-11-29 · 长会话往返拖动的摘录缓存

Windows 硬件 WebView，从 `tests/ui/test_scroll_frame_pacing.py::test_history_scroll_frame_pacing[thumb]` 回放 960 次输入。600 轮与 6,000 轮分进程测，中途停下来后原实现分别保留 526、564 条经过的消息摘录。各占位原先各有一个字典。现在同一聊天区的占位共享最近 64 条摘录，行号和占位标识共同作为键；旧条目用原消息重新提取，最后一个占位释放时缓存也释放。两种会话静置 1.2 s 后都只剩 64 条。

另在已构造数据和占位后启用 tracemalloc，逐条读取 10,000 条带 Markdown 标题的中文回复，读取结束后做 GC。旧、新、新、旧测得仍存活的 Python 分配依次为 10,894、81、81、10,894 KiB。该数字仅计提取阶段的 Python 分配；真实 6,000 轮回放静置时仍有 5 个 WebEngine 子进程，RSS 合计约 291 MiB，其中包含相邻回复的预加载。

回看已淘汰条目时需要重新清洗原文。清洗器在没有对应语法标记时跳过整段正则扫描，表格竖线与末尾的空白折叠共用一次处理。对回放中的 Markdown 回复清洗 5,000 次，同进程交错测得旧 96.7/101.3 ms、新 52.6/51.4 ms；另以含表格、协议块、行内代码、围栏及 Unicode 空白的 20,000 个组合与旧实现逐项比较，输出一致。清洗优化后的两次 6,000 轮真实窗口回放的输入排队 p95 为 6.94/1.80 ms，正文变化帧最大间隔均为 16.67 ms。重复远距离跨越时，较小缓存会多做清洗，这些窗口数据未证明拖动延迟下降。

同轮硬件 UI 混合回归曾采到按住滑块时鼠标与滑块中心相差 9 px。另用 600 轮会话确定性验证范围变化：拖到 409 px 时，让屏外一条长回复临时增高 12,000 px，旧路径把滑块中心挪到 394 px。现在左键按住长历史滑块期间，滚动范围变化时将拖动位置换算到新范围；松开后沿用消息级阅读锚点。两段真实拖动分别在 409 和 144 px 注入增高，修复后滑块中心仍分别为 409 和 144 px。新增真实窗口用例覆盖增高后再收缩，同一指针位置的容差为 3 px。硬件、软件 WebView 各 13 项 UI 回归及 71 项相关组件用例通过。加入滑块位置修复后再次回放 6,000 轮，960 次输入的排队 p95 为 4.39 ms，正文变化帧间隔 p95 为 8.33 ms、最大 25.00 ms。

### 2026-11-29 · 快速切页与历史回复归还复用池

Windows 硬件 WebView、600 轮合成历史会话。在真实回复上连续隐藏与显示 12 次，最后保持隐藏。以最后一次隐藏为零点，旧版的 13 次冻结检查落在 75 至 1,200 ms，页面首次检查就进入 Frozen。每个页面现在复用一个可取消的单发计时器，显示时取消上一次隐藏的计时。相同手势只在 1,201 ms 触发一次，显示后页面回到 Active。流式期间隐藏卡片继续使用既有的流式逻辑。

让一条屏外历史回复通过正常卸载入口归还 WebViewPool，停留 4 秒。旧版在空白页面上执行一次几何轮询，将空白边界标为有效，同时停止轮询。现在池内轮询为 0 次，几何保持未知。原页面被同一批次重新取用后，再次测得正文视口高度 341 px，旧的卡内阅读与滚轮点击状态已清除。上个使用周期尚未返回的异步查询也会被丢弃。本次测量验证了定时器次数、页面状态及滚动边界，未量出整机空闲 CPU 的降幅。

97 项相关组件测试通过，覆盖快速隐藏、池中空页、迟到回调、流式补渲、骨架重载与页面回收。历史首屏与简洁思考折叠的 13 项真实窗口用例在硬件与软件 WebView 各通过一遍。另按 drifox-dev 手册录制 600 轮开场拖动，捕获两次按下和松手，转码得到 74 帧、4.093 秒的 MP4。

### 2026-11-29 · 从历史面板冷打开与连续点选

Windows 默认 WebView，真实窗口载入 6,000 轮合成历史。旧打开链在后台回包时要求目标会话 ID 等于窗口的当前会话 ID，而切换正要在回包后发生。强制内存未命中后，1.8 s 时仍显示原会话。默认 SQLite 插件也没有该链尝试调用的分批读取方法。现在通过历史管理器在后台取完整记录、合并工具附加字段并整理显示数据，再把结果交给主线程。只有最近一次选择可以应用结果。快速点击两个历史条目时，延迟返回的第一条无法覆盖第二条。轻量记录的压缩状态与摘要缓存也从完整记录恢复。

缓存已命中且少于 2,000 条消息时仍同步打开。较长记录在后台完成规范化、消息分组和问题预览准备，卡片构造和显示仍在 Qt 主线程进行。在 6,000 轮纯文本会话上，按同步、后台、后台、同步四个独立进程回放同一缓存命中入口。点击处理返回分别为 115.61、0.48、0.30、153.48 ms；等到目标会话实际切入分别为 115.62、128.28、110.05、153.51 ms。用 4 ms Qt 定时器从点选采到首屏加载队列清空后，最长回调间隔分别为 115.91、101.60、116.28、153.78 ms。此口径包含 Python 事件泵调度，不等于桌面帧间隔。点选可以提前返回，打开期间仍可能有约百毫秒停顿。

另一轮从 SQLite 冷读 1,200 轮带工具的合成会话（3,600 条消息）。首条工具参数与旧思考正文在当前会话中完整恢复。点击处理返回 0.68 ms，观察到目标会话切入为 69.41 ms，采样期间最长 GUI 回调间隔 62.83 ms。冷读须等待完整正文及工具附加字段才能切入，实际时间随数据量与磁盘变化。复用用例见 `tests/ui/test_history_first_paint.py::test_cold_history_switch_keeps_last_selection`，分别覆盖冷→冷与冷→缓存。73 项相关组件用例通过，硬件和软件 WebView 各运行 15 项历史首屏和简洁折叠用例。

### 2026-11-29 · 12,000 条消息的拖动范围与首屏

Windows 硬件 WebView，6,000 轮纯文本问答。旧版打开历史时创建 140 个屏外占位控件，两次分别耗时 37.7、40.9 ms。按最多 2,048 个批次分段后，同一数据只需 6 个控件。长控件按重绘区域的局部坐标绘制。用相同内容与对比色在真实滚动区抽取九处截图，最远超过 290 万像素，两种分段的可见区域逐像素一致。组件守卫还在距起点约 32 万像素处比较同一摘录，要求参考画面确有文字。

后台从同一规范化消息快照产生展示批次、问题预览和每张回复所属整轮的工具调用 ID。隐藏团队邮件分开的回复仍共享该轮 ID。前台校验会话对象、消息版本、条数、批次数组及卡片归属，编辑或失配后从消息源重新定位。在纯文本样本里，更新卡片差异统计时重复扫描整段历史的次数降到 0。显示聊天期间，已移出布局并隐藏的欢迎卡延后收集最近会话，两次通知合并到下次显示时的一次刷新。原本耗时 13.8–14.9 ms 的通知在三次完整复跑中都低于计时日志的 0.05 ms 舍入界限。

两次基线的主线程应用历史耗时为 84.6、89.7 ms。改完后，三次独立复跑依次为 33.6、35.5、34.4 ms，其中建立拖动范围为 1.7、1.8、1.7 ms。打开期间按 4 ms 定时器采到的最长 GUI 回调间隔依次为 81.04、83.78、62.90 ms，基线为 130.2、152.7 ms。它包含事件泵和排版调度，不能替代 Windows 合成帧测量。

另用 WGC 对已经打开的 6,000 轮会话回放 960 次输入。左键按住右侧滑块连续拖五趟，累计位移 16,724,416 px。输入排队 p50/p95/p99/最大为 1.04/2.65/3.55/4.90 ms，正文变化帧 942/942，变化帧间隔四个分位数均为 8.33 ms。复测入口为 `tests/ui/test_scroll_frame_pacing.py::test_history_scroll_frame_pacing[thumb-6000]`，详细步骤在 drifox-dev 的真实窗口调试手册。用该固定节点独立复测，位移与变化帧数相同，输入排队 p95 为 6.24 ms，正文变化帧间隔 p95 为 8.33 ms、最大 16.67 ms，两次超过 33.4 ms 的间隔均为 0。

详细计时探针曾三次在输出指标后发生原生访问异常，均排除出通过样本。两份完整日志指向关闭窗口后 pytest 释放夹具引用的阶段。显式在 QApplication、共享 profile 存活期间销毁顶层窗口并处理延迟删除事件，临时对照四次、更新夹具后三次均正常退出。单凭 Python 栈无法确认损坏的原生对象。双标签页欢迎页基准现先注入最近会话再等待 WebView，独立验证回收、恢复及点击均通过。更新夹具后，历史首屏与简洁折叠真实窗口回归在硬件和软件 WebView 上各通过 16 项。相关组件集 111 项通过，6 项失败；在修改前的 `6afb4d129` 上用相同测试复现这六项会话保存与欢迎页旧桩失败。

### 2026-11-29 · 问题预览的标题与书签索引

Windows 默认 WebView 的聊天区左侧有问题刻度。构建 6,000 行刻度时，沿用消息已有的文本引用，用户第一次预览该问才折叠空白并截取 180 字符的标题。多模态消息转出的临时文本最多保留 181 字符，书签仍按完整文本、时间戳和重复次数生成。没有书签的会话直接清空标记行，重绘同一帧时只计算一次当前阅读位置所属刻度。

在同一 Python 进程用旧、新、新、旧顺序比较。每组计时 7 次取中位数，另在构造消息后单独启用 tracemalloc，回收后读取导航行仍持有的 Python 分配。6,000 个短问题的准备时间依次为 12.40、9.75、9.49、11.20 ms，存活分配从 2,089 降到 1,388 KiB。每问再追加 80 段带换行和制表符的文本后，准备时间为 47.36、36.95、38.15、42.64 ms，存活分配从 3,366 降到 1,388 KiB。两组均逐行核对旧、新版本的 6,000 个标题、书签 ID 与正文摘录，完全一致。这些内存数字只计导航新增的 Python 分配。

硬件和软件 WebView 各启动一次 6,000 轮真实窗口，用键盘展开导航并到达最后一问，核对可访问标题与可见正文，再用鼠标添加和移除书签并收起。两次均通过。打开期间的最长 GUI 定时器间隔分别为 63.97、68.79 ms。另有 27 项导航、跳转与历史加载组件测试通过。独立剖析显示同一 12,000 条历史在恢复与展示准备之间仍执行 24,000 次消息规范化。

### 2026-11-29 · 历史恢复复用已规范消息

后台从完整历史记录构造 ChatSession 后，直接用刚恢复的规范消息建展示索引。窗口真正构造卡片时才为该批次复制可变数据。会话保存、尚未建卡的批次及其他卡片不会看到插件对该卡片数据的修改。既有同步打开与活动会话的分组路径沿用原有行为。Windows 硬件 WebView，6,000 轮真实窗口加载剖析中，normalize_message 的调用由 24,000 降到 12,000，全部 12,000 条消息成功加载。另起两个无剖析进程，点选返回 0.37/0.52 ms，观察到目标会话切入为 134.13/135.48 ms，4 ms GUI 定时器最长间隔 69.76/73.17 ms。

在会话刚恢复、还未建卡时单测展示数据准备。旧、新、新、旧交错，每组计时七次取中位数，另用 tracemalloc 测准备阶段的存活 Python 分配。6,000 轮纯文本分别为 31.84、11.72、11.68、28.85 ms，存活分配从 5,022 降到 2,372 KiB。1,200 轮带工具调用、结果、思考和参数的会话为 10.17、4.78、4.15、8.52 ms，存活分配从约 2,172 降到 646 KiB。此口径不含后续可见卡片的私有副本和 WebEngine 子进程。

测试插件在真实窗口建卡过程中改写嵌套工具参数和思考字段，当前会话及展示索引均保持原文。硬件、软件 WebView 各通过 17 项历史首屏与简洁折叠回归，另有 73 项组件用例通过。收窄复制范围后再次通过插件隔离和长回复回收两项硬件窗口回归。一次较早的组合测试只输出三个进度点后以非零状态退出，未计入通过样本；保留完整日志的独立复跑三项均通过。另按固定 6,000 轮滑块节点回放，输入排队 p95 为 1.67 ms，正文变化帧间隔最大 8.34 ms，该节点从已打开会话开始。

巨型结构化工具参数仍有单卡复制成本。独立测量一条工具消息的参数含 50,000 个两字段字典，七次 deepcopy 中位数为 37.49 ms。这是复制操作耗时，尚未在同等负载的真实窗口测出对应帧间隔。

### 2026-11-29 · 巨型工具参数的冷打开与预览

Windows 硬件 WebView，6 轮历史的末条工具调用包含 50,000 条两字段记录，持久化后强制 SQLite 冷读。旧版一次完整回放的数据库读取为 9.08 ms，建卡复制为 34.34 ms，4 ms GUI 定时器最长回调间隔为 133.79 ms。当前恢复线程识别无共享引用的原生 JSON 容器，卡片在需要它时取得独立副本。共享子对象、自定义类型、已编辑或失配的批次沿用 deepcopy。更新后的独立窗口回放中数据库读取为 8.70 ms，大卡复制为 7.25 ms。嵌套预览保留 1,933 项，插件可读取全部 50,000 项。组件测试另外核对大整数、共享引用和自定义容器。

固定预览预算 256 字符，把首项嵌套数组从 500 条增至 1,000、2,000 条。旧截断实现耗时依次为 57.85、241.79、944.28 ms，三个结果均无法解析。改为在预算内查找合法闭合点后，耗时约 0.015–0.020 ms，样本保留 28 项，可重新解析。修改覆盖展示字符串的生成，原始消息仍保存完整参数。

独立 WGC 冷打开采样中，观察到目标会话切入用时 245.59 ms，GUI 回调最长间隔 125.16 ms。捕获 15 帧，其中正文变化 4 次，变化之间最大间隔 158.34 ms。该窗口包含静止时段；这组数据只说明已观测到的正文变化时刻。插件隔离复现节点为 `tests/ui/test_history_first_paint.py::test_history_plugin_receives_detached_card_messages`。同等负载的冷打开仍有超过 100 ms 的 GUI 回调间隔。

### 2026-11-29 · 长历史滑块在握住期间重排

600 轮文本历史，先前软件 WebView 实窗组合用例曾在屏外卡片增长后测到滑块偏离 15 个逻辑像素，附加信号追踪的复跑没有重现那一次写值顺序。进一步固定偏心握点、在按住期间将窗口增高 80 像素，旧版复现 60 像素偏移。旧逻辑只维持滚动值占范围的比例，轨道的像素行程已变化。现在在重排时使用最后一次鼠标事件的屏幕坐标、按下时的位置及当前 Qt 样式计算的轨道几何校准。还修复了 qfluentwidgets 滑块没有 actionTriggered 信号导致原生条输入接线未能标记完成的问题。用例从偏心握点拖至四分之三处，经历卡片增长、收缩和轨道增高，全程使用 3 像素容差。

卡片收回时，组合测试再次捕获 15 像素偏差。回归用例随后明确投递增长阶段的旧滚动值；用户静止时维持刚校准的值，下次移动或松手就解除。硬件和软件 WebView 各通过 17 项历史与折叠测试，再独立通过包括下一次移动的握点用例。两组组件检查分别通过 52 项和 23 项。工具徽标检查用 CSS 类定位实际文本，兼容已有的内联颜色样式。随机生成 4,000 个 JSON 树，对 22,809 个不同树与预算组合验证预览长度、可解析性和顶层类型。

在已打开的 6,000 轮会话上，硬件 WebView 五趟拖动的 960 次输入排队 p50/p95/p99/最大值为 0.39/0.98/7.69/9.27 ms。WGC 的 943 帧中有 941 帧正文变化，变化间隔 p50/p95/p99/最大值为 8.33/8.33/8.34/16.67 ms。该样本中没有超过 33.4 ms 的间隔。

### 2026-11-29 · 巨型工具卡挂载成本与首次可读时间

同一份 6 轮 SQLite 冷历史，末条工具携带 50,000 条两字段记录。真实窗口探针发现建卡和首次挂载分别清理一次全量参数，耗时 25.83、20.85 ms。挂载现在直接使用卡片已经拥有的规范块；外部传入的新内容仍走规范化。懒卡等 viewer 挂载后才生成 Markdown。参数预览优先显示短字符串，仅在多个非字符串字段之间比较字符串表示的长度，常见的单一 payload 或 path 加 payload 都省去整棵树的 Python 字符串转换。

单测已建好的 50,000 条工具块挂载环节，旧、新、新、旧，每组七次取中位数。仅切换旧版与新版 set_content，二者使用同一当前 Markdown 实现、同一规范块和模拟 viewer。耗时 22.57、4.23、4.08、26.27 ms，tracemalloc 增量存活分配旧版 9,524 KiB，新版 106 KiB，峰值分别为 18,926 和 9,529 KiB。窗口下实测，单字段参数的 Markdown 生成从 13.6–15.6 ms 降到 4.5–6.0 ms，展示预览两版均保留 1,933 条，卡片可读取全部 50,000 条。独立 WGC 冷打开记录 20 帧、4 次正文变化，最长 GUI 回调间隔 69.03 ms。

另用四个独立硬件 WebView 进程，在同一工作区交错切换到基线 c511f2771 的两个函数和当前实现。点击到会话切入为 198.65、181.02、172.20、217.50 ms，4 ms GUI 定时器最长间隔为 106.99、74.99、74.26、105.86 ms。目标正文的 DOM 文本矩形进入视口且加载遮罩已撤下，观察时间分别为 1,423.73、1,600.58、1,296.79、1,488.47 ms；本次改动未测出首次可读时间稳定下降。一次独立分段测量中，页面 JS 就绪在 529 ms，正文已进入视口在 827 ms，撤下遮罩后首次观测到正文在 1,345 ms。其间还存在屏外卡片落高。DOM 探针只测到可见几何，桌面合成另行录制。

历史首屏与思考折叠的 17 项实窗回归在硬件和软件 WebView 各通过一次。85 项相关组件测试中 70 项通过；另 15 项在修改前的 c511f2771 临时基线运行中也失败，涉及 13 项历史源码结构断言与 2 项流式调度测试。新增回归覆盖插件参数隔离后的挂载、延后生成 Markdown，以及 path 加大参数的字段顺序。

### 2026-11-29 · 历史首屏撤罩与屏外重排

Windows 默认 WebView，6 轮 SQLite 冷历史，末条工具含 50,000 条记录。初版只在屏内末条已就绪、连续两次几何稳定时提前撤罩。随后两次回放中，屏外卡片落高让目标卡短暂移动 59、25 个逻辑像素。跟踪真实 Resize 事件时，目标卡与其最小尺寸提示都是 443 px，viewer 仍为 347 px；旧容器高 3,350 px，所需最小高度已达 3,583 px。Qt 先按旧容器将卡片排成 384 px，随后才按新尺寸恢复。只增加贴底回调不能消除这两个布局阶段之间的挤压。

默认聊天列在分配子卡几何之前检查最小高度。空间不足时同步让可调整大小的 QScrollArea 更新容器，再分配实际矩形。首屏只有在真实消息卡连续占满尾屏、目标末卡已落地、Qt 滚动值与实际内容严格贴底、连续两次采样屏幕坐标一致时才提前撤罩。恢复书签、拖住滑块、自定义布局和仍有屏内占位时沿用等待判据。硬件与软件后端分别两个独立进程，在未录制的冷打开用例中核对最后一条回复，揭罩后的 50 次位置与高度采样均未发生变化。17 项历史首屏及折叠实窗用例在两种后端各通过一次，71 项相关组件用例通过。

对同一可见窗口用 WGC 验证像素。取末条回复中唯一文字的 DOM Range，将其映射到 HWND 捕获帧，用稳定帧的 230 × 20 px 文本区域在前后各 90 px 内做灰度模板匹配，匹配阈值 0.94。三次当前版本录制中，文字首次匹配在点击后 518、427、484 ms，首次匹配后的 32、11、11 张捕获帧内均可找到同一行，纵向位移 0 px。两次还原旧布局与原撤罩判据的对照中，Qt 撤罩用时 982、934 ms，桌面文字已在 522、496 ms 被捕获。当前三个样本的 Qt 撤罩用时 517、406、474 ms。由此修正上一节口径：DOM 矩形出现且 Qt 遮罩撤下，代表应用状态；在这台机器上，旧遮罩仍标为可见时已能捕获网页文字，撤罩提前的时长不能算作桌面正文提速。

另跑 6,000 轮硬件 WebView 滑块回放，960 次输入排队 p95 为 6.12 ms，最大 8.69 ms。942 张正文变化帧的间隔最大 8.34 ms。这个样本与此前样本的输入排队数值有波动。

## 2026-11-29 · 长历史短拖与屏外 WebView 预建

Windows 硬件 WebView，1120 × 760 窗口，SQLite 冷开 600 轮富文本问答。在末屏静置 2.8 秒，5 次采样取中位数，再按住滚动条滑块上移 2 个逻辑像素。本机落点是批次 1195，末条回复为 1199。原策略提前排好 1195、1197、1199 三张网页，WebEngine 子进程 RSS 合计约 230 MiB。只恢复可见占位的实验少建 1195，合计约 163 MiB，松手到目标回复 JS 和排版就绪从 0.14 ms 增至 175.72 ms。

当前版本恢复近邻预建，分别按视口上下各 1.5 屏估计批数，已有渲染页的淘汰保护取两侧较宽值。独立窗口样本短拖前 WebEngine RSS 合计 230.2 MiB（4 个进程），松手后 0.18 ms 的检查已找到排好版的第 1195 批。上述时间均为程序内检查。另用上方短回复、下方长回复的会话上拖 6 个逻辑像素，落点 1195，上下邻域分别为 5、2 批。新旧两次运行在该落点各有 5 张网页，子进程 RSS 为 373.0、373.3 MiB；这个样本没有显示总内存下降。短拖用例见 `tests/ui/test_history_first_paint.py::test_short_thumb_drag_into_prebuilt_history_reply`。

另一进程打开 6,000 轮回放五趟滑块拖动。960 次输入排队 p95 6.46 ms，最大 9.46 ms。WGC 捕获 943 帧，其中 939 帧正文区域变化，变化帧间隔 p95 8.33 ms，最大 16.67 ms。录制教程另外用 600 轮长拖生成 61 张 PNG 和 3.251 秒 MP4，并用动作表定位两次松手。手册与命令在 `plugins/system-skills/skills/drifox-dev/references/window-debugging.md`。

## 2026-11-29 · 长历史落点建卡时的 Qt 父控件切换

Windows 硬件 WebView，6,000 轮 SQLite 冷历史，1120 × 760 窗口。由底部按住滑块拖到轨道中段，落在批次 6023、6025。在主线程从松手前开始 cProfile，等视口内回复 JS 和高度落定，再泵事件 1.5 秒覆盖邻域恢复。最初两次定位里，11 次渲染数量核对合计约 1.1 ms；8 次卡片插入合计 19.45、24.08 ms，其中一轮更换 Qt 父控件花了 9 ms。

内置用户卡与助手卡直接由消息列持有，显式保存聊天宿主供滚轮和身份解析使用。用四个独立测试进程按旧、新、新、旧交错运行相同手势，旧组仅在进程内还原三个卡片创建与插入方法。每次均插入 8 张卡。两次旧组插入累计 22.19、23.60 ms，其中 `setParent` 分别为 10.10、11.66 ms；新组为 15.27、11.75 ms，均无该次重设父控件。每张插入平均值由约 2.86 ms 降至 1.69 ms。本实验记录的松手至网页排版就绪分别为旧组 182.05、187.87 ms，新组 195.53、179.60 ms，不能据此认定桌面正文提前出现。复现入口与 cProfile 区间示例见 `drifox-dev/references/window-debugging.md`。

未插桩的 6,000 轮 WGC 回放中，960 次输入排队 p95 为 4.29 ms，最大 23.80 ms。922 张正文变化帧的间隔 p95 为 8.33 ms，最大 33.33 ms。历史卡的用户、助手页脚均取得原宿主，卡片接收向上滚轮事件后外层滚动值均下降。简洁折叠用例从实际助手卡追加入口注入两段思考与正文，核对展开及收起过程中的标题位置。硬件和软件后端的 19 项历史与折叠测试各通过；软件组合首次在结束阶段发生 Windows 访问异常，独立复跑通过，用例改走正常卡片清理并等待延迟删除后整组再次通过。110 项相关组件回归在 Windows 平台配置下通过。

## 2026-11-29 · 长历史松手后的屏外计时与桌面正文

复核上一节松手后约 180 ms 的口径。该计时进程运行了完整 Qt 窗口，但夹具把窗口移到了屏幕之外。硬件 WebView、1120 × 760、6,000 轮、拖到中段，在目标批次 6023 分别记录内容提交、JS 高度回报与摘录撤下。屏外两次基线采到目标高度就绪分别为 188.4、162.5 ms。可见桌面的未录制基线中，内容在 14.2 ms 提交，29.2 ms 收到 345 px 高度回报，41.4 ms 观测到卡片高度落定，85.6 ms 收到网页的摘录交接通知。屏外结果仍可验证逻辑收敛，但不能当作用户实际看见正文的等待时间。2026 年 12 月起，pytest 在 Qt 离屏平台运行，正文可见性回归逐帧采样卡片自身的像素。

另以 WGC 捕获可见 HWND，取目标正文最终位置左上角 240 × 70 px，与稳定帧对齐比较（灰度相关 ≥0.97）。两次原交接路径首次匹配在松手后 121.8、167.0 ms，此后该区域均保持匹配。两次缩短一帧的 JS 实验首次匹配在 166.0、156.9 ms，均出现摘录已有文字、随后区域短暂为纯色、再出现排版正文的捕获帧。原路径亦能观测到这一局部现象。仅提前上报高度、额外发 Qt update、延迟撤下摘录均未同时证实提早显示及消除交接缺陷；延迟实验的一张截图还捕获了两层字。保留原交接时序。以上时间以窗口捕获回调到达为准，只代表该固定区域。

拖动中另复现了合并占位的首条消息只剩下半行区间时，文字已滚出视口、剩余区域整块空白的问题。现在按首条消息实际露出的上沿画摘录，与单条占位使用同一位置。在行高 200 px、向行内偏移 108 px 的回归里，原实现的目标区域没有文字像素，修复后近端与第 1600 行的摘录截图一致。进一步使用 WGC 核对小步滚动。只调整绘制位置时，Qt 抓图已能看到文字，但桌面沿用滚动前的像素，移动 48、108、135 px 后同一文字区域仍为纯色。最终实现由实际画过的占位监听滚动，只重绘新、旧上沿所在行的可见部分，离屏解除监听。在第 1600 行内依次移动至 16、48、108、135、119、108 px 的位置。旧版除首个位置残留部分字形以外，其余 5 次为纯色；新版 6 次桌面截图的 282 × 38 px 区域与行首文字样本相关系数均为 1.00。6,000 轮连续拖动的 960 次输入排队 p95 2.41 ms，WGC 采到 941 张正文变化帧，变化间隔最大 25.0 ms。

## 2026-11-29 · 600 轮可见 WebView 静置 CPU

Windows 硬件 WebView，1120 × 760，独立临时数据目录、SQLite 冷读、600 轮富文本问答。末条回复就绪后静置 3.5 秒，连续两段各 6.5 秒运行 Qt 事件循环，每段用进程 CPU 时间差计算占一逻辑核的百分比。单独启动硬件模式的两次样本，第一段主进程分别为 0.72%、0.48%，四个 WebEngine 子进程合计分别为 2.16%、2.88%。第二段主进程均为 0.24%，四个子进程在这段采样精度下均为 0.00%。两次空会话对照均为 0.00%。窗口对象树可见的活动 QTimer 周期为 15、30、45 秒。样本只覆盖无输入的合成正文，不能估算整机功耗或代表所有插件配置。本轮保留既有页面调度。复现节点 `tests/ui/test_history_idle_cpu.py::test_long_history_idle_cpu`，现可设置 `DRIFOX_HISTORY_IDLE_CPU=1` 采集离屏 CPU 样本。

## 2026-11-29 · 6,000 轮滑块松手时的摘录交接

Windows 可见窗口 1120 × 760，冷开 6,000 轮合成富文本。左键从底部拖至轨道中点，收集 HWND 的 WGC 帧。目标是批次 6023，裁最终可见正文左上角 240 × 70 px，以松手事件处理返回为零点。先查看整窗，确认目标摘录实际进入该区域之后再统计。旧版在 133.66 ms 仍能读到摘录，142.54、150.82 ms 两帧变成纯色，159.88 ms 出现排版正文。把整个松手后区间都算成闪白会计入上一条消息还在离开视口的画面。

现在正文提交时带上摘录的临时底色，恢复网页合成层后让摘录留在下面。页面再经过两个动画帧回调才撤下摘录、恢复原背景。复用骨架会清理样式，旧页面的回执按页面对象和摘录编号过滤。网页回调与桌面捕获分别计时。在完整结束的两次浅色硬件 WebView 回放中，首次匹配排版正文分别为 165.27、195.00 ms。浅色软件 WebView 为 123.14 ms，硬件 true-black 主题为 99.49 ms。四次摘录进场后均未再捕获到纯色帧，首张正文与稳定帧的字形相关系数均为 1.00。临时底色随后恢复，亮度会略变。效果是保持文字可读，无法据这些样本认定正文更早出现。另一次插桩录制在窗口清理之后以原生异常码退出，未计入上述样本；释放捕获资源后独立重跑正常结束。

无逐帧存图的 6,000 轮五趟拖动中，960 次输入的排队 p95 为 4.25 ms，最大 12.35 ms；942 张正文变化帧相邻间隔最大 16.67 ms。硬件和软件 WebView 的历史与简洁折叠窗口回归各 20 项通过。回收中断与透明背景恢复用例见 `tests/ui/test_history_first_paint.py::test_recycle_during_history_excerpt_handoff` 和 `::test_drag_back_into_recycled_tall_reply`。壁纸、视频背景及其他操作系统尚未做逐帧验证。


### 2026-11-29 · 动画 WebP 的局部重绘

Windows / Qt 5，使用「温暖营火」主题的 1600 × 900 动画 WebP。在 1120 × 700 的 Qt 窗口中铺满动画并叠放 48 个半透明文字标签。预热 5 帧后顺序回放 80 帧，按整幅、局部、局部、整幅顺序各运行一次。两种模式使用同一套解码和后台预缩放逻辑。耗时从主线程收到帧开始，计到本轮 Qt 绘制事件处理完毕。

| 指标 | 整幅重绘 | 局部重绘 |
| --- | ---: | ---: |
| 每帧平均背景绘制面积（逻辑像素） | 784,000 | 99,774 |
| 80 帧内标签绘制事件 | 3,840 | 726 |
| 每帧主线程耗时中位数（两次回放） | 4.73 / 5.87 ms | 0.61 / 0.61 ms |

解码线程随帧提供本帧与上一帧编码区域的并集，以覆盖 WebP 清除上一帧的操作。视图按实际裁切、居中位置和缩放采样范围换算更新矩形。循环首帧、漏帧恢复、平铺以及缺少可靠区域信息的素材走整幅重绘。背景和裁切图仍按原方式解码与预缩放。

另以 701 × 473 视图、1.25 倍显示缩放及 0.7 透明度回放「温暖营火」「治愈森林」（healing-forest）和 dancing-frogs，每个素材前 100 帧的局部重绘结果均与整幅绘制逐像素相同。三个素材分别有 99、11、99 帧具备局部更新范围，收益随素材变化区域而异。透明 WebP 回归还覆盖连续两次循环、跳过一帧后恢复、上下对齐裁切、等比居中和平铺。


### 2026-11-29 · 壁纸帧缓冲与主题音乐初始化

Windows Qt 5.15.2，三个 1600 × 900 的 WebP 主题各抽查 100 帧，解码器交付的 300 张图均独占像素缓冲。原路径每帧额外复制 5,760,000 字节，三次素材回放中复制操作的中位耗时为 0.60–0.61 ms。现在通过 QImage.isDetached() 判断是否仍与解码器共享数据，仅对共享缓冲做深拷贝。另将三个主题各自的首图和后续 100 帧对照独立解码器校验像素哈希，并在解码完成后重新检查每段保留的 5 张图，结果全部一致。

主题音乐控制器在第一条启用曲目进入播放列表时创建 QMediaPlayer 与 QMediaPlaylist。应用静音主题 100 次，旧版构造一个播放器和一个列表并发出 100 次空曲目信号，新版三项计数均为零。Qt 导入完成后，以四个独立进程按旧、新、新、旧顺序计时，控制器首次构造分别为 69.97、0.01、0.01、47.81 ms。首次真正启用音乐仍需初始化媒体后端。

使用四秒静音 WAV 检查本机实际播放状态。应用失焦时从全禁用歌单重新启用曲目，播放位置保持 0 ms，保留用户音量 13%。回焦后播放到 424 ms，再次失焦后位置保持 424 ms，恢复后推进到 603 ms。这组验证覆盖播放状态和进度，未测量音质或持续播放的 CPU 占用。

### 2026-12-09 · Servo 长消息滚动与工具折叠

消息卡片使用外层聊天滚动条，Servo 只绘制当前可见区域和附近的预绘区域。原实现切换区域时调用稳定截图接口，在字体、图片或其他资源尚未就绪时，该接口可以持续等待，期间新画面被丢弃、点击积压。现在持续接收实时帧，记录每帧在卡片上的位置，并在网页走过渲染周期后交付切换期间的输入。

回归测试使用 48,000 逻辑像素的消息卡片，保持页面处于等待截图状态，检查三处可见像素及实际鼠标命中，再在末尾追加工具详情并检查展开、收起后的高度。

窗口宽度变化时，正在输出的回复保持可见，并按聊天视口的宽度重新换行。卡片继续接收内容高度，拖动结束后再补测一次。回归用例在暂停追加文本的情况下，将卡片从 720 缩窄至 340 逻辑像素再放宽，核对两次正文和卡片的高度。

流式回复的内容缩短后，相同的 Servo 高度回报不再重启收缩计时。Qt 同一帧内收到先高后矮的测量时，会撤销已过期的批量提交或更新防抖目标。离屏回归在正文收缩后每 90 ms 重报相同尺寸，期间不追加文字、不调整窗口大小，同时核对正文和整张卡片。长消息在首屏和末屏直接折叠也分别核对滚动范围与绘制位置。

Servo 帧确认移到 QImage 完成像素复制之后。Qt 可能裁掉长卡片中不可见区域的 paintEvent；如果等绘制事件才释放共享缓冲，Servo 会停在该帧，卡片中部的正文可能残留旧画面。组件回归在不派发 paintEvent 的情况下确认像素已经复制且共享帧已确认释放。

### 2026-12-09 · Servo 网页配额与回看成本

聊天窗口从卡片实际持有的 Servo 视图数计算本窗与跨窗网页配额。用户气泡、原生 Markdown 回复和空欢迎页占零页，自定义正文内嵌的 Servo 视图逐个计数。在一个包含两条提问、一条原生回复和一条插件围栏回复的历史会话中，实际占用一页。旧计数读取卡片的懒加载完成标志，连三条纯 Qt 提问也会记成三页。视口之外的 Qt 卡片仍受虚拟滚动缓冲约束。

macOS arm64 上用锁文件构建 Servo 0.8 release 宿主。Qt 使用 offscreen 平台，依次新建 1、4、8 个 700×550 逻辑像素的 CodeWebViewer。各视图加载聊天骨架，结束流式态，再注入 90 段短文本。表中数值是一次测量的宿主 RSS 合计，包含进程间共享页的重复记账。主进程、独占内存、桌面合成帧率和滚动延迟需另行测量。

### 2026-12-10 · 分组折叠后的迟到高度

Servo 折叠分组后可能经普通内容高度通道迟到地回报折叠前的 `scrollHeight`，覆盖分组开合专用信号提交的短高度，使卡片底部留下大片空白。Qt 在完成态保留分组开合提交的高度，直到下一次明确开合或宽度重排。明显大于该高度（大于 4 倍且多出至少 32 px）的迟到测量会被忽略，流式期间仍允许真实内容增长。回归在 `tests/widgets/test_compact_height_commit_path.py::TestGroupHeightAuthority`，与流式高度噪声测试共 44 项通过。macOS UI 回归在窗口初始化时因缺失 `toggle_workbench_fullscreen` 方法而未进入用例，Windows 真窗复测待执行。

完成态插件分组在 DOM 搬移、隐藏过程块后统一等待两帧再提交权威高度。此前只有经过折叠动画的分组会走双帧复测，直接应用最终布局的聚焦总结模式可能只触发普通高度观察，读到 Servo 尚未更新的旧 `scrollHeight`。实现位于 `app/widgets/render/group_dom.py` 的 `_applyMessageGroups`。

| 设备缩放 | 1 张 | 4 张 | 8 张 | 8 张隐藏并暂停帧回读 |
| --- | ---: | ---: | ---: | ---: |
| 1× | 71 MiB | 304 MiB | 618 MiB | 625 MiB |
| 2× | 85 MiB | 357 MiB | 721 MiB | 725 MiB |

两个缩放档销毁视图后，8 个宿主均退出。隐藏时 DOM 和宿主仍在，短时暂停前后的 RSS 波动不足以推断内存回收量。当前单窗基准为 12 个网页名额，按 DPR 收缩，2× 时为 6。跨窗按 32 页预算分配并为各窗保底，空闲池按轻量和完整骨架各保留最多 2 张，默认自归还起最多 5 秒，可通过 `DRIFOX_WEBVIEW_POOL_IDLE_SECONDS` 调整。渲染配额用例和历史首屏用例覆盖真实网页与原生正文混排。120 卡回收基准使用未导航的视图验证配额收敛和占位替换。

### 2026-12-09 · 聊天卡片共享 Servo 宿主与 SVG 动效

macOS arm64、Qt offscreen、Servo release 宿主。每页加载同样的 400 × 160 正文，比较每页独立进程与同一聊天面板共享进程。记录加载完成后 500 ms 的宿主 RSS 合计，Python 主进程另计。

| 页数 | 独立宿主 | 共享宿主 |
| ---: | ---: | ---: |
| 1 | 71.2 MiB | 71.2 MiB |
| 4 | 286.5 MiB | 102.6 MiB |
| 8 | 572.3 MiB | 144.5 MiB |

共享宿主连续 12 轮冷启动，每轮加载 24 页，RSS 为 300.3–306.5 MiB。各轮完成四次逐页隐藏、恢复及 JavaScript 回调校验，关闭最后一页后宿主进程退出。macOS 共享模式单聊天面板基础配额由 12 页提高到 16 页，实际配额仍按屏幕缩放与跨窗预算计算。

流式用例分别在两条消息渲染路径将 SVG 的起始标签、样式、图内文字和结束标签分片，核对图完整前的正文与高度，以及完成后的图形和中文字形像素。32,000 字符、800 个分片重复三轮，Qt 主线程定时器间隔 p99 为 18.9–22.7 ms，三轮都没有超过 100 ms 的间隔。

消息卡与放大窗口的动效测试分别采样 CSS 平移、CSS 路径变形、SMIL 位置动画的宿主画面，确认色块跨帧移动。消息卡点击保存时校验导出的 SVG 含动画定义。测试入口为 `tests/widgets/test_servo_chart.py`。

### 2026-12-09 · 流式正文更新间隔与局部帧复制

macOS arm64、Qt offscreen、Servo release 宿主。每 25 ms 向真实消息卡追加一段无标点正文，共 120 段。在同一工作区交替使用 80、40、40、80 ms 的正文合并上限，记录 DOM 可见文字增长的时刻。80 ms 的两轮分别更新 72、75 次，更新间隔 p95 为 104.9、105.5 ms。40 ms 的两轮分别更新 103、102 次，p95 为 53.0、53.5 ms。四轮的最后一段均在结束流式前进入 DOM。首段调度仍为 16 ms。以上指标测量页面文字更新，桌面呈现帧率需要在原生合成环境单独测量。

32,000 字符、800 个分片，各跑三轮。改动前 Qt 主线程定时器间隔 p99 为 30.347–33.801 ms，改动后为 28.780–29.943 ms，六轮均未出现超过 100 ms 的间隔。

Rust 宿主从 GPU 读回完整帧后，比较与上一帧相同的前后行，仅向共享内存写入变化的行区间。Qt 保留自己的图像副本，按区间更新，并在视口、缩放或映射变化时刷新整帧。1600 × 900 物理像素、24 行变化，各组 400 次，Qt 接收和转换一帧的中位耗时从约 0.132 ms 降到 0.0086 ms。这项微基准只计 Qt 端。真实宿主回归另外校验连续帧中恰好 12 行发生变化、颜色擦除到透明，以及 1.5× 缩放。

运行 `QT_QPA_PLATFORM=offscreen .venv/bin/python tools/diag_servo_memory.py --views 8` 可比较独立与共享宿主。8 页各显示 50 段正文，等待加载后 500 ms，这次测得独立模式 8 个进程合计 539.3 MiB，共享模式 1 个进程 155.4 MiB。两种模式下最后一页销毁后所有探针宿主均退出。RSS 仅含宿主，独立进程相加可能重复计算共享页。

当前构建额外执行 12 轮冷启动，每轮单宿主加载 24 页，逐页隐藏和恢复四次，再读回各自的正文标识。12 轮均完整收到回调，关闭后宿主均退出。在加载后 500 ms 取样，宿主 RSS 为 271.9–339.2 MiB。

### 2026-12-09 · 原生桌面长聊天与 Diff 审阅

macOS Cocoa、2× 缩放。运行 `.venv/bin/python -m tools.bench_servo_desktop`，在 48,000 逻辑像素长的测试正文中跳转到三处不同颜色的区域。从设置 Qt 滚动条起计时，直到对应的 Servo 画面经过 QWidget 绘制。三轮，每场景每轮 30 次，普通滚动 P95 为 17.84–24.34 ms，另一张回复卡每 25 ms 接收正文片段时为 19.18–23.62 ms，每轮均验证了追加文本进入页面。以上六组滚动样本均在 33.33 ms 内完成。测量终点在 Qt 绘制阶段，无法据此推算显示器实际帧率。

探针还交替点击长正文底部的 HTML 详情元素。最后一轮展开 15 次，标题切换到展开颜色的 P95 为 28.74 ms。收起 15 次，标题恢复关闭颜色的 P95 为 220.67 ms。聊天骨架的收起逻辑在 180 ms 折叠动画结束时才清除 `open` 属性，此处采样的是关闭颜色出现的时刻。

运行 `.venv/bin/python -m tools.bench_servo_desktop --diff --runs 60`，对 2,000 行、100 个连续改动块的同一份报告交替切换单栏和并排视图。两次预热后测 60 次，每次核对改动数。缓存每个视图的改动起点前，切换脚本的 P50 / P95 为 1.49 / 2.71 ms。缓存后两轮分别为 0.85 / 1.19 ms 和 0.69 / 1.22 ms。计时只涵盖同步 JavaScript 事件处理。Servo 离屏回归另行验证切换后的改动导航和行评论引用。

可选 `--scatter` 在现有图表查看卡中向 ECharts 提交 10,000 个样本，观察首批点绘制与宿主 RSS 变化。该探针位于开发工具目录。

### 2026-12-10 · Servo 隐藏页 surface 回收与本地图形能力

共享 Servo 宿主仍按 View 保持独立的 `SoftwareRenderingContext`，避免 Servo 0.8 中调整一个 context 会改变同一 Painter 下所有页面的 viewport。页面进入暂停态时，宿主把该 View 的 context 缩到 1 × 1，释放暂停页的 swap-chain backing store。恢复顺序由 Python 侧先发送实际尺寸，再解除暂停，页面仍沿用原有 DOM 和导航状态。

本地聊天宿主不启用 WebGL2/WebGPU 偏好，远程网页宿主继续启用这两项能力。Cargo feature 仍保留，因为当前二进制同时覆盖本地聊天和远程网页两种运行模式。完整 RSS、Windows Private Bytes 和 surface 缩放前后的对照需要在 Windows 原生环境复测，当前代码检查与 Servo 共享宿主回归已通过。

### 2026-12-10 · Servo Qt RGBA 帧缓存

消息卡片完整帧原先把 Servo 提供的 RGBA8888 premultiplied 图像转换成 ARGB32 premultiplied 后缓存。Qt 可直接绘制 RGBA 格式，因此改为复制到 Qt 自有的同格式图像，保留共享帧回执前必须复制的所有权边界，省去通道重排且缓存尺寸、alpha 与画面采样不变。当前 Windows Qt offscreen 环境的 28 次局部微基准（丢弃前三次预热）中，1600 × 900 的复制 P50 为 0.606 ms，原格式转换为 0.716 ms；3840 × 2160 分别为 3.320 ms 和 3.806 ms。该数据只计 QImage 缓存，不包含 Servo 渲染、GPU 读回、共享内存、宿主进程间消息或 QWidget 绘制。

### 2026-12-17 · 聊天卡片、消息队列和设置页的 Qt 子控件

macOS arm64、Python 3.14、Qt offscreen，使用临时数据目录。对各对象分别调用 `findChildren(QWidget)`，包含隐藏控件，不计对象自身。消息样本开启身份行，未注册额外页脚插件，不播放入场动画。

| 场景 | 改动前 | 改动后 |
| --- | ---: | ---: |
| 系统设置构造完成，尚未预热相邻页 | 234 | 132 |
| 空排队消息卡首次入队前 | 12 | 0 |
| 欢迎卡构造完成 | 8 | 6 |
| 100 轮问答，只构造用户卡和助手卡 | 2,300 | 1,700 |
| 100 轮问答，用户卡写入短文本，助手卡带模型名与 3 秒耗时 | 3,000 | 2,700 |

两组问答都未挂载助手正文视图。每轮去掉两个身份行的文字容器和用户气泡内的一层容器。模型、耗时、插件统计和分隔点首次需要显示时再创建，后续复用。排队消息首次入队才创建列表，最后一条出队时释放行和编辑器。

设置面板的六个内置延迟加载页各省下一个含 16 个子控件的滚动区。进入页面或触发相邻页预热后再创建，切回已访问页面时复用。插件注册的独立设置页也按需创建滚动区。上述计数不能直接换算为整机内存或 CPU 降幅。

### 2026-12-17 · 侧栏会话行按需创建控件

macOS arm64、Python 3.14.6、Qt offscreen。分别在 `TabItem` 构造后配置普通行、树行和团队行，再用 `findChildren(QWidget)` 统计全部后代控件，不计行本身。

| 场景 | 改动前 | 改动后 |
| --- | ---: | ---: |
| 普通会话行 | 10 | 3 |
| 树形会话行 | 10 | 6 |
| 团队成员行，含角色 | 10 | 4 |
| 团队成员行，含角色和活动时间 | 10 | 5 |

标题之外的树形副行、团队角色与活动时间标签、图钉按钮改为首次需要时创建。关闭按钮在首次悬停时创建，只有进入关闭确认流程时才创建 3 秒定时器。树形行保留副标题，悬停或置顶时创建图钉，团队行仍可按需显示角色和活动时间。计数测量不代表进程内存按相同比例下降。

### 2026-12-17 · Servo 帧缓冲按需分配与隐藏页释放

Python 侧把共享帧映射容量从按 MiB 向上取整改为实际 RGBA 字节数，并继续受每视图 128 MiB 上限约束。Servo 宿主收到暂停命令时释放该页的共享帧映射和 GPU 读回 `Vec`，清除待确认帧状态，并把离屏 surface 缩至 1 × 1。视口大幅缩小时，宿主在新帧不超过旧读回容量一半时释放高水位 `Vec`，避免小页面继续保留此前的大帧缓冲。

共享帧事件现在同时带首尾行和首尾列，宿主只写入变化矩形，Python 只复制并绘制该矩形。完整帧协议、RGBA 像素、帧回执顺序和 Qt 图像所有权不变，页面恢复仍先重发实际视口和映射，再解除暂停。新增 Python 容量边界测试，Rust 覆盖容量释放阈值和 GL 行翻转，现有集成测试核对像素与变化区域。容量变化的进程 RSS / phys_footprint 对照尚未测量，因此这里记录分配行为，不将容量差额当作实际驻留内存降幅。

### 2026-12-25 · 回复下方面板折叠时的正文错位

macOS arm64、Python 3.14.6、Qt offscreen。在真实聊天区收起 12 条任务，按卡片的绘制事件记录几何位置。修复前一次回放中，短回复正文与面板间距从 3 px 突增至 34 px，下一帧回到 3 px。长回复卡片底边曾从视口坐标 635 px 跳到 596 px 再恢复。

面板开始收起时，旧高度会掩盖新的尺寸提示。共用 `DisclosureMotion` 的面板现在通过 `HeightCommitBatch` 在绘制前逐层更新面板、气泡、卡片和滚动区，按实际高度记账并保留阅读位置。普通数据刷新继续沿用原有的增量补偿。

`tests/ui/test_inline_panel_scroll.py` 覆盖短回复和可滚动的长回复。收起过程中，正文与面板间距、卡片底边位置和卡片实际高度相对布局提示的偏差均应在 1 px 以内。测试也检查上滚阅读时展开和任务全部完成后自动收起的位置。离屏采样只验证 Qt 布局与绘制时序。

### 2026-12-25 · 切换会话时的首屏过渡

历史列表与活动条切换会话时，旧卡片移出布局前只取聊天视口的一帧，保存在内存中。历史重建期间，旧画面最多用 500 ms 淡去。首屏位置一旦稳定，遮罩立即让出鼠标事件，在 120 ms 内淡出。驻留会话直接进行这一步，保留原来的阅读位置。以上时长是动画参数，首屏就绪无需等动画完成。

连切时跳过尚未排好版的中间会话。主动滚动会中断等待和过渡，恢复阅读位置产生的程序滚动仍需等卡片定位完成。启用减少动态效果、视口不可见或单帧超过 8,388,608 个物理像素时跳过快照。没有快照时，加载提示仍在 320 ms 后出现。

离屏验证见 `tests/widgets/test_history_first_paint.py`、`tests/ui/test_history_first_paint.py` 和 `tests/ui/test_kept_session_scroll_restore.py`，覆盖画面交接、鼠标命中、连切、阅读位置和后台流式恢复。离屏采样不衡量原生桌面的合成帧率。

### 2026-12-25 · 消息列表静置和切回前台时的滚动位置

macOS arm64、Python 3.14.6、Qt offscreen。使用 50 轮合成对话，滚轮上翻 225 px 后停止输入。修复前，屏外占位换成消息时，滚动值从 28956 变为 28539、28504，再回到 28956。反向回收时，旧卡与占位同时占用高度也会让滚动条连续移动。现在每次替换完成后再排版。真实高度与估算不同时，仍按当前阅读的消息及其偏移校正位置。

滚回底部后释放阅读锚点，连续高度更新共用一次待执行的滚动请求。聊天页一直可见时，窗口重新激活也会检查跟随状态。切走前在底部的会话追到最新回复，主动上翻的会话保留阅读位置。

简洁模式下，折叠组与后续正文显式保留 8 px 的段落上间距。首次显示和重新折叠后，正文起点不再因为标题下方的间距从 2 px 变到 8 px 而移动。折叠前后高度对照见 `tests/ui/test_compact_group_scroll.py`。

离屏回归见 `tests/ui/test_scroll_stability.py` 和 `tests/ui/test_kept_session_scroll_restore.py`。前者记录占位替换期间的滚动值，并模拟窗口激活。后者使用可控引擎验证会话切换期间新增多屏正文的情况。
