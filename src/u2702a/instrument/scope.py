"""High-level U2702A driver (real hardware) and the common scope interface.

The firmware speaks a small, undocumented SCPI dialect (see docs/PROTOCOL.md).
There is no waveform preamble, so the driver keeps the full configuration
locally and converts raw codes itself.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import numpy as np

from . import tables
from .model import (
    SLOPE_RISING,
    SRC_CH1,
    SRC_CH2,
    SRC_EXT,
    DeepRecord,
    ScopeConfig,
)
from .waveform import (
    CODE_CENTER,
    CODES_PER_DIV,
    STATUS_AUTO_BIT,
    NotReady,
    align_deep_to_display,
    build_frame,
    find_crossing_near,
)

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
    def connect(self, progress: Callable[[str], None] | None = None, cancel=None) -> None: ...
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

    def fetch_deep(self, channels=None, progress=None):
        """Download the deep acquisition memory (scope must be stopped). Returns a DeepRecord."""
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
    if full or tr.coupling != otr.coupling:
        cmds.append(f"TRIGGER:EDGE:COUPLING {tr.coupling}")
    if full or tr.noise_reject != otr.noise_reject:
        cmds.append(f"TRIGGER:NREJECT {1 if tr.noise_reject else 0}")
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
        self._last_cmd = "stop"
        # configuration in effect for the data currently in acquisition memory
        self._acq_config = self.config.copy()

    # -- lifecycle --

    def connect(self, progress: Callable[[str], None] | None = None, cancel=None) -> None:
        from ..transport.modeswitch import open_usbtmc_device
        from ..transport.usbtmc import UsbtmcDevice

        dev = open_usbtmc_device(self._want_serial, progress=progress, cancel=cancel)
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

    def invalidate(self) -> None:
        """Forget what the instrument is known to have (after a failed apply)."""
        self._applied = None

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
        if self._last_cmd == "run":
            self._acq_config = cfg.copy()
        return cfg

    def _read_back(self, cfg: ScopeConfig, cmds: list[str]) -> ScopeConfig:
        """Query values the instrument may have coerced; convert back to probe-tip."""
        cfg = cfg.copy()
        touched = " ".join(cmds)
        src = {SRC_CH1: 1, SRC_CH2: 2}.get(cfg.trigger.source)
        for n in (1, 2):
            ch = cfg.ch(n)
            scale_touched = f"CHANNEL{n}:SCALE" in touched
            if scale_touched:
                v = self._query_float(f"CHANNEL{n}:SCALE?")
                if v:
                    ch.scale = v * ch.probe
            # the offset range depends on V/div: re-read it whenever either changed
            if f"CHANNEL{n}:OFFSET" in touched or scale_touched:
                if n == src:
                    touched += " TRIGGER:EDGE:LEVEL"  # level limits follow the source range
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
        self._last_cmd = "run"
        self._acq_config = self.config.copy()

    def stop(self) -> None:
        self._write(":STOP")
        self._last_cmd = "stop"

    def single(self) -> None:
        self._write(":SINGLE")
        self._last_cmd = "single"
        self._acq_config = self.config.copy()

    def fetch_deep(self, channels=None, progress=None) -> DeepRecord:
        """Download the deep memory with ``:WAVEFORM:RECALL? CHANn,16M|32M``.

        16 Mi samples after :STOP, 32 Mi after :SINGLE (the instrument ignores
        other sizes). The record is continuous at ``tables.deep_sample_rate``
        with the trigger near its centre (shifted by the trigger delay; the exact
        position is recovered from the display record and the trigger edge). The
        transfer runs at ~3.5 MB/s, i.e. ~5 s (16M) / ~10 s (32M) per channel.
        """
        from ..transport.usbtmc import parse_ieee_block

        single = self._last_cmd == "single"
        n_expect = tables.DEEP_POINTS_SINGLE if single else tables.DEEP_POINTS_STOP
        size = "32M" if single else "16M"
        if not single:
            # the scope may still be filling its memory right after :STOP
            t_end = time.monotonic() + 30
            while self.tmc.query(":WAVEFORM:TRIGGER?").strip() == "1" and time.monotonic() < t_end:
                time.sleep(0.05)
        # use the settings the data was acquired with (settings may have been
        # changed while stopped; the memory still holds the old acquisition)
        cfg = self._acq_config.copy()
        chans = [n for n in (channels or cfg.enabled_channels()) if cfg.ch(n).enabled] or cfg.enabled_channels() or [1]
        trim = tables.DEEP_TRIM
        # The display record of the same acquisition is our time reference
        # (the deep record's trigger is near, but not always at, its centre).
        display = self._last_display_record(cfg)
        raw: dict[int, np.ndarray] = {}
        status = 0
        for k, n in enumerate(chans):
            self._write(f":WAVEFORM:RECALL? CHAN{n},{size}")
            cb = None
            if progress:
                cb = lambda got, tot, k=k: progress(k * n_expect + got, len(chans) * n_expect)
            data = self.tmc.read_raw(max_size=n_expect + 64, timeout_ms=120_000, progress=cb)
            payload = parse_ieee_block(data)
            n_total = len(payload) - 2
            if n_total < 4 * trim:
                raise ScopeError(f"short deep-memory record ({len(payload)} bytes)")
            status = payload[0] | payload[1] << 8
            raw[n] = np.frombuffer(payload, dtype=np.uint8, count=n_total, offset=2)[trim:-trim].copy()
        fs = tables.deep_sample_rate(cfg.timebase.scale, n_total)
        t0 = (trim - n_total / 2) / fs + cfg.timebase.position
        idx, aligned = locate_deep_trigger(raw, cfg, fs, -t0 * fs, display, status)
        if idx is not None:
            t0 = -idx / fs
        else:
            log.info("deep memory: trigger position not refined (using the nominal centre)")
        return DeepRecord(
            raw=raw,
            scale={n: cfg.ch(n).scale for n in chans},
            offset={n: cfg.ch(n).offset for n in chans},
            sample_rate=fs,
            t0=t0,
            config=cfg,
            timestamp=time.time(),
            single=single,
            status=status,
            trigger_aligned=aligned,
        )

    def _last_display_record(self, cfg: ScopeConfig):
        """The display record of the last acquisition (WAV:DATA? while stopped)."""
        for _ in range(20):
            try:
                payload = self.tmc.query_block("WAV:DATA?", max_size=WAV_MAX_SIZE, timeout_ms=2000)
            except Exception:  # noqa: BLE001
                self.tmc.clear()
                return None
            if len(payload) > 2:
                try:
                    return build_frame(payload, cfg)
                except ValueError:
                    return None
            time.sleep(0.02)
        return None

    def fetch(self):
        payload = self.tmc.query_block("WAV:DATA?", max_size=WAV_MAX_SIZE, timeout_ms=3000)
        try:
            return build_frame(payload, self.config, time.time())
        except NotReady:
            return None


def locate_deep_trigger(raw: dict, cfg: ScopeConfig, fs: float, expected: float, display, status: int):
    """Best estimate of the deep-record index of the trigger point.

    1. coarse: match the display record of the same acquisition (only when the
       deep record is oversampled relative to it and the match is unambiguous);
    2. fine: snap to the trigger-level crossing of the trigger-source channel
       near the coarse estimate, or else right at the nominal centre.
    Returns ``(index, True)`` when the position is confirmed, else ``(None, False)``
    (caller keeps the nominal centre).
    """
    src = {SRC_CH1: 1, SRC_CH2: 2}.get(cfg.trigger.source)
    coarse, factor = None, 0.0
    if display is not None:
        n = src if src in raw and src in display.raw else next((c for c in raw if c in display.raw), None)
        if n is not None and display.sample_interval > 0:
            factor = fs * display.sample_interval
            n_en = max(1, len(cfg.enabled_channels()))
            disp_ti = tables.trigger_index(cfg.timebase.scale, n_en) - cfg.timebase.position / display.sample_interval
            coarse = align_deep_to_display(raw[n], display.raw[n], factor, disp_ti, expected)
    can_snap = src in raw and not status & STATUS_AUTO_BIT
    if not can_snap:
        # EXT trigger / source not downloaded / auto-triggered: trust an unambiguous match only
        return (coarse, True) if coarse is not None else (None, False)
    ch = cfg.ch(src)
    level_code = (cfg.trigger.level - ch.offset) / ch.scale * CODES_PER_DIV + CODE_CENTER
    rising = cfg.trigger.slope == SLOPE_RISING
    if coarse is not None:
        x = find_crossing_near(raw[src], coarse, max(2.5 * factor, 16), level_code, rising)
        if x is not None:
            return x, True
    x = find_crossing_near(raw[src], expected, 16, level_code, rising)
    if x is not None:
        return x, True
    return None, False
