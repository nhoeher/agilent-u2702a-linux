"""Reusable styled widgets (styling comes from theme.stylesheet())."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..instrument.tables import eng, nearest, parse_eng


def repolish(w: QWidget) -> None:
    """Re-evaluate the stylesheet after a dynamic property change."""
    st = w.style()
    st.unpolish(w)
    st.polish(w)
    w.update()


def small_button(text: str, tip: str = "", width: int = 34) -> QPushButton:
    """Compact ghost button (e.g. "0", "50%") placed next to an input."""
    b = QPushButton(text)
    b.setProperty("variant", "ghost")
    b.setStyleSheet("padding: 2px 4px;")
    b.setFixedWidth(width)
    b.setToolTip(tip)
    b.setCursor(Qt.PointingHandCursor)
    return b


def label(text: str = "", role: str | None = None, parent: QWidget | None = None) -> QLabel:
    lb = QLabel(text, parent)
    if role:
        lb.setProperty("role", role)
    return lb


class Card(QFrame):
    """Rounded panel with a title row and collapsible body."""

    def __init__(self, title: str, channel: int | None = None, collapsible: bool = True, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        if channel is not None:
            self.setProperty("channel", str(channel))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 12)
        outer.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.toggle = QToolButton()
        self.toggle.setObjectName("CardToggle")
        self.toggle.setCheckable(True)
        self.toggle.setChecked(True)
        self.toggle.setVisible(collapsible)
        self.toggle.setIconSize(QSize(14, 14))
        self.toggle.toggled.connect(self._on_toggle)
        self.title = QLabel(title)
        self.title.setObjectName("CardTitle")
        head.addWidget(self.toggle)
        head.addWidget(self.title)
        head.addStretch(1)
        self.header_right = QHBoxLayout()
        self.header_right.setSpacing(6)
        head.addLayout(self.header_right)
        outer.addLayout(head)

        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(8)
        outer.addWidget(self.body)
        self._icon_fn: Callable[[str], object] | None = None

    def set_icon_provider(self, fn: Callable[[str], object]) -> None:
        """fn(name) -> QIcon; used for the collapse chevron."""
        self._icon_fn = fn
        self._update_chevron()

    def _update_chevron(self) -> None:
        if self._icon_fn:
            self.toggle.setIcon(self._icon_fn("chevron-down" if self.toggle.isChecked() else "chevron-right"))

    def _on_toggle(self, expanded: bool) -> None:
        self.body.setVisible(expanded)
        self._update_chevron()

    def add_row(self, text: str, widget: QWidget, stretch: bool = True) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        lb = label(text, "muted")
        lb.setMinimumWidth(70)
        row.addWidget(lb)
        row.addWidget(widget, 1 if stretch else 0)
        if not stretch:
            row.addStretch(1)
        self.body_layout.addLayout(row)
        return row


class Switch(QCheckBox):
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setProperty("role", "switch")
        self.setCursor(Qt.PointingHandCursor)


class SegmentedControl(QFrame):
    """Exclusive button group that looks like an iOS/macOS segmented control."""

    valueChanged = Signal(object)

    def __init__(self, options: Sequence[tuple[object, str]], parent=None):
        super().__init__(parent)
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)  # the QSS padding provides the inset
        lay.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[object, QPushButton] = {}
        self._values: list[object] = []
        for i, (value, text) in enumerate(options):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setProperty("segment", "true")
            b.setCursor(Qt.PointingHandCursor)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self._group.addButton(b, i)
            lay.addWidget(b)
            self._buttons[value] = b
            self._values.append(value)
        if self._values:
            self._buttons[self._values[0]].setChecked(True)
        self._group.idClicked.connect(lambda i: self.valueChanged.emit(self._values[i]))

    def value(self):
        i = self._group.checkedId()
        return self._values[i] if i >= 0 else None

    def set_value(self, value) -> None:
        b = self._buttons.get(value)
        if b is not None and not b.isChecked():
            b.setChecked(True)

    def button(self, value) -> QPushButton:
        return self._buttons[value]

    def set_icons(self, icons: dict) -> None:
        for value, ic in icons.items():
            if value in self._buttons:
                self._buttons[value].setIcon(ic)
                self._buttons[value].setIconSize(QSize(18, 18))


class Pill(QLabel):
    def __init__(self, text: str = "", state: str = "idle", parent=None):
        super().__init__(text, parent)
        self.setObjectName("Pill")
        self.setAlignment(Qt.AlignCenter)
        self.set_state(state, text)

    def set_state(self, state: str, text: str | None = None) -> None:
        if text is not None:
            self.setText(text)
        if self.property("state") != state:
            self.setProperty("state", state)
            repolish(self)


class _EngValidator(QValidator):
    def __init__(self, unit: str, parent=None):
        super().__init__(parent)
        self.unit = unit

    def validate(self, text, pos):
        t = text.strip()
        if not t or t in ("-", "+", ".", "-.", "+."):
            return QValidator.Intermediate, text, pos
        try:
            parse_eng(t, self.unit)
            return QValidator.Acceptable, text, pos
        except ValueError:
            # allow typing a prefix/unit in progress
            if any(ch.isdigit() for ch in t):
                return QValidator.Intermediate, text, pos
            return QValidator.Invalid, text, pos


class EngSpinBox(QDoubleSpinBox):
    """Spin box with SI-prefix display/entry ("2.5 mV", "100u") and adaptive steps."""

    def __init__(self, unit: str = "", minimum: float = -1e9, maximum: float = 1e9, parent=None):
        super().__init__(parent)
        self.unit = unit
        self._step_fn = None
        self._validator = _EngValidator(unit, self)
        self.setDecimals(15)
        self.setRange(minimum, maximum)
        self.setKeyboardTracking(False)
        self.setAccelerated(True)
        # NB: no setButtonSymbols(NoButtons): combined with the app QSS it collapses
        # the editor to 1 px; the stylesheet hides the arrow buttons instead.
        self._step_fn: Callable[[], float] | None = None
        self._validator = _EngValidator(unit, self)
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setProperty("role", "readout")

    def set_step_function(self, fn: Callable[[], float]) -> None:
        self._step_fn = fn

    def textFromValue(self, v: float) -> str:  # noqa: N802
        return eng(v, self.unit, digits=4)

    def valueFromText(self, text: str) -> float:  # noqa: N802
        try:
            return parse_eng(text, self.unit)
        except ValueError:
            return self.value()

    def validate(self, text, pos):
        return self._validator.validate(text, pos)

    def fixup(self, text):
        return self.textFromValue(self.value())

    def stepBy(self, steps: int) -> None:  # noqa: N802
        step = self._step_fn() if self._step_fn else self.singleStep()
        v = self.value() + steps * step
        if step > 0:
            v = round(v / step) * step  # snap to the step grid
        if abs(v) < step * 1e-6:
            v = 0.0
        self.setValue(v)
        self.editingFinished.emit()


class ValueCombo(QComboBox):
    """Combo box over a list of numeric values with formatted labels."""

    valueChanged = Signal(float)

    def __init__(self, formatter: Callable[[float], str], parent=None):
        super().__init__(parent)
        self._fmt = formatter
        self._values: list[float] = []
        self.setProperty("role", "readout")
        self.currentIndexChanged.connect(self._emit)
        self.setMaxVisibleItems(16)

    def set_values(self, values: Sequence[float], labels: Sequence[str] | None = None) -> None:
        cur = self.value()
        self.blockSignals(True)
        self.clear()
        self._values = list(values)
        for i, v in enumerate(self._values):
            self.addItem(labels[i] if labels else self._fmt(v))
        self.blockSignals(False)
        if cur is not None and self._values:
            self.set_value(cur)

    def value(self) -> float | None:
        i = self.currentIndex()
        return self._values[i] if 0 <= i < len(self._values) else None

    def set_value(self, v: float) -> None:
        if not self._values:
            return
        target = nearest(self._values, v) if v > 0 else self._values[0]
        i = self._values.index(target)
        if i != self.currentIndex():
            self.blockSignals(True)
            self.setCurrentIndex(i)
            self.blockSignals(False)

    def step(self, delta: int) -> None:
        i = max(0, min(len(self._values) - 1, self.currentIndex() + delta))
        self.setCurrentIndex(i)

    def _emit(self, i: int) -> None:
        if 0 <= i < len(self._values):
            self.valueChanged.emit(self._values[i])


def fmt_or_dash(v: float | None, unit: str, digits: int = 4) -> str:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "—"
    return eng(v, unit, digits=digits)
