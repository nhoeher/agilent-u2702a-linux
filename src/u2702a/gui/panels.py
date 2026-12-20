"""Right-hand control panels. Each panel edits part of a ScopeConfig and emits
``changed`` (user edits only; programmatic updates via ``set_config`` are silent)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QAbstractItemView,
)

from ..instrument import tables
from ..instrument.model import (
    COUPLING_AC,
    COUPLING_DC,
    PROBE_FACTORS,
    SLOPE_FALLING,
    SLOPE_RISING,
    SRC_CH1,
    SRC_CH2,
    SRC_EXT,
    SWEEP_AUTO,
    SWEEP_NORMAL,
    ScopeConfig,
)
from ..instrument.tables import eng
from ..measurements import Measurements
from .widgets import Card, EngSpinBox, Pill, SegmentedControl, Switch, ValueCombo, fmt_or_dash, label, small_button


class _Panel(Card):
    changed = Signal()

    def __init__(self, title: str, channel: int | None = None):
        super().__init__(title, channel=channel)
        self._updating = False

    def _emit(self, *_):
        if not self._updating:
            self.changed.emit()


# ---------------------------------------------------------------- channels


class ChannelPanel(_Panel):
    def __init__(self, n: int):
        super().__init__(f"Channel {n}", channel=n)
        self.n = n
        self.enable = Switch()
        self.enable.setToolTip(f"Show / acquire CH{n}")
        self.header_right.addWidget(self.enable)

        self.vdiv = ValueCombo(lambda v: eng(v, "V/div", 3))
        self.add_row("Scale", self.vdiv)

        off_row = QHBoxLayout()
        self.offset = EngSpinBox("V", -1000, 1000)
        self.offset.set_step_function(lambda: self._scale() / 5)  # 0.2 div per wheel step
        self.offset.setToolTip("Voltage at the screen centre (wheel: 0.2 div steps)")
        self.zero = small_button("0", "Reset offset to 0 V")
        off_row.addWidget(self.offset, 1)
        off_row.addWidget(self.zero)
        lb = label("Offset", "muted")
        lb.setMinimumWidth(70)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(lb)
        row.addLayout(off_row, 1)
        self.body_layout.addLayout(row)

        self.coupling = SegmentedControl([(COUPLING_DC, "DC"), (COUPLING_AC, "AC")])
        self.add_row("Coupling", self.coupling)
        self.probe = SegmentedControl([(p, f"×{p:g}") for p in PROBE_FACTORS])
        self.add_row("Probe", self.probe)
        self.bwl = Switch("Limit")
        self.add_row("Bandwidth", self.bwl)

        self.enable.toggled.connect(self._on_enable)
        self.vdiv.valueChanged.connect(self._emit)
        self.offset.editingFinished.connect(self._emit)
        self.zero.clicked.connect(lambda: (self.offset.setValue(0.0), self._emit()))
        self.coupling.valueChanged.connect(self._emit)
        self.probe.valueChanged.connect(self._on_probe)
        self.bwl.toggled.connect(self._emit)
        self._probe = 1.0

    def _scale(self) -> float:
        return self.vdiv.value() or 1.0

    def _fill_vdiv(self, probe: float) -> None:
        self.vdiv.set_values([v * probe for v in tables.VDIV_BNC])

    def _on_enable(self, on: bool) -> None:
        self.body.setEnabled(on)
        self._emit()

    def _on_probe(self, p: float) -> None:
        # keep the BNC range constant: scale display values with the factor
        old = self._probe
        self._probe = p
        cur = self._scale() / old * p
        off = self.offset.value() / old * p
        self._updating = True
        self._fill_vdiv(p)
        self.vdiv.set_value(cur)
        self.offset.setValue(off)
        self._updating = False
        self._emit()

    def set_config(self, cfg: ScopeConfig) -> None:
        ch = cfg.ch(self.n)
        self._updating = True
        self.enable.setChecked(ch.enabled)
        self.body.setEnabled(ch.enabled)
        if ch.probe != self._probe or not self.vdiv.count():
            self._probe = ch.probe
            self._fill_vdiv(ch.probe)
        self.probe.set_value(ch.probe)
        self.vdiv.set_value(ch.scale)
        self.offset.setValue(ch.offset)
        self.coupling.set_value(ch.coupling)
        self.bwl.setChecked(ch.bw_limit)
        self._updating = False

    def write_config(self, cfg: ScopeConfig) -> None:
        ch = cfg.ch(self.n)
        ch.enabled = self.enable.isChecked()
        ch.probe = float(self.probe.value())
        ch.scale = float(self.vdiv.value())
        ch.offset = float(self.offset.value())
        ch.coupling = self.coupling.value()
        ch.bw_limit = self.bwl.isChecked()

    def set_record_locked(self, locked: bool) -> None:
        self.enable.setEnabled(not locked)


# -------------------------------------------------------------- horizontal


class HorizontalPanel(_Panel):
    def __init__(self):
        super().__init__("Horizontal")
        self.tdiv = ValueCombo(lambda v: eng(v, "s/div", 3))
        self.tdiv.set_values(tables.TDIV)
        self.add_row("Time/div", self.tdiv)
        self.rate = ValueCombo(lambda v: eng(v, "Sa/s", 3))
        self.add_row("Sample rate", self.rate)

        pos_row = QHBoxLayout()
        self.position = EngSpinBox("s", -1e3, 1e3)
        self.position.set_step_function(lambda: (self.tdiv.value() or 1e-3) / 5)
        self.position.setToolTip("Trigger delay: time at the screen centre relative to the trigger")
        self.center = small_button("0", "Put the trigger point at the screen centre")
        pos_row.addWidget(self.position, 1)
        pos_row.addWidget(self.center)
        row = QHBoxLayout()
        row.setSpacing(8)
        lb = label("Position", "muted")
        lb.setMinimumWidth(70)
        row.addWidget(lb)
        row.addLayout(pos_row, 1)
        self.body_layout.addLayout(row)

        info = QGridLayout()
        info.setHorizontalSpacing(10)
        info.setVerticalSpacing(2)
        self.lbl_dt = label("", "readout")
        self.lbl_pts = label("", "readout")
        self.lbl_window = label("", "readout")
        self.badge = label("interpolated", "badge")
        self.badge.setProperty("tone", "warning")
        self.badge.setToolTip("The display record has more points than the ADC sampled at this time base;\n"
                              "the scope interpolates between real samples.")
        info.addWidget(label("Interval", "muted"), 0, 0)
        info.addWidget(self.lbl_dt, 0, 1)
        info.addWidget(label("Record", "muted"), 1, 0)
        info.addWidget(self.lbl_pts, 1, 1)
        info.addWidget(label("Window", "muted"), 2, 0)
        info.addWidget(self.lbl_window, 2, 1)
        info.addWidget(self.badge, 0, 2, Qt.AlignRight)
        info.setColumnStretch(1, 1)
        self.body_layout.addLayout(info)

        self._n_enabled = 1
        self._fill_rates()
        self.tdiv.valueChanged.connect(self._on_tdiv)
        self.rate.valueChanged.connect(self._on_rate)
        self.position.editingFinished.connect(self._emit)
        self.center.clicked.connect(lambda: (self.position.setValue(0.0), self._emit()))

    def _fill_rates(self) -> None:
        choices = tables.rate_choices(self._n_enabled)
        self._rate_to_tdiv = dict(choices)
        self.rate.set_values([r for r, _ in choices])

    def set_enabled_count(self, n: int) -> None:
        n = max(1, n)
        if n != self._n_enabled:
            self._n_enabled = n
            self._updating = True
            self._fill_rates()
            self._sync_rate()
            self._updating = False
        self._update_info()

    def _sync_rate(self) -> None:
        td = self.tdiv.value() or 1e-3
        self.rate.set_value(tables.rate_for_tdiv(td, self._n_enabled))
        self._update_info()

    def _on_tdiv(self, td: float) -> None:
        self._sync_rate()
        self._emit()

    def _on_rate(self, r: float) -> None:
        td = self._rate_to_tdiv.get(r)
        if td is None:
            return
        self.tdiv.set_value(td)
        self._update_info()
        self._emit()

    def _update_info(self) -> None:
        td = self.tdiv.value() or 1e-3
        n = self._n_enabled
        self.lbl_dt.setText(eng(tables.sample_interval(td, n), "s", 4))
        self.lbl_pts.setText(f"{tables.record_points(td, n)} pts")
        self.lbl_window.setText(eng(10 * td, "s", 4))
        self.badge.setVisible(tables.is_interpolated(td, self._n_enabled))

    def set_config(self, cfg: ScopeConfig) -> None:
        self._updating = True
        self._n_enabled = max(1, len(cfg.enabled_channels()))
        self._fill_rates()
        self.tdiv.set_value(cfg.timebase.scale)
        self.position.setValue(cfg.timebase.position)
        self._sync_rate()
        self._updating = False

    def write_config(self, cfg: ScopeConfig) -> None:
        cfg.timebase.scale = float(self.tdiv.value())
        cfg.timebase.position = float(self.position.value())

    def set_record_locked(self, locked: bool) -> None:
        for w in (self.tdiv, self.rate, self.position, self.center):
            w.setEnabled(not locked)


# ----------------------------------------------------------------- trigger


class TriggerPanel(_Panel):
    fiftyPercent = Signal()

    def __init__(self):
        super().__init__("Trigger")
        self.status = Pill("—", "idle")
        self.header_right.addWidget(self.status)
        self.source = SegmentedControl([(SRC_CH1, "CH1"), (SRC_CH2, "CH2"), (SRC_EXT, "EXT")])
        self.add_row("Source", self.source)
        self.slope = SegmentedControl([(SLOPE_RISING, "Rising"), (SLOPE_FALLING, "Falling")])
        self.add_row("Edge", self.slope)

        lvl_row = QHBoxLayout()
        self.level = EngSpinBox("V", -1000, 1000)
        self.level.set_step_function(lambda: self._src_scale / 10)
        self.level.setToolTip("Trigger threshold (wheel: 0.1 div steps)")
        self.fifty = small_button("50%", "Set the level to the middle of the current signal", 44)
        lvl_row.addWidget(self.level, 1)
        lvl_row.addWidget(self.fifty)
        row = QHBoxLayout()
        row.setSpacing(8)
        lb = label("Level", "muted")
        lb.setMinimumWidth(70)
        row.addWidget(lb)
        row.addLayout(lvl_row, 1)
        self.body_layout.addLayout(row)

        self.sweep = SegmentedControl([(SWEEP_AUTO, "Auto"), (SWEEP_NORMAL, "Normal")])
        self.sweep.setToolTip("Auto: free-run when no trigger occurs.  Normal: wait for a trigger.")
        self.add_row("Mode", self.sweep)

        self.coupling = SegmentedControl([("DC", "DC"), ("AC", "AC"), ("LFR", "LF rej"), ("HFR", "HF rej")])
        self.coupling.setToolTip(
            "Trigger path coupling (does not affect the displayed signal):\n"
            "DC – full signal;  AC – level relative to the signal mean;\n"
            "LF rej – ignore slow drift;  HF rej – low-pass filter the trigger path,\n"
            "which stops false triggers on ringing/noise (but delays fast edges).")
        self.add_row("Coupling", self.coupling)
        self.nrej = Switch("Noise reject")
        self.nrej.setToolTip("Adds hysteresis to the trigger comparator against noisy edges.")
        self.add_row("", self.nrej)

        self._src_scale = 1.0
        self.source.valueChanged.connect(self._emit)
        self.slope.valueChanged.connect(self._emit)
        self.level.editingFinished.connect(self._emit)
        self.sweep.valueChanged.connect(self._emit)
        self.coupling.valueChanged.connect(self._emit)
        self.nrej.toggled.connect(self._emit)
        self.fifty.clicked.connect(self.fiftyPercent.emit)

    def set_slope_icons(self, rising, falling) -> None:
        self.slope.set_icons({SLOPE_RISING: rising, SLOPE_FALLING: falling})

    def set_config(self, cfg: ScopeConfig) -> None:
        tr = cfg.trigger
        self._updating = True
        self.source.set_value(tr.source)
        self.slope.set_value(tr.slope)
        self.level.setValue(tr.level)
        self.sweep.set_value(tr.sweep)
        self.coupling.set_value(tr.coupling)
        self.nrej.setChecked(tr.noise_reject)
        if tr.source == SRC_CH1:
            self._src_scale = cfg.ch(1).scale
        elif tr.source == SRC_CH2:
            self._src_scale = cfg.ch(2).scale
        else:
            self._src_scale = 0.5
        self._updating = False

    def write_config(self, cfg: ScopeConfig) -> None:
        tr = cfg.trigger
        tr.source = self.source.value()
        tr.slope = self.slope.value()
        tr.level = float(self.level.value())
        tr.sweep = self.sweep.value()
        tr.coupling = self.coupling.value()
        tr.noise_reject = self.nrej.isChecked()

    def set_status(self, status: str) -> None:
        mapping = {
            "trig'd": ("run", "TRIG'D"),
            "auto": ("warn", "AUTO"),
            "wait": ("wait", "WAIT"),
            "idle": ("idle", "—"),
        }
        st, text = mapping.get(status, ("idle", status.upper()))
        self.status.set_state(st, text)


# ------------------------------------------------------------ measurements

MEAS_ROWS = [
    ("Vpp", "vpp", "V"),
    ("Max", "vmax", "V"),
    ("Min", "vmin", "V"),
    ("Mean", "vmean", "V"),
    ("RMS", "vrms", "V"),
    ("Freq", "freq", "Hz"),
    ("Period", "period", "s"),
]


class MeasurementPanel(Card):
    def __init__(self):
        super().__init__("Measurements")
        self.table = QTableWidget(len(MEAS_ROWS), 2)
        self.table.setObjectName("MeasTable")
        self.table.setHorizontalHeaderLabels(["CH1", "CH2"])
        self.table.setVerticalHeaderLabels([r[0] for r in MEAS_ROWS])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.table.verticalHeader().setDefaultSectionSize(22)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setFixedHeight(22 * len(MEAS_ROWS) + self.table.horizontalHeader().sizeHint().height() + 4)
        for r in range(len(MEAS_ROWS)):
            for c in range(2):
                it = QTableWidgetItem("—")
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, it)
        self.body_layout.addWidget(self.table)
        self.clip_label = label("", "muted")
        self.clip_label.setVisible(False)
        self.body_layout.addWidget(self.clip_label)
        self._font_set = False

    def set_channel_colors(self, c1: str, c2: str) -> None:
        from PySide6.QtGui import QColor

        for c, col in ((0, c1), (1, c2)):
            h = self.table.horizontalHeaderItem(c)
            if h is not None:
                h.setForeground(QColor(col))

    def update_measurements(self, meas: dict[int, Measurements]) -> None:
        clipped = []
        for c, n in enumerate((1, 2)):
            m = meas.get(n)
            for r, (_, attr, unit) in enumerate(MEAS_ROWS):
                text = "—" if m is None else fmt_or_dash(getattr(m, attr), unit)
                self.table.item(r, c).setText(text)
            if m is not None and m.clipped:
                clipped.append(f"CH{n}")
        self.clip_label.setVisible(bool(clipped))
        if clipped:
            self.clip_label.setText(f"⚠ {', '.join(clipped)} clipped — values may be wrong")


# ---------------------------------------------------------------- cursors


class CursorPanel(_Panel):
    def __init__(self):
        super().__init__("Cursors")
        self.mode = SegmentedControl([("off", "Off"), ("time", "Time"), ("volt", "Volt"), ("both", "Both")])
        self.add_row("Mode", self.mode)
        self.ref = SegmentedControl([(1, "CH1"), (2, "CH2")])
        self.add_row("Volts of", self.ref)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(2)
        self.vals: dict[str, object] = {}
        items = [("t1", "t₁"), ("t2", "t₂"), ("dt", "Δt"), ("f", "1/Δt"),
                 ("v1", "V₁"), ("v2", "V₂"), ("dv", "ΔV"), ("slew", "ΔV/Δt")]
        for i, (key, text) in enumerate(items):
            r, c = i % 4, (i // 4) * 2
            grid.addWidget(label(text, "muted"), r, c)
            v = label("—", "readout")
            v.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            grid.addWidget(v, r, c + 1)
            self.vals[key] = v
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        self.body_layout.addLayout(grid)
        self.mode.valueChanged.connect(self._emit)
        self.ref.valueChanged.connect(self._emit)

    def update_values(self, d: dict[str, float], mode: str) -> None:
        show_t = mode in ("time", "both")
        show_v = mode in ("volt", "both")
        def put(k, v, unit, on):
            self.vals[k].setText(fmt_or_dash(v, unit) if on else "—")
        put("t1", d["t1"], "s", show_t)
        put("t2", d["t2"], "s", show_t)
        put("dt", d["dt"], "s", show_t)
        put("f", (1 / d["dt"]) if d["dt"] else None, "Hz", show_t)
        put("v1", d["v1"], "V", show_v)
        put("v2", d["v2"], "V", show_v)
        put("dv", d["dv"], "V", show_v)
        put("slew", (d["dv"] / d["dt"]) if d["dt"] else None, "V/s", show_t and show_v)
