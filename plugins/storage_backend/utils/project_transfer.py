"""项目包下载与恢复。由调用方提供本机已绑定的工作区，压缩包不能自行指定写入位置。"""

import os
import re
import shutil
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path


def download(url: str) -> Path:
    import requests

    target = None
    try:
        with requests.get(url, timeout=60, stream=True) as response:
            if response.status_code != 200:
                raise ValueError(f"服务器返回 HTTP {response.status_code}")
            with tempfile.NamedTemporaryFile(suffix=".drifox_project", prefix="drifox_import_", delete=False) as tmp:
                target = Path(tmp.name)
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    tmp.write(chunk)
        return target
    except Exception as exc:
        if target is not None:
            target.unlink(missing_ok=True)
        if isinstance(exc, requests.exceptions.Timeout):
            raise TimeoutError("下载超时 (60s)") from exc
        if isinstance(exc, requests.exceptions.ConnectionError):
            raise ConnectionError("网络连接失败") from exc
        raise


@contextmanager
def downloaded_archive(url):
    """Keep ownership of downloaded files, including if the import or its window disappears."""
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    path = download(url)
    try:
        yield str(path)
    finally:
        with suppress(OSError):
            path.unlink(missing_ok=True)


def restore_target(project_name, original, workspace, known_root=""):
    name = re.sub(r'[<>:"/\\|?*]', "_", (project_name or "")[:40]).strip()
    if name in {"", ".", ".."}:
        name = "imported_project"
    workspace = Path(workspace)
    default = workspace / name
    bound = bool(known_root and original and Path(known_root).is_dir() and Path(known_root).resolve() == Path(original).resolve())
    return (Path(known_root) if bound else default), bound


def _copy_entry(item, dest, created):
    if item.is_dir():
        dest.mkdir()
        created.append(dest)
        for child in item.iterdir():
            _copy_entry(child, dest / child.name, created)
    else:
        with item.open("rb") as src, dest.open("xb") as out:
            created.append(dest)
            shutil.copyfileobj(src, out)
    shutil.copystat(item, dest)


def restore_files(result, workspace, known_root=""):
    """仅恢复已解包的项目文件。冲突时整个项目保存在独立的新目录。"""
    source = Path(result["extract_dir"])
    if not source.is_dir() or source.is_symlink():
        raise ValueError("导入暂存目录不可用")
    items = list(source.iterdir())
    if not items:
        return None
    if any(entry.is_symlink() for entry in source.rglob("*")):
        raise ValueError("暂存目录包含符号链接")
    workspace = Path(workspace)
    target, bound = restore_target(result.get("project_name"), result.get("original_root"), workspace, known_root)
    conflict = (
        target.is_symlink()
        or (target.exists() and not target.is_dir())
        or any(os.path.lexists(target / item.name) for item in items)
    )
    created = []
    if conflict:
        workspace.mkdir(parents=True, exist_ok=True)
        target = Path(tempfile.mkdtemp(prefix=f"{target.name}-导入-", dir=workspace))
        created.append(target)
    elif not target.exists():
        target.mkdir(parents=True)
        created.append(target)
    try:
        for item in items:
            _copy_entry(item, target / item.name, created)
    except OSError:
        # 只回滚本次成功创建的条目。并发新增的其他文件和非空目录保留原样。
        for path in reversed(created):
            with suppress(OSError):
                if path.is_dir():
                    path.rmdir()
                else:
                    path.unlink()
        raise
    return {"path": str(target), "conflict": conflict, "original": bound and not conflict}


def _image_refs(session):
    for message in session.get("messages", []):
        content = message.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "image_ref":
                    yield block


def pack_images(archive, session, root, packed):
    """原图按内容去重。只读取持久化目录的图片，不接触用户原始附件路径。"""
    base = (Path(root) / "screenshots" / "persisted").resolve()
    for block in _image_refs(session):
        ref = block["image_ref"]
        name = ref["file"]
        sid = ref["session_id"]
        if not re.fullmatch(r"[a-f0-9]{16}\.(?:png|jpg|bin)", name) or not sid or Path(sid).name != sid:
            raise ValueError("图片引用无效")
        member = f"images/{name}"
        if member not in packed:
            path = base / sid / name
            if not path.resolve().is_relative_to(base) or path.is_symlink() or not path.is_file():
                raise OSError(f"会话图片缺失 {name}")
            archive.write(path, member)
            packed.add(member)


def restore_images(archive, session, root):
    """新格式项目包从 ZIP 流式重建本地引用。旧包没有独立图片，沿用本机历史引用。"""
    from ..store.session_repository import persist_image_chunks

    restored = {}
    sid = session["session_id"]
    for block in _image_refs(session):
        ref = block["image_ref"]
        name = ref["file"]
        member = f"images/{name}"
        if name not in restored:
            if not re.fullmatch(r"[a-f0-9]{16}\.(?:png|jpg|bin)", name):
                raise ValueError("项目包中的图片引用无效")
            mime = ref["meta"].split(";")[0]
            target = sid if re.fullmatch(r"[a-zA-Z0-9_-]+", sid) else "import-" + name[:16]
            with archive.open(member) as src:
                image = persist_image_chunks(iter(lambda: src.read(256 * 1024), b""), mime, target, root)
            if image["image_ref"]["file"] != name:
                raise ValueError("项目包图片与会话引用不一致")
            restored[name] = image["image_ref"]
        block["image_ref"] = dict(restored[name], meta=ref["meta"])
