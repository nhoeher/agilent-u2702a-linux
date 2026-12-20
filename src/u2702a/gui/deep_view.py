"""Deep-memory viewer: a separate window to browse a 16 Mi / 32 Mi sample record.

Plotting every point is impossible, so the viewer performs its own min/max
("peak") decimation of the *visible* x range: the raw uint8 codes of the range
are reshaped into (buckets, bucket_size), min and max are taken per bucket and
only those points are converted to volts and drawn.  When fewer than about two
samples per pixel are visible the raw samples themselves are drawn.

Time is in seconds relative to the trigger (``DeepRecord.t0 + i / sample_rate``),
voltages are at the probe tip.
"""

from __future__ import annotations

import math
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QToolBar,
    QToolButton,
    QWidget,
)

from .. import storage
from ..instrument.model import DeepRecord
from ..instrument.tables import eng
from . import theme as theme_mod
from .theme import Theme
from .widgets import Pill

MAX_CSV_POINTS = 2_000_000
UPDATE_INTERVAL_MS = 30
MIN_SPAN_SAMPLES = 10  # closest zoom: this many samples across the plot
ZOOM_STEP = 4.0
DIVS_HALF_X = 5  # the instrument screen is 10 divisions wide
DIVS_HALF_Y = 4  # ... and 8 divisions high

# Qt strokes cosmetic pens wider than 1 px with a slow generic path whose cost
# grows steeply with the total vertical travel of the polyline (a full-scale
# envelope of 1200 buckets takes seconds to paint).  Hairlines take the fast
# path, so thick traces are only used when the drawn polyline is cheap.
THICK_PEN = 1.6
HAIRLINE = 1.0
THICK_MAX_TRAVEL = 20.0  # in plot heights, summed over all channels


def _qc(color: str, alpha: float = 1.0) -> QColor:
    c = QColor(color)
    c.setAlphaF(alpha)
    return c


# --------------------------------------------------------------------------
# Decimation
# --------------------------------------------------------------------------


def peak_decimate(codes: np.ndarray, i0: int, i1: int, bucket: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Min/max envelope of ``codes[i0:i1]`` in buckets of ``bucket`` samples.

    Buckets are aligned to multiples of ``bucket`` from index 0 (so the
    envelope does not shimmer while panning) and cover at least ``[i0, i1)``;
    the last bucket of the record may be shorter.  Returns ``(centre, mins,
    maxs)``: ``centre`` is the (fractional) sample index at the middle of each
    bucket, ``mins``/``maxs`` are uint8 codes.
    """
    n = len(codes)
    if bucket < 1:
        raise ValueError("bucket must be >= 1")
    start = (max(0, i0) // bucket) * bucket
    stop = min(n, -(-max(i1, start + 1) // bucket) * bucket)
    nfull = (stop - start) // bucket
    centres, mins, maxs = [], [], []
    if nfull:
        body = codes[start : start + nfull * bucket].reshape(nfull, bucket)
        mins.append(body.min(axis=1))
        maxs.append(body.max(axis=1))
        centres.append(start + np.arange(nfull, dtype=np.float64) * bucket + (bucket - 1) / 2)
    tail_start = start + nfull * bucket
    if tail_start < stop:  # partial last bucket of the record
        tail = codes[tail_start:stop]
        mins.append(np.array([tail.min()], dtype=np.uint8))
        maxs.append(np.array([tail.max()], dtype=np.uint8))
        centres.append(np.array([(tail_start + stop - 1) / 2], dtype=np.float64))
    if not centres:
        e = np.empty(0, dtype=np.uint8)
        return np.empty(0, dtype=np.float64), e, e
    return np.concatenate(centres), np.concatenate(mins), np.concatenate(maxs)


def _codes_to_volts(rec: DeepRecord, n: int, codes: np.ndarray) -> np.ndarray:
    """Same arithmetic as :meth:`DeepRecord.volts` for an arbitrary code array."""
    dt = np.float32
    k = rec.scale[n] / 32.0
    return ((codes.astype(dt) - 128) * dt(k) + dt(rec.offset[n])).astype(dt)


# --------------------------------------------------------------------------
# Viewer
# --------------------------------------------------------------------------


class DeepViewer(QMainWindow):
    """Browser window for one :class:`DeepRecord`.

    ``set_theme(theme)`` recolours everything live; ``closed`` is emitted with
    the window when it is closed so the owner can drop its reference;
    ``saveDirChanged`` carries the directory of the last successful save dialog.
    """

    closed = Signal(object)
    saveDirChanged = Signal(str)

    def __init__(self, record: DeepRecord, theme: Theme, idn: str = "", parent=None, *, save_dir: str | None = None):
        super().__init__(parent)
        if record.n_points < 2 or not record.raw:
            raise ValueError("deep record contains no samples")
        self._rec = record
        self._theme = theme
        self._idn = idn
        self.save_dir = save_dir
        self.decimated = False  # True while the min/max envelope is drawn
        self.last_update_ms = 0.0  # duration of the last refresh()
        self._hover_idx: int | None = None
        self._pen_width = HAIRLINE

        self.setWindowTitle(f"Deep memory — {eng(record.n_points, 'pts')} @ {eng(record.sample_rate, 'Sa/s')}")
        self.resize(1200, 700)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(UPDATE_INTERVAL_MS)
        self._timer.timeout.connect(self.refresh)

        self._icon_targets: list[tuple[object, str, str]] = []  # (action/label, icon name, Theme token)
        self._build_plot()
        self._build_toolbar()
        self._build_statusbar()
        self.set_theme(theme)
        self.fit_all()
        self.refresh()

    # ----------------------------------------------------------------- API

    def record(self) -> DeepRecord:
        return self._rec

    def theme(self) -> Theme:
        return self._theme

    def view_range(self) -> tuple[float, float]:
        """Visible time range (s, relative to the trigger)."""
        lo, hi = self.vb.viewRange()[0]
        return float(lo), float(hi)

    def visible_range(self) -> tuple[int, int]:
        """Visible sample indices ``[i0, i1)`` clamped to the record."""
        lo, hi = self.view_range()
        n = self._rec.n_points
        eps = 1e-6  # tolerate float rounding of range edges that sit exactly on a sample
        i0 = max(0, int(math.ceil(float(self._rec.index_of(lo)) - eps)))
        i1 = min(n, int(math.floor(float(self._rec.index_of(hi)) + eps)) + 1)
        return i0, max(i0, i1)

    def curve_data(self, channel: int) -> tuple[np.ndarray, np.ndarray]:
        """``(t, volts)`` currently drawn for ``channel`` (after decimation)."""
        x, y = self.curves[channel].getData()
        if x is None:
            return np.empty(0), np.empty(0)
        return np.asarray(x), np.asarray(y)

    def set_view_range(self, t0: float, t1: float) -> None:
        self.vb.setXRange(t0, t1, padding=0)

    def fit_all(self) -> None:
        self.set_view_range(*self._extent())

    def show_screen_window(self) -> None:
        self.set_view_range(*self._screen_span())

    def zoom_in(self) -> None:
        self._zoom(1 / ZOOM_STEP)

    def zoom_out(self) -> None:
        self._zoom(ZOOM_STEP)

    # ------------------------------------------------------------ geometry

    def _extent(self) -> tuple[float, float]:
        r = self._rec
        return float(r.time_of(0)), float(r.time_of(r.n_points - 1))

    def _screen_span(self) -> tuple[float, float]:
        tb = self._rec.config.timebase
        half = DIVS_HALF_X * tb.scale
        return tb.position - half, tb.position + half

    def _y_union(self) -> tuple[float, float]:
        r = self._rec
        lo = min(r.offset[n] - DIVS_HALF_Y * r.scale[n] for n in r.channels)
        hi = max(r.offset[n] + DIVS_HALF_Y * r.scale[n] for n in r.channels)
        pad = 0.03 * (hi - lo)
        return lo - pad, hi + pad

    def _zoom(self, factor: float) -> None:
        lo, hi = self.view_range()
        c, half = (lo + hi) / 2, (hi - lo) / 2 * factor
        self.set_view_range(c - half, c + half)

    # --------------------------------------------------------------- build

    def _build_plot(self) -> None:
        rec = self._rec
        self.plot = pg.PlotWidget()
        self.plot.setAntialiasing(True)
        pi = self.plot.getPlotItem()
        self.pi = pi
        pi.setMenuEnabled(False)
        pi.hideButtons()
        pi.showAxis("right", False)
        pi.showAxis("top", False)
        pi.layout.setContentsMargins(4, 10, 14, 4)
        for ax in ("left", "bottom"):
            pi.getAxis(ax).setStyle(tickLength=-6, tickTextOffset=6)
        pi.getAxis("left").setWidth(76)
        pi.getAxis("bottom").setHeight(40)
        pi.setLabel("bottom", "Time", units="s")
        pi.setLabel("left", "Voltage", units="V")
        pi.showGrid(x=True, y=True, alpha=0.5)

        vb = pi.getViewBox()
        self.vb = vb
        vb.setDefaultPadding(0)
        vb.disableAutoRange()
        vb.setMouseMode(pg.ViewBox.PanMode)
        vb.setMouseEnabled(x=True, y=False)
        vb.state["wheelScaleFactor"] = -1 / 4  # a bit snappier than the default -1/8
        t_lo, t_hi = self._extent()
        vb.setLimits(
            xMin=t_lo,
            xMax=t_hi,
            minXRange=MIN_SPAN_SAMPLES / rec.sample_rate,
            maxXRange=max(t_hi - t_lo, MIN_SPAN_SAMPLES / rec.sample_rate),
        )
        self._y_fixed = self._y_union()
        vb.setYRange(*self._y_fixed, padding=0)

        # reference marks
        self.zero_line = pg.InfiniteLine(pos=0.0, angle=0, movable=False)
        self.zero_line.setZValue(-5)
        pi.addItem(self.zero_line, ignoreBounds=True)

        s_lo, s_hi = self._screen_span()
        self.screen_region = pg.LinearRegionItem(values=(s_lo, s_hi), movable=False)
        self.screen_region.setZValue(-8)
        self.screen_region.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        for ln in self.screen_region.lines:
            ln.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            ln.setAcceptHoverEvents(False)
        self.screen_label = pg.InfLineLabel(
            self.screen_region.lines[0], "screen", position=0.04, anchors=[(0, 0.5), (0, 0.5)], movable=False
        )
        self.screen_label.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        pi.addItem(self.screen_region, ignoreBounds=True)

        self.trigger_line = pg.InfiniteLine(pos=0.0, angle=90, movable=False)
        self.trigger_line.setZValue(1)
        self.trigger_line.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.trigger_label = pg.InfLineLabel(
            self.trigger_line, "trigger", position=0.96, anchors=[(0, 0.5), (1, 0.5)], movable=False
        )
        self.trigger_label.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        pi.addItem(self.trigger_line, ignoreBounds=True)

        self.hover_line = pg.InfiniteLine(angle=90, movable=False)
        self.hover_line.setZValue(2)
        self.hover_line.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.hover_line.setVisible(False)
        pi.addItem(self.hover_line, ignoreBounds=True)

        # traces: PlotDataItem without downsampling/clipping (we decimate ourselves)
        self.curves: dict[int, pg.PlotDataItem] = {}
        for n in rec.channels:
            c = pg.PlotDataItem(connect="all", skipFiniteCheck=True)
            c.setZValue(10 - n)
            pi.addItem(c)
            self.curves[n] = c

        # overlay badge (QWidget on top of the graphics view)
        self.mode_badge = QLabel(self.plot)
        self.mode_badge.setProperty("role", "badge")
        self.mode_badge.hide()
        vb.sigResized.connect(self._on_resized)
        vb.sigXRangeChanged.connect(self._schedule)

        scene = self.plot.scene()
        scene.sigMouseMoved.connect(self._on_mouse_moved)
        scene.sigMouseClicked.connect(self._on_mouse_clicked)
        self.plot.viewport().installEventFilter(self)
        self.setCentralWidget(self.plot)

    def _build_toolbar(self) -> None:
        tb = QToolBar("View")
        tb.setObjectName("MainToolbar")
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setIconSize(QSize(18, 18))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)
        self.toolbar = tb

        def action(text: str, tip: str, slot, icon: str | None = None, shortcut=None) -> QAction:
            a = QAction(text, self)
            a.setToolTip(tip)
            a.triggered.connect(lambda _checked=False: slot())
            if shortcut is not None:
                a.setShortcuts(shortcut if isinstance(shortcut, list) else [shortcut])
            if icon:
                self._icon_targets.append((a, icon, "text"))
            tb.addAction(a)
            return a

        self.act_fit = action("Fit all", "Show the whole record (Home, double-click)", self.fit_all,
                              shortcut=QKeySequence(Qt.Key.Key_Home))
        self.act_screen = action("Screen window", "Zoom to the window that was on the instrument screen",
                                 self.show_screen_window, icon="monitor")
        self.act_zoom_in = action("Zoom in", f"Zoom in ×{ZOOM_STEP:g} around the centre (+)", self.zoom_in,
                                  shortcut=[QKeySequence("+"), QKeySequence("Ctrl++")])
        self.act_zoom_out = action("Zoom out", f"Zoom out ÷{ZOOM_STEP:g} around the centre (-)", self.zoom_out,
                                   shortcut=[QKeySequence("-"), QKeySequence("Ctrl+-")])
        tb.addSeparator()
        self.act_yauto = QAction("Y auto", self)
        self.act_yauto.setCheckable(True)
        self.act_yauto.setToolTip("Fit the vertical range to the visible data instead of the screen range")
        self.act_yauto.toggled.connect(lambda _on: self._apply_y_mode())
        tb.addAction(self.act_yauto)
        tb.addSeparator()

        self.btn_save = QToolButton()
        self.btn_save.setText("Save")
        self.btn_save.setToolTip("Save the record or the visible range")
        self.btn_save.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_save.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        menu = QMenu(self.btn_save)
        self.act_save_npz = menu.addAction("Full record (.npz)…", self.save_full_record)
        self.act_save_csv = menu.addAction("Visible range as CSV…", self.save_visible_csv)
        theme_mod.round_menu(menu)
        self.btn_save.setMenu(menu)
        self._icon_targets.append((self.btn_save, "save", "text"))
        tb.addWidget(self.btn_save)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb.addWidget(spacer)

        rec = self._rec
        self.pill_span = Pill("", "idle")
        self.pill_span.setToolTip("Visible time span")
        self.pill_points = Pill("", "idle")
        self.pill_points.setToolTip("Samples in the visible range")
        self.pill_rate = Pill(eng(rec.sample_rate, "Sa/s"), "idle")
        self.pill_rate.setToolTip("Sample rate")
        self.pill_record = Pill(f"record {eng(rec.n_points, 'pts')} · {eng(rec.duration, 's')}", "idle")
        self.pill_record.setToolTip(f"{rec.n_points:,} samples per channel, {eng(rec.duration, 's')} long"
                                    f"{' (single)' if rec.single else ''}")
        self.pill_channels = Pill("", "idle")
        self.pill_channels.setToolTip("Recorded channels")
        aligned = getattr(rec, "trigger_aligned", False)
        self.pill_trigger = Pill("t=0 at trigger" if aligned else "t=0 approx.", "ok" if aligned else "warn")
        self.pill_trigger.setToolTip(
            "The time axis was aligned to the trigger edge found in the data."
            if aligned else
            "The trigger position could not be confirmed from the data (e.g. EXT trigger,\n"
            "auto-triggered record or a periodic signal); t = 0 may be off by a few µs.")
        for p in (self.pill_span, self.pill_points, self.pill_rate, self.pill_record, self.pill_channels,
                  self.pill_trigger):
            tb.addWidget(p)

    def _build_statusbar(self) -> None:
        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        self.lbl_cross = QLabel()
        self.lbl_cross.setFixedSize(16, 16)
        self._icon_targets.append((self.lbl_cross, "crosshair", "text_muted"))
        self.lbl_readout = QLabel()
        self.lbl_readout.setMinimumWidth(500)
        self.lbl_readout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_readout.setProperty("role", "readout")
        self.lbl_readout.setTextFormat(Qt.TextFormat.RichText)
        sb.addPermanentWidget(self.lbl_cross)
        sb.addPermanentWidget(self.lbl_readout)

    # --------------------------------------------------------------- theme

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        t = theme
        self.plot.setBackground(t.plot_bg)
        pi = self.pi
        for ax in ("left", "bottom"):
            a = pi.getAxis(ax)
            a.setPen(pg.mkPen(t.grid_major))
            a.setTextPen(pg.mkPen(t.axis_text))
            a.label.setDefaultTextColor(QColor(t.axis_text))
        pi.showGrid(x=True, y=True, alpha=0.35 if t.is_dark else 0.3)
        self._apply_curve_pens()
        for n, c in self.curves.items():
            c.setSymbolPen(pg.mkPen(t.ch(n), width=1))
            c.setSymbolBrush(pg.mkBrush(t.plot_bg))

        self.zero_line.setPen(pg.mkPen(_qc(t.grid_major, 0.9), width=1))
        self.trigger_line.setPen(pg.mkPen(_qc(t.trigger, 0.85), width=1, style=Qt.PenStyle.DashLine))
        self.trigger_label.setColor(t.plot_bg)
        self.trigger_label.fill = pg.mkBrush(_qc(t.trigger, 0.95))
        self.hover_line.setPen(pg.mkPen(_qc(t.cursor, 0.6), width=1, style=Qt.PenStyle.DotLine))
        edge = pg.mkPen(_qc(t.text_muted, 0.55), width=1, style=Qt.PenStyle.DashLine)
        self.screen_region.setBrush(pg.mkBrush(_qc(t.text_muted, 0.07 if t.is_dark else 0.09)))
        for ln in self.screen_region.lines:
            ln.setPen(edge)
            ln.setHoverPen(edge)
        self.screen_label.setColor(t.text_muted)
        self.screen_region.update()

        for obj, name, token in self._icon_targets:
            ic = theme_mod.icon(name, getattr(t, token), 18 if not isinstance(obj, QLabel) else 14)
            if isinstance(obj, QLabel):
                obj.setPixmap(ic.pixmap(14, 14))
            else:
                obj.setIcon(ic)
        self.pill_channels.setText(
            " ".join(f"<span style='color:{t.ch(n)}; font-weight:700'>CH{n}</span>" for n in self._rec.channels)
        )
        self._update_readout(self._hover_idx, None)
        self.plot.update()

    # ------------------------------------------------------- range tracking

    def _schedule(self, *_args) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def _on_resized(self, *_args) -> None:
        self._place_badge()
        self._schedule()

    def _place_badge(self) -> None:
        r = self.plot.mapFromScene(self.vb.sceneBoundingRect()).boundingRect()
        self.mode_badge.adjustSize()
        self.mode_badge.move(r.right() - self.mode_badge.width() - 8, r.top() + 8)

    def _apply_y_mode(self) -> None:
        if self.act_yauto.isChecked():
            self.refresh()
        else:
            self.vb.setYRange(*self._y_fixed, padding=0)

    # ------------------------------------------------------------- drawing

    def refresh(self) -> None:
        """Recompute and redraw the visible range now (normally throttled)."""
        self._timer.stop()
        t_start = time.perf_counter()
        rec = self._rec
        n = rec.n_points
        lo, hi = self.view_range()
        a, b = float(rec.index_of(lo)), float(rec.index_of(hi))
        i0 = min(max(0, int(math.floor(a)) - 1), n - 1)  # one sample of margin each side
        i1 = max(min(n, int(math.ceil(b)) + 2), i0 + 1)
        vis = i1 - i0
        width = max(64, int(self.vb.width()))
        decimate = vis > 2 * width
        self.decimated = decimate

        curves: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        if decimate:
            bucket = -(-vis // width)
            ts = None
            for ch in rec.channels:
                centre, mn, mx = peak_decimate(rec.raw[ch], i0, i1, bucket)
                if ts is None:
                    ts = np.repeat(rec.time_of(centre), 2)
                codes = np.empty(2 * len(centre), dtype=np.uint8)
                codes[0::2] = mn
                codes[1::2] = mx
                curves[ch] = (ts, _codes_to_volts(rec, ch, codes))
            self.mode_badge.setText(f"min/max · {eng(bucket, 'Sa')}/px")
            pen_width = HAIRLINE
            dots = False
        else:
            x = np.asarray(rec.time_of(np.arange(i0, i1)), dtype=np.float64)
            for ch in rec.channels:
                curves[ch] = (x, rec.volts(ch, i0, i1))
            px_per_sample = self.vb.width() / max(1.0, b - a)
            self.mode_badge.setText(f"samples · {px_per_sample:.3g} px/Sa")
            dots = px_per_sample >= 8.0  # sample markers when well resolved
            y_span = max(1e-12, self.vb.viewRange()[1][1] - self.vb.viewRange()[1][0])
            travel = sum(float(np.abs(np.diff(y)).sum()) for _, y in curves.values()) / y_span
            pen_width = THICK_PEN if travel < THICK_MAX_TRAVEL else HAIRLINE
        self._set_pen_width(pen_width)
        y_lo = min(float(y.min()) for _, y in curves.values())
        y_hi = max(float(y.max()) for _, y in curves.values())
        for ch, (cx, cy) in curves.items():
            self._set_curve(ch, cx, cy, symbols=dots)
        self.mode_badge.show()
        self._place_badge()

        if self.act_yauto.isChecked():
            span = max(y_hi - y_lo, 1e-9 * max(1.0, abs(y_hi)))
            pad = 0.08 * span
            self.vb.setYRange(y_lo - pad, y_hi + pad, padding=0)

        self._update_status()
        self.last_update_ms = (time.perf_counter() - t_start) * 1e3

    def _set_pen_width(self, width: float) -> None:
        if width != self._pen_width:
            self._pen_width = width
            self._apply_curve_pens()

    def _apply_curve_pens(self) -> None:
        t = self._theme
        for n, c in self.curves.items():
            c.setPen(pg.mkPen(t.ch(n), width=self._pen_width))

    def _set_curve(self, ch: int, x: np.ndarray, y: np.ndarray, symbols: bool) -> None:
        c = self.curves[ch]
        c.setSymbol("o" if symbols else None)
        if symbols:
            c.setSymbolSize(6)
        c.setData(np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64),
                  connect="all", skipFiniteCheck=True)

    def _update_status(self) -> None:
        i0, i1 = self.visible_range()
        lo, hi = self.view_range()
        self.pill_span.setText(f"Δt {eng(hi - lo, 's', 3)}")
        self.pill_points.setText(f"{eng(max(0, i1 - i0), 'pts', 3)} visible")

    # --------------------------------------------------------------- mouse

    def _on_mouse_moved(self, scene_pos: QPointF) -> None:
        if not self.vb.sceneBoundingRect().contains(scene_pos):
            self._set_hover(None, None)
            return
        p = self.vb.mapSceneToView(scene_pos)
        rec = self._rec
        idx = int(round(float(rec.index_of(p.x()))))
        if 0 <= idx < rec.n_points:
            self._set_hover(idx, p.y())
        else:
            self._set_hover(None, None)

    def _on_mouse_clicked(self, ev) -> None:
        if ev.double() and ev.button() == Qt.MouseButton.LeftButton:
            if self.vb.sceneBoundingRect().contains(ev.scenePos()):
                self.fit_all()

    def eventFilter(self, obj, ev):  # noqa: N802
        if obj is self.plot.viewport() and ev.type() == QEvent.Type.Leave:
            self._set_hover(None, None)
        return super().eventFilter(obj, ev)

    def _set_hover(self, idx: int | None, volts: float | None) -> None:
        self._hover_idx = idx
        if idx is None:
            self.hover_line.setVisible(False)
        else:
            self.hover_line.setValue(float(self._rec.time_of(idx)))
            self.hover_line.setVisible(True)
        self._update_readout(idx, volts)

    def _update_readout(self, idx: int | None, volts: float | None) -> None:
        t = self._theme
        if idx is None:
            self.lbl_readout.setText(f"<span style='color:{t.text_muted}'>Hover the plot for cursor values</span>")
            return
        rec = self._rec
        nb = "\u00a0"

        def fmt(value: float, unit: str, digits: int, width: int) -> str:
            return f"{eng(value, unit, digits):>{width}}".replace(" ", nb)

        parts = [f"t{nb}{fmt(float(rec.time_of(idx)), 's', 5, 10)}"]
        if volts is not None:
            parts.append(f"V{nb}{fmt(volts, 'V', 3, 8)}")
        for ch in rec.channels:
            v = float(rec.volts(ch, idx, idx + 1)[0])
            parts.append(f"<span style='color:{t.ch(ch)}; font-weight:600'>CH{ch}</span>{nb}{fmt(v, 'V', 3, 8)}")
        parts.append(f"#{idx:,}")
        sep = nb * 3
        self.lbl_readout.setText(f"<span style='color:{t.text}'>{sep.join(parts)}</span>")

    # -------------------------------------------------------------- saving

    def _save_dir(self) -> str:
        if self.save_dir and Path(self.save_dir).is_dir():
            return self.save_dir
        from PySide6.QtCore import QStandardPaths

        return QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation) or str(Path.home())

    def _ask_path(self, title: str, stem: str, ext: str, filt: str) -> str | None:
        default = str(Path(self._save_dir()) / f"{stem}.{ext}")
        path, _ = QFileDialog.getSaveFileName(self, title, default, filt)
        if not path:
            return None
        if not path.lower().endswith(f".{ext}"):
            path = f"{path}.{ext}"
        self.save_dir = str(Path(path).parent)
        self.saveDirChanged.emit(self.save_dir)
        return path

    def _stem(self, suffix: str = "") -> str:
        ts = datetime.fromtimestamp(self._rec.timestamp or time.time()).strftime("%Y%m%d_%H%M%S")
        return f"u2702a_deep_{ts}{suffix}"

    def _run_save(self, fn, path: str) -> bool:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            fn()
        except (OSError, ValueError) as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Save failed", f"Could not write {path}:\n{e}")
            return False
        QApplication.restoreOverrideCursor()
        self.statusBar().showMessage(f"Saved {path}", 6000)
        return True

    def save_full_record(self) -> bool:
        path = self._ask_path("Save deep record", self._stem(), "npz", "NumPy archive (*.npz)")
        if not path:
            return False
        return self._run_save(lambda: storage.save_deep_npz(path, self._rec, self._idn), path)

    def save_visible_csv(self) -> bool:
        i0, i1 = self.visible_range()
        if i1 - i0 > MAX_CSV_POINTS:
            QMessageBox.warning(
                self,
                "Too many samples",
                f"{i1 - i0:,} samples are visible; CSV export is limited to {MAX_CSV_POINTS:,}.\n"
                "Zoom in further or save the full record as .npz.",
            )
            return False
        if i1 <= i0:
            QMessageBox.information(self, "Nothing to save", "No samples are visible.")
            return False
        path = self._ask_path("Save visible range as CSV", self._stem("_range"), "csv", "CSV (*.csv)")
        if not path:
            return False
        return self._run_save(lambda: storage.save_deep_csv(path, self._rec, i0, i1, self._idn), path)

    # -------------------------------------------------------------- window

    def closeEvent(self, ev):  # noqa: N802
        self._timer.stop()
        self.closed.emit(self)
        super().closeEvent(ev)


__all__ = ["DeepViewer", "peak_decimate"]
