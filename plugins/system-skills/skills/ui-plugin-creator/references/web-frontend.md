# 独立 Web 聊天前端

使用 plugin_workspace(action="create", ui="web-frontend", name="短名")。这是完整整窗聊天网页，Servo 在原窗口内直接渲染，由原生桥通过能力池接入真实会话。自动生成清单、ui/__init__.py 及 ui/connection.js，命令为插件短名去掉连字符。不要修改这些文件或复制宿主代码。仅明确要求接续原桌面对话时，在 capabilities 里增加 session.active。默认使用插件自己的隔离会话。

只写 ui/index.html（完整 HTML，内联 CSS、JS，含 </body> 结束标签）和多方案时的 ui/designs.json。所有视觉控件自己设计，使用中文。Servo 适合 Flex、SVG、Canvas 2D，避免依赖外网资源和特殊浏览器接口。不要引入外部脚本、远程 iframe 或私有桥。宿主在 body 结束前自动装配连接，不需要写 Python、QWebChannel 或主动请求数据。

## HTML 接口

- 需要一个 textarea#frontInput，四个 button，分别为 #frontNew、#frontSend、#frontStop、#frontExit。保持可见并能点击。会话列表用任意带 data-session 属性的按钮，属性值为会话 id。
- 上述按钮、切换会话、草稿、发送、停止、Enter 发送与 Shift+Enter 换行已接好，不要自己重复绑定。不能重建输入框，不要改输入值。自创功能可自由加 JS、Canvas 等。
- 必须定义 window.renderChat = function(state){...}。初次、切换、收发和流式更新自动触发。state 包含 id、sessions（每项有 id 和 title）、messages（每项有 role 和 text，已合并生成中的正文）、running、design（当前方案字典）、designName。对话、标题统一使用 textContent，不能直接拼进 innerHTML。自绘动画只初始化一次，状态刷新不能重置动画和自定义交互。
- 每条消息的正文元素绑定 data-role="user" 或 data-role="assistant"，一条消息一个元素。文字可读、可选择、白空格和换行正常，消息区可以滚动。用 flex:1 和 min-height:0，避免固定高度，宽屏 1320×870 和窄屏 1080×755 都要完整显示首轮问题和长回答。
- 建议在 ui/designs.json 写两种布局参数，如 {"north":{"dock":"top"},"south":{"dock":"left"}}，用 state.design 和 state.designName 切换视觉布局。不要写 active-design.json。

## 自主验证

取得试运行授权后，调用 plugin_workspace(action="compare",name="短名",ui="web-frontend")。单案用 trial。工具通过真实 DriFox 和 Servo 试收发，用回环模型，不访问个人会话。可传 steps=[{"action":"click","target":"whale"},{"action":"contains","target":"tip","text":"唤醒"}] 追加交互测试，target 是元素 id 不含 #。动作在新建会话后执行，支持 click、drag、type、enter、contains，点击坐标 points=[x,y] 或拖动 [x,y,to_x,to_y] 为控件内 0 到 1 相对位置。

修复失败的地方，重新 compare。看到宽窄窗对照图后，判断文字对比、动画、交互和视觉层级，及时用 choose 选择获胜方案（参数 name、ui="web-frontend"、round_id、winner、reason）。已有可用稿时不必无限修改。用 review 可重看，指定 winner 可取单案实测图。多案后续失败自动回滚。选好后停止，不能正式安装。
