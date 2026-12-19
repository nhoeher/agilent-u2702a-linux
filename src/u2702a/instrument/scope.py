"""High-level U2702A driver (real hardware) and the common scope interface.

The firmware speaks a small, undocumented SCPI dialect (see docs/PROTOCOL.md).
There is no waveform preamble, so the driver keeps the full configuration
locally and converts raw codes itself.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from . import tables
from .model import (
    SRC_EXT,
    ScopeConfig,
)
from .waveform import NotReady, build_frame

log = logging.getLogger(__name__)

OPC_TIMEOUT_MS = 6000
WAV_MAX_SIZE = 6144  # what Agilent Measurement Manager requests


def fmt(v: float) -> str:
    """Number format used by Agilent Measurement Manager (e.g. 1.000000E-001)."""
    return f"{v:.6E}"


class ScopeError(RuntimeError):
    pass


class ScopeBase:
    """Interface shared by :class:`U2702A` and the simulator."""

    idn: str = ""
    model: str = ""
    serial: str = ""
    simulated: bool = False

    def __init__(self) -> None:
        self.config = ScopeConfig()

    # lifecycle
    def connect(self, progress: Callable[[str], None] | None = None) -> None: ...
    def close(self) -> None: ...

    # configuration
    def apply(self, cfg: ScopeConfig, full: bool = False) -> ScopeConfig:
        """Send the differences between ``cfg`` and the current config.

        Returns the configuration actually in effect (instrument may coerce).
        """
        raise NotImplementedError

    # acquisition
    def run(self) -> None: ...
    def stop(self) -> None: ...
    def single(self) -> None: ...

    def fetch(self):
        """Return a new :class:`Frame`, or ``None`` if none is available yet."""
        raise NotImplementedError


def config_commands(old: ScopeConfig | None, new: ScopeConfig) -> list[str]:
    """SCPI commands needed to go from ``old`` to ``new`` (``old=None`` → everything).

    Voltages are converted from probe-tip to BNC volts here.
    """
    cmds: list[str] = []
    full = old is None
    for n in (1, 2):
        c = new.ch(n)
        o = None if full else old.ch(n)
        p = f"CHANNEL{n}"
        if full or c.enabled != o.enabled:
            cmds.append(f"{p}:DISPLAY {'ON' if c.enabled else 'OFF'}")
        if full or c.bnc_scale != o.bnc_scale:
            cmds.append(f"{p}:SCALE {fmt(c.bnc_scale)}")
        if full or c.bnc_offset != o.bnc_offset:
            cmds.append(f"{p}:OFFSET {fmt(c.bnc_offset)}")
        if full or c.coupling != o.coupling:
            cmds.append(f"{p}:COUPLING {c.coupling}")
        if full or c.bw_limit != o.bw_limit:
            cmds.append(f"{p}:BWLIMIT {'ON' if c.bw_limit else 'OFF'}")

    tb, otb = new.timebase, (None if full else old.timebase)
    if full or tb.scale != otb.scale:
        cmds.append(f"TIM:SCAL {fmt(tb.scale)}")
    if full or tb.position != otb.position or tb.scale != otb.scale:
        cmds.append(f"TIMEBASE:POS {fmt(tb.position)}")

    tr, otr = new.trigger, (None if full else old.trigger)
    if full:
        cmds.append("TRIGGER:MODE EDGE")
    if full or tr.source != otr.source:
        cmds.append(f"TRIGGER:EDGE:SOURCE {tr.source}")
    if full or tr.slope != otr.slope:
        cmds.append(f"TRIG:EDGE:SLOPE {tr.slope}")
    level_bnc = tr.level / new.trigger_probe()
    old_level_bnc = None if full else otr.level / old.trigger_probe()
    if full or level_bnc != old_level_bnc or tr.source != otr.source:
        cmds.append(f"TRIGGER:EDGE:LEVEL {fmt(level_bnc)}")
    if full or tr.sweep != otr.sweep:
        cmds.append(f"TRIGGER:SWEEP {tr.sweep}")
    if full or tr.holdoff != otr.holdoff:
        cmds.append(f"TRIGGER:HOLDOFF {fmt(tr.holdoff)}")
    return cmds


def _clamp_config(cfg: ScopeConfig) -> ScopeConfig:
    """Clamp user values to what the instrument supports."""
    # Offset / position limits depend on the range; the instrument coerces
    # those itself and apply() reads the effective values back.
    cfg = cfg.copy()
    for c in cfg.channels:
        c.scale = min(max(c.bnc_scale, tables.VDIV_MIN), tables.VDIV_MAX) * c.probe
    cfg.timebase.scale = min(max(cfg.timebase.scale, tables.TDIV_MIN), tables.TDIV_MAX)
    cfg.trigger.holdoff = max(cfg.trigger.holdoff, 60e-9)
    return cfg


class U2702A(ScopeBase):
    """Real instrument over USBTMC."""

    def __init__(self, serial: str | None = None, timeout_ms: int = 2000):
        super().__init__()
        self._want_serial = serial
        self._timeout_ms = timeout_ms
        self.tmc = None
        self._applied: ScopeConfig | None = None

    # -- lifecycle --

    def connect(self, progress: Callable[[str], None] | None = None) -> None:
        from ..transport.modeswitch import open_usbtmc_device
        from ..transport.usbtmc import UsbtmcDevice

        dev = open_usbtmc_device(self._want_serial, progress=progress)
        self.tmc = UsbtmcDevice(dev, timeout_ms=self._timeout_ms)
        self.tmc.clear()
        self.idn = self.tmc.query("*IDN?")
        parts = [p.strip() for p in self.idn.split(",")]
        self.model = parts[1] if len(parts) > 1 else "U2702A"
        self.serial = parts[2] if len(parts) > 2 else ""
        self.tmc.write("*CLS")
        self._applied = None
        if progress:
            progress(f"Connected: {self.idn}")

    def close(self) -> None:
        if self.tmc is not None:
            try:
                self.tmc.close()
            finally:
                self.tmc = None

    @property
    def connected(self) -> bool:
        return self.tmc is not None

    # -- low level --

    def _write(self, cmd: str) -> None:
        log.debug(">> %s", cmd)
        self.tmc.write(cmd)

    def _opc(self) -> None:
        self.tmc.query("*OPC?", timeout_ms=OPC_TIMEOUT_MS)

    def _query_float(self, cmd: str) -> float | None:
        from ..transport.usbtmc import UsbtmcTimeout

        try:
            return float(self.tmc.query(cmd, timeout_ms=1000).split(",")[0])
        except (UsbtmcTimeout, ValueError):
            self.tmc.clear()
            return None

    # -- configuration --

    def apply(self, cfg: ScopeConfig, full: bool = False) -> ScopeConfig:
        cfg = _clamp_config(cfg)
        cmds = config_commands(None if (full or self._applied is None) else self._applied, cfg)
        for c in cmds:
            self._write(c)
            self._opc()
        if cmds:
            cfg = self._read_back(cfg, cmds)
        self._applied = cfg.copy()
        self.config = cfg.copy()
        return cfg

    def _read_back(self, cfg: ScopeConfig, cmds: list[str]) -> ScopeConfig:
        """Query values the instrument may have coerced; convert back to probe-tip."""
        cfg = cfg.copy()
        touched = " ".join(cmds)
        for n in (1, 2):
            ch = cfg.ch(n)
            if f"CHANNEL{n}:SCALE" in touched:
                v = self._query_float(f"CHANNEL{n}:SCALE?")
                if v:
                    ch.scale = v * ch.probe
            if f"CHANNEL{n}:OFFSET" in touched:
                v = self._query_float(f"CHANNEL{n}:OFFSET?")
                if v is not None:
                    ch.offset = v * ch.probe
        if "TIM:SCAL" in touched:
            v = self._query_float("TIM:SCAL?")
            if v:
                cfg.timebase.scale = v
        if "TIMEBASE:POS" in touched:
            v = self._query_float("TIMEBASE:POS?")
            if v is not None:
                cfg.timebase.position = v
        if "TRIGGER:EDGE:LEVEL" in touched and cfg.trigger.source != SRC_EXT:
            v = self._query_float("TRIGGER:EDGE:LEVEL?")
            if v is not None:
                cfg.trigger.level = v * cfg.trigger_probe()
        return cfg

    # -- acquisition --

    def run(self) -> None:
        self._write(":RUN")

    def stop(self) -> None:
        self._write(":STOP")

    def single(self) -> None:
        self._write(":SINGLE")

    def fetch(self):
        payload = self.tmc.query_block("WAV:DATA?", max_size=WAV_MAX_SIZE, timeout_ms=3000)
        try:
            return build_frame(payload, self.config, time.time())
        except NotReady:
            return None
