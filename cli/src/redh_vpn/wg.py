"""Thin wrappers around the `wg` and `systemctl` commands."""

from __future__ import annotations

import base64
import binascii
import subprocess
from dataclasses import dataclass


class CommandError(Exception):
    pass


def run(args: list[str], stdin: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    """Run a command and capture its output. Tests replace this function."""
    try:
        result = subprocess.run(args, input=stdin, capture_output=True, text=True)
    except FileNotFoundError:
        raise CommandError(f"{args[0]} is not installed") from None
    if check and result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or f"exit status {result.returncode}"
        raise CommandError(f"{' '.join(args)}: {message}")
    return result


def genkey() -> str:
    return run(["wg", "genkey"]).stdout.strip()


def pubkey(private_key: str) -> str:
    return run(["wg", "pubkey"], stdin=private_key + "\n").stdout.strip()


def genpsk() -> str:
    return run(["wg", "genpsk"]).stdout.strip()


def is_key(text: str) -> bool:
    """True for a base64 WireGuard key (32 bytes)."""
    try:
        return len(base64.b64decode(text, validate=True)) == 32
    except (binascii.Error, ValueError):
        return False


@dataclass(frozen=True)
class PeerStatus:
    public_key: str
    endpoint: str | None
    allowed_ips: tuple[str, ...]
    latest_handshake: int  # Unix time, 0 if never
    rx_bytes: int
    tx_bytes: int
    keepalive: int  # seconds, 0 if off


def peers(interface: str) -> list[PeerStatus] | None:
    """The interface's peers as the kernel sees them, or None if the interface is down."""
    result = run(["wg", "show", interface, "dump"], check=False)
    if result.returncode != 0:
        return None
    statuses = []
    # The first line describes the interface itself (and holds its private key): skip it.
    for line in result.stdout.splitlines()[1:]:
        fields = line.split("\t")
        if len(fields) < 8:
            continue
        public_key, _psk, endpoint, allowed, handshake, rx, tx, keepalive = fields[:8]
        statuses.append(
            PeerStatus(
                public_key=public_key,
                endpoint=None if endpoint == "(none)" else endpoint,
                allowed_ips=tuple(ip for ip in allowed.split(",") if ip and ip != "(none)"),
                latest_handshake=int(handshake),
                rx_bytes=int(rx),
                tx_bytes=int(tx),
                keepalive=0 if keepalive == "off" else int(keepalive),
            )
        )
    return statuses


def set_endpoint(interface: str, public_key: str, endpoint: str, keepalive: int = 0) -> None:
    """Point a peer at a new address and, with a keepalive, greet it there right away.

    WireGuard sends nothing just because an endpoint changed; it does send a keepalive
    when the persistent keepalive is switched on. So switch it off and on again.
    """
    if keepalive:
        run(["wg", "set", interface, "peer", public_key, "persistent-keepalive", "0"])
        run(["wg", "set", interface, "peer", public_key, "endpoint", endpoint,
             "persistent-keepalive", str(keepalive)])
    else:
        run(["wg", "set", interface, "peer", public_key, "endpoint", endpoint])


def service(interface: str) -> str:
    return f"wg-quick@{interface}.service"


def is_active(unit: str) -> bool:
    return run(["systemctl", "is-active", "--quiet", unit], check=False).returncode == 0


def reload(unit: str) -> None:
    """Reload a wg-quick unit: `wg syncconf` keeps existing sessions alive."""
    run(["systemctl", "reload", unit])
