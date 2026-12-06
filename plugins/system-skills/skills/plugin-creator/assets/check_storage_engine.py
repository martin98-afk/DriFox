#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""会话存储引擎完备性自查。

用法（在 DriFox 仓库根执行）::

    python assets/check_storage_engine.py <引擎文件路径> <类名>

例::

    python assets/check_storage_engine.py \\
        plugins/system-storages/storages/sqlite.py SqliteStorageEngine

检查三层接口共 35 个成员是否齐备。缺任何一项，用户某条历史路径会静默崩。

退出码：0 = 全齐；1 = 有缺失；2 = 文件/类加载失败。
"""
from __future__ import annotations

import importlib.util
import inspect
import sys
from pathlib import Path

# 第一层：主契约（6 方法）+ id
MAIN_CONTRACT = ["id", "save", "get", "get_all", "get_by_project", "get_projects", "delete"]

# 第二层：可选能力（4 个 Protocol）
OPTIONAL_CAPS = [
    "update_session_title",
    "get_session_counts",
    "get_input_history",
    "add_input_history",
    "get_by_ids",
]

# 第三层：消费方调用集（缺一个崩一条路径）
CONSUMER = [
    # 属性探测
    "store",
    "is_initialized",
    "_db_path",
    # 批量与 extras
    "load_msg_extras",
    "get_full_messages",
    # 会话读写
    "save_session",
    "get_session",
    "get_sessions",
    "get_sessions_lightweight",
    "get_sessions_by_team_run_id",
    "get_team_first_question_candidates",
    "delete_session",
    "get_session_count",
    "update_session_project",
    "update_session_pinned",
    "archive_sessions_by_project",
    "clear_old_subagent_tasks",
    "force_cleanup_project",
    # 文件操作记录
    "record_file_operation",
    "get_file_operations_by_call_id",
    "get_all_file_operations",
    "clear_session_file_operations",
    "remove_file_operation",
]

REQUIRED = MAIN_CONTRACT + OPTIONAL_CAPS + CONSUMER


def load_class(file_path: str, class_name: str):
    path = Path(file_path)
    if not path.exists():
        print(f"[错误] 文件不存在: {file_path}")
        sys.exit(2)
    spec = importlib.util.spec_from_file_location("_engine_under_test", path)
    if spec is None or spec.loader is None:
        print(f"[错误] 无法加载模块: {file_path}")
        sys.exit(2)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_engine_under_test"] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception as e:
        print(f"[错误] 模块导入失败: {type(e).__name__}: {e}")
        print("提示：引擎文件可能依赖主程序上下文，请在 DriFox 仓库根用完整路径执行。")
        sys.exit(2)
    cls = getattr(mod, class_name, None)
    if cls is None:
        print(f"[错误] 模块里找不到类 {class_name}")
        avail = [n for n in dir(mod) if n[0].isupper()]
        print(f"可用类: {', '.join(avail) or '(无)'}")
        sys.exit(2)
    return cls


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    file_path, class_name = sys.argv[1], sys.argv[2]
    cls = load_class(file_path, class_name)

    missing = [name for name in REQUIRED if not hasattr(cls, name)]

    print(f"引擎: {class_name}  ({file_path})")
    print(f"成员: {len(REQUIRED) - len(missing)}/{len(REQUIRED)}")

    if missing:
        print(f"\n[缺失 {len(missing)} 项]")
        for name in missing:
            layer = (
                "主契约" if name in MAIN_CONTRACT
                else "可选能力" if name in OPTIONAL_CAPS
                else "消费方"
            )
            print(f"  - {name}  ({layer})")
        print("\n后果：缺主契约 → 引擎不可用；缺可选能力 → 对应功能退化；缺消费方 → 某条历史路径崩。")
        return 1

    print("\n[全齐] 所有 35 个成员已实现。")

    # 签名抽检：只核对参数个数，不核对名字（内部实现可能用位置参数）
    print("\n签名抽检:")
    for name in ("save", "get", "get_all", "get_by_project", "delete"):
        try:
            sig = inspect.signature(getattr(cls, name))
            print(f"  {name}{sig}")
        except (ValueError, TypeError):
            print(f"  {name}: 无法读取签名")
    return 0


if __name__ == "__main__":
    sys.exit(main())
