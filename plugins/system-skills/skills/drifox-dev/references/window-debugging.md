# 真实窗口调试、录制与回放

从仓库根目录运行。以下命令使用 Windows PowerShell。先选要验证的现象，再选观测方式。

| 想知道什么 | 运行入口 | 读哪个结果 |
| --- | --- | --- |
| 滑块是否跟手、松手后是否跳到别的消息 | `tests/ui/test_history_first_paint.py` | 滑块中心、消息批次、卡片相对视口上沿的偏移 |
| 思考分组折叠时是否挪动阅读位置 | `tests/ui/test_compact_group_scroll.py` | 点击真实网页标题后，它在视口中的位置 |
| 用户实际看到白帧、旧正文或叠字 | 本技能的 `scripts/record_ui.py` | 目标窗口 HWND 的 PNG 序列及时间轴 |
| 拖动时输入堵了还是画面跟不上 | `tests/ui/test_scroll_frame_pacing.py` | 输入排队分位数、正文变化帧间隔、位移 |
| 停在一条回复上时，主程序和网页分别占了多少 CPU | `tests/ui/test_history_idle_cpu.py` | 两段静置区间内各 PID 消耗的 CPU 时间 |
| 内存涨在哪里 | `tools.ui_driver.memory()`、`scripts/mem_track.py` | 主进程私有提交、工作集、WebEngine 子进程 RSS 和进程数分别记录 |

## 启动和造数据

```powershell
$py = '.\.venv\Scripts\python.exe'
$skill = 'plugins/system-skills/skills/drifox-dev'
$env:PYTHONIOENCODING = 'utf-8'
# 新克隆在 Windows 上先执行 uv sync --all-groups
& $py -V
```

手动试界面时，在独立的 PowerShell 窗口执行下列两行，关闭测试应用后退出该终端。配置、合成历史以及自动创建的默认项目工作区随这次启动隔离。手动选择已有项目根目录时，文件操作仍指向所选目录。新数据目录的 `General.EnableSingleInstance` 默认关闭，可以与日常使用的窗口并存。复用已有测试配置时先核对这个值，开启后再次启动可能唤起已有窗口。

```powershell
$env:DRIFOX_DATA_DIR = Join-Path $env:TEMP ("drifox-manual-" + [guid]::NewGuid())
& .\.venv\Scripts\python.exe main.py
```

要让故障反复出现，直接跑真实窗口测试。每个 pytest 进程由 `tests/ui/conftest.py` 在导入应用前设置临时数据目录和渲染后端，初始化 QtWebEngine、共享 profile 和真实主窗口。系统组件按夹具与测试节点加载；复现特定插件时，在测试中核对它的注册项。测试窗口默认移出屏幕并保持显示。测用户等待了多久，请在交互桌面设置 `DRIFOX_UI_VISIBLE=1`，让同一节点里的 WebView 真正出现在屏幕上。Qt 的 `isVisible()` 在屏外也可以是 True。一次 6,000 轮长拖实测，屏外约 160–190 ms 才观察到目标页高度就绪，移回可见桌面约 41 ms。测量时记录后端、窗口位置和是否开启了捕获。逐帧录制脚本和帧间隔测试会自行把窗口移回可见桌面。

```powershell
$env:DRIFOX_UI_RENDER_BACKEND = 'hardware'
$env:DRIFOX_UI_VISIBLE = '1'
$node = 'tests/ui/test_history_first_paint.py::test_long_history_scrollbar_drag_reaches_first_round[opening]'
& $py -m pytest -q $node
& $py -m pytest -q tests/ui/test_history_first_paint.py::test_drag_back_into_recycled_tall_reply
& $py -m pytest -q tests/ui/test_compact_group_scroll.py
```

长历史用例在临时会话写入 600 轮合成问答，切入会话后向 Qt 滑块发左键按下、32 次移动和松开事件，分别停在中段和第 1 轮。`opening` 从开场拖动，`reading` 先等起始回复排版。其他参数化节点用 `& $py -m pytest --collect-only -q tests/ui/test_history_first_paint.py` 查。长回复回收用例临时拦住目标页面首次提交，先断言摘录可读，再放行页面并断言阅读偏移保持。这样即使机器很快，也能测出等待期的错误。

测从磁盘首次打开时，写入并 flush 后，要用 `history.peek_session_messages(sid) is None` 确认内存里只有索引。现成的真实窗口用例延迟第一段历史的后台读取，随后点第二段，再放行第一段，分别测冷→冷和冷→缓存。用例同时核对最终活动会话、旧工具参数、思考正文及压缩状态。测打开时延要分开记录点击处理返回、目标会话实际切入和正文首次可读三个时刻。在测试数据的最后一段放一个唯一标记。页面 JS 就绪后用 DOM Range 取标记文字的矩形，将页面位置映射到 Qt 聊天视口，并记录首屏加载遮罩撤下的时刻。页面内已经排好的文字有时还会被遮罩挡住数百毫秒。分别保留这些时间戳。测用户实际何时看到文字时，再用 WGC 验证。在稳定帧按 DOM 矩形截出唯一一行文字，在之前各帧的邻近区域匹配它，记录首次出现、随后是否消失和最大纵向位移。检查模板确有文字纹理，并固定 DPI 与字号。有些 Windows WebView 样本中，Qt 遮罩标为可见时窗口捕获已能读到正文，两种时钟应单列。

```powershell
& $py -m pytest -q tests/ui/test_history_first_paint.py::test_cold_history_switch_keeps_last_selection
```

加载带巨型工具参数的历史时，可复用下面的窗口用例。它给工具参数放入 50,000 条记录，让插件在建卡时修改嵌套字段，再核对会话、卡片和思考正文。要测开卡慢在哪里，在同一轮分别给数据库读取、展示数据准备、插件副本、正文预览截断计时。固定字符预算，把首个嵌套数组的条数翻倍，既看耗时也用 JSON 解析器检查截断结果。最后回到真窗口测点击至可读的时间。

```powershell
& $py -m pytest -q tests/ui/test_history_first_paint.py::test_history_plugin_receives_detached_card_messages
& $py -m pytest -q tests/core/test_message_content_custom.py
```

验证流式正文与思考折叠衔接时，`test_compact_group_scroll.py` 在简洁 WebView 里依次送入两段思考和正文、结束流式输出，再点击第一组标题。给录制脚本传入 `tests/ui/test_compact_group_scroll.py::test_upper_group_keeps_reading_position` 就能回看这个过程。复测编辑工具的行数徽标、思考文本泄漏和流式增量更新，用以下组件用例核对内容，再用窗口画面核对外观。

```powershell
& $py -m pytest -q tests/widgets/test_message_card_streaming_line_stats.py tests/widgets/test_message_card_think_streaming_leak.py tests/widgets/test_stream_diff_pending_tool_gate.py
```

复查工具折叠时，还要走工具消息自己的入口。以下三个节点分别覆盖简洁模式的默认折叠、流式结束后首次出现工具，以及回收历史卡时摘录是否泄漏折叠的工具和思考内容。上面的实窗录像覆盖思考标题的位置变化；要比对工具动画的画面，在实窗用例中送入同一组工具消息并点击工具标题，再用录制脚本回放。

```powershell
& $py -m pytest -q tests/widgets/test_message_card_compact_perf.py::test_compact_tool_block_uses_collapsed_default tests/widgets/test_tool_section_split_counts.py::test_first_tool_after_finish_uses_collapsed_section tests/widgets/test_main_widget_scroll_anchor.py::test_recycled_batch_preview_respects_folded_tool_and_thought
```

### 编辑工具页脚卡顿

若滑块已经松开、正文已出现，窗口随后仍停顿，单独看编辑工具的页脚。它需要查询这轮的文件操作、读取备份和当前文件、比对行数。测试时给这些阶段分别计时，并记录线程；只测建卡耗时会漏掉稍后才发生的停顿。

```powershell
& $py -m pytest -q tests/ui/test_history_first_paint.py::test_history_edit_diff_keeps_scrollbar_interactive
```

该用例冷开 60 轮历史，末轮有一条合成编辑记录，编辑前后各 24,000 行。它先让后台计算等待，在等待期间按住真实滑块、移动两个逻辑像素、拖回并释放，再放行并核对页脚行数与工具 ID。比较实际延迟时另跑无等待门控的场景，记录从松手至目标回复完成排版的时间，以及 GUI 线程处理页脚所用的时间。

## 操作与静态截屏

在接收 `ui_app, qtbot, tmp_path` 的用例里，`ui_app["tm"]` 是顶层窗口，`ui_app["chat_window"]` 是聊天窗口。已有的 `tools.ui_driver` 由 fixture 启用。用 `tree(root, depth=2)` 找控件，再用 `find({"objectName": ...}, root)` 缩小查找范围。普通按钮可用 `click(widget)`，输入框可用 `type_text(widget, text)`。页面内点击可参考简洁折叠用例对 `viewer.focusProxy()` 发送鼠标事件。设置数值的 `scroll(widget, value)` 适合布置起点。复现拖滑块时要用 `_slider_rect` 和 `_slider_event` 走按住、移动、释放的完整路径。

```python
from tools.ui_driver import screenshot

chat = ui_app["chat_window"]
qtbot.waitUntil(lambda: not chat._loading_session and not chat._pending_lazy_cards)
png = screenshot(chat.chat_scroll_area.viewport())
assert png
(tmp_path / "viewport.png").write_bytes(png)
```

布局检查记录 `card.mapTo(viewport, QPoint()).y()`、`bar.value()`、`bar.maximum()` 和目标轮次。等待正文排版可读卡片的 `is_layout_height_settled()`。排查页面内容时可单独记录测试回复的唯一文本标记和 DOM 回调时间。Qt 控件抓图、DOM 可读、Windows 已合成画面是三个不同的时刻。出现一帧白闪、字体重叠或上个会话的内容时，查看实际窗口序列。

复现「左键按住右侧滑块，向上拖」时，先确认事件送到聊天区实际显示的 `verticalScrollBar()`。具体握点问题可运行以下节点。它以 600 轮会话为起点，鼠标按在中心下方 5 像素，拖到轨道四分之三处后保持静止。接着让屏外卡片增长 12,000 像素、收回并改变轨道高度，每一步核对屏幕坐标中的握点，允许 3 个逻辑像素的误差。发生偏移时先记鼠标全局坐标、滑块矩形、轨道高度、滚动范围与当前值，再追踪最近一次写滚动值的调用栈。

```powershell
& $py -m pytest -q tests/ui/test_history_first_paint.py::test_held_history_thumb_stays_under_pointer_on_relayout
```

## 录制、截取一帧与播放

在 Windows 交互桌面上运行。录制脚本只选一个使用 `ui_app` 的测试节点，并只采集其主窗口。需要测试解释器中有支持 `window_hwnd` 参数的 `windows-capture`。如缺失，可执行 `uv pip install --python $py windows-capture`。MP4 转码另需 PATH 上的 FFmpeg；查看原始 PNG 不依赖 FFmpeg。

```powershell
$env:QT_QPA_PLATFORM = 'windows'
$clip = Join-Path $env:TEMP ("drifox-replay-" + [guid]::NewGuid())
& $py "$skill/scripts/record_ui.py" $node --out $clip
if ($LASTEXITCODE -ne 0) { throw "UI 用例或录制失败，检查 pytest 输出和已保存的帧" }
Import-Csv "$clip/frames.csv" | Select-Object -First 5
ffmpeg -hide_banner -loglevel error -f concat -safe 0 -i "$clip/frames.ffconcat" -vf "scale=1120:760:force_original_aspect_ratio=decrease,pad=1120:760:(ow-iw)/2:(oh-ih)/2" -fps_mode vfr -c:v libx264 -pix_fmt yuv420p "$clip/replay.mp4"
if ($LASTEXITCODE -ne 0) { throw "MP4 转码失败" }
Invoke-Item "$clip/replay.mp4"
```

`frames.csv` 的 `elapsed_ms` 来自 WGC 的帧时间戳，从第一张捕获帧起算。聊天区滑块的按下、松手及当时位置另存于 `actions.csv`。用两表的 `received_ms` 找松手附近的 PNG，这一列采用同一进程的单调时钟，窗口帧的回调到达会有投递延迟。打开同名 PNG 可以放大看某一帧。MP4 沿用源帧间隔，适合交流，判读单帧文字用原始 PNG。默认请求的最小采样间隔为 33 ms；查短闪时另开一次录制，给新目录加 `--interval-ms 0`。用例通过后继续采集 300 ms，让最后一次松手后的合成帧进入录像；用 `--tail-ms 1000` 可以观察更长的动画收尾。PNG 编码、磁盘速度和系统合成都影响可取得的帧数。重放手势时重新运行同一个 pytest 节点；播放视频用于检查已经采到的画面。

要找第一次松手后收到的第一张原始截图，用同一录制目录运行下列命令。查看相邻几帧可以分辨内容是否在松手前就已出现。

```powershell
$release = Import-Csv "$clip/actions.csv" | Where-Object slider_event -eq 'release' | Select-Object -First 1
if ($null -eq $release) { throw "本次用例没有聊天滑块松手事件" }
$frame = Import-Csv "$clip/frames.csv" | Where-Object { [double]$_.received_ms -ge [double]$release.received_ms } | Select-Object -First 1
if ($null -eq $frame) { throw "松手后没有收到新帧，请查看动作前的最后一帧" }
Invoke-Item (Join-Path $clip $frame.file)
```

窗口停止变化后，相邻两次正文变化可以相隔很久。分析掉帧时只统计持续运动的区间，并给出动作起止与变化帧数。测冷打开则记录点选、首次捕获到目标文字以及最终布局三个时刻，保留静止尾段供人工核对。

如果要量化某条回复的白帧，先在 GUI 线程取正文容器相对窗口的位置，用窗口宽高归一化，再按捕获帧实际宽高裁 ROI，兼容 DPI 与窗口尺寸变化。仅从目标卡进入视口并且 ROI 可定位时计数，报告区域、采样窗口和捕获总帧数。本次长历史对照用了正文左上角最多 320 × 110 逻辑像素，逐帧核对文字；暗色、壁纸、代码高亮等场景需要重新选背景与判据。用 HWND 捕获能避免截到遮挡窗口。模态弹窗若有独立 HWND，需要明确改采那个窗口。

复查松手时的摘录交接，要把最后一张已读到目标摘录的帧、其后的每张捕获帧和第一张完整正文帧放在一起。先看整窗确认目标所在位置，再裁同一区域。滑块仍在移动时，最终坐标可能属于另一条消息；把那段纯色也计入闪白会误判。模板的灰度相关系数主要检测字形位置，要判断临时底色是否恢复，应另比背景像素或检查 DOM。下列节点在网页交接过程中归还页面，检查复用骨架中临时样式确实消失。

```powershell
& $py -m pytest -q tests/ui/test_history_first_paint.py::test_recycle_during_history_excerpt_handoff
```

## 性能对照与回归

```powershell
$env:DRIFOX_SCROLL_CAPTURE = '1'
$env:DRIFOX_UI_RENDER_BACKEND = 'hardware'
& $py -m pytest -q -s 'tests/ui/test_scroll_frame_pacing.py::test_history_scroll_frame_pacing[thumb]'
$env:DRIFOX_UI_RENDER_BACKEND = 'software'
& $py -m pytest -q -s 'tests/ui/test_scroll_frame_pacing.py::test_history_scroll_frame_pacing[thumb]'
```

每次命令启动独立进程，分别加载硬件和软件 **WebView**。上述基准在 600 轮会话按 120 Hz 投递 960 次滑块输入，记录计划投递至 GUI 线程处理的延迟和正文区域变化帧的间隔。需要测滚轮时把参数换成 `[wheel]`。录 PNG 的运行单独做，帧间隔基准只取样计算校验值。核对输出里的后端、位移、样本数、p95/p99/最大值和超过 33.4 ms 的间隔数。输入排队数据不包含物理鼠标和显示器扫描的延迟。

复测超长历史，直接选择 6,000 轮节点。它沿用 600 轮的窗口尺寸、回复格式和五趟拖动轨迹，在自己的临时数据目录启动。两个规模分进程运行，保存完整输出及退出码。以下命令在交互式 Windows 桌面运行。

```powershell
$env:QT_QPA_PLATFORM = 'windows'
$env:DRIFOX_UI_RENDER_BACKEND = 'hardware'
$env:DRIFOX_SCROLL_CAPTURE = '1'
$trace = Join-Path $env:TEMP ("drifox-thumb-" + [guid]::NewGuid() + ".log")
& $py -X faulthandler -u -m pytest -q -s 'tests/ui/test_scroll_frame_pacing.py::test_history_scroll_frame_pacing[thumb-6000]' *> $trace
$traceExit = $LASTEXITCODE
Select-String -LiteralPath $trace -Pattern '回放历史|输入排队|合成帧间隔|passed|failed|skipped|fatal exception'
if ($traceExit -ne 0) { throw "回放失败，退出码 $traceExit，完整日志 $trace" }
```

确认输出含 6,000 轮、非零位移、正文变化帧数及 pytest 的通过摘要。缺少捕获依赖或没有交互桌面时 pytest 可报告 skipped 并返回 0。只看到输入延迟或帧统计时，继续查测试退出阶段。临时计时探针应在采样后撤销方法替换、断开信号。真实窗口夹具在 QApplication 和共享 WebEngine profile 存活时执行窗口清理并派发延迟删除事件。保存完整日志后再筛选计时行，便于分辨打开时断言失败与关闭窗口期间的原生异常。

验证超长占位控件的绘制时，在近端和远端放入相同文字、配色与视口。先确认参考截图确实有文字像素，再比较两帧。还要在同一行内多次小幅上下滚动，用 WGC 核对视口上沿。Qt 的 `grab()` 会触发重绘，而桌面可能仍在平移上一次留下的像素。第二条用例等待实际 Paint 事件覆盖摘录所在区域。

```powershell
& $py -m pytest -q tests/widgets/test_history_first_paint.py::test_history_span_paints_the_same_excerpt_far_from_its_origin
& $py -m pytest -q tests/widgets/test_history_first_paint.py::test_small_scroll_repaints_clipped_preview_in_the_visible_row
```

比较修改前后时固定会话内容、窗口大小、DPI、主题、手势和是否已完成首屏排版。可用两个版本或已有功能开关，按旧、新、新、旧交错启动独立进程，冷页和池命中分别记录。对读者最有意义的结果通常是滑块到哪一轮、松手后偏移多少像素、多久能读到文字、正文出现前有没有闪过别的轮次。记录到 `docs/perf/perf-ledger.md` 时附上样本、口径、复现节点和未验证的平台或主题。

### 静置 CPU 与内存

在交互桌面的新进程打开 600 轮合成富文本历史，等末条回复的 WebView 和高度都就绪。以下用例先测空会话，打开历史后再测连续两个 6.5 秒区间。采样期间 Qt 事件循环自然等待，保持窗口可见，鼠标停在窗外。

```powershell
$env:QT_QPA_PLATFORM = 'windows'
$env:DRIFOX_UI_VISIBLE = '1'
$env:DRIFOX_UI_RENDER_BACKEND = 'hardware'
& $py -m pytest -q -s tests/ui/test_history_idle_cpu.py
```

日志中 `[idle-cpu]` 按 PID 列出主进程及其 WebEngine 子进程。每个百分比用用户态与内核态 CPU 秒数增量除以实际经过的秒数计算，一个逻辑核满载为 100%。期间新建或退出的进程单独标记。短窗口显示 0.00% 时，结合采样分辨率解读。第一段可包含启动后延迟任务；若后续区间仍有持续占用，再查对应进程。窗口对象树的活动 QTimer 周期只覆盖 Qt 子对象，网页脚本和后台线程要分别观测。做 CPU 基线时单独跑这个节点，录像与 profiler 留给另一次复现。

内存可在同一测试场景的「打开」「连续拖动」「静置回收」各调用一次 `tools.ui_driver.memory()`，分别比较 `main_private_mb`、`main_ws_mb`、`webengine_rss_mb` 与 `webengine_count`。查指定进程的曲线，传入实际 PID，例如 `& $py scripts/mem_track.py --pid 12345 --duration 30 --output "$clip/memory.json"`。不传 PID 时测量的是采样脚本自身。`scripts/measure_perf.py --scenario memory` 使用 Python 字典代理负载，衡量真实聊天内存需保留 WebEngine 子进程数据。

测「少建一张网页」的收益时，配对记录底部静置内存和短拖落点。以下独立节点使用 600 轮富文本历史，确认从磁盘冷读，静置 2.8 秒后把滑块向上拖 2 个逻辑像素。它检查新进入视口的回复在按下前已排好版、松手时仍可读。每阶段取 5 次内存采样的中位数，筛选日志中的 `[history-memory]`。跨版本比较时，单独启动这个节点，避免前一个用例留下的页面池影响基线。

```powershell
& $py -m pytest -q -s tests/ui/test_history_first_paint.py::test_short_thumb_drag_into_prebuilt_history_reply
```

长历史中轨道移动 2 像素可以跨过整轮回复。一次去掉近邻预建的实验中，空闲 WebEngine 子进程 RSS 合计从约 230 MiB 降到 163 MiB，但松手后要再等约 176 ms 才能读到排版完整的回复。比较候选实现时同时报告这两项。RSS 合计可能重复计入共享页；松手到排版检查的时间也不包含显示器扫描。需要判断这一小段等待是否在画面上可见时，用同一节点再录一次窗口。

排查快速切页和历史卡回收时，把同一页面的「显示、隐藏、进入复用池、分给新卡」分开观测。用单调时钟记录最后一次隐藏、冻结回调和再次显示的时刻，并在 Qt 线程读取 `viewer.page().lifecycleState()`。本次连续隐藏和显示 12 次才暴露出旧定时器提前触发，单次切页复现不了。查回收后的滚动边界时，先确认页面进入池，再留出至少一个几何轮询周期，记录 `_geom_poll_count` 与 `_body_geom_valid`。新卡取用后，再用实际正文高度和边界核对。继续运行这两条组件回归可检查旧回调是否跨卡生效。

```powershell
& $py -m pytest -q tests/widgets/test_wheel_delegate_intercept.py -k 'returned_page or last_hide'
```

要拆开拖动松手后的主线程开销，在同一实窗用例里只对松手到落点稳定的区间开启 cProfile。Qt 定时器、建卡、换父控件与 `show()` 的耗时都可从调用者展开。以下片段复用本手册前面的滑块事件和“目标回复已落定”判据；若关心邻域预建，可在计时区间内继续泵事件，覆盖 500 ms 空闲回收。保持各版本采样区间相同。

```python
import cProfile
import pstats

with cProfile.Profile() as profile:
    _slider_event(bar, QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton)
    qtbot.waitUntil(settled_reply_visible, timeout=10000)
    qtbot.wait(1500)

stats = pstats.Stats(profile).strip_dirs().sort_stats("cumulative")
stats.print_callees("_add_chat_widget")
stats.print_stats("_render_message_to_card|_recount_rendered_cards")
```

比较卡片插入耗时时，把总耗时和调用次数一起记下。异步排版可能让两次轨迹分别预建 7、8 张卡，可以换算每张成本。分析用例包含 profiler 开销，输入排队和合成帧间隔另跑未插桩的 WGC 基准。

若普通组件测试在 `init_shared_web_profile` 内发生 Windows 原生访问异常，检查同一 pytest 进程中是否有纯 Qt 用例在收集期设置 `QT_QPA_PLATFORM=offscreen`。`test_long_text_send_no_hang.py` 在环境变量未指定时就会这样做。和 WebEngine 组件合跑时，应在这个测试进程启动前显式设 `$env:QT_QPA_PLATFORM = 'windows'`，或让两种平台配置分别启动进程。

若断言已跑完，访问异常发生在 pytest 释放最后一组 fixture 时，再看退出顺序。可在主窗口 `cleanup()` 前保存池中 WebView 的引用，清理后看两个池的 `size()`，在 `QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)` 后用 `sip.isdeleted(viewer)` 逐张核对。池为空只说明引用已摘下。这次退出对照中，3 张隐藏页面此前仍留在池里，修复后 3 张都在 Qt 应用存活时销毁。只测布局的组件用例也要在自己的 fixture 收尾时销毁顶层滚动区，避免下一例绘制期间析构上一例的卡片。

如用例在 Windows 报原生访问异常，先独立重跑该节点并定位 **第一次 Python 断言或异常**。Qt 控件销毁期的 AV 可能遮住更早的测试桩缺失方法。纯状态逻辑用普通对象或 mock 隔离原生 I/O；必须验证真实合成和回收时用 `ui_app` 的初始化顺序，硬件和软件各起独立进程。
