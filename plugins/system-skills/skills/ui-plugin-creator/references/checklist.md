# UI 插件验证清单

> 本文是 `SKILL.md §7` 的完整展开。
> 开发流程见 `references/workflow.md`，常见模式见 `references/patterns.md`。

---

## 📑 目录

> 行号对应本文件当前版本，编辑后请更新。

- **1. 基础验证（每个 UI 插件必查）** — L52–L97
  - 1.1 代码质量 — L54–L58
  - 1.2 插件清单 — L59–L64
  - 1.3 注册入口 — L65–L70
  - 1.4 浮动卡片（如果用了 `register_floating_card`） — L71–L80
  - 1.5 插件闭包 — L81–L86
  - 1.6 异步操作（如果用了 worker） — L87–L97
- **2. 主题色验证** — L98–L165
  - 2.1 上下文注入 — L100–L106
  - 2.2 浮动卡片背景适配 — L107–L112
  - 2.3 字体注入（重要 — 最容易出 bug 的地方 ⚠️） — L113–L142
    - 三层策略验证 — L115–L124
    - 常见陷阱 — L125–L131
    - 验证方法 — L132–L142
  - 2.4 按钮样式工厂模式 — L143–L151
  - 2.5 常见场景 — L152–L165
- **3. 外部依赖验证（如果用了 `_vendor/`）** — L166–L193
  - 3.1 目录与文件 — L168–L174
  - 3.2 register_ui 配置 — L175–L181
  - 3.3 热重载兼容性 — L182–L185
  - 3.4 打包测试 — L186–L193
- **4. 可复用 widgets 验证（如果用了 widgets）** — L194–L202
- **5. SQLite 验证（如果读了数据库）** — L203–L217
- **6. 数据展示验证** — L218–L229
- **7. UI/UX 验证** — L230–L254
  - 7.1 布局 — L232–L238
  - 7.2 加载状态 — L239–L246
  - 7.3 关闭流程 — L247–L254
- **8. 性能验证** — L255–L276
  - 8.1 UI 线程不卡 — L257–L263
  - 8.2 内存不泄漏 — L264–L269
  - 8.3 启动不慢 — L270–L276
- **9. 跨环境验证** — L277–L286
- **10. 提交前最终检查** — L287–L308
- **11. 故障排查速查** — L309–L327
- **12. 欢迎卡片插件 tab 验证（如果用了 `register_welcome_tab`）** — L330–L388
  - 12.1 注册与渲染 — L332–L338
  - 12.2 HTML 注入约束（核心 ⚠️） — L339–L347
  - 12.3 主题适配（核心 ⚠️） — L348–L357
  - 12.4 echarts 图表验证（如果用了 ` ```echarts ` 代码块） — L358–L366
  - 12.5 功能验证 — L367–L380
## 1. 基础验证（每个 UI 插件必查）

> ⚡ 本节（代码质量 / 插件清单 / 注册入口存在性 / 浮动卡片骨架特征 / 闭包 import 扫描 /
> worker 生命周期特征 / _vendor 结构）均为**静态可判项**，已由
> `../plugin-creator/scripts/check_skill_package.py` 自动执行（在技能包目录跑
> `python ../plugin-creator/scripts/check_skill_package.py .`），人工无需重复逐项勾选。
> 以下保留原始条目供脚本未覆盖的定制场景参考。

### 1.1 代码质量

- [ ] `ruff check plugins/<plugin-name>/ui/` 通过
- [ ] `ruff format --check plugins/<plugin-name>/ui/` 通过（或已 format）

### 1.2 插件清单

- [ ] `.drifox-plugin/plugin.json` 声明了 `"ui": true`
- [ ] `name` 字段与目录名一致
- [ ] `version` 字段符合 semver（`X.Y.Z`）

### 1.3 注册入口

- [ ] `ui/__init__.py` 有 `register_ui(registry)` 函数
- [ ] 热重载兼容：清理了 `sys.modules` 中 `ui_plugin_<safe_name>.` 前缀的子模块
- [ ] 没主动删除 `__pycache__/`（让 Python 自己判断）

### 1.4 浮动卡片（如果用了 `register_floating_card`）

- [ ] 实现了 `closed` 信号
- [ ] 没有 `setMinimumHeight(400)` 之类的固定高度
- [ ] 实现了 `sizeHint()` 返回窗口高度的 85%
- [ ] 实现了 `showEvent` 安装窗口 resize 事件过滤器
- [ ] 实现了 `eventFilter` 监听 Resize 并 `updateGeometry()`
- [ ] 实现了 `set_context_provider(provider)` 方法
- [ ] 实现了 `show_card()` 调用 `_apply_latest_theme` + `_async_load_data`

### 1.5 插件闭包

- [ ] 没导入 `app.core` 或 `app.widgets` 内部的任何模块
- [ ] 用 stdlib（`pathlib` / `shutil` / `sqlite3`）做文件操作
- [ ] 用 `loguru` 做日志

### 1.6 异步操作（如果用了 worker）

- [ ] `_Worker` 类（QObject）有 `finished` / `error` 两个 pyqtSignal；若直接继承 `QThread`，勿覆盖内置 `finished`，改用 `done` / `failed`
- [ ] 每次新任务前调用 `_cleanup_worker()`
- [ ] `worker.deleteLater` / `thread.deleteLater` 都连接到 finish/error
- [ ] 重写了 `deleteLater()` 调用 `_cleanup_worker()`
- [ ] `_cleanup_worker()` 用 `wait(500)` 给超时
- [ ] `_fetch_data` 是同步函数（worker 在后台线程调）

---

## 2. 主题色验证

### 2.1 上下文注入

- [ ] 实现了 `set_context_provider(provider)`
- [ ] `show_card` 时调用 `_apply_latest_theme`
- [ ] 用 `ctx.get("colors", {}).get(key, fallback)` 而不是 `ctx["colors"][key]`
- [ ] 异常时 fallback 到 `_default_chart_colors()`

### 2.2 浮动卡片背景适配

- [ ] `_default_chart_colors()` 的 `text` / `text_secondary` 固定白色（避免黑字）
- [ ] 主题色变化时调 `show_card` 能刷新（重新拉 ctx）
- [ ] 子 widget（`_StatCard` / 图表）都实现 `set_colors(colors)`

### 2.3 字体注入（重要 — 最容易出 bug 的地方 ⚠️）

#### 三层策略验证

- [ ] **第 1 层（QFont 级联）**：`self.setFont(QFont(family, size))` — 参数用 `font_size if font_size else 14`，**不是** `0 if font_size else 0`
- [ ] **第 2 层（QSS 替换）**：`_retheme()` 中用 `re.sub` 替换 QSS 中的 `font-size` 为 `{fs}px`，因为 QSS 优先级高于 QFont
- [ ] **第 3 层（FluentLabelBase 覆盖）**：对 `StrongBodyLabel` 等，`isinstance(child, FluentLabelBase)` 时直接 `setFont(QFont(ff, fs))`

> 三层缺一不可！只做第 1 层 → QSS 的 `font-size: 11px` 保持极小；
> 只做第 1+2 层 → StrongBodyLabel 内部 `setFont()` 覆盖父级；
> 只做第 1+3 层 → 普通 QLabel 的 QSS 覆盖 QFont 级联。

#### 常见陷阱

- [ ] ❌ `QFont(family, 0)` — 字号极小，必须用真实值
- [ ] ❌ 动态创建 `_PluginRow` 等子控件后忘调 `_retheme()`
- [ ] ❌ `_make_style` 的 `font-family` 宏尾号（末尾需要分号 `;`）
- [ ] ❌ `_retheme()` 只替换 `color` 不替换 `font-size` — 文字颜色对了但字号还是 11px

#### 验证方法

```
启动程序 → 打开插件卡片
1. 插件名（StrongBodyLabel）和主界面标题字体大小一致？  → 检查第 3 层
2. 说明文字（QLabel）字号和主界面正文一致？              → 检查第 2 层
3. 动态刷新/搜索后新出来的行字号也正确？                  → 检查 _retheme() 是否调用了
```

> 详见 `patterns.md §1.4`（三层字体策略）。

### 2.4 按钮样式工厂模式

- [ ] 每个按钮类型有独立的 `_xxx_btn_style(accent)` 方法
- [ ] 按钮样式用 `_adjust_color()` 生成渐变/悬停色
- [ ] `_apply_latest_theme` 中通过 `_xxx_btn_style()` 更新按钮颜色
- [ ] 紧凑按钮（`fixedSize` < 40px 高度）用 `padding: 0 Xpx` 而非 `padding: 16px 0`
  > ❌ `padding: 16px 0` + `setFixedHeight(32)` → 文字不可见（32-16-16=0）
  > ✅ `padding: 0 10px` + `setFixedHeight(32)` → 正确

### 2.5 常见场景

| 场景 | 应该 |
|------|------|
| 深色主题 + 浮动卡片 | ✅ 文字清晰可见（白色） |
| 浅色主题 + 浮动卡片 | ✅ 文字清晰可见（白色，因为卡片背景仍偏暗） |
| 主程序主题切换 | ✅ 重新进入卡片后颜色更新 |
| ctx 缺少某 key | ✅ fallback 到默认色 |
| 插件字体和主程序不一致 | ✅ 字体由 _apply_latest_theme 注入 |

详见 `widgets-theme.md` 和 `patterns.md §1.4`。

---

## 3. 外部依赖验证（如果用了 `_vendor/`）

> ⚡ 3.1 目录结构 / 3.2 register_ui 配置为静态可判项，已由
> `../plugin-creator/scripts/check_skill_package.py` 覆盖；3.3/3.4 为运行时项，须人工实测。

### 3.1 目录与文件

- [ ] `ui/_vendor/<package>/` 下每个包都有 `__init__.py`
- [ ] 没有 `.dist-info/` 目录
- [ ] 删除了 `__pycache__/` 和 `.pyc`（减小体积）
- [ ] 是纯 Python 包，或 C 扩展包的目标平台/Python 版本完全匹配

### 3.2 register_ui 配置

- [ ] 用 `Path(__file__).parent / "_vendor"` 而非硬编码路径
- [ ] `register_ui` 开头**先清理 sys.modules** 中已缓存的 vendored 包（避免被提前 import 的同名包绕过 _vendor/）
- [ ] `register_ui` 末尾加 `assert "_vendor" in <pkg>.__file__` 或日志，确认实际加载来源
- [ ] 显式指定了 `vendor_packages` 列表（替换 `<package-a>` / `<package-b>`）

### 3.3 热重载兼容性

- [ ] 热重载后 `vendor_dir` 仍生效（`Path(__file__)` 在热重载时指向新位置，`sys.path.insert` 重复执行是安全的）

### 3.4 打包测试

- [ ] 用 PyInstaller 打包后测试：把整个 `plugins/<plugin-name>/` 复制到 `dist/<exe>/`，运行后能 `import` 第三方包并调用 API

完整模板与陷阱见 `templates-plugins.md`。

---

## 4. 可复用 widgets 验证（如果用了 widgets）

- [ ] 从 `widgets-*.md` 复制的代码**没改核心逻辑**（改了就违背了"可复用"初衷）
- [ ] 控件的 `set_colors(colors)` 都从父卡片的 `_chart_style` 注入
- [ ] 图表 `set_data(...)` 后调用了 `self.update()` 触发 paintEvent
- [ ] `paintEvent` 中每个提前 `return` 前都有 `painter.end()`

---

## 5. SQLite 验证（如果读了数据库）

- [ ] `_find_db()` 兜底到 `~/.drifox/` 用户目录
- [ ] `sqlite3.connect(..., timeout=3)` 设了超时
- [ ] `conn.row_factory = sqlite3.Row` 设为字典式访问
- [ ] SQL 用 `COALESCE(col, 0)` 包了 NULL 值
- [ ] 大字段（`messages` JSON）截断到 100k 字符防 OOM
- [ ] `finally: conn.close()` 关闭连接
- [ ] `except Exception` 返回 `{"error": str(e)}` 不抛到 UI 线程
- [ ] 14 天窗口查询用了"建标签 → 初始化 map → 查询 → 归类"模板

详见 `widgets-sqlite.md`。

---

## 6. 数据展示验证

- [ ] 数字格式化用 `_format_number()`（如 1.2k）
- [ ] 百分比格式化用 `_format_pct()`（如 85%）
- [ ] token 估算用 `_fast_estimate_tokens()`（无 tiktoken 依赖）
- [ ] 日期带星期用 `_short_weekday()` 或内联实现
- [ ] 浮点除法用 `if total > 0 else 0.0` 防除零

详见 `widgets-utils.md`。

### 6.1 极端数据矩阵（图表 / 统计卡必跑，每格截一张图）

只在真实数据上跑一遍不算验证：你看到的恰好是落在中位数上的那一份。至少跑四个极端：

| 用例 | 造数 | 通过判据 |
|------|------|---------|
| 全零 | 所有值为 0 | 刻度有 `0`、柱体不消失、不死循环 |
| 单点 | 只有 1 个数据项 | 柱宽不撑满整宽、也不细成一条线；x 标签不叠在轴上 |
| 超大值 | 最大值 148\_800\_000 | y 轴刻度完整可读、不从左侧溢出（见 `widgets-charts.md` §〇） |
| 超小值 | 全部 < 1000，含 0.3 类小数 | 不被四舍五入成全 0；百分比合计仍为 100% |
| 长文本 | 标签换成 20 字符的会话名 | 省略号截断而不是溢出卡片；悬停能看到全文 |
| 字号放大 | 宿主字号调到 150% | 行高 / 卡片高度跟着长，文字不被切（见 §2.3） |

> 最大值固定用 `148_800_000` 做快速回顾：这个值能同时暴露左边距、标签省略、刻度精度三个问题。

---

## 7. UI/UX 验证

### 7.1 布局

- [ ] 卡片宽度变化时统计卡片/图表自适应（参考 `if w >= 420` 分支）
- [ ] 标签不被裁剪（折线图 `top_margin = max_val * 0.3`）
- [ ] **Y 轴刻度不被裁切**（左边距按 `QFontMetrics` 实测，不用固定 44/52）
- [ ] 绘制与 hover 命中用同一个左边距（同一个 `_margin_left()` 方法）
- [ ] 折线图区域填充闭合路径正确（`path.lineTo(..., margin_top + chart_h)`）
- [ ] 周末 X 轴标签高亮（周一/周六/周日显示星期）

### 7.2 加载状态

- [ ] 加载中显示"读取中…"
- [ ] 加载完成隐藏加载提示
- [ ] 加载失败显示错误信息（截断到 60 字符）
- [ ] 空数据状态显示友好提示
- [ ] 刷新按钮在加载中被禁用

### 7.3 刷新不重影

- [ ] 连续刷新两次（模拟数据变化），旧数字/旧行完全消失
- [ ] 清布局用递归 `clear_layout()`：子布局（`addLayout`）里的控件也要回收
- [ ] 被清掉的控件先 `hide()` + `setParent(None)`，再 `deleteLater()`
- [ ] 离线可验：`findChildren` 数量在两次刷新后持平（旧写法会 15 → 25）

### 7.4 关闭流程

- [ ] 点关闭按钮 → 卡片隐藏
- [ ] 卡片隐藏后 `closed` 信号被发射
- [ ] CardManager 状态同步（重新打开能正常显示）

### 7.5 Web 页面（`WebUIPage`）美学基线

- [ ] 页面背景透明：`body` / `#root` 不铺不透明底、不加外框圆角，`WA_TranslucentBackground` 生效
- [ ] 未覆盖 `#root` 的 `font-size: calc(1em - 1px)`；页面内用 em 相对字号
- [ ] 按钮/搜索框/标签页/卡片沿用 `kit` 与 `tokens` 变量，不自写另一套圆角与配色
- [ ] 滚动条用宿主默认 10px 覆盖式，滚动容器右侧留 12px
- [ ] 逐项对照 `templates-webui.md` §3.0「美学基线」

---

## 8. 性能验证

### 8.1 UI 线程不卡

- [ ] 所有可能 > 100ms 的操作都在 `_Worker` 后台线程
- [ ] 数据库查询在后台线程
- [ ] HTTP 请求在后台线程
- [ ] 大文件扫描在后台线程

### 8.2 内存不泄漏

- [ ] `worker.deleteLater` / `thread.deleteLater` 连接
- [ ] 重写 `deleteLater()` 调用 `_cleanup_worker()`
- [ ] 卡片销毁时清空 `_content_layout`（`item.widget().deleteLater()`）

### 8.3 启动不慢

- [ ] register_ui 不做阻塞操作（不做网络请求/大文件读取）
- [ ] 字体、图标等资源在首次使用时加载

---

## 9. 跨环境验证

- [ ] dev 环境（`python main.py`）能加载
- [ ] 打包后（PyInstaller exe）能加载
- [ ] 用户插件路径（`~/.drifox/plugins/<name>/`）能加载
- [ ] 主程序主题切换不破坏卡片显示
- [ ] 主程序语言切换不破坏卡片显示

---

## 10. 提交前最终检查

```bash
# 1. ruff
ruff check plugins/<plugin-name>/ui/
ruff format --check plugins/<plugin-name>/ui/

# 2. 触发热重载
# 修改 plugin.json 或 ui/ 下任一文件
# 观察日志无 ImportError / SyntaxError

# 3. 实际测试
# 打开卡片 → 检查主题色 → 检查数据加载 → 检查关闭
# 多刷新几次 → 检查 worker 内存（用 memory_profiler 或观察内存）

# 4. 提交
git add plugins/<plugin-name>/
git commit -m "feat(<plugin-name>): <功能描述>"
```

---

## 11. 故障排查速查

| 症状 | 可能原因 | 见哪一节 |
|------|---------|---------|
| 卡片不显示 | `container` 错 / `default_visible` 错 | §1.4 |
| 修改不生效 | sys.modules 缓存没清 | §1.3 |
| 主题色不变 | `_apply_latest_theme` 没调 / `set_colors` 漏调用 | §2.1 / §4 |
| Worker 卡死 | `deleteLater` 没连 / `wait()` 超时太长 | §1.6 |
| 数据库锁 | `timeout=3` + 重试逻辑缺失 | §5 |
| 文字看不见 | 浮动卡片背景暗 + 黑字 | §2.2 |
| 图表不刷新 | `set_data` 后忘了 `update()` | §4 |
| 打包后 ImportError | `_vendor/` 没配置 / sys.modules 缓存 | §3 |
| 标签被裁剪 | 没算 `top_margin` / `label_y < margin_top` 没处理 | §7.1 |
| 内存泄漏 | widget 没 `deleteLater` / worker 没清理 | §8.2 |
| welcome tab 无交互 | onclick 内联 JS 引号冲突 / 用了 `<script>` | §12.2 |
| welcome tab 明暗不跟 | 没写 `prefers-color-scheme` 媒体查询 | §12.3 |

---

## 12. 欢迎卡片插件 tab 验证（如果用了 `register_welcome_tab`）

### 12.1 注册与渲染

- [ ] `mode_key` 避开系统内置 mode（`sessions` / `projects` / `changelog`）
- [ ] `render_func` 返回 **markdown 片段**（含内联 `<style>`，或 ` ```echarts ` 代码块），不依赖外部 CSS/JS 文件
- [ ] `render_func` 是同步函数，无网络/大文件读取（主线程调用）；数据查询做了模块级缓存（db mtime + 日期作 key）；耗时采集走 §12.6 异步回填
- [ ] 热重载兼容：清理了 `sys.modules` 中 `ui_plugin_<safe_name>.` 前缀子模块

### 12.2 HTML 注入约束（核心 ⚠️）

- [ ] **没有 `<script>` 标签**（innerHTML 注入的 script 不执行）
- [ ] 内容由 **Python 预渲染**（日期网格/列表等在 render_func 里拼 HTML）
- [ ] 交互用 **onclick 内联立即执行函数**：`onclick="(function(b,dl){...})(this,1)"`
- [ ] onclick 内 JS 用 `{{ }}` 双花括号转义（Python f-string 中）
- [ ] 动态值用**占位符 `.replace()` 注入**（如 `TODAY_Y` / `DELTA`），不直接拼数字
- [ ] JS 内生成 DOM 用 `createElement` + `textContent`（避免引号冲突）

### 12.3 主题适配（核心 ⚠️）

- [ ] `render_func` 签名**接收 ctx**（`lambda ctx: ...`），不丢主程序注入的主题
- [ ] 明暗优先用 `ctx["is_dark"]`（跟随 Qt 主题，theme_manager 控制）
- [ ] 判断用 `ctx.get("is_dark")` 原值，**不用 `bool()` 包裹**（`bool(None)`=False 会误判浅色）
- [ ] ctx 缺失时回退 `@media (prefers-color-scheme: dark)`（仅兜底，OS 亮色 + Qt 暗色不生效）
- [ ] 必要文字颜色加 `!important`（防骨架 CSS 覆盖）

> ⚠️ `prefers-color-scheme` 跟随 OS 而非 Qt 主题，**不能单独依赖**。

### 12.4 echarts 图表验证（如果用了 ` ```echarts ` 代码块）

- [ ] 图表渲染出来（`window.echarts` 存在 → DriFox ≥ 0.4.15 / `_SKELETON_CACHE_VERSION >= 9`）
- [ ] JSON 中**无 JS 函数**（`formatter` 用字符串模板 `"{value}M"`；数据 Python 侧预缩放）
- [ ] 图表明暗适配：色板随 `ctx["is_dark"]` 切换（重启 Qt 主题验证）
- [ ] 宽度自适应：卡片缩放时图表 resize（ResizeObserver）
- [ ] 无数据时返回纯 markdown 提示行，不输出 echarts 代码块
- [ ] 多个图表纵向堆叠正常（每个代码块独立渲染，height 固定 400px）

### 12.5 功能验证

```
启动程序 → 欢迎卡片出现新 tab
1. tab 标签文字显示正确？           → label 参数
2. 内容渲染正确（无 JS 报错）？      → 控制台无错误
3. 点击导航（‹/›）能切换？          → onclick 内联 JS 生效
4. 明暗主题切换颜色跟随？           → ctx["is_dark"] 注入生效（重点：Qt 暗色 + OS 亮色也生效）
5. echarts 图表渲染 + 明暗 + 宽度自适应？ → §12.4
6. 重启后 tab 记忆恢复？            → welcome_plugin_tab 字段
7. 插件热重载无异常？               → sys.modules 前缀清理
```
### 12.6 异步回填与线程归属（如果用了后台采集）

- [ ] `UIEventBus.publish` 只在 GUI 线程调用；worker 线程没有直接 publish（publish 是**同步直调**，订阅者会在 worker 线程碰 QWidget/QWebEngine）
- [ ] worker 线程没有直接操作 QWidget / 共享 Servo QProcess；只做 DB/HTTP/文件扫描
- [ ] 接收者 `QObject`（`_Bridge`）在 GUI 线程构造；跨线程信号显式 `Qt.QueuedConnection`
- [ ] 一次采集只通知一次：`done`/`failed` 互斥（勿用 `finished` 覆盖 QThread 内置信号），`_pending` 按 window_id 去重，缓存签名不变不刷新
- [ ] 投递排到下一轮事件循环（`QTimer.singleShot(0, ...)`），不在 render_func 栈内同步重入
- [ ] 极速回填优先判断 `card._welcome_mode == mode_key` 后调 `card.set_welcome_mode(mode_key)`，走卡片自身 `_pending_welcome_md` 队列
- [ ] 旧宿主兼容：`_welcome_card_cache` / `set_welcome_mode` 用 `getattr` 守卫，拿不到回退 `EV_WELCOME_TAB_REFRESHED`，旧回调不失效
- [ ] 单次通知没有造成 `render_func → start_fetch → deliver → render_func` 自激循环（缓存命中只渲染不投递）

#### 12.6.1 四条必测路径

- [ ] **快采集回填**：采集在首次渲染栈内完成（延迟设 0ms），仍显示真实数据，不是永久占位
- [ ] **慢采集回填**：先占位后替换，无闪动/重影，只刷新一次
- [ ] **新建标签页**：新窗口 tab 直接读到缓存，或自行采集后回填
- [ ] **隐藏后切回**：内容为最新，无旧占位残留

> 线程模型与可复用代码见 `templates-welcome-tab.md` §8.6；完整模板与踩坑见该文件。

---

## 13. 输入框按钮 / 剪贴板 / 覆盖窗验证（如果用了 `register_input_button`）

### 13.1 按钮与提示

- [ ] 按钮出现在锚定位置（`before:new_session` 等）；锚点缺失降级末尾不报错
- [ ] 深浅主题切换图标都可见（`icon_path` + `icon_light_path` 两套 SVG）
- [ ] 成功/失败提示用 **InfoBar**（`parent=main_widget`）；**禁用 QToolTip**（DriFox 内不显示）
- [ ] 重复点击不叠加（单实例防护）；热重载后按钮仍在

### 13.2 剪贴板类（核心 ⚠️）

- [ ] 写图用 `clipboard().setImage(img.toImage())`，**禁用 `setPixmap`**
- [ ] 复制后在 DriFox 输入框 Ctrl+V **有反应**（变附件芯片）——"提示有了但粘不出来"
  就是 setPixmap 的同进程 QPixmap 回读坑（详见 `templates-entries.md` §9.3）
- [ ] 跨应用粘贴（画图/微信）内容与尺寸正确

### 13.3 全屏覆盖窗类（详见 `patterns.md` §10）

- [ ] Esc / 右键 / 误触（<4×4px）三种取消路径均**无残留置顶窗**
- [ ] 遮罩存活时再次点按钮不叠加（先关旧窗）
- [ ] 高 DPI 屏（150%）截图/选区像素尺寸与屏幕实际区域一致
- [ ] `WA_DeleteOnClose` + 模块级引用 `destroyed` 清理；on_click 异常路径必关窗

### 13.4 测试要点

- [ ] 插件单测用 `importlib.util.spec_from_file_location` 加载（plugins/ 非 Python 包）
- [ ] 拖拽模拟用 `QMouseEvent + sendEvent`（`qtbot.mouseMove` 在未 show 的 widget 上不派发）
- [ ] lint 关卡是 **ruff**；`npx pyright` 默认配置是基线噪音，不当硬关卡

---

## 14. 标题栏常驻 tab / 右侧工作台页验证（如果用了 `register_titlebar_tab` / `register_workbench_tab`）

### 14.1 标题栏常驻 tab（参考：team-board）

- [ ] tab 出现在标题栏，label 正确，点击唤出对应卡片
- [ ] **推荐 `primary_entry` 声明式**：`register_floating_card(metadata={"primary_entry":
      {"kind": "titlebar", ...}})`，框架生成回调（懒创建 + 宿主解析 + 可见性检查单点承载）；
      手写 `on_click` 仅作兼容路径，写时必须走 `toggle_floating_card`，
      不能用 `card_manager.show_card`（懒创建实例，show_card 首次点击静默失败）
- [ ] tab 图标注意：`CustomTabButton` 无 icon_light 主题感知 → 深色主题下深色描边图标
      不可见，**纯文字更安全**
- [ ] full 卡：`container="full"` + `hide_sidebar=True`（入口只有标题栏 tab，
      侧边栏不重复列出）。⚠️ `full_card=True` 是全仓零消费方的遗留键，写了不生效
- [ ] 如果不想要常驻 tab：删 `primary_entry` 和 `hide_sidebar`，改
      `metadata={"sidebar_group": "custom"}`——入口进左侧栏「插件扩展」区，点开时由
      full 卡显隐事件挂可关闭的临时 tab（`agent_trace` / `assistant_hub` 即此形态）。
      内置插件默认归 system 常驻区，`sidebar_group="custom"` 必须显式写，漏写就跑到
      侧栏常驻区
- [ ] 已可见时点 tab 不闪（框架回调已内置「已可见忽略」；手写时先查 `is_card_visible`，
      语义"切到该 tab"）
- [ ] Tab 模式宿主是 TabManagerWindow：框架回调已做宿主解析；手写时直接用
      `UIPluginRegistry.toggle_floating_card`
      （内部已处理宿主解析），别自己遍历 main_widget

### 14.2 右侧工作台页（参考：system/ui/_worktree_page.py、_artifacts_page.py）

- [ ] `register_workbench_tab(plugin_name, page_id, label, widget_class, priority, metadata)`
      同 page_id 高优先级覆盖；`worktree` / `artifacts` 是保留槽位 id
- [ ] widget_class 是 QWidget 子类，懒实例化；构造期别做重 IO（数据读取放 show 后/异步）
- [ ] 宿主上下文经 `context["backend"]`、`context["working_dir_changed_callback"]` 注入
- [ ] 注册失败降级：try/except + 占位页提示（system/ui 同款模式），不拖垮其他组件
- [ ] 卸载后槽位显示占位页，无崩溃
- [ ] 页面根布局 `setContentsMargins(1, 0, 1, 1)`：外框 1px 描边在页面左右下三边仍可见
      （外框 `_ThemedPanel.paintEvent` 自绘、外框布局零边距，铺满即被盖，见 pitfalls.md §40）
- [ ] 区分 `register_workspace_page`（Phase G 工作区面板页面槽，order_hint 升序，
      icon 深浅两套）——两者是不同扩展点，按目标面板选对

### 14.3 其他扩展点速查（用到再读 registry 源码）

| 扩展点 | 一句话 | 参考实现 |
|--------|--------|----------|
| `register_sidebar_item` | 侧边栏插件项（与 floating card 解耦） | UIPluginRegistry:724 |
| `register_context_menu_action` | 消息卡/tab 右键菜单项 | UIPluginRegistry:933 |
| `register_settings_card` | 设置面板插件卡片（priority 覆盖 E1 自动卡） | prompt-enhancer |
| `register_tag_renderer` | 消息内标签卡渲染（persona tag 等） | assistant_hub |
| `register_welcome_action` / `register_mention_provider` | 欢迎页动作 / @提及提供者 | UIPluginRegistry:557/603 |
| `register_window` | 插件独立弹窗（模板见 `templates-window.md`） | `plugins/ui-slots-demo/` |
| `register_footer_action` / `register_footer_stat` | 消息卡片按钮 / 页脚信息项（模板见 `templates-card-slots.md`） | `plugins/ui-slots-demo/`、agent_trace |

> 标题栏 tab 模板见 `templates-entries.md`；工作台页模板见 `templates-workbench.md`。

---

## 15. 独立弹窗 / 消息卡片槽位验证（用了 `register_window` / `footer_action` / `footer_stat` 时）

### 15.1 独立弹窗（参考：plugins/ui-slots-demo）

- [ ] 左侧插件栏出现条目；点击**开/关切换**（未开→打开前置；已开→关闭）
- [ ] 右键菜单有「弹出」（card 条目还应有 下/左/右/替换 方位项）
- [ ] 标题栏可拖动、最小化/最大化/关闭可点（内容页没盖住标题栏——自建
      FramelessWindow 时布局顶部留 `titleBar.height()` 且 `titleBar.raise_()`，坑见 pitfalls §20）
- [ ] **内容页数据加载走 `show_card()`**：打开即有数据+样式，不出现「黑块/空白」
      （坑见 pitfalls §19）；`__init__` 里不做重加载
- [ ] 上下文取色走 ctx + fallback（深浅主题切换后窗口内容不误色）
- [ ] 关窗后重开：单例语义正确（旧实例已销毁、新实例正常），无幽灵窗口
- [ ] 插件卸载 / 应用退出后窗口全部销毁，无残留
- [ ] `group="system"/"custom"` 分组符合预期（不传=跟随插件归属：仓库内置→常驻区，用户插件→自定义折叠区；条目右键「固定到常驻区」可手动覆盖且优先于本参数）

### 15.2 消息卡片槽位（参考：plugins/ui-slots-demo、agent_trace）

- [ ] `role="user"` 按钮出现在**用户气泡底部操作行、内置复制/撤销/删除左侧**
      （26px，hover 随容器浮现）
- [ ] `role="assistant"`（默认）按钮出现在助手页脚按钮组（与分支/复制同排）
- [ ] `role="both"` 两端都出现
- [ ] `on_click(ctx)` 能拿到 `ctx["card"]`（`get_plain_text()` 有内容）
- [ ] `footer_stat` provider 纯内存快速返回；本条不适用时返回 `None`（信息项与 `·` 分隔点一起隐藏）
- [ ] 深浅主题图标两套都给了（`icon_path` + `icon_light_path`）

---

## 16. 视觉自优化闭环（模拟数据 → 真实截图 → 量化归因）

> 适用：调样式、改布局、重做卡片这类「代码全绿但观感可能很丑」的任务。
> 本仓实战一次把窄屏整页滚动（1449→896）、Markdown 排版失控、按钮抖动全部当场抓出。

### 16.1 循环（跑 2~3 轮再交付）

```
① 合成快照 → ② 独立预览进程 → ③ 连续截图 → ④ 读图 + 读数字 → ⑤ 改代码 → 回到 ②
```

1. **合成快照**：造一份与真实数据结构完全一致的假数据（含长标题、超长路径、空态），
   绝不触发真实业务（值班、发评论、上传、扣费）。演示数据必须在交付时说明来源。
2. **独立预览进程**：`preview.py` 里 `importlib` 载入插件模块 + 创建 QApplication，
    **不启动主程序**，因此不会碰调度器、MCP、网络。
3. **一个进程连拍全部用例**：`QTimer.singleShot(250, ...)` 里 `widget.grab().save()`，
   存完再排下一个用例；不要每张图重启一次（启动耗时且状态不一致）。
4. **用例矩阵**：深/浅 × 宽(≥1000)/窄(≈620)/极窄(≈460) × 有内容/空态，至少覆盖 5 张。
5. **每张图旁边打印数字**（下方 16.2），图用来判断观感，数字用来定位根因。
6. **改完重拍**，与上一轮同尺寸对比；只看新图看不出「变好了多少」。

macOS 必须带平台前缀，且 `bash` 工具不支持 `VAR=val cmd` 写法，用 `env`：

```bash
env QT_QPA_PLATFORM=cocoa python3 .drifox/<task>/preview.py
```

### 16.2 每张截图必打印的四组数字

```python
print(name, "窗口", widget.width(), widget.height(),
      "页面", page.width(), page.height(),                       # 是否虚高
      "横向溢出", scroll.horizontalScrollBar().maximum(),          # 必须 0
      "面板/建议", panel.height(), panel.sizeHint().height(),      # 谁在抬高度
      flush=True)
```

- `page.height() > 窗口高` 且内容不满 → 有隐藏控件在抬 `sizeHint`（pitfalls §36）。
- `横向溢出 ≠ 0` → 有控件设了固定 px 宽或 `sizeHint` 不收缩。
- `panel.height() < sizeHint` 被压扁 → 下次 resize 可能裁切内容。

### 16.3 截图之外的三条硬验证

- [ ] 状态切换前后**几何相等**（按钮宽度、工具栏高度）：`show()` + `processEvents()` 之后比，
      未 show 的控件没有真实几何，断言会假通过（pitfalls §38）
- [ ] 真实 worker 回调走对渲染器：`QEventLoop` + 定时器轮询「线程已归零」，
      断言状态复位、按钮恢复、数据确实渲染 —— 只 mock `_start_worker` 抓不到「结果交给错渲染器」
- [ ] 主题上下文抛异常时卡片仍可打开（宿主切换窗口期间 provider 会炸）：

```python
card.set_context_provider(lambda: (_ for _ in ()).throw(RuntimeError("切换中")))
card.refresh_style()          # 不应抛
```

### 16.4 交付纪律

- 预览脚本与截图放任务目录（如 `.drifox/<task>/`），**不进插件安装物**；交付后清理临时脚本，只留截图证据。
- 改的是源码仓库、跑的是开发宿主副本时：先 `cmp`/AST 比对确认副本无独立改动，再覆盖同步，最后 `cmp` 复核。
  绝不对运行副本做「就地手改」。
- 交付话术区分「截图验证了观感」与「真实业务跑通了」：没跑真实值班就不要说「已确认可用」。
- [ ] 卸载插件后按钮/信息项消失（`unload_plugin` 幂等清理）