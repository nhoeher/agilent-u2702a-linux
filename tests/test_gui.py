"""GUI smoke tests against the simulator (offscreen)."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings  # noqa: E402

from u2702a import acquisition as acq  # noqa: E402
from u2702a.gui import main_window as mw  # noqa: E402


@pytest.fixture
def win(qtbot, monkeypatch, tmp_path):
    QSettings.setPath(QSettings.NativeFormat, QSettings.UserScope, str(tmp_path))
    monkeypatch.setattr(mw, "QSettings", lambda *a: QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat))
    w = mw.MainWindow(simulate=True, theme_mode="dark")
    qtbot.addWidget(w)
    w.show()
    yield w
    w.close()


def test_frames_arrive_and_run_stop(win, qtbot):
    qtbot.waitUntil(lambda: win.worker.state == acq.RUNNING, timeout=3000)
    qtbot.waitUntil(lambda: win.latest is not None, timeout=3000)
    win._toggle_run()
    qtbot.waitUntil(lambda: win.worker.state == acq.STOPPED, timeout=3000)
    n = id(win.latest)
    win._single()
    qtbot.waitUntil(lambda: id(win.latest) != n and win.worker.state == acq.STOPPED, timeout=3000)


def test_config_roundtrip_through_worker(win, qtbot):
    qtbot.waitUntil(lambda: win.worker.state == acq.RUNNING, timeout=3000)
    win.h_panel.tdiv.set_value(2e-6)
    win.h_panel._on_tdiv(2e-6)
    win.ch_panels[2].enable.setChecked(True)
    qtbot.waitUntil(lambda: win.latest is not None and win.latest.config.timebase.scale == 2e-6
                    and win.latest.channels == [1, 2], timeout=3000)
    assert win.h_panel.rate.value() == pytest.approx(62.5e6)


def test_theme_cycle(win):
    modes = []
    for _ in range(3):
        win.cycle_theme()
        modes.append(win.theme_mode)
    assert sorted(modes) == ["dark", "light", "system"]


def test_save_snapshot_csv_and_png(win, qtbot, monkeypatch, tmp_path):
    qtbot.waitUntil(lambda: win.latest is not None, timeout=3000)
    for ext in ("csv", "npz", "png"):
        target = tmp_path / f"snap.{ext}"
        monkeypatch.setattr(mw.QFileDialog, "getSaveFileName", lambda *a, t=target: (str(t), ""))
        win.save_snapshot(ext)
        assert target.exists() and target.stat().st_size > 100


def test_recording(win, qtbot, monkeypatch, tmp_path):
    qtbot.waitUntil(lambda: win.worker.state == acq.RUNNING, timeout=3000)
    win._record_limit = ("5 frames", 5, None)
    target = tmp_path / "rec.npz"
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName", lambda *a: (str(target), ""))
    win.btn_record.setChecked(True)
    win._toggle_record()
    assert not win.h_panel.tdiv.isEnabled()  # timebase locked while recording
    qtbot.waitUntil(lambda: target.exists(), timeout=5000)
    from u2702a.storage import load_npz

    arrays, meta = load_npz(target)
    assert arrays["raw_ch1"].shape[0] == 5 and meta["kind"] == "recording"
    assert win.h_panel.tdiv.isEnabled()


def test_single_settles_on_final_record(qtbot):
    """After :SINGLE the real firmware sends two records, then repeats the last."""
    from u2702a.acquisition import AcquisitionWorker
    from u2702a.instrument.simulator import SimulatedScope

    class TwoRecordScope(SimulatedScope):
        def single(self):
            super().single()
            self._seq = []

        def fetch(self):
            if self._last_cmd != "single":
                return super().fetch()
            if len(self._seq) < 2:
                self._state = "run"
                self._last = 0
                f = super().fetch()
                self._state = "single"
                if f is not None:
                    self._seq.append(f)
                return f
            return self._seq[-1]  # repeated record

    w = AcquisitionWorker(lambda: TwoRecordScope(seed=1, fps=1000))
    got, states = [], []
    w.frameReady.connect(got.append)
    w.stateChanged.connect(states.append)
    w.start()
    try:
        w.cmd_connect(autorun=False)
        qtbot.waitUntil(lambda: w.state == acq.STOPPED, timeout=3000)
        states.clear()
        w.cmd_single()
        qtbot.waitUntil(lambda: states[-2:] == [acq.SINGLE, acq.STOPPED], timeout=3000)
        assert len(got) == 2 and got[-1].payload_id != got[0].payload_id
    finally:
        w.shutdown()


def test_deep_fetch_via_worker(qtbot):
    from u2702a.acquisition import AcquisitionWorker
    from u2702a.instrument.simulator import SimulatedScope

    w = AcquisitionWorker(lambda: SimulatedScope(seed=1))
    recs, progress = [], []
    w.deepReady.connect(recs.append)
    w.deepProgress.connect(lambda a, b: progress.append((a, b)))
    w.start()
    try:
        w.cmd_connect(autorun=False)
        qtbot.waitUntil(lambda: w.state == acq.STOPPED, timeout=3000)
        w.cmd_fetch_deep([1])
        qtbot.waitUntil(lambda: bool(recs), timeout=20000)
        r = recs[0]
        assert r.channels == [1] and r.sample_rate > 0 and r.n_points > 10**6
        assert progress and progress[-1][0] == progress[-1][1]
    finally:
        w.shutdown()


def test_shutdown_cancels_slow_deep_download(qtbot):
    """Closing during a long deep download must not leave a running QThread (crash)."""
    import time as _t

    from u2702a.acquisition import AcquisitionWorker
    from u2702a.instrument.simulator import SimulatedScope

    class SlowDeep(SimulatedScope):
        def fetch_deep(self, channels=None, progress=None):
            for i in range(200):  # ~20 s unless cancelled via the progress callback
                _t.sleep(0.1)
                progress(i, 200)

    w = AcquisitionWorker(lambda: SlowDeep(seed=1))
    failed = []
    w.deepFailed.connect(failed.append)
    w.start()
    w.cmd_connect(autorun=False)
    qtbot.waitUntil(lambda: w.state == acq.STOPPED, timeout=3000)
    w.cmd_fetch_deep()
    _t.sleep(0.3)
    t0 = _t.monotonic()
    assert w.shutdown()  # returns True once the thread has finished
    assert _t.monotonic() - t0 < 3 and not w.isRunning()


def test_config_requests_always_answered(qtbot):
    from u2702a.acquisition import AcquisitionWorker
    from u2702a.instrument.model import ScopeConfig
    from u2702a.instrument.simulator import SimulatedScope

    w = AcquisitionWorker(lambda: SimulatedScope(seed=1))
    seqs = []
    w.configApplied.connect(lambda cfg, seq: seqs.append(seq))
    w.start()
    try:
        cfg = ScopeConfig()
        w.cmd_apply(cfg, 1)  # disconnected: still answered
        w.cmd_apply(cfg, 2)
        qtbot.waitUntil(lambda: bool(seqs) and max(seqs) == 2, timeout=3000)
        w.cmd_connect(cfg, autorun=False)
        for k in range(3, 8):  # coalesced burst while connecting
            w.cmd_apply(cfg, k)
        qtbot.waitUntil(lambda: max(seqs) == 7, timeout=5000)
    finally:
        w.shutdown()


def test_wheel_does_not_change_timebase_while_recording(win, qtbot):
    from PySide6.QtCore import Qt as _Qt

    qtbot.waitUntil(lambda: win.worker.state == acq.RUNNING, timeout=3000)
    td = win.h_panel.tdiv.value()
    win.btn_record.setChecked(True)
    win._toggle_record()
    win._on_wheel(1, _Qt.NoModifier)
    assert win.h_panel.tdiv.value() == td
    win.recorder = None  # discard without the save dialog
    win._finish_recording()
