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
