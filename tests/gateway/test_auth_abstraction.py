import pytest
from unittest.mock import Mock
from plugins.integrations import auth


def test_unknown_and_unbound_backend(monkeypatch):
    monkeypatch.setattr(auth, "_BACKENDS", {})
    with pytest.raises(ValueError):
        auth.get_oauth_backend("unknown")
    with pytest.raises(ValueError):
        auth.get_oauth_backend()


def test_registered_backend(monkeypatch):
    backend = Mock()
    backend.is_bound.return_value = True
    monkeypatch.setattr(auth, "_BACKENDS", {"test": lambda: backend})
    assert auth.get_oauth_backend("test") is backend
    assert auth.get_oauth_backend() is backend
