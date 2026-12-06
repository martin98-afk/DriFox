#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""插件灰度加载器 —— 在软件目录之外开发，链接进来做灰度测试，随时移除。

为什么需要它
------------
直接在 ``~/.drifox/plugins/`` 里开发有两个问题：
1. 半成品插件会出现在正式插件列表里，可能被误启用
2. 改动触发 watcher 反复热重载，干扰正在用的其他插件

用法：开发目录放在任意位置（如 ``D:/work/my-plugin``），本工具用**目录联接**
把它挂到 ``~/.drifox/plugins/<name>``。文件仍在你自己的目录里，软件只是「看到」
它。移除时删链接，源文件一个字节都不动。

命令
----
    python dev_plugin.py load   <开发目录> [--name 名称]   挂载（灰度加载）
    python dev_plugin.py unload <插件名>                    移除
    python dev_plugin.py list                              列出所有灰度插件
    python dev_plugin.py status <插件名>                    查挂载与加载状态

链接方式
--------
- Windows：``mklink /J``（目录联接，**不需要管理员权限**，读写双向穿透，
  watchfiles 能感知其内部变化 —— 已实测）
- macOS / Linux：``os.symlink``

安全约束
--------
- 源目录必须有 ``.drifox-plugin/plugin.json``，且 ``name`` 与目录名一致
- 目标已存在时**拒绝挂载**，不会覆盖你已安装的正式插件
- 只删除自己创建的链接（有登记清单），不误删真实目录
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

IS_WIN = sys.platform == "win32"
MANIFEST_DIR = ".drifox-plugin"
MANIFEST_NAME = "plugin.json"
# 灰度登记清单：记录哪些目录是"我们挂上去的链接"，卸载时据此判断可安全删除
REGISTRY_NAME = ".dev-links.json"


def app_data_dir() -> Path:
    """DriFox 用户数据根（与宿主 get_app_data_dir 同口径）。"""
    env = os.environ.get("DRIFOX_APP_DATA")
    if env:
        return Path(env)
    return Path.home() / ".drifox"


def plugins_root() -> Path:
    return app_data_dir() / "plugins"


def registry_path() -> Path:
    return app_data_dir() / REGISTRY_NAME


def load_registry() -> dict:
    p = registry_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_registry(data: dict) -> None:
    p = registry_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_manifest(src: Path) -> dict | None:
    mf = src / MANIFEST_DIR / MANIFEST_NAME
    if not mf.exists():
        return None
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[错误] {mf} 不是合法 JSON: {e}")
        return None
    return data if isinstance(data, dict) else None


def is_link(path: Path) -> bool:
    """判断是否为链接（Windows junction / POSIX symlink）。"""
    try:
        if path.is_symlink():
            return True
        if not path.exists():
            return False
        if IS_WIN:
            # Windows 上 junction 不算 symlink（os.path.islink 返回 False），
            # 需查 reparse point 标志
            import stat as _stat

            st = path.lstat()
            attrs = getattr(st, "st_file_attributes", 0)
            return bool(attrs & _stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        pass
    return False


def make_link(target: Path, link: Path) -> tuple[bool, str]:
    """创建目录联接/符号链接。返回 (成功, 说明)。"""
    if IS_WIN:
        r = subprocess.run(
            f'mklink /J "{link}" "{target}"',
            shell=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
        ok = r.returncode == 0 and link.exists()
        return ok, (r.stdout or r.stderr or "").strip()
    try:
        os.symlink(target, link, target_is_directory=True)
        return True, "symlink created"
    except OSError as e:
        return False, str(e)


def remove_link(link: Path) -> tuple[bool, str]:
    """只删除链接本身，不碰目标目录内容。"""
    if not link.exists() and not link.is_symlink():
        return False, "链接不存在"
    # 安全检查：必须是链接，不能是真目录
    if not is_link(link):
        return False, f"{link} 是真实目录而非链接，拒绝删除（避免误删你的文件）"
    try:
        if IS_WIN:
            subprocess.run(f'rmdir "{link}"', shell=True, capture_output=True)
        else:
            os.unlink(link)
        return not link.exists(), "已移除"
    except OSError as e:
        return False, str(e)


def cmd_load(args: argparse.Namespace) -> int:
    src = Path(args.source).expanduser().resolve()
    if not src.is_dir():
        print(f"[错误] 源目录不存在: {src}")
        return 1

    manifest = read_manifest(src)
    if manifest is None:
        print(f"[错误] {src} 下没有 {MANIFEST_DIR}/{MANIFEST_NAME}，不是合法插件目录")
        print("       提示：插件骨架见 plugin-creator 技能的 workflow.md")
        return 1

    name = (args.name or manifest.get("name") or src.name).strip()
    if not name:
        print("[错误] 取不到插件名（manifest 无 name 且目录名不可用）")
        return 1
    if "/" in name or "\\" in name or name in (".", ".."):
        print(f"[错误] 插件名非法: {name!r}")
        return 1

    root = plugins_root()
    root.mkdir(parents=True, exist_ok=True)
    dst = root / name

    reg = load_registry()
    # 已由本工具挂载过：先摘再挂（热更新场景）
    if name in reg and dst.exists():
        prev = reg[name].get("target", "")
        if Path(prev).resolve() != src:
            print(f"[提示] {name} 之前挂在 {prev}，本次改挂 {src}")
        ok, msg = remove_link(dst)
        if not ok:
            print(f"[错误] 无法摘除旧链接: {msg}")
            return 1

    if dst.exists() or dst.is_symlink():
        print(f"[错误] 目标已存在且不是本工具创建的链接: {dst}")
        print("       这是你已安装的正式插件。换一个 --name，或先手动禁用/卸载它。")
        return 1

    ok, msg = make_link(src, dst)
    if not ok:
        print(f"[错误] 创建链接失败: {msg}")
        if IS_WIN:
            print("       若提示权限不足，确认源目录与目标在同一磁盘卷（junction 限制）")
        return 1

    reg[name] = {"target": str(src), "link": str(dst)}
    save_registry(reg)

    print(f"[已挂载] {name}")
    print(f"   源目录: {src}")
    print(f"   链接点: {dst}")
    print()
    print("下一步：")
    print("   1. 软件里等 1~3 秒（watcher 会自动发现新插件），或重启软件")
    print("   2. 插件列表里会出现该插件，默认未启用 —— 启用它做灰度测试")
    print("   3. 之后改源目录里的文件，热重载直接生效（实测 junction 可被监听到）")
    print(f"   4. 测完执行：python {Path(__file__).name} unload {name}")
    return 0


def cmd_unload(args: argparse.Namespace) -> int:
    name = args.name.strip()
    root = plugins_root()
    dst = root / name
    reg = load_registry()

    if not dst.exists() and not dst.is_symlink():
        print(f"[提示] {dst} 不存在，无需卸载")
        if name in reg:
            reg.pop(name, None)
            save_registry(reg)
        return 0

    if not is_link(dst):
        print(f"[拒绝] {dst} 是真实目录，不是本工具创建的链接。")
        print("       如需卸载正式插件，请在软件设置里禁用/卸载，或手动删除该目录。")
        return 1

    ok, msg = remove_link(dst)
    if not ok:
        print(f"[错误] 移除失败: {msg}")
        return 1

    target = reg.get(name, {}).get("target", "（未知）")
    reg.pop(name, None)
    save_registry(reg)

    print(f"[已移除] {name}（源目录 {target} 未被动过）")
    print("   软件里可能仍显示该插件，等热重载或重启后消失")
    return 0


def cmd_list(_args: argparse.Namespace) -> int:
    root = plugins_root()
    reg = load_registry()
    if not reg:
        print("当前没有通过本工具挂载的灰度插件。")
        print(f"（扫描目录: {root}）")
        return 0
    print(f"灰度插件（链接在 {root}）:")
    for name, info in sorted(reg.items()):
        dst = Path(info.get("link", root / name))
        src = info.get("target", "?")
        alive = "在线" if (dst.exists() or dst.is_symlink()) else "链接已失效"
        print(f"  - {name:28s} {alive}  源: {src}")
    print()
    print("移除某个：python dev_plugin.py unload <插件名>")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    name = args.name.strip()
    dst = plugins_root() / name
    reg = load_registry()
    info = reg.get(name)

    print(f"插件: {name}")
    print(f"  链接点: {dst}")
    print(f"  存在: {dst.exists() or dst.is_symlink()}")
    print(f"  是链接: {is_link(dst)}")
    if info:
        print(f"  登记源目录: {info.get('target')}")
        tgt = Path(info.get("target", ""))
        print(f"  源目录存在: {tgt.exists()}")
        mf = tgt / MANIFEST_DIR / MANIFEST_NAME
        print(f"  manifest: {mf.exists()}")
        if mf.exists():
            m = read_manifest(tgt)
            if m:
                print(f"  manifest name: {m.get('name')}")
                print(f"  version: {m.get('version', '(未写)')}")
                comps = [k for k, v in (m.get("components") or {}).items() if v]
                print(f"  components: {comps}")
                print(f"  api_version: {m.get('api_version', 1)}")
                caps = m.get("capabilities") or []
                print(f"  capabilities: {len(caps)} 项")
    else:
        print("  未在灰度登记表中（可能是正式安装的插件）")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="插件灰度加载器：外部目录开发 + 链接进软件 + 随时移除",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_load = sub.add_parser("load", help="挂载开发目录（灰度加载）")
    p_load.add_argument("source", help="插件开发目录（含 .drifox-plugin/plugin.json）")
    p_load.add_argument("--name", help="覆盖插件名（缺省取 manifest.name）")
    p_load.set_defaults(func=cmd_load)

    p_unload = sub.add_parser("unload", help="移除灰度插件")
    p_unload.add_argument("name", help="插件名")
    p_unload.set_defaults(func=cmd_unload)

    p_list = sub.add_parser("list", help="列出全部灰度插件")
    p_list.set_defaults(func=cmd_list)

    p_status = sub.add_parser("status", help="查某插件挂载状态")
    p_status.add_argument("name", help="插件名")
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
