import ipaddress
import stat

import pytest

from redh_vpn import clients


def test_add_writes_fragment_and_client_config(cfg):
    client = clients.add(cfg, "phone")
    assert client.ipv4 == ipaddress.ip_address("10.66.1.2")
    assert client.ipv6 == ipaddress.ip_address("fdc3:9b2e:41a7:1::2")

    fragment = (cfg.fragment_dir / "client-phone.conf").read_text()
    assert "[Peer]" in fragment
    assert "AllowedIPs = 10.66.1.2/32, fdc3:9b2e:41a7:1::2/128" in fragment

    own = clients.config_path(cfg, "phone").read_text()
    assert "Address = 10.66.1.2/24, fdc3:9b2e:41a7:1::2/64" in own
    assert "DNS = 192.168.178.1" in own
    assert "MTU = 1400" in own
    assert "Endpoint = vpn.example.org:51820" in own
    assert "AllowedIPs = 0.0.0.0/0, ::/0" in own
    assert "PersistentKeepalive" not in own
    # The pre-shared key is the same on both sides.
    psk = next(line for line in fragment.splitlines() if line.startswith("PresharedKey"))
    assert psk in own

    for path in (cfg.fragment_dir / "client-phone.conf", clients.config_path(cfg, "phone")):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_ipv6_reads_the_ipv4_host_number_as_hex(cfg):
    assert clients.ipv6_for(cfg, ipaddress.ip_address("10.66.1.23")) == ipaddress.ip_address(
        "fdc3:9b2e:41a7:1::23"
    )
    assert clients.ipv6_for(cfg, ipaddress.ip_address("10.66.1.254")) == ipaddress.ip_address(
        "fdc3:9b2e:41a7:1::254"
    )


def test_addresses_are_reused_after_removal(cfg):
    clients.add(cfg, "a")
    clients.add(cfg, "b")
    clients.remove(cfg, "a")
    assert clients.add(cfg, "c").ipv4 == ipaddress.ip_address("10.66.1.2")
    assert [c.name for c in clients.load(cfg)] == ["b", "c"]


def test_disabled_clients_keep_their_address(cfg):
    clients.add(cfg, "a")
    assert clients.set_enabled(cfg, "a", False)
    assert not clients.set_enabled(cfg, "a", False)
    assert clients.add(cfg, "b").ipv4 == ipaddress.ip_address("10.66.1.3")
    (a,) = [c for c in clients.load(cfg) if c.name == "a"]
    assert not a.enabled
    assert "client-a" not in clients.assemble(cfg)
    clients.set_enabled(cfg, "a", True)
    assert "# redh-vpn client: a" in clients.assemble(cfg)


def test_requested_address_is_checked(cfg):
    clients.add(cfg, "a")
    with pytest.raises(clients.ClientError, match="already in use"):
        clients.add(cfg, "b", wanted_ipv4="10.66.1.2")
    with pytest.raises(clients.ClientError, match="already in use"):
        clients.add(cfg, "b", wanted_ipv4="10.66.1.1")  # the server's
    with pytest.raises(clients.ClientError, match="not a client address"):
        clients.add(cfg, "b", wanted_ipv4="10.66.2.5")
    assert clients.add(cfg, "b", wanted_ipv4="10.66.1.200").ipv4 == ipaddress.ip_address("10.66.1.200")


@pytest.mark.parametrize("name", ["", "-x", "a b", "x" * 33, "../etc", "ä"])
def test_bad_names_are_refused(cfg, name):
    with pytest.raises(clients.ClientError, match="not a valid client name"):
        clients.add(cfg, name)


def test_duplicate_names_are_refused(cfg):
    clients.add(cfg, "phone")
    with pytest.raises(clients.ClientError, match="already exists"):
        clients.add(cfg, "phone")


def test_split_tunnel_and_keepalive(cfg):
    clients.add(cfg, "laptop", split_tunnel=True, keepalive=25)
    own = clients.config_path(cfg, "laptop").read_text()
    assert "AllowedIPs = 10.66.0.0/16, fdc3:9b2e:41a7::/48, 192.168.178.0/24" in own
    assert "PersistentKeepalive = 25" in own


def test_ipv6_endpoint_gets_brackets():
    assert clients.format_endpoint("2001:db8::1", 51820) == "[2001:db8::1]:51820"
    assert clients.format_endpoint("192.0.2.1", 51820) == "192.0.2.1:51820"
    assert clients.format_endpoint("vpn.example.org", 51820) == "vpn.example.org:51820"


def test_assemble_puts_the_interface_first(cfg):
    clients.add(cfg, "zz")
    clients.add(cfg, "aa")
    text = clients.assemble(cfg)
    assert text.index("[Interface]") < text.index("client: aa") < text.index("client: zz")
    assert "\n\n\n" not in text


def test_rebuild_reloads_only_when_changed(cfg, fake_system):
    assert clients.rebuild(cfg)
    assert ["systemctl", "reload", "wg-quick@wg0.service"] in fake_system
    fake_system.clear()
    assert not clients.rebuild(cfg)
    assert fake_system == []
    clients.add(cfg, "phone")
    assert clients.rebuild(cfg, reload=False)
    assert ["systemctl", "reload", "wg-quick@wg0.service"] not in fake_system


def test_rebuild_needs_the_interface_part(cfg):
    (cfg.fragment_dir / "00-interface.conf").unlink()
    with pytest.raises(clients.ClientError, match="run the Ansible playbook"):
        clients.rebuild(cfg)


def test_a_full_subnet_is_reported(cfg, tmp_path):
    from dataclasses import replace

    small = replace(cfg, ipv4=ipaddress.ip_network("10.66.1.0/30"))
    clients.add(small, "one")
    with pytest.raises(clients.ClientError, match="no free addresses"):
        clients.add(small, "two")
