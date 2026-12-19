"""Decoding of the U2702A ``WAV:DATA?`` payload into a :class:`Frame`.

Payload layout (2514 bytes, display record)::

    [0]          status byte (bit 0 = auto/forced trigger, tentative)
    [1]          0x00
    [2:1258]     half A: 1256 unsigned 8-bit samples
    [1258:2514]  half B: 1256 unsigned 8-bit samples

Both channels on: A = CH1, B = CH2. One channel on: both halves carry that
channel (two interleaved ADCs); we currently use half A (see INTERLEAVE).

A 2-byte payload (ASCII "00") means "no new data yet".

Conversion (verified against AMM captures)::

    V_bnc = (code - 128) * (8 * Vdiv_bnc / 256) + offset_bnc
    t_i   = (i - TRIGGER_INDEX) * tdiv / 125 + position
"""

from __future__ import annotations

import time

import numpy as np

from . import tables
from .model import DIVS_Y, Frame, ScopeConfig

HALF = tables.RECORD_POINTS  # 1256
FULL_PAYLOAD = 2 + 2 * HALF  # 2514
CODE_CENTER = 128
CODES_PER_DIV = 256 / DIVS_Y  # 32

# How to combine the two halves when only one channel is enabled:
#   "a"       -> use half A only (safe default)
#   "average" -> mean of A and B (reduces noise if they sample the same instants)
INTERLEAVE = "a"

STATUS_AUTO_BIT = 0x01


class NotReady(Exception):
    """The scope has no new record available."""


def split_payload(payload: bytes) -> tuple[int, np.ndarray, np.ndarray]:
    """Return (status, half_a, half_b). Raises NotReady / ValueError."""
    if len(payload) <= 2:
        raise NotReady()
    if len(payload) < FULL_PAYLOAD:
        raise ValueError(f"unexpected waveform payload length {len(payload)}")
    arr = np.frombuffer(payload, dtype=np.uint8)
    return int(arr[0]), arr[2 : 2 + HALF].copy(), arr[2 + HALF : 2 + 2 * HALF].copy()


def codes_to_volts(codes: np.ndarray, scale: float, offset: float) -> np.ndarray:
    """Codes -> volts. ``scale``/``offset`` in the same reference (BNC or probe tip)."""
    return (codes.astype(np.float64) - CODE_CENTER) * (scale / CODES_PER_DIV) + offset


def volts_to_codes(volts: np.ndarray, scale: float, offset: float) -> np.ndarray:
    """Inverse of :func:`codes_to_volts`, clipped to 0..255 (used by the simulator)."""
    c = np.round((np.asarray(volts) - offset) * (CODES_PER_DIV / scale) + CODE_CENTER)
    return np.clip(c, 0, 255).astype(np.uint8)


def time_axis(tdiv: float, position: float, n: int = HALF) -> np.ndarray:
    dt = tables.sample_interval(tdiv)
    return (np.arange(n) - tables.TRIGGER_INDEX) * dt + position


def build_frame(payload: bytes, cfg: ScopeConfig, timestamp: float | None = None) -> Frame:
    status, half_a, half_b = split_payload(payload)
    enabled = cfg.enabled_channels()
    raw: dict[int, np.ndarray] = {}
    if len(enabled) == 2:
        raw[1], raw[2] = half_a, half_b
    elif len(enabled) == 1:
        n = enabled[0]
        if INTERLEAVE == "average":
            raw[n] = ((half_a.astype(np.uint16) + half_b) // 2).astype(np.uint8)
        else:
            raw[n] = half_a
    volts = {}
    for n, codes in raw.items():
        ch = cfg.ch(n)
        # probe-tip volts: scale and offset are stored at the probe tip already
        volts[n] = codes_to_volts(codes, ch.scale, ch.offset)
    tdiv = cfg.timebase.scale
    n_en = max(1, len(enabled))
    return Frame(
        t=time_axis(tdiv, cfg.timebase.position),
        volts=volts,
        raw=raw,
        config=cfg.copy(),
        timestamp=timestamp if timestamp is not None else time.time(),
        status=status,
        auto_triggered=bool(status & STATUS_AUTO_BIT),
        sample_interval=tables.sample_interval(tdiv),
        real_sample_rate=tables.effective_rate(tdiv, n_en),
        interpolated=tables.is_interpolated(tdiv, n_en),
    )


def make_payload(status: int, half_a: np.ndarray, half_b: np.ndarray) -> bytes:
    """Assemble a payload in instrument format (simulator / tests)."""
    return bytes([status & 0xFF, 0]) + half_a.astype(np.uint8).tobytes() + half_b.astype(np.uint8).tobytes()
