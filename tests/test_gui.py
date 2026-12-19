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
