# 插件开发探针（devtools）

给 AI 用的插件自测工具。**被测插件不需要自带任何测试代码**——探针独立存在，能测任何插件。

## 装一次，长期用

```bash
# 从技能目录挂载（路径按你的安装位置改）
python plugin-creator/assets/dev_plugin.py load <技能目录>/assets/devtools
```

软件里启用 `devtools`，然后就能一直用它了。

## 它解决什么问题

AI 写完 UI 插件后要验证，但有个循环依赖：自检代码如果写在被测插件里，插件加载失败时自检也不存在。

探针与被测插件分离，**被测插件挂了探针照样能用**，还能告诉你为啥挂。

## 三个工具

| 工具 | 干什么 | 危险级 |
|---|---|---|
| `ui_controls` | **列出**卡片里所有可操作控件（按钮/输入框/下拉/复选/滑块），只读 | safe |
| `ui_probe` | **探测**：加载状态、注册项、控件树、截图 | safe |
| `ui_act` | **操作**：点击/输入/按键/选择/勾选/滑块/滚动/聚焦/右键，走真实事件链路 | **dangerous**（需确认） |

### 一个工具覆盖四层（`ui_probe`）

| 层 | 验什么 | 对应参数 |
|---|---|---|
| L1 | 插件在不在列表、启没启用、被门禁拦了没、manifest 有没有警告 | `plugin_name` |
| L2 | 浮动卡/侧栏项/输入按钮/工作台页/弹窗/工具 各注册了几个 | `plugin_name` |
| L3 | 卡片控件树：子控件数、类型、文本、按钮、零尺寸告警 | `card_id` + `inspect_tree` |
| L4 | 截图（视觉模型可见）、点按钮验交互 | `card_id` + `screenshot` / `click_button` |

### 复现用户任意操作（`ui_act`）

**这是核心**：用 QTest 走真实事件链路，等价于真人操作。

```
ui_controls(card_id="my-card")
→ QPushButton#runBtn'开始执行' / QLineEdit#nameInput / QComboBox#modeSelect
```

拿到控件清单后，按真实顺序下发操作：

```
ui_act(card_id="my-card", actions=[
  {"action": "type",  "target": {"object_name": "nameInput"}, "value": "hello"},
  {"action": "select","target": {"object_name": "modeSelect"}, "value": "深度"},
  {"action": "check", "target": {"object_name": "cacheCheck"}, "value": true},
  {"action": "slide", "target": {"object_name": "levelSlider"}, "value": 66},
  {"action": "click", "target": {"object_name": "runBtn"}},
])
```

支持的 9 种动作：

| action | value | 说明 |
|---|---|---|
| `click` | — | 真实鼠标点击（`QTest.mouseClick`） |
| `type` | 文本 | 逐字符键盘输入（`QTest.keyClicks`），触发 validator |
| `key` | `enter`/`esc`/`tab`/`up`/`down`/`space`/`backspace`… | 单键 |
| `select` | 文本或索引 | 下拉选择 |
| `check` | `true`/`false` | 勾选（走 click 而非 setChecked，关联逻辑会跑） |
| `slide` | 整数 | 滑块设值，自动钳到合法范围 |
| `scroll` | 整数 | 滚到指定位置 |
| `focus` | — | 设焦点 |
| `context_menu` | — | 派发右键事件（菜单内容不可读，QMenu 是模态的） |

**`type` 为什么必须用 QTest**：`QLineEdit.setText()` 只改属性，validator 不跑、`textChanged` 可能不触发、输入掩码不生效。`QTest.keyClicks` 逐字符走按键事件，行为与真人一致。

实测对比（同一输入框，绑了 validator 和 textChanged）：

```
QTest.keyClicks(edit, "hello")   → textChanged 触发，validator 执行，内容 "hello"
edit.setText("hello")            → 属性变了，validator 没跑
```

**测出来的结论可能完全相反**，所以必须用事件。

## 典型用法

**插件刚写完，先看加载成功没**：

```
ui_probe(plugin_name="my-plugin")
```

输出样例：

```
[L1] 已发现: True  已启用: False  被门禁拦截: False
     路径: C:\Users\x\.drifox\plugins\my-plugin
     version=0.1.0 api_version=2
     components=['ui']
     capabilities=3 项
[L2] 浮动卡: ['my-card']
[L2] 工具(前缀匹配): 无
```

**卡片能不能建、控件对不对**：

```
ui_probe(plugin_name="my-plugin", open_card=true)
```

**看长什么样（视觉模型）**：

```
ui_probe(plugin_name="my-plugin", open_card=true, screenshot=true)
```

拿到图后问 AI：「布局有没有错位、文字有没有被裁、颜色对比够不够」。

**验交互**：

```
ui_probe(plugin_name="my-plugin", open_card=true, click_button="刷新")
```

点完再调一次不带 `click_button` 的，看状态变了没。

## 东西没出现时怎么读输出

| 输出 | 含义 | 下一步 |
|---|---|---|
| `不在已发现列表` | 目录/plugin.json 有问题 | 看 `plugins.log` 的 traceback |
| `已启用: False` | 装了但没启用 | 软件设置里启用它 |
| `被门禁拦截: True` | api_version 太高或平台不符 | 看 manifest 警告 |
| `浮动卡: 无` | `register_floating_card` 没被调到 | 检查 `ui/__init__.py` 的 `register_ui` |
| `卡片未创建` | 开了但构造失败 | 看 `plugins.log` 构造期异常 |
| `零尺寸可见控件` | 布局没生效 | 检查 `setLayout` / sizeHint |
| `主线程执行超时` | 界面卡住了 | 检查你的代码有没有阻塞主线程 |

## 它能操控到什么程度

实测结论：

| 能做 | 结果 |
|---|---|
| 按类型找任意插件的控件 | ✅ `findChildren(QPushButton)` 拿到对方按钮 |
| 读对方控件的文本/尺寸/布局 | ✅ 读过 `QLabel` / `QPushButton` 全部公开属性 |
| **程序化点击对方按钮** | ✅ `btn.click()` 真的触发对方业务逻辑，UI 随之更新 |
| 截对方卡片的图 | ✅ `w.grab()` 返回有效 PNG（891 bytes 实测） |

| 做不到 | 原因 |
|---|---|
| 读对方插件的私有属性 | 只能走 Qt 公开控件 API，碰不到 Python 私有字段 |
| 调对方插件的内部函数 | 除按钮 `click()` 这类公开信号，没别的入口 |
| 改对方插件的数据或配置 | 那要走能力池，而 `plugin.config.write` 只限自己 |
| 强制卸载/禁用对方插件 | 那要走 `plugin.control`，探针不碰 |

**「点击」是真的执行，不是模拟。** 点对方的「删除」按钮就是真的删除。

因此：

- 调 `click_button` 前，先让 AI 确认按钮文本对不对
- 不确定时先只传 `plugin_name` + `inspect_tree=true`，输出里会列出全部按钮文本
- **开发完就禁用 devtools**。它是开发期工具，长期留着等于给 AI 一个操作任意插件 UI 的手柄

## 注意

- `screenshot` 需要视觉模型。不支持视觉时只看控件树，或让 AI 把图写到文件给你看
- 只有传 `click_button` 才是写操作；只传 `plugin_name` / `inspect_tree` 是纯读取
- 探针自己也有 `plugin.log` 能力，出问题看 `plugins.log` 里 `[devtools]` 前缀
