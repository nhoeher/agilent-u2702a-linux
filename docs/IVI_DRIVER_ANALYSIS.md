# Keysight/Agilent U2701A IVI driver 1.3.5.0: static analysis

Source: `driver-ivic-ivicom-AgilentU2701A-1-3-5-0.msi`
(sha256 `98a596dc9254ec69c0fe5f4733dd7fae3206da935cc113c3f70f50ac925ae446`, downloaded from keysight.com by the
owner of the instrument). The analysis was static only: 7z/cabextract to unpack, Ghidra 12.2 headless on the
native DLL, `monodis` to disassemble the .NET assemblies to IL. No Windows binary was run. No vendor code is
reproduced here: only command strings, constants and paraphrased logic, with short references to where they occur.

Confidence legend: **H** = literal string and code path read directly. **M** = string read directly, but the
call path or argument formatting was inferred. **L** = inferred, or found only in an unused code path.

---------------------------------------------------------------------------------------------------------------

## 0. Key findings (TL;DR)

1. **The SCPI is not in the IVI DLL.** `AgU2701A.dll` is a Pacific MindWorks Nimbus shell with no I/O descriptor.
   Every instrument call goes through a COM object, CLSID `{2BD6429A-09B8-42E8-A5F3-F9F30ECAC1A1}`, interface
   `IAgilentU2701ALinkLib` `{248E46EB-2190-4BDD-B9B4-5B7039F47509}`. That object is a .NET assembly shipped in the
   same MSI (`Agilent.SeriesU2xxx.Scope.LinkLib.dll`). It sits on top of a scope model
   (`Agilent.SeriesU2xxx.Scope.Generic.dll`, internal codename **"Rimau"**, also used by AMM) and a VISA wrapper
   (`…Scope.IO.dll`, which P/Invokes `AGVISA32.DLL`). All the SCPI strings are in `Scope.Generic`.
2. **Deep memory transfer exists and is a single SCPI query:**
   `:WAVEFORM:RECALL? CHAN1,16M` (or `CHAN2`, or `32M`).
   The answer is one large definite-length block of exactly `N·1024·1024 + 12` bytes, read with **one** VISA read
   and a **300 s** timeout. `N` is 16 after `:RUN`/`:STOP` and 32 after `:SINGLE`. The driver drops the first 2060
   and the last 2048 bytes and returns the rest as raw unsigned bytes: 16 773 120 bytes for 16M. These are
   "without interleave or value conversion" (vendor help text). After a `:STOP`, the vendor code first polls
   `:WAVEFORM:TRIGGER?` until it stops returning `1` (the scope keeps filling memory) before it reads.
3. **Record length and sample rate are not instrument settings on U2701A/U2702A.** The driver computes both
   host-side from `:TIMEBASE:SCALE`:
   * the record is 1250 points per screen;
   * Fs = min(125/tdiv, 500 MSa/s) (exactly 250 MSa/s at 500 ns/div);
   * both double ("interleave") when only one channel is on, timebase mode is MAIN and tdiv < 500 ns.

   A query `ACQUIRE:SRATE?` exists in the code, but only on the path for scopes that are not "Rimau", so it is
   unused for this instrument. IVI `ConfigureRecord` ignores `MinNumPts`: it only sets
   `:TIMEBASE:SCALE = TimePerRecord/10` and `:TIMEBASE:POSITION = StartTime`.
4. **Acquisition type:** `:ACQUIRE:TYPE NORMAL|PEAK` is sent to the instrument. **AVERAGE is never sent:** it is
   mapped to NORMAL on the wire and averaging is done in software. `:ACQUIRE:COUNT` is only a local variable.
   PEAK only takes effect for tdiv > 200 ns (it changes the demux, see §3.2).
5. **`*RST`** is `*RST`, then a 10 s sleep, then the cached settings are re-applied, then `:RUN`.
   **AutoSetup/AutoScale has no SCPI command:** it is a host-side search algorithm. It uses `WAV:DATA?` records,
   software measurements and an edge counter in the status word.
6. **The `WAV:DATA?` status byte is decoded:** the first two bytes are a little-endian 16-bit word (bit fields in
   §3.2). In single-channel interleave mode the sample order is **B[0], A[0], B[1], A[1], …** (half B first).
7. **No USB-level boot or firmware logic is in this package.** `viUsbControlIn/Out` (VISA ordinals 293/294) are
   declared in the generic P/Invoke table but never called. No 0957:2818 or 0x047x/0x048x constants appear.
   Switching from boot mode to operational mode must be done by the Agilent IO Libraries USB driver, which is not
   in this MSI. The only firmware check found is an unused helper that tests whether the second `-`-separated
   field of the `*IDN?` revision equals 1.45.
8. **New commands to try:**
   * `:TIMEBASE:MODE MAIN|ROLL`
   * `:TRIGGER:MODE EDGE|GLITCH|TV` and the full `:TRIGGER:GLITCH:*` / `:TRIGGER:TV:*` sets
   * `:TRIGGER:NREJECT`, `:TRIGGER:EDGE:COUPLING AC|DC|LFR|HFR`, `:TRIGGER:SOURCE CHANNEL1|CHANNEL2|EXT`
   * `:WAVEFORM:TRIGGER?`, `:TER?`, `:DISPLAY:CLEAR`, `:FUNCTION:NOISEFLOOR 0|1`
   * `:SYSTEM:HEALTH?`, `:DIAG:TEMP? LOC`, `CAL:DATE?`/`CAL:TIME?`/`CAL:LABEL?`, `:CAL:TEMP?`
   * `:SYSTEM:CDES?`, `:CONF:SSI …`, `:OUTPUT:TRIGGER:SOURCE NONE|STRG`
   * calibration commands, listed only so they can be avoided (**DO NOT SEND**, §5).

---------------------------------------------------------------------------------------------------------------

## 1. Package contents

The MSI contains database tables plus `Driver.cab` (83 files). Real file names come from the MSI `File` table.

| CAB key | Installed name | Version | Role |
|---|---|---|---|
| `F_AGILENTU2701A_IVICOM_DLL` | `AgU2701A.dll` (PE32, 1.19 MB, linked 2011-10-18) | 1.3.5.0 | IVI-COM **and** IVI-C driver (exports `AgU2701A_*`, e.g. `AgU2701A_ReadFullWaveform`). Built with Nimbus 1.1.11.8; the whole Nimbus project XML is embedded as resource `NPROJX/30001` (zip). Contains **no** instrument SCPI except IEEE-488.2 boilerplate and the status-register code (§2.8). Wraps LinkLib through COM. |
| `F_IVI_DRIVER_SERVICE_DLL` / `_TLB` | `Agilent.SeriesU2xxx.Scope.LinkLib.dll` / `.tlb` | 0.8.3.0 | .NET `ServicedComponent`, COM-visible. Class `AgilentU2701ALinkLib` `{2BD6429A-…}` implements `IAgilentU2701ALinkLib` `{248E46EB-…}` (89 methods). Maps IVI concepts to the scope model. |
| `F_IVI_DRIVER_DLL1` | `Agilent.SeriesU2xxx.Scope.Generic.dll` | 0.7.17.0 | **The scope model and all SCPI:** `SCPICommand`, `Scope`, `SYS`, `Acquisition`, `TimeBase`, `Trigger`, channel classes, `DataEngine`, `DemuxGeneric`, `StatusBits`, `Calibration`, measurements, FFT, interpolation. Partly obfuscated (Dotfuscator renames private members to `ᜀ`, `ᜁ`, …); string literals are intact. Constructor strings include "AMM", so it is shared with Agilent Measurement Manager. |
| `F_IVI_DRIVER_DLL4` | `Agilent.SeriesU2xxx.Scope.IO.dll` | 0.7.17.0 | Transport: `DeviceIO` (VISA via P/Invoke to `AGVISA32.DLL` by ordinal), `ConnectionAIO` (USB/VISA), plus TCP, serial, file and SIM connections. `UsbHandler` handles WMI attach/detach events only. |
| `F_IVI_DRIVER_DLL5/3/7/2/6` | `…Scope.Type`, `…Interfaces`, `…Utilities`, `…Graph2`, `…UI.CustomControls` | 0.7.17.0 | `Preamble`/`Waveform` types (conversion formulas), interfaces, helpers, plotting and WinForms controls (including a "SaveFullWaveformWindow" dialog with no I/O). |
| `F_AGILENTU2701A_IVIC_H/FP/SUB/LIB` | `AgU2701A.h/.fp/.sub/.lib` | | IVI-C header, function panel, attribute list, import library. |
| `…IVICOMHELP_CHM/HXS/…` | `AgilentU2701A.chm` etc. | | Generated help. The "Instrument Command Reference" page is empty. |
| `…PIA…` | `Agilent.AgilentU2701A.Interop.dll` + policies | 1.3.5.0 | .NET interop assembly for the IVI-COM interface. |
| `F_IVI_DRIVER_*EXAMPLE*` | C/C++/C#/VB/VEE/LabVIEW examples | | Use `ReadWaveform` with 1250 points. The resource string `USB0::2391::10520::<serial>::0::INSTR` confirms operational PID 0x2918 over USBTMC. |
| `Binary.*` (MSI) | WiX custom actions and VBS config-store scripts | | Installer only. |

README revision history (relevant lines): 1.3.0.0 "Support 32 Meg data pulling"; 1.3.2.0 "Supported
ReadFullWaveform for IVI-C"; 1.3.3.0 "Removed support for Averaging".

### 1.1 How the call chain was established (evidence)

* `AgU2701A.dll` contains none of `WAV`, `ACQ`, `RUN`, `STOP` in ASCII, UTF-16 or simple XOR. The Nimbus project
  XML says `<NoIODescriptor><IODescriptor Type="None"/>`.
* Every IVI implementation function in the native DLL (range `0x10032ce0–0x1003bfd0`) calls through a COM pointer
  stored at offset `+0x338` of the root object. That pointer is created at `0x10006560` (fn `FUN_10006560`) as
  `CoCreateInstance({2BD6429A…}, IID {248E46EB…})`, followed by vtable slot `0x1c` with the VISA resource string.
* LinkLib's IL carries exactly these GUIDs as `GuidAttribute`s. The interface's method order, mapped to vtable
  offsets (slot = 0x1c + 4·index for a dual interface), matches every call observed in the native code. Examples:
  `0xdc` = `SetAcquisitionType(string)`, `0xe0` = `GetAcquisitionType()`,
  `0x17c` = `GetFullWaveform(byte[]&, int, int&)`, `0x154` = `TST()`, `0x10c` = `GetErrorQuery()`.

Selected IVI → LinkLib mapping, read from the native code (`AgU2701A.dll` impl address → LinkLib method):

| IVI member | impl @ | LinkLib method (slot) | Notes |
|---|---|---|---|
| `Measurement.ReadFullWaveform` | `0x10034900` | `GetFullWaveform(Data, channelIdx, Length)` (`0x17c`) | Error if channel is MathChannel (idx 2). Nothing else is done natively. |
| `Measurement.ReadWaveform` / `FetchWaveform` | `0x100345a0` / `0x10034760` | `GetMeasurementReadWaveform` (`0xd0`) / `…FetchWaveform` (`0xcc`) | First checks `GetChannelEnable` (`0x38`). |
| `Acquisition.RecordLength` | `0x10032ef0` | `GetAcquisitionRecordLength` (`0xc0`) | Host-computed (§3.4). |
| `Acquisition.SampleRate` | `0x10032f20` | `GetAcquisitionSampleRate(0)` and `(1)` (`0xbc`) | Calls it for both channels; returns the value only if both agree. |
| `Acquisition.Type` get/put | `0x10033380` / `0x100332b0` | `Get/SetAcquisitionType` (`0xe0`/`0xdc`) | Strings `NORMAL`/`PEAK`/`AVERAGE`. |
| `Acquisition.NumberOfAverages` | `0x10033100`/`0x10033150` | `Get/SetAcquisitionNumberOfAverages` (`0x108`/`0x104`) | The IVI class layer returns "not supported" since 1.3.3. |
| `Acquisition.TimePerRecord` / `StartTime` | `0x100330b0` / `0x10033020` | `SetAcquisitionTimePerRecord` (`0xc4`) / `SetAcquisitionStartTime` (`0xe4`) | |
| `Measurements.AutoSetup` | `0x10035350` | `SetMeasurementsAutoSetup` (`0xf8`) | Host algorithm (§3.6). |
| `Measurements.Initiate` / `Abort` | `0x10035430` / `0x100353c0` | `SetMeasurmentsRun` (`0xfc`) → `Scope.Single()`; `SetMeasurementsAbort` (`0xf4`) → `Scope.Stop()` | |
| `Utility.Reset` | `0x10039cc0` | `Reset()` (`0x24`), then `SetChannelEnable(0, true)` (`0x34`) | |
| `Utility.SelfTest` | `0x10039c10` | `TST()` (`0x154`) | |
| `Utility.ErrorQuery` | `0x10039d50` | `GetErrorQuery()` (`0x10c`), parsed with `%d,"%[^"]"` | |
| `System.ConfigureSynchronization` | `0x10036820` | `SetSynchronizationState(NONE/SLAVE/MASTER/STAR, line 0..7)` (`0x170`) | |
| `Calibration.Calibrate` | `0x100334b0` | `Calibrate()` (`0x128`) | **Writes calibration, DO NOT USE.** |

---------------------------------------------------------------------------------------------------------------

## 2. SCPI vocabulary found

### 2.0 How commands are formed and sent (`Scope.Generic` / `Scope.IO`)

* Each setting is an object holding a command root such as `:TIMEBASE:SCALE`.
  * **Set:** `"<root> <value>"` (format `"{0} {1}"`).
  * **Query:** `"<root>?"`. A few queries (`:DIAG:TEMP? LOC`, `:DIAG:FPGA:WR? <n>`) are sent verbatim.
* Channel commands are built as `":{0}:{1}"` with channel name `CHANNEL1`/`CHANNEL2`, e.g. `:CHANNEL1:SCALE`.
* Value formatting (`ConnectionAIO.ᜀ<T>`):
  * bool → `0`/`1`;
  * double/float/int → `.NET ToString(CultureInfo(""))`, i.e. invariant culture, e.g. `0.0001`, `5E-07`;
  * arrays → comma-separated.

  AMM captures show `1.000000E-001`, so the firmware accepts several number formats.
* `DeviceIO.Send` **appends `"\n"`** and writes with `viWrite`. Errors are handled as follows:
  * On `0xBFFF000E` (VI_ERROR_INV_OBJECT) it re-opens the session and retries, up to 3 times.
  * Otherwise, on error it queries `:SYSTEM:ERROR?` and caches the text.
* Reads use `viRead` into a 6144-byte buffer. A trailing LF is stripped from string replies.
* Definite-length replies (`SendAndReceiveDefiniteLength`):
  * check that `buf[0]=='#'`, read the digit count `n` from `buf[1]` and the length from `buf[2:2+n]`;
  * copy the payload from offset `n+2` into the caller's array;
  * return the payload length (so `#800000002"00"` returns 2).
* After **every successful set**, `GenericObjectSCPI.Send` **loops `*OPC?` until it returns non-zero** (the
  connection is "OPC compliant"). It then loops `:SYSTEM:ERROR?` until `0,…`, but only if an error handler is
  attached, which is not the case in the IVI path.
* If a set fails, the value is re-read with `<root>?`.
* VISA timeout attribute `VI_ATTR_TMO_VALUE` (`0x3FFF001A`): 5000 ms by default, 300 000 ms during deep-memory
  reads.
* A named mutex `RIMAU_HAL_<resource>` serialises access between processes (AMM and IVI).

### 2.1 IEEE-488.2 / system

| Command (exact) | Used by | Args → response | Evidence | Conf |
|---|---|---|---|---|
| `*IDN?` | `SYS.getIdentity`. Called at connect, up to 3 tries until model and serial parse. | → `AGILENT TECHNOLOGIES,U2702A,<serial>,<rev>`. Rejected if it starts with `#` or has fewer than 4 comma fields. Field 1 = model (checked against `U2701A`/`U2702A`/`U1610A`), field 2 = serial, field 3 = revision. | `SCPICommand::.cctor` `"*IDN"` + `ConnectorHelper.Query` adds `?` | H |
| `*CLS` | `SYS.clear` (connect, `ClearDeviceBuffer`) | — | same | H |
| `*RST` | `SYS.reset` (connect, IVI Reset) | — The driver then waits `ResetDelay` (connect) or **10 000 ms** (Reset). | `Scope.Reset`: `ldc.i4 10000` / `Thread.Sleep` | H |
| `*OPC?` | after every set; `SYS.opc` | → `1` (loops while `0`) | `GenericObjectSCPI..ctor` `"*OPC?"` | H |
| `*TST?` | `SYS.tst` (IVI SelfTest) | → int (0 = pass) | `"*TST"` + Query | H |
| `:SYSTEM:ERROR?` | `SYS.error`, `DeviceIO` auto error read, IVI ErrorQuery | → `<code>,"<text>"` | `"*:SYSTEM:ERROR"`, `DeviceIO.ᜄ` | H (string); **untested: AMM captures never show it** |
| `:SYSTEM:HEALTH?` | `SYS.deviceStatus` | → int | `SCPICommand.DEVICE_STATUS` | M |
| `:DIAG:TEMP? LOC` | `SYS.temperature` | → float (°C?), sent verbatim | `SCPICommand.DIAG_TEMP` + `Query2` | M |
| `:SYSTEM:CDES?` | `Misc.SystemCDES` (int array); queried at the end of connect init; IVI GeographicalAddress | → comma list of ints (chassis / slot description for the U2781A modular chassis) | `SCPICommand.SYSTEM_CDES` | M |
| `:SYSTEM:CDESCRIPTION` | defined only (`CARDCAGE_INFO`) | — | `.cctor` | L |
| `*STB` | not SCPI: `IConnection.readSTB` → `viReadSTB` (USBTMC READ_STATUS_BYTE control request) | → int16 | `DeviceIO.readSTB` | H |
| Status-register strings, sent raw by the IVI-COM DLL through LinkLib `SetConfigureServiceRequest`/`GetRegister`/`SetRegister`/`Clear`/`Preset`: `STAT:PRES; *CLS; *SRE %d; *ESE %d; :STAT:QUES:ENAB %d; :STAT:OPER:ENAB %d`, `STAT:OPER:{COND?,EVEN?,ENAB?,NTR?,PTR?}`, `STAT:QUES:…`, `*ESR?`, `*SRE?`, `*ESE?`, `*STB?` | IVI `Status.*` | — | Nimbus code in the embedded project XML and `.rdata` strings of `AgU2701A.dll` | L (generic Nimbus template; firmware support unknown) |

### 2.2 Run control

| Command | Used by | Notes | Conf |
|---|---|---|---|
| `:RUN` | `SYS.run` ← `Scope.Run` | Clears the "single" flag, so the deep-memory size becomes 16M. `Scope.Run` then calls `ClearChannelsData` → `:DISPLAY:CLEAR`. | H |
| `:STOP` | `SYS.stop` ← `Scope.Stop` | Clears the single flag (16M). In MAIN mode it is followed by the memory fill-up wait (§3.3). | H |
| `:SINGLE` | `SYS.single` ← `Scope.Single` (IVI Initiate/ReadWaveform) | **Sets the single flag, so the deep-memory size becomes 32M.** | H |
| `:DISPLAY:CLEAR` | `SYS.DisplayClear` ← `Scope.ClearChannelsData` (end of `Run()`) | Probably resets the record and averaging state on the scope. | H (string and path) |
| `RunControl.changeState`: `":" + STATE` | generic helper | Same as above. | M |

### 2.3 Acquisition

| Command | Used by | Args → response | Notes | Conf |
|---|---|---|---|---|
| `:ACQUIRE:TYPE <t>` / `?` | `Acquisition` (`GenericObjectScpiAcqType`) | `NORMAL`, `PEAK`. **`AVERAGE` is converted to `NORMAL` before sending.** The reply `NORM` is mapped to `NORMAL`; if AVERAGE was set, the query is answered from cache. | Enum `NORMAL=0, PEAK=1, AVERAGE=2`. `Send`: `if (t==2) t=0`. | H |
| `:ACQUIRE:COUNT` | `Acquisition.AverageCount` | Plain `GenericObject<int>`. **Never sent** (local average count). | | H |
| `ACQUIRE:SRATE?` (no leading colon) | `Acquisition.get_SampleRate` **only if `!IsRimau`** | → float. Never used for U2701A/U2702A/U1610A. | Worth one probe query (may time out). | H (code) / L (firmware) |
| `:INTERPOLATION` | `Misc.Interpolation` | Plain `GenericObject<bool>`. **Never sent**; sin(x)/x upsampling is done host-side. | | H |
| `:FUNCTION:NOISEFLOOR 0\|1` / `?` | `Misc.RandomDither` (`GenericObjectSCPI<bool>`) | Probably random dither for the ADC noise floor. | | M |

### 2.4 Timebase

| Command | Args | Notes | Conf |
|---|---|---|---|
| `:TIMEBASE:SCALE <s>` / `?` | 1 ns … 50 s in 1-2-5 steps (static list `1e-9 … 50`) | IVI `TimePerRecord = 10 × scale`. | H |
| `:TIMEBASE:POSITION <s>` / `?` | delay in s (IVI `StartTime`; `TIMEBASE_DELAY` is the same string) | Trigger position in display points = `round(points/2) − 4·round(pos·500e6/4)`, i.e. 4-sample steps of a 500 MHz clock. | H |
| `:TIMEBASE:MODE MAIN\|ROLL` / `?` | Enum `MAIN=0, DELAYED=1, XY=2, ROLL=3`. **DELAYED and XY are sent as MAIN** (zoom and XY are host-side). | ROLL mode changes the status-word layout (§3.2). | H |

### 2.5 Channels (n = 1, 2)

| Command | Type | Notes | Conf |
|---|---|---|---|
| `:CHANNEL<n>:SCALE <V>` / `?` | float | **Value sent = user value ÷ probe factor; queried value × probe factor.** Valid V/div list: 2 mV … 5 V (1-2-5). IVI `Range = 8 × scale`. | H |
| `:CHANNEL<n>:OFFSET <V>` / `?` | float | Divided by the probe factor like SCALE. | H |
| `:CHANNEL<n>:COUPLING AC\|DC` / `?` | string | IVI GND is rejected. | H |
| `:CHANNEL<n>:DISPLAY 0\|1` / `?` | bool | AMM sends `ON`/`OFF`; the driver sends `0`/`1`. | H |
| `:CHANNEL<n>:BWLIMIT 0\|1` / `?` | bool | | H |
| `:CHANNEL<n>:INVERT`, `:PROBE`, `:PROBE:SKEW`, `:VERNIER`, `:IMPEDANCE`, `:LABEL` | — | **Local only (`GenericObject`, never sent).** This explains why `CHANNEL1:PROBE?` times out. | H |

### 2.6 Trigger

| Command | Values | Notes | Conf |
|---|---|---|---|
| `:TRIGGER:MODE <m>` / `?` | `EDGE`, `GLITCH`, `TV` | Reply `GLIT` is mapped to `GLITCH`. IVI "Width" trigger = `GLITCH` with qualifier `RANGE`/`OUTRANGE`. Runt, AC-line and immediate triggers are not supported. | H |
| `:TRIGGER:SOURCE <s>` / `?` | `CHANNEL1`, `CHANNEL2`, `EXT` | Reply `CHAN1`/`CHAN2` is mapped to the long form; `EXTERNAL` is also recognised. AMM captures use `TRIGGER:EDGE:SOURCE`; this library uses `:TRIGGER:SOURCE`. | H |
| `:TRIGGER:EDGE:LEVEL <V>` / `?` | float | Every channel object keeps its own level and resends it when it becomes the source (value ÷ probe factor). IVI range check: channel source → channel vertical min/max; **EXT → −8 V … +8 V**. | H |
| `:TRIGGER:EDGE:SLOPE <s>` / `?` | `POSITIVE`, `NEGATIVE`, `EITHER`, `ALTERNATE` (replies `POS`, `NEG`, `EITH`, `ALT`) | | H |
| `:TRIGGER:EDGE:COUPLING <c>` / `?` | `AC`, `DC`, **`LFR`, `HFR`** (replies `LFREJECT`/`HFREJECT`) | `setReject(OFF)` restores the previous AC/DC value. `:TRIGGER:HFREJECT` and `:TRIGGER:EDGE:REJECT` are defined in the string table but unused. | H |
| `:TRIGGER:SWEEP AUTO\|NORMAL` / `?` | reply `NORM` → `NORMAL` | IVI TriggerModifier None→NORMAL, Auto→AUTO. | H |
| `:TRIGGER:HOLDOFF <s>` / `?` | float | | H |
| `:TRIGGER:NREJECT 0\|1` / `?` | bool | Noise reject. | H |
| `:TRIGGER:GLITCH:GREATERTHAN <s>` / `:LESSTHAN <s>` | float | Defaults 20 ns / 30 ns (default table `"20E-9"`, `"30E-9"`). IVI GlitchWidth is written to whichever of these the qualifier selects. | H |
| `:TRIGGER:GLITCH:POLARITY POSITIVE\|NEGATIVE` | | | H |
| `:TRIGGER:GLITCH:QUALIFIER GREATERTHAN\|LESSTHAN\|RANGE\|OUTRANGE` | replies `GRE`, `LESS`, `RANG`, `OUTRANG` | | H |
| `:TRIGGER:GLITCH:RANGE <t1>,<t2>` | float array, comma-separated | Lower bound must be below the upper bound (IVI check). | H |
| `:TRIGGER:TV:MODE <m>` | `FIELD1`/`FIE1`, `FIELD2`/`FIE2`, `AFIELDS`/`AFI`, `ALINES`/`ALIN`, `LFI1`, `LFI2` (line in field 1/2) | | H |
| `:TRIGGER:TV:LINE <n>` | int | | H |
| `:TRIGGER:TV:POLARITY POSITIVE\|NEGATIVE` | | | H |
| `:TRIGGER:TV:STANDARD NTSC\|PAL\|SECAM\|GENERIC` | replies `SEC`, `GEN` | | H |
| `:TER?` | → `0`/`1` | Trigger event register (`Trigger.State`, `GenericObjectSCPI<bool>`). The IVI `TriggerStatus` mostly uses the value cached from the data stream. | M |

### 2.7 Waveform data

| Command | Response | Used by | Conf |
|---|---|---|---|
| `:WAVEFORM:DATA?` | `#8NNNNNNNN` + payload. `NNNNNNNN=00000002` means no new record. Otherwise 2514 bytes: status word (2 B), CH1 half (1256 B), CH2 half (1256 B). Layout from `DemuxGeneric(bufsize=1256, offset=2)`. | `DataEngine.getData` / `getOffData`; Calibration | H |
| `:WAVEFORM:TRIGGER?` | int. **`1` while the scope is still filling acquisition memory after `:STOP`**; `loadOffData` polls until it is no longer 1. | `DataEngine.checkDataStatus`, `SYS.waveformTrigger` | H (code) / M (meaning) |
| **`:WAVEFORM:RECALL? CHAN1,16M`** (`CHAN2`; `32M`) | one block of `16·2^20 + 12` (or `32·2^20 + 12`) bytes. See §3.1. | `SYS.initWaveformRecall` / `readWaveformRecall` ← `loadWaveformRecallData` ← LinkLib `GetFullWaveform` | H |
| `:WAVEFORM:SOURCE <name>` | — | `DataEngine.selectChannel` (no caller found for Rimau) | M |
| `:WAVEFORM:SOURCE CHANNEL1;:WAVEFORM:PREAMBLE?` (one message) | preamble CSV (10 fields: format, type, points, count, xinc, xorig, xref, yinc, yorig/offset, yref) | channel helper (call site not found). `WAV:PRE?` alone times out on the instrument; this combined form is untested. | L |
| `:WAVEFORM:FORMAT BYTE`, `:WAVEFORM:POINTS 1000`, `:WAVEFORM:SOURCE {0};:WAVEFORM:DATA?` | — | `DataEngineNon`, the non-Rimau scope path. **Not used for U2701A/U2702A.** | H (code) / L (firmware) |

### 2.8 Modular-chassis synchronisation (U2781A)

| Command | Notes | Conf |
|---|---|---|
| `:CONF:SSI NONE` / `:CONF:SSI MAST, (@<line>)` / `:CONF:SSI SLAV, (@<line>)` / `?` | The reply `MAST,3` is reformatted to `MAST,(@3)`. `<line>` is 0…7. | H |
| `:OUTPUT:TRIGGER:SOURCE NONE\|STRG` | STRG = star trigger (IVI state "STAR"). | H |

### 2.9 Calibration and diagnostics (catalogued only, see §5)

| Command | Purpose | Conf |
|---|---|---|
| `CAL:DATE?`, `CAL:TIME?`, `CAL:LABEL?` | read the last calibration date/time/label (read-only) | H |
| `:CAL:TEMP?` | temperature at the last calibration (int) | H |
| `:CALIBRATE:SECURE:STATE OFF,"00000"` | unsecures calibration | H, **DO NOT SEND** |
| `:CAL:ADCGAIN:DEF`, `:CAL:ADCGAIN:CONFIGURE <a>,<b>`, `:CAL:ADCGAIN:CONF`, `:CAL:ADCGAIN:SAV?` | ADC gain calibration; the SAV query **saves to flash** | H, **DO NOT SEND** |
| `<CHANNELn>:OFFSET:CAL:DEF`, `<CHANNELn>:offset:cal <v>,vpd<i>,<x>`, `<CHANNELn>:scale:fac vpd<i>,<f>` | per-range offset/scale calibration tables (`vpd` indices for 2 mV … 5 V; relay `SET`/`CLR` table) | H, **DO NOT SEND** |
| `:CAL:DATE <d>`, `:CAL:TIME <t>`, `:CAL:LABEL "<s>"`, `:CAL:SAV?` | write metadata, then **save calibration** | H, **DO NOT SEND** |
| `:DIAG:FPGA:WR <addr>,<val>` / `diag:fpga:wr …` | raw FPGA/DAC register writes | H, **DO NOT SEND** |
| `:DIAG:FPGA:WR? <addr>` | raw FPGA register read | H, avoid (undocumented, side effects unknown) |

### 2.10 Features with no SCPI (host-side in the vendor stack)

* Averaging and its count.
* Probe attenuation, invert, vernier, probe skew.
* Interpolation / sin(x)/x.
* All measurements (`MEAS:*` does not exist; ~30 measurements are computed on the data). This explains why
  `MEAS:VPP?` times out.
* Math channel and FFT.
* Zoom; DELAYED and XY timebase modes.
* AutoScale.
* Record length and sample rate (§3.4).

---------------------------------------------------------------------------------------------------------------

## 3. Procedures

### 3.1 Deep-memory transfer (`ReadFullWaveform`), as implemented

Chain: IVI `Measurement.ReadFullWaveform` (native `0x10034900`) → LinkLib `GetFullWaveform(Data, Channel, length)`
→ `SYS.loadWaveformRecallData` → `SYS.initWaveformRecall` + `SYS.readWaveformRecall`.

1. **Precondition** (left to the caller): the scope is stopped. Either:
   * `:SINGLE` completed: the size string becomes **`32M`**; or
   * `:STOP` / `:RUN` was the last run command: the size string becomes **`16M`**.

   A flag is set in `SYS.single()` and cleared in `SYS.run()` and `SYS.stop()`. After a `:STOP` in MAIN mode, AMM
   and the IVI path poll **`:WAVEFORM:TRIGGER?`** while it returns `1`, sleeping 500 ms every 10 polls (the scope
   is still filling memory). They then fetch one screen with `:WAVEFORM:DATA?`, up to 20 tries until more than
   2 bytes come back (`DataEngine.loadOffData`, `Scope.Stop → ᜅ()`).
2. LinkLib sleeps **500 ms**. It maps channel 0 → `"CHAN1"` and 1 → `"CHAN2"`; the math channel is refused.
3. Save the VISA timeout and set `VI_ATTR_TMO_VALUE` = **300 000 ms**.
4. Lock the session and send exactly **`:WAVEFORM:RECALL? CHAN1,16M`**: concatenation of `":WAVEFORM:RECALL"`,
   `"? "`, channel, `","`, size, then `\n` from `DeviceIO`.
5. Allocate `MB·1024·1024 + 12` bytes (MB = 16 or 32) and do **one** `viRead` of that many bytes. VISA/USBTMC then
   issues as many bulk-IN transfers as needed. There is no chunking or offset command at SCPI level and no
   `WAV:STAR/STOP/POIN`.
6. Unlock and restore the timeout.
7. **Success only if the received byte count equals the buffer size**, i.e. exactly 16 777 228 bytes for 16M.
8. Return `Data = buf[2060 : len−2048]` and `Length = len − 4108` (16 773 120 for 16M, 33 550 336 for 32M).

Inferred response layout (M/L):

```
offset 0      : "#8NNNNNNNN"   (10 bytes, IEEE-488.2 definite block header)
offset 10     : 2 bytes        (very likely the same 16-bit status word as in WAV:DATA?)
offset 12     : 2^20·MB bytes of raw 8-bit ADC codes for the requested channel
                (the driver discards the first 2048 and the last 2048 samples)
```

The `NNNNNNNN` value and whether a trailing LF exists are unknown. The driver relies only on the fixed total
length. If an LF is present it falls inside the discarded tail. **On Linux:** issue one USBTMC
`REQUEST_DEV_DEP_MSG_IN` large enough for the whole block, or loop until EOM; use a long timeout; parse the
`#8` header; then apply the same trim.

Converting deep-memory samples (not in the package; best guess plus how to verify):

* **Voltage:** presumably identical to `WAV:DATA?`, i.e. `(code − 128) · Vdiv/32 + offset` with `Vdiv` and
  `offset` at the BNC. The vendor `Preamble.YValue` = `(raw − YRef[128]) · YIncrement + Offset`, with
  `YIncrement = Vdiv/32` and 256 codes.
* **Time base: unknown.** The IVI help only says the data is raw. Hypotheses to test:
  * (a) ADC rate = the fixed rate for the timebase (≤ 500 MSa/s, 1 GSa/s interleaved);
  * (b) memory is spread over a fixed window.

  Measure it by recalling a known-frequency signal at several `TIM:SCAL` settings.
* **Interleave:** the help text says interleaving is not undone. For one channel at tdiv < 500 ns, expect the two
  ADCs' samples to be either interleaved within one channel's 16M or split across `CHAN1`/`CHAN2`. Test both.
  §3.2 gives the order used on the normal path.
* **Trigger position** in the deep record: unknown. Test with a square wave and `:TIMEBASE:POSITION 0`.

### 3.2 Normal record (`WAV:DATA?`) decoding: new details

`DemuxGeneric(1256, 2)`: payload `[0..1]` = status, `A = payload[2 : 1258]` = CHANNEL1,
`B = payload[1258 : 2514]` = CHANNEL2.

* **Two channels, or tdiv ≥ 500 ns:** CH1 = A, CH2 = B. This holds even if the other channel is off, so with only
  CH2 on, its data is in B.
* **Interleave** (`ChannelInterleave`): exactly one channel on, timebase mode MAIN, tdiv < 500 ns, and
  `byteChannelState ≠ 3`. In that case:
  * NORMAL: `out[2i] = B[i]`, `out[2i+1] = A[i]`, giving 2512 samples, half the X increment and double the rate.
  * PEAK (peak demux is active when type = PEAK and tdiv > 200 ns): `out = B0, B1, A0, A1, B2, B3, A2, A3, …`
    (min/max pairs).
* **Status word** = `uint16` little-endian from payload bytes 0–1 (`StatusBits`). Normal mode:

  | bits | mask | meaning (vendor property name) |
  |---|---|---|
  | 0 | `0x0001` | `ForceTrigger` (1 = auto/forced; `TriggerFlag = !bit0`) |
  | 1–2 | `0x0006` | `TriggerLocation` |
  | 3–9 | `0x03F8` | `TriggerAutoScaleCounter` (edge counter used by AutoScale: edges/screen ≈ 2·value) |
  | 10 | `0x0400` | `TriggerAutoScaleCounterOverflow` |
  | 11–12 | `0x1800` | `TriggerOffLocation` |
  | 11–15 | `0xF800` | `MWPFCount` (overlaps the field above) |

  Roll mode (`:TIMEBASE:MODE ROLL`): bits 0–10 = `TrigerLocation`, bit 11 = `TriggerDetected`, bit 12 =
  `TriggerDiscontinue`, bits 13–15 reserved.
* **Volts:** `Preamble.YIncrement = Vdiv_bnc·(probe)/32`, `Offset = offset`, `YRef = 128`. This confirms the
  formula in `PROTOCOL.md`. Points per record = 1250 (1256 − 6) in the default mode.

### 3.3 Run / stop / single flow (vendor)

* **Run:** `:RUN`, start the poll thread (`WAV:DATA?` loop, discarding 2-byte "no data" replies), then
  `:DISPLAY:CLEAR`.
* **Single:** `Scope.flush()` (Rimau only; may drain one pending `WAV:DATA?`), then `:SINGLE`, then poll
  `WAV:DATA?` until a record arrives. IVI `ReadWaveform` uses a user timeout; `FetchWaveform` uses 5000 ms. Run
  commands (`:RUN`, `:STOP`, `:SINGLE`, `*RST`, `*CLS`) go through `ConnectorHelper.Send` directly, so the
  `*OPC?` loop of §2.0 only follows *setting* objects. AMM captures still show `*OPC?` after settings.
* **Stop:** `:STOP`, then poll `:WAVEFORM:TRIGGER?` while it is 1 (UI shows "filling memory"; cancellable), then
  one `WAV:DATA?` fetch. In ROLL mode it only sends `:STOP`.

### 3.4 Record length and sample rate (IVI read-only properties)

* `RecordLength` = `Acquisition.Points`:
  * 0 if no channel is on;
  * otherwise `TimeBase.points` (default 1250; for fast timebases computed as `10·tdiv / sample interval` from
    zoom tables);
  * ×2 when interleaved.
* `SampleRate` = `Acquisition.SampleRate` (IsRimau path), updated on every `:TIMEBASE:SCALE` change:
  * tdiv ≤ 200 ns → 500 MSa/s;
  * tdiv = 500 ns → 250 MSa/s;
  * otherwise `250e6 · 500e-9 / tdiv` = 125/tdiv;
  * ×2 when interleaved.
* **No SCPI sets memory depth, record length or sample rate.** The only memory-depth choice is implicit: 16M after
  run/stop, 32M after single, used by `:WAVEFORM:RECALL?`.

### 3.5 Acquisition type and averaging

* `IVI Type = Normal | PeakDetect | Average` → LinkLib strings `NORMAL` / `PEAK` / `AVERAGE`.
* On the wire only `:ACQUIRE:TYPE NORMAL` or `:ACQUIRE:TYPE PEAK` is sent, followed by the `*OPC?` loop.
* For AVERAGE, each channel creates a host-side averager over N records (`AverageCount`, default from the reset
  table). `:ACQUIRE:COUNT` is never sent.
* `isPeakMode` is true when type = PEAK and tdiv ≥ 500 ns. Peak demux applies when tdiv > 200 ns.

### 3.6 `*RST` and AutoScale

* **Reset:** `*RST`, sleep 10 s, re-apply the cached settings model (a per-device state file
  `<model>_<serial>_B.state` exists), then `:RUN`.
* **Connect / IVI Init always resets the scope:** `*CLS`, `*RST`, optional sleep, `*IDN?`, then the model objects
  are built, then `:SYSTEM:CDES?`.
* **AutoScale** (`Scope.AutoScale`) is entirely host-side:
  1. `Run()` (`:RUN` + `:DISPLAY:CLEAR`), then stop the poll threads.
  2. Force MAIN mode, EDGE trigger, DC trigger coupling, POSITIVE slope, holdoff/delay 0, NORMAL acquisition.
  3. For each channel: AC coupling, measure Vpp on `WAV:DATA?` records, pick V/div from the list, switch to DC,
     measure the average, set the offset.
  4. Timebase search: PEAK acquisition plus the status-word edge counter, adjusting until there are 10–100 edges
     per screen.
  5. `:RUN`.

  There is no `:AUTOSCALE`.

---------------------------------------------------------------------------------------------------------------

## 4. USB-level logic

* **None in this package.** `Scope.IO` P/Invokes the full VISA API from `AGVISA32.DLL` by ordinal: 128–147,
  200–219, 256–294 (`viOpenDefaultRM`=141, `viOpen`=131, `viRead`=256, `viWrite`=257, `viReadSTB`=259,
  `viClear`=260, …).
* Ordinals **293/294 (`viUsbControlOut`/`viUsbControlIn`)** are declared but have **no call sites** in any
  assembly.
* No constants for 0x0957/0x2818, `bRequest 0x0C` or `wIndex 0x047x/0x048x` exist in the native or .NET binaries.
* `UsbHandler` only watches WMI `Win32_USBControllerDevice` create/delete events (`USB\VID_xxxx&PID_xxxx\<serial>`)
  for attach/detach notification.
* The boot-mode (0x2818) to operational-mode (0x2918) switch must therefore be done by the IO Libraries' USB driver
  or INF, which is not part of this MSI. The sequence in `PROTOCOL.md` (from python-usbtmc) remains the only
  source.
* Firmware checks: `*IDN?` model must be in {U2701A, U2702A} (IVI: "Unrecognized model: %s."). An unused private
  helper in `Scope` parses the revision, splits it on `-`, and checks whether field [1] equals `1.45`.

---------------------------------------------------------------------------------------------------------------

## 5. Suggested verification on the real instrument (safest first)

General rules:
* Send one command per USBTMC message and follow each set with `*OPC?`, as the vendor does.
* A query the firmware does not support times out silently. Keep the existing timeout and `INITIATE_CLEAR`
  recovery.
* Record the reply, the latency and any `:SYSTEM:ERROR?` text.

### Tier 0: harmless queries

1. `*IDN?`, `*OPC?`
2. `:SYSTEM:ERROR?` (the vendor relies on it; check whether it answers `0,"No error"` or times out)
3. `:WAVEFORM:TRIGGER?` while running, then after `:STOP`; expect `1` for a while after STOP, then not 1
4. Settings queries:
   * `:ACQUIRE:TYPE?`
   * `:TIMEBASE:SCALE?`, `:TIMEBASE:POSITION?`, `:TIMEBASE:MODE?`
   * `:CHANNEL1:SCALE?`, `:CHANNEL1:OFFSET?`, `:CHANNEL1:COUPLING?`, `:CHANNEL1:DISPLAY?`, `:CHANNEL1:BWLIMIT?`
5. Trigger queries:
   * `:TRIGGER:MODE?`, `:TRIGGER:SOURCE?`, `:TRIGGER:EDGE:LEVEL?`, `:TRIGGER:EDGE:SLOPE?`, `:TRIGGER:EDGE:COUPLING?`
   * `:TRIGGER:SWEEP?`, `:TRIGGER:HOLDOFF?`, `:TRIGGER:NREJECT?`
   * `:TRIGGER:GLITCH:QUALIFIER?`, `:TRIGGER:GLITCH:POLARITY?`, `:TRIGGER:GLITCH:GREATERTHAN?`,
     `:TRIGGER:GLITCH:LESSTHAN?`, `:TRIGGER:GLITCH:RANGE?`
   * `:TRIGGER:TV:MODE?`, `:TRIGGER:TV:STANDARD?`, `:TRIGGER:TV:LINE?`, `:TRIGGER:TV:POLARITY?`
6. `:TER?`, `:FUNCTION:NOISEFLOOR?`, `:CONF:SSI?`, `:OUTPUT:TRIGGER:SOURCE?`, `:SYSTEM:CDES?`
7. `:SYSTEM:HEALTH?`, `:DIAG:TEMP? LOC`, `CAL:DATE?`, `CAL:TIME?`, `CAL:LABEL?`, `:CAL:TEMP?`
8. Expected to time out (confirms the host-side findings): `ACQUIRE:SRATE?`, `:ACQUIRE:COUNT?`,
   `:INTERPOLATION?`, `:WAVEFORM:SOURCE CHANNEL1;:WAVEFORM:PREAMBLE?`

### Tier 1: volatile setting changes (restore afterwards; all are reset by `*RST`)

9. `:TRIGGER:SOURCE CHANNEL1` / `EXT` (compare with the AMM form `TRIGGER:EDGE:SOURCE`)
10. `:TRIGGER:EDGE:COUPLING LFR`, then `HFR`, then `DC`; `:TRIGGER:NREJECT 1`, then `0`
11. `:ACQUIRE:TYPE PEAK` at 1 ms/div. Look for min/max pairs in `WAV:DATA?`. Then `:ACQUIRE:TYPE NORMAL`.
12. Single-channel interleave: CH2 off, 100 ns/div, `WAV:DATA?`. Verify that the order `B0, A0, B1, A1, …` gives a
    smooth trace.
13. `:TIMEBASE:MODE ROLL` at ≥ 100 ms/div. Observe the roll-mode status bits. Then `:TIMEBASE:MODE MAIN`.
14. `:TRIGGER:MODE GLITCH` + `:TRIGGER:GLITCH:QUALIFIER LESSTHAN` + `:TRIGGER:GLITCH:LESSTHAN 30E-9`; TV trigger.
    Restore with `:TRIGGER:MODE EDGE`.
15. `:CHANNEL1:DISPLAY 0`/`1` (numeric form), `:FUNCTION:NOISEFLOOR 1`, then `0`, `:DISPLAY:CLEAR` after `:RUN`.

### Tier 2: heavier but still volatile

16. `*RST`, then wait 10 s and resend your configuration. The vendor does this on every connect.
17. `*TST?`. Self-test may take seconds and leaves the scope in an unknown setup; send `*RST` afterwards.
18. **Deep memory:**
    1. Set up a signal, then `:STOP`; poll `:WAVEFORM:TRIGGER?` until it is not 1.
    2. Send `:WAVEFORM:RECALL? CHAN1,16M` with a ≥ 300 s timeout and read until EOM. Expect 16 777 228 bytes
       starting with `#8`.
    3. Repeat after `:SINGLE` with `32M`, and with `CHAN2`.
    4. Check the 2 bytes after the header and the presence of a trailing LF.
    5. Determine the sample interval and trigger index with a known signal.
    6. If the transfer stalls, send USBTMC `INITIATE_CLEAR` / `viClear` and power-cycle if needed. Nothing
       persistent is touched.

### DO NOT SEND (persistent calibration / flash / raw hardware)

* `:CALIBRATE:SECURE:STATE OFF,"00000"`
* `:CAL:SAV` / `:CAL:SAV?`
* `:CAL:ADCGAIN:DEF`, `:CAL:ADCGAIN:CONF…`, `:CAL:ADCGAIN:CONFIGURE …`, `:CAL:ADCGAIN:SAV` / `?`
* `:CAL:DATE <x>`, `:CAL:TIME <x>`, `:CAL:LABEL "<x>"` (the set forms)
* `CHANNEL<n>:OFFSET:CAL:DEF`, `CHANNEL<n>:offset:cal …`, `CHANNEL<n>:scale:fac …`
* `:DIAG:FPGA:WR <a>,<v>`, `diag:fpga:wr …`. Avoid `:DIAG:FPGA:WR? <a>` too.
* IVI/LinkLib `Calibrate()`, which runs the whole sequence above and saves to the instrument.
* Any USB vendor control request other than the documented mode switch. None were found in this driver.

---------------------------------------------------------------------------------------------------------------

## 6. Reproducing the analysis

The installer was only unpacked and read; nothing from it was executed.

| Step | Tool | Result |
|---|---|---|
| Unpack the MSI streams and embedded CABs | `7z`, `cabextract` | driver DLLs, .NET assemblies, help files, Nimbus project XML |
| Map CAB file keys to real file names | MSI `File` table | .NET assemblies under their real names |
| Disassemble the .NET assemblies | `monodis` | full IL; every string literal with its class::method |
| Analyse the native IVI DLL | Ghidra (headless) | call chain from the IVI entry points into the .NET component |
| Read the help files | `7z` on the `.chm` | documented semantics of properties and methods |

Key IL locations (condensed IL, class::method, IL offset):

| What | Where |
|---|---|
| Deep-memory request | `SYS::initWaveformRecall` @0x002b–0x004f |
| Deep-memory read size | `SYS::readWaveformRecall` @0x0012–0x0026 |
| Deep-memory timeout | `SYS::loadWaveformRecallData` @0x000c–0x0029 |
| Deep-memory trim | `AgilentU2701ALinkLib::GetFullWaveform` @0x0052–0x00b8 |
| Status bits | `NormalModeStatusBits`, `RollModeStatusBits` |
| Demux | `DemuxGeneric::getChannelData`, `::ᜁ`, `::ᜀ` |
| Sample rate | `Acquisition::TimePerDivChangedHandler`, `::get_SampleRate` |
| Interleave condition | `Scope::get_ChannelInterleave` |
| AVERAGE→NORMAL | `Acquisition/GenericObjectScpiAcqType::Send` |
| Reset | `Scope::Reset` |
| AutoScale | `Scope::AutoScale` |
| `*OPC?` loop | `GenericObjectSCPI\`1::Send` |
| Transport | `DeviceIO::Send` / `::SendAndReceiveDefiniteLength` |
