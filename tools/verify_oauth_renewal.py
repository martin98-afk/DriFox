"""用真实发行包和源码进程交替续期，只使用临时用户目录、虚构凭据和本机桩。"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from tools.eol_guard import write_text_keep_eol as write

_SESSION = """
import importlib.util
import os
import sys
import time
from pathlib import Path

def check_relogin(provider, cache):
    import base64
    import json
    from urllib.error import URLError

    oa = provider._shared()
    previous = {"API_KEY": "previous"}
    claims = {"sub": "local-user", "iss": provider.AUTH_BASE, "client_id": provider.CLIENT_ID,
              provider.JWT_CLAIM_PATH: {"chatgpt_account_id": "workspace"}}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode()
    active = "fresh." + payload + ".mock"
    if os.environ["EXPECTED"] == "seed":
        cache.put("previous", access_token="old." + payload + ".mock", issued_at=1, refresh_denied=True,
                  account_id="workspace", refresh_token="denied", expires_at=time.time()+1800)
        return
    if getattr(sys, "frozen", False):
        oa.open_browser = lambda *a: None
        oa.copy_to_clipboard = lambda *a: None
        oa.interruptible_sleep = lambda *a: None
        requests = []
        def request(url, **kwargs):
            requests.append(url)
            if url == provider.DEVICE_USER_CODE_URL:
                return 200, dict(device_auth_id="mock", user_code="mock", interval=1)
            if url == provider.DEVICE_TOKEN_URL:
                if requests.count(url) == 1:
                    raise oa.OAuthTransportError(url, URLError(OSError("Tunnel connection failed: 503 Service Unavailable")))
                return 200, dict(authorization_code="grant", code_verifier="verifier")
            assert url == provider.TOKEN_URL
            return 200, dict(access_token=active, refresh_token="draft", expires_in=3600)
        oa.request_json = request
        login = provider._login()
        assert requests.count(provider.DEVICE_USER_CODE_URL) == 1
        assert requests.count(provider.DEVICE_TOKEN_URL) == 2
        assert provider._recover_login(previous["API_KEY"], login["api_key"])
        assert not cache.get("draft").get("refresh_token")
    assert provider._authorization(previous) == "Bearer " + active
    assert not cache.get("previous").get("refresh_denied")


def exercise():
    from drifox_zero.sdk import OAuthCache

    root = Path(os.environ["DRIFOX_DATA_DIR"])
    source = Path(getattr(sys, "_MEIPASS", Path.cwd())) / "plugins/system-providers/providers/openai_codex_oauth.py"
    spec = importlib.util.spec_from_file_location("renewal_verification", source)
    provider = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(provider)
    cache = OAuthCache("openai_codex_oauth")
    assert cache.directory.is_relative_to(root)
    cfg = {"API_KEY": "seed"}
    check_relogin(provider, cache)
    calls = []

    def exchange(url, **kwargs):
        calls.append(kwargs["form_body"]["refresh_token"])
        assert calls == [os.environ["EXPECTED"]]
        return 200, dict(access_token="access-" + calls[0], refresh_token="next-" + calls[0], expires_in=3600)

    provider._shared().request_json = exchange
    if getattr(sys, "frozen", False):
        assert provider._authorization(cfg) == "Bearer access-seed"
        assert not calls
        cache.put("seed", expires_at=1)
    if os.environ["EXPECTED"] == "done":
        assert provider._authorization(cfg) == "Bearer access-next-seed"
        assert not calls
    else:
        assert provider._authorization(cfg) == "Bearer access-" + os.environ["EXPECTED"]
        assert provider._force_refresh(cfg)
        assert len(calls) == 1
    assert cfg == {"API_KEY": "seed"}
"""

_PROBE = (
    _SESSION
    + """
def register_services(pool):
    import traceback
    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QApplication
    def check():
        try:
            assert getattr(sys, "frozen", False)
            exercise()
            report = "ok"
        except BaseException:
            report = traceback.format_exc()
        (Path(os.environ["DRIFOX_DATA_DIR"]) / "report").write_bytes(report.encode())
        QApplication.instance().quit()
    QTimer.singleShot(0, check)
"""
)

_SOURCE = (
    _SESSION
    + """
from drifox_zero import configure
configure(Path.cwd())
exercise()
"""
)


def verify(bundle: Path):
    project = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="drifox-oauth-probe-") as tmp:
        root = Path(tmp).resolve()
        app = root / bundle.name
        shutil.copytree(bundle, app, symlinks=True)
        executable = (
            app / "Contents/MacOS/Drifox"
            if app.suffix == ".app"
            else app / ("Drifox.exe" if os.name == "nt" else "Drifox")
        )
        data = root / "data"
        probe = data / "plugins/oauth-probe"
        (probe / ".drifox-plugin").mkdir(parents=True)
        (probe / "services").mkdir()
        manifest = dict(name="oauth-probe", version="1.0.0", api_version=2, components=dict(services=True))
        write(probe / ".drifox-plugin/plugin.json", json.dumps(manifest))
        write(probe / "services/__init__.py", _PROBE)
        (root / "home").mkdir()
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "TMP", "TEMP", "TMPDIR"}
        }
        env.update(
            QT_QPA_PLATFORM="offscreen",
            HOME=str(root / "home"),
            USERPROFILE=str(root / "home"),
            DRIFOX_DATA_DIR=str(data),
            DRIFOX_NO_CODEBUDDY_REFRESH="1",
            DRIFOX_SERVO_SWEEP="0",
            PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring",
        )
        for expected in ("seed", "next-seed", "done"):
            env["EXPECTED"] = expected
            packaged = expected == "next-seed"
            cmd = [str(executable)] if packaged else [sys.executable, "-c", _SOURCE]
            proc = subprocess.run(cmd, cwd=root if packaged else project, env=env, timeout=60, capture_output=True)
            if proc.returncode:
                raise RuntimeError((proc.stdout + proc.stderr).decode(errors="replace")[-2000:])
            if packaged:
                report = (data / "report").read_text()
                if report != "ok":
                    raise RuntimeError(report)
        print("发行包恢复 503 中断的授权，源码重启命中新登录。跨进程续期验证通过。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    verify(parser.parse_args().bundle)
