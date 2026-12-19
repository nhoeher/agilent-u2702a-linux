"""Deep-memory records: storage round trips and the DeepViewer window (offscreen)."""

from __future__ import annotations

import json
import os
import time

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from u2702a import storage  # noqa: E402
from u2702a.gui import deep_view, theme  # noqa: E402
from u2702a.gui.deep_view import DeepViewer, peak_decimate  # noqa: E402
from u2702a.instrument.model import DeepRecord, ScopeConfig  # noqa: E402

IDN = "Agilent Technologies,U2702A,MY12345678,1.00"
FS = 500e6
N = 1 << 22  # 4 Mi samples per channel


def make_record(n: int = N, two: bool = True, fs: float = FS) -> DeepRecord:
    """Synthetic record: CH1 1 kHz square (0..3.3 V), CH2 3 kHz sine; trigger at the centre."""
    cfg = ScopeConfig()
    cfg.channels[1].enabled = two
    cfg.ch(1).scale, cfg.ch(1).offset = 0.5, 1.65
    cfg.ch(2).scale, cfg.ch(2).offset = 1.0, 0.0
    cfg.timebase.scale = 20e-6
    cfg.timebase.position = 1e-5
    t0 = -n / 2 / fs
    t = t0 + np.arange(n) / fs
    v1 = np.where(np.mod(t, 1e-3) < 0.5e-3, 3.3, 0.0)
    raw = {1: np.clip(np.rint((v1 - 1.65) * 32 / 0.5 + 128), 0, 255).astype(np.uint8)}
    scale, offset = {1: 0.5}, {1: 1.65}
    if two:
        v2 = 2.0 * np.sin(2 * np.pi * 3e3 * t)
        raw[2] = np.clip(np.rint(v2 * 32 + 128), 0, 255).astype(np.uint8)
        scale[2], offset[2] = 1.0, 0.0
    return DeepRecord(
        raw=raw, scale=scale, offset=offset, sample_rate=fs, t0=t0, config=cfg,
        timestamp=1_700_000_000.25, single=True, status=0x0102,
    )


@pytest.fixture(scope="module")
def rec() -> DeepRecord:
    return make_record()


@pytest.fixture(params=["dark", "light"])
def th(request):
    t = theme.DARK if request.param == "dark" else theme.LIGHT
    theme.apply(QApplication.instance(), t)
    return t


def open_viewer(qtbot, record, th, **kw) -> DeepViewer:
    v = DeepViewer(record, th, IDN, **kw)
    qtbot.addWidget(v)
    v.show()
    qtbot.waitExposed(v)
    v.refresh()
    return v


# --- storage --------------------------------------------------------------------


def test_deep_metadata_is_json_and_complete(rec):
    meta = storage.deep_metadata(rec, IDN)
    json.dumps(meta)
    assert meta["kind"] == "deep" and meta["idn"] == IDN
    assert meta["channels"] == [1, 2] and meta["points"] == N
    assert meta["sample_rate"] == FS and meta["t0"] == rec.t0
    assert meta["single"] is True and meta["status"] == 0x0102
    assert meta["config"] == rec.config.to_dict()
    assert meta["scale"] == {"1": 0.5, "2": 1.0} and meta["offset"] == {"1": 1.65, "2": 0.0}
    assert meta["timestamp"].endswith("+00:00")
    assert "arange" in meta["how_to_load"] and "128" in meta["how_to_load"]


def test_npz_round_trip(rec, tmp_path):
    path = tmp_path / "deep.npz"  # note: not ".npz.npz"
    storage.save_deep_npz(path, rec, IDN)
    assert path.exists() and not (tmp_path / "deep.npz.npz").exists()
    back = storage.load_deep_npz(path)
    assert back.channels == rec.channels
    for n in rec.channels:
        assert back.raw[n].dtype == np.uint8
        np.testing.assert_array_equal(back.raw[n], rec.raw[n])
        assert back.scale[n] == rec.scale[n] and back.offset[n] == rec.offset[n]
    assert back.sample_rate == rec.sample_rate and back.t0 == rec.t0
    assert back.config == rec.config
    assert back.single is True and back.status == 0x0102
    assert back.timestamp == pytest.approx(rec.timestamp)
    np.testing.assert_array_equal(back.volts(2, 1000, 1100), rec.volts(2, 1000, 1100))


def test_load_npz_reads_deep_files_and_formula_holds(rec, tmp_path):
    path = tmp_path / "deep.npz"
    storage.save_deep_npz(path, rec, IDN)
    arrays, meta = storage.load_npz(path)
    assert meta["kind"] == "deep" and meta["idn"] == IDN
    assert arrays["raw_ch1"].shape == (N,) and arrays["raw_ch2"].dtype == np.uint8
    assert arrays["sample_rate"] == FS and arrays["t0"] == rec.t0
    # the recipe in "how_to_load" reproduces rec.volts / rec.time_of
    i = np.arange(2000, 2100)
    t = arrays["t0"] + i / arrays["sample_rate"]
    v = (arrays["raw_ch1"][i].astype(np.float64) - 128) * arrays["scale_ch1"] / 32 + arrays["offset_ch1"]
    np.testing.assert_allclose(t, rec.time_of(i), rtol=0, atol=1e-15)
    np.testing.assert_allclose(v, rec.volts(1, 2000, 2100), rtol=1e-6, atol=1e-6)


def test_load_deep_npz_rejects_other_files(tmp_path):
    p = tmp_path / "x.npz"
    np.savez(p, a=np.arange(3))
    with pytest.raises(ValueError):
        storage.load_deep_npz(p)


def test_csv_of_small_range(rec, tmp_path):
    path = tmp_path / "range.csv"
    start, stop = 12_345, 12_445
    storage.save_deep_csv(path, rec, start, stop, IDN)
    lines = path.read_text(encoding="utf-8").splitlines()
    head = [ln for ln in lines if ln.startswith("#")]
    assert any(ln.startswith("# kind: deep") for ln in head)
    assert any(ln.startswith(f"# start_index: {start}") for ln in head)
    assert lines[len(head)] == "time_s,ch1_V,ch2_V"
    data = np.loadtxt(path, comments="#", delimiter=",", skiprows=len(head) + 1, ndmin=2)
    assert data.shape == (stop - start, 3)
    np.testing.assert_allclose(data[:, 0], rec.time_of(np.arange(start, stop)), rtol=1e-8)
    for col, n in ((1, 1), (2, 2)):
        np.testing.assert_allclose(data[:, col], rec.volts(n, start, stop), rtol=1e-5, atol=1e-5)


def test_csv_single_channel_and_clamping(tmp_path):
    r1 = make_record(1 << 12, two=False)
    path = tmp_path / "one.csv"
    storage.save_deep_csv(path, r1, -50, 10**9)  # clamped to the record
    head = [ln for ln in path.read_text().splitlines() if ln.startswith("#")]
    data = np.loadtxt(path, comments="#", delimiter=",", skiprows=len(head) + 1, ndmin=2)
    assert data.shape == (1 << 12, 2)
    with pytest.raises(ValueError):
        storage.save_deep_csv(path, r1, 10, 10)


# --- decimation helper ----------------------------------------------------------


@pytest.mark.parametrize("n,i0,i1,bucket", [(1000, 0, 1000, 7), (1000, 123, 777, 50), (1003, 990, 1003, 4), (64, 5, 6, 3)])
def test_peak_decimate_matches_brute_force(n, i0, i1, bucket):
    codes = np.random.default_rng(0).integers(0, 256, n, dtype=np.uint8)
    centre, mn, mx = peak_decimate(codes, i0, i1, bucket)
    assert len(centre) == len(mn) == len(mx) > 0
    assert mn.dtype == np.uint8
    covered_lo = (i0 // bucket) * bucket
    covered_hi = min(n, -(-i1 // bucket) * bucket)
    assert covered_lo <= i0 and covered_hi >= min(i1, n)
    for c, lo, hi in zip(centre, mn, mx):
        a = int(c // bucket) * bucket  # buckets are aligned to multiples of `bucket`
        seg = codes[a : min(n, a + bucket)]
        assert lo == seg.min() and hi == seg.max()
    assert mn.min() == codes[covered_lo:covered_hi].min() and mx.max() == codes[covered_lo:covered_hi].max()


# --- viewer -----------------------------------------------------------------------


def test_title_and_layout(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    assert v.windowTitle() == "Deep memory — 4.19 Mpts @ 500 MSa/s"
    assert v.toolbar.objectName() == "MainToolbar"
    assert v.record() is rec
    assert v.width() >= 1000 and v.height() >= 600
    assert v.curves.keys() == {1, 2}
    assert v.view_range() == pytest.approx(v._extent())


def test_full_view_is_decimated(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    width = int(v.vb.width())
    assert v.decimated
    for n in rec.channels:
        x, y = v.curve_data(n)
        assert 2 * width * 0.5 < len(x) <= 4 * width
        assert len(x) == len(y) and len(x) % 2 == 0
        assert np.all(np.diff(x[::2]) >= 0)
        # a peak envelope never loses the extremes of the visible record
        full = rec.volts(n)
        assert y.min() == full.min() and y.max() == full.max()
    # voltage extent of the screen window of CH1 is shown (offset +- 4 V/div, padded)
    lo, hi = v.vb.viewRange()[1]
    assert lo <= -4.0 and hi >= 4.0  # CH2: 0 +- 4 V


def test_zoomed_in_shows_raw_samples(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    start = 1_234_567
    width = int(v.vb.width())
    n_vis = width // 3
    v.set_view_range(float(rec.time_of(start)), float(rec.time_of(start + n_vis)))
    v.refresh()
    assert not v.decimated
    for n in rec.channels:
        x, y = v.curve_data(n)
        idx = np.rint(rec.index_of(x)).astype(int)
        np.testing.assert_array_equal(np.diff(idx), 1)
        assert idx[0] <= start and idx[-1] >= start + n_vis
        np.testing.assert_array_equal(y.astype(np.float32), rec.volts(n)[idx])
    i0, i1 = v.visible_range()
    assert (i0, i1) == (start, start + n_vis + 1)


def test_throttled_update_follows_x_range(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    assert v.decimated
    n0 = len(v.curve_data(1)[0])
    v.set_view_range(float(rec.time_of(100)), float(rec.time_of(150)))
    qtbot.waitUntil(lambda: not v.decimated, timeout=2000)
    assert len(v.curve_data(1)[0]) < n0


def test_zoom_actions(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    lo, hi = v.view_range()
    v.zoom_in()
    z_lo, z_hi = v.view_range()
    assert (z_hi - z_lo) == pytest.approx((hi - lo) / 4, rel=1e-6)
    assert (z_lo + z_hi) / 2 == pytest.approx((lo + hi) / 2, abs=1e-9)
    v.zoom_out()
    assert (v.view_range()[1] - v.view_range()[0]) == pytest.approx(hi - lo, rel=1e-6)
    # zoom out beyond the record is limited to the record extent
    v.zoom_out()
    assert v.view_range() == pytest.approx((lo, hi))

    v.show_screen_window()
    tb = rec.config.timebase
    assert v.view_range() == pytest.approx((tb.position - 5 * tb.scale, tb.position + 5 * tb.scale), abs=1e-12)
    v.refresh()
    assert v.decimated  # 200 us * 500 MSa/s = 100k samples across ~1100 px
    v.fit_all()
    assert v.view_range() == pytest.approx(v._extent())

    # buttons trigger the same slots
    v.act_screen.trigger()
    assert v.view_range()[1] - v.view_range()[0] == pytest.approx(10 * tb.scale)
    v.act_fit.trigger()
    assert v.view_range() == pytest.approx(v._extent())
    v.act_zoom_in.trigger()
    assert v.view_range()[1] - v.view_range()[0] < (hi - lo) / 3
    v.act_zoom_out.trigger()


def _plot_area(v: DeepViewer):
    return v.plot.mapFromScene(v.vb.sceneBoundingRect()).boundingRect()


def test_wheel_zooms_x_only_around_the_cursor(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    vp = v.plot.viewport()
    r = _plot_area(v)
    pos = QPointF(r.left() + r.width() * 0.25, r.center().y())
    scene_pt = v.plot.mapToScene(pos.toPoint())
    t_before = v.vb.mapSceneToView(scene_pt).x()
    y_before = v.vb.viewRange()[1]
    w_before = v.view_range()[1] - v.view_range()[0]
    ev = QWheelEvent(pos, vp.mapToGlobal(pos), QPoint(0, 0), QPoint(0, 120), Qt.NoButton, Qt.NoModifier,
                     Qt.NoScrollPhase, False)
    QApplication.sendEvent(vp, ev)
    assert v.view_range()[1] - v.view_range()[0] < 0.8 * w_before
    assert v.vb.mapSceneToView(scene_pt).x() == pytest.approx(t_before, abs=1e-9)
    assert v.vb.viewRange()[1] == pytest.approx(y_before)


def test_left_drag_pans_x_only(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    v.zoom_in()
    before, y_before = v.view_range(), v.vb.viewRange()[1]
    vp = v.plot.viewport()
    r = _plot_area(v)
    p0 = QPoint(int(r.center().x()), int(r.center().y()))
    QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, p0)
    for dx in range(0, 130, 10):
        QTest.mouseMove(vp, p0 + QPoint(dx, 7))
    QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, p0 + QPoint(120, 7))
    after = v.view_range()
    assert after[0] < before[0] and after[1] < before[1]  # dragged right -> earlier times
    assert after[1] - after[0] == pytest.approx(before[1] - before[0], rel=1e-6)
    assert v.vb.viewRange()[1] == pytest.approx(y_before)


def test_double_click_and_shortcuts(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    v.activateWindow()
    qtbot.waitActive(v)  # shortcuts only fire in the active window
    v.plot.setFocus()
    qtbot.wait(50)
    full = v.view_range()
    QTest.keyClick(v.plot, Qt.Key_Plus)
    assert v.view_range()[1] - v.view_range()[0] == pytest.approx((full[1] - full[0]) / 4, rel=1e-6)
    QTest.keyClick(v.plot, Qt.Key_Minus)
    assert v.view_range()[1] - v.view_range()[0] == pytest.approx(full[1] - full[0], rel=1e-6)
    v.zoom_in()
    QTest.keyClick(v.plot, Qt.Key_Home)
    assert v.view_range() == pytest.approx(full)
    v.zoom_in()
    r = _plot_area(v)
    vp, p = v.plot.viewport(), QPoint(int(r.center().x()), int(r.center().y()))
    QTest.mouseMove(vp, p)
    QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, p)  # press, release, double-click, release
    QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, p)
    QTest.mouseDClick(vp, Qt.LeftButton, Qt.NoModifier, p)
    QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, p)
    assert v.view_range() == pytest.approx(full)


def test_zoom_is_limited_to_ten_samples(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    for _ in range(20):
        v.zoom_in()
    lo, hi = v.view_range()
    assert hi - lo == pytest.approx(10 / FS, rel=1e-6)
    assert v.view_range()[0] >= v._extent()[0] and v.view_range()[1] <= v._extent()[1]
    v.refresh()
    assert not v.decimated
    assert len(v.curve_data(1)[0]) <= 10 + 4


def test_y_range_and_y_auto(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    fixed = v.vb.viewRange()[1]
    assert fixed[0] == pytest.approx(v._y_fixed[0]) and fixed[1] == pytest.approx(v._y_fixed[1])
    assert v.vb.mouseEnabled() == [True, False]
    v.act_yauto.setChecked(True)
    v.set_view_range(float(rec.time_of(1000)), float(rec.time_of(1000 + 3000)))
    v.refresh()
    ys = np.concatenate([v.curve_data(n)[1] for n in rec.channels])
    lo, hi = v.vb.viewRange()[1]
    assert lo < ys.min() and hi > ys.max() and (hi - lo) < 0.8 * (fixed[1] - fixed[0])
    v.act_yauto.setChecked(False)
    assert v.vb.viewRange()[1] == pytest.approx(fixed)


def test_set_theme_recolours_live(qtbot, rec):
    theme.apply(QApplication.instance(), theme.DARK)
    v = open_viewer(qtbot, rec, theme.DARK)
    assert v.curves[1].opts["pen"].color().name().lower() == theme.DARK.ch1.lower()
    assert v.plot.backgroundBrush().color().name().lower() == theme.DARK.plot_bg.lower()
    dark_icon = v.act_screen.icon().pixmap(18, 18).toImage().pixelColor(9, 9).name()
    theme.apply(QApplication.instance(), theme.LIGHT)
    v.set_theme(theme.LIGHT)
    assert v.theme() is theme.LIGHT
    for n in rec.channels:
        assert v.curves[n].opts["pen"].color().name().lower() == theme.LIGHT.ch(n).lower()
    assert v.plot.backgroundBrush().color().name().lower() == theme.LIGHT.plot_bg.lower()
    assert v.trigger_line.pen.color().name().lower() == theme.LIGHT.trigger.lower()
    assert theme.LIGHT.ch1.lower() in v.pill_channels.text().lower()
    assert not v.act_screen.icon().isNull()
    v.grab()  # renders without error after the switch
    assert dark_icon is not None


def test_hover_readout(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    v.set_view_range(float(rec.time_of(2000)), float(rec.time_of(2200)))
    v.refresh()
    t = float(rec.time_of(2100))
    v._on_mouse_moved(v.vb.mapViewToScene(QPointF(t, 0.7)))
    assert v.hover_line.isVisible() and v.hover_line.value() == pytest.approx(t)
    text = v.lbl_readout.text()
    assert "CH1" in text and "CH2" in text and "#2,100" in text
    assert deep_view.eng(float(rec.volts(1, 2100, 2101)[0]), "V", 3).replace(" ", " ") in text
    v._set_hover(None, None)
    assert not v.hover_line.isVisible()


def test_single_channel_record(qtbot, th):
    r1 = make_record(1 << 16, two=False)
    v = open_viewer(qtbot, r1, th)
    assert v.curves.keys() == {1}
    assert "CH2" not in v.pill_channels.text()
    v.fit_all()
    v.refresh()
    assert v.decimated and len(v.curve_data(1)[0]) > 0


def test_closed_signal(qtbot, rec, th):
    v = open_viewer(qtbot, rec, th)
    with qtbot.waitSignal(v.closed, timeout=1000) as blocker:
        v.close()
    assert blocker.args == [v]


# --- saving from the viewer ---------------------------------------------------------


def test_save_menu_full_record(qtbot, rec, th, monkeypatch, tmp_path):
    v = open_viewer(qtbot, rec, th, save_dir=str(tmp_path))
    target = tmp_path / "full"
    asked = {}

    def fake_dialog(parent, title, default, filt):
        asked["default"] = default
        return str(target), ""

    monkeypatch.setattr(deep_view.QFileDialog, "getSaveFileName", fake_dialog)
    with qtbot.waitSignal(v.saveDirChanged, timeout=1000):
        assert v.save_full_record()
    assert asked["default"].startswith(str(tmp_path)) and asked["default"].endswith(".npz")
    out = tmp_path / "full.npz"  # extension appended
    assert out.exists()
    np.testing.assert_array_equal(storage.load_deep_npz(out).raw[1], rec.raw[1])
    # the menu entries exist and are wired
    texts = [a.text() for a in v.btn_save.menu().actions()]
    assert texts == ["Full record (.npz)…", "Visible range as CSV…"]


def test_save_visible_csv_and_refusal(qtbot, rec, th, monkeypatch, tmp_path):
    v = open_viewer(qtbot, rec, th)
    target = tmp_path / "vis.csv"
    monkeypatch.setattr(deep_view.QFileDialog, "getSaveFileName", lambda *a: (str(target), ""))
    warnings = []
    monkeypatch.setattr(deep_view.QMessageBox, "warning", lambda *a: warnings.append(a[1:3]))

    # full record visible: 4.19 Mi samples > 2 Mi limit -> refused, no file
    v.fit_all()
    assert not v.save_visible_csv()
    assert warnings and not target.exists()

    v.set_view_range(float(rec.time_of(5000)), float(rec.time_of(5999)))
    assert v.save_visible_csv()
    head = [ln for ln in target.read_text().splitlines() if ln.startswith("#")]
    data = np.loadtxt(target, comments="#", delimiter=",", skiprows=len(head) + 1, ndmin=2)
    i0, i1 = v.visible_range()
    assert data.shape == (i1 - i0, 3) and (i0, i1) == (5000, 6000)
    np.testing.assert_allclose(data[:, 1], rec.volts(1, i0, i1), atol=1e-5)

    # a user cancel returns False and writes nothing
    monkeypatch.setattr(deep_view.QFileDialog, "getSaveFileName", lambda *a: ("", ""))
    assert not v.save_visible_csv()


# --- performance ----------------------------------------------------------------------


def test_full_range_update_is_fast_for_32mi_samples(qtbot, th):
    n = 1 << 25  # 33.5 Mpts, single channel
    rng = np.random.default_rng(0)
    cfg = ScopeConfig()
    big = DeepRecord(
        raw={1: rng.integers(0, 256, n, dtype=np.uint8)}, scale={1: 1.0}, offset={1: 0.0},
        sample_rate=FS, t0=-n / 2 / FS, config=cfg, timestamp=1.7e9, single=True,
    )
    v = open_viewer(qtbot, big, th)
    times = []
    for _ in range(3):
        v.fit_all()
        t = time.perf_counter()
        v.refresh()
        times.append(time.perf_counter() - t)
    print(f"\n32 Mpts full-range decimation update: best {min(times) * 1e3:.1f} ms, all {[round(x * 1e3, 1) for x in times]}")
    assert v.decimated
    assert min(times) < 0.2
    # painting the worst case (white noise: every bucket spans the full range) stays interactive
    t = time.perf_counter()
    v.grab()
    paint = time.perf_counter() - t
    print(f"paint of the full-scale envelope: {paint * 1e3:.1f} ms")
    assert paint < 0.5
    # a deep zoom stays fast as well
    v.set_view_range(float(big.time_of(n // 3)), float(big.time_of(n // 3 + 5_000_000)))
    t = time.perf_counter()
    v.refresh()
    assert time.perf_counter() - t < 0.2


def test_raw_mode_paint_stays_fast_for_full_scale_noise(qtbot, th):
    n = 1 << 16
    noise = np.random.default_rng(1).integers(0, 256, n, dtype=np.uint8)
    r = DeepRecord(raw={1: noise}, scale={1: 1.0}, offset={1: 0.0}, sample_rate=FS, t0=0.0,
                   config=ScopeConfig(), timestamp=1.7e9)
    v = open_viewer(qtbot, r, th)
    v.set_view_range(1000 / FS, (1000 + int(v.vb.width()) * 3 // 2) / FS)  # ~1.5 samples per pixel
    v.refresh()
    assert not v.decimated
    t = time.perf_counter()
    v.grab()
    assert time.perf_counter() - t < 0.5  # thick pens would take seconds here
