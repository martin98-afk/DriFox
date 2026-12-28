# UI 工作区扩展：停靠区多卡堆叠 + WorkspacePage

> DriFox UI 灵活性三层模型的顶层。条目级（[ui_slots](./plugin-architecture.md)）/ 模块级（[ui_modules](./plugin-architecture.md)）已在前两期落地，本期新增**页面级**：插件可注册完整主页面（非对话形态的 Tab 页）。

---

## 1. 三层模型终图

```
┌─────────────────────────────────────────────────────────────┐
│ 页面级（Phase G）：WorkspacePage — 插件提供完整主页面        │
│ 适用：看板 / 仪表盘 / 数据库浏览器 / 独立工具页             │
├─────────────────────────────────────────────────────────────┤
│ 模块级（Phase F）：UIModule — 插件替换某区域整体实现        │
│ 适用：自定义消息卡片 / 自定义输入区 / 自定义侧边栏           │
├─────────────────────────────────────────────────────────────┤
│ 条目级（Phase E）：SlotEntry — 插件往某区域加一个条目       │
│ 适用：floating_card / sidebar item / input button / menu     │
└─────────────────────────────────────────────────────────────┘
```

### 决策树：何时用哪一层

```
需要往侧边栏/输入区/菜单加一条？           → 条目级（register_sidebar_item 等）
需要替换某区域（消息卡片/输入区）整套实现？ → 模块级（register_ui_module）
需要提供完整的非对话主页面（看板/仪表盘）？  → 页面级（register_workspace_page）✓ 本期
```

| 场景 | 推荐层级 | 说明 |
|---|---|---|
| 加一个浮动设置卡片 | 条目级 | `register_floating_card` |
| 在侧边栏加一个图标入口 | 条目级 | `register_sidebar_item` |
| 给消息卡片加自定义按钮 | 条目级 | `register_input_button` |
| 替换整个消息渲染逻辑 | 模块级 | `register_ui_module("message_card", ...)` |
| 做一个独立的"看板"页面 | **页面级** | `register_workspace_page` |
| 做一个"数据库浏览器"主页面 | **页面级** | `register_workspace_page` |

---

## 会话与侧边栏

主窗口分为左侧导航、中间页面和右侧工作台。左栏左上角的按钮负责折叠和展开，收起后仍在原位。「对话」、插件页和已打开的全页卡片共用按钮下方的首行导航。选中页显示图标和名称，其他页显示图标。点击行尾的「更多」可以切换到任意页面。收起侧栏后，最多三个页面图标纵向排列，点击即可切换，选中页保留高亮。其余页面可通过「更多」打开。菜单内可关闭的页面右侧有 ×，可直接关闭后台页面。插件、新建对话和会话行使用相同的悬停过渡，当前会话保留较深的圆角底色。macOS 上左侧插件卡片遮住折叠按钮时，按钮会暂时让位，并在卡片移开后恢复。

按住窗口顶行的空白处或会话标题可拖动窗口，双击可在最大化与还原之间切换。在会话标题行右端的「⋯」中选择「重命名会话」可打开行内编辑框。有消息的会话在中栏顶部显示项目和可编辑的会话标题。Windows 上，工作台开关和最小化、最大化、关闭按钮沿用左栏折叠开关的主题图标与圆角悬停样式，整个按钮区域都可以点击。工作台收起时，「⋯」位于工作台开关左侧。展开工作台后，「⋯」随会话标题留在中栏右端，右栏在窗口按钮下方显示工作台页签和内容。工作台展开和收起时，消息都可以滚过会话标题，在渐变下方透出。左右拖动左侧分隔条时，左栏页签随可用宽度切换图标和文字，会话标题和渐变同步贴合中栏边缘。

插件沿用 `register_titlebar_tab` 或 `primary_entry.kind="titlebar"` 注册入口。页签优先采用入口的 `icon_path`，缺省时使用插件清单中的当前主题图标。

Windows 上，内置左侧卡片的标题行可按住拖动主窗口，双击切换最大化和还原。标题栏按钮仍支持单击，拖动超过系统阈值时会取消按钮点击。

展开侧栏后，点击「新建对话」旁的放大镜即可搜索会话，也可以从「⋯」进入。输入关键词后按 Enter 打开匹配会话，按 Esc 退出搜索。项目还没有会话时，点击「在此项目中新建会话」即可在该项目下开始对话。

左侧会话列表的折叠状态和宽度由整个窗口共享。右侧工作台按会话记住展开状态、选中的页签以及手动拖出的宽度。新会话使用标准宽度，窗口暂时变窄不会改写记忆。新会话沿用最近一次手动开关工作台的偏好，首次使用默认收起。

输入框会根据可用宽度和字号切换长短提示，放宽窗口后恢复完整提示。给团队成员发消息时，输入框固定显示收件人，长名称只在显示时省略中间部分。

首次发送时如果还没有配置供应商，点击提示中的「添加供应商」即可打开模板页。如果已有供应商但尚未选定模型，点击「选择模型」即可查找模型。支持用空格分隔供应商名和模型名进行组合搜索。返回聊天后会保留草稿和附件，确认后再手动发送。

欢迎页可选「稍后设置」。选择「添加供应商」后，可以按账号登录、API Key 或编程套餐筛选现有模板。没有匹配项时，点「在全部模板中搜索」保留原关键词。系统设置可用 ↑、↓ 浏览搜索结果，按回车才会切换页面。搜索「自动归档」「对话字体」「文件黑名单」等具体设置时，会自动展开分组，滚动到目标行并短暂高亮。独立供应商卡片支持 Tab 聚焦和回车、空格确认，按住鼠标移出卡片再松开可取消。

输入框的模型选择器旁有上下文用量入口。无进度时显示 ⓘ，有用量后显示进度环。悬停或点击可看详情，也可以用 Tab 聚焦后按回车或空格打开，Esc 收起。

欢迎页「更新」加载失败时，可直接点「重新加载」。过期的版本说明在重试期间仍可阅读，输入草稿会保留。

工作台「分享记录」支持用空格组合标题、项目名、日期和格式，按 Esc 清空搜索并返回原位置。筛选时隐藏「清空全部记录」。删除前会核对确认时的记录，如果目标已变化，请刷新后重试。删除记录会保留本地文件，已分享的链接需另行撤销。

工作台开始页与「插件扩展」都可以用空格分隔关键词，组合搜索插件名称和插件 ID，顺序不限。开始页上所有插件都被隐藏时，点击「选择要显示的插件」即可逐个恢复。

工作台开始页默认显示搜索框和插件网格。点击空搜索框或按 Ctrl / Cmd + K，搜索下拉框会推荐最近访问的网页和最近使用的插件，每组最多三项。点击条目可以直接打开，也可以用 ↑、↓ 和回车选择。输入内容后切换为搜索结果，清空输入后恢复推荐。按 Esc、点击外部或焦点移出输入框都会收起下拉框。网页来自内置浏览器的普通 HTTP(S) 历史，清空浏览历史后再次进入开始页就会移除网页推荐。插件使用顺序仅保存在本机，不改变「管理」中的排序。已隐藏和已卸载的插件不参与推荐。

关闭当前工作台页签会优先回到打开它的页签，拖动排序不会改变这个关系。通过「＋」打开开始页后再进入网页或插件，关闭后也会返回原页。若来源已关闭，会沿用它的上一级来源，没有可用来源时再选相邻页。关闭后台页签不会改动当前选择。插件使用 `window.workbench` 的 `open_tab` 异步打开新页时，可通过 `opener_tab_id` 传入本插件的来源页签 ID。

悬停右上角工作台按钮会在按钮下方显示圆角预览卡，高度随窗口收缩，最高 520 像素，点击即可在当前会话展开，再次点击即可收起。切换会话会结束预览。窗口过窄时工作台暂时让出空间，放宽后按当前会话的选择恢复。

在用户消息上点击「撤销到这里」，若该轮及之后有文件改动，右侧会打开「撤销更改」。点击文件名可预览从当前内容到还原后的差异，勾选决定要还原的文件。同一文件的多次编辑合并为一项。点击「还原所选并撤销」确认，也可以点「只撤销消息」保留全部文件。关闭页签或点击「取消」会放弃这次选择。

### 制作和修改 UI 插件

打开「插件扩展」，点「创建插件」，用一句话说出想法。回车或点「开始制作」直接发送这条需求，Shift + Enter 换行。聊天框已有的文字和附件会保留。想先检查提示可以点「放入对话」，技术说明作为可移除的引用附上。「•••」可以清空想法或创建工具、命令等其他类型的插件。

默认「一起做」。需求不明确时 AI 会先问一个关键问题，明确后先交付可以操作的版本。试用期间可以直接输入意见。选择「交给 AI」时面板在提交后收起。默认自动选位，也可以手选左侧栏、工作台、下方、聊天区、输入框上方或独立窗口。已有用户插件可以右键选择「让 AI 修改」，或在创作框右上角选「修改已有插件」，默认保持原位。

修改已安装的插件时，悬停卡片点「标注」，或直接从安装完成页点「标注修改」。可在试改副本上点选多个元素，写好后一次发送。返回列表再进同一页面会优先继续已有副本，正式版已变化时会从最新安装版重新复制。预览有变化后才可点「更新」，确认后才替换正式版。这个入口适用于通过宿主检查、提供可试用页面的用户级纯 UI 插件。

灵感位只运行试制工作副本。从草稿列表或插件列表点作品可直接试用。点「返回」会回到刚才的列表，再进来可以继续操作当前实例。切走时收到的新版本会在你回到试用页时加载。页面和试选项尚未写完时会显示「正在制作」。加载或绘制失败时会显示相应位置。可直接点「让 AI 修复」附上错误，也可自行重试。

**实时预览**。首次提交并打开试用，或主动点「试用工作副本」后，保存 Python、JS、CSS 和其他资源会自动刷新。连续保存会合并，写回相同内容时保留当前界面。加载出错时会显示位置，修好保存后自动重试。切走时暂停，回来后再同步。实时编辑只占用当前预览，提交、收藏或确认安装时才保存版本。预览变化会取消尚未完成的安装确认。

预览底部可以直接写意见，回车发送。要指明改哪里，点「标注」并悬停查看高亮，单击元素就能在旁边批注。按回车或点下一处会保存当前意见。点编号可修改或删除，按 Esc 或右键取消当前编辑，再按一次结束标注。点「完成」可继续试玩，已写的意见会保留。点「发送」会把各处标注和下方的补充意见一起交给 AI，每次最多 16 处。发送失败可以重试。

Qt 标注记录控件类型、层级、同级序号、对象名和范围，可区分同名按钮。Web 标注记录网页元素的选择器和范围。混合页面可同时标注 Qt 控件和内嵌网页里的元素。每处网页标注还会记录所在视图，即使两个网页有同名按钮，也能分别定位。定位可能包含按钮标题或输入提示，不提取表单值，不附带截图。画布中的图案没有独立元素时，可以拖动框选，或按住 Alt（Mac 上的 Option）点选位置。标注模式下的点击不会触发插件按钮。

预览右上角可以直接重载、点星标或打开更多调整。选中喜欢的版本后，下次修改会告诉 AI 参考这一版。

等待时可以继续玩。支持试选的作品可直接切换效果，确认安装时保留最终选择。支持导出和恢复进度的作品可以跨版本接着玩，试玩数据不随安装带入正式插件。最多保留最近三个作品的活跃控件，更早的从工作副本重新加载。

点试用页右上角的「安装」或「更新」，在标题栏下核对位置、试选效果和声明能力。原位点「确认安装」或「确认更新」才会将试用过的代码放入正式用户目录并热加载。旁边的「取消」会回到试用，保留未发送的标注。确认前若源码或原插件已改变，须重新核对。更新时旧目录留作备份，正式注册失败时尝试恢复原目录。安装成功后，卡片或独立窗口可点「立即打开」。

**试用边界**。目前面向纯 UI 插件的卡片、窗口、工作台或工作区页面。试用使用独立模块名和临时登记表，常规 SDK 能力池关闭，不向正式列表注册命令和入口。需要正式宿主能力的操作要在安装后验证。安装版对新内容先在临时数据目录和单独进程检查加载与原生首帧，超时 12 秒停止。检查通过后才在主进程加载相同内容。构造和首次绘制可能会执行两次，应避免副作用。交互阶段仍使用主进程，目录隔离不能限制 Python 的文件、网络或进程操作，只试用可信代码。

### 继续制作和找回草稿

重载「插件扩展」或重启后，灵感位会列出之前的工作副本。打开记录可以继续制作或试用，旧代码不会自动执行。旧版里只留下工作文件的作品会标为未提交。在搜索框旁点「草稿」可以继续、改名或删除；点旁边的「回收站」进入独立列表恢复或彻底删除。删除后页面顶部会出现「撤销」提示可立刻撤销。回收站保留工作副本和版本，直到确认彻底删除。删除或改名不会修改已安装插件。

工作副本位于应用数据目录下的 `plugin-studio/<任务标识>/work/<插件名>/`。相邻的 record.json 保存需求摘要、制作进度、显式选择和版本记录，versions 保留试用快照。实现 export_studio_state 和 restore_studio_state 的作品可以跨插件重载恢复少量 JSON 状态。重启恢复仅支持 play.json 中保存的数值、布尔字段及最多两层的短数值列表，文本和部分敏感字段会排除。请只导出非敏感的互动进度。未导出状态的插件重新创建时会从初始界面开始。

安装版的灵感位会提供 API.md。简单原生插件可以先将完整首版写入 work/first.py，宿主收到首行元数据和末尾的 # play 标记后生成工作副本，后续只修改工作副本。AI 通过 work/request.json 请求生成、进度更新与试用。reply.json 表示收件，result.json 记录实际加载结果和用户点选的效果。具体步骤见 [制作和试用](../../plugins/system-skills/skills/ui-plugin-creator/references/create-and-preview.md)。

### 制作其他类型的插件

在对话里使用 `/plugin-creator` 描述需求。内置 plugin_workspace 工具能查询随包的组件说明、创建和列出独立草稿并静态检查。草稿在应用数据目录的 `plugin-drafts/<插件名>/`，与正式插件分开。制作不需要克隆 DriFox 工程或另外安装 Python。工具不会导入、启用或安装草稿。通用插件通过结构检查后仍需确认实际权限和运行效果。

### 固定和取消固定

在「插件扩展」里悬停插件，点「固定」即可在左侧常驻栏添加快捷入口。插件仍会留在原来的列表里，操作栏会一直显示到鼠标移开。在原位点「取消固定」、点插件图标右下角的蓝色图钉，或右键选择「取消固定」，就能移除快捷入口。固定和取消固定都不会打开、关闭或移动插件页面。

### 移动已打开的插件

把鼠标移到插件内容顶部，中央会浮出一条短横线。按住它拖动，半透明缩略卡会跟随指针，右上角显示当前落点。左右两侧分别是左侧栏和工作台，中间从上到下是聊天区、输入框上方和底部停靠。只有当前落点会高亮，松开即可移动。按 Esc 或在主窗口外松开可取消。也可以用 Tab 聚焦抓手，再按 ←、→、↓ 或 ↑，其中 ↑ 对应聊天区。

页面正中心顶部有一个垃圾桶落点，把抓手拖到上面松开（或聚焦抓手后按 Delete）会关闭当前页面并销毁控件实例，下次打开时重新创建。没有自带关闭按钮的插件也可以这样关闭；插件动态页签声明了关闭确认且返回取消时不销毁。

浮动卡、工作台插件页、浏览器和独立文件预览等动态页签、工作区页、独立插件窗口都支持拖动。独立窗口插件可直接从插件列表拖到目标区域，无需先打开弹窗。独立窗口的落点显示在主窗口里。工作台页拖回右侧、工作区页拖回聊天区时，会回到原来的页面宿主。

在「插件扩展」里，悬停或点击卡片下方的「位置」即可展开选项。指向选项时会预览布局，点击才会移动。也可以右键选择位置，或长按卡片直接拖到目标位置。布丁这类独立窗口能移入主窗，选择「弹出」可回到原窗口。浏览器入口每次创建新标签页，拖动入口只指定新页的位置，要移动已经打开的网页，请拖网页顶部的抓手。

侧栏项通过 `register_sidebar_item(..., card_id=...)` 绑定同一插件的卡片。可以同时传 `on_click`，单击运行自定义回调，拖动直接定位卡片。启动器通过 `metadata.launcher_command` 注册同插件命令，拖放时该命令同步创建的第一个前台工作台页签会停靠到目标位置。没有绑定页面的操作入口显示「点击执行」，拖动不会触发操作。

普通插件也能拖到「输入框上方」，与输入框下方的底部停靠区分开。普通插件沿用原实例，按会话记住是否显示。原本注册在输入框上方的插件仍按会话分别保留编辑内容。来自独立窗口的插件可拖到顶部「关闭」右侧的「独立窗口」按钮返回。独立窗口和原生输入框插件也可按 Home 返回原位。内置的 `/` 命令、`@` 文件提示和嵌在消息里的控件跟随原界面。

移动时复用当前控件和 Web 视图，不重复执行构造函数、上下文注入、`hide_card()` 或 `show_card()`。Qt 在调整父级时仍会触发显隐和尺寸事件，插件应避免在这些事件中清空未保存的内容。位置只在本次运行中生效。

## 2. 停靠区多卡堆叠（dock stacking）

当滚动条与横纵分栏的交点重叠时，拖动滑块可滚动内容。要同时调整两侧分栏的大小，请拖动交点处露出的轨道或留白。

### 声明方式

插件注册浮动卡时声明 `metadata={"stack": True}`，卡片 widget 实例化后自动打 `stackInDock` 属性：

```python
def register_ui(registry):
    registry.register_floating_card(
        "my-plugin", "file-tree", FileTreeWidget,
        container=ContainerType.LEFT,  # 仅 LEFT/RIGHT 生效
        title="文件树",
        metadata={"stack": True},      # ← 关键：声明停靠区堆叠
    )
```

未声明 `stack: True` 的卡片保持旧行为（同侧互斥单卡），零侵入。

### 行为差异

| 维度 | 旧（单卡互斥） | 新（多卡堆叠） |
|---|---|---|
| 容器数据模型 | `visible_cards[ct] = Optional[str]` | `visible_cards[ct] = List[str]` |
| 当前激活 | 隐含（唯一可见即激活） | `active_cards[ct] = Optional[str]` |
| TOP/BOTTOM 容器 | 互斥 | **零改动**（系统卡约束保留） |
| LEFT/RIGHT 容器 | 互斥 | 多卡共存 + Pivot 切换 |
| 与非堆叠卡互斥 | — | 非堆叠卡 show 进 LEFT/RIGHT 时清空可见列表回退旧行为 |

### Pivot 交互

`CardStackContainer`（`plugins/qt_frontend/widgets/cards/card_stack_container.py`）使用 plugins.qt_frontend.qt.Pivot + QStackedWidget 渲染多卡：

- 默认 order = 注册顺序
- 点击 Pivot 切换激活卡，触发 `set_active_card`（仅状态切换，无 show/hide 回调风暴）
- 空栈自动隐藏（与单卡容器折叠行为一致）
- Pivot 配色全走 `design_tokens.py Colors.*`，跟随主题切换

> ⚠️ **实验特性**：Pivot 样式尚未经过设计评审，主题色全走 Colors 体系可后期调整。

### 卸载与热重载

- 卡片 widget 销毁 → 容器自动从可见列表移除 → 栈容器同步 sync
- 插件热重载（unload → load）后已打开标签页的卡片视图按新 widget_class 重建恢复（避免"必须重开标签页"）
- TOP/BOTTOM 系统卡互斥逻辑零改动（Global Constraints 第一条）

---

## 3. WorkspacePage API

### 注册

```python
from drifox_zero.sdk import WorkspacePageInfo

def register_ui(registry):
    registry.register_workspace_page(
        plugin_name="my-plugin",
        page_id="kanban",            # 唯一 ID（同时作为命令名）
        title="看板",                 # 侧边栏入口文本
        widget_class=KanbanPage,     # 页面 widget 类
        icon_path="icons/kanban.svg", # 深色主题图标（可选）
        icon_light_path="icons/kanban-light.svg",  # 浅色主题图标（可选）
        order_hint=500,              # 排序权重（小者在前；系统 <100，插件默认 500）
        metadata={"hide_sidebar": False},  # True 时不进入侧边栏入口
    )
```

选择顶部入口时可声明 `metadata={"primary_entry": "titlebar", "hide_sidebar": True, "team_only": True}`。成员身份变化会同步更新顶部页签，宿主通过 `team_run_id` 提供团队归属，通过 `team_label` 提供展示名称。团队成员打开工作区页面时，截图等命令快捷键通过当前会话执行。[团队任务板](../../plugins/team-board/README.md)

### Widget 构造约定

```python
class KanbanPage(QWidget):
    def __init__(self, parent=None, context=None):
        super().__init__(parent)
        # context 字段：
        #   - window_id: str       当前窗口 ID（"__global__" 或具体 ID）
        #   - project_root: Path   当前项目根目录（可选）
        #   - theme: str           "dark" | "light"
        #   - services: dict       跨插件服务查找表（ctx 等价物）
```

### 生命周期

- **懒创建**：`show_page(page_id)` 首访才实例化 widget，二次访问复用
- **激活**：`WorkspacePageHost.show_page` 切 `_content_area` 当前索引
- **入口**：自动注册侧边栏入口（`group="custom"`）+ `/<plugin_name>:<page_id>` FUNCTION 命令
- **卸载清理**：`UIPluginRegistry.unload_plugin(plugin_name)` 清理注册 + `WorkspacePageHost.teardown_plugin` 销毁 widget + 移除 content_area 占位 + 注销命令

### 排序规则

`order_hint` 升序 → 同 `order_hint` 按注册顺序。例如：

```python
registry.register_workspace_page("system", "chat", "对话", ChatPage, order_hint=10)
registry.register_workspace_page("plugin-a", "kanban", "看板", KanbanPage, order_hint=500)
registry.register_workspace_page("plugin-b", "docs", "文档", DocsPage, order_hint=500)
```

输出顺序：`chat, kanban, docs`（系统在前，插件按注册序 tiebreak）。

---

## 4. 完整示例插件

`tests/plugins/e2e/workspace-demo/` 提供验收夹具（cp 到 `~/.drifox/plugins/` 手动点检）。

### 目录结构

```
workspace-demo/
├── .drifox-plugin/
│   └── plugin.json         # manifest
└── ui/
    └── __init__.py         # register_ui 入口
```

### `plugin.json`

```json
{
  "name": "workspace-demo",
  "version": "0.1.0",
  "entry": "ui"
}
```

### `ui/__init__.py`

```python
# -*- coding: utf-8 -*-
from PyQt5.QtWidgets import QLabel, QVBoxLayout, QWidget


class KanbanPage(QWidget):
    def __init__(self, parent=None, context=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        wid = context.get("window_id") if context else "?"
        lay.addWidget(QLabel(f"看板页面（window={wid}）", self))


def register_ui(registry):
    registry.register_workspace_page(
        "workspace-demo", "kanban", "看板", KanbanPage, order_hint=10, icon_path=""
    )
```

### 手动点检流程

1. `cp -r tests/plugins/e2e/workspace-demo ~/.drifox/plugins/`
2. 启动 DriFox → 侧边栏出现「看板」入口
3. 点击 → `content_area` 切到看板页
4. 命令面板输入 `/workspace-demo:kanban` → 直达
5. `rm -rf ~/.drifox/plugins/workspace-demo` → 热卸载 → 入口与页面消失，回退对话页

---

## 5. FAQ

### 何时用 `register_floating_card` vs `register_workspace_page`？

| 场景 | 用 | 理由 |
|---|---|---|
| 设置面板 / 服务商编辑 / 单卡弹窗 | `floating_card` | 临时面板，按需 show/hide |
| 长期显示的文件树 / 历史记录 / 标签管理 | `floating_card` + `stack` | 需保持停靠区长期可见，堆叠与同类卡共存 |
| 看板 / 仪表盘 / 数据库浏览器 | `workspace_page` | 独立主页面，需全屏切换 |
| Markdown 渲染 / 自定义消息块 | `content_renderer` | 内嵌到对话流 |

### 能否在同一插件里同时注册 floating_card 和 workspace_page？

可以，两者独立。floating_card 挂停靠区容器，workspace_page 挂 content_area，互不干扰。

### WorkspacePage 能访问对话历史吗？

通过 `context.services` 查找所需服务键（具体服务列表见插件架构文档）。无对话历史专用接口，需要插件自行设计存储。

### Pivot 主题色怎么调？

`CardStackContainer` 样式全走 `design_tokens.py Colors.*`。如需自定义，修改对应 Colors 字段即可全局生效（无需改 pivot 组件）。

### TOP/BOTTOM 容器能堆叠吗？

不能（设计约束）。系统卡互斥逻辑零改动是三期强约束（`docs/superpowers/plans/2026-08-23-ui-dock-workspace-phase3.md` Global Constraints 第一条）。如需多卡堆叠在 TOP/BOTTOM，改用 LEFT/RIGHT 容器。
## 差异审阅临时标签

插件调用 `register_card_inline_panel` 时传入 `title` 和可选的主题图标名 `icon`，宿主会创建统一标题、右对齐摘要、折叠箭头和高度动画。内容控件可以是普通 Qt 控件，挂载接口返回插件自己的内容控件，历史数据也回填到这个控件。省略 `title` 的已有插件继续使用原布局。

```python
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QLabel


class ReportPanel(QLabel):
    summaryChanged = pyqtSignal()

    def panel_summary(self):
        return f"{len(self.text().splitlines())} 条记录"

    def update_report(self, text):
        self.setText(text)
        self.summaryChanged.emit()

registry.register_card_inline_panel("my-plugin", "my-report", ReportPanel, title="报告", icon="Search")
```

宿主在挂载、主题刷新及收到 `summaryChanged()` 时读取可选的 `panel_summary()`。可返回纯文本，或返回含 `html` 和无障碍纯文本 `description` 的字典。富文本中的动态文本由插件转义。历史加载器首次创建的标准面板默认收起，后续数据刷新保留用户的展开状态。

系统插件 `system-file-changes` 在有文件修改的助手回复末尾显示「更改栏」。当前回复先列出三个文件，更多文件可展开；历史回复先显示汇总，点击标题或用键盘操作箭头可展开。多个底部面板共用一列，由上至下依次是任务看板、成果、更改、子代理，分别展开收起。四栏共用宿主提供的 `InlinePanelHeader`，由组件统一绘制标题行的圆角悬停背景。标题左侧显示图标与名称，最右侧为可键盘操作的折叠箭头。「更改」标题行右端、箭头左侧始终显示本轮全部文件的数量、总新增行数和总删除行数（如 `4 个文件 +83 −19`），展开或收起清单不影响统计。更改清单左侧显示文件名，下一行以次要文字显示目录，工作区根目录下的文件只占一行。每个文件的增删行数在右侧分列对齐，窄栏中文件名按可用宽度省略，悬停可查看完整路径。插件面板按注册的 `order` 升序排列，同序时按 `panel_id` 排列。聊天区域变窄时，更改栏的三个操作切换为带提示的图标。每行显示同一文件从首次编辑前到末次编辑后的净增删行数，重开历史回复也能查看。

- **查看差异** 在工作台打开这张卡片的文件差异。只有前置备份的旧记录使用当前工作区内容作对照。
- **撤销** 打开还原预览，确认后只还原勾选的文件，保留聊天记录。文件已被后续修改、缺少后置快照，或旧备份无法区分新建与原有空文件时，可跳过该文件。
- **快速审查** 将这些文件的统一差异交给当前会话的 `code-reviewer` 子代理，最多传入 60,000 个字符。

插件订阅 UI 事件 `assistant_card.tool_result`（`host, card, tool_call_id, tool_name`）和 `assistant_card.restored`（`host, card, messages`），并注册卡片内嵌面板与回复右键菜单。卸载时摘除已显示的更改栏并取消订阅。

输入 `/diff` 可以审阅本会话记录过的文件从首次编辑到当前磁盘内容的改动。从工具卡或回复卡打开「查看差异」，右侧工作台会展开「差异审阅」。在「工作树 → 回合改动」中选好文件后，点「在右侧审阅」可打开所选回合的快照。相同会话重复打开同一份报告会回到原标签，点标签上的 × 可关闭。

工作台、撤销预览、全局卡片和独立窗口共用同一套差异界面。点击顶部路径可搜索文件、按修改量或名称排序、筛选未审阅文件。点击增删统计或在「更多」中标记已审阅，标记只在当前审阅页有效。切换文件或单栏、并排布局时按代码行恢复阅读位置。右侧色带按当前布局的可见行数显示增删范围，点击长色带可定位到对应位置。上、下箭头或 J / K 切换改动，Alt + ↑ / ↓ 切换文件。

「更多」中可查找、跳行、调整字号和换行方式。Ctrl / Cmd + F 查找补丁中的文本，可切换当前文件、全部文件、仅新增或仅删除，支持区分大小写。Ctrl / Cmd + G 跳到行号，输入 `:120` 查新版第 120 行，`:-120` 查旧版。搜索范围和文件排序都使用预览页内菜单，支持方向键、回车和 Esc。折叠区可从两端分段展开。大文件按视口加载，跨屏连续选取文本时可以选择「显示完整文件差异」。显示范围限于报告提供的内容。

对话的工作台审阅页支持点击行号写评论。拖动行号或按 Shift 再点同一版本的另一个行号，可选择连续多行。可复制代码、引用到对话、复制连续改动块，或点「解释」「检查」「重写」「补测试」在评论框中填入建议。点击「加入对话草稿」或按 Ctrl / Cmd + Enter 将文件路径、版本、行号、代码和评论作为引用附件加入输入框，不覆盖输入框正文，也不会自动发送。关闭审阅页会丢弃未加入草稿的评论。

具有完整编辑前后快照的回合审阅页支持「撤销此处」和「重新应用此处」。操作针对所选行所在的整个连续改动块，确认后更新项目内的磁盘文件，审阅页继续展示原回合快照。磁盘状态或快照变化、会话不匹配时停止写入。新建、删除、仅有补丁或使用当前磁盘内容比较的文件不提供此操作。整文件还原仍从「更改」面板进入。

工作台终端将 xterm、FitAddon、样式和 WebChannel 客户端打包到单个本地 HTML 文档。CSP 使用脚本内容的 SHA-256 摘要；页面只允许导航到本次创建的文档。关闭终端时随视图释放临时文件。终端页由 ServoView 加载，经本地文档专用的 WebChannel 传输接入 PTY。

差异审阅页也内嵌 WebChannel 客户端。宿主在内部页面加载完成后可调用 `connectDiffReview(transport)` 或 `connectTerminal(transport)` 连接审阅或终端对象。

### Servo 聊天卡片和图表查看页

#### macOS 共享纹理

macOS 与 Linux 当前停用共享纹理，ServoView 始终使用像素帧；以下说明与验证步骤仅在重新启用该路径后适用。

使用支持 IOSurface 的本地宿主时，Cocoa 上可见的 ServoView 自动协商共享纹理。Qt 为每个视图注册随机命名的 Mach 接收端口。Servo 完成绘制后将交换链前缓冲的发送权交给 Qt，Qt 把纹理复制到自己的 QOpenGLWidget 帧缓冲，确认 GPU 已完成读取后发回 `presented`。普通帧省去整帧 CPU 读回、逐像素比较和 QImage 更新。长卡片切带期间只读取左上角一个标记像素。显式截图仍会读取像素。此路径仍包含 GPU 同步和一次整幅纹理拷贝。

无需独立显卡。使用旧宿主、Qt offscreen、显式软件档或共享失败时，页面沿用像素帧。运行中导入失败会重建该视图的帧映射并请求完整刷新，同进程的其他视图保持原有传输方式。可在启动前设置 `DRIFOX_SERVO_SHARED_TEXTURE=0`，只关闭共享纹理。此开关不替代 Servo 所需的图形驱动或软件渲染后端。

开发时优先查找 `native/servo-host/target/release/drifox-servo-host`，也可以用 `DRIFOX_SERVO_HOST` 指向自编译的宿主。运行 `python -m tools.check_servo_iosurface` 可在不显示桌面窗口的情况下检查双视图合成、透明度、尺寸变化、暂停恢复、截图和单页回退。该检查需要原生 Cocoa，不加入 pytest。检查会主动关闭一个 Mach 端口，预期出现一条回退警告。

宿主的 `debug_stats` 按视图报告 `iosurface`、`readback_bytes` 和 `frame_buffer_bytes`。共享生效后，后两项为零。启用 `DRIFOX_SERVO_FRAME_METRICS=1` 可查看宿主的 `iosurface_present` 和 Qt 的 `iosurface_blit`，二者包含各自的 GPU 同步耗时。

#### 宿主与其他平台

Windows 当前停用共享纹理，ServoView 始终使用像素帧；以下 DXGI 说明与验证步骤仅在重新启用该路径后适用。

Windows 使用 Servo surfman 导出的 DXGI 共享句柄。Qt 控件执行 `makeCurrent()` 后，ANGLE 用 `EGL_D3D_TEXTURE_2D_SHARE_HANDLE_ANGLE`（`0x3200`）导入纹理，尝试与实际 RGBA/BGRA 格式匹配的 EGLConfig。每个视图最多缓存 4 个导入的 EGL surface。若 ANGLE 提供 `IDXGIKeyedMutex`，Qt 在读取前以 key 0 获取互斥锁，等待上限 16 ms，完成 GPU 读取后释放。宿主的 `surface_frame.pixel` 默认为空，切带探针开启时仅含左上角一个 RGBA 像素。

在 Windows 上验证 DXGI 时，先将「Windows 图形后端」设为「硬件 (D3D11)」并重启，确保 Qt 与 Servo 使用同一显卡。自动档的 Qt WARP 与 Servo 硬件设备可能无法互开共享纹理。启动前设置 `DRIFOX_SERVO_DIAG_SECONDS=5`，在有持续画面更新的视图上查看 `[servo-diag]` 日志。共享生效时应持续显示 `shared_texture=dxgi`、`rb=0.0MiB`、`fb=0.0MiB`。遇到 `eglCreatePbufferFromClientBuffer` 的 `EGL 0x300c`，需核对适配器、纹理格式、尺寸和资源生命周期。句柄是 DXGI 提供的不透明值，高位和数值变化不能说明句柄无效。

Linux 使用 EGLImage 的 Mesa dma-buf 导出，通过每个视图独立的 Unix datagram socket 传递文件描述符，Qt 使用 `EGL_EXT_image_dma_buf_import` 导入。Linux 仅接受单平面 32 位 RGBA/BGRA dma-buf，并校验 stride、fourcc 和 modifier。

macOS 与 Linux 的共享纹理路径都沿用一帧在途和 `presented` 回执，只有 Qt 完成 GPU 读取后 Servo 才继续复用交换链 surface。显式选择 Windows 软件档、Qt software OpenGL、Linux 的 llvmpipe/softpipe、Wayland/X11 EGL 不可用、驱动不支持导出或 Qt 无法导入时，自动使用现有像素帧路径。`DRIFOX_SERVO_SHARED_TEXTURE=0` 可在启动前关闭全部平台的共享纹理。共享纹理导入失败只影响当前视图，视图会重建映射并请求完整基准帧。

聊天正文、工具参数与差异预览、图表查看卡片及其弹窗使用 DriFox 的 Rust 宿主嵌入 Servo。宿主由 DriFox-Servo 仓库的 CI 构建，源码开发时在项目根目录运行 `python tools/fetch_servo_host.py` 下载对应平台产物到 `native/bin`。使用自定义 Cargo 输出目录时，`DRIFOX_SERVO_HOST` 可指定可执行文件的绝对路径。PyInstaller 发行配置在打包时构建对应平台的宿主并收集到 `native/bin`。Windows 的「自动」档让 Qt 沿用 WARP，Servo 优先使用驱动提供的 WGL/DX 互操作，缺少扩展，或创建互操作设备、像素格式、OpenGL 上下文或离屏画面失败时，宿主自动改用随应用提供的 ANGLE 库和系统 WARP；同一宿主中新建的卡片沿用备用后端。在设置中选择「软件 (WARP)」并重启，会让 Qt 和 Servo 都使用 WARP。也可在启动 DriFox 前设置 `DRIFOX_SERVO_GRAPHICS=warp` 单独指定网页的软件渲染路径。

macOS 上若未设置 `DRIFOX_SERVO_PREFS`，DriFox 会为 Servo host 默认设置 `layout_threads=2`。本机 1800 与 8000 节点 DOM 基准中，布局脚本耗时比默认 3 线程低约 6–8%，进程 CPU 时间低约 29%。此设置不覆盖用户提供的 `DRIFOX_SERVO_PREFS`。Windows 和 Linux 仍使用 Servo 默认线程数，待对应平台实机对照后再调整。

在 macOS arm64 的 Servo 0.8 宿主上，插件可直接使用 `structuredClone`、`Object.hasOwn`、`Array.prototype.at`、`String.prototype.replaceAll` 和 `Element.prototype.replaceChildren`。实测 flex 子项的 `gap: 7px` 产生 7 CSS 像素间距，引擎可解析 `:focus-visible`。本地 `setHtml` 以临时文件导航，已验证包含 3 MiB 文本的文档可以完整读回。图表加载器按引擎实际提供的 API 选择兼容脚本。

Windows 宿主使用 GUI 子系统，内置 Surfman 0.14.0 回移了上游 #427 的隐藏 WGL 初始化窗口修复。Windows 帧使用分页文件共享内存传给 Qt，宿主收到绘制回执后复用该内存。独立 Servo 视图隐藏时暂停帧回读，重新显示时恢复；聊天卡片仍使用延迟冻结，以免短暂离屏闪断动画。整张消息的 PNG 导出分段等待 Servo 合成完毕后再截图。临时存储放在系统已知文件夹 LocalAppDataLow 下的 DriFox/Servo：共享视图写进宿主 profile（document 文件随视图销毁清理），只有独立视图各自建临时目录；宿主进程退出时删除目录，下次启动且没有其它 Servo 宿主进程时清扫上次崩溃/强杀残留的 view-*/chat-* 孤儿目录。中文字体回退采用 DirectWrite 返回的已安装字体本地化名称。

同一聊天面板的本地消息卡共享一个 Servo 宿主，每张卡片有独立的页面编号。独立浏览器和远程网页保持各自的宿主。离屏卡片可暂停帧回读，可复用的页面进入有容量和空闲期限的池。销毁共享页面只关闭对应编号，最后一页关闭后退出宿主。暂停时宿主释放该页的共享帧映射与 GPU 读回缓冲，并缩小 surface；恢复前先重新设置视口和映射。帧映射按 RGBA 像素实际字节数分配，共享帧事件带变化行列范围以减少写入和 Qt 更新区域；视口大幅缩小时也会释放宿主保留的高水位读回容量。主程序在后台每 45 秒采样进程 RSS，开启内存诊断时为 3 秒。内存承压时优先回收空闲视图和远离视口的卡片，保留当前输出。切换会话保留有界的 Markdown 渲染缓存和 token 估算缓存。

启用 WebGL 后，Servo 的 `mozangle` 依赖使用 bindgen 生成 shader 绑定。若构建机装有多套 LLVM，请把 `CLANG_PATH` 指向 clang 可执行文件，把 `LIBCLANG_PATH` 指向同一套 LLVM 的 libclang 动态库。DriFox Linux 桌面发行打包固定 Ubuntu 24.04 运行基线，使用预构建 Servo 宿主；独立的 Servo 宿主编译环境需按其仓库要求安装 Clang。Windows 发布任务使用 LLVM 22.1.8，以满足 MSVC 14.52 标准库对 Clang 22 及以上版本的要求。

Windows x64 媒体版在构建时读取 `GSTREAMER_1_0_ROOT_MSVC_X86_64`。将它设为 GStreamer MSVC x86_64 的 SDK 根目录（需同时具备 runtime 和 devel），再运行 `python build.py`。发行包在 `native/bin` 随 Servo 一起携带上游插件清单对应的 DLL、运行依赖和许可证。用户可以直接播放由这些编解码器支持的 HTML 音视频。未设置 SDK 路径时构建体积较小的基础版。Servo 0.8 的 MediaSource API 仍未实现，需要它的播放器可能只显示页面。

Linux 发行构建检测到 GStreamer 开发库时会启用媒体后端。手动构建可在 Cargo 命令末尾加 `--features media-gstreamer`。Debian 12 编译环境需要 `pkg-config`、`libgstreamer1.0-dev`、`libgstreamer-plugins-base1.0-dev` 和 `libgstreamer-plugins-bad1.0-dev`。播放 H.264 MP4 需要运行环境提供 GStreamer 的 base、good、bad 插件与 libav 解码器。

### Linux 发行包兼容性检查

**复现：v0.8.0（2026-12-28 18:06 UTC 重发）**

Linux x86_64 tar.gz 的 SHA-256 为 `1f2cf7a0bf34dd2b8b05bb1b527e3f00f78765e4583c86640d94c387d5a7fea9`。
Debian 13 / glibc 2.41 中解压后启动时，包内 `libglib-2.0.so.0` 请求
`GLIBC_2.43`，在导入 PyQt5.QtCore 前退出。该标签的安装资产曾被覆盖重发，复现请使用摘要而不是只记录版本号。

```bash
tar -xzf Drifox-Linux-v0.8.0.tar.gz
python tools/check_linux_abi.py Drifox
QT_QPA_PLATFORM=offscreen python tools/check_packaged_webview.py Drifox/Drifox
```

ABI 工具使用 binutils 的 `readelf` 检查目录内全部 ELF（包含 Python 扩展和 Servo 宿主），仅统计 ELF 的版本引用表；以 Ubuntu 24.04 的 glibc 2.39 为建议的最低兼容基线。原始安装包有六个超出项：libasound、libglib、libmp3lame、libmvec、libtinfo 与 Python 的 termios 扩展。高于基线的构建环境必须产出兼容的 ELF，不建议通过升级系统 libc 或随意从发行包删除依赖规避。

**主窗口两阶段构造**

主窗口在壳阶段即安装部分子控件的 event filter，而聊天 wrapper 在后续阶段才构造。过滤器须在 wrapper 尚不存在时正常委托给基类；不能把其它控件的 Resize/Wheel 当成聊天 wrapper 的事件。由 `tests/widgets/test_tab_manager_window.py` 中的壳期测试及已有滚轮转发用例覆盖。

离屏验收使用隔离的数据目录和软件渲染；通过后仍需在真实 X11/Wayland 桌面和对应显卡上检查窗口、硬件合成、终端和模型网络请求。


编辑工具运行框按调用分别统计已接收的操作行数。`write` 按正文行数计新增，`edit` 和 `multi_edit` 按新旧文本或行操作统计。替换和删除包含起止两行，省略结束行时按单行处理，插入只计新增。末尾换行不额外算一行。参数收齐后保留统计，执行完成后显示文件的实际差异。覆盖已有文件、替换包含未改动的上下文或匹配多处时，两次数值可能不同。

历史卡片恢复占位高度时会重测一次正文，即使正文高度与上次相同，也会恢复卡片的自然高度。简洁模式的工具分组标题直接绘制 SVG 图标。工具开始时，先从左向右显示工具名，最后一个字出现后，再显示右侧命令或路径，最后逐字显示字符数。计数入场后，后续数字在原位更新。每步约 23 毫秒，每段用时为 0.227 至 0.68 秒。并行调用分别按调用 ID 记录显示进度，分组搬移和页面重绘会从原进度继续。参数计数期间先显示占位文案，真实预览到达时单独播放一次。工具运行期间，预览保留辅助文字底色，紫色尾迹、青色前沿和一束窄高光在 1 秒内从左向右扫过文字，高光随主题正文色调整，间隔 2 秒再扫一次，扫光仅覆盖预览字形。参数收完后预览继续扫光，结果到达后，图标与同名标题保持原位，新旧预览交叉淡化，状态徽章在 280 毫秒内显现。完成框优先把描述、文件路径与增删行数排在一行；宽度不足时路径与统计整体换到描述下方，折叠箭头保留独立空间。历史加载直接展示结果。减少动态效果时使用静态文字。助手流式正文按帧显示，单个大批次按约 300 毫秒的预算追上，普通行内 Markdown 在格式化后的文本节点中揭示。消息结束或历史恢复时直接显示完整内容。助手消息卡片按完整正文高度布局，由外层聊天列表滚动。Servo 绘制可见区域及其上下预留区，每帧的预算为 1200 万物理像素、单边 16000 物理像素。长图导出按段绘制。

设置中的「渲染」页显示默认网页内核。Windows 的桌面图形后端和共享 Qt 图形上下文开关只影响桌面界面，重启后生效。旧配置中的 Chromium 滚动、内存和进程参数由 Servo 忽略。

消息卡片在高度复核后继续接收正文尺寸变化，支持接着输出文字或再次折叠。

历史刻度、滚动条和切换会话时保存的阅读位置共用同一套消息批次序号。打开长会话时，消息列表先从会话数据建立索引，只为首屏附近的消息创建卡片。较早的消息分段占位，滚动或跳转到目标位置后，列表在原位加载对应的提问与回复。切回标签页时，列表会继续渲染隐藏期间暂缓的正文。

在消息列表中按 `Ctrl+F` 会打开悬浮搜索条，不改变虚拟滚动布局。命中计数和前后导航按消息中的每次出现计算，支持 `Enter` / `Shift+Enter` 跳转，`Esc` 关闭。用户气泡用 Qt 选区高亮，助手网页正文用保留原节点结构的标记高亮，词语跨行内 Markdown 样式时仍能匹配。虚拟滚动卸载的消息会先恢复卡片；跳转到助手或工具消息时定位到对应卡片和具体命中。隐藏的工具分组会自动展开，工具结果正文按需加载后再定位。搜索只扫描当前会话已恢复的消息数据。

Servo 的普通网页在内容溢出时显示可拖动的横向或纵向滑块。将光标移入支持滚动的代码块或表格时，该区域显示自己的滑块。长消息的纵向滚动由外层聊天列表负责。系统内的 Servo 页面不响应用户缩放（捏合、Command/Ctrl 加滚轮与多指触摸），只有显式监听 `controlWheel(factor, x, y)` 的页面（如图表查看页）自行处理缩放。插件 WebView 在 macOS 上支持双指滑动滚动、两指张开放大、合拢缩小；插件可以监听 `controlWheel(factor, x, y)` 自行处理缩放，没有监听时插件网页使用 `zoomFactor()` 记录当前倍率。

聊天卡片的过程分组、工具块和普通 HTML 折叠框支持双向高度动画，手动反向点击会从当前高度继续。超长内容和启用减少动态效果时直接采用正文实测高度。连续操作多个折叠框时，各框独立完成动画；流式输出暂停期间，外层卡片也会随正文收缩。点击整组标题时，聊天列表会释放历史消息加载期间用于保持阅读位置的底部占位。仅窗口宽度变化时暂停文档动画并延迟复测；网页恢复原高度会撤销待处理的收缩。消息卡内的双指滑动沿聊天列表滚动，捏合和 Command/Ctrl 加滚轮不会调整卡片倍率。

助手中心的人格卡（MOOD、PLAN、SNAP 和自定义标签）在收到内容时逐批显示键值，标签闭合时再合并空值行。

消息卡片里的 ECharts 使用绘图区的实际边界换算鼠标坐标。长回复滚动后，数据点的悬停提示、轴指示器和点击都使用当前绘图区的逻辑像素。

在图表查看页，SVG 和 Mermaid 的平移与缩放作用在包裹图形的 HTML 容器上，持续拖动时图形和文字随指针移动。鼠标悬停后按 Ctrl 加滚轮即可放大或缩小；macOS 也支持触控板捏合与 Command 加滚轮。直角坐标系 ECharts 放大时收窄可见数据范围，缩小时扩大范围。SVG 和 Mermaid 使用页面内的矢量缩放，HTML 使用 Servo 页面缩放；普通滚轮仍交给页面。HTML 的按钮、链接等元素保留浏览器的鼠标命中行为。

点击聊天卡片的「放大查看」时，SVG 会带上聊天页实际使用的填充色、描边、字体和箭头引用。Mermaid 先用 SVG 文本排版节点和分支标签。聊天内预览由宿主用系统字体将文字转为矢量轮廓，图表工具仍能读取含文本的原始 SVG。普通 SVG 的保存源文件保留原始主题变量。图表查看页用系统字体把 SVG 文字转换成显示用的字形路径，缩放、拖动时保留节点文字；导出继续使用带文本的图源。窗口大小改变时才重新适配图表，SVG 和 Mermaid 的 PNG 由宿主用 resvg 按原图尺寸的三倍绘制，平移和缩放不影响导出范围。

### 插件 WebView

通过 `plugin_workspace` 用 `{"action":"guide","components":["ui"],"ui":"web-list"}` 获取[混合插件性能指南](../../plugins/system-skills/skills/ui-plugin-creator/references/webview-performance.md)。创建时把 `ui` 设为 `web-list` 可生成[长列表模板](../../plugins/system-skills/skills/ui-plugin-creator/assets/web_list/)，其中包含按版本合并行变化、按键更新可见行和重建后恢复的例子。普通 `web` 模板也携带更新的 `webui`。两者都只复制资源到新草稿，已有插件保留自己的副本。

在源码工作区可运行 `QT_QPA_PLATFORM=offscreen python -m pytest -q tests/plugins/test_webui_list_template.py` 检查模板。历史会话侧栏的[对照记录](../perf/perf-ledger.md#history-web-list)说明了如何区分宿主耗时、选中同步和滚动脚本开销。

Servo 0.8 的插件视图支持中文输入法、触控笔与多点触摸、网页表单控件以及系统主题。页面可使用 WebGL、WebGPU、WebCrypto 和 Brotli 压缩流。设备相关功能需要运行平台提供对应驱动和系统服务。

- `page().setUserContent(scripts, styles, remote=False)` 替换该视图下次导航时注入的脚本和样式。默认作用于本地页，HTTP(S) 页通过 `remote=True` 单独配置。传入空列表清除注入内容。
- `page().siteData(callback)` 返回站点名称及 Cookie、本地存储和会话存储标志。用列表返回的名称调用 `clearSiteData(site, callback)` 可清除该站点的数据。`cacheEntries(callback)` 和 `clearHttpCache()` 操作宿主的 HTTP 缓存。`setNetworkOnline(bool)` 更新网页的在线状态及相应 DOM 事件。
- `attachInspector()` 和 `detachInspector()` 成对订阅调试信息，`diagnosticMessage(level, text)` 提供控制台和网络请求。网页的 `mediaSessionChanged`、`fullScreenChanged` 和 `statusTextChanged` 可供插件处理。
- `setAccessibilityActive(True)` 后，`accessibilityTreeUpdated` 交付 AccessKit 增量树更新。`accessibilityAction(action)` 转发符合当前 Servo 版本的 AccessKit 动作。停用时传入 `False`。插件负责把树接到其辅助技术界面。

Windows 上，插件 WebView 页面里 .app-head 自动作为可拖动标题区；自定义标题行可添加 data-drifox-titlebar。按钮、输入框、链接、页签和可编辑区域仍按页面原有方式交互。标题区按住拖动可移动主窗口，双击可在最大化与还原间切换。

新插件可通过 `from drifox_zero.sdk import WebView` 创建 Servo 视图。支持 `setHtml(html, baseUrl)`、`load(QUrl)`、`setUrl(QUrl)`、`url()`、`title()`、`reload()`、`urlChanged(QUrl)`、`titleChanged(str)`、`loadStarted()`、`loadFinished(bool)` 和 `page().runJavaScript / toHtml / toPlainText`。本地生成文档与 HTTP(S) 页面使用不同进程。HTML 的 baseUrl 用于解析相对地址，文档自身的安全源仍是临时文件。对于多文件页面，可直接加载 HTML 文件，或把以斜杠结尾的素材目录 URL 传给 `setHtml`。CSS、普通脚本与图片均按页面的基址解析。鼠标悬停时，Servo 将网页命中的光标形状传给 Qt，包括链接手形、文本插入符、抓手和调整尺寸光标。

插件可在调用 `setHtml` 前通过 `view.page().setWebChannel(channel)` 注册 Qt WebChannel。宿主为生成的文档提供 `qt.webChannelTransport` 和 Qt 自带的 qwebchannel.js 客户端，重新导航会断开旧文档。HTTP(S) 网页与直接打开的文件均在通道之外。大文档可直接传入 `setHtml`，相对资源可通过本地目录基址解析。

HTTP(S) 页面可用 `back()`、`forward()` 以及 `history().canGoBack() / canGoForward()` 实现导航工具栏。导航状态来自 Servo，覆盖页面跳转、重定向和页面内的 History API。切换到本地文档时开始独立的浏览上下文。视图和 `page()` 都支持 `setZoomFactor()` 与 `zoomFactor()`，范围 0.25 到 5；切换页面保留插件设置的比例。

插件 UI 入口和包内子模块的普通 `QWebEngineView` 导入直接返回 SDK 的 `WebView`，支持别名、延迟导入和继承。插件可监听 `renderProcessTerminated(status, exitCode)` 处理宿主退出。加载器按实际导入解析接口，未执行的可选功能可以和已适配的界面共存。如果代码导入尚未适配的 Qt WebEngine 类，异常会指明插件和接口。标准依赖和发行包使用 Servo。通过 importlib 独立加载的外部模块请从 SDK 导入视图。

## 文件树与 Git 工作树的多工作区选择

项目绑定多个目录后，文件树、工作树管理页和输入区分支菜单都会显示工作区选择器。主目录标有「主」，同名目录按绑定顺序编号。展开菜单后可搜索目录名或路径。长路径中间省略，悬停可查看完整路径。单目录、临时会话与独立工作树沿用单目录视图。

- **文件树** 切换视图只改变浏览、搜索和文件操作的根目录。外部打开文件时优先定位到包含它的最深工作区。引用其他目录的代码时以会话主目录为基准，主目录之外的文件使用绝对路径。
- **新建文件** 点击文件树顶栏的「＋」可在当前工作区根目录新建文件或文件夹。需要指定子目录时，右键该目录选择新建。空目录也能直接点击居中的新建按钮。创建成功后会定位并选中新项。如果文件树默认隐藏了它，或当前筛选条件把它排除在外，界面会给出提示。遇到重名或无写入权限时会说明原因，并保留原文件。
- **按文件名筛选** 点击放大镜，或在文件树内按 ⌘F（Windows 和 Linux 为 Ctrl+F）。用 ↑↓ 选择匹配项，回车在应用内预览文件或展开目录。无法预览的文件只会被选中，可右键选择打开方式。按 Esc 退出筛选。刷新或收到目录变更后会重新匹配当前关键词。
- **项目抽屉的分支菜单** 可按名称搜索当前工作区的本地分支。文件夹图标表示已有工作树，点击进入对应目录，勾选标记表示当前工作树。分支图标表示尚未检出的本地分支，在主仓库里点击或按回车可原地切换，无需新建工作树。切换成功后，抽屉上的分支名随即更新，尚未发送消息的新建对话也会同步。在子工作树里可以查看和搜索这些分支，切换前请先回到主仓库。
- **工作树** 选择工作区后查看该目录的仓库、分支和回合改动。更换附加目录、创建或切换其工作树只替换对应绑定，其他目录顺序和会话工作目录不变。主目录不是 Git 仓库时仍可从「工作区」进入分支菜单。
- **工具** `manage_worktree` 的 `list` 和 `create` 可传 `path` 指定工作区。`switch` 使用目标工作树路径，项目级切换按仓库匹配绑定，遇到多个候选时请使用管理页明确选择。仍绑定的附加工作树不能通过工具删除。`scope=session` 仍只切换发起会话。

UI 插件可通过 SDK 的 `WorkspaceSelector.roots(project, root, backend, host)` 获取当前会话可见目录，再用 `set_paths(project, paths)` 更新选择器。工具通过注册元数据 `project_workspaces=True` 按需接收发起会话的 `project` 和可选的 `additional_workspaces`。只编辑附加目录也会触发 `on_project_changed`，此时主目录路径可能保持不变。

## 桌面操作与数据保护

### 提示与下一步操作

- 浏览器把引用、缩放、下载等状态悬浮在网页底部，保留原有网页高度与滚动位置。提示在 3 秒后消失，鼠标移到提示上时会提前让开，点击可直接落到网页。
- 聊天通知避开会话侧栏、输入框和消息底部操作。短提示悬浮显示，指针移入时收起，点击可以直接落在下方控件。长说明可在提示中滚动，指针停留时暂停自动关闭，确认按钮留在正文外。空间不足时，常驻确认按顺序展示。
- 在设置中复制渲染参数或恢复默认值，结果显示在页标题旁。MCP 配置校验会定位到输入项，JSON 语法错误会标出行列。连接失败时点「检查设置」可直接进入能力管理。
- 批量导入本地项目包后显示一份汇总，保留用户选择的源文件。恢复目录有同名文件或文件夹时，整包另存到默认工作区，提示中会列出副本路径。
- 分享记录在删除确认期间发生变化时，操作会取消并自动刷新。核对新列表后可重新确认。
- Bot 复制消息后，复制按钮会短暂变为对勾，可以立即查找消息。子代理删除结果显示在列表页内，顶部的新建与刷新按钮仍可用。
- 在供应商编辑页获取模型时，结果显示在「获取模型列表」下方，区分新增和列表已包含全部模型的情况。

### 供应商与模型

在模型列表中输入名称片段，按回车可定位已有模型。需要新增同名片段时点「添加」。没有匹配项时，回车直接新增。多个模型名可用中英文逗号分隔。登录授权页面收到授权码后，回到 DriFox 查看最终结果。

偏好同步发生冲突时，本地版本逐次保存在同步记录旁的 `conflicts` 目录。无法保存备份时停止合并，检查目录权限和剩余空间后重试。

在设置中点供应商可设为默认。已打开的对话保留各自的选择，切换当前对话需点击输入框下方的模型名称。服务地址与 API Key 同时重复时，保存窗口提示已有的配置名，不展示密钥。保存被拒绝后保留原配置 ID，连续提交同一份草稿也不能覆盖其他配置。

在插件设置的子代理页，新建档案可直接填写名称、用途和模型。档案 ID 自动生成，创建后固定。回车保存，重复 ID 会被选中以便修改。删除前确认，至少保留一个档案。

### 工作树

新建工作树时，在一个窗口填写分支名和可选用途。可使用已有分支，填写新名称则从当前分支创建。确认前显示目标目录，取消不执行 Git 操作。

删除使用 Git 的常规工作树检查。未提交或未跟踪的文件导致 Git 拒绝时，不强制重试。移除工作树后，仅当分支已合并到主工作目录的当前提交时，才尝试用 git branch -d 删除。Git 忽略的文件不一定受常规检查保护，重要文件应单独备份。

### 会话与分享

- 侧栏归档与恢复的结果显示在底部导航按钮内。恢复后可以立即点击「返回全部聊天」，无需关闭提示。恢复失败时仍可留在归档列表中重试。
- 使用默认工作区时，项目名应是单个目录名。指定已有路径时点「添加文件夹」，可添加多个文件夹并切换主工作区。

- 事件提醒显示中文触发原因，模板里的 `{event}` 仍使用原事件标识。同一会话准备发送新一轮时，上一轮的延迟结束事件不能移除新一轮。
- Markdown 和 HTML 遵循会话的内部消息隐藏规则。独立投递的提醒仍会显示。导出前应检查用户消息、工具结果和附件中的个人信息。
- JSON 用于完整备份与导入，保留内部上下文。保存时未填扩展名会自动补齐，补齐后遇到同名文件会询问是否替换。
- 分享记录支持按文件名、格式、项目、标题和日期组合查找。导入前确认，删除分享记录不删除本地文件，也不撤销已发出的链接。

### 能力与工作台

- 源码版支持在输入框运行 `/selftest all`。用 `/selftest status` 看进度，`/selftest stop` 停止，`/selftest report` 查看最近的报告。
- 视频光影使用本机媒体后端。若解码失败，优先使用视频旁同名的 PNG 遮罩，例如 `leaves.mp4` 对应 `leaves.png`。切换区域或关闭主题后停止旧视频并清除画面。

- 技能可以复制或链接。复制后相互独立，链接依赖原文件路径，原文件的更新会影响后续使用。
- 从下载管理点击失败记录可重新选择保存位置并重新下载。失败时不会用错误响应覆盖已有文件。
- 语言服务的悬停结果显示文档正文和函数签名，兼容字符串、结构化响应和多段说明。
