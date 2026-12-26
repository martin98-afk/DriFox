---
description: 混合 UI 插件开发流程——QWidget 壳 + 宿主 SDK WebView（Servo）+ QWebChannel 桥 + 前端 JS，含真实案例的结构与坑
---

# 混合 UI 插件：Qt 宿主壳 + Servo WebView 前端

> 当前标准发行包使用 Servo。新插件一律 `from app.plugins.sdk import WebView`（`setHtml(html)` / `setHtml(html, baseUrl)` / `setUrl(url)`）。**不要导入 `PyQt5.QtWebEngineWidgets` 里的 `QWebEnginePage` / `QWebEngineSettings`**：插件 import 代理会直接 `ImportError`「使用了尚未适配 Servo 的接口 …」。新插件照抄 §3.1；下文带「旧 QtWebEngine」标注的段落（QWebEngineProfile、自定义 Page、Chromium 83）只用于识别与迁移旧插件。
> 接口及旧插件自动路由范围见 `docs/plugins/ui-workspace.md`「插件 WebView」。
> 参考实现：`drifox-plugins2/plugins/music-studio`（工作台浮动卡）、`plugins/terminal`（工作台页签 + 工具）。
> 纯 Qt 控件插件看 `ui-plugin-creator/references/templates-cards.md`，本文只讲混合形态多出来的那几层。

## 首开、长列表和跨端刷新

新建普通页面可直接使用 `web` 模板。虚拟列表用 `web-list`，保留生成的桥即可，跳过下文的手工装配步骤。安装版通过 `plugin_workspace` 查询 `{"action":"guide","components":["ui"],"ui":"web-list"}`。同一份[性能指南](../../ui-plugin-creator/references/webview-performance.md)也适用于自行搭桥的插件，先确认版本、合并语义、文档生命周期和重新同步策略。

## 0. 何时选这条路线

| 判据 | 走混合 | 走纯 Qt |
|------|--------|---------|
| 界面复杂度 | 列表/滚动/响应式布局/动画，HTML+CSS 一天能写完的 | 几个按钮加一个表格 |
| 依赖 JS 生态 | xterm.js、播放器、图表库等没有 Qt 等价物 | 无 |
| 迭代方式 | 改样式不用重启宿主（改 web/ 刷新页面） | 改一次重载一次 |
| 成本 | 多一层桥接协议 + WebEngine 生命周期 | 零桥接 |

判据只有一条：**前端复杂度是否超过桥接成本**。两个案例都远超。

## 1. 目录骨架

```
<plugin>/
├── .drifox-plugin/plugin.json   ← components.ui=true + capabilities + module_prefixes
├── __init__.py                  ← 包标记（可空）
├── ui/
│   ├── __init__.py              ← register_ui，只注册不实现
│   ├── card.py | page.py        ← QWidget 壳：SDK WebView（Servo）+ QWebChannel
│   └── bridge.py                ← QObject 桥：唯一跨语言面
├── <core_pkg>/                  ← 纯 Python 业务（禁 import PyQt）
│   ├── shell.py / tasks.py      ← terminal 的 PTY 与任务表
│   └── providers/ store.py      ← music-studio 的音源与持久化
├── tools/*.py                   ← 可选：与 UI 共享 <core_pkg> 状态
├── web/
│   ├── index.html | terminal.html
│   ├── bridge.js                ← Promise 包装层
│   ├── *.js / styles.css
│   └── vendor/                  ← 第三方 JS + LICENSE（随插件分发）
└── tests/preview.py             ← 独立预览进程（不依赖宿主）
```

`<core_pkg>` 是插件私有的顶层包，必须与目录名区分（`music_studio_core`、`drifox_terminal`），并在 manifest 声明：

```json
"module_prefixes": ["music_studio_core"]
```

**判据**：插件往 `sys.modules` 塞过与目录名不同名的一级包时才需声明。不声明 = 热重载/卸载时摘不掉这个包，改完 `<core_pkg>` 里的代码宿主仍跑旧逻辑。`ui/` 与 `tools/` 由两个不同 loader 加载，共享状态只能靠这个包（见 §7.1）。

**必须用绝对导入，不能用相对导入**。宿主把 `ui/` 当顶层包加载（`ui_plugin_<name>`），`from ..core import x` 会抛 `attempted relative import beyond top-level package`。两个案例都在文件开头把插件根目录塞进 `sys.path`，再按顶层包名导入：

```python
import sys
from pathlib import Path

_PLUGIN_ROOT = str(Path(__file__).resolve().parents[1])
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from music_studio_core.store import Store      # 不是 from ..core.store
```

只在 `ui/` 内部用到的存储/模型可直接放 `ui/store.py`，用同包相对导入 `from .store import Store`；不需要 `module_prefixes`，也不会触发越界。跨 `ui/` 与 `tools/` 共享才走上面的 `<core_pkg>`。

## 2. 五层职责边界

| 层 | 文件 | 职责 | 禁止 |
|----|------|------|------|
| 注册 | `ui/__init__.py` | `register_ui` 里只调 registry | 写业务逻辑、建 WebEngine |
| 壳 | `ui/card.py` / `page.py` | QWidget 布局、WebEngine 装配、生命周期、主题注入 | 写网络请求、解析业务数据 |
| 桥 | `ui/bridge.py` | `@pyqtSlot` 方法 + 信号；参数/返回值序列化 | 在槽里做阻塞 IO |
| 业务 | `<core_pkg>/` | 网络、存储、进程、解析 | `import PyQt5` |
| 前端 | `web/` | 渲染与交互 | 直接访问宿主对象（只能走桥） |

边界铁律：**桥是唯一跨语言面**。前端拿不到 `QApplication`、拿不到文件系统，所有能力必须由桥显式暴露。

## 3. 开发顺序（七步）

```
① 定扩展点 → ② 写 core + 命令行验证 → ③ 写 web + mock 数据
→ ④ 写壳与桥接上真数据 → ⑤ 独立预览连拍 → ⑥ 宿主内验证 → ⑦ 打包发布
```

**②③ 先于 ④** 是关键。业务逻辑和界面都能脱离 Qt 跑通，桥只做参数搬运，出问题能立刻定位在哪一层。music-studio 的 `<core_pkg>` 与 `web/` 都能独立运行，`ui/` 只占全部代码的三分之一。

### ① 定扩展点

| 形态 | 注册方法 | 落位 | 自动获得 |
|------|---------|------|---------|
| 工作台浮动卡 | `register_floating_card(container="right")` | 工作台动态 tab | `/<card_id>` 命令、侧栏项（默认进侧栏，`metadata["sidebar_group"]="custom"` 收进「插件扩展」弹窗）、`show_card()` 调用 |
| 工作台页签 | `register_workbench_tab(page_id=...)` | 工作台常驻页 | `/<page_id>` 命令、`metadata["order_hint"]` 排序 |
| 独立弹窗 | `register_window(...)` | 顶级窗口 | 左侧插件栏开关、右键「弹出」 |

两者都能承载 WebEngine，差别在生命周期语义：浮动卡实例由 registry 按 `window_id + card_id` 缓存，关 tab 只摘不销毁；工作台页签由面板 reconcile，热重载时按 `force_plugin` 精准重建。

### ⑤ 独立预览（必做）

`tests/preview.py` 是这条路线最有价值的设施：不启动宿主，直接构造卡片、连拍截图、dump 页面状态。

```bash
python tests/preview.py --width 420 --shot /tmp/shot.png --wait 6
```

独立预览创建 QApplication 后即可构造 SDK 视图，开发环境需已构建 Servo 宿主。

```python
from PyQt5.QtWidgets import QApplication
from app.plugins.sdk import WebView

app = QApplication(sys.argv)
view = WebView()
```

插件目录不是 Python 包，用 `importlib.util.spec_from_file_location` 注册成包，相对 import 才生效：

```python
spec = importlib.util.spec_from_file_location(
    "ui_plugin_music_studio", PLUGIN_DIR / "__init__.py",
    submodule_search_locations=[str(PLUGIN_DIR)],
)
```

截图后顺手 dump 页面内部状态，比看像素快：

```python
card._view.page().runJavaScript(
    "JSON.stringify({errors: window.__errors || [], ready: !!window.__musicResolve,"
    " tracks: document.querySelectorAll('.track-row').length})",
    lambda r: print("[preview] page state:", r),
)
```

## 3.1 Servo WebView 装配骨架（新插件照抄）

```python
import re
from pathlib import Path
from PyQt5.QtWebChannel import QWebChannel
from app.plugins.sdk import WebView
from .bridge import MyBridge          # 同 ui/ 包（见 §1）；或 sys.path 方案

def _document() -> str:
    web = Path(__file__).resolve().parents[1] / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    css = (web / "styles.css").read_text(encoding="utf-8")
    js = (web / "app.js").read_text(encoding="utf-8").replace("</script>", "<\\/script>")
    html = re.sub(r'<link\b[^>]*href=["\']\.?/?styles\.css["\'][^>]*>',
                  lambda _: "<style>" + css + "</style>", html, flags=re.IGNORECASE)
    return re.sub(r'<script\b[^>]*src=["\']\.?/?app\.js["\'][^>]*>\s*</script>',
                  lambda _: "<script>" + js + "</script>", html, flags=re.IGNORECASE)

def _ensure_view(self) -> None:
    try:
        view = WebView(self)
        bridge = MyBridge(view)
        channel = QWebChannel(view)
        channel.registerObject("myapp", bridge)   # JS: channel.objects.myapp
        view.page().setWebChannel(channel)        # 先设 channel，再 setHtml
        view.loadFinished.connect(self._on_load_finished)
        view.setHtml(_document())
        # self._layout.addWidget(view) / replaceWidget(占位, view)
        self._view = view
    except Exception as e:                        # 必须兜住，否则永远停在占位
        self._placeholder.setText("加载失败：\n" + str(e))
        logger.exception(f"[my-plugin] 创建 WebView 失败: {e}")
```

要点：

- 只导 `from app.plugins.sdk import WebView`（宿主 `app.widgets.plugin_webview.WebView`，内部跑 Servo）。`from PyQt5.QtWebEngineWidgets import QWebEngineView` 会被插件 import 代理改指向同一个 SDK WebView；`QWebEnginePage` / `QWebEngineSettings` / `QtWebEngineCore` 会被直接拒绝（`ImportError`）。
- `view.setHtml(html)` 会把 HTML 里的 `<script src="qrc:///qtwebchannel/qwebchannel.js"></script>` 替换为内联 `web_channel_script()`，并给本地文档注入通道自举脚本。这个标签要原样写进 `index.html`，不要自己引 CDN/本地 qwebchannel.js。
- 本地 CSS/JS 推荐像上面那样内联成单文档（`setHtml(html)` 无 baseUrl，不依赖 `file://` 子资源/ESM 加载）；`app.js` 里（如字符串常量）不要直接出现 `</script>`，`_document()` 里的 `.replace("</script>", "<\/script>")` 会转义成等价写法，避免内联时提前闭合 `<script>`。
- `setHtml(html, QUrl.fromLocalFile(str(web) + os.sep))` 会插入 `<base>` 解析相对资源；多文件 ESM 在 Servo 本地文档里的支持未经完整验证，桥接页优先单文档内联。
- JS 侧 `new QWebChannel(qt.webChannelTransport, ch => ...)` 拿 `channel.objects.myapp`；顺序必须是先 `view.page().setWebChannel(channel)` 再 `setHtml`。
- SDK WebView 没有 `QWebEnginePage.acceptNavigationRequest` / `QWebEngineProfile` / `QWebEngineSettings` 这些扩展点；外链交 `QDesktopServices.openUrl` 或前端处理。

## 4. 桥接契约（QWebChannel）

### 4.1 两种调用模式

```python
# 同步：数据都在本地，直接返回 JSON 字符串
@pyqtSlot(result=str)
def bootstrap(self) -> str:
    return json.dumps({...}, ensure_ascii=False)

# 异步：任何可能阻塞的操作，立即返回 request id，结果走信号
@pyqtSlot(str, result=str)
def search(self, keyword: str) -> str:
    rid = self._next_id()
    self._run_async(rid, lambda: provider.search(keyword))
    return rid
```

**绝不能在 `@pyqtSlot` 里做网络/磁盘/进程等待**。槽跑在 GUI 线程，2 秒一轮的轮询能把整个界面卡死（music-studio 扫码登录实测如此，表现为「扫码后没反应」）。

### 4.2 结果回传

```python
resultReady = pyqtSignal(str, str)   # (request_id, json_payload)

def _emit(self, request_id: str, payload: dict) -> None:
    if self._closed:
        return
    try:
        self.resultReady.emit(request_id, json.dumps(payload, ensure_ascii=False))
    except RuntimeError:
        # C++ 对象已删（插件卸载/页面销毁），正常竞态，静默丢弃
        self._closed = True
```

### 4.3 JS 侧三个必踩的坑

**坑一：Qt 5.15 把带返回值的方法包成 Promise。**

```js
// 错：requestId 是 "[object Promise]"，与宿主回传的 "r1" 永远匹配不上
const rid = bridge.search(kw);

// 对：await 解包（微任务，同一 tick 完成，早于任何跨进程回传）
const rid = await unwrap(bridge.search(kw));
```

**坑二：结果可能从两条路径到达，类型不同。**

QWebChannel 直接把信号投递给 JS 时 payload 是 **JSON 字符串**；Python 侧再转投一次时是**已解析对象**。JS 必须两种都兼容，且**不能两条都接**（同一请求会 resolve 两次）：

```js
window.__musicResolve = (requestId, payload) => {
  let data = payload;
  if (typeof data === 'string') data = JSON.parse(data);   // 两条路径都兼容
  ...
};
```

**坑三：Promise 必须有超时。** 宿主异常时不回传，前端会永久挂起。统一 30s reject。

完整 Promise 包装层（`web/bridge.js`）：

```js
const pending = new Map();   // requestId -> {resolve, reject, timer}

async function call(method, ...args) {
  const b = await init();
  const requestId = await unwrap(b[method](...args));
  if (!requestId || typeof requestId !== 'string') throw new Error(`${method} 未返回请求 id`);
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      if (pending.has(requestId)) { pending.delete(requestId); reject(new Error('请求超时')); }
    }, 30000);
    pending.set(requestId, { resolve, reject, timer });
  });
}
```

### 4.4 推送模型（Python → JS）

宿主主动通知用信号，JS 侧 `connect`：

```python
audioEvent = pyqtSignal(str)        # JSON 字符串
themeChanged = pyqtSignal(str)
```

```js
bridge.audioEvent.connect(payload => handle(JSON.parse(payload)));
```

**不要用 `runJavaScript` 做高频推送**（进度条、日志流），跨进程调用开销远高于信号。

## 5. 生命周期与资源

### 5.1 懒建 WebEngine

工作台会**预挂载所有插件页**。构造期建 WebEngine 白付 100~500ms 主线程开销，用户可能根本不会打开这个页。

```python
def showEvent(self, event):
    super().showEvent(event)
    if not self._booted:
        self._ensure_view()      # 首次真正可见才建
```

构造期只建骨架（占位 QLabel），`_ensure_view` 里再装配 view/page/channel/bridge。

### 5.2 关 tab 不触发 closeEvent

宿主关闭工作台卡片 tab 走的是 `panel.close_card_tab` → `widget.setParent(None)`，**不会**触发 `closeEvent` 或 `deleteLater`。要感知摘除只能挂 `QEvent.ParentChange`：

```python
def event(self, ev):
    from PyQt5.QtCore import QEvent
    if ev.type() == QEvent.ParentChange and self._booted:
        # ParentChange 发出时 parent() 可能还是旧值，延后一拍再判断，
        # 否则「换父」会被误判成「摘除」而提前释放
        QTimer.singleShot(0, self._release_if_orphaned)
    return super().event(ev)
```

只处理「从有父到无父」一个方向：挂载时也会发 ParentChange（None → panel），那种情况不能释放。

宿主侧还有一层防护（`workbench_panel.close_card_tab`）：含 `QWebEngineView` 的页面在**可见态**被 `removeWidget` 摘出栈，会同步触发 Chromium 绑定层销毁链（`Qt5WebEngineWidgets.dll` 经 ctypes/libffi 读 0x0 → ACCESS_VIOLATION）。宿主已改为「先 `hide()` + `setParent(None)` 再摘栈」，插件侧不需要额外处理，但**不要试图在 ParentChange 里同步销毁 view**，那会绕开这层防护重新踩回崩溃。

### 5.2.1 `show_card()` 里不要 `setVisible(True)`

浮动卡的 `show_card()` 只在**用户主动打开**路径被调用；切换对话标签页的投影恢复路径（`activate=False`）只挂载不调用。插件模板普遍在 `show_card()` 末尾写 `setVisible(True)`，一旦投影恢复也调到，就会把 `QStackedWidget` 的非当前页强行 show 出来，表现为「幽灵可见页压在背景层、与常驻页重叠且不可点击」。

```python
def show_card(self) -> None:
    self._ensure_view()      # 只做初始化与数据加载
    # 不要 setVisible(True)
```

### 5.3 释放顺序（旧 QtWebEngine 示例）

先让 JS 停播并清定时器，等一个事件循环周期，再销毁视图。顺序反了音频线程可能还在跑（下面 `view.stop()` / `setUrl(about:blank)` 是旧 QtWebEngine API；SDK WebView 只需 `bridge.shutdown()` + `view.setParent(None); view.deleteLater()`）：

```python
view.page().runJavaScript("(function(){try{if(window.__shutdownPlayer)window.__shutdownPlayer();}catch(e){}})();")
loop = QEventLoop(); QTimer.singleShot(60, loop.quit); loop.exec_()
bridge.shutdown()
page.deleteLater()
view.stop(); view.setUrl(QUrl("about:blank")); view.setParent(None); view.deleteLater()
```

### 5.4（旧 QtWebEngine）WebEngine profile 必须固定名 + 绝对路径

```python
_PROFILE = None   # 模块级单例

def _shared_profile(parent):
    global _PROFILE
    existing = _PROFILE
    if existing is not None and not sip.isdeleted(existing):
        return existing
    root = _profile_root().resolve()          # 必须 resolve
    profile = QWebEngineProfile(PLUGIN_NAME, QApplication.instance() or parent)
    profile.setPersistentStoragePath(str(root / "storage"))
    profile.setCachePath(str(root / "cache"))
    profile.setHttpCacheType(QWebEngineProfile.DiskHttpCache)
    profile.setHttpCacheMaximumSize(96 * 1024 * 1024)
    _PROFILE = profile
    return profile
```

三条同时成立才有缓存：**名字固定**（不能用 `id(self)`）、**落在插件数据目录**、**磁盘缓存**。用实例 id 做名字的后果是 localStorage 每次清空、封面每次重下，且现象像「功能有 bug」而不是「配置错了」。

`_profile_root()` 必须 `resolve()`：宿主与预览进程 cwd 不同，相对路径会让「同一个 profile 名」落到不同目录。

> SDK WebView 由宿主管理 Servo 进程与存储（构造参数 `storage_dir` / `isolated` / `owner_factory`），没有 `QWebEngineProfile` API；新插件跳过本节。

### 5.5（旧 QtWebEngine）导航白名单

```python
class _LocalPage(QWebEnginePage):
    def acceptNavigationRequest(self, url, nav_type, is_main_frame):
        if not is_main_frame:
            return True
        if url == document_url:
            return True
        if url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)     # 外链交系统浏览器
        return False
```

> SDK WebView 没有 `QWebEnginePage` 子类化入口（`QWebEnginePage` 会被 import 代理拒绝）；桥接页用 `setHtml` 单文档，外链交前端或 `QDesktopServices.openUrl` 处理。

## 6. 主题、上下文与字体注入

**SDK WebView 推荐走桥信号**（不必 `runJavaScript` 拼字符串）：桥声明 `themeChanged = pyqtSignal(str)`，JS `bridge.themeChanged.connect(p => applyTheme(JSON.parse(p)))`。宿主上下文由 `set_context_provider(provider)` / `set_context(ctx)` 提供，真实键是 `project_root` / `project_name` / `session_id` / `window_id` / `theme_id` / `theme_name` / `is_dark`（bool）/ `colors`（dict）/ `font_family` / `font_size` / `capabilities` 等；**没有 `theme_mode` / `theme_colors`**。壳里只白名单提取需要的键（不要把 `main_widget`、`backend`、`services` 整包存进 `self._context`）。

首屏对齐：桥的 `getContext` 返回 `isDark` + `colors`（页面连上后立即拉），`loadFinished` 后清掉去重缓存再推一次 `themeChanged`，避免加载完成前丢事件。轮询（QTimer 1.5s）读取 provider，payload 与上次相同则不要 emit。

旧 QtWebEngine 的写法（宿主主题变化时用 `runJavaScript` 注入，JS 侧暴露固定入口）：

```python
def _push_theme(self) -> None:
    payload = json.dumps(json.dumps(self._theme_payload(), ensure_ascii=False))
    self._view.page().runJavaScript(
        f"(function(){{var t={payload};if(window.__applyHostTheme){{window.__applyHostTheme(JSON.parse(t));}}}})();"
    )
```

**双重 `json.dumps`**：外层转义成 JS 字符串字面量，内层保持 JSON 结构，JS 侧再 `JSON.parse`。少一层就变成 `[object Object]`。

主题 payload 从 `ctx` 取，键缺失时给 fallback：

```python
{
  "dark": ctx.get("is_dark", True),
  "font_family": ctx.get("font_family") or QFontInfo(self.font()).family(),
  "font_size": ctx.get("font_size") or 14,
  "accent": colors.get("accent") or "#4f8cff",
  "text_primary": ..., "text_secondary": ..., "border": ..., "card_bg": ...,
}
```

宿主主题切换会调 `refresh_theme()`；工作台页还会在挂载后补刷一次（`ensure_theme_fresh`）。页面自己实现 `refresh_theme()` 即可。

**字体**：宿主字体可能是比例字体（macOS 的 `.AppleSystemUIFont`），终端/代码类前端必须自建等宽栈：

```python
def monospace_stack(family):
    resolved = QFontInfo(QFont(family))
    stack = [resolved.family()] if resolved.fixedPitch() else []
    fixed = QFontDatabase.systemFont(QFontDatabase.FixedFont).family()
    if fixed and fixed not in stack:
        stack.append(fixed)
    return stack or ["monospace"]
```

## 7. 能力池与配置

`ctx["capabilities"]` 优先（浮动卡 context 由 `set_context_provider` 注入，含 `capabilities`），`caps_for` 作兜底。**壳/桥/后台线程没有 ctx 时**用 `caps_for(cap_id, plugin=PLUGIN_NAME, surface="ui")` 并显式传 `plugin=` / `surface=`（不传时按调用栈文件名推断，包装函数/线程入口会推断失败）；返回 `None` 先搜日志 `[caps_for] plugin=<name> cap=<id> 不可用（declared=…, catalog=…）` 区分未声明 / 未注册。跨线程用法：槽里解析出 callable，再 `submit` 线程池调用（别在 UI 线程直接跑模型/网络）。`api_version: 2` 的插件必须在 manifest `capabilities` 声明能力，改 manifest 后需重启宿主。

```python
pool = ctx.get("capabilities") or {}
reader = pool.get("plugin.config.read")
if reader is None:
    from app.plugins.sdk import caps_for
    reader = caps_for("plugin.config.read", plugin=PLUGIN_NAME, surface="ui")
values = reader() if callable(reader) else {}

# 一次性模型输出（manifest 必须声明 "model.complete"）
complete = caps_for("model.complete", plugin=PLUGIN_NAME, surface="ui")
text = complete(prompt, model_query=bot.model or "", system=role, max_tokens=800, timeout=60.0)
# 失败返回 ""（不抛异常）；无工具、无历史上下文，要对话就把最近消息自己拼进 prompt
```

混合 UI 常用能力：

| 能力 | 用途 | 注意 |
|------|------|------|
| `plugin.config.read` | 读 `config_schema` 声明的配置 | 布尔可能以字符串落盘（`"false"`），`bool()` 会判成真 |
| `storage.data_dir` | 插件数据根目录 | 必须 `resolve()`，宿主开发环境可能返回相对路径 |
| `window.workbench` | `open(key)` / `page(key)` / `refresh()` | `page()` 拿自己的页做原位操作 |
| `process.policy` | 命令安全检查 + 进程配额 | terminal 的 PTY 启动用 |
| `window.host` | 弹窗的合适 parent | 独立 WebEngine 弹窗用 |
| `model.complete` | 一次性模型补全：`complete(prompt, model_query="", system="", temperature=0.3, max_tokens=2000, timeout=60.0)` | 失败返回空串；无工具/无历史；在后台线程调用；manifest 必须声明 `model.complete` |

**配置热更新**：WebEngine 不重建时，`_ensure_view` 里读到的配置会一直是旧值。用户改了设置却要重启宿主才生效。显示/隐藏时带节流重读一次：

```python
def _refresh_config(self, max_age_s=1.5):
    now = time.monotonic()
    if now - self._config_ts < max_age_s:
        return
    ...
```

### 7.1 UI 与 tools 共享状态

`ui/` 与 `tools/` 由两个 loader 分别加载，**不在同一个模块命名空间**。共享进程内状态只能靠插件私有包：

```python
# ui/page.py 和 tools/background_task.py 各自开头都写
_plugin_dir = str(Path(__file__).resolve().parents[1])
if _plugin_dir not in sys.path:
    sys.path.insert(0, _plugin_dir)

from drifox_terminal.tasks import manager    # 同一个单例
```

工具侧要打开自己的 UI 页，走 `window.workbench`：

```python
def _open_preview(task_id):
    workbench = caps_for("window.workbench", plugin="terminal", surface="ui")
    page = workbench["page"]("terminal")
    if page is not None:
        page.show_task(task_id)
```

工具注册时把清理钩子挂上，插件卸载时停掉后台资源：

```python
metadata={"on_plugin_unload": manager.shutdown}
```

## 8. 前端工程约束

### 8.1（旧 QtWebEngine）Chromium 83（Qt 5.15.2）

> 只适用于旧 QtWebEngine；SDK WebView 跑 Servo，新插件不要加这些 polyfill。

宿主内置的 WebEngine 比当下浏览器落后数代。本机 Chrome 一切正常、宿主里布局错乱，先怀疑这里。

已知缺失：`Element.prototype.replaceChildren`（xterm DOM 渲染器依赖）。

```js
if (!Element.prototype.replaceChildren) {
    Element.prototype.replaceChildren = function (...nodes) {
        this.textContent = "";
        this.append(...nodes);
    };
}
```

### 8.2 输出用「拉」不用「推」

terminal 的日志流不能由 Python 主动灌：长日志会淹没渲染进程。改成 JS 主动拉、Python 信号通知有空：

```js
function read() {
    if (reading) { pending = true; return; }     // 渲染未完成时只置脏
    reading = true;
    bridge.takeOutput(function (batch) {
        if (batch.text) term.write(batch.text, () => { reading = false; read(); });
        else { reading = false; if (pending) read(); }
    });
}
bridge.outputReady.connect(read);
```

Python 侧 `takeOutput` 每次只取有限批（8 条），取不到就 `timer.start(200)` 稍后再通知。

### 8.3 尺寸变化防抖

拖动分隔条时尺寸连续变化，逐帧 resize 会让 shell 反复中断重排，正在输出的行按旧宽度排好后被硬折。合并成一次变更：

```js
clearTimeout(fitTimer);
fitTimer = setTimeout(fitToHost, 120);
```

### 8.4 vendor 目录

第三方 JS 随插件分发，连同 LICENSE：

```
web/vendor/
├── xterm.js
├── xterm.css
├── fit.js
├── xterm-LICENSE.txt
└── fit-LICENSE.txt
```

不要 CDN 引用：宿主可能离线，且 CSP/导航拦截会挡掉。

## 9. 验证清单

```
1. 独立预览能起、能截图、页面无 console 错误？        → tests/preview.py
2. 首次打开才建 WebEngine（构造期无 WebEngine 开销）？ → showEvent 懒建
3. 关 tab 后资源释放（音频停、线程池关、view 销毁）？  → ParentChange + release
4. 重开 tab 数据还在（localStorage / 缓存）？         → 本地 JSON 存储（storage.data_dir）；旧 WebEngine 才靠 profile
5. 主题切换立即生效（不用重开）？                     → themeChanged 信号 + getContext 首屏
6. 异步请求不卡界面、超时能返回错误？                 → request id + 30s 超时
7. 热重载后 `<core_pkg>` 是新代码？                   → module_prefixes 声明
8. 工作台页左右下三边描边还在？                       → 根布局 (1, 0, 1, 1)
9. 加载失败时占位显示错误文本、日志有 traceback（不会永远「正在加载…」）？ → _ensure_view 整体 try/except
10. 新插件无 PyQt5.QtWebEngine* import、只用 app.plugins.sdk.WebView？     → grep 核对
```

## 10. 打包

- Python 依赖写 manifest `dependencies.pip`（terminal 的 `pywinpty`、music-studio 无三方依赖），CI 按平台构建 tarball。
- `web/` 与 `web/vendor/` 直接进包，不需要额外声明。
- 含原生扩展的依赖（`pywinpty`）必须按平台分发；Windows 发行包需保留 `_internal/winpty/OpenConsole.exe`，缺了打开终端立即显示「进程已退出，退出码 3221225786」。
- 版本号按 SemVer，`plugin.json` 与 CHANGELOG 同步。

## 11. 两个案例对照

| | music-studio | terminal |
|---|---|---|
| 扩展点 | `register_floating_card(container="right")` | `register_workbench_tab` |
| 壳文件 | `ui/card.py`（470 行） | `ui/page.py`（486 行，壳+桥同文件） |
| 桥 | `ui/bridge.py`（700+ 行，30+ 槽） | `TerminalBridge` / `TaskBridge`（各 4 槽） |
| 业务包 | `music_studio_core/`（6 音源 + 存储 + 流代理） | `drifox_terminal/`（PTY + 任务表） |
| 前端 | 8 个 JS 模块 + CSS，复杂布局 | 单文件 xterm 装配 + vendor |
| 推送方向 | Python 推（音频状态/主题） | JS 拉（`takeOutput`） |
| 额外组件 | `ui/login_window.py` 独立 WebEngine 弹窗 | `tools/background_task.py` 共享任务表 |
| 特殊坑 | ATS 拦 http、CDN 节点 403、MIME 判容器 | ConPTY 重绘、等宽字体栈、Chromium 83 |

结论：桥的复杂度取决于**跨语言调用面**，不取决于界面复杂度。music-studio 界面更重但桥也重（30+ 方法）；terminal 界面简单、桥只有 4 个方法，复杂度全在 PTY 那一侧。
