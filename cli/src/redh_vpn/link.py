"""Keeping the link to the other server pointed at that server's current address.

Both servers sit behind FRITZ!Boxes with changing public addresses. Another service writes
the other server's addresses into one-line files under /var/lib/wan-exchange/NAME/:
ip4 and ip6 are the candidates, reported says when they were last reported.

WireGuard only needs one side to know where the other one is: whenever a handshake
arrives, the receiver learns the sender's address. So this module leaves a working link
alone and only steps in when it is down: then it sets the endpoint to the first address in
the configured order (ip6 before ip4 by default), or, if that one was given `retry_after`
seconds and did not answer, the next one.

"Up" means a handshake within the last 180 seconds. That is how long WireGuard keeps a
session; a busy link (and the keepalive keeps it busy) renews it every two minutes, so a
younger handshake does not mean anything is wrong.
"""

from __future__ import annotations

import ipaddress
import json
import time
from dataclasses import dataclass
from pathlib import Path

from redh_vpn import wg
from redh_vpn.clients import format_endpoint
from redh_vpn.config import Link

STATE_FILE = Path("/run/redh-vpn/link.json")
ALIVE = 180  # seconds; WireGuard's REJECT_AFTER_TIME


@dataclass(frozen=True)
class Exchange:
    ip4: ipaddress.IPv4Address | None
    ip6: ipaddress.IPv6Address | None
    reported: str | None
    problems: tuple[str, ...]


def _read_line(path: Path) -> str | None:
    try:
        text = path.read_text().strip()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return text.splitlines()[0].strip() if text else None


def read_exchange(directory: Path) -> Exchange:
    problems = []
    addresses = {}
    for name, kind in (("ip4", ipaddress.IPv4Address), ("ip6", ipaddress.IPv6Address)):
        text = _read_line(directory / name)
        addresses[name] = None
        if text is None:
            continue
        try:
            addresses[name] = kind(text)
        except ValueError:
            problems.append(f"{directory / name}: '{text}' is not an {name[:2].upper()}v{name[2]} address")
    return Exchange(addresses["ip4"], addresses["ip6"], _read_line(directory / "reported"), tuple(problems))


def candidates(link: Link, exchange: Exchange) -> list[str]:
    found = []
    for family in link.endpoint_order:
        address = exchange.ip4 if family == "ip4" else exchange.ip6
        if address is not None:
            found.append(format_endpoint(str(address), link.peer_port))
    return found


def decide(
    current: str | None,
    handshake_age: float | None,
    options: list[str],
    since_last_change: float | None,
    retry_after: int,
) -> tuple[str | None, str]:
    """Pick the endpoint to set, or None to leave it; also say why.

    handshake_age is None if there never was a handshake; since_last_change is None if this
    module has not changed the endpoint since boot.
    """
    up = handshake_age is not None and handshake_age <= ALIVE
    # A handshake older than our last change says nothing about the address we set since.
    if up and (since_last_change is None or handshake_age <= since_last_change):
        return None, f"link is up (last handshake {int(handshake_age)}s ago)"
    if not options:
        return None, "link is down and no address of the other server is known yet"
    if current not in options:
        return options[0], "link is down; using the other server's preferred address"
    if since_last_change is not None and since_last_change < retry_after:
        return None, f"link is down; still waiting for {current} (set {int(since_last_change)}s ago)"
    following = options[(options.index(current) + 1) % len(options)]
    if following == current:
        return None, f"link is down; {current} is the only known address"
    return following, f"link is down; {current} did not answer, trying the next address"


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state))


@dataclass(frozen=True)
class Status:
    up: bool | None  # None: the interface does not exist
    endpoint: str | None
    handshake_age: float | None
    rx_bytes: int
    tx_bytes: int
    keepalive: int


def status(link: Link) -> Status:
    peers = wg.peers(link.interface)
    if peers is None:
        return Status(None, None, None, 0, 0, 0)
    for peer in peers:
        if peer.public_key == link.peer_public_key:
            age = time.time() - peer.latest_handshake if peer.latest_handshake else None
            up = age is not None and age <= ALIVE
            return Status(up, peer.endpoint, age, peer.rx_bytes, peer.tx_bytes, peer.keepalive)
    return Status(False, None, None, 0, 0, 0)


def sync(link: Link) -> tuple[bool, str]:
    """Point the link at the other server if needed. Return (changed, message)."""
    current = status(link)
    if current.up is None:
        return False, f"{link.interface} is not up"
    exchange = read_exchange(link.exchange_dir)
    state = _load_state()
    last_change = state.get("changed_at")
    since = time.time() - last_change if isinstance(last_change, (int, float)) else None
    endpoint, reason = decide(
        current.endpoint, current.handshake_age, candidates(link, exchange), since, link.retry_after
    )
    notes = "".join(f"\nwarning: {problem}" for problem in exchange.problems)
    if endpoint is None or endpoint == current.endpoint:
        return False, reason + notes
    wg.set_endpoint(link.interface, link.peer_public_key, endpoint, current.keepalive)
    _save_state({"changed_at": time.time(), "endpoint": endpoint})
    return True, f"{reason}: {endpoint}" + notes
