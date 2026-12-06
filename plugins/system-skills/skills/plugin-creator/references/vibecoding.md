---
description: 无源码环境怎么做到 vibecoding——用 AI 工具链 + 热重载 + 日志读回 + 主动重载，形成「写→跑→看→改」闭环，含可直接照抄的自检工具模板
---

# 无源码环境怎么做 vibecoding

**结论：能。** 装机环境没有主程序源码，但你手上有三样东西，足以形成和有源码一样快的迭代闭环：

| 要素 | 具体是什么 |
|---|---|
| **写** | AI 的 `写入` / `编辑` / `批量编辑` 工具，直接改 `.drifox/plugins/<name>/` 下的明文 py |
| **跑** | watchfiles 事件驱动热重载，存盘 1~3 秒后自动生效；也可用 `plugin.control.reload()` 主动触发 |
| **看** | AI 的 `读取` / `搜索` / `执行命令` 能读 `plugins.log`，把运行结果读回对话 |

差别只在于「看不到宿主内部变量」。**插件自己的行为，全部可观测。** 这一点和源码环境没有区别。

---

## 一、闭环长什么样

有源码时的循环：

```
改代码 → 断点/热重载 → 看调试器变量 → 改
```

无源码时的循环：

```
改代码 → 热重载 → 读 plugins.log + 用自检工具查宿主状态 → 改
```

**关键差异**：你把「调试器」换成「一个自己写的自检工具」。而这个工具本身也是插件的一部分，写一次长期复用。

这就是核心方法：**把不可见的宿主状态，做成可见的工具输出。**

---

## 二、第一步：先写一个自检工具

别急着写业务功能。先花十分钟做一个 `selftest` 工具，它会成为你后面所有迭代的眼睛。

```python
# plugins/my-plugin/tools/selftest.py
"""插件自检工具：一条命令回报插件的全部关键状态。

这个工具是你的「调试器」——每次改完代码，让 AI 调它一次，
比翻日志快得多。
"""
from __future__ import annotations

from app.plugins.sdk import ToolResult, caps_for


def _cap(name):
    try:
        return caps_for(name)
    except Exception as e:
        return None


def run(**kwargs):
    lines = []
    ok = True

    # ① 插件自己在不在列表里、启用没有
    pread = _cap("plugin.read")
    if pread:
        api = pread()
        is_enabled = api["is_enabled"]("my-plugin")
        info = api["get"]("my-plugin")
        lines.append(f"插件已启用: {is_enabled}")
        lines.append(f"插件信息: {info is not None}")
        if not is_enabled:
            ok = False
    else:
        lines.append("plugin.read 能力不可用（manifest 没声明？）")
        ok = False

    # ② 我注册的工具在不在注册表里
    tread = _cap("tool.read")
    if tread:
        api = tread()
        mine = [n for n in api["names"] if n.startswith("my-plugin") or n == "selftest"]
        lines.append(f"我的工具: {mine}")
        if not mine:
            ok = False

    # ③ 我声明的能力实际能不能取到
    used_caps = ["plugin.read", "tool.read", "plugin.log"]
    for cap in used_caps:
        got = _cap(cap)
        lines.append(f"能力 {cap}: {'可用' if got else '不可用'}")
        if got is None:
            ok = False

    # ④ 组件注册数（按需扩展：卡片数、侧栏项数、命令数）
    try:
        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
        reg = UIPluginRegistry.get_instance()
        cards = [c for c in reg.get_floating_cards() if c.startswith("my-")]
        lines.append(f"我的浮动卡: {cards}")
    except Exception as e:
        lines.append(f"UI 注册表查询失败: {e}")

    return ToolResult(success=ok, content="\n".join(lines))
```

```python
# plugins/my-plugin/tools/__init__.py 不需要；每个工具文件自己暴露 register
def register(registry):
    registry.register(
        name="selftest",
        description="检查 my-plugin 自身的加载状态、工具注册、能力可用性。开发调试用。",
        parameters={"type": "object", "properties": {}},
        handler=run,
        danger="safe",
        metadata={"ui_managed": True, "no_prune": True, "no_offload": True},
    )
```

**`metadata` 三个键的作用**：`ui_managed` 不走通用流式块，`no_prune` 结果不截断，`no_offload` 不落盘。自检输出要完整看到，所以都开。

写完让 AI 调一次 `selftest`，你就有了第一条可观测链路。

---

## 三、第二步：把热重载变成即时反馈

### 自动热重载（默认就有）

存盘后 1~3 秒自动生效。改完立刻让 AI 调 `selftest`，就是一次完整迭代。

**有个坑**：如果热重载还在进行，你马上调工具会拿到旧版本。**等日志里出现重载记录再调**：

```python
# 让 AI 执行这条命令确认重载完成（Windows PowerShell）
Select-String -Path "$env:USERPROFILE\.drifox\logs\plugins.log" -Pattern "my-plugin" | Select-Object -Last 5
```

看到新的加载/重载记录，说明新代码已生效。

### 主动重载（更可控）

热重载扫不到的场景（改了 `plugin.json`、改了 `hooks/`、改了 `gateways/`），用能力主动触发：

```python
def force_reload(**kwargs):
    ctrl = caps_for("plugin.control")()
    ok = ctrl["reload"]("my-plugin", wait=True, timeout=25.0)
    return ToolResult(success=ok, content=f"重载{'成功' if ok else '失败'}")
```

`reload(name, wait=True)` 会**等重载完成**再返回，比等 watchfiles 更确定。返回 `True` 才继续下一步。

---

## 四、第三步：让 AI 读回运行结果

这是无源码 vibecoding 的关键动作。**AI 自己去看日志，而不是你复制粘贴给它。**

给 AI 的指令模板：

```
改完 plugins/my-plugin/tools/xxx.py 后：
1. 等 3 秒
2. 读 %USERPROFILE%\.drifox\logs\plugins.log 的最后 30 行，
   筛出含 "my-plugin" 的行
3. 如果有 traceback 或 "加载失败"，把错误原文贴出来并修
4. 如果没报错，调用 selftest 工具确认状态
5. selftest 返回 success=false 的话，按它列出的不可用项逐条修
```

**AI 有 `读取` 和 `执行命令` 工具，以上全自动。** 你只需要说"改完自测一遍"。

### 日志读回的实际命令

```powershell
# 最近 50 行里筛自己插件的（AI 可执行）
Select-String -Path "$env:USERPROFILE\.drifox\logs\plugins.log" -Pattern "my-plugin" | Select-Object -Last 50
```

```bash
grep "my-plugin" ~/.drifox/logs/plugins.log | tail -50
```

### 看不到自己打的日志？

1. 用了 `.debug()` → 改成 `.info()`（打包版默认 INFO 级）
2. 想看到 debug → 设环境变量 `DRIFOX_LOG_LEVEL=DEBUG` 再启动软件
3. 插件根本没加载 → 看 `plugins.log` 里的 traceback

---

## 五、四类问题各自的即时验证法

下面是「怎么在不看源码的前提下，当场判断对不对」。

### A. 插件加载了吗

```python
ctrl = caps_for("plugin.read")()
ctrl["is_enabled"]("my-plugin")     # True/False
ctrl["get"]("my-plugin")            # 插件信息对象，None = 未加载
```

配合日志：`plugins.log` 搜插件名，有 traceback 就是加载失败。

### B. 组件注册上了吗

| 组件 | 验证代码 |
|---|---|
| 工具 | `caps_for("tool.read")()["names"]` 里有你的工具名 |
| 浮动卡 | `UIPluginRegistry.get_instance().get_floating_cards()` |
| 侧栏项 | `...get_sidebar_items()` |
| 命令 | `caps_for("command.read")()` 里有你的命令 |
| 能力 | `caps_for(cap_id)` 返回非 None |

### C. 工具返回对不对

**最容易被忽略的坑**：宿主对非 `ToolResult` 返回值会自动包成 `ToolResult(True, content=str(result))`。

```python
return {"success": False, "error": "文件不存在"}   # ❌ 变成 success=True，AI 以为成功了
return ToolResult(success=False, error="文件不存在")  # ✅
```

**验证方法**：让 AI 调你的工具，然后看它的下一句话。如果它说"返回了一段字典结构"而不是"工具报告失败"，就是返回类型错了。

再加一层：在你的 `selftest` 里加个断言工具，检查返回值类型。

### D. 副作用对不对

| 副作用 | 验证 |
|---|---|
| 写文件 | AI 用 `读取` 直接看文件内容 |
| 改会话 | `caps_for("session.read")` 读回来比对 |
| 发 HTTP | 看对方响应，或抓包 |
| 弹 UI | 关掉再开，看有无残留 |

---

## 六、把「看不见的宿主状态」变成工具输出

这是无源码开发的核心技巧。宿主内部状态你看不到，但**能力池给了你读取它的窗口**。

| 你想知道 | 用哪个能力 |
|---|---|
| 现在有哪些工具 | `tool.read` → `names` / `schemas` / `get` |
| 当前会话是什么 | `session.read` |
| 输入框里有什么 | `input.read` |
| 有哪些窗口 | `window.list` |
| 当前模型配置 | `model.metadata`（不含密钥）/ `model.config`（含） |
| 有哪些插件 | `plugin.read` |
| 我声明的能力给了没 | 直接 `caps_for(cap_id)` 看返回是不是 None |
| 主题是什么 | `theme.read` |
| 事件流 | `stream.subscribe` / `ui.events` |

**做法**：把这些查询塞进 `selftest`，一次调用拿到全部上下文。AI 就不用猜了。

---

## 七、什么时候闭环会断（必须找源码环境的四种情况）

| 情况 | 为什么断 | 怎么办 |
|---|---|---|
| 插件在宿主内部崩，日志只有宿主 traceback | 看不到你的代码在第几行 | 提交 issue；或在临时目录装一份源码版对照 |
| 要做 `storages` / `serializers` / `transports` 插件 | 需要逐方法对齐宿主行为，光看行为推不出内部契约 | 这些组件文档已把方法表列全，照表实现 + 用 selftest 逐项验 |
| 要改主程序行为本身 | 那不是插件能做的 | 转 `drifox-dev`，需要源码 |
| 需要断点看局部变量 | 宿主不提供调试器 | 用 `plugin.log` 在关键位置打点，等价于 print 调试 |

**其余 90% 的插件**（工具、UI 卡片、命令、技能、主题、网关、输出方式）纯黑盒完全够用。

---

## 八、一份可复制的迭代流程

给 AI 一段固定指令，之后每次改代码都复用它：

```markdown
## 插件迭代约定

改完 plugins/<name>/ 下任何文件后，按这个顺序自测，不用问我：

1. **等 3 秒**（热重载窗口）
2. **读日志**：`%USERPROFILE%\.drifox\logs\plugins.log` 最后 30 行，筛 `<name>`
   - 有 traceback → 贴出错误原文，修完回到第 1 步
   - 有 `[VersionGate]` / `拒载` → manifest 问题，看错误提示修
3. **调 selftest 工具**
   - success=false → 按它列出的不可用项逐条修，回到第 1 步
   - success=true → 继续第 4 步
4. **触发一次真实功能**（你说的那个业务场景），看返回结果
5. **验证副作用**：用 `读取` 看文件、用能力读回状态

需要重启软件的场景（改了 plugin.json / hooks / gateways / engines / storages / serializers）：
告诉我「需要重启」，不要自己等热重载。
```

把这段放在插件的 `AGENTS.md` 里，AI 每次都会照做。

---

## 九、和源码环境相比，慢在哪

诚实说清代价：

| 环节 | 有源码 | 无源码 |
|---|---|---|
| 改代码 | 一样快 | 一样快 |
| 看新代码生效 | 热重载 1~3 秒 | 同样 1~3 秒 |
| 看运行结果 | 断点、变量监视 | **读日志 + selftest 工具**，多一次工具调用 |
| 查宿主内部状态 | 直接读源码 | **靠能力池查询**，能力没覆盖的查不到 |
| 定位宿主内部崩溃 | 看栈 | **只能看日志**，可能不够 |

**净差异**：每轮迭代多一次「调 selftest」的开销（几秒），以及遇到宿主内部问题时的排查上限。

反过来，**自检工具写一次之后，后续每轮都比翻日志快**——因为它把十个查询压缩成一次输出。

---

## 十、相关

- 能力清单与用途 → `sdk-api.md`、`manifest.md` 的能力目录
- 各组件最小模板 → `components/*.md`
- 日志文件全表 → `drifox-help` 技能的 `system-dirs.md`
- 热重载延迟表 → `testing.md` §1
- 发布前校验 → `publishing.md`
