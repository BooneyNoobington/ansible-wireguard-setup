# How redh-vpn works

## Address plan

Each server has a site number (`redh_vpn_site_id`, 1–254). It picks the server's share of
the two pools that both servers have in common. With the example pools:

| What | IPv4 | IPv6 |
|---|---|---|
| Pools (both sites) | `10.70.0.0/16` | `fdb8:69d1:4208::/48` |
| Link between the servers | `10.70.0.0/24`: insieme `.1`, arte-dolce `.2` | `fdb8:69d1:4208::/64`: `::1`, `::2` |
| Clients of insieme (site 1, `wg0`) | `10.70.1.0/24`, server `.1` | `fdb8:69d1:4208:1::/64`, server `::1` |
| Clients of arte-dolce (site 2, `wg0`) | `10.70.2.0/24`, server `.1` | `fdb8:69d1:4208:2::/64`, server `::1` |
| LAN behind each FRITZ!Box | `10.60.1.0/24`, `10.60.2.0/24` (`redh_vpn_lan_ipv4`) | `redh_vpn_lan_ipv6` (the FRITZ!Box's ULA prefix, optional) |

A client's IPv6 address repeats its IPv4 host number, so `10.70.1.23` is paired with
`…:1::23`. The two LANs must not overlap; the playbook stops if they do.

## Who owns which file

| File | Written by |
|---|---|
| `/etc/redh-vpn/redh-vpn.toml`: redh-vpn's settings | Ansible, from the inventory |
| `/etc/redh-vpn/keys/`: private keys, made on the server | Ansible (once) |
| `/etc/wireguard/wg0.d/00-interface.conf`: the `[Interface]` part | Ansible |
| `/etc/wireguard/wg0.d/client-NAME.conf`: one `[Peer]` per client (`.conf.disabled` when switched off) | redh-vpn |
| `/etc/redh-vpn/clients/NAME.conf`: the client's own config, with its private key | redh-vpn |
| `/etc/wireguard/wg0.conf`: the parts above, joined in name order | redh-vpn (`rebuild`) |
| `/etc/wireguard/wg1.conf`: the link | Ansible |
| `/etc/redh-vpn/nftables.nft`: NAT rules in their own table, `inet redh_vpn` | Ansible |

Because `wg0.conf` is put together from parts, Ansible and redh-vpn never overwrite each
other's work. After a client change, redh-vpn reloads `wg-quick@wg0`, which applies the new
peers with `wg syncconf` without dropping anyone's connection.

## The link

`wg1` on each server has the other server as its only peer. Its allowed IPs cover the other
server's LAN, its client networks and its link address, so traffic for them is routed through
the link. Both servers are in one inventory, so Ansible reads each one's link key and gives
it to the other. The first server by name makes the pre-shared key, and Ansible copies it to
the other.

Both servers' public addresses change, so `wg1.conf` has no `Endpoint`. Another service
writes the other server's addresses into one-line files under
`/var/lib/wan-exchange/<other server>/` (`ip4`, `ip6`, `reported`). `redh-vpn link sync`
reads them:

- If the last handshake is under 180 s old, the link is up and it leaves it alone. 180 s is
  how long WireGuard keeps a session; a link in use renews it every two minutes. A
  WireGuard peer learns the other side's new address from any packet that arrives, so one
  side knowing where the other one is suffices.
- Otherwise it sets the endpoint to the first reported address in
  `redh_vpn_link_endpoint_order` (IPv6 first by default). If that address has not answered
  within `redh_vpn_link_retry_after` (60 s), it tries the next one, and so on in turn.
- After changing the endpoint it switches the keepalive off and on again. That makes
  WireGuard greet the new address at once rather than wait for traffic.

- The routes to the other site's networks exist only while the link is up. `wg1.conf` has
  `Table = off`, so wg-quick adds none, and `redh-vpn link sync` adds them once a handshake
  succeeds and removes them when the link goes down. A link that cannot connect, for
  example before the FRITZ!Boxes pass its port, would otherwise swallow all traffic for the
  other site, including an SSH session that reaches a server another way.

It runs when `wg1` comes up (`PostUp`), whenever the `ip4` or `ip6` file changes (a systemd
path unit), and every minute (a timer).

## IPv6

- **Getting to the server:** clients and the other server can reach it on its own IPv6
  address. The FRITZ!Box only has to open its firewall for it (port sharing with IPv6 ticked).
  Over IPv4 they go through the FRITZ!Box's port forwarding instead. On lines without a
  public IPv4 address (DS-Lite), IPv6 is the only way in.
- **Inside the VPN:** clients get addresses from a ULA pool (`fd…`). Those are not routed on
  the internet, so the server translates them to its own address towards the internet
  (masquerading, NAT66). The FRITZ!Box's prefix can change at any time, so handing out
  global addresses would break client configs.
- **Between the LANs:** that works over IPv6 only if each FRITZ!Box always hands out ULAs
  ("ULA immer zuweisen") with a fixed prefix, set as `redh_vpn_lan_ipv6`, and has an IPv6
  route to the other LAN's prefix. `redh-vpn fritzbox` lists both.
- **Router advertisements:** the server takes its own IPv6 address and route from the
  FRITZ!Box's router advertisements, and Linux ignores those once forwarding is on. The role
  sets `accept_ra = 2` on the LAN interface. If systemd-networkd manages it, the role also adds
  `IPv6AcceptRA=yes` in a drop-in.

## NAT and routes

With `redh_vpn_masquerade: true` (the default), traffic from the VPN pools that leaves through
the LAN interface carries the server's address. LAN devices and the FRITZ!Box need nothing
for VPN clients then. Traffic between the two LANs is routed as is, so each FRITZ!Box needs a
static route to the other LAN via its server. Each FRITZ!Box can only learn about the other
LAN that way.

## Firewall

The role keeps to its own nftables table: NAT, plus clamping TCP packet sizes to the tunnels'
MTU. A firewall that drops by default has to let the WireGuard ports in and the tunnels'
traffic through. If it finds one, the playbook prints a warning with what to allow.
