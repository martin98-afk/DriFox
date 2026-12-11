# DriFox 内置浏览器

此插件由 DriFox Contributors 的 browser 1.9.1 适配到 DriFox 的 Servo WebView，沿用 GPL-3.0-or-later 许可。

在侧栏点「浏览器」，或输入 `/browser https://example.com`。地址栏支持网址和搜索，标签栏支持新建、切换和关闭。菜单提供收藏、历史、下载记录和元素拾取。右键网页链接可在新标签页打开或另存到文件。链接另存使用独立 HTTP 请求，适用于公开资源。

`/browser-new` 新建标签，`/browser-incognito` 打开不记历史的窗口，`/browser-devtools` 和 F12 打开网页开发者工具。DOM 标签显示当前文档，控制台和网络请求标签从打开工具时开始记录。站点数据标签可查看和清除当前 Servo 宿主内指定站点的 Cookie、localStorage 和 sessionStorage。标签使用独立的临时 Servo 配置，收藏与浏览历史保存在用户数据目录。外链接管可在「拦截设置」中调整。本地 PDF 交给系统阅读器。

Servo 网页输入框支持 Qt 输入法预编辑、提交和取消。网页选择文件、颜色、选项以及 JavaScript 对话框使用 Qt 控件。HTTP 认证显示请求的站点，网页权限由用户在可见标签中答复。定位还需要操作系统允许访问并提供有效的位置数据。网页可使用 WebGL、WebGPU 和 WebCrypto。WebGPU 设备可用性取决于本机图形适配器和驱动。

需要通过 Servo 原生调试协议连接时，启动 DriFox 前设置 `DRIFOX_SERVO_DEVTOOLS_PORT` 为未占用的本地 TCP 端口，再打开目标 HTTP(S) 标签。宿主监听 `127.0.0.1` 并在客户端连接时显示确认框。同一端口一次只能调试一个宿主，未设置时可使用 F12 内置工具。

MCP 工具复用 DriFox 的本地网关。网页兼容性取决于随软件分发的 Servo 宿主。B 站视频标签在 Windows 使用系统 WebView2，在 macOS 使用 WKWebView，在 Linux 的 X11 / XWayland 会话使用 WebKitGTK。Linux 需要系统 Python 3、PyGObject、WebKitGTK 4.1 的 GI 绑定及 GStreamer 解码器。Debian 系可安装 `python3-gi gir1.2-webkit2-4.1 gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-libav gstreamer1.0-gl gstreamer1.0-pulseaudio`。使用原生 Wayland 的 Qt 可通过 `QT_QPA_PLATFORM=xcb` 在 XWayland 下运行。Windows 和 macOS 工作台把系统视频控件嵌在独立的 Qt 子窗口容器内，点击视频区域外的地址栏和侧栏仍由 Qt 处理。切换标签时同步显隐。菜单或历史面板覆盖视频时，Windows 为面板留出可点击区域，macOS 暂时隐藏视频画面，收起面板后恢复原播放页面。网页请求在新标签打开链接时，Servo 将目标地址交给工作台一次，由新标签加载。其余网页继续由 Servo 打开。远程 Servo 宿主支持启动环境中的 `HTTP_PROXY`、`HTTPS_PROXY` 和 `NO_PROXY`。
