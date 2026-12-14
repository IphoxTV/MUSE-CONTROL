"""Windows smoke: imports, config flags, desktop/window enumeration."""
import atexit
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent import Config, LocalAgent, parse_args

config = parse_args(["--enable-input"])
assert config.enable_input and not config.enable_write
assert not config.enable_scripts and not config.enable_clipboard
_tmp = tempfile.mkdtemp(prefix="muse-smoke-")
atexit.register(lambda: shutil.rmtree(_tmp, ignore_errors=True))
agent = LocalAgent(Config(
    roots=[Path.cwd()], runtime_dir=Path(_tmp) / "runtime",
    token="smoke-token-0123456789abcdefXYZ"))
assert isinstance(agent.desktop_files(), list)
assert isinstance(agent.list_windows(), list)
assert (Path(__file__).resolve().parents[1] / "src" / "page.html").exists()
caps = agent.capture_capabilities()
assert caps["engine"] in {"gdi-captureblt", "dxgi-desktop-duplication"} and caps["wgc_active"] is False
assert isinstance(caps["wgc_available"], bool)
root = Path(__file__).resolve().parents[1]
source = "\n".join(p.read_text(encoding="utf-8") for p in [root / "src" / "agent.py", *sorted((root / "src").glob("muse_agent_*.py"))])
assert "Shell_SecondaryTrayWnd" in source and "root MenuItem" in source
print("windows_smoke: OK")
# modules: honest capabilities, no fake DXGI/WGC claims
from muse_capture import CaptureService
from muse_uia import UIAClient
from muse_workspace import Workspace
from muse_media import media_capabilities, audio_level
svc = CaptureService(); caps_mod = svc.capabilities(); svc.close()
assert caps_mod["wgc_active"] is False
assert caps_mod["screenshot_to_disk"] is False
uia = UIAClient(); assert isinstance(uia.status(), dict); ping = uia.ping(); assert ping.get("ok"), ping; uia.close()
assert Workspace([Path.cwd()]).limits()
assert isinstance(media_capabilities(), dict)
assert isinstance(audio_level(timeout=10), dict)
print("windows_smoke_modules: OK")
assert agent.perform({"action": "raise_taskbar"})["result"]
assert agent.app_catalog(refresh=True)["total"] >= 0

# Contratto condiviso + prototipi Win32 (cause sistemiche v39).
from muse_contract import ACTION_CONTRACTS, CONTRACT_VERSION
from agent import SUPPORTED_ACTIONS
assert set(ACTION_CONTRACTS) == set(SUPPORTED_ACTIONS)
status = agent.perform({"action": "status"})["result"]
assert status["contract_version"] == CONTRACT_VERSION
shell_src = (root / "src" / "muse_agent_shell.py").read_text(encoding="utf-8")
assert '"WindowFromPoint": (vp, [_POINT])' in shell_src
assert "ctypes.windll.dwmapi.DwmGetWindowAttribute" in shell_src
print("windows_smoke_contract: OK")
