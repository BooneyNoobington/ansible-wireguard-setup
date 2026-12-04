"""What to set up on the FRITZ!Box in front of this server, worked out from the config."""

from __future__ import annotations

import ipaddress
import json

from redh_vpn import wg
from redh_vpn.config import Config


def lan_addresses(interface: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    result = wg.run(["ip", "-json", "address", "show", "dev", interface], check=False)
    if result.returncode != 0:
        return []
    found = []
    for link in json.loads(result.stdout or "[]"):
        for info in link.get("addr_info", []):
            address = ipaddress.ip_address(info["local"])
            if not address.is_link_local:
                found.append(address)
    return found


def gateway(addresses, version: int, inside: str = "") -> str:
    matching = [a for a in addresses if a.version == version]
    if inside:
        net = ipaddress.ip_network(inside)
        matching = [a for a in matching if a in net] or matching
    return str(matching[0]) if matching else f"<this server's IPv{version} address>"


def routes(cfg: Config) -> tuple[list[str], list[str]]:
    """IPv4 and IPv6 networks the FRITZ!Box has to send to this server."""
    v4: list[str] = []
    v6: list[str] = []
    if cfg.link is not None:
        for net in cfg.link.remote_lans:
            (v4 if ipaddress.ip_network(net).version == 4 else v6).append(net)
    if not cfg.masquerade:
        v4 += [cfg.pool_ipv4] if cfg.pool_ipv4 else []
        v6 += [cfg.pool_ipv6] if cfg.pool_ipv6 else []
    return v4, v6


def checklist(cfg: Config) -> str:
    """Kept under 72 columns: Ansible prints it, and wraps longer lines."""
    addresses = lan_addresses(cfg.lan_interface)
    gw4 = gateway(addresses, 4, cfg.lan_ipv4)
    gw6 = gateway(addresses, 6, cfg.lan_ipv6)
    shown = ", ".join(str(a) for a in addresses) or "addresses unknown"
    lines = [
        f"FRITZ!Box checklist for {cfg.site}",
        f"This server: {shown}",
        "",
        "1. Port sharing for this server, with IPv4 and IPv6 ticked",
        "   (Internet > Freigaben > Portfreigaben):",
        f"   - UDP {cfg.port} for the clients",
    ]
    if cfg.link is not None:
        lines.append(f"   - UDP {cfg.link.port} for the link to {cfg.link.peer}")

    v4, v6 = routes(cfg)
    step = 2
    if v4:
        lines += ["", f"{step}. IPv4 routes", "   (Heimnetz > Netzwerk > Netzwerkeinstellungen > IPv4-Routen):"]
        lines += [f"   - {net} via {gw4}" for net in v4]
        step += 1
    if v6:
        lines += ["", f"{step}. IPv6 routes (same page, IPv6-Routen):"]
        lines += [f"   - {net} via {gw6}" for net in v6]
        step += 1
    if cfg.lan_ipv6:
        lines += [
            "",
            f"{step}. Unique local addresses for the LAN",
            "   (Heimnetz > Netzwerk > Netzwerkeinstellungen > IPv6-Einstellungen):",
            f"   \"ULA immer zuweisen\", ULA prefix {cfg.lan_ipv6}",
        ]
    if not cfg.masquerade:
        lines += [
            "",
            "Masquerading is off: the VPN pools are routed, not hidden behind",
            "this server's address, so the routes to them above are needed.",
        ]
    return "\n".join(lines)
