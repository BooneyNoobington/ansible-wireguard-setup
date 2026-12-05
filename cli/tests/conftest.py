import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from redh_vpn import cli, config, link, wg  # noqa: E402

SERVER_PUBLIC = "fE/wdxzl0klVp/IR8UcaoGr+CS1CX1u4fVWmGCrw3Wo="
PEER_PUBLIC = "Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4Zm9vYmFyYmE="

TOML = """\
site = "site-a"

[paths]
wireguard_dir = "{root}/wireguard"
state_dir = "{root}/redh-vpn"

[server]
interface = "wg0"
public_key = "{server_public}"
endpoint = "vpn.example.org"
port = 51820
mtu = 1400
dns = ["192.168.178.1"]
ipv4 = "10.66.1.0/24"
ipv6 = "fdc3:9b2e:41a7:1::/64"
pool_ipv4 = "10.66.0.0/16"
pool_ipv6 = "fdc3:9b2e:41a7::/48"
allowed_ips = ["0.0.0.0/0", "::/0"]
split_tunnel_allowed_ips = ["10.66.0.0/16", "fdc3:9b2e:41a7::/48", "192.168.178.0/24"]
keepalive = 0
lan_interface = "eth0"
lan_ipv4 = "192.168.178.0/24"
lan_ipv6 = "fd00:a::/64"
masquerade = true

[link]
interface = "wg1"
port = 51821
peer = "site-b"
peer_public_key = "{peer_public}"
peer_port = 51821
exchange_dir = "{root}/exchange"
endpoint_order = ["ip6", "ip4"]
retry_after = 60
remote_lans = ["192.168.179.0/24", "fd00:b::/64"]
"""


@pytest.fixture
def cfg(tmp_path: Path) -> config.Config:
    path = tmp_path / "redh-vpn.toml"
    path.write_text(TOML.format(root=tmp_path, server_public=SERVER_PUBLIC, peer_public=PEER_PUBLIC))
    loaded = config.load(path)
    loaded.fragment_dir.mkdir(parents=True)
    (loaded.fragment_dir / "00-interface.conf").write_text(
        "[Interface]\nAddress = 10.66.1.1/24\nListenPort = 51820\n"
    )
    return loaded


@pytest.fixture
def config_file(cfg: config.Config, tmp_path: Path) -> Path:
    return tmp_path / "redh-vpn.toml"


@pytest.fixture(autouse=True)
def fake_system(monkeypatch):
    """Run `wg` key commands for real when installed; fake everything else."""
    calls = []
    real_run = wg.run
    have_wg = shutil.which("wg") is not None

    def run(args, stdin=None, check=True):
        calls.append(list(args))
        if have_wg and args[:2] in (["wg", "genkey"], ["wg", "pubkey"], ["wg", "genpsk"]):
            return real_run(args, stdin, check)
        if args[:2] == ["wg", "genkey"] or args[:2] == ["wg", "genpsk"]:
            return subprocess.CompletedProcess(args, 0, "a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2U=\n", "")
        if args[:2] == ["wg", "pubkey"]:
            return subprocess.CompletedProcess(args, 0, f"{abs(hash(stdin)) % 10**8:043d}=\n", "")
        if args[:2] == ["systemctl", "is-active"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(wg, "run", run)
    monkeypatch.setattr(cli, "is_root", lambda: True)
    monkeypatch.setattr(link.time, "sleep", lambda seconds: None)
    return calls
