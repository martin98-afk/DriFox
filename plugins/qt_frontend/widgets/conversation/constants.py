# -*- coding: utf-8 -*-
"""对话前端共享常量（OpenAIChatToolWindow 拆分共享层）。"""
from __future__ import annotations

import os

# 置底跟随事件驱动开关（P1 步骤6）：finish 阶段由 rangeChanged 即时贴底，
# 取代 500/1000ms 盲滚底。DRIFOX_EVENT_SCROLL=0 回退到纯时间驱动重试链。
STREAM_BOTTOM_EVENT_DRIVEN = os.environ.get("DRIFOX_EVENT_SCROLL", "1") != "0"

# ── 消息列表滚动：统一的「视口是否贴底」判定阈值（px）──────────────────────
# 全项目只允许存在这一个常量，判定一律走 _is_view_at_bottom()。
AT_BOTTOM_TOLERANCE = 24

# [PERF] 滚动条上界校正里 `container.sizeHint()` 计算结果的复用窗口（秒）。
SCROLL_MAX_CACHE_TTL = 0.12

# 滚动贴底诊断（DRIFOX_SCROLL_DIAG=1 打开，默认关闭）：把 value / maximum /
# landed / container 高度 / sizeHint / away / 窗口态打到日志。零成本。
SCROLL_DIAG = os.environ.get("DRIFOX_SCROLL_DIAG", "").strip() == "1"

# 「回到底部」胶囊的显示阈值（px）：视口离底超过它才浮出（故意比
# AT_BOTTOM_TOLERANCE 大一个数量级：一个问「还算贴底吗」一个问「值得给按钮吗」）。
SCROLL_JUMP_SHOW_THRESHOLD = 120

# 跳转落点收敛链参数（见 _locate_and_scroll_to_batch）：间隔一帧、预算 40 拍。
JUMP_SETTLE_INTERVAL_MS = 16
JUMP_SETTLE_MAX_TRIES = 40

# 跳转置底的「尾巴」窗口（ms）：跳转结束后再压制这么久（进行期间每拍续期）。
JUMP_SCROLL_LOCK_TAIL_MS = 1200

# 跳转锁的硬上限（ms）：从最后一次续期算起，压制总时长不得超过此值。
JUMP_SCROLL_LOCK_HARD_CAP_MS = 10000
