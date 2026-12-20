"""Configuration and data model shared by the driver, simulator, storage and GUI.

Conventions
-----------
* All user-facing voltages (``ChannelConfig.scale``, ``.offset``,
  ``TriggerConfig.level``) are **at the probe tip**, i.e. already multiplied by
  the probe attenuation. The driver divides by ``probe`` before sending them to
  the instrument (which only knows volts at its BNC input).
* ``ChannelConfig.offset`` is the voltage shown at the vertical screen centre.
* ``TimebaseConfig.position`` is the horizontal delay in seconds of the
  trigger point relative to the screen centre (0 = trigger at centre).
* Channel numbers are 1-based (1 = CH1, 2 = CH2) everywhere.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from typing import Any

import numpy as np

# --- enumerations (plain strings = the SCPI tokens, JSON friendly) ----------

COUPLING_DC = "DC"
COUPLING_AC = "AC"
COUPLINGS = (COUPLING_DC, COUPLING_AC)

SRC_CH1 = "CHAN1"
SRC_CH2 = "CHAN2"
SRC_EXT = "EXT"
TRIGGER_SOURCES = (SRC_CH1, SRC_CH2, SRC_EXT)

SLOPE_RISING = "POS"
SLOPE_FALLING = "NEG"
SLOPES = (SLOPE_RISING, SLOPE_FALLING)

SWEEP_AUTO = "AUTO"
SWEEP_NORMAL = "NORM"
SWEEPS = (SWEEP_AUTO, SWEEP_NORMAL)

# trigger path coupling: DC, AC, low-frequency reject, high-frequency reject
TRIG_COUPLINGS = ("DC", "AC", "LFR", "HFR")

PROBE_FACTORS = (1.0, 10.0, 100.0)

N_CHANNELS = 2
DIVS_X = 10  # horizontal divisions
DIVS_Y = 8  # vertical divisions


@dataclass
class ChannelConfig:
    enabled: bool = True
    scale: float = 1.0  # V/div at probe tip
    offset: float = 0.0  # V at probe tip (screen centre)
    coupling: str = COUPLING_DC
    bw_limit: bool = False
    probe: float = 1.0  # attenuation factor (1, 10, 100)

    @property
    def bnc_scale(self) -> float:
        return self.scale / self.probe

    @property
    def bnc_offset(self) -> float:
        return self.offset / self.probe


@dataclass
class TimebaseConfig:
    scale: float = 1e-3  # s/div
    position: float = 0.0  # s, trigger point relative to screen centre


@dataclass
class TriggerConfig:
    source: str = SRC_CH1
    slope: str = SLOPE_RISING
    level: float = 0.0  # V at probe tip of the source channel (EXT: V at EXT input)
    sweep: str = SWEEP_AUTO
    holdoff: float = 60e-9  # s (instrument minimum)
    coupling: str = "DC"  # trigger path coupling (TRIG_COUPLINGS); HFR suppresses ringing/noise
    noise_reject: bool = False  # adds hysteresis to the trigger comparator


@dataclass
class ScopeConfig:
    channels: list[ChannelConfig] = field(
        default_factory=lambda: [ChannelConfig(enabled=True), ChannelConfig(enabled=False)]
    )
    timebase: TimebaseConfig = field(default_factory=TimebaseConfig)
    trigger: TriggerConfig = field(default_factory=TriggerConfig)

    # -- helpers --

    def ch(self, n: int) -> ChannelConfig:
        """1-based channel access."""
        return self.channels[n - 1]

    def enabled_channels(self) -> list[int]:
        return [i + 1 for i, c in enumerate(self.channels) if c.enabled]

    def trigger_probe(self) -> float:
        if self.trigger.source == SRC_CH1:
            return self.channels[0].probe
        if self.trigger.source == SRC_CH2:
            return self.channels[1].probe
        return 1.0

    def copy(self) -> ScopeConfig:
        return ScopeConfig.from_dict(self.to_dict())

    # -- (de)serialisation --

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ScopeConfig:
        """Tolerant loader: unknown keys are ignored, missing keys use defaults."""

        def build(dc, data):
            names = dc.__dataclass_fields__.keys()
            return dc(**{k: v for k, v in (data or {}).items() if k in names})

        chans = [build(ChannelConfig, c) for c in d.get("channels", [])][:N_CHANNELS]
        while len(chans) < N_CHANNELS:
            chans.append(ChannelConfig(enabled=False))
        return cls(
            channels=chans,
            timebase=build(TimebaseConfig, d.get("timebase")),
            trigger=build(TriggerConfig, d.get("trigger")),
        )

    def to_json(self, **kw) -> str:
        return json.dumps(self.to_dict(), indent=kw.pop("indent", 2), **kw)

    @classmethod
    def from_json(cls, s: str) -> ScopeConfig:
        return cls.from_dict(json.loads(s))


@dataclass
class Frame:
    """One acquired record.

    ``volts[n]`` and ``raw[n]`` exist only for enabled channels ``n``.
    ``t`` is the time axis in seconds (0 = trigger point).
    """

    t: np.ndarray
    volts: dict[int, np.ndarray]
    raw: dict[int, np.ndarray]
    config: ScopeConfig
    timestamp: float  # wall clock, time.time()
    status: int = 0  # raw status byte from the instrument
    auto_triggered: bool = False  # True if the scope auto/force-triggered
    sample_interval: float = 0.0  # s between points of ``t``
    real_sample_rate: float = 0.0  # Sa/s actually digitised (<= 1/sample_interval)
    interpolated: bool = False  # True if points were interpolated by the scope
    payload_id: int = 0  # hash of the raw payload (detects repeated records)

    @property
    def channels(self) -> list[int]:
        return sorted(self.volts)

    def with_config(self, cfg: ScopeConfig) -> Frame:
        return replace(self, config=cfg)


@dataclass
class DeepRecord:
    """A deep-memory capture (``:WAVEFORM:RECALL?``), 16 Mi (after Stop) or
    32 Mi (after Single) samples per channel at up to 500 MSa/s.

    Samples are kept as raw 8-bit codes to save memory; use :meth:`volts` and
    :meth:`time_of` / :meth:`index_of` for conversions. Sample ``i`` is at time
    ``t0 + i / sample_rate`` (0 = trigger point).
    """

    raw: dict[int, np.ndarray]  # channel -> uint8 codes (equal lengths)
    scale: dict[int, float]  # channel -> V/div at the probe tip
    offset: dict[int, float]  # channel -> V at the probe tip (screen centre)
    sample_rate: float  # Sa/s
    t0: float  # time of sample 0 relative to the trigger (s)
    config: ScopeConfig
    timestamp: float  # wall clock, time.time()
    single: bool = False  # captured with :SINGLE (32 Mi) rather than after :STOP (16 Mi)
    status: int = 0  # 16-bit status word of the record
    trigger_aligned: bool = False  # t0 refined from the trigger edge found in the data

    @property
    def channels(self) -> list[int]:
        return sorted(self.raw)

    @property
    def n_points(self) -> int:
        return len(next(iter(self.raw.values()))) if self.raw else 0

    @property
    def duration(self) -> float:
        return self.n_points / self.sample_rate if self.sample_rate else 0.0

    def volts(self, n: int, start: int = 0, stop: int | None = None, dtype=np.float32) -> np.ndarray:
        codes = self.raw[n][start:stop]
        k = self.scale[n] / 32.0
        return ((codes.astype(dtype) - 128) * dtype(k) + dtype(self.offset[n])).astype(dtype)

    def time_of(self, i) -> np.ndarray | float:
        return self.t0 + np.asarray(i, dtype=np.float64) / self.sample_rate

    def index_of(self, t) -> np.ndarray | int:
        return np.asarray((np.asarray(t, dtype=np.float64) - self.t0) * self.sample_rate)
