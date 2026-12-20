"""Main application window."""

from __future__ import annotations

import collections
import logging
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSettings, QSize, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import acquisition as acq
from .. import storage
from ..acquisition import AcquisitionWorker
from ..instrument.model import SRC_CH1, SRC_CH2, Frame, ScopeConfig
from ..measurements import measure_frame
from . import theme as th
from .panels import ChannelPanel, CursorPanel, HorizontalPanel, MeasurementPanel, TriggerPanel
from .scope_view import ScopeView
from .widgets import Pill, repolish

log = logging.getLogger(__name__)

STATE_PILL = {
    acq.DISCONNECTED: ("idle", "OFFLINE"),
    acq.CONNECTING: ("wait", "CONNECTING"),
    acq.STOPPED: ("stop", "STOP"),
    acq.RUNNING: ("run", "RUN"),
    acq.SINGLE: ("wait", "SINGLE"),
}

RECORD_LIMITS = [
    ("No limit", None, None),
    ("100 frames", 100, None),
    ("1 000 frames", 1000, None),
    ("10 000 frames", 10000, None),
    ("10 seconds", None, 10.0),
    ("1 minute", None, 60.0),
    ("10 minutes", None, 600.0),
]


def _scope_factory(simulate: bool):
    if simulate:
        from ..instrument.simulator import SimulatedScope

        return lambda: SimulatedScope()
    from ..instrument.scope import U2702A

    return lambda: U2702A()


class MainWindow(QMainWindow):
    def __init__(self, simulate: bool = False, theme_mode: str | None = None):
        super().__init__()
        self.simulate = simulate
        self.settings = QSettings("u2702a", "u2702a-scope")
        self.theme_mode = theme_mode or self.settings.value("theme_mode", "system")
        if self.theme_mode not in th.MODES:
            self.theme_mode = "system"
        self.theme = th.resolve(self.theme_mode)
        self.cfg = self._load_last_config()
        self.idn = ""
        self.latest: Frame | None = None
        self._dirty = False
        self._apply_seq = 0  # sequence number of the newest config sent to the worker
        self._frame_times: collections.deque[float] = collections.deque(maxlen=30)
        self.recorder: storage.FrameRecorder | None = None
        self._record_limit = RECORD_LIMITS[0]
        self._user_disconnected = False
        self._device_present = False
        self._icon_targets: list[tuple[object, str, str]] = []  # (widget, icon, color-token)

        self.setWindowTitle("U2702A Scope" + (" — simulator" if simulate else ""))
        self.resize(1360, 820)

        self._build_ui()
        self._build_shortcuts()

        self.worker = AcquisitionWorker(_scope_factory(simulate), self)
        self.worker.frameReady.connect(self._on_frame)
        self.worker.configApplied.connect(self._on_config_applied)
        self.worker.stateChanged.connect(self._on_state)
        self.worker.triggerStatus.connect(self.trigger_panel.set_status)
        self.worker.connected.connect(self._on_connected)
        self.worker.disconnected.connect(self._on_disconnected)
        self.worker.message.connect(self._on_message)
        self.worker.error.connect(self._on_error)
        self.worker.deepProgress.connect(self._on_deep_progress)
        self.worker.deepReady.connect(self._on_deep_ready)
        self.worker.deepFailed.connect(self._on_deep_failed)
        self.worker.start()
        self._deep_busy = False
        self.deep_viewers: list = []

        self._apply_debounce = QTimer(self, singleShot=True, interval=150)
        self._apply_debounce.timeout.connect(self._send_config)
        self._render_timer = QTimer(self, interval=16)
        self._render_timer.timeout.connect(self._render)
        self._render_timer.start()
        self._meas_timer = QTimer(self, interval=250)
        self._meas_timer.timeout.connect(self._update_measurements)
        self._meas_timer.start()
        self._hotplug_timer = QTimer(self, interval=1500)
        self._hotplug_timer.timeout.connect(self._check_hotplug)

        self._sync_panels(self.cfg)
        self.view.set_config(self.cfg)
        self.apply_theme()
        geo = self.settings.value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        hints = QGuiApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(lambda *_: self.theme_mode == "system" and self.apply_theme())

        self._on_state(acq.DISCONNECTED)
        QTimer.singleShot(100, self._initial_connect)

    # ================================================================== UI

    def _build_ui(self) -> None:
        tb = QToolBar("Main")
        tb.setObjectName("MainToolbar")
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setIconSize(QSize(18, 18))
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.addToolBar(Qt.TopToolBarArea, tb)
        self.toolbar = tb

        self.btn_connect = self._tool_button("Connect", "plug", "Connect to the scope / disconnect")
        self.btn_connect.clicked.connect(self._toggle_connect)
        tb.addWidget(self.btn_connect)
        tb.addSeparator()

        self.btn_run = QPushButton("Run")
        self.btn_run.setProperty("variant", "run")
        self.btn_run.setMinimumWidth(92)
        self.btn_run.setToolTip("Run / Stop continuous acquisition (Space)")
        self.btn_run.clicked.connect(self._toggle_run)
        tb.addWidget(self.btn_run)
        self.btn_single = self._tool_button("Single", "single", "Acquire one triggered record (S)")
        self.btn_single.clicked.connect(self._single)
        tb.addWidget(self.btn_single)
        tb.addSeparator()

        self.btn_save = self._tool_button("Save", "save", "Save the current waveform (Ctrl+S)")
        self.btn_save.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(self.btn_save)
        m.addAction("Waveform as CSV…", lambda: self.save_snapshot("csv"))
        m.addAction("Waveform as NumPy (.npz)…", lambda: self.save_snapshot("npz"))
        m.addAction("Screenshot (PNG)…", lambda: self.save_snapshot("png"))
        th.round_menu(m)
        self.btn_save.setMenu(m)
        tb.addWidget(self.btn_save)

        self.btn_record = self._tool_button("Record", "record", "Record consecutive frames (Ctrl+R)", color="danger")
        self.btn_record.setCheckable(True)
        self.btn_record.setPopupMode(QToolButton.MenuButtonPopup)
        rm = QMenu(self.btn_record)
        grp = QActionGroup(rm)
        for i, (text, nf, ns) in enumerate(RECORD_LIMITS):
            a = QAction(text, rm, checkable=True)
            a.setChecked(i == 0)
            a.triggered.connect(lambda _=False, lim=RECORD_LIMITS[i]: setattr(self, "_record_limit", lim))
            grp.addAction(a)
            rm.addAction(a)
        th.round_menu(rm)
        self.btn_record.setMenu(rm)
        self.btn_record.clicked.connect(self._toggle_record)
        tb.addWidget(self.btn_record)

        self.btn_deep = self._tool_button(
            "Deep memory", "memory",
            "Download the full acquisition memory (16 Mpts after Stop, 32 Mpts after Single,\n"
            "up to 500 MSa/s) and open it in a zoomable viewer")
        self.btn_deep.clicked.connect(self.fetch_deep)
        tb.addWidget(self.btn_deep)

        self.btn_presets = self._tool_button("Presets", "sliders", "Save / load scope settings")
        self.btn_presets.setPopupMode(QToolButton.InstantPopup)
        pm = QMenu(self.btn_presets)
        pm.addAction("Save settings preset…", self.save_preset)
        pm.addAction("Load settings preset…", self.load_preset)
        pm.addSeparator()
        pm.addAction("Reset to defaults", self.reset_defaults)
        th.round_menu(pm)
        self.btn_presets.setMenu(pm)
        tb.addWidget(self.btn_presets)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        self.conn_pill = Pill("Not connected", "idle")
        tb.addWidget(self.conn_pill)
        self.btn_theme = self._tool_button("", "monitor", "Theme: System / Light / Dark (Ctrl+Shift+T)")
        self.btn_theme.setToolButtonStyle(Qt.ToolButtonIconOnly)
        self.btn_theme.clicked.connect(self.cycle_theme)
        tb.addWidget(self.btn_theme)

        # central area
        central = QWidget()
        lay = QHBoxLayout(central)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)
        self.view = ScopeView()
        self.view.setMinimumSize(560, 360)
        self.view.wheelStep.connect(self._on_wheel)
        self.view.cursorsChanged.connect(self._update_cursors)
        lay.addWidget(self.view, 1)

        side = QWidget()
        side_lay = QVBoxLayout(side)
        side_lay.setContentsMargins(0, 0, 4, 0)
        side_lay.setSpacing(10)
        self.ch_panels = {1: ChannelPanel(1), 2: ChannelPanel(2)}
        self.h_panel = HorizontalPanel()
        self.trigger_panel = TriggerPanel()
        self.meas_panel = MeasurementPanel()
        self.cursor_panel = CursorPanel()
        self._config_panels = [self.ch_panels[1], self.ch_panels[2], self.h_panel, self.trigger_panel]
        for p in (self.h_panel, self.trigger_panel, self.ch_panels[1], self.ch_panels[2],
                  self.meas_panel, self.cursor_panel):
            side_lay.addWidget(p)
        side_lay.addStretch(1)
        for p in self._config_panels:
            p.changed.connect(self._on_panel_changed)
        self.trigger_panel.fiftyPercent.connect(self._trigger_fifty)
        self.cursor_panel.changed.connect(self._on_cursor_settings)
        self.meas_panel.toggle.setChecked(self.settings.value("meas_expanded", True, type=bool))
        self.cursor_panel.toggle.setChecked(self.settings.value("cursor_expanded", False, type=bool))

        scroll = QScrollArea()
        scroll.setWidget(side)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFixedWidth(350)
        lay.addWidget(scroll)
        self.setCentralWidget(central)

        sb = self.statusBar()
        self.lbl_fps = QLabel("")
        self.lbl_rec = QLabel("")
        sb.addPermanentWidget(self.lbl_rec)
        sb.addPermanentWidget(self.lbl_fps)

    def _tool_button(self, text: str, icon: str, tip: str, color: str = "text") -> QToolButton:
        b = QToolButton()
        b.setText(text)
        b.setToolTip(tip)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b.setCursor(Qt.PointingHandCursor)
        self._icon_targets.append((b, icon, color))
        return b

    def _build_shortcuts(self) -> None:
        for key, fn in (
            (Qt.Key_Space, self._toggle_run),
            (Qt.Key_S, self._single),
            (QKeySequence.Save, lambda: self.save_snapshot(None)),
            (QKeySequence("Ctrl+R"), self._toggle_record_shortcut),
            (QKeySequence("Ctrl+Shift+T"), self.cycle_theme),
        ):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.WindowShortcut)  # not inside the deep-memory viewers
            sc.activated.connect(fn)

    # =============================================================== theme

    def apply_theme(self) -> None:
        self.theme = th.resolve(self.theme_mode)
        th.apply(QApplication.instance(), self.theme)
        t = self.theme
        self.view.set_theme(t)
        for w, icon, token in self._icon_targets:
            color = getattr(t, token)
            w.setIcon(th.icon(icon, color))
        theme_icon = {"system": "monitor", "light": "sun", "dark": "moon"}[self.theme_mode]
        self.btn_theme.setIcon(th.icon(theme_icon, t.text))
        self.btn_theme.setToolTip(f"Theme: {self.theme_mode.capitalize()} (click to change, Ctrl+Shift+T)")
        self.btn_connect.setIcon(th.icon("unplug" if self.worker_connected() else "plug", t.text))
        self.btn_run.setIcon(th.icon("stop" if self._running() else "play", "#ffffff"))
        self.trigger_panel.set_slope_icons(th.icon("edge-rising", t.text), th.icon("edge-falling", t.text))
        for card in (self.ch_panels[1], self.ch_panels[2], self.h_panel, self.trigger_panel,
                     self.meas_panel, self.cursor_panel):
            card.set_icon_provider(lambda name, c=t.text_muted: th.icon(name, c, 14))
        self.meas_panel.set_channel_colors(t.ch1, t.ch2)
        self.view.set_config(self.cfg)
        for v in list(getattr(self, "deep_viewers", [])):
            try:
                v.set_theme(t)
            except RuntimeError:  # window already deleted
                self.deep_viewers.remove(v)

    def cycle_theme(self) -> None:
        modes = list(th.MODES)
        self.theme_mode = modes[(modes.index(self.theme_mode) + 1) % len(modes)]
        self.settings.setValue("theme_mode", self.theme_mode)
        self.apply_theme()
        self.statusBar().showMessage(f"Theme: {self.theme_mode}", 2000)

    # ========================================================== connection

    def worker_connected(self) -> bool:
        return getattr(self, "worker", None) is not None and self.worker.state not in (acq.DISCONNECTED, acq.CONNECTING)

    def _running(self) -> bool:
        return getattr(self, "worker", None) is not None and self.worker.state in (acq.RUNNING, acq.SINGLE)

    def _initial_connect(self) -> None:
        if self.simulate:
            self.connect_scope()
            return
        try:
            from ..transport.modeswitch import list_scopes

            found = list_scopes()
        except Exception as e:  # noqa: BLE001 - e.g. libusb missing
            self._on_error(f"USB not available: {e}")
            found = []
        self._device_present = bool(found)
        if found:
            self.connect_scope()
        else:
            self.view.set_center_message("No U2702A found.\nPlug in the scope — it will connect automatically.")
        self._hotplug_timer.start()

    def _check_hotplug(self) -> None:
        if self.simulate or self.worker.state != acq.DISCONNECTED:
            return
        try:
            from ..transport.modeswitch import scope_present

            present = scope_present()
        except Exception:  # noqa: BLE001
            return
        if present and not self._device_present and not self._user_disconnected:
            self.connect_scope()
        self._device_present = present

    def connect_scope(self) -> None:
        self._user_disconnected = False
        self.view.set_center_message("Connecting…")
        self.worker.cmd_connect(self.cfg, autorun=True)

    def _toggle_connect(self) -> None:
        if self.worker.state == acq.DISCONNECTED:
            self.connect_scope()
        elif self.worker.state != acq.CONNECTING:
            self._user_disconnected = True
            if self.recorder is not None:
                self._finish_recording()
            self.worker.cmd_disconnect()

    def _on_connected(self, idn: str) -> None:
        self.idn = idn
        parts = [p.strip() for p in idn.split(",")]
        model = parts[1] if len(parts) > 1 else "U2702A"
        serial = parts[2] if len(parts) > 2 else ""
        self.conn_pill.set_state("ok", f"●  {model} · {serial}")
        self.conn_pill.setToolTip(idn)
        self.btn_connect.setText("Disconnect")
        self.btn_connect.setIcon(th.icon("unplug", self.theme.text))
        self.view.set_center_message("")
        self.statusBar().showMessage(f"Connected to {idn}", 4000)

    def _on_disconnected(self, reason: str) -> None:
        if self._deep_busy:
            self._deep_done()
        self.conn_pill.set_state("idle", "Not connected")
        self.btn_connect.setText("Connect")
        self.btn_connect.setIcon(th.icon("plug", self.theme.text))
        if self.recorder is not None:
            self._finish_recording()
        if reason == "user":
            self.view.set_center_message("Disconnected.")
        elif reason not in ("shutdown",):
            self.view.set_center_message(f"Not connected ({reason}).\nPress Connect to retry.")
        self.lbl_fps.setText("")

    def _on_message(self, msg: str) -> None:
        self.statusBar().showMessage(msg, 5000)
        if self.worker.state == acq.CONNECTING:
            self.view.set_center_message(msg)

    def _on_error(self, msg: str) -> None:
        log.warning(msg)
        self.statusBar().showMessage(f"⚠ {msg}", 8000)
        if "permission" in msg.lower() or "udev" in msg.lower():
            self.view.set_center_message(
                "No permission to access the scope.\n"
                "Install udev/70-agilent-u2702a.rules (see README) and replug it."
            )

    def _on_state(self, state: str) -> None:
        pill_state, text = STATE_PILL.get(state, ("idle", state.upper()))
        self.view.set_state(pill_state, text)
        running = state in (acq.RUNNING, acq.SINGLE)
        connected = state not in (acq.DISCONNECTED, acq.CONNECTING)
        self.btn_run.setText("Stop" if running else "Run")
        self.btn_run.setProperty("variant", "stop" if running else "run")
        repolish(self.btn_run)
        self.btn_run.setIcon(th.icon("stop" if running else "play", "#ffffff"))
        for w in (self.btn_run, self.btn_single, self.btn_record):
            w.setEnabled(connected and not getattr(self, "_deep_busy", False))
        self.btn_deep.setEnabled(state == acq.STOPPED and not getattr(self, "_deep_busy", False))
        self.btn_connect.setEnabled(state != acq.CONNECTING)
        if not running:
            self.lbl_fps.setText("")
            if self.trigger_panel.status.text() == "WAIT":
                self.trigger_panel.set_status("idle")

    # ======================================================= acquisition

    def _toggle_run(self) -> None:
        if self.worker.state in (acq.RUNNING, acq.SINGLE):  # also cancels a pending single shot
            self.worker.cmd_stop()
        elif self.worker_connected():
            self.worker.cmd_run()

    def _single(self) -> None:
        if self.worker_connected():
            self.worker.cmd_single()

    def _on_frame(self, frame: Frame) -> None:
        self.latest = frame
        self._dirty = True
        self._frame_times.append(time.monotonic())
        if self.recorder is not None:
            try:
                stored = self.recorder.add(frame)
            except ValueError as e:
                self._on_error(f"Recording stopped: {e}")
                self._finish_recording()
                return
            if not stored or self.recorder.is_full:
                self._finish_recording()
            else:
                self._update_record_label()

    def _render(self) -> None:
        if self._dirty and self.latest is not None:
            self._dirty = False
            self.view.show_frame(self.latest)
            if len(self._frame_times) >= 2 and self.worker.state == acq.RUNNING:
                span = self._frame_times[-1] - self._frame_times[0]
                if span > 0:
                    self.lbl_fps.setText(f"{(len(self._frame_times) - 1) / span:.1f} frames/s")

    def _update_measurements(self) -> None:
        # time-limited recordings must also end when no frames arrive (Normal mode, Stop)
        if self.recorder is not None and getattr(self, "_record_deadline", None) and \
                time.monotonic() > self._record_deadline + 0.5:
            self._finish_recording()
        if self.latest is None:
            self.meas_panel.update_measurements({})
            return
        if self.meas_panel.toggle.isChecked():
            self.meas_panel.update_measurements(measure_frame(self.latest))

    # ====================================================== configuration

    def _load_last_config(self) -> ScopeConfig:
        s = self.settings.value("config")
        if s:
            try:
                return ScopeConfig.from_json(s)
            except Exception:  # noqa: BLE001
                pass
        return ScopeConfig()

    def _sync_panels(self, cfg: ScopeConfig) -> None:
        for p in self._config_panels:
            p.set_config(cfg)

    def _on_panel_changed(self) -> None:
        cfg = self.cfg.copy()
        for p in self._config_panels:
            p.write_config(cfg)
        # a probe change rescales the channel's volts; keep the trigger level on
        # the same BNC voltage (i.e. the same place on the signal)
        src = {SRC_CH1: 1, SRC_CH2: 2}.get(cfg.trigger.source)
        if src and cfg.ch(src).probe != self.cfg.ch(src).probe and cfg.trigger.level == self.cfg.trigger.level:
            cfg.trigger.level *= cfg.ch(src).probe / self.cfg.ch(src).probe
            self.trigger_panel.set_config(cfg)
        self.cfg = cfg
        self.h_panel.set_enabled_count(len(cfg.enabled_channels()))
        self.trigger_panel._src_scale = (cfg.ch(1).scale if cfg.trigger.source == SRC_CH1
                                         else cfg.ch(2).scale if cfg.trigger.source == SRC_CH2 else 0.5)
        self.view.set_config(cfg)
        self._update_cursors()
        self._apply_debounce.start()

    def _send_config(self) -> None:
        self._apply_seq += 1
        self.worker.cmd_apply(self.cfg, self._apply_seq)

    def _on_config_applied(self, eff: ScopeConfig, seq: int = 0) -> None:
        # only adopt the scope's values once it has caught up with our newest request
        if seq >= self._apply_seq and not self._apply_debounce.isActive():
            self.cfg = eff
            self._sync_panels(eff)
            self.view.set_config(eff)
            self._update_cursors()

    def _apply_config(self, cfg: ScopeConfig) -> None:
        """Replace the whole configuration (presets / reset)."""
        self.cfg = cfg.copy()
        self._sync_panels(self.cfg)
        self.view.set_config(self.cfg)
        self._apply_debounce.start()

    def _on_wheel(self, steps: int, mods) -> None:
        if mods & Qt.ShiftModifier:
            n = self.view.active_channel
            if self.ch_panels[n].vdiv.isEnabled():
                self.ch_panels[n].vdiv.step(-steps)
        elif self.h_panel.tdiv.isEnabled():  # locked while recording
            self.h_panel.tdiv.step(-steps)

    def _trigger_fifty(self) -> None:
        f = self.latest
        src = {SRC_CH1: 1, SRC_CH2: 2}.get(self.cfg.trigger.source)
        if f is None or src is None or src not in f.volts:
            self.statusBar().showMessage("50% needs a live signal on the trigger source channel", 3000)
            return
        v = f.volts[src]
        self.trigger_panel.level.setValue(float((v.max() + v.min()) / 2))
        self._on_panel_changed()

    # ============================================================ cursors

    def _on_cursor_settings(self) -> None:
        self.view.set_cursor_mode(self.cursor_panel.mode.value())
        self._update_cursors()

    def _update_cursors(self) -> None:
        mode = self.cursor_panel.mode.value()
        ref = self.cursor_panel.ref.value() or 1
        self.cursor_panel.update_values(self.view.cursor_values(ref), mode)

    # ============================================================= saving

    def _save_dir(self) -> str:
        d = self.settings.value("save_dir")
        if not d or not Path(d).is_dir():
            d = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or str(Path.home())
        return d

    def _ask_path(self, title: str, kind: str | None, stem: str) -> tuple[str, str] | None:
        filters = {
            "csv": "CSV (*.csv)",
            "npz": "NumPy archive (*.npz)",
            "png": "PNG image (*.png)",
        }
        kinds = [kind] if kind else ["csv", "npz", "png"]
        default = str(Path(self._save_dir()) / f"{stem}.{kinds[0]}")
        path, chosen = QFileDialog.getSaveFileName(self, title, default, ";;".join(filters[k] for k in kinds))
        if not path:
            return None
        ext = Path(path).suffix.lower().lstrip(".")
        if ext not in kinds:
            ext = next(k for k in kinds if filters[k] == chosen) if chosen else kinds[0]
            path = f"{path}.{ext}"
        self.settings.setValue("save_dir", str(Path(path).parent))
        return path, ext

    def save_snapshot(self, kind: str | None) -> None:
        if kind != "png" and self.latest is None:
            QMessageBox.information(self, "Nothing to save", "No waveform has been acquired yet.")
            return
        stem = datetime.now().strftime("u2702a_%Y%m%d_%H%M%S")
        res = self._ask_path("Save waveform", kind, stem)
        if res is None:
            return
        path, ext = res
        try:
            if ext == "csv":
                storage.save_csv(path, self.latest, self.idn)
            elif ext == "npz":
                storage.save_npz(path, self.latest, self.idn)
            else:
                self._save_png(path)
            self.statusBar().showMessage(f"Saved {path}", 5000)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Save failed", str(e))

    def _save_png(self, path: str) -> None:
        dpr = 2.0
        pm = QPixmap(self.view.size() * dpr)
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        # QGraphicsView.render() renders the scene only; QWidget.render() includes overlays
        QWidget.render(self.view, pm)
        if not pm.save(path, "PNG"):
            raise OSError(f"could not write {path}")

    def save_preset(self) -> None:
        default = str(Path(self._save_dir()) / "u2702a_preset.json")
        path, _ = QFileDialog.getSaveFileName(self, "Save settings preset", default, "Preset (*.json)")
        if not path:
            return
        if not path.endswith(".json"):
            path += ".json"
        storage.save_preset(path, self.cfg)
        self.settings.setValue("save_dir", str(Path(path).parent))
        self.statusBar().showMessage(f"Preset saved: {path}", 4000)

    def load_preset(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Load settings preset", self._save_dir(), "Preset (*.json)")
        if not path:
            return
        try:
            cfg = storage.load_preset(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Invalid preset", str(e))
            return
        if self.recorder is not None:
            self._finish_recording()
        self._apply_config(cfg)
        self.statusBar().showMessage(f"Preset loaded: {path}", 4000)

    def reset_defaults(self) -> None:
        if self.recorder is not None:
            self._finish_recording()
        self._apply_config(ScopeConfig())

    # ========================================================== recording

    def _toggle_record_shortcut(self) -> None:
        if self.btn_record.isEnabled():
            self.btn_record.setChecked(not self.btn_record.isChecked())
            self._toggle_record()

    def _toggle_record(self) -> None:
        if self.btn_record.isChecked():
            if self.recorder is not None:
                return
            _, nf, ns = self._record_limit
            self.recorder = storage.FrameRecorder(max_frames=nf, max_seconds=ns)
            self._record_deadline = time.monotonic() + ns if ns else None
            for p in (self.ch_panels[1], self.ch_panels[2], self.h_panel):
                p.set_record_locked(True)
            self.btn_presets.setEnabled(False)
            if self.worker.state != acq.RUNNING:
                self.worker.cmd_run()
            self._update_record_label()
        else:
            self._finish_recording()

    def _update_record_label(self) -> None:
        r = self.recorder
        if r is None:
            self.lbl_rec.setText("")
            self.btn_record.setText("Record")
            return
        self.btn_record.setText(f"{r.count} frames")
        self.lbl_rec.setText(f"● REC  {r.count} frames · {r.duration:.1f} s")

    def _finish_recording(self) -> None:
        rec, self.recorder = self.recorder, None
        self.btn_record.setChecked(False)
        for p in (self.ch_panels[1], self.ch_panels[2], self.h_panel):
            p.set_record_locked(False)
        self.btn_presets.setEnabled(True)
        self._update_record_label()
        if rec is None or rec.count == 0:
            return
        QTimer.singleShot(0, lambda: self._save_recording(rec))

    def _save_recording(self, rec: storage.FrameRecorder) -> None:
        stem = datetime.now().strftime("u2702a_rec_%Y%m%d_%H%M%S")
        while True:
            default = str(Path(self._save_dir()) / f"{stem}.npz")
            path, chosen = QFileDialog.getSaveFileName(
                self, f"Save recording ({rec.count} frames)", default, "NumPy archive (*.npz);;CSV (*.csv)")
            if path:
                break
            if QMessageBox.question(self, "Discard recording?",
                                    f"Discard the recording of {rec.count} frames?") == QMessageBox.Yes:
                return
        ext = Path(path).suffix.lower()
        if ext not in (".npz", ".csv"):
            ext = ".csv" if chosen.startswith("CSV") else ".npz"
            path += ext
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            (rec.save_csv if ext == ".csv" else rec.save_npz)(path, self.idn)
            self.settings.setValue("save_dir", str(Path(path).parent))
            self.statusBar().showMessage(f"Saved {rec.count} frames to {path}", 6000)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Save failed", str(e))
        finally:
            QApplication.restoreOverrideCursor()

    # ======================================================== deep memory

    def fetch_deep(self) -> None:
        if self.worker.state != acq.STOPPED or self._deep_busy:
            return
        n_ch = max(1, len(self.cfg.enabled_channels()))
        secs = (9.5 if getattr(self.worker.scope, "_last_cmd", "") == "single" else 4.7) * n_ch
        self._deep_busy = True
        self._on_state(self.worker.state)
        self.view.set_center_message(f"Downloading deep memory… (≈{secs:.0f} s)")
        self.worker.cmd_fetch_deep(None)  # channels of the acquisition in memory

    def _on_deep_progress(self, got: int, total: int) -> None:
        pct = 100 * got / max(1, total)
        self.view.set_center_message(f"Downloading deep memory… {pct:.0f} %")
        self.statusBar().showMessage(f"Deep memory: {got / 1e6:.1f} / {total / 1e6:.1f} Mpts", 2000)

    def _deep_done(self) -> None:
        self._deep_busy = False
        self.view.set_center_message("")
        self._on_state(self.worker.state)

    def _on_deep_failed(self, msg: str) -> None:
        self._deep_done()
        QMessageBox.warning(self, "Deep memory", f"Download failed:\n{msg}")

    def _on_deep_ready(self, rec) -> None:
        from .deep_view import DeepViewer

        self._deep_done()
        viewer = DeepViewer(rec, self.theme, self.idn, save_dir=self._save_dir())
        viewer.setAttribute(Qt.WA_DeleteOnClose)  # frees the (large) record when closed
        viewer.closed.connect(lambda v: v in self.deep_viewers and self.deep_viewers.remove(v))
        viewer.saveDirChanged.connect(lambda d: self.settings.setValue("save_dir", d))
        self.deep_viewers.append(viewer)
        viewer.show()
        self.statusBar().showMessage(
            f"Deep memory: {rec.n_points / 1e6:.1f} Mpts × {len(rec.channels)} ch at {rec.sample_rate / 1e6:.0f} MSa/s", 6000)

    # ============================================================== close

    def closeEvent(self, ev):  # noqa: N802
        if self.recorder is not None and self.recorder.count:
            rec, self.recorder = self.recorder, None
            self._save_recording(rec)
        self.settings.setValue("config", self.cfg.to_json())
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("meas_expanded", self.meas_panel.toggle.isChecked())
        self.settings.setValue("cursor_expanded", self.cursor_panel.toggle.isChecked())
        self._render_timer.stop()
        self._hotplug_timer.stop()
        for v in list(self.deep_viewers):
            try:
                v.close()
            except RuntimeError:
                pass
        self.statusBar().showMessage("Closing…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.worker.shutdown()  # cancels long operations, then waits for the thread
        finally:
            QApplication.restoreOverrideCursor()
        super().closeEvent(ev)
