"""插件提供的文本引用。复用附件列表、输入历史和撤回，不把引用正文写入编辑器。"""

from pathlib import Path
import re
from uuid import uuid4

from ..dependencies import base_paths

_MAX_BYTES = 256 * 1024


def create_context(title: str, text: str) -> str:
    """用独立目录隔离同名引用。文件名只用于显示，不接受调用方提供的路径。"""
    # UTF-8 每个字符至少一字节。超长粘贴会改存为普通附件，避免先完整编码再丢弃。
    content = text.encode("utf-8") if len(text) <= _MAX_BYTES else b""
    if not content or len(content) > _MAX_BYTES:
        raise ValueError("引用内容为空或超过 256 KiB")
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*\[\]\u202a-\u202e\u2066-\u2069]', " ", title)
    name = " ".join(name.split())[:48].strip(" .") or "引用"
    folder = base_paths.get_app_data_dir() / "input-context" / uuid4().hex
    folder.mkdir(mode=0o700, parents=True)
    path = folder / f"{name}.md"
    path.write_bytes(content)
    return str(path)


def context_file(path: str) -> Path | None:
    """仅展开应用管理的引用，普通附件仍按原规则只发路径。"""
    file = Path(path)
    if file.suffix != ".md" or not re.fullmatch("[0-9a-f]{32}", file.parent.name):
        return None
    root = base_paths.get_app_data_dir() / "input-context"
    if file.parent.parent != root or root.is_symlink() or file.parent.is_symlink() or file.is_symlink():
        return None
    return file


def read_context(path: str) -> str | None:
    file = context_file(path)
    if file is None:
        return None
    try:
        with file.open("rb") as stream:
            content = stream.read(_MAX_BYTES + 1)
        return content.decode("utf-8") if len(content) <= _MAX_BYTES else None
    except OSError, UnicodeError:
        return None
