# perf 方案台账（perf-ledger）

> **日期**: 2026-11-19
> **维护**: build（E13 立档）；后续 perf 单在「一、实施台账」追加行
> **范围**: 2026-11-19 性能专项批（E1-E12）与调研终表封版（27 项）的权威索引
> **上游**: `docs/perf/` 既有诊断文档（memleak_master_plan / memory-governance 等）记录「为什么」，
> 本台账只记录「做了什么、效果多少、去哪找」。编号体系（B/T/Q/P/R/E/卡X/机X）以本台账为唯一权威表。
> **核对纪律**: 每个 commit hash 与文件清单均经 `git show --stat` 核对（E13），不得凭记忆追加。

---

## 一、实施台账（2026-11-19 性能批）

<a id="history-caption-motion-20261227"></a>

### 2026-12-27 · 历史列表、长标题改宽与会话交接

在 macOS、Python 3.14 和 Qt offscreen 下，使用隔离数据目录及合成历史。对照组加载本轮开始时保存的主窗口、首屏遮罩和标题控件源码。用 `tests/perf/test_history_and_label_motion.py` 交替运行三组新旧进程，每个进程去掉首轮，再取三个进程各自中位数的中位数。下表均为局部操作耗时，单位为 ms。

| 操作 | 改动前 | 改动后 | 验证点 |
| --- | ---: | ---: | --- |
| 不透明等待层更新一帧 | 0.379 | 0.284 | 31 次更新中父层重绘 31 → 0 次。淡出前恢复底层绘制，半透明主题正常合成 |
| 清理 240 个历史占位 | 2.177 | 0.905 | 空占位保留父对象直到延迟删除，真实卡片沿用原释放流程 |
| 32 行长路径同时改宽 | 8.414 | 2.967 | 连续从 320 到 476 px，逐步增加 4 px。复杂文字仍走 Qt 原生测量 |
| 同上，命中中段搜索词 | 20.056 | 6.132 | 搜索词保持可见 |
| 10 万批次初始化滚动范围 | 6.887 | 0.759 | 前缀分成 49 个布局槽，几何更新 99 → 3 次，仅排版最终状态 |

`tests/plugins/test_history_caption_motion.py` 在 Servo 页面验证悬停等待、到达末尾、原路返回、改宽取消和关闭动效。当前宿主不支持 CSS 遮罩，滑动时用主题色细线标出阅读位置，单程最多 36 步。Qt 长标题另以 1,344 组宽度、文本和省略方向对照原生输出。代码高亮预热由 Qt 线程池尝试立即接收，繁忙时跳过。独立进程冷启动各 8 次，主线程提交中位数 0.209 → 0.071 ms，包含后台预热完成的中位数约 9.4 → 10.1 ms。

整窗复测用 `benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout,navigation --session-rounds 240 --stream-chars 96000 --rounds 2`。8 ms 主线程心跳的各场景 P95 在 9.0–9.6 ms，最大间隔为同步导航时的 52.5 ms。交互入口 `request_select` 两次返回为 0.13 和 0.08 ms，绑定为 16.54 和 11.57 ms。另测带提及的 260 键输入，单键 P95 为 1.16 ms。多轮压力测试中长停顿会波动，整窗数据仅描述此次运行，不能据此推算屏幕帧率或整体提速比例。

### 2026-12-27 · 工作台排序、文件树批量刷新与静态消息卡片

工作台管理页沿用主题色和已有动效时长。等高行按占位位置和行距判断目标，跨行只移动受影响的行，保留变高列表的原有路径。支持拖动、取消和 Alt + ↑ / ↓ 排序，键盘移动时保留按钮焦点。逐次保存偏好，返回网格时只更新改动过的节点。窄窗口内搜索按完整行分配空间，网页操作和提示始终在列表滚动区之外。

历史卡在进入计时、重试、流式刷新或高度追踪时才构造对应对象。隐藏、清理和恢复静态历史不触发构造。简单单行列表项直接调用 Markdown 的段落处理器，带缩进、标题、引用、嵌套等结构仍按原分派解析。文件树没有目录结构变化时跳过差异表，批量插删后首次发现行号过期时一起修复同级位置。

macOS arm64、Python 3.14.6、Qt offscreen。表中为毫秒，中位数。基线取各项改动前的本地代码。工作区存在并发改动，局部对照和整机观测分别记录。

| 操作 | 改前 | 改后 | 测量范围 |
| --- | ---: | ---: | --- |
| 12,000 项目录无结构变化 | 1.789 | 0.347 | 3 个进程各 10 次，模型刷新，不含读盘 |
| 头部交替增删 200 项并定位末尾 256 项 | 52.192 | 2.660 | 同上，含每次行号校验 |
| 管理页 120 项跨行往返拖动 | 2.930 | 1.990 | 同进程交替加载旧、新脚本，各 3 轮，Servo 合成指针事件 |
| 管理后回到 240 项网格 | 8.705 | 6.715 | 同上，含布局，保留原卡片节点 |
| 1,500 项有序列表 | 9.501 | 6.791 | 同进程交替 30 对，另对照标准解析器检查 600 份混合样本 |
| 构造 40 对用户及助手历史卡 | 17.517 | 15.156 | 同进程交替 12 对，关闭入场淡入，不含正文和插件，直接挂载的计时器和动画从 480 个降至 0 个 |

完整主窗使用 40 轮会话和 48,000 字符模拟流，每场景 2 轮。最终 3 个独立进程的六场景中，8 ms 主线程心跳最大间隔 37.9 ms，无 50 ms 以上间隔。长历史切换到落定的中位数分别为 294.5、279.9 和 299.6 ms，初次基线为 328.0 ms。260 键带 @ 补全的单键 P95 分别为 1.01、0.99 和 0.92 ms。中途并发高负载时曾观察到会话切换间隔 80.2 ms、单键耗时 79.64 ms。离屏心跳无法证明原生桌面的显示帧率或真实输入设备延迟。

同组工作台单次隐藏或恢复中位数为 0.500 → 0.510 ms，收益集中在拖动及返回网格。最后布局场景结束时主进程 RSS 为 364.7–406.3 MiB，初测为 268.0 MiB。单独换回旧版消息卡重跑两次为 389.6 和 218.4 MiB，未隔离引起波动的因素。该读数不含 Servo 子进程，也不代表峰值。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -q -s tests/perf/test_directory_and_grid_updates.py tests/perf/test_message_card_paint_throttle.py tests/perf/test_ui_reorder.py::test_start_page_actions
.venv/bin/python -m pytest -q tests/widgets/test_workbench_start_navigation.py tests/widgets/test_message_card_lazy_controls.py tests/widgets/test_file_tree_root_watch.py tests/widgets/test_render_plain_nodes.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2 --tag ui_review
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
```

<a id="history-team-input-20261227"></a>

### 2026-12-27 · 历史搜索、长会话导航与团队抽屉

搜索结果始终按视口挂载。键盘连选先检查当前位置的稳定键，异步正文命中改变排序时再按键查找。数量、检索范围与快捷键分开显示，小于等于 250 px 时隐藏快捷键。摘要在输入暂停后批量读宽度，共用离屏画布量字，无画布时回退到实际排版。完整原文仍用于匹配、无障碍说明和加宽后恢复。

团队成员与活动条右键切换复用后台历史读取。同一目标只读一次，后一次选择决定消息定位和绑定后的动作。切回当前成员可撤销未完成请求，新成员的空记录和首条消息保留即时切换。同步接口对需要重建的长会话复用恢复时已规范化的消息，驻留和运行中的会话优先使用原有内容。提问刻度在单次遍历中复用服务方法，建卡仍隔离可变工具参数。

历史与成员选中态使用同一主题色短竖线，120 ms 从中间展开，关闭动效则立即显示。团队抽屉仅重绘选中卡片，隐藏时停止。相同宽度、可用空间、队列状态、固定成员和屏幕倍率下，重复同步 100 次无需重新计算布局。

#### 对照数据

macOS、Qt offscreen、隔离历史库、真实 Servo 宿主、合成记录。两份副本取自同一工作区，分别切换历史页面实现和同步建卡、提问刻度代码，交替运行旧、新、新、旧、旧、新。每个进程取中位数，再取三个进程的中位数。输入回放按相反顺序运行。耗时单位为 ms。

| 场景 | 优化前 | 优化后 |
| --- | ---: | ---: |
| 5000 条搜索“会话”，同步提交 | 7.62 | 6.02 |
| 5000 条搜索“99”，95 项命中，实际挂载行数 | 95 | 19 |
| 搜索“99”，同步提交 | 11.50 | 6.09 |
| 搜索“99”，含摘要、高亮及排版 | 24.80 | 10.82 |
| 搜索“en”，含摘要、高亮及排版 | 12.51 | 11.38 |
| 1800 轮同步选择，调用返回 | 89.32 | 66.38 |
| 1800 轮交互选择，完整绑定 | 69.41 | 61.51 |
| 260 键普通输入 P95 | 1.51 | 1.47 |

每个搜索词每进程 9 次，含排版用例主动执行延迟排版并读取滚动高度，排除 90 ms 防抖等待。每进程对同一 1800 轮会话以两种入口各切换 6 次，核对 3600 条消息的显示批次。机器上还有其他负载，输入差异很小，不据此判断打字提速。

100 轮、96000 字流式的单轮综合复测，启动输入、首屏、切换、导航、滚动、流式、历史、布局的最大心跳间隔依次为 45.6、9.1、23.5、22.9、14.0、20.6、27.9、19.7 ms。布局初测为 14.5 ms，复测更慢。排除驻留和运行态重复建索引后，1800 轮再回放 4 次，交互请求返回 0.05–0.16 ms，完整绑定 62.99–98.97 ms，点击到绑定后观察期内最大心跳间隔 38.24 ms。同步调用仍有 105.69 ms 的单次耗时，整个导航场景最大心跳间隔 131.0 ms，期间一次全代回收耗时 35.5 ms。心跳不能代替桌面合成帧率，未操作运行中的用户窗口。

复测入口为 `tests/perf/test_history_search_input.py`、`benchmarks/bench_scene_fluency.py --scenes first_paint,navigation,scroll --session-rounds 1800 --rounds 4` 和 `benchmarks/bench_typing.py --chars 260 --with-mention`。行为覆盖见 `tests/plugins/test_history_navigation_feedback.py`、`tests/widgets/test_composer_plugins.py`、`tests/ui/test_history_navigation_input.py`。


<a id="ui-continuity-20261227"></a>

### 2026-12-27 · 工作台页签、分隔条与模型筛选

- 工作台同一轮按插件共用页签图标。文件路径、纳秒修改时间或大小改变时重新取图，最多缓存 96 份。普通滚轮逐格缓动，反向从当前位置接续。像素滚动、触控板手势和细分滚轮直接响应，隐藏或接管拖动时停止缓动。
- 窗口缩放后立即拖动分栏，原有的 100 ms 延迟回调会在拖动中恢复工作台宽度。复现时底部卡片先变到 526 × 290，再变到 462 × 290。现在等所属把手松开或取消后合并收尾，丢弃拖动前的宽度快照。单轴和交点都验证每步一次尺寸变化及松手后的高度。
- 未换行的短消息只在当前尺寸仍放得下时复用。文本、字体、边距、缩放或实际几何变化后重新测量。附件仍按富文本测量。文件树增量同步用同一张表核对保留节点和待插入节点。
- 模型筛选回到顶部时按列表最大高度预留一屏半，避免逐组读布局。列表滚动和居中定位仍按实际几何挂载。结果数跟随主题和减少动效设置。318 和 420 像素宽度下检查型号后缀、三列价格及完整计数，超长名称悬停可读。

#### 连续操作对照

macOS，Qt offscreen，真实 Servo 宿主，隔离数据目录。每个实现启动三个独立进程，按旧、新、新、旧、旧、新运行，表中单位为毫秒，取进程内中位数的中位数。对照进程在测试收集后替换优化前的页签图标与同步函数、气泡测量函数、目录同步函数和选模脚本。两组使用相同的选模样式与虚拟列表门槛。目录对照包含同期加入的无变化早退，两侧计时均有实际增删。

| 操作 | 改前 | 改后 | 测量范围 |
| --- | ---: | ---: | --- |
| 60 个同插件页签重复同步 | 11.791 | 0.057 | 真实 SVG，页签集合不变，不含首次创建 |
| 12 条短消息连续调宽 | 1.360 | 0.033 | 每步 12 条同步更新，41 个宽度，含中英文及 emoji |
| 1.2 万行文件树增删 200 行 | 10.69 | 6.17 | 同一轮新增后移除，含代理，不含扫描磁盘 |
| 600 个模型连续输入和退格 | 7.14 | 5.32 | 脚本执行至读取布局，三轮旧值 13.23、5.60、7.14，新值 6.00、5.32、4.94 |

七场景基准使用 8 ms 主线程心跳。首屏、会话切换、导航、滚动、流式、历史、布局的 P95 分别由 11.1、15.5、10.1、10.4、9.4、9.7、9.7 变为 9.2、18.6、9.4、9.2、9.1、9.2、9.2 ms。两轮切换样本较少，单独连续切换 30 次的 P95 为 9.2 ms，最大 30.5 ms。七场景中 ≥50 ms 间隔由 1 次变为 0 次。260 字输入逐键 P95 从 1.74 变为 1.82 ms。工作区存在并行改动，整窗指标只用于观察，无法据此归因或换算桌面帧率。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
export DRIFOX_DATA_DIR="$(mktemp -d)"
.venv/bin/python -m pytest -q -s tests/perf/test_ui_continuity_costs.py tests/perf/test_tree_interaction.py::test_tree_queries_and_bulk_refresh
.venv/bin/python -m pytest -q tests/widgets/test_tab_wheel_and_bubble_layout.py tests/widgets/test_tab_manager_resize_throttle.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_sidebar_drag_live.py tests/ui/test_bottom_splitter_drag.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,navigation,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes switch --session-rounds 40 --rounds 30
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
```

<a id="ui-draft-capabilities-20261227"></a>

### 2026-12-27 · 长草稿、附件与能力管理的交互耗时

2026-12-27，macOS arm64，CPython 3.14.6，Qt offscreen。本次使用任务开始时的工作区副本作对照，只在另一份副本中加入本轮相关改动。两边使用同一个虚拟环境和 Servo 宿主。每侧三个新进程，按旧新、新旧、旧新顺序运行。机器有其他并发任务。

#### 哪些操作变快了

每轮取操作的中位数，技能首次解析取单次。表中为三轮结果的中位数，括号内是三轮结果范围，单位为 ms。区间体现进程间波动，单次最慢操作可能超出范围。

| 操作 | 改动前 | 改动后 | 耗时下降 |
| --- | ---: | ---: | ---: |
| 1 万行草稿末尾退格 | 24.414（24.213–26.092） | 0.559（0.464–0.565） | 97.7% |
| 恢复 100 个历史文件引用 | 37.132（33.642–39.975） | 3.127（3.125–3.246） | 91.6% |
| 附件栏删除单项并抓图 | 10.786（9.654–15.124） | 2.222（1.691–2.340） | 79.4% |
| 600 行能力列表切换详情 | 5.530（4.865–6.875） | 3.145（3.075–4.100） | 43.1% |
| 600 行能力列表筛选 | 22.150（14.430–32.480） | 4.550（4.230–11.760） | 79.5% |
| 首次解析 240 份技能 | 26.461（22.982–28.199） | 12.598（12.491–26.556） | 52.4% |
| 重复解析同一批技能 | 25.455（24.305–28.403） | 1.675（1.437–1.892） | 93.4% |

- 输入框通过 QTest 连续退格 20 次，计时到按键回调返回。删除时只检查相邻字符和对应段落。历史文件引用在一个编辑块中恢复，重复 4 次，校验原文及对象个数。另有中文、emoji、未配对方括号和撤销相关回归测试。
- 附件栏从 32 项开始，每页 12 项，连续删除 20 次，计时包括处理事件和抓取控件画面。保留现有附件控件和分页按钮，键盘翻页后焦点不丢失。悬停动画可中途反向，关闭动效后立即完成。
- 能力页使用真实 Servo 和固定样例。切换详情 20 次，搜索 15 次，覆盖缩小范围、零结果和清空。计时到读取布局尺寸，不含屏幕合成。完整列表就地筛选，切换时只改前后两项的选中状态。部分列表、MCP 和分组过滤仍使用原来的重建路径。中文组词期间延后筛选，清空后焦点回到搜索框。
- 技能目录包含 240 份带元数据和 1500 行正文的文件。首次解析后重复 8 次，再修改文件验证失效。缓存按路径和文件状态区分，最多 1024 项。能力总览跳过未展示的 token 估算，技能详情保留统计。

#### 整窗观察和限制

40 轮合成会话、48,000 字符流式输出、两次切换。最后一轮首显、切换、导航、滚动、流式、布局和历史加载的 8 ms 事件循环探针 P95 为 9.4–15.5 ms，最大间隔 42.7 ms。整组普通消息累计获取扩展字段加载器、查询会话 ID 的次数均由 66 降至 0。仅在消息带有待补字段标记时查询，另测了实际补读路径。不同进程创建的消息卡数量略有差异，调用数用于诊断。

普通输入每轮 260 键，三轮 P95 中位数从 1.74 ms 到 1.66 ms，差距在测量波动内。单独的启动输入测试记录到 93.1 ms 的最大事件间隔，长任务采样栈在窗口显示准备阶段。连续输入设置每键间隔约 32 ms，实际最大间隔 38.0 ms，启动回收在输入结束后执行。较早的整窗采样还出现过 110.5 ms 的首显间隔和 54.2 ms 的历史加载间隔。探针间隔不能换算成显示器帧率，仍需原生桌面合成和实体设备验证。

#### 复测

在隔离数据目录中运行。Servo 缺失时相关用例会跳过，需要检查 pytest 汇总。启动输入应使用独立进程。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
export DRIFOX_DATA_DIR="$(mktemp -d)"
.venv/bin/python -m pytest -q -rs tests/widgets/test_draft_interaction.py tests/widgets/test_capability_navigation.py
.venv/bin/python -m pytest -qs tests/perf/test_draft_and_capabilities.py
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes startup_input --tag draft-startup
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,navigation,scroll,stream,layout,history --session-rounds 40 --stream-chars 48000 --rounds 2 --tag draft-scenes
```

<a id="search-preview-interaction-20261227"></a>

### 2026-12-27 · 选择菜单、文件筛选、长回复和撤销预览

项目、分支、模型和文件树搜索共用主题色计数标记。焦点和数字变化只重绘，快速反向时延续当前状态。窄栏优先保留输入和清空按钮，无障碍描述仍报告数量。差异预览等待时使用会话同款圆点，隐藏或关闭动效后停止计时。见[交互回归](../../tests/widgets/test_search_and_review_feedback.py)。

#### 隔离对照

macOS，Qt offscreen。复制同一份修改前的工作树，B 组仅加入本次选择菜单、树筛选、单行 Markdown 段落和文件撤销预览改动，排除并行开发的树节点索引和列表解析扩展。按 B A A B A B B A 顺序运行独立进程，每组取 4 个进程的中位数。各行单位均为毫秒。机器有并发负载，单次波动明显。

| 操作 | A | B | 测量边界 |
| --- | ---: | ---: | --- |
| 补齐 2,000 个本地分支 | 12.81 | 1.15 | Git 结果已就绪，主仓库内批量添加，含抓图 |
| 对已加载的 12,000 行筛选 | 31.56 | 11.86 | 含代理更新和抓图，后台磁盘搜索暂停 |
| 2,400 个代码块 | 53.00 | 26.24 | Markdown 转 HTML |
| 96,000 字符混排 | 57.53 | 34.60 | 文本块渲染，不含网页排版 |
| 1,500 项列表 | 10.59 | 12.68 | 同上，仅加入单行段落处理时未见改善 |
| 24,000 行文件重复切换 | 41.31 | 12.52 | 两个文件间切换，取后 7 次报告就绪时间的中位数 |
| 首次切到另一份文件 | 36.57 | 39.58 | 报告尚未缓存，未见改善 |

预览计时包含异步等待轮询，测试替换了 `load_report`，未计入 Servo 排版绘制。工作线程重新检查文件状态、读取当前文件和备份，按路径、两份内容摘要和明暗主题复用报告。每个窗口最多保留 3 份，单份超过 4 MiB 不缓存。关闭后释放窗口引用。

另用当前合并代码在同一线程交替启用和关闭 `drifox_paragraphs` 与 `drifox_bullets`。以 `thread_time_ns` 计 Markdown 转换的线程 CPU 时间，每组预热 2 次、采样 16 次，逐次核对 HTML 相同。中位数分别为代码块 41.67 → 20.37 ms、混排 17.37 → 10.23 ms、列表 8.51 → 3.86 ms。这组数据包含同期列表优化，测量范围与上表不同。

#### 整窗观察

8 ms 定时器测量主线程心跳。40 轮会话修改前最大间隔 39.2 ms，修改后两次分别为 213.9 和 46.8 ms。后一次滚动 P95 为 18.0 ms，高于初测的 9.2 ms。260 字输入带提及的按键 P95 依次为 1.71、1.80 和 1.46 ms。360 轮、19.2 万字符的历史加载最大间隔依次为 69.3、77.1 和 64.8 ms，最后一次记录到全代回收 36.9 ms。多进程负载与其它模块同时变化，整窗数据仅用于发现风险，无法独立归因或换算为原生桌面帧率。

额外开启桌面入口已有的启动空闲维护策略后，360 轮历史加载最大间隔为 38.1 ms，两次打开到内容落定的中位数为 637.8 ms。全代回收在后续布局场景出现，耗时 30.1 ms。独立启动输入测试中，输入在第 9.55 秒结束，维护在第 9.92 秒执行。各测一次，保留原有回收策略。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
export DRIFOX_DATA_DIR="$(mktemp -d)"
.venv/bin/python -m pytest -qs tests/perf/test_tree_interaction.py::test_tree_queries_and_bulk_refresh \
    tests/perf/test_reply_interactions.py::test_dense_code_fences \
    tests/perf/test_ui_feedback_costs.py::test_markdown_conversion \
    tests/perf/test_navigation_latency.py::test_local_branch_population \
    tests/perf/test_file_changes_interaction.py::test_switch_undo_preview
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,navigation,scroll,history,layout --session-rounds 360 --stream-chars 192000 --rounds 2
.venv/bin/python benchmarks/bench_scene_fluency.py --startup-idle --scenes first_paint,navigation,scroll,history,layout --session-rounds 360 --stream-chars 192000 --rounds 2
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes startup_input
```

<a id="runtime-card-save-20261227"></a>

### 2026-12-27 · 运行时入口连续保存和消息卡分批刷新

固定同一工作树的两份副本。对照组恢复 `2855eedf7` 的运行时加载器，关闭运行时预编译，恢复该版本的消息卡刷新和服务商刷新分支。其余宿主和监听逻辑保持一致。每侧三个独立进程，交替运行，丢弃每个进程首轮后分别计算 P50 和 P95，再取三个进程对应分位数的中位数。单位为 ms。Qt 离屏计时器周期 2 ms，每次操作取最大的心跳间隔，含起止边界。

| 场景 | 指标 | 原 P50 | 新 P50 | 原 P95 | 新 P95 |
| --- | --- | ---: | ---: | ---: | ---: |
| 运行时入口 | 主线程分派 | 78.392 | 4.750 | 152.633 | 19.595 |
| 运行时入口 | 写盘至注册完成通知 | 106.199 | 50.907 | 187.372 | 96.680 |
| 运行时入口 | 最大心跳间隔 | 78.521 | 6.798 | 154.147 | 20.678 |
| 80 张消息卡 | 主线程通知回调 | 23.255 | 0.283 | 36.803 | 1.395 |
| 80 张消息卡 | 全部提交刷新 | 23.263 | 23.730 | 36.813 | 72.395 |
| 80 张消息卡 | 最大心跳间隔 | 23.263 | 3.762 | 36.813 | 38.223 |

[运行时基准](../../tests/perf/test_runtime_save.py)用真实 watchfiles 和四个循环策略入口，每个有 1200 个辅助函数。每进程只改同一个入口 16 次，逐次核对四项版本。新组单次最大心跳间隔仍达 54.842 ms。插件的顶层执行和注册仍会占用提交线程。

[消息卡基准](../../tests/perf/test_custom_block_reload.py)每进程刷新 11 次，使用真实 Qt 卡片和 Markdown 转换，每张卡的渲染回调占用约 0.25 ms，以计数器替代网页提交。分片缩短典型停顿，繁忙时全部提交的等待时间可能增加，心跳间隔 P95 也未改善。另用[单卡 Servo 测试](../../tests/ui/test_custom_renderer_reload.py)核对更新、卸载后的实际 DOM。

整窗离屏压力测试中，固定副本各跑一次，输入区保存到可见的 P50 从 141.61 降到 97.78 ms，空闲心跳间隔 P95 也从 7.92 降到 3.80 ms。另一组未固定工作树的测试中，保存到可见的 P50 从 76.45 升到 99.57 ms。两组负载不同，不能据此推断整窗提速。快照之后补充了提示条查找范围和渲染期间更换视图的检查，功能回归覆盖最终工作树。

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest -q -s tests/perf/test_runtime_save.py
.venv/bin/python -m pytest -q -s tests/perf/test_custom_block_reload.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_custom_renderer_reload.py
.venv/bin/python tools/verify_zero_reload.py --stress
```

<a id="ui-short-history-search-tree-20261227"></a>

### 2026-12-27 · 短会话首屏、正文查找、文件树和表单交互

短会话恢复时，Servo 偶尔先报告 11 px 的空页高度。对能够确认正文尚未到达的纯文本历史卡，保留占位到有效测量，再在同一批内从正文向父布局传递高度。真实短行、分隔线和显式折叠仍可立即缩小。用 [首屏回放](../../tests/ui/test_history_first_paint.py) 比较相邻采样中持续可见、已渲染的同一卡片，排除首次出现和移出视口。一次失败样本记录到 10 次超过 4 px 的位移，最大 27 px。修复后五次回放分别采样 201、199、194、199、210 帧，均为 0 次。这个指标只衡量位置稳定性。

会话查找框沿用表单焦点线，透明文字和图标按钮共用悬停底色过渡。移出可反向过渡，隐藏时停止，关闭动效时直接到终态。自定义样式仍由控件维护。表单换肤只访问登记的存活控件，并按当前父子关系过滤。同一轮内复用同类内置控件的样式，插件子类独立计算。[交互回归](../../tests/widgets/test_ui_search_response.py) 覆盖中间帧、控件移除、换父级、跨节点匹配和文件树路径失效。

#### 局部操作对照

macOS，Qt offscreen，本机 Servo。同一份工作树快照分为两组，使用相同测试，每组启动三个独立进程，取进程内中位数的中位数。单位为毫秒。文件树两组同时包含筛选代理、增量合并等并行改动，结果反映这组改动的合计效果。

| 操作 | 改前 | 改后 | 测量范围 |
| --- | ---: | ---: | --- |
| 1.2 万个目录中对末尾 32 项逐一定位并查询子项的父行 | 120.641 | 0.054 | 已载入模型，使用路径索引和校验过的行号，不含读盘与绘制 |
| 在 1.2 万行文件树内筛选 | 29.17 | 10.71 | 含代理筛选和控件抓图，不含后台磁盘搜索 |
| 在该树中增加再删除 200 行 | 19.01 | 7.54 | 增量同步和校验代理行数 |
| 在 1.2 万个加粗匹配中定位首项 | 21.63 | 9.04 | Servo 内脚本，普通正文集齐当前 256 项高亮窗口即可停止遍历，工具块保留完整遍历 |
| 240 个默认输入控件重复同步样式 | 5.579 | 0.554 | 已有控件重复刷新，不含整页重建 |

#### 整窗回放

每组独立运行三次，顺序为旧、新、新、旧、旧、新。40 轮会话，流式投递 48,000 字符，使用实际 CodeWebViewer。下表为三次心跳间隔 P95 的中位数和三次中的最大间隔，单位为毫秒。运行时有其他任务，尤其切页和布局的极值波动较大。

| 场景 | 改前 P95 | 改后 P95 | 改前最大 | 改后最大 |
| --- | ---: | ---: | ---: | ---: |
| 首次绘制 | 9.1 | 9.1 | 29.4 | 22.8 |
| 会话切换 | 16.9 | 11.4 | 41.7 | 48.8 |
| 滚动 | 9.6 | 10.0 | 24.7 | 22.4 |
| 流式回复 | 9.4 | 9.2 | 50.7 | 63.0 |
| 历史加载 | 10.6 | 9.5 | 124.0 | 48.4 |
| 布局调整 | 9.6 | 9.7 | 23.2 | 47.1 |
| 页面导航 | 9.2 | 9.5 | 27.2 | 31.8 |

改后两次 ≥50 ms 的间隔都在第一轮流式输出中。另一次直接在并行开发的工作区运行时，七个场景共出现 15 次 ≥50 ms 的间隔，最大 89.7 ms。单次输入回放（260 键，含 @ 提及）P95 从 1.93 ms 到 2.24 ms。整窗结果不支持所有操作都加速的结论。

整窗对照后另修复了手动开合与首屏遮罩的冲突。任务清单收起时，170 ms 内高度正常变化，但不透明遮罩下卡片未收到中间绘制事件。当前会话可见卡片主动开合时立即撤掉遮罩，避免延后贴底打断阅读。保留等待期的遮挡优化。[面板回放](../../tests/ui/test_inline_panel_scroll.py) 同时检查撤罩时机、动画中间帧、页脚和正文对齐及上滚后的阅读位置。

补丁完成后，当前工作区同参数单轮复测的 7 个场景心跳 P95 为 9.0–9.1 ms，最大间隔 18.9 ms，无 ≥50 ms 的间隔。该轮与上表分开统计，负载不同。

复测时在项目根目录执行以下命令，使用独立测试数据目录。整窗心跳由 8 ms 定时器采样，不能换算成原生桌面帧率。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
export DRIFOX_DATA_DIR="$(mktemp -d)"
.venv/bin/python -m pytest -qs tests/perf/test_tree_interaction.py tests/perf/test_control_fluency.py tests/perf/test_chat_interaction_costs.py::test_repeat_find_in_detailed_reply
.venv/bin/python -m pytest -q -m ui tests/ui/test_history_first_paint.py::test_first_paint_short_session tests/ui/test_inline_panel_scroll.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout,navigation --session-rounds 40 --stream-chars 48000 --rounds 2
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
```

<a id="batch-preflight-20261227"></a>

### 2026-12-27 · 多插件保存时的主线程响应

macOS arm64，CPython 3.14.6，PyQt5 offscreen。

#### 固定批次对照

[基准](../../tests/perf/test_bulk_plugin_preflight.py)将 12 个临时磁盘插件的 UI 入口同时交给监听循环，每个入口有 950 个辅助函数。每轮更改所有按钮提示并核对 12 次注册结果、主线程身份、提交顺序和预编译命中数。为保持批次边界一致，用队列代替操作系统事件源，保留实际文件、宿主、Qt 事件循环和 UI 注册表。另有[原生监听测试](../../tests/plugins/test_batch_preflight_queue.py)验证 1 个提供者和 8 个依赖方的顺序。

三组使用相同快照。A 关闭预编译，B 只在监听线程准备前 8 个入口，C 使用默认按依赖顺序逐个准备。按 ABC、CAB、BCA 交替启动独立进程。每进程 6 批共 72 次提交，包括首次创建解释器。各项先在进程内统计，再取 3 个进程的中位数，最差值取所有进程中的最大值。单位为毫秒。

| 观测 | A 同步 | B 前 8 个 | C 排队 |
| --- | ---: | ---: | ---: |
| 每进程预编译命中 | 0/72 | 48/72 | 72/72 |
| 单插件主线程分派 P50 | 20.71 | 2.38 | 1.73 |
| 单插件主线程分派 P95 | 52.63 | 37.51 | 4.06 |
| 每批最大 Qt 心跳间隔的中位数 | 55.63 | 39.87 | 6.69 |
| 全组最差 Qt 心跳间隔 | 141.23 | 191.63 | 19.57 |
| 首个插件提交完成 P50 | 27.10 | 163.02 | 26.14 |
| 整批完成 P50 | 368.99 | 289.86 | 330.22 |

心跳为 2 ms 精确定时器。开始计时前已写完磁盘，计时从投递文件事件到最后一个插件发出结果通知。为隔离宿主分派，窗口广播替换为计数回调。排队组整批 P50 分别为 330.22、246.26、386.93 ms，不能据此认定整批始终更快。同期还有其它进程运行，机器负载与首次解释器创建会影响结果。早期实现只在前 8 个入口之后排队，在另一次较高负载的混合测试中观察到单次 53 ms 心跳间隔。单次导入、插件自定义注册和资源清理仍可能阻塞界面。

#### 离屏桌面及依赖生命周期

实际桌面入口在临时分发目录中使用原生文件监听。一次压力验证中，20 次输入区修改全部命中预处理，保存至提示更新 P50 为 95.92 ms，P95 为 116.30 ms。主线程源码提交 P95 为 3.42 ms。每轮最长心跳间隔 P95 为 9.96 ms，最大为 10.77 ms。50 次布局更新、50 次点击和 10 次故障回滚完成，5 个检查点均未保留旧按钮。另一次流式测试中，桌面与 IM 各交付并保存 640 字符，服务在流式期间恢复，业务实现于回合结束后切换。以上是集成观察，包含工作区同期改动，不能归因于批量调度器，也未测原生屏幕合成。

本地 Cordis 3.18.1 与 DriFox 各预热 20 轮、测量 100 轮。128 个消费者下，双依赖停止与恢复的同步耗时 P50 为 DriFox 0.7355 ms、Cordis 17.6416 ms。三级服务发布与撤销为 DriFox 0.8999 ms、Cordis 11.2259 ms。两边分别校验初始化次数和资源释放。调用接口与运行时不同，结果只覆盖这两段同步序列，不能比较完整热重载速度、安全隔离或桌面交互。设计参考 [Cordis HMR 的变更范围与失败语义](https://github.com/cordiverse/cordis/issues/243)。

#### 复测

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest -q tests/plugins/test_batch_preflight_queue.py
.venv/bin/python -m pytest -qs tests/perf/test_bulk_plugin_preflight.py
.venv/bin/python tools/verify_zero_reload.py --stress
.venv/bin/python tools/verify_zero_reload.py --stream
.venv/bin/python benchmarks/bench_capability_cycles.py --cordis-project "$CORDIS_PROJECT"
.venv/bin/python benchmarks/bench_plugin_service_chain.py --cordis-project "$CORDIS_PROJECT"
```

复测独立进程时分别指定 pytest 用例参数 `sync-0`、`first-eight-8` 和 `queued-12`。Cordis 对照需要将 `CORDIS_PROJECT` 指向本地已安装相应依赖的 Node 项目。

<a id="ui-choice-drag-catalog-20261227"></a>

### 2026-12-27 · 选择控件、拖动与长列表

- 复选框、单选框沿用系统控件的文字布局、焦点和键盘交互。在原指示器范围内绘制主题色与选中标记，120 ms 过渡可中途反向。隐藏控件直接落到最终状态。关闭动效后再显示进度环不启动定时器。
- 拖动工作台保留实时宽度。设置页打开时，同一轮事件循环收到 100 次位移只排一次几何同步，关闭时不排队。拖动像素用例覆盖往返、停顿和松手后正文重排。
- 批量选模按服务商建立临时别名索引，精确匹配和小写键优先。更换分区或下次构建目录时重新读取。文件还原只增量更新选中集合，提交仍核对实际勾选项和文件快照。

#### 隔离对照

同一工作区快照建立两份临时副本。对照组用 `bc592fad5` 的 `dispatch.py`、`model_capabilities.py`、会话服务 `api.py`、`model_selector_card.py`、`file_undo_review.py`，其余实现及样式保持一致。两组交替顺序为旧、新、新、旧、旧、新。各进程先取中位数，再取三个进程的中位数。对照计时将新算法特有的扫描次数断言改为记录，保留功能断言。

| 样本 | 对照 ms | 优化后 ms | 直接观测 |
| --- | ---: | ---: | --- |
| 5000 个按钮释放后向 120 个存活按钮发送主题通知 | 94.483 | 0.447 | 通知前订阅数从 5120 降到 120。仅计通知分发与按钮响应 |
| 1000 个模型准备选模目录，含 500 个私有别名 | 41.579 | 8.458 | 1500 条记录的分区从遍历 1000 次降到 1 次。未计网页绘制 |
| 5000 个文件中取消单项勾选 | 4.723 | 0.002 | 40 次变化触发的全表扫描从 40 次降到 0 次。模拟文件状态，排除预览、磁盘及后续绘制 |

选模优化后单轮最慢仍有 55.649 ms。中位数不能代表最慢一次。

#### 整窗观察

Qt 离屏，40 轮会话、48000 字符流式输出、切换两次。每格为 8 ms 定时器实际间隔的 P95 / 最大值，单位 ms。工作区同期有其他变更，表中数值只用于观察整窗行为。屏幕合成帧率、实体滚轮和触控板手感须另行在原生桌面核验。

| 场景 | 初测 | 修改后 | 复测 |
| --- | ---: | ---: | ---: |
| 首屏 | 9.1 / 11.4 | 9.2 / 13.4 | 9.0 / 10.0 |
| 会话切换 | 9.3 / 16.6 | 10.7 / 28.8 | 9.4 / 39.6 |
| 滚动 | 10.5 / 16.4 | 9.8 / 18.2 | 9.1 / 15.1 |
| 流式输出 | 12.9 / 42.1 | 9.3 / 24.1 | 9.2 / 15.7 |
| 历史 | 10.8 / 31.2 | 11.9 / 35.1 | 9.8 / 24.4 |
| 布局 | 10.0 / 22.7 | 9.6 / 30.3 | 9.4 / 17.7 |

独立交替四轮短会话切到 40 轮会话，交互入口 `request_select` 返回用时 0.04–0.08 ms，完整绑定 80 条消息用时 7.87–9.90 ms。绑定完成后仍有绘制工作。启动连续输入探针记录到一次 39.4 ms 的对象回收及冻结，开始时间比最后一轮按键结束晚 367.5 ms。260 字符输入探针的逐键 P95 依次为 1.15、2.15、1.93 ms，均在 16 ms 阈值内，未观测到稳定提速。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
python -m pytest -qs tests/perf/test_{theme_listener_churn,picker_partition,undo_selection}.py
python -m pytest -q tests/{utils/test_channel_lifetime,core/test_model_display_batch,widgets/test_selection_motion}.py
python -m pytest -q tests/ui/test_{settings_drag_delivery,workbench_card_pixels,workbench_reflow,workbench_drag_pixels}.py -m ui
python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2
python benchmarks/bench_scene_fluency.py --scenes navigation --session-rounds 40 --rounds 4
python benchmarks/bench_scene_fluency.py --scenes startup_input
```

<a id="ui-workspace-model-panel-20261227"></a>

### 2026-12-27 · 工作区菜单、模型编辑、会话切换与窗格重绘

macOS arm64，CPython 3.14.6，Qt offscreen。改动前保存相关组件源码，在同一工作区交替加载旧版和新版，顺序为旧新、新旧、旧新，每次启动独立进程。下表取三轮各自中位耗时的中位数。共享工作区同时有其他改动，结果只用于这些具体操作。

| 操作 | 改前 ms | 改后 ms | 观察范围 |
|---|---:|---:|---|
| 工作区菜单打开至首次抓图 | 87.66 | 2.30 | 6 个目录，每次分支查询模拟等待 12 ms，先显示可操作的目录 |
| 分支全部可见 | 87.67 | 91.20 | 从打开起算，含事件轮询，后台串行查询仍需等待 |
| 4,000 个模型连续筛选 | 7.182 | 2.932 | 每次改关键词至抓图，含清空 |
| 原顺序重载同一批 1,000 个模型 | 15.40 | 2.53 | 首屏挂载完成并抓图，P95 从 18.30 降至 2.86 ms |
| 从 2,000 个模型中移除连续 1,000 个 | 5.45 | 2.55 | 同步更新，按区间倒序删除 |
| 列表跳转至新视口 | 12.89 | 12.98 | 等待行控件就绪并抓图，未观察到提速 |
| 窗格右上角 300 × 30 局部重绘 100 次 | 2.412 | 1.685 | 按尺寸、边和圆角复用路径，颜色随主题获取，内区耗时基本不变 |

工作区分支结果返回后重做当前搜索并保留仍然有效的键盘选择，关闭即取消剩余查询。模型搜索复用选择器的计数、聚焦和清空反馈，切换服务商会重建同名模型的能力和价格。工作区箭头支持中途反转，遵从减少动效设置。三栏布局的中间窗格保持直角。

两个历史会话之间切换，输入区插件刷新由 4 次收敛到工作目录就绪后的 1 次。直接销毁窗口时也退订四类事件，跳过迟到的初始化回调。窗口与团队用例混跑时，旧窗口收到成员事件的 210 条警告降至 0，新窗口仍接收单次通知。

整窗回放使用 40 轮历史、48,000 字符与两轮切换。首屏、切换、滚动、流式、历史、改宽的 Qt 心跳最大间隔分别为 10.6、23.3、17.5、53.7、65.5、18.4 ms。流式和历史另各重复三次，最大分别为 21.5 和 38.0 ms。260 键输入 P95 从 1.10 到 1.36 ms。回放期间基准脚本和应用都有并行改动，不能据此推断整体提速或停顿消失。8 ms 定时器反映事件循环响应，未覆盖原生桌面合成与实体输入。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0 DRIFOX_DATA_DIR="$(mktemp -d)"
.venv/bin/python -m pytest -qs tests/perf/test_panel_workspace_response.py tests/perf/test_command_and_model_scroll.py -k 'not test_command_filter'
.venv/bin/python -m pytest -q tests/plugins/test_workspace_views.py tests/widgets/test_model_list_editor_batch.py tests/widgets/test_tab_manager_theme_scope.py tests/widgets/test_tab_manager_window.py tests/core/test_team_project.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_session_lifecycle.py
.venv/bin/python -u benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2
.venv/bin/python -u benchmarks/bench_scene_fluency.py --scenes stream,history --repeat 3 --session-rounds 40 --stream-chars 48000 --rounds 2
```

<a id="ui-command-history-monitor-20261227"></a>

### 2026-12-27 · 命令筛选、历史长正文、发送按钮与插件监控

macOS arm64，CPython 3.14.6，Qt offscreen。以改动前的工作树快照为基准，在副本叠加本轮变更，使用相同测试按旧新、新旧、旧新顺序启动六个独立进程。下表取三轮各自中位数的中位数。机器有其他负载，尾部耗时波动较大。

| 测量项 | 改动前（ms） | 改动后（ms） |
|---|---:|---:|
| 9,000 条命令，输入「项目」 | 6.35 | 2.16 |
| 同一列表，输入 `00` | 4.46 | 2.29 |
| 同一列表，输入 `00&项目\|012` | 8.45 | 4.07 |
| 同一列表，空查询 | 1.74 | 1.76 |
| 混排长历史，主线程同步返回 | 27.369 | 0.932 |
| 混排长历史，单次最大心跳间隔 | 27.370 | 9.121 |
| 混排长历史，页面补丁就绪 | 27.370 | 32.560 |
| 历史连续拆分 12 行 | 0.104 | 0.101 |
| 发送按钮连续抓图 40 次 | 1.483 | 0.457 |
| 停止按钮连续抓图 40 次 | 2.028 | 1.349 |
| 30 个插件中一行变化，更新表格数据 | 0.414 | 0.023 |
| 监控表格整屏抓图 | 1.549 | 1.506 |

- 命令面板缓存分组与分段位置，按需计算行坐标，筛选时复用可见行。历史滚动拆分保留首个占位控件，多段合并更新几何尺寸。空查询与拆分耗时变化很小。
- 两段各约 48,000 字符的 Markdown 中间插入思考块。合并派发普通正文，协议标签、扩展围栏和工具保留原渲染路径。用 2 ms 定时器测心跳，替换网页接收端。主线程更早返回，补丁就绪增加 5.19 ms，不含页面布局和上屏。另用本机 Servo 检查混排顺序。
- 按钮缓存当前缩放比例下的绘制结果。插件监控只改动变化行，保留选中项、滚动位置和详情页码。单行数据计时不含宿主查询、详情和绘制。按钮与监控选中态使用 120 ms 过渡，隐藏或关闭动效时直接结束。
- 当前共享工作树用 8 ms 心跳做三次整窗复测。首绘、同步会话切换、滚动、流式输出、布局、历史加载的最坏间隔依次为 14.1、61.4、38.0、36.7、17.7、42.6 ms。同步切换有两次超过 50 ms，均未达 100 ms。更早一轮历史加载曾出现 81.4 ms，尚未定位。整窗数据受并行变更影响，仅用于观察，未测原生桌面合成帧率。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0 DRIFOX_DATA_DIR="$(mktemp -d)"
python -m pytest -sq tests/perf/test_button_and_monitor.py tests/perf/test_mixed_history_dispatch.py \
    tests/perf/test_command_and_model_scroll.py::test_command_filter tests/perf/test_completion_latency.py::test_history_span_split
python -m pytest -q tests/widgets/test_interaction_frames.py tests/ui/test_mixed_history_render.py
python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,layout,history --session-rounds 40 --stream-chars 48000 --rounds 2
```

<a id="ui-start-sort-chat-20261227"></a>

### 2026-12-27 · 工作台开始页、会话过渡与静态背景

macOS arm64、CPython 3.14.6、Qt offscreen、本机 Servo。把同一份工作树复制两份，按场景仅替换待对照的实现文件，使用相同测试。按旧新、新旧、旧新顺序启动独立进程，取三个进程对应分位数的中位数。机器上有并发任务，绝对耗时随系统负载波动。下表单位为毫秒。

| 操作 | 改动前 P50 / P95 | 改动后 P50 / P95 |
|---|---:|---:|
| 工作台 120 项连续输入和退格筛选 | 5.630 / 10.340 | 2.875 / 3.580 |
| 同一列表反复隐藏和恢复一项 | 17.195 / 21.350 | 0.780 / 0.910 |
| 鼠标纵向往返约 454 px，每次移动到布局完成 | 112.205 / 146.770 | 4.440 / 5.560 |
| 1250 × 720 驻留会话取图至启动淡出，2 倍缩放 | 2.528 / 2.882 | 0.370 / 0.600 |
| 1500 个已渲染块，仅一处变更时计算补丁 | 0.122 / 0.149 | 0.052 / 0.071 |
| 2048 × 1200 PNG 启动背景加载，主线程返回 | 7.846 / 21.906 | 0.277 / 0.315 |
| 同一图片直至标签取得图像，含异步轮询 | 7.849 / 21.911 | 8.743 / 22.654 |

- 工作台在真实 Servo 文档内派发合成事件并读取几何，2 倍缩放，每次预热 2 次后测 20 次。未含偏好持久化、指针硬件和屏幕合成。搜索复用当前下拉中的结果行，清单、主题变更和收起时失效。隐藏按钮保留焦点及滚动位置。共用排序组件仅对跨过的行分批读写位置，快速反向从当前可见位置接续。开始页边缘滚动、Esc、取消和减少动态效果单独回归。
- 会话切换只在实底、同尺寸、未开始淡去的旧图上省去二次合成。半透明图和改宽继续合成，慢加载提示复用就绪轮询淡入。切换测量不包含等待新会话建卡的时间。已渲染块按对象身份快速跳过，相异对象仍比对类型、归属和键。
- 窗口、侧栏和聊天区静态背景超过 262144 像素且缓存未命中时，在单个后台线程解码和预乘，Qt 主线程负责设置图像。期间先显示主题底色。每次测量用 12 个不同路径，去掉前 2 次，异步完成以 1 ms 定时器检查。主线程更早返回，图片就绪的中位时间增加约 0.9 ms。测试覆盖同图共享、旧标签销毁和读取过程中替换文件。

整窗回放包含 40 轮历史、48,000 字符流式消息、两轮切换，计入各场景第一次心跳。隔离改动版在启动 Servo 视图的调用栈附近出现 75.5 ms 切换间隔，对照为 49.0 ms。较早的高负载回放中，流式和连续改宽也曾分别出现 124.6 和 111.3 ms 的间隔。最后一次共享工作树六项最大间隔按首屏、切换、滚动、流式、历史、改宽顺序为 10.4、46.7、18.5、30.6、21.5、12.5 ms，改宽落定。260 键输入 P95 为 1.05 ms，最大 1.91 ms。其他并行改动和调度均会影响整窗数据。8 ms Qt 心跳仅衡量事件循环响应，无法证明所有操作无停顿或确定原生桌面帧率。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
QT_SCALE_FACTOR=2 .venv/bin/python -m pytest -qs tests/perf/test_ui_reorder.py -k 'start_page or restore_ready'
.venv/bin/python -m pytest -qs tests/perf/test_ui_reorder.py -k 'live_block or large_theme'
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes startup_input
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
```

<a id="ui-groups-tabs-models-20261227"></a>

### 2026-12-27 · 消息分组、工作台拖动与供应商模型管理

macOS arm64，CPython 3.14.6，Qt offscreen，使用本机 Servo。保存改动前的工作树副本，复制一份只叠加本轮 UI 改动。两边使用同一份新增测试，按旧新、新旧、旧新顺序启动六个独立进程。表中取三次对应指标的中位数。测试期间机器另有负载，单次耗时有波动。

| 操作 | 改动前 | 改动后 | 测量范围 |
|---|---:|---:|---|
| 100 组工具记录与正文交替，首次折叠排版 | 86.870 ms | 11.540 ms | 真实消息骨架，分组处理至读取页面高度。原始节点已插入，不含 Markdown 解析和屏幕合成 |
| 同一批分组再次更新 | 0.610 ms | 0.570 ms | 同一窗口重复 23 次 |
| 60 个工作台页签快速换位 | 0.220 ms | 0.119 ms | 预热 4 次后测 80 次同步处理，不含整段动画时长 |
| 80 次换位连续到达时新增的属性动画对象 | 1,880 | 0 | 刻意不泵事件，检查临时对象积压。新实现共用一条已有时间线，旧对象原本会延迟销毁 |
| 6,000 个名称中合并出 4,000 个候选 | 140.952 ms | 0.518 ms | 词典、拉取结果、过滤结果有交集，主列表已有 2,000 项。每轮验证全部名称和顺序，不计目录读取 |
| 160 行长名称的模型页只变动一个开关 | 33.060 ms | 2.380 ms | Servo 收到完整数据后的行更新至读取页面高度，不含跨进程传输和网络 |

- 初次折叠直接写入终态，手动开合才测量动画起点。保留手动展开、摘要和失败徽标。键盘焦点、悬停及按下使用主题颜色，减少动态效果时跳过折叠动画。
- 工作台拖动和落位共用动画，反向从当前位置续接。松手后再次按下会先提交上一次排序，隐藏时取消尚未松手的拖动。保留现有页签控件与选中项。
- 模型候选按出现顺序去重，首次展开才创建按钮。主列表开关原位更新，价格和能力变动仍替换对应行。设置页销毁后迟到的隐藏和失焦事件只交给 QWidget。

整窗回放使用 40 轮历史、48,000 字符流式消息、两轮切换。首次工作区改宽出现两次 ≥50 ms 心跳间隔，最长 79.5 ms，隔离基线改宽最大 12.5 ms。隔离改动版流式也出现两次 ≥50 ms，最长 67.5 ms，栈采样在绘制路径。共享工作区最后一次首屏、切换、滚动、流式、历史、改宽的最大间隔分别为 42.1、36.1、31.1、23.8、34.5、16.7 ms。输入 260 字符并触发提及，按键 P95 从首次的 1.07 ms 到最后一次的 1.17 ms。整窗数据受同时进行的其他改动和调度影响，不能据此认定整体提速或停顿消失。8 ms 定时器反映 Qt 事件循环响应，未覆盖原生桌面合成和实体触控板。

回归覆盖 25 个整窗测试文件，106 项通过、6 项跳过。临时提供 NumPy 后再跑设置首用、换肤、顶栏、工作台、消息折叠和阅读位置，32 项通过、1 项仅适用于 Windows 的检查跳过。其中 7 项为此前跳过的分隔条像素测试。首用测试需在首次打开设置前独立运行，先执行主题测试会让全局设置卡驻留。另有 92 项操作性能用例通过。以上套件有重叠。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -qs tests/perf/test_group_interaction.py tests/perf/test_model_refresh.py
.venv/bin/python -u benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
```

<a id="directory-event-batch-20261227"></a>

### 2026-12-27 · 独立引擎目录事件合并

`tests/perf/test_directory_reload.py` 在同一个临时目录、同一个 `PluginManager` 中交替运行 `start()` 和 `reload_changed(names)`。共 160 个插件，每轮保存 4 个，每个目录名在事件批里出现两次。预热 3 轮，保留 25 轮。计时包含目录读取、试载和提交，写入与结果校验在计时区间外。每轮都验证更新值和无关服务的旧句柄。

| 场景（毫秒） | 全目录核对 P50 / P95 | 按目录事件核对 P50 / P95 |
|---|---:|---:|
| 保存相同内容 | 52.875 / 107.386 | 1.058 / 1.660 |
| 4 个服务均更新 | 41.577 / 62.739 | 2.206 / 3.477 |

这是 macOS arm64、CPython 3.14.6 上一次同版本两种调用方式的对照。共享机器的负载和文件缓存会影响耗时。桌面宿主有独立的文件监听与分片调度，此表不包含 Qt 事件、界面绘制或模型调用。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q -s -m perf tests/perf/test_directory_reload.py
```

<a id="scoped-link-reload-20261227"></a>

### 2026-12-27 · 插件重载、主线程响应与运行时引用

macOS arm64，CPython 3.14.6。用同一份 `tools/verify_zero_reload.py --stress`、`verify_zero_services.py` 和测试插件，先运行 `bc592fad5` 导出的副本，再运行工作区副本。每侧各启动一个独立的 Qt offscreen 桌面进程。两个副本均有 58 个插件和 470 项服务。工作区同时有多处改动，结果反映这两个快照的整体差异。

| 观测项（毫秒） | 基线 P50 / P95 | 工作区 P50 / P95 |
|---|---:|---:|
| 保存到同一输入区按钮提示更新，20 次 | 166.53 / 259.06 | 115.02 / 142.57 |
| 每次更新期间最长的 Qt 心跳间隔 | 125.58 / 205.46 | 7.09 / 10.35 |
| 工具栏布局更新，50 次 | 48.5 / 59 | 47 / 59 |

心跳用 2 ms 精确定时器测量，整组最差间隔从 229.97 ms 降至 87.29 ms，仍有长停顿。两侧各完成 10 次故障回滚和 50 次点击，每 10 次更新检查到的旧按钮留存数均为零。结果不包含原生桌面合成。另用本地测试模型执行 `--stream`，桌面和 IM 分别完成 640 字符交付和存储，草稿、消息元数据及两个会话的隔离均通过检查。

能力池单独测量使用 `tests/perf/test_plugin_commit.py` 和 `tests/perf/test_zero_reload_cost.py`。4 项可选服务同时换代、128 个消费者，末轮记录由 640 次成功初始化降至 128 次，25 轮中位耗时由 124.035 ms 降至 2.897 ms。旧路径还会尝试访问已撤销的服务，耗时包含失败处理。500 个方法中只改一个，提交中位耗时从 14.029 ms 降到 0.282 ms，含准备的总耗时从 14.029 ms 降到 7.588 ms。保留 2,048 个无关池时，替换单个宿主能力并取值的中位耗时从 0.1815 ms 降到 0.0081 ms。

两份基准脚本先选择分发根，再导入能力目录。在包含 `@cordisjs/core` 3.18.1 的本地 Node v25.8.1 项目上对照，同步路径各预热 20 轮、测量 100 轮。128 个消费者的双依赖停止与恢复，DriFox 与 Cordis 的 P50 分别为 1.1835 和 18.1426 ms。三级服务发布与撤销分别为 1.0144 和 10.1196 ms。两个运行时的内部调度和权限设计不同，结果仅覆盖脚本断言的同步场景。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python tools/verify_zero_reload.py --stress
QT_QPA_PLATFORM=offscreen .venv/bin/python tools/verify_zero_reload.py --stream
.venv/bin/python -m pytest -q -s tests/perf/test_plugin_commit.py tests/perf/test_zero_reload_cost.py
.venv/bin/python -m pytest -q tests/plugins/test_sdk_use_lifetime.py tests/plugins/test_injection_branch.py
.venv/bin/python benchmarks/bench_capability_cycles.py --cordis-project "$CORDIS_PROJECT"
.venv/bin/python benchmarks/bench_plugin_service_chain.py --cordis-project "$CORDIS_PROJECT"
```

<a id="service-group-replacement-20261227"></a>

### 2026-12-27 · 按服务组中的实际改动重绑

[服务组局部替换基准](../../tests/perf/test_service_group_replace.py)给四项操作各分配 32 个独立使用方。通过 [`group.replace`](../plugins/capabilities.md#同时发布和更新多项服务) 传入完整映射，按实际变化的函数对象数核对每轮启动次数。预热 5 轮后测量 50 轮，不包含文件监听和 UI。

| 更换的操作数 | 每轮初始化次数 | 中位数 | P95 |
| ---: | ---: | ---: | ---: |
| 0 | 0 | 0.0015 ms | 0.0016 ms |
| 1 | 32 | 0.1905 ms | 0.3367 ms |
| 4 | 128 | 0.7885 ms | 0.8618 ms |

[服务组回归](../../tests/plugins/test_capability_service_group.py)覆盖撤权、并发换代、回滚、旧引用与提前释放。另一轮独立测量也使用 `bc592fad5` 和相同的离屏验收脚本。输入区最大心跳间隔的中位数由 83.34 ms 降到 6.93 ms，P95 由 135.97 ms 降到 11.42 ms，最差单次为 80.62 ms。保存到文案变化的中位数由 124.89 ms 降到 121.74 ms。工具栏保存至按钮更换的中位数由 41 ms 增到 45 ms，P95 由 55 ms 增到 59 ms。两轮的工具栏差值方向不一致，尚不能确认小文件端到端延迟有改善。

同一轮中，128 个使用方各订阅 4 项可选服务，整批换代由 640 次成功初始化降至 128 次，中位耗时由 103.518 ms 降到 1.296 ms，原路径包含失效服务的错误处理。保留 2,048 个无关池时，替换单个宿主能力并取值的中位耗时由 0.1770 ms 降至 0.0057 ms。同步双依赖恢复与三级发布撤销另测 100 轮，128 个使用方的 DriFox 中位数为 0.929 ms 和 1.363 ms，Cordis 3.18.1 为 21.126 ms 和 13.514 ms。共享工作树并行变更且有其它进程运行，结果只用于核对这些场景的量级和触发次数。

<a id="shared-plugin-runtime-20261226"></a>

### 2026-12-26 · 共享进程、按作用域调度与回收

macOS arm64，CPython 3.14.6，Qt offscreen。使用改动前保存的工作树副本和本轮实现，按旧新、新旧、旧新的顺序运行六个独立测试进程。两侧使用相同的测量代码和独立数据目录。下表取三次对应分位数的中位数，时间单位为毫秒。每次任务的最大心跳间隔取自 2 ms 的 Qt 精确定时器，包含首尾间隔。这是事件循环可响应程度，无法推断桌面合成帧率。

| 场景 | 改动前 P50 / P95 | 本轮 P50 / P95 | 负载与结果 |
|---|---:|---:|---|
| 文件树建索引至应用结果 | 42.259 / 44.431 | 1.037 / 1.113 | 实例化真实文件树控件，20 个目录共 1,000 个临时文件，检查每次命中 20 个。每进程预热一次后重建 12 次，排除输入防抖。消除 40 ms 轮询等待 |
| 回调集中交付时的最大心跳间隔 | 72.712 / 72.988 | 4.658 / 4.755 | 每轮先积压 48 个已完成任务，回调各等待 1 ms，7 轮逐条核对顺序 |
| 同一批回调交付总耗时 | 72.712 / 72.988 | 72.965 / 73.770 | 每片累计 4 ms 后交回 Qt。曾试用 1 ms 定时器，整批约 92 ms，改为下个事件循环续跑 |
| 1 MiB 纯 Python 计算时最大心跳间隔 | 10.040 / 10.050 | 2.534 / 2.546 | 旧后台线程与新 `task.compute`，每进程预热 2 次、采 25 次。新版继续走 `task.background` 时为 10.039 / 10.049 |
| 480 个文件事件分组 | 0.26 / 0.29 | 0.28 / 0.30 | 每轮分派给 48 个插件，逐项检查路由 |
| 16 个插件、48 个组件的批量重载 | 2.00 / 2.11 | 2.00 / 2.23 | 25 轮，每轮重扫 16 次，检查注册和通知无遗漏、无重复 |
| 六个慢组件的最大心跳间隔 | 10.39 / 10.46 | 10.35 / 10.45 | 同一插件逐组件分片，单次回调仍可能跨越预算 |
| 1,024 个无关服务、128 个消费者下定向更新 | 0.9283 / 0.9688 | 0.9305 / 1.0112 | 包含发布、重绑和清理，无关订阅不得触发 |

真实文件监听从保存到工具可调用的每进程中位数再取中位数为 59.0 → 60.0 ms。连续保存各触发一次有效重载，错误源码保留旧工具。批量重载的中位数持平，部分尾延迟略高。本轮收益集中在任务交付与资源回收。

#### 共享计算和独立进程的单独对照

再次以相同交替顺序独立启动 6 次，每次只运行一条通道。最小子进程通过 `python -I -S` 启动，持续使用一个二进制管道，宿主用一个线程收发。双方运行相同的纯 Python 函数，传入 1 MiB，逐字节求和取模，返回 4 字节。计时从派发到主线程收到正确结果。内存按主进程和工作进程在每次交付后同一轮的 `phys_footprint` 之和减去首轮前基线，取最大采样值。回收值在解释器空闲退出或子进程终止后采集。

| 执行方式 | 首次 ms | 热态 P50 / P95 ms | 最大心跳间隔 P50 / P95 ms | 内存增量 MiB | 回收后增量 MiB |
|---|---:|---:|---:|---:|---:|
| 同进程独立解释器 | 23.365 | 15.331 / 15.610 | 2.536 / 2.549 | 5.16 | 2.11 |
| 独立进程 | 24.561 | 15.341 / 15.584 | 2.516 / 2.524 | 7.97 | 0.03 |

两者热态表现接近，独立进程退出后回收更彻底。该结果只覆盖单任务、单工作单元和这组输入输出，未包含常驻桌面、Servo、完整插件导入或多个解释器竞争。打包版仅验证了模拟冻结标志下的工作线程分支。共享进程无法提供任意代码的安全隔离。

#### 积压与稳定性

- 暂停主线程投递，连续 4 轮每轮产生 32 个 1 MiB 结果并卸载插件，最后才统一执行投递队列。卸载后旧版有 128 个结果仍可通过弱引用访问，本轮为 0。进程最大采样增量从 131.86 MiB 降到 32.27 MiB，新版首轮之后保持平稳。对象可回收不保证系统立即回收相同大小的物理内存。
- 单独连续试载 10,000 次，8,000 次提交、2,000 次中止，核对实际任务序列，清理后旧分支弱引用存活数为 0。进程起点 82.64 MiB，结束 83.11 MiB。另跑 10,000 次三级服务的发布和撤销，核对旧句柄失效和实现释放。以上循环没有长时间桌面运行时的其它负载。

```bash
QT_QPA_PLATFORM=offscreen DRIFOX_GENERATION_CYCLES=10000 .venv/bin/python -m pytest -qs \
  tests/perf/test_plugin_execution_runtime.py tests/perf/test_plugin_services.py \
  tests/perf/test_plugin_batch_reload.py tests/perf/test_plugin_component_slices.py \
  tests/perf/test_plugin_watch_delivery.py
```


<a id="service-chain-20261226"></a>

### 三级服务依赖与定向更新实测

本机 macOS arm64，Python 3.14.6，Node 25.8.1，`@cordisjs/core` 3.18.1。时间单位为毫秒。每个表格单元格取三次独立运行对应分位数的中位数。

#### 发布、派生、消费和撤销

先登记使用方和中间插件，最后发布根服务。中间插件读取版本字符串后发布一个大写转换服务。所有使用方各调用一次，随后撤销根服务。两侧逐轮核对启动、结果和清理顺序，验证重复撤销无副作用且两个服务都已消失。每轮计时从发布开始，到首次撤销返回结束。预热 20 轮，测 100 轮。Node 在轮次之间让出事件循环，等待时间不计入。

| 末端使用方 | DriFox P50 | DriFox P95 | Cordis P50 | Cordis P95 |
|---:|---:|---:|---:|---:|
| 1 | 0.0630 | 0.0747 | 0.2929 | 0.3341 |
| 128 | 1.0368 | 1.1486 | 9.3344 | 9.7485 |

DriFox 走工具入口的 `caps.provide`、`caps.inject` 和 `ready.provide`。Cordis 走 `Context.set`、`inject` 与 `effect`。结果只适用于这个同步调用序列。两侧代理、调度及运行时不同，未测磁盘加载、异步任务完成、界面绘制或整个框架的吞吐量。

#### 索引能省下多少开销

以 `e7b2151d8` 的两份独立源码为对照。线性版本仅将 `CapabilityRegistry._providers_changed` 的候选选择改为 `tuple(self._live_specs.items())`，保留其余检查。索引版本按服务 ID 和入口查找相关声明。两组都维护索引，因此这里仅测更新路径，不计索引构建。运行顺序为线性、索引、索引、线性、线性、索引。每个进程每场景 121 轮，取最后 100 轮。这里使用单层服务，逐轮检查回调次数、版本和无关依赖没有启动。

| 无关等待项 | 相关使用方 | 线性 P50 | 索引 P50 | 线性 P95 | 索引 P95 |
|---:|---:|---:|---:|---:|---:|
| 0 | 1 | 0.0235 | 0.0261 | 0.0258 | 0.0294 |
| 1,024 | 1 | 0.2194 | 0.0258 | 0.2863 | 0.0284 |
| 1,024 | 128 | 1.2070 | 1.0326 | 1.3178 | 1.1542 |

没有无关等待者时，索引增加约 2.6 微秒的中位耗时。存在 1,024 个无关等待项、只有 1 个相关使用方时，中位耗时降低约 88%。每个活跃声明持有服务索引桶，反向索引弱引用规格。回归覆盖缓存淘汰、旧池持续更新和最后一个池释放后的索引回收。

#### 复测

在 DriFox 根目录执行。`--cordis-project` 指向已经安装相应包的本地 Node 项目，省略它只运行 DriFox。

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest -q tests/plugins/test_plugin_services.py tests/plugins/test_service_reload.py
.venv/bin/python -m pytest -qs tests/perf/test_plugin_services.py
.venv/bin/python -m benchmarks.bench_plugin_service_chain --cordis-project ../../Itera
```

长链和宽度单独做行为检查。320 层依赖连续两次启动和逆序清理，32 个分支汇合后只启动一个消费方。另外用 `test_service_lifecycle_releases_old_generations` 持续运行 10,000 轮。保留原池、订阅和最近一次旧句柄，每 1,000 轮核对启动清理计数、旧函数弱引用、作用域清理动作和服务名占用。以上行为检查均不计入速度对照。详见[服务契约和故障处理](../plugins/capabilities.md#plugin-services)。

<a id="plugin-component-slices-20261226"></a>

### 2026-12-26 · 插件文件监听与组件分片

本机 macOS、Python 3.14、Qt offscreen。以工作树改动前副本为基准，在同一副本上只替换宿主调度实现。按旧新、新旧、旧新顺序启动六个独立进程，分别使用临时数据目录。下表为各组三轮 P50、P95 的中位数，单位 ms。对照测于补充分片中途更换清单检查之前，不包含并行开发的 UI 子模块预编译和能力注册表改动。

| 场景 | 旧 P50 | 新 P50 | 旧 P95 | 新 P95 |
|---|---:|---:|---:|---:|
| 保存工具入口到新实现可调用 | 108.90 | 62.68 | 117.43 | 81.90 |
| 保存 UI 入口到新按钮提示可读 | 93.93 | 55.29 | 100.45 | 61.64 |
| 大工具保存期间每次最长 Qt 心跳间隔 | 10.50 | 10.79 | 13.04 | 14.10 |
| 大 UI 保存期间每次最长 Qt 心跳间隔 | 8.67 | 7.88 | 10.54 | 9.49 |
| 六个慢组件每次最长 Qt 调度间隔 | 23.05 | 8.75 | 23.35 | 8.82 |
| 六个慢组件整批完成 | 23.05 | 25.23 | 23.35 | 25.49 |
| 16 个插件共 48 项轻量分派 | 2.28 | 2.39 | 2.96 | 3.02 |

工具与 UI 分别含 1,500 和 500 个函数。每轮预热后真实写盘 15 次，经 watchfiles 和 Qt 到达宿主，逐次核对新版本。12 次快速连续保存的用例每轮只触发一次。六组件场景使用真实宿主和注册表，每个测试回调模拟阻塞 3 ms，Qt 定时器周期 1 ms，预热后测量 25 次。分片换来更频繁的调度机会，代价是整批完成时间增加约 2.18 ms。单个大工具的最长心跳间隔没有改善。离屏定时器间隔不能代表桌面实际帧率。

复测用例位于 `tests/perf/`，执行时加 `QT_QPA_PLATFORM=offscreen` 及 `pytest -q -s`。覆盖 `test_plugin_large_save.py`、`test_plugin_watch_delivery.py`、`test_plugin_reload_isolation.py::test_changed_large_ui_entry`、`test_plugin_batch_reload.py`、`test_plugin_component_slices.py`、`test_plugin_reload_real.py` 和 `test_plugin_ui_reload.py`。集成版本另跑能力批量重绑、规模、热路径、运行时和跨插件服务，共 22 项通过。四个能力同时更新时 128 个订阅各重建一次，未观察到混合版本。

#### 同负载的服务启停对照

本机已有 `@cordisjs/core` 3.18.1，Node 25.8.1，Python 3.14.6。两边均预先挂起无关依赖，再发布一个返回版本号的服务，让每个订阅取值一次，撤销服务并同步清理。每轮断言启动、清理的版本与次数一致，无关订阅不被触发。每进程每场景 121 次，去掉前 21 次。两边按 AB、BA、AB 顺序启动独立进程，取各组三轮分位数的中位数，单位 ms。

| 无关等待项 | 相关订阅 | DriFox P50 | Cordis P50 | DriFox P95 | Cordis P95 |
|---:|---:|---:|---:|---:|---:|
| 0 | 1 | 0.0258 | 0.1122 | 0.0281 | 0.1833 |
| 1024 | 1 | 0.0248 | 0.1632 | 0.0331 | 0.2691 |
| 1024 | 128 | 0.9871 | 5.5680 | 1.1552 | 6.5603 |

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -qs tests/perf/test_plugin_services.py
node tests/perf/bench_cordis_service.cjs /path/to/project-with-cordis
```

DriFox 测工具入口的 `provide` / `inject`，Cordis 测 `Context.set` / `inject` / `effect`。各自内部实现和运行时成本不同。只比较该同步调用序列，未覆盖异步清理、文件重载、UI 渲染、完整插件生命周期和安全隔离。

### 2026-12-26 · 项目切换首帧

切项目时，右侧对话视图会重新绑定会话。重复选中同一页时保持绘制，只有真正换页才延迟首绘。原生首页继续显示原有的狐狸和问候语，各项目独立恢复草稿与附件。插件页在新会话绑定后按目标项目刷新。侧栏普通跨项目新建只创建一次会话。

macOS、PyQt5 离屏主窗口对照覆盖项目菜单 3 次、侧栏新建入口 2 次。每次在切换返回当帧和后续 5 个时刻抓取整窗，分别检查欢迎内容和输入区。修复前 5 次首帧两处均空白，单独关闭延迟首绘后输入区保持可见，欢迎内容仍有 4 次空白。修复后 30 张采样帧中两处均有内容。另用可控引擎验证从生成中的对话切走，旧会话可在后台完成。实际桌面合成未测。

回归覆盖 `tests/widgets/test_deferred_paint_stack.py`、`tests/ui/test_welcome_layout.py` 和 `tests/ui/test_unified_session_flow.py`。

<a id="plugin-reload-20261226"></a>

### 2026-12-26 · 插件重载和能力池

2026-12-26，macOS arm64，Python 3.14.6，PyQt5 离屏平台。对照为 `6452fc49f` 的独立源码目录，实验为本机同期工作区，包含并行开发的变更。两侧使用同一解释器、相同临时磁盘插件与独立应用数据目录。每个基准使用独立的 pytest 进程，按旧新、新旧、旧新顺序交替运行三轮。表中为三轮各自 P50 的中位数，单位为毫秒。每次先核对注册结果再统计时间。

| 场景 | 对照每轮 P50 | 实验每轮 P50 | 对照中位数 | 实验中位数 |
|---|---|---|---:|---:|
| 6 插件、12 组件，每轮 10 批 | 84.45 / 62.11 / 54.02 | 1.68 / 1.73 / 1.59 | 62.11 | 1.68 |
| 80 插件的 640 个路径，每轮 5 批 | 246.64 / 245.63 / 239.41 | 0.43 / 0.44 / 0.41 | 245.63 | 0.43 |
| UI 入口和 12 个未改的子模块，每轮 25 次 | 7.65 / 6.85 / 7.28 | 0.94 / 0.89 / 0.93 | 7.28 | 0.93 |
| 单工具文件，每轮 25 次 | 0.65 / 0.55 / 0.52 | 0.56 / 0.56 / 0.62 | 0.55 | 0.56 |
| 单插件清单，每轮 25 次 | 0.66 / 0.59 / 0.64 | 0.60 / 0.56 / 0.89 | 0.64 | 0.60 |

#### 如何解读

- 批量场景执行磁盘插件重扫、模块清理和 Qt 调度，技能和命令的实际业务处理用轻量回调替代。每批扫描从 12 次减少到 6 次，12 个组件均执行。三轮中观测到的最长 Qt 心跳间隔分别为 105.87、75.37、70.38 ms 与 2.03、2.06、1.86 ms。单个慢插件仍可能超过分片预算。
- 路径测试只测内存索引查找、分组和信号发出，未计入查磁盘版本或等待操作系统事件。UI 测试使用正式注册表和输入按钮，每个子模块含 50 个简单函数。每轮都验证新版本，未测用户窗口绘制。另一个清理测试连续加载 120 版子模块，卸载后检查清理回调恰好各执行一次，强制回收后 120 个子模块及对应代码对象的弱引用均失效。
- 单工具和清单从宿主收到事件开始计时。每次分别加载 1 个和 2 个模块，单工具时延基本持平。能力池的生命周期校验有代价。每轮重复 2,000 次的均值再取三轮中位数，无窗口显式建池缓存命中从 0.15 增至 0.22 微秒，缓存能力取值从 0.05 增至 0.08 微秒。
- 监听另测。以真实 watchfiles 和临时工具注册表观察写盘到新实现可调用所需时间。100 ms 静默步长的一轮是 234.1、199.9、209.6 ms。50 ms 步长的三轮是 100.1、111.2、101.8 / 122.5、111.6、112.2 / 100.8、100.9、110.8 ms。每轮另有 12 次紧邻写入，均合并成一次发布，最终版本正确。此处比较的是同一轮开发中的两种监听参数，不能当作最初提交的耗时。
- 数据仅覆盖这台机器的离屏场景。未测大规模真实项目、桌面合成帧率或 Cordis 同负载表现。

复测入口见 `tests/perf/test_plugin_reload_burst.py`、`test_plugin_reload_real.py`、`test_plugin_ui_reload.py`、`test_plugin_watch_delivery.py` 和 `test_capability_pool_bench.py`。回测旧版时仅去掉新增的每插件一次扫描断言，UI 仅运行 `test_ui_module_reload`。详见[重载规则](../plugins/plugin-reload.md)。

### 2026-12-26 · Web 会话树与活动侧栏

默认展开的会话树来自 `history-manager` 的 Web 页面。时间与操作按钮共用一列，状态点固定在右侧。移入普通会话时不再扫描全列表重算列宽和状态点。短时间标签旁的长标题会较早渐隐。用本地 Servo 离屏检查，样例标题宽度变化从 9–13 px 降到 0，运行中和待回答状态点位移从 22 px 降到 0。测试覆盖普通、运行、待回答、报错、未读五种状态及分隔条拖动。

Web 页显示期间，新活动会话只登记状态，暂停原生行定时器并跳过隐藏列表排版。折叠图标栏、插件卸载回退和显式原生树模式仍能显示原生行。已创建的行会复用。对挂载 Web 页的 TabPanel 批量添加 50 个模拟流式会话并收起、再展开，旧、新、新、旧分进程各做 7 次。隐藏 Qt 行从 50 个降为 0 个。两轮批量添加的同步耗时中位数从 6.82 / 8.85 ms 降为 0.08 / 0.08 ms，随后首次收起从 2.21 / 2.35 ms 增到 7.99 / 7.92 ms。仅计宿主调用，不含后续绘制或屏幕合成。

回归入口为 `tests/plugins/test_sidebar_history.py` 和 `tests/plugins/test_history_splitter.py`。

### 2026-12-26 · 原生侧栏行、跨回复定位和选模键盘操作

- 以下悬停数据只测独立的 Qt `TabItem`，不涉及 Web 会话树。原生回退列表和旧工作区树分别为行尾操作保留 26、52 px。按钮按需创建，标题、摘要和时间不随悬停跳动。快速掠过时从当前亮度反向，时长随剩余色差缩短。折叠时释放空间，隐藏行撤销关闭确认。
- 常驻插件调整顺序时复用现有行。回调按当前注册项分发，图标或标题变化时替换对应行，装配失败的条目下次刷新重试。热重载同名插件后旧回调不再执行。
- 同一查询跨回复往返时复用完整的高亮片段。改写正文、切换工具、清空搜索时作废。停止滚动跟随后，已排队的贴底检查不能重新启动跟随。选模支持 Page Up / Page Down，键盘短线和生效勾选分别表示待确认和当前选择，减少动效时直接显示。
- 模型元数据采用紧凑 JSON，写完同目录临时文件再原子替换。4,000 个合成模型的缓存从 6,014,585 B 减到 5,122,541 B。

macOS arm64、Python 3.14.6、Qt 离屏和本地 Servo。分进程按旧、新、新、旧顺序对照本轮相关代码段，表内为两轮各自的中位数，单位为 ms。悬停计时关闭动效。选模方向键本组多花 0.27 ms，未确认该操作提速。10,000 处匹配的单文本节点首次定位仍需约 77 ms。

| 操作 | 修改前两轮 | 修改后两轮 |
| --- | ---: | ---: |
| 1,200 处匹配首次定位 | 48.50 / 48.98 | 41.95 / 44.66 |
| 返回原回复并定位 | 56.74 / 51.94 | 0.82 / 0.87 |
| 离开回复取消当前强调 | 56.89 / 53.29 | 0.60 / 0.65 |
| Qt 树行移入再移出 | 0.996 / 0.977 | 0.196 / 0.183 |
| Qt 列表行移入再移出 | 0.407 / 0.340 | 0.128 / 0.127 |
| 20 个常驻入口，固定或取消固定 | 7.00 / 6.94 | 1.08 / 0.67 |
| 模型缓存写入 | 45.10 / 45.11 | 12.48 / 12.58 |
| 600 个模型，方向键 | 2.94 / 2.94 | 3.21 / 3.21 |

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -q tests/widgets/test_{interaction_continuity,message_search,picker_window,main_widget_scroll_anchor,tab_panel_capsule_color,tab_panel_divider_theme}.py tests/plugins/test_sidebar_badge.py tests/core/test_model_cache_write.py
.venv/bin/python -m pytest -qs tests/perf/test_interaction_reuse_costs.py
.venv/bin/python -m pytest -qm ui tests/ui/test_{history_first_paint,scroll_stability,compact_group_scroll,message_search_flow,settings_first_use,sidebar_drag_live}.py
```

### 2026-12-26 · 批量附件、长草稿、消息排版与用量浮层

- 输入框按一次粘贴合并文档编辑和草稿通知。紧接着键入的文字可以单独撤销。重做时只从恢复的文件胶囊读取路径。长草稿连续尾写复用展开结果，遇到中间编辑、对象或版本不一致时重新展开。
- 图片标签先显示文件名和图标，单个后台线程读取缩略图，主线程转换为 QPixmap。20 px 图标槽和悬浮预览共用同一份图像。隐藏后取消待处理任务，旧回调不覆盖新图。缩略图淡入与用量条的分界线过渡共用 120 ms 动效配置，支持关闭动效。
- 上下文和套餐浮层共用进度条与屏幕边界定位。数字独立右对齐，更新时复用明细行。固定扩展集下的 Markdown 纯文本节点跳过行内匹配，含语法的节点走完整解析。
- 回到底部按钮按已排版的内容底判断离底。单独收到滚动上界变化时最多排队一次，24 ms 后复查。滚动值发生变化则立即刷新。一次 4.8 万字自动跟随探针中，淡入淡出调用从 370 次降至 0 次。另有整窗用例覆盖手动上滚、点击回底、开关动效和折叠。

macOS Qt 离屏，使用修改前保存的相关模块和当前实现按旧、新、新、旧顺序分进程跑相同基准。同步调用取两轮 P50 的中位数，图片取每种实现 6 次的中位数，单位为毫秒。每次粘贴 80 个文件的草稿通知从 160 次降为 1 次。

| 操作 | 修改前 | 修改后 |
| --- | ---: | ---: |
| 80 个本地文件粘贴到输入框 | 241.29 | 6.68 |
| 12 张 4K PNG 从创建附件标签到首次抓图 | 221.35 | 6.70 |
| 同一批图片全部缩略图就绪，未计淡入 | 221.35 | 222.15 |
| 5000 行带附件草稿末尾输入 | 0.891 | 0.173 |
| 悬停中刷新上下文用量和缓存 | 4.874 | 0.362 |
| 1500 项普通 Markdown 列表转换 | 21.60 | 8.34 |
| 9.6 万字符混排转换 | 38.59 | 24.12 |

整窗 80 轮会话和 4.8 万字符流式回复，用 8 ms 定时器测事件循环。最后两次首屏、会话切换、滚动、流式、历史、调宽均无 ≥50 ms 间隔，流式最大间隔分别为 30.8 和 32.3 ms，历史为 39.5 和 32.8 ms。较早的中间版本曾测到 101.1 ms。两次流式结束时主进程 RSS 为 297.9 和 232.4 MiB，初测为 154.9 MiB。共享工作区有并行修改和垃圾回收时机差异，整窗指标不用于归因，未证明内存下降或桌面合成帧率。打字探针结束时调用窗口完整清理，连续三次正常退出。

另用两个独立进程加载前后版本的相关 UI 模块，流式结束后各执行两轮延迟删除和垃圾回收。前后主进程 RSS 分别为 296.0 和 237.1 MiB，存活消息卡分别为 21 和 19 张，正文视图均为 10 个。卡片数量不同且未统计 Servo 子进程，保留原始读数供排查。分组回归通过 455 项控件与核心测试、151 项整窗测试和 36 项性能测试，整窗另有 7 项跳过、1 项未选中。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -qs tests/perf/test_ui_feedback_costs.py
.venv/bin/python -m pytest -q tests/widgets/test_{attachment_feedback,usage_feedback,render_plain_nodes,main_widget_scroll_anchor}.py
.venv/bin/python -m pytest -qm ui tests/ui/test_{attachment_feedback,screenshot_annotation,jump_button_frames,long_reply_finish}.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 80 --stream-chars 48000 --rounds 2
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
```

### 2026-12-26 · 页面与插件网格、模型列表和悬浮提示

- 顶栏「更多页面」与侧栏「插件扩展」共用网格。当前页用主题色短线标示，键盘焦点另有描边。方向键、Home、End、PageUp、PageDown 移动，回车或空格确认，Esc 退出。悬停按当前进度反向，关闭动效时直接落定。长标题显示省略号，完整文字保留在悬浮提示和辅助名称中。
- 一屏放得下的菜单跳过滚动容器。长菜单初次展开只露出完整行，选中页自动滚入视口。大网格按可见范围复用按钮，图标首次用到时才加载。关闭页面不关菜单，按住后滚动不会误触新条目。插件创建入口固定在顶部。悬浮提示直接放行无关的布局与绘制事件。
- 原生模型列表同步写入完整数据，已有列表批量头插时合并布局。可见大表首批建行也使用约 5 ms 的时间预算。常规窗口保留 36 个行控件，超高窗口按视口扩大缓存，保护焦点和邻行。排序和多选仍依赖列表数据，重建时恢复开关与重复提示。过滤或批量删除后，父容器重排前的多余空间留在表尾，防止表头把结果挤出视口。

macOS、Python 3.14.6、Qt offscreen。按旧、新、新、旧顺序启动独立进程，旧版从 `f6b08001d` 读取 `custom_title_bar.py`、`tab_panel.py`、`model_list_edit_dialog.py`，提示过滤器用增加事件筛选前的同机快照，其余依赖共用工作区。表中为两轮各自中位数的范围。菜单和模型批处理每轮各 14 次，去掉前两次，包含控件实际绘制。菜单用同一组预置图标，未计入扫描插件目录。模型首屏在 920 × 475 的外层滚动区内等待建行计时器停止，检查视口内控件就绪并抓图。机器负载和并行修改会影响耗时。

| 操作 | 改前 ms | 改后 ms |
| --- | ---: | ---: |
| 打开 24 个插件 | 3.64–4.67 | 1.79–2.55 |
| 打开 240 个插件 | 31.65–38.81 | 1.88–1.96 |
| 打开 24 个页面 | 2.45–2.51 | 2.35–2.91 |
| 24 个页面中关闭一页 | 1.31–1.43 | 1.06–1.26 |
| 打开 120 个页面 | 6.85–8.14 | 3.59–4.00 |
| 120 个页面中关闭一页 | 2.33–3.17 | 1.23–1.24 |
| 重载 1000 个模型至首屏可用 | 47.95–48.23 | 11.93–14.53 |
| 已有 1000 个模型，再加 1000 个至首屏可用 | 147.05–166.70 | 12.36–13.03 |
| 48 次跨屏跳转，单次到控件可用 | 13.46–14.02 | 11.87–12.32 |
| 提示过滤器收到 1000 次布局和绘制事件，仅计回调 | 3.887–3.894 | 0.140–0.154 |

48 次跨屏跳转后，挂载模型行从 415 减至 36，编辑器子控件从 5421 减至 495。240 个插件的菜单在 370 px 限高下保留 18 个网格按钮。24 页菜单首开耗时有重叠，未观察到稳定提速。控件数量不能换算成整机内存节省，Qt 离屏测试也无法验证桌面合成、实体滚轮和输入法。

整窗观察另计。180 轮会话和 96,000 字符的模拟输出，首屏、切换、滚动、生成、历史、布局各跑两遍。末次 12 段主线程心跳 P95 为 9.1–10.3 ms，最大间隔 45.9 ms 出现在滚动。首次采样的流式场景有两次 ≥50 ms，最长 62.6 ms，末次两轮流式最长 27.4、25.4 ms。共享工作区有并行修改，早先的停顿没有稳定复现，不能归因于特定改动。心跳间隔也不等同于显示器帧时间。

500 字符加 `@app` 的打字探针有一次在写出结果后异常退出（139）。与整窗夹具对齐后，探针跳过联网更新、等待监测线程停止，在 QApplication 销毁前处理延迟删除。开启 faulthandler 后连续 5 次正常退出，普通输入单键 P95 为 1.44–1.82 ms，初测为 1.49 ms，未观察到稳定加速。原始异常没有足够的栈信息确认原因。调整仅作用于基准，不改变正式客户端的更新策略。

搜索回归使用本地 Servo 宿主。长日志只有一个文本节点且未发生变更时，清空高亮可一次合并标记。若存在其他子节点、跨标签匹配或观察到正文更新，沿用逐节点还原，保留链接和新增内容。对 10,000 个匹配在多处定位后清空，旧、新、新、旧四轮脚本耗时分别为 9.19、4.72、4.34、10.43 ms，未计清空后的排版。首次定位末尾附近的匹配仍然偏慢，一次分段采样总计 67.0 ms，其中滚入视口时同步布局占 57.5 ms。最后一轮独立基准首次 76.7 ms，连续定位中位 0.85 ms。未通过跳过滚动或减少标记来降低测量值。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -q tests/widgets/test_{grid_navigation,popup_feedback,model_list_editor,model_list_editor_batch,simple_hover_tooltip,scroll_native_bar_policy}.py
.venv/bin/python -m pytest -qs tests/perf/test_{grid_navigation,command_and_model_scroll,tooltip_costs}.py
.venv/bin/python -m pytest -qs tests/widgets/test_message_search.py tests/ui/test_message_search_flow.py tests/perf/test_chat_interaction_costs.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 180 --stream-chars 96000 --rounds 4 --repeat 2
.venv/bin/python benchmarks/bench_typing.py --chars 500 --with-mention
```

### 2026-12-26 · 流式表格和列表、设置页操作反馈

连续长表格、单层无序列表按已完成行复用 Markdown 结果。保留末行和表头用于补全，遇到跨行语法、协议标签或结构变化时退回完整转换。Servo 保留表格滚动容器和稳定行。列表还有逐字显示任务时从完整内容接续。宿主仍发送完整尾段 HTML。

同一版本在 macOS Qt 离屏环境连续运行三次，取各项统计值的中位数，单位为毫秒。Python 每包 120 字符，只切换 Markdown 转换方式。Servo 在同一张真实消息卡上交错运行完整替换和行复用，从 100 行逐行追加到 110 行，关闭逐字动画并强制排版。

| 操作 | 完整处理 | 复用已完成行 |
| --- | ---: | ---: |
| 420 行表格，Python 同步更新 P95 | 20.107 | 0.677 |
| 390 项列表，Python 同步更新 P95 | 9.513 | 0.534 |
| 表格，Servo 更新含排版中位数 | 42.62 | 5.06 |
| 列表，Servo 更新含排版中位数 | 19.54 | 2.61 |

两组测量分别覆盖主线程和网页端，均不含桌面合成。模型页勾选和清空在 360、490、790 逻辑像素宽度下行位移均为 0。批量操作只对悬停或聚焦的行创建过渡。按压、开关和排序箭头跟随宿主动效设置。切换深浅色时同步网页原生控件的配色并保留勾选行。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -qs tests/perf/test_streaming_row_costs.py tests/widgets/test_streaming_markdown_rows.py tests/widgets/test_model_list_feedback.py
```

### 2026-12-26 · 强制停止时的回复位置

助手卡片的 Servo 分块渲染在中断时直接提交最终分组和正文，高度回报切换到新的排版代次。Qt 在同一轮布局里更新卡片、列表对齐和滚动位置。新画面到达前，只将确实包含原末行的绘制带贴住页脚。若整卡的确认帧全部丢失，可见卡片在 400 ms 检查窗口结束时请求一次补绘。正常完成和用户主动点击折叠框仍沿用原有过渡。

macOS Qt 离屏，使用 `tests/ui/test_message_stop_frames.py` 中的模拟引擎和真实停止按钮，在同一工作区仅切换本次修复，分别运行三次。计时从 `MessageCard.finish_streaming` 入口开始，到首次出现满足下列条件的正文绘制帧为止。正文控件高度已到最终值（误差不超过 2 个逻辑像素），绘制带已完成切换，且末行色带仍可见。下表报告中位数，不衡量模型取消、后台保存或桌面合成的耗时。回归用例检查中间帧与终态，不以机器耗时作为通过条件。

| 停止场景 | 改前 | 改后 |
| --- | ---: | ---: |
| 聚焦总结，18 轮过程说明与工具，收起后不足一屏 | 312.6 ms | 26.8 ms |
| 简洁，18 轮思考与工具，另有工具正在执行 | 420.7 ms | 17.4 ms |
| 聚焦总结，90 段纯文字，排版后仍需滚动 | 1081.8 ms | 23.0 ms |

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q -m ui tests/ui/test_message_stop_frames.py
```

### 2026-12-26 · 原生项目树、文件补全、长草稿与模型列表

- 原生树按实际布局位置复用历史行，两侧各多留两行，活动会话和团队组件保留原实例。工作树路径在每次刷新内去重，只探测会显示的条目。图钉常留位置，悬停时下方的时间列保持不动。窄栏无项目图标时以会话标题首字保留点击入口。
- 文件补全用 24 行覆盖全量滚动范围，Home、End 和分组跳转直接定位。相同结果刷新保留滚动位置。选中提示和悬停只重绘局部，反向沿用当前透明度。纯文本长草稿按 Qt 文档版本和 UTF-16 偏移复用末尾输入前的内容。
- 模型列表保留完整数据和原顺序。首屏之外先绘制模型名，再通过外部滚动区的实际可见范围分批挂载开关和能力信息。已经访问过的模型行会保留。
- macOS Qt 离屏，同一套脚本交替测量 `6060e3162` 和共享工作区各三轮，取每轮 P50 的中位数。160 条原生历史记录的收起再展开 75.976 → 1.268 ms，挂载 160 → 15 行。2 万文件交替使用两个与或组合查询 10.115 → 3.093 ms，方向键往返 0.999 → 0.020 ms。5000 行长草稿带监听末尾追加 1.817 → 0.354 ms。以上只计同步调用。
- 240 个模型在 900 × 450 外层滚动区内，从构造到首屏建行空闲并抓图的三轮中位数 340.5 → 90.9 ms，挂载 240 → 12 行。首次直接滚到末行并等控件可用 3.3 → 12.1 ms，含轮询和抓图。多项并行改动会影响耗时，未验证原生合成和实体输入。
- 最新一轮 Qt 离屏联跑通过 455 项控件测试、107 项整窗测试和 11 项交互基准。整窗另有 2 项平台跳过、1 项未选中。历史首屏按卡片 ID 比较相邻两帧连续可见正文的位置，短历史、长历史和欢迎页入口的最大位移均为 0 px。
- 整窗探针仍有长停顿。三轮 48,000 字符流式场景的主线程心跳最大间隔分别为 131、340、38 ms，历史场景为 411、27、43 ms。采样期间系统负载和历史脚本都有变化，未据此归因或认定流畅度达标。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -q tests/widgets/test_{ui_list_interactions,tree_specs_activity_rows,file_mention_perf}.py
.venv/bin/python -m pytest -q -s tests/perf/test_ui_navigation.py tests/perf/test_ui_interactions.py -k 'navigation or large_draft_with_listener or model_editor_batches'
```

### 2026-12-26 · 聊天区首次溢出、会话查找、@ 首次展开与边缘书签

- 主窗口实测，跨过一屏时聊天区由 762 px 变为 754 px。现在为主题滚动条预留 8 px，单屏时不画滑块。原生拖动、按页滚动和阅读锚点沿用既有路径。文件更改统计会利用窄窗口隐藏标签图标后腾出的宽度。
- 贴底补偿仅允许最近一次延迟检查生效。重置会话跟随、向上阅读和跳转时清除旧检查，避免过期回调在新视口上重新开启自动跟随。
- 搜索条在窄窗口优先保留输入、清除、上一处、下一处和关闭。计数收起时仍提供提示和辅助描述。用户消息按文档版本复用 UTF-16 选区。网页复用一组完整的高亮片段，DOM 变更、切换工具、改查询或清空时释放。书签从当前填色进度反向，切换预览、隐藏或减少动效时直接落到目标状态。
- 流式正文只复用换行处已完整闭合的围栏前缀。内容改写、回退或重置时重新核对。未闭合段仍检查渲染插件的变化。文件补全的忽略规则、排序和冷缓存会话读取由扫描线程处理，目录代次和项目在回到主线程后核验。首次等待显示三点，已有列表刷新时保持高度，关闭后迟到的结果不会重开面板。

本机 macOS、Python 3.14.6、Qt 离屏。对照轮次采用旧、新、新、旧顺序，在独立进程中从 6060e3162 取旧搜索与事件过滤逻辑，流式只切换是否复用围栏扫描状态。下表给出两轮各自的结果范围。并行构建影响墙钟时间，字符数和节点复用由行为测试单独验证。

| 固定输入 | 旧路径 | 调整后 |
| --- | ---: | ---: |
| 9.6 万字混排，800 包累计交给围栏正则的字符数 | 76,874,959 | 76,554 |
| 同一输入最后 200 次更新的中位耗时 | 1.30–1.55 ms | 0.41–0.42 ms |
| Servo 回复 1,200 处匹配，连续定位中位耗时 | 72.78–75.84 ms | 1.55–1.75 ms |
| 用户消息 5 万处匹配，连续定位中位耗时 | 5.18–6.23 ms | 0.025–0.027 ms |

后续针对单个长文本节点的探针显示，定位第 10,000 处时，反复读取 DOM 文本长度会放大开销。改为每个节点仅读一次字符串。首次定位仍包含排版和滚动成本。以独立进程启动 @ 时，Qt 首次解析中文字体也可能出现超过 100 ms 的停顿。整窗和单控件应分别采样。

~~~sh
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -qs tests/perf/test_chat_interaction_costs.py
.venv/bin/python -m pytest -q tests/perf/test_servo_prose_frames.py tests/perf/test_servo_stream_cadence.py
.venv/bin/python -m pytest -qs -m ui tests/ui/test_chat_width_on_overflow.py tests/ui/test_mention_first_use.py tests/ui/test_message_search_flow.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 80 --stream-chars 48000 --rounds 3
~~~

### 2026-12-26 · 输入焦点、草稿收起与左侧卡片的中途反向

输入卡和工具栏用同一圈圆角边框，直接绘制主题底色。焦点过渡为 120 ms，底色不变时只更新外圈，底色改变时刷新整块。主题切换和减少动态效果均可直接落到目标。插件替换单个模块时保留原有样式表路径。回复页脚的按压反馈不改变按钮占位，快速移出从当前颜色返回。新消息复用已有的入场效果，避免重复创建透明度效果和回调持有已丢弃卡片。

系统卡片开合使用外层布局的实际高度。连续打开时保留完整草稿高度，收起时文字先淡出，反向时沿用当前尺寸。左侧卡片关闭途中重新打开会取消退场。切会话期间避免把分隔条的临时宽度写回侧栏。回归曾测得关闭后恢复到 308 px，又被 250 ms 的延迟回调拉回 420 px。

| 长草稿聚焦，Qt 离屏缩放 | 整块重绘中位 / P95（ms） | 外圈重绘中位 / P95（ms） |
| --- | ---: | ---: |
| 1 倍 | 3.161 / 3.914 | 0.519 / 0.922 |
| 1.5 倍 | 5.578 / 6.379 | 1.910 / 2.561 |
| 2 倍 | 6.823 / 27.329 | 1.335 / 3.409 |

每档在同一主窗口交替全量和局部刷新，浅色主题下每次推进 6 帧。去掉 4 次预热后每组 132 帧。上表这轮编辑器视口、模型按钮、发送键各自的 Paint 事件均由 132 次降至 0 次。计时包含当前 Qt 事件处理，其他任务会影响尾部耗时。测试按控件绘制次数比较，不锁定机器耗时或桌面帧率。

单独测量主窗口焦点样式切换，4 次预热后计 40 次同步调用，P95 从 2.103 ms 降至 0.040 ms，另一次复测 0.091 ms。切入焦点时应用内同步 StyleChange 通知从 66 次降至 0 次。该项计时不含后续动画绘制。

同一共享工作树的整窗复测采用 40 轮历史、48,000 字分块回复。首屏、切换、滚动、流式、历史加载、布局的 8 ms 主线程心跳间隔 P95 依次从 14.6、21.7、20.9、12.1、25.6、10.9 ms 变为 9.4、11.7、9.5、9.2、9.7、9.8 ms。超过 50 ms 的间隔从 8 次降至本轮 0 次。260 次模拟按键 P95 从 5.00 降至 1.87 ms，5,000 行草稿同步从 10.019 降至 0.551 ms。页签新建并关闭的 P95 在两轮复测中分别为 0.674 和 1.410 ms，初次为 1.243 ms，尚无稳定改善。

前后批次之间还有同时进行的渲染、草稿、窗口和设置页修改。整窗数据仅用于观察当前版本。流式结束时主进程 RSS 在整套场景中从初次的 140 MiB 变为两次复测的 302、203 MiB。另起进程循环执行流式回复、切新会话和显式回收，三轮回复结束时分别为 135、121、122 MiB，未计独立 Servo 进程。循环中仍有超过 50 ms 的间隔，包含显式回收的开销。不能据此认定内存下降或桌面端卡顿已消失。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
for scale in 1 1.5 2; do
    QT_SCALE_FACTOR=$scale .venv/bin/python -m pytest -q -s -m "ui or perf" tests/ui/test_composer_focus_frames.py
done
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
.venv/bin/python -m pytest -q -s tests/perf/test_ui_interactions.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_left_card_toggle.py tests/ui/test_welcome_layout.py
.venv/bin/python -m pytest -q tests/widgets/test_chat_motion_continuity.py tests/widgets/test_card_insert_fade.py tests/widgets/test_sidebar_tab_switch_width.py
```

### 2026-12-26 · 顶栏切页、工作台开合与搜索、模型选中项和正文折叠

macOS，PyQt5 离屏，使用本地 Servo。保存各功能修改前的源码，在同一工作区交替加载旧版和新版，顺序为旧、新、旧、新。表内两列各列出两次独立运行的中位数，单位均为毫秒。工作区同期有其他界面调整，绝对耗时随系统负载变化。

| 操作及计时边界 | 调整前 | 调整后 |
| --- | ---: | ---: |
| 点击顶栏「聊天」至开始处理页面切换，每轮 8 次 | 237.20 / 239.01 | 17.62 / 17.42 |
| 500 个模型，切换选中项至网页确认版本，预热后每轮 6 次 | 25.42 / 27.15 | 3.41 / 3.73 |
| 工作台搜索命中 120 个插件，方向键移到下一行并读取布局，预热后每轮 32 次 | 24.98 / 27.49 | 1.09 / 1.57 |

- 顶栏只在指示器移动时留出 16 ms 再派发，插件嵌套事件循环中保留点击顺序。同层卡片与工作台共用 5% 宽度、上限 24 px 的位移，使用 80 ms 退场和 120 ms 进场。切回聊天与打开覆盖页仍使用双页推移。派发耗时只测到处理函数入口。
- 模型列表两组都已有按可见范围挂载行的能力。只改选择时保留搜索、滚动、折叠和键盘定位。价格、能力、顺序或图标改变后重发完整目录。隐藏期间更新以及释放页面后重开也校验版本。
- 工作台在嵌入动画期间暂停外框内的布局。以 16 ms 步长推进 1440 × 800 窗口的动画，测试页展开时收到的尺寸变化从 15～16 次降到 2～3 次，收起从 10 次降到 0 次。全屏、反向或瞬切都必须恢复布局。悬停预览采用目标宽度裁剪，在 60、110、150、220 ms 取像素验证已有页面可见且屏幕坐标不漂移。冷启动插件仍需等待自身数据。
- 开始页方向键只移动当前高亮，滚动限制在搜索结果内。在输入法组词时将方向键和回车交还输入法。清单不变时不重建网格，管理列表按需创建。关闭动效时取消位移和颜色过渡。
- 回复正文由 `stepFolds` 逐帧协调高度。移除元素自身额外的 250 ms CSS 高度过渡，保留透明度过渡。逐帧采样曾捕捉到最后一行与页脚的间距从 11 px 变到 14 px，改动后两次各 60 轮开合及中断检查通过。
- 窗口显示前或坐标不变的移动事件不启动拖动节流。隐藏窗口时结束仍在等待防抖的拖动，避免后续系统卡片开合丢失。组合运行时已复现过选模卡打开后项目托盘仍显示，修复后同序列通过。

将开始页滚动限制在插件结果内、固定网页入口和键盘提示后，再按旧、新、旧、新复测。顶栏两组中位数为 239.71 → 18.32 ms 和 236.67 → 17.28 ms，选模为 41.07 → 8.59 ms 和 31.65 → 4.66 ms，工作台方向键为 98.90 → 2.73 ms 和 29.89 → 1.86 ms。第一组旧版方向键 P95 达到 279.40 ms，波动明显，因此保留各组原值，不按最高耗时计算加速比。

整窗额外检查使用 40 轮历史、48,000 字流式输入，每批 40 字、间隔 8 ms。首屏、切换、滚动、流式、历史各重复两次，主线程心跳间隔 P95 为 9.2～11.4 ms。历史加载有一次 59.3 ms 间隔，采样没有捕获明确调用栈。历史场景同期增加了对正文落地的等待，整窗结果只记录当前样本。后台内容增长的测试曾在模拟窗口重新激活前就贴底，独立复测 9 次及同顺序复测均通过，仍需观察。

复查命令如下。离屏采样覆盖 Qt 事件、布局和 Servo 像素，真实桌面合成与实体设备的输入延迟仍需单独验收。

    QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q -s tests/perf/test_desktop_transitions.py
    QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/widgets/test_titlebar_interaction_timing.py tests/widgets/test_model_selection_updates.py tests/widgets/test_workbench_reveal.py tests/widgets/test_workbench_start_navigation.py
    DRIFOX_FOLD_CYCLES=60 QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q -m ui tests/ui/test_message_fold_frames.py

### 2026-12-26 · 整窗设置、供应商模板、侧栏长标题与流式正文

运行环境为 macOS、Qt offscreen、隔离数据目录。以下时间单位均为毫秒。完整主窗口有共享 Servo 宿主，流式分包的局部对照使用测试页记录发往 JS 的内容。工作区并行改动和同期编译会影响计时，尤其是首次打开。此处不给出桌面帧率或全局提速比例。

| 操作 | 修改前 | 修改后 | 测量方式 |
| --- | ---: | ---: | --- |
| 重新打开系统设置 | 22.12 | 4.68 | 主窗开关 9 次，第 2 次访问多个分页，取余下 7 次打开调用中位数 |
| 35 万字末尾未闭合工具块 | 29.064 | 0.924 | 保留可见正文并截去协议块，含构造输入 |
| 160 行长标题重复测宽 | 16.245 | 0.100 | 字体与文字保持不变，遍历所有行的 sizeHint |
| 侧栏滚动绘制 20 帧 | 2.649 | 0.763 | 同一 Qt 标签按 4.5 像素步进并抓取每帧 |
| 262144 字纯文本分包 | 667.89 | 447.10 | 每批 256 字，4 次中位数，两次对照均产生 1024 次 JS 调用 |
| 98304 字混合 Markdown 分包 | 368.86 | 217.76 | 同上，均产生 384 次 JS 调用 |

- 整窗设置从首次构建即挂到专用宿主。全局卡容器管理开关、注册和互斥。重开不换父对象，每次开关各一次 Show 和 Hide。拖动中首次点击设置会保留最后的目标页面。工作台临时遮挡保留表单，真正关闭后重置。
- 供应商列表隐藏时合并刷新。列表与添加模板分开取数。只在列表可见时预热，后台扫描完成后由主线程分批加载图标，每批预算 2 ms。导航操作、搜索高亮、省略、明暗主题和快速返回均沿用现有界面。模板页进入期间若仍在扫描，显示加载提示，允许返回。空配置示例的首次进列表和点击添加在一次复测中分别为 4.4 和 1.24 ms，两者仅统计同步调用，完整模板在后续帧另行核验。有已存配置时仍需解析对应供应商。
- 侧栏长标题只缓存当前滚动行的字形，端点停留期间不逐帧唤醒。缩放、改字及高亮会使测宽缓存失效。主题色以字符串为键做有界缓存，每次提供独立 QColor。树形与列表往返恢复原边距。
- 消息尾部仅在标签位置跟踪嵌套深度。正文和思考的单块追加复用原节点，遇到重写、强制刷新或结构变化走正常重建。用实际 UI 测试另外检查滚动、首屏、会话切换、折叠和工作台。
- 冷启动和并行负载仍有长停顿。整窗设置同一开关脚本的首次打开从 239.4 降至 78.54 ms，另一次切主题后的高负载探针记录到 387 ms。6 个场景各跑两次的中途对照里，流式 8 ms 主线程心跳超过 50 ms 的次数从 5 次降到 2 次，切换会话仍有一次 54.3 ms 间隔。此心跳只反映事件循环空档。

最后使用同样的 40 轮会话和 48000 字流式输入再跑两次。两轮的首屏、切换、滚动、流式、历史和布局场景都未测到超过 50 ms 的主线程心跳间隔。流式的最慢间隔分别为 43.5 和 42.1 ms。260 键输入的 P95 由 2.89 ms 变为 1.71 和 1.42 ms。提及补全的最慢单键为 24.65 和 7.64 ms，仍有波动。

同期历史基准补上了对目标会话正文就绪的等待。旧数据落定时间为 -1，不能作为历史总延迟基线。新数据中切换调用分别为 11.1 和 10.6 ms，含正文落定的总时间为 752.6 和 733.1 ms。主进程结束布局场景时的 RSS 从两轮基线的 255.3 和 162.9 MiB 变为 308.4 和 311.2 MiB。上述读数不含独立 Servo 进程，工作区同期有其他变更，本次未证明内存下降。

可复查的入口如下，耗时只作诊断，功能约束由状态、信号和逐帧测试验证。

    QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q -s tests/perf/test_stream_and_sidebar_costs.py
    QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/widgets/test_settings_fullwindow.py tests/widgets/test_stream_protocol_cut.py tests/widgets/test_elided_label.py tests/utils/test_color_token_cache.py tests/widgets/test_v2_stream_reveal_slice.py
    QT_QPA_PLATFORM=offscreen .venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2

### 2026-12-26 · 选模浮层、设置页测宽与会话切换的中间帧

- 模型总数超过 96 时保留完整检索和键盘导航顺序，仅挂载视口及上下各一屏的行，并保留键盘当前指向的行。当前选择用勾号和主题底色标记，方向键定位用轮廓标记。每次打开浮层均校验高度回报所属的打开序号，过滤上次搜索残留的高度。
- 设置页在每轮二分截短中集中写文本、读宽度。未变化的行复用结果，真实的主题、字号、列宽和搜索变化仍会更新。技能详情将配套文件的相对路径前缀按目录计算，维持目录剪枝、排序、1000 个文件上限及原缓存失效规则。
- 会话切换在原有首屏就绪条件下揭示，淡出前按当前透明度合成一次，随后只绘制快照。慢加载和等待首字共用三点提示，遵循减少动效设置。回复页脚波形滚出视口时暂停，重新可见时续播。输入区收起时对齐工具栏，在当前帧只同步输入区内部布局。
- 本机 macOS、PyQt5、Qt offscreen 和本地 Servo。不同时间存在其他任务占用及同工作树并行变更，下表列同场景样本中位数，跨批次给范围。脚本往返不含 Python 数据准备、Servo 冷启动和桌面合成。

| 操作 | 调整前 | 调整后 |
| --- | ---: | ---: |
| 600 个模型，切换选中项后读回列表长度，4 次，3 ms 轮询 | 337.05 ms | 3.95–4.15 ms |
| 80 个长标题，强制重新排版，4 次 | 426.06 ms | 73.43–90.11 ms |
| 同一批标题，列宽与内容无变化，4 次 | 426.06 ms | 0.75–0.91 ms |
| 1250 × 720，2 倍缩放，固定进度绘制淡出 8 帧，每组 16 次，正反序复测 | 38.88–42.30 ms | 11.93–11.94 ms |
| 生成中的页脚完全滚出视口，稳定后计数 1 秒 | 63 次回调 | 0 次回调 |
| 100 个目录，1000 项上限，技能详情清空清单缓存后重读，12 次 | 15.77 ms | 8.87 ms |

复测入口为 `tests/perf/test_chat_settings_render_cost.py`。淡出单项设置 `QT_SCALE_FACTOR=2`。该用例暂停自动播放、手动推进八次以隔离调度抖动。选模计时直接等待 JS 回调，消除了早期对照脚本 3 ms 的轮询步长。行为和逐帧回归见 `tests/widgets/test_chat_transition_paint.py`、`tests/widgets/test_settings_label_fit.py`、`tests/widgets/test_picker_window.py`、`tests/ui/test_composer_focus_frames.py` 与 `tests/ui/test_history_first_paint.py`。

`benchmarks/bench_scene_fluency.py` 在 180 轮历史、每组 4 次切换、整组重复 2 次的样本中，8 ms 心跳的最大间隔在会话切换时从 44.9 降至 30.2 ms，滚动时从 59.1 降至 30.0 ms。96,000 字流式输入仍有一次 54.0 ms 的间隔。该指标衡量事件循环响应，无法推断屏幕帧率。

历史单卡探针原先会在懒加载创建正文控件前返回，`land_median_ms=-1` 的旧样本不可用于比较。探针现等待目标会话、正文和高度稳定，另报未完成次数。修正后 96,000 字混排单卡两组各 3 次全部完成，组内总耗时中位分别为 1.35 和 1.29 秒，最长心跳间隔为 76.7 ms。仍需在原生桌面核实高负载时的长文排版、触控板滚动和窗口合成。

分组回归覆盖 170 项控件测试、49 项主窗口测试、7 项工作台拖动像素检查、38 项性能用例，另有一项当前平台无对应渲染路径而跳过。工作台用例使用临时目录中的 NumPy。最后一轮性能用例在常规缩放下测得 80 行重测 56.50 ms、重复通知 0.56 ms。选模直接等回调读回列表长度的中位数为 0.56 ms，与上表轮询方式分开记录。

### 2026-12-26 · 长会话滚动、用户操作栏和供应商模型筛选

- 聊天布局只缓存成员顺序，在 Qt 布局失效时丢弃。每一拍重新读取几何，优先补建可见批次。空闲补渲染预算为 7 ms，回收在批次边界检查 6 ms 或 6 张卡的上限。单批不拆，清理和销毁另计。新滚动会推迟续跑。
- 欢迎页插件过渡期间缩放窗口会使旧帧尺寸失效。收到窗口尺寸变化时结束旧过渡，当帧重新排布页脚，避免产生临时滚动范围。回归见 `tests/ui/test_welcome_resize_transition.py`。
- 用户消息操作栏复用回复页脚的绘制和主题色。插件按钮顺序不变。透明度从当前帧反向，离开即停止鼠标命中，隐藏时停止，减少动态效果时直接切换。
- 供应商模型按当前下发的条目复用行。切换开关立即更新计数、排序及筛选。字号或主题变更使暂时不可见的行下次重新测宽。仅匹配颜色变化时复用已省略的文字。
- 长 Markdown 回复收尾复用历史渲染的 12 ms 单次定时器，让界面先完成清理。复用或销毁时取消，正式排版仍使用渲染池与原序号校验。

| macOS 离屏局部测量，耗时单位 ms | 改前 | 改后 |
| --- | ---: | ---: |
| 1,800 个占位，居中视口连续扫描 80 次的中位数 | 1.55 | 0.37 |
| Servo 80 个长名称，切换仅启用 4 次的中位数 | 79.26 | 25.82 |
| 同一列表切换名称排序 4 次的中位数 | 109.25 | 26.25 |
| 同一列表切换前缀高亮 8 次的中位数 | 80.69 | 12.59 |
| 96,000 字混排，40 字一批，2 ms 间隔，交替测量收尾函数两次 | 33.1、38.2 | 3.5、1.6 |

列表前两项在共同启用批量测宽的版本间对比，高亮单独在启用行复用后对比。列表计时含强制排版，不含输入防抖。收尾函数仅测同步返回，后续排版及整段心跳没有同等幅度的改善。并行构建和渲染会显著影响时间，以上结果不代表原生窗口帧率。

在 180 轮会话和 96,000 字流式整窗复测中，末次滚动心跳 P95 为 9.6 ms，峰值 17.0 ms。流式收尾同步返回 1.2 ms，随后高度稳定探针用时 1,498.2 ms，流式心跳峰值 57.7 ms。另一次高负载测量的流式峰值为 170.7 ms，高度探针达到 8 秒超时。两次都不能作为原生桌面流畅度结论。

复测用 `tests/perf/test_history_interaction.py`，覆盖移动视口、24 张固定高度卡片分批回收和 80 个长名称的搜索高亮、筛选、排序。功能检查见 `tests/widgets/test_chat_interaction_continuity.py`、`tests/widgets/test_provider_model_interactions.py` 和 `tests/ui/test_long_reply_finish.py`。

### 2026-12-26 · 插件页滑块在连续滚动中跟随

- 第二十阶段默认宿主下，整页及嵌套区都能复现滑块停在原地直到手势结束。`app/resources/web/servo-scrollbars.js` 现使用滚动事件的真实偏移更新可见滑块，沿用上次轨道尺寸，停滚后再测量尺寸和裁剪。脚本由 Python 进程缓存，需完全退出后重启。未改动用户会话和缩放、拖动、按页滚动能力。
- macOS Qt 离屏 2×，整页和内嵌区的滑块原来分别在停手后约 158 和 166 毫秒才离开起点下 10 像素的采样点，修复后在滚动过程中离开。正文跟随 P95 分别从 24.11 到 25.59 毫秒、22.87 到 23.43 毫秒。未验证实体触控板或全部插件页面。
- 复现使用 `QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=2 .venv/bin/python -m pytest -qs -m perf tests/perf/test_servo_plugin_wheel.py`。可指定 `DRIFOX_WHEEL_WIDTH=1500` 复查宽窗口。另用 `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -qs tests/plugins/test_plugin_web_scroll.py` 复查实际插件扩展页的 120 条虚拟列表。1×、2× 均在滚动中途观测到滑块位移，终点为 1280 像素。

### 2026-12-26 · 第二十一阶段的封闭行、原图交接与预压缩实验

- 本机源码版默认 `native/bin/drifox-servo-host` 为第二十阶段，SHA-256 为 `4558accff9b73f7eb696000e2b5c1700e8d172b877cf09ebf8ef10ddcb7de0fd`。移除路径与阶段覆盖，重开后加载。已校验就绪通知、运行路径与当前已映射文件。可将 `DRIFOX_SERVO_HOST` 设为宿主仓库 `target/stage19/drifox-servo-host` 的绝对路径，开启 17 到 19，关闭后续两阶段进行回退。
- 独立实验用 `target/stage21/drifox-servo-host` 的绝对路径，设 `DRIFOX_STAGE17=1 DRIFOX_STAGE18=1 DRIFOX_STAGE19=1 DRIFOX_STAGE20=1 DRIFOX_STAGE21=1`。启用共享会话绘制和流式计划，核对 `ready.compact_lines`。Windows 与 Linux 使用本平台二进制并设 `DRIFOX_SERVO_SHARED_CANVAS=1`。两平台映射、行带、通知及回收模块交叉检查通过，完整桌面仍需原机验证。
- 流式排版合并同字体独立字形的已封闭行，继续使用原揭示时钟。历史快照复用行带时核对原图身份、尺寸、倍率和格式，写入时分离。预压缩实验需另设 `DRIFOX_HISTORY_PRECOMPRESS=1`，一条工作线程最多两张原图、合计 6 MiB，滚动区最多八张压缩成品。往返组首程步间 P95 在独立开关对照中从 21.13 增至 26.92 毫秒，默认关闭。
- 开启与关闭预压缩的严格快滚均验证原图、正文墨迹与锚点。普通及紧凑模式在 1×、2× 检查 582 帧，覆盖六段正文和图表、工具切换。32 卡滚动 CPU 中位数从 523 降至 458 毫秒，常态物理占用从 302.46 降至 296.28 MiB，样本有重叠。
- 新增轻量页以十进制 10 MB 为预算。固定副本两版各测 36 次，第二十阶段有一次 10.355 MB，第二十一阶段最高 9.109 MB。另一次工作区独立测量第 13 页增加 18.006 MB，保留异常。运行 `tests/perf/test_servo_shared_canvas.py -k light_card_budget` 时查看 `over_budget`，指定 `DRIFOX_CANVAS_BUDGET_TRACE=1` 可记录分组和映射。分组查询组独立运行。
- 独立副本中关闭后台预压缩的立即快滚对照，完整短流 CPU 从 978 降至 841 毫秒，首程步间 P95 从 21.23 回退到 23.24 毫秒。排查网页滚轮时已暂停后续的连续往返组。详见 Servo 的 `docs/components/rendering-stage21.md` 和 `docs/components/rendering-stage21.json`。

### 2026-12-26 · 第二十阶段的原图行、正文续排和空闲回收

- 以下为当时的部署前记录。测试时本机源码版默认 `native/bin/drifox-servo-host` 为第十九阶段，SHA-256 为 `87a35b5d3a820b18aa6688524fffeabef5d1b72c7464e41b853096aca0afb6f6`。移除外部路径和实验覆盖，完全退出后重启。第十八阶段保留在宿主仓库 `target/stage18/drifox-servo-host`。已验证默认共享会话请求原图行及二进制通知。外部路径仍需显式声明各项能力。
- 第二十阶段单独指定 `DRIFOX_SERVO_HOST` 为宿主仓库 `target/stage20/drifox-servo-host` 的绝对路径，同时打开 `DRIFOX_STAGE17=1 DRIFOX_STAGE18=1 DRIFOX_STAGE19=1 DRIFOX_STAGE20=1`。实际绘制需协商 `ready.session_rows`。Windows 与 Linux 使用本平台二进制并设 `DRIFOX_SERVO_SHARED_CANVAS=1`。仅完成两平台映射、行带、通知和堆回收模块的交叉检查，尚无真机性能数据。
- 首屏交接分开记录进程启动和首文档，用户滚动仍可随时接管。历史提问按实际视口起排。外框分区绘制，滚动区分段共用压缩器，按占位生命期结算原始行。已离屏且命中原图的候选页跳过邻域重复补建，可见和交互恢复按原路径进行。可用 `DRIFOX_SEPARATE_STREAM=1` 强制符合条件的短流使用独立表面。跨字体尾段续排保留原始文字、断点、逐字进度和选区。
- 工具组前后按正式段落预留可折叠外边距。修正普通模式 4 像素、紧凑模式 6 像素的接管偏移，客户端两阶段共用。逐帧覆盖两种模式、六段正文和两个图表。第十九阶段默认 2× 及候选 1× 和两轮 2× 共检查 1188 帧。2× 默认入口严格主窗口通过，实际桌面还需手动体验。
- macOS 离屏隔离副本交错各三次取中位。640 像素混排首滚不抓图的首程步间 P95 从 24.46 升至 25.64 毫秒，同组完整短流 CPU 从 1016 降至 847 毫秒。自动分流前，四轮往返步间 P95 从 19.47 降至 18.30 毫秒，完整短流 CPU 从 1002 升至 1082 毫秒，计入再空闲 3 秒则从 1269 降至 1118 毫秒。空闲末两进程物理内存从 404.23 降至 361.27 MiB。32 卡滚动常态占用从 326.09 降至 297.82 MiB，P95 从 18.57 升至 18.86 毫秒。新增 12 张轻量页有 1 张超过 10 MB，最高 10.404 MB，保留页面和清晰度。
- 单独强制分流和自动共享对照后，追加仅在真实历史回放后滚轮两次换向时优先隔离下一条回复的规则。保持已有网页复用和手动开关。最终自动分流的四轮往返重测，滚动步间 P95 从 21.44 降至 18.29 毫秒。回复阶段两版均为两个表面，纯流式 CPU 从 750 升至 763 毫秒，完整短流从 938 升至 988 毫秒，含随后 3 秒空闲从 1210 降到 1037 毫秒。空闲末两进程中位从 403.33 降到 376.19 MiB，候选三次跨度 26.19 MiB。分流发生在滚动之后，滚动结果不能单独归因于这一步。
- 在原主窗口命令上加 `DRIFOX_CANVAS_PAINT_CLOCK=1` 记录最后一次网页绘制返回。四轮往返加 `DRIFOX_MEASURE_IDLE=1` 分时采样。严格握手可用 `DRIFOX_ASSERT_SCENE=1` 或候选的 `DRIFOX_ASSERT_SESSION_ROWS=1`。延迟注入 `DRIFOX_TEST_LAUNCH_MS` 只供 POSIX 测试。逐帧见 `tests/perf/test_servo_prose_frames.py`，正文几何和揭示见 `tests/perf/test_servo_stream_plan.py`，配套测试见 `tests/widgets/test_stage20_canvas.py`。完整复测命令和失败样本见 Servo 仓库 `docs/components/rendering-stage20.md`、`docs/components/rendering-stage20.json`。

### 2026-12-26 · 第十九阶段的快滚、流式与原图交接

- 以下为当时的部署前记录。测试时本机默认文件 `native/bin/drifox-servo-host` 为第十八阶段，SHA-256 为 `2fcec85f5545020b675a1db18938b330ccce37b48a9e4c7bd83d64ec210a9d39`。移除外部路径及阶段实验开关，完全退出后重启。对照第十七阶段可显式指向宿主工作区 `target/stage17/drifox-servo-host`，启用 `DRIFOX_STAGE17=1` 并关闭后两阶段。
- 单独选择第十九阶段需同时设置 `DRIFOX_SERVO_HOST` 为宿主工作区 `target/stage19/drifox-servo-host` 的绝对路径和 `DRIFOX_STAGE17=1 DRIFOX_STAGE18=1 DRIFOX_STAGE19=1`。Windows 与 Linux 使用本平台二进制，另设 `DRIFOX_SERVO_SHARED_CANVAS=1`。客户端用 `ready.scene_rows` 识别原图调度能力，按视图请求定长帧通知，仍接受旧版 JSON。停放页只从同一滚动区、同一尺寸和倍率的屏外原图移交像素。重排、选区、导出和图表未委托给预览控件。
- 内置入口也采用修正后的首组启动计时。仅实际等待首组交接时，给宿主启动额外至多 1.5 秒，用户滚开立即交还。POSIX 离屏回归可设 `DRIFOX_TEST_SLOW_LAUNCH=1` 延迟 1.8 秒。紧凑画布建页时同时检查实际滚动视口，避免 2× 下超过 800 逻辑行的图表后续正文缺帧。紧凑工具标题在正文前预留折叠外边距。流式页脚只重绘波形所在矩形。
- 十九阶段可用 `DRIFOX_STREAM_LOAN=1` 单独试验静态原图暂停，默认关闭。严格主窗口测试分别记录建卡、流式和停止后 300 ms 的 CPU。补充分组中关闭暂停后，首滚短流完整 CPU 从 1117 降到 958 ms，全程滚动步间 P95 从 18.76 升至 21.36 ms。常驻 32 卡对照中，网页绘制返回 P95 从 1.84 降到 0.99 ms，滚动态常态增加 3.14 MiB。另有 2 次新增轻量页超过十进制 10 MB 预算。
- 详见 Servo 的 `docs/components/rendering-stage19.md` 和同名 JSON。回归入口包括 `tests/widgets/test_stage19_canvas.py`、`tests/perf/test_servo_prose_frames.py`、`tests/perf/test_servo_shared_canvas.py` 和 `tests/ui/test_servo_canvas_session.py`。所有 Qt 测试均在离屏平台执行。窗口实测、Windows 和 Linux 的运行时与驱动表现仍待单独验证。

### 2026-12-26 · 第十八阶段的首屏、静态行与流式分配

- 以下为当时的部署前记录。测试时本机默认入口为第十七阶段，保留第十六阶段回退文件。完全退出 DriFox 再启动即可生效。外部指定 `DRIFOX_SERVO_HOST` 时仍需显式声明实验版本。`DRIFOX_STAGE17=0` 可关闭旧版的首组和续排优化。独立候选用 `DRIFOX_SERVO_HOST` 指向 `drifox-servor/target/stage18/drifox-servo-host`，并设置 `DRIFOX_STAGE17=1`、`DRIFOX_STAGE18=1`。Windows 与 Linux 使用相应平台的二进制，另设 `DRIFOX_SERVO_SHARED_CANVAS=1`。
- 宿主通过 `ready.adaptive_rows` 告知客户端可启用差分回放。初始混排保留换卡行数，但首组只申请实际页面高度。首屏放行后，仅同一控制器和会话可以归还屏外缓冲。靠近历史开头时优先完成顶部卡片的几何交接。
- 只有真实发生过会话回放且保留绘制指令时才考虑分离高频正文。同会话池有空闲页则优先接管，否则允许一个独立绘制页，销毁释放。显式 `DRIFOX_SEPARATE_STREAM=0` 禁止，设为 `1` 仍用于强制新建的对照。原始打字时钟、DOM、选择与命中测试继续有效。
- 常驻卡只在同一区域内调配带有未变原图和压缩源的停放页。相同命令保留旧字节，格式、倍率、样式、尺寸或图像键变化均不得借用。曝光期间的原图视图与解码行共同淘汰。`tests/perf/test_servo_shared_canvas.py` 的 `DRIFOX_CANVAS_PAINT_CLOCK=1` 单列从滚动输入到本步最后一次网页绘制返回的时间。图像交接计数与相同行字节仅描述单次重用。见 Servo 仓库 `docs/components/rendering-stage18.md` 及同名 JSON。

- 主窗口基准新增 `scroll.preparation.before_mib` 和 `delta_mib`，顺序为实际聊天宿主和 Qt。按进程标识和创建时刻匹配切换前的基准，新启动的宿主从 0 计。macOS 2× 离屏，三次立即滚动的净增量中位数从 359.54 降至 270.59 MiB，两阶段均未采到空白。第十六阶段为 216.84 MiB，三次都有空白。轻量页新增峰值 8.209 MB。
- 四轮往返后含创建的 320 字 CPU 从 1,087 降至 890 ms。立即滚动两组同指标分别回退 4.2% 和改善 2.6%。32 张常驻卡标准步间 P95 从 18.50 降至 18.29 ms，另开绘制计时后从 18.24 升至 18.26 ms。未证实稳定的尾延迟收益。结果不代表桌面实测。

### 2026-12-26 · 第十七阶段的首程与短包实验

本组实验当时使用第十六阶段作为基线。单独复现第十七阶段时将 `DRIFOX_SERVO_HOST` 指向 `drifox-servor/target/stage17/drifox-servo-host`，并设置 `DRIFOX_STAGE17=1`。Windows 与 Linux 使用本平台构建并显式设置 `DRIFOX_SERVO_SHARED_CANVAS=1`。回到本机默认版本时移除候选路径和阶段开关。

- 打开没有历史阅读点的长会话时，`history_prefetch.initial_run` 只从尾部取连续的普通问答，最多八个网页并遵守更小的窗口配额。显式指定 `DRIFOX_FIRST_PAINT_BATCHES` 优先。混排只统一分配的画布行数，实际正文、锚点和控件各自落高。首屏等待期间沿用原配额，确认同会话揭示后才允许停滚回收。混排首组以既有正文像素标记确认交付，可见卡未签收时仍计入待就绪。该组有在途帧时保留普通静默与超时出口，暂不使用两拍快速揭示。用户主动滚开仍立即放行。搜索、工具卡、图片、非整数倍率等保留原路径。
- 闲时可用已验收的离屏卡换取更早的正文。会话场景保存外框与原始正文行带，跨卡复用压缩资源。仅在滚动期额外缓存最多 2 MiB 的共享解码字节，借用原图的指针不进缓存。身份、内容、尺寸、主题和倍率仍须匹配。停滚后原控件接管。
- `ready.live_tail` 与 `ready.stream_plan` 同时满足时，客户端在普通正文节点登记一次 `--dfx-live-tail`。未知后缀只续算验证过边界的基本汉字，未来已收到足够多的文本时仍可预塑形。贴图、复杂富文本、字体缺字与不安全边界走通常流程。打字机时钟、DOM 实际可见字数和选择范围沿用原逻辑。
- 第十七阶段可再设 `DRIFOX_SEPARATE_STREAM=1` 做高频正文分离实验，默认关闭。有已保存回放的配对会话可为一张新助手卡选用独立物理表面，继续使用原进程与已存在的四页组协议。该视图不进入历史池，销毁后归还名额。隐藏延迟创建、其余新回复和加载历史维持原路径。主窗口测试的 `stream.creation` 记录从创建卡片到首段文本可在 DOM 读到的耗时、CPU 和内存，`stream.separate` 表示是否实际分离。
- `tests/ui/test_servo_canvas_session.py` 中 `DRIFOX_CANVAS_SETTLE_MS=0` 表示首屏放行后跳过额外等待和预先查询调试统计，不等虚拟滚动防抖。配合 `DRIFOX_CANVAS_INK=all`、`DRIFOX_CANVAS_STRICT=1` 检查冷启动缺帧、逐像素交接和锚点。常规组保留 500 ms 等候。完整行带对照覆盖实际曝光和交回网页前两种时机，`exposed_scene_checks` 单列曝光过的条目。统计的准备时间、CPU 从请求切换会话开始。首程 P95 排除停在边界的事件。常驻卡用 `DRIFOX_CANVAS_CHUNKS=400` 检查长流，默认 80 包，每包四字。Servo 工作区 `docs/components/rendering-stage17.md` 和同名 JSON 记录各组结果、失败样本与平台限制。

### 2026-12-26 · 第十六阶段的会话绘制与流式正文原型

第十六阶段部署后，本地共享子进程默认启用 `DRIFOX_STREAM_PLAN=1`，会话场景按宿主能力启用。显式设置 `DRIFOX_SESSION_SCENE=0` 或 `DRIFOX_STREAM_PLAN=0` 可分别关闭，重启后生效。Windows、Linux 需要为本平台构建宿主。旧宿主没有 `ready.stream_plan` 时不会发送预塑形提示。

- `app/widgets/session_scene.py` 在滚动中从会话内容区直接绘制符合条件的静态助手消息。正文与历史交接共用原尺寸压缩行带，外框另存，按会话估算 8 MiB 上限。搜索、跳转、选择、按键拖动、内容或几何失效时走原路径。离开滚动后按可见范围恢复控件。无历史帧、图表与工具卡继续交给网页。
- `tests/ui/test_servo_canvas_session.py` 增加 `DRIFOX_CANVAS_ALTERNATE=1`，配合 `DRIFOX_CANVAS_WHEEL=640` 测量连续四次往返。设置 `DRIFOX_CANVAS_INK=all` 会把实际视口内的正文与原始帧逐像素比较，另记录首程与返程控件创建数，严格模式要求实际命中。新增 `tests/widgets/test_session_scene.py` 和 `tests/perf/test_servo_stream_plan.py` 分别覆盖资源计费、失效、滚轮以及正文几何和选区。设置 `DRIFOX_STREAM_TRACE=1` 可检查实际复用，只适用于诊断。配套数据和测试口径见 Servo 仓库的 `docs/components/rendering-stage16.md`。

### 2026-12-26 · 第十五阶段的稳定行、首帧和工具图片预览

本机默认 `native/bin/drifox-servo-host` 已原子替换为第十五阶段，签名验证通过，与宿主的 `target/stage15/drifox-servo-host` 逐字节相同。第十四阶段保留在 `target/stage14/drifox-servo-host`，可用 `DRIFOX_SERVO_HOST` 指向该文件回退测试。旧进程继续运行已加载的版本，完全退出后重开可统一切换。客户端同时检测 `ready.incremental_canvas` 和 `ready.settled_canvas`，对离屏紧凑页的同代首帧最多等待一次。完整报告见 Servo 仓库的 `docs/components/rendering-stage15.md` 和同名 JSON，本地副本为 `docs/perf/stage15-results.md`。

macOS arm64、Qt 离屏 2 倍、五组交错测试。32 张卡的初次停放缺图从 5、3、0、0、0 变为五次均为 0。滚动常态内存中位数 309.05 → 308.63 MiB，采样峰值 476.32 → 476.74 MiB，滚动 CPU 370 → 350 ms 但仅两组更低。混排主窗口每步 640 像素的步间 P95 从 26.45 → 21.96 ms，流式 CPU 849 → 852 ms。纯中文 400 次追加及同步查询从 397.72 → 365.81 ms。新增轻量页 36 次有 2 次超过 10 MB，最高 11.682 MB。未验证原生桌面和 Windows、Linux 整机表现。

安装后复测在 `tests/ui/test_servo_canvas_session.py` 中保留 `tick_p95_ms`，增加 `scroll.steps_by_motion`。按滚动条位置变化记录首程、返程、边界无位移与区间内无位移的步数和 P95，无样本时为 null。每步 640 像素的 255 次输入中，189 至 190 次已在边界。当前工作区三组交错复测的首程 P95 中位数 20.55 → 25.83 ms，返程 18.00 → 17.96 ms。上文固定副本的整体降幅未能复现，不能推断首程改善。分轮数据详见 Servo 第十五阶段报告的安装后复测。

修复 read 工具缩略图在超长消息中没有加载及覆盖同路径图片后仍显示旧内容。外层 Qt 滚动不保证触发页面内的懒加载，所以仅对工具预览主动取图，用文件修改时间区分缓存，点击仍打开原始文件。文件被替换且刻意保留修改时间时无法保证刷新。完全重启客户端后生效。复测用 `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/widgets/test_read_image_result.py`。

### 2026-12-26 · 第十四阶段的资源峰值、正文排版与混排快滚

本机默认 `native/bin/drifox-servo-host` 为已签名并逐字节核对的第十三阶段，旧版保留在宿主的 `target/stage12/`。第十四阶段候选单独放在 `target/stage14/drifox-servo-host`，用 `DRIFOX_SERVO_HOST` 指向该文件，取消覆盖并彻底重启可恢复默认。macOS arm64 调试构建未启用 GStreamer。

只有同时收到 `sparse_canvas` 和 `incremental_canvas` 的客户端才启用按剩余像素配额扩容、成对画布快照计量和已覆盖方向的延后唤醒。冷滚仍成组预热，停放保留页面和精确行带。图表、变宽、交互和导出不依赖普通正文的快照捷径。Windows 和 Linux 仍需显式开启共享画布。

在下节同一套离屏命令中切换宿主。新增 `DRIFOX_CANVAS_GPU_STATS=1` 仅用于带探针的版本，读取 `GPU_RESULT` 的同一时刻分项总和，不能代替物理显存测量。运行 `tests/perf/test_servo_stream_cadence.py -k incremental_layout_growth` 可对照 400 步追加的 `LAYOUT_RESULT`。三轮中位数，纯中文 647.91 → 374.35 ms，混合正文 557.36 → 377.47 ms，逐步几何摘要一致。主窗口混排快滚 P95 为 26.15 → 23.54 ms，滚动内存为 508.22 → 510.38 MiB，后者仍有回退。三轮严格抓图 1327 个正文样本无近单色，1311 次锚点比较无位移。详细方法和分组见本机同目录 `stage14-results.md` 与 Servo 仓库 `docs/components/rendering-stage14.md`。

### 2026-12-26 · 第十三阶段的离屏回收、图像交付与正文增量

当时默认 `native/bin/drifox-servo-host` 为第十二阶段，上一版保留在宿主的 `target/stage11/`。第十三阶段单独设置 `DRIFOX_SERVO_HOST` 指向宿主的 `target/stage13/drifox-servo-host`。去掉覆盖后重启恢复默认。macOS arm64 调试构建未启用 GStreamer。

只有 `ready.sparse_canvas` 和 `retained_frontier` 都成立时，远端短卡扩容才按同代成品帧推进。触及预热范围立即出队。快照按压缩、原图及两者并存计量，解码超过预算时保留当前帧并安排恢复。已覆盖的短页省去曝光时的绘制带同步。普通正文的进度与排版高度分开报告，仍逐帧显示。完整换行高度由布局观察器回传，图表和结构变化沿用完整计量。

混排交接将原卡退出和等高占位合为一次布局。严格抓图曾在第 123 步记录到一张已核验但图像为空的 708 × 301 逻辑像素卡。修正后，已核验无位移的正文停放和历史交接共用 6 MiB 单图上限，普通卡仍为 3 MiB。手势内无法保留原图时推迟停放，停下后校验并归还。近单色诊断同步记录暂停、尺寸、代次、绘制带和快照状态。

复用下节对照命令。32 卡可另设 `DRIFOX_CANVAS_RESIDENCY=1`，每 25 步打印画布、活跃页、Qt 图像字节和宿主占用，异步采样仅供诊断。计时、抓图与峰值分别运行。Windows、Linux 仍需显式开启共享画布，见 Servo 的 `docs/components/rendering-stage13.md` 和本地 `docs/perf/stage13-results.md`。

离屏 2 倍。32 卡三轮滚动常态内存中位数 488.72 → 318.63 MiB，滚动 CPU 748 → 523 ms，流式 CPU 1013 → 902 ms。独立采样全程峰值 519.04 → 512.99 MiB。回程修复后，混排 640 像素五轮严格检查未再检出空白和位移。关闭抓图后每版五轮，流式 CPU 1005 → 928 ms，滚动步间 P95 21.09 → 21.23 ms，滚动内存 518.52 → 538.57 MiB。后两项仍有回退，保留独立候选。

### 2026-12-26 · 第十二阶段的快滚交接与四组共享画布

当时默认 `native/bin/drifox-servo-host` 为已签名并逐字节核对的第十一阶段。第十阶段保留在宿主的 `target/stage10/`。候选单独设置 `DRIFOX_SERVO_HOST` 指向 `target/stage12/drifox-servo-host`，清除此变量重启即恢复。macOS arm64 调试构建未启用 GStreamer。

按 `ready.retained_frontier` 合并历史脚本交接并主动提交管道内的已有数据。短页仅剪掉已验证原图中多余的预留行。所有屏幕都不超过 4000 × 1600 物理像素时，紧凑页可协商 `quad_canvas`，每四个八页组共用一个物理画布。静态页首次离屏增长按屏分批，同一压缩行带可从仍存活且未变化的原图复制。Windows 与 Linux 设置 `DRIFOX_SERVO_SHARED_CANVAS=1` 才请求通用 RGBA 分带路径，原机尚未验证。远程页保持独立。

复用下节主窗口命令，设置 `DRIFOX_CANVAS_MIX=1` 和 `DRIFOX_CANVAS_WHEEL=640`。抓图时 `DRIFOX_CANVAS_INK=all` 可配 `DRIFOX_CANVAS_STRICT=1` 验收实测交接、无空白、像素一致与锚点稳定。时间线可加 `DRIFOX_CANVAS_TIMELINE=1` 与 `DRIFOX_CANVAS_CLOCK=1`，计时时关闭上述探针。32 卡可单独设置 `DRIFOX_CANVAS_PEAK=1` 在建卡、滚动、流式三段采集峰值。命令和逐轮数据在本地 `docs/perf/stage12-results.md` 及 Servo 的 `docs/components/rendering-stage12.md`。

离屏 2 倍。混排第十二阶段五轮未检测到等待、近纯色网页或可比锚点位移。五轮主窗口滚动 CPU 中位数从 3327 到 2561 ms，步间 P95 从 24.40 升至 26.50 ms。32 卡独立三轮采样合计峰值从 740.29 到 515.59 MiB。四轮交替计时滚动 CPU 从 749.5 到 602 ms，但滚动期间两进程中位数之和从 428.81 升到 480.00 MiB。打字机 14 项通过。原生桌面与触控板待实测。

### 2026-12-26 · 第十一阶段的画布直读、常驻卡停放与快滚交接

当时默认 `native/bin/drifox-servo-host` 为已签名并逐字节核对的第十阶段。第九阶段保留在宿主的 `target/stage9/`。第十一阶段测试时将 `DRIFOX_SERVO_HOST` 指向 `target/stage11/drifox-servo-host`，取消变量重启即恢复。两版是 macOS 调试构建，未启用 GStreamer。

客户端在创建共享页时申请 `native_rows`。仅当本次映射事件明确同时返回 `canvas` 和 `native_rows`，Qt 才以小端预乘 BGRA 接收原生行，历史行带保留原格式。截图和管道仍为 RGBA。宿主报告 `ready.retained_handoff` 后，连续滚动的前瞻同时跟踪最近四次实际路程和交接反馈。可见占位建卡也允许一次队列清空后续取。相邻问答共用布局事务，原始排版与逐帧揭示由 Servo 处理。停放相邻常驻卡前核对快照额度、尺寸、内容代次及高度。纯正文可预留少量行，收尾归还。本机逐轮样本保存在 `docs/perf/stage11-results.md`，按本仓库规则只在本地保留。

macOS Qt 离屏 2 倍。混排每步 480 逻辑像素抓图三轮，首次等待由 17、42、20 步降到 0、0、0，网页另有 1/1278 次近纯色，0/1282 个可比锚点漂移。640 像素单轮仍有首次 25 步和回程 7 步等待。关闭抓图后主窗口滚动和流式合计 CPU 中位数分别从 3630、1296 降到 3121、1181 ms。32 张常驻卡滚动物理内存中位数从 540.25 降至 399.93 MiB，单轮仍有 521.72 MiB。流式 CPU 从 1437 降至 1081 ms，滚动 CPU 则从 536 升至 578 ms。新增轻量卡 12 页平均 5.453 MB，最大 7.471 MB。原生桌面视觉与硬件输入仍待验证。

### 2026-12-26 · 第十阶段候选版的快滚、帧调度和离屏内存

默认 `native/bin/drifox-servo-host` 已替换并校验为第九阶段。上版保留在宿主的 `target/stage8/`。第十阶段只作为候选，通过 `DRIFOX_SERVO_HOST` 指向宿主的 `target/stage10/drifox-servo-host` 并重启测试。取消该变量并重启即可回到第九阶段。两版是 macOS 调试构建，未启用 GStreamer。

握手 `ready.frame_budget` 后，静态历史预建通过首屏、输入、标签页和配额检查即进入正常懒队列，避开新消息 200 ms 合并窗。混排沿用实际排版高度，快滚预留只影响物理行数。预取根据滚动速度和真实像素验收耗时决定，远端配额耗尽时让出当前拍，靠近视口后解除等待。上滚和批量落高共同锚定已显示回复，真实高度从正文沿父布局传播到外层列表。紧凑画布允许将符合条件的停放帧压缩为原分辨率行带。停放的紧凑页短暂曝光后，确认图像键、主题、原始倍率和尺寸仍匹配才归还解码图。无回调脚本可用静默执行，握手 `ready.script_batch` 后，短页同步交接可用 `evaluate_batch` 在一次文档任务中分别执行清理与新正文。脚本异常边界、打字机队列与图表帧保留。宿主统计 `script_frames` 按物理画布计延后、合并及提交次数。

复用下节离屏主窗口基准及 `DRIFOX_CANVAS_MIX=1`。设置 `DRIFOX_CANVAS_INK=trace` 统计近纯色交接区域，`all` 额外采集已挂载网页、重放像素和可比较的卡片位置。关闭抓图后再测 CPU。单独设置 `DRIFOX_CANVAS_VERIFY_READ=1` 可对照 macOS 表面直读与 GL，像素不一致时中止测试宿主。设置 `DRIFOX_CANVAS_GL_READ=1` 强制兼容读回，两项均按变量是否存在判断。

接入批脚本前，2 倍倍率，等高正文每步 320 px，三次中位数。滚动 CPU 4686 → 4803 ms，物理内存 528.14 → 525.86 MiB，步间 P95 21.94 → 22.79 ms。流式 CPU 1657 → 1401 ms，内存 524.36 → 504.43 MiB，呈现间隔 P95 21.52 → 21.09 ms。混排另测一次，滚动 CPU 5366 → 4777 ms，流式 CPU 1915 → 1319 ms，流式末尾离底 0。13 项流式节奏通过，普通正文一次发送 240 字的两条路径有 18 和 30 个不同的可见文字像素量。复杂图表三档滚动共 216 步未检测到缺帧、滞留或错误图带。

接入批脚本后，混排三次无抓图采样中位数，第九阶段到第十阶段滚动 CPU 5366 → 4132 ms，滚动物理内存 550.22 → 531.24 MiB，步间 P95 22.16 → 22.31 ms。流式 CPU 1902 → 1318 ms，流式内存 554.83 → 500.61 MiB，呈现间隔 P95 21.45 → 20.51 ms，离底为 0。并行工作树有其他改动，结果按组合路径记录。

最终 32 张常驻卡片三轮中位数，滚动 CPU 682 → 552 ms，滚动内存 462.62 → 547.72 MiB。流式 CPU 1466 → 1541 ms，内存 624.01 → 574.98 MiB。36 次新增轻量页平均 7.057 MB，第一轮第 9 页 10.191 MB 超标 0.191 MB。候选版 13 项打字机测试通过，240 字冷启动立即收尾和就绪后发送分别有 18、31 个可见中间像素量。正常配置图表 216 步未见错误，强制 GL 双读比对同时编译时，360 px 档 9 次颜色不符。

320 px 混排两轮全采样共 786 个网页采样无近纯色，792 个可比位置未见位移。480 px 轻量采样两次首次等待 0、3 步，回程 0、0 步。同样 480 像素，打开全部网页像素采样后，第九阶段一次等待 40/49 步，第十阶段三次分别为 54/0、34/18、20/0 步。第十阶段 1,280 个网页采样中有 129 个近纯色，1,089 个可比位置有一个偏移 85 逻辑像素。偏移发生在第 45 步，滚动条已到 0，第 3 批正文的视口位置从 497 变到 412，无法再向上补偿。此处保留原始排版，没有插入虚假顶部留白。三次共 97 次重放和 6 次交接未见像素差异。探针本身也增加处理时间，轻量采样和全部抓取要分开看。详见[第十阶段采样表](stage10-results.md)和 Servo 仓库的 `docs/components/rendering-stage10.md`。

### 2026-12-26 · 第九阶段候选版的快滚交接、物理画布共享与混排容量

默认 `native/bin/drifox-servo-host` 已替换为第八阶段，原第七阶段留在宿主的 `target/stage7/`。第九阶段通过 `DRIFOX_SERVO_HOST` 指向宿主的 `target/stage9/drifox-servo-host` 启用，需重启应用。两版已验签。第九阶段以 `ready.scene_replay` 启用无损行带、混排预留、网页映射交接与预取保护。紧凑页可请求 `dense_canvas`。首次阅读真实排版，重放只认相同内容、尺寸、主题和倍率。延后挂载的静态正文待停滚后接回网页。占位换卡时先激活布局再更新滚动范围。

主窗口等高正文 320 px 关闭抓图后每版三次，前两次在混排和布局修正前，末次在修正后，以下按三次中位数统计。两进程滚动 CPU 总时间 9111 → 4888 ms（下降 46.4%），滚动时两进程物理内存中位数之和 593.88 → 532.30 MiB（下降 10.4%），步间 P95 为 36.42 → 22.33 ms。流式 CPU 总时间 1538 → 1666 ms（上升 8.3%），呈现间隔 P95 为 20.93 → 21.33 ms，末次采样离底均为 0。仅看布局修正后的单次对照，滚动 CPU 为 9839 → 5022 ms，物理内存 593.88 → 532.30 MiB，步间 P95 为 37.82 → 24.51 ms。

macOS 调试构建，Qt offscreen 2×，50 轮合成会话。沿用下节命令，加 `DRIFOX_CANVAS_MIX=1` 测七档长短混排。布局修正后 320 px 等高正文往返等待 0 和 0 步，混排 31 和 0 步。混排第八阶段 47 和 15 步。混排若逐步抓取已挂载网页，候选版还有 42 个首次等待步。新增轻量页平均 6.873 MB，第 5 页 10.175 MB 超标，第 9 页 9.978 MB。32 卡滚动内存降低，流式内存 621.41 → 649.55 MiB。两版各通过 13 项打字机测试。10 项离屏主窗口回归通过。原生桌面合成尚未验证。设计、测试边界见 Servo 仓库的 `docs/components/rendering-stage9.md`，本机合成采样见 `docs/perf/stage9-results.md`。

### 2026-12-26 · 第八阶段候选版的保留列表、跨组共享与正文逐字呈现

本机默认 `native/bin/drifox-servo-host` 已替换为第七阶段，签名验证通过，与宿主的 `target/stage7/drifox-servo-host` 逐字节相同。第六阶段保留在 `target/stage6/`。第八阶段放在宿主的 `target/stage8/drifox-servo-host`，可用 `DRIFOX_SERVO_HOST` 指向该程序启动新进程。两个版本共用修复后的客户端，原有进程需要重启才能加载新 Python 和页面脚本。20 轮设计与留存边界见 Servo 仓库的 `docs/components/rendering-stage8.md`。本次是累计版本对照，未逐项隔离收益。本地诊断文件 `docs/perf/stage8-results.md` 只记录合成数据，按仓库规则留在本机。

- Servo 在有效管线内留存根命令和有上限的内容副本。字体与静态图像数据须完整判等才共享。宿主按两个四页脚本组共享一张物理画布，绘图设备可跨画布复用。映射分带读回，整次发布。主窗口首次准备会话时最多预建到六张网页，视口方向改变会取消旧任务。仅保存静态原尺寸帧，恢复时校验尺寸与主题，保留原始文字排版和页面交互。
- 普通正文可在页面就绪前同时收到首包和完成信号。可见卡片保留一次揭示机会，历史加载与强制中止不重播。结构化补丁按正文节点交接显示进度，避免价格、竖线等符号使后续正文按包跳出。大包追赶需要额外时间。240 字一次到齐即完成的用例，两版各 13 项均通过，以下为其中一轮。七版录到 20 个不同的文字透明度中间态，首末中间态相隔 538 ms，八版为 19 个、533 ms。八版已就绪的卡片录到 32 个，间隔 400 ms。测试另核对超过 512 字分支后的完整正文。
- 阅读位置分别验证实测占位与估高占位。曾观测到未测量的提问从 202 px 落到 84 px，滚动条单次补偿 −118 px。等高占位交换要求滚动条零变化，估高修正只允许按最终高度差补偿一次，阅读卡在视口内的坐标必须相同。

**完整主窗口**使用 macOS 调试构建，未启用 GStreamer，Qt offscreen 2×，50 轮合成问答。历史页就绪后等待 500 ms，再用真实滚轮事件路径向上 120 步、回程 135 步，每步等待 16 ms。每档第七阶段一次、第八阶段三次，时间和内存列取中位数。内存按 macOS 两进程各自的 phys_footprint 中位数相加，单位 MiB。CPU 为累计进程时间，单位 ms。流式阶段追加 80 包，每包间隔约 35 ms。

| 版本与每步像素 | 去程等待步 | 回程等待步 | 滚动步间隔 P95 ms | 滚动 CPU 宿主 / Qt | 滚动内存 | 流式出帧间隔 P95 ms |
|---|---|---|---|---|---|---|
| 七 192 | 15 | 0 | 28.77 | 4643 / 2523 | 627.74 | 23.83 |
| 八 192 | 0、0、0 | 均 0 | 28.05 | 5232 / 2380 | 585.63 | 25.88 |
| 七 320 | 39 | 1 | 31.99 | 4322 / 2201 | 614.97 | 26.31 |
| 八 320 | 4、1、11 | 均 0 | 29.80 | 4750 / 2193 | 583.98 | 26.84 |

等待步为视口内至少一个历史占位或首帧遮罩的采样区域近似纯色，按步去重。忽略不足 128 × 48 逻辑像素的交集，裁去边缘后以灰度差 32 检查。另开单独进程对可见正文控件也抓屏，每步 192 px 的纯色样本为七版 3/474、八版 0/472，每步 320 px 为七版 46/487、八版 4/486。纯色可能包含合法留白，离屏测试不能覆盖实体触控板或系统桌面合成。候选版六次滚动的 258 次可比较交接逐像素一致，包含屏外复用。流式最终离底距离均为 0。一次 192 px 样本中两个逻辑组共用一张物理画布，根列表重放计数从 6 到 79，内容复用从 2 到 42。

**代价与预算**。预建也会提前占用内存。192 px 的首轮开始滚动前，七版四页共 327.02 MiB，八版六页共 509.39 MiB。滚动时八版宿主 CPU 中位数上升 12.7%，流式出帧间隔 P95 增加 2.05 ms。2× 轻量页从第 1 页逐张增至第 13 页，待每页落高后等待 600 ms，按宿主与 Qt 净增量之和计十进制 MB。七版平均 7.66 MB，2/12 超过 10 MB，最高 14.27 MB。最终八版平均 7.552 MB，1/12 超预算。第 9 页新开组时增加 15.631 MB，其中宿主 14.468 MB、Qt 1.163 MB。保持原始清晰度和状态，不强制截断。

**32 卡常驻紧凑画布**使用四个八页组，初始停放 25 页。两版各跑三次，每次往返滚动 300 步。曾让所有静态页都压缩，三次合计内存中位数为 645.11 MiB。单独禁用压缩一次为 500.40 MiB。最终把压缩限定在可以向占位转交压缩帧的配对虚拟列表。常驻页沿用已分配的原图，Qt 滚动中位数回到约 190 MiB。七版与最终八版的三次合计中位数为 518.62 → 531.43 MiB，八版单次为 653.99、531.43、524.10 MiB，宿主仍有波动。滚动 CPU 中位数分别为宿主 51 → 43 ms、Qt 763 → 564 ms，步间隔 P95 为 20.50 → 20.07 ms，均无可见卡片缺图。流式末尾合计内存中位数为 655.68 → 655.03 MiB，帧间隔 P95 为 25.88 → 26.21 ms。

复杂图表长卡按 75、180、360 px 滚动，共 216 步，两版均未检测到缺帧、滞留或错误图带。只覆盖测试语料。紧凑画布重建用例通过。滚动图带导出复测时发现异步撤销样式可能把临时高度送回聊天布局。带观测的 25 次独立运行有 4 次超时，曾捕获正文从 2773 px 变为 722 px，原合成位移被拒绝。现在拼图样式存在时页面不报高度，Qt 等待恢复确认期间丢弃在途高度，恢复后重新测量。修复后第八阶段 25 次独立导出均通过，验证三段原图颜色、绘制带位置与外层滚动条位置，第七阶段也通过。

**复测**在 DriFox 目录指定待测程序后运行。改用 `DRIFOX_CANVAS_INK=all` 增加可见正文检查，改用 `DRIFOX_CANVAS_WHEEL=320` 测极限档。另跑 327 项控件回归通过，5 项因平台或插件条件跳过，两版均通过 10 项滚动与首屏 UI 回归。并行跑导出和控件时，跨屏拖选失焦用例曾超时一次。串行全组和该用例单独连续 8 次均通过，超时原因尚未确认。Servo 选定的 91 项与宿主 16 项通过。

```sh
export QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=2 DRIFOX_SERVO_SHARED_CANVAS=1
export DRIFOX_CANVAS_CARDS=32 DRIFOX_CANVAS_SESSION=1
DRIFOX_CANVAS_INK=trace DRIFOX_CANVAS_WHEEL=192 .venv/bin/python -m pytest -q -s -m ui tests/ui/test_servo_canvas_session.py
.venv/bin/python -m pytest -q -s tests/perf/test_servo_shared_canvas.py tests/perf/test_servo_stream_cadence.py
```

### 2026-12-26 · 第七阶段候选版的真实帧交接与本地脚本线程复用

本机默认 `native/bin/drifox-servo-host` 已替换为第六阶段。第五阶段保留在宿主构建目录。第七阶段单独放在 `target/stage7/`，通过 `DRIFOX_SERVO_HOST` 选用。以下对照均为 macOS 调试构建，未启用 GStreamer。Qt 离屏平台、2× 缩放和相同合成语料，未覆盖真实桌面触控板或硬件刷新节奏。

- `ready.shared_script_thread` 标记本地共享画布的第七阶段能力。初始本地文档按画布复用脚本线程，各自保留全局对象和页面状态。远程页不加入。同组脚本长任务可能拖慢邻页。
- 历史列表沿滚动方向预先切开合并占位，跨过用户气泡预取下一张真实回复。优先从反方向回收保护区外已落定的页面。真实视口、阅读锚点和流式页保护仍然有效。
- `history_frame.py` 在单张稳定助手卡回收时无损压缩完整 Servo 图像，绑定原来的占位。压缩数据按进程限制 8 MiB，单张原始图最多 6 MiB，超过则放弃缓存。正文、主题、字体、分辨率或尺寸变化时放弃复用。动态图表、正在流式、部分绘制带和未确认的交接不入缓存。只在首帧遮罩上按原尺寸绘制，未引入第二套文字排版。没有旧帧的冷页仍可能短暂露底。
- 普通共享帧以随正文提交的角点标识确认页面身份，在映射回执前取样、Qt 绘制前清掉标记。500 ms 未确认时沿用网页通知兜底，未验证的图像禁止缓存。旧宿主保留原交接协议。

| 同机对照 | 第六阶段 | 第七阶段 |
| --- | ---: | ---: |
| 50 轮主窗快滚，255 步中有单色等待区域的采样次数 | 104 | 20 |
| 50 轮主窗快滚，出现占位控件的次数 | 10 | 0 |
| 未截图的快滚步进 P95 ms | 33.20 | 32.01 |
| 未截图的快滚宿主 / Qt CPU ms | 6265 / 3220 | 6263 / 3387 |
| 未截图的快滚宿主 / Qt 物理占用中位数 MiB | 349.05 / 247.13 | 354.54 / 255.95 |
| 32 卡滚动宿主物理占用中位数 / 峰值 MiB | 424.41 / 564.81 | 348.65 / 493.56 |
| 32 卡流式呈现间隔 P95 ms | 19.97 | 19.68 |
| 32 卡流式宿主 CPU ms | 1108 | 1213 |
| 新增 12 个轻量页平均增量 MB，两次 | 11.38 / 11.04 | 7.60 / 7.35 |
| 新增页超过 10 MB 的个数，两次 | 8 / 8 | 1 / 1 |

快滚采用每步 192 个逻辑像素，先上滚 120 次再下滚 135 次。像素采样只检查可见宽度至少 128、高度至少 48 的占位或遮罩，先合成背景再检测灰度变化。第七阶段共比对 41 次可复用原图与接手帧，像素差异为零，包含预取期间的交接。该指标不能证明所有滚动帧与原始屏幕显示完全一致。性能统计另跑一轮关闭截图。普通主窗内存和 Qt CPU 仍有代价。

轻量页采用 Qt 与宿主物理占用净增量之和，单位十进制 MB，可能重复统计共享资源。第七阶段两轮峰值分别为 13.17 和 15.09 MB，均在第九张卡创建第二组画布时出现。预算仍有超标。第二轮宿主总线程数从首卡到第十三卡分别为 48 到 62、第七阶段 48 到 51。

分别设置宿主绝对路径后运行。把 `DRIFOX_CANVAS_INK` 设为 `trace` 可记录单色区域几何及交接差异。未设置时不截图。未指定 `DRIFOX_CANVAS_WHEEL` 时仍按每步 96 px 运行。

```bash
export QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=2 DRIFOX_SERVO_SHARED_CANVAS=1 DRIFOX_CANVAS_CARDS=32
export DRIFOX_CANVAS_SESSION=1 DRIFOX_CANVAS_WHEEL=192
DRIFOX_CANVAS_INK=1 .venv/bin/python -m pytest -q -s -m ui tests/ui/test_servo_canvas_session.py
.venv/bin/python -m pytest -q -s -m ui tests/ui/test_servo_canvas_session.py
.venv/bin/python -m pytest -q -s tests/perf/test_servo_shared_canvas.py -k 'light_card or history_scroll or chart_scroll'
```

### 2026-12-26 · 第六阶段候选版的长卡合成与流式呈现

本节测试时本机默认宿主为第五阶段。第六阶段当时单独放在 `target/stage6/`，通过 `DRIFOX_SERVO_HOST` 选择。以下结果来自同机 macOS 调试构建，未启用 GStreamer，Qt 离屏平台、2×、60 Hz。测试期间机器另有活动。呈现间隔按 Qt 收帧信号统计，不等于屏幕扫描间隔。

- `CodeWebViewer` 仅在共享画布声明 `composite_band` 时按物理像素移动 WebRender 分区内的长卡内容。用 `band_token` 匹配位置，迟到帧只确认不显示。跨屏时重算范围，流式增长预留一带逻辑高度，未增加纹理尺寸。拒绝、超时或无共享映射时退回原 JS 色标协议。长图导出暂时复位合成位置，普通帧保留原画面，恢复样式并取得稳定截图后再移动。滚动后导出与画面恢复连续通过 10 次。
- 将屏幕刷新率随几何信息交给宿主。共享画布的动画回调可以在本次无新字符时继续按时推进。流式处理时 `ChartPrefix` 复用已闭合图表分段，验证前缀后只扫描尾部，前文修改时重新解析。完成、回收时释放缓存。

| 指标 | 第五阶段 | 第六阶段 |
| --- | ---: | ---: |
| 10 幅 SVG 共 216 次移动，缺图 / 沿用旧位置 / 颜色错误 | 0 / 20 / 11 | 0 / 0 / 0 |
| 三档图表滚动宿主 CPU 总时间 ms | 2025 | 406 |
| 75 / 180 / 360 px 步进间隔 P95 ms | 19.77 / 19.36 / 19.45 | 21.48 / 20.76 / 19.33 |
| 32 卡流式呈现间隔 P95 ms，两次 | 36.34 / 34.72 | 21.13 / 20.41 |
| 正文 DOM 更新间隔超过 32 ms 的次数 | 19 / 14 | 1 / 1 |
| 32 卡滚动宿主物理占用中位数 MiB | 458.09 / 440.23 | 510.94 / 437.94 |
| 50 轮主窗流式呈现间隔 P95 ms | 36.54 | 20.08 |
| 50 轮主窗流式宿主 / Qt CPU ms | 1080 / 396 | 877 / 353 |
| 主窗滚动步进 P95 ms，出现占位 / 遮盖的采样数 | 20.94，3 / 55 | 21.45，3 / 67 |

图表每幅含 24 个标签，按可见图位置核对颜色，旧位置与颜色错误可重叠。两版图后正文均达到 60 字，采到的不同长度从 18 降到 12。32 卡按 35 ms 追加 4 个汉字共 80 次，单次正文最大跳变从 5 字降到 3 字。两版主窗跟随结束时离底均为零。结果支持图表移动成本降低、正文长停顿减少，尚未证明普通列表白屏消失或内存稳定下降。

连续增加 12 个轻量页，按宿主与 Qt 物理占用净增量之和计算，单位为十进制 MB，共享资源可能重复计入。第五阶段平均 11.12、最高 13.45、9 页超过 10 MB。第六阶段平均 10.90、最高 12.86、6 页超标。预算尚未达成，继续保留分辨率和页面状态。

分别设置两版宿主路径后运行以下命令。可加 `DRIFOX_CANVAS_TRACE=1` 打印正文变更时间和长度。另测两版在 2× 下的 `test_webview_height_cap.py` 时，`test_card_shrinks_on_overflowing_details_toggle` 的 completed 和 stream-paused 两种情况均失败，折叠高度问题仍待处理。

```bash
export QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=2 DRIFOX_SERVO_SHARED_CANVAS=1 DRIFOX_CANVAS_CARDS=32
.venv/bin/python -m pytest -q -s tests/perf/test_servo_shared_canvas.py
DRIFOX_CANVAS_SESSION=1 .venv/bin/python -m pytest -q -s -m ui tests/ui/test_servo_canvas_session.py
```

### 2026-12-26 · 第五阶段候选版的画布容量与 WebGL 命令合并

本节测试时本机默认宿主为第四阶段。第五阶段当时单独放在宿主构建目录 `target/stage5/`，通过 `DRIFOX_SERVO_HOST` 选择。两者都为 macOS 调试构建，本轮临时关闭 GStreamer，未验证媒体播放。以下对照均使用 Qt 离屏平台，CPU 时间为进程用户态与内核态之和，内存取物理占用。

#### 保留页与虚拟列表

常驻助手卡片声明 `compact_canvas`，上限八页，单页最多 1250 万物理像素。常规绘制带仍走原来的 1200 万像素预算，另限制物理高度不超过 4000。超长正文移动绘制带，保持分辨率和页面状态。旧宿主忽略可选字段。虚拟列表按四页分组，适用于会反复建页和回收的聊天窗口。紧凑组出现成员关闭时，后续按四页上限接收新成员，不迁移已有页面。

在 2× 下，对照按第四、第五、第五、第四的顺序运行 32 张常驻卡片。分组数由 8 变为 4。两轮的滚动宿主物理内存中位数分别为 529.31、549.78 MiB 和 427.92、450.69 MiB，均无可见卡片缺图采样。滚动步间隔 P95 为 19.01、19.20 ms 和 19.30、18.91 ms。流式呈现间隔 P95 为 36.93、34.93 ms 和 38.60、37.22 ms，均未向其他卡片发布帧。该场景的节省主要在内存，流式间隔略有增加。

每次预热一页后再加 12 张轻量页，统计宿主和 Qt 合计物理内存净增量，保留回收产生的负数。按十进制 MB 判定单次是否超过 10 MB，超标只记录。

| 缩放与版本 | 均值 MB | 中位数 MB | 最大 MB | 超标次数 |
| --- | ---: | ---: | ---: | ---: |
| 1× 第四阶段 | 10.79 | 8.73 | 19.79 | 5/12 |
| 1× 第五阶段 | 9.30 | 8.55 | 12.39 | 4/12 |
| 2× 第四阶段 | 11.74 | 10.05 | 18.35 | 7/12 |
| 2× 第五阶段 | 10.97 | 10.51 | 18.76 | 7/12 |

#### 50 轮长会话与图表

直接把主窗口改为八页一组时，宿主滚动 CPU 时间由 2652 增至 3400 ms。只在首次回收后限制新增成员仍需 3442、3320 ms。因而对使用批量回收的窗口在建页时就按四页分组。下表为最终策略交错复测，2× 下合成滚轮事件 255 次，随后每 35 ms 追加四个汉字，共 80 次。每次流式结束都回到底部，滚动中各有 3 次可见历史占位采样。

| 测量顺序 | 宿主滚动 CPU ms | Qt 滚动 CPU ms | 滚动步间隔 P95 ms | 滚动宿主物理内存中位数 MiB | 流式宿主 CPU ms | 流式呈现间隔 P95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 第五阶段 | 2499 | 1577 | 19.85 | 358.82 | 1102 | 37.54 |
| 第四阶段 | 2490 | 1587 | 19.94 | 354.66 | 1068 | 34.22 |
| 第五阶段 | 2752 | 1770 | 20.28 | 361.33 | 1096 | 35.85 |

该窗口未测出稳定的 CPU 或内存优势。图后正文在最终复测里有 18 次不同长度，最终到达 60 字。每步 75、180、360 像素的采样分别为 132、56、28 次，未采到缺图，旧帧分别停留 2、2、17 次。测试只检查应用内帧和绘制带覆盖，仍需实体滚轮和屏幕验收。

#### 远程网页

在文档动画回调内部按同一上下文、同一进程内队列合并连续短命令，每批最多 32 条。读回、资源操作和回调结束前交付剩余命令。独立视图的 GL 像素差分也复用共享画布的按行比较与列边界二分查找。

单个本机 HTTP 页面每帧提交 800 次索引绘制，共 80 帧，逐帧同步读回验证颜色。每版三轮，第四阶段宿主 CPU 时间为 889、875、888 ms，第五阶段为 627、657、644 ms，中位数减少 27.5%。回调间隔 P95 的中位数从 19.08 到 19.03 ms，读回错误均为零。该测试只说明这组命令的成本，不代表实际网页或显示器帧率。

最终候选版的四标签 WebGL 测试在 2× 下每次采样 1.6 秒，切换前后回调数分别为 96/0/0/0 和 0/0/96/0。宿主 CPU 约占单核 31.3% 和 31.6%，物理内存为 262.9 和 300.0 MiB。该测试只绘制简单清屏动画，切回时脚本状态仍在，不能从中推断复杂页面内存上限。

#### 复测方式

在 DriFox 仓库设置 `QT_QPA_PLATFORM=offscreen`、`QT_SCALE_FACTOR=2` 和指向待测二进制的 `DRIFOX_SERVO_HOST`，每种宿主单独启动测试进程。预算对照另取 `QT_SCALE_FACTOR=1`。

```sh
export DRIFOX_SERVO_SHARED_CANVAS=1 DRIFOX_CANVAS_CARDS=32 DRIFOX_CANVAS_SESSION=1
.venv/bin/python -m pytest -q -s tests/perf/test_servo_shared_canvas.py tests/perf/test_servo_background_tabs.py
.venv/bin/python -m pytest -q -s tests/perf/test_servo_webgl_commands.py
.venv/bin/python -m pytest -q -s -m ui tests/ui/test_servo_canvas_session.py
```

### 2026-12-26 · 第四阶段的图表缓存、滚动预绘与后台标签

沿用下文的 macOS、Qt 离屏和本地调试构建，宿主来自 drifox-servor，临时构建关闭 GStreamer，不改发布清单。本节记录第四阶段替换前的对照。

#### 图表与滚动

流式结束时，MutationObserver 记录到正文的 10 张图都还连接着，但 body 切换工具活动属性，每张图的祖先还被重写相同的块序号。Servo 对祖先属性变化会使后代 SVG 缓存失效。将工具动画开关移至 head，通过兄弟选择器作用于正文。块补丁只对位置改变的旧后缀更新序号。骨架缓存版本升至 174。Servo 淘汰旧图时结束各尺寸等待，避免截图一直阻塞。

长消息沿滚动方向预绘，按最近位移提前切带。共享映射在 100 ms 内连续同向大步滚动时，最多提前可用余量的四分之三。急停或反向越过预测落点时不提交错位帧，按真实视口重取，输入继续排队。预绘尺寸上限与页面状态保持不变。

执行下节的 2× 图表脚本。每轮为 10 张 SVG、240 个文字节点和图后 60 字，按每步 75、180、360 px 分别采样 132、56、28 次。记录图表颜色缺失次数及同一卡片旧帧停在边缘的次数，后者不能算作新位置已绘制。每项三轮，停帧和文字长度变化次数取中位数。

| 同一第四阶段宿主 | 图后文字长度变化次数 | 三轮缺图采样 | 旧帧停留次数，依次为三个速度 |
| --- | ---: | ---: | ---: |
| 消除重复属性写入前，独立复测 | 12 | 40 / 648 | 1 / 28 / 25 |
| 只消除重复写入 | 18 | 0 / 648 | 1 / 28 / 25 |
| 加入方向和位移预测 | 18 | 0 / 648 | 1 / 4 / 16 |

修改前另有三轮首次滚动各缺图 57、55、61 次，初始复现率有波动。最终三轮 360 px 档仍有 18、16、16 次停帧。回归同时检查结束时原图节点仍连接、序号无改写、停止后实际网页位置正确。没有覆盖实体滚轮、屏幕呈现或用户截图的原始图表。

#### 长会话与预算

下文 32 卡脚本和 50 轮主窗口脚本各测一次，均为 2×。32 卡有 25 卡暂停，滚动步间隔 P95 为 19.45 ms，缺图 0 次。流式收到 232 帧，123 帧局部更新，其他卡出帧 0 次，收帧间隔 P95 为 37.92 ms。滚动时宿主峰值 648.06 MiB。主窗口滚动 255 步，步间隔 P95 为 20.05 ms，3 步有历史占位、59 步有首帧遮罩。流式 215 帧，收帧间隔 P95 为 35.27 ms，末尾离底 0 px。滚动与流式的宿主和 Qt 累计 CPU 分别为 2851 + 1836 ms、930 + 311 ms，物理内存分别为 364.63 + 245.31 MiB、330.40 + 249.10 MiB。

轻量页单独起进程测 13 页，按宿主与 Qt 的 phys_footprint 合计净增量核算，第一张不计，预算为每新增一张 10 MB（十进制）。1× 中位数 8.823 MB，均值 10.498 MB，第 3、5、9、13 张分别增加 10.600、17.711、14.861、14.910 MB。2× 中位数 10.077 MB，均值 11.718 MB，第 2、5、7、9、12、13 张分别增加 13.468、16.631、10.355、16.040、11.682、16.630 MB。新建画布组的第 5、9、13 张持续超标，仍保留原分辨率和页面状态。

#### 后台标签

远程视图在导航前同步初始显隐。窗口显示时监听屏幕和刷新率变化，随 geometry 下发 refresh_hz，隐藏或关闭后断开监听。聊天卡片不下发这个字段。显式指定配套宿主执行 `QT_QPA_PLATFORM=offscreen DRIFOX_SERVO_HOST=/path/to/drifox-servo-host .venv/bin/python -m pytest -q -s tests/perf/test_servo_background_tabs.py`。四个本地 HTTP 标签共享宿主，页面包含 WebGL 动画。验证切换标签、整窗隐藏和恢复时的脚本状态、可见性事件与动画计数。

在 800×480、1×、60 Hz 提示下，按旧版、仅修正初始显隐、配套第四阶段三种配置交错跑三轮。每次 1.6 秒，列出宿主 CPU（单核为 100%）和物理内存中位数。对照用临时脚本替换 plugin_webview 模块和宿主路径，旧版不执行新可见性断言。

| 配置 | 首个标签 CPU | 首个标签 MiB | 切到第三个标签 CPU | 切换后 MiB |
| --- | ---: | ---: | ---: | ---: |
| 旧界面和第三阶段宿主 | 59.4% | 335.2 | 54.9% | 341.3 |
| 同步初态和第三阶段宿主 | 36.8% | 227.1 | 30.8% | 247.9 |
| 同步初态和第四阶段宿主 | 20.7% | 227.6 | 18.5% | 248.5 |

首个标签显示期间，旧版另外三个页面各执行 155 至 174 次动画回调，新版均为 0。第四阶段前台回调中位数为 96 次，切换后为 95 次。内存改善主要来自后台初态同步。单独采样确认绘图计时线程从 4 个减少到 1 个，注入 120 Hz 提示后前台在两个 1.6 秒窗口内分别执行 188、194 次回调。调用数不能当作显示器实际帧率，四标签收益也不能套用到聊天主窗口。

### 2026-12-26 · 图表后的逐帧文字与快速滚动

图表生成期间的停顿与滚动露白分开验收。未闭合的独立 SVG 和 SVG 围栏不向网页注入源码，累计 256 个字符后按 256 字间隔更新接收提示，不把暂存字符算成丢失正文。V2 对普通回复末块按完整图表切分渲染快照，流式结束时沿用同一分块，图后文字继续逐帧显示。带协议标签或已有输出阶段的块保留原渲染路径。消息存储保持原样。

长卡按滚动方向预绘，含 SVG 的正文从独立 CSS 规则更新位置，避免根属性变化淘汰子树图像缓存。共享画布直接采用已命中角标的完整映射，在 Qt 图像中抹掉角标。纹理通道仍等待无角标帧。快速滚动越过预绘区时，临时让同一卡片的上一幅图像停在视口边缘。点击等新位置确认后再投递。图表首次合成超时窗口为 2 秒。复用时清理规则、提示和位移。

主窗口在滚轮滚动且附近有历史占位时以 16 ms 合并更新，先处理可见占位。懒队列空闲时每次沿滚动方向最多预取两屏范围内的一个批次。滑块拖动保留松手后按落点展开的策略，滚动条由 Python 创建以便读取原生握点。共享视图销毁通过宿主的 Qt 槽读取视图编号。调试日志将进程级临时读回区计入一次。

#### 画面验收

沿用下节的设备和离屏环境。执行 `QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=2 DRIFOX_SERVO_SHARED_CANVAS=1 DRIFOX_CANVAS_CARDS=32 DRIFOX_SERVO_HOST=/path/to/drifox-servo-host .venv/bin/python -m pytest -q -s tests/perf/test_servo_shared_canvas.py -k chart_scroll`。10 张 SVG 各含 24 个文字标签。首图后追加 60 字，观察中间长度、图表节点身份和不同图像帧。结束后分别以每步 75、180、360 逻辑像素来回滚动，每步等 16 ms 后从 Qt 视口取图采色。另查停滚后文档偏移与绘制带一致。

| 宿主与倍率 | 图后文字中间及最终长度记录数 | 未采到图色 | 暂停在上帧的次数（75 / 180 / 360） |
| --- | ---: | ---: | ---: |
| 第二阶段 2× | 11 | 0 / 216 | 8 / 31 / 25 |
| 第三阶段 2× | 12 | 0 / 216 | 0 / 25 / 24 |
| 第三阶段 1× | 11 | 0 / 216 | 1 / 16 / 22 |

颜色检查只证明采样点出现图表。大步滚动时仍有停帧，尤其是 360 px 档。Qt 离屏结果不代表物理屏幕刷新率或真实滚轮行为。

#### 主窗口复测

执行下节的 50 轮主窗口脚本。每版取三次成功运行的中位数。每轮 255 次驱动中记录可见区域与空占位、首帧遮罩相交的次数，两者可重合，局部相交也计一次。合计 CPU 先对同轮两个进程求和再取中位数。内存先列宿主，后列 Qt 主进程。监测增加了 Qt 遍历开销，不能直接和无监测的历史数据比较。

| 界面和宿主 | 占位 / 遮罩次数 | 滚动步间隔 P95 ms | 滚动 CPU ms | 流式 CPU ms | 滚动内存 MiB | 流式末内存 MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 改动前，第二阶段宿主 | 46 / 131 | 27.70 | 4194 | 1886 | 273.60 / 240.31 | 266.43 / 240.64 |
| 修复后，第二阶段宿主 | 3 / 51 | 19.78 | 5818 | 1466 | 283.22 / 186.91 | 284.62 / 197.74 |
| 修复后，第三阶段宿主 | 3 / 48 | 20.06 | 4252 | 1313 | 274.90 / 187.86 | 287.20 / 197.42 |

提前建卡增加了滚动 CPU。Qt 内存随运行波动较大，不能将差额直接归因于补丁。另一次候选宿主测试最大离底距离达到 15212 px，按固定步数返回后仍距底 2252 px，断言失败，未生成完整性能记录。该次不纳入中位数。后续复测已返回底部，尚未确定异常原因。

第三阶段宿主合并连续布局请求并串行共用临时读回区。32 卡单次测试，首次诊断读回区从 3400444 字节降到 560180 字节，流式已发布帧的矩形面积占比从 18.92% 降至 13.31%，对应读回面积占比为 48% 和 47%。这些比例不含比较后丢弃的帧。上述主窗口候选版还启用了 WebRender 两个依赖的开发构建优化。原界面单独对照时，在不改编译选项的条件下，宿主滚动 CPU 从 3219 降到 2883 ms，流式从 1343 升到 1391 ms。不能把开发构建加速外推至发行版。

候选宿主逐张增加轻量页，后 12 次两进程合计中位数 8.225 MB，平均 10.840 MB。第 2、5、9、13 张分别增加 12.272、17.253、17.581、17.875 MB，超过 10 MB 预算。保持原始分辨率和页面状态。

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

### 2026-12-26 macOS 主进程空载复测与操作延迟

macOS 源码直启沿用原有的单次 exec，在普通 CPython 中同时设置 `PYTHONMALLOC=malloc` 和 `MallocSpaceEfficient=1`，进入应用后移除自动注入的变量。保留用户显式配置。自由线程构建、调试构建、开发模式和忽略环境变量的解释器跳过 Python 分配器调整。外部启动器、调试跟踪和打包入口沿用原路径。对照时可以显式设置 `PYTHONMALLOC=pymalloc`。

仅在插件目录存在同名包时预载对应宿主依赖。工具字节码批量落盘后释放序列化副本，热重载与写盘可并行。模型目录的启动同步、窗口刷新和探活复用同一结果，跨服务商同名模型的能力保持独立。字体缓存清理只访问已导入的渲染器。版本检查沿用工作线程与代理配置，重置公告复用已有客户端，连接失败时保留原请求路径。

以 `25a7449c8` 加当时工作区为起点，在两个隔离副本中只替换本轮改动。macOS arm64、CPython 3.14.6，Qt offscreen，执行 `main.py`。首次导入 app 前应用 tests._desktop_isolation，每次使用新临时数据目录，关闭 CodeBuddy 刷新与 Servo 全局清扫。预热后按 A B B A B A 顺序交替运行，首窗标记后 16 秒内每 250 ms 按 PID 采样，取最后 7 点中位数。主指标为 phys_footprint，另列 RSS 和 Servo 子进程。计时起点为 Popen，终点为 first_chat_window，未计入动画播放完成时间。

| 版本 | 主进程三轮 MiB | 中位数 MiB | 首窗中位数 ms | 主进程 RSS 中位数 MiB | Servo 物理占用中位数 MiB |
| --- | --- | ---: | ---: | ---: | ---: |
| A 本轮开始 | 140.77, 136.88, 137.0 | 137.0 | 1099.6 | 266.06 | 44.13 |
| B 本轮完成 | 114.44, 115.97, 114.64 | 114.64 | 1123.9 | 269.8 | 43.86 |

主进程物理占用中位数降低 22.36 MiB，约 16.3%。当前共享工作区另测两次为 116.7、115.1 MiB。分配器贡献占多数，此前仅做按需加载、缓存和网络路径调整的三轮中位数为 135.74 MiB。机器大量换页时，早期分配器试验也出现过超过 160 MiB 的读数。110～125 MiB 是此空载场景的目标，不是有用户插件、MCP、历史会话或原生图形资源时的上限。

交互对照使用相同 offscreen 环境，pytest 和打字探针不走 main.py，启动解释器前显式应用各版本的分配器设置。每版 3 次取中位数。用 benchmarks/bench_typing.py 预热 900 ms 后连输 200 字符，单键 P95 从 1.42 到 2.06 ms，最慢一键分别为 7.33 和 10.49 ms。预热改为 8.5 秒后连输 400 字符，P95 从 1.61 到 1.65 ms。按 tests/ui/test_settings_first_use.py 流程等待 3.2 秒后首次打开，选模到页面就绪从 310.5 到 318.5 ms，设置卡构造从 54.4 到 54.8 ms，上下文页切换到出现首帧从 57.4 到 57.3 ms。

用 tests/ui/test_history_physical_memory.py 单独测 8 个合成会话各 12 轮，切换 16 次。最终版第 16 次切换主进程 111.3 MiB，Servo 282.6 MiB。回到首页后 8 秒和 33 秒主进程分别为 111.3、111.2 MiB，宿主均已退出。该用例使用 pytest 构建窗口，独立于上表的完整入口。未测原生桌面合成或重新打包。

### 2026-12-26 macOS 源码直启与主进程常驻内存

直接执行 `python main.py` 时，解释器在导入应用前用同一 PID 重新执行一次，保留原解释器参数，注入与应用包相同的分配器配置。第二次进入脚本时清除本程序注入的变量。显式配置、调试跟踪、外部启动器、动画子进程和打包程序跳过自动重启。托盘只在需要热键后端时导入 keyboard。能力管理注册时不再导入插件设置页、加密控制器和上下文页。选模按钮的价格格式化不再导入网页与服务商表单，设置文档按行类型加载资源。

本机 macOS arm64、Python 3.14.6、Qt offscreen。用 `fda4f9e71` 加当时工作区的独立副本对照，仅替换本轮源文件。每次直接启动 main.py，在首次导入 app 前应用 tests._desktop_isolation，使用独立临时数据目录。每 250 ms 读取主进程 phys_footprint，首窗后第 16 秒取末 7 点中位数。每组 3 个独立进程，按 A B C C B A A B C 顺序运行，预热不计。第六次测量后清理临时目录遇到宿主写入，保留已完成的采样并在后续清理前等待宿主退出。

| 版本 | 主进程稳态中位数 MiB | Popen 至首窗中位数 ms |
| --- | ---: | ---: |
| A 原源码默认 | 200.95 | 1099.2 |
| B 原源码预设应用包分配器 | 139.49 | 1134.4 |
| C 自动启用配置并推迟加载 | 136.53 | 1062.5 |
| 最终版另测，增加设置文档按行加载 | 138.53 | 1097.7 |

最终版三次为 140.92、137.52、138.53 MiB。相对 A 节约约 62.4 MiB，主要来自分配器。C 前两次尚未补充外部启动器参数检查。后台任务和网络状态有波动，不能由此推断启动提速或按行加载单项收益。应用包未重建。

另用 tests/ui/test_history_physical_memory.py 各跑一次，8 个合成会话各 12 轮，每次切换等待 1.75 秒，测量版本为 A 与 C。pytest 不经 main.py，新版测试在启动前显式设置 MallocSpaceEfficient=1。第 16 次切换主进程 187.3 → 128.1 MiB，Servo 289.5 → 287.4 MiB。返回首页 33 秒主进程 170.7 → 128.2 MiB，两个版本的宿主均已退出。

首用回放在相同分配器配置下比较原版和最终版，主窗等待 3.2 秒后打开选模与设置页，每版 4 个独立进程。选模器从构造到网页回报高度中位数 307.2 → 303.4 ms，设置卡构造 46.8 → 49.2 ms，切到上下文页至可见且有图像 55.3 → 63.9 ms，插件页容器首次构造 8.0 → 12.2 ms。首开部分设置页有时间成本。512 种行类型组合的 CSS 和 JavaScript 拼接结果一致。离屏验证不覆盖原生桌面合成。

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

### 2026-12-26 · 工作台页签、长草稿、页面切换与代码卡片

macOS arm64、Python 3.14、Qt offscreen。本机同一组 `tests/perf/test_ui_interactions.py` 用例，旧版加载 `fda4f9e71` 的对应控件，改后加载工作树。丢弃前 5 次，草稿取 40 次、页签取 30 次。单位为毫秒。每次计时后处理 Qt 事件和延迟删除，数值仅代表同步操作耗时。旧版在耗时采集完成后未通过新增的按钮复用断言。

| 操作 | 原 P50 | 现 P50 | 原 P95 | 现 P95 |
| --- | ---: | ---: | ---: | ---: |
| 5000 行命令草稿末尾输入 | 7.235 | 0.335 | 7.524 | 0.395 |
| 5000 行带附件草稿末尾输入 | 2.639 | 1.076 | 2.939 | 1.118 |
| 40 页签首尾调序 | 8.279 | 0.137 | 9.640 | 0.160 |
| 在 40 页签上新增并关闭一页 | 15.456 | 0.651 | 16.718 | 0.810 |

主内容区连续完成 100 次切换后，栈内保留的 QVariantAnimation 从 100 个降到 1 个。两段切换各采样 3 次，执行内容替换的中位时间从 305 ms 降到 177 ms，动画结束从 612 ms 降到 404 ms。这部分时间包含设定的动效时长。反向点击、窗口宽度变化和减少动态效果分别见 `test_content_stack_slide.py` 和 `test_workbench_tab_drag.py`。

代码块工具栏与图标使用共享 CSS，保留行号、语法高亮、复制与保存操作。对 `test_heavy_history_delivers_last_paragraph` 的 2800 段 Python 围栏，正文 HTML 从 7,081,228 降到 2,265,228 字节，不含页面公共骨架。该用例检查末段进入文档及页面高度，不能据此推算用户首屏绘制延迟。并发跑重负载测试时，曾出现文档已有末段但巡检探针超时触发重载的情况。现在探针有子节点即返回，避免再次读取整页文字及同步测量布局。仍需区分主机负载和页面实际无响应。

同一窗口从会话 A 切到新会话 B 时，A 因空间不足而临时收起的工作台不能在左侧卡片退场后挤窄 B。恢复前比较挤压时的会话键，保留同会话恢复逻辑。对应回归在 `test_sidebar_smart_collapse.py` 和 `test_welcome_layout.py`。工具卡片有描述但没有文件路径时，若插件提供预览目标，Qt 和网页卡片都在右侧保留「查看详情」，验证见 `test_terminal_workbench.py`。

设置页在首次测高前保留 320 px，透明视图下绘制静态占位，实测高度到达后允许短页缩回。检查 `test_background_selftest.py::test_settings_navigation` 时等页面提交高度、占位撤下后再截图。

复测命令为 `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -qs tests/perf/test_ui_interactions.py`。离屏测量未覆盖系统合成器、实体鼠标或触控板。

整窗抽样用 `DRIFOX_CANVAS_INK=all DRIFOX_CANVAS_SESSION=1 QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -qs tests/ui/test_servo_canvas_session.py`。一次往返 255 步，最远离底 11,520 px，103 次占位或遮罩采样未检出空白，407 次正文采样未检出纯色，21 次交接图像对比一致。单步 P95 为 21.55 ms，包含测试主动等待 16 ms 和 Qt 事件处理。追加 80 批文本收到 186 个呈现信号，信号间隔 P95 为 19.56 ms，最终离底 0 px。该项为当前工作树观测，未对照旧版本。

## 2026-12-26 交互专项复测

### 操作与边界

- 批量粘贴模型名时按首次出现顺序去重并置顶。先创建前 12 行，后续每批至多 6 行，约 5 ms 后交回事件循环。模型数据立即可查，尚未显示的行也能批量启停。启停只更新文字颜色和开关状态。
- 在长草稿中输入时，草稿缓存复用同一份 Python 字符串。模型补全直接读取下拉框的数据模型。
- 会话内搜索先定位再显示，数字随定位即时更新，底部细线展示当前匹配位置。边缘导航缓存至多 12 条裁切后的预览排版结果，换会话失效，键盘模式停止鼠标轮询。
- 开关、预览和工作台反向切换时从当前帧继续，遵循减少动态效果设置。回复面板解除裁剪时保留内容自然高度，避免小窗口内成果行突然缩短。各页正文显式采用常规字重。
- 流式回复末段符合条件的长 Markdown 在渲染池排版，卡片复用或新一轮开始后丢弃旧结果。协议扩展和特殊围栏仍走原渲染路径。测试读取 Servo 最终文档，核对 650 段正文和加粗结束标记。

### 局部操作

macOS、Qt offscreen，同一工作区、同一组测试。对照组导入 e555966a4 中对应的六个原始模块，其余依赖不变。只计同步处理，事件循环和延迟删除在计时区间外。前三项预热 5 次，再分别采样 40、40、10 次。预览测量重复访问，首次访问仍需排版。

| 操作 | 改前 ms | 改后 ms |
| --- | ---: | ---: |
| 约 43.5 万字符草稿带监听器追加单字 P95 | 5.347 | 2.482 |
| 五条长回复之间往返，单次预览 P95 | 1.530 | 0.050 |
| 重载 1000 个候选 P95 | 33.952 | 0.209 |
| 240 个模型中后续 228 行的累计构建 | 871.9 | 168.7 |
| 同一批模型中最慢一次建行回调 | 38.2 | 5.0 |
| 批量停用 240 个模型 | 51.8 | 5.4 |

### 整窗观察

80 轮会话、约 4.8 万字符流式回复。单位为毫秒，每格为主线程 8 ms 心跳的 P95 / 最大间隔。工作区存在并行改动，整窗结果仅观察波动，不能将变化全部归因于单项修改。

| 场景 | 改前 | 改后第一次 | 改后第二次 |
| --- | ---: | ---: | ---: |
| 首屏 | 12.6 / 19.8 | 11.9 / 14.6 | 10.4 / 22.1 |
| 切换会话 | 11.9 / 27.5 | 11.9 / 31.3 | 12.6 / 31.3 |
| 滚动 | 15.7 / 20.7 | 14.0 / 23.1 | 13.7 / 25.4 |
| 流式回复 | 9.1 / 59.7 | 9.1 / 69.1 | 9.1 / 40.3 |
| 历史列表 | 12.3 / 44.2 | 11.8 / 44.3 | 12.8 / 33.1 |

流式收尾同步调用从 28.1 ms 降到 13.0 和 18.8 ms。随后等待文档高度稳定分别为 1797.1、1794.2 和 1593.0 ms。另一次加探针运行中，流式输入阶段的 81.5 ms 间隔与一次 51 ms 的 Python 第 2 代垃圾回收重合。未改变全局回收策略。整窗仍可能出现长帧，原生合成和实体设备交互需单独验证。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -qs tests/perf/test_ui_interactions.py
.venv/bin/python -m pytest -q tests/widgets/test_{desktop_interactions,servo_band_switch,sidebar_hover_workbench,inline_todo_panel}.py
.venv/bin/python -m pytest -q tests/ui/test_{reply_panels,long_reply_finish,inline_panel_scroll,message_search_flow,sidebar_drag_live,background_selftest}.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history --session-rounds 80 --stream-chars 48000 --rounds 3
```

## 消息历史刻度

短会话每问一格。长会话按视口高度分组，滚动正文只更新阅读标记，刻度对应的轮次范围保持不变。每组优先预览第一个书签，未收藏时预览组首，最后一组默认预览末问。

- 每格至少 8 问且预览卡空间足够时，在卡片内拖动横条选问，左右两端对应组首和组末。窄卡优先保留当前轮号，必要时隐藏端点数字。
- 在刻度或预览卡上滚轮逐问微调，选择限制在当前组内。点击卡片正文或左侧刻度跳转。切换长短回复时横条位置不变。
- 键盘聚焦刻度后，回车展开，上下键逐问移动，PageUp / PageDown 切换相邻分组，Home / End 到首尾，B 切换书签，回车确认，Esc 收起。

批次前缀表和反向索引在一次遍历中建立，随驻留会话保存和恢复。重复的轮次 ID 拒绝定位。旧消息有唯一时间戳时仍核对正文摘要，缺失或重复时间戳时按原来的时间戳、正文摘要和出现次数查找，最坏仍需线性扫描。

### 切回运行中的会话

后台续发时，回复卡可能先于提问写入会话。切回后，界面在收到提问、收到消息快照或流式结束时，把提问和原回复卡登记到同一轮。驻留的回复卡仍在、提问卡已回收时，复用刻度的原位补卡逻辑，不启动跳转。首问落库前切走的会话可以从运行中的引擎取回。

离屏主窗口回归见 `tests/ui/test_question_bubble_recovery.py` 和 `tests/ui/test_kept_session_scroll_restore.py`。用可控引擎分别延后消息写入和通知，检查重复提问的轮次 ID、视口中的问答顺序、再次点击刻度后的卡片数量，以及连续切换后的流式更新。

### 刻度局部测量

以 `358690489` 为基线，Qt offscreen，640 × 480 视口，每问一条 user、一条 assistant，10 万问合并为 25 格。按旧、新、新、旧顺序运行独立进程。表中为两次进程内中位数的范围，单位为毫秒。查找用空操作代替实际滚动，时间不含建卡、分页及网页排版。

| 操作 | 改前 | 改后 |
| --- | ---: | ---: |
| 1 万问，按 ID 查找批次 | 1.01–1.04 | 0.0018–0.0020 |
| 10 万问，按 ID 查找批次 | 10.62–10.71 | 0.0020–0.0021 |
| 10 万问，按唯一毫秒时间戳查找末问 | 28.74–30.16 | 0.0012–0.0013 |
| 10 万问，更新阅读位置 1000 次 | 1.038–1.040 | 0.637–0.641 |
| 10 万问，重建带 ID 的批次索引 | 9.68–9.82 | 13.96–14.02 |

查找与阅读更新各计 31 组，旧消息末问查找 9 组，建表 11 组，每项先预热 3 次。用 tracemalloc 单独测量建表后的 Python 常驻分配，排除已有批次。1 万问从 0.76 增至 0.96 MiB，10 万问从 7.63 增至 11.31 MiB。该数值只覆盖索引，不代表整个会话内存。

回归用例在 `tests/widgets/test_history_edge_density.py`、`tests/widgets/test_question_edge_navigator.py`、`tests/widgets/test_question_edge_jump_recovery.py` 及 `tests/ui/test_history_first_paint.py` 的刻度场景。

## 2026-12-26 输入补全、长列表与流式正文

### 操作检查

| 场景 | 验收点 |
| --- | --- |
| 连续输入 `/`、命令名和类别标签 | 首次查询在下一轮事件循环处理，首帧按实际结果定高。后续输入在 32 ms 内合并，持续输入不会一直推迟刷新。 |
| 输入 `@` 或命令参数后立即按方向键、Tab 或回车 | 先更新待处理查询，再导航或确认。无匹配时，原本用于选中的回车不会误发送消息。Esc 能取消待显示的列表。输入法组合期间暂停参数同步。 |
| 滚动 `--model=` 选项，切换搜索词，清空后反向滚动 | 行复用后更新名称、说明、选中标记和真实索引。单独滚轮滚动允许键盘选中项离屏，指针和键盘可再次接管。 |
| 重复打开模型编辑页或切换主题 | 样式不变时跳过整表重设。颜色或字号变动会刷新已建行及其能力徽章。 |
| 展开长历史中的一段占位，切到其他会话再返回 | 等高替换期间只发布完整布局，保持滚动范围和阅读锚点。 |
| 逐包显示 Markdown，含分开的 SVG 围栏或标签 | 校验前缀后复用无图表文本的检查结果。回退、改写、半截围栏及未闭合标签由完整解析路径处理，不显示半截图表。 |

打开命令详情时按需读取模型、智能体、团队模板或插件列表。一个参数首次使用时取数，继续筛选复用本次数据，退出详情后释放。

命令、文件提及、参数和枚举值使用同一选中样式。左侧短线即时跟随键盘，行内底色沿用主题强调色。快速反向操作从当前进度继续。关闭动效或隐藏时直接落到目标状态。导航不重设整行样式表。

### 交替对照

macOS、Qt 5.15.14、offscreen。对照版本采用 `6060e3162` 的 `main_widget`、`card_viewers`、`bottom_input_area`、`model_list_edit_dialog`、`capability_badges`、`command_card`、`file_mention_card`，用独立进程加载，其他依赖共享。每组前后交替执行 3 次，以每轮 P50 的中位数报告。首次 End 每进程只执行一次。结果反映这批模块与同期工作区改动的合并效果。

| 操作 | 对照 ms | 工作区 ms |
| --- | ---: | ---: |
| 1500 个文件首次按 End，含布局和截图 | 913.31 | 7.55 |
| 3 万文件筛选 `module&23\|41`，仅同步筛选 | 21.273 | 5.232 |
| 文件列表下移 8 次再上移 8 次，含末帧截图 | 8.911 | 0.805 |
| 命令列表相同操作 | 55.586 | 1.199 |
| 240 个已建模型行重复刷新同一主题，含视口截图 | 117.622 | 2.406 |
| 240 个模型按关键字过滤后清空 | 0.474 | 0.455 |
| 从 2048 条历史占位中连续拆分 12 行 | 0.455 | 0.107 |
| 9.6 万字符分 80 包检查图表边界，合计 | 21.255 | 0.651 |

另测命令参数列表。1500 个候选从首次创建 1500 个控件改为最多 12 个。相同数据、相同截图路径下，一轮改前和一轮改后的首次展开分别为 137.83 和 6.21 ms。筛选至一个结果再清空，五次采样中位数分别为 209.94 和 1.42 ms。上述局部计时不含网络、文件扫描、动画播放完毕或系统合成。

### 整窗复测

180 轮会话，9.6 万字符混排。以下为主线程 8 ms 心跳的 P95 / 最大间隔，单位为 ms。不同轮次共享工作区发生了其他改动，复测二期间观察到并发编译和系统换页。整窗数据仅用于定位长停顿，无法据此推算屏幕帧率或判定单个改动的贡献。

| 场景 | 开始时 | 复测一 | 复测二 | 复测三 |
| --- | ---: | ---: | ---: | ---: |
| 首屏 | 18.2 / 59.4 | 9.2 / 20.0 | 47.3 / 74.6 | 9.3 / 18.2 |
| 会话切换 | 18.6 / 42.7 | 9.6 / 26.1 | 20.6 / 229.8 | 13.6 / 34.8 |
| 消息滚动 | 20.6 / 35.9 | 12.9 / 19.7 | 29.1 / 150.9 | 13.4 / 69.0 |
| 整窗改宽与重排 | 13.7 / 56.3 | 10.4 / 58.1 | 25.3 / 263.4 | 9.8 / 38.9 |
| 历史列表 | 14.4 / 65.4 | 9.7 / 39.2 | 10.8 / 57.8 | 9.3 / 39.8 |
| 流式回复 | 11.6 / 79.2 | 9.2 / 40.0 | 9.8 / 59.2 | 9.2 / 25.8 |

复测三的滚动场景仍记录到 69.0 ms 间隔，采样栈在切入会话后、滚动条步进前的准备阶段。连续改宽的同步派发 P95 从 6.4 降至 1.3 ms。9.6 万字符流结束后，高度探针等到两次相同读数的时间从 1593 增至 2105 ms，最终排版等待仍有波动。该项计入了异步回调和轮询，不等于主线程连续阻塞时间。

500 键输入独立复测 P95 为 3.63 ms、最慢 11.34 ms。`@app` 逐键最慢 9.42 ms。测试在离屏环境运行，未覆盖原生桌面合成、实际输入法候选窗和硬件滚轮。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -q -s tests/perf/test_completion_latency.py
.venv/bin/python -m pytest -q tests/widgets/test_{completion_responsiveness,interaction_fast_paths,ui_list_interactions}.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_command_completion_flow.py
.venv/bin/python benchmarks/bench_typing.py --chars 500 --with-mention
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,layout,history,stream --session-rounds 180 --rounds 2 --stream-chars 96000
```

## 2026-12-26 菜单导航与启动时输入

左侧卡片展开时，内部分隔条在首次计时前可能恢复上次的 216 / 84 分配。动画启动前按外框和侧栏的实际起点设置两层宽度。离屏逐帧复测中，侧栏从 304 → 216 → 253 px 的回弹改为 304 → 300 → 253 px。macOS 上拖开内部分隔条后同步标题栏遮挡，露出的侧栏开关立即恢复点击。验证见 `tests/ui/test_left_card_toggle.py` 和 `tests/widgets/test_left_card_sidebar_embed.py`。

工作台「更多」使用等高视图，按稳定页签 ID 确认。项目、成员、工作区、工作树共用 `ChoiceList`。键盘目标立即生效，120 ms 短线过渡可打断，滚动、换页或关闭后不再播放。命令卡按分组偏移定位，首行置顶时更新分隔线。

macOS、Python 3.14.6、Qt offscreen。在同一工作树按旧、新、新、旧依次加载菜单和命令模块的快照。每项预热 2 次、计时 16 次，含布局和抓帧。下表给出两进程的 P50，单位为毫秒。命令卡两端都已有轻量行控件，分支计时排除 Git 子进程。

| 操作 | 改前 | 改后 |
| --- | ---: | ---: |
| 80 页签菜单，子控件从 247 减至 6 | 13.61 / 17.61 | 2.66 / 2.35 |
| 打开含 2000 个项目的菜单 | 25.74 / 23.31 | 7.56 / 7.89 |
| 清空 2000 个项目的筛选 | 18.35 / 17.24 | 1.38 / 1.32 |
| 3000 条命令跨组 | 4.15 / 4.21 | 2.68 / 2.73 |
| 追加 2000 个本地分支 | 22.10 / 21.95 | 6.94 / 6.57 |

启动后 8 秒开始观察输入和前台流式状态，优先在 400 ms 操作间隙执行全代回收及常驻对象冻结，额外等待上限 4 秒。改用永久代计数差，去掉统计时的两次全堆枚举。连续输入 65 个字符，每次主动等待约 32 ms。旧定时器两次均在输入中间触发，最长按键间隔 67.0 / 65.6 ms，第一次写出结果后进程退出码 139。新定时器四次均在输入结束后触发，最长间隔 34.3 / 35.8 / 38.5 / 77.8 ms。最后一次处于高负载，输入后回收仍耗时 600.3 ms，调度无法消除全代回收本身的成本。

复测用 `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -qs tests/perf/test_navigation_latency.py`。在单独的离屏进程运行 `.venv/bin/python benchmarks/bench_scene_fluency.py --scenes startup_input`，避免影响其他场景。结果不代表原生桌面帧率。

## 2026-12-26 文件逐键筛选、选模转场、原图标注与历史首屏

### 交互边界

- 文件提及仅保留上一次查询结果和文件原顺序。同分项不按上一次排名排序。第三个字符首次启用模糊查询、新增或分支、删除查询字符、换根目录、增量重排及扫描完成都会重新检查候选。插件和会话照常取最新结果。
- 选模参数页沿用主题色、控件尺寸和减少动态效果开关。切换时列表保留在下层，输入框与菜单有自己的焦点，Esc 先收起菜单，再返回原查询。参数页退出前送出最后一笔修改。Servo 暂停时的 1 像素视口不改变下次打开时的表头和页脚尺寸。
- 附件和画廊后台读取本地图片。连续切换时保留已显示帧，只追赶最新目标。旧请求无法在另一份草稿打开预览。读图失败不清除原图笔迹。画笔按新线段刷新，矩形与箭头同时覆盖新旧边界。标注栏按组换行，复制与落盘在原图像素坐标绘制。
- 点击完成后后台合成、编码和写盘，等待期间可按 Esc 取消。只有仍有效的预览窗口才保留临时文件并替换或注入附件。取消不强行终止已经运行的解码或编码。失败保留笔迹，可再次保存。
- 首次置底时立即跟随已提交的高度变化。此前在锚定结束与 150 ms 重试之间，屏外落高曾使六张卡往下跳 64 px 再复位。覆盖有、无锚定两种时序。主动翻页、向上滚动、跳转阅读时仍让用户决定位置。
- 网页冷启动超过 1.5 秒时，普通短回复可先由 Qt 绘制单行摘要。只有当前历史消息、正文块和待展示文本三者一致才显示。工具、思考、富媒体和流式消息不走这条路径。该预览不改变 JS 就绪标志或真实排版回报，复杂内容仍可能等待。
- 两至四个不需折行的普通短段落按段间距估高，尾部新卡和前文占位使用相同估算。合成六轮历史，刻意暂停新建网页直到首屏保护退出，约 1.58 秒抓图，随后放行网页再抓图。16 px 字号下两段短回复原先预留 262 px，现为 126 px，网页最终高度 126 px。两次抓图时六张可见问答卡的纵坐标与高度逐一相同。不同字号、视口和消息内容仍由网页实测高度校正。
- 图片导出测试改为核对右键菜单弹出前后的实际页面高度。渲染看门狗发现子节点后会跳过读取高度，返回的 -1 不能用作布局判断。仍校验分段拼接、缩放、异步保存、出错后的还原与重试。浏览器测试结束时关掉自己创建的工作台首页，防止后续独立窗口测试关页时错把焦点交给它。

### 局部计时

同机 macOS、Python 3.14.6、Qt offscreen。文件对照使用本轮改动前的搜索和评分方法，按旧新、新旧、旧新顺序跑三组，每组预热 2 次后计 12 次四键过程。图片对照仅将 image_gallery、image_lightbox、image_annotations 三个模块替换成 6060e3162 的版本，交替先后跑五组。下表给出各组统计值的中位数，单位为毫秒。磁盘图片为三张 3840 × 2160 纯色 PNG，另有一张内存图。每组切换七次、移动画笔 120 次、保存一次。

| 操作 | 改前 | 改后 |
| --- | ---: | ---: |
| 3 万文件从 module_11 到 module_11223，四次同步筛选合计 P50 | 51.642 | 8.404 |
| 同一过程 P95 | 54.495 | 10.978 |
| 切图主线程派发 P50 | 15.224 | 0.155 |
| 切图至目标图 Qt 绘制事件返回 P50 | 18.06 | 18.69 |
| 标注移动含处理事件 P95 | 3.501 | 0.057 |
| 点击保存至主线程返回 | 221.18 | 0.14 |
| 保存至取得文件，含测试轮询等待 | 221.20 | 172.88 |

切图总等待略有增加。旧图在此期间仍可见，主线程可处理反向切换和关闭。保存时间受图片复杂度、透明通道和磁盘影响。文件计时不含防抖后的绘制。另在 520 个合成文件上对照改前排序和筛选，2300 次查询的结果与顺序一致。选模基准另用真实 Servo 进程核对 640 项均可搜索，最后仅挂载 24 行，滚轮、键盘与鼠标点击对应同一份完整索引。

### 整窗复测

同一工作树有多处同期改动，整窗结果不能归因于单项优化。主线程定时器设为 8 ms，间隔不等于帧率。四次运行使用同一条六场景命令。第三次复测包含贴底修复和冷启动摘要。下表单位为毫秒。首轮及复测均有后台任务，未控制系统负载。

| 场景 | 改前 P95 | 第一次复测 P95 | 第二次复测 P95 | 第三次复测 P95 |
| --- | ---: | ---: | ---: | ---: |
| 首屏 | 17.5 | 9.9 | 9.1 | 8.8 |
| 会话切换 | 39.5 | 12.2 | 14.5 | 9.5 |
| 滚动 | 22.7 | 9.6 | 10.3 | 9.1 |
| 流式回复 | 12.6 | 9.1 | 9.2 | 9.0 |
| 历史加载 | 11.9 | 9.2 | 9.8 | 9.1 |
| 调整布局 | 14.0 | 9.1 | 10.4 | 9.0 |

六场景合计达到 50 ms 的主线程间隔依次为 9、1、0、0 次。普通输入每键 P95 为 2.01、1.32、2.19、0.80 ms，@app 最慢一键为 34.99、8.20、15.94、5.55 ms。滚动场景末的主进程 RSS 采样为 219.5、211.0、277.9、277.1 MiB，流式场景末为 155.4、248.0、254.6、296.6 MiB。单点采样不代表驻留上限，未证实内存下降。高负载下曾出现长历史网页探针超时和首屏空卡，分组重跑通过。仍需在原生桌面合成下验证高负载和实物输入设备。

~~~bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -qs tests/perf/test_{preview_interaction,picker_interaction,completion_latency}.py
.venv/bin/python -m pytest -q tests/widgets/test_{mention_search_reuse,preview_responsiveness,picker_window,input_image_annotation}.py
.venv/bin/python -m pytest -q tests/widgets/test_{history_text_preview,history_jump_chunked_load,main_widget_scroll_anchor}.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_{history_first_paint,screenshot_annotation}.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_{message_png_export,builtin_browser,browser_web_shell}.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
~~~

## 2026-12-26 首帧可读性与窗口内反馈

| 操作 | 验收点 |
| --- | --- |
| 启动、新建会话、切换欢迎页签 | 内置首页首次可见时直接展示狐狸和问候语。保留狐狸动作与页签过渡，插件网页仍按需加载。 |
| 在短会话第二轮回答过程中切走再切回 | 两轮都能放进当前视口时，不因短文本占位过高而短暂出现滚动条。已有实测高度的历史卡仍按原高度恢复。 |
| 切入含代码块的历史会话 | 懒渲染前检查正文前 2048 字符的首个代码围栏。常用内置语言借用现有渲染线程池预热，最多一个在途任务。高亮标记、行号、复制内容保持一致。 |
| 悬停、滚离、改提示文字、清空提示 | 工具栏只补装有文字的提示，后续赋值仍生效。已显示的气泡只保留一条 120 ms 看护定时器。 |
| 连续收发通知、调整窗口尺寸、运行中修改提示 | 同组通知共用时间线。新通知从前一条外沿开始补位，可能越界时直接落位。缩放窗口立即对齐，手工定位的通知保持原位。 |
| 连点确认、打开中途按取消、启用减少动态效果 | 一次确认只触发一次操作。卡片从当前透明度退出。普通模式入场 120 ms、离场 80 ms，减少动效时直接结束。 |

### 局部性能对照

macOS、Qt offscreen、2 倍缩放。交替运行 5 组新旧进程，每组 35 次，去掉前 5 次，取 5 组各自 P50 和 P95 的中位数，单位为毫秒。弹窗与通知对照仅将 `app/ui/dialogs.py` 和 `app/ui/info_bar.py` 替换为 `6060e3162` 的版本。工具栏对照在当前实现上切换 `only_with_text`，105 个控件中 28 个已有提示。

| 测量项 | 改前 P50 / P95 | 改后 P50 / P95 |
| --- | ---: | ---: |
| 1440 × 900 弹窗过渡，逐帧整窗抓图 | 5.397 / 6.276 | 1.840 / 2.394 |
| 8 条通知重绘，各抓图一次 | 1.078 / 1.777 | 0.774 / 1.369 |
| 8 条通知关闭首条并补入一条，含创建与布局 | 0.414 / 0.709 | 0.565 / 0.891 |
| 工具栏补装悬浮提示 | 0.441 / 0.717 | 0.030 / 0.041 |

弹窗只对卡片做透明度合成，遮罩直接绘制。通知状态图标按主题与设备比例复用。批量进出要设置过渡和处理文字重排，单次中位数增加 0.151 ms。抓图耗时不含桌面合成，也不能换算成显示器帧率。

### 整窗复测

使用下方整窗命令。40 轮会话，模拟输出 48000 字符。记录 8 ms 主线程心跳间隔的 P95 / 最大值，单位为毫秒。以下三轮在接入高亮预热前采集，工作区同时有消息渲染、输入区与面板改动。第三轮有并发编译和渲染负载，保留原始读数。

| 场景 | 第一轮 | 第二轮 | 第三轮 |
| --- | ---: | ---: | ---: |
| 首屏 | 9.9 / 21.0 | 18.0 / 29.9 | 42.9 / 96.2 |
| 切换会话 | 14.5 / 45.1 | 13.1 / 43.4 | 42.0 / 70.3 |
| 滚动 | 11.6 / 15.9 | 10.3 / 13.5 | 32.1 / 83.1 |
| 流式回复 | 9.2 / 61.7 | 9.1 / 41.3 | 12.9 / 125.9 |
| 整窗改宽 | 12.3 / 52.0 | 10.8 / 40.1 | 18.0 / 106.1 |
| 历史列表 | 10.3 / 31.7 | 12.2 / 88.4 | 11.4 / 74.4 |

260 键输入的单键 P95 分别为 2.04、2.68、2.37 ms，最大值为 3.80、27.74、6.86 ms。三个样本均通过输入探针。另一次逐事件跟踪中，流式期出现一次 32.5 ms 的全代垃圾回收。高亮探针记录了 Python 词法器的首次初始化从主线程转到渲染线程，不能由此推断每次切换都节省相同时间。

### 接入高亮预热后的复测

相同命令连续运行三个独立进程。表中为 8 ms 主线程心跳间隔，单位为毫秒。运行负载和同一工作区内的其他改动都会影响结果，无法把整窗差异单独归因于高亮预热。

| 场景 | 第一轮 P95 / 最大值 | 第二轮 P95 / 最大值 | 第三轮 P95 / 最大值 | ≥ 50 ms 总次数 |
| --- | ---: | ---: | ---: | ---: |
| 首屏 | 10.5 / 14.3 | 9.6 / 12.1 | 9.1 / 15.5 | 0 |
| 切换会话 | 10.5 / 19.2 | 9.1 / 20.4 | 9.1 / 28.6 | 0 |
| 滚动 | 9.0 / 11.9 | 9.1 / 12.0 | 9.3 / 14.0 | 0 |
| 流式回复 | 9.0 / 28.7 | 9.1 / 29.9 | 9.0 / 24.1 | 0 |
| 整窗改宽 | 9.1 / 17.6 | 9.1 / 20.8 | 9.1 / 20.9 | 0 |
| 历史列表 | 9.1 / 29.4 | 9.1 / 26.8 | 9.1 / 29.1 | 0 |

260 键输入的单键 P95 分别为 0.77、1.10、0.92 ms，三轮中最慢一键为 2.17 ms。整窗 UI 回归通过 109 项，跳过 3 项，另有 4 项未选中。相关组件测试通过 303 项，交互性能用例通过 26 项，窗口反馈性能用例通过 5 项。所有结果均来自 Qt 离屏环境。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,layout,history --session-rounds 40 --stream-chars 48000 --rounds 2
python benchmarks/bench_typing.py --chars 260 --with-mention
QT_SCALE_FACTOR=2 python -m pytest -m perf -q -s tests/perf/test_surface_feedback.py
python -m pytest -q tests/widgets/test_{surface_feedback,simple_hover_tooltip,simple_hover_tooltip_cleanup,mask_dialog_close_guard,common_dialogs,history_jump_chunked_load,card_render_core_highlight_cache}.py
python -m pytest -q -m ui tests/ui/test_{welcome_layout,kept_session_scroll_restore,inline_panel_scroll,left_card_toggle}.py
```

## 2026-12-26 共享帧、控件交互与模型刷新

macOS arm64，Python 3.14.6，PyQt5 离屏平台。所有会话和输入由测试构造。整窗包含实际 Qt 布局和 Servo 绘制，未测桌面合成、触控板或系统光标。

### 改动和操作边界

- macOS 的 Servo 文件帧用只读 `QFile.map`，映射失败沿用 `mmap`。最后一个读取者归还缓冲区后再解除映射。像素复制、脏列、旧代次丢弃和回执顺序保持原样。
- 滚轮、改尺寸和焦点守卫共用一个按事件类型分发的入口。macOS 普通输入跳过选区读取。独立标题行下方的聊天正文不再逐个安装拖窗监听，标题栏空白区与工作台页签仍按原有规则处理。
- 设置页和助手页的分段导航复用标题栏的选中滑块，前景色即时更新。快速改选从当前帧续接，隐藏或移除条目时终止旧动画。方向键跳过禁用项，Home 和 End 定位两端。关闭动效后立即定位，重复点击保留点击回调且不重复切换状态。设置折叠卡验证了回车、反向展开和箭头同步。
- 模型刷新按插件注册顺序逐家、逐模型读取已选条目。保留同名合并、服务商独立能力、旧编码和解析失败回退。测试数据为 40 家各 100 个模型，单独记录 Python 分配峰值和转换后保留量，排除网络与磁盘。
- 普通正文跳过追问保护区间的全文扫描，保留代码示例、普通链接和未闭合标签。完整追问沿用原有的去重与展示逻辑。

### 局部测量

同一进程内切换映射实现或过滤器注册方式。控件与共享帧各预热 4 组，再测 20 组。模型转换交替 10 组，另用 tracemalloc 采一次分配。时间单位为毫秒。

| 操作 | 原方式 P50 / P95 | 本次实现 P50 / P95 |
|---|---:|---:|
| 共享帧依次请求 15、140、4425、0 KiB | 12.01 / 13.06 | 0.33 / 0.39 |
| 120 个控件连续调宽 8 次 | 2.01 / 2.23 | 1.25 / 1.57 |

4,000 个模型的转换耗时中位数从 10.10 到 8.72 ms，Python 分配峰值从 9.28 到 3.58 MiB，保留量从 3.58 到 3.56 MiB。

另一组带计数器的整窗滚动中，37 次共享帧容量变化累计 114.78 → 12.00 ms。使用 cProfile 单独记录同为 60 轮对话、运行参数 rounds=3 的滚动场景，标题栏拖动过滤器回调 11,589 → 2,418 次。计数和函数内耗时不能换算成整窗帧率。

### 整窗复测

`bench_scene_fluency.py` 使用 8 ms 主线程心跳。下表为三个独立进程各自 P95 的中位数，单位为毫秒。运行期间同一工作区有并行修改和其他进程负载，整窗数字仅描述当时观察到的交互表现。

| 场景 | 改前 P95 | 复测 P95 | 改前三轮最长间隔 | 复测三轮最长间隔 |
|---|---:|---:|---:|---:|
| 主窗口首次显示 | 12.2 | 10.1 | 38.1 | 17.8 |
| 会话切换 | 14.0 | 10.4 | 51.8 | 45.4 |
| 长会话滚动 | 14.5 | 11.1 | 78.6 | 32.2 |
| 流式输出 | 9.2 | 9.1 | 159.9 | 34.8 |
| 打开历史 | 18.9 | 9.2 | 85.2 | 40.4 |
| 长卡布局 | 9.2 | 9.1 | 26.4 | 25.0 |

这三轮中，间隔达到 50 ms 的次数合计从 13 次变为 0 次。每个进程只取六个场景结束时最大的主进程 RSS，三轮中位数为 296.5 → 297.8 MiB，未观察到整窗常驻内存下降。最后的普通正文扫描优化另以 36 项渲染用例验证，未单独归因到整窗数字。

其他高负载复测中，流式输出曾出现 245.3 ms 的心跳间隔，短历史也曾在首屏揭示后跳动。交替预建 6、2、2、6 张卡测试时，首次采样分别为 58.2、37.3、37.5、55.1 ms。四次均未出现超过 4 px 的已显示卡片跳动，增加同步预建未稳定改善正文出现时间，因此保留默认数量和原有超时。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -q -s tests/perf/test_{settings_interaction_costs,ui_event_guards,provider_catalog_costs}.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 60 --stream-chars 48000 --rounds 2 --tag ui-review
.venv/bin/python -m pytest -q -m ui tests/ui/test_{history_first_paint,current_chat_actions,message_fold_frames,workbench_card_pixels}.py
```

## 2026-12-26 侧栏开合、设置页与图标重绘

### 交互和回归

- 在宽 900 px 的离屏窗口中打开左栏，拖至 220 px 后收起再打开。原实现会在调用 `setSizes` 时排队一次尺寸刷新，等动画启动后又把它重置到第 0 帧。对三次动作合计计数，修复前一次跟踪中 `_animate_height` 调用 5,194 次，重开后宽度停在 0。现在刷新出队时复查动画方向，同样的跟踪只启动 3 次动画，恢复到 220 px。具体次数随机器负载变化。
- 每次隐藏仅调用一次卡片的业务方法。左栏插件在注册前按控件的堆叠声明分流，切换只显示当前页。换会话先摘旧会话的后台页，关闭或卸载当前页后同步前一页。旧测试改为复用两阶段构建的窗口，并直接验证整页卡在左栏开合时没有切换。清理插件使用真实界面，测试中不执行磁盘扫描。
- 设置卡的箭头和高度使用同一个动画对象，反向从当前帧开始。标题不随内容上移，鼠标在原位置仍能命中箭头。隐藏或减少动态效果时直接落到最终状态。动态卡开合不再重设整棵控件树的样式，宽度不变时不重复测量布局。
- 插件配置保存后只移动受影响的行，保留输入焦点。分批挂载按最新顺序补齐，过期表单发来的状态变更不会覆盖重载后的插件。选中背景与页签复用同款主题指示器，方向键只在可见行间移动。重置筛选只应用一次，随即取消待执行的搜索。
- 内置着色图标按资源路径、颜色及物理尺寸使用 Qt 的有界像素缓存，保留磁盘插件图标热替换。

### 同一工作区交替对照

macOS，PyQt5，Qt offscreen。分别启动独立进程，按旧、新、新、旧顺序运行，只替换设置卡、动态高度、插件设置页和主题图标四个模块。每格为两次测试各自的中位数，单位为毫秒。设置卡取预热后 12 轮，插件排序取 10 次，图标绘制取 55 次。点击计时只含同步处理，动画按指定时间推进。

| 操作 | 修改前 | 修改后 |
| --- | ---: | ---: |
| 120 行设置卡点击展开 | 6.881 / 6.881 | 0.376 / 0.254 |
| 120 行设置卡点击收起 | 6.846 / 6.141 | 0.084 / 0.056 |
| 展开末帧和一次事件处理 | 4.916 / 4.273 | 4.154 / 2.914 |
| 80 个插件中一项状态更新到列表排稳 | 24.418 / 22.212 | 0.633 / 0.731 |
| 双倍缩放下绘制 24 个着色图标 | 1.316 / 1.348 | 0.063 / 0.049 |

### 完整窗口采样

40 轮历史，48,000 字符流式回复，2 轮切换。每格是主线程 8 ms 心跳的 P95 / 最大间隔，单位为毫秒。共享工作区同时有多处渲染、启动和输入相关修改，以下数据仅用于观察整个工作区的运行状况，不能用于分摊单项收益或换算桌面帧率。

| 场景 | 初测 | 复测一 | 复测二 |
| --- | ---: | ---: | ---: |
| 首屏 | 23.3 / 30.2 | 9.4 / 18.0 | 9.2 / 16.4 |
| 切会话 | 45.6 / 77.5 | 10.6 / 30.2 | 11.6 / 32.3 |
| 滚动 | 38.2 / 77.6 | 11.0 / 17.2 | 10.7 / 16.0 |
| 连续输出 | 12.9 / 211.4 | 13.6 / 92.8 | 9.2 / 36.9 |
| 历史加载 | 17.2 / 68.9 | 14.5 / 95.9 | 9.7 / 29.8 |
| 调整窗口 | 10.7 / 22.9 | 11.9 / 20.9 | 9.4 / 26.4 |

从初测到两次复测，260 键输入的单键 P95 分别为 2.59、2.78、1.55 ms。240 个模型中后续 228 行的最慢批次分别为 15.4、6.6、5.2 ms。末场布局后的进程驻留内存分别为 194.2、148.4、291.2 MiB，未观察到稳定的内存降幅。连续输出和历史加载仍偶有超过 50 ms 的主线程间隔。

60 轮折叠测试检查了正文末行和页脚的像素间距及中途反向。双倍缩放的混合会话复测得到 445 条正文采样、442 条锚点采样，未见空白或锚点偏移。保留了测量条件，硬件输入和桌面合成需要在实际设备上另测。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -qs tests/perf/test_{settings_transitions,plugin_settings_updates,tinted_icon_paint}.py
.venv/bin/python -m pytest -q tests/widgets/test_{settings_transition_frames,plugin_settings_page,dock_transitions,floating_card_reopen_repro,frame_mapping_lifetime,tinted_icon_paint}.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_{dock_stack_flow,left_card_toggle,settings_first_use}.py
DRIFOX_FOLD_CYCLES=60 .venv/bin/python -m pytest -q -m ui tests/ui/test_message_fold_frames.py
QT_SCALE_FACTOR=2 DRIFOX_CANVAS_INK=all DRIFOX_CANVAS_STRICT=1 DRIFOX_CANVAS_SESSION=1 DRIFOX_CANVAS_MIX=1 DRIFOX_CANVAS_WHEEL=640 .venv/bin/python -m pytest -qs -m ui tests/ui/test_servo_canvas_session.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
```

## 2026-12-26 提问翻页、排队编辑和搜索提交

macOS、Qt offscreen、本地 Servo。保留现有抽屉和键盘交互。提问选项即时切换，只有底色和描边随动效开关过渡。翻页复用同类控件，按选项位置恢复答案，自定义草稿与提交内容分开。排队消息仅刷新发生变化的行。下拉和补全默认按等高行度量，显式设置行高或字体时恢复逐行度量。非 Windows 头像预热使用系统界面字体。

局部对照用修改前保存的模块与当时工作区交替加载，两组旧、新、新、旧。表中为各版本四轮进程中位数的中位数，单位毫秒。每次问答和队列操作包含一次事件处理，取预热后 20 次，下拉含填充、定位、抓取列表，取预热后 16 次。第二组机器负载较高，仍计入结果。

| 操作 | 修改前 | 修改后 |
|---|---:|---:|
| 九项轮选中的一次切换 | 4.98 | 0.19 |
| 前后翻页中的一次切换 | 11.97 | 2.04 |
| 48 条长消息交换两行 | 16.96 | 0.28 |
| 48 条长消息编辑后取消 | 68.20 | 4.85 |
| 普通下拉 3000 行 | 53.95 | 3.24 |
| 可编辑下拉 3000 行 | 52.52 | 5.20 |
| 过滤并显示 3000 行补全 | 47.44 | 1.55 |

快速提交查找时先定位目标，再给其他卡片加普通高亮。保持高亮脚本相同，独立一组旧、新、新、旧，去掉预热后每轮五次。一万处匹配，Shift+Enter 至末项位置回调的中位数依次为 106.79、76.85、73.83、96.89 毫秒。首次排版仍会超过 50 毫秒。高负载的一轮可编辑下拉 P95 达到 42.10 毫秒。

测试期间共享分支有并行更新。长会话含 80 轮对话，切换场景共切换 3 次。两次整窗复测覆盖首绘、切换、滚动、流式、历史和布局，8 毫秒心跳 P95 落在 9.1–11.0 毫秒。第二次切换与滚动的 P95 高于初测。整窗值无法归因于单项改动，也不能换算为屏幕帧率。独立物理内存测试切换 48 次，Qt 与 Servo 合计 577.1 MiB，返回空会话 8 秒后 Servo 已退出，主进程保留 199.2 MiB，较初始多 44.8 MiB。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -q tests/widgets/test_{answer_feedback,control_press_feedback,search_submit_order,message_search,combo_popup_feedback}.py
.venv/bin/python -m pytest -qs tests/perf/test_{question_interactions,queue_interactions,picker_popup_costs,search_submit}.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_{reply_panels,message_search_flow,composer_focus_frames,settings_first_use,theme_mode_switch}.py
DRIFOX_MEMORY_SOAK=1 .venv/bin/python -m pytest -qs -m ui tests/ui/test_history_physical_memory.py
```

## 2026-12-26 文件回删、命令筛选和滚轮换向

文件提及最多保留 24 行。结果变少时收起空闲行，回删时复用，名称和路径分别更新命中。命令索引按目录和置顶集合刷新，输入 `#ski` 后补成 `#skill` 或继续追加 `#agent` 都会重新匹配全部合规条目。两种菜单共用键帽动效，鼠标划过图钉时描述和快捷键位置固定。

macOS、Qt 离屏，同一套依赖交替运行修改前后模块快照，顺序为旧、新、新、旧。表中是两轮各自的 P50，单位为毫秒。每次计时含筛选、重新绑定和抓图。共享工作区同期有目录检索和控件改动。

| 操作 | 修改前 | 修改后 |
| --- | ---: | ---: |
| 2,000 个文件收窄至一项再退格 | 16.79 / 13.16 | 3.47 / 3.44 |
| 3,000 条命令含描述，切换搜索条件 | 7.71 / 7.50 | 4.18 / 3.42 |

单格 4.5 像素时，20 次正反滚动从偏离 20 像素变为回到起点，两格同向累计 9 像素。保留默认即时滚动和触控板像素直通。可选过渡按当前帧续滚，换向或外部拖动时取消旧目标。跨屏拖选以正文实际行位置起选，检查第二次滚动后首段选区仍在。硬件输入和桌面合成未测。

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest -q tests/utils/test_scroll_tuning.py tests/widgets/test_{card_drag_selection,completion_redraw,combo_popup_feedback}.py
.venv/bin/python -m pytest -qs tests/perf/test_completion_redraw_costs.py
```

## 2026-12-26 大目录首帧与菜单检索

项目、工作区、成员和分支菜单共用 SDK 的 `ChoiceSearch`。焦点描边支持中途反向和关闭动效，计数与清除按钮不改变编辑区宽度。批量装入项目名称，连续筛选只更新可见性变化的行。方向键及 Page Up、Page Down 保留输入焦点。

文件扫描按父目录建立索引。实时大清单搜索每批至多 8192 个候选，输入变化取消旧批次，确认时补完当前查询。文件已预热时，历史标题在后台读取，返回后保留可见路径未变的键盘选择。过期重扫时按最后输入筛选，未知目录不能误选根目录文件。

在 macOS 离屏环境交替运行六个进程。基线替换 `f6b08001d` 的 `choice_list.py`、`project_tray.py`、`file_mention_card.py`，其他依赖和脚本共用。下表取三轮各自中位数的中位数，单位毫秒。目录使用预建模拟清单，计时包含控件抓帧。桌面合成、物理输入和文件系统扫描耗时不在对照内。

| 操作 | 基线 | 工作区 |
| --- | ---: | ---: |
| 打开 2000 个项目的菜单 | 7.26 | 2.42 |
| 切入含 6 万个文件的单层目录 | 21.256 | 2.465 |
| 6 万个文件实时模糊查询，每次输入中最长的事件处理 | 17.656 | 2.785 |
| 同一查询从输入到首帧 | 19.677 | 17.583 |
| 模拟读库延迟 50 毫秒，已预热的文件首帧 | 54.189 | 0.596 |
| 同一模拟中，会话标题齐备 | 54.354 | 54.166 |

复测用 `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -qs tests/perf/test_directory_navigation.py tests/perf/test_navigation_latency.py::test_project_search`。回归覆盖目录粘贴、后台刷新、立即回车、切项目、关闭菜单、减少动效与中途换词，见 `tests/widgets/test_mention_cold_open.py`、`test_mention_search_reuse.py` 和 `test_navigation_feedback.py`。

## 2026-12-26 启动后左侧历史会话列表

侧栏先于历史插件创建。历史插件隐藏自己的按钮，注册服务后，按钮列表可能完全相同。侧栏现在在比较按钮前同步历史页。重复刷新保留已有页面，服务替换或卸载时移除旧页。收起侧栏、使用工作区树或标题栏专属列表时，等用户回到展开的会话列表再创建历史页。

macOS Qt 离屏运行 `main.py`，使用独立数据目录、内置插件、9 个项目和 306 条合成会话。启动后不做界面操作。修复前开关启动动画各测一次，进入主程序 10 秒后历史页仍未创建。修复后每种状态各测三次，通过侧栏抓图观察会话标题出现，采样间隔约 32 毫秒，随事件循环负载波动。Web 页面首次报告画面时可能只显示「已归档」。

| 启动动画 | 从主窗口显示到看到标题，三次采样 | 从进入主程序到看到标题，中位数 |
| --- | --- | ---: |
| 狐狸动画开启 | 159、166、169 ms | 6.22 s |
| 关闭 | 1450、1639、1542 ms | 1.77 s |

动画开启时，主窗口显示前已读到全部会话。关闭时，窗口先显示启动占位，再加载插件。测量不包含原生桌面合成或用户安装的插件。回归检查首屏像素、搜索后打开会话，以及无按钮变更时的延迟注册、热重载与卸载。

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest -q tests/plugins/test_sidebar_history.py
.venv/bin/python -m pytest -q tests/ui/test_background_selftest.py::test_history_search
```


## 2026-12-26 设置下拉、提示与侧栏恢复

macOS、Qt offscreen、本地 Servo。相同依赖下交替运行六个进程，每侧取三次中位数。246 种字体首次展开由 383.97 ms 降到 21.36 ms，首屏由 246 行减至 11 行。80 个长标题换色由 66.87 ms 降到 12.22 ms，宽度微调由 64.25 ms 降到 37.63 ms。160 个隐藏提示换肤由 26.755 ms 降到 0.018 ms。测量涵盖脚本及布局，未测桌面呈现。

侧栏反向动画验证到最后一帧。工作台因挤压而自动恢复时保留用户左栏宽度，工作台记忆宽度不变。启动计时器只临时调整默认老年代阈值，在回收前或关窗时还原。100 轮会话对照中，第二次滚动的最长心跳间隔中位数由 44.1 ms 降至 34.8 ms。另一次六场景回放在流式阶段仍有 50.4 ms 间隔，同场记录 32.5 ms 全代回收。

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest -qs tests/perf/test_settings_options.py tests/perf/test_tooltip_costs.py
.venv/bin/python -m pytest -q tests/core/test_startup_idle.py tests/widgets/test_workbench_header_row.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_sidebar_drag_live.py tests/ui/test_jump_button_frames.py
.venv/bin/python benchmarks/bench_scene_fluency.py --startup-idle --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 100 --stream-chars 48000 --rounds 3 --repeat 2
```

## 2026-12-26 长会话查找、模型候选和回复文件审阅

macOS arm64、PyQt5、Qt offscreen。用户气泡跨卡复用一段最多 256 个选区，换词或改正文时失效。模型候选按需加载，折叠箭头和高度可从中途反向。文件列表复用相同路径的行，按批补齐大清单。文件对比在后台生成，撤销预览只接收当前选择的报告，迟到的结果不能覆盖文件变更警告。

| 操作 | 基线 | 复测 |
| --- | ---: | ---: |
| 120 批混排历史搜索“结果”，中位耗时 | 6.298 ms | 1.704 ms |
| 5 万处匹配，切出再返回同一用户气泡，中位耗时 | 9.432 ms | 0.025 ms |
| 4000 个候选全部加回并抓图，交替对照中位耗时 | 166.78 ms | 14.55 ms |
| 160 个文件展开后更新单行统计并抓图，中位耗时 | 45.724 ms | 0.956 ms |
| 2.4 万行文件切换撤销预览，选择回调范围 | 16.62–35.78 ms | 0.07–0.09 ms |

全部加回在同一进程交替测试，每组去掉首次后取 8 次。替换为 `6452fc49f` 的 `_fill_rows` 和 `_add_tokens` 得到基线，单独使用工作区当前 `_fill_rows` 为 30.24 ms，两者都使用工作区实现为 14.55 ms。其余数据为共享工作区前后采样。160 行首次展开的同步处理从 27.42 降至 3.45 ms，全部挂载并抓图从 50.12 增至 63.09 ms。后台报告到达渲染入口需 27.94–46.22 ms，含轮询，不含 Servo 绘制。真实 Servo 文档的选择一致性另测。以上测量不包含原生桌面合成。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -qs tests/perf/test_bulk_ui_actions.py tests/perf/test_file_changes_interaction.py tests/perf/test_picker_and_find_navigation.py
.venv/bin/python -m pytest -q tests/widgets/test_search_and_candidates.py tests/widgets/test_file_review_interaction.py
```

## 2026-12-26 · 页签调度、长回复末帧与模型列表

- 页签切换排入下一轮事件循环。高亮在布局变化时沿用当前位置和结束时间。按压只改主题色，不移动图标文字。滚入长会话占位区时将过晚的同步提前至 16 ms，保留已经更早的同步。
- 同一轮连续 8 次改宽仅校正一次绘制带。48000 字流式样本中，检查像素映射的调用从 1930 次降到 18 次，实际换代为 18 和 15 次。停止贴底长回复时核对合成偏移和末带排版标记，丢弃错位帧。连续 15 次停止测试中，出现末行缺失的次数从 6 降到 0。
- 选模按可见范围挂载，换目录清空缓存。筛选保留匹配行，排序保留表头焦点并跳过重复测宽。旧 JS 与 CSS 来自 `f6b08001d` 中的 `model_selector.py` 和 `models.py`，其他依赖相同。按先后次序交替执行 24 对，另有 2 对预热。下表均包含同步读布局，时间单位为 ms。

| 操作 | 原中位数 | 新中位数 | 原 P95 | 新 P95 |
| --- | ---: | ---: | ---: | ---: |
| 80 个长名称模型切换仅启用 | 26.61 | 10.77 | 31.50 | 14.97 |
| 80 个长名称模型排序 | 30.11 | 25.10 | 31.66 | 26.72 |
| 600 个模型方向键下移 | 5.63 | 2.78 | 7.04 | 6.94 |
| 600 个模型滚动 120 px | 7.24 | 6.18 | 10.00 | 7.51 |
| 600 个模型首尾往返两步 | 65.98 | 31.26 | 82.27 | 35.35 |

同机独立进程中，回到聊天的点击派发中位数由 17.66 ms 降到 0.61 ms，仅计到开始执行切页。以上均为 macOS Qt 离屏测量，受同期改动和机器负载影响。排序含排版仍超过 60 Hz 单帧预算。复测入口为 `tests/perf/test_desktop_transitions.py`、`tests/perf/test_history_interaction.py`、`tests/perf/test_picker_and_find_navigation.py`、`tests/ui/test_message_stop_frames.py` 和 `tests/widgets/test_servo_band_switch.py`。

### 2026-12-26 · 聊天贴底、密集查找和分享历史

连续增高 12 次时，先校正滚动位置再更新浮钮。Qt 整窗探针记录的浮钮显示事件由 12 次降至 0 次，手动上滚后仍可立即点击回底。窗口关闭后，排队中的宽度和恢复任务在访问滚动区前检查存活状态。

分享预览按需产生前 400 个字符，格式选择的滑块沿用标题栏动效。分享历史按真实行高挂载和复用原生按钮，清空搜索恢复首条可见记录和偏移，下载期间保留接收者。侧栏批量更新活动会话，用户气泡只建立当前命中附近的选区。

在同机离屏环境中交替运行三对新旧进程，取三轮中位数。旧版活动条、分享卡和分享历史取自 `eee032960`，消息查找取计数优化前的快照。时间单位为毫秒。

| 操作 | 原中位数 | 新中位数 |
| --- | ---: | ---: |
| 500 条分享记录首屏，挂载 500 行降至 8 行 | 443.67 | 9.84 |
| 筛选到一条 / 清空筛选 | 115.95 / 432.91 | 0.97 / 2.90 |
| 首次直达末条 / 连续拖动单次 | 2.13 / 2.13 | 2.55 / 2.31 |
| 2400 条消息从 HTML 切回 JSON / Markdown | 11.68 / 12.64 | 1.86 / 1.91 |
| 40 个活动会话批量挂载并清空 | 16.86 | 8.49 |
| 5 万处中文 / 纯 ASCII 匹配首次定位 | 3.63 / 5.57 | 1.02 / 1.21 |

复测入口见 `tests/perf/test_chat_panel_actions.py`、`tests/perf/test_share_history_viewport.py` 和 `tests/ui/test_jump_button_frames.py`。首次跳到末条多花 0.42 毫秒。Servo 单个长段落一万处匹配时反向定位回调中位仍约 70–72 毫秒。七场景初测和两轮复测的末场驻留内存分别为 212.6、202.5、260.6 MiB，未观察到稳定下降。

<a id="plugin-hot-edit-20261226"></a>

## 文件监听、服务商与能力池定向更新

2026-12-26，macOS arm64，Python 3.14.6，Qt offscreen。同一解释器、测试脚本和隔离数据目录结构，按基线、工作区、工作区、基线顺序启动四个进程。基线为 `47c429bf8`，工作区快照含同期插件系统改动。下表给出两次独立运行各自 P50 的范围，单位为 ms。

| 场景 | 基线 | 工作区快照 |
|---|---:|---:|
| 1,500 个辅助函数的工具，主线程重载 | 44.55–48.58 | 1.10–1.16 |
| 同一工具，真实写盘至新实现可调用 | 163.16–165.61 | 116.00–116.39 |
| 同一工具，每次编辑中最长的 Qt 定时器间隔 | 46.16–49.83 | 12.84–13.85 |
| 500 个函数的 UI 入口，主线程重载 | 12.26–12.52 | 0.94–0.98 |
| 同一 UI 入口，写盘至按钮注册更新 | 108.13–109.56 | 94.32–94.35 |
| 内置服务商目录副本，单改 Anthropic 入口 | 25.01–29.04 | 3.27–3.92 |
| 单服务商重载，另有 160 个同级目录 | 2.01–2.12 | 0.38–0.53 |
| 无关能力实现变更后读取 200 个已建池 | 0.312–0.353 | 0.058–0.107 |

工具和 UI 文件监听场景每组预热后改写 15 次，每次核对新返回值或按钮提示。Qt 定时器设为 2 ms。工具场景每次编辑最大间隔的 P95 从 62.03–63.43 ms 降到 19.37–28.37 ms，当前最慢一次仍有 39.30 ms。监听线程负责部分解析和编译，仍会占用 CPU。单个入口同步执行期间无法抢占。离屏定时器数据不能推断原生桌面帧率。

服务商与能力场景预热后各测 25 轮。内置服务商测试逐轮核对注册列表与新模型名，每轮进入模块加载器的文件从 45 个降至 1 个。连续 12 次快速写入在两个版本中均合并为一次通知。

补充服务商模块并发回退保护后，又在工作区单独运行一次同样的 15 项基准。内置服务商仍只加载一个文件，耗时中位数为 4.19 ms。大工具主线程重载、写盘至可用和最长 Qt 间隔的中位数分别为 1.01、118.64、14.27 ms。大 UI 入口主线程重载和写盘至按钮注册更新的中位数为 1.03、92.47 ms。此轮未加入上表的交替对照。

### 复测

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_NO_CODEBUDDY_REFRESH=1
export DRIFOX_DATA_DIR="$(mktemp -d)"
.venv/bin/python -m pytest -q tests/plugins/test_reload_shared_paths.py \
  tests/plugins/test_provider_reload_transaction.py tests/plugins/test_capability_injection.py \
  tests/plugins/test_stream_binding_lifetime.py tests/plugins/test_runtime_capability_lifetime.py
.venv/bin/python -m pytest -qs tests/perf/test_plugin_hot_paths.py tests/perf/test_plugin_large_save.py \
  tests/perf/test_plugin_reload_isolation.py tests/perf/test_plugin_batch_reload.py \
  tests/perf/test_plugin_watch_delivery.py tests/perf/test_plugin_reload_real.py tests/perf/test_plugin_ui_reload.py
```

<a id="runtime-reload-20261226"></a>

## 2026-12-26 运行时组件重载与能力池验证

2026-12-26，macOS arm64，Python 3.14.6，Qt offscreen。使用同一解释器、测试脚本和目录结构，比较 `47c429bf8` 与 15:10 的共享工作区快照。快照含同期插件系统改动。两个版本分别复制到独立目录，每次启动使用新的临时数据目录。执行顺序为旧、新、新、旧、旧、新。每个进程的 10 项测试均通过。

### 重载了多少入口

系统根放 40 个循环策略插件。用户根放 1 个插件，覆盖其中的策略 0。预热后改写用户文件 25 次，每轮实际调用宿主重载入口，验证返回的新版本和另外 39 个策略的对象身份。

| 进程顺序 | 版本 | 加载入口数中位数 | 分派 P50 毫秒 | 分派 P95 毫秒 |
|---|---|---:|---:|---:|
| 1 | 基线 | 41 | 8.369 | 9.032 |
| 2 | 工作区 | 1 | 0.403 | 0.607 |
| 3 | 工作区 | 1 | 0.361 | 0.527 |
| 4 | 基线 | 41 | 6.108 | 8.633 |
| 5 | 基线 | 41 | 8.699 | 14.217 |
| 6 | 工作区 | 1 | 0.356 | 0.412 |

结果适用于用户实现保留原 ID 的情形。删除覆盖项时，加载器需要补回仍有效的候选。多入口插件的目标组件仍按组试载。

### 保存后多久能用

下表单位为毫秒。每侧三个进程分别计算分位数，再对同一分位数取中位数。每进程大工具与大 UI 各改写 15 次，其他场景各 25 次。大入口经过真实 watchfiles 与 Qt 事件循环。大工具含 1,500 个辅助函数，大 UI 含 500 个函数。每轮都验证新工具返回值或按钮提示。

| 观测项 | 基线 P50 | 工作区 P50 | 基线 P95 | 工作区 P95 |
|---|---:|---:|---:|---:|
| 用户策略分派 | 8.369 | 0.361 | 9.032 | 0.527 |
| 用户策略分派前排入的 Qt 定时器等待 | 8.381 | 0.362 | 9.046 | 0.531 |
| 大工具主线程分派 | 49.94 | 1.10 | 62.39 | 1.51 |
| 大工具写盘到可调用 | 165.48 | 114.72 | 180.06 | 125.48 |
| 大工具每次保存中最长的 Qt 定时器间隔 | 51.92 | 12.09 | 64.40 | 18.15 |
| 大 UI 主线程分派 | 12.054 | 0.812 | 16.604 | 1.109 |
| 大 UI 写盘到按钮注册更新 | 108.177 | 91.665 | 123.231 | 95.978 |
| 大 UI 每次保存中最长的 Qt 定时器间隔 | 13.597 | 8.605 | 17.813 | 9.719 |
| 16 个插件、48 个组件的宿主批量分派 | 3.29 | 2.76 | 4.05 | 3.60 |
| 小工具直接重载 | 0.57 | 0.50 | 0.75 | 0.78 |
| 清单、工具、循环策略一起直接重载 | 0.68 | 0.59 | 1.13 | 1.00 |
| 小 UI 入口直接重载，12 个子模块内容不变 | 0.86 | 0.90 | 2.49 | 3.38 |

每次保存记录 2 ms 定时器的最大间隔，含写盘到首次触发和最后一次触发到发布的两个区间。工作区大工具最慢一次间隔仍有 25.61 ms。主线程分派不含文件通知、预编译和合并等待。单独的小工具监听测试每侧共 9 个样本，写盘到可用的中位数从 108.4 降至 88.2 ms。两侧连续 12 次快速写入均合并为一次通知，并验证了错误源码、修复和删除。

批量场景执行真实扫描，组件处理器用探针。机器同时在运行其他任务，第 4 个进程（基线）的部分场景明显偏慢。小 UI 的 P95 上升，小工具的 P95 也有波动。无法据此认定每个插件都加速。离屏定时器反映事件循环获得调度的机会，无法证明原生窗口的实际帧率。

为核对小 UI 的尾延迟，另在相同快照上单跑 `test_ui_module_reload`，旧、新、新、旧的顺序重复三次。每侧六个独立进程各 25 轮，P50 的中位数为 2.88 和 2.935 ms，P95 的中位数为 5.585 和 5.63 ms。基线各进程的 P95 在 3.86–6.99 ms 之间，工作区在 2.93–18.12 ms 之间。单测时系统负载较高，分布与上表不同。小 UI 暂无稳定提速证据，尾部抖动仍需跟踪。

### 能力池与清理顺序

本地分别运行 `@cordisjs/core` 3.18.1 的 `Context.inject`、`effect` 和 DriFox 的 `caps.inject`。依次提供 A、B，变更无关服务，重复移除 B，恢复 B，移除并恢复 A，最后重复释放订阅。以加号表示启动、减号表示清理，两边均记录到 `+a1 → -a1 → +a2 → -a2 → +c2 → -c2`。这组验证只比较双依赖的启停行为，未做跨框架吞吐比较。

能力池微基准每项预热 50 次、计时 2,000 次，取三次进程内均值的中位数。带宿主和插件名的池构建由 2.30 降至 1.03 微秒。缓存的 `tool.read` 取值均为 0.08 微秒。

- 试载工具和运行时组件期间，依赖登记等待发布。失败候选不启动，成功版本在扫描锁外完成旧资源清理和新依赖启动。
- 已卸载策略直接通过 SDK 重新取池会失败。保存的进程启动函数和工具注入操作也会失效。收紧清单后再次授权，旧的高风险操作仍不可用。
- 冷启动和补回被覆盖项时，注册中途抛错不会占用 ID。部分覆盖保留同文件其他实现的作用域，完全被覆盖的入口释放资源。回滚时保留其他加载器接管的模块。
- 120 轮 UI 子模块更新结束后显式回收一次，检查旧子模块与编译对象的弱引用及逐轮清理次数。这个检查不覆盖全部第三方资源和进程长期内存。

### 复测

在仓库根目录执行。对照旧版时，给基线副本补入相同的新增基准文件 `test_runtime_reload_fanout.py`、`test_plugin_large_save.py` 和 `test_plugin_reload_isolation.py`。每轮对照都应重新创建数据目录。

```bash
export QT_QPA_PLATFORM=offscreen
export DRIFOX_DATA_DIR="$(mktemp -d)"
.venv/bin/python -m pytest -qs tests/perf/test_runtime_reload_fanout.py \
  tests/perf/test_plugin_large_save.py tests/perf/test_plugin_watch_delivery.py \
  tests/perf/test_plugin_batch_reload.py tests/perf/test_plugin_reload_real.py \
  tests/perf/test_plugin_ui_reload.py tests/perf/test_plugin_reload_isolation.py::test_changed_large_ui_entry
.venv/bin/python tests/perf/test_capability_pool_bench.py
.venv/bin/python -m pytest -q tests/plugins/test_runtime_reload_ownership.py \
  tests/plugins/test_runtime_capability_lifetime.py tests/plugins/test_capability_trial_injection.py \
  tests/plugins/test_tool_preflight_limits.py tests/plugins/test_capability_injection.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_probe_reload.py
```

[重载规则](../plugins/plugin-reload.md) · [能力池接口](../plugins/capabilities.md)

<a id="plugin-reload-scope-20261226"></a>

## 插件重载与能力撤销的工作区对照（2026-12-26）

2026-12-26 在 macOS arm64、CPython 3.14.6、PyQt5 离屏平台实测。基线为这次工作开始时的源码快照，当时 HEAD 为 `40abe9920`。改后快照包含同一工作区内并行进行的插件系统修改。表中差值反映两个快照的整体变化，无法拆分到单个补丁。下面报告第四轮对照，包含分片间的启停复核和大文件入口独立预编译。此前三轮用于逐步排查重载与调度问题。

### 范围和方法

两侧使用相同测试文件、相同解释器和独立临时数据目录。按旧、新、新、旧、旧、新顺序运行六个独立进程，每个进程通过 19 个用例。每次先计算该进程内样本的 P50 和 P95，再分别取三个进程的中位数，单位均为 ms。样本量较小，表中百分位适合定位问题，不能作为跨机器的延迟保证。

| 场景 | 改前 P50 | 改后 P50 | 改前 P95 | 改后 P95 |
|---|---:|---:|---:|---:|
| UI 子模块保存到新按钮提示注册完成 | 96.130 | 50.142 | 97.678 | 65.517 |
| 同一子模块的主线程分派 | 12.456 | 1.191 | 14.609 | 2.135 |
| 同一子模块每次保存期间的最大 Qt 心跳间隔 | 13.776 | 2.589 | 16.459 | 4.057 |
| UI 入口保存到注册完成 | 92.178 | 42.366 | 97.958 | 58.473 |
| 大工具文件保存到生效 | 110.140 | 64.950 | 116.320 | 75.170 |
| 大工具文件主线程分派 | 0.950 | 1.060 | 1.200 | 2.140 |
| 大工具文件每次保存期间的最大 Qt 心跳间隔 | 10.870 | 2.470 | 13.590 | 3.800 |
| 六个慢组件每批最大 Qt 心跳间隔 | 22.850 | 8.740 | 23.120 | 8.780 |
| 六个慢组件整批完成 | 22.850 | 24.980 | 23.120 | 25.580 |
| 48 个插件、480 条文件事件的路由 | 0.290 | 0.290 | 0.330 | 0.390 |
| 16 个插件、48 项组件的批量重载 | 2.490 | 2.550 | 2.990 | 3.160 |

UI 入口有 500 个函数，子模块有 2,000 个函数，工具文件有 1,500 个辅助函数。热身后各保存 15 次，经过真实文件通知和 Qt 事件循环，每次检查新版本。UI 测量截止于注册表更新，未包含真实窗口合成。心跳由 2 ms 定时器采样。额外的 12 次连续保存场景在两侧均只收到一次通知，均核验最终版本及错误源码回退。

大工具首次监听交付单列统计，三个进程各取一个样本。写盘到分派完成的中位数从 117.60 ms 降至 74.49 ms，期间最长 Qt 心跳间隔的中位数从 14.84 ms 降至 2.67 ms。第一次包含创建解释器和载入 AST 检查器的成本。独立解释器只用于开发环境中的大入口和 UI 子模块，未测打包后的运行表现。

慢组件场景使用实际调度器和六个各暂停 3 ms 的模拟回调。1 ms 定时器记录每批最长间隔，热身后测 25 批。分片使事件循环更早得到执行机会，整批耗时增加 2.13 ms。每批仍只广播一次，单个耗时的同步入口仍会占住主线程。大工具主线程分派增加 0.11 ms，16 个插件批量分派增加 0.06 ms。513 项中的定向重扫 P50 降低，P95 上升 0.053 ms。上述实验不能推算真实桌面帧率。

### 依赖、发现和设置卡

| 场景 | 改前 P50 | 改后 P50 | 改前 P95 | 改后 P95 |
|---|---:|---:|---:|---:|
| 256 个插件中复核一个插件的清单授权 | 0.110 | 0.019 | 0.132 | 0.022 |
| 四项提供者一起换代，128 个使用方重新绑定 | 2.626 | 0.858 | 2.819 | 1.118 |
| 513 个插件中定向重扫一项 | 0.158 | 0.103 | 0.215 | 0.268 |
| 128 个磁盘插件的无变更发现检查 | 1.480 | 0.406 | 1.889 | 0.524 |
| 128 个设置卡中重扫并回放一项未变表单 | 0.196 | 0.103 | 0.385 | 0.158 |

- 每个插件登记 16 个功能，各依赖两项能力。计时覆盖 25 次未改变授权的复核。随后实际撤权，只释放目标插件的 16 个功能。注册表按作用域找出资源，仍需查找目标作用域和清理有关缓存。
- 四项提供者此前逐项发布，一次换代触发 512 次初始化，其中 384 次读到不同版本的组合。使用宿主批量提交后，128 个使用方各启动一次，混合版本为零。插件自行分开调用四次注册不具备这项保证。
- 513 项中有一个真实磁盘目录，其余 512 个为内存中的同级插件记录。表单测试使用 128 个真实磁盘目录和独立注册表。25 次定向重扫的重复注册由 25 次降至 0 次。写入磁盘、构建依赖和销毁测试环境不计入这三项局部基准。

### 与 Cordis 的行为对照

在本机 [Cordis](https://github.com/cordiverse/cordis) 3.18.1 和 DriFox 各登记一个功能，必需依赖为 A、B，可选依赖为 C。先提供 A 和 B，改变无关项，上线并移除 C，再分别撤销并恢复 B、A，最后停止登记。

两个实现都等待 A 和 B 齐备，在必需项丢失时清理，恢复后重新启动。无关变化未触发重建。此场景下 Cordis 共启动和清理各 3 次。DriFox 将可选项作为本轮传给初始化函数的值，C 上线和下线各多一次重绑，共启动和清理各 5 次。只在初始化时读取一次的功能可省略 `optional`，按需查询能力状态。另用 `benchmarks.bench_capability_cycles` 跑了三次双必需项同步移除和恢复，各预热 20 轮、测量 100 轮。128 个使用方时，两侧启动、清理和版本断言都通过，DriFox 三轮 P50 中位数为 0.7357 ms，Cordis 为 15.1340 ms。两侧语言与运行时不同，该计时只覆盖同步回调，不包含文件监听、异步任务和界面绘制。

### 复测

将下列测试文件同步到两个独立快照。使用同一绝对路径的 Python 解释器，在各自根目录运行，每次创建独立的数据目录。

```bash
PY="${PY:-$PWD/.venv/bin/python}"
export QT_QPA_PLATFORM=offscreen DRIFOX_NO_CODEBUDDY_REFRESH=1 PYTHONDONTWRITEBYTECODE=1
export DRIFOX_DATA_DIR="$(mktemp -d)"
"$PY" -m pytest -q -s --tb=short \
  tests/perf/test_plugin_reload_scale.py tests/perf/test_plugin_reload_isolation.py \
  tests/perf/test_plugin_large_save.py tests/perf/test_plugin_watch_delivery.py \
  tests/perf/test_plugin_batch_reload.py tests/perf/test_capability_rebind.py \
  tests/perf/test_plugin_component_slices.py tests/perf/test_plugin_hot_paths.py \
  tests/perf/test_plugin_reload_real.py
# CORDIS_PROJECT 指向已经安装 @cordisjs/core 的本地 Node 项目
"$PY" -m benchmarks.bench_capability_cycles --cordis-project "$CORDIS_PROJECT"
```

正确性回归见 [清单与设置同步](../../tests/plugins/test_reload_manifest_identity.py)、[分片间启停](../../tests/plugins/test_reload_component_slices.py)、[依赖停用顺序](../../tests/plugins/test_dependency_transitions.py)和[能力资源回收](../../tests/plugins/test_capability_effect_lifetime.py)。这些测试分别检查保留时间戳的原子替换、外部停用与半写清单交错、逆序卸载、跨线程撤权、协作取消、旧服务键重新绑定和清理异常隔离。

<a id="ui-child-reload-20261226"></a>

## UI 子模块与订阅释放补测（2026-12-26）

本机 macOS arm64、Python 3.14.6、Qt offscreen。对照侧的监听服务、UI 注册表、模块加载与能力池相关文件和 `40abe9920` 一致。实验侧为约 19 时 15 分的工作区快照，包括并行开发的监听合并、独立解释器预编译、UI 包归属、入口失败处理和能力池变更。两侧使用相同测试和独立临时数据目录，按旧、新、新、旧、旧、新运行，六个进程各 10 项均通过。下表单位为 ms，取每组三轮 P50、P95 的中位数。

| 场景 | 基线 P50 | 实验 P50 | 基线 P95 | 实验 P95 |
|---|---:|---:|---:|---:|
| 保存含 1,200 个函数的 UI 子模块，主线程处理 | 8.423 | 1.069 | 11.071 | 1.311 |
| 同一子模块写盘至新按钮提示注册完成 | 89.578 | 44.308 | 94.614 | 62.671 |
| 每次保存上述子模块期间的最大 Qt 心跳间隔 | 9.846 | 2.372 | 11.777 | 3.625 |
| 保存含 500 个函数的 UI 入口到注册完成 | 91.874 | 42.482 | 99.835 | 59.265 |
| 大工具文件写盘至新实现可调用 | 116.12 | 62.63 | 120.52 | 78.74 |
| 保存大工具文件期间的最大 Qt 心跳间隔 | 12.03 | 12.25 | 17.45 | 15.86 |
| 400 个插件、2,000 项依赖，复核其中一个插件的未变授权 | 0.034 | 0.011 | 0.038 | 0.014 |
| 96 个插件分 96 次调度，空回调 | 0.504 | 0.521 | 0.682 | 0.682 |
| 手动重载小型 UI 入口，12 个未改的子模块 | 0.87 | 0.88 | 1.27 | 1.45 |

文件监听在预热后逐次保存 15 次，每次核对新版本，心跳周期为 2 ms。首个解释器的创建和实际屏幕绘制未计入。12 次快速写入在六个进程中均合成一次发布。复核授权预热后测 50 次，再实际撤权并断言只清理目标插件的 5 个功能。大工具心跳和纯调度的中位数略升，小入口的 P95 增加 0.18 ms。实际卡顿仍取决于插件的同步代码和绘制负载。

### 同步服务启停

另取 `e7b2151d8` 的服务实现与本机 Cordis 3.18.1（Node 25.8.1）复测。按 DriFox、Cordis、Cordis、DriFox、DriFox、Cordis 各开独立进程。每场景 121 次，去掉前 21 次，再对三轮各自的 P50 和 P95 取中位数。单位为 ms。

| 无关等待项 | 相关使用方 | DriFox P50 | Cordis P50 | DriFox P95 | Cordis P95 |
|---:|---:|---:|---:|---:|---:|
| 0 | 1 | 0.0268 | 0.1128 | 0.0294 | 0.1725 |
| 1,024 | 1 | 0.0269 | 0.1655 | 0.0292 | 0.3431 |
| 1,024 | 128 | 1.1318 | 6.5092 | 1.6234 | 7.8378 |

两侧均预先登记使用方，计时包含发布服务、绑定、调用、撤销及同步清理，逐次断言版本和次数。只比较该操作序列。两个运行时的对象模型、生命周期和扩展功能不同，这组结果无法推断文件监听、异步任务、整套框架或安全隔离的差异。

### 复测方法

热重载对照将 `test_plugin_reload_isolation.py` 固定在 `40abe9920` 版本，其余脚本采用本轮工作区版本。下列命令中的 `PY` 指向同一解释器，`CORDIS_PROJECT` 为已安装对应版本的本地项目。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_NO_CODEBUDDY_REFRESH=1
export DRIFOX_DATA_DIR="$(mktemp -d)"
"$PY" -m pytest -q -s --tb=short \
  tests/perf/test_plugin_child_reload.py tests/perf/test_plugin_reload_isolation.py \
  tests/perf/test_plugin_large_save.py tests/perf/test_plugin_watch_delivery.py \
  tests/perf/test_plugin_ui_reload.py
"$PY" -m pytest -qs tests/perf/test_plugin_services.py
node tests/perf/bench_cordis_service.cjs "$CORDIS_PROJECT"
```

[入口和包归属回归](../../tests/plugins/test_ui_package_ownership.py)覆盖同名冲突、坏子模块、旧回调、注册阶段退出和回滚。[能力池订阅回归](../../tests/plugins/test_capability_subscription_retirement.py)验证撤权、同一回调的多个拥有者、排队通知和连接中重入卸载。[初始化回归](../../tests/plugins/test_capability_injection.py)也核对了与本地 Cordis 3.18.1 相同的必需项丢失、恢复、提前清理和重复停止顺序。

<a id="ui-compiler-first-save"></a>

## UI 子模块首次大文件保存与连续编辑（2026-12-26）

首次创建编译解释器的耗时需要单独测量。[重载隔离基准](../../tests/perf/test_plugin_reload_isolation.py)先保存一个小模块，确认文件监听已启动。随后首次写入含 2,000 个函数的子模块，再连续编辑 15 次，每次都核对新版本的按钮提示。计时从写盘前开始，经过 watchfiles 和 Qt 队列，到注册表生效结束。2 ms 心跳统计每次保存期间的最大相邻间隔。该实验不含应用启动和原生桌面合成。

macOS arm64、CPython 3.14.6、PyQt5 offscreen。对照组为本轮开工快照，基于 `40abe9920`。实验组为 19 时 16 分的工作区快照，包括并行修改。两侧使用相同测试和解释器，按旧、新、新、旧、旧、新运行，6 个独立进程各通过 13 项。单位为 ms。首次编辑每个进程只有一个样本，取三次的中位数。其余行分别取三个进程 P50 和 P95 的中位数。

| 场景 | 改前 P50 | 改后 P50 | 改前 P95 | 改后 P95 |
|---|---:|---:|---:|---:|
| 首次大文件保存到注册生效 | 79.339 | 64.494 | — | — |
| 首次大文件保存的主线程处理 | 12.258 | 1.439 | — | — |
| 首次大文件保存的最大心跳间隔 | 12.566 | 3.006 | — | — |
| 连续保存到注册生效 | 91.485 | 49.367 | 98.254 | 61.557 |
| 连续保存的主线程处理 | 12.584 | 1.325 | 17.474 | 2.666 |
| 连续保存的最大心跳间隔 | 14.672 | 2.646 | 17.584 | 4.119 |
| 无关提供者变更后读取 200 个已建池 | 0.060 | 0.021 | 0.076 | 0.044 |
| 4 项能力换代后重绑 128 个使用方 | 2.662 | 0.930 | 2.866 | 1.180 |

[重绑基准](../../tests/perf/test_capability_rebind.py)的末批初始化数由 512 降至 128，混合版本由 384 次降至 0 次。上述数字反映两个工作区的整体差异。首次创建、文件通知和合并等待都计入端到端时间，无法单独归因。连续保存仍观测到一次 16.784 ms 的心跳间隔。

同组小型 UI 入口重载的 P50 从 0.94 增至 1.30，P95 从 3.36 增至 5.42。48 项组件批处理的 P50 从 2.55 增至 2.96。只取批处理与小型 UI 两个测试文件，按新旧、旧新、旧新、新旧另跑四对独立进程，全部通过。小型 UI 的 P50 从 0.80 变为 0.71，P95 从 2.035 变为 2.045。批处理的 P50 从 2.225 变为 2.155。两组方向不一致，这些场景仍有波动，不能认定稳定提速。

另用当前工作区的 [DriFox 用例](../../tests/perf/test_plugin_services.py)与本机 [Cordis 对照脚本](../../tests/perf/bench_cordis_service.cjs)交替复测同步服务启停。CPython 3.14.6 和 Node 25.8.1 各运行三次，Cordis 与 @cordisjs/core 均为 3.18.1。每次 121 轮，保留末 100 轮，逐轮核对实际调用、清理顺序及无关依赖没有启动。存在 1,024 个无关等待项和 128 个使用方时，发布、绑定、调用、撤销和同步清理的 P50 / P95 中位数分别为 1.0091 / 1.4088 ms 和 5.7103 / 7.0766 ms。只保留一个使用方时，两侧 P50 分别为 0.0253 ms 和 0.1714 ms。这些数字只能比较该同步序列，未覆盖异步服务、文件热重载和安全边界。

在两个快照的根目录使用同一绝对路径的 Python 解释器运行以下测试。

```bash
QT_QPA_PLATFORM=offscreen "$PY" -m pytest -q -s --disable-warnings \
  tests/perf/test_plugin_reload_isolation.py tests/perf/test_plugin_batch_reload.py \
  tests/perf/test_plugin_reload_real.py tests/perf/test_plugin_ui_reload.py \
  tests/perf/test_capability_rebind.py tests/perf/test_plugin_watch_delivery.py
```

<a id="plugin-capability-cycles-20261226"></a>

## 插件热重载与能力切换实测

2026-12-26，macOS arm64，Python 3.14.6，Qt offscreen。基线为工作区开始处理本次任务时的快照，HEAD 为 `40abe9920`，当时已含未提交改动。第一次实验取约 19 时 05 分的工作区，复测取约 19 时 14 分的工作区。两次实验均使用相同的基线和相同的七份测试文件。工作区有并行开发，结果覆盖当时合并在一起的变化，不能把各项差值单独归因给某个提交。

### 文件监听、主线程与依赖切换

每组按旧、新、新、旧、旧、新的顺序启动六个独立进程，分别使用临时数据目录。每进程 16 项均通过。表中为复测的三轮 P50 中位数和三轮 P95 中位数，单位为 ms。初测结果用于检查波动，未并入复测。

| 场景 | 基线 P50 | 更新后 P50 | 基线 P95 | 更新后 P95 |
|---|---:|---:|---:|---:|
| 四项能力一起替换，128 个使用方 | 2.897 | 0.793 | 3.378 | 0.866 |
| 更新无关能力，已有 200 个使用方 | 0.058 | 0.019 | 0.064 | 0.021 |
| 256 个绑定中撤销一份清单 | 0.114 | 0.020 | 0.171 | 0.023 |
| 513 个插件中重扫一个 | 0.176 | 0.109 | 0.287 | 0.225 |
| 内置服务商目录单文件更新 | 4.506 | 2.675 | 5.206 | 3.380 |
| 大工具写盘到可调用 | 118.51 | 55.31 | 129.56 | 70.85 |
| 大工具每次保存期间 Qt 最长心跳间隔 | 13.87 | 10.73 | 21.73 | 16.34 |
| 大 UI 入口写盘到新按钮提示已注册 | 93.533 | 41.436 | 99.211 | 59.803 |
| 大 UI 入口每次保存期间 Qt 最长心跳间隔 | 8.538 | 6.198 | 11.690 | 8.132 |
| 大 UI 子模块写盘到新按钮提示已注册 | 94.876 | 48.221 | 99.473 | 64.536 |
| 大 UI 子模块主线程分派 | 12.848 | 1.127 | 16.307 | 2.711 |
| 大 UI 子模块每次保存期间 Qt 最长心跳间隔 | 14.206 | 2.616 | 17.214 | 4.012 |
| 小 UI 入口，保留 12 个未改动的子文件 | 0.88 | 0.81 | 1.27 | 1.61 |
| 96 个插件的空回调分片调度 | 0.524 | 0.512 | 0.734 | 0.579 |

- 四项提供者分别为 `session.read`、`session.write`、`model.config`、`agent.read`。基线按旧接口逐条注册，实验侧使用 `registration_batch()`。每轮最后一次更新，基线调用 512 次初始化，其中 384 次读到不同版本的组合。实验侧调用 128 次，混合版本为零。测试同时检查实验侧每次提交的全部回调。
- 服务商测试复制真实 `system-providers` 目录，逐次修改 `anthropic.py` 的模型名并检查最终对象和全部名称。两侧每次都只执行一个入口。独立入口仍按字节核对全部直接子文件，并校验保留对象与模块身份。
- 大工具含 1,500 个函数，UI 入口含 500 个函数，UI 子模块含 2,000 个函数。临时目录使用真实 watchfiles 和 Qt 事件循环，每进程预热后保存 15 次，每次核对新版本。2 ms 定时器用于观测每次保存期间的最大回调间隔。界面绘制、实际屏幕帧率和打包环境未测。独立解释器预编译在打包时会回退。
- 普通工具每进程另写 3 次，写入到可调用的中位数从 88.1 降至 45.8 ms。连续快速保存 12 次，六轮各收到一次通知，最终版本可调用。还校验了坏源码、修复和删除。
- 小 UI 的 P95 从 1.27 升至 1.61 ms。初测也观察到 1.00 升至 1.18 ms。空回调调度的初测 P50 从 0.481 升至 0.503 ms，复测方向相反。大工具初测保存 P50 从 116.50 降至 65.93 ms，UI 子模块心跳 P50 从 12.846 降至 2.627 ms。系统负载有波动，短路径需要继续观察。

### 市场移动目录前的缓存清理

单独用 `tests/perf/test_plugin_cache_purge.py` 对照旧版与修改后的安装器。注册一个待清理的纯 Python 模块，再加入 2,000 个其他目录下的模块。每轮检查目标消失且所有无关对象保持原身份。每个进程预热一次后测量 25 次，旧、新、新、旧、旧、新六轮全部通过。

| 指标 | 基线三轮 | 更新后三轮 | 三轮中位数变化 |
|---|---|---|---|
| P50，ms | 56.417、56.594、55.486 | 0.904、0.918、1.017 | 56.417 → 0.918 |
| P95，ms | 66.182、63.756、58.185 | 1.031、1.001、1.689 | 63.756 → 1.031 |

旧版会逐个解析所有模块路径并执行全进程垃圾回收。新版按目录段预筛选，仅解析候选的真实路径并核对对象身份。此数据只测缓存清理，不含网络、文件移动、依赖安装或插件启动。未在 Windows 验证文件占用。

### 与 Cordis 的同场景对照

本机 Node v25.8.1 和 `@cordisjs/core` 3.18.1。每个使用方等两项必需服务，先给一项，验证不启动。补齐后移除并恢复其中一项，每轮断言启动数、清理数与读到的版本。结束时释放全部使用方，断言累计启动和清理次数相等。

两侧分别使用 `caps.inject`、`unregister`、`register` 和 `Context.inject`、`effect`、`set` 返回的清理器。预热 20 轮，测 100 轮，以下取三次独立运行各自 P50 和 P95 的中位数，单位为 ms。

| 使用方 | DriFox P50 | DriFox P95 | Cordis P50 | Cordis P95 |
|---|---:|---:|---:|---:|
| 1 | 0.0144 | 0.0202 | 0.1932 | 0.2876 |
| 128 | 0.7884 | 1.0470 | 15.9180 | 18.9741 |

该计时只覆盖同步清理和恢复。Node 在两轮之间用 `setImmediate` 让出事件循环，等待时间不计入。两种语言、代理机制、作用域管理及异步任务职责不同。这项结果只支持上述回调语义和同步耗时比较，不能推断完整框架的性能、权限隔离或兼容程度。DriFox 对已授权的可选项也会跟踪实现身份，单独切换可选项时会重新绑定。

### 复测

在隔离的工作区根目录执行。跨版本对照时复制同一批基准文件并使用相同依赖。旧能力池没有批量接口时，测试自动使用原注册流程。Cordis 参数指向已安装相应包的 Node 项目，省略后只测 DriFox。

```bash
export QT_QPA_PLATFORM=offscreen
export DRIFOX_DATA_DIR="$(mktemp -d)"
export DRIFOX_NO_CODEBUDDY_REFRESH=1
.venv/bin/python -m pytest -q -s --tb=short \
  tests/perf/test_capability_rebind.py tests/perf/test_plugin_hot_paths.py \
  tests/perf/test_plugin_large_save.py tests/perf/test_plugin_reload_isolation.py \
  tests/perf/test_plugin_watch_delivery.py tests/perf/test_plugin_reload_scale.py \
  tests/perf/test_plugin_ui_reload.py
.venv/bin/python -m benchmarks.bench_capability_cycles --cordis-project ../../Itera
```

## GPT-6.2 提示缓存与思考摘要（2026-12-26）

按 [OpenAI 提示缓存说明](https://developers.openai.com/api/docs/guides/prompt-caching)，GPT-6.2 起，Responses 的顶层 `instructions` 位于输入末尾且不参与缓存。对 OpenAI 官方 Responses 和 Codex 订阅，传输器将原指令整体放到首条 `developer` 消息。Codex 顶层只保留一句固定引导。旧模型和普通中转沿用原请求结构，历史记录和统计口径保持不变。

### Codex 订阅短请求对照

模型为 `gpt-6.2-sol`，使用相同的合成指令、首问和追加内容。两组分别建立独立会话，每组先冷启动，再追加相同的助手回复和追问。关闭自动重试。共尝试 5 次，其中一次完全省略顶层指令的探测超时，未纳入对照。

| 请求写法 | 首次输入 / 命中 | 追加输入 | 追加命中 | 追加未命中 | 追加命中占比 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 原指令全部放在顶层 | 2,653 / 0 | 2,668 | 1,317 | 1,351 | 49.36% |
| 首条 developer 消息承载原指令 | 2,662 / 0 | 2,677 | 2,650 | 27 | 98.99% |

另取同一长会话前 106 次有用量记录的请求，排除首个冷请求和一次系统前缀切换。其余请求的前缀诊断均为 `append`。以“上次输入 token 数减去本次缓存读取 token 数”衡量未复用的旧输入，切换前 63 次均为 1,320，切换后 41 次均为 12。该差值不包含本轮新增输入。以上两组样本只覆盖特定模型和请求序列，不能直接推算其他会话的命中率或费用。

### 思考摘要验证

按输出项和摘要序号区分段落，完成事件仅补齐缺失的尾部。工具调用或正文开始前刷新思考末包。历史会话中相连的粗体标题仅在显示时拆开。下列离屏测试覆盖增量、补发、首帧、逐字显示、工具切换和展开状态保持，不调用在线模型。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q \
  tests/plugins/test_openai_responses_transport.py tests/workers/test_reasoning_batch_flush_on_tool.py \
  tests/widgets/test_think_title_render.py tests/widgets/test_v2_stream_reveal_slice.py \
  tests/widgets/test_message_card_think_live_preview.py tests/perf/test_servo_stream_cadence.py::test_summary_stream_and_expand
```

## Servo 分栏拖动与松手交接（2026-12-26）

`ServoView` 的视口合并间隔默认已是 0 ms。第一张符合新尺寸的像素帧有时还带着上一次排版。分栏内的整页视图现在先按当前控件大小画上一张可用帧，变动轴两端各保留最多 64 个逻辑像素，中段临时伸缩。历史列表继续优先使用 `setResizeColumns` 上报的逐行边界。消息卡的可见绘制带不做整图拉伸，左右把手和交点拖动在本轮布局结束后同步可见卡片，松手补齐最后一次宽度。

拖动中连续两张匹配尺寸的帧触发交接。静态页只有一张帧时保留 90 ms 兜底。松手时只向当前窗口仍有待提交尺寸的视图补发最终视口，无需等兜底计时器。帧回执仍在复制像素后发送。

在 macOS 上用 Qt offscreen、同一份本地 drifox-servo-host 和插件 WebView 对照 `1dbdc187b`。通过分隔条按下、移动、释放事件往返 5 轮，每轮 104 步，目标步距 4 个逻辑像素、间隔 8 ms。测量固定在右侧或底部、距边缘 12 px 的色块与预期位置的绝对偏差。普通页面读取离屏窗口合成像素，2 倍缩放的 600 行页面使用控件抓图。

| 场景 | 改前中位 / P95 偏差（px） | 改后中位 / P95 偏差（px） | 最后移动到真实帧对齐的中位数（ms），改前 → 改后 |
| --- | ---: | ---: | ---: |
| 左右拖动 | 8 / 16 | 0 / 0 | 24.86 → 27.22 |
| 上下拖动 | 8 / 16 | 0 / 0 | 28.00 → 29.33 |
| 2 倍缩放大页面 | 12 / 20 | 0 / 0 | 35.19 → 38.42 |

最后一列要求预览已退出、原图尺寸及色块位置都与控件相符。该样本显示拖动中的边缘更贴合，实际排版仍异步完成。大页面采样包含额外一次控件绘制，移动间隔 P95 为 9.08 → 10.57 ms。未测物理鼠标或桌面合成帧率。

回归覆盖 `tests/widgets/test_servo_splitter_resize.py`、`tests/ui/test_sidebar_drag_live.py` 和 `tests/ui/test_bottom_splitter_drag.py`。多卡片、反向拖动、按住停顿与松手后的正文像素检查见 `tests/ui/test_workbench_drag_pixels.py`。

## 系统设置与模型选择首次打开（2026-12-27）

系统设置从窗口左下角展开，返回时沿原路收回。开合沿用 220 / 170 ms 动效，可中途反向，开启减少动态效果时直切。动画仅裁剪卡片，保留底下的对话画面并拦截点击。右侧工作台悬停预览时保持设置页宽度，固定时按分隔条的实际位置裁剪，留出拖动区域，动画结束再按最终宽度排版。工作台撑满期间保留当前设置页。

设置与模型按钮停留 55 ms、按下或通过 Tab 聚焦时预热本地页面。预热也会占用主线程时间，只悬停未打开时，设置和模型网页分别在 8 秒和 15 秒后释放。供应商设置页延迟到首次显示才加载。模型目录仍在打开时读取，启动期配置尚未就绪时显示加载提示，随后自动补齐。

在 macOS 上通过 Qt offscreen 完整主窗口和本地 Servo 对照 `183cfc46f`。窗口 1240 × 800，供应商注册表已就绪，关闭后台模型网络同步。每组交替启动独立进程，先点设置并返回，再用 12 个供应商各 12 个示例模型点选模按钮。下表为首次触发的中位数，单位 ms，改前 → 改后。

| 触发方式 | 每版进程数 | 设置同步耗时 | 个人页有内容高度及图像 | 模型弹窗开始展开 | 模型弹窗完全展开 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 悬停 180 ms 后点击 | 4 | 35.4 → 3.65 | 122.5 → 24.45 | 117.0 → 56.55 | 323.8 → 263.7 |
| 无悬停，按下 70 ms 后松开 | 3 | 45.6 → 4.0 | 136.0 → 66.4 | 116.1 → 63.2 | 325.4 → 269.2 |
| 直接调用按钮 click() | 3 | 34.7 → 34.4 | 124.3 → 119.2 | 110.6 → 102.6 | 316.2 → 309.8 |

计时从触发点击或释放鼠标开始，不含提前准备时间。同步耗时截至调用返回。以 2 ms 间隔轮询页面状态、弹窗高度超过 2 px 和展开进度到 1。直接触发时，模型点击同步耗时从 29.7 降至 5.1 ms，部分目录计算移至下一轮事件，实际开始展开提前约 8 ms。未获得预热时间的设置首开同步耗时变化很小。以上仅为离屏小样本，未测桌面合成帧率和实体鼠标响应。

交互回归见 `tests/widgets/test_settings_fullwindow.py`、`tests/widgets/test_model_selection_isolation.py`、`tests/widgets/test_t016_model_search_visibility.py` 和 `tests/ui/test_settings_first_use.py`。

### 设置动画的合成帧回归

只改变设置卡片的裁剪区时，Qt 未必会重画内层不透明的滚动内容，已展开区域会留下旧对话和多道边缘阴影。设置宿主现在计算每帧新露出的区域，转换到各可见滚动内容的坐标后分别请求更新。工作台收起时露出的右侧区域也按此处理。保留左下角开合，无需逐帧重排或截取整页。

在完整窗口测试中用纯色标记底层，直接读取 Qt 离屏窗口已经合成的像素。控件自身的 grab 会补画内容，不能用来检查这类残影。修复前右侧工作台展开和关闭两种场景都能复现，修复后在 1 倍和 2 倍缩放可采样区域内均无标记色穿透。回归见 `tests/ui/test_settings_first_use.py::test_settings_reveal_paints_exposed_scroll_surfaces`，覆盖展开、返回中途反向和切到外观页后重开。

<a id="history-web-list"></a>

## 2026-12-27 会话列表切换与滚动

历史插件按会话 ID 索引轻量行。快照缓存和页面已收到的版本分开记录。选中回包合并宿主同步通知，普通状态变更直接按键更新。置顶和最近等同 ID 的投影一起改，跨组、筛选、折叠替补或版本断档按需重建。虚拟滚动消耗部分预留行后再补齐，同一轮滚出的普通行可重新绑定，焦点、拖拽等特殊行跳过复用。

### 两种切换计时

macOS、Qt offscreen、本地 Servo。交替启动独立进程，旧版使用修改前的历史插件和时间格式化实现，其他宿主代码一致。以下均为本机小样本。页面选中、正文绘制完成和显示器出帧是不同的观察点。

- 隔离完整主窗口 1360 × 820。临时 SQLite 放 2,000 个会话、10 个项目，每会话两条短消息。每版 3 轮，每轮在最近 3 行之间切换 10 次，间隔 300 ms。从触发页面按钮到当前会话 ID 与列表选中同步，合并 30 个样本的中位数为 **44.85 → 18.15 ms**，P95 为 **87.3 → 38.8 ms**。三轮中位数分别为 52.65、45.15、42.45 和 18.25、16.90、18.80 ms。选中后附加的整表请求从 30 次降至 0 次。计时未等待正文全部画完。
- 隔离侧栏 310 × 680。合并列表含 5,000 个模拟记录、16 个项目。替代数据接口和正文加载，保留真实页面与桥接，模拟选择触发宿主刷新。每版独立运行 3 次，表中报告各轮中位数的中位数，单位 ms。选中每轮 12 次均核对 ID，附加整表请求从每轮 12 次降至 0 次。

| 测量边界 | 改前 | 改后 |
| --- | ---: | ---: |
| 创建页面到出现会话行 | 219.93 | 196.90 |
| 无变化刷新，Python 调用 | 24.281 | 0.020 |
| 单条活动状态，Python 调用 | 1.229 | 0.003 |
| 切当前 ID，Python 刷新 | 27.902 | 0.033 |
| 单条摘要变更，Python 刷新 | 27.847 | 0.098 |
| 页面执行一次状态补丁 | 0.353 | 0.023 |
| 页面选中请求往返，含模拟宿主通知 | 131.535 | 1.440 |

### 滚动

2,000 条合并列表，每种步长在 requestAnimationFrame 中向下、向上各 60 步，两次独立运行取中位数。每帧距视口上下缘各 6 px 处做命中检查，两版均无缺行。只计 document.createElement 调用，不含 SVG 克隆等操作。脚本累计时间仅计观察到的其他帧回调，不含探针本身、绘制和合成。

| 每步像素 | 元素创建次数，改前 → 改后 | 脚本累计 ms，改前 → 改后 | 单个回调 P95 ms，改前 → 改后 |
| ---: | ---: | ---: | ---: |
| 11 | 337 → 117 | 33.81 → 10.99 | 0.60 → 0.87 |
| 72 | 2,627 → 67 | 49.07 → 26.65 | 0.69 → 0.74 |
| 187 | 6,937 → 257 | 70.32 → 38.79 | 0.86 → 0.54 |

补行集中在少量回调，慢滚时单次回调 P95 有所上升。两版 rAF 平均间隔约 10.4 至 10.8 ms，未测实体桌面帧率。

### 复测与迁移

`QT_QPA_PLATFORM=offscreen python -m pytest -q -s tests/perf/test_history_sidebar.py` 覆盖分组和合并侧栏、选中正确性、宿主耗时、滚动元素创建及上下缘命中。pytest 轮询与上述独立进程对照采样节拍不同，命令不包含完整主窗口计时。`tests/plugins/test_history_web_switcher.py` 覆盖复用后点选和跨投影同步。可移植做法见[混合插件性能指南](../../plugins/system-skills/skills/ui-plugin-creator/references/webview-performance.md)和 `tests/plugins/test_webui_list_template.py`。

<a id="service-swap-20261227"></a>

## 服务批量替换与定向热更新实测（2026-12-27）

2026-12-27，macOS 离屏 Qt。基线为 `bc592fad5`，对照组为开发期间冻结的工作区副本，包含同期并行修改。两份源码在相同解释器下使用相同探针，依次运行旧新、新旧、旧新三轮，每次使用新进程。表中为三轮各自 P50 的中位数，单位为毫秒。这里只衡量两份快照的整体差异。

| 场景 | 基线 | 工作区 |
| --- | ---: | ---: |
| 513 个插件中定位一个文件的归属 | 0.127 | 0.004 |
| 同一场景，开始处理到下一次 Qt 事件循环 | 0.524 | 0.341 |
| 500 个方法中改一个，主线程提交 | 15.6331 | 0.4045 |
| 同一修改，含准备阶段的总耗时 | 15.6333 | 9.4014 |
| 2,048 个无关授权，单项宿主能力变更 | 0.1875 | 0.0070 |
| 10,000 个无关模块，服务模块换代 | 1.428 | 0.941 |
| 单工具文件 | 0.95 | 1.03 |
| 单插件清单 | 1.19 | 1.19 |
| 48 项批处理 | 4.26 | 4.27 |

普通工具文件三轮分别为 1.11、0.69、0.95 和 1.03、1.24、0.83。两组范围重叠，没有测出稳定收益。主线程提交时间排除了源码准备，不能用于估算从保存到界面可见的时延。

### 消费者能看见什么

同一提供者更换四项直接发布的服务，128 个消费者均以可选依赖读取全部四项。旧版最后一轮累计完成 640 次初始化，新版完成 128 次，每个消费者只见到一次完整的新组合。三轮 P50 中位数分别为 143.778 和 1.976 ms。旧版中间状态还触发了调用失效和错误日志，这个耗时差异只适用于该特定场景。当前回归测试逐项断言完整组合和次数。

引擎在发布前校验服务归属和试载版本，在提交时交换同一注册表中的直接发布项，去重后再触发依赖通知。冲突、较晚返回的旧试载和提交中发生的卸载都有回归用例。由依赖回调继续发布的服务会按依赖顺序启动。插件直接写文件、发网络请求或自行启动线程的副作用不受这次交换保护。详见[引擎说明](../../drifox-zero/README.md#一次提交的可见范围)和[提交边界测试](../../tests/plugins/test_service_commit_boundary.py)。

### 本机 Cordis 对照

使用本机 Itera 安装的 `@cordisjs/core` 3.18.1，预热 20 轮后测 100 轮。以下两个脚本各自比较相同消费者数下的服务生命周期，单位为毫秒。

| 128 个消费者 | DriFox P50 / P95 | Cordis P50 / P95 |
| --- | ---: | ---: |
| 两项依赖停用和恢复 | 1.2623 / 4.6011 | 22.0183 / 68.3148 |
| 三级服务链传播 | 1.4510 / 2.2005 | 15.0995 / 34.7840 |

两侧使用不同语言运行时和各自的生命周期接口。测试不覆盖 Cordis 文件监听与模块重载、完整异步工作负载、权限隔离或桌面绘制。结果只适用于脚本覆盖的两条路径。

### 隔离桌面验证

通过临时应用目录和离屏 Qt 运行完整宿主，当次加载 58 个插件、470 项服务。工具栏连续 50 次有效修改、50 次点击和 10 次错误回滚后，五次抽样均无旧控件留存，窗口状态保留。另测 20 次输入区修改，观察到生效延迟 P50 为 109.24 ms、P95 为 139.27 ms，同期 Qt 心跳间隔 P95 为 8.68 ms、最大为 12.35 ms。心跳可用于发现事件循环阻塞，原生桌面合成和实体输入仍需单独验证。

### 复测

在任一待测目录使用同一虚拟环境和下列命令。对照旧版时需复制新增探针，两侧的 `test_optional_consumers` 都只断言最终组合 `calls[-1] == (version,) * len(ids)`，保留初始化次数输出，避免新版的恰好一次断言提前终止旧版测量。日常回归保留仓库中的严格断言。将 `CORDIS_PROJECT` 指向已安装 Cordis 的项目目录。

```bash
export QT_QPA_PLATFORM=offscreen PYTHONPATH=drifox-zero:.
python -m pytest -q -s tests/perf/test_{plugin_commit,plugin_reload_real,plugin_reload_burst,plugin_batch_reload,service_module_retirement}.py \
    tests/perf/test_zero_reload_cost.py::test_changed_method tests/perf/test_zero_reload_cost.py::test_one_host_capability
python benchmarks/bench_capability_cycles.py --cordis-project "$CORDIS_PROJECT"
python benchmarks/bench_plugin_service_chain.py --cordis-project "$CORDIS_PROJECT"
python tools/verify_zero_reload.py --stress --artifacts "$(mktemp -d)"
```

<a id="injection-turnover-20261227"></a>

## 能力池重绑与 Qt 热重载实测

2026-12-27，macOS arm64，CPython 3.14.6。A 为 `bc592fad5`，B 为测试时的共享开发工作树。多项改动并行进行，以下数据反映组合效果，不能据此推算单个补丁的贡献。

### 重绑和回收

同机按 A、B、B、A 顺序启动独立进程，分别加载对应引擎。为排除旧版中间状态导致的错误日志开销，两端关闭 Python 标准日志，使用相同负载。表中列出两次各自的 P50，变化按两个 P50 的均值计算。

| 每轮操作 | A 耗时（ms） | B 耗时（ms） | 耗时降低 |
|---|---:|---:|---:|
| 512 个绑定，返回清理函数 | 2.662 / 2.475 | 1.594 / 1.647 | 37% |
| 512 个绑定，无清理函数 | 1.615 / 1.560 | 0.981 / 0.935 | 40% |
| 1,024 个无关订阅，128 个使用方，发布后撤回 | 1.6828 / 1.8645 | 1.3137 / 1.3256 | 26% |
| 一批替换 4 项可选服务，128 个使用方 | 10.0692 / 10.4716 | 1.8602 / 1.8279 | 82% |

第一、二行预热 11 轮、采样 50 轮，逐轮核对启动版本和旧版本释放次数。第三行采样 100 轮。第四行用 `test_optional_consumers` 的负载预热 5 轮、采样 50 轮。旧版仅校验最终版本，记录到每次 640 次初始化，包含中间状态。当前每次只有 128 次，每次回调看到同一版本的完整四项。仓库中的日常测试用较短轮次，并严格断言恰好 128 次。

### 本地 Cordis 对照

两端通过公开接口发布源服务，由中间服务转换字符串，消费后撤回，核对结果和清理顺序。预热 20 轮，采样 100 轮。128 个使用方时，DriFox 的 P50 / P95 为 1.0748 / 1.6259 ms，本机 `@cordisjs/core` 3.18.1 为 12.9209 / 14.6609 ms。该对照只覆盖同步三级服务链，运行时和实现语言不同，不包含文件监听、模块加载、UI 渲染及权限隔离能力评估。

### Qt 文件保存到生效

同一版 `tools/verify_zero_reload.py --stress` 在各自的临时分发目录启动桌面入口，使用隔离用户目录、真实文件监听及 Qt 离屏事件循环。先测 20 个 100 ms 空闲窗口，再保存 20 次大模块，逐次检查发送按钮提示和提交代号。2 ms 精确定时器记录每个窗口内最长的心跳间隔。更新窗口从写文件开始，到控件属性变更被检测到为止，时长随重载延迟变化。

| 指标（ms） | A | B |
|---|---:|---:|
| 空闲窗口最长间隔 P95 | 2.77 | 8.93 |
| 保存到控件生效 P50 / P95 | 132.02 / 199.13 | 127.50 / 149.97 |
| 更新窗口最长间隔 P50 / P95 | 98.09 / 147.59 | 7.78 / 11.42 |
| 整轮最大间隔 | 155.67 | 105.64 |
| 主线程源码刷新 P50 / P95 / 最大值 | 未采集 | 2.17 / 4.74 / 4.94 |

B 的 20 次更新都用了预处理结果。主线程源码刷新取自 `reload_status` 的 `elapsed_ms`，不包括监听、防抖、后台准备或等待进入刷新函数的时间。另有 50 次有效布局更新、10 次失败回滚和 50 次按钮点击，状态保留，各检查点未发现退役控件残留。

两轮系统负载不同。B 此前两轮更新窗口最长间隔 P95 分别为 8.95 和 57.42 ms，最大值分别为 9.21 和 133.74 ms。离屏心跳无法单独定位长停顿的原因，也不能折算成实际显示帧率。

### 复测当前版本

在仓库根目录执行下列命令。最后一条需将 `CORDIS_PROJECT` 指向本地已安装 Cordis 的项目。

```bash
export QT_QPA_PLATFORM=offscreen PYTHONPATH="$PWD/drifox-zero:$PWD"
.venv/bin/python -m pytest -q -s tests/perf/test_injection_turnover.py tests/perf/test_plugin_services.py tests/perf/test_plugin_commit.py
.venv/bin/python -m pytest -q tests/plugins/test_injection_commit_order.py
.venv/bin/python tools/verify_zero_reload.py --stress
.venv/bin/python benchmarks/bench_plugin_service_chain.py --cordis-project "$CORDIS_PROJECT"
```

## 2026-12-27 回复标签、活动会话与长文缩放

回复下方的任务、成果、更改与子代理标签保持固定字重。选中底色和短线与面板高度共用进度，中途反向从当前帧续接。铺平时只有操作按钮保持选中，收起后不显示选中线。支持减少动态效果、键盘焦点和隐藏时停止。插件只更新正文高度时仍通知外层排版，省去标题栏的重复测宽与样式刷新。

原生侧栏批量装入时先收齐项目和状态。专属信息卡保留无障碍提示文字，跳过通用气泡的自动安装和整窗补装，首次悬停才创建一个开合计时器。主窗口首次 show 前确定默认尺寸，移动与缩放不再唤醒空的几何保存计时器。拖动和松手时复用布局成员快照，逐次读取真实几何，松手仍分批校正离屏卡片。分栏宽度未变时跳过重复设置。

长文 Markdown 依据原扩展的完整围栏匹配结果，每 32 段交给原处理器，共用 HTML 占位表。带属性的围栏沿用整篇解析，单独占一段的 HTML 占位符跳过行内匹配。通过标准解析器逐字比对，包括未闭合、缩进、混排、转义、属性及连续多次重置。

### 对照结果

macOS，Python 3.14.6，Qt offscreen。旧版在独立进程载入 `bc592fad5` 的回复面板、折叠按钮、侧栏、提示框、块渲染及两处聊天宽度处理方法，其他代码沿用共享工作区。按旧新、新旧、旧新顺序交替运行，表中取三轮 P50 的中位数，单位 ms。运行时有其他任务并行，单轮波动明显。

| 操作 | 改前 | 改后 |
| --- | ---: | ---: |
| 4 个回复标签轮换，含抓图 | 0.762 | 0.226 |
| 铺平与还原，含抓图 | 1.346 | 0.295 |
| 标题状态相同，同步 100 次 | 1.601 | 0.296 |
| 原生侧栏装入并清空 40 个活动会话 | 12.735 | 10.759 |
| 1,800 个历史占位行，改宽并同步视口 | 1.027 | 0.337 |
| 2,400 个短代码块，Markdown 转 HTML | 75.100 | 43.246 |
| 96,000 字符混排，含代码包装 | 26.017 | 23.628 |
| 1,500 项普通列表 | 9.139 | 9.054 |

回复操作计时关闭动效，隔离偏好落盘。代码块转换只测 Python 解析，未计入 Servo 排版。普通列表差异很小。另用窗口事件过滤器分别记录壳窗口与补建后首次显示，各三次。两种情况下首次 Resize 都由 600×500、1100×800 两次变为直接 1100×800 一次，隐藏再显示保留手动调整的尺寸。

复测用 `tests/perf/test_reply_interactions.py`、`tests/perf/test_chat_panel_actions.py::test_activity_sync` 和 `tests/perf/test_ui_feedback_costs.py::test_markdown_conversion`。缩放旧测中的五项在基线也失败，依赖已经移除的冻结接口。现用真实窗口检查中间帧可见性、侧栏动画暂停与恢复、反向拖动、旧回调失效和等量替换。整窗验收包括 `tests/ui/test_reply_panels.py`、`tests/ui/test_workbench_drag_pixels.py` 与 `tests/ui/test_history_first_paint.py`。

### 整窗观察

`benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2` 独立进程三轮，全部场景有有效样本，历史均成功落定。主线程 8 ms 定时器的间隔 P95 为 8.8–11.6 ms。每场景按工具约定舍弃含前一场景尾部的首跳，不能反推启动耗时或显示器帧率。

| 主线程最大间隔（ms） | 第一轮 | 第二轮 | 第三轮 |
| --- | ---: | ---: | ---: |
| 首显 | 12.4 | 9.0 | 9.6 |
| 会话直接切换 | 44.6 | 41.9 | 55.0 |
| 历史滚动 | 19.2 | 15.0 | 17.9 |
| 流式输出 | 13.9 | 17.0 | 28.7 |
| 长正文历史 | 24.1 | 32.3 | 33.6 |
| 窗口改宽 | 11.5 | 16.9 | 12.7 |

第三轮会话切换出现一次 55 ms 间隔，采样栈只定位到 Qt 事件循环。独立追加 8 轮长短会话切换，交互入口 request_select 的绑定时间为 12.47–17.57 ms，同步入口与交互入口均未复现 50 ms 以上心跳。绑定完成不代表正文像素已绘制。260 字输入同步 P95 为 1.43 ms，最高 3.19 ms，@ 提及最高 4.96 ms。启动期回收在连续输入结束 368 ms 后执行，耗时 36.8 ms。

共享工作区同时有其他改动，整窗结果只能说明当次运行。部分离屏进程退出时出现 Python 3.14 的 WeakMethod 回调异常，换回上述旧版组件同样可复现。尚未验证原生桌面合成、系统最小化或实体输入设备。

<a id="zero-reload-check"></a>

## 2026-12-27 源码热重载与能力池定向更新

2026-12-27，macOS arm64，CPython 3.14.6，Qt offscreen。以下三组实验分别测量桌面、引擎和同步服务，统计口径各自独立。

### 输入框连续保存

[桌面压力脚本](../../tools/verify_zero_reload.py)在临时目录启动完整应用，使用真实文件监听。每轮修改运行中输入区的发送提示 20 次，等待原按钮属性变化，每次记录一次最大心跳间隔，定时器周期 2 ms。表中列出每组两个独立进程的 P95 范围，每轮取排序后第 19 个样本，单位为 ms。

| 指标 | 同步解析 | 后台预处理 | 后台预处理并复用上次语法树 |
| --- | ---: | ---: | ---: |
| 进入主线程源码事务到返回 | 66.73–86.70 | 2.88–3.54 | 2.19–2.35 |
| 保存期间最大 Qt 心跳间隔 | 74.22–94.41 | 10.73–19.78 | 7.42–8.04 |
| 写盘到原按钮提示更新 | 128.38–137.51 | 167.23–180.44 | 106.43–112.94 |

前两组固定同一个开发快照，仅在临时副本中跳过监听器的共享源码预处理调用，按后台、同步、同步、后台运行。第三组使用相同前端与脚本，更新语法树复用及服务契约错误诊断后再运行两次。不同轮次的机器负载有波动。后两组每轮 20 次都命中预处理。第三组最大单次心跳间隔分别为 12.42 和 70.42 ms。P95 不能体现所有峰值，心跳也不能代表实际屏幕帧率。

第三组每轮另有 50 次有效工具栏更新、50 次单击和 10 次故障回滚。回收检查未发现旧按钮，草稿、会话和 IM 作用域保留。工具栏生效 P95 为 60–61 ms，同步组为 60–61 ms，未观察到稳定改善。

随后在合入同期监听调度等变更的工作区另测一轮。20 次均命中预处理。主线程事务、每次最大心跳间隔、写盘到按钮提示变化的 P95 分别为 1.85、5.96、80.54 ms。这一轮只用于验证集成状态，不计入上面的分组对照。

另跑桌面与 IM 同时流式输出的联测。早期一次在消息落盘并还原输入区后以信号 11 退出，macOS 崩溃栈在 CPython 终结阶段。包含监听线程限时回收改动的工作区连续三次独立运行 `tests/ui/test_zero_live_reload.py::test_desktop_and_im_continue_while_editing_qt` 均正常退出，期间不完整的服务入口被拒绝，修复后两条会话继续输出。尚不能据此认定退出崩溃的唯一原因，超过 2 秒等待时限的回收也未覆盖。

### 引擎局部更新

[局部更新基准](../../tests/perf/test_zero_reload_cost.py)在 `bc592fad5` 和本轮工作区快照上按旧、新、新、旧运行。新快照含并行开发的能力订阅、作用域索引和加载器改动。表中为两轮中位数的范围，单位为 ms。方法测试预热 5 次后计 30 次，能力测试各计末 100 次。

| 场景 | 基线 | 工作区快照 |
| --- | ---: | ---: |
| 500 个方法中改 1 个，提交阶段 | 16.4951–16.8344 | 0.3841–0.4393 |
| 同一修改，含同步调用预处理的总耗时 | 16.4953–16.8347 | 9.2689–9.3696 |
| 2,048 个无关池，替换单个宿主能力并读取 | 0.2592–0.3175 | 0.0071 |
| 2,048 个无关分支，撤销目标插件的授权 | 0.2284–0.2306 | 0.0025–0.0029 |

### 同步服务与 Cordis

用 Node 25.8.1 的 `@cordisjs/core` 3.18.1 和本机 Python 引擎交替运行三轮。每轮 121 次，统计末 100 次。两边均验证发布、绑定、调用、撤回、清理及无关依赖没有启动。下表取三轮 P50、P95 各自的中位数，单位为 ms。

| 无关等待项 | 消费方 | DriFox P50 | Cordis P50 | DriFox P95 | Cordis P95 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 1 | 0.0370 | 0.1507 | 0.0514 | 0.2837 |
| 1,024 | 1 | 0.0258 | 0.2317 | 0.0274 | 0.4531 |
| 1,024 | 128 | 1.3247 | 8.3559 | 1.7450 | 10.1436 |

比较只覆盖这一段同步生命周期。运行时、调度和插件实现不同，不能推断异步控制、第三方代码隔离或整个生态的优劣。

### 复测

在仓库根执行。最后一条命令需要将 `CORDIS_PROJECT` 指向本地已安装该依赖的项目根目录。

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python tools/verify_zero_reload.py --stress
.venv/bin/python -m pytest -qs tests/perf/test_zero_reload_cost.py
.venv/bin/python -m pytest -qs tests/perf/test_plugin_services.py -m perf
node tests/perf/bench_cordis_service.cjs "$CORDIS_PROJECT"
```

<a id="system-publication-20261227"></a>
### 2026-12-27 随包服务入口、对话连续性和 Qt 事件间隔

在 macOS、CPython 3.14.6 上运行 `QT_QPA_PLATFORM=offscreen .venv/bin/python -m benchmarks.bench_system_publication`。对照使用本轮修改前保存的工作树引擎，实验使用改后引擎，两侧使用同一份基准和应用插件。共享工作树仍有并行开发和其它进程负载。独立进程依次运行对照、实验、实验、对照、对照、实验。表中为三轮各自 P50 和 P95 的中位数，单位 ms。

| 测量项 | 改前 P50 | 改后 P50 | 改前 P95 | 改后 P95 |
| --- | ---: | ---: | ---: | ---: |
| 原对话引擎服务重载 | 1.226 | 0.774 | 1.710 | 1.190 |
| 加入 2,500 个函数的入口，主线程提交 | 33.585 | 1.699 | 39.632 | 4.615 |
| 大入口从提交后台准备任务到发布完成 | 34.935 | 19.710 | 41.684 | 23.275 |
| 大入口每次更新的最长 Qt 事件间隔 | 33.637 | 1.887 | 39.683 | 5.304 |

原服务每轮预热 10 次后测 100 次。大入口使用临时目录、真实注册函数和等长内容变化，预热 6 次后测 30 次，每次断言新函数结果。1 ms 的 Qt 定时器在准备期间采样，最后一段包含主线程提交。这个间隔不含文件监听去抖、实际绘制或桌面合成。一次实验中原服务 P95 达到 12.576 ms，不能以表中中位数推断最坏时延。首次运行时服务装配三轮中位数从 17.962 ms 到 17.022 ms，样本很少且区间重叠，无法据此认定应用启动提速。

另用 `tests/perf/test_plugin_services.py::test_service_restart_cost` 与 `tests/perf/bench_cordis_service.cjs` 对照本机 @cordisjs/core 3.18.1。1,024 个无关等待项和 128 个活跃使用方下，三轮同步发布、绑定、调用、撤销、清理的 P50 中位数分别为 1.2394 ms 和 7.9154 ms，P95 分别为 1.8233 ms 和 10.1585 ms。此项仅比较指定的同步依赖序列，语言、宿主和调度机制不同。文件监听、异步任务、权限隔离和 UI 性能未与 Cordis 比较。

同一工作区使用 `tools.verify_zero_reload --stream` 的临时分发副本验证。最初修复服务后曾观察到两条消息发出三次模型请求。保留相同工厂后，两条消息只发两次请求。另一次验证在两条回复均落库后，进程在 Python 终结阶段以 -11 退出。共享工作区加入监听线程退出等待后，连续五次独立进程均以 0 退出。每次都在桌面和 IM 两个请求同时进行时，拒绝遗漏会话命令的版本，再增加一个运行时服务、修改输入框并还原。两个会话各收到并保存 640 字符，草稿与消息元数据保留。使用的是本机测试模型和回环平台，未连接实际 IM 或云端模型。

另一次 `--stress` 离屏验证覆盖 58 个插件、50 次成功更新、10 次回滚和 50 次点击。更新延迟中位数 37 ms、P95 为 47 ms，最大值 56 ms。每 10 次采样均为 274 个控件，检查的旧控件留存数为 0。这个测试包括文件事件及控件刷新，与上表的大入口基准分开统计。

<a id="plugin-retirement-20261227"></a>

## 文件路由、服务换代与 Qt 重载实测

2026-12-27，macOS arm64，Python 3.14.6，Node.js 25.8.1。基线取自 `bc592fad5` 的独立目录。工作区有并行改动，结果包含后台源码预处理、服务切换和宿主调度等多项变化，无法按单个补丁拆分收益。

### 桌面入口

使用同一份 `tools/verify_zero_reload.py --stress`，从隔离目录启动完整应用，58 个插件、470 项服务。使用真实文件监听和 Qt 离屏事件循环，未驱动用户桌面。先分别测 10 ms 步长、基线和 15 ms 步长，随后复测工作区。每个数据列对应一个进程，单位为毫秒。

| 指标 | 基线 | 15 ms 步长 | 10 ms 步长 | 工作区复测，10 ms |
| --- | ---: | ---: | ---: | ---: |
| 输入区大模块保存到控件更新 P50 | 139.24 | 129.72 | 109.73 | 75.18 |
| 输入区保存到控件更新 P95 | 181.17 | 189.78 | 133.03 | 79.36 |
| 保存期间最长心跳间隔 P95 | 152.29 | 16.06 | 23.18 | 6.28 |
| 保存期间最长心跳间隔最大值 | 174.50 | 26.80 | 87.94 | 6.56 |
| 空闲 100 ms 窗口最长心跳间隔 P95 | 2.74 | 5.10 | 7.34 | 3.08 |
| 提交回执耗时 P95 | 未采集 | 4.86 | 2.95 | 1.65 |
| 工具栏保存到生效 P50 | 50.5 | 47 | 36.5 | 37 |
| 工具栏保存到生效 P95 | 60 | 62 | 51 | 47 |

每轮等长保存输入区源码 20 次，检查发送按钮提示文字、提交状态和递增版本。每次保存期间用 2 ms 定时器取最长回调间隔，20 个最大间隔按升序取第 19 个作为 P95。另测 20 个无写入窗口作为参考。三轮新版都命中 20 次后台准备。各轮工具栏均成功更新 50 次、点击 50 次、失败回滚 10 次，最终旧按钮残留为 0，窗口状态检查通过。

10 ms 步长降低了本轮两种保存的中位等待时间，结构变更仍保留 35 ms 合并时间。10 ms 首轮有一次 87.94 ms 的心跳间隔，空闲抖动也有差异。样本量和机器负载限制了尾延迟结论。心跳反映主线程调度，无法据此推断原生合成帧率、长期内存变化或打包版表现。

另用 `test_plugin_watch_delivery.py` 在三个独立进程中各连续写入 12 版工具。每轮均仅收到 1 次通知，末版可调用。语法错误时保留同一个旧工具对象，修复后换版，删除后注销。

### 路由与服务换代

基线、工作区、工作区、基线交错运行。下表给出两轮各自的 P50，单位为毫秒。每次仅修改 513 个插件中的一个，路由与定向重扫分开计时。第二项从调用宿主调度到 Qt 下一次事件循环，排除写文件、监听和合并等待。

| 场景 | 基线两轮 | 工作区两轮 |
| --- | --- | --- |
| 单文件归属查询 | 0.118 / 0.141 | 0.005 / 0.004 |
| 定向重扫到下一次 Qt 事件循环 | 0.468 / 0.567 | 0.354 / 0.268 |
| 4 项独立可选服务整体换代，128 个消费者 | 169.685 / 136.673 | 1.787 / 1.872 |
| 48 个请求，16 次重扫 | 4.83 / 4.36 | 4.39 / 4.84 |

旧版服务逐项切换，计时包含失效调用引发的异常处理。单次换代的成功初始化次数从 640 降到 128。旧版计时只校验最终版本，新版断言每个消费者只收到一次完整的四项新版本。该结果适用于这一类可选依赖，48 请求场景未观察到稳定加速。

`test_reload_retirement.py` 另检查整插件释放、清单撤权、关闭子分支、候选提交、清理期间重新授权，以及延迟到达的旧目录事件。主动按组发布的 `provide_many` 共享生命周期，任一发布许可被撤回时整组下线。分别发布的服务仅撤回已失效的项。权限失效约束后续能力调用，进程内插件仍能执行普通 Python 代码，已经开始的同步调用也无法被强行中断。

### Cordis 同步服务对照

本机 Itera 安装的 `@cordisjs/core` 3.18.1 与 DriFox 各运行 121 轮，丢弃前 21 轮。每轮注册一项服务，依赖就绪后调用，再撤销服务并清理。断言每个消费者取得当前版本且只清理一次，无关订阅不被启动。下表为单进程的 P50 / P95，单位为毫秒。

| 无关订阅 | 消费者 | Cordis | DriFox |
| ---: | ---: | ---: | ---: |
| 0 | 1 | 0.1517 / 0.2425 | 0.0385 / 0.0826 |
| 1024 | 1 | 0.2207 / 0.4097 | 0.0257 / 0.0558 |
| 1024 | 128 | 7.9666 / 10.1287 | 1.3431 / 1.6147 |

两端语言、运行时、权限校验和内部事件语义不同。该对照只覆盖同步发布到撤销的路径，未比较异步插件启动、跨进程隔离、文件热更新或生态兼容性。

### 复测

在仓库根目录执行，末行参数指向已安装 Cordis 的项目目录。

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python tools/verify_zero_reload.py --stress
.venv/bin/python -m pytest -q tests/plugins/test_reload_retirement.py
.venv/bin/python -m pytest -q -s tests/perf/test_plugin_commit.py tests/perf/test_plugin_batch_reload.py tests/perf/test_plugin_watch_delivery.py
.venv/bin/python -m pytest -q -s tests/perf/test_plugin_services.py
node tests/perf/bench_cordis_service.cjs /path/to/Itera
```

## 2026-12-27 文件树、项目切换与长回复

2026-12-27，macOS arm64，CPython 3.14.6，PyQt5 offscreen。

### 使用体验

文件树按 Ctrl+F 打开筛选。输入后先显示已加载项的匹配数，省略号表示正在检索。整树索引返回后改为匹配总数，截断时数字右侧显示加号。清空保留搜索框，Esc 收起并把焦点交还树。切换查询会取消尚未展开的旧目录，关闭面板时不会在主线程等待磁盘扫描结束。

文件树和项目、成员菜单共用搜索框、焦点边框、计数反馈和清空按钮。项目箭头随菜单开合从当前角度续播。计数只重绘右侧区域，连续输入不反复降低透明度。减少动态效果时直接显示终态。手动点开单个目录保留原生展开动效，搜索批量展开跳过整树截图动画。

### 对照方法

在同一工作区交替启动三个旧版和三个新版进程。旧版在导入时只换回 bc592fad5 的文件树 cards、tree_widget、watcher 和 Qt 的 choice_list、project_tray、message_card 模块，保留并行开发的菜单 keep_current 参数。其他依赖使用当时工作区版本。未重置工作树。下表为三次进程内统计量的中位数，单位为毫秒。

| 操作 | 旧版 | 本轮 |
| --- | ---: | ---: |
| 12,000 行筛选，含控件抓图 | 100.55 | 12.91 |
| 同一层增加 200 行再移除，含代理行数校验 | 156.39 | 9.01 |
| 60 个目录，提交索引命中结果到返回 | 93.53 | 0.23 |
| 60 个目录，展开且 50 个系统监听生效 | 2485.37 | 168.42 |
| 上一项期间的最大主线程心跳间隔 | 2485.37 | 5.53 |
| 同项目重复刷新 P50 | 0.097 | 0.009 |
| 50 万字符普通正文协议扫描 | 1.756 | 0.373 |
| 50.58 万字符含围栏正文协议扫描 | 1.938 | 1.468 |

- 12,000 个文件名由内存构造。树已显示，启用主题，切换宽窄匹配范围，预热一组后取 12 次。三轮单次最大值为旧版 361.52–411.48 ms，本轮 36.19–36.52 ms。首次显示和索引构建单独发生，不在这项中。
- 目录展开使用临时磁盘上 60 个目录、每目录 60 个文件。预建索引后开始计时，4 ms 定时器一直采到目录展开且监听生效。新版三轮心跳最大值分别为 5.25、5.53、5.66 ms。此项不含 180 ms 搜索防抖和首次建索引。监听上限仍为 50，项目根目录优先保留。
- 长回复仅计协议识别和状态推进。协议围栏以行首、标记长度和完整闭合行判定，与全文渲染在已完成行上对拍。
- 初测曾让占位页遮住树。表格只采用加入可见性断言并套用主题后的复测。主线程定时器衡量事件循环响应，不能据此推算显示器帧率。

### 实现与回归边界

查询词和匹配集合一起提交给过滤代理。目录祖先由两条检索路径提供。连续增删行合并通知，未变化的节点和持久索引继续有效。缓存目录按 4 ms 时间片处理，未加载目录复用串行扫描队列，换根后迟到的结果不能清除新请求的占位。

监听请求合并 80 ms，变动通知按目录防抖 500 ms。macOS 通过 kqueue 监听目录节点，Qt 事件循环接收通知。其他平台及 macOS 无法创建 kqueue 时走 QFileSystemWatcher。文件系统监听对象在专用线程内创建和释放。回归覆盖真实文件增删、折叠后取消、清空后重开、监听上限、阻塞扫描中切换查询及关闭页面。Windows 图标异步分支在本机用 Shell 替身测试。

### 整窗观察

独立运行 40 轮历史、48,000 字符流式、每个场景两轮的桌面基准。首次绘制、会话切换、滚动、流式、历史和改宽的最大心跳间隔依次为 11.6、28.8、17.9、17.5、21.8、26.9 ms。历史无漏测轮次，改宽已稳定。260 键输入同步 P95 为 0.91 ms，最慢 2.11 ms，提及输入最慢 7.72 ms。

工作区同时有多处界面与引擎改动。整窗数据仅代表当次运行，不能单独归因于以上模块。原生桌面合成、硬件输入、网络盘以及 Windows 和 Linux 实机仍需另测。

### 复测命令

在仓库根目录执行，测试数据存放在临时目录中。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
export DRIFOX_DATA_DIR="$(mktemp -d)"
.venv/bin/python -m pytest -q -s tests/perf/test_tree_interaction.py tests/perf/test_chat_refresh_costs.py
.venv/bin/python -m pytest -q tests/widgets/test_tree_search_feedback.py tests/widgets/test_file_tree_*.py tests/widgets/test_stream_cursor_e6.py tests/widgets/test_navigation_feedback.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
```

## 2026-12-27 交互打开长会话、历史搜索与输入焦点

历史插件、欢迎页最近会话、工作区树和活动会话条可请求延后绑定。宿主的 `session.manage.request_select` 返回受理状态，当前会话仍以绑定通知为准。插件依赖立即绑定时继续调用 `select`。正文未缓存或已有至少 200 条消息时，Qt 线程池读取会话、恢复消息并准备显示批次和提问预览。短会话内存命中仍走同步路径。团队成员入口也复用历史加载器，去掉进入加载器之前的同步全文读取。

等待期间保留当前会话和输入框。重复点同一目标复用当前读取，最后一次消息定位生效。切回原会话、新建、改选或发送会让旧请求失效。回调核对窗口和历史索引，跳过归档中的记录。消息或元数据变动后重新读取，正在生成的会话绑定到活动 runner。首次显示继续沿用原有的视口过渡。

### 交替对照

macOS、Python 3.14.6、Qt offscreen、隔离 SQLite 和本机 Servo。整窗内从 4 轮短会话切入 1,800 轮合成会话，每轮回复约 6,000 字符，校验 3,600 个显示批次。同步与交互入口各 8 次，每轮交换先后顺序。8 ms 精确定时器从调用开始记录，到绑定后 350 ms 结束，保留首个间隔。下表为最后一次同进程交替对照。

| 观测量 | 同步 select | 交互 request_select |
| --- | ---: | ---: |
| 宿主调用返回中位数（ms） | 47.32 | 0.05 |
| 每次切换最大心跳间隔的中位数（ms） | 49.70 | 18.90 |
| 最大间隔达到 50 ms 的切换次数 | 3 / 8 | 0 / 8 |
| 调用到会话绑定中位数（ms） | 47.32 | 55.59 |

交互路径提前交还主线程，完整绑定中位耗时增加 8.27 ms。较早一次同机对照的绑定中位耗时为 49.23 → 76.54 ms，心跳间隔为 53.93 → 24.59 ms，交互路径 8 次中有一次间隔达到 51.72 ms。另一次分段采样中，后台完整读取约 39–56 ms，同步读取约 22–32 ms。计时起点是宿主接口调用，不含网页到宿主的传输。会话绑定后还需排版、绘制，心跳间隔不能换算成显示器帧率。

### 历史列表和焦点反馈

历史查询按匹配级别分组，同级保留原始时间顺序。项目别名在一轮查询内复用，仅为实际挂载行生成上下文、截取命中片段。Servo 内合并模式侧栏 310 × 680，5,000 条合成记录、16 个项目。每次先输入 5，再切到目标词，记录输入事件同步处理耗时。每词 9 次，核对结果数和可见摘要。下表为修改前后独立进程的中位数（ms），工作区同期有其他变更。

| 输入 | 初测 | 复测 |
| --- | ---: | ---: |
| 会话 | 12.21 | 5.44 |
| en | 11.90 | 5.52 |
| 99 | 10.07 | 8.77 |
| 清空 | 8.85 | 6.22 |

清空输入最长一次 20.08 ms，仍有波动。该项不包含后续异步正文检索和屏幕合成。历史行按下后以主题色短暂标示，滚动或复用时撤销，不提前更改当前会话。默认单行、搜索、密码框使用 120 ms 焦点线，反向切焦从当前值续接，隐藏停止，自定义样式和减少动态效果设置优先。

首轮 40 轮会话滚动有一次 119.9 ms 心跳间隔，修改前连续复测未重现。修改后独立的三轮滚动最大间隔分别为 9.9、15.7、14.1 ms。同步切换另有一次 52.9 ms，三轮复测最大 30.5 ms。260 键输入 P95 初测 1.06 ms，复测 1.52 和 1.03 ms。上述波动不作为提速结论。

### 复测命令

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0 DRIFOX_DATA_DIR="$(mktemp -d)"
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,navigation --session-rounds 1800 --stream-chars 48000 --rounds 8 --tag ui_paired
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,layout,history --session-rounds 40 --stream-chars 48000 --rounds 2 --tag ui_operations
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention --tag ui_input
.venv/bin/python -m pytest -q -s tests/perf/test_history_search_input.py
.venv/bin/python -m pytest -q tests/plugins/test_history_navigation_feedback.py tests/widgets/test_field_focus_feedback.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_history_navigation_input.py tests/ui/test_history_first_paint.py
```

## 2026-12-27 DriFox 交互流畅度与消息布局验证

### 会话与搜索

- 切换会话时，首批正文懒渲染用 1 ms 单次计时器调度。这样已经排队的输入和重绘可以先执行。普通滚动和后台加载沿用原来的调度。
- 在历史会话刚加载时，连续跳到首条问题和末条回答能触发正文裁切。复现时正文高 77 px，外层仅 56 px。滚动保位写入的最小高度会覆盖 Qt 的自然测高结果。新内容填满保留空间后，聊天布局解除旧的高度限制。未填满时仍保持原阅读位置。
- 搜索遍历到至少 512 个文本片段，且命中完整覆盖只有一个文本子节点的常见内联元素时，直接标记原元素。保留最多 256 个着色片段及当前项定位。对部分匹配、跨节点命中仍逐片标记。清理后保留原始文本、链接和样式。单个超长纯文本段仍可能触发 Servo 整段重新断行。

### 控件与视觉反馈

- 默认工具按钮首次悬停才创建动画。输入区和页签复用统一的缓动曲线，快速反向时从当前帧缩短回程。自定义样式仍由控件自己控制。
- 会话预览的标题按字形边界折行。窗口、文字和分支图标在首帧定位，仅顶部项目色带展开。状态保留文字和色点。上下文用量环只在预算不变、可见且变化至少为两个百分点时过渡，警戒色和辅助功能说明立即更新。
- 过渡使用现有 120 ms 悬停时长。隐藏时停止，开启减少动态效果时直接显示最终状态。缓存统计单独刷新，输入控件和主按钮按实际主题色值复用颜色计算，每个缓存上限为 32 组。

### 同机对照

macOS、Qt offscreen、隔离测试数据。两份工作树快照共用同一版本的其余代码，交替启动独立进程。下表为三次进程内中位数的中位数，单位为 ms。控件数据只统计同步调用，搜索只统计页面内运行脚本和定位的耗时。

| 操作 | 修改前 | 修改后 | 每进程采样 |
| --- | ---: | ---: | --- |
| 单段内 12,000 处独立加粗命中，清除后重新定位首项 | 265.48 | 14.66 | 7 次 |
| 240 个表单控件同步样式 | 7.565 | 3.973 | 预热 3 次，采样 20 次 |
| 60 个主操作按钮同步样式 | 0.593 | 0.152 | 预热 3 次，采样 20 次 |
| 用量详情显示时同步用量和缓存 | 0.558 | 0.427 | 预热 3 次，采样 30 次 |

会话切换另做四对独立进程对照。保持其他代码一致，只切换首次懒渲染计时器的延迟。每个进程运行首屏和两次 40 轮会话切换。首次事件间隔分别为 49.4、42.1、51.4、37.2 ms 和 32.0、23.9、20.2、21.3 ms，中位数从 45.75 降至 22.60 ms。同场景心跳 P95 的中位数从 9.25 升至 10.10 ms。首次阻塞缩短，后续分批渲染仍占用事件循环。

### 整窗复测与边界

单次运行 40 轮会话、48,000 字符流式输出，按首屏、切换、滚动、流式、历史、调宽的顺序，心跳 P95 分别为 9.0、15.2、9.1、9.1、9.1、9.1 ms。最长间隔依次为 10.2、22.8、12.5、14.8、19.0、12.8 ms。历史内容落定中位 277.4 ms，流式结束后等待正文落定 774.3 ms，调宽后 163.1 ms 恢复稳定。带文件提及的 260 键输入 P95 为 0.90 ms。整窗结果包含同期其他改动。

另起进程测量长卡前后的 RSS。主进程从 218.0 MiB 增至载入后 368.5 MiB，调宽后 381.2 MiB，Servo 子进程依次为 102、197、192 MiB。再做三组各 24 次调宽并恢复原宽，两者采样稳定在 381.2 和 192 MiB。切回短会话 5 秒后仍为 379.7 和 187 MiB。只记录采样值，未测得长期回收。

### 复测命令

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0
.venv/bin/python -m pytest -q tests/widgets/test_control_fluency.py tests/widgets/test_scroll_shrink_hold.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_message_search_flow.py tests/ui/test_history_first_paint.py
.venv/bin/python -m pytest -q -s tests/perf/test_control_fluency.py tests/perf/test_ui_feedback_costs.py::test_context_updates
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,switch,scroll,stream,history,layout --session-rounds 40 --stream-chars 48000 --rounds 2 --tag ui_controls
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention
```

整窗基准按 8 ms 计时器采样事件循环。从操作开始计时并保留首个间隔 `first_gap_ms`，避免漏掉同步建卡。旧基准忽略了首个间隔，比较时需在两边使用同一份采样脚本。心跳间隔反映主线程调度，无法据此推算显示器帧率或真实鼠标输入延迟。


<a id="turn-process-20261227"></a>
## 2026-12-27 回合隔离、服务进程与事件循环

在 macOS、CPython 3.14.6、Qt offscreen 上，用 `QT_QPA_PLATFORM=offscreen .venv/bin/python -m benchmarks.bench_isolated_services` 比较同一服务入口。入口人为等待 250 ms，模拟阻塞式初始化。每个独立宿主进程先测进程内插件，再测开启 `service_process` 的插件。运行 5 轮，每轮冷启动一次，热更新 5 次。表中是各轮中位数的中位数，单位 ms。就绪取 Qt 观察到服务完成的第一个节拍。

| 场景 | 主线程返回 | 就绪 | 最长 Qt 事件间隔 |
| --- | ---: | ---: | ---: |
| 进程内冷启动 | 254.885 | 254.912 | 254.912 |
| 独立服务冷启动 | 1.657 | 344.705 | 3.120 |
| 进程内重载 | 253.924 | 253.953 | 253.953 |
| 独立服务重载 | 0.653 | 335.697 | 2.970 |

独立服务增加了进程启动和快照开销，首次请求要等就绪。同清单换代的准备期间，旧进程仍接收请求。间隔来自 1 ms Qt 定时器，未测显示器合成或真实帧率。早期测试出现后台线程与解释器同时关闭进程的退出异常，调整回收顺序后上述五轮退出日志均未再出现异常。

使用同一份 `benchmarks.bench_system_publication` 和应用插件，对比本轮开始前的引擎副本与本轮工作树。按旧、新、新、旧、旧、新的顺序分别启动六个独立进程。下表取每组三轮 P50、P95 的中位数，单位 ms。方法与[上一轮](#system-publication-20261227)一致。

| 场景 | 原 P50 | 新 P50 | 原 P95 | 新 P95 |
| --- | ---: | ---: | ---: | ---: |
| 对话引擎重复重载 | 0.654 | 0.318 | 0.983 | 0.548 |
| 2,500 个函数的入口主线程提交 | 1.497 | 1.444 | 4.108 | 3.031 |
| 同一大入口从后台准备到提交 | 16.707 | 17.364 | 19.281 | 21.997 |
| 同一大入口每次更新的最长 Qt 事件间隔 | 1.713 | 1.597 | 4.370 | 4.563 |

此前另一组交替测量中，对话引擎重复重载 P50 从 0.897 降至 0.503 ms。未改变的入口复用按源码字节和路径匹配的编译结果，模块和授权仍重新创建。大入口总时长和事件间隔尾部未稳定改善。共享工作树并行变动，数据不能用于推算整机首次启动时间或与 Cordis 的整体差距。

`tools.verify_zero_reload --stream` 在隔离副本中使用真实 Qt 桌面、两个本机模型请求和 IM 回环。回合中拒绝漏注册服务、恢复新声明、连续保存两次共享实现、修改输入框，并使独立服务的候选进程直接退出再修复。桌面和 IM 分别完成并落库 640 字符，新共享实现等回合结束后才出现。另用 `drifox-zero/tests/test_process_service.py` 验证进程超时、退出、状态恢复失败、发布后周期检查失败和 macOS 上同名原生扩展替换。未覆盖真实平台账号、跨平台打包或任意第三方代码。

<a id="ordinary-service-save-20261227"></a>
## 2026-12-27 普通服务保存与 Qt 主线程分片

在 macOS、CPython 3.14.6、Qt offscreen 下，从同一工作树快照制作两个隔离副本。A 恢复普通服务原来的同步检查及编译，关闭普通服务预处理和本次发布前复核，分片只看剩余时间是否已到零。B 使用本轮实现。其余宿主和基准保持一致。按 A、B、B、A、A、B 启动独立进程。表中分别取每侧三轮 P50、三轮 P95 的中位数，单位为 ms。

| 指标 | A P50 | B P50 | A P95 | B P95 |
| --- | ---: | ---: | ---: | ---: |
| 普通服务主线程分派 | 93.02 | 2.39 | 154.03 | 5.24 |
| 每次保存期间最大 Qt 心跳间隔 | 94.96 | 3.68 | 155.70 | 6.60 |
| 写盘到收到服务发布通知 | 123.25 | 47.65 | 185.03 | 58.30 |
| 六个慢组件每批最大 Qt 心跳间隔 | 9.49 | 6.10 | 12.47 | 8.78 |
| 六个慢组件整批耗时 | 26.70 | 32.31 | 31.68 | 40.42 |

[普通服务基准](../../tests/perf/test_service_save.py)使用真实 watchfiles 和 2 ms Qt 精确定时器。入口与子模块各含 1,200 个函数，预热后每轮交替保存 20 次，通过能力池核对两个版本号。每次保存都执行注册，计时不含实际窗口的广播处理。主线程仍负责执行插件代码和最终的授权、文件复核。另一组在并行开发的工作树运行，主线程分派、最长心跳间隔和交付的 P95 分别为 7.47、10.03、55.04 ms。

[组件分片基准](../../tests/perf/test_plugin_component_slices.py)用六个各暂停 3 ms 的回调模拟较慢组件。预算仍为 6 ms。刚结束的组件耗时超过剩余预算时提前让出事件循环。让出次数增加，整批耗时相应上升。单个组件内部仍不可抢占。

本机 Itera 的 `@cordisjs/core` 3.18.1 与 DriFox 交替运行三轮，同步发布一项服务、绑定、调用、撤回并清理。每轮 121 次，取后 100 次，验证 1,024 个无关等待项没有被唤醒。128 个活跃消费者时，三轮 P50 / P95 的中位数为 DriFox 1.72 / 3.24 ms，Cordis 9.63 / 14.51 ms。语言与运行时不同，该对照不覆盖源码更新、异步任务、安全性和窗口绘制。

整窗另用 `tools/verify_zero_reload.py --stress` 启动实际桌面入口、隔离用户数据。两次各 20 次大模块更新都命中预处理，50 次有效布局更新、50 次点击和 10 次回滚均通过。两次保存期间最大心跳间隔 P95 为 22.24、18.17 ms，峰值为 42.50、41.02 ms。第二次空闲窗口也出现 134.27 ms 的峰值。整窗包含同期其它改动，机器负载有波动，不能由此推断原生桌面的帧率或将所有长间隔归因于重载。

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest -q -s tests/perf/test_service_save.py tests/perf/test_plugin_component_slices.py
.venv/bin/python -m pytest -q -s tests/perf/test_plugin_services.py::test_service_restart_cost
node tests/perf/bench_cordis_service.cjs /path/to/Itera
.venv/bin/python tools/verify_zero_reload.py --stress
.venv/bin/python -m pytest -q tests/ui/test_zero_live_reload.py::test_desktop_and_im_continue_while_editing_qt
```

<a id="watch-scope-20261227"></a>

## 插件热重载的主线程耗时与回滚实测

2026-12-27，macOS arm64，Python 3.14.6，Qt offscreen。对照使用同一份工作区的临时副本，只切换监听批次筛选、随包源码准备和旧设置页刷新逻辑。测量期间机器还有其他任务，尤其要留意尾延迟。后续清单读取和相对路径兼容修改另跑回归，表格没有把这些修改计为提速。

### 主线程花了多少时间

每轮每场景 13 次，去掉首次。按旧新版、新旧版、旧新版的次序做三轮，表中取三轮 P50 的中位数，单位均为 ms。主线程时间从接收准备好的批次到同步提交结束。合计从把事件交给后台线程开始，包含后台准备。两列分别统计。

| 保存范围 | 主线程旧 | 主线程新 | 合计旧 | 合计新 |
| --- | ---: | ---: | ---: | ---: |
| 只改随包插件清单 | 21.843 | 1.052 | 22.531 | 1.199 |
| 改一个模块，另有 12 个插件的 README 通知 | 24.955 | 1.411 | 25.534 | 20.740 |
| 同一插件 13 个共享文件通知，其中一个内容变化 | 25.780 | 3.201 | 26.121 | 25.451 |

使用真实临时文件、宿主分派及在线源码事务。插件含目标模块和 128 个同级模块，每个有 1600 个函数。基准直接提供监听事件，截获跨线程信号后立即在主线程派发，使用计数回调代替业务服务的发布。断言清单版本、发布次数及已导入模块的值。不含系统文件通知、合并计时器和插件业务回调。

后续在完整性能测试中单独复查新版，三个场景主线程 P50 依次为 1.059、1.615、3.250 ms，最大值为 31.195、5.372、21.508 ms。个别样本仍超过 60 Hz 的单帧时间。

后两个场景每轮后台准备命中从 0/12 到 12/12。第三项整批耗时接近原值，收益集中在减少主线程占用。只改清单仍重新发布服务并检查授权，只省去未触及源码的全量比较。手动整包检查仍覆盖全部源码。批次过大时按预算准备，未准备的路径继续走正式事务。

### 原窗口刷新和回滚

用独立数据目录启动真实应用入口，由文件监听器接收保存。运行两轮，第二轮交换顺序。旧设置页升级时保留搜索框、列表、详情和原父容器，切换监控页只调整可见性与布局伸缩。下表单位为 ms，每轮迁移一次。

| 指标 | 首轮旧 | 首轮新 | 次轮旧 | 次轮新 |
| --- | ---: | ---: | ---: | ---: |
| 设置页刷新 | 69.323 | 1.810 | 39.857 | 1.671 |
| 设置页所在事务 | 76.453 | 7.420 | 45.641 | 5.561 |
| 输入区保存到可见 P95 | 142.29 | 244.19 | 142.76 | 106.02 |
| 输入区提交 P95 | 3.39 | 5.72 | 3.51 | 2.40 |
| 输入区心跳间隔 P95 | 11.25 | 23.52 | 11.90 | 8.81 |

每次运行包含 20 次输入区编辑、50 次有效工具栏变更，另有 10 次故意失败。检查回滚、草稿、撤销、会话、信号及服务撤回。心跳为 2 ms 的 Qt 定时器，按每次编辑期间最大间隔计算 P95。两轮输入区的结果方向相反，不能认定这条路径的尾延迟已降低。离屏运行也无法测量真实桌面合成、显示器帧间隔或硬件输入。

另一次在清单及路径校验修正后的离屏复测中，20 次输入区保存均命中准备，保存到可见、主线程提交、心跳间隔的 P95 分别为 90.59、2.23、9.29 ms。设置页刷新 1.327 ms，所在事务 5.312 ms。50 次成功更新和 10 次回滚后，五次抽样均为 274 个控件、0 个被检测到的遗留对象。

### Cordis 对照范围

使用本机 Itera 安装的 @cordisjs/core 3.18.1 和 Node.js 25.8.1。仅测同步服务发布、绑定、调用、撤回和释放，检查无关消费者未被触发。每轮 121 次，去掉前 21 次，三轮交替执行，分别取各轮 P50、P95 的中位数，单位为 ms。

| 无关消费者 | 活跃消费者 | DriFox P50 / P95 | Cordis P50 / P95 |
| ---: | ---: | ---: | ---: |
| 0 | 1 | 0.0380 / 0.0523 | 0.1637 / 0.8480 |
| 1024 | 1 | 0.0377 / 0.0476 | 0.2322 / 0.7181 |
| 1024 | 128 | 1.8251 / 19.1358 | 13.2374 / 58.9782 |

两个运行时和对象模型不同，此表只反映指定同步调用的成本。数据不能归因于本次监听优化，也无法据此判断异步任务清理、文件热更新、故障隔离或整个框架的优劣。

### 复测当前版本

在仓库根目录执行以下命令。最后一项需要指向已安装 Cordis 的 Itera 目录。

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest -q -s tests/perf/test_watch_source_scope.py
.venv/bin/python tools/verify_zero_reload.py --stress --artifacts "$(mktemp -d)"
.venv/bin/python -m pytest -q -s tests/perf/test_plugin_services.py::test_service_restart_cost
node tests/perf/bench_cordis_service.cjs "$HOME/work/Itera"
```

<a id="menu-model-timeline-20261227"></a>
## 2026-12-27 操作菜单、侧栏预览、模型列表与会话时间轴

- 输入框、消息、会话页签和模型列表的常用操作菜单共用 `ActionMenu`。相邻项切换时只移动左侧短线，首项和跨组跳转直接定位。保留 QAction 的触发、键盘选择和插件扩展。同步弹出的菜单在退出后延迟销毁。分别模拟打开再关闭模型、输入、文本消息菜单 5 次，处理延迟删除后每个父控件残留的菜单从 5 个降至 0 个。
- 工作台侧栏预览按剩余距离调整反向时长，同一像素宽度不重复布局。缩窄后恢复窗口宽度会还原预览目标宽度。预览和操作菜单均遵守减少动效设置。
- 模型列表通过 Qt 委托逐个收回屏外行，避开焦点、按下中的按钮和邻行。重新绑定当前名称、价格、开关、能力与回调。反选只对可见结果的连续区间执行一次切换，保留被筛掉的选择。
- 手动开启会话时间轴时，按重绘范围计算首末节点，直接根据按下位置命中。点击节点间隙不会再跳到上次悬停的消息。宽度 8 至 768 像素、1 至 1,000 个节点、4 种进度组合的 120 组离屏截图逐像素一致。

### 控件对照

macOS、Qt offscreen，耗时单位为 ms。模型列表只替换该控件的修改前后版本，按旧、新、新、旧、旧、新分别启动进程。下表取各版本三次进程统计值的中位数。外层视口为 920 × 475，跨屏测试每进程跳转 48 次，等可见控件挂载完成。两版最终均挂载 36 行、495 个子控件。反选每种筛选状态执行 8 次，仅统计同步选择，不含后续绘制。

| 操作 | 修改前 | 修改后 |
| --- | ---: | ---: |
| 1,000 个模型跨屏跳转 P50 | 14.95 | 6.49 |
| 1,000 个模型跨屏跳转 P95 | 44.64 | 15.04 |
| 2,000 项反选 P50 | 278.939 | 0.222 |
| 筛选后 128 项反选 P50 | 2.113 | 0.367 |
| 2,000 项反选信号次数 | 2,000 | 1 |

时间轴在 768 像素宽、20,000 个节点下，修改前后各测 12 次。控件抓图中位耗时由 37.882 降至 0.147 ms，同一节点内移动处理由 1.579 降至约 0.001 ms。时间轴默认隐藏。

### 整窗观察

120 轮会话和 96,000 字符流式输出，同一组 8 个场景按 8 ms 事件循环心跳采样。三轮均无超过 100 ms 的间隔。修改前有 2 次达到 50 ms，修改后较高负载的一轮有 6 次，分别在启动输入结束后的回收、导航和流式输出中出现 1、1、4 次，最长 77.1 ms。再测一轮无 50 ms 长间隔，最长 46.3 ms。以下列出三轮的 P95 与最大间隔，单位为 ms。

| 场景 | 初测 P95 / 最大 | 复测一 P95 / 最大 | 复测二 P95 / 最大 |
| --- | ---: | ---: | ---: |
| 首屏 | 9.0 / 9.6 | 15.1 / 48.5 | 9.1 / 11.3 |
| 启动输入 | 9.1 / 58.1 | 9.3 / 59.0 | 9.1 / 37.0 |
| 会话切换 | 14.5 / 48.4 | 14.7 / 42.0 | 12.1 / 25.9 |
| 导航 | 10.1 / 30.4 | 14.0 / 59.7 | 10.4 / 26.5 |
| 滚动 | 9.9 / 15.0 | 12.5 / 32.4 | 10.5 / 16.7 |
| 流式输出 | 9.5 / 65.0 | 14.1 / 77.1 | 10.6 / 46.3 |
| 布局 | 9.1 / 19.4 | 11.6 / 24.0 | 9.3 / 13.2 |
| 历史 | 10.8 / 27.4 | 11.6 / 37.0 | 9.7 / 28.6 |

流式输出最后一批发完后到正文稳定，三轮分别等待 785.5、1,104.9、775.5 ms。历史内容稳定等待中位数分别为 500.9、549.5、418.9 ms。这些是异步渲染完成时间，等待期间主线程仍在响应。带文件提及的 260 键输入单独测得 P95 为 1.36、1.46、1.18 ms。整窗期间工作树有同期改动，机器负载也有变化。数据用于定位残留长间隔，不能单独归因于以上控件调整，未测实体鼠标、桌面合成或 Windows。

### 复测命令

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0 DRIFOX_DATA_DIR="$(mktemp -d)"
.venv/bin/python -m pytest -q tests/widgets/test_interaction_reuse.py tests/widgets/test_quote_to_input.py
.venv/bin/python -m pytest -q -s tests/perf/test_command_and_model_scroll.py::test_model_editor_reload_scroll tests/perf/test_model_selection_cost.py tests/perf/test_timeline_preview_cost.py
.venv/bin/python benchmarks/bench_scene_fluency.py --scenes first_paint,startup_input,switch,navigation,scroll,stream,layout,history --session-rounds 120 --stream-chars 96000 --rounds 4 --tag interaction
.venv/bin/python benchmarks/bench_typing.py --chars 260 --with-mention --tag interaction
```

## 2026-12-27 工作台搜索、选模和会话渲染

macOS 离屏 Qt 和本地 Servo。对照组使用全量结果列表、选模阈值 96、2855eedf7 的标题适配和原有列表解析。新版本在工作台超过 128 条时只挂载可见行、缓冲和键盘目标，选模超过 48 个模型时按需挂载，设置标题复用测得的省略区间，紧凑无序列表保留行内解析。工作台、模型键盘焦点与勾选颜色沿用主题，支持减少动效。

五轮交替启动独立进程，取各轮中位数的中位数。600 项工作台筛选和退格 10.21 → 4.02 ms，80 个模型 3.85 → 1.67 ms，80 个长标题调宽 1 px 由 7.41 降至 2.41 ms，1500 条列表 6.613 → 4.265 ms。工作台最慢样本 23.34 → 28.30 ms，仍有波动。六次快速切换会话曾触发五次空队列回调，改用窗口持有的可取消定时器后，空回调为零。只有提问的会话也能正常结束加载。

整窗 60 轮会话、96000 字符合成流式输出、切换三轮。复测八场景的 8 ms 主线程心跳最大间隔 41.7 ms。流式结束至高度稳定 778.5 → 800.9 ms，历史页落定中位数 491.2 → 506.3 ms，未观察到落定加速。测量期间有并行工作区改动，整窗数据仅用于回归观察，未覆盖原生合成与实体输入设备。

```bash
export QT_QPA_PLATFORM=offscreen DRIFOX_UI_VISIBLE=0 DRIFOX_DATA_DIR="$(mktemp -d)"
.venv/bin/python -m pytest -q tests/widgets/test_search_windowing.py tests/widgets/test_render_plain_nodes.py
.venv/bin/python -m pytest -q -m ui tests/ui/test_rapid_session_render.py
.venv/bin/python -m pytest -qs tests/perf/test_start_search_cost.py tests/perf/test_settings_options.py::test_palette_switch_with_long_names tests/perf/test_ui_feedback_costs.py::test_markdown_conversion
```
