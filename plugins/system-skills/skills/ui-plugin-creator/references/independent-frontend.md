# 独立原生对话前端

完整前端只需要一个用户插件。界面从空白自行设计，聊天后端由能力池提供。无须查宿主源码。以下为进程内 PyQt5 契约。

## 自主设计对比

整套新界面默认主动做至少两种真正不同的设计。先在草稿 ui/designs.json 写一个简单对象，如 `{"dawn":{"side":"left","paper":"#fff6ed"},"dusk":{"side":"right","paper":"#142036"}}`，键为两个至四个不同的英文短名，值为自己设计的任意参数字典。每个参数都在界面实际使用。视图类放在 ui/ 目录内。构造时 `style = api.design` 就是当前一案的字典，`api.design_name` 是方案名。主动改变主要空间布局、信息层级、视觉风格，不能只换颜色。不要写 active-design.json。

代码完成直接调用 `plugin_workspace(action="compare",name="短名",ui="frontend")`。工具自动实际运行所有方案、点击和收发、测试宽窄窗并提供真实对照图。失败检查报错修复后重试。改坏时先前保留版会自动恢复，失败源码另存。成功后观察图片与尺寸、可读性、交互，必须调用 `choose`，同时传 name、ui="frontend"、返回的 round_id、winner（方案名）和 reason（结合具体画面与测量说明取舍）。看不到图就 read 返回的 comparison.png。可用 review(name=短名,winner=方案名) 放大看单案或交互后的画面。多方案还会做第二轮连续发送，点击停止，并向本地服务端核实断流。已试过多套，至少一套交互完整、可读性良好时，主动选优，不必把所有落选案修到完美。上下文压缩后用 list 查待选版，review 重看，再 choose。正式选版前可继续编辑通过的工作稿，追加自绘操作请直接在 compare 传 steps，让最后选出的版本也经过操作验证。choose 之后收工，勿继续编辑。单方案旧插件仍可用 trial。

## 推荐入口

下例只负责开关、挂载、订阅清理和路由，不提供任何现成聊天控件。把 my-deck 和 deck 换成实际短名、命令名。直接用这个入口，无需手写挂载逻辑。不要在加载时自动接管。

```python
from drifox_zero.sdk import pool_for, register_chat_frontend

def register_ui(registry):
    register_chat_frontend(registry, pool_for(surface="ui"), "my-deck", "deck", MyView)
```

实现 MyView(QWidget) 的 __init__(self,parent,api)，super().__init__(parent)。api.command、api.state、api.events 与下方协议同名同参；退出按钮连接 api.exit，所有界面自己设计。默认私有模式 api.current 是空字符串。仅明确要求接续桌面时向 register_chat_frontend 传 attach=True 且声明 session.active；此时 api.current 是桌面会话 ID，api.state(query="sessions") 已将它排在首位，api 会自动区分桌面和私有会话，无需自行路由。api.state(api.current)["draft"] 初始化文字。桌面发送成功看 accepted，停止带上同一快照的 request_id。可选实现 frontend_healthy(self) 同步返回 True，否则自动撤回。自动重建时不要缓存已销毁的 UI。

## 清单与生命周期

- 用 plugin_workspace 的 create，ui="frontend" 创建清单和空 ui 目录。清单 .drifox-plugin/plugin.json 的 name 与目录同名，type 为 user，api_version 为整数 2，components 为 {"ui":true}。常规独立模式声明五项 capabilities，分别为 ui.slots、service.desktop-studio:layout、session.command、session.state、session.events。仅依赖 PyQt5、标准库和 drifox_zero.sdk。插件内用相对导入。
- 在 ui/__init__.py 使用上方 SDK 入口。命令名不含斜线。输入框、按钮、消息气泡、会话列表都由插件自己创建。禁止移动原控件、查找宿主窗口、直接访问后端、网络、配置或存储。退出使用 api.exit()，视图可实现 retire_live(self) 停定时器，不要从清理函数递归退出。
- register_chat_frontend 自动从能力池取得已声明的服务，执行 inject 和 mount。不要再包一层。已有自行使用 pool.inject 的插件可以继续用原有方式。

## 会话协议

开发前先用 plugin_workspace(action="describe",query="session.command") 查看各操作的真实示例。也可按其他能力 ID 或中文关键词搜索。

下列 command、state、events 对应 api.command、api.state、api.events， 分别是 ready 中三个 session 能力的值，必须在 Qt 主线程调用。仅本插件自己的会话可见，无需 session.library。全部会话共用一套后端，界面只保留按会话 ID 索引的草稿和视图状态。

- state(query="sessions") 返回已保存会话字典列表，每项有 session_id、title 等。新建未落库的也要保留在界面列表中。首次进入可打开最近的，没历史则新建。
- command("open", title=标题) 新建，command("open", session_id=sid) 恢复，均返回含 session_id 的字典。命令首参名称为 action，不能写成 op。后续命令的 session_id 必须用关键字，使用客户端默认模型，禁止硬编码模型或密钥。
- 选中会话后先 open，再 unsubscribe = events(sid, callback)，callback(event) 只收一个字典。随后读取 state(sid)。切换或关闭前调用 unsubscribe()。事件可密集到达，用单次 QTimer 合并刷新，防止过期事件串到其他会话。切换、退出无需 stop 或 close 后端会话。
- state(sid) 返回快照字典。messages 是历史消息列表，只渲染 role 为 user 和 assistant 的非空 content，支持字符串或文本块列表。stream 是字典，stream.text 为生成中的累计正文。running、queued 表示正在运行或排队，busy 包括保存。以快照为准，流结束后去重。不要显示思考过程、工具输出和系统消息。用 Qt.PlainText 展示任意输入和输出，支持换行与滚动。
- command("send", session_id=sid, text=正文) 返回含 request_id 的回执，正文稍后通过事件和快照到达。成功提交再清空输入，失败显示错误并保留草稿，防止重复提交。command("stop", session_id=sid) 请求停止，返回含 accepted 的字典。不要自动批准工具。不要在界面线程阻塞等待。
- QPainter.drawLine 的四个坐标用整数，浮点坐标用两个 QPointF。布局自适应。不要在 paintEvent 建控件或启动定时器。完成后务必执行下面的试运行，check 只做静态检查。

## 可选接管正在聊天的原会话

用户明确要接续当前桌面对话，才多声明 session.active，并将上例最后一行改为 register_chat_frontend(registry, pool_for(surface="ui"), "my-deck", "deck", MyView, attach=True)。接口保持 api.command/api.state/api.events，不要另写 active 路由。首次进入选中 api.current，文字来自 api.state(api.current)["draft"]。原窗口附件与原草稿默认保留。需要明确同步草稿时用 api.command("draft",session_id=api.current,text=新文本,expected=已读原草稿)，冲突保留两份。未接入自绘审批时，当前会话出现需要用户处理的提问、授权会自动交还原窗口。需要用户选择新附件时，在用户点击后调用 api.command("send",session_id=api.current,text=正文,with_attachments=True)，取消选择不发送，不能复用隐藏的原窗口附件。退出、切换时不终止正在运行的请求。

需要浏览用户历史才声明 session.library 并传 history=True，在打开前接入，api.state(query="sessions") 返回可选会话。需要团队概况才声明 team.read 并传 teams=True，用 api.state(query="teams") 只读运行中的团队 run_id 和 label。都默认关闭。私人会话需要交互工具时，在 send 传 features=["question","permission"]，自行展示并转交用户的回答或审批，具体字段查 describe(session.command)，不可自动批准。

## 自主运行和修复

- 需要运行时只注册一个开关命令。唯一可编辑多行框用 QPlainTextEdit。发送、新建、停止、退出分别为始终可见的按钮，setObjectName 分别为 frontSend、frontNew、frontStop、frontExit。气泡正文用独立的可选择纯文本 QLabel，让 Qt 布局按可用宽度自动计算换行和高度。不要按字符数估算高度或重写 heightForWidth。滚动区域上方的动画和装饰不能挡住按钮。界面适应 1080×755 和 1320×870。
- 获得试运行授权后，调用 plugin_workspace(action="trial",name="草稿短名",ui="frontend")。真实离屏 DriFox 进程会加载草稿副本、点击发送，通过会话后端取得本地回环流式消息、检查气泡、缩放、新建、退出，返回元素信息和截图位置。长正文宽度建议至少 240px。animation_samples_changed 是间隔 360ms 的画面变化采样点数，0 表示未见运动，若需要动画请检查画布是否被背景遮挡。试运行不使用用户数据和外部模型，不等于真实模型验收。
- 可传 image=true 让视觉模型看 PNG。也可在 trial 传 steps=[{"action":"click","target":"playButton"},{"action":"contains","target":"tip","text":"已启动"}] 验证自创功能。动作在新建会话后执行，target 是草稿内唯一可见 objectName，支持 click、drag、type、enter、contains 共 12 步以内。click 可给 points=[x,y]，drag 给 points=[x,y,to_x,to_y]，相对坐标 0..1。自绘控件用 setAccessibleDescription 暴露实际状态，contains 断言操作结果。自绘气泡用 setAccessibleName("frontBubble") 和 setAccessibleDescription(真实正文)，也支持独立只读 QTextEdit。自绘按钮仍用上述 objectName。
- 有失败截图时查看 failure.png 和原草稿。若相同错误反复出现，先读回相关方法和完整错误，核对实际控件尺寸再改。在 Qt 布局中给滚动区分配 stretch=1，让消息列表从顶部排列，气泡允许自动换行，不要锁死高度。读取失败的步骤和异常，自己 edit 修复并重跑 trial，不能以 check 代替。必须以最后一次修改后的 trial 为准。多方案通过后必须看图调用 choose，单方案通过后停止。不要自行安装。
- 试运行成功会原子保存通过的源码、截图和报告。失败不会替换它。只有用户要求恢复才用 restore(name=草稿短名,ui="frontend")，会另外保留失败稿。


## 整窗桌面能力

需要聊天之外的功能时，将所需能力同时加入清单和 register_chat_frontend(...,features=("config.read","config.write","plugin.entries","ui.panels"))。api.desktop("describe") 返回获准的动作名。api.desktop("settings.list") 读取可编辑标量，api.desktop("settings.set",key=row["key"],expected=row["value"],value=新值) 按类型保存并返回读回值。api.desktop("plugin.entries.entries") 返回入口，api.desktop("panels.list") 返回实际可嵌入的内容，layout.addWidget(api.panel(row["id"],self)) 创建独立原生实例。插件清单和公开配置另申请 plugin.read 和 plugin.preferences，对应 plugins.list、preferences.list 和 preferences.set。

要自己画桌面对话审批，清单和 features 都加 session.approval。收到事件后读取 api.state(sid,query="pending")，有请求才显示界面。人点击后带原 session_id、request_id、call_id 调用 api.command("permission",decision="allow",...) 或 decision="deny",reason=原因。提问用 api.command("answer",answer=回答,...)。处理失败时重读，禁止自动允许。
