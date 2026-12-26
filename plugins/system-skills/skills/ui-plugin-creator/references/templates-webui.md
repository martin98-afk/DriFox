---
description: Web 页面应用模式——把插件界面用 HTML/CSS/JS 写，拿资源包统一视觉语言与性能，Qt 侧只留一个继承 WebUIPage 的壳
---
# Web 页面应用：插件界面用 Web 写

> 资源包：`assets/webui/`（6 个文件，约 60KB）。**复制到你插件的 `ui/webui/`**，
> 之后它就是你的代码，随便改。
>
> 只依赖 PyQt5 和公开 `app.plugins.sdk`。`WebView` 属临时接口，发布前需在目标版本验证。

长列表可直接生成 `web-list` 模板，普通页面保留 `web`。参见[混合插件性能指南](webview-performance.md)，覆盖首开、同轮更新、快滚与文档恢复。

## 0. 什么时候选这条路线

| 判据 | 走 Web | 走纯 Qt |
|------|--------|---------|
| 界面复杂度 | 表单/列表/卡片/动画/响应式，HTML+CSS 快得多 | 几个按钮加一个表格 |
| 长列表 | 上千行要流畅滚动 | 几十行 |
| 视觉一致性 | 要跟其他插件长得一样、跟主题走 | 一次性小工具 |
| 高频重绘 | ❌ 不适合：终端逐行输出、万级树展开、逐帧 canvas | ✅ 适合 |

**硬限制**：Servo 是子进程渲染 + 像素回传（单帧上限 128MB）。内容变化稀疏的场景
（列表、表单、动画、切换）比 Qt 手绘更顺；**高频重绘反而更慢**。终端、文件大树、
本身就是浏览器的插件别走这条路线。

## 1. 复制资源包

```bash
cp -r <skills>/ui-plugin-creator/assets/webui plugins/<你的插件>/ui/webui
```

目录就位后：

```
<你的插件>/
├── .drifox-plugin/plugin.json    ← components.ui = true
├── ui/
│   ├── __init__.py               ← register_ui（不变）
│   ├── page.py                   ← 继承 WebUIPage
│   ├── view.js                   ← 你的界面逻辑
│   ├── view.css                  ← 你的样式（可选）
│   └── webui/                    ← 资源包（复制的）
└── ...
```

**必须用相对导入**（`from .webui import WebUIPage`）：宿主把 `ui/` 当包加载，相对
导入正常；`ui/` 内所有模块按前缀一起清理，热重载不会留旧代码。

**复制来的 `webui/page.py` 就是你的代码**：它的 `_CSP` 默认只放 `img-src data:`，
要显示 `https://` 远程截图改成 `img-src data: https:`。页面里 `fetch`/`import()`
跨源会被 CORS 拦（`setHtml` 文档是不透明源）——远端数据一律走 Python 侧
`net.http` 再 RPC 下发，见 pitfalls §49/§53。

## 2. 最小可运行

`ui/page.py`：

```python
from .webui import WebUIPage


class MyPage(WebUIPage):
    def rpc_list(self, keyword: str = "") -> dict:
        """JS 侧 drifox.rpc('list', {keyword}) 的落点；返回值自动转 JSON。"""
        rows = [r for r in self._rows() if keyword in r["title"]]
        return {"items": rows, "total": len(rows)}

    def rpc_delete(self, item_id: str) -> dict:
        self._delete(item_id)
        return {"ok": True}

    def build(self) -> None:
        """页面握手完成时调用（也是切回重建后重新同步状态的地方）。"""
        self.emit("data", self.rpc_list())
```

`ui/view.js`：

```javascript
const app = shell.mount({
    title: '我的插件',
    close: () => drifox.rpc('close'),
    search: {placeholder: '搜索  /', onInput: (kw) => load(kw)},
    actions: [kit.button('刷新', {icon: 'refresh', variant: 'ghost', size: 'sm', onClick: () => load()})],
});

const list = kit.list(app.clear(), {
    rowHeight: 56,
    key: (item) => item.id,
    render: (node, item) => {
        node.textContent = '';
        node.append(
            el('div', 'title grow', item.title),
            kit.button('删除', {size: 'sm', variant: 'ghost', icon: 'trash',
                onClick: () => drifox.rpc('delete', {item_id: item.id}).then(() => load())}),
        );
    },
});

function load(keyword) {
    return drifox.rpc('list', {keyword: keyword || ''}).then((data) => list.update(data.items));
}

drifox.on('data', (payload) => list.update(payload.items));   // Python 主动推
```

`ui/__init__.py` 的注册方式**与纯 Qt 插件完全一样**，不用改。

## 3. 资源包给了什么

| 文件 | 内容 |
|------|------|
| `tokens.py` | 主题 → CSS 变量：语义层 + 主题全量层 + 节奏层 |
| `kit_css.py` | 组件库样式（外壳/按钮/开关/搜索/标签页/列表/浮层/文档…） |
| `kit_js.py` | 组件库脚本 + 桥接客户端（`drifox` / `kit` / `shell`） |
| `bridge.py` | Promise RPC + 事件推送 + 帧内合并 |
| `page.py` | `WebUIPage` 基类（生命周期、内存回收、文档拼装） |

### 3.0 美学基线（与能力管理页统一）

资源包已按能力管理页的视觉基线调好；新页面直接沿用，不要再另起一套：

- **页面透明**：`WebUIPage` 已设 `WA_TranslucentBackground`，`body` 透明，底色由宿主卡片面板提供。不要在 `view.css` 给 `body` / `#root` 铺不透明底、加边框或大圆角。
- **字号**：`#root` 已设 `font-size: calc(1em - 1px)`（比正文小一号）。页面内用 em 相对字号：标题 `1.286em`、正文 `1em`、次要说明/状态 `.857em`~`.929em`。
- **外壳**：`.app` 左右 `14px`；`.app-head` `12px 0 9px`、gap `9px`；`.app-title` `1.286em` / 700 / `.03em`，前置 10px 菱形 accent 标记（圆角 3px + 光晕）；`.app-body` `14px 12px 16px 2px`（右侧留给 10px 覆盖式滚动条）。
- **搜索框**：10px 圆角、1px `--border`、`--sunken` 底；hint 用 `--text-secondary` / `.929em`；聚焦只加 `0 0 0 3px color-mix(in srgb, var(--accent) 14%, transparent)` 光晕，不改边框色。
- **按钮**：`.btn` 7px 圆角、`min-height: 32px`、`padding: 0 10px`、`.929em`；hover 只变 `--hover` 背景；关闭/图标按钮 32×32、8px 圆角、ghost 色。
- **标签页**：底部 3px 指示条；激活项 `--accent` 文字 + 底部 accent 条 + `linear-gradient(transparent, accent 12%)`。
- **卡片/tile**：11px 圆角、`--sunken` 底 + 左上 accent 11% 径向渐变；hover 边框 `--accent` + `inset 0 0 22px accent 9%` 光晕。
- **小标签/计量**：6px 圆角、`--sunken` 底、`.857em`、`--text-secondary`。
- **滚动条**：用宿主默认 10px 覆盖式，不要写 `--drifox-scrollbar-*` 自定义；滚动容器右侧留 12px。
- **浮层**：菜单/抽屉/Toast/文件列表用 `var(--surface)` 实底（不透明，保证叠在内容上可读）。
- **聚焦**：`outline: 2px solid var(--accent)`；按钮类可 `outline-offset: -2px`。

### 3.1 样式全部走变量

```css
/* ❌ 不这样写 */
.my-card { background: #212126; border-radius: 8px; transition: all .2s; }

/* ✅ 这样写 */
.my-card { background: var(--sunken); border-radius: var(--r-md);
           transition: border-color var(--dur-hover) var(--ease-hover); }
```

可用变量：

| 类别 | 变量 |
|------|------|
| 表面 | `--surface`（浮层实底）`--panel` `--sunken`（下沉层）`--hover` `--hover-strong` `--selected` |
| 文字 | `--text` `--text-secondary` `--text-muted` |
| 边框 | `--border` `--border-strong` `--divider` |
| 语义 | `--accent` `--accent-warm` `--ok` `--warn` `--danger` `--archive` `--highlight` |
| 圆角 | `--r-xs` `--r-sm` `--r-md` `--r-lg` `--r-xl` `--r-pill` |
| 间距 | `--sp-1` … `--sp-8`（4/8/12/16/20/24/32/40px） |
| 字重 | `--fw-regular` `--fw-medium` `--fw-semibold` `--fw-bold` |
| 时长 | `--dur-press`(80) `--dur-hover`(120) `--dur-exit`(170) `--dur-enter`(220) `--dur-slow`(300) |
| 缓动 | `--ease-enter` `--ease-exit` `--ease-hover` `--ease-in` |
| 阴影 | `--shadow-sm` `--shadow-md` `--shadow-lg`（只给浮层） |
| 主题全量 | `--theme-<键名>`，如 `var(--theme-tag-purple)` |

主题切换时宿主只改这些变量，你的页面自动跟着变，不需要重载。

### 3.2 `shell.mount(opts)` 统一外壳

```javascript
const app = shell.mount({
    title: '标题',                  // 头部菱形标记 + 标题
    search: {placeholder: '搜索  /', onInput: fn},   // 省略则无搜索
    actions: [node, ...],           // 头部右侧自定义按钮
    close: fn,                      // 关闭按钮（浮动卡场景接 drifox.rpc('close')）
    tabs: [{key, label, count}],    // 省略则无标签导航
    tab: 'all',
    onTab: (key) => {},
    flush: false,                   // true = 内容区去掉内边距
    panes: false,                   // true = 内容区不滚（自己管滚动）
});
app.body      // 内容区节点
app.clear()   // 清空内容区并返回它
app.setTab / setTabs / setTitle
```

内置快捷键：按 `/` 聚焦搜索。

### 3.3 `kit.*` 控件

| 工厂 | 说明 |
|------|------|
| `kit.button(label, {variant, size, icon, onClick})` | `variant`: `primary`/`ghost`/`danger`；`size`: `sm` |
| `kit.switch({checked, label, onChange})` | 真 button + `role=switch`，键盘可达 |
| `kit.search({placeholder, onInput, value})` | 内置清空按钮与叠层提示（原生 placeholder 在 Servo 会盖住 caret） |
| `kit.field({placeholder, multiline, rows, onInput})` | 输入框，同上处理 |
| `kit.tabs(items, {value, onChange})` | 标签导航；`set` / `rebuild` / `setCount` |
| `kit.chips(items, {value, onChange})` | 筛选胶囊 |
| `kit.badge(text, tone)` | `tone`: `ok`/`warn`/`danger`/`archive`/`accent` |
| `kit.list(host, {rowHeight, key, render, virtualThreshold})` | **见 §4** |
| `kit.empty({icon, title, desc, action})` | 空态 |
| `kit.loading(text)` / `kit.skeleton(rows, height)` | 加载态 / 骨架屏 |
| `kit.progress(ratio)` | 进度条，`set(0..1)` |
| `kit.pager({page, pages, onChange})` | 分页 |
| `kit.avatar({src, text, round})` | 头像 |
| `kit.grip({value, target, onChange})` | 可拖拽分隔条（键盘 ↑↓ Home End） |
| `kit.menu(x, y, items)` | 右键菜单；`items` 支持 `'-'` 分隔线、`danger`、`kbd`、`checked` |
| `kit.drawer({title, render, footer})` | 右侧抽屉 |
| `kit.toast(text, {tone, duration})` | 浮出提示 |

底层工具：`el(tag, cls, text)`、`icon(name, size)`、`fitText(node, query)`。

### 3.4 桥接

```javascript
// JS → Python：有返回值、有错误、可异步
drifox.rpc('list', {keyword: 'x'})
    .then((data) => { ... })
    .catch((err) => kit.toast(err.message, {tone: 'danger'}));

// Python → JS：订阅事件
drifox.on('data', (payload) => { ... });
```

Python 侧：

```python
def rpc_list(self, keyword="") -> dict: ...   # drifox.rpc('list', {...}) 的落点
self.emit("data", payload)                    # 推给页面
```

使用固定事件名。`emit` 同轮同名只保留最后一份快照。新模板可调用 `self.emit_rows("edits", base=old, rev=new, rows={row_id: row})` 按 ID 合并连续版本，单个 ID 发送完整行。客户端先检查版本和来源，再应用变更，详见[性能指南](webview-performance.md)。

## 4. 长列表：必须用 `kit.list`

```javascript
const list = kit.list(host, {
    rowHeight: 56,                    // 虚拟滚动时行高必须固定
    key: (item) => item.id,           // keyed 复用，不整页重绘
    render: (node, item, index) => {
        node.textContent = '';        // 复用节点，先清空
        node.append(el('div', 'title', item.title));
    },
    virtualThreshold: 200,            // 超过自动转虚拟滚动
});
list.update(rows);                    // 首次、排序、筛选、增删。行高变化可传第二个参数
// 单行原位替换时用 list.patch(index, nextRow)，换键或越界返回 false
list.isVirtual();                     // 当前是否虚拟
list.scrollToIndex(50);
```

**虚拟滚动的硬约束**（违反会出现行重叠/行距翻倍）：

1. 行高固定。虚拟行的位置只由 `translateY` 决定，内容必须单行或裁切 ——
   资源包的 `.list-item.virtual` 已经设了 `overflow: hidden` 与文字 `nowrap`。
2. **不要**给虚拟行加 `margin`、`border`（改用 `box-shadow: inset`）。
3. 行内元素不要用百分比高度。
4. **宿主自己要是定高滚动容器**：`flex:1; min-height:0; overflow:auto`（父级 `.app-body` 要改成 `display:flex; flex-direction:column; overflow:hidden`，默认的 `overflow:auto` 会让宿主 `scrollTop` 恒 0、虚拟滚动失效）。
5. **非虚拟行要 `flex:none`**：定高 flex 容器里的 `.list-item` 默认 `flex-shrink:1` 会被压扁成行重叠 → `.list > .list-item { flex: none; }`；同理筛选胶囊 `.chips .chip { flex: none; }`。
6. **行高按用户字号算**：body 字号来自主题（可能远大于 13px，例如字号档 7 时是 19px）。固定 px 行高在 19px 下三行会溢出，收紧 `line-height`（1.25~1.35）+ `overflow:hidden`，实测 `row.scrollHeight <= row.offsetHeight` 再交付。

## 4.1 keyed 列表刷新与图标稳定性

`kit.list` 按 `key` 复用 DOM 行。数据刷新不要无条件抹掉每行缓存，否则展开/折叠或状态更新会重建整页图标并产生闪烁。对展示数据提供等价比较，只有行字段变化时才重绘：

```javascript
const list = kit.list(host, {
    key: (row) => row.id,
    equal: (a, b) => Boolean(a && b && a.title === b.title && a.enabled === b.enabled),
    revision: () => themeRevision, // 仅主题真实变化时递增
    render: renderRow,
});
```

若筛选词变化影响高亮或截断，应更新可见 ``[data-fit]`` 节点的 query，或使用独立展示修订号。不要让 `revision` 在普通数据刷新时变化。头部、工具栏和页脚应复用节点。

同结构行可选用 `recycleKey(item, node)`。新建行只传 item，回收候选还会传 node。实现时检查焦点等交互状态，禁止按钮闭包捕获旧行。完整示例见 `assets/web_list/view.js`。已有插件要核对其自带的 `kit.list` 版本。

## 4.2 浮动卡、主题图标与宿主关闭状态

浮动卡页面的关闭动作需发 `closed` 信号同步 `CardManager`：

```python
from PyQt5.QtCore import pyqtSignal

class Page(WebUIPage):
    closed = pyqtSignal()

    def rpc_close(self):
        self.closed.emit()
        self.hide()
        return {"ok": True}
```

Qt 菜单图标用 SDK 的 `get_icon(name)`，不要直接构造固定 `:/icons/...` 的 `QIcon`。主题切换验证覆盖页面、菜单、图标和滚动条。

## 4.3 迁移既有插件

迁移前记录注册入口、`closed` 信号、Service 门面、命令、侧栏/工作台元数据、宿主方法、事件订阅、线程任务和能力权限。迁移后保持外部名称与签名，数据操作使用 capability API；文件选择器、项目切换等原生动作仍由 Python RPC 承接。服务门面若向宿主暴露旧属性，继续返回新页面或兼容代理。

逐页验证导入、RPC、冷加载、刷新、窗口切换、隐藏后恢复、深浅主题与卸载。高频输出、终端、逐帧内容和复杂原生操作不适合迁移。

---

## 5. 性能红线

| 规则 | 原因 |
|------|------|
| 列表 > 200 行必须虚拟滚动 | DOM 节点数恒定，与数据量无关 |
| 禁止整页 `innerHTML` 重绘 | 用 keyed 增量；`textContent = ''` 后重建是允许的（行内） |
| 动画只动 `transform` / `opacity` | 动 `width`/`height`/`top`/`background-position` 每帧重排重绘，Servo 跨进程出帧会明显卡 |
| 骨架屏用 `.skeleton` 类 | 已改成只动 `transform`（`background-position` 动画是坑） |
| Python 高频推送合并 payload | 桥接按名字去重，但事件数量本身要控制 |
| 页面不可见时自动暂停出帧 | `WebUIPage` 已接管：隐藏即暂停，8 秒后销毁 view |
| 单页内容别超 16000px | 超过 WebRender 纹理上限会 panic |

**内存**：每个网页页常驻 20~100MB。`WebUIPage` 在切走后 8 秒销毁 view，切回重建
（约 300ms）。不要自己把 view 常驻。

## 6. 必须自己接的

资源包**不提供**业务能力，以下都要你在 `page.py` 里写：

- 数据读写（走 `app.plugins.sdk` 的能力池，或插件自己的存储）
- 主题变更时的额外刷新（变量已自动更新，只有自定义绘制需要）
- 宿主接口兼容：如果替换的是既有插件，**保留原服务门面的方法签名**，
  宿主调用方一行不用改（参考 `plugins/history-manager` 的 `HistoryService`）

## 7. 调试

```bash
# 端到端验证资源包本身（不依赖宿主主窗口）
QT_QPA_PLATFORM=offscreen python -m pytest -q tests/plugins/test_webui_list_template.py
```

页面 JS 的 `console.log` 会走宿主日志。卡住时先确认：

1. `drifox.rpc` 是否 reject（看 `err.message`）
2. 指纹函数名是否为 `__drifoxConnectChannel`（宿主硬编码，不能改名）
3. 是否忘了把 `ui/webui/` 一起复制过去

## 8. 与纯 Qt 的对照

| | 纯 Qt | Web 页面应用 |
|---|---|---|
| 视觉统一 | 每个插件自己写 QSS | 资源包已统一，只用变量 |
| 长列表 | 手动虚拟化 | `kit.list` 内置 |
| 动画 | QPropertyAnimation + 逐控件调 | CSS 过渡，一行一个 |
| 主题切换 | 遍历控件 setStyleSheet | 改 CSS 变量，自动生效 |
| 调试 | 重启宿主 | 改 `view.js` 重载即可 |
| 高频重绘 | ✅ 原生绘制 | ❌ 跨进程回传有固定开销 |
