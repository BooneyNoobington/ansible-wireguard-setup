# ansible-wireguard-setup

Ansible sets up a WireGuard VPN server on Arch Linux behind a FRITZ!Box, and, if you want, a
link to a second such server that joins the two LANs, much like a FRITZ!Box's LAN-to-LAN
connection. A pivpn-like command, `redh-vpn`, manages the clients.

```
 phone, laptop ──┐                                         ┌── phone, laptop
   (clients)     │                                         │     (clients)
                 ▼                                         ▼
 LAN A ── FRITZ!Box ── server site-a ══ link (wg1) ══ server site-b ── FRITZ!Box ── LAN B
                        wg0: clients                   wg0: clients
```

It has three parts:

1. **The server** (`roles/redh_vpn`, configured in `inventory/`): WireGuard for clients on
   `wg0`, IP forwarding, NAT, IPv4 and IPv6.
2. **The link** (optional): `wg1` between two servers, both set up by this playbook. Their
   public addresses change, so another service reports them into
   `/var/lib/wan-exchange/<server>/`, and redh-vpn keeps the link pointed at them.
3. **The `redh-vpn` command** (`cli/`): add, list, remove and switch off clients, show
   their QR codes, and check the link. It also takes pivpn's short options.

## Setting it up

You need Ansible 2.16 or newer on your own computer, and SSH access with sudo to the servers.
The servers need Python 3.11 or newer, which Arch has.

1. Install the collection with the pacman module:

   ```bash
   ansible-galaxy collection install -r requirements.yml
   ```

2. Describe your servers. `inventory/hosts.yml` lists them,
   `inventory/group_vars/redh_vpn.yml` holds what they share (address pools, ports), and
   `inventory/host_vars/<server>.yml` what each one needs: its site number, the name clients
   connect to, its LAN, and the other server. The comments there explain each setting;
   `roles/redh_vpn/defaults/main.yml` lists every setting with its default.

   Make your own IPv6 pool (the example's is random, but public):

   ```bash
   python3 -c 'import secrets; b = secrets.token_hex(5); print(f"fd{b[:2]}:{b[2:6]}:{b[6:]}::/48")'
   ```

3. Run the playbook for both servers together, because their link keys are exchanged on the way:

   ```bash
   ansible-playbook site.yml
   ```

4. Set up the FRITZ!Boxes. The playbook ends with a checklist for each one, also available
   later on the server through `sudo redh-vpn fritzbox`. It lists the port sharing (UDP
   51820 for clients, UDP 51821 for the link, IPv4 and IPv6) and the static routes to the
   other LAN.

Run the playbook again whenever you change the inventory; it changes only what differs.

## The redh-vpn command

Run it as root on a server.

| redh-vpn | pivpn | What it does |
|---|---|---|
| `add NAME [--split-tunnel] [--ipv4 ADDR]` | `-a` | Add a client; it gets the next free IPv4 and IPv6 address |
| `list` | `-l` | List the clients |
| `clients` | `-c` | Show who is connected, from where, and how much data has flowed |
| `show NAME` | | Print a client's config |
| `qr NAME` | `-qr` | Show the config as a QR code for the WireGuard app |
| `remove NAME... [-y]` | `-r` | Remove clients for good |
| `disable NAME...` / `enable NAME...` | `-off` / `-on` | Switch clients off and on, keeping them |
| `backup [-o FILE]` | `-bk` | Pack keys and configs into a .tar.gz |
| `link status` | | Is the link to the other server up, and where does it point? |
| `link sync` | | Point the link at the other server's reported address (runs by itself) |
| `fritzbox` | | What to set up on the FRITZ!Box |

By default a client sends all its traffic through the VPN. With `--split-tunnel` it sends
only traffic for the VPN and both LANs. Clients can also be listed in the inventory
(`redh_vpn_clients`); the playbook adds the ones that are missing.

## How it works

[docs/design.md](docs/design.md) explains the address plan, which program owns which file,
how the link follows changing addresses, and the IPv6 details.

## Why not pivpn or another existing tool?

The research behind this project looked at pivpn, dsnet, wireguard-manager,
wireguard-install and VPNManager. Each assumes it alone owns the WireGuard config. That
clashes with Ansible owning the server, and none of them handles a site link with changing
addresses. pivpn also supports only Debian-based systems and is now maintained only on a
best-effort basis. So redh-vpn keeps pivpn's commands but splits the config into parts that
Ansible and the command own separately.

## Development

```bash
python -m pytest cli/tests tests/unit
```

```bash
ansible-lint
```

`tests/integration/run.sh` runs the whole thing in Docker: two servers, a LAN host behind
each, and a road-warrior client. It checks the link, LAN-to-LAN traffic, clients and failover
from IPv6 to IPv4. `DISTRO=arch` (the default) or `DISTRO=ubuntu` picks the servers'
system. GitHub Actions runs all three on every push.
