# 给 DriFox 原窗口换肤

用进程内 Qt 社区插件在已有界面上画。用户仍在原窗口打字、滚动、切会话和发送。改布局请查 desktop，增加卡片请查 ui.slots，网页正文用对应渲染器。只需要安装版提供的 plugin_workspace 和下面的公开协议，不用找仓库、扫描控件树或复制其他插件。

## 从空目录到看到效果

在 plugin_workspace 依次调用下列参数。改已有草稿先 list，直接编辑工作副本。

```json
{"action":"describe","query":"ui.surfaces"}
{"action":"create","ui":"surface","name":"my-glow","title":"输入框微光"}
{"action":"check","ui":"surface","name":"my-glow"}
{"action":"trial","ui":"surface","name":"my-glow","image":true}
```

生成的 ui/__init__.py 自带新对话波纹和输入框描边。先调 ACCENT、RADIUS 和 FPS，再改 paint 函数。清单声明 api_version 2、components.ui 为 true、capabilities 包含 ui.surfaces。只有宿主支持此能力时才可使用。trial 在临时离屏桌面运行可信纯 UI 草稿副本，使用独立数据目录。进程仍有本机用户权限。返回宽窄图、可见目标尺寸和各效果的累计统计。匹配到主动动画时会额外静置 6 秒，再用 3 秒统计自然重绘次数 idle_paints，期间不会截图。预览新对话时没有历史气泡。检查成品还需覆盖对话、滚动、发送、停止和卸载。

## 最小示例

```python
from PyQt5.QtGui import QColor

def stripe(p, c):
    p.fillRect(0, 0, c["rect"].width(), 2, QColor("#68adfa"))

def register_ui(registry):
    ui = registry["ui.surfaces"]
    ui("register", target="composer", entry_id="edge", paint=stripe)
```

在 register_ui 中注册一次，窗口稍后出现、换会话和回收气泡由宿主跟踪。不要每帧查窗口或重新挂载。控件重建后最多等一轮约 350 ms 重新发现。

## 选位置与绘制方式

- ui("list") 返回每个目标的 id、description 和可用 layers。ui("snapshot") 返回已显示会话的目标列表。可传 target 或 window_id 筛选。尚无目标时返回空列表。
- 整窗用 window，背景用 window.base，左右栏用 sidebar 和 workbench。聊天区用 chat，另有 chat.scene、chat.header、chat.viewport 和 chat.content。
- 输入区用 composer、composer.glow、composer.editor、composer.toolbar 和 composer.send。气泡用 bubble.user 和 bubble.assistant，一次注册跟随后续挂载的同类气泡。
- 默认 layer="overlay" 是穿透鼠标、不拿焦点的透明子层，适合描边和局部光效。避免大块实色盖住文字。layer="replace" 只对 list 标出的目标可用，接管原控件的 Paint 事件，保留子控件。先画底色，再画材质。返回 False 可交还原绘制。一个窗口同一目标只能有一个替换者。输入编辑器、发送键等交互控件只允许叠加。
- window_id 默认匹配所有窗口。when 可填 always、welcome 或 conversation。只在新对话画动画时用 when="welcome"，进入会话后宿主会摘掉该图层。
- 对于自定义原生控件挂载，ui("resolve", target="composer") 额外给出 widget。仅限受信任的进程内 Qt 插件和 Qt 主线程。对象可能失效，勿长期保存。自行改属性或连接信号必须保存原值、处理删除并在卸载时恢复。优先使用托管绘制。

## 回调与调节

paint(p, c) 是同步回调。宿主已创建 QPainter，用完会自动结束。禁止保存画笔、递归截图或在绘制中发起下一次绘制。c 和 snapshot 共同提供 target、window_id、geometry（相对窗口的 x、y、宽、高）、dpr、visible、active、welcome、busy、send_enabled。绘制时另有 rect（本地 QRect）、dirty（QRegion）、cursor（本地 QPoint，可能在区域外）、elapsed（自注册起经过的单调秒数）。跨栏壁纸按 geometry 的偏移采样同一张底图。

静态装饰默认 fps=0，只跟随宿主。修改参数后调用 ui("update", entry_id="edge", rect=局部矩形) 请求重绘，rect 可省略或传 QRect、QRegion。ui("unregister", entry_id="edge") 可提前撤销，更换目标或节拍时先撤销再注册。作用域关闭时统一清理。异常绘制会停止并恢复原控件。

## 跨栏渐变与玻璃气泡示例

可将下段保存为独立草稿的 ui/__init__.py。它延续用户原有会话、输入和发送。自动跟随深浅色偏好。已有主题图层可能盖住背景。替换为壁纸时在注册时读取一次本地图片，仍使用同一组窗口偏移。只改某个角色的气泡时只注册该目标。

```python
from drifox_zero.sdk import is_light_theme
from PyQt5.QtCore import QRectF
from PyQt5.QtGui import QColor, QLinearGradient, QPainter, QPen

def background(p, c):
    x, y, _, _ = c["geometry"]
    gradient = QLinearGradient(-x, -y, 1200 - x, 800 - y)
    light = is_light_theme()
    gradient.setColorAt(0, QColor("#daedff" if light else "#183754"))
    gradient.setColorAt(1, QColor("#eee4fa" if light else "#493564"))
    p.fillRect(c["rect"], gradient)

def glass(p, c):
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(160, 200, 255, 115), 1))
    user = c["target"] == "bubble.user"
    if is_light_theme():
        p.setBrush(QColor(179, 214, 255, 190) if user else QColor(255, 255, 255, 175))
    else:
        p.setBrush(QColor(32, 63, 107, 165) if user else QColor(26, 34, 57, 175))
    box = QRectF(c["rect"]).adjusted(1, 1, -1, -1)
    if c["target"] == "composer":
        box.adjust(0, 0, 0, 24)
    if c["target"] == "composer.toolbar":
        box.adjust(0, -24, 0, 0)
    p.drawRoundedRect(box, 16, 16)

def register_ui(registry):
    ui = registry["ui.surfaces"]
    for key in ("chat", "sidebar", "workbench"):
        ui("register", entry_id=key, target=key, layer="replace", paint=background)
    for key in ("composer", "composer.toolbar", "bubble.user", "bubble.assistant"):
        ui("register", entry_id=key, target=key, layer="replace", paint=glass)
```

## 动画与验收

1. 用 fps=12 起步，允许 0 到 60。fps 是主动刷新请求频率，实际绘制次数还受其他控件更新影响。默认 pause=True 在失焦时停止主动刷新，隐藏、最小化同样停刷。静态壁纸和视频暂停时仍要有独立的动画节拍。指针离开时给波峰一个默认中心。
2. 缓存字符图块，按 dpr 和主题失效。只重绘新旧波峰的并集，避免拖影。需要复杂节拍时用 fps=0 和自有计时器调用局部 update，并负责停止自有计时器。不要在 paint 里做文件读取、视频解码或逐帧全屏模糊。
3. ui("stats") 只返回当前作用域的 entry_id、target、layer、fps、matched、paints、paint_ms、age。paint_ms 是累计绘制回调路径耗时，age 单位秒，不等于应用 CPU。先确认 matched，再比较两次采样间 paints 与 paint_ms 的增量。截图本身会触发重绘。检查静置冻结时先等至少 6 秒，再无截图观察 3 秒。
4. 至少对比关闭效果、静态和动态三种状态。验证切换会话、改变窗口尺寸、失焦、重复加载和卸载。对照输入文本、发送和停止行为，确认没有重复装饰或点击遮挡。
