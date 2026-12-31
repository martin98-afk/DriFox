# 界面图标

主程序和随附插件使用 Lucide 的 24 × 24 图形。基础图标来自 0.545.0，case-sensitive、columns-2、rows-2、external-link、text-wrap、arrow-down 来自 1.8.0。深色主题用白色图标，浅色主题用 `#333333`。应用、托盘和安装程序继续使用原版 DriFox ICO。许可见 [Lucide 声明](Lucide-NOTICE.txt)。

主程序使用 `get_icon("复制")` 或 `AppIcon.COPY` 读取同一份 SVG。

修改本目录的 SVG 后，在仓库根目录运行 `python generate_icon_qrc.py`，同步浅色变体、资源映射和 Qt 资源包。只重新编译资源可运行 `python tools/compile_qrc.py`。请将两个 `.rcc` 文件与源图一并更新，桌面端通过同目录的 `icons_rc.py` 和 `icons_light_rc.py` 注册资源。独立分发的插件在清单中通过 `icon.light` 和 `icon.dark` 指定随包携带的 SVG。

插件可从 `app.plugins.sdk` 导入 `AppIcon`，或通过 `ui.icons` 能力取得图标集。`.qicon()` 在绘制时选择当前主题的图标。

Web 页面中的操作图标和 Qt 按钮共用这里的 SVG。需要在无 Qt 的 HTML 中嵌入新图标时，把资源名加入 `generate_icon_qrc.py` 的 `WEB_ICONS` 并重新生成。用 `app.utils.web_icons.icon_css` 按页选取图标，同页重复使用 CSS 变量，避免在每个按钮或差异行里重复嵌入 SVG。按钮保留文字或提供可访问名称。
