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
