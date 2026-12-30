"""Git 工作树的回合快照。独立 index，只在用户启用的工作树记录。"""
from __future__ import annotations

import os
import re
from contextlib import contextmanager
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
    """按「对话回合」给 Git 工作树打快照，用于回合结束后回滚文件改动。

    快照存在 ``refs/worktree/drifox-turns/`` 命名空间（每工作树独立，不污染分支）。
    插件若要实现自己的「撤销本轮文件改动」，用它而不是自己调 git。

    Args:
        cwd: 工作树内任意路径，构造时解析出仓库根与 git 目录。
    """

    def __init__(self, cwd):
        self.root = Path(os.fsdecode(_git(cwd, "rev-parse", "--show-toplevel").rstrip(b"\r\n")))
        self.gitdir = Path(os.fsdecode(_git(self.root, "rev-parse", "--absolute-git-dir").rstrip(b"\r\n")))
        self.marker = self.gitdir / "drifox-record-turns"
        # refs/worktree/ 是 Git 规定的每工作树独立命名空间。
        self.prefix = "refs/worktree/drifox-turns/"

    @contextmanager
    def raw_worktree(self):
        """私有 Git 目录以最高优先级禁用内容转换，按磁盘字节捕获并恢复。"""
        with tempfile.TemporaryDirectory(dir=self.gitdir) as tmp:
            private = Path(tmp)
            fmt = _git(self.root, "rev-parse", "--show-object-format").decode().strip()
            _git(self.root, "init", "--bare", "--template=", f"--object-format={fmt}", tmp)
            info = private / "info"
            info.mkdir(exist_ok=True)
            (info / "attributes").write_bytes(b"* -text -crlf !eol -ident -filter !working-tree-encoding\n")
            objects = _git(self.root, "rev-parse", "--path-format=absolute", "--git-path", "objects")
            yield {
                **os.environ,
                "GIT_DIR": tmp,
                "GIT_WORK_TREE": str(self.root),
                "GIT_OBJECT_DIRECTORY": os.fsdecode(objects.rstrip(b"\r\n")),
                "GIT_INDEX_FILE": str(private / "index"),
            }

    def tree(self):
        listed = _git(self.root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        files = []
        for raw in set(listed.split(b"\0")) - {b""}:
            path = self.root / os.fsdecode(raw)
            if path.is_symlink() or path.is_file():
                files.append(raw)
        with self.raw_worktree() as env:
            if files:
                _git(self.root, "update-index", "--add", "-z", "--stdin", env=env, data=b"\0".join(files) + b"\0")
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

    def files(self, turn):
        if turn not in self.list():
            raise ValueError("当前工作树没有这个回合")
        before, after = (self.prefix + turn + suffix for suffix in ("/before", "/after"))
        names = _git(self.root, "diff", "--no-renames", "--name-only", "-z", before, after).split(b"\0")
        return [os.fsdecode(name) for name in names if name]

    def changes(self, turn, paths=(), restore=False):
        changed = set(self.files(turn))
        before, after = (self.prefix + turn + suffix for suffix in ("/before", "/after"))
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
        with self.raw_worktree() as env:
            _git(self.root, "apply", "--reverse", "--whitespace=nowarn", "-", data=patch, env=env)
        return b""
