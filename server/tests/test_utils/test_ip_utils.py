"""Tests for utils.ip_utils.extract_ip client resolution behind proxies."""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from utils.ip_utils import extract_ip, parse_trusted_networks


def _request(client_host, headers):
    request = Mock()
    request.client = Mock(host=client_host)
    request.headers = headers
    return request


def test_appended_chain_ignores_caller_supplied_leftmost_entry():
    # Caller sends "X-Forwarded-For: 127.0.0.1"; a trusted proxy appends the real peer.
    networks = parse_trusted_networks(["10.0.0.1/32"])
    request = _request("10.0.0.1", {"x-forwarded-for": "127.0.0.1, 203.0.113.7"})

    ip, meta = extract_ip(request, trust_proxy=True, trusted_networks=networks)

    assert ip == "203.0.113.7"
    assert meta["source"] == "proxy"


def test_skips_every_trusted_hop_from_the_right():
    networks = parse_trusted_networks(["10.0.0.0/8"])
    request = _request("10.0.0.1", {"x-forwarded-for": "127.0.0.1, 203.0.113.7, 10.0.0.2"})

    ip, _ = extract_ip(request, trust_proxy=True, trusted_networks=networks)

    assert ip == "203.0.113.7"


def test_all_hops_trusted_is_unresolved():
    # The leftmost entry may be caller-supplied, so it cannot be believed either.
    networks = parse_trusted_networks(["10.0.0.0/8", "127.0.0.1/32"])
    request = _request("10.0.0.1", {"x-forwarded-for": "127.0.0.1, 10.0.0.2"})

    ip, _ = extract_ip(request, trust_proxy=True, trusted_networks=networks)

    assert ip == "unknown"


def test_single_entry_chain_unchanged():
    networks = parse_trusted_networks(["10.0.0.0/8"])
    request = _request("10.0.0.1", {"x-forwarded-for": "8.8.8.8"})

    ip, _ = extract_ip(request, trust_proxy=True, trusted_networks=networks)

    assert ip == "8.8.8.8"


def _starlette_request(client_host, raw_headers):
    from starlette.requests import Request

    return Request({
        "type": "http",
        "client": (client_host, 50000),
        "headers": [(k.lower().encode(), v.encode()) for k, v in raw_headers],
    })


def test_repeated_forwarded_for_fields_are_one_chain():
    # Caller's own field first; the trusted proxy appended its own field.
    networks = parse_trusted_networks(["10.0.0.1/32"])
    request = _starlette_request(
        "10.0.0.1", [("X-Forwarded-For", "203.0.113.5"), ("X-Forwarded-For", "198.51.100.9")]
    )

    ip, _ = extract_ip(request, trust_proxy=True, trusted_networks=networks)

    assert ip == "198.51.100.9"


@pytest.mark.parametrize("value", ["localhost", "::ffff:127.evil", "not-an-ip", "127.0.0.1x"])
def test_malformed_forwarded_entry_is_unresolved(value):
    networks = parse_trusted_networks(["10.0.0.1/32"])
    request = _request("10.0.0.1", {"x-forwarded-for": f"{value}, 10.0.0.1"})

    ip, _ = extract_ip(request, trust_proxy=True, trusted_networks=networks)

    assert ip == "unknown"


def test_malformed_real_ip_is_unresolved():
    networks = parse_trusted_networks(["10.0.0.1/32"])
    request = _request("10.0.0.1", {"x-real-ip": "localhost"})

    ip, _ = extract_ip(request, trust_proxy=True, trusted_networks=networks)

    assert ip == "unknown"


def test_proxy_resolved_loopback_reports_proxy_source():
    networks = parse_trusted_networks(["10.0.0.1/32"])
    request = _request("10.0.0.1", {"x-forwarded-for": "127.0.0.1"})

    ip, meta = extract_ip(request, trust_proxy=True, trusted_networks=networks)

    assert ip == "localhost"
    assert meta["source"] == "proxy"


def test_mapped_ipv6_proxy_hop_matches_ipv4_trusted_network():
    # Dual-stack chain: the loopback proxy hop is reported as ::ffff:127.0.0.1.
    networks = parse_trusted_networks(["127.0.0.1/32"])
    request = _request("127.0.0.1", {"x-forwarded-for": "198.51.100.9, ::ffff:127.0.0.1"})

    ip, _ = extract_ip(request, trust_proxy=True, trusted_networks=networks)

    assert ip == "198.51.100.9"


def test_mapped_ipv6_peer_matches_ipv4_trusted_network():
    networks = parse_trusted_networks(["10.0.0.0/8"])
    request = _request("::ffff:10.0.0.1", {"x-forwarded-for": "198.51.100.9"})

    ip, meta = extract_ip(request, trust_proxy=True, trusted_networks=networks)

    assert ip == "198.51.100.9"
    assert meta["source"] == "proxy"


def test_mapped_trusted_cidr_is_normalized_to_ipv4():
    assert parse_trusted_networks(["::ffff:10.0.0.0/104"]) == parse_trusted_networks(["10.0.0.0/8"])


def test_proxy_hop_covered_only_by_mapped_cidr_is_skipped():
    networks = parse_trusted_networks(["10.0.0.1/32", "::ffff:127.0.0.0/104"])
    request = _request("10.0.0.1", {"x-forwarded-for": "198.51.100.9, ::ffff:127.0.0.1"})

    ip, _ = extract_ip(request, trust_proxy=True, trusted_networks=networks)

    assert ip == "198.51.100.9"


@pytest.mark.parametrize("peer,expected", [
    ("::ffff:c000:201", "192.0.2.1"),
    ("::ffff:192.0.2.1", "192.0.2.1"),
    ("2001:db8::1", "2001:db8::1"),
])
def test_resolved_address_is_serialized_from_parsed_ip(peer, expected):
    ip, meta = extract_ip(_request(peer, {}))

    assert ip == expected
    assert meta["type"] == ("ipv6" if ":" in expected else "ipv4")


def test_hex_mapped_loopback_is_localhost():
    ip, _ = extract_ip(_request("::ffff:7f00:1", {}))

    assert ip == "localhost"
