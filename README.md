# U2702A Scope for Linux

A lean, modern desktop GUI for the **Agilent / Keysight U2701A and U2702A USB
modular oscilloscopes** on Linux. Keysight only supports these scopes on
Windows; this app talks to them directly over USB (pyusb + a small USBTMC
implementation).

* Live waveform view (≈30 frames/s), Run / Stop / Single
* Two channels: V/div, offset, DC/AC coupling, bandwidth limit, probe ×1/×10/×100
* Time base with a linked **sample-rate ⇄ time/div** selector and trigger delay
* Edge trigger: CH1 / CH2 / EXT, rising / falling, level, Auto / Normal, 50 % button
* Automatic measurements (Vpp, min, max, mean, RMS, frequency, period)
* Time and voltage cursors (Δt, 1/Δt, ΔV, ΔV/Δt)
* Save the current waveform as **CSV**, **NumPy .npz** or **PNG** screenshot
* **Record** consecutive frames (with optional frame/time limit) to .npz or CSV
* Settings presets (JSON); last settings are restored on start
* Light, dark and follow-system themes
* Built-in **simulator** (`--simulate`) for trying the app without hardware

## Installation

Requirements: Python ≥ 3.10, Qt 6 (PySide6), libusb 1.0.

```bash
git clone <this repo> && cd agilent-u2702a-linux
python3 -m venv --system-site-packages .venv   # reuses a distro PySide6 if installed
.venv/bin/pip install -e .                       # add '.[dev]' for the test tools
```

### USB permissions (once)

The udev rule gives the logged-in user access to the scope in both of its USB
modes:

```bash
sudo install -m644 udev/70-agilent-u2702a.rules /etc/udev/rules.d/
sudo udevadm control --reload
sudo udevadm trigger --action=add --attr-match=idVendor=0957
```

> The file name must sort **before** `73-seat-late.rules`; otherwise the
> `uaccess` tag has no effect.

Optionally install the desktop entry:
`install -Dm644 packaging/u2702a-scope.desktop ~/.local/share/applications/u2702a-scope.desktop`

## Usage

```bash
.venv/bin/u2702a-scope              # real scope (connects automatically when plugged in)
.venv/bin/u2702a-scope --simulate   # simulated scope
.venv/bin/u2702a-scope --theme dark --debug
```

After power-up the scope enumerates as `0957:2818` (boot mode). On connect the
app switches it to its USBTMC mode (`0957:2918`); this takes a few seconds and
happens once per power cycle.

| Shortcut | Action |
|---|---|
| Space | Run / Stop |
| S | Single |
| Ctrl+S | Save waveform |
| Ctrl+R | Start / stop recording |
| Ctrl+Shift+T | Cycle theme (System → Light → Dark) |
| Mouse wheel on plot | Time/div (Shift: V/div of the active channel) |

### Notes and limitations

* The firmware returns a fixed **1256-point display record** per channel
  (125 points/div). The sample rate is therefore tied to the time base:
  `rate = 125 / (s/div)`, capped by the ADC. When the record has more points
  than the ADC actually sampled, the scope interpolates (shown as
  "interpolated").
* Probe attenuation and measurements are computed in software; the
  instrument itself only knows volts at its BNC input.
* Saved CSV files start with `# key: value` metadata lines (instrument, time,
  all settings). `.npz` files contain `t`, `ch1`/`ch2` (volts), the raw 8-bit
  codes and a JSON `metadata` string; recordings additionally contain
  per-frame timestamps and settings. Load with
  `u2702a.storage.load_npz(path)` or plain `numpy.load`.

## Diagnostics

`u2702a-probe` is a low-level tool for checking the connection and exploring
the (undocumented) command set:

```bash
.venv/bin/u2702a-probe info            # mode switch + *IDN?
.venv/bin/u2702a-probe q "TIM:SCAL?"   # send queries
.venv/bin/u2702a-probe sweep           # try a list of candidate queries
.venv/bin/u2702a-probe frames -n 50    # raw waveform blocks + statistics
```

What is known about the protocol is collected in [docs/PROTOCOL.md](docs/PROTOCOL.md).

## Development

```bash
.venv/bin/pip install -e '.[dev]'
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q
U2702A_HW=1 .venv/bin/python -m pytest -q tests/hw   # with a scope attached
```

Layout: `transport/` (USBTMC + boot-mode switch), `instrument/` (model, driver,
simulator, payload decoding), `acquisition.py` (worker thread),
`storage.py`, `measurements.py`, `gui/` (PySide6 + pyqtgraph).

## Troubleshooting

* **"No permission to access the scope"**: install the udev rule (above) and
  replug the scope.
* **Scope stays at `0957:2818`**: replug it and press *Connect* again. Run
  `u2702a-probe -v info` to see the boot sequence in detail.
* **Timeouts**: the firmware silently ignores unknown commands, so a wrong
  command shows up as a timeout. Run with `--debug` to log all SCPI traffic.

## License

MIT. Protocol details were partly learned from python-usbtmc (MIT) and from
published USB captures (see docs/PROTOCOL.md); no vendor code is included.
