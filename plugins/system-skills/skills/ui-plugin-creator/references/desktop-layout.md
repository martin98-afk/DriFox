# 在原窗口替换整个界面

用于需要替换 DriFox 全部可见区域、保留原输入框的独立原生 UI 插件。按用户的主题自行设计画面和交互。整窗接管使用界面工坊公开的布局服务。`position="full"` 的工作台页和浮动卡片只占工作区。

1. 通过 `plugin_workspace` 的 `create`，传 `components=["ui"]` 和 `ui="desktop"`。生成的是独立草稿和空的 ui 目录。自己写 `.drifox-plugin/plugin.json` 和 `ui/__init__.py`，不改主程序。清单必需 name（与目录同名）、version、type 为 user、api_version 为整数 2、components 为 {"ui":true}，capabilities 声明 ["ui.slots", "service.desktop-studio:layout"]。只用 PyQt5、标准库和 drifox_zero.sdk。进程内 UI 代码需使用者信任。
2. 入口 `register_ui(registry)` 在 Qt 主线程调用。在入口内通过 `from drifox_zero.sdk import pool_for` 取得 `pool_for(surface="ui")`。通过 `registry["ui.slots"]("register", slot="command", entry_id="summon", description="打开布局", handler=handler, override_external=False)` 注册，handler 接收一个字符串参数。仅收到开启命令时调用 `stop = pool.inject(服务ID, setup)`。退出按钮、再次调用命令或卸载时调用并清空 stop。服务上线后 setup(ready) 被调用，它应返回布局服务给出的撤回函数。
3. 在 setup 内取 `layout = ready["service.desktop-studio:layout"]`。`layout("mount", steps, widgets={"自定义种类": 工厂函数})` 返回撤回函数。steps 是依次执行的字典列表，操作失败整批撤回。每次挂载独立，控件 id 用简短英文标识符。整窗结构有三步。
   - 添加竖排根容器。op=add，kind=column，target=desktop，place=cover，id 自定，style.background 为 #RRGGBB 不透明背景。
   - 添加自己实现的原生视图。op=add，kind 对应 widgets 字典中的键（必须是 Python 标识符，可用下划线，不能含连字符），target 为根容器 id，id 自定，stretch 为整数 1。工厂接收 (parent, options)，必须返回直接以 parent 为父对象的新 QWidget。布局和控件逻辑全部写在这个 QWidget 中。
   - 把原输入区移到根容器下方。先查 `layout("targets", "bottomContainer")["nodes"]`。若有 id 为 #bottomContainer 且 movable 为 true 的项，追加 op=move、id=#bottomContainer、target=根容器 id。使用原输入区，不复制文本，不调用私有宿主对象。未支持迁移时保留原位。
4. 实现随窗口缩放的绘制和真实交互。给用户明显的退出按钮。控件 `retire_live(self)` 可在退出、切换会话或重建前停止定时器、清空对旧视图的引用。紧急快捷键 Ctrl+Alt+0 由宿主处理，退出后要允许重新打开。工厂可能被再次调用。不要在 paintEvent 中创建控件或启动定时器。
5. 注意 Qt 的坐标重载。QPainter.drawLine 的四个坐标须为整数，浮点坐标请传两个 QPointF。退出动作先调用撤回函数，资源清理由宿主在卸载视图时调用 retire_live。不要先清空回调再尝试执行。工厂创建时记录视图是否在用，retire_live 时更新该标志。紧急退出后，下次开启先释放旧注入再建立新注入。需要检查句柄时看 snapshot() 的 status 值，active 时也有 missing 字段。模块由宿主管理，无需改动 sys.modules。
6. 用 `plugin_workspace` 的 `check` 检查，再报告草稿名、命令、交互方式。检查不会加载、安装或执行代码。无需终端、解释器、网络、主程序源码或其他插件的源码。


## 可选事务布局入口

仅使用 `service.desktop-studio:layout` 的可信纯布局插件可声明 `ui_atomic_layout: true`。
`register_ui(registry)` 改为只调用一次 `registry.mount_layout(steps, widgets=..., health=...)`，
不再自行 `pool.inject`。候选失败会保留旧 QWidget 和 Zero 作用域，而非重新构造上代；
成功提交仍销毁旧实例。不要在此入口混用其它 UI 注册槽、独立卸载回调或事件循环嵌套。
普通插件迁移前先停用。需要独立前端会话能力、多槽或进程隔离的插件沿用原协议。
