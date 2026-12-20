"""Saving and loading: CSV / NPZ snapshots, config presets, multi-frame recording.

Pure numpy + stdlib, no Qt. Voltages are at the probe tip (see ``instrument.model``).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

import numpy as np

from . import __version__
from .instrument import waveform
from .instrument.model import (COUPLINGS, SLOPES, SWEEPS, TRIG_COUPLINGS, TRIGGER_SOURCES,
                              DeepRecord, Frame, ScopeConfig)

SOFTWARE = f"u2702a-scope {__version__}"
PRESET_FORMAT = "u2702a-preset"
PRESET_VERSION = 1

_TIME_FMT = "%.9g"
_VOLT_FMT = "%.6g"


# --- helpers ------------------------------------------------------------------


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _json_default(o: Any) -> Any:
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, Path):
        return str(o)
    raise TypeError(f"not JSON serialisable: {type(o).__name__}")


def _dumps(obj: Any, **kw: Any) -> str:
    return json.dumps(obj, default=_json_default, **kw)


def _write_header(fh: IO[str], meta: dict[str, Any]) -> None:
    """One ``# key: value`` line per top-level key; non-strings as compact JSON."""
    for key, value in meta.items():
        if isinstance(value, str):
            text = " ".join(value.split())  # collapse newlines / runs of blanks
        else:
            text = _dumps(value, separators=(",", ":"))
        fh.write(f"# {key}: {text}\n")


def _open_text(path: str | Path) -> IO[str]:
    return open(path, "w", encoding="utf-8", newline="\n")


def _savez(path: str | Path, **arrays: np.ndarray) -> None:
    # Pass a file object so numpy does not append ".npz" to the given name.
    with open(path, "wb") as fh:
        np.savez_compressed(fh, **arrays)


def _ch_cols(channels: list[int]) -> list[str]:
    return [f"ch{n}_V" for n in channels]


# --- frame snapshots ----------------------------------------------------------


def frame_metadata(frame: Frame, idn: str = "", extra: dict | None = None) -> dict:
    """JSON-serialisable description of ``frame`` (acquisition settings, config)."""
    meta: dict[str, Any] = {
        "software": SOFTWARE,
        "idn": idn,
        "timestamp": _iso_utc(frame.timestamp),
        "channels": [int(n) for n in frame.channels],
        "sample_interval": float(frame.sample_interval),
        "real_sample_rate": float(frame.real_sample_rate),
        "interpolated": bool(frame.interpolated),
        "status": int(frame.status),
        "auto_triggered": bool(frame.auto_triggered),
        "points": int(len(frame.t)),
        "config": frame.config.to_dict(),
    }
    if extra:
        meta.update(extra)
    return meta


def save_csv(path: str | Path, frame: Frame, idn: str = "") -> None:
    """Snapshot as CSV: ``# key: value`` header, ``time_s,ch1_V,...`` columns, rows."""
    channels = [n for n in frame.channels if n in frame.volts]
    if not channels:
        raise ValueError("frame contains no channel data")
    data = np.column_stack([np.asarray(frame.t, dtype=np.float64)] + [frame.volts[n] for n in channels])
    with _open_text(path) as fh:
        _write_header(fh, frame_metadata(frame, idn))
        fh.write(",".join(["time_s", *_ch_cols(channels)]) + "\n")
        np.savetxt(fh, data, fmt=[_TIME_FMT] + [_VOLT_FMT] * len(channels), delimiter=",")


def save_npz(path: str | Path, frame: Frame, idn: str = "") -> None:
    """Snapshot as compressed NPZ: ``t``, ``ch{n}`` (V), ``raw_ch{n}`` (codes), ``metadata``."""
    arrays: dict[str, np.ndarray] = {"t": np.asarray(frame.t, dtype=np.float64)}
    for n in frame.channels:
        arrays[f"ch{n}"] = np.asarray(frame.volts[n], dtype=np.float64)
        if n in frame.raw:
            arrays[f"raw_ch{n}"] = np.asarray(frame.raw[n], dtype=np.uint8)
    meta = frame_metadata(frame, idn, extra={"kind": "snapshot"})
    arrays["metadata"] = np.array(_dumps(meta))
    _savez(path, **arrays)


def load_npz(path: str | Path) -> tuple[dict[str, np.ndarray], dict]:
    """Load a snapshot or recording NPZ -> (arrays without ``metadata``, metadata dict)."""
    with np.load(path, allow_pickle=False) as z:
        arrays = {k: z[k] for k in z.files if k != "metadata"}
        meta = json.loads(str(z["metadata"][()])) if "metadata" in z.files else {}
    return arrays, meta


# --- presets ------------------------------------------------------------------


def save_preset(path: str | Path, cfg: ScopeConfig) -> None:
    doc = {"format": PRESET_FORMAT, "version": PRESET_VERSION, "config": cfg.to_dict()}
    Path(path).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _is_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _check_config(cfg: ScopeConfig) -> None:
    for i, ch in enumerate(cfg.channels, 1):
        if not (_is_number(ch.scale) and _is_number(ch.offset) and _is_number(ch.probe)):
            raise ValueError(f"channel {i}: scale/offset/probe must be numbers")
        if not (ch.scale > 0 and ch.probe > 0):
            raise ValueError(f"channel {i}: scale and probe must be positive")
        if ch.coupling not in COUPLINGS:
            raise ValueError(f"channel {i}: invalid coupling {ch.coupling!r}")
    tb = cfg.timebase
    if not (_is_number(tb.scale) and _is_number(tb.position)) or not tb.scale > 0:
        raise ValueError("timebase: scale must be a positive number, position a number")
    tr = cfg.trigger
    for name, value, allowed in (("source", tr.source, TRIGGER_SOURCES), ("slope", tr.slope, SLOPES),
                                 ("sweep", tr.sweep, SWEEPS), ("coupling", tr.coupling, TRIG_COUPLINGS)):
        if value not in allowed:
            raise ValueError(f"trigger: invalid {name} {value!r}")
    if not (_is_number(tr.level) and _is_number(tr.holdoff)):
        raise ValueError("trigger: level/holdoff must be numbers")


def load_preset(path: str | Path) -> ScopeConfig:
    """Load a preset (wrapper format or a bare ``ScopeConfig`` dict). Raises ValueError."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except UnicodeDecodeError as e:  # json.JSONDecodeError is already a ValueError
        raise ValueError(f"not a preset file: {e}") from e
    if not isinstance(doc, dict):
        raise ValueError("not a preset file: top level must be a JSON object")
    if "format" in doc:
        if doc["format"] != PRESET_FORMAT:
            raise ValueError(f"unsupported preset format {doc['format']!r}")
        doc = doc.get("config")
        if not isinstance(doc, dict):
            raise ValueError("preset has no 'config' object")
    if not any(k in doc for k in ("channels", "timebase", "trigger")):
        raise ValueError("not a preset file: no channels/timebase/trigger settings found")
    try:
        cfg = ScopeConfig.from_dict(doc)
    except (TypeError, AttributeError, KeyError) as e:
        raise ValueError(f"invalid preset contents: {e}") from e
    _check_config(cfg)
    return cfg


# --- multi-frame recording ----------------------------------------------------


class FrameRecorder:
    """Accumulates consecutive frames in memory for multi-frame recording.

    Raw 8-bit codes are kept per channel together with the per-frame scale and
    offset (probe-tip volts); volts are reconstructed on demand. The first frame
    fixes channel set, point count and timebase; later frames must match.
    """

    def __init__(self, max_frames: int | None = None, max_seconds: float | None = None) -> None:
        self.max_frames = max_frames
        self.max_seconds = max_seconds
        self.clear()

    # -- state --

    def clear(self) -> None:
        self._channels: list[int] = []
        self._points = 0
        self._timebase: tuple[float, float] | None = None
        self._first: Frame | None = None
        self._time_limit_hit = False
        self._raw: dict[int, list[np.ndarray]] = {}
        self._scale: dict[int, list[float]] = {}
        self._offset: dict[int, list[float]] = {}
        self._timestamps: list[float] = []
        self._status: list[int] = []
        self._auto: list[bool] = []

    @property
    def count(self) -> int:
        return len(self._timestamps)

    @property
    def duration(self) -> float:
        """Last minus first timestamp in seconds (0 with fewer than 2 frames)."""
        return self._timestamps[-1] - self._timestamps[0] if self.count >= 2 else 0.0

    @property
    def is_full(self) -> bool:
        """True once ``max_frames`` is reached or a frame was refused for ``max_seconds``."""
        if self.max_frames is not None and self.count >= self.max_frames:
            return True
        return self._time_limit_hit

    @property
    def channels(self) -> list[int]:
        return list(self._channels)

    # -- accumulation --

    def add(self, frame: Frame) -> bool:
        """Store ``frame``; False (not stored) if a limit is already reached.

        Raises ValueError if channel set, point count or timebase differ from
        the first frame.
        """
        if self.is_full:
            return False
        if self.count and self.max_seconds is not None:
            if frame.timestamp - self._timestamps[0] > self.max_seconds:
                self._time_limit_hit = True
                return False

        channels = sorted(frame.volts)
        points = len(frame.t)
        tb = frame.config.timebase
        timebase = (tb.scale, tb.position)
        if not channels:
            raise ValueError("frame contains no channel data")
        missing = [n for n in channels if n not in frame.raw]
        if missing:
            raise ValueError(f"frame has no raw codes for channel(s) {missing}")
        if any(len(frame.raw[n]) != points for n in channels):
            raise ValueError("raw code count does not match the number of time points")

        if self.count == 0:
            self._channels, self._points, self._timebase = channels, points, timebase
            self._first = frame
            self._raw = {n: [] for n in channels}
            self._scale = {n: [] for n in channels}
            self._offset = {n: [] for n in channels}
        else:
            if channels != self._channels:
                raise ValueError(f"channel set changed during recording: {channels} != {self._channels}")
            if points != self._points:
                raise ValueError(f"point count changed during recording: {points} != {self._points}")
            if timebase != self._timebase:
                raise ValueError(f"timebase changed during recording: {timebase} != {self._timebase}")

        for n in channels:
            self._raw[n].append(np.array(frame.raw[n], dtype=np.uint8))  # copy
            ch = frame.config.ch(n)
            self._scale[n].append(float(ch.scale))
            self._offset[n].append(float(ch.offset))
        self._timestamps.append(float(frame.timestamp))
        self._status.append(int(frame.status))
        self._auto.append(bool(frame.auto_triggered))
        return True

    # -- access --

    def _require_data(self) -> Frame:
        if self._first is None or self.count == 0:
            raise ValueError("nothing recorded: the recorder is empty")
        return self._first

    def _codes(self, n: int) -> np.ndarray:
        self._require_data()
        if n not in self._raw:
            raise ValueError(f"channel {n} was not recorded (recorded: {self._channels})")
        return np.stack(self._raw[n])

    def _volts_from(self, codes: np.ndarray, n: int, lo: int = 0, hi: int | None = None) -> np.ndarray:
        scale = np.asarray(self._scale[n][lo:hi])[:, None]
        offset = np.asarray(self._offset[n][lo:hi])[:, None]
        return waveform.codes_to_volts(codes, scale, offset)

    def volts(self, n: int) -> np.ndarray:
        """``(count, points)`` float32 volts of channel ``n`` (probe tip)."""
        codes = self._codes(n)
        out = np.empty(codes.shape, dtype=np.float32)
        step = 256  # bound the float64 temporaries
        for lo in range(0, codes.shape[0], step):
            hi = lo + step
            out[lo:hi] = self._volts_from(codes[lo:hi], n, lo, hi)
        return out

    def metadata(self, idn: str = "") -> dict:
        first = self._require_data()
        return {
            "software": SOFTWARE,
            "idn": idn,
            "kind": "recording",
            "start": _iso_utc(self._timestamps[0]),
            "frames": self.count,
            "duration": self.duration,
            "channels": list(self._channels),
            "sample_interval": float(first.sample_interval),
            "real_sample_rate": float(first.real_sample_rate),
            "interpolated": bool(first.interpolated),
            "points": self._points,
            "config": first.config.to_dict(),
        }

    # -- saving --

    def save_npz(self, path: str | Path, idn: str = "") -> None:
        first = self._require_data()
        arrays: dict[str, np.ndarray] = {
            "t": np.asarray(first.t, dtype=np.float64),
            "timestamps": np.asarray(self._timestamps, dtype=np.float64),
            "status": np.asarray(self._status, dtype=np.uint16),
            "auto_triggered": np.asarray(self._auto, dtype=bool),
        }
        for n in self._channels:
            codes = self._codes(n)
            arrays[f"raw_ch{n}"] = codes
            arrays[f"ch{n}"] = self.volts(n)
            arrays[f"scale_ch{n}"] = np.asarray(self._scale[n], dtype=np.float64)
            arrays[f"offset_ch{n}"] = np.asarray(self._offset[n], dtype=np.float64)
        arrays["metadata"] = np.array(_dumps(self.metadata(idn)))
        _savez(path, **arrays)

    def save_csv(self, path: str | Path, idn: str = "") -> None:
        """Long format: ``frame,timestamp,time_s,ch1_V[,ch2_V]``, one row per sample."""
        first = self._require_data()
        t = np.asarray(first.t, dtype=np.float64)
        fmt = ["%d", "%.6f", _TIME_FMT] + [_VOLT_FMT] * len(self._channels)
        codes = {n: self._codes(n) for n in self._channels}
        with _open_text(path) as fh:
            _write_header(fh, self.metadata(idn))
            fh.write(",".join(["frame", "timestamp", "time_s", *_ch_cols(self._channels)]) + "\n")
            for i in range(self.count):
                cols = [np.full(self._points, i), np.full(self._points, self._timestamps[i]), t]
                cols += [self._volts_from(codes[n][i : i + 1], n, i, i + 1)[0] for n in self._channels]
                np.savetxt(fh, np.column_stack(cols), fmt=fmt, delimiter=",")


# --- deep-memory records --------------------------------------------------------

_DEEP_HOW_TO_LOAD = (
    "Raw 8-bit codes per channel are stored as raw_ch{n} (uint8), with scale_ch{n} (V/div at the "
    "probe tip), offset_ch{n} (V at the probe tip, screen centre), sample_rate (Sa/s) and t0 (time of "
    "sample 0 relative to the trigger, s). Time of sample i: t = t0 + i / sample_rate  "
    "(numpy: t = t0 + numpy.arange(N) / sample_rate). Voltage at the probe tip: "
    "V = (raw - 128) * scale / 32 + offset  (cast raw to float first)."
)


def deep_metadata(rec: DeepRecord, idn: str = "") -> dict:
    """JSON-serialisable description of a deep-memory record (no sample data)."""
    channels = [int(n) for n in rec.channels]
    return {
        "software": SOFTWARE,
        "idn": idn,
        "timestamp": _iso_utc(rec.timestamp),
        "timestamp_unix": float(rec.timestamp),
        "kind": "deep",
        "channels": channels,
        "sample_rate": float(rec.sample_rate),
        "t0": float(rec.t0),
        "points": int(rec.n_points),
        "single": bool(rec.single),
        "status": int(rec.status),
        "trigger_aligned": bool(getattr(rec, "trigger_aligned", False)),
        "config": rec.config.to_dict(),
        "scale": {str(n): float(rec.scale[n]) for n in channels},
        "offset": {str(n): float(rec.offset[n]) for n in channels},
        "how_to_load": _DEEP_HOW_TO_LOAD,
    }


def save_deep_npz(path: str | Path, rec: DeepRecord, idn: str = "") -> None:
    """Deep record as an (uncompressed) NPZ: ``raw_ch{n}`` (uint8), ``scale_ch{n}``,
    ``offset_ch{n}`` (0-d floats), ``sample_rate``, ``t0`` and ``metadata`` (JSON).

    Not compressed: 16-32 Mi samples of noisy 8-bit data compress poorly and slowly.
    Readable with :func:`load_npz` as well as :func:`load_deep_npz`.
    """
    if not rec.raw:
        raise ValueError("deep record contains no channel data")
    arrays: dict[str, np.ndarray] = {}
    for n in rec.channels:
        arrays[f"raw_ch{n}"] = np.ascontiguousarray(rec.raw[n], dtype=np.uint8)
        arrays[f"scale_ch{n}"] = np.asarray(rec.scale[n], dtype=np.float64)
        arrays[f"offset_ch{n}"] = np.asarray(rec.offset[n], dtype=np.float64)
    arrays["sample_rate"] = np.asarray(rec.sample_rate, dtype=np.float64)
    arrays["t0"] = np.asarray(rec.t0, dtype=np.float64)
    arrays["metadata"] = np.array(_dumps(deep_metadata(rec, idn)))
    with open(path, "wb") as fh:  # file object: numpy must not append ".npz"
        np.savez(fh, **arrays)


def load_deep_npz(path: str | Path) -> DeepRecord:
    """Inverse of :func:`save_deep_npz`. Raises ValueError if ``path`` is not a deep record."""
    with np.load(path, allow_pickle=False) as z:
        files = set(z.files)
        channels = sorted(int(k[6:]) for k in files if k.startswith("raw_ch") and k[6:].isdigit())
        if not channels or "sample_rate" not in files or "t0" not in files:
            raise ValueError("not a deep-memory record file")
        meta = json.loads(str(z["metadata"][()])) if "metadata" in files else {}
        raw = {n: np.asarray(z[f"raw_ch{n}"], dtype=np.uint8) for n in channels}
        scale = {n: float(z[f"scale_ch{n}"]) for n in channels}
        offset = {n: float(z[f"offset_ch{n}"]) for n in channels}
        fs = float(z["sample_rate"])
        t0 = float(z["t0"])
    if len({len(a) for a in raw.values()}) != 1:
        raise ValueError("channels of the deep record have different lengths")
    ts = meta.get("timestamp_unix")
    if ts is None and meta.get("timestamp"):
        ts = datetime.fromisoformat(meta["timestamp"]).timestamp()
    return DeepRecord(
        raw=raw,
        scale=scale,
        offset=offset,
        sample_rate=fs,
        t0=t0,
        config=ScopeConfig.from_dict(meta.get("config") or {}),
        timestamp=float(ts or 0.0),
        single=bool(meta.get("single", False)),
        status=int(meta.get("status", 0)),
        trigger_aligned=bool(meta.get("trigger_aligned", False)),
    )


def save_deep_csv(path: str | Path, rec: DeepRecord, start: int, stop: int, idn: str = "") -> None:
    """Samples ``[start, stop)`` as CSV: ``# key: value`` header, ``time_s,ch1_V[,ch2_V]`` rows."""
    n_pts = rec.n_points
    start, stop = max(0, int(start)), min(n_pts, int(stop))
    if stop <= start:
        raise ValueError("empty sample range")
    channels = rec.channels
    meta = deep_metadata(rec, idn)
    meta.pop("how_to_load", None)
    meta.update(start_index=start, stop_index=stop, rows=stop - start)
    fmt = [_TIME_FMT] + [_VOLT_FMT] * len(channels)
    chunk = 262_144  # bound the temporaries (float64 time + float32 volts per chunk)
    with _open_text(path) as fh:
        _write_header(fh, meta)
        fh.write(",".join(["time_s", *_ch_cols(channels)]) + "\n")
        for lo in range(start, stop, chunk):
            hi = min(lo + chunk, stop)
            cols = [np.asarray(rec.time_of(np.arange(lo, hi)), dtype=np.float64)]
            cols += [rec.volts(n, lo, hi) for n in channels]
            np.savetxt(fh, np.column_stack(cols), fmt=fmt, delimiter=",")
