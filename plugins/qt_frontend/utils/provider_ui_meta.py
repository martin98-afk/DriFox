"""Compatibility helpers for the two provider editors."""

from ..dependencies import editor_settings


def get_auth_type(provider_name: str, saved_auth_type: str = "") -> str:
    return editor_settings.provider_info(provider_name, saved_auth_type)["auth"]


def get_preset_urls(provider_name: str) -> list[str]:
    return editor_settings.provider_info(provider_name)["urls"]


def get_family(provider_name: str) -> str:
    return editor_settings.provider_info(provider_name)["family"]


def recover_provider_login(provider_name: str, original: dict, payload: dict, login_key: str) -> None:
    if editor_settings.restore_login(provider_name, original, payload, login_key):
        payload["API_KEY"] = str(original["API_KEY"]).strip()
