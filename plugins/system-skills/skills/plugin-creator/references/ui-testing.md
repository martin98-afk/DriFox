---
description: UI 插件的验证方法——截图自检给 AI 看、控件树结构校验、交互信号测试，含可直接使用的 ui_selftest 工具模板
---

# UI 插件怎么验证

UI 插件和工具插件最大的区别：**它没有返回值**。工具错了 AI 能从结果看出来，UI 错了只能靠「看」。

在无源码环境里，「看」有三条可行通道：

| 通道 | 能验什么 | 需要什么 |
|---|---|---|
| **截图 + AI 看图** | 视觉是否正确（布局、颜色、内容） | 视觉模型 |
| **控件树查询** | 结构是否正确（控件建了没、属性对不对） | 无 |
| **程序化交互** | 交互是否连通（点了有没有反应） | 无 |

三条都做，才算验完。

---

## 零、先解决一个鸡生蛋问题

AI 写完 UI 插件要验证，但如果把自检代码写在**被测插件里**：

```
被测插件加载失败
    → 插件里的 ui_selftest 也不存在
    → AI 没法自检
    → 只能靠人看日志
```

**解法：探针与被测插件分离。** 技能包内置了一个 `devtools` 探针插件，装一次长期用，能测任何插件：

```bash
# 挂载探针（路径按你的技能目录改）
python plugin-creator/assets/dev_plugin.py load <技能目录>/assets/devtools
# 软件里启用 devtools，之后 AI 就能调 ui_probe
```

装好后 AI 拿到三个工具：

| 工具 | 能力 |
|---|---|
| `ui_controls` | 列出卡片里所有可操作控件（按钮/输入框/下拉/复选/滑块），只读 |
| `ui_probe` | L1 加载状态、L2 注册项、L3 控件树、L4 截图 |
| `ui_act` | **复现任意操作**：点击/输入/按键/选择/勾选/滑块/滚动/聚焦/右键 |

### 复现用户操作是真的走事件链

`ui_act` 用 QTest 而非直接改属性，所以等价于真人操作：

```
ui_act(card_id="my-card", actions=[
  {"action": "type",   "target": {"object_name": "nameInput"}, "value": "hello"},
  {"action": "select", "target": {"object_name": "modeSelect"}, "value": "深度"},
  {"action": "click",  "target": {"object_name": "runBtn"}},
])
```

**为什么这点很重要**：

```
QTest.keyClicks(edit, "hello")   → validator 跑、textChanged 触发、掩码生效
edit.setText("hello")            → 只改属性，验证逻辑全跳过
```

实测对比：同一个带 validator 的输入框，两种方式测出的结论可能完全相反。所以 `ui_act` 的 `type` 用 `keyClicks`，`check` 用 `click` 而非 `setChecked`，`select` 走 `setCurrentIndex` 触发 `currentIndexChanged`。

九种动作全部实测通过（信号均触发）：

```
OK  鼠标点击 → clicked 信号
OK  键盘输入 → textChanged + editingFinished（Enter）
OK  下拉按文本选中 → currentIndexChanged
OK  复选框 → stateChanged
OK  滑块 → valueChanged
OK  滚动 → 滚动条 valueChanged
OK  聚焦 / 右键事件派发
```

**安全边界**：`ui_act` 危险级是 `dangerous`（每次调用需确认），因为它真的会执行业务逻辑。`ui_probe` / `ui_controls` 是 `safe`，纯读取。

**被测插件一行测试代码都不用写。** 插件挂了探针照样能用，还能告诉你为啥挂。

探针用法详见 `assets/devtools/README.md`。

下面的 `ui_selftest` 模板适合**插件已经稳定、想内置常驻自检**的场景（比如开发期天天用，希望一键跑）。两者不冲突：探针查「外部行为」，内置自检查「内部状态」。

---

## 一、准备：写一个内置自检工具（可选）

```python
# plugins/my-plugin/tools/ui_selftest.py
"""UI 自检工具：截图 + 控件树 + 卡片显隐，一次调用回报全部。

前提：插件有浮动卡片 my-card（改成你的 card_id）。
"""
from __future__ import annotations

import base64

from app.plugins.sdk import ToolResult, caps_for, post_to_main


def _grab(card_id: str) -> dict:
    """在主线程截取卡片控件，返回 {png_bytes: bytes} 或 {error: str}。"""
    box: dict = {}

    def _do():
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

            reg = UIPluginRegistry.get_instance()
            w = reg.get_floating_card_widget(card_id)
            if w is None:
                box["error"] = f"卡片 {card_id} 未创建（先调 show_card）"
                return
            if not w.isVisible():
                box["error"] = f"卡片 {card_id} 已创建但不可见"
                return
            pix = w.grab()                      # 必须在主线程
            if pix.isNull():
                box["error"] = "grab() 返回空图（控件尺寸为 0？）"
                return
            from PyQt5.QtCore import QBuffer, QByteArray, QIODevice

            ba = QByteArray()
            buf = QBuffer(ba)
            buf.open(QIODevice.WriteOnly)
            pix.save(buf, "PNG")
            buf.close()
            box["png"] = bytes(ba.data())
            box["size"] = (pix.width(), pix.height())
        except Exception as e:
            box["error"] = f"截图异常: {type(e).__name__}: {e}"

    post_to_main(_do)
    import time
    for _ in range(50):          # 最多等 5 秒
        if box:
            break
        time.sleep(0.1)
    return box


def _inspect(card_id: str) -> dict:
    """在主线程做控件树结构检查。"""
    box: dict = {}

    def _do():
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

            reg = UIPluginRegistry.get_instance()
            w = reg.get_floating_card_widget(card_id)
            if w is None:
                box["error"] = "卡片未创建"
                return
            from PyQt5.QtWidgets import QLabel, QWidget

            all_widgets = w.findChildren(QWidget)
            box["total_widgets"] = len(all_widgets)
            box["labels"] = [
                lb.text()[:40] for lb in w.findChildren(QLabel) if lb.text().strip()
            ][:15]
            box["visible"] = w.isVisible()
            box["size"] = (w.width(), w.height())
            box["layout"] = w.layout() is not None
            # 检查常见缺陷：零尺寸子控件
            zero = [
                type(c).__name__
                for c in all_widgets
                if c.isVisible() and (c.width() == 0 or c.height() == 0)
            ]
            box["zero_size_visible"] = zero[:10]
        except Exception as e:
            box["error"] = f"结构检查异常: {e}"

    post_to_main(_do)
    import time
    for _ in range(30):
        if box:
            break
        time.sleep(0.1)
    return box


def run(card_id: str = "my-card", **kwargs) -> ToolResult:
    """打开卡片 → 截图 → 结构检查 → 关闭（可选）。"""
    cards = caps_for("ui.card.show")
    if cards:
        cards(card_id)          # 唤起卡片（幂等：已显示则保持）
    import time
    time.sleep(0.6)              # 等布局稳定与首帧渲染

    lines = []
    ok = True

    # ① 结构
    info = _inspect(card_id)
    if "error" in info:
        ok = False
        lines.append(f"[结构] {info['error']}")
    else:
        lines.append(
            f"[结构] 子控件 {info['total_widgets']} 个，尺寸 {info['size']}，"
            f"可见 {info['visible']}，有布局 {info['layout']}"
        )
        if info["labels"]:
            lines.append(f"[结构] 文本节点: {info['labels']}")
        if info["zero_size_visible"]:
            lines.append(f"[结构] ⚠ 零尺寸可见控件: {info['zero_size_visible']}")
            ok = False

    # ② 视觉
    shot = _grab(card_id)
    images = None
    if "error" in shot:
        lines.append(f"[视觉] {shot['error']}（不影响结构结论）")
    else:
        lines.append(f"[视觉] 已截图 {shot['size']}，见附图")
        images = {"mime": "image/png", "data": base64.b64encode(shot["png"]).decode()}

    return ToolResult(success=ok, content="\n".join(lines), image_data=images)
```

```python
# tools/__init__.py 或该文件的 register
def register(registry):
    registry.register(
        name="ui_selftest",
        description="UI 自检：打开我的卡片，检查控件结构与截图。开发调试用。",
        parameters={
            "type": "object",
            "properties": {
                "card_id": {"type": "string", "description": "卡片 ID，缺省 my-card"}
            },
        },
        handler=run,
        danger="safe",
        metadata={"ui_managed": True, "no_prune": True, "no_offload": True},
    )
```

**三个关键技术点**：

1. **必须 `post_to_main`**。工具跑在 worker 线程，Qt 控件只能在主线程碰。SDK 的 `post_to_main` 专门做这件事。
2. **`image_data` 会被注入模型上下文**。宿主把 `{"mime","data"}` 转成 `data:image/png;base64,...` 塞进对话，视觉模型直接看到截图。
3. **`no_offload` + `no_prune`**。自检结果不能被截断或落盘，否则你看不到完整信息。

---

## 二、视觉验证：让 AI 看截图

配好 `ui_selftest` 后，直接对 AI 说：

```
调 ui_selftest，然后告诉我：
1. 卡片渲染出来了吗？
2. 布局有没有错位、重叠、被裁切？
3. 文字有没有截断、颜色对比够不够？
4. 和你预期的设计相比差在哪？
```

AI 会拿到截图并给出视觉判断。**这是无源码环境里唯一能看到「长什么样」的手段。**

### 前提：模型要支持视觉

宿主的 `supports_vision` 判定来自模型能力表。不支持视觉的模型会收到一条提示：`Tool executed successfully, but this model does not...`，图看不了。

**查当前模型支不支持**：

```python
from app.plugins.sdk import get_model_capabilities
caps = get_model_capabilities("你的模型名")
print(caps.get("supports_vision"))
```

**不支持时的降级方案**：

| 降级手段 | 怎么做 |
|---|---|
| 控件树断言 | 用 `_inspect` 检查控件数量、文本、尺寸、布局是否存在 |
| 像素采样 | 用 `QPixmap.toImage().pixel(x,y)` 取关键点颜色，和 `Colors.TOKEN` 比对 |
| 保存截图给人看 | 把 png 写到文件，让用户自己打开确认 |
| 切视觉模型 | 临时切一个支持视觉的模型做 UI 验收 |

第三种最实用：`shot["png"]` 写到 `~/.drifox/screenshots/ui_selftest.png`，告诉用户路径。

---

## 三、结构验证：不依赖视觉也能查

UI 的大部分错误其实是结构问题，用控件树就能抓到：

| 检查项 | 代码 | 说明 |
|---|---|---|
| 控件建了吗 | `len(w.findChildren(QWidget)) > 0` | 0 说明构造函数没建东西 |
| 布局挂了吗 | `w.layout() is not None` | None 说明忘了 `setLayout` |
| 尺寸正常吗 | `w.width() > 0 and w.height() > 0` | 0 说明没给父控件或没设尺寸 |
| 文本对吗 | `[lb.text() for lb in w.findChildren(QLabel)]` | 直接读出来比对 |
| 可见性对吗 | `widget.isVisible()` | 隐藏的控件 `isVisible()` 为 False |
| 主题色对吗 | `widget.palette().color(...)` | 但注意 QSS 会覆盖 palette，见下 |

### 一个必须知道的坑：QSS 覆盖 palette

```python
# ❌ 这样查不到实际显示颜色
widget.palette().color(QPalette.WindowText)
```

| 情况 | 实际颜色来源 |
|---|---|
| 用 `setStyleSheet` 设了色 | **QSS**，palette 可能是旧值 |
| 只设 `setPalette`，没 QSS | palette |
| 父级有 QSS 且子控件没自己的 | 继承父级的 QSS |

**验证主题适配的正确姿势**：

```python
# 用设计 token 的期望值，和控件实际渲染的 QSS 字符串比对
from app.plugins.sdk import Colors, qcolor_from_token

expect = qcolor_from_token(Colors.TEXT_PRIMARY).name()
actual_qss = widget.styleSheet()
print("期望色:", expect, "控件 QSS 里有没有:", expect in actual_qss)
```

或者更可靠：截图取像素。

```python
img = widget.grab().toImage()
px = img.pixelColor(10, 10).name()      # 左上角像素
print("实际像素色:", px, "期望:", expect)
```

---

## 四、交互验证：程序化触发

不用手点，也能验交互：

| 要验的 | 怎么做 |
|---|---|
| 按钮点击有反应 | `btn.click()`（QPushButton），然后检查状态变化 |
| 信号连上了 | `widget.receiver_count()` 不对；改用「触发后看结果」 |
| 输入框能输入 | `line.setText("x")` → 读 `line.text()` |
| 下拉框选项 | `combo.count()` / `combo.itemText(i)` |
| 滚动区内容 | `area.verticalScrollBar().maximum() > 0` |

完整例子：

```python
def _test_button(card_id: str, btn_name: str) -> dict:
    box = {}

    def _do():
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
            from PyQt5.QtWidgets import QPushButton

            w = UIPluginRegistry.get_instance().get_floating_card_widget(card_id)
            if w is None:
                box["error"] = "卡片未创建"
                return
            btns = [b for b in w.findChildren(QPushButton) if b.text() == btn_name]
            if not btns:
                box["error"] = f"找不到按钮 {btn_name!r}"
                all_btns = [b.text() for b in w.findChildren(QPushButton)]
                box["available"] = all_btns
                return
            btns[0].click()
            box["clicked"] = True
        except Exception as e:
            box["error"] = str(e)

    post_to_main(_do)
    import time
    for _ in range(30):
        if box:
            break
        time.sleep(0.1)
    return box
```

**注意**：`click()` 是同步调用，但按钮触发的东西可能是异步的（比如发 HTTP）。点完等一会儿再看结果。

---

## 五、四类 UI 缺陷的验证清单

### 1. 显示不出来

| 排查顺序 | 检查 |
|---|---|
| ① 注册成功了吗 | `UIPluginRegistry.get_instance().get_floating_cards()` 里有你的 card_id |
| ② 卡片能建吗 | `ui.card.show` 后 `get_floating_card_widget(card_id)` 是否 None |
| ③ 控件构造抛异常了吗 | 看 `plugins.log`，构造期异常会让卡片静默不显示 |
| ④ `container` 值合法吗 | 只认 `top` / `bottom` / `left` / `right` / `full` |
| ⑤ 布局给了吗 | `w.layout() is None` = 忘了 `setLayout` |
| ⑥ 尺寸为 0 吗 | 没给父控件或没设 sizeHint |

### 2. 显示不对（错位、裁切、重叠）

截图给 AI 看最快。也可以程序化抓：

```python
zero_size = [type(c).__name__ for c in w.findChildren(QWidget)
             if c.isVisible() and (c.width() == 0 or c.height() == 0)]
```

零尺寸的可见控件 = 布局没生效。

### 3. 主题不跟随

| 错误做法 | 正确做法 |
|---|---|
| 硬编码 `#333333` | `qcolor_from_token(Colors.TEXT_PRIMARY)` |
| 硬编码 `14px` | `scale_font_size(14)` |
| `setPalette` 设色 | 写进 QSS（QSS 优先级更高） |
| 自己写 `font-family` | `global_font_family()` |

**验证方法**：切一次主题（设置 → 外观），再跑一次 `ui_selftest`，对比两张截图。

### 4. 资源泄漏（最隐蔽）

| 症状 | 原因 |
|---|---|
| 反复开关卡片内存一直涨 | 卡片实例没销毁，或内部 QTimer/QThread 没停 |
| 禁用插件后还在刷日志 | 定时器/后台线程没在 `cleanup` 里停 |
| 重新启用后行为异常 | 旧实例残留，注册了两份 |

**验证步骤**：

1. 打开卡片 → 关闭 → 重复 10 次
2. 看 `ui.log` / `all.log` 有没有重复的定时器日志
3. 禁用插件，等 30 秒，看日志是否还在刷
4. 启用，功能是否正常（不重复）

---

## 六、完整的 UI 验收流程

```
① 结构对    → ui_selftest 的 [结构] 段无 error、无零尺寸警告
② 视觉对    → 截图给 AI 看，回答那 4 个问题
③ 交互对    → 按钮/输入/下拉各点一次，状态有变化
④ 主题对    → 切深浅色各截一张，颜色跟随、文字可读
⑤ 无泄漏    → 反复开关 10 次 + 禁用再启用，行为一致
```

**每改一次 UI 代码，至少跑 ①②**。③④⑤ 在功能稳定后做一次。

---

## 七、和灰度加载配合用

在外部目录开发（避免污染正式插件列表），用 `assets/dev_plugin.py` 挂进来：

```bash
# 开发目录任意位置
python dev_plugin.py load D:/work/my-plugin
# 软件里启用插件，做灰度测试
python dev_plugin.py status my-plugin     # 查挂载与 manifest
python dev_plugin.py unload my-plugin     # 测完移除，源文件不动
```

这样 `ui_selftest` 里的 `card_id` 始终指向一份可控的实例，不影响你日常使用的插件。

---

## 八、相关

- **开发探针（推荐先装）** → `assets/devtools/`（`ui_probe` 能测任何插件）
- 灰度加载工具 → `assets/dev_plugin.py`
- 无源码开发闭环 → `vibecoding.md`
- 卡片注册参数与容器语义 → `components/ui.md`（在 plugin-creator 包内）
- UI 组件模板与踩坑 → `ui-plugin-creator` 技能的 `templates-cards.md` / `pitfalls.md`
- 设计 token 用法 → `sdk-api.md` 的「设计 token」组
