"""约束仓库源文件的物理行数，包含新增但尚未暂存的代码。"""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIMIT = 10_000
SOURCE_SUFFIXES = frozenset(
    ".py .pyi .js .mjs .cjs .ts .tsx .jsx .mts .cts .vue .svelte .css .scss .html .htm .sql .swift .rs "
    ".c .cc .cpp .h .hpp .m .mm .go .java .kt .rb .lua .sh .bash .zsh .ps1 .cmd .bat .spec .iss".split()
)


def _sources():
    if (ROOT / ".git").exists():
        files = subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT
        )
        paths = (ROOT / os.fsdecode(name) for name in files.split(b"\0") if name)
    else:
        # 导出源码包也能检查，跳过本地运行时和构建产物。
        paths = _exported_files()
    for path in paths:
        if path.suffix.lower() in SOURCE_SUFFIXES and path.is_file() and not path.is_symlink():
            yield path


def _exported_files():
    skip = {".drifox", ".venv", "build", "dist", "node_modules", "__pycache__", "target"}
    for folder, dirs, names in ROOT.walk():
        dirs[:] = [d for d in dirs if d not in skip]
        for name in names:
            yield folder / name


def test_source_files_at_most_ten_thousand_lines():
    oversized = {}
    for path in _sources():
        if path.stat().st_size <= LIMIT:
            continue
        with path.open("rb") as source:
            size = sum(1 for _ in source)
        if size > LIMIT:
            oversized[str(path.relative_to(ROOT))] = size
    assert not oversized, f"以下源码文件超过 {LIMIT} 行，请按职责拆分或去除重复实现 {oversized}"
