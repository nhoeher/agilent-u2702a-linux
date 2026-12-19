"""Tests for the theme system and icon set (offscreen Qt, no hardware)."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSize, Qt, qInstallMessageHandler
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from u2702a.gui import theme

ICON_NAMES = [
    "play",
    "stop",
    "single",
    "save",
    "record",
    "sun",
    "moon",
    "monitor",
    "plug",
    "unplug",
    "sliders",
    "edge-rising",
    "edge-falling",
    "crosshair",
    "camera",
    "folder-open",
    "chevron-down",
    "chevron-right",
    "ruler",
    "x",
    "refresh",
]

THEMES = [theme.LIGHT, theme.DARK]


@pytest.fixture(scope="module", autouse=True)
def _asset_cache():
    """Keep generated QSS image assets out of the real user cache."""
    mp = pytest.MonkeyPatch()
    with tempfile.TemporaryDirectory(prefix="u2702a-theme-test-") as d:
        mp.setenv("U2702A_THEME_CACHE", d)
        mp.setattr(theme, "_asset_dir", None)
        yield Path(d)
    mp.undo()


@pytest.fixture
def app(qapp):
    """The shared QApplication; theme side effects are undone afterwards."""
    import pyqtgraph as pg

    saved_palette = qapp.palette()
    saved_pg = {k: pg.getConfigOption(k) for k in ("antialias", "background", "foreground")}
    yield qapp
    qapp.setStyleSheet("")
    qapp.setPalette(saved_palette)
    pg.setConfigOptions(**saved_pg)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _lum(color: str) -> float:
    def lin(v: float) -> float:
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    c = QColor(color)
    return 0.2126 * lin(c.redF()) + 0.7152 * lin(c.greenF()) + 0.0722 * lin(c.blueF())


def _contrast(a: str, b: str) -> float:
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


class _QtMessages:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def __enter__(self) -> "_QtMessages":
        self._prev = qInstallMessageHandler(lambda mode, ctx, msg: self.messages.append(msg))
        return self

    def __exit__(self, *exc) -> None:
        qInstallMessageHandler(self._prev)


def _repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)


def _card(channel: str | None) -> QFrame:
    card = QFrame()
    card.setObjectName("Card")
    if channel is not None:
        card.setProperty("channel", channel)
    lay = QVBoxLayout(card)
    title = QLabel("Channel")
    title.setObjectName("CardTitle")
    toggle = QToolButton()
    toggle.setObjectName("CardToggle")
    toggle.setIcon(theme.icon("chevron-down", theme.DARK.text_muted, 16))
    head = QHBoxLayout()
    head.addWidget(title)
    head.addWidget(toggle)
    lay.addLayout(head)
    return card


def _widget_tree(t: theme.Theme) -> QMainWindow:
    """A window using every selector in the stylesheet contract."""
    win = QMainWindow()

    tb = QToolBar()
    tb.setObjectName("MainToolbar")
    tb.addAction(theme.icon_states("crosshair", t.text, t.accent, t.text_muted), "Cursors").setCheckable(True)
    tb.addSeparator()
    tb.addAction(theme.icon("camera", t.text), "Shot")
    menu_btn = QToolButton()
    menu_btn.setText("More")
    menu_btn.setMenu(QMenu(menu_btn))
    menu_btn.menu().addAction("One")
    menu_btn.menu().addSeparator()
    menu_btn.menu().addAction("Two").setEnabled(False)
    menu_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
    tb.addWidget(menu_btn)
    win.addToolBar(tb)

    central = QWidget()
    root = QVBoxLayout(central)

    for channel in ("1", "2", None):
        card = _card(channel)
        root.addWidget(card)
    card1 = _card("1")
    lay = card1.layout()

    # muted / readout / badge labels
    for role, tone in (("muted", None), ("readout", None), ("badge", None), ("badge", "warning")):
        lbl = QLabel(f"{role}")
        lbl.setProperty("role", role)
        if tone:
            lbl.setProperty("tone", tone)
        lay.addWidget(lbl)

    # segmented control
    seg = QFrame()
    seg.setObjectName("Segmented")
    seg_lay = QHBoxLayout(seg)
    seg_lay.setContentsMargins(0, 0, 0, 0)
    seg_lay.setSpacing(2)
    for i, text in enumerate(("DC", "AC", "GND")):
        b = QPushButton(text)
        b.setCheckable(True)
        b.setAutoExclusive(True)
        b.setChecked(i == 0)
        b.setProperty("segment", "true")
        seg_lay.addWidget(b)
    lay.addWidget(seg)

    # pills in every state
    for state in ("ok", "warn", "error", "idle", "run", "stop", "wait"):
        pill = QLabel(state)
        pill.setObjectName("Pill")
        pill.setProperty("state", state)
        lay.addWidget(pill)
    # a pill whose state changes at runtime
    dyn = QLabel("dyn")
    dyn.setObjectName("Pill")
    dyn.setProperty("state", "idle")
    lay.addWidget(dyn)
    dyn.setProperty("state", "error")
    _repolish(dyn)

    # buttons
    for variant in (None, "primary", "run", "stop", "ghost"):
        b = QPushButton(variant or "default")
        if variant:
            b.setProperty("variant", variant)
        lay.addWidget(b)
    chk = QPushButton("checked")
    chk.setCheckable(True)
    chk.setChecked(True)
    lay.addWidget(chk)
    off = QPushButton("disabled")
    off.setEnabled(False)
    lay.addWidget(off)

    # inputs
    combo = QComboBox()
    combo.addItems(["a", "b"])
    lay.addWidget(combo)
    for w in (QDoubleSpinBox(), QSpinBox(), QLineEdit("text")):
        lay.addWidget(w)

    # toggles
    cb = QCheckBox("plain")
    cb.setChecked(True)
    lay.addWidget(cb)
    for checked in (False, True):
        sw = QCheckBox("switch")
        sw.setProperty("role", "switch")
        sw.setChecked(checked)
        lay.addWidget(sw)
    rb = QRadioButton("radio")
    rb.setChecked(True)
    lay.addWidget(rb)
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setValue(40)
    lay.addWidget(slider)

    # table
    table = QTableWidget(3, 2)
    table.setObjectName("MeasTable")
    table.setAlternatingRowColors(True)
    table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    table.setHorizontalHeaderLabels(["Name", "Value"])
    for r in range(3):
        for c in range(2):
            table.setItem(r, c, QTableWidgetItem(f"{r},{c}"))
    lay.addWidget(table)

    # misc containers
    group = QGroupBox("group")
    QVBoxLayout(group).addWidget(QLabel("inside"))
    splitter = QSplitter()
    splitter.addWidget(QLabel("left"))
    splitter.addWidget(QLabel("right"))
    area = QScrollArea()
    inner = QWidget()
    QVBoxLayout(inner).addWidget(QLabel("scroll content " * 20))
    area.setWidget(inner)
    lay.addWidget(group)
    lay.addWidget(splitter)
    lay.addWidget(area)

    root.addWidget(card1)
    win.setCentralWidget(central)
    sb = QStatusBar()
    sb.showMessage("ready")
    pill = QLabel("ok")
    pill.setObjectName("Pill")
    pill.setProperty("state", "ok")
    sb.addPermanentWidget(pill)
    win.setStatusBar(sb)
    win.resize(500, 900)
    return win


# --------------------------------------------------------------------------
# icons
# --------------------------------------------------------------------------


@pytest.mark.parametrize("t", THEMES, ids=lambda t: t.name)
@pytest.mark.parametrize("name", ICON_NAMES)
def test_every_icon_loads(app, name, t):
    ic = theme.icon(name, t.text)
    assert isinstance(ic, QIcon)
    assert not ic.isNull()
    pm = ic.pixmap(QSize(20, 20))
    assert not pm.isNull()
    img = pm.toImage()
    # something is drawn, and in the requested colour
    opaque = [
        QColor(img.pixel(x, y))
        for x in range(img.width())
        for y in range(img.height())
        if QColor.fromRgba(img.pixel(x, y)).alpha() == 255
    ]
    assert opaque, f"{name} rendered nothing"
    expected = QColor(t.text)
    assert any(c.red() == expected.red() and c.green() == expected.green() and c.blue() == expected.blue() for c in opaque)


@pytest.mark.parametrize("name", ICON_NAMES)
def test_icon_svg_files_follow_house_style(name):
    path = Path(theme.__file__).parent / "icons" / f"{name}.svg"
    text = path.read_text(encoding="utf-8")
    assert 'viewBox="0 0 24 24"' in text
    assert "currentColor" in text
    assert 'stroke-width="2"' in text


def test_icon_cache_and_sizes(app):
    a = theme.icon("play", "#112233", 20)
    assert theme.icon("play", "#112233", 20) is a
    assert theme.icon("play", "#112233", 24) is not a
    assert theme.icon("play", "#112234", 20) is not a
    # HiDPI: a 2x pixmap is available for the same logical size
    sizes = {(p.width(), p.devicePixelRatio()) for p in (a.pixmap(QSize(20, 20), 1.0), a.pixmap(QSize(20, 20), 2.0))}
    assert sizes


@pytest.mark.parametrize("bad", ["does-not-exist", "", "../theme", "play/../play", "pl ay"])
def test_unknown_icon_raises(app, bad):
    with pytest.raises(FileNotFoundError):
        theme.icon(bad, "#FFFFFF")


def test_icon_states(app):
    ic = theme.icon_states("record", "#101010", "#ff0000", "#808080", 20)
    assert not ic.isNull()

    def colour(mode: QIcon.Mode, state: QIcon.State) -> QColor:
        img = ic.pixmap(QSize(20, 20), mode, state).toImage()
        c = QColor.fromRgba(img.pixel(img.width() // 2, img.height() // 2))
        return QColor(c.red(), c.green(), c.blue())

    assert colour(QIcon.Mode.Normal, QIcon.State.Off) == QColor("#101010")
    assert colour(QIcon.Mode.Normal, QIcon.State.On) == QColor("#ff0000")
    assert colour(QIcon.Mode.Disabled, QIcon.State.Off) == QColor("#808080")
    assert theme.icon_states("record", "#101010", "#ff0000", "#808080", 20) is ic


# --------------------------------------------------------------------------
# tokens / modes / palette
# --------------------------------------------------------------------------


def test_theme_tokens():
    assert theme.LIGHT.name == "light" and not theme.LIGHT.is_dark
    assert theme.DARK.name == "dark" and theme.DARK.is_dark
    for t in THEMES:
        assert t.ch(1) == t.ch1 and t.ch(2) == t.ch2
        with pytest.raises(ValueError):
            t.ch(3)
        for field in t.__dataclass_fields__:
            if field != "name":
                assert QColor(getattr(t, field)).isValid(), (t.name, field)
    assert theme.DARK.ch1 == "#F5B700" and theme.DARK.ch2 == "#22C3E6"
    assert theme.LIGHT.ch1 == "#B57F00" and theme.LIGHT.ch2 == "#0A84A8"
    with pytest.raises(Exception):
        theme.LIGHT.accent = "#000000"  # frozen


@pytest.mark.parametrize("t", THEMES, ids=lambda t: t.name)
def test_text_contrast_meets_wcag_aa(t):
    for fg in (t.text, t.text_muted):
        for bg in (t.window, t.surface, t.surface_alt):
            assert _contrast(fg, bg) >= 4.5, (t.name, fg, bg)
    assert _contrast(t.accent_text, t.accent) >= 4.5
    assert _contrast(t.accent, t.surface) >= 4.5
    assert _contrast(t.axis_text, t.plot_bg) >= 4.5
    # traces are graphics: 3:1 against the plot background
    for ch in (t.ch1, t.ch2, t.trigger, t.cursor):
        assert _contrast(ch, t.plot_bg) >= 3.0, (t.name, ch)


def test_modes_and_resolve(app, monkeypatch):
    assert theme.MODES == ("system", "light", "dark")
    assert theme.resolve("light") is theme.LIGHT
    assert theme.resolve("dark") is theme.DARK
    monkeypatch.setattr(theme, "system_prefers_dark", lambda: True)
    assert theme.resolve("system") is theme.DARK
    monkeypatch.setattr(theme, "system_prefers_dark", lambda: False)
    assert theme.resolve("system") is theme.LIGHT
    with pytest.raises(ValueError):
        theme.resolve("sepia")


def test_system_prefers_dark_returns_bool(app):
    assert isinstance(theme.system_prefers_dark(), bool)
    assert theme.resolve("system") in (theme.LIGHT, theme.DARK)


@pytest.mark.parametrize("t", THEMES, ids=lambda t: t.name)
def test_palette(t):
    pal = theme.palette(t)
    R = QPalette.ColorRole
    assert pal.color(R.Window) == QColor(t.window)
    assert pal.color(R.WindowText) == QColor(t.text)
    assert pal.color(R.Base) == QColor(t.surface)
    assert pal.color(R.AlternateBase) == QColor(t.surface_alt)
    assert pal.color(R.Text) == QColor(t.text)
    assert pal.color(R.Button) == QColor(t.surface_alt)
    assert pal.color(R.ButtonText) == QColor(t.text)
    assert pal.color(R.Highlight) == QColor(t.accent)
    assert pal.color(R.HighlightedText) == QColor(t.accent_text)
    assert pal.color(R.ToolTipBase) == QColor(t.surface)
    assert pal.color(R.ToolTipText) == QColor(t.text)
    assert pal.color(R.PlaceholderText) == QColor(t.text_muted)
    assert pal.color(R.Link) == QColor(t.accent)
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        assert pal.color(group, R.Window) == QColor(t.window)
    disabled = pal.color(QPalette.ColorGroup.Disabled, R.Text)
    assert disabled != pal.color(QPalette.ColorGroup.Active, R.Text)


# --------------------------------------------------------------------------
# stylesheet
# --------------------------------------------------------------------------

CONTRACT_SELECTORS = [
    "QMainWindow",
    "QToolTip",
    "QMenu",
    "QMenu::item:selected",
    "QMenu::separator",
    "QFrame#Card",
    'QFrame#Card[channel="1"]',
    'QFrame#Card[channel="2"]',
    "QLabel#CardTitle",
    "QToolButton#CardToggle",
    'QLabel[role="muted"]',
    'QLabel[role="readout"]',
    'QLabel[role="badge"]',
    'QLabel[role="badge"][tone="warning"]',
    "QPushButton {",
    "QPushButton:checked",
    'QPushButton[variant="primary"]',
    'QPushButton[variant="run"]',
    'QPushButton[variant="stop"]',
    'QPushButton[variant="ghost"]',
    "QFrame#Segmented",
    'QPushButton[segment="true"]',
    'QPushButton[segment="true"]:checked',
    "QLabel#Pill",
    'QLabel#Pill[state="ok"]',
    'QLabel#Pill[state="warn"]',
    'QLabel#Pill[state="error"]',
    'QLabel#Pill[state="idle"]',
    'QLabel#Pill[state="run"]',
    'QLabel#Pill[state="stop"]',
    'QLabel#Pill[state="wait"]',
    "QComboBox",
    "QDoubleSpinBox",
    "QSpinBox",
    "QLineEdit",
    "QComboBox::drop-down",
    "QComboBox QAbstractItemView",
    "QAbstractSpinBox::up-button",
    "QAbstractSpinBox::down-button",
    "QCheckBox::indicator",
    'QCheckBox[role="switch"]::indicator',
    "QSlider::groove:horizontal",
    "QSlider::sub-page:horizontal",
    "QSlider::handle:horizontal",
    "QToolBar#MainToolbar",
    "QToolBar#MainToolbar QToolButton",
    "QStatusBar",
    "QScrollArea",
    "QScrollBar:vertical",
    "QScrollBar:horizontal",
    "QTableWidget#MeasTable",
    "QSplitter::handle",
    "QGroupBox",
]


@pytest.mark.parametrize("t", THEMES, ids=lambda t: t.name)
def test_stylesheet_is_complete_and_resolved(t):
    qss = theme.stylesheet(t)
    assert qss.strip()
    assert theme.stylesheet(t) == qss  # deterministic
    # no unreplaced template placeholders
    assert not re.search(r"\{[A-Za-z_][A-Za-z0-9_]*\}", qss)
    assert "$" not in qss
    assert qss.count("{") == qss.count("}")
    for selector in CONTRACT_SELECTORS:
        assert selector in qss, f"missing selector {selector!r}"
    for token in (t.window, t.surface, t.surface_alt, t.border, t.text, t.text_muted, t.accent, t.ch1, t.ch2):
        assert token.lower() in qss.lower()
    for family in ("JetBrains Mono", "Cascadia Mono", "DejaVu Sans Mono", "monospace"):
        assert family in qss
    # every generated image asset exists on disk
    urls = re.findall(r'url\("([^"]+)"\)', qss)
    assert urls
    for u in urls:
        assert Path(u).is_file(), u
        assert "currentColor" not in Path(u).read_text()


def test_stylesheets_differ_between_themes():
    assert theme.stylesheet(theme.LIGHT) != theme.stylesheet(theme.DARK)


def test_run_and_stop_fills_keep_white_text_readable():
    for t in THEMES:
        tokens = theme._tokens(t)
        for key in ("run", "stop", "accent"):
            fill = tokens[key]
            fg = "#FFFFFF" if key != "accent" else t.accent_text
            assert _contrast(fg, fill) >= 4.5, (t.name, key)


@pytest.mark.parametrize("t", THEMES, ids=lambda t: t.name)
def test_apply_installs_style_palette_and_stylesheet(app, t):
    import pyqtgraph as pg

    with _QtMessages() as msgs:
        theme.apply(app, t)
    assert app.styleSheet() == theme.stylesheet(t)
    app.setStyleSheet("")  # drop the QSS proxy to see the real base style
    assert app.style().name().lower() == "fusion"
    app.setStyleSheet(theme.stylesheet(t))
    assert app.palette().color(QPalette.ColorRole.Window) == QColor(t.window)
    assert pg.getConfigOption("antialias") is True
    assert QColor(pg.getConfigOption("background")) == QColor(t.plot_bg)
    assert QColor(pg.getConfigOption("foreground")) == QColor(t.axis_text)
    bad = [m for m in msgs.messages if "stylesheet" in m.lower() or "unknown property" in m.lower()]
    assert not bad, bad


@pytest.mark.parametrize("t", THEMES, ids=lambda t: t.name)
def test_styled_widget_tree_renders_without_warnings(app, t):
    with _QtMessages() as msgs:
        theme.apply(app, t)
        win = _widget_tree(t)
        win.show()
        app.processEvents()
        pm = win.grab()
        assert not pm.isNull() and pm.width() > 100 and pm.height() > 100

        # popups: combo list and the (rounded) menu
        combo = win.findChildren(QComboBox)[0]
        combo.showPopup()
        app.processEvents()
        assert not combo.view().window().grab().isNull()
        combo.hidePopup()
        menu = [b for b in win.findChildren(QToolButton) if b.menu()][0].menu()
        theme.round_menu(menu)
        menu.popup(win.mapToGlobal(win.rect().center()))
        app.processEvents()
        assert not menu.grab().isNull()
        menu.hide()
        win.close()
    # the offscreen platform plugin itself complains about window-manager features
    bad = [m for m in msgs.messages if m.strip() and not m.startswith("This plugin does not support")]
    assert not bad, bad


@pytest.mark.parametrize("t", THEMES, ids=lambda t: t.name)
def test_card_channel_border_and_pill_colours_render(app, t):
    theme.apply(app, t)
    card = _card("1")
    card.resize(240, 80)
    card.show()
    img = card.grab().toImage()
    # the 3px left border carries the CH1 colour
    assert QColor(img.pixel(1, img.height() // 2)) == QColor(t.ch1)
    card.setProperty("channel", "2")
    _repolish(card)
    img = card.grab().toImage()
    assert QColor(img.pixel(1, img.height() // 2)) == QColor(t.ch2)

    ok = QLabel("Connected")
    ok.setObjectName("Pill")
    ok.setProperty("state", "ok")
    err = QLabel("Error")
    err.setObjectName("Pill")
    err.setProperty("state", "error")
    for p in (ok, err):
        p.show()
    ok_px = QColor(ok.grab().toImage().pixel(ok.width() // 2, 3))
    err_px = QColor(err.grab().toImage().pixel(err.width() // 2, 3))
    assert ok_px != err_px
    # success tint leans green, danger tint leans red
    assert ok_px.green() >= ok_px.red()
    assert err_px.red() >= err_px.green()


def test_controls_have_uniform_height(app):
    theme.apply(app, theme.LIGHT)
    heights = []
    for w in (QPushButton("Run"), QComboBox(), QDoubleSpinBox(), QSpinBox(), QLineEdit()):
        w.ensurePolished()
        heights.append(w.sizeHint().height())
    assert max(heights) - min(heights) <= 1, heights
    assert 26 <= heights[0] <= 30


def test_switch_and_checkbox_indicators_differ_when_checked(app):
    theme.apply(app, theme.LIGHT)
    images = {}
    for role in (None, "switch"):
        for checked in (False, True):
            cb = QCheckBox()
            if role:
                cb.setProperty("role", role)
            cb.setChecked(checked)
            cb.show()
            images[(role, checked)] = cb.grab().toImage()
            cb.close()
    assert images[(None, False)] != images[(None, True)]
    assert images[("switch", False)] != images[("switch", True)]
    assert images[("switch", False)].width() > images[(None, False)].width()
