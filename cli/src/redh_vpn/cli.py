"""The `redh-vpn` command."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import time
from datetime import datetime
from pathlib import Path

from redh_vpn import __version__, clients, fritzbox, link, wg
from redh_vpn.config import DEFAULT_PATH, Config, ConfigError, load

# pivpn's short options, for muscle memory.
PIVPN_ALIASES = {
    "-a": "add",
    "-l": "list",
    "-c": "clients",
    "-qr": "qr",
    "-r": "remove",
    "-off": "disable",
    "-on": "enable",
    "-bk": "backup",
}


class Failure(Exception):
    pass


def is_root() -> bool:
    return os.geteuid() == 0


def human_bytes(count: int) -> str:
    size = float(count)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{count} B"


def human_age(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    seconds = int(seconds)
    for unit, length in (("d", 86400), ("h", 3600), ("min", 60)):
        if seconds >= length:
            return f"{seconds // length} {unit} ago"
    return f"{seconds} s ago"


def table(rows: list[list[str]]) -> str:
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows
    )


def apply(cfg: Config) -> None:
    clients.rebuild(cfg, reload=True)


# ---- commands -------------------------------------------------------------------------


def cmd_add(cfg: Config, args) -> int:
    name = args.name
    if not name:
        if not sys.stdin.isatty():
            raise Failure("give the new client's name: redh-vpn add NAME")
        name = input("Name for the new client: ").strip()
    with clients.locked(cfg):
        if args.exist_ok and any(c.name == name for c in clients.load(cfg)):
            print(f"Client '{name}' already exists.")
            return 0
        client = clients.add(cfg, name, args.ipv4, args.split_tunnel, args.keepalive)
        apply(cfg)
    addresses = str(client.ipv4) + (f", {client.ipv6}" if client.ipv6 else "")
    print(f"Added client '{client.name}' ({addresses}).")
    print(f"Its config: {clients.config_path(cfg, client.name)}")
    print(f"Show it as a QR code: redh-vpn qr {client.name}")
    return 0


def cmd_list(cfg: Config, args) -> int:
    known = clients.load(cfg)
    if not known:
        print("No clients yet. Add one with: redh-vpn add NAME")
        return 0
    rows = [["NAME", "IPV4", "IPV6", "CREATED", "STATE"]]
    for c in known:
        rows.append([c.name, str(c.ipv4), str(c.ipv6 or "-"), c.created or "-", "on" if c.enabled else "off"])
    print(table(rows))
    return 0


def cmd_clients(cfg: Config, args) -> int:
    peers = wg.peers(cfg.interface)
    if peers is None:
        raise Failure(f"{cfg.interface} is not up (systemctl status {wg.service(cfg.interface)})")
    names = {c.public_key: c.name for c in clients.load(cfg)}
    rows = [["NAME", "REMOTE ADDRESS", "LAST HANDSHAKE", "RECEIVED", "SENT"]]
    now = time.time()
    for peer in sorted(peers, key=lambda p: names.get(p.public_key, "~")):
        age = now - peer.latest_handshake if peer.latest_handshake else None
        rows.append([
            names.get(peer.public_key, peer.public_key[:10] + "…"),
            peer.endpoint or "-",
            human_age(age),
            human_bytes(peer.rx_bytes),
            human_bytes(peer.tx_bytes),
        ])
    if len(rows) == 1:
        print("No clients are switched on.")
    else:
        print(table(rows))
    return 0


def client_config(cfg: Config, name: str) -> Path:
    clients.find(cfg, name)
    path = clients.config_path(cfg, name)
    if not path.exists():
        raise Failure(f"{path} is missing: this client's config was not kept")
    return path


def cmd_show(cfg: Config, args) -> int:
    print(client_config(cfg, args.name).read_text(), end="")
    return 0


def cmd_qr(cfg: Config, args) -> int:
    path = client_config(cfg, args.name)
    if shutil.which("qrencode") is None:
        raise Failure("qrencode is not installed")
    with open(path, "rb") as handle:
        subprocess.run(["qrencode", "-t", "ansiutf8"], stdin=handle, check=True)
    return 0


def cmd_remove(cfg: Config, args) -> int:
    with clients.locked(cfg):
        for name in args.names:
            clients.find(cfg, name)
        if not args.yes:
            if not sys.stdin.isatty():
                raise Failure("add --yes to remove clients without asking")
            answer = input(f"Remove {', '.join(args.names)} for good? [y/N] ").strip().lower()
            if answer not in ("y", "yes"):
                print("Nothing removed.")
                return 1
        for name in args.names:
            clients.remove(cfg, name)
        apply(cfg)
    for name in args.names:
        print(f"Removed client '{name}'.")
    return 0


def cmd_switch(cfg: Config, args, enabled: bool) -> int:
    word = "on" if enabled else "off"
    with clients.locked(cfg):
        changed = [name for name in args.names if clients.set_enabled(cfg, name, enabled)]
        apply(cfg)
    for name in args.names:
        print(f"Client '{name}' {'is now' if name in changed else 'already was'} {word}.")
    return 0


def cmd_backup(cfg: Config, args) -> int:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = Path(args.output or f"/root/redh-vpn-backup-{stamp}.tar.gz")
    old_umask = os.umask(0o077)
    try:
        with tarfile.open(target, "w:gz") as archive:
            for folder in (cfg.state_dir, cfg.wireguard_dir):
                if folder.exists():
                    archive.add(folder, filter=lambda info: None if info.name.endswith("/.lock") else info)
    finally:
        os.umask(old_umask)
    print(f"Backup written to {target} (it holds private keys: keep it safe).")
    return 0


def cmd_rebuild(cfg: Config, args) -> int:
    with clients.locked(cfg):
        changed = clients.rebuild(cfg, reload=not args.no_reload)
    print(f"{cfg.wg_conf} {'changed' if changed else 'unchanged'}.")
    return 0


def cmd_link_status(cfg: Config, args) -> int:
    lk = require_link(cfg)
    state = link.status(lk)
    exchange = link.read_exchange(lk.exchange_dir)
    if state.up is None:
        summary = f"{lk.interface} is not up"
    else:
        summary = "up" if state.up else "DOWN"
    rows = [
        ["Link to", lk.peer],
        ["State", summary],
        ["Endpoint", state.endpoint or "-"],
        ["Last handshake", human_age(state.handshake_age)],
        ["Received / sent", f"{human_bytes(state.rx_bytes)} / {human_bytes(state.tx_bytes)}"],
        ["Routes", routes_summary(lk, state)],
        ["Reported IPv6", str(exchange.ip6 or "-")],
        ["Reported IPv4", str(exchange.ip4 or "-")],
        ["Reported at", exchange.reported or "-"],
    ]
    print(table(rows))
    for problem in exchange.problems:
        print(f"warning: {problem}")
    return 0 if state.up else 3


def routes_summary(lk, state) -> str:
    if state.up is None:
        return "-"
    wanted = link.routes_wanted(state)
    present = link.routes_present(lk.interface) & wanted
    if state.up:
        if present == wanted:
            return f"all {len(wanted)} in place"
        return f"{len(present)} of {len(wanted)} in place: run redh-vpn link sync"
    if not present:
        return "none while the link is down"
    return f"{len(present)} left over while the link is down: run redh-vpn link sync"


def cmd_link_sync(cfg: Config, args) -> int:
    lk = require_link(cfg)
    _changed, message = link.sync(lk)
    print(message)
    return 0


def cmd_fritzbox(cfg: Config, args) -> int:
    print(fritzbox.checklist(cfg))
    return 0


def require_link(cfg: Config):
    if cfg.link is None:
        raise Failure("this server has no link to another server (redh_vpn_link_peer is empty)")
    return cfg.link


# ---- argument parsing -----------------------------------------------------------------


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="redh-vpn",
        description="Manage the clients and the site link of this WireGuard server.",
        epilog="pivpn's short forms work too: -a, -l, -c, -qr, -r, -off, -on, -bk.",
    )
    top.add_argument("--config", type=Path, default=None, help=f"settings file (default: {DEFAULT_PATH})")
    top.add_argument("--version", action="version", version=f"redh-vpn {__version__}")
    sub = top.add_subparsers(dest="command", metavar="COMMAND", required=True)

    p = sub.add_parser("add", help="add a client")
    p.add_argument("name", nargs="?", help="a short name such as 'phone' or 'laptop'")
    p.add_argument("--ipv4", help="use this address instead of the next free one")
    p.add_argument("--split-tunnel", action="store_true",
                   help="send only traffic for the home networks through the VPN")
    p.add_argument("--keepalive", type=int, metavar="SECONDS",
                   help="keepalive interval for the client (0 for none)")
    p.add_argument("--exist-ok", action="store_true", help="do nothing if the client exists")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", aliases=["ls"], help="list the clients")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("clients", aliases=["status"], help="show who is connected")
    p.set_defaults(func=cmd_clients)

    p = sub.add_parser("show", help="print a client's config")
    p.add_argument("name")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("qr", aliases=["qrcode"], help="show a client's config as a QR code")
    p.add_argument("name")
    p.set_defaults(func=cmd_qr)

    p = sub.add_parser("remove", aliases=["rm", "revoke"], help="remove clients for good")
    p.add_argument("names", nargs="+", metavar="name")
    p.add_argument("-y", "--yes", action="store_true", help="do not ask")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("disable", aliases=["off"], help="switch clients off, keeping them")
    p.add_argument("names", nargs="+", metavar="name")
    p.set_defaults(func=lambda cfg, args: cmd_switch(cfg, args, False))

    p = sub.add_parser("enable", aliases=["on"], help="switch clients back on")
    p.add_argument("names", nargs="+", metavar="name")
    p.set_defaults(func=lambda cfg, args: cmd_switch(cfg, args, True))

    p = sub.add_parser("backup", help="pack keys and configs into a .tar.gz")
    p.add_argument("--output", "-o", help="file to write (default: /root/redh-vpn-backup-DATE.tar.gz)")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("rebuild", help="regenerate wg0.conf from its parts (Ansible uses this)")
    p.add_argument("--no-reload", action="store_true", help="do not reload the running interface")
    p.set_defaults(func=cmd_rebuild)

    p = sub.add_parser("link", help="the link to the other server")
    link_sub = p.add_subparsers(dest="link_command", metavar="COMMAND", required=True)
    q = link_sub.add_parser("status", help="show the link's state")
    q.set_defaults(func=cmd_link_status)
    q = link_sub.add_parser("sync", help="point the link at the other server's current address")
    q.set_defaults(func=cmd_link_sync)

    p = sub.add_parser("fritzbox", help="list what to set up on the FRITZ!Box")
    p.set_defaults(func=cmd_fritzbox)
    return top


def translate_pivpn(argv: list[str]) -> list[str]:
    """Turn a pivpn short form such as `-a` (the first word after --config) into its command."""
    argv = list(argv)
    i = 0
    while i < len(argv):
        if argv[i] == "--config":
            i += 2
        elif argv[i].startswith("--config="):
            i += 1
        else:
            argv[i] = PIVPN_ALIASES.get(argv[i], argv[i])
            break
    return argv


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(translate_pivpn(sys.argv[1:] if argv is None else argv))
    try:
        if not is_root():
            raise Failure("redh-vpn needs root: try sudo redh-vpn ...")
        cfg = load(args.config or Path(os.environ.get("REDH_VPN_CONFIG", DEFAULT_PATH)))
        return args.func(cfg, args)
    except (Failure, ConfigError, clients.ClientError, wg.CommandError) as err:
        print(f"redh-vpn: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130
