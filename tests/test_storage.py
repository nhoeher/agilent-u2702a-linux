"""Tests for u2702a.storage."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import numpy as np
import pytest

import u2702a
from u2702a import storage
from u2702a.instrument import waveform
from u2702a.instrument.model import Frame, ScopeConfig
from u2702a.storage import FrameRecorder, frame_metadata

N = waveform.HALF
IDN = "Agilent Technologies,U2702A,MY12345678,1.00"


def make_cfg(two: bool = True, tdiv: float = 1e-3) -> ScopeConfig:
    cfg = ScopeConfig()
    cfg.channels[1].enabled = two
    cfg.ch(1).scale = 0.5
    cfg.ch(1).offset = 0.1
    cfg.ch(2).scale = 2.0
    cfg.ch(2).offset = -0.5
    cfg.timebase.scale = tdiv
    cfg.timebase.position = 1e-4
    return cfg


def make_frame(
    cfg: ScopeConfig | None = None,
    ts: float = 1_700_000_000.25,
    phase: float = 0.0,
    status: int = 0,
) -> Frame:
    cfg = cfg or make_cfg()
    x = np.arange(N) / N
    v1 = 0.8 * np.sin(2 * np.pi * 5 * x + phase) + 0.1
    v2 = 3.0 * np.sin(2 * np.pi * 3 * x) - 0.5
    a = waveform.volts_to_codes(v1, cfg.ch(1).scale, cfg.ch(1).offset)
    b = waveform.volts_to_codes(v2, cfg.ch(2).scale, cfg.ch(2).offset)
    return waveform.build_frame(waveform.make_payload(status, a, b), cfg, timestamp=ts)


def read_csv(path):
    """-> (header dict-ish lines, column names, data array)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    head = [ln for ln in lines if ln.startswith("#")]
    cols = lines[len(head)].split(",")
    data = np.loadtxt(path, comments="#", delimiter=",", skiprows=len(head) + 1, ndmin=2)
    return head, cols, data


# --- frame_metadata -----------------------------------------------------------


def test_frame_metadata_is_json_and_complete():
    frame = make_frame(status=1)
    meta = frame_metadata(frame, IDN, extra={"note": "hello"})
    json.dumps(meta)  # must be serialisable
    assert meta["software"] == f"u2702a-scope {u2702a.__version__}"
    assert meta["idn"] == IDN
    assert datetime.fromisoformat(meta["timestamp"]) == datetime.fromtimestamp(frame.timestamp, tz=timezone.utc)
    assert meta["timestamp"].endswith("+00:00")
    assert meta["channels"] == [1, 2]
    assert meta["sample_interval"] == frame.sample_interval
    assert meta["real_sample_rate"] == frame.real_sample_rate
    assert meta["interpolated"] is frame.interpolated
    assert meta["status"] == 1 and meta["auto_triggered"] is True
    assert meta["points"] == N
    assert meta["config"] == frame.config.to_dict()
    assert meta["note"] == "hello"


# --- CSV ------------------------------------------------------------------------


def test_csv_round_trip(tmp_path):
    frame = make_frame()
    path = tmp_path / "snap.csv"
    storage.save_csv(path, frame, IDN)

    head, cols, data = read_csv(path)
    assert cols == ["time_s", "ch1_V", "ch2_V"]
    assert data.shape == (N, 3)
    np.testing.assert_allclose(data[:, 0], frame.t, rtol=1e-8, atol=1e-15)
    np.testing.assert_allclose(data[:, 1], frame.volts[1], rtol=1e-5, atol=1e-9)
    np.testing.assert_allclose(data[:, 2], frame.volts[2], rtol=1e-5, atol=1e-9)

    text = "\n".join(head)
    assert f"# idn: {IDN}" in head
    assert any(ln.startswith("# software: u2702a-scope") for ln in head)
    cfg_lines = [ln for ln in head if ln.startswith("# config: ")]
    assert len(cfg_lines) == 1  # config on a single line
    cfg = ScopeConfig.from_dict(json.loads(cfg_lines[0][len("# config: ") :]))
    assert cfg.to_dict() == frame.config.to_dict()
    assert "# points: 1256" in text


def test_csv_single_channel_columns(tmp_path):
    frame = make_frame(make_cfg(two=False))
    path = tmp_path / "one.csv"
    storage.save_csv(path, frame)
    _, cols, data = read_csv(path)
    assert cols == ["time_s", "ch1_V"]
    assert data.shape == (N, 2)


def test_csv_header_newlines_in_idn_do_not_break_format(tmp_path):
    path = tmp_path / "idn.csv"
    storage.save_csv(path, make_frame(), "line1\nline2")
    _, cols, data = read_csv(path)
    assert cols[0] == "time_s" and data.shape == (N, 3)


# --- NPZ snapshot --------------------------------------------------------------


def test_npz_snapshot_round_trip(tmp_path):
    frame = make_frame(status=1)
    path = tmp_path / "snap.npz"
    storage.save_npz(path, frame, IDN)
    assert path.exists()

    arrays, meta = storage.load_npz(path)
    assert "metadata" not in arrays
    assert set(arrays) == {"t", "ch1", "ch2", "raw_ch1", "raw_ch2"}
    assert arrays["t"].dtype == np.float64
    np.testing.assert_array_equal(arrays["t"], frame.t)
    for n in (1, 2):
        assert arrays[f"ch{n}"].dtype == np.float64
        assert arrays[f"raw_ch{n}"].dtype == np.uint8
        np.testing.assert_array_equal(arrays[f"ch{n}"], frame.volts[n])
        np.testing.assert_array_equal(arrays[f"raw_ch{n}"], frame.raw[n])
    assert meta["idn"] == IDN
    assert meta["points"] == N
    assert meta["channels"] == [1, 2]
    assert meta["auto_triggered"] is True
    assert meta["kind"] == "snapshot"
    assert ScopeConfig.from_dict(meta["config"]).to_dict() == frame.config.to_dict()


def test_npz_path_is_used_verbatim(tmp_path):
    path = tmp_path / "weird.name"
    storage.save_npz(path, make_frame())
    assert path.exists() and not (tmp_path / "weird.name.npz").exists()
    arrays, _ = storage.load_npz(path)
    assert "t" in arrays


# --- presets -------------------------------------------------------------------


def test_preset_round_trip_wrapper(tmp_path):
    cfg = make_cfg()
    cfg.trigger.level = 0.25
    cfg.ch(2).probe = 10.0
    path = tmp_path / "p.json"
    storage.save_preset(path, cfg)
    doc = json.loads(path.read_text())
    assert doc["format"] == "u2702a-preset" and doc["version"] == 1
    assert doc["config"] == cfg.to_dict()
    assert storage.load_preset(path).to_dict() == cfg.to_dict()


def test_preset_accepts_bare_config(tmp_path):
    cfg = make_cfg()
    path = tmp_path / "bare.json"
    path.write_text(cfg.to_json())
    assert storage.load_preset(path).to_dict() == cfg.to_dict()


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not json at all",
        "[1, 2, 3]",
        '"just a string"',
        "42",
        "{}",
        '{"hello": "world"}',
        '{"format": "something-else", "version": 1, "config": {}}',
        '{"format": "u2702a-preset", "version": 1}',
        '{"format": "u2702a-preset", "version": 1, "config": [1]}',
        '{"channels": "nope"}',
        '{"channels": [1, 2]}',
        '{"channels": [{"scale": "big"}]}',
        '{"channels": [{"scale": -1.0}]}',
        '{"timebase": {"scale": 0}}',
    ],
)
def test_load_preset_garbage_raises_value_error(tmp_path, content):
    path = tmp_path / "bad.json"
    path.write_text(content)
    with pytest.raises(ValueError):
        storage.load_preset(path)


def test_load_preset_binary_garbage(tmp_path):
    path = tmp_path / "bin.json"
    path.write_bytes(b"\xff\xfe\x00\x80garbage")
    with pytest.raises(ValueError):
        storage.load_preset(path)


# --- recorder ------------------------------------------------------------------


def fill(rec: FrameRecorder, n: int, dt: float = 0.1, t0: float = 1000.0, cfg=None) -> list[Frame]:
    frames = []
    for i in range(n):
        f = make_frame(cfg, ts=t0 + i * dt, phase=0.3 * i, status=i & 1)
        frames.append(f)
        if not rec.add(f):
            break
    return frames


def test_recorder_basic_state():
    rec = FrameRecorder()
    assert rec.count == 0 and rec.duration == 0.0 and not rec.is_full and rec.channels == []
    frames = fill(rec, 4, dt=0.5)
    assert rec.count == 4
    assert rec.duration == pytest.approx(1.5)
    assert rec.channels == [1, 2]
    assert not rec.is_full
    rec.clear()
    assert rec.count == 0 and rec.duration == 0.0 and rec.channels == []
    # usable again after clear, even with a different timebase / channel set
    other = make_frame(make_cfg(two=False, tdiv=2e-3))
    assert rec.add(other) is True
    assert rec.channels == [1]
    del frames


def test_recorder_duration_one_frame():
    rec = FrameRecorder()
    rec.add(make_frame())
    assert rec.duration == 0.0


def test_recorder_max_frames():
    rec = FrameRecorder(max_frames=3)
    frames = [make_frame(ts=10.0 + i) for i in range(5)]
    assert [rec.add(f) for f in frames] == [True, True, True, False, False]
    assert rec.count == 3
    assert rec.is_full


def test_recorder_max_seconds():
    rec = FrameRecorder(max_seconds=1.0)
    results = [rec.add(make_frame(ts=50.0 + dt)) for dt in (0.0, 0.4, 1.0, 1.2, 1.1)]
    # exactly max_seconds is still stored (strictly greater is refused)
    assert results == [True, True, True, False, False]
    assert rec.count == 3
    assert rec.duration == pytest.approx(1.0)
    assert rec.is_full


def test_recorder_mismatch_raises():
    rec = FrameRecorder()
    rec.add(make_frame())
    with pytest.raises(ValueError, match="timebase"):
        rec.add(make_frame(make_cfg(tdiv=2e-3)))
    cfg = make_cfg()
    cfg.timebase.position = 5e-4
    with pytest.raises(ValueError, match="timebase"):
        rec.add(make_frame(cfg))
    with pytest.raises(ValueError, match="channel"):
        rec.add(make_frame(make_cfg(two=False)))
    assert rec.count == 1  # rejected frames are not stored

    bad = make_frame()
    bad.t = bad.t[:100]
    with pytest.raises(ValueError):
        rec.add(bad)
    assert rec.count == 1
    # a matching frame is still accepted afterwards
    assert rec.add(make_frame(ts=1_700_000_001.0)) is True


def test_recorder_volts_reconstruction_matches_frames():
    rec = FrameRecorder()
    cfg = make_cfg()
    frames = []
    for i in range(5):
        # per-frame vertical settings may change while recording
        cfg = cfg.copy()
        cfg.ch(1).scale = (0.5, 1.0, 0.2, 0.5, 2.0)[i]
        cfg.ch(1).offset = 0.1 * i
        cfg.ch(2).offset = -0.5 + 0.25 * i
        f = make_frame(cfg, ts=100.0 + i, phase=0.2 * i)
        frames.append(f)
        assert rec.add(f)
    for n in (1, 2):
        v = rec.volts(n)
        assert v.shape == (5, N) and v.dtype == np.float32
        for i, f in enumerate(frames):
            np.testing.assert_allclose(v[i], f.volts[n], rtol=1e-6, atol=1e-6)


def test_recorder_volts_unknown_channel_and_empty():
    rec = FrameRecorder()
    with pytest.raises(ValueError, match="empty"):
        rec.volts(1)
    rec.add(make_frame(make_cfg(two=False)))
    with pytest.raises(ValueError, match="channel 2"):
        rec.volts(2)


def test_recorder_stores_copies_of_raw_codes():
    rec = FrameRecorder()
    f = make_frame()
    ref = f.raw[1].copy()
    rec.add(f)
    f.raw[1][:] = 0  # caller reuses its buffer
    np.testing.assert_array_equal(rec._raw[1][0], ref)


def test_recorder_save_npz_round_trip(tmp_path):
    rec = FrameRecorder()
    frames = fill(rec, 6, dt=0.25, t0=2000.0)
    path = tmp_path / "rec.npz"
    rec.save_npz(path, IDN)

    arrays, meta = storage.load_npz(path)
    assert "metadata" not in arrays
    assert arrays["t"].shape == (N,)
    np.testing.assert_array_equal(arrays["t"], frames[0].t)
    assert arrays["timestamps"].shape == (6,) and arrays["timestamps"].dtype == np.float64
    np.testing.assert_allclose(arrays["timestamps"], [2000.0 + 0.25 * i for i in range(6)])
    assert arrays["status"].shape == (6,) and arrays["status"].dtype == np.uint16
    assert arrays["status"].tolist() == [0, 1, 0, 1, 0, 1]
    assert arrays["auto_triggered"].dtype == bool
    assert arrays["auto_triggered"].tolist() == [False, True, False, True, False, True]
    for n in (1, 2):
        assert arrays[f"raw_ch{n}"].shape == (6, N) and arrays[f"raw_ch{n}"].dtype == np.uint8
        assert arrays[f"ch{n}"].shape == (6, N) and arrays[f"ch{n}"].dtype == np.float32
        assert arrays[f"scale_ch{n}"].shape == (6,)
        assert arrays[f"offset_ch{n}"].shape == (6,)
        for i, f in enumerate(frames):
            np.testing.assert_array_equal(arrays[f"raw_ch{n}"][i], f.raw[n])
        np.testing.assert_allclose(arrays[f"ch{n}"][3], frames[3].volts[n], rtol=1e-6, atol=1e-6)
    assert arrays["scale_ch1"][0] == 0.5 and arrays["offset_ch2"][0] == -0.5

    assert meta["kind"] == "recording"
    assert meta["idn"] == IDN
    assert meta["frames"] == 6
    assert meta["channels"] == [1, 2]
    assert meta["points"] == N
    assert meta["sample_interval"] == frames[0].sample_interval
    assert meta["start"] == datetime.fromtimestamp(2000.0, tz=timezone.utc).isoformat()
    assert meta["software"].startswith("u2702a-scope")
    assert ScopeConfig.from_dict(meta["config"]).to_dict() == frames[0].config.to_dict()


def test_recorder_save_csv(tmp_path):
    rec = FrameRecorder()
    frames = fill(rec, 3, dt=0.5, t0=3000.0)
    path = tmp_path / "rec.csv"
    rec.save_csv(path, IDN)

    head, cols, data = read_csv(path)
    assert cols == ["frame", "timestamp", "time_s", "ch1_V", "ch2_V"]
    assert data.shape == (3 * N, 5)
    assert f"# idn: {IDN}" in head
    assert "# frames: 3" in head
    assert any(ln.startswith("# config: {") for ln in head)
    assert data[:, 0].tolist() == [i for i in range(3) for _ in range(N)]
    np.testing.assert_allclose(data[:, 1], np.repeat([3000.0, 3000.5, 3001.0], N))
    np.testing.assert_allclose(data[:N, 2], frames[0].t, rtol=1e-8, atol=1e-15)
    np.testing.assert_allclose(data[N : 2 * N, 3], frames[1].volts[1], rtol=1e-5, atol=1e-9)
    np.testing.assert_allclose(data[2 * N :, 4], frames[2].volts[2], rtol=1e-5, atol=1e-9)


def test_recorder_save_csv_single_channel(tmp_path):
    rec = FrameRecorder()
    rec.add(make_frame(make_cfg(two=False)))
    path = tmp_path / "one.csv"
    rec.save_csv(path)
    _, cols, data = read_csv(path)
    assert cols == ["frame", "timestamp", "time_s", "ch1_V"]
    assert data.shape == (N, 4)


def test_recorder_save_empty_raises(tmp_path):
    rec = FrameRecorder()
    with pytest.raises(ValueError, match="empty"):
        rec.save_npz(tmp_path / "e.npz")
    with pytest.raises(ValueError, match="empty"):
        rec.save_csv(tmp_path / "e.csv")
    assert not (tmp_path / "e.npz").exists()
    assert not (tmp_path / "e.csv").exists()
