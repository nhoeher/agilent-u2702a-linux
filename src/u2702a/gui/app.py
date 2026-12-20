"""Application entry point: ``u2702a-scope [--simulate] [--theme light|dark|system]``."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QSize


APP_ID = "u2702a-scope"
ASSETS = Path(__file__).resolve().parent / "assets"
ICON_SIZES = (16, 22, 24, 32, 48, 64, 96, 128, 256, 512)


def app_icon():
    """The multi-colour application icon (theme icon if installed, else bundled SVG)."""
    from PySide6.QtGui import QIcon

    icon = QIcon()
    icon.addFile(str(ASSETS / "u2702a-scope-small.svg"), QSize(16, 16))
    icon.addFile(str(ASSETS / "u2702a-scope-small.svg"), QSize(32, 32))
    icon.addFile(str(ASSETS / f"{APP_ID}.svg"))
    return QIcon.fromTheme(APP_ID, icon)


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def _render_png(svg: Path, size: int, out: Path) -> None:
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(0)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(str(svg)).render(p, QRectF(0, 0, size, size))
    p.end()
    out.parent.mkdir(parents=True, exist_ok=True)
    if not img.save(str(out), "PNG"):
        raise OSError(f"cannot write {out}")


def _desktop_entry(exe: str) -> str:
    return f"""[Desktop Entry]
Type=Application
Version=1.5
Name=U2702A Scope
GenericName=Oscilloscope
Comment=Live view, edge trigger, deep memory and recording for the Agilent/Keysight U2701A/U2702A
Exec={exe}
TryExec={exe}
Icon={APP_ID}
Terminal=false
StartupNotify=true
Categories=Science;Electronics;Engineering;Qt;
Keywords=scope;agilent;keysight;usb;measurement;
Actions=simulate;

[Desktop Action simulate]
Name=Start with simulated scope
Exec={exe} --simulate
"""


def _refresh_caches(data: Path) -> None:
    for cmd in (["update-desktop-database", str(data / "applications")],
                ["gtk-update-icon-cache", "-f", "-t", str(data / "icons" / "hicolor")],
                ["kbuildsycoca6"]):
        if shutil.which(cmd[0]):
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def install_desktop(exe: str | None = None) -> list[Path]:
    """Install the menu entry and icons for the current user (XDG locations)."""
    from PySide6.QtGui import QGuiApplication

    exe = exe or shutil.which(APP_ID) or str(Path(sys.argv[0]).resolve())
    _app = QGuiApplication.instance() or QGuiApplication([sys.argv[0], "-platform", "offscreen"])  # noqa: F841
    data = _data_home()
    written = []
    for size in ICON_SIZES:
        svg = ASSETS / (f"{APP_ID}-small.svg" if size <= 32 else f"{APP_ID}.svg")
        out = data / "icons" / "hicolor" / f"{size}x{size}" / "apps" / f"{APP_ID}.png"
        _render_png(svg, size, out)
        written.append(out)
    scalable = data / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg"
    scalable.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ASSETS / f"{APP_ID}.svg", scalable)
    written.append(scalable)
    desktop = data / "applications" / f"{APP_ID}.desktop"
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text(_desktop_entry(exe))
    written.append(desktop)
    _refresh_caches(data)
    return written


def uninstall_desktop() -> list[Path]:
    data = _data_home()
    paths = [data / "applications" / f"{APP_ID}.desktop",
             data / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg"]
    paths += [data / "icons" / "hicolor" / f"{s}x{s}" / "apps" / f"{APP_ID}.png" for s in ICON_SIZES]
    removed = [p for p in paths if p.exists()]
    for p in removed:
        p.unlink()
    _refresh_caches(data)
    return removed


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="u2702a-scope", description="Agilent U2702A oscilloscope GUI")
    p.add_argument("--simulate", action="store_true", help="use a simulated scope (no hardware)")
    p.add_argument("--theme", choices=("system", "light", "dark"), help="override the colour theme")
    p.add_argument("--debug", action="store_true", help="verbose logging (incl. SCPI traffic)")
    p.add_argument("--install-desktop", action="store_true",
                   help="install the menu entry and icons for the current user, then exit")
    p.add_argument("--uninstall-desktop", action="store_true", help="remove the menu entry and icons, then exit")
    args = p.parse_args(argv)
    if args.install_desktop:
        for path in install_desktop():
            print(f"installed {path}")
        return 0
    if args.uninstall_desktop:
        for path in uninstall_desktop():
            print(f"removed {path}")
        return 0
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not args.debug:
        logging.getLogger("usb").setLevel(logging.WARNING)

    from PySide6.QtWidgets import QApplication

    from .. import __version__
    from .main_window import MainWindow
    app = QApplication(sys.argv[:1])
    app.setApplicationName("u2702a-scope")
    app.setApplicationDisplayName("U2702A Scope")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("u2702a")
    app.setDesktopFileName(APP_ID)
    app.setWindowIcon(app_icon())
    win = MainWindow(simulate=args.simulate, theme_mode=args.theme)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
