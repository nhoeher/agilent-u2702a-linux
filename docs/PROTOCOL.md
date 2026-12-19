# U2701A / U2702A USB protocol notes

Everything the software relies on, with its provenance. Keysight documents only
an IVI-COM/IVI-C driver for this instrument; the firmware nevertheless accepts a
small, undocumented SCPI dialect over USBTMC.

Legend: **[C]** seen in USB captures of Agilent Measurement Manager (published
with github.com/Luca-Timo/Agilent-U2702A), **[P]** from python-usbtmc,
**[D]** Keysight documentation, **[H]** verified on our own hardware,
**[?]** assumption / not yet verified.

## 1. Enumeration and boot mode

| State | VID:PID | Interface |
|---|---|---|
| after power-up ("firmware update" mode) | `0957:2818` | vendor class, EP1 interrupt in/out, EP2 bulk in/out |
| operational | `0957:2918` | USBTMC-USB488 (class FE/03/01) |

Switch sequence, once per power cycle **[P]** (all on EP0, `wValue = 0`):

| # | bmRequestType | bRequest | wIndex | data / wLength |
|---|---|---|---|---|
| 1 | `0xC0` (vendor, IN) | `0x0C` | `0x047E` | 1 |
| 2 | `0xC0` | `0x0C` | `0x047D` | 6 |
| 3 | `0xC0` | `0x0C` | `0x0484` | 5 |
| 4 | `0xC0` | `0x0C` | `0x0472` | 12 |
| 5 | `0xC0` | `0x0C` | `0x047A` | 1 |
| 6 | `0x40` (vendor, OUT) | `0x0C` | `0x0475` | `00 00 01 01 00 00 08 01` |

The device then re-enumerates as `0957:2918` with the same serial number
(allow up to ~20 s). Implementation: `src/u2702a/transport/modeswitch.py`.

## 2. Transport

Standard USBTMC bulk messages (12-byte headers), commands sent **without** a
trailing newline (EOM bit terminates), responses end in LF **[C]**.
Unknown commands/queries are silently ignored: a query simply times out
**[C]**, so every timeout is followed by a USBTMC `INITIATE_CLEAR`.
After each setting change, AMM sends `*OPC?` (scale changes take ~0.7 s) **[C]**.

## 3. Commands

Numbers formatted like `1.000000E-001` **[C]**. Channel `n` ∈ {1, 2}.

| Purpose | Command | Notes |
|---|---|---|
| identify | `*IDN?` | `AGILENT TECHNOLOGIES,U2702A,<serial>,<fw>` [C] |
| sync | `*OPC?`, `*CLS` | [C] |
| run control | `:RUN`, `:STOP`, `:SINGLE` | leading colon required [C] |
| channel on/off | `CHANNEL<n>:DISPLAY ON\|OFF` | [C] |
| V/div | `CHANNEL<n>:SCALE <v>` | 2 mV … 5 V at the BNC [C][D] |
| offset | `CHANNEL<n>:OFFSET <v>` | volts at screen centre [C] |
| coupling | `CHANNEL<n>:COUPLING DC\|AC` | [C] |
| BW limit | `CHANNEL<n>:BWLIMIT ON\|OFF` | [C] |
| time/div | `TIM:SCAL <s>` | 1 ns … 50 s [C][D] |
| delay | `TIMEBASE:POS <s>` | [C] |
| trigger type | `TRIGGER:MODE EDGE` | [C] |
| trigger source | `TRIGGER:EDGE:SOURCE CHAN1\|CHAN2\|EXT` | [C] |
| slope | `TRIG:EDGE:SLOPE POS\|NEG` | [C] |
| level | `TRIGGER:EDGE:LEVEL <v>` | volts at the BNC [C] |
| sweep | `TRIGGER:SWEEP AUTO\|NORM` | [C] |
| holdoff | `TRIGGER:HOLDOFF <s>` | min 60 ns [C] |
| waveform | `WAV:DATA?` | see §4 [C] |

Not available (time out): `WAV:PRE?`, `MEAS:*`, `CHANNEL<n>:PROBE?` **[C]**.
Probe attenuation and measurements are therefore handled in software.
Sample rate and record length are **not** settable over this interface [D].

## 4. `WAV:DATA?` payload

IEEE 488.2 definite block `#8NNNNNNNN<payload>\n`.

* `NNNNNNNN = 00000002`, payload `"00"` → no new record yet, poll again.
* `NNNNNNNN = 00002514` → record:

| bytes | content |
|---|---|
| `[0]` | status; bit 0 ≈ auto-/force-triggered [C, tentative] |
| `[1]` | `0x00` |
| `[2:1258]` | half A: 1256 × uint8 |
| `[1258:2514]` | half B: 1256 × uint8 |

Both channels on: A = CH1, B = CH2. One channel on: both halves contain that
channel (probably interleaved ADCs) [C, order unverified].

Conversion [C, numerically verified on captures]:

```
V_bnc = (code − 128) · (8 · Vdiv_bnc / 256) + offset_bnc      # 32 codes/div
t_i   = (i − 628) · tdiv / 125 + position                     # 125 points/div
```

Above ≈ 250 MSa/s per channel the 1250-point record is partly interpolated by
the scope (data sheet: sin(x)/x for 1 ns … 100 ns/div) [D].

In RUN mode `WAV:DATA?` can be polled continuously (~30 records/s at
100 µs/div) [C]. For single shots: `:SINGLE`, then poll until a record arrives.

## 5. Open questions (to verify on hardware)

* Does the boot sequence work on every unit/firmware? (python-usbtmc issue #42)
* Exact meaning of the status byte.
* Sample order of the two halves in single-channel mode (2× resolution?).
* `*RST`, `ACQ:TYPE`, averaging, `ACQ:SRAT?` behaviour.
* Deep-memory transfer (`ReadFullWaveform` in the IVI driver).
