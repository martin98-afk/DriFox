#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DriFox CLI — 命令行入口

使用方式：
    python cli.py --version
    python cli.py doctor
    python cli.py status
    python cli.py chat -z "帮我写个二分查找"
    python cli.py chat  # 交互模式
"""
import multiprocessing
import sys


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if getattr(sys, "frozen", False):
        # 管道和 JSONL 在 Windows 各系统区域设置下统一用 UTF-8。
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if stream is not None and not stream.isatty():
                stream.reconfigure(encoding="utf-8")
    from pathlib import Path
    from drifox_zero import configure

    configure(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent, mode="cli")
    from drifox_zero.application import launch

    launch("cli")
