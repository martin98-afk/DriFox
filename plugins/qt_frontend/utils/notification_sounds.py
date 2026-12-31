"""智能体通知与设置页试听共用的异步播放器。Windows 优先用原生 WAV 播放。"""

import sys
from pathlib import Path

from loguru import logger

from ..dependencies import config_items

NOTIFICATION_SOUNDS = config_items.NOTIFICATION_SOUNDS
_SOUND_DIR = Path(__file__).resolve().parents[1] / "resources" / "sounds"
_WINDOWS = sys.platform == "win32"
_windows_active = False
_effect = None
_pending = False


def _try_windows_sound(path: Path | None) -> bool:
    """新文件会替换上一次播放。切到静音或系统音时，显式取消自带音效。"""
    global _windows_active
    if path is None and not _windows_active:
        return False

    try:
        import winsound
    except ImportError as exc:
        logger.warning(f"无法加载 winsound，使用 Qt 播放通知音效: {exc}")
        return False

    if path is not None:
        try:
            flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            winsound.PlaySound(str(path), flags)
            _windows_active = True
            return True
        except (OSError, RuntimeError) as exc:
            logger.warning(f"Windows 播放 {path} 失败，改用 Qt: {exc}")

    # 原生播放失败转到 Qt 时，也不能让前一次的原生试听继续响。
    if _windows_active:
        try:
            winsound.PlaySound(None, 0)
            _windows_active = False
        except (OSError, RuntimeError) as exc:
            logger.warning(f"Windows 停止通知音效失败: {exc}")
    return False


def _on_status_changed() -> None:
    """只播放最后一次选择，加载期间改选静音或其他音效时取消旧请求。"""
    global _effect, _pending
    if not _pending or _effect is None:
        return
    if _effect.status() == _effect.Ready:
        _pending = False
        _effect.play()
    elif _effect.status() == _effect.Error:
        from PyQt5.QtWidgets import QApplication

        _pending = False
        logger.warning(f"无法加载通知音效 {_effect.source().toLocalFile()}，使用系统提示音")
        # 相同 URL 不会触发重新加载，下次试听用新播放器重试。
        _effect.deleteLater()
        _effect = None
        QApplication.beep()


def play_notification_sound(key: str) -> None:
    """在 UI 线程异步播放，复用一个由应用持有的播放器，避免连续试听叠音。"""
    global _effect, _pending
    from PyQt5.QtWidgets import QApplication

    _pending = False
    if _effect is not None:
        try:
            _effect.stop()
        except RuntimeError:  # 原 QApplication 已释放播放器
            _effect = None
    path = _SOUND_DIR / f"{key}.wav" if key in NOTIFICATION_SOUNDS and key not in ("none", "beep") else None
    if _WINDOWS and _try_windows_sound(path):
        return
    if path is None:
        if key != "none":
            QApplication.beep()
        return

    try:
        from PyQt5.QtCore import QUrl
        from PyQt5.QtMultimedia import QSoundEffect

        if _effect is None:
            _effect = QSoundEffect(QApplication.instance())
            _effect.statusChanged.connect(_on_status_changed)
        source = QUrl.fromLocalFile(str(path))
        if _effect.source() != source:
            _effect.setSource(source)
        _pending = True
        _on_status_changed()
    except Exception as exc:  # 音频后端不可用时仍须发送通知
        _pending = False
        logger.warning(f"通知音效播放失败，使用系统提示音: {exc}")
        QApplication.beep()
