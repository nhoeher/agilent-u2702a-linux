"""Oscilloscope display: graticule, traces, markers, overlays and cursors.

The plot works in *division* coordinates (x ∈ [-5, 5], y ∈ [-4, 4]) like a real
scope screen; each channel is mapped with its own V/div and offset, and the
axes are labelled for the time base and the active channel.
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QLabel

from ..instrument import tables
from ..instrument.model import DIVS_X, DIVS_Y, SRC_CH1, SRC_CH2, Frame, ScopeConfig
from ..instrument.tables import eng
from .widgets import Pill

HX, HY = DIVS_X / 2, DIVS_Y / 2  # 5, 4
CLIP_Y = HY + 0.15


def _qc(color: str, alpha: float = 1.0) -> QColor:
    c = QColor(color)
    c.setAlphaF(alpha)
    return c


class ScopeView(pg.PlotWidget):
    cursorsChanged = Signal()
    wheelStep = Signal(int, object)  # steps, Qt.KeyboardModifiers

    def __init__(self, parent=None):
        super().__init__(parent)
        self.theme = None
        self.cfg = ScopeConfig()
        self.frame: Frame | None = None
        self.active_channel = 1

        pi = self.getPlotItem()
        pi.setMenuEnabled(False)
        pi.hideButtons()
        pi.setMouseEnabled(False, False)
        pi.showAxis("right", False)
        pi.showAxis("top", False)
        vb = pi.getViewBox()
        vb.setRange(xRange=(-HX, HX), yRange=(-HY, HY), padding=0)
        vb.setLimits(xMin=-HX, xMax=HX, yMin=-HY, yMax=HY)
        vb.setDefaultPadding(0)
        self.setAntialiasing(True)
        for ax in ("left", "bottom"):
            a = pi.getAxis(ax)
            a.setStyle(tickLength=0, tickTextOffset=6)
        pi.getAxis("left").setWidth(64)
        pi.layout.setContentsMargins(0, 10, 14, 0)  # room for the edge tick labels
        pi.getAxis("bottom").setHeight(28)

        # graticule
        self._grid_minor = pg.PlotCurveItem(connect="pairs")
        self._grid_major = pg.PlotCurveItem(connect="pairs")
        self._grid_ticks = pg.PlotCurveItem(connect="pairs")
        self._grid_border = pg.PlotCurveItem()
        for it in (self._grid_minor, self._grid_major, self._grid_ticks, self._grid_border):
            it.setZValue(-10)
            pi.addItem(it)
        self._build_graticule()

        # traces
        self.traces: dict[int, pg.PlotDataItem] = {}
        for n in (1, 2):
            tr = pg.PlotDataItem()
            tr.setDownsampling(auto=True, method="peak")
            tr.setClipToView(True)
            tr.setZValue(5 - n)
            pi.addItem(tr)
            self.traces[n] = tr

        # markers
        self.gnd_markers: dict[int, pg.TextItem] = {}
        for n in (1, 2):
            m = pg.TextItem(text=str(n), anchor=(0, 0.5))
            m.setZValue(20)
            pi.addItem(m, ignoreBounds=True)
            self.gnd_markers[n] = m
        self.trig_line = pg.InfiniteLine(angle=0, movable=False)
        self.trig_line.setZValue(1)
        pi.addItem(self.trig_line, ignoreBounds=True)
        self.trig_marker = pg.TextItem(text="T", anchor=(1, 0.5))
        self.trig_marker.setZValue(20)
        pi.addItem(self.trig_marker, ignoreBounds=True)
        self.trig_pos_marker = pg.TextItem(text="▼", anchor=(0.5, 0))
        self.trig_pos_marker.setZValue(20)
        pi.addItem(self.trig_pos_marker, ignoreBounds=True)

        # cursors (positions in division units)
        self.cursor_mode = "off"  # off | time | volt | both
        self.tcur = [pg.InfiniteLine(pos=-2, angle=90, movable=True), pg.InfiniteLine(pos=2, angle=90, movable=True)]
        self.vcur = [pg.InfiniteLine(pos=-1.5, angle=0, movable=True), pg.InfiniteLine(pos=1.5, angle=0, movable=True)]
        for c in self.tcur:
            c.setBounds((-HX, HX))
        for c in self.vcur:
            c.setBounds((-HY, HY))
        for c in self.tcur + self.vcur:
            c.setZValue(30)
            c.setVisible(False)
            c.sigPositionChanged.connect(lambda *_: self.cursorsChanged.emit())
            pi.addItem(c, ignoreBounds=True)

        # overlays (QWidgets on top of the graphics view)
        self.state_pill = Pill("OFFLINE", "idle", self)
        self.info_label = QLabel(self)
        self.info_label.setProperty("role", "badge")
        self.ch_labels = {n: QLabel(self) for n in (1, 2)}
        for lb in self.ch_labels.values():
            lb.setProperty("role", "badge")
            lb.setTextFormat(Qt.RichText)
        self.center_msg = QLabel(self)
        self.center_msg.setProperty("role", "muted")
        self.center_msg.setAlignment(Qt.AlignCenter)
        self.center_msg.setWordWrap(True)
        vb.sigResized.connect(self._layout_overlays)

    # ------------------------------------------------------------ graticule

    def _build_graticule(self) -> None:
        xs, ys = [], []
        for x in range(-int(HX) + 1, int(HX)):
            if x == 0:
                continue
            xs += [x, x]
            ys += [-HY, HY]
        for y in range(-int(HY) + 1, int(HY)):
            if y == 0:
                continue
            xs += [-HX, HX]
            ys += [y, y]
        self._grid_minor.setData(np.array(xs, float), np.array(ys, float))
        self._grid_major.setData(np.array([-HX, HX, 0, 0], float), np.array([0, 0, -HY, HY], float))
        tx, ty = [], []
        for i in range(-int(HX * 5), int(HX * 5) + 1):
            x = i / 5
            tx += [x, x]
            ty += [-0.08, 0.08]
        for i in range(-int(HY * 5), int(HY * 5) + 1):
            y = i / 5
            tx += [-0.08, 0.08]
            ty += [y, y]
        self._grid_ticks.setData(np.array(tx), np.array(ty))
        self._grid_border.setData(np.array([-HX, HX, HX, -HX, -HX]), np.array([-HY, -HY, HY, HY, -HY]))

    # --------------------------------------------------------------- theming

    def set_theme(self, theme) -> None:
        self.theme = theme
        self.setBackground(theme.plot_bg)
        minor = QPen(_qc(theme.grid_minor))
        minor.setStyle(Qt.DotLine)
        minor.setCosmetic(True)
        self._grid_minor.setPen(minor)
        major = QPen(_qc(theme.grid_major))
        major.setCosmetic(True)
        self._grid_major.setPen(major)
        self._grid_ticks.setPen(major)
        self._grid_border.setPen(major)
        pi = self.getPlotItem()
        for ax in ("left", "bottom"):
            a = pi.getAxis(ax)
            a.setPen(pg.mkPen(theme.plot_bg))  # hide axis line, keep labels
            a.setTextPen(pg.mkPen(theme.axis_text))
        for n in (1, 2):
            self.traces[n].setPen(pg.mkPen(theme.ch(n), width=1.6))
            m = self.gnd_markers[n]
            m.fill = pg.mkBrush(theme.ch(n))
            m.setColor(theme.plot_bg)
        tl = pg.mkPen(_qc(theme.trigger, 0.75), width=1, style=Qt.DashLine)
        self.trig_line.setPen(tl)
        self.trig_marker.fill = pg.mkBrush(theme.trigger)
        self.trig_marker.setColor(theme.plot_bg)
        self.trig_pos_marker.setColor(theme.trigger)
        cp = pg.mkPen(_qc(theme.cursor, 0.9), width=1, style=Qt.DashLine)
        hp = pg.mkPen(_qc(theme.cursor, 1.0), width=2, style=Qt.DashLine)
        for c in self.tcur + self.vcur:
            c.setPen(cp)
            c.setHoverPen(hp)
        self.set_config(self.cfg)
        self.update()

    # -------------------------------------------------------- configuration

    def set_config(self, cfg: ScopeConfig) -> None:
        self.cfg = cfg.copy()
        en = cfg.enabled_channels()
        if self.active_channel not in en and en:
            self.active_channel = en[0]
        self._update_axes()
        self._update_markers()
        self._update_overlay_text()
        if self.frame is not None:
            self._draw_frame(self.frame)

    def set_active_channel(self, n: int) -> None:
        self.active_channel = n
        self._update_axes()

    def _update_axes(self) -> None:
        cfg = self.cfg
        tb = cfg.timebase
        xt = [(x, eng(tb.position + x * tb.scale, "s", 3)) for x in range(-int(HX), int(HX) + 1)]
        self.getPlotItem().getAxis("bottom").setTicks([xt, []])
        ch = cfg.ch(self.active_channel)
        yt = [(y, eng(ch.offset + y * ch.scale, "V", 3)) for y in range(-int(HY), int(HY) + 1)]
        left = self.getPlotItem().getAxis("left")
        left.setTicks([yt, []])
        if self.theme is not None:
            left.setTextPen(pg.mkPen(self.theme.ch(self.active_channel)))

    def _ydiv(self, n: int, volts: float) -> float:
        ch = self.cfg.ch(n)
        return (volts - ch.offset) / ch.scale

    def _update_markers(self) -> None:
        cfg = self.cfg
        for n in (1, 2):
            ch = cfg.ch(n)
            m = self.gnd_markers[n]
            m.setVisible(ch.enabled)
            y = self._ydiv(n, 0.0)
            arrow = "↑" if y > HY - 0.2 else ("↓" if y < -HY + 0.2 else "")
            m.setText(f"{n}{arrow}")
            m.setPos(-HX, float(np.clip(y, -HY + 0.2, HY - 0.2)))
        tr = cfg.trigger
        if tr.source in (SRC_CH1, SRC_CH2):
            n = 1 if tr.source == SRC_CH1 else 2
            y = self._ydiv(n, tr.level)
            vis = cfg.ch(n).enabled
            self.trig_line.setVisible(vis and -HY <= y <= HY)
            self.trig_line.setPos(y)
            self.trig_marker.setVisible(vis)
            arrow = "↑" if y > HY - 0.2 else ("↓" if y < -HY + 0.2 else "")
            self.trig_marker.setText(f"T{arrow}")
            self.trig_marker.setPos(HX, float(np.clip(y, -HY + 0.2, HY - 0.2)))
        else:
            self.trig_line.setVisible(False)
            self.trig_marker.setVisible(False)
        xpos = -cfg.timebase.position / cfg.timebase.scale
        self.trig_pos_marker.setVisible(-HX <= xpos <= HX)
        self.trig_pos_marker.setPos(float(np.clip(xpos, -HX, HX)), HY)

    # ------------------------------------------------------------- drawing

    def show_frame(self, frame: Frame | None) -> None:
        self.frame = frame
        if frame is None:
            for tr in self.traces.values():
                tr.clear()
            return
        self._draw_frame(frame)

    def _draw_frame(self, frame: Frame) -> None:
        # Frames carry absolute times and volts, so they are simply mapped
        # through the *current* display settings (changes show instantly;
        # a frame acquired with other settings is still drawn correctly).
        ftb = frame.config.timebase
        x = (frame.t - self.cfg.timebase.position) / self.cfg.timebase.scale if ftb.scale else frame.t
        for n in (1, 2):
            tr = self.traces[n]
            if n in frame.volts and self.cfg.ch(n).enabled:
                ch = self.cfg.ch(n)
                y = (frame.volts[n] - ch.offset) / ch.scale
                tr.setData(x, np.clip(y, -CLIP_Y, CLIP_Y), skipFiniteCheck=True)
                tr.setVisible(True)
            else:
                tr.clear()

    # ------------------------------------------------------------- overlays

    def set_state(self, state: str, text: str) -> None:
        self.state_pill.set_state(state, text)
        self._layout_overlays()

    def set_center_message(self, text: str) -> None:
        self.center_msg.setText(text)
        self.center_msg.setVisible(bool(text))
        self._layout_overlays()

    def _update_overlay_text(self) -> None:
        cfg = self.cfg
        n_en = max(1, len(cfg.enabled_channels()))
        rate = tables.effective_rate(cfg.timebase.scale, n_en)
        interp = " · interp." if tables.is_interpolated(cfg.timebase.scale, n_en) else ""
        pos = f" · Δ {eng(cfg.timebase.position, 's', 3)}" if cfg.timebase.position else ""
        self.info_label.setText(f"{eng(cfg.timebase.scale, 's/div', 3)} · {eng(rate, 'Sa/s', 3)}{interp}{pos}")
        for n, lb in self.ch_labels.items():
            ch = cfg.ch(n)
            lb.setVisible(ch.enabled)
            color = self.theme.ch(n) if self.theme else "#888"
            probe = f" ×{ch.probe:g}" if ch.probe != 1 else ""
            bw = " BW" if ch.bw_limit else ""
            lb.setText(
                f"<span style='color:{color}; font-weight:600'>CH{n}</span>&nbsp; "
                f"{eng(ch.scale, 'V/div', 3)} · {ch.coupling}{probe}{bw}"
            )
            lb.adjustSize()
        self.info_label.adjustSize()
        self._layout_overlays()

    def _layout_overlays(self, *_) -> None:
        if not hasattr(self, "center_msg"):  # called by pyqtgraph during construction
            return
        vb = self.getPlotItem().getViewBox()
        r = self.mapFromScene(vb.sceneBoundingRect()).boundingRect()
        m = 8
        self.state_pill.adjustSize()
        self.state_pill.move(r.left() + m, r.top() + m)
        self.info_label.adjustSize()
        self.info_label.move(r.right() - self.info_label.width() - m, r.top() + m)
        x = r.left() + m
        for n in (1, 2):
            lb = self.ch_labels[n]
            if lb.isVisible():
                lb.adjustSize()
                lb.move(x, r.bottom() - lb.height() - m)
                x += lb.width() + 6
        self.center_msg.setFixedWidth(max(200, int(r.width() * 0.6)))
        self.center_msg.adjustSize()
        self.center_msg.move(int(r.center().x() - self.center_msg.width() / 2),
                             int(r.center().y() - self.center_msg.height() / 2))

    def resizeEvent(self, ev):  # noqa: N802
        super().resizeEvent(ev)
        self._layout_overlays()

    def wheelEvent(self, ev):  # noqa: N802
        steps = int(np.sign(ev.angleDelta().y()))
        if steps:
            self.wheelStep.emit(steps, ev.modifiers())
        ev.accept()

    # -------------------------------------------------------------- cursors

    def set_cursor_mode(self, mode: str) -> None:
        self.cursor_mode = mode
        for c in self.tcur:
            c.setVisible(mode in ("time", "both"))
        for c in self.vcur:
            c.setVisible(mode in ("volt", "both"))
        self.cursorsChanged.emit()

    def cursor_divs(self) -> tuple[list[float], list[float]]:
        return [c.value() for c in self.tcur], [c.value() for c in self.vcur]

    def cursor_values(self, ref_channel: int) -> dict[str, float]:
        """Cursor positions converted to time (s) and volts of ``ref_channel``."""
        tb = self.cfg.timebase
        ch = self.cfg.ch(ref_channel)
        (x1, x2), (y1, y2) = self.cursor_divs()
        t1, t2 = tb.position + x1 * tb.scale, tb.position + x2 * tb.scale
        v1, v2 = ch.offset + y1 * ch.scale, ch.offset + y2 * ch.scale
        return {"t1": t1, "t2": t2, "dt": t2 - t1, "v1": v1, "v2": v2, "dv": v2 - v1}

    def set_cursor_divs(self, xs: list[float], ys: list[float]) -> None:
        for c, v in zip(self.tcur, xs):
            c.setValue(v)
        for c, v in zip(self.vcur, ys):
            c.setValue(v)


__all__ = ["ScopeView", "QPointF"]
