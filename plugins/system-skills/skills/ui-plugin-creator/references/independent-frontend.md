# 独立原生对话前端

完整前端只需要一个用户插件。界面从空白自行设计，聊天后端由能力池提供。无须查宿主源码。以下为进程内 PyQt5 契约。

## 清单和入口

- 用 plugin_workspace 的 create，ui="frontend" 创建清单和空 ui 目录。清单 .drifox-plugin/plugin.json 的 name 与目录同名，type 为 user，api_version 为整数 2，components 为 {"ui":true}。只声明四项 capabilities，分别为 service.desktop-studio:layout、session.command、session.state、session.events。仅依赖 PyQt5、标准库和 drifox_zero.sdk。插件内用相对导入。
- 在 ui/__init__.py 定义 register_ui(registry)，在其内部通过 from drifox_zero.sdk import pool_for 取得 pool_for(surface="ui")。registry.register_ui_command(命令名不含斜线, 描述, handler, owner=清单名, override_external=False)，handler 接收一个字符串参数。
- 能力池与开关状态应保存在 register_ui 作用域，供每次命令共享。打开时保存 stop = pool.inject(四个能力名组成的列表, setup)。setup(ready) 在 Qt 主线程执行，ready 是以能力名为键的字典，值均为可调用对象。用 ready["service.desktop-studio:layout"] 作为 layout。setup 返回 layout("mount", steps, widgets={"自定义种类": 工厂函数}) 的返回值作为撤回函数。
- steps 仅两条字典。先 op=add, kind=column, target=desktop, place=cover, id 自定, style.background 为不透明 #RRGGBB。再 op=add, kind 匹配 widgets 的键, target 为前一个 id, id 另取, stretch 为整数 1。widgets 的键须为 Python 标识符，可用下划线，不能含连字符。工厂接收 (parent, options)，返回以 parent 为直接父对象的新 QWidget。输入框、按钮、消息气泡、会话列表都由插件自己创建。禁止移动原控件、查找宿主窗口、直接访问后端、网络、配置或存储。
- 再次运行命令和退出按钮都调用并清空 stop。宿主支持 Ctrl+Alt+0 紧急撤回。视图 retire_live(self) 中标记失效、停定时器并退订，允许重复清理。不要从 retire_live 递归调用 stop。工厂可能重复创建，紧急撤回后再次开启先释放残留的注入句柄。可用弱引用跟踪视图。

## 会话协议

下列 command、state、events 分别是 ready 中三个 session 能力的值，必须在 Qt 主线程调用。仅本插件自己的会话可见，无需 session.library。全部会话共用一套后端，界面只保留按会话 ID 索引的草稿和视图状态。

- state(query="sessions") 返回已保存会话字典列表，每项有 session_id、title 等。新建未落库的也要保留在界面列表中。首次进入可打开最近的，没历史则新建。
- command("open", title=标题) 新建，command("open", session_id=sid) 恢复，均返回含 session_id 的字典。命令首参名称为 action，不能写成 op。后续命令的 session_id 必须用关键字，使用客户端默认模型，禁止硬编码模型或密钥。
- 选中会话后先 open，再 unsubscribe = events(sid, callback)，callback(event) 只收一个字典。随后读取 state(sid)。切换或关闭前调用 unsubscribe()。事件可密集到达，用单次 QTimer 合并刷新，防止过期事件串到其他会话。切换、退出无需 stop 或 close 后端会话。
- state(sid) 返回快照字典。messages 是历史消息列表，只渲染 role 为 user 和 assistant 的非空 content，支持字符串或文本块列表。stream 是字典，stream.text 为生成中的累计正文。running、queued 表示正在运行或排队，busy 包括保存。以快照为准，流结束后去重。不要显示思考过程、工具输出和系统消息。用 Qt.PlainText 展示任意输入和输出，支持换行与滚动。
- command("send", session_id=sid, text=正文) 返回含 request_id 的回执，正文稍后通过事件和快照到达。成功提交再清空输入，失败显示错误并保留草稿，防止重复提交。command("stop", session_id=sid) 请求停止，返回含 accepted 的字典。不要自动批准工具。不要在界面线程阻塞等待。
- QPainter.drawLine 的四个坐标用整数，浮点坐标用两个 QPointF。布局自适应。不要在 paintEvent 建控件或启动定时器。完成后用 plugin_workspace 的 check 传 ui="frontend" 检查清单权限和入口，报告命令和操作。安装与实际运行另行验证。
