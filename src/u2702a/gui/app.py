"""Application entry point: ``u2702a-scope [--simulate] [--theme light|dark|system]``."""

from __future__ import annotations

import argparse
import logging
import sys


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="u2702a-scope", description="Agilent U2702A oscilloscope GUI")
    p.add_argument("--simulate", action="store_true", help="use a simulated scope (no hardware)")
    p.add_argument("--theme", choices=("system", "light", "dark"), help="override the colour theme")
    p.add_argument("--debug", action="store_true", help="verbose logging (incl. SCPI traffic)")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not args.debug:
        logging.getLogger("usb").setLevel(logging.WARNING)

    from PySide6.QtWidgets import QApplication

    from .. import __version__
    from .main_window import MainWindow
    from .theme import icon

    app = QApplication(sys.argv[:1])
    app.setApplicationName("u2702a-scope")
    app.setApplicationDisplayName("U2702A Scope")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("u2702a")
    app.setDesktopFileName("u2702a-scope")
    win = MainWindow(simulate=args.simulate, theme_mode=args.theme)
    try:
        win.setWindowIcon(icon("app", "#4F7CFF", 64))
    except FileNotFoundError:
        pass
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
