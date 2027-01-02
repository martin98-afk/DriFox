# 历史与插件页滚轮

历史主列表使用 HistoryPage → WebView → ServoView → DOM 虚拟列表，未经过原生 Qt 滚动区。
插件 WebView 在鼠标纵向整格时预告一次，仍然派发一次原生 wheel，由 DOM 选择实际滚动容器。
仅对可取消、页面未接管的默认滚动分帧。触控板、细分角度和系统惯性保留原路径。
无宿主支持、页面脚本未就绪或关闭动效时沿用原事件。

用 `python -m pytest -s tests/perf/test_web_notch_motion.py` 回放历史页、嵌套 Web 列表和整页文档。
输出单格与七格落点、首格和全部变化帧数、每帧相对毫秒，以及 DOM 的滚动位置和事件时间。
帧数来自 Servo framePresented 上的可见区域像素变化，不能代表显示器实际合成。

后续断言覆盖页面 preventDefault、相同数值的触控板输入、系统惯性、反向接管、减少动效、
缩放与嵌套滚动的交接。Servo 的 scrollTop 可能是小数，内层距整数上限不足 1px 时交还外层。
聊天正文仍沿用卡片自身的滚轮裁决。独立系统 ServoView 不启用插件页整格处理。

## 直接挂载的本地文档

普通文档在首次导航前调用 ServoView.enableDocumentWheel()，沿用上述脚本。
SettingsWebPage 在创建和恢复时共用同一个入口，先由 _WheelForwarder 处理外滚。
整卡内滚的能力管理、超过高度上限的设置页、吸顶表单和打开的下拉菜单才把滚轮交给 DOM。
模型选择、差异审阅和终端任务列表也采用文档策略。终端本体、图表和聊天正文保留专用路由。
远程 WebView 只启用整格预告，回弹矩形仍仅接受本地 UI 上报。

用 `python -m pytest -s tests/perf/test_capability_wheel_motion.py` 检查能力管理的工具、
技能、MCP 和设置表单。CAP_WHEEL 依次打印页名、首格和七格位置、首格和总变化帧数、
变化帧时间、DOM 轨迹、反向前后位置、回弹最大与结束位移、列表及祖先结束位置。

### 入口核对（80424f8）

| 入口 | 处理 |
| --- | --- |
| CapabilityPage 的 tools、skills、mcp 和同卡其它标签 | 共用 SettingsWebPage，能力页关闭转发，DOM 负责列表和详情。实测前三个列表及工具和技能详情 |
| SettingsWebPage 与 WebSection | 实测同一开关表单由 Qt 外滚切到 viewport 内滚。provider 编辑和超长页沿用测高决策。common、render、security、appearance、update、个人信息、上下文管线共用此路径，未逐一回放 |
| 模型选择 #list、独立审阅 #diff-scroll、终端任务中心 #grid | 分别在导航前接入，实测合成列表。旧终端宿主没有该方法时维持原处理 |
| plugin_webview 的本地与远程入口 | 同一方法按 remote 决定回弹。复测历史、嵌套和整页本地文档，未访问外网 |
| ChartViewerCard、make_terminal、CodeWebViewer | 保留图表缩放、xterm 输入、聊天卡片内外滚动仲裁。聊天中的两个 _ToolActivityScroll 保留显式 smooth_ms=0 和跟随逻辑 |
| wheel_guard / ensure_wheel_filter | 普通 QScrollArea、QListView、QTreeView 自动平滑。无纵向范围、表头和 Python 自定义 wheelEvent 不自动安装。表格和文本编辑器保留即时处理，QPlainTextEdit 用行单位。聊天区与子代理会话有显式时长 |
| 转发或忽略滚轮 | 文件树吸顶栏、插件标记、设置展开卡、设置表单、用量环和计划环、消息卡、标题栏、工作区选择器沿用原处理。插件设置两栏空白经 scroll_wheel_to 转发 |
| 自定义手势 | 文件预览的文字和图片、图片灯箱、两处边缘导航、成员托盘、工作台和团队泳道保留缩放、导航、横向滑动等语义 |

上表的原生组件按源码核对。复查构造点、继承点和 19 个 Python 滚轮重载可运行
`git grep -nE 'ServoView\(|class .*\(ServoView|def wheelEvent\(|smooth_ms=|_wheel_forwarder|set_viewport_scroll\(' -- 'plugins/**/*.py'`。
DETAIL_WHEEL 显示详情、列表、文档的落点和详情轨迹。DIRECT_WHEEL 显示各独立文档的起点与滚动轨迹。
