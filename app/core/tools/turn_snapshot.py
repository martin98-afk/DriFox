"""Git 工作树的回合快照。独立 index，只在用户启用的工作树记录。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from loguru import logger


def _git(root, *args, env=None, data=None):
    result = subprocess.run(
        ["git", "--literal-pathspecs", "-c", "core.fsmonitor=false", *args],
        cwd=root, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", "replace").strip() or "Git 操作失败")
    return result.stdout


class TurnSnapshots:
    def __init__(self, cwd):
        self.root = Path(os.fsdecode(_git(cwd, "rev-parse", "--show-toplevel").rstrip(b"\r\n")))
        self.gitdir = Path(os.fsdecode(_git(self.root, "rev-parse", "--absolute-git-dir").rstrip(b"\r\n")))
        self.marker = self.gitdir / "drifox-record-turns"
        # refs/worktree/ 是 Git 规定的每工作树独立命名空间。
        self.prefix = "refs/worktree/drifox-turns/"

    def tree(self):
        with tempfile.TemporaryDirectory(dir=self.gitdir) as tmp:
            index = Path(tmp) / "index"
            original = self.gitdir / "index"
            if original.exists():
                shutil.copyfile(original, index)
            env = {**os.environ, "GIT_INDEX_FILE": str(index)}
            _git(self.root, "add", "-A", "--", ".", env=env)
            return _git(self.root, "write-tree", env=env).decode().strip()

    @classmethod
    def start(cls, cwd):
        if not cwd:
            return None
        try:
            # 未启用时不开 Git 子进程。支持 linked worktree 的 gitdir 文件。
            for folder in (Path(cwd), *Path(cwd).parents):
                dotgit = folder / ".git"
                if dotgit.is_file():
                    line = dotgit.read_text(encoding="utf-8").strip()
                    if not line.startswith("gitdir: "):
                        return None
                    dotgit = folder / line[8:]
                if dotgit.is_dir():
                    if not (dotgit / "drifox-record-turns").is_file():
                        return None
                    store = cls(cwd)
                    return store, store.tree()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            logger.warning(f"回合快照创建失败：{exc}")
        return None

    def finish(self, before, session_id=""):
        after = self.tree()
        if before == after:
            return None
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        session = re.sub("[^a-zA-Z0-9-]", "", session_id or "")[:32] or "session"
        turn = f"{stamp}-{session}-{uuid.uuid4().hex[:12]}"
        ref = self.prefix + turn
        _git(self.root, "update-ref", "--stdin", data=f"create {ref}/before {before}\ncreate {ref}/after {after}\n".encode())
        return turn

    def list(self):
        refs = _git(self.root, "for-each-ref", "--format=%(refname)", self.prefix).decode().splitlines()
        return sorted((ref[len(self.prefix):-6] for ref in refs if ref.endswith("/after")), reverse=True)

    def changes(self, turn, paths=(), restore=False):
        if turn not in self.list():
            raise ValueError("当前工作树没有这个回合")
        before, after = (self.prefix + turn + suffix for suffix in ("/before", "/after"))
        names = _git(self.root, "diff", "--no-renames", "--name-only", "-z", before, after).split(b"\0")
        changed = {os.fsdecode(name) for name in names if name}
        if any(path not in changed for path in paths):
            raise ValueError("请选择该回合实际变动的文件，使用仓库根相对路径")
        if not restore:
            return _git(self.root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", before, after, "--", *paths)
        if not paths:
            raise ValueError("恢复需要明确选择文件")
        current = self.tree()
        if _git(self.root, "diff", "--name-only", "-z", after, current, "--", *paths):
            raise ValueError("所选文件在回合结束后有变化，已取消恢复")
        for name in paths:
            path = self.root / name
            if any(p.is_symlink() or p.is_junction() for p in path.parents if p.is_relative_to(self.root)):
                raise ValueError(f"文件的父目录已成为链接：{name}")
            if path.is_dir() or (os.path.lexists(path) and not _git(self.root, "ls-tree", "-z", after, "--", name)):
                raise ValueError(f"目标位置已被占用：{name}")
        patch = _git(self.root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--binary",
                     "--full-index", "--src-prefix=a/", "--dst-prefix=b/", before, after, "--", *paths)
        _git(self.root, "apply", "--reverse", "--whitespace=nowarn", "-", data=patch)
        return b""
