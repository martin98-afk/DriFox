# -*- coding: utf-8 -*-
import importlib.util, importlib, sys
from pathlib import Path
import pytest


def _load_pkg():
    name = "_pe_ui_test"
    if name in sys.modules:
        return sys.modules[name]
    root = Path("/Users/dingma/.drifox/workspaces/DriFoxPlugins/plugins/prompt-enhancer/ui")
    spec = importlib.util.spec_from_file_location(name, str(root / "__init__.py"), submodule_search_locations=[str(root)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    for sub in ("core", "runner", "yimoyiyang", "workshop", "settings_ui"):
        importlib.import_module(f"{name}.{sub}")
    return mod


class _MemStore:
    def __init__(self, *a, **k): pass
    def get(self, *a, **k): return None
    def set_values(self, *a, **k): return True


def test_repro_home_card(ui_app, qtbot, monkeypatch, tmp_path):
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
    from app.utils.design_tokens import Animations
    import app.plugins.managers.plugin_config_store as pcs
    pkg = _load_pkg()
    wk = sys.modules["_pe_ui_test.workshop"]
    monkeypatch.setattr(pcs, "PluginConfigStore", _MemStore)
    monkeypatch.setattr(wk, "PluginConfigStore", _MemStore)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(window, "_get_current_workdir", lambda: str(tmp_path))
    window._create_new_session()
    window._show_initial_welcome()
    footer = window._welcome_footer
    qtbot.waitUntil(lambda: footer.showing_home, timeout=10000)
    qtbot.wait(300)
    composer = window._bottom_input_container
    popup = window._completion_container
    card = wk.WorkshopCard(None)
    card._ctx = {"main_widget": window}
    popup.add_card("pe-workshop", card)
    card.show()
    popup._do_expand()
    qtbot.wait(1500)
    v = card._web_view
    print("\nHOME composer", composer.geometry(), "popup", popup.geometry(), "card", card.geometry(), "view", v.geometry() if v else None)
    if v:
        res = {}
        v.page().runJavaScript("JSON.stringify({ih:window.innerHeight, iw:window.innerWidth, outer:document.querySelector('.outer')?document.querySelector('.outer').getBoundingClientRect().height:null, stage:document.getElementById('stage')?document.getElementById('stage').getBoundingClientRect().height:null, ang:document.getElementById('angItems')?document.getElementById('angItems').getBoundingClientRect().height:null})", lambda x: res.update(v=x))
        qtbot.wait(500)
        print("JS", res)
    print("popup visible", popup.isVisible(), "gap", composer.mapTo(window, composer.rect().topLeft()).y() - (popup.y() + popup.height()))
