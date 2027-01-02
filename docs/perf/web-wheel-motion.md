# 历史与插件页滚轮

历史主列表使用 HistoryPage → WebView → ServoView → DOM 虚拟列表，未经过原生 Qt 滚动区。
插件 WebView 在鼠标纵向整格时预告一次，仍然派发一次原生 wheel，由 DOM 选择实际滚动容器。
仅对可取消、页面未接管的默认滚动分帧。触控板、细分角度和系统惯性保留原路径。
无宿主支持、页面脚本未就绪或关闭动效时沿用原事件。

用 `python -m pytest -s tests/perf/test_web_notch_motion.py` 回放历史页、嵌套 Web 列表和整页文档。
输出单格与七格落点、首格和全部变化帧数、每帧相对毫秒，以及 DOM 的滚动位置和事件时间。
帧数来自 Servo framePresented 上的可见区域像素变化，不能代表显示器实际合成。

后续断言覆盖页面 preventDefault、相同数值的触控板输入、系统惯性、反向接管、减少动效、
缩放与嵌套滚动的交接。Servo 的 scrollTop 可能是小数，内层距整数上限不足 1px 时交还外层。
聊天正文仍沿用卡片自身的滚轮裁决。独立系统 ServoView 不启用插件页整格处理。
