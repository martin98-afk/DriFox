# Windows 共享 Servo 宿主的视图回收

切换会话会清理旧消息卡并为新会话创建卡片。共享宿主中只要有一个视图仍在使用，进程就会继续存活。旧版在 ANGLE 路径为每个视图新建 D3D11 设备，关闭视图后仍留有设备资源。修复版在同一宿主的渲染线程内复用设备，页面各自持有 GL 上下文和交换链。

## Windows 聊天画布回收（2027-01-03）

本地普通文档（例如侧栏历史页）与聊天画布的设备复用方式不同。普通文档可从进程持有的设备创建上下文，画布则从尚存活的其他画布借用设备。最后一张画布销毁后，如果普通文档仍让进程存活，下次创建画布会再分配设备。实测每轮约多留 23 个句柄。

Windows 下，启用共享画布的本地临时页面按属主共用一个画布进程，普通文档继续共用原进程。两个进程各自独立退出，池中页面也按所属进程校验。最后一张画布从复用池释放后，即使侧栏常驻，画布进程也能退出。两类页面同时打开时会多一个进程，完全回收后再次打开聊天需重新启动画布进程。禁用共享画布、独立视图和持久配置目录的行为不变。

本机离屏对照保留一张普通文档，设置 `DRIFOX_SERVO_GRAPHICS=accelerated`，反复创建并关闭 1000 × 800 的配对画布。每次等到实际出帧，修复后等待该轮画布进程退出。表中为第 8 轮与第 40 轮结束时**常驻进程**的采样，不含主进程、后端和临时画布进程的峰值。

| 宿主版本 | 修复前句柄数 | 修复后句柄数 | 修复前私有内存 MiB | 修复后私有内存 MiB |
| --- | ---: | ---: | ---: | ---: |
| v1.0.3 | 1789 → 2533 | 1587 → 1587 | 149.2 → 250.3 | 106.1 → 106.1 |
| v1.0.5 | 1909 → 2656 | 1702 → 1702 | 149.5 → 287.3 | 109.4 → 109.4 |

## 复测

在 Windows 上设置 `DRIFOX_SERVO_HOST` 指向含设备复用改动的宿主，再运行以下命令。测试通过 Qt offscreen 执行，不操作真实桌面。

```powershell
.venv/Scripts/python.exe -m pytest tests/perf/test_servo_view_churn.py -s
```

测试保留一页，预热 4 轮后再开关 20 页，分别覆盖 WARP 下的普通文档，以及 WARP 和硬件档下的混合页面。每次等待新页面实际出帧，画布用例还等待进程退出。分组结束后由 `debug_stats` 确认常驻宿主只剩一页。最后改变保留页背景色，验证另一个上下文销毁后仍可重绘。

本机同配置 Windows 调试构建使用 Qt 5.15.2 的 ANGLE/WARP，未启用 GStreamer、WebXR、手柄、地理位置和多进程功能。预热后旧版增加 460 个句柄、89.8 MiB 私有内存，修复版增加 0 个句柄、4.1 MiB 私有内存。数值会随驱动和页面变化。

## 诊断

诊断默认关闭。启动前设置 `DRIFOX_SERVO_DIAG_SECONDS=30` 可在 `all.log` 中每 30 秒记录一次 `[servo-diag]`。按同一 PID 比较 `views`（宿主当前页面数）、`canvases`（其中使用共享画布的页面数）、`attached_total`（Qt 侧累计挂接次数，含未加载页面）、`handles`（Windows 进程句柄数）和 `private`（私有内存）。若页面数回落后句柄仍随累计挂接次数持续增长，应核对宿主二进制版本。若句柄稳定而私有内存持续增长，还要单独检查长页面、脚本堆和图形缓存。仅靠 `readback` 和 `frame` 无法解释进程总内存。

## macOS 发布验证

Servo 宿主会在可执行文件旁的 `lib/` 目录查找 GStreamer。单独下载宿主时，可在 macOS arm64 主仓运行 `python tools/fetch_servo_host.py`，脚本会根据 `plugins/qt_frontend/resources/servo/VERSION` 下载宿主，验证 GStreamer 1.22.3 universal 运行包的 SHA-256 并提取依赖。无需安装系统级框架。

手动触发和标签触发的发布构建都使用固定版本的 Release 资产。macOS 使用系统自带的 `pkgutil --expand-full` 展开各组件的 Payload，不运行安装脚本。打包脚本在 PyInstaller 收集后将宿主及运行库放到 `Drifox.app/Contents/Frameworks/native/bin/`，重签后执行 `tools/check_servo_render.py`，验证离屏 HTML 页返回预期颜色的画面。手动构建时将 `DRIFOX_SERVO_HOST_PREBUILT` 指向已下载的宿主。

升级 GStreamer 或 Servo 时，需要同步检查 `tools/servo_macos_runtime.py` 中的来源、校验值和 `plugins/qt_frontend/resources/servo/macos-runtime.txt` 清单。清单由 Servo 的 `common.rs.in`、`macos.rs.in` 插件列表以及宿主和插件的 Mach-O 非系统依赖递归生成。清单中的路径相对官方运行包的 `lib/`，打包时将插件与动态库放在同一层。

## 桌面发行包体积检查

三平台使用 `Drifox-release.spec`。QtGui 收集钩子在依赖分析前排除 Qt 远程显示平台 `qwebgl`，让 PyInstaller 按剩余组件的依赖决定是否收集 QtQuick 等库。Servo 网页的 WebGL 使用自己的渲染路径。保留 Windows ANGLE、Linux X11 和 Wayland、macOS Cocoa 以及测试使用的 offscreen。Qt 内置翻译在收集时排除，KaTeX 的每个字形系列有可用的 WOFF2 时才清理其 WOFF 和 TTF 副本。插件源码与带哈希的启动缓存继续随包分发。

### Windows x86_64

`build.py` 在 PyInstaller 收集后调用 `tools/windows_servo_media.py`，只清理 `_internal/win32/` 中与 `_internal/native/bin/` 同名且内容相同的 DLL。Servo 的运行库保留在宿主旁。优先从 `CLANG_PATH` 同目录查找 `llvm-strip.exe`，其次查 PATH。缺少工具时仍可去重，只跳过调试信息清理。

对有 COFF 调试段的未签名媒体库使用 `llvm-strip --strip-all` 移除调试信息和 COFF 符号。替换前核对入口、映像基址、数据目录、运行段的地址、大小、属性和内容，跳过签名库。已在宿主构建时清理的 DLL 不会重复处理。Inno Setup 使用 LZMA2 ultra64 固实压缩。应在 Windows 上复测安装、覆盖升级、媒体播放和原生终端。减小目录的字节数不能直接推导安装包的压缩收益。

### Linux x86_64

PyInstaller 的 COLLECT 阶段对 ELF 使用 strip，保留其对附有校验文件的库的处理。保持现有 tar.gz 更新格式。QtPositioning 绑定需要定位库，串口定位插件还会加载 QtSerialPort。检查 `dist/Drifox/_internal` 中的 Qt 依赖和符号链接时要覆盖这两项。

### macOS arm64

在 `_internal` 的副本上按 Servo 实际架构裁剪媒体库，再复制到 `.app`。通用宿主仍使用通用库。交付副本中的 Python、PyQt5 扩展和媒体库在重签前使用 `strip -x` 清理本地符号，源运行包保持不变。DMG 使用 ULMO 压缩，安装复制较慢。

执行 `python build.py` 后用 `codesign --verify --deep --strict dist/Drifox.app` 检查签名，用 `lipo -archs` 核对包内宿主和媒体库。用 `python create_dmg.py` 生成镜像，再用 `hdiutil verify` 验证。对比体积时只计算 DMG 中的应用，排除同级的 PyInstaller 中间目录和符号链接指向的重复文件。
