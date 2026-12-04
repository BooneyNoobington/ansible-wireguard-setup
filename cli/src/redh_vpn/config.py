"""The settings file /etc/redh-vpn/redh-vpn.toml, which Ansible writes from the inventory."""

from __future__ import annotations

import ipaddress
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path("/etc/redh-vpn/redh-vpn.toml")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Link:
    interface: str
    port: int
    peer: str
    peer_public_key: str
    peer_port: int
    exchange_dir: Path
    endpoint_order: tuple[str, ...]
    handshake_timeout: int
    remote_lans: tuple[str, ...]


@dataclass(frozen=True)
class Config:
    site: str
    interface: str
    wireguard_dir: Path
    state_dir: Path
    public_key: str
    endpoint: str
    port: int
    mtu: int
    dns: tuple[str, ...]
    ipv4: ipaddress.IPv4Network
    ipv6: ipaddress.IPv6Network | None
    allowed_ips: tuple[str, ...]
    split_tunnel_allowed_ips: tuple[str, ...]
    keepalive: int
    lan_interface: str
    lan_ipv4: str
    lan_ipv6: str
    pool_ipv4: str
    pool_ipv6: str
    masquerade: bool
    link: Link | None

    @property
    def wg_conf(self) -> Path:
        return self.wireguard_dir / f"{self.interface}.conf"

    @property
    def fragment_dir(self) -> Path:
        return self.wireguard_dir / f"{self.interface}.d"

    @property
    def clients_dir(self) -> Path:
        return self.state_dir / "clients"

    @property
    def lock_file(self) -> Path:
        return self.state_dir / ".lock"


def _get(table: dict, key: str, kind: type, where: str, default=None):
    if key not in table:
        if default is not None:
            return default
        raise ConfigError(f"{where}: '{key}' is missing")
    value = table[key]
    if (kind is int and isinstance(value, bool)) or not isinstance(value, kind):
        raise ConfigError(f"{where}: '{key}' must be {kind.__name__}, not {type(value).__name__}")
    return value


def _strings(table: dict, key: str, where: str) -> tuple[str, ...]:
    value = _get(table, key, list, where, default=[])
    if not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{where}: '{key}' must be a list of strings")
    return tuple(value)


def _network(text: str, version: int, where: str):
    try:
        net = ipaddress.ip_network(text, strict=True)
    except ValueError as err:
        raise ConfigError(f"{where}: {err}") from None
    if net.version != version:
        raise ConfigError(f"{where}: {text} is not an IPv{version} network")
    return net


def parse(data: dict) -> Config:
    server = _get(data, "server", dict, "redh-vpn.toml")
    paths = _get(data, "paths", dict, "redh-vpn.toml")
    where = "[server]"
    ipv6_text = _get(server, "ipv6", str, where, default="")
    ipv4 = _network(_get(server, "ipv4", str, where), 4, f"{where} ipv4")
    if ipv4.prefixlen > 30:
        raise ConfigError(f"{where} ipv4: {ipv4} is too small for clients")
    ipv6 = _network(ipv6_text, 6, f"{where} ipv6") if ipv6_text else None

    link = None
    if "link" in data:
        table = _get(data, "link", dict, "redh-vpn.toml")
        where = "[link]"
        order = _strings(table, "endpoint_order", where) or ("ip6", "ip4")
        unknown = set(order) - {"ip4", "ip6"}
        if unknown:
            raise ConfigError(f"{where}: endpoint_order may only contain ip4 and ip6, not {sorted(unknown)}")
        link = Link(
            interface=_get(table, "interface", str, where),
            port=_get(table, "port", int, where),
            peer=_get(table, "peer", str, where),
            peer_public_key=_get(table, "peer_public_key", str, where),
            peer_port=_get(table, "peer_port", int, where),
            exchange_dir=Path(_get(table, "exchange_dir", str, where)),
            endpoint_order=order,
            handshake_timeout=_get(table, "handshake_timeout", int, where, default=180),
            remote_lans=_strings(table, "remote_lans", where),
        )

    return Config(
        site=_get(data, "site", str, "redh-vpn.toml"),
        interface=_get(server, "interface", str, "[server]"),
        wireguard_dir=Path(_get(paths, "wireguard_dir", str, "[paths]")),
        state_dir=Path(_get(paths, "state_dir", str, "[paths]")),
        public_key=_get(server, "public_key", str, "[server]"),
        endpoint=_get(server, "endpoint", str, "[server]"),
        port=_get(server, "port", int, "[server]"),
        mtu=_get(server, "mtu", int, "[server]", default=0),
        dns=_strings(server, "dns", "[server]"),
        ipv4=ipv4,
        ipv6=ipv6,
        allowed_ips=_strings(server, "allowed_ips", "[server]") or ("0.0.0.0/0", "::/0"),
        split_tunnel_allowed_ips=_strings(server, "split_tunnel_allowed_ips", "[server]"),
        keepalive=_get(server, "keepalive", int, "[server]", default=0),
        lan_interface=_get(server, "lan_interface", str, "[server]"),
        lan_ipv4=_get(server, "lan_ipv4", str, "[server]"),
        lan_ipv6=_get(server, "lan_ipv6", str, "[server]", default=""),
        pool_ipv4=_get(server, "pool_ipv4", str, "[server]", default=""),
        pool_ipv6=_get(server, "pool_ipv6", str, "[server]", default=""),
        masquerade=_get(server, "masquerade", bool, "[server]", default=True),
        link=link,
    )


def load(path: Path = DEFAULT_PATH) -> Config:
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        raise ConfigError(f"{path} does not exist. Has the Ansible playbook run on this server?") from None
    except tomllib.TOMLDecodeError as err:
        raise ConfigError(f"{path}: {err}") from None
    return parse(data)
