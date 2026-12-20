#!/usr/bin/env bash
# Install (or update) U2702A Scope for the current user:
#   * the application, in its own environment via pipx (reusing a distro PySide6)
#     or, without pipx, in a venv under ~/.local/share/u2702a-scope
#   * menu entry + icons (XDG, ~/.local/share/{applications,icons})
# Re-run after pulling changes to update. Uninstall:  packaging/install.sh --uninstall
# The udev rule (USB permissions) is separate and needs sudo, see README.md.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
VENV="$DATA/u2702a-scope/venv"

if [[ "${1:-}" == "--uninstall" ]]; then
    exe="$(command -v u2702a-scope || true)"
    [[ -z "$exe" && -x "$VENV/bin/u2702a-scope" ]] && exe="$VENV/bin/u2702a-scope"
    [[ -n "$exe" ]] && "$exe" --uninstall-desktop || true
    if command -v pipx >/dev/null && pipx list --short 2>/dev/null | grep -q '^u2702a-scope '; then
        pipx uninstall u2702a-scope
    fi
    rm -rf "$DATA/u2702a-scope"
    echo "U2702A Scope uninstalled."
    exit 0
fi

if command -v pipx >/dev/null; then
    echo ">> Installing with pipx (system site packages enabled for PySide6)…"
    pipx install --force --system-site-packages "$REPO"
    EXE="$(pipx environment --value PIPX_BIN_DIR 2>/dev/null || echo "$HOME/.local/bin")/u2702a-scope"
else
    echo ">> pipx not found, installing into $VENV …"
    python3 -m venv --system-site-packages "$VENV"
    "$VENV/bin/pip" install --upgrade --quiet "$REPO"
    EXE="$VENV/bin/u2702a-scope"
fi

echo ">> Installing menu entry and icons…"
"$EXE" --install-desktop >/dev/null
echo
echo "Done. Start 'U2702A Scope' from your application launcher, or run: $EXE"
if [[ ! -e /etc/udev/rules.d/70-agilent-u2702a.rules ]]; then
    echo "Note: the USB udev rule is not installed yet (see README.md, needs sudo)."
fi
