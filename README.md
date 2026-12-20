# U2702A Scope for Linux

A lean, modern desktop GUI for the **Agilent / Keysight U2701A and U2702A USB
modular oscilloscopes** on Linux. Keysight only supports these scopes on
Windows; this app talks to them directly over USB (pyusb + a small USBTMC
implementation).

* Live waveform view (up to ≈90 frames/s), Run / Stop / Single
* Two channels: V/div, offset, DC/AC coupling, bandwidth limit, probe ×1/×10/×100
* Time base with a linked **sample-rate ⇄ time/div** selector and trigger delay
* Edge trigger: CH1 / CH2 / EXT, rising / falling, level, Auto / Normal, 50 % button,
  trigger coupling (DC / AC / LF reject / HF reject) and noise reject
* **Deep memory**: download the full acquisition memory (16 Mpts after Stop,
  32 Mpts after Single, up to 500 MSa/s, e.g. 67 ms at 2 ns resolution) and
  explore it in a zoomable viewer; save as .npz or the visible range as CSV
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

### Install for everyday use (menu entry + icon)

```bash
packaging/install.sh            # app via pipx (or a private venv) + menu entry + icons
packaging/install.sh --uninstall
```

This installs the app independently of the source tree (re-run it after
pulling changes) and adds **U2702A Scope** to your application launcher. A
development checkout can register itself instead with
`.venv/bin/u2702a-scope --install-desktop`.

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

* The live display uses the scope's **1256-point display record** per channel
  (125 points/div). Its sample rate is tied to the time base:
  `rate = min(125 / (s/div), 500 MSa/s)`. With a single channel below
  500 ns/div both ADCs are interleaved: 2512 points at up to 1 GSa/s. When the
  record has more points than the ADC sampled, the scope interpolates (shown as
  "interpolated"). The sample rate cannot be set independently on this
  instrument — not even by Keysight's own software.
* **Deep memory** is the way to get many more samples: after Stop or Single,
  press *Deep memory*. The transfer runs at ~3.5 MB/s (≈5 s per channel after
  Stop, ≈10 s after Single). The record rate is 500 MSa/s as long as the
  memory covers the screen (up to 1 ms/div after Stop), then halves per step.
* Probe attenuation and measurements are computed in software; the
  instrument itself only knows volts at its BNC input.
* Saved CSV files start with `# key: value` metadata lines (instrument, time,
  all settings). `.npz` files contain `t`, `ch1`/`ch2` (volts), the raw 8-bit
  codes and a JSON `metadata` string; recordings additionally contain
  per-frame timestamps and settings. Load with
  `u2702a.storage.load_npz(path)` or plain `numpy.load`.

## Test-signal generator (optional)

`tools/rp2040_siggen/main.py` turns any RP2040 board (Raspberry Pi Pico,
RP2040-Zero, …) into a reference signal source for checking the scope and the
app: flash MicroPython, copy the file as `main.py`
(`mpremote cp tools/rp2040_siggen/main.py :main.py + reset`). GP14 outputs a
1 kHz square wave (reconfigurable live), GP2 1 kHz/25 %, GP4 100 kHz and GP6 a
10 µs pulse every 100 ms. With it attached to CH1 (×10 probe), run the
hardware tests: `U2702A_HW=1 U2702A_SIGGEN=1 pytest -q tests/hw`.

## Diagnostics

`u2702a-probe` is a low-level tool for checking the connection and exploring
the (undocumented) command set:

```bash
.venv/bin/u2702a-probe info            # mode switch + *IDN?
.venv/bin/u2702a-probe q "TIM:SCAL?"   # send queries
.venv/bin/u2702a-probe sweep           # try a list of candidate queries
.venv/bin/u2702a-probe frames -n 50    # raw waveform blocks + statistics
```

What is known about the protocol is collected in [docs/PROTOCOL.md](docs/PROTOCOL.md);
[docs/IVI_DRIVER_ANALYSIS.md](docs/IVI_DRIVER_ANALYSIS.md) documents what the
official Windows driver sends (from static analysis, including commands that
must **never** be sent because they alter calibration data).

## Development

```bash
.venv/bin/pip install -e '.[dev]'
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q
U2702A_HW=1 .venv/bin/python -m pytest -q tests/hw   # with a scope attached
```

Layout: `transport/` (USBTMC + boot-mode switch), `instrument/` (model, driver,
simulator, payload decoding), `acquisition.py` (worker thread),
`storage.py`, `measurements.py`, `gui/` (PySide6 + pyqtgraph; `deep_view.py`
is the deep-memory viewer).

## Troubleshooting

* **The waveform occasionally jumps by half a period**: the scope triggered on
  ringing/noise of the *other* edge (typical for fast logic signals through a
  probe with a long ground lead, when the trigger level is close to the low
  or high level). Use **50 %**, or set trigger coupling to **HF rej** (or
  enable **Noise reject**) — verified to remove the effect completely.

* **"No permission to access the scope"**: install the udev rule (above) and
  replug the scope.
* **Scope stays at `0957:2818`**: replug it and press *Connect* again. Run
  `u2702a-probe -v info` to see the boot sequence in detail.
* **Timeouts**: the firmware silently ignores unknown commands, so a wrong
  command shows up as a timeout. Run with `--debug` to log all SCPI traffic.

## License

MIT. Protocol details were partly learned from python-usbtmc (MIT) and from
published USB captures (see docs/PROTOCOL.md); no vendor code is included.
