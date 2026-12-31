"""将已配对手机随消息提交的文件保存到插件目录，供宿主按路径读取。"""

import base64
import binascii
import re
import shutil
import tempfile
from pathlib import Path

MAX_FILES = 8
MAX_BYTES = 16 * 1024 * 1024
_INVALID_NAME = re.compile(r'[\x00-\x1f\x7f\ud800-\udfff<>:"/\\|?*]')
_RESERVED = re.compile(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)


class UploadError(ValueError):
    """可直接在手机端展示的附件校验错误。"""


def valid_filename(name: str) -> bool:
    return (
        isinstance(name, str)
        and bool(name.strip())
        and not name.endswith((".", " "))
        and not _INVALID_NAME.search(name)
        and not _RESERVED.match(name)
        and len(name.encode("utf-8")) <= 255
    )


def send_files(data_dir: Path, files: list, enqueue) -> bool:
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise UploadError("每条消息可添加 1 至 8 个附件")
    root = data_dir / "uploads"
    root.mkdir(mode=0o700, exist_ok=True)
    batch = Path(tempfile.mkdtemp(dir=root))
    paths = []
    size = 0
    accepted = False
    try:
        for index, file in enumerate(files):
            name = file.get("name") if isinstance(file, dict) else None
            if not valid_filename(name) or len(name.encode("utf-8")) > 240:
                raise UploadError("附件文件名无效，请重命名后再选")
            try:
                data = base64.b64decode(file.get("data"), validate=True)
            except ValueError, TypeError, binascii.Error:
                raise UploadError("附件读取失败，请重新选择文件") from None
            size += len(data)
            if size > MAX_BYTES:
                raise UploadError("附件合计超过 16 MiB")
            folder = batch / str(index)
            folder.mkdir()
            path = folder / name
            path.write_bytes(data)
            paths.append(str(path))
        accepted = enqueue(paths)
        return accepted
    finally:
        if not accepted:
            shutil.rmtree(batch)
