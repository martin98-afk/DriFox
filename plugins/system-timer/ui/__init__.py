# -*- coding: utf-8 -*-
"""system-timer UI 组件入口：register_ui 启动调度器，unload_ui 释放。

调度器必须在桌面主线程创建。宿主的 timer_scheduler 能力从当前加载的
UI 包读取 get_scheduler，因此该函数必须保留在模块级。
"""

from loguru import logger

from .scheduler import create_scheduler, destroy_scheduler, get_scheduler  # noqa: F401

__all__ = ["register_ui", "unload_ui", "get_scheduler"]


def register_ui(registry):
    """注册 system-timer 的 UI 组件（当前仅后台调度器，无可见界面）。"""
    create_scheduler().start()
    logger.info("[system-timer] UI components registered")


def unload_ui(registry):
    """停 QTimer + 清任务表 + 单例置 None（热重载防双调度器并存）。"""
    destroy_scheduler()
    logger.info("[system-timer] scheduler stopped")
