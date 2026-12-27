from drifox_zero.capabilities.catalog import service_owner
from drifox_zero.sdk import _SYMBOLS

from build import bundle_data, runtime_packages


def test_pyinstaller_analyzes_every_lazy_sdk_provider_and_ships_editable_sources():
    owners = {service_owner(cid) for cid, _ in _SYMBOLS.values()}
    assert owners and None not in owners
    packages = set(runtime_packages())
    assert "drifox_zero" in packages
    assert {f"plugins.{owner}" for owner in owners} <= packages
    assert ("plugins", "plugins") in bundle_data
