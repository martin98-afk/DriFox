# 在用户插件里改造 Qt 界面

原生 UI 插件可以把自己的 `QWidget` 直接装进当前窗口，也可以临时重排已有控件。布局由内置插件 `desktop-studio` 管理，用户插件通过 `drifox_zero.sdk` 使用它。修改插件时无需编辑 `qt_frontend` 或为每种新控件在宿主增加一个槽位。

## 直接让模型做整窗插件

在普通对话中说明希望替换整个窗口、保留哪些原生控件、如何进入和退出。比如「给我做一个独立的原生 Qt 用户插件，把整个窗口改成深海驾驶舱。下潜、上浮要改变深度。保留原输入区，提供退出按钮。只创建草稿。」

随包工具 `plugin_workspace` 的 `guide` 和 `create` 都支持 `ui="desktop"`，省略 `components` 时自动选中 `ui`。制作工具在数据目录的 `plugin-drafts` 下创建清单和空 UI 目录。模型在草稿里实现原生界面和挂载逻辑。检查清单、导入和入口用 `check`。通过静态检查后仍需实际加载验证绘制、按钮、窗口缩放、原输入框和退出。创建和静态检查都不运行草稿。下面的独立聊天前端可另外在临时桌面试运行。

### 自己设计整套聊天前端

要自己设计输入框、消息气泡和会话列表时，可以直接说「做一个独立原生对话前端，自己创建所有控件，通过能力池收发真实消息，保留每个会话的草稿」。制作工具的 `guide` 和 `create` 使用 `ui="frontend"`。从空白 UI 目录起步，清单初始权限为空。用 `check` 检查草稿时也传入 `ui="frontend"`，这样会检查四个必要能力是否都已声明。参见[随包的独立前端指南](../../plugins/system-skills/skills/ui-plugin-creator/references/independent-frontend.md)。

只用 `service.desktop-studio:layout` 挂载原生根视图。插件在其中创建全部新控件，原窗口和输入区保持原位。窗口缩放时，整窗覆盖层仍在原生标题栏上方。通过 `session.command` 新建、恢复、发送和停止，`session.state` 读取历史及当前快照，`session.events` 订阅变化。默认仅列出该插件的会话。已有普通聊天记录需要另行授权，详见[前端协议](frontend.md)。

### 用 HTML、CSS、JavaScript 做整窗前端

让模型用 `plugin_workspace` 的 `ui="web-frontend"` 创建草稿。工具写入清单和会话桥接，页面由内置 Servo 直接渲染。模型只需实现 `ui/index.html`，可用 Canvas 动画、SVG 图标及 DOM 消息控件，整个窗口都可以重新排布。默认只打开插件自己的会话。需要接续原桌面对话时，在清单里另行声明 `session.active`。参见[Web 前端页面接口与示例](../../plugins/system-skills/skills/ui-plugin-creator/references/web-frontend.md)。

生成过程中，页面收到包含当前流式正文的快照。模板在每条助手正文元素上渲染 Markdown，支持标题、引用、嵌套列表、任务列表、表格、链接、脚注、删除线、可复制的语法高亮代码和本地 KaTeX 公式。外部图片按点击加载，原始 HTML 按文本处理。页面把 `data-role` 放在正文上即可，不必另写解析器。

工具步骤依据调用 ID 配对，按提问分组。文件、搜索、命令、待办和编辑有专属视图，其他工具显示通用摘要。编辑卡优先展示工具返回的差异，也能从请求的修改前后文本生成“请求差异”。请求差异不代表写入已生效。被拒绝的调用标记为“已拒绝”。通用预览限 500 字符，专属输出限 16000 字符，差异限 30000 字符。展示数据不写回历史。

默认由宿主在页面上方打开独立的本地 Servo 确认页。希望完全自绘时，在清单申请 `session.approval`，让插件在网页顶层实现 `window.renderDecision(request)`，用 `drifox.respond(request, decision, text)` 提交。参数为 null 时关闭确认页。页面未实现渲染或者抛出异常时继续使用默认确认页。桌面会话只处理已交给人工的请求，沿用原窗口的决定和收尾逻辑。插件会话在发送时声明 `permission` 和 `question`，经能力池提交。会话、请求和工具调用 ID 都需要匹配，用户可以允许一次或拒绝并填写原因。退出前端本身不会停止后台任务。

既有 Qt 和未接入网页交互的插件仍按原协议运行。旧 Web 草稿可用新版工具另建草稿，保留其新生成的桥接文件，迁移自己的 `ui/index.html`、可选设计参数和所需清单声明后重新试运行。不要覆盖已有插件目录或把个人会话权限加给不需要的插件。

验证时沿用下方的临时桌面、截图、多方案比较和回滚流程。工具检查网页消息是否被裁切、按钮是否被挡住，用 Qt 事件经过 Servo 实际点击并输入，支持通过元素 ID 指定交互步骤。比如点一次投喂按钮再检查浮游光点计数。模型回环验证可以在不访问个人会话的环境里反复运行。正式发布前还应验证目标模型与实际桌面体验。

### 自制整套桌面

同一套桌面操作可供 Qt 和 Web 插件使用。Qt 在清单中声明所需能力，同时给 `register_chat_frontend` 传 `features=("config.read", "ui.panels")` 等对应名称。Web 模板从自己的清单获取这些名称。程序只在授权后建立连接。用 `api.desktop("describe")` 或 `await drifox.call("describe")` 查看此实例支持的操作，区分动作名与清单里的能力名。

| 用户界面 | 清单追加的能力 | 前端如何实现 |
| --- | --- | --- |
| 自绘设置表单 | `config.read`、可选 `config.write` | `settings.list` 提供已公开的标量、类型对应的值、候选、范围和重启标记。调用 `settings.set` 带 key、原值 expected 和新值 value，遇到冲突重新读取 |
| 插件配置 | `plugin.preferences` | `preferences.list` 带 plugin，`preferences.set` 再带 key、expected、value。只提供公开表单中的可编辑字段，不转发密码框、环境变量字段和隐藏字段 |
| 会话列表与检索 | `session.library`、`session.history`、`session.history.write` | 分别用于接续普通历史、按内容检索和管理。可使用 `session.history.search_content`、`session.history.write.rename`、`session.history.write.set_pinned`、`session.history.write.move_to_project`、`session.history.write.archive`、`session.history.write.restore` |
| 侧栏与插件管理 | `plugin.entries`、`plugin.read`、可选 `plugin.enable` | `plugin.entries.entries` 列实际入口，`plugin.entries.activate` 带 kind、key。已装清单用 `plugins.list`。安装数、入口数、可嵌入面板数可能不同 |
| 原生设置或插件内容 | `ui.panels` | `panels.list` 列出内置设置页、设置扩展、浮动卡片、窗口、工作区和工作台。按实际返回的 id 选用，支持提供新实例的工厂 |
| 项目、模型和运行状态 | 按需申请 `project.read`、`project.write`、`model.set`、`conversation.activity`、`team.read` 或 `team.session` | `options` 给出对话选项，`project.read.list`、`conversation.activity.states`、`teams` 分别读取项目、活动与团队。Qt 构造时另传 `teams=True` 以启用团队列表 |

在 Web 页中自行设计设置导航，挂载当前选定的视图。宽高由页面提供，切换页时可在同一容器重新调用 mount。关闭按钮放在容器外，关闭时调用 unmount。只需聊天的前端可以不申请面板能力。

```html
<div id="dock" style="height:75vh"></div>
<script>
window.addEventListener("drifox-ready", async () => {
  const pages = await drifox.call("panels.list");
  const page = pages.find(p => p.id === "settings:provider");
  if (page) await drifox.mount(document.getElementById("dock"), page.id);
});
</script>
```

Qt 对应写法为 `layout.addWidget(api.panel("settings:provider", self))`。面板在前端容器里新建，不搬走正在使用的原控件。没有内容工厂的命令入口用 activate。嵌入的 Qt 控件叠在网页之上，不能用 CSS 修改其内部。涉及服务商凭据、安全策略和平台操作的专用设置仍可使用原生页。

想自己处理所有输入、消息和导航，可在页面脚本中设置 `window.drifoxManual = true`，定义 `window.renderChat(state)`，随后自行调用会话操作。无需固定按钮、文本框或气泡。要增加业务操作，在插件自己的 `ui/actions.py` 中实现 `register_actions(api)`，返回名字到函数的映射。页面用 `drifox.call("custom.名称", 参数对象)` 调用，返回值须可 JSON 序列化。跨插件操作仍使用已声明的能力池服务。

### 让模型自己试运行和修复

1. 用 `plugin_workspace(action="describe", query="session.command")` 查阅真实契约，用 `guide` 和 `create` 创建 `ui="frontend"` 草稿。实现清单及 `ui/__init__.py`。可通过 SDK 注册开关，`MyView(parent, api)` 自行创建所有控件。

   ```python
   from drifox_zero.sdk import pool_for, register_chat_frontend

   def register_ui(registry):
       register_chat_frontend(registry, pool_for(surface="ui"), "my-deck", "deck", MyView)
   ```

2. 在根视图中用 `api.command`、`api.state` 和 `api.events` 操作会话，退出按钮连接 `api.exit`。只有用户明确要接续当前桌面对话，才声明 `session.active` 并传入 `attach=True`。插件注册时不挂载。输入 `/deck` 进入或退出。
3. 对可信草稿调用 `plugin_workspace(action="trial", name="my-deck", ui="frontend", image=True)`。工具在临时数据目录启动离屏 DriFox，按开关命令挂载，点击发送，经真实会话链路取得本机回环回复，检查两种窗口尺寸下的气泡、会话新建与退出。没有模型凭据和个人会话的副本。进程和数据目录分开，但 Python 代码仍以本机用户身份运行。
4. 可以传 `steps=[{"action":"click","target":"boost"}]`，按唯一 objectName 测试自定义按钮。工具返回控件、可见尺寸、动画采样、完成步骤和 PNG 位置。失败时查看异常和可用的现场图，修改后重跑。没有截图的启动失败优先排查清单与导入。
5. 通过后在 `plugin-previews/<短名>/rev-*/` 保存本次源码、截图和报告。后来的失败不会覆盖已通过的版本。用 `plugin_workspace(action="restore", name="my-deck", ui="frontend")` 恢复最近通过的草稿，原稿另存。试运行和恢复都不会安装插件。正式发布前另做真实模型验收。

通过 `register_chat_frontend` 挂载的视图可提供同步方法 `frontend_healthy(self)`。每 500 毫秒检查一次，返回值须为 `True`。控件提前销毁、检查失败或能定位到该视图的 Qt 回调抛错时，工坊撤回该层，显示原窗口。用布局服务的 `health` 查询现存层数和最近故障。主线程阻塞和进程崩溃无法依靠同一事件循环恢复。

### 让模型自己看图、比较与选版

新建整套对话前端时，模型可从同一份用户插件源码尝试 2 至 4 种布局。只需在 `ui/designs.json` 中以英文短名组织设计参数。在根视图构造函数里读 `api.design_name` 和 `api.design`，自行决定控件树、绘制、配色和交互。每个参数字典的内容由插件定义。原有单案插件可以继续使用 `trial`。

```json
{
  "dawn": {"navigation": "top", "paper": "#fcf6ec"},
  "dusk": {"navigation": "right", "paper": "#111827"}
}
```

1. 获得试运行授权后，调用 `plugin_workspace(action="compare", name="my-deck", ui="frontend")`。每案使用独立数据目录和进程，最多同时运行两案。每案收发相同的随机校验消息，检查键盘输入、点击命中、正文显示、窗口缩放、连续发送、停止流式生成、新建和退出。停止测试由本地服务端确认连接中断。工具只在预览副本中执行这些动作。
2. 自动返回真实控件截图拼成的对照图。按返回的顺序逐行看，左侧 1320×870，右侧 1080×755。用 `review` 重看，传 `winner` 查看单案原图或交互结束帧。对比文字层次、对齐、视觉重心、间距、动效和操作路径。字号、实绘像素对比度估算、输入区与发送按钮间距、小按钮和相似画面是提示，视觉模型负责判断风格是否合适。纯文本模型只能依据数据和动作报告。
3. 针对自绘控件，设置唯一的 `objectName`，用 `setAccessibleDescription` 同步当前状态。比如传 `steps=[{"action":"drag","target":"radar","points":[0.2,0.3,0.8,0.7]},{"action":"contains","target":"radar","text":"已切换"}]`。坐标相对于控件尺寸，范围 0 到 1。最多 12 步，在新建频道后执行。每条候选路径都要通过同一组动作。自绘气泡还需设置 `accessibleName="frontBubble"`，无障碍正文和可见区域只能辅助判断，自绘文字是否真的完整还要看图。
4. 调用 `choose`，传入 `name`、本轮 `round_id`、候选名 `winner` 和基于实测的取舍 `reason`。只有本轮通过的候选可选。工具写入 `ui/active-design.json`，保留其余方案及版本。不要手改选择文件。已有用户插件和正式桌面不会被覆盖。

首轮先暂存通过且风险提示较少的一案。尚未明确选版时，后续修复通过原有操作且风险减少，会更新暂存版本。用 `list` 可找回待选版的草稿。明确选择后，工具不会按提示数量擅自换版。之后改动同一草稿再 `compare` 或 `trial`，工具保留上个版本的独立副本。只要有合格新案，编辑目录仍是刚试过的源码，方便继续改或补测。工具列出旧版 `previous` 供比较。出现新的严重问题，例如键盘不能聚焦、文字对比过低或发送按钮过小，会阻止选择该版本。所有候选失败时自动恢复已通过源码和选项，失败草稿留在 `plugin-previews/<短名>/rejected-*/`。若从来没有通过稿，保留草稿等模型修复。静态 `check` 只检查，不改写草稿。并行编辑或轮次过期会拒绝提交。独立预览进程支持超时终止与异常退出检测。正式运行的原生插件和宿主仍共用 Qt 进程。

### 手工验收

验证时在原窗口留一段未发送的草稿。用插件新建两个会话，分别发送不同内容，切回第一个追问，检查消息、流式正文、草稿和列表归属。退出视图要释放订阅和定时器。再次进入验证历史，确认原窗口的会话与草稿都未改变。关闭视图和卸载插件有不同的生命周期，卸载会释放该插件的后端运行环境。

## 创建一个会响应点击的悬浮按钮

在数据目录的 `plugins/my-deck/` 建立以下两个文件。源码版默认用项目下的 `.drifox/plugins/`，macOS 应用默认用 `~/Library/Application Support/Drifox/.drifox/plugins/`，其他打包版默认用 `~/.drifox/plugins/`。指定了 `DRIFOX_DATA_DIR` 时用它下面的 `plugins/`。

**`.drifox-plugin/plugin.json`**

```json
{
  "name": "my-deck",
  "type": "user",
  "version": "1.0.0",
  "api_version": 2,
  "components": {"ui": true},
  "capabilities": ["service.desktop-studio:layout"]
}
```

**`ui/__init__.py`**

```python
from PyQt5.QtWidgets import QPushButton
from drifox_zero.sdk import pool_for

LAYOUT = "service.desktop-studio:layout"


def build(parent, options):
    button = QPushButton("点我", parent)
    button.setStyleSheet("QPushButton { background: #136E73; color: white; border-radius: 12px; padding: 8px 18px; }")
    button.setMinimumWidth(96)
    button.clicked.connect(lambda: button.setText("收到！"))
    return button


def mount(ready):
    return ready[LAYOUT]("mount", [
        dict(op="add", id="hello", kind="demo", target="chat", place="float", x=28, y=54),
    ], widgets={"demo": build})


def register_ui(registry):
    pool_for(surface="ui").inject(LAYOUT, mount)
```

启用支持该服务的界面工坊。这个例子随插件加载出现。移除或停用插件时，能力池会调用 `mount` 返回的清理函数。服务尚未上线时 `inject` 会等待。需要按命令切换时，清单再声明 `ui.slots`，在 `register_ui` 中用 `registry["ui.slots"]("register", slot="command", entry_id="show", description="打开", handler=toggle)` 注册处理函数。在处理函数内调用 `stop = pool.inject(LAYOUT, mount)`，退出时调用 `stop()`。这样安装时不会改变界面。

## 把窗口改成自己的工作台

把上例中的 `mount` 换成以下函数，把 `build` 换成自己的画布工厂。上方可以是原生绘图、动画、可拖动面板或复杂子布局，下方仍是原有的输入组件。控件与宿主在同一 Qt 树中，直接接收鼠标、键盘和绘制事件。

```python
def mount(ready):
    layout = ready[LAYOUT]
    steps = [
        dict(op="add", id="deck", kind="column", target="desktop", place="cover",
             style={"background": "#EDF3FA"}),
        dict(op="add", id="canvas", kind="demo", target="deck", stretch=1),
    ]
    nodes = layout("targets", "bottomContainer")["nodes"]
    if any(n["id"] == "#bottomContainer" and n["movable"] for n in nodes):
        steps.append(dict(op="move", id="#bottomContainer", target="deck"))
    return layout("mount", steps, widgets={"demo": build})
```

为全窗布局提供一个退出按钮。紧急退出键为 **Ctrl+Alt+0**。每个窗口同一时间只有一份方案能持有覆盖层的恢复快捷键。普通插件布局独立于工坊中通过 AI 编辑、保存和撤销的内容。

| 需要做什么 | 接口与约束 |
| --- | --- |
| 查找位置 | 让 AI 使用 `qt_design` 的 `inspect`，或在插件里调用 `layout("targets", query, offset)`。每次最多 60 个节点，返回 ID、类型、父级、位置、可见性和布局信息，省略会话正文。优先使用 `desktop`、`chat`、`#对象名`，序号可能随布局改变。 |
| 增加控件 | `add` 可使用 `row`、`column`、`label`、`button`，也可在本次 `widgets` 字典中绑定自定义工厂。传入 `(parent, options)`，返回一个新建的直属非窗口 QWidget。工厂名须为合法标识符并避开内置名称。 |
| 决定位置 | `inside` 放入横排或竖排布局，支持 `index` 和 `stretch`。`before`、`after` 以已有子控件为锚点。`float` 以父控件坐标定位。`cover` 随目标缩放，支持 `top` 留白。分隔器和页栈请选其内部内容区。 |
| 移动已有控件 | `move` 需可恢复原盒布局。可移动独立按钮、标签、自己创建的控件。宿主显式标记可迁移的输入组件只能放入自己新建的容器。不可移动根窗口、会话根或形成循环。 |
| 改样式 | `style` 可设颜色、背景、字体大小、圆角、内边距、宽高、隐藏、布局间距和方向。根窗口保留恢复入口。 |
| 给工坊提供可选组件 | 在 UI 入口调用 `registry.register_ui_module("studio.my_deck", lambda: build, plugin_name="my-deck")`，AI 可用 `qt_design` 添加。需要随插件自动装卸的布局优先用上例的 `inject`。 |

## 可选事务布局：失败时保留旧控件和作用域

只需要原生布局服务、无需其它 UI 注册槽的可信用户插件，可以在清单声明
`"ui_atomic_layout": true`，`capabilities` 仅为 `["service.desktop-studio:layout"]`。
对应入口只登记一份方案，不直接注入或修改正式注册表：

```python
from PyQt5.QtWidgets import QLineEdit

def build(parent, options):
    return QLineEdit("自定义草稿", parent)

def register_ui(registry):
    registry.mount_layout([
        dict(op="add", id="dock", kind="column", target="desktop", place="cover"),
        dict(op="add", id="edit", kind="editor", target="dock"),
    ], widgets={"editor": build}, health=lambda: True)
```

已有普通入口要先停用再切换协议。事务入口不支持额外 UI 注册槽、独立 `unload_ui` 或
`ui_worker`/进程入口；资源应由控件自身管理，度量检查必须同步且无副作用。
候选模块导入、登记、布局构造和同步健康检查通过后才切换 Zero 作用域。构造阶段如需归还宿主控件，
旧布局只在同一 Qt 事件轮内暂存原实例，不调用其 `retire_live`；失败时恢复旧布局并沿用
原控件、旧作用域、信号和编辑内容，正常提交后才销毁旧实例。首次安装无旧布局时仍保留默认桌面。
依赖尚未发布的首次安装会等候服务上线。用户主动停用、撤权或退出覆盖层仍会真正清理。
成功换代不会自动迁移任意新控件的状态；保留跨版本数据应使用独立状态模型。
发布后运行中的故障仍由既有健康监控撤回，不承诺跨任意事件或外部副作用回滚。
不要在构造、登记或健康检查中主动嵌套 Qt 事件循环、启动外部任务或写盘；这不是进程隔离，
也不能撤销不受宿主管理的副作用。普通多槽 UI 插件继续使用原有注册与清理契约。

## 生命周期与边界

- 仅在 Qt 主线程使用布局服务。双方必须声明准确的服务 ID。受管插件新增权限需重新确认。进程内 Python 代码能接触原生控件，只安装可信插件。能力声明不能替代代码隔离。完整 `ui_process` 子进程无法传递活的 QWidget，可把运算留在工作进程，在宿主 UI 入口构建和绘制控件。
- 一次 `mount` 提交 1 到 128 步。某一步失败会撤销该批已登记的布局变更。 用户插件热重载时，如果已具备布局服务但候选版本在延迟 mount（例如新 QWidget 构造）阶段失败，宿主会按旧 UI 入口重新注册并恢复上一版布局；没有旧版时撤回失败候选。依赖尚未发布的等待状态不会触发回滚。插件自定义状态仍由模型管理，回滚不承诺保留已销毁的 QWidget 实例。另一个布局已占用同一控件或整窗覆盖层时会拒绝冲突。宿主无法撤销插件自己发出的网络请求、写盘等外部副作用。
- `mount` 产生的界面位置按调用它的插件（SDK `service_caller()`）登记，「插件扩展」据此显示没有独立入口的界面改造插件（如聊天区浮层、桌面覆盖）；挂载撤销或工坊关闭时自动清除。插件点击打开仍由插件自己的 UI 命令完成（例如 `command` 槽位的切换命令）。
- 切换会话或重建前端时，工坊先归还原控件，再用新树重新执行方案。工厂可能重复调用，不要缓存已销毁的 Qt 指针。定时器设控件为父对象，必要时在控件的 `retire_live()` 中停止动画、释放资源。要跨重建保留自定义状态，请把它留在插件模型中。旧版窗口未声明输入区可移动时，示例仅覆盖界面。
- AI 可用 `qt_design` 的 `inspect` 查询当前会话布局，带返回的 `revision` 调用 `apply`、`undo`、`redo`、`clear`。版本号在桌面进程内跨工坊换代保持单调唯一，切换活动窗口或重新装载后旧版本不得继续操作。只有显式 `save` 才持久化当前方案。工具接收结构化操作，无法执行任意 Python 工厂。 桌面执行进程分离后，工具只使用其入口显式获准的 `service.qt_frontend:studio_edit`，由宿主核对实际执行器、当前活动会话以及工坊当前 UI 服务的授权。工坊热安装后无需重启工作进程；卸载或撤权即拒绝新请求。子智能体、其它插件与非活动会话不能借此端口编辑桌面。该端口不是通用 UI 远程调用入口。

可运行 `pytest -m ui tests/ui/test_zero_live_studio.py` 在隔离副本验证安装、重建、错误版本和卸载。参见[能力池服务](capabilities.md#plugin-services)与[前端源码热更新](drifox-zero.md#在原窗口里改-qt)。
