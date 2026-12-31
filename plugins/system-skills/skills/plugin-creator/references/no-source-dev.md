---
description: 无源码环境下的插件开发与自测——热重载反馈通道、日志定位、能力审计、结果正确性判据、渐进验证阶梯
---

# 无源码环境怎么开发与自测插件

**前提**：用户装的是 `Drifox.exe` + `_internal/`，主程序是编译产物，没有 `.py` 可读、不能改、不能断点调试。

这不是障碍。插件是**解释执行的明文 Python**，宿主提供了完整的运行时反馈通道。本文讲怎么用它们。

---

## 一、你的反馈通道只有这几条

| 通道 | 能看到什么 | 怎么用 |
|---|---|---|
| **热重载** | 改文件 1~3 秒后自动生效，无需重启 | 保存文件 → 触发功能 → 看结果 |
| **`plugins.log` / `all.log`** | 插件加载、注册、异常 | `%USERPROFILE%\.drifox\logs\` |
| **`[CapabilityAudit]` 日志** | 你实际用了哪些能力、有没有越权 | 同上，搜这个前缀 |
| **界面表现** | 卡片出没出来、按钮有没有反应 | 直接看 |
| **AI 对话** | 工具能不能被调用、返回什么 | 让 AI 用你的工具 |
| **`plugin.log` 能力** | 你自己的调试输出 | 代码里 `caps_for("plugin.log")` |

**没有**：断点、单步、变量监视、单元测试框架（宿主内部）。

**替代方案**：用 `plugin.log` 打点 + 日志文件查看，效果接近 print 调试。见第三节。

---

## 二、热重载：什么会生效、什么时候要重启

| 改了什么 | 生效方式 | 延迟 |
|---|---|---|
| `tools/*.py` | 自动重载 | 1~3 秒 |
| `providers/*.py` | 自动重载 | 1~3 秒 |
| `ui/` 下的卡片、渲染器 | 自动重载 | 1~3 秒 |
| `commands/*.md` | 自动生效 | 1~3 秒 |
| `skills/*/SKILL.md` | 自动生效 | 1~3 秒 |
| `agents/*.md` | 自动生效 | 1~3 秒 |
| `themes/*.yaml` | 在「设置 → 外观 → 主题风格」重选切换 | 即时 |
| `hooks/*.py` | **需重启软件** | — |
| `.mcp.json` / `.lsp.json` | **需重启软件** | — |
| `plugin.json` | **需重启软件** | — |
| `gateways/` | **需重启软件** | — |
| `engines/` / `storages/` / `serializers/` | **需重启软件** | — |

**判断改完有没有生效**：看 `plugins.log` 里有没有对应的重载记录。没有就是没扫到。

**重载失败的常见原因**：
- 模块级代码抛异常 → 整个插件不加载，日志里是 traceback
- `sys.modules` 里残留旧模块 → 在 `register_ui` 开头清理子模块缓存（模板里有这行）
- 依赖没装 → 看日志里的 `ModuleNotFoundError`

---

## 三、打点调试：用 `plugin.log` 代替 print

```python
from drifox_zero.sdk import caps_for

def my_tool(...):
    log = caps_for("plugin.log")
    log.info(f"[my-plugin] 收到参数: {args}")      # 带插件名前缀，便于过滤
    result = do_something()
    log.info(f"[my-plugin] 结果: {result!r}")
    return ToolResult(success=True, content=result)
```

**日志会落到哪**：插件自己的日志现在统一进 `plugins.log`。

宿主会把你插件的模块名归到这个文件（`_plugin_tool_<插件>_<文件>`、`drifox_rt_<组件>_<插件>_<文件>`，以及 `plugin.log` 能力产出的 `plugin.<插件名>` 记录）。宿主的插件框架日志也在同一个文件里。

**查自己的输出**：

```powershell
# Windows PowerShell —— 只看自己插件的行
Select-String -Path "$env:USERPROFILE\.drifox\logs\plugins.log" -Pattern "my-plugin" | Select-Object -Last 50
```

```bash
# macOS / Linux
grep "my-plugin" ~/.drifox/logs/plugins.log | tail -50
```

**改了日志却看不到？** 两个常见原因：

1. **用了 `.debug()`**。打包版日志级别默认 `INFO`，`debug` 直接被过滤。诊断一律用 `.info()`。
2. **需要更细的级别**：设环境变量 `DRIFOX_LOG_LEVEL=DEBUG` 再启动软件（源码版默认就是 DEBUG，打包版默认 INFO）。这是官方支持的做法，不 hack。

**日志级别**：`log.debug` / `info` / `warning` / `error`。调试期用 `info`，因为 `debug` 可能被宿主日志级别过滤掉。

---

## 四、验证能力用对了：`[CapabilityAudit]` 是硬证据

宿主在插件**首次使用某个能力**时记一行审计日志：

```
[CapabilityAudit] plugin=my-plugin cap=session.read level=low
[CapabilityAudit] plugin=my-plugin api_version>=2 但未写 capabilities，按空清单处理
[CapabilityAudit] plugin=my-plugin 未声明能力清单，按旧语义全量注入
```

**这三行的含义完全不同**：

| 日志 | 说明 | 你该做什么 |
|---|---|---|
| `cap=session.read level=low` | 正常，你在用已声明的能力 | 核对清单里确实声明了 |
| `api_version>=2 但未写 capabilities` | **危险**：你声明了 v2 却没列能力，实际什么都不给 | 补 `capabilities` 数组 |
| `未声明能力清单，按旧语义全量注入` | 兼容期，全放行但有 warning | 补 `api_version: 2` + 能力清单 |

**验证方法**：写完插件后，把功能全部跑一遍，然后：

```powershell
Select-String -Path "$env:USERPROFILE\.drifox\logs\all.log" -Pattern "CapabilityAudit.*plugin=你的插件名"
```

对照你 manifest 里声明的清单：**日志里出现的 cap 必须都在清单里**。出现了清单外的，说明代码里有绕过路径，上线后会失效。

---

## 五、验证结果在预期内：三层判据

「没报错」不等于「对了」。按这三层验：

### 第一层：调用链通没通

| 观察点 | 通过标准 | 不通过的样子 |
|---|---|---|
| 插件加载 | `plugins.log` 无 traceback | 日志里一堆红字，功能完全不出现 |
| 注册成功 | 卡片能打开 / 工具出现在 AI 工具表 / 命令能敲 | 插件"已启用"但什么都不出现 |
| 能被触发 | AI 真的调了你的工具 / 按钮有反应 | 调用没发生（condition 不匹配、权限被拒） |

### 第二层：返回值对不对

**工具类插件最容易错的地方**：返回值格式。

宿主对返回值的处理（`tool_resources` 的真实逻辑）：

```python
if isinstance(result, ToolResult):
    return result                              # 原样使用
return ToolResult(True, content=str(result))   # 其余一律包成成功+str
```

**所以返回 dict 不会报错，但会静默丢结构**：

```python
return ToolResult(success=True, content=结果, diff=diff, artifacts=files)  # ✅ 完整
return {"success": True, "content": "结果"}    # ⚠️ 变成 content=str(dict)，AI 看到 Python 字典字面量
return "结果"                                   # ⚠️ 变成 content="结果"，但 success 恒 True
```

第二种最坑：**没报错、调用成功、AI 收到的是 `{'success': True, 'content': '结果'}` 这串字面量**，它会当成普通文本理解，不会意识到这里有结构化数据。

**还有一种隐性失败**：你返回了失败但用了 dict。

```python
return {"success": False, "error": "文件不存在"}   # ❌ 变成 ToolResult(True, content="{...}")
```

宿主看不出你要表达失败，AI 会以为工具成功了。

**验证方法**：让 AI 用一次你的工具，看它下一句话是「根据工具返回…」还是「工具似乎返回了一段数据结构」。如果是后者，检查返回类型。

**另一种验证**：用 `tool.read` 能力查工具是否真注册：

```python
api = caps_for("tool.read")()
print(api["names"])          # 你的工具名在不在列表里
print(api["get"]("你的工具"))  # 看注册信息（description / parameters / danger）
```

### 第三层：副作用正确

| 类型 | 怎么验 |
|---|---|
| 写了文件 | 去文件系统看内容对不对 |
| 改了会话 | 切走再切回来，状态还在不在 |
| 发了 HTTP | 看对方的响应 / 用抓包工具 |
| 弹了 UI | 关掉再打开，有没有残留（资源泄漏） |
| 注册了定时器 | 插件禁用后还会不会继续跑（应该不跑） |

### 第三层的特殊坑：卸载后残留

插件热重载后旧实例还在跑，是插件开发最常见的隐性 bug。**验证方法**：

1. 触发你的功能（比如开了个 QTimer）
2. 在设置里禁用插件
3. 观察：定时器还在跑吗？日志还在刷吗？
4. 再启用，功能是否正常（不是重复注册了两份）

宿主会按 `plugin_name` 清理注册表条目，但**不会**清理你自己创建的 QThread、QTimer、后台线程、文件句柄。这些要在 `teardown` 或 `atexit` 里自己收。

---

## 六、渐进验证阶梯：从便宜到贵

每次改代码后，按这个顺序验，能省很多时间：

```
① 语法对不对？        → 编辑器/IDE 就有，或 python -m py_compile 本地验
② 加载成功了吗？      → 保存后看 plugins.log 有没有新 traceback
③ 注册上了吗？        → 功能入口出现没（卡片能开/命令能敲/工具在列表里）
④ 触发路径对吗？      → 用一次，看有没有进你的函数（打 log）
⑤ 返回值对吗？        → 看 AI 怎么用你的返回值
⑥ 副作用对吗？        → 去实际检查文件/状态
⑦ 卸载干净吗？        → 禁用插件后再启用，功能是否正常
```

**第 ②③ 步失败就别往下走**，先解决加载问题。日志里一定有原因。

---

## 七、没有源码时怎么排查「为什么不对」

宿主不给你源码，但给行为。用排除法：

| 症状 | 排查顺序 |
|---|---|
| 插件完全不加载 | ① `plugin.json` JSON 语法 ② `components` 声明与目录是否对应 ③ `plugins.log` 里的 traceback |
| 加载了但功能不出现 | ① `register_ui` / `register` 是否真被调用（打 log）② 注册参数对不对（如 `container` 值非法）③ 是否被 `hook_policy` / 权限拦了 |
| 工具 AI 不调用 | ① `tool.read` 查是否注册 ② `description` 写得太泛 ③ 参数 schema 不合法 ④ `danger` 等级触发授权被拒 |
| 卡片打开了但空白 | ① `context_provider` 返回值 ② 控件构造抛异常（看 all.log）③ 布局没给父控件 |
| 热重载后行为没变 | ① 该组件是否支持热重载（见第二节表）② 模块级缓存没清 ③ `sys.modules` 残留 |
| 报 `CapabilityDenied` | 能力没在 manifest 声明；按报错信息里给的修复指引补 |

**核心方法**：**在关键位置打 log，用日志还原执行路径**。没有断点，就用日志当断点。

```python
def my_entry():
    log = caps_for("plugin.log")
    log.info("[my-plugin] 进入 my_entry")          # ← 证明函数被调到了
    try:
        ...
        log.info(f"[my-plugin] 中间结果 {x!r}")    # ← 证明这步执行了
    except Exception as e:
        log.error(f"[my-plugin] 异常: {e}")        # ← 证明在这炸了
        raise
```

---

## 八、什么时候必须离开「无源码」环境

有三种情况，纯黑盒开发效率太低，该去拿源码环境：

1. **要改主程序行为**（不是插件能覆盖的）→ 那是 `drifox-dev` 的事，需要源码
2. **插件崩在宿主内部**，日志只有宿主的 traceback 看不到你的代码 → 提交 issue，或临时装一份源码版对照
3. **要做协议层/存储层插件**（transports / storages / serializers）→ 这些要逐方法对齐宿主行为，只看行为推不出来，需要读真实实现

其余 90% 的插件（工具、UI 卡片、命令、技能、主题、网关）纯黑盒完全可以开发。

---

## 九、一份最小自测清单

提交插件前逐条打勾：

- [ ] `plugin.json` 能过 JSON 解析（编辑器报不报错）
- [ ] 声明的 `components` 与目录一一对应
- [ ] `api_version: 2` 且 `capabilities` 列全了（跑一遍后对照 `CapabilityAudit` 日志）
- [ ] 插件能被加载（`plugins.log` 无 traceback）
- [ ] 每个组件能被真实触发一次
- [ ] 工具返回值是 `ToolResult` 实例，不是 dict/str
- [ ] 副作用检查过（文件写对了 / 会话存住了）
- [ ] 禁用插件后功能真的停了（没有线程/定时器残留）
- [ ] 重新启用后功能正常（没有重复注册）
- [ ] 卸载插件 → `plugin_data/<name>/` 里的数据是否该清

---

## 十、相关

- 能力清单与用途 → `sdk-api.md`、`manifest.md` 的能力目录
- 日志文件全表与排障决策树 → `drifox-help` 技能的 `system-dirs.md`
- 各组件的最小模板 → `components/*.md`
- 发布前的市场校验 → `publishing.md`
