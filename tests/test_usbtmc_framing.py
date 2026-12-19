import struct

import pytest

from u2702a.transport.usbtmc import (
    UsbtmcError,
    ieee_block_total_size,
    next_btag,
    pack_dev_dep_msg_out,
    pack_request_dev_dep_msg_in,
    parse_ieee_block,
    unpack_dev_dep_msg_in_header,
)


def test_btag_cycles_and_skips_zero():
    assert next_btag(0) == 1
    assert next_btag(1) == 2
    assert next_btag(254) == 255
    assert next_btag(255) == 1


def test_dev_dep_msg_out_layout_and_padding():
    msg = pack_dev_dep_msg_out(7, b"*IDN?")
    assert msg[:4] == bytes([1, 7, 0xF8, 0])
    assert struct.unpack_from("<I", msg, 4)[0] == 5
    assert msg[8] == 1  # EOM
    assert msg[12:17] == b"*IDN?"
    assert len(msg) % 4 == 0 and len(msg) == 20


def test_request_dev_dep_msg_in_layout():
    msg = pack_request_dev_dep_msg_in(200, 6144)
    assert len(msg) == 12
    assert msg[0] == 2 and msg[1] == 200 and msg[2] == (~200 & 0xFF)
    assert struct.unpack_from("<I", msg, 4)[0] == 6144
    assert msg[8] == 0 and msg[9] == 0
    msg = pack_request_dev_dep_msg_in(1, 10, term_char=0x0A)
    assert msg[8] == 2 and msg[9] == 0x0A


def test_unpack_in_header():
    hdr = struct.pack("<BBBxIBxxx", 2, 9, 0xF6, 1234, 1)
    h = unpack_dev_dep_msg_in_header(hdr + b"x" * 10)
    assert h.btag == 9 and h.transfer_size == 1234 and h.eom
    with pytest.raises(UsbtmcError):
        unpack_dev_dep_msg_in_header(struct.pack("<BBBxIBxxx", 2, 9, 0x00, 1, 1))
    with pytest.raises(UsbtmcError):
        unpack_dev_dep_msg_in_header(b"\x02\x01")


def test_ieee_block_full():
    payload = bytes(range(256)) * 2
    raw = b"#8%08d" % len(payload) + payload + b"\n"
    assert parse_ieee_block(raw) == payload
    assert ieee_block_total_size(raw[:5]) is None
    assert ieee_block_total_size(raw[:10]) == 10 + len(payload)


def test_ieee_block_not_ready_response():
    raw = b"#80000000200\n"
    assert parse_ieee_block(raw) == b"00"


def test_ieee_block_malformed():
    with pytest.raises(UsbtmcError):
        parse_ieee_block(b"hello")
    with pytest.raises(UsbtmcError):
        parse_ieee_block(b"#0abc")
    with pytest.raises(UsbtmcError):
        parse_ieee_block(b"#800000010short")
