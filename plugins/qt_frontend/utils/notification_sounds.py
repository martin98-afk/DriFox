"""智能体通知和设置页试听共用的提示音。仅播放自带音效时加载 QtMultimedia。"""

from pathlib import Path

from loguru import logger

from ..dependencies import config_items

NOTIFICATION_SOUNDS = config_items.NOTIFICATION_SOUNDS
_SOUND_DIR = Path(__file__).resolve().parents[1] / "resources" / "sounds"
_effect = None
_pending = False


def _on_status_changed() -> None:
    """只播放最后一次选择，加载期间改选静音或其他音效时取消旧请求。"""
    global _pending
    if not _pending or _effect is None:
        return
    if _effect.status() == _effect.Ready:
        _pending = False
        _effect.play()
    elif _effect.status() == _effect.Error:
        from PyQt5.QtWidgets import QApplication

        _pending = False
        logger.warning(f"无法加载通知音效 {_effect.source().toLocalFile()}，使用系统提示音")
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
    if key == "none":
        return
    if key == "beep" or key not in NOTIFICATION_SOUNDS:
        QApplication.beep()
        return

    try:
        from PyQt5.QtCore import QUrl
        from PyQt5.QtMultimedia import QSoundEffect

        if _effect is None:
            _effect = QSoundEffect(QApplication.instance())
            _effect.statusChanged.connect(_on_status_changed)
        source = QUrl.fromLocalFile(str(_SOUND_DIR / f"{key}.wav"))
        if _effect.source() != source:
            _effect.setSource(source)
        _pending = True
        _on_status_changed()
    except Exception as exc:  # 音频后端不可用时仍须发送通知
        _pending = False
        logger.warning(f"通知音效播放失败，使用系统提示音: {exc}")
        QApplication.beep()
