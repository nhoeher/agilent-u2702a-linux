"""Decoding of the U2702A ``WAV:DATA?`` payload into a :class:`Frame`.

Payload layout (2514 bytes, display record)::

    [0]          status byte: bit 0 = auto-triggered (verified on hardware); the
                 other bits vary per record, meaning unknown
    [1]          0x00
    [2:1258]     half A: 1256 unsigned 8-bit samples
    [1258:2514]  half B: 1256 unsigned 8-bit samples

Half A is always CH1 and half B always CH2 -- except with exactly one channel
on and a time base faster than 500 ns/div, where both ADCs sample that channel
interleaved: record = B[0], A[0], B[1], A[1], ... (2512 points, 2x rate).

A 2-byte payload (ASCII "00") means "no new data yet".

Conversion (verified against AMM captures)::

    V_bnc = (code - 128) * (8 * Vdiv_bnc / 256) + offset_bnc
    t_i   = (i - TRIGGER_INDEX) * tdiv / 125 + position

After ``:SINGLE`` the firmware delivers two distinct records (~40 ms apart)
and then repeats the last one; after ``:STOP`` it repeats the last record.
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
    status = int(arr[0]) | int(arr[1]) << 8  # 16-bit little-endian status word
    return status, arr[2 : 2 + HALF].copy(), arr[2 + HALF : 2 + 2 * HALF].copy()


def codes_to_volts(codes: np.ndarray, scale: float, offset: float) -> np.ndarray:
    """Codes -> volts. ``scale``/``offset`` in the same reference (BNC or probe tip)."""
    return (codes.astype(np.float64) - CODE_CENTER) * (scale / CODES_PER_DIV) + offset


def volts_to_codes(volts: np.ndarray, scale: float, offset: float) -> np.ndarray:
    """Inverse of :func:`codes_to_volts`, clipped to 0..255 (used by the simulator)."""
    c = np.round((np.asarray(volts) - offset) * (CODES_PER_DIV / scale) + CODE_CENTER)
    return np.clip(c, 0, 255).astype(np.uint8)


def time_axis(tdiv: float, position: float, n_enabled: int = 2) -> np.ndarray:
    n = tables.record_points(tdiv, n_enabled)
    dt = tables.sample_interval(tdiv, n_enabled)
    return (np.arange(n) - tables.trigger_index(tdiv, n_enabled)) * dt + position


def interleave(half_a: np.ndarray, half_b: np.ndarray) -> np.ndarray:
    out = np.empty(2 * len(half_a), dtype=np.uint8)
    out[0::2] = half_b
    out[1::2] = half_a
    return out


def build_frame(payload: bytes, cfg: ScopeConfig, timestamp: float | None = None) -> Frame:
    status, half_a, half_b = split_payload(payload)
    enabled = cfg.enabled_channels()
    tdiv = cfg.timebase.scale
    n_en = len(enabled)
    raw: dict[int, np.ndarray] = {}
    if n_en == 1 and tables.interleaved(tdiv, 1):
        raw[enabled[0]] = interleave(half_a, half_b)
    else:
        if 1 in enabled:
            raw[1] = half_a
        if 2 in enabled:
            raw[2] = half_b
    volts = {}
    for n, codes in raw.items():
        ch = cfg.ch(n)
        # probe-tip volts: scale and offset are stored at the probe tip already
        volts[n] = codes_to_volts(codes, ch.scale, ch.offset)
    n_en = max(1, n_en)
    return Frame(
        t=time_axis(tdiv, cfg.timebase.position, n_en),
        volts=volts,
        raw=raw,
        config=cfg.copy(),
        timestamp=timestamp if timestamp is not None else time.time(),
        status=status,
        auto_triggered=bool(status & STATUS_AUTO_BIT),
        sample_interval=tables.sample_interval(tdiv, n_en),
        real_sample_rate=tables.effective_rate(tdiv, n_en),
        interpolated=tables.is_interpolated(tdiv, n_en),
        payload_id=hash(bytes(payload)),
    )


def make_payload(status: int, half_a: np.ndarray, half_b: np.ndarray) -> bytes:
    """Assemble a payload in instrument format (simulator / tests)."""
    return (bytes([status & 0xFF, (status >> 8) & 0xFF]) + half_a.astype(np.uint8).tobytes()
            + half_b.astype(np.uint8).tobytes())


# --------------------------------------------------------------------------- deep memory

def _crossings(v: np.ndarray, level_code: float, rising: bool) -> np.ndarray:
    v = v.astype(np.float64)
    if rising:
        idx = np.nonzero((v[:-1] < level_code) & (v[1:] >= level_code))[0]
    else:
        idx = np.nonzero((v[:-1] > level_code) & (v[1:] <= level_code))[0]
    return idx + (level_code - v[idx]) / (v[idx + 1] - v[idx])


def find_crossing_near(codes: np.ndarray, center: float, window: float, level_code: float,
                       rising: bool) -> float | None:
    """Fractional index of the level crossing (given slope) nearest to ``center``
    within ±``window`` samples, or None."""
    lo = max(0, int(center - window))
    hi = min(len(codes), int(center + window) + 2)
    if hi - lo < 2:
        return None
    x = _crossings(codes[lo:hi], level_code, rising)
    if x.size == 0:
        return None
    return float(lo + x[np.argmin(np.abs(lo + x - center))])


DEEP_MIN_SEARCH = 4096  # deep samples; covers the observed trigger offsets (+1024, +2281)


def align_deep_to_display(deep: np.ndarray, disp: np.ndarray, factor: float, disp_trigger_index: float,
                          expected: float, min_window: float = DEEP_MIN_SEARCH,
                          ambiguity: float = 1.25) -> float | None:
    """Locate the trigger in a deep record by matching it against the display
    record of the same acquisition.

    ``factor`` = deep samples per display sample (>= 2), ``expected`` = nominal
    deep index of the trigger. Returns the estimated deep index of the trigger
    (resolution about one display sample, i.e. ``factor``; refine with
    :func:`find_crossing_near`), or None if the match is impossible or ambiguous
    (best match at the edge of the search window, or another, distant lag fits
    almost as well -- typical for periodic signals).
    """
    if factor < 2 or len(disp) < 16:
        return None
    w = max(12 * factor, min_window + 2 * factor)
    step = max(1.0, factor / 16)
    lags = np.arange(-w, w + step, step)
    k = np.arange(len(disp)) - disp_trigger_index
    ref = disp.astype(np.float64)
    sse = np.empty(len(lags))
    for a in range(0, len(lags), 256):  # bounded memory
        lg = lags[a:a + 256]
        pos = np.rint(expected + lg[:, None] + k[None, :] * factor).astype(np.int64)
        valid = (pos >= 0) & (pos < len(deep))
        samples = deep[np.clip(pos, 0, len(deep) - 1)].astype(np.float64)
        err = np.where(valid, (samples - ref[None, :]) ** 2, np.nan)
        with np.errstate(invalid="ignore"):
            frac_valid = valid.mean(axis=1)
            sse[a:a + 256] = np.where(frac_valid > 0.9, np.nanmean(err, axis=1), np.inf)
    best = int(np.argmin(sse))
    if not np.isfinite(sse[best]) or best < 2 or best > len(lags) - 3:
        return None  # nothing usable, or the optimum lies outside the search window
    far = np.abs(lags - lags[best]) > 2 * factor
    if far.any() and np.min(sse[far]) < ambiguity * sse[best] + 1.0:
        return None  # ambiguous (e.g. periodic signal): don't guess
    return float(expected + lags[best])
