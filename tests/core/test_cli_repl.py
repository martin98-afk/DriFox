"""终端内置命令不会误发给模型，供应商列表说明未设置的默认值。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.cli import dependencies, entry


@pytest.mark.parametrize("command", ["/quit", "  /exit  "])
def test_local_exit_preserves_ordinary_input(monkeypatch, capsys, command):
    backend = Mock()
    backend.send_message_to_engine.return_value = False
    inputs = iter(["/help", "/clear", "/exit/notes.txt", command, "退出后不再读取"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))

    entry._run_repl(backend, SimpleNamespace(no_banner=True))

    backend.create_session.assert_called_once_with()
    backend.send_message_to_engine.assert_called_once_with("/exit/notes.txt")
    output = capsys.readouterr().out
    assert "/exit" in output and "/quit" in output


def test_providers_describe_missing_default_model(monkeypatch, capsys):
    settings = SimpleNamespace(
        llm_saved_providers=SimpleNamespace(value={}),
        llm_selected_model=SimpleNamespace(value=""),
    )
    providers = {"custom": SimpleNamespace(default_model=""), "local": SimpleNamespace(default_model="demo")}
    registry = SimpleNamespace(names=providers.keys, get=providers.get)
    monkeypatch.setattr(dependencies, "base_settings", lambda: settings)
    monkeypatch.setattr(
        dependencies,
        "provider_registry",
        SimpleNamespace(ProviderRegistry=SimpleNamespace(get_instance=lambda: registry)),
    )

    entry._run_providers(SimpleNamespace(json=False))

    output = capsys.readouterr().out
    assert "未设默认模型" in output and "()" not in output
    assert "(demo)" in output
