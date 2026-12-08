#!/usr/bin/env python3
"""Send one STUN request to violet over UDP, and check the answer.

  test/stun-probe.py binding HOST PORT
      A Binding request, which a WebRTC client's ICE agent sends to learn its
      public address. Passes on a Binding success response that carries an
      XOR-MAPPED-ADDRESS, and prints that address.

  test/stun-probe.py allocate HOST PORT CODE
      A TURN Allocate request with no credentials. Passes when the error
      response's code is CODE. libjuice answers 400 when TURN is off
      (`--stun-only`, or no credentials), and 401 when it is on, asking for
      them, so 400 shows the relay is off and 401 that it is on.

Exits 0 on a pass and 1 on anything else, a timeout included. The standard
library only, so release.yml's start-up probe can run it on a bare runner.
"""

import ipaddress
import os
import socket
import struct
import sys

MAGIC_COOKIE = 0x2112A442
BINDING_REQUEST = 0x0001
BINDING_SUCCESS = 0x0101
ALLOCATE_REQUEST = 0x0003
ALLOCATE_ERROR = 0x0113
ATTR_XOR_MAPPED_ADDRESS = 0x0020
ATTR_ERROR_CODE = 0x0009
ATTR_REQUESTED_TRANSPORT = 0x0019
UDP_PROTOCOL = 17

TRIES = 3
TIMEOUT_SECONDS = 2


def message(msg_type, transaction_id, attributes=b""):
    return struct.pack("!HHI", msg_type, len(attributes), MAGIC_COOKIE) + transaction_id + attributes


def attribute(attr_type, value):
    padding = b"\x00" * (-len(value) % 4)
    return struct.pack("!HH", attr_type, len(value)) + value + padding


def exchange(host, port, request, transaction_id):
    """Send the request, retrying as RFC 8489 does over UDP, and return the
    header's type and the attributes of the answer to this transaction."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.settimeout(TIMEOUT_SECONDS)
        for _ in range(TRIES):
            sock.sendto(request, (host, port))
            try:
                while True:
                    data, _ = sock.recvfrom(2048)
                    if len(data) < 20:
                        continue
                    msg_type, length, cookie = struct.unpack("!HHI", data[:8])
                    if cookie == MAGIC_COOKIE and data[8:20] == transaction_id:
                        return msg_type, parse_attributes(data[20 : 20 + length])
            except socket.timeout:
                continue
    raise SystemExit(f"no answer from {host}:{port} after {TRIES} tries")


def parse_attributes(body):
    attributes = {}
    offset = 0
    while offset + 4 <= len(body):
        attr_type, length = struct.unpack("!HH", body[offset : offset + 4])
        attributes.setdefault(attr_type, body[offset + 4 : offset + 4 + length])
        offset += 4 + length + (-length % 4)
    return attributes


def xor_mapped_address(value, transaction_id):
    family, xport = struct.unpack("!xBH", value[:4])
    port = xport ^ (MAGIC_COOKIE >> 16)
    key = struct.pack("!I", MAGIC_COOKIE) + transaction_id
    if family == 0x01:
        raw = bytes(a ^ b for a, b in zip(value[4:8], key[:4]))
    elif family == 0x02:
        raw = bytes(a ^ b for a, b in zip(value[4:20], key))
    else:
        raise SystemExit(f"XOR-MAPPED-ADDRESS has unknown family {family:#x}")
    return ipaddress.ip_address(raw), port


def binding(host, port):
    transaction_id = os.urandom(12)
    msg_type, attributes = exchange(host, port, message(BINDING_REQUEST, transaction_id), transaction_id)
    if msg_type != BINDING_SUCCESS:
        raise SystemExit(f"expected a Binding success response (0x0101), got {msg_type:#06x}")
    if ATTR_XOR_MAPPED_ADDRESS not in attributes:
        raise SystemExit("the Binding success response has no XOR-MAPPED-ADDRESS")
    address, mapped_port = xor_mapped_address(attributes[ATTR_XOR_MAPPED_ADDRESS], transaction_id)
    print(f"Binding success: mapped address {address} port {mapped_port}")


def allocate(host, port, expected_code):
    transaction_id = os.urandom(12)
    transport = attribute(ATTR_REQUESTED_TRANSPORT, struct.pack("!B3x", UDP_PROTOCOL))
    request = message(ALLOCATE_REQUEST, transaction_id, transport)
    msg_type, attributes = exchange(host, port, request, transaction_id)
    if msg_type != ALLOCATE_ERROR:
        raise SystemExit(f"expected an Allocate error response (0x0113), got {msg_type:#06x}")
    value = attributes.get(ATTR_ERROR_CODE, b"")
    if len(value) < 4:
        raise SystemExit("the Allocate error response has no ERROR-CODE")
    code = (value[2] & 0x07) * 100 + value[3]
    reason = value[4:].decode("utf-8", "replace")
    if code != expected_code:
        raise SystemExit(f"expected Allocate error {expected_code}, got {code} {reason}")
    print(f"Allocate error: {code} {reason}")


def main(argv):
    if len(argv) == 3 and argv[0] == "binding":
        binding(argv[1], int(argv[2]))
    elif len(argv) == 4 and argv[0] == "allocate":
        allocate(argv[1], int(argv[2]), int(argv[3]))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
