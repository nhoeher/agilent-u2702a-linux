"""Desktop integration (writes into a temporary XDG_DATA_HOME)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from u2702a.gui import app  # noqa: E402


def test_install_and_uninstall_desktop(tmp_path, monkeypatch, qapp):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(app, "_refresh_caches", lambda data: None)
    written = app.install_desktop(exe="/opt/test/u2702a-scope")
    desktop = tmp_path / "applications" / "u2702a-scope.desktop"
    assert desktop in written and desktop.exists()
    text = desktop.read_text()
    assert "Name=U2702A Scope" in text and "Exec=/opt/test/u2702a-scope" in text and "Icon=u2702a-scope" in text
    for size in (16, 48, 256):
        png = tmp_path / "icons" / "hicolor" / f"{size}x{size}" / "apps" / "u2702a-scope.png"
        assert png.exists() and png.stat().st_size > 100
    assert (tmp_path / "icons" / "hicolor" / "scalable" / "apps" / "u2702a-scope.svg").exists()
    assert not app.app_icon().isNull()
    removed = app.uninstall_desktop()
    assert desktop in removed and not desktop.exists()
