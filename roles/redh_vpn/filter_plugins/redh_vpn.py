"""Address arithmetic for the redh_vpn role, with Python's ipaddress (no netaddr needed)."""

import ipaddress

from ansible.errors import AnsibleFilterError


def _network(value, what="network"):
    try:
        return ipaddress.ip_network(str(value), strict=True)
    except ValueError as err:
        raise AnsibleFilterError(f"'{value}' is not a valid {what}: {err}") from None


def subnet(pool, prefix, index):
    """The index-th subnet of the given size: '10.66.0.0/16' | redh_vpn_subnet(24, 3) -> '10.66.3.0/24'."""
    net = _network(pool, "address pool")
    prefix, index = int(prefix), int(index)
    if not net.prefixlen <= prefix <= net.max_prefixlen:
        raise AnsibleFilterError(f"{net} cannot be split into /{prefix} networks")
    count = 2 ** (prefix - net.prefixlen)
    if not 0 <= index < count:
        raise AnsibleFilterError(f"{net} has only {count} /{prefix} networks; {index} is out of range")
    start = net.network_address + index * 2 ** (net.max_prefixlen - prefix)
    return str(ipaddress.ip_network(f"{start}/{prefix}"))


def host(network, number):
    """An address with its network's prefix: '10.66.3.0/24' | redh_vpn_host(1) -> '10.66.3.1/24'."""
    net = _network(network)
    number = int(number)
    if not 0 < number < net.num_addresses - (1 if net.version == 4 and net.prefixlen < 31 else 0):
        raise AnsibleFilterError(f"{net} has no host number {number}")
    return f"{net.network_address + number}/{net.prefixlen}"


def ip(value):
    """Drop the prefix: '10.66.3.1/24' -> '10.66.3.1'."""
    return str(ipaddress.ip_interface(str(value)).ip)


def single(value):
    """The address as a one-address network: '10.66.3.1/24' -> '10.66.3.1/32'."""
    address = ipaddress.ip_interface(str(value)).ip
    return f"{address}/{address.max_prefixlen}"


def is_network(value, version=None):
    try:
        net = ipaddress.ip_network(str(value), strict=True)
    except ValueError:
        return False
    return version is None or net.version == int(version)


def overlaps(a, b):
    """True if two networks share addresses; empty values never overlap."""
    if not a or not b:
        return False
    first, second = _network(a), _network(b)
    return first.version == second.version and first.overlaps(second)


class FilterModule:
    def filters(self):
        return {
            "redh_vpn_subnet": subnet,
            "redh_vpn_host": host,
            "redh_vpn_ip": ip,
            "redh_vpn_single": single,
            "redh_vpn_is_network": is_network,
            "redh_vpn_overlaps": overlaps,
        }
