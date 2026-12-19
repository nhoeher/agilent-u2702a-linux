"""Tests for u2702a.measurements."""

from __future__ import annotations

import math

import numpy as np
import pytest

from u2702a.instrument import waveform
from u2702a.instrument.model import ScopeConfig
from u2702a.measurements import Measurements, measure, measure_frame

N = 1256
DT = 1e-6


def _time(n: int = N, dt: float = DT) -> np.ndarray:
    return np.arange(n) * dt


def _sine(amp: float, offset: float, periods: float, n: int = N, phase: float = 0.0) -> np.ndarray:
    return offset + amp * np.sin(2 * np.pi * periods * np.arange(n) / n + phase)


def test_sine_basic_values():
    # exactly 5 periods -> mean of the sine part is zero
    amp, off = 0.8, 0.3
    f_true = 5 / (N * DT)
    m = measure(_sine(amp, off, 5), DT)
    assert isinstance(m, Measurements)
    assert m.vmax == pytest.approx(off + amp, abs=1e-3)
    assert m.vmin == pytest.approx(off - amp, abs=1e-3)
    assert m.vpp == pytest.approx(2 * amp, abs=2e-3)
    assert m.vmean == pytest.approx(off, abs=1e-6)
    assert m.vrms == pytest.approx(math.sqrt(off**2 + amp**2 / 2), rel=1e-6)
    assert m.freq == pytest.approx(f_true, rel=0.005)
    assert m.period == pytest.approx(1 / f_true, rel=0.005)
    assert m.freq * m.period == pytest.approx(1.0)
    assert m.clipped is False


def test_zero_mean_sine_rms():
    amp = 1.7
    m = measure(_sine(amp, 0.0, 8), DT)
    assert m.vmean == pytest.approx(0.0, abs=1e-9)
    assert m.vrms == pytest.approx(amp / math.sqrt(2), rel=1e-4)


@pytest.mark.parametrize("periods", [2.3, 5.0, 17.7, 60.0])
def test_sine_frequency_various(periods):
    m = measure(_sine(1.0, -0.2, periods, phase=0.7), DT)
    assert m.freq == pytest.approx(periods / (N * DT), rel=0.005)


def test_square_wave_with_noise():
    rng = np.random.default_rng(1234)
    periods = 6
    sq = np.where(np.sin(2 * np.pi * periods * np.arange(N) / N + 0.3) > 0, 0.5, -0.5)
    noisy = sq + rng.normal(0.0, 0.03 * 1.0, N)  # 3 % of vpp
    m = measure(noisy, DT)
    assert m.freq == pytest.approx(periods / (N * DT), rel=0.01)


def test_hysteresis_rejects_noise_chatter_on_slow_edges():
    # slow sine edges + noise larger than the per-sample slope: a naive
    # "v crosses mid" detector would count many spurious crossings.
    rng = np.random.default_rng(7)
    periods = 5
    clean = _sine(1.0, 0.0, periods)
    noisy = clean + rng.normal(0.0, 0.03 * 2.0, N)  # 3 % of vpp
    naive = np.count_nonzero((noisy[:-1] <= 0) & (noisy[1:] > 0))
    assert naive >= 2 * periods  # the test signal really is hostile
    m = measure(noisy, DT)
    assert m.freq == pytest.approx(periods / (N * DT), rel=0.02)


def test_crossing_is_interpolated():
    # coarse 8 samples/period sine: interpolation keeps the error tiny
    n = 800
    v = np.sin(2 * np.pi * np.arange(n) / 8 + 0.4)
    m = measure(v, 1.0)
    assert m.period == pytest.approx(8.0, rel=1e-3)


def test_dc_signal_has_no_frequency():
    m = measure(np.full(N, 0.5), DT)
    assert m.vpp == 0.0
    assert m.vmean == pytest.approx(0.5)
    assert m.vrms == pytest.approx(0.5)
    assert m.freq is None and m.period is None


def test_single_edge_has_no_frequency():
    v = np.concatenate([np.full(600, -1.0), np.full(N - 600, 1.0)])
    assert measure(v, DT).freq is None


def test_clipping_flag_from_raw():
    v = _sine(1.0, 0.0, 5)
    raw_ok = np.full(N, 100, dtype=np.uint8)
    assert measure(v, DT, raw_ok).clipped is False
    for code in (0, 255):
        raw = raw_ok.copy()
        raw[10] = code
        assert measure(v, DT, raw).clipped is True
    assert measure(v, DT).clipped is False  # no raw -> never flagged


def test_empty_array():
    m = measure(np.array([]), DT)
    assert math.isnan(m.vpp) and math.isnan(m.vmax) and math.isnan(m.vmin)
    assert math.isnan(m.vmean) and math.isnan(m.vrms)
    assert m.freq is None and m.period is None
    assert m.clipped is False


def test_measure_frame_two_channels():
    cfg = ScopeConfig()
    cfg.channels[1].enabled = True
    cfg.ch(1).scale = 0.5
    cfg.ch(2).scale = 1.0
    cfg.ch(2).offset = 0.5
    cfg.timebase.scale = 1e-3  # 8 us/sample -> 10.048 ms window
    a = waveform.volts_to_codes(_sine(1.0, 0.0, 10), 0.5, 0.0)
    # ch2 hard-clipped: amplitude 6 V on a 4 V/screen range
    b = waveform.volts_to_codes(_sine(6.0, 0.5, 4), 1.0, 0.5)
    frame = waveform.build_frame(waveform.make_payload(0, a, b), cfg, timestamp=1.0)

    res = measure_frame(frame)
    assert sorted(res) == [1, 2]
    assert res[1].freq == pytest.approx(10 / (N * frame.sample_interval), rel=0.01)
    assert res[1].vpp == pytest.approx(2.0, abs=0.05)
    assert res[1].clipped is False
    assert res[2].clipped is True
    assert res[2].freq == pytest.approx(4 / (N * frame.sample_interval), rel=0.01)


def test_measure_frame_single_channel():
    cfg = ScopeConfig()
    cfg.timebase.scale = 1e-4
    a = waveform.volts_to_codes(_sine(2.0, 0.0, 6), 1.0, 0.0)
    frame = waveform.build_frame(waveform.make_payload(0, a, a), cfg, timestamp=0.0)
    res = measure_frame(frame)
    assert list(res) == [1]
    assert res[1].freq == pytest.approx(6 / (N * frame.sample_interval), rel=0.01)
