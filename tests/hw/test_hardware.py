"""Tests against a real U2702A. Run with:  U2702A_HW=1 pytest -q tests/hw"""

import os
import time

import numpy as np
import pytest

pytestmark = [
    pytest.mark.hw,
    pytest.mark.skipif(os.environ.get("U2702A_HW") != "1", reason="set U2702A_HW=1 with a scope attached"),
]

from u2702a.instrument.model import ScopeConfig  # noqa: E402
from u2702a.instrument.scope import U2702A  # noqa: E402


@pytest.fixture(scope="module")
def scope():
    s = U2702A()
    s.connect(progress=print)
    yield s
    try:
        s.stop()
    finally:
        s.close()


def _grab(scope, n=1, timeout=5.0):
    frames, t0 = [], time.monotonic()
    while len(frames) < n and time.monotonic() - t0 < timeout:
        f = scope.fetch()
        if f is not None:
            frames.append(f)
        else:
            time.sleep(0.003)
    return frames


def test_idn(scope):
    assert "U270" in scope.idn


def test_apply_and_readback(scope):
    cfg = ScopeConfig()
    cfg.ch(1).scale = 0.5
    cfg.ch(2).enabled = True
    cfg.timebase.scale = 100e-6
    eff = scope.apply(cfg, full=True)
    assert eff.ch(1).scale == pytest.approx(0.5)
    assert eff.timebase.scale == pytest.approx(100e-6)


def test_run_gives_frames(scope):
    cfg = ScopeConfig()
    cfg.ch(2).enabled = True
    cfg.timebase.scale = 100e-6
    scope.apply(cfg)
    scope.run()
    frames = _grab(scope, 10)
    assert len(frames) == 10
    for f in frames:
        assert f.channels == [1, 2]
        assert len(f.t) == 1256 and f.raw[1].dtype == np.uint8


def test_single(scope):
    scope.stop()
    scope.single()
    frames = _grab(scope, 1)
    assert len(frames) == 1


# --------------------------------------------------------------------------
# The tests below need the RP2040 test-signal generator (tools/rp2040_siggen)
# with a 1 kHz 0–3.3 V square wave on CH1 through a ×10 probe.
# Enable with U2702A_SIGGEN=1.

siggen = pytest.mark.skipif(os.environ.get("U2702A_SIGGEN") != "1", reason="set U2702A_SIGGEN=1 (RP2040 on CH1)")


def _siggen_cfg(tdiv=200e-6, sweep="NORM", level=1.65):
    cfg = ScopeConfig()
    c = cfg.ch(1)
    c.enabled, c.probe, c.scale, c.offset = True, 10.0, 1.0, 1.5
    cfg.ch(2).enabled = False
    cfg.timebase.scale = tdiv
    cfg.trigger.level, cfg.trigger.sweep = level, sweep
    return cfg


@siggen
def test_scaling_and_frequency(scope):
    from u2702a.measurements import measure

    scope.apply(_siggen_cfg())
    scope.run()
    f = _grab(scope, 3)[-1]
    m = measure(f.volts[1], f.sample_interval, f.raw[1])
    assert 3.0 < m.vmax < 3.8 and -0.3 < m.vmin < 0.3
    assert m.freq == pytest.approx(1000, rel=1e-3)


@siggen
@pytest.mark.parametrize("slope", ["POS", "NEG"])
def test_trigger_edge_at_trigger_point(scope, slope):
    cfg = _siggen_cfg()
    cfg.trigger.slope = slope
    scope.apply(cfg)
    scope.run()
    for f in _grab(scope, 5)[1:]:
        v = f.volts[1]
        i0 = int(np.argmin(np.abs(f.t)))
        before, after = v[i0 - 20:i0 - 5].mean(), v[i0 + 5:i0 + 20].mean()
        assert (after > before) if slope == "POS" else (after < before)
        assert not f.auto_triggered


@siggen
def test_normal_mode_waits_when_level_out_of_reach(scope):
    scope.apply(_siggen_cfg(level=8.0))  # far above signal + ringing
    scope.run()
    time.sleep(0.3)
    assert _grab(scope, 1, timeout=1.5) == []
    cfg = _siggen_cfg(level=8.0, sweep="AUTO")
    scope.apply(cfg)
    frames = _grab(scope, 3)
    assert frames and all(f.auto_triggered for f in frames[1:])


@siggen
def test_interleaved_single_channel(scope):
    scope.apply(_siggen_cfg(tdiv=100e-9))
    scope.run()
    f = _grab(scope, 3)[-1]
    assert len(f.t) == 2512 and f.real_sample_rate == 1e9
    v = f.volts[1]
    i = np.nonzero((v[:-1] < 1.65) & (v[1:] >= 1.65))[0]
    assert any(abs(f.t[k]) < 5e-9 for k in i)  # edge at the trigger point


@siggen
def test_deep_memory_after_stop(scope):
    scope.apply(_siggen_cfg(tdiv=10e-6))
    scope.run()
    time.sleep(0.5)
    scope.stop()
    rec = scope.fetch_deep([1])
    assert rec.n_points == 16 * 2**20 - 2 * 2048 and rec.sample_rate == 500e6
    mid = rec.n_points // 2
    v = rec.volts(1, mid - 5000, mid + 5000)
    i = np.nonzero((v[:-1] < 1.65) & (v[1:] >= 1.65))[0]
    t = rec.time_of(mid - 5000 + i)
    assert np.min(np.abs(t)) < 20e-9  # rising edge at the trigger point
