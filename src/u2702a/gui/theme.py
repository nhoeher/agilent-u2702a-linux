"""Theme system for the U2702A scope GUI.

Design tokens (:class:`Theme`) are turned into a complete ``QPalette`` and an
application-wide Qt style sheet.  The style sheet relies on a small set of
``objectName`` / dynamic-property selectors (``Card``, ``Segmented``,
``Pill`` ...); the widgets in the GUI only have to set those names or
properties.  Dynamic properties that change at runtime (``state``,
``channel`` ...) need a ``style().unpolish(w); style().polish(w)`` round-trip
to be picked up by Qt.

Icons are monochrome SVGs in ``icons/`` that use ``currentColor``; :func:`icon`
recolours and rasterises them on demand.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from string import Template

from PySide6.QtCore import QByteArray, QStandardPaths, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QIcon,
    QPainter,
    QPalette,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QMenu

__all__ = [
    "Theme",
    "LIGHT",
    "DARK",
    "MODES",
    "MONO_FONT_FAMILIES",
    "system_prefers_dark",
    "resolve",
    "palette",
    "stylesheet",
    "apply",
    "icon",
    "icon_states",
    "round_menu",
]

# --------------------------------------------------------------------------
# Tokens
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Theme:
    name: str  # "light" | "dark"
    window: str  # main window background
    surface: str  # cards / panels
    surface_alt: str  # inputs, hover backgrounds, table alt rows
    border: str
    text: str
    text_muted: str
    accent: str
    accent_text: str  # text on accent background
    success: str  # run / connected (green)
    danger: str  # stop / record / error (red)
    warning: str  # amber-ish warning (distinct from CH1)
    plot_bg: str
    grid_minor: str
    grid_major: str  # centre axes / division lines
    axis_text: str
    ch1: str
    ch2: str
    trigger: str  # trigger level/position marker colour
    cursor: str  # measurement cursor colour

    def ch(self, n: int) -> str:
        """Trace colour of channel ``n`` (1 or 2)."""
        if n == 1:
            return self.ch1
        if n == 2:
            return self.ch2
        raise ValueError(f"unknown channel {n!r}; expected 1 or 2")

    @property
    def is_dark(self) -> bool:
        return self.name == "dark"


LIGHT = Theme(
    name="light",
    window="#EDF0F5",
    surface="#FFFFFF",
    surface_alt="#F3F5F9",
    border="#D5DBE5",
    text="#1B2230",
    text_muted="#596478",
    accent="#2F5BEA",
    accent_text="#FFFFFF",
    success="#157F3F",
    danger="#D32F41",
    warning="#B85C00",
    plot_bg="#FBFCFE",
    grid_minor="#E7EBF1",
    grid_major="#C5CCD8",
    axis_text="#596478",
    ch1="#B57F00",
    ch2="#0A84A8",
    trigger="#D1308A",
    cursor="#6A4BD6",
)

DARK = Theme(
    name="dark",
    window="#12151B",
    surface="#1A1E26",
    surface_alt="#232833",
    border="#323948",
    text="#E8EBF1",
    text_muted="#9BA4B5",
    accent="#5E8BFF",
    accent_text="#0B1020",
    success="#3DD68C",
    danger="#FF6B76",
    warning="#FF9F43",
    plot_bg="#0E1116",
    grid_minor="#1A1F28",
    grid_major="#323A49",
    axis_text="#8D97A8",
    ch1="#F5B700",
    ch2="#22C3E6",
    trigger="#FF5FB0",
    cursor="#A98BFF",
)

MODES = ("system", "light", "dark")

MONO_FONT_FAMILIES = '"JetBrains Mono", "Cascadia Mono", "DejaVu Sans Mono", monospace'

_system_palette: QPalette | None = None


def _remember_system_palette() -> None:
    """Capture the platform palette before we override it with our own."""
    global _system_palette
    if _system_palette is None and QGuiApplication.instance() is not None:
        _system_palette = QGuiApplication.palette()


def system_prefers_dark() -> bool:
    """True when the desktop is currently using a dark colour scheme."""
    _remember_system_palette()
    hints = QGuiApplication.styleHints()
    if hints is not None:
        try:
            scheme = hints.colorScheme()
        except AttributeError:  # Qt < 6.5
            scheme = None
        if scheme == Qt.ColorScheme.Dark:
            return True
        if scheme == Qt.ColorScheme.Light:
            return False
    pal = _system_palette if _system_palette is not None else QGuiApplication.palette()
    return pal.color(QPalette.ColorRole.Window).lightness() < 128


def resolve(mode: str) -> Theme:
    """Map a mode string (``system``/``light``/``dark``) to a :class:`Theme`."""
    if mode == "light":
        return LIGHT
    if mode == "dark":
        return DARK
    if mode == "system":
        return DARK if system_prefers_dark() else LIGHT
    raise ValueError(f"unknown theme mode {mode!r}; expected one of {MODES}")


# --------------------------------------------------------------------------
# Colour helpers
# --------------------------------------------------------------------------


def _rgb(color: str) -> tuple[int, int, int]:
    c = QColor(color)
    return c.red(), c.green(), c.blue()


def _hex(rgb: tuple[float, float, float]) -> str:
    r, g, b = (max(0, min(255, round(v))) for v in rgb)
    return f"#{r:02X}{g:02X}{b:02X}"


def _mix(a: str, b: str, t: float) -> str:
    """Linear blend: ``t`` is the share of ``b`` (0 -> a, 1 -> b)."""
    ra, rb = _rgb(a), _rgb(b)
    return _hex(tuple(x + (y - x) * t for x, y in zip(ra, rb)))  # type: ignore[arg-type]


def _rgba(color: str, alpha: float) -> str:
    r, g, b = _rgb(color)
    return f"rgba({r}, {g}, {b}, {round(alpha * 255)})"


def _luminance(color: str) -> float:
    def lin(v: int) -> float:
        s = v / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (lin(v) for v in _rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _ensure_contrast(fg: str, bg: str, ratio: float = 4.5) -> str:
    """Nudge ``fg`` towards black/white until it reaches ``ratio`` on ``bg``."""
    if _contrast(fg, bg) >= ratio:
        return fg
    target = "#000000" if _luminance(bg) > 0.4 else "#FFFFFF"
    for step in range(1, 41):
        cand = _mix(fg, target, step / 40)
        if _contrast(cand, bg) >= ratio:
            return cand
    return target


def _fill_for_white_text(color: str, ratio: float = 4.5) -> str:
    """Lower the HSL lightness of ``color`` until white text on it reaches ``ratio``.

    Keeping the hue and (capped) saturation instead of mixing with black gives
    vivid, not dusty, fills for the run / stop buttons.
    """
    if _contrast(color, "#FFFFFF") >= ratio:
        return color
    c = QColor(color).toHsl()
    h, s, light = c.hslHue(), min(c.hslSaturation(), 185), c.lightness()
    while light > 0:
        light -= 1
        cand = QColor.fromHsl(h, s, light).name().upper()
        if _contrast(cand, "#FFFFFF") >= ratio:
            return cand
    return "#000000"


# --------------------------------------------------------------------------
# QPalette
# --------------------------------------------------------------------------


def palette(theme: Theme) -> QPalette:
    """Complete ``QPalette`` for ``theme`` (all three colour groups)."""
    t = theme
    pal = QPalette()
    R = QPalette.ColorRole
    G = QPalette.ColorGroup

    disabled_text = _mix(t.text_muted, t.surface_alt, 0.45)
    shade_dir = "#FFFFFF" if t.is_dark else "#000000"
    roles: dict[QPalette.ColorRole, str] = {
        R.Window: t.window,
        R.WindowText: t.text,
        R.Base: t.surface,
        R.AlternateBase: t.surface_alt,
        R.Text: t.text,
        R.Button: t.surface_alt,
        R.ButtonText: t.text,
        R.BrightText: "#FFFFFF" if t.is_dark else "#000000",
        R.Highlight: t.accent,
        R.HighlightedText: t.accent_text,
        R.ToolTipBase: t.surface,
        R.ToolTipText: t.text,
        R.PlaceholderText: t.text_muted,
        R.Link: t.accent,
        R.LinkVisited: _mix(t.accent, t.cursor, 0.5),
        # bevel colours used by Fusion (kept close to the flat surfaces)
        R.Light: _mix(t.surface, "#FFFFFF", 0.5),
        R.Midlight: _mix(t.surface_alt, "#FFFFFF", 0.25),
        R.Mid: t.border,
        R.Dark: _mix(t.border, shade_dir, 0.25),
        R.Shadow: "#000000",
    }
    accent_role = getattr(R, "Accent", None)  # Qt >= 6.6
    if accent_role is not None:
        roles[accent_role] = t.accent

    for role, color in roles.items():
        pal.setColor(role, QColor(color))  # all groups

    pal.setColor(G.Disabled, R.WindowText, QColor(disabled_text))
    pal.setColor(G.Disabled, R.Text, QColor(disabled_text))
    pal.setColor(G.Disabled, R.ButtonText, QColor(disabled_text))
    pal.setColor(G.Disabled, R.PlaceholderText, QColor(disabled_text))
    pal.setColor(G.Disabled, R.Highlight, QColor(_mix(t.border, t.text_muted, 0.35)))
    pal.setColor(G.Disabled, R.HighlightedText, QColor(t.surface))
    pal.setColor(G.Disabled, R.Base, QColor(_mix(t.surface, t.window, 0.5)))
    pal.setColor(G.Disabled, R.Button, QColor(_mix(t.surface_alt, t.window, 0.5)))
    pal.setColor(G.Disabled, R.Link, QColor(disabled_text))
    # slightly dimmed selection when the window is inactive
    pal.setColor(G.Inactive, R.Highlight, QColor(_mix(t.accent, t.surface, 0.25)))
    return pal


# --------------------------------------------------------------------------
# Generated image assets referenced from the style sheet
# --------------------------------------------------------------------------

# QSS cannot take data: URLs, so small SVGs (arrows, check marks, switch
# tracks) are written once into a cache directory and referenced by path.

_asset_dir: Path | None = None


def _assets_root() -> Path | None:
    global _asset_dir
    if _asset_dir is not None:
        return _asset_dir
    candidates: list[Path] = []
    env = os.environ.get("U2702A_THEME_CACHE")
    if env:
        candidates.append(Path(env))
    generic = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericCacheLocation)
    if generic:
        candidates.append(Path(generic) / "u2702a" / "theme")
    candidates.append(Path(tempfile.gettempdir()) / f"u2702a-theme-{os.getuid() if hasattr(os, 'getuid') else 0}")
    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        if os.access(cand, os.W_OK):
            _asset_dir = cand
            return cand
    return None


def _asset(stem: str, svg: str) -> str:
    """Write ``svg`` to the asset cache and return a QSS ``url(...)`` token.

    Falls back to ``none`` when no writable cache directory exists (Qt then
    simply draws the native indicator).
    """
    root = _assets_root()
    if root is None:
        return "none"
    digest = hashlib.sha1(svg.encode()).hexdigest()[:10]
    path = root / f"{stem}-{digest}.svg"
    try:
        if not path.exists():
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(svg, encoding="utf-8")
            os.replace(tmp, path)
    except OSError:
        return "none"
    return f'url("{path.as_posix()}")'


def _svg(w: int, h: int, body: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
        f'viewBox="0 0 {w} {h}">{body}</svg>'
    )


def _stroke_path(d: str, color: str, width: float) -> str:
    return (
        f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}" '
        f'stroke-linecap="round" stroke-linejoin="round"/>'
    )


def _chevron_svg(color: str, up: bool = False) -> str:
    d = "M2.5 7.5 6 4l3.5 3.5" if up else "M2.5 4.5 6 8l3.5-3.5"
    return _svg(12, 12, _stroke_path(d, color, 1.6))


def _check_svg(color: str) -> str:
    return _svg(16, 16, _stroke_path("M4.4 8.3l2.5 2.5 4.8-5.2", color, 1.9))


def _dash_svg(color: str) -> str:
    return _svg(16, 16, _stroke_path("M4.8 8h6.4", color, 1.9))


def _dot_svg(color: str) -> str:
    return _svg(16, 16, f'<circle cx="8" cy="8" r="3" fill="{color}"/>')


def _switch_svg(track: str, knob: str, on: bool) -> str:
    cx = 23 if on else 9
    return _svg(
        32,
        18,
        f'<rect x="0" y="0" width="32" height="18" rx="9" fill="{track}"/>'
        f'<circle cx="{cx}" cy="9" r="6.5" fill="{knob}"/>',
    )


# --------------------------------------------------------------------------
# Stylesheet
# --------------------------------------------------------------------------

_QSS = Template(
    r"""
/* ===== base ============================================================ */
QMainWindow, QDialog { background-color: $window; }
QLabel { color: $text; background: transparent; }
QLabel:disabled { color: $text_muted; }
QToolTip {
    background-color: $surface;
    color: $text;
    border: 1px solid $border_strong;
    padding: 4px 8px;
}

/* ===== menus ============================================================ */
QMenu {
    background-color: $surface;
    color: $text;
    border: 1px solid $border;
    border-radius: 8px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 28px 6px 12px;
    margin: 1px 0;
    border-radius: 5px;
    background: transparent;
}
QMenu::item:selected { background-color: $surface_alt; color: $text; }
QMenu::item:disabled { color: $text_faint; background: transparent; }
QMenu::icon { padding-left: 8px; }
QMenu::separator { height: 1px; background: $border; margin: 4px 8px; }
QMenu::indicator { width: 14px; height: 14px; margin-left: 6px; }
QMenuBar { background-color: $window; color: $text; }
QMenuBar::item { padding: 4px 10px; border-radius: 5px; background: transparent; }
QMenuBar::item:selected { background-color: $surface_alt; }

/* ===== cards ============================================================ */
QFrame#Card {
    background-color: $surface;
    border: 1px solid $border;
    border-radius: 10px;
}
QFrame#Card[channel="1"] { border-left: 3px solid $ch1; }
QFrame#Card[channel="2"] { border-left: 3px solid $ch2; }
QLabel#CardTitle { color: $text; font-size: 11pt; font-weight: 600; }
QToolButton#CardToggle {
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 3px;
}
QToolButton#CardToggle:hover { background-color: $surface_alt; }
QToolButton#CardToggle:pressed { background-color: $border; }

/* ===== label roles ====================================================== */
QLabel[role="muted"] { color: $text_muted; font-size: 8.5pt; }
QLabel[role="readout"] {
    color: $text;
    font-family: $mono;
    font-weight: 500;
}
QLabel[role="badge"] {
    background-color: $surface_alt;
    color: $text_muted;
    border-radius: 9px;
    padding: 2px 6px;
    font-size: 8pt;
    font-weight: 600;
}
QLabel[role="badge"][tone="warning"] {
    background-color: $warning_tint;
    color: $warning_text;
}

/* ===== status pills ===================================================== */
QLabel#Pill {
    background-color: $surface_alt;
    color: $text_muted;
    border: 1px solid transparent;
    border-radius: 11px;
    padding: 3px 10px;
    max-height: 18px;
    font-size: 8.5pt;
    font-weight: 600;
}
QLabel#Pill[state="idle"] { background-color: $surface_alt; color: $text_muted; border-color: $border; }
QLabel#Pill[state="ok"], QLabel#Pill[state="run"] {
    background-color: $success_tint; color: $success_text; border-color: $success_edge;
}
QLabel#Pill[state="warn"], QLabel#Pill[state="wait"] {
    background-color: $warning_tint; color: $warning_text; border-color: $warning_edge;
}
QLabel#Pill[state="error"], QLabel#Pill[state="stop"] {
    background-color: $danger_tint; color: $danger_text; border-color: $danger_edge;
}

/* ===== buttons ========================================================== */
QPushButton {
    background-color: $surface_alt;
    color: $text;
    border: 1px solid $border;
    border-radius: 6px;
    padding: 4px 12px;
    min-height: 18px;
}
QPushButton:hover { background-color: $hover; border-color: $border_strong; }
QPushButton:pressed { background-color: $pressed; }
QPushButton:checked {
    background-color: $accent; color: $accent_text; border-color: $accent;
}
QPushButton:checked:hover { background-color: $accent_hover; border-color: $accent_hover; }
QPushButton:checked:pressed { background-color: $accent_pressed; }
QPushButton:disabled {
    background-color: $disabled_bg; color: $text_faint; border-color: $border;
}
QPushButton:checked:disabled { background-color: $disabled_accent; color: $accent_text; border-color: $disabled_accent; }

QPushButton[variant="primary"] {
    background-color: $accent; color: $accent_text; border-color: $accent; font-weight: 600;
}
QPushButton[variant="primary"]:hover { background-color: $accent_hover; border-color: $accent_hover; }
QPushButton[variant="primary"]:pressed { background-color: $accent_pressed; }
QPushButton[variant="primary"]:disabled {
    background-color: $disabled_accent; color: $accent_text; border-color: $disabled_accent;
}

QPushButton[variant="run"], QPushButton[variant="run"]:checked {
    background-color: $run; color: #FFFFFF; border-color: $run; font-weight: bold;
}
QPushButton[variant="run"]:hover, QPushButton[variant="run"]:checked:hover {
    background-color: $run_hover; border-color: $run_hover;
}
QPushButton[variant="run"]:pressed { background-color: $run_pressed; }
QPushButton[variant="run"]:disabled {
    background-color: $disabled_bg; color: $text_faint; border-color: $border;
}

QPushButton[variant="stop"], QPushButton[variant="stop"]:checked {
    background-color: $stop; color: #FFFFFF; border-color: $stop; font-weight: bold;
}
QPushButton[variant="stop"]:hover, QPushButton[variant="stop"]:checked:hover {
    background-color: $stop_hover; border-color: $stop_hover;
}
QPushButton[variant="stop"]:pressed { background-color: $stop_pressed; }
QPushButton[variant="stop"]:disabled {
    background-color: $disabled_bg; color: $text_faint; border-color: $border;
}

QPushButton[variant="ghost"] {
    background-color: transparent; border-color: transparent; color: $text;
}
QPushButton[variant="ghost"]:hover { background-color: $surface_alt; border-color: transparent; }
QPushButton[variant="ghost"]:pressed { background-color: $border; }
QPushButton[variant="ghost"]:checked { background-color: $accent_tint; color: $accent_text_on_tint; border-color: transparent; }
QPushButton[variant="ghost"]:disabled { background-color: transparent; color: $text_faint; border-color: transparent; }

/* ===== segmented control ================================================ */
QFrame#Segmented {
    background-color: $surface_alt;
    border: 1px solid $border;
    border-radius: 7px;
    padding: 2px;
}
QPushButton[segment="true"] {
    background-color: transparent;
    color: $text_muted;
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 1px 12px;
    min-height: 18px;
}
QPushButton[segment="true"]:hover { background-color: $segment_hover; color: $text; border-color: transparent; }
QPushButton[segment="true"]:pressed { background-color: $segment_hover; }
QPushButton[segment="true"]:checked, QPushButton[segment="true"]:checked:hover {
    background-color: $segment_on; color: $segment_on_text; border: 1px solid $border; font-weight: 600;
}
QPushButton[segment="true"]:disabled { background-color: transparent; color: $text_faint; border-color: transparent; }
QPushButton[segment="true"]:checked:disabled { background-color: $segment_on; color: $text_faint; border: 1px solid $border; }

/* ===== tool buttons ===================================================== */
QToolButton {
    background-color: transparent;
    color: $text;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 4px;
}
QToolButton:hover { background-color: $surface_alt; }
QToolButton:pressed { background-color: $border; }
QToolButton:disabled { color: $text_faint; }

QToolBar#MainToolbar {
    background-color: $window;
    border: none;
    border-bottom: 1px solid $border;
    spacing: 6px;
    padding: 6px 8px;
}
QToolBar#MainToolbar::separator { background-color: $border; width: 1px; margin: 4px 6px; }
QToolBar#MainToolbar QToolButton {
    background-color: transparent;
    color: $text;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 4px 8px;
}
QToolBar#MainToolbar QToolButton:hover { background-color: $surface_alt; }
QToolBar#MainToolbar QToolButton:pressed { background-color: $border; }
QToolBar#MainToolbar QToolButton:checked {
    background-color: $accent_tint; color: $accent_text_on_tint; border-color: $accent_edge;
}
QToolBar#MainToolbar QToolButton:checked:hover { background-color: $accent_tint_hover; }
QToolBar#MainToolbar QToolButton:disabled { color: $text_faint; background-color: transparent; }
QToolBar#MainToolbar QToolButton[popupMode="1"] { padding-right: 20px; }
QToolButton::menu-button { border: none; background: transparent; width: 16px; border-top-right-radius: 6px; border-bottom-right-radius: 6px; }
QToolButton::menu-arrow, QToolButton::menu-indicator {
    image: $chevron_down_muted; width: 10px; height: 10px;
}
QToolButton::menu-indicator { subcontrol-origin: padding; subcontrol-position: right center; right: 4px; }

/* ===== inputs =========================================================== */
QComboBox, QDoubleSpinBox, QSpinBox, QLineEdit {
    background-color: $surface_alt;
    color: $text;
    border: 1px solid $border;
    border-radius: 6px;
    padding: 2px 8px;
    min-height: 22px;
    selection-background-color: $accent;
    selection-color: $accent_text;
}
QComboBox:hover, QDoubleSpinBox:hover, QSpinBox:hover, QLineEdit:hover { border-color: $border_strong; }
QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus, QLineEdit:focus,
QComboBox:on { border-color: $accent; }
QComboBox:disabled, QDoubleSpinBox:disabled, QSpinBox:disabled, QLineEdit:disabled {
    background-color: $disabled_bg; color: $text_faint; border-color: $border;
}
QLineEdit[readOnly="true"] { color: $text_muted; }

/* Qt ignores horizontal padding for the editor of a spin box, so a 1px-high
   invisible "down button" on the left reserves the inner text inset without
   leaving a clickable area; the up button is collapsed entirely. */
QAbstractSpinBox { min-height: 19px; }  /* spin boxes add ~3px of their own: 28px overall */
QAbstractSpinBox::up-button { width: 0; height: 0; border: none; background: none; }
QAbstractSpinBox::down-button {
    subcontrol-origin: padding; subcontrol-position: left center;
    width: 7px; height: 1px; border: none; background: none;
}
QComboBox QLineEdit { background: transparent; border: none; padding: 0; min-height: 0; border-radius: 0; }

QComboBox { padding-right: 26px; }
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 24px;
    border: none;
    background: transparent;
}
QComboBox::down-arrow { image: $chevron_down_muted; width: 12px; height: 12px; }
QComboBox::down-arrow:disabled { image: $chevron_down_faint; }
QComboBox QAbstractItemView {
    background-color: $surface;
    color: $text;
    border: 1px solid $border_strong;
    padding: 4px;
    outline: none;
    selection-background-color: $accent;
    selection-color: $accent_text;
}
QComboBox QAbstractItemView::item { min-height: 22px; padding: 2px 8px; border-radius: 4px; }
QComboBox QAbstractItemView::item:selected { background-color: $accent; color: $accent_text; }

/* ===== check boxes / switches / radios ================================== */
QCheckBox, QRadioButton { color: $text; background: transparent; spacing: 8px; }
QCheckBox:disabled, QRadioButton:disabled { color: $text_faint; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 16px; height: 16px;
    border: 1px solid $border_strong;
    background-color: $surface;
}
QCheckBox::indicator { border-radius: 4px; }
QRadioButton::indicator { border-radius: 9px; }
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: $accent; }
QCheckBox::indicator:checked { background-color: $accent; border-color: $accent; image: $check; }
QCheckBox::indicator:indeterminate { background-color: $accent; border-color: $accent; image: $dash; }
QRadioButton::indicator:checked { background-color: $accent; border-color: $accent; image: $dot; }
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {
    background-color: $disabled_bg; border-color: $border;
}
QCheckBox::indicator:checked:disabled, QCheckBox::indicator:indeterminate:disabled,
QRadioButton::indicator:checked:disabled {
    background-color: $disabled_accent; border-color: $disabled_accent;
}

QCheckBox[role="switch"]::indicator,
QCheckBox[role="switch"]::indicator:hover,
QCheckBox[role="switch"]::indicator:disabled {
    width: 32px; height: 18px;
    border: none; border-radius: 9px; background: transparent;
    image: $switch_off;
}
QCheckBox[role="switch"]::indicator:hover { image: $switch_off_hover; }
QCheckBox[role="switch"]::indicator:disabled { image: $switch_off_disabled; }
QCheckBox[role="switch"]::indicator:checked,
QCheckBox[role="switch"]::indicator:checked:hover,
QCheckBox[role="switch"]::indicator:checked:disabled {
    border: none; background: transparent; image: $switch_on;
}
QCheckBox[role="switch"]::indicator:checked:hover { image: $switch_on_hover; }
QCheckBox[role="switch"]::indicator:checked:disabled { image: $switch_on_disabled; }

/* ===== sliders ========================================================== */
QSlider:horizontal { min-height: 20px; }
QSlider::groove:horizontal { height: 4px; background-color: $border_strong; border-radius: 2px; }
QSlider::sub-page:horizontal { background-color: $accent; border-radius: 2px; }
QSlider::add-page:horizontal { background-color: $border_strong; border-radius: 2px; }
QSlider::handle:horizontal {
    width: 12px; height: 12px;
    margin: -6px 0;
    background-color: $slider_handle;
    border: 1px solid $accent;
    border-radius: 7px;
}
QSlider::handle:horizontal:hover { background-color: $accent; }
QSlider::groove:horizontal:disabled, QSlider::add-page:horizontal:disabled { background-color: $border; }
QSlider::sub-page:horizontal:disabled { background-color: $disabled_accent; }
QSlider::handle:horizontal:disabled { background-color: $disabled_bg; border-color: $disabled_accent; }

/* ===== status bar ======================================================= */
QStatusBar {
    background-color: $surface;
    color: $text_muted;
    border: none;
    border-top: 1px solid $border;
}
QStatusBar::item { border: none; }
QStatusBar QLabel { color: $text_muted; }

/* ===== scrolling ======================================================== */
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 0; border: none; }
QScrollBar:horizontal { background: transparent; height: 8px; margin: 0; border: none; }
QScrollBar::handle:vertical { background-color: $scroll_handle; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:horizontal { background-color: $scroll_handle; border-radius: 4px; min-width: 28px; }
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover,
QScrollBar::handle:vertical:pressed, QScrollBar::handle:horizontal:pressed { background-color: $text_muted; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; border: none; background: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }

/* ===== measurement table ================================================ */
QTableWidget#MeasTable {
    background-color: transparent;
    alternate-background-color: $surface_alt;
    color: $text;
    border: none;
    gridline-color: transparent;
    outline: none;
    selection-background-color: transparent;
    selection-color: $text;
}
QTableWidget#MeasTable::item { padding: 2px 6px; border: none; background: transparent; }
QTableWidget#MeasTable::item:selected,
QTableWidget#MeasTable::item:hover { background: transparent; color: $text; }
QTableWidget#MeasTable QHeaderView { background: transparent; }
QTableWidget#MeasTable QHeaderView::section {
    background: transparent;
    color: $text_muted;
    border: none;
    border-bottom: 1px solid $border;
    padding: 4px 6px;
    font-weight: 600;
}
QTableWidget#MeasTable QTableCornerButton::section { background: transparent; border: none; }

/* ===== misc ============================================================= */
QSplitter::handle { background-color: transparent; }
QSplitter::handle:horizontal { width: 7px; }
QSplitter::handle:vertical { height: 7px; }
QSplitter::handle:hover { background-color: $border; }
QGroupBox {
    border: 1px solid $border;
    border-radius: 8px;
    margin-top: 10px;
    padding: 10px 8px 6px 8px;
    background: transparent;
}
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; left: 10px; padding: 0 4px; color: $text_muted; }
"""
)


def _tokens(t: Theme) -> dict[str, str]:
    """All values substituted into the style sheet (tokens + derived)."""
    dark = t.is_dark
    toward = "#FFFFFF" if dark else "#000000"  # direction of "emphasis" shading
    border_strong = _mix(t.border, t.text_muted, 0.45)
    hover = _mix(t.surface_alt, t.text, 0.06)
    pressed = _mix(t.surface_alt, t.text, 0.12)
    accent_hover = _mix(t.accent, toward, 0.10)
    accent_pressed = _mix(t.accent, toward, 0.20)

    # Tinted backgrounds (rgba so they work on either window or surface)
    tint = 0.18 if dark else 0.14
    edge = 0.35

    def status(color: str) -> tuple[str, str, str]:
        bg = _mix(t.surface, color, tint)  # approximation used for contrast checks
        text = _ensure_contrast(color, bg, 4.6)
        return _rgba(color, tint), text, _rgba(color, edge)

    success_tint, success_text, success_edge = status(t.success)
    warning_tint, warning_text, warning_edge = status(t.warning)
    danger_tint, danger_text, danger_edge = status(t.danger)
    accent_tint, accent_text_on_tint, accent_edge = status(t.accent)

    run = _fill_for_white_text(t.success)
    stop = _fill_for_white_text(t.danger)

    segment_on = _mix(t.surface_alt, "#FFFFFF", 0.09) if dark else t.surface
    segment_on_text = _ensure_contrast(t.accent, segment_on, 4.5)

    chevron_muted = _asset("chevron-down", _chevron_svg(t.text_muted))
    chevron_faint = _asset("chevron-down", _chevron_svg(_mix(t.text_muted, t.surface_alt, 0.5)))

    off_track = border_strong
    off_hover = _mix(border_strong, t.text_muted, 0.45)
    switch_on = t.accent
    switch_on_hover = accent_hover
    knob = "#FFFFFF"
    faint = _mix(t.text_muted, t.surface_alt, 0.5)
    disabled_bg = _mix(t.surface_alt, t.window, 0.5)
    disabled_accent = _mix(t.accent, t.surface, 0.55)

    return {
        # raw tokens
        "window": t.window,
        "surface": t.surface,
        "surface_alt": t.surface_alt,
        "border": t.border,
        "text": t.text,
        "text_muted": t.text_muted,
        "accent": t.accent,
        "accent_text": t.accent_text,
        "ch1": t.ch1,
        "ch2": t.ch2,
        "mono": MONO_FONT_FAMILIES,
        # derived
        "border_strong": border_strong,
        "text_faint": faint,
        "hover": hover,
        "pressed": pressed,
        "disabled_bg": disabled_bg,
        "disabled_accent": disabled_accent,
        "accent_hover": accent_hover,
        "accent_pressed": accent_pressed,
        "accent_tint": accent_tint,
        "accent_tint_hover": _rgba(t.accent, tint + 0.08),
        "accent_edge": accent_edge,
        "accent_text_on_tint": accent_text_on_tint,
        "success_tint": success_tint,
        "success_text": success_text,
        "success_edge": success_edge,
        "warning_tint": warning_tint,
        "warning_text": warning_text,
        "warning_edge": warning_edge,
        "danger_tint": danger_tint,
        "danger_text": danger_text,
        "danger_edge": danger_edge,
        "run": run,
        "run_hover": _mix(run, "#000000", 0.10),
        "run_pressed": _mix(run, "#000000", 0.20),
        "stop": stop,
        "stop_hover": _mix(stop, "#000000", 0.10),
        "stop_pressed": _mix(stop, "#000000", 0.20),
        "segment_on": segment_on,
        "segment_on_text": segment_on_text,
        "segment_hover": _rgba(t.text, 0.06),
        "scroll_handle": _mix(t.border, t.text_muted, 0.30),
        "slider_handle": t.surface if not dark else "#FFFFFF",
        # image assets
        "chevron_down_muted": chevron_muted,
        "chevron_down_faint": chevron_faint,
        "check": _asset("check", _check_svg(t.accent_text)),
        "dash": _asset("dash", _dash_svg(t.accent_text)),
        "dot": _asset("dot", _dot_svg(t.accent_text)),
        "switch_off": _asset("switch-off", _switch_svg(off_track, knob, False)),
        "switch_off_hover": _asset("switch-off-hover", _switch_svg(off_hover, knob, False)),
        "switch_off_disabled": _asset("switch-off-disabled", _switch_svg(_mix(off_track, t.window, 0.55), _mix(knob, t.window, 0.35), False)),
        "switch_on": _asset("switch-on", _switch_svg(switch_on, knob, True)),
        "switch_on_hover": _asset("switch-on-hover", _switch_svg(switch_on_hover, knob, True)),
        "switch_on_disabled": _asset("switch-on-disabled", _switch_svg(disabled_accent, _mix(knob, t.window, 0.35), True)),
    }


def stylesheet(theme: Theme) -> str:
    """Full application style sheet generated from the theme tokens."""
    return _QSS.substitute(_tokens(theme)).strip() + "\n"


# --------------------------------------------------------------------------
# Applying a theme
# --------------------------------------------------------------------------


_FUSION_FLAG = "_u2702a_fusion_applied"


def apply(app: QApplication, theme: Theme) -> None:
    """Install ``theme`` on the application (style, palette, QSS, pyqtgraph)."""
    _remember_system_palette()
    # Once a style sheet is installed app.style() is Qt's QSS proxy (empty
    # name), so remember that Fusion has been set instead of inspecting it.
    if not app.property(_FUSION_FLAG) and app.style().name().lower() != "fusion":
        app.setStyle("Fusion")
    app.setProperty(_FUSION_FLAG, True)
    app.setPalette(palette(theme))
    app.setStyleSheet(stylesheet(theme))

    import pyqtgraph as pg

    pg.setConfigOptions(antialias=True, background=theme.plot_bg, foreground=theme.axis_text)


def round_menu(menu: QMenu) -> QMenu:
    """Make ``menu`` honour the rounded corners of the QSS.

    A top-level popup only shows rounded corners when it has a translucent
    background; without it some platforms paint black corner pixels.  Call this
    once on menus created in code (context menus, toolbar menus) *before*
    showing them.
    """
    menu.setWindowFlags(menu.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    return menu


# --------------------------------------------------------------------------
# Icons
# --------------------------------------------------------------------------

_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}
_STATE_CACHE: dict[tuple[str, str, str, str, int], QIcon] = {}
_SVG_SOURCE: dict[str, str] = {}


def _load_svg(name: str) -> str:
    src = _SVG_SOURCE.get(name)
    if src is not None:
        return src
    if not name or not all(c.isalnum() or c == "-" for c in name):
        raise FileNotFoundError(f"unknown icon {name!r}")
    filename = f"{name}.svg"
    text: str | None = None
    try:
        res = resources.files(__package__ or "u2702a.gui").joinpath("icons", filename)
        if res.is_file():
            text = res.read_text(encoding="utf-8")
    except (ModuleNotFoundError, FileNotFoundError, OSError):
        text = None
    if text is None:
        path = Path(__file__).parent / "icons" / filename
        if not path.is_file():
            raise FileNotFoundError(f"unknown icon {name!r} ({path})")
        text = path.read_text(encoding="utf-8")
    _SVG_SOURCE[name] = text
    return text


def _render(svg: str, size: int, scale: int) -> QPixmap:
    px = size * scale
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(painter)
    painter.end()
    pm.setDevicePixelRatio(scale)
    return pm


def _pixmaps(name: str, color: str, size: int) -> list[QPixmap]:
    svg = _load_svg(name).replace("currentColor", QColor(color).name())
    return [_render(svg, size, 1), _render(svg, size, 2)]


def icon(name: str, color: str, size: int = 20) -> QIcon:
    """Recoloured monochrome icon ``name`` (see ``gui/icons/``)."""
    key = (name, color, size)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    ic = QIcon()
    for pm in _pixmaps(name, color, size):
        ic.addPixmap(pm)
    _ICON_CACHE[key] = ic
    return ic


def icon_states(name: str, normal: str, active: str, disabled: str, size: int = 20) -> QIcon:
    """Icon for checkable buttons: ``normal`` when off, ``active`` when on."""
    key = (name, normal, active, disabled, size)
    cached = _STATE_CACHE.get(key)
    if cached is not None:
        return cached
    ic = QIcon()
    M, S = QIcon.Mode, QIcon.State
    for pm in _pixmaps(name, normal, size):
        ic.addPixmap(pm, M.Normal, S.Off)
        ic.addPixmap(pm, M.Active, S.Off)
        ic.addPixmap(pm, M.Selected, S.Off)
    for pm in _pixmaps(name, active, size):
        ic.addPixmap(pm, M.Normal, S.On)
        ic.addPixmap(pm, M.Active, S.On)
        ic.addPixmap(pm, M.Selected, S.On)
    for pm in _pixmaps(name, disabled, size):
        ic.addPixmap(pm, M.Disabled, S.Off)
        ic.addPixmap(pm, M.Disabled, S.On)
    _STATE_CACHE[key] = ic
    return ic
