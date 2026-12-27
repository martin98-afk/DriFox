"""系统选模卡与项目托盘互斥。"""

import sys

import pytest
from PyQt5.QtWidgets import QApplication


@pytest.fixture(scope="module")
def _qapp():
    return QApplication.instance() or QApplication(sys.argv)


class TestProjectTrayYieldsToSystemCard:
    """系统卡片打开让位：托盘随输入区一起隐藏，关闭按欢迎布局恢复"""

    @pytest.fixture
    def host(self, _qapp):
        from types import MethodType

        from PyQt5.QtWidgets import QWidget

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        name = "_skeleton_placeholder"

        class _FakeWindow(QWidget):
            pass

        inst = _FakeWindow()
        # 托盘用真实 Qt widget 替身，断言 isVisible/isHidden
        tray = QWidget(inst)
        tray.show()
        inst._project_tray = tray
        inst._welcome_layout_active = True
        inst._system_cards_open = False
        inst.input_area = QWidget(inst)
        inst.input_area.show()
        inst._input_card_wrapper = QWidget(inst)
        inst._input_card = QWidget(inst._input_card_wrapper)
        inst._apply_bottom_input_stack_style = lambda *a, **k: None
        inst._on_input_area_height_changed = lambda *a, **k: None
        inst._input_area_collapsed = False
        inst._input_card_uncollapsed_h = 91
        inst._start_input_collapse_anim = lambda *a, **k: None
        inst._window_id = "test-window"

        class _Mgr:
            def is_card_visible(self, cid, wid):
                return False

        inst._card_manager = _Mgr()
        inst._system_card_ids = set()
        for method in ("_on_system_card_opened", "_on_system_card_closed"):
            setattr(inst, method, MethodType(getattr(OpenAIChatToolWindow, method), inst))
        return inst

    def test_open_hides_tray(self, host):
        host._on_system_card_opened("model_selector")
        assert host._project_tray.isHidden(), "系统卡片打开时项目托盘必须让位"

    def test_close_restores_tray_in_welcome_layout(self, host):
        host._on_system_card_opened("model_selector")
        host._on_system_card_closed("model_selector")
        assert not host._project_tray.isHidden(), "欢迎布局下关闭卡片应恢复托盘"

    def test_close_keeps_tray_hidden_outside_welcome(self, host):
        host._welcome_layout_active = False
        host._on_system_card_opened("model_selector")
        host._on_system_card_closed("model_selector")
        assert host._project_tray.isHidden(), "非欢迎布局不应凭空露出托盘"
