# -*- coding: utf-8 -*-
"""对话前端共享常量（OpenAIChatToolWindow 拆分共享层）。"""
from __future__ import annotations

import os

# 置底跟随事件驱动开关（P1 步骤6）：finish 阶段由 rangeChanged 即时贴底，
# 取代 500/1000ms 盲滚底。DRIFOX_EVENT_SCROLL=0 回退到纯时间驱动重试链。
STREAM_BOTTOM_EVENT_DRIVEN = os.environ.get("DRIFOX_EVENT_SCROLL", "1") != "0"
