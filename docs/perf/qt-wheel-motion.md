# 原生滚轮分帧

普通 QScrollArea、列表及树默认在 160 ms 内叠加纵向整格位移，首帧同步采样。
聊天保留显式时长与输入钩子。文本编辑器、表格、自定义滚轮和自动追尾的工具日志默认即时定位。
调用方可在首次安装时传入 `smooth_ms=0`。横轴、细分角度与系统惯性事件不追加动画。
触控板走像素路径，QPlainTextEdit 按行高累积。主动定位终止过渡，阅读锚点补偿则平移剩余目标。

## 离屏回放

使用隔离 HOME 和 DRIFOX_DATA_DIR，在仓库根目录运行。完整聊天测试需真实桌面测试依赖。
A/B 时将以下测试文件及 tests/utils/wheel_probe.py 同步至两个独立副本，保持环境和屏幕设置相同。

- 轻列表单格、12 格与 80 格连续输入、外层回弹用 `python -m pytest -s tests/perf/test_native_wheel_timing.py`。
- 50 轮合成长会话用 `python -m pytest -s tests/ui/test_wheel_chat_timing.py`。
- 反向、抢占、嵌套、锚点和手势回归用 `python -m pytest tests/utils/test_native_wheel_motion.py`。

WHEEL 各分布数组依次为中位数、P95 和最大值。first_change_ms 从派发滚轮到首次值变化，
first_paint_ms 到值变化后的第一次 Qt Paint，不能代表实际合成延迟。
heartbeat_ms 来自独立的 8 ms 定时器，input_gap_ms 表明滚轮输入有无受到主线程阻塞。
跳过前 160 ms 加速段，每 16 ms 重采样位置，统计静止窗口数和相邻位移差绝对值。
bottom_relative_error 为实际离底增量减预期行程，range_shift 为最大值变化，便于排查锚点重排。
BOUNCE 记录拉伸峰值与归位耗时。原 scene_scroll 的 setValue 回放仅用作渲染对照。
