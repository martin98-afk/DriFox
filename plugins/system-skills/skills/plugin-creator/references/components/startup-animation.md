# 启动动画插件

使用独立组件 `startup_animation`，常规 UI 注册和插件服务此时尚未启动。在应用数据目录的 `plugins/my-intro/` 中创建以下文件。目录名与清单名相同。

在 `my-intro/.drifox-plugin/plugin.json` 中声明插件。

```json
{
    "name": "my-intro",
    "display_name": {"zh": "我的开场"},
    "version": "1.0.0",
    "api_version": 2,
    "capabilities": [],
    "components": {"startup_animation": true}
}
```

在 `my-intro/startup_animation/__init__.py` 中提供绘制入口。以下示例让圆点平滑地放大并恢复。

```python
from math import pi, sin

from PyQt5.QtCore import QPointF, Qt
from PyQt5.QtGui import QColor

SIZE = (320, 320)
DURATION_MS = 1400


def paint(painter, elapsed_ms):
    radius = 30 + 40 * sin(pi * elapsed_ms / DURATION_MS) ** 2
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#ff8128"))
    painter.drawEllipse(QPointF(160, 160), radius, radius)
```

- `SIZE` 是透明画布的逻辑像素尺寸，每边为 1 到 1024 的整数。宿主负责居中、适配小屏幕和高 DPI。
- `DURATION_MS` 为 1 到 6000 的整数。宿主按屏幕刷新率在 60 到 120 Hz 之间安排重绘。根据传入的实际毫秒数计算姿态，避免因跳帧改变时长。
- `paint` 接收已开启抗锯齿的 QPainter。原点在左上角。由宿主结束绘制和管理窗口，插件无需创建 QApplication、窗口或定时器。
- 启动阶段还没有插件服务。入口使用内置 Python、PyQt5 和随插件提供的资源。使用 `__file__` 定位资源，不依赖其他插件、`deps/` 或主进程状态。独立进程不提供安全沙箱，只安装可信插件。

插件被发现并启用后，重新进入外观页选择它。配置项 `UI.StartupAnimation` 保存 `system/fox-startup`、`user/my-intro` 或 `off` 这样的值。用户插件需要显式选择，同名目录不会自动接管默认开场。

验证时用离屏 QImage 绘制开始、中间与结束三帧，检查时长、透明背景和边界。下次启动时验证选择、跳过、减少动态效果与异常退出。离屏绘制不能替代启动进程验证。
