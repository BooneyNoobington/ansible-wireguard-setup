import ipaddress
import subprocess
import time

import pytest

from redh_vpn import link, wg

V6 = "[2001:db8::20]:51821"
V4 = "198.51.100.20:51821"


@pytest.mark.parametrize(
    "current, age, options, since, expected",
    [
        # A working link is left alone, even if the files say something else.
        ("[2001:db8::99]:51821", 30, [V6, V4], None, None),
        # Down, nothing known yet.
        (None, None, [], None, None),
        # Down, no endpoint yet: take the preferred one.
        (None, None, [V6, V4], None, V6),
        # Down, endpoint no longer reported: take the preferred one.
        ("[2001:db8::99]:51821", 900, [V6, V4], 900, V6),
        # Down, we just set it: give it time.
        (V6, None, [V6, V4], 20, None),
        # Down, preferred one did not answer: try the next.
        (V6, 900, [V6, V4], 400, V4),
        # ... and back again.
        (V4, 900, [V6, V4], 400, V6),
        # Only one address: nothing else to try.
        (V6, 900, [V6], 400, None),
        # A link renews its handshake only every two minutes: still up.
        (V6, 170, [V6, V4], None, None),
        # A handshake after we set the address: up.
        (V6, 30, [V6, V4], 50, None),
        # The handshake is from before we set the address: that one has not answered yet ...
        (V6, 100, [V6, V4], 50, None),
        # ... and after retry_after it is time for the next.
        (V6, 100, [V6, V4], 70, V4),
    ],
)
def test_decide(current, age, options, since, expected):
    endpoint, reason = link.decide(current, age, options, since, retry_after=60)
    assert endpoint == expected, reason


def test_read_exchange(tmp_path):
    (tmp_path / "ip4").write_text("198.51.100.20\n")
    (tmp_path / "ip6").write_text("2001:db8::20\n")
    (tmp_path / "reported").write_text("2026-12-04T15:56:00Z\n")
    exchange = link.read_exchange(tmp_path)
    assert exchange.ip4 == ipaddress.ip_address("198.51.100.20")
    assert exchange.ip6 == ipaddress.ip_address("2001:db8::20")
    assert exchange.reported == "2026-12-04T15:56:00Z"
    assert exchange.problems == ()


def test_read_exchange_with_bad_and_missing_files(tmp_path):
    (tmp_path / "ip4").write_text("2001:db8::20\n")
    exchange = link.read_exchange(tmp_path)
    assert exchange.ip4 is None and exchange.ip6 is None
    assert "not an IPv4 address" in exchange.problems[0]
    assert link.read_exchange(tmp_path / "missing").problems == ()


def test_candidates_follow_the_configured_order(cfg, tmp_path):
    exchange = link.Exchange(
        ipaddress.ip_address("198.51.100.20"), ipaddress.ip_address("2001:db8::20"), None, ()
    )
    assert link.candidates(cfg.link, exchange) == [V6, V4]
    from dataclasses import replace

    assert link.candidates(replace(cfg.link, endpoint_order=("ip4",)), exchange) == [V4]


def dump(endpoint="(none)", handshake=0, keepalive="25"):
    from conftest import PEER_PUBLIC

    return (
        "priv\tpub\t51821\toff\n"
        f"{PEER_PUBLIC}\t(none)\t{endpoint}\t10.66.0.2/32\t{handshake}\t0\t0\t{keepalive}\n"
    )


def test_sync_sets_the_preferred_address(cfg, monkeypatch, tmp_path, fake_system):
    monkeypatch.setattr(link, "STATE_FILE", tmp_path / "state.json")
    exchange = cfg.link.exchange_dir
    exchange.mkdir()
    (exchange / "ip4").write_text("198.51.100.20\n")
    (exchange / "ip6").write_text("2001:db8::20\n")

    real = wg.run
    kernel = {"endpoint": "(none)"}

    def run(args, stdin=None, check=True):
        if args[:2] == ["wg", "show"]:
            return subprocess.CompletedProcess(args, 0, dump(kernel["endpoint"]), "")
        if args[:2] == ["wg", "set"] and "endpoint" in args:
            kernel["endpoint"] = args[args.index("endpoint") + 1]
        return real(args, stdin, check)

    monkeypatch.setattr(wg, "run", run)
    changed, message = link.sync(cfg.link)
    assert changed, message
    sets = [call for call in fake_system if call[:2] == ["wg", "set"]]
    assert sets[-1][-4:] == ["endpoint", V6, "persistent-keepalive", "25"]

    # A second run right away waits for the handshake.
    changed, message = link.sync(cfg.link)
    assert not changed and "still waiting" in message


def test_sync_leaves_a_working_link_alone(cfg, monkeypatch, tmp_path, fake_system):
    monkeypatch.setattr(link, "STATE_FILE", tmp_path / "state.json")
    real = wg.run

    def run(args, stdin=None, check=True):
        if args[:2] == ["wg", "show"]:
            return subprocess.CompletedProcess(args, 0, dump("203.0.113.7:4000", int(time.time()) - 10), "")
        return real(args, stdin, check)

    monkeypatch.setattr(wg, "run", run)
    changed, message = link.sync(cfg.link)
    assert not changed and "link is up" in message
    assert not [call for call in fake_system if call[:2] == ["wg", "set"]]


def test_sync_without_interface(cfg, monkeypatch, fake_system):
    real = wg.run

    def run(args, stdin=None, check=True):
        if args[:2] == ["wg", "show"]:
            return subprocess.CompletedProcess(args, 1, "", "No such device")
        return real(args, stdin, check)

    monkeypatch.setattr(wg, "run", run)
    assert link.sync(cfg.link) == (False, "wg1 is not up")


def routes_json(*destinations):
    import json

    return json.dumps([{"dst": dst, "dev": "wg1", "scope": "link"} for dst in destinations])


def fake_link(monkeypatch, handshake_age, routes_v4="", routes_v6=""):
    """A wg1 whose peer allows 10.66.0.2/32, a LAN and an IPv6 LAN."""
    from conftest import PEER_PUBLIC

    real = wg.run
    handshake = int(time.time()) - handshake_age if handshake_age is not None else 0

    def run(args, stdin=None, check=True):
        if args[:2] == ["wg", "show"]:
            line = (f"{PEER_PUBLIC}\t(none)\t198.51.100.20:51821\t10.66.0.2/32,192.168.179.0/24,fd00:b::/64"
                    f"\t{handshake}\t0\t0\t25\n")
            return subprocess.CompletedProcess(args, 0, "priv\tpub\t51821\toff\n" + line, "")
        if args[:3] == ["ip", "-json", "-4"]:
            return subprocess.CompletedProcess(args, 0, routes_v4, "")
        if args[:3] == ["ip", "-json", "-6"]:
            return subprocess.CompletedProcess(args, 0, routes_v6, "")
        return real(args, stdin, check)

    monkeypatch.setattr(wg, "run", run)


def test_routes_are_added_while_the_link_is_up(cfg, monkeypatch, fake_system):
    fake_link(monkeypatch, 30, routes_v4=routes_json("10.66.0.2"))
    state = link.status(cfg.link)
    note = link.sync_routes(cfg.link, state)
    replaced = [call[3] for call in fake_system if call[:3] == ["ip", "route", "replace"]]
    assert replaced == ["192.168.179.0/24", "fd00:b::/64"]
    assert "routes added" in note


def test_routes_are_removed_while_the_link_is_down(cfg, monkeypatch, fake_system):
    kernel = '{"dst": "10.66.0.0/24", "dev": "wg1", "protocol": "kernel"}'
    fake_link(
        monkeypatch,
        None,
        routes_v4="[" + kernel + "," + routes_json("192.168.179.0/24")[1:],
        routes_v6=routes_json("fd00:b::/64"),
    )
    state = link.status(cfg.link)
    assert state.up is False
    link.sync_routes(cfg.link, state)
    removed = [call[3] for call in fake_system if call[:3] == ["ip", "route", "del"]]
    # The kernel's own route for the link's address range stays.
    assert removed == ["192.168.179.0/24", "fd00:b::/64"]


def test_a_down_link_without_routes_is_left_alone(cfg, monkeypatch, fake_system):
    fake_link(monkeypatch, 900)
    link.sync_routes(cfg.link, link.status(cfg.link))
    assert not [call for call in fake_system if call[:2] == ["ip", "route"]]
