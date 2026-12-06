import pathlib
import sys
import types

import pytest

PKG = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "wled_sunrise"
_pkg = types.ModuleType("wled_sunrise")  # the pure modules, without the Home Assistant __init__
_pkg.__path__ = [str(PKG)]
sys.modules.setdefault("wled_sunrise", _pkg)


@pytest.fixture
def auto_enable_custom_integrations(enable_custom_integrations):
    return


try:
    import pytest_socket  # noqa: F401  # Home Assistant's test plugin blocks sockets; this fixture re-enables them
except ImportError:
    @pytest.fixture
    def socket_enabled():
        return
