"""Background acquisition thread.

The worker thread is the *only* code that talks to the instrument. The GUI
sends commands through the thread-safe ``cmd_*`` methods; results come back as
Qt signals (delivered queued into the GUI thread).
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable

from PySide6.QtCore import QThread, Signal

from .instrument.model import ScopeConfig
from .instrument.scope import ScopeBase

log = logging.getLogger(__name__)

# acquisition states
DISCONNECTED = "disconnected"
CONNECTING = "connecting"
STOPPED = "stopped"
RUNNING = "running"
SINGLE = "single"

# trigger indicator
TRIG_TRIGGERED = "trig'd"
TRIG_AUTO = "auto"
TRIG_WAIT = "wait"
TRIG_IDLE = "idle"

POLL_SLEEP_S = 0.003
MAX_CONSECUTIVE_ERRORS = 3


class AcquisitionWorker(QThread):
    frameReady = Signal(object)  # Frame
    configApplied = Signal(object)  # effective ScopeConfig
    stateChanged = Signal(str)
    triggerStatus = Signal(str)
    connected = Signal(str)  # IDN
    disconnected = Signal(str)  # reason
    message = Signal(str)
    error = Signal(str)
    deepProgress = Signal(int, int)  # received, total samples
    deepReady = Signal(object)  # DeepRecord
    deepFailed = Signal(str)

    def __init__(self, scope_factory: Callable[[], ScopeBase], parent=None):
        super().__init__(parent)
        self._factory = scope_factory
        self._q: queue.Queue = queue.Queue()
        self._pending_cfg: ScopeConfig | None = None
        self._cfg_lock = threading.Lock()
        self._quit = False
        self.scope: ScopeBase | None = None
        self.state = DISCONNECTED
        self._trig = TRIG_IDLE
        self._last_frame_t = 0.0
        self._discard = 0
        self._errors = 0
        self._config = ScopeConfig()
        self._last_payload = None
        self._single_got = False
        self._single_last_t = 0.0

    # ------------------------------------------------------------------ API
    # (thread-safe, called from the GUI thread)

    def cmd_connect(self, cfg: ScopeConfig | None = None, autorun: bool = True) -> None:
        self._q.put(("connect", (cfg, autorun)))

    def cmd_disconnect(self) -> None:
        self._q.put(("disconnect", None))

    def cmd_apply(self, cfg: ScopeConfig) -> None:
        """Queue a configuration; rapid successive calls are coalesced."""
        with self._cfg_lock:
            self._pending_cfg = cfg.copy()
        self._q.put(("apply", None))

    def cmd_run(self) -> None:
        self._q.put(("run", None))

    def cmd_stop(self) -> None:
        self._q.put(("stop", None))

    def cmd_single(self) -> None:
        self._q.put(("single", None))

    def cmd_fetch_deep(self, channels: list[int] | None = None) -> None:
        """Download the deep memory (only while stopped). Emits deepProgress/deepReady."""
        self._q.put(("deep", channels))

    def shutdown(self, timeout_ms: int = 3000) -> None:
        self._quit = True
        self._q.put(("quit", None))
        self.wait(timeout_ms)

    # ------------------------------------------------------------- internals

    def _set_state(self, s: str) -> None:
        if s != self.state:
            self.state = s
            self.stateChanged.emit(s)

    def _set_trig(self, s: str) -> None:
        if s != self._trig:
            self._trig = s
            self.triggerStatus.emit(s)

    def run(self) -> None:  # QThread entry point
        while not self._quit:
            acquiring = self.state in (RUNNING, SINGLE)
            try:
                item = self._q.get(timeout=0 if acquiring else 0.1)
            except queue.Empty:
                item = None
            if item is not None:
                self._handle(*item)
                continue  # drain the queue before polling again
            if acquiring:
                self._poll()
        self._do_disconnect("shutdown", emit=False)

    def _handle(self, cmd: str, arg) -> None:
        try:
            if cmd == "connect":
                self._do_connect(*arg)
            elif cmd == "disconnect":
                self._do_disconnect("user")
            elif cmd == "quit":
                self._quit = True
            elif self.scope is None:
                if cmd == "apply":  # remember config for the next connect
                    with self._cfg_lock:
                        if self._pending_cfg is not None:
                            self._config, self._pending_cfg = self._pending_cfg, None
                return
            elif cmd == "apply":
                self._do_apply()
            elif cmd == "run":
                self.scope.run()
                self._discard = 0
                self._last_frame_t = time.monotonic()
                self._set_state(RUNNING)
            elif cmd == "stop":
                self.scope.stop()
                self._set_state(STOPPED)
                self._set_trig(TRIG_IDLE)
            elif cmd == "single":
                self.scope.single()
                self._discard = 0
                self._single_got = False
                self._last_frame_t = time.monotonic()
                self._set_state(SINGLE)
                self._set_trig(TRIG_WAIT)
            elif cmd == "deep":
                self._do_deep(arg)
        except Exception as e:  # noqa: BLE001
            self._on_io_error(e, context=cmd)

    def _do_connect(self, cfg: ScopeConfig | None, autorun: bool) -> None:
        if self.scope is not None:
            self._do_disconnect("reconnect", emit=False)
        self._set_state(CONNECTING)
        if cfg is not None:
            self._config = cfg.copy()
        try:
            scope = self._factory()
            scope.connect(progress=self.message.emit)
            self.scope = scope
            self.message.emit("Applying settings…")
            eff = scope.apply(self._config, full=True)
            self._config = eff
            self._errors = 0
            self.connected.emit(scope.idn)
            self.configApplied.emit(eff)
            self._set_state(STOPPED)
            if autorun:
                self._handle("run", None)
            else:
                scope.stop()
        except Exception as e:  # noqa: BLE001
            log.exception("connect failed")
            self.scope = None
            self._set_state(DISCONNECTED)
            self.error.emit(f"Connection failed: {e}")
            self.disconnected.emit(str(e))

    def _do_disconnect(self, reason: str, emit: bool = True) -> None:
        if self.scope is not None:
            try:
                if reason in ("user", "shutdown"):
                    self.scope.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.scope.close()
            except Exception:  # noqa: BLE001
                pass
            self.scope = None
        self._set_trig(TRIG_IDLE)
        self._set_state(DISCONNECTED)
        if emit:
            self.disconnected.emit(reason)

    def _do_apply(self) -> None:
        with self._cfg_lock:
            cfg, self._pending_cfg = self._pending_cfg, None
        if cfg is None:
            return
        eff = self.scope.apply(cfg)
        self._config = eff
        self.configApplied.emit(eff)
        if self.state in (RUNNING, SINGLE) and not self.scope.simulated:
            # a record captured with the old settings may still be queued
            self._discard = 1
        self._last_frame_t = time.monotonic()

    def _finish_single(self) -> None:
        self._set_state(STOPPED)

    def _poll(self) -> None:
        try:
            frame = self.scope.fetch()
        except Exception as e:  # noqa: BLE001
            self._on_io_error(e, context="fetch")
            return
        self._errors = 0
        now = time.monotonic()
        window = 10 * self._config.timebase.scale
        # The firmware repeats the last record once acquisition has stopped;
        # after :SINGLE it delivers two distinct records, then repeats the last.
        duplicate = frame is not None and frame.payload_id == self._last_payload and frame.payload_id != 0
        if frame is None or duplicate:
            if self.state == SINGLE and self._single_got and (
                duplicate or now - self._single_last_t > 0.3 + 2 * window
            ):
                self._finish_single()
                return
            if frame is None and now - self._last_frame_t > max(0.3, 3 * window + 0.1):
                self._set_trig(TRIG_WAIT)  # no new record for a while
            time.sleep(POLL_SLEEP_S)
            return
        self._last_payload = frame.payload_id
        if self._discard > 0:
            self._discard -= 1
            return
        self._last_frame_t = now
        self._set_trig(TRIG_AUTO if frame.auto_triggered else TRIG_TRIGGERED)
        self.frameReady.emit(frame)
        if self.state == SINGLE:
            self._single_got = True
            self._single_last_t = now

    def _do_deep(self, channels: list[int] | None) -> None:
        if self.state != STOPPED:
            self.deepFailed.emit("Stop the acquisition (or take a single shot) first.")
            return
        self.message.emit("Downloading deep memory…")
        try:
            rec = self.scope.fetch_deep(channels, progress=lambda got, tot: self.deepProgress.emit(got, tot))
        except Exception as e:  # noqa: BLE001
            log.exception("deep memory download failed")
            self.deepFailed.emit(str(e))
            if self.scope is not None and getattr(self.scope, "tmc", None) is not None:
                try:
                    self.scope.tmc.clear()
                except Exception:  # noqa: BLE001
                    pass
            return
        self.deepReady.emit(rec)

    def _on_io_error(self, e: Exception, context: str) -> None:
        log.warning("I/O error during %s: %s", context, e)
        if _is_device_gone(e):
            self.error.emit("Scope disconnected")
            self._do_disconnect("device lost")
            return
        self._errors += 1
        if self.scope is not None and hasattr(self.scope, "tmc") and self.scope.tmc is not None:
            try:
                self.scope.tmc.clear()
            except Exception:  # noqa: BLE001
                pass
        if self._errors >= MAX_CONSECUTIVE_ERRORS:
            self.error.emit(f"Repeated I/O errors ({e}); disconnecting")
            self._do_disconnect("I/O errors")
        else:
            self.error.emit(f"{context}: {e}")


def _is_device_gone(e: Exception) -> bool:
    try:
        import usb.core

        if isinstance(e, usb.core.USBError) and getattr(e, "errno", None) in (19, 5):
            return True
    except ImportError:  # pragma: no cover
        pass
    msg = str(e).lower()
    return "no such device" in msg or "entity not found" in msg


__all__ = [
    "AcquisitionWorker",
    "DISCONNECTED", "CONNECTING", "STOPPED", "RUNNING", "SINGLE",
    "TRIG_TRIGGERED", "TRIG_AUTO", "TRIG_WAIT", "TRIG_IDLE",
]
