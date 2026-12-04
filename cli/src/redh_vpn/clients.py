"""The VPN's clients.

Each client is two files:

- a fragment in /etc/wireguard/wg0.d/client-NAME.conf with the [Peer] block the server
  needs (renamed to .conf.disabled while the client is switched off), and
- its own config in /etc/redh-vpn/clients/NAME.conf, which holds the client's private key
  and is what `show` and `qr` print.

wg0.conf is assembled from the fragments in wg0.d, in name order: Ansible writes
00-interface.conf, this module writes the client fragments, so neither overwrites the other.
"""

from __future__ import annotations

import contextlib
import fcntl
import ipaddress
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from redh_vpn import wg
from redh_vpn.config import Config

NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
PREFIX = "client-"
ENABLED = ".conf"
DISABLED = ".conf.disabled"


class ClientError(Exception):
    pass


@dataclass(frozen=True)
class Client:
    name: str
    public_key: str
    ipv4: ipaddress.IPv4Address
    ipv6: ipaddress.IPv6Address | None
    created: str
    enabled: bool
    fragment: Path


def check_name(name: str) -> None:
    if not NAME_PATTERN.match(name):
        raise ClientError(
            f"'{name}' is not a valid client name: use up to 32 letters, digits, '.', '_' or '-', "
            "starting with a letter or digit"
        )


def fragment_path(cfg: Config, name: str, enabled: bool = True) -> Path:
    return cfg.fragment_dir / f"{PREFIX}{name}{ENABLED if enabled else DISABLED}"


def config_path(cfg: Config, name: str) -> Path:
    return cfg.clients_dir / f"{name}.conf"


def _parse_fragment(path: Path, name: str, enabled: bool) -> Client:
    created = ""
    values: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if line.startswith("# created:"):
            created = line.removeprefix("# created:").strip()
        elif "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            values[key.strip().lower()] = value.strip()
    ipv4 = ipv6 = None
    for item in values.get("allowedips", "").split(","):
        if not item.strip():
            continue
        address = ipaddress.ip_interface(item.strip()).ip
        if address.version == 4 and ipv4 is None:
            ipv4 = address
        elif address.version == 6 and ipv6 is None:
            ipv6 = address
    if ipv4 is None or "publickey" not in values:
        raise ClientError(f"{path} is not a valid client fragment")
    return Client(name, values["publickey"], ipv4, ipv6, created, enabled, path)


def load(cfg: Config) -> list[Client]:
    clients = []
    if not cfg.fragment_dir.is_dir():
        return clients
    for path in sorted(cfg.fragment_dir.iterdir()):
        if not path.name.startswith(PREFIX) or not path.is_file():
            continue
        stem = path.name.removeprefix(PREFIX)
        if stem.endswith(DISABLED):
            clients.append(_parse_fragment(path, stem.removesuffix(DISABLED), False))
        elif stem.endswith(ENABLED):
            clients.append(_parse_fragment(path, stem.removesuffix(ENABLED), True))
    return clients


def find(cfg: Config, name: str) -> Client:
    for client in load(cfg):
        if client.name == name:
            return client
    raise ClientError(f"there is no client '{name}' (see: redh-vpn list)")


def server_ipv4(cfg: Config) -> ipaddress.IPv4Address:
    return cfg.ipv4.network_address + 1


def ipv6_for(cfg: Config, ipv4: ipaddress.IPv4Address) -> ipaddress.IPv6Address | None:
    """The client's IPv6 address: its IPv4 host number read as hex, so .23 becomes ::23."""
    if cfg.ipv6 is None:
        return None
    host = int(ipv4) - int(cfg.ipv4.network_address)
    return cfg.ipv6.network_address + int(str(host), 16)


def allocate(cfg: Config, taken: list[Client], wanted: str | None = None) -> ipaddress.IPv4Address:
    used = {client.ipv4 for client in taken} | {server_ipv4(cfg)}
    if wanted:
        try:
            address = ipaddress.IPv4Address(wanted)
        except ValueError as err:
            raise ClientError(str(err)) from None
        if address not in cfg.ipv4 or address in (cfg.ipv4.network_address, cfg.ipv4.broadcast_address):
            raise ClientError(f"{address} is not a client address in {cfg.ipv4}")
        if address in used:
            raise ClientError(f"{address} is already in use")
        return address
    for address in cfg.ipv4.hosts():
        if address not in used:
            return address
    raise ClientError(f"{cfg.ipv4} has no free addresses left")


def format_endpoint(host: str, port: int) -> str:
    try:
        if ipaddress.ip_address(host).version == 6:
            return f"[{host}]:{port}"
    except ValueError:
        pass
    return f"{host}:{port}"


def render_fragment(name: str, created: str, public_key: str, psk: str, ipv4, ipv6) -> str:
    allowed = [f"{ipv4}/32"] + ([f"{ipv6}/128"] if ipv6 else [])
    return (
        f"# redh-vpn client: {name}\n"
        f"# created: {created}\n"
        "[Peer]\n"
        f"PublicKey = {public_key}\n"
        f"PresharedKey = {psk}\n"
        f"AllowedIPs = {', '.join(allowed)}\n"
    )


def render_client_config(
    cfg: Config, name: str, private_key: str, psk: str, ipv4, ipv6, allowed_ips, keepalive: int
) -> str:
    addresses = [f"{ipv4}/{cfg.ipv4.prefixlen}"]
    if ipv6 is not None:
        addresses.append(f"{ipv6}/{cfg.ipv6.prefixlen}")
    lines = [
        f"# redh-vpn client '{name}' of {cfg.site}",
        "[Interface]",
        f"PrivateKey = {private_key}",
        f"Address = {', '.join(addresses)}",
    ]
    if cfg.dns:
        lines.append(f"DNS = {', '.join(cfg.dns)}")
    if cfg.mtu:
        lines.append(f"MTU = {cfg.mtu}")
    lines += [
        "",
        "[Peer]",
        f"PublicKey = {cfg.public_key}",
        f"PresharedKey = {psk}",
        f"Endpoint = {format_endpoint(cfg.endpoint, cfg.port)}",
        f"AllowedIPs = {', '.join(allowed_ips)}",
    ]
    if keepalive:
        lines.append(f"PersistentKeepalive = {keepalive}")
    return "\n".join(lines) + "\n"


def write_private(path: Path, text: str) -> bool:
    """Write a root-only file atomically; return False if it already had this content."""
    try:
        if path.read_text() == text:
            return False
    except FileNotFoundError:
        pass
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w") as out:
            out.write(text)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)
        raise
    return True


@contextlib.contextmanager
def locked(cfg: Config):
    """Keep two redh-vpn runs (say, Ansible and a person) from changing clients at once."""
    cfg.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(cfg.lock_file, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def add(
    cfg: Config,
    name: str,
    wanted_ipv4: str | None = None,
    split_tunnel: bool = False,
    keepalive: int | None = None,
) -> Client:
    check_name(name)
    taken = load(cfg)
    if any(client.name == name for client in taken):
        raise ClientError(f"a client named '{name}' already exists")
    if config_path(cfg, name).exists():
        raise ClientError(f"{config_path(cfg, name)} already exists; remove it or pick another name")
    ipv4 = allocate(cfg, taken, wanted_ipv4)
    ipv6 = ipv6_for(cfg, ipv4)
    private_key = wg.genkey()
    public_key = wg.pubkey(private_key)
    psk = wg.genpsk()
    created = now()
    allowed = cfg.split_tunnel_allowed_ips if split_tunnel else cfg.allowed_ips
    if split_tunnel and not allowed:
        raise ClientError("no split tunnel networks are configured (split_tunnel_allowed_ips)")
    keepalive = cfg.keepalive if keepalive is None else keepalive
    # The client's own config first: if anything fails after it, the client is
    # unknown to the server and adding it again just reports the file.
    write_private(
        config_path(cfg, name),
        render_client_config(cfg, name, private_key, psk, ipv4, ipv6, allowed, keepalive),
    )
    fragment = fragment_path(cfg, name)
    write_private(fragment, render_fragment(name, created, public_key, psk, ipv4, ipv6))
    return Client(name, public_key, ipv4, ipv6, created, True, fragment)


def remove(cfg: Config, name: str) -> None:
    client = find(cfg, name)
    client.fragment.unlink()
    with contextlib.suppress(FileNotFoundError):
        config_path(cfg, name).unlink()


def set_enabled(cfg: Config, name: str, enabled: bool) -> bool:
    """Switch a client on or off; return False if it already was."""
    client = find(cfg, name)
    if client.enabled == enabled:
        return False
    client.fragment.rename(fragment_path(cfg, name, enabled))
    return True


def assemble(cfg: Config) -> str:
    parts = [
        f"# Generated by redh-vpn from {cfg.fragment_dir}: do not edit this file.\n"
        "# Ansible writes 00-interface.conf there, `redh-vpn add` the client files.\n"
    ]
    if cfg.fragment_dir.is_dir():
        for path in sorted(cfg.fragment_dir.iterdir()):
            if path.is_file() and path.name.endswith(ENABLED):
                parts.append(path.read_text().rstrip("\n") + "\n")
    return "\n".join(parts)


def rebuild(cfg: Config, reload: bool = True) -> bool:
    """Write wg0.conf from its fragments; reload the running interface if it changed."""
    if not (cfg.fragment_dir / "00-interface.conf").is_file():
        raise ClientError(f"{cfg.fragment_dir / '00-interface.conf'} is missing; run the Ansible playbook")
    changed = write_private(cfg.wg_conf, assemble(cfg))
    unit = wg.service(cfg.interface)
    if changed and reload and wg.is_active(unit):
        wg.reload(unit)
    return changed
