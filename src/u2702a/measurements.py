"""Automatic waveform measurements (Vpp, mean, RMS, frequency, clipping).

Pure numpy, no Qt. ``measure`` works on a single volts array;
``measure_frame`` applies it to every channel of a :class:`Frame`.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .instrument.model import Frame

# Below this peak-to-peak amplitude the signal is treated as DC (no frequency).
MIN_VPP = 1e-12
# Half width of the hysteresis band around the mid level, as a fraction of Vpp.
HYSTERESIS = 0.10


@dataclass(frozen=True)
class Measurements:
    vpp: float
    vmax: float
    vmin: float
    vmean: float
    vrms: float  # true RMS (AC + DC)
    freq: float | None  # Hz; None if fewer than 2 qualifying rising crossings
    period: float | None  # s
    clipped: bool  # any raw code == 0 or == 255 (only if ``raw`` was given)


def _is_clipped(raw: np.ndarray | None) -> bool:
    if raw is None:
        return False
    r = np.asarray(raw)
    return bool(r.size and np.any((r == 0) | (r == 255)))


def rising_crossings(v: np.ndarray, mid: float, hyst: float) -> np.ndarray:
    """Fractional sample positions of hysteresis-qualified rising crossings of ``mid``.

    A crossing counts when the signal goes from below ``mid - hyst`` to above
    ``mid + hyst``. Its position is the linearly interpolated instant at which
    the signal crosses ``mid`` between the last sample <= mid and the first
    sample > mid of that transition.
    """
    # +1 above the band, -1 below it, 0 inside (indeterminate)
    state = np.where(v > mid + hyst, 1, np.where(v < mid - hyst, -1, 0))
    definite = np.flatnonzero(state)
    if definite.size < 2:
        return np.empty(0)
    s = state[definite]
    trans = np.flatnonzero((s[:-1] == -1) & (s[1:] == 1))
    if trans.size == 0:
        return np.empty(0)
    hi = definite[trans + 1]  # first sample above the band after the low state
    # last sample <= mid before ``hi``; it lies at or after the low sample
    idx = np.arange(v.size)
    last_le = np.maximum.accumulate(np.where(v <= mid, idx, -1))
    k = last_le[hi - 1]
    v0, v1 = v[k], v[k + 1]  # v0 <= mid < v1
    return k + (mid - v0) / (v1 - v0)


def measure(volts: np.ndarray, dt: float, raw: np.ndarray | None = None) -> Measurements:
    """Measure one channel. ``dt`` is the sample interval in seconds."""
    v = np.asarray(volts, dtype=np.float64).ravel()
    clipped = _is_clipped(raw)
    if v.size == 0:
        nan = float("nan")
        return Measurements(nan, nan, nan, nan, nan, None, None, clipped)

    vmax = float(v.max())
    vmin = float(v.min())
    vpp = vmax - vmin
    vmean = float(v.mean())
    vrms = float(np.sqrt(np.mean(v * v)))

    freq = period = None
    if vpp >= MIN_VPP and dt > 0:
        mid = 0.5 * (vmax + vmin)
        pos = rising_crossings(v, mid, HYSTERESIS * vpp)
        if pos.size >= 2:
            period = float(np.mean(np.diff(pos))) * dt
            if period > 0:
                freq = 1.0 / period
            else:
                period = None
    return Measurements(vpp, vmax, vmin, vmean, vrms, freq, period, clipped)


def measure_frame(frame: Frame) -> dict[int, Measurements]:
    """Measurements for every channel present in ``frame.volts``."""
    dt = frame.sample_interval
    if not dt > 0 and len(frame.t) > 1:
        dt = float(frame.t[1] - frame.t[0])
    return {n: measure(v, dt, frame.raw.get(n)) for n, v in frame.volts.items()}
