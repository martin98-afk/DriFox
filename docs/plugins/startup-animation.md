# 启动动画插件

在「设置 → 外观 → 动效 → 启动动画」中选择已启用的插件或「关闭」。下一次启动主进程时生效。默认的「小狐狸 · 探望」播放 5.76 秒，点击动画可跳过。小狐狸保持图标中的侧脸，压低身子后连跳三步靠近镜头。落地时胸口、耳朵和尾尖依次回稳，它竖耳侧望，探头嗅了嗅，随后用鼻尖轻碰星星。星星亮起时它眯眼缩头，再望着星星飞回气泡，卷尾跃回图标。首尾使用插件自带的 `logo.png`，取自仓库的 `images/drifoxlogo.png`。

单实例检查通过后，主进程继续准备数据库、插件和会话。动画由单独的 Qt 进程播放，主窗口等到播放结束或跳过后显示。播放期间动画窗口强制置顶，始终盖在普通窗口之上；在 macOS 上，主进程切到前台时，动画窗口会保持可见并继续播放。若此时会话仍未就绪，窗口显示原有的准备状态。数据库打开失败时优先显示错误提示。重复启动仅唤起现有窗口。

安全模式、减少动态效果生效时、插件或组件禁用、版本不兼容、入口缺失均跳过播放。系统动效偏好仍受外观页「始终播放动效」控制。加载或绘制异常会结束播放，主程序对动画进程设置了 7 秒超时。

## 制作替换插件

在应用数据目录的 `plugins/` 下创建独立目录，例如 `my-intro/`。插件目录名必须与清单中的 `name` 一致。可以直接参考 [内置插件](../../plugins/fox-startup/startup_animation/__init__.py)。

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
