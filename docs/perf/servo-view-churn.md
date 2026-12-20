# Windows 共享 Servo 宿主的视图回收

切换会话会清理旧消息卡并为新会话创建卡片。共享宿主中只要有一个视图仍在使用，进程就会继续存活。旧版在 ANGLE 路径为每个视图新建 D3D11 设备，关闭视图后仍留有设备资源。修复版在同一宿主的渲染线程内复用设备，页面各自持有 GL 上下文和交换链。

## 复测

在 Windows 上设置 `DRIFOX_SERVO_HOST` 指向含设备复用改动的宿主，再运行以下命令。测试通过 Qt offscreen 执行，不操作真实桌面。

```powershell
.venv/Scripts/python.exe -m pytest tests/perf/test_servo_view_churn.py -s
```

测试保留一页，预热 4 轮后再开关 20 页。每次等待新页面实际出帧，分组结束后由 `debug_stats` 确认宿主只剩一页。最后改变保留页背景色，验证另一个上下文销毁后仍可重绘。

本机同配置 Windows 调试构建使用 Qt 5.15.2 的 ANGLE/WARP，未启用 GStreamer、WebXR、手柄、地理位置和多进程功能。预热后旧版增加 460 个句柄、89.8 MiB 私有内存，修复版增加 0 个句柄、4.1 MiB 私有内存。数值会随驱动和页面变化。

## 诊断

`all.log` 中的 `[servo-diag]` 默认每 30 秒采样一次。按同一 PID 比较 `views`（宿主当前页面数）、`attached_total`（Qt 侧累计挂接次数，含未加载页面）、`handles`（Windows 进程句柄数）和 `private`（私有内存）。若页面数回落后句柄仍随累计挂接次数持续增长，应核对宿主二进制版本。若句柄稳定而私有内存持续增长，还要单独检查长页面、脚本堆和图形缓存。仅靠 `readback` 和 `frame` 无法解释进程总内存。

## macOS 发布验证

v0.9.11 的宿主会在可执行文件旁的 `lib/` 目录查找 GStreamer。单独下载宿主时，可在 macOS arm64 主仓运行 `python tools/fetch_servo_host.py`，脚本会根据 `native/servo-host/VERSION` 下载宿主，验证 GStreamer 1.22.3 universal 运行包的 SHA-256 并提取依赖。无需安装系统级框架。

手动触发和标签触发的发布构建都使用固定版本的 Release 资产。macOS 使用系统自带的 `pkgutil --expand-full` 展开各组件的 Payload，不运行安装脚本。打包脚本在 PyInstaller 收集后将宿主及运行库放到 `Drifox.app/Contents/Frameworks/native/bin/`，重签后执行 `tools/check_servo_render.py`，验证离屏 HTML 页返回预期颜色的画面。手动构建时将 `DRIFOX_SERVO_HOST_PREBUILT` 指向已下载的宿主。

升级 GStreamer 或 Servo 时，需要同步检查 `tools/servo_macos_runtime.py` 中的来源、校验值和 `native/servo-host/macos-runtime.txt` 清单。清单由 Servo 的 `common.rs.in`、`macos.rs.in` 插件列表以及宿主和插件的 Mach-O 非系统依赖递归生成。清单中的路径相对官方运行包的 `lib/`，打包时将插件与动态库放在同一层。
