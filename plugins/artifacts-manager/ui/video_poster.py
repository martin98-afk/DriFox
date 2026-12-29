"""成果栏在后台取小图，解码逻辑与文件树共享。"""

from drifox_zero.sdk import use


def video_poster(path: str) -> bytes:
    return use("service.qt_frontend:video_poster")(path, max_side=384)
