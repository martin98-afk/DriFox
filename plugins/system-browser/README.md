# DriFox 内置浏览器

此插件由 DriFox Contributors 的 browser 1.9.1 适配到 DriFox 的 Servo WebView，沿用 GPL-3.0-or-later 许可。

## 浏览网页

在侧栏点「浏览器」，或输入 `/browser https://example.com`。标签栏、地址栏、起始页、菜单、收藏、历史、下载、拦截设置和开发者工具使用同一个本地 HTML 页面。标签内容由独立的 WebView 显示，外部网页无法调用外框的 WebChannel。界面资源随插件分发，无需启动前端服务器。

- 地址栏支持搜索、网址、localhost 和文件 URL。拖动标签调整顺序，右键标签可关闭其他标签。右键网页链接可新建标签、复制链接或另存。链接另存使用独立 HTTP 请求，适用于公开资源。
- `/browser-new` 新建标签。`Ctrl+L` 聚焦地址栏，`Ctrl+F` 在页面中查找，`Ctrl+Shift+T` 恢复最近关闭的标签，`Ctrl+D` 切换收藏。在 macOS 上使用 Command。
- `/browser-incognito` 打开隐身窗口。每个隐身标签使用独立临时 Servo 宿主，不写入浏览历史，不展示普通窗口的收藏和历史，不接受浏览器 MCP 操作。系统视频播放器的数据由平台管理。
- `/browser-devtools` 或 F12 切换底部工具面板，显示当前文档的 DOM、控制台、网络请求和站点数据。控制台和网络从打开面板时记录。清除站点数据会删除该 Servo 宿主中指定站点的 Cookie、localStorage 和 sessionStorage。普通标签使用 DriFox 的共享 Servo 宿主。
- 普通浏览窗口在登录表单提交后可询问是否保存密码，已保存的密码可在匹配网站的密码框聚焦时选择填入。密码只写入本机系统钥匙串，SQLite 仅保存站点和用户名索引。隐身窗口不保存或填入密码。使用 `/browser-passwords` 管理已保存条目，支持筛选、复制和删除。
- 收藏与浏览历史保存在用户数据目录。外链接管可在「拦截设置」中调整。本地 PDF 交给系统阅读器。

## 与 AI 协作

「交给 AI」把网页标题、网址与选中文字作为一条引用加入输入框上方的附件栏，可附上视口截图的本地 PNG 路径。输入框正文只追加你写的问题。点击工具栏的选择图标或按 `Ctrl+Shift+C`，再点击网页元素，每次拾取会生成一条独立引用，包含 CSS 选择器、HTML、样式和局部截图路径。按 Esc 退出。

悬停在引用上预览摘要，点 × 只移除这一项。超过 12 项时点「+N」翻页。发送时仅展开仍在附件栏的引用，普通文件仍按路径发送。已发送消息中的附件按聊天区宽度自动换行，长标题悬停可查看。引用快照保存在应用数据目录的 `input-context`，截图保存在浏览器插件数据目录。移除引用不会清除已落盘的文件。发送前请检查敏感内容。插件不会自动发送消息。

「AI 控制」中可查看最近十次工具操作并手动接管。工具活跃时可直接点「接管 AI 操作」。接管期间只允许查询状态，其他浏览器 MCP 调用返回错误，等待中的调用会丢弃结果。接管不会撤销已经执行的操作，也不会停止网页本身已经运行的脚本。完成登录等操作后，点「手动接管中」→「恢复 AI 访问」，再在对话中告知 AI 继续。恢复权限仅由用户操作。

浏览器通过宿主 LocalMcpGateway 注册以下工具，均使用 `browser_` 前缀。

| 用途 | 工具 |
| --- | --- |
| 状态与控制权 | `status`、`takeover` |
| 浏览与标签 | `navigate`、`back`、`forward`、`reload`、`tabs`、`new_tab`、`switch_tab`、`close_tab` |
| 页面信息 | `snapshot`、`read`、`screenshot`、`wait` |
| 页面操作 | `click`、`type`、`select`、`hover`、`press`、`pointer`、`scroll`、`execute_js` |

快照最多返回 150 个可见布局元素和 12000 字符正文。选择器针对当前文档，坐标按视口 CSS 像素计算。指针、悬停和按键仅支持 Servo 网页，不驱动系统鼠标或键盘。截图工具返回本地 PNG 路径。插件根目录的 `.mcp.json` 将 `browser` 指向宿主的本地网关。启用插件、MCP 全局开关及 `browser` 服务后，聊天端连接该服务，向支持工具调用的模型提供 `mcp__browser__browser_*` 工具。若工具不可用，在 MCP 设置中检查 `browser` 是否已连接，并检查当前会话的工具权限。

## 宿主与兼容性

Servo 网页输入框支持 Qt 输入法预编辑、提交和取消。网页选择文件、颜色、选项以及 JavaScript 对话框使用 Qt 控件。HTTP 认证显示请求的站点，网页权限由用户在可见标签中答复。定位还需要操作系统允许访问并提供有效的位置数据。网页可使用 WebGL、WebGPU 和 WebCrypto。WebGPU 设备可用性取决于本机图形适配器和驱动。

需要通过 Servo 原生调试协议连接时，启动 DriFox 前设置 `DRIFOX_SERVO_DEVTOOLS_PORT` 为未占用的本地 TCP 端口，再打开目标 HTTP(S) 标签。宿主监听 `127.0.0.1` 并在客户端连接时显示确认框。同一端口一次只能调试一个宿主，未设置时可使用 F12 内置工具。

MCP 工具复用 DriFox 的本地网关。网页兼容性取决于随软件分发的 Servo 宿主。B 站视频标签在 Windows 使用系统 WebView2，在 macOS 使用 WKWebView，在 Linux 的 X11 / XWayland 会话使用 WebKitGTK。Linux 需要系统 Python 3、PyGObject、WebKitGTK 4.1 的 GI 绑定及 GStreamer 解码器。Debian 系可安装 `python3-gi gir1.2-webkit2-4.1 gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-libav gstreamer1.0-gl gstreamer1.0-pulseaudio`。使用原生 Wayland 的 Qt 可通过 `QT_QPA_PLATFORM=xcb` 在 XWayland 下运行。Windows 和 macOS 工作台把系统视频控件嵌在独立的 Qt 子窗口容器内，点击视频区域外的地址栏和侧栏仍由 Qt 处理。切换标签时同步显隐。显示 Web 弹层时会让出视频区域，收起后恢复原播放页面。网页请求在新标签打开链接时，Servo 将目标地址交给工作台一次，由新标签加载。其余网页继续由 Servo 打开。远程 Servo 宿主支持启动环境中的 `HTTP_PROXY`、`HTTPS_PROXY` 和 `NO_PROXY`。
