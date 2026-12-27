from PyQt5.QtCore import QEvent, QPointF, Qt
from PyQt5.QtGui import QBrush, QMouseEvent, QPainterPath, QPen, QPixmap
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.image_annotations import Mark
from plugins.qt_frontend.widgets.image_gallery import PreviewImage
from plugins.qt_frontend.widgets.image_lightbox import ImageLightbox


def test_zoom_anchor_pan_and_reset(qapp):
    owner = QWidget()
    owner.resize(600, 450)
    owner.show()
    pix = QPixmap(1400, 900)
    pix.fill(Qt.red)
    view = ImageLightbox(pix, owner)
    view.show()
    qapp.processEvents()
    anchor = QPointF(135, 180)
    before = (anchor - view.origin) / view.scale
    view.zoom(24, anchor)
    assert ((anchor - view.origin) / view.scale - before).manhattanLength() < 1e-6
    assert view.scale == 24 and view.image.size() == pix.size()
    origin = QPointF(view.origin)
    for typ, pos, button, buttons in [(QEvent.MouseButtonPress, anchor, Qt.LeftButton, Qt.LeftButton),
            (QEvent.MouseMove, anchor + QPointF(48, 31), Qt.NoButton, Qt.LeftButton),
            (QEvent.MouseButtonRelease, anchor + QPointF(48, 31), Qt.LeftButton, Qt.NoButton)]:
        qapp.sendEvent(view, QMouseEvent(typ, pos, button, buttons, Qt.NoModifier))
    assert view.origin == origin + QPointF(48, 31)
    QTest.keyClick(view, Qt.Key_0)
    assert view.fitted and view.scale < 1
    QTest.keyClick(view, Qt.Key_Escape)
    assert not view.isVisible() and owner.isVisible()
    owner.close()


def test_gallery_nav_buttons_and_keyboard(qapp, qtbot, tmp_path):
    owner = QWidget()
    owner.resize(600, 450)
    owner.show()
    a = tmp_path / "a.png"
    b = tmp_path / "b.png"
    pix_a = QPixmap(200, 100)
    pix_a.fill(Qt.red)
    assert pix_a.save(str(a))
    pix_b = QPixmap(300, 120)
    pix_b.fill(Qt.blue)
    assert pix_b.save(str(b))
    gallery = [PreviewImage(path=str(a)), PreviewImage(path=str(b))]
    view = ImageLightbox(pix_a, owner, annotation_dir=tmp_path / "ann", gallery=gallery, index=0)
    view.show()
    qapp.processEvents()
    assert view.gallery is not None and view.index == 0
    assert view._nav_prev.isVisible() and view._nav_next.isVisible()
    # 切换箭头固定在窗口左右两侧、垂直居中，不随图片宽度贴在图片边上
    assert view._nav_prev.geometry().x() == 20
    assert view._nav_next.geometry().x() == view.width() - view._nav_next.width() - 20
    assert abs(view._nav_prev.geometry().center().y() - view.height() / 2) <= 1
    assert abs(view._nav_next.geometry().center().y() - view.height() / 2) <= 1
    view.annotations.marks.append(Mark(QPainterPath(), QPen(), QBrush()))
    QTest.keyClick(view, Qt.Key_Right)
    qtbot.waitUntil(lambda: view.index == 1)
    assert view.index == 1 and view.image.size() == pix_b.size()
    assert view.annotations.marks == []
    QTest.mouseClick(view._nav_next, Qt.LeftButton)
    qtbot.waitUntil(lambda: view.index == 0)
    assert view.index == 0 and view.image.size() == pix_a.size()
    QTest.keyClick(view, Qt.Key_Left)
    qtbot.waitUntil(lambda: view.index == 1)
    assert view.index == 1
    QTest.keyClick(view, Qt.Key_PageDown)
    qtbot.waitUntil(lambda: view.index == 0)
    assert view.index == 0
    QTest.keyClick(view, Qt.Key_Escape)
    owner.close()


def test_single_image_has_no_gallery_nav(qapp):
    owner = QWidget()
    owner.resize(400, 300)
    owner.show()
    pix = QPixmap(100, 80)
    pix.fill(Qt.green)
    view = ImageLightbox(pix, owner, gallery=[PreviewImage(pixmap=pix)], index=0)
    view.show()
    qapp.processEvents()
    assert view.gallery is None and view._nav_prev is None and view._nav_next is None
    QTest.keyClick(view, Qt.Key_Escape)
    owner.close()
