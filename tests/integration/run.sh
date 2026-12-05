#!/usr/bin/env bash
# End-to-end test of the playbook and the redh-vpn command, in Docker.
#
#   internet:  site-a (172.31.0.10)  site-b (172.31.0.20)  roadwarrior (172.31.0.30)
#   lan-a:     site-a (.10)  host-a (.20, .120)   192.168.178.0/24, fd00:a::/64
#   lan-b:     site-b (.10)  host-b (.20, .120)   192.168.179.0/24, fd00:b::/64
#
# The LAN hosts get the static routes a FRITZ!Box would hold. Docker drops packets that
# reach one of its container addresses from another Docker network, so LAN-to-LAN checks
# use extra addresses (.120, ::120) that Docker does not know about. Needs Docker and
# ansible-playbook (with the community.docker collection). KEEP=1 leaves the containers
# running afterwards; SKIP_BUILD=1 uses an existing image. DISTRO=arch (the default) or
# DISTRO=ubuntu picks the servers' system. On a kernel without IPv6 the test runs IPv4
# only and says so.
set -euo pipefail
cd "$(dirname "$0")/../.."

DISTRO=${DISTRO:-arch}
IMAGE=redh-vpn-test-$DISTRO
P=redh-test
POOL6=fdc3:9b2e:41a7
fails=0
skipped=0
if [[ -d /proc/sys/net/ipv6 ]]; then IPV6=1; else IPV6=0; fi
ANSIBLE=(ansible-playbook -i tests/integration/inventory.yml site.yml)
if ((!IPV6)); then
    echo "This kernel has no IPv6: testing IPv4 only."
    ANSIBLE+=(-e '{"redh_vpn_pool_ipv6": "", "redh_vpn_lan_ipv6": ""}')
fi

cleanup() {
    docker rm -f $P-site-a $P-site-b $P-host-a $P-host-b $P-roadwarrior >/dev/null 2>&1 || true
    docker network rm $P-internet $P-lan-a $P-lan-b >/dev/null 2>&1 || true
}
if [[ ${KEEP:-0} != 1 ]]; then trap cleanup EXIT; fi
cleanup

[[ ${SKIP_BUILD:-0} == 1 ]] || docker build -t $IMAGE -f tests/integration/Dockerfile.$DISTRO tests/integration

network() {  # name ipv4-subnet ipv6-subnet
    if ((IPV6)); then
        docker network create --ipv6 --subnet "$2" --subnet "$3" "$P-$1" >/dev/null
    else
        docker network create --subnet "$2" "$P-$1" >/dev/null
    fi
}
network internet 172.31.0.0/24 fd00:31::/64
network lan-a 192.168.178.0/24 fd00:a::/64
network lan-b 192.168.179.0/24 fd00:b::/64

start() {  # name network ipv4 ipv6
    docker run -d --name "$P-$1" --hostname "$1" --privileged --cgroupns=private \
        --tmpfs /run --tmpfs /run/lock --network "$P-$2" --ip "$3" $( ((IPV6)) && echo --ip6 "$4") \
        $IMAGE >/dev/null
}
connect() {  # name network ipv4 ipv6
    docker network connect --ip "$3" $( ((IPV6)) && echo --ip6 "$4") "$P-$2" "$P-$1"
}
start site-a lan-a 192.168.178.10 fd00:a::10
start site-b lan-b 192.168.179.10 fd00:b::10
start host-a lan-a 192.168.178.20 fd00:a::20
start host-b lan-b 192.168.179.20 fd00:b::20
start roadwarrior internet 172.31.0.30 fd00:31::30
connect site-a internet 172.31.0.10 fd00:31::10
connect site-b internet 172.31.0.20 fd00:31::20

on() { local name=$1; shift; docker exec "$P-$name" "$@"; }
on_stdin() { local name=$1; shift; docker exec -i "$P-$name" "$@"; }

for name in site-a site-b host-a host-b roadwarrior; do
    on $name sh -c 'until systemctl is-system-running 2>/dev/null | grep -qE "running|degraded"; do sleep 1; done'
done

on host-a ip address add 192.168.178.120/24 dev eth0
on host-b ip address add 192.168.179.120/24 dev eth0
if ((IPV6)); then
    on host-a ip address add fd00:a::120/64 dev eth0
    on host-b ip address add fd00:b::120/64 dev eth0
fi

# What the FRITZ!Boxes' static routes do.
on host-a ip route add 192.168.179.0/24 via 192.168.178.10
on host-b ip route add 192.168.178.0/24 via 192.168.179.10
if ((IPV6)); then
    on host-a ip -6 route add fd00:b::/64 via fd00:a::10
    on host-b ip -6 route add fd00:a::/64 via fd00:b::10
fi

exchange() {  # server, other server, its ipv4, its ipv6
    on "$1" sh -c "mkdir -p /var/lib/wan-exchange/$2 && cd /var/lib/wan-exchange/$2 \
        && echo $3 > ip4 && echo $4 > ip6 && date -u +%FT%TZ > reported"
}
if ((IPV6)); then
    exchange site-a site-b 172.31.0.20 fd00:31::20
    exchange site-b site-a 172.31.0.10 fd00:31::10
else
    # Still write an IPv6 address: the link must notice it goes nowhere and fall back.
    exchange site-a site-b 172.31.0.20 2001:db8::20
    exchange site-b site-a 172.31.0.10 2001:db8::10
fi

ok() { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { local what=$1; shift; if "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi; }
check_not() { local what=$1; shift; if "$@" >/dev/null 2>&1; then bad "$what"; else ok "$what"; fi; }
wait_for() {  # seconds description command...
    local seconds=$1 what=$2; shift 2
    for ((i = 0; i < seconds; i++)); do
        if "$@" >/dev/null 2>&1; then ok "$what (${i}s)"; return; fi
        sleep 1
    done
    bad "$what"
}
ping4() { on "$1" ping -c 1 -W 2 "${@:2}"; }
ping6() { on "$1" ping -6 -c 1 -W 2 "${@:2}"; }
v6() {  # like check, for IPv6 checks
    if ((IPV6)); then check "$@"; else echo "skip $1 (no IPv6 here)"; skipped=$((skipped + 1)); fi
}

echo "== First run"
"${ANSIBLE[@]}"

echo "== Second run (nothing may change)"
second=$("${ANSIBLE[@]}")
echo "$second" | tail -4
for site in site-a site-b; do
    check "$site: second run changed nothing" grep -qE "^$site +: ok=[0-9]+ +changed=0 " <<<"$second"
done

echo "== The link"
if ((IPV6)); then
    wait_for 30 "site-a sees the link up" on site-a redh-vpn link status
    wait_for 30 "site-b sees the link up" on site-b redh-vpn link status
    check "the link uses IPv6 first" sh -c "docker exec $P-site-a wg show wg1 endpoints | grep -q 'fd00:31::20'"
else
    wait_for 90 "the link falls back to IPv4 and comes up (site-a)" on site-a redh-vpn link status
    wait_for 30 "the link is up on site-b too" on site-b redh-vpn link status
fi
check "site-a reaches site-b over the link (IPv4)" ping4 site-a 10.66.0.2
v6 "site-a reaches site-b over the link (IPv6)" ping6 site-a $POOL6::2
wait_for 30 "LAN a reaches LAN b (IPv4)" ping4 host-a -I 192.168.178.120 192.168.179.120
check "LAN b reaches LAN a (IPv4)" ping4 host-b -I 192.168.179.120 192.168.178.120
v6 "LAN a reaches LAN b (IPv6)" ping6 host-a -I fd00:a::120 fd00:b::120
v6 "LAN b reaches LAN a (IPv6)" ping6 host-b -I fd00:b::120 fd00:a::120

echo "== Clients"
check "the clients from the inventory exist" sh -c "docker exec $P-site-a redh-vpn list | grep -q tablet"
check "laptop is a split-tunnel client" sh -c "docker exec $P-site-a redh-vpn show laptop | grep -q 'AllowedIPs = 10.66.0.0/16'"
check "add a client" on site-a redh-vpn add phone --split-tunnel
on site-a redh-vpn show phone | on_stdin roadwarrior sh -c 'cat > /etc/wireguard/wg0.conf && chmod 600 /etc/wireguard/wg0.conf'
check "the client connects" on roadwarrior wg-quick up wg0
wait_for 10 "client reaches the server (IPv4)" ping4 roadwarrior 10.66.1.1
v6 "client reaches the server (IPv6)" ping6 roadwarrior $POOL6:1::1
check "client reaches LAN a" ping4 roadwarrior 192.168.178.20
v6 "client reaches LAN a (IPv6)" ping6 roadwarrior fd00:a::20
check "client reaches LAN b over the link" ping4 roadwarrior 192.168.179.20
v6 "client reaches LAN b over the link (IPv6)" ping6 roadwarrior fd00:b::20
check "client reaches site-b's client network" ping4 roadwarrior 10.66.2.1
check "redh-vpn clients shows the handshake" sh -c "docker exec $P-site-a redh-vpn clients | grep phone | grep -q ago"
check "switch the client off" on site-a redh-vpn -off phone
check_not "a switched-off client gets nowhere" ping4 roadwarrior 10.66.1.1
check "switch the client on" on site-a redh-vpn -on phone
wait_for 15 "a switched-on client gets through again" ping4 roadwarrior 10.66.1.1
check "remove the client" on site-a redh-vpn -r phone -y
check_not "a removed client gets nowhere" ping4 roadwarrior 10.66.1.1
check "QR code" on site-a redh-vpn qr tablet
check "backup" on site-a redh-vpn backup -o /root/backup.tar.gz

echo "== Failing over to IPv4"
dead6=$( ((IPV6)) && echo fd00:31::99 || echo 2001:db8::99)
for pair in "site-a site-b" "site-b site-a"; do
    set -- $pair
    on "$1" sh -c "echo $dead6 > /var/lib/wan-exchange/$2/ip6"
done
on site-a systemctl restart wg-quick@wg1
on site-b systemctl restart wg-quick@wg1
check "after a restart the link tries the (dead) IPv6 address first" \
    sh -c "docker exec $P-site-a wg show wg1 endpoints | grep -q '$dead6'"
check "a link that is down routes nothing (traffic for the other site can go another way)" \
    sh -c "! docker exec $P-site-a ip route show dev wg1 | grep -v 'proto kernel' | grep -q ."
wait_for 90 "the link comes back over IPv4" sh -c "docker exec $P-site-a wg show wg1 endpoints | grep -q '172.31.0.20' \
    && docker exec $P-site-a redh-vpn link status"
wait_for 30 "the routes come back and LAN a reaches LAN b again" ping4 host-a -I 192.168.178.120 192.168.179.120

echo "== New addresses are picked up when reported"
on site-a systemctl stop redh-vpn-link-sync.timer
before=$(on site-a systemctl show -P ExecMainStartTimestampMonotonic redh-vpn-link-sync.service)
on site-a sh -c "echo $dead6 > /var/lib/wan-exchange/site-b/ip6"
sleep 2
after=$(on site-a systemctl show -P ExecMainStartTimestampMonotonic redh-vpn-link-sync.service)
check "writing ip6 runs redh-vpn link sync" test "$before" != "$after"

echo "== Removing the link from the inventory"
"${ANSIBLE[@]}" -e '{"redh_vpn_link_peer": ""}' >/dev/null
check_not "site-a has no link any more" on site-a wg show wg1
check_not "site-b has no link any more" on site-b wg show wg1
check_not "the link's timer is gone" on site-a systemctl is-enabled redh-vpn-link-sync.timer
check "the clients still work" on site-a redh-vpn list

echo
if ((skipped)); then echo "$skipped IPv6 check(s) skipped: this kernel has no IPv6."; fi
if ((fails)); then echo "$fails check(s) failed"; exit 1; fi
echo "All checks passed."
