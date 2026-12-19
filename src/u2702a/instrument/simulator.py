"""A simulated U2702A for development, demos and tests.

It produces payloads in the exact instrument format and decodes them through
the same :func:`build_frame` path as the real driver, so everything above the
transport layer is exercised.

Signals: CH1 = 1 kHz 0…3.3 V square wave (with finite rise time),
CH2 = 2.5 kHz sine, 1 V amplitude + 0.2 V DC + a little 3rd harmonic.
EXT trigger follows the CH1 signal.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import numpy as np

from . import tables
from .model import (
    COUPLING_AC,
    SLOPE_RISING,
    SRC_CH2,
    SWEEP_AUTO,
    ScopeConfig,
)
from .scope import ScopeBase, _clamp_config
from .waveform import STATUS_AUTO_BIT, build_frame, make_payload, time_axis, volts_to_codes

CH1_PERIOD = 1e-3
CH2_PERIOD = 0.4e-3
SQUARE_LOW, SQUARE_HIGH, RISE_TIME = 0.0, 3.3, 50e-9


def ch1_signal(t: np.ndarray) -> np.ndarray:
    frac = np.mod(t, CH1_PERIOD)
    half = CH1_PERIOD / 2
    up = np.clip(frac / RISE_TIME, 0, 1)  # rising edge at frac = 0
    down = np.clip((frac - half) / RISE_TIME, 0, 1)  # falling edge at frac = half
    return SQUARE_LOW + (SQUARE_HIGH - SQUARE_LOW) * (up - down)


def ch2_signal(t: np.ndarray) -> np.ndarray:
    w = 2 * np.pi / CH2_PERIOD
    return 0.2 + 1.0 * np.sin(w * t) + 0.08 * np.sin(3 * w * t + 0.4)


SIGNALS = {1: (ch1_signal, CH1_PERIOD), 2: (ch2_signal, CH2_PERIOD)}


class SimulatedScope(ScopeBase):
    simulated = True

    def __init__(self, seed: int | None = None, fps: float = 30.0, noise: float = 0.01):
        super().__init__()
        self.idn = "AGILENT TECHNOLOGIES,U2702A,SIM00001,SIMULATOR"
        self.model, self.serial = "U2702A", "SIM00001"
        self._rng = np.random.default_rng(seed)
        self._fps = fps
        self._noise = noise
        self._state = "stop"  # stop | run | single
        self._last = 0.0
        self.connected = False

    def connect(self, progress: Callable[[str], None] | None = None) -> None:
        self.connected = True
        if progress:
            progress(f"Connected: {self.idn}")

    def close(self) -> None:
        self.connected = False

    def apply(self, cfg: ScopeConfig, full: bool = False) -> ScopeConfig:
        cfg = _clamp_config(cfg)
        self.config = cfg.copy()
        return cfg

    def run(self) -> None:
        self._state = "run"

    def stop(self) -> None:
        self._state = "stop"

    def single(self) -> None:
        self._state = "single"

    # -- signal generation --

    def _frame_interval(self) -> float:
        return max(1.0 / self._fps, min(10 * self.config.timebase.scale, 5.0))

    def _find_trigger(self, start: float) -> float | None:
        cfg = self.config
        src = 2 if cfg.trigger.source == SRC_CH2 else 1
        fn, period = SIGNALS[src]
        g = start + np.linspace(0, period, 4001)
        v = fn(g)
        if cfg.ch(src).coupling == COUPLING_AC and cfg.trigger.source != "EXT":
            v = v - fn(np.linspace(0, period, 1000, endpoint=False)).mean()
        lvl = cfg.trigger.level
        if cfg.trigger.slope == SLOPE_RISING:
            idx = np.nonzero((v[:-1] < lvl) & (v[1:] >= lvl))[0]
        else:
            idx = np.nonzero((v[:-1] > lvl) & (v[1:] <= lvl))[0]
        if idx.size == 0:
            return None
        i = idx[0]
        frac = (lvl - v[i]) / (v[i + 1] - v[i]) if v[i + 1] != v[i] else 0.0
        return g[i] + frac * (g[i + 1] - g[i])

    def _render(self) -> bytes | None:
        cfg = self.config
        phase = float(self._rng.uniform(0, 1))
        tc = self._find_trigger(phase)
        status = 0
        if tc is None:
            if cfg.trigger.sweep != SWEEP_AUTO:
                return None
            tc, status = phase, STATUS_AUTO_BIT
        t = time_axis(cfg.timebase.scale, cfg.timebase.position) + tc
        halves = []
        enabled = cfg.enabled_channels()
        for n in (enabled if len(enabled) == 2 else enabled * 2 or [1, 1]):
            fn, period = SIGNALS[n]
            ch = cfg.ch(n)
            v = fn(t)
            if ch.coupling == COUPLING_AC:
                v = v - fn(np.linspace(0, period, 1000, endpoint=False)).mean()
            noise = self._noise * (0.4 if ch.bw_limit else 1.0)
            v = v + self._rng.normal(0, noise + 0.02 * ch.scale / 32, v.shape)
            # instrument digitises at the BNC
            halves.append(volts_to_codes(v / ch.probe, ch.bnc_scale, ch.bnc_offset))
        return make_payload(status, halves[0], halves[1])

    def fetch(self):
        if self._state == "stop":
            return None
        now = time.monotonic()
        if now - self._last < self._frame_interval():
            return None
        payload = self._render()
        if payload is None:
            return None
        self._last = now
        if self._state == "single":
            self._state = "stop"
        return build_frame(payload, self.config, time.time())

    @property
    def running(self) -> bool:
        return self._state != "stop"


__all__ = ["SimulatedScope"]
