"""Minimal USBTMC (USB Test & Measurement Class) client on top of pyusb.

Only what the U2702A needs: DEV_DEP_MSG_OUT / REQUEST_DEV_DEP_MSG_IN bulk
messages, IEEE 488.2 definite-length block reads and the class-specific
INITIATE_CLEAR / CHECK_CLEAR_STATUS sequence for recovering from timeouts.

The framing helpers are pure functions so they can be unit tested without
hardware.
"""

from __future__ import annotations

import struct
import time
from collections.abc import Callable
from dataclasses import dataclass

import usb.core
import usb.util

# --- USBTMC constants -------------------------------------------------------

MSGID_DEV_DEP_MSG_OUT = 1
MSGID_REQUEST_DEV_DEP_MSG_IN = 2
MSGID_DEV_DEP_MSG_IN = 2

USBTMC_CLASS = 0xFE
USBTMC_SUBCLASS = 0x03

REQ_INITIATE_ABORT_BULK_OUT = 1
REQ_CHECK_ABORT_BULK_OUT_STATUS = 2
REQ_INITIATE_ABORT_BULK_IN = 3
REQ_CHECK_ABORT_BULK_IN_STATUS = 4
REQ_INITIATE_CLEAR = 5
REQ_CHECK_CLEAR_STATUS = 6
REQ_GET_CAPABILITIES = 7

STATUS_SUCCESS = 0x01
STATUS_PENDING = 0x02

HEADER_SIZE = 12
CHUNK = 1 << 20  # max bytes per bulk-IN read (usbfs transfer size limit)


class UsbtmcError(IOError):
    """Generic USBTMC protocol error."""


class UsbtmcTimeout(UsbtmcError):
    """The instrument did not answer in time (it never NAKs unknown commands)."""


# --- pure framing helpers (unit tested) --------------------------------------


def next_btag(btag: int) -> int:
    """bTag cycles 1..255 (0 is not allowed)."""
    return (btag % 255) + 1


def pack_dev_dep_msg_out(btag: int, payload: bytes, eom: bool = True) -> bytes:
    """Header + payload, padded to a multiple of 4 bytes."""
    header = struct.pack(
        "<BBBxIBxxx", MSGID_DEV_DEP_MSG_OUT, btag, (~btag) & 0xFF, len(payload), 1 if eom else 0
    )
    msg = header + payload
    pad = (-len(msg)) % 4
    return msg + b"\x00" * pad


def pack_request_dev_dep_msg_in(btag: int, max_size: int, term_char: int | None = None) -> bytes:
    attrs = 0x02 if term_char is not None else 0x00
    return struct.pack(
        "<BBBxIBBxx",
        MSGID_REQUEST_DEV_DEP_MSG_IN,
        btag,
        (~btag) & 0xFF,
        max_size,
        attrs,
        term_char or 0,
    )


@dataclass(frozen=True)
class InHeader:
    msg_id: int
    btag: int
    transfer_size: int
    eom: bool


def unpack_dev_dep_msg_in_header(data: bytes) -> InHeader:
    if len(data) < HEADER_SIZE:
        raise UsbtmcError(f"short USBTMC header ({len(data)} bytes)")
    msg_id, btag, btag_inv, size, attrs = struct.unpack_from("<BBBxIB", data, 0)
    if msg_id != MSGID_DEV_DEP_MSG_IN:
        raise UsbtmcError(f"unexpected MsgID {msg_id}")
    if btag ^ btag_inv != 0xFF:
        raise UsbtmcError("corrupt bTag/bTagInverse")
    return InHeader(msg_id, btag, size, bool(attrs & 0x01))


def parse_ieee_block(data: bytes) -> bytes:
    """Return the payload of an IEEE 488.2 definite-length block (``#<n><len><data>``).

    Trailing bytes after the block (usually ``\\n``) are ignored.
    """
    start = data.find(b"#")
    if start < 0 or start + 2 > len(data):
        raise UsbtmcError("no IEEE block header")
    ndigits = data[start + 1] - 0x30
    if not 1 <= ndigits <= 9:
        raise UsbtmcError("indefinite or malformed IEEE block")
    length_field = data[start + 2 : start + 2 + ndigits]
    if len(length_field) != ndigits or not length_field.isdigit():
        raise UsbtmcError("malformed IEEE block length")
    length = int(length_field)
    begin = start + 2 + ndigits
    payload = data[begin : begin + length]
    if len(payload) != length:
        raise UsbtmcError(f"truncated IEEE block ({len(payload)}/{length} bytes)")
    return payload


def ieee_block_total_size(prefix: bytes) -> int | None:
    """Given the first bytes of a block response, return the total byte count
    of header+payload, or None if not enough bytes are available yet."""
    start = prefix.find(b"#")
    if start < 0 or len(prefix) < start + 2:
        return None
    ndigits = prefix[start + 1] - 0x30
    if not 1 <= ndigits <= 9 or len(prefix) < start + 2 + ndigits:
        return None
    return start + 2 + ndigits + int(prefix[start + 2 : start + 2 + ndigits])


# --- device class -----------------------------------------------------------


class UsbtmcDevice:
    """A USBTMC interface on an already-found pyusb device."""

    def __init__(self, dev: usb.core.Device, timeout_ms: int = 2000):
        self.dev = dev
        self.timeout_ms = timeout_ms
        self._btag = 0
        self._reattach: list[int] = []
        self._open()

    # -- setup / teardown --

    def _open(self) -> None:
        dev = self.dev
        cfg = dev.get_active_configuration() if self._has_active_config() else None
        if cfg is None:
            dev.set_configuration()
            cfg = dev.get_active_configuration()

        intf = None
        for i in cfg:
            if i.bInterfaceClass == USBTMC_CLASS and i.bInterfaceSubClass == USBTMC_SUBCLASS:
                intf = i
                break
        if intf is None:
            raise UsbtmcError("device has no USBTMC interface (is it still in boot mode?)")
        self.intf = intf
        n = intf.bInterfaceNumber

        try:
            if dev.is_kernel_driver_active(n):
                dev.detach_kernel_driver(n)
                self._reattach.append(n)
        except (NotImplementedError, usb.core.USBError):
            pass
        usb.util.claim_interface(dev, n)

        def ep(direction: int, etype: int):
            return usb.util.find_descriptor(
                intf,
                custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == direction
                and usb.util.endpoint_type(e.bmAttributes) == etype,
            )

        self.ep_out = ep(usb.util.ENDPOINT_OUT, usb.util.ENDPOINT_TYPE_BULK)
        self.ep_in = ep(usb.util.ENDPOINT_IN, usb.util.ENDPOINT_TYPE_BULK)
        if self.ep_out is None or self.ep_in is None:
            raise UsbtmcError("USBTMC bulk endpoints not found")
        self.max_packet = self.ep_in.wMaxPacketSize

    def _has_active_config(self) -> bool:
        try:
            self.dev.get_active_configuration()
            return True
        except usb.core.USBError:
            return False

    def close(self) -> None:
        try:
            usb.util.release_interface(self.dev, self.intf.bInterfaceNumber)
        except Exception:
            pass
        for n in self._reattach:
            try:
                self.dev.attach_kernel_driver(n)
            except Exception:
                pass
        self._reattach.clear()
        usb.util.dispose_resources(self.dev)

    # -- low level messages --

    def _tag(self) -> int:
        self._btag = next_btag(self._btag)
        return self._btag

    def write_raw(self, payload: bytes, timeout_ms: int | None = None) -> None:
        t = timeout_ms or self.timeout_ms
        try:
            self.ep_out.write(pack_dev_dep_msg_out(self._tag(), payload), timeout=t)
        except usb.core.USBTimeoutError as e:
            raise UsbtmcTimeout(f"write timed out: {payload[:40]!r}") from e

    def read_raw(
        self,
        max_size: int = 1 << 20,
        timeout_ms: int | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> bytes:
        """Read one complete device-dependent message (possibly several transfers until EOM).

        Large messages are read in chunks of :data:`CHUNK` bytes because Linux
        usbfs limits the size of a single transfer. ``progress(received, total)``
        is called after each chunk.
        """
        t = timeout_ms or self.timeout_ms
        out = bytearray()
        while True:
            btag = self._tag()
            try:
                self.ep_out.write(pack_request_dev_dep_msg_in(btag, max_size), timeout=t)
                want = min(HEADER_SIZE + max_size, CHUNK)
                want += (-want) % self.max_packet
                first = bytes(self.ep_in.read(want, timeout=t))
            except usb.core.USBTimeoutError as e:
                raise UsbtmcTimeout("read timed out") from e
            hdr = unpack_dev_dep_msg_in_header(first)
            if hdr.btag != btag:
                raise UsbtmcError(f"bTag mismatch (sent {btag}, got {hdr.btag})")
            data = bytearray(first[HEADER_SIZE:])
            while len(data) < hdr.transfer_size:
                n = min(hdr.transfer_size - len(data), CHUNK)
                n += (-n) % self.max_packet
                try:
                    more = self.ep_in.read(n, timeout=t)
                except usb.core.USBTimeoutError as e:
                    raise UsbtmcTimeout(
                        f"read (continuation) timed out after {len(data)}/{hdr.transfer_size} bytes"
                    ) from e
                if len(more) == 0:
                    break
                data += more
                if progress:
                    progress(len(out) + len(data), len(out) + hdr.transfer_size)
            out += data[: hdr.transfer_size]
            if hdr.eom:
                return bytes(out)

    # -- convenience --

    def write(self, cmd: str, timeout_ms: int | None = None) -> None:
        self.write_raw(cmd.encode("ascii"), timeout_ms)

    def read(self, timeout_ms: int | None = None) -> str:
        return self.read_raw(4096, timeout_ms).decode("ascii", errors="replace").rstrip("\r\n")

    def query(self, cmd: str, timeout_ms: int | None = None) -> str:
        self.write(cmd, timeout_ms)
        return self.read(timeout_ms)

    def query_raw(self, cmd: str, max_size: int = 1 << 20, timeout_ms: int | None = None) -> bytes:
        self.write(cmd, timeout_ms)
        return self.read_raw(max_size, timeout_ms)

    def query_block(self, cmd: str, max_size: int = 1 << 20, timeout_ms: int | None = None) -> bytes:
        """Query returning an IEEE 488.2 definite-length block; returns the payload."""
        self.write(cmd, timeout_ms)
        raw = self.read_raw(max_size, timeout_ms)
        total = ieee_block_total_size(raw)
        # some devices split large blocks into several USBTMC messages
        while total is not None and len(raw) < total:
            raw += self.read_raw(max_size, timeout_ms)
        return parse_ieee_block(raw)

    # -- class requests --

    def clear(self, timeout_s: float = 3.0) -> bool:
        """USBTMC device clear: flush the instrument's I/O buffers.

        Use after a timeout (e.g. an unsupported query) to resynchronise.
        Returns True on success.
        """
        n = self.intf.bInterfaceNumber
        req_type_in_intf = 0xA1  # device-to-host | class | interface
        try:
            st = self.dev.ctrl_transfer(req_type_in_intf, REQ_INITIATE_CLEAR, 0, n, 1, timeout=1000)
            if st[0] != STATUS_SUCCESS:
                return False
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                st = self.dev.ctrl_transfer(req_type_in_intf, REQ_CHECK_CLEAR_STATUS, 0, n, 2, timeout=1000)
                if st[0] == STATUS_PENDING:
                    if len(st) > 1 and st[1] & 0x01:  # bmClear.D0: bulk-in FIFO has data
                        try:
                            self.ep_in.read(CHUNK, timeout=200)
                        except usb.core.USBError:
                            pass
                    time.sleep(0.01)
                    continue
                break
            else:
                return False
            # clear halt on bulk-out as required by the spec
            try:
                self.dev.clear_halt(self.ep_out.bEndpointAddress)
            except usb.core.USBError:
                pass
            return True
        except usb.core.USBError:
            return False

    def drain(self, max_bytes: int = 64 << 20) -> int:
        """Discard anything pending on bulk-in (e.g. the rest of an aborted
        multi-MB transfer). Returns the number of bytes discarded."""
        total = 0
        while total < max_bytes:
            try:
                got = len(self.ep_in.read(CHUNK, timeout=200))
            except usb.core.USBError:
                break
            total += got
            if got == 0:
                break
        return total
