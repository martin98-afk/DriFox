# 独立 Web 聊天前端

使用 plugin_workspace(action="create", ui="web-frontend", name="短名")。这是完整整窗聊天网页，Servo 在原窗口内直接渲染，由原生桥通过能力池接入真实会话。自动生成清单、ui/__init__.py 、ui/connection.js 及 ui/rich.js，命令为插件短名去掉连字符。不要修改生成的桥接文件或复制宿主代码。制作完整桌面时可按下文追加清单能力。仅明确要求接续原桌面对话时，在 capabilities 里增加 session.active。默认使用插件自己的隔离会话。

通常只写 ui/index.html（完整 HTML，内联 CSS、JS，含 </body> 结束标签）和多方案时的 ui/designs.json。所有视觉控件自己设计，使用中文。Servo 适合 Flex、SVG、Canvas 2D，避免依赖外网资源和特殊浏览器接口。不要引入外部脚本、远程 iframe 或私有桥。宿主在 body 结束前自动装配连接，不需要写 Python、QWebChannel 或主动请求数据。

## 自制完整桌面（按用户需求选用）

在草稿 .drifox-plugin/plugin.json 的 capabilities 数组保留原四项，用 edit 按下列功能追加准确的能力名。这样就完成声明，隔离试运行会装载，直接写页面。以下 JS 方法名只在页面里用，无需另查 describe 或申请工具。不要给普通聊天多申请权限。JS 在 window.addEventListener("drifox-ready",async()=>{...}) 内调用 await drifox.call("操作名",参数对象)，失败用 try/catch 报错。表单/列表由你自己设计，只渲染实际返回数据，不写假数据。独立抽屉默认关闭，打开不遮住停止和退出。
- 设置页追加 config.read 和 config.write。const rows=await drifox.call("settings.list") 返回数组 [{key,title,group,value,options,range,default,restart}]。例如 ui_compact_tool_area 是布尔项。用户点击保存时 await drifox.call("settings.set",{key:row.key,expected:row.value,value:新值})，再读列表确认。
- 插件展示追加 plugin.entries，await drifox.call("plugin.entries.entries") 返回 [{kind,key,title,plugin_name,card_id,group,pinned}]，点击可调 plugin.entries.activate，参数 {kind,key}。另加 plugin.read 可用 plugins.list 读取全部已装插件 [{name,title,enabled,version,system,description}]。要把现有插件真的嵌入自制页面，追加 ui.panels，await drifox.call("panels.list") 返回 [{id,title,kind,plugin,group,key}]，调用 await drifox.mount(可见的DOM容器,行.id)，关闭时 await drifox.unmount(原容器)。也支持 settings:provider 等九个内置设置页。容器应可见且有宽高，关闭按钮放在它外面。
- 历史会话选择追加 session.library，原有 state.sessions 和 data-session 按钮自动支持历史。需要搜索与置顶再加 session.history、session.history.write，操作 session.history.search_content 传 {query}，session.history.write.set_pinned 传 {session_id,pinned}。drifox.call("sessions") 刷新列表。模型项目数据 await drifox.call("options")。drifox.call("describe") 列可用操作。
- 如需自绘审批，在 capabilities 增加 session.approval 并在 index.html 脚本顶层写 window.renderDecision = function(r){...}。r 为 null 关闭面板，否则展示 r.name、r.arguments（对象）、r.proposal（有值时为请求差异）、r.type、r.session_id。用户点击才调用 await drifox.respond(r,"allow") 或 await drifox.respond(r,"deny",原因)，若 r.type==="question_requested" 展示 r.questions 或 r.question 并用 await drifox.respond(r,"answer",回答)。用 textContent 放外部数据。不要自动批准。未接入则默认原位确认。
- 选用 plugin.preferences 后 preferences.list 传 {plugin} 读取插件可见字段。preferences.set 传 {plugin,key,expected,value}。隐藏字段、凭据、环境变量配置在原生面板中处理。
- 选用 team.read 后 drifox.call("teams") 返回团队。window 监听 drifox-event 可看事件标识，实际聊天以 renderChat 为准。

## 完全自行管理交互（可选）

在页面脚本中声明 window.drifoxManual=true 并定义 window.renderChat(state)。此模式不绑定默认 DOM 元素、快捷键、富文本或工具卡。state.id 是当前会话，state.requestId 是当前请求。自己处理草稿、并发状态、错误和退出。通过 drifox.call 调用以下操作。
- sessions 读取列表。session.open 传 {session_id} 切换，传空对象新建。session.snapshot 读当前快照。
- session.send 传 {session_id:state.id,text}，session.stop 传 {session_id:state.id,request_id:state.requestId}，session.draft 传 {session_id:state.id,expected,text} 同步桌面草稿。私有会话可用 session.configure 传 {session_id:state.id,agent,model}。exit 退出视图。
- 需要自己写 Python 功能时，可另建 ui/actions.py，定义 register_actions(api) 返回 {"greet":lambda name:"你好"+name}，用 await drifox.call("custom.greet",{name:"世界"})。函数只接受命名参数并返回可 JSON 序列化的数据，跨插件操作使用已授权的公开能力。

以下 HTML 约定适用于默认绑定模式。自动试运行针对标准聊天控件定位，完全自定义交互需单独验证，或保留相应的测试定位标识和行为。

## HTML 接口

- 需要一个 textarea#frontInput，四个 button，分别为 #frontNew、#frontSend、#frontStop、#frontExit。保持可见并能点击。会话列表用任意带 data-session 属性的按钮，属性值为会话 id。
- 上述按钮、切换会话、草稿、发送、停止、Enter 发送与 Shift+Enter 换行已接好，不要自己重复绑定。不能重建输入框，不要改输入值。自创功能可自由加 JS、Canvas 等。
- 必须定义 window.renderChat = function(state){...}。初次、切换、收发和流式更新自动触发。state 包含 id、sessions（每项有 id 和 title）、messages（每项有 role 和 text，已合并生成中的正文）、running、design（当前方案字典）、designName。对话、标题统一使用 textContent，不能直接拼进 innerHTML。自绘动画只初始化一次，状态刷新不能重置动画和自定义交互。
- state.tools 按发起顺序列出工具步骤。turn 是从 0 开始的用户提问序号，name 为工具名，arguments 和 result 是预览，status 分为 pending、returned、error、denied。桥接会在提问后加工具专属卡片，展示文件、编辑差异、命令、搜索和待办。要自定义时实现 window.renderTools(state)，使用 textContent 渲染，不能将工具内容直接当 HTML 执行。工具执行、审批仍由客户端负责。
- 每条消息的正文元素绑定 data-role="user" 或 data-role="assistant"，一条消息一个元素，只放在正文上，不要同时标记外层容器。文字可读、可选择、白空格和换行正常，消息区可以滚动。整个 Flex 链上的可伸缩父节点都设 min-height:0 和 min-width:0。会话栏和聊天区横向并排时，容器用 flex-direction:row。输入区用 flex-shrink:0，长回复必须在消息区内部滚动，不能把停止按钮推到窗口外。避免固定高度，宽屏 1320×870 和窄屏 1080×755 都要完整显示首轮问题和长回答。
- 建议在 ui/designs.json 写两种布局参数，如 {"north":{"dock":"top"},"south":{"dock":"left"}}，用 state.design 和 state.designName 切换视觉布局。不要写 active-design.json。

## 富文本和交互

保持 data-role 元素可伸缩，内容会在 renderChat 之后自动排版。助手回复内置 Markdown、表格、可复制的语法高亮代码块、公式、任务清单、脚注。不要再加载其他解析器。预留可滚动的正文区域，保证长回答、展开工具卡时输入区仍可见。审批和提问默认在网页上原位展示。自绘方式见上文。

## 自主验证

取得试运行授权后，调用 plugin_workspace(action="compare",name="短名",ui="web-frontend")。单案用 trial。工具通过真实 DriFox 和 Servo 试收发，用回环模型，不访问个人会话。可传 steps=[{"action":"click","target":"whale"},{"action":"contains","target":"tip","text":"唤醒"}] 追加交互测试，target 是元素 id 不含 #。动作在新建会话后执行，支持 click、drag、type、enter、contains、scroll。scroll 先把目标滚入视口，点击坐标 points=[x,y] 或拖动 [x,y,to_x,to_y] 为控件内 0 到 1 相对位置。

验证原生面板可追加 {"action":"panel","target":"card:plugin-hub"}，target 是 panels.list 中的面板 ID。实测可见内容至少 120 × 72 才算通过。

修复失败的地方，重新 compare。看到宽窄窗对照图后，判断文字对比、动画、交互和视觉层级，及时用 choose 选择获胜方案（参数 name、ui="web-frontend"、round_id、winner、reason）。已有可用稿时不必无限修改。用 review 可重看，指定 winner 可取单案实测图。多案后续失败自动回滚。选好后停止，不能正式安装。
