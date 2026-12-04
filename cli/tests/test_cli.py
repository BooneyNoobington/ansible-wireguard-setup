import subprocess
import tarfile
from dataclasses import replace

import pytest

from redh_vpn import cli, config, fritzbox, wg


def run_cli(config_file, *args):
    return cli.main(["--config", str(config_file), *args])


def test_pivpn_style_add_list_remove(config_file, capsys):
    assert run_cli(config_file, "-a", "phone") == 0
    assert "Added client 'phone' (10.66.1.2, fdc3:9b2e:41a7:1::2)." in capsys.readouterr().out
    assert run_cli(config_file, "-l") == 0
    out = capsys.readouterr().out
    assert "phone" in out and "10.66.1.2" in out and " on" in out
    assert run_cli(config_file, "-r", "phone", "-y") == 0
    assert "Removed client 'phone'." in capsys.readouterr().out


def test_translate_pivpn():
    assert cli.translate_pivpn(["-a", "x"]) == ["add", "x"]
    assert cli.translate_pivpn(["--config", "f", "-qr", "x"]) == ["--config", "f", "qr", "x"]
    assert cli.translate_pivpn(["--config=f", "-off", "x"]) == ["--config=f", "disable", "x"]
    assert cli.translate_pivpn(["add", "-a"]) == ["add", "-a"]


def test_add_exist_ok(config_file, capsys):
    assert run_cli(config_file, "add", "phone") == 0
    assert run_cli(config_file, "add", "phone", "--exist-ok") == 0
    assert "already exists" in capsys.readouterr().out
    assert run_cli(config_file, "add", "phone") == 1
    assert "already exists" in capsys.readouterr().err


def test_off_and_on(config_file, capsys):
    run_cli(config_file, "add", "phone")
    assert run_cli(config_file, "-off", "phone") == 0
    assert "is now off" in capsys.readouterr().out
    assert run_cli(config_file, "disable", "phone") == 0
    assert "already was off" in capsys.readouterr().out
    assert run_cli(config_file, "on", "phone") == 0
    assert "is now on" in capsys.readouterr().out


def test_show_unknown_client(config_file, capsys):
    assert run_cli(config_file, "show", "nobody") == 1
    assert "there is no client 'nobody'" in capsys.readouterr().err


def test_remove_needs_yes_without_terminal(config_file, capsys, monkeypatch):
    run_cli(config_file, "add", "phone")
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert run_cli(config_file, "remove", "phone") == 1
    assert "--yes" in capsys.readouterr().err


def test_needs_root(config_file, capsys, monkeypatch):
    monkeypatch.setattr(cli, "is_root", lambda: False)
    assert run_cli(config_file, "list") == 1
    assert "needs root" in capsys.readouterr().err


def test_missing_config(tmp_path, capsys):
    assert cli.main(["--config", str(tmp_path / "nope.toml"), "list"]) == 1
    assert "Has the Ansible playbook run" in capsys.readouterr().err


def test_backup(config_file, cfg, tmp_path, capsys):
    run_cli(config_file, "add", "phone")
    target = tmp_path / "backup.tar.gz"
    assert run_cli(config_file, "backup", "-o", str(target)) == 0
    with tarfile.open(target) as archive:
        names = archive.getnames()
    assert any(name.endswith("clients/phone.conf") for name in names)
    assert any(name.endswith("wg0.d/client-phone.conf") for name in names)
    assert not any(name.endswith(".lock") for name in names)
    assert (target.stat().st_mode & 0o077) == 0


def test_clients_lists_connected_peers(config_file, cfg, capsys, monkeypatch):
    run_cli(config_file, "add", "phone")
    key = config.load(config_file)
    from redh_vpn import clients

    (phone,) = clients.load(key)
    real = wg.run

    def run(args, stdin=None, check=True):
        if args[:2] == ["wg", "show"]:
            line = f"{phone.public_key}\tpsk\t198.51.100.7:4000\t10.66.1.2/32\t0\t2048\t1048576\toff\n"
            return subprocess.CompletedProcess(args, 0, "priv\tpub\t51820\toff\n" + line, "")
        return real(args, stdin, check)

    monkeypatch.setattr(wg, "run", run)
    assert run_cli(config_file, "clients") == 0
    out = capsys.readouterr().out
    assert "phone" in out and "198.51.100.7:4000" in out and "never" in out and "1.0 MiB" in out


def test_fritzbox_routes(cfg):
    assert fritzbox.routes(cfg) == (["192.168.179.0/24"], ["fd00:b::/64"])
    assert fritzbox.routes(replace(cfg, masquerade=False)) == (
        ["192.168.179.0/24", "10.66.0.0/16"],
        ["fd00:b::/64", "fdc3:9b2e:41a7::/48"],
    )
    assert fritzbox.routes(replace(cfg, link=None)) == ([], [])


def test_fritzbox_checklist(cfg):
    text = fritzbox.checklist(cfg)
    assert "UDP 51820 for the clients" in text
    assert "UDP 51821 for the link to site-b" in text
    assert "192.168.179.0/24 via" in text
    assert "ULA immer zuweisen" in text


@pytest.mark.parametrize(
    "change, message",
    [
        ({"server": {"ipv4": "10.66.1.5/24"}}, "host bits set"),
        ({"server": {"ipv6": "10.66.2.0/24"}}, "not an IPv6 network"),
        ({"server": {"port": "51820"}}, "'port' must be int"),
        ({"link": {"endpoint_order": ["ip5"]}}, "only contain ip4 and ip6"),
    ],
)
def test_config_errors(config_file, change, message):
    import tomllib

    data = tomllib.loads(config_file.read_text())
    for table, values in change.items():
        data[table].update(values)
    with pytest.raises(config.ConfigError, match=message):
        config.parse(data)
