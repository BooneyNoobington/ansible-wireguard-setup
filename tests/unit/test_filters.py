"""Tests for the role's address filters (they need Ansible installed)."""

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("ansible")
from ansible.errors import AnsibleFilterError  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[2] / "roles/redh_vpn/filter_plugins/redh_vpn.py"
spec = importlib.util.spec_from_file_location("redh_vpn_filters", PLUGIN)
filters = importlib.util.module_from_spec(spec)
spec.loader.exec_module(filters)


def test_subnet():
    assert filters.subnet("10.66.0.0/16", 24, 0) == "10.66.0.0/24"
    assert filters.subnet("10.66.0.0/16", 24, 7) == "10.66.7.0/24"
    assert filters.subnet("fdb8:69d1:4208::/48", 64, 2) == "fdb8:69d1:4208:2::/64"
    assert filters.subnet("fdb8:69d1:4208::/48", 64, 254) == "fdb8:69d1:4208:fe::/64"
    with pytest.raises(AnsibleFilterError, match="out of range"):
        filters.subnet("10.66.0.0/16", 24, 256)
    with pytest.raises(AnsibleFilterError, match="not a valid"):
        filters.subnet("10.66.1.0/16", 24, 1)


def test_host_ip_single():
    assert filters.host("10.66.3.0/24", 1) == "10.66.3.1/24"
    assert filters.host("fdb8:69d1:4208:3::/64", 1) == "fdb8:69d1:4208:3::1/64"
    with pytest.raises(AnsibleFilterError, match="no host number 255"):
        filters.host("10.66.3.0/24", 255)
    assert filters.ip("10.66.3.1/24") == "10.66.3.1"
    assert filters.single("10.66.3.1/24") == "10.66.3.1/32"
    assert filters.single("fd00::1/64") == "fd00::1/128"


def test_is_network_and_overlaps():
    assert filters.is_network("192.168.178.0/24", 4)
    assert not filters.is_network("192.168.178.0/24", 6)
    assert not filters.is_network("192.168.178.1/24")
    assert not filters.is_network("")
    assert filters.overlaps("192.168.0.0/16", "192.168.178.0/24")
    assert not filters.overlaps("192.168.178.0/24", "192.168.179.0/24")
    assert not filters.overlaps("192.168.178.0/24", "fd00::/64")
    assert not filters.overlaps("", "fd00::/64")
