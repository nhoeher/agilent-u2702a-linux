# U2701A / U2702A USB protocol notes

Everything the software relies on, with its provenance. Keysight documents only
an IVI-COM/IVI-C driver for this instrument; the firmware nevertheless accepts a
small, undocumented SCPI dialect over USBTMC.

Legend: **[C]** seen in USB captures of Agilent Measurement Manager (published
with github.com/Luca-Timo/Agilent-U2702A), **[P]** from python-usbtmc,
**[D]** Keysight documentation, **[V]** static analysis of Keysight's IVI driver
package (see IVI_DRIVER_ANALYSIS.md), **[H]** verified on our own hardware
(U2702A, firmware V2.47-2.05-1.05, 2026-12-20),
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
(~1 s on our unit) **[H]**. Implementation: `src/u2702a/transport/modeswitch.py`.
The IN requests return model, version strings, e.g. `U2702A`, `1.05`,
`V2.47-2.05` **[H]**.

## 2. Transport

Standard USBTMC bulk messages (12-byte headers), commands sent **without** a
trailing newline (EOM bit terminates), responses end in LF **[C]**.
Unknown queries are not answered (they time out) **[C][H]**, so every timeout is
followed by a USBTMC `INITIATE_CLEAR`. They do, however, push
`-113,"Undefined header"` into the error queue, readable with `SYST:ERR?` **[H]**.
Bulk-IN throughput is ~3.5 MB/s regardless of transfer size **[H]**.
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

More queries answering on our unit **[H]**: `SYST:ERR?`, `*ESR?`, `*STB?`, `*TST?`,
`SYST:VERS?` (1997.0), `ACQ:TYPE?`, `TIM:RANG?`, `TIM:REF?`, `TIM:MODE?`, `TIM:DEL?`,
`TRIGGER:EDGE:COUPLING?`, `TRIGGER:NREJECT?`, `TER?` (always +1, useless),
`OPER:COND?`, `:WAVEFORM:TRIGGER?`, `:SYSTEM:CDES?`, `:SYSTEM:HEALTH?`,
`CAL:DATE?`, `:DIAG:TEMP? LOC`.
`ACQ:TYPE NORMAL|PEAK` exists; averaging is done on the PC by the vendor software **[V]**.

Not available (time out): `WAV:PRE?`, `MEAS:*`, `CHANNEL<n>:PROBE?` **[C]**,
`ACQ:SRAT?`, `ACQ:POIN?`, `WAV:POIN?`, `WAV:FORM?` **[H]**.
**Never send** the calibration / FPGA commands listed in IVI_DRIVER_ANALYSIS.md §2.9.
Probe attenuation and measurements are therefore handled in software.
Sample rate and record length are **not** settable over this interface [D].

## 4. `WAV:DATA?` payload

IEEE 488.2 definite block `#8NNNNNNNN<payload>\n`.

* `NNNNNNNN = 00000002`, payload `"00"` → no new record yet, poll again.
* `NNNNNNNN = 00002514` → record:

| bytes | content |
|---|---|
| `[0:2]` | 16-bit LE status word; bit 0 = auto-/force-triggered **[H]** (1 when no real trigger occurred); bits 1–2 trigger location, 3–9 edge counter … **[V]** |
| `[2:1258]` | half A: 1256 × uint8 |
| `[1258:2514]` | half B: 1256 × uint8 |

Half A is CH1 and half B is CH2, also when only one channel is on **[V]**.
Exception: exactly one channel on and time base < 500 ns/div → both ADCs
sample that channel interleaved, record = `B0, A0, B1, A1, …` (2512 points,
2× rate, 1 GSa/s) **[V][H]**.

Conversion **[C][H]**:

```
V_bnc = (code − 128) · (8 · Vdiv_bnc / 256) + offset_bnc      # 32 codes/div
t_i   = (i − 629.3) · tdiv / 125 + position                   # 125 points/div
        (interleaved: (i − 1259.1) · tdiv / 250 + position)
```

The trigger index 629.3 was measured with a sharp edge (500 ns … 100 µs/div);
the scope's trigger jitter is ±1.1 samples **[H]**. ADC rate =
min(125/tdiv, 500 MSa/s), ×2 when interleaved **[V][H]**.

Above ≈ 250 MSa/s per channel the 1250-point record is partly interpolated by
the scope (data sheet: sin(x)/x for 1 ns … 100 ns/div) [D].

In RUN mode `WAV:DATA?` can be polled continuously (≈87 records/s at
200 µs/div on our unit) **[H]**; no duplicates are returned while running.
After `:STOP` the last record is returned repeatedly. After `:SINGLE` the
firmware delivers **two distinct records** (~55 ms and ~95 ms after the
command) and then repeats the second → poll until the record repeats **[H]**.
Trigger level and slope behave as expected (Normal mode delivers nothing when
the level is out of reach); beware that fast logic edges ring well beyond
their nominal levels through a ×10 probe **[H]**.

## 5. Deep memory

`:WAVEFORM:RECALL? CHAN<n>,16M` after `:STOP`, or `…,32M` after `:SINGLE`
**[V][H]**. Other sizes are ignored (16M is always returned after Stop) **[H]**.
After `:STOP` wait while `:WAVEFORM:TRIGGER?` returns 1 (memory still filling).

Response: `#8` + 8 digits (= samples + 2) + 2-byte status word + 16 Mi / 32 Mi
uint8 samples **[H]**. Transfer takes ~4.7 s / ~9.5 s per channel **[H]**.

* Continuous record at `fs = 500 MSa/s / 2^k`, smallest k such that the record
  covers the 10 screen divisions (500 MSa/s up to 1 ms/div with 16M, 250 MSa/s at
  5 ms/div; 32M at 5 ms/div → 500 MSa/s) **[H]**. No interleaving in deep memory
  (single channel: `CHAN2` returns the same data as `CHAN1`) **[H]**.
* The trigger is nominally at the record centre, shifted by the trigger delay:
  `t_i = (i − N/2)/fs + position` — usually within ±2 samples, but after some
  reconfigurations (e.g. toggling a channel) the record is offset by up to a
  few µs (observed +1024 and +2281 samples) **[H]**. The app therefore reads the
  display record of the same acquisition (`WAV:DATA?` while stopped), matches
  it against the deep record, and snaps to the trigger-level crossing
  (`instrument/scope.py: locate_deep_trigger`); verified to ±2 ns **[H]**.
* The first ~1000 samples are not part of the continuous record; the vendor
  driver discards 2048 samples at each end, and so do we **[V][H]**.
* Same voltage conversion as `WAV:DATA?` **[H]**.

## 6. Open questions

* Does the boot sequence work on every unit/firmware? (python-usbtmc issue #42)
* Deep-memory time base beyond 5 ms/div and in roll mode (≥ 500 ms/div).
* Meaning of the upper status-word bits (no correlation with the trigger
  position was found) **[H]**.
