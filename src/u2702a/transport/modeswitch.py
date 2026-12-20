"""Locate a U2701A/U2702A and bring it from boot mode (0x2818) into USBTMC mode (0x2918).

After power-up the scope enumerates as 0957:2818 ("firmware update" mode).
A short vendor control-transfer sequence (taken from python-usbtmc, MIT,
originally sniffed from the Windows driver) makes it re-enumerate as
0957:2918, a standard USBTMC-USB488 device with the same serial number.
This is needed once per power cycle.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import usb.core
import usb.util

log = logging.getLogger(__name__)

VID_AGILENT = 0x0957
PID_BOOT = 0x2818
PID_USBTMC = 0x2918

# (bmRequestType, bRequest, wValue, wIndex, data_or_length)
BOOT_SEQUENCE: list[tuple[int, int, int, int, int | bytes]] = [
    (0xC0, 0x0C, 0x0000, 0x047E, 1),
    (0xC0, 0x0C, 0x0000, 0x047D, 6),
    (0xC0, 0x0C, 0x0000, 0x0484, 5),
    (0xC0, 0x0C, 0x0000, 0x0472, 12),
    (0xC0, 0x0C, 0x0000, 0x047A, 1),
    (0x40, 0x0C, 0x0000, 0x0475, b"\x00\x00\x01\x01\x00\x00\x08\x01"),
]


class DeviceNotFound(RuntimeError):
    pass


class PermissionDenied(RuntimeError):
    pass


def _serial(dev: usb.core.Device) -> str | None:
    try:
        return usb.util.get_string(dev, dev.iSerialNumber)
    except (usb.core.USBError, ValueError):
        return None


def list_scopes() -> list[tuple[str, int, str | None]]:
    """Return [(state, pid, serial)] for every attached U2701A/U2702A."""
    out = []
    for pid, state in ((PID_BOOT, "boot"), (PID_USBTMC, "usbtmc")):
        for dev in usb.core.find(find_all=True, idVendor=VID_AGILENT, idProduct=pid) or []:
            out.append((state, pid, _serial(dev)))
    return out


def scope_present() -> bool:
    """Cheap check (no device I/O) whether any U2701A/U2702A is attached."""
    for pid in (PID_BOOT, PID_USBTMC):
        if usb.core.find(idVendor=VID_AGILENT, idProduct=pid) is not None:
            return True
    return False


def _find(pid: int, serial: str | None) -> usb.core.Device | None:
    for dev in usb.core.find(find_all=True, idVendor=VID_AGILENT, idProduct=pid) or []:
        if serial is None or _serial(dev) == serial:
            return dev
    return None


def run_boot_sequence(dev: usb.core.Device) -> list[bytes]:
    """Send the 6 vendor requests. Returns the data read by the IN requests (for diagnostics)."""
    replies = []
    for req_type, req, value, index, data in BOOT_SEQUENCE:
        r = dev.ctrl_transfer(req_type, req, value, index, data, timeout=2000)
        if isinstance(r, int):
            replies.append(b"")
        else:
            replies.append(bytes(r))
        log.debug("boot ctrl %02X %02X %04X %04X -> %s", req_type, req, value, index, replies[-1].hex())
    return replies


def open_usbtmc_device(
    serial: str | None = None,
    wait_s: float = 25.0,
    progress: Callable[[str], None] | None = None,
    cancel: Callable[[], None] | None = None,
) -> usb.core.Device:
    """Return the pyusb device of a scope in USBTMC mode, switching it first if needed."""

    def say(msg: str) -> None:
        log.info(msg)
        if progress:
            progress(msg)

    dev = _find(PID_USBTMC, serial)
    if dev is not None:
        return dev

    boot = _find(PID_BOOT, serial)
    if boot is None:
        raise DeviceNotFound("No Agilent U2701A/U2702A found on USB")

    sn = _serial(boot)
    if sn is None:
        raise PermissionDenied(
            "Cannot access the scope (USB permissions). Install udev/70-agilent-u2702a.rules and replug."
        )
    say(f"Scope {sn} is in boot mode, switching to USBTMC mode…")
    try:
        run_boot_sequence(boot)
    except usb.core.USBError as e:
        if e.errno == 13:
            raise PermissionDenied("USB permission denied — install the udev rule and replug") from e
        # The device may drop off the bus during the last request: that's expected.
        log.debug("boot sequence ended with %s (often expected)", e)
    usb.util.dispose_resources(boot)

    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if cancel:
            cancel()  # raises to abort
        time.sleep(0.5)
        dev = _find(PID_USBTMC, sn)
        if dev is not None:
            # give udev a moment to apply permissions to the new node
            for _ in range(20):
                if _serial(dev) is not None:
                    break
                time.sleep(0.25)
            say(f"Scope {sn} ready (USBTMC mode)")
            return dev
    raise DeviceNotFound(
        "Scope did not re-enumerate in USBTMC mode (0957:2918). Try replugging it."
    )
