"""u2702a-probe: low-level diagnostics and SCPI discovery for the U2702A.

Examples::

    u2702a-probe info                 # find scope, mode-switch if needed, *IDN?
    u2702a-probe q "TIM:SCAL?"        # single query
    u2702a-probe w ":RUN"             # write (followed by *OPC? sync)
    u2702a-probe sweep                # try a list of candidate queries (safe, read-only)
    u2702a-probe sweep -f cmds.txt    # candidate queries from a file (one per line)
    u2702a-probe frames -n 50 -o captures/run1.npz   # grab raw WAV:DATA? blocks

Unknown commands are never answered by this firmware; they just time out.
Every timeout is followed by a USBTMC device clear so the session stays usable.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time

from .transport.modeswitch import list_scopes, open_usbtmc_device
from .transport.usbtmc import UsbtmcDevice, UsbtmcError, UsbtmcTimeout

DEFAULT_CANDIDATES = [
    # identification / status
    "*IDN?", "*OPC?", "*ESR?", "*STB?", "*OPT?", "*TST?", "SYST:ERR?", "SYST:VERS?",
    # acquisition
    "ACQ:TYPE?", "ACQ:MODE?", "ACQ:COUN?", "ACQ:AVER?", "ACQ:SRAT?", "ACQ:POIN?",
    "ACQ:MEMD?", "ACQ:DEPT?", "ACQ:SRAT:ANAL?",
    # waveform
    "WAV:POIN?", "WAV:FORM?", "WAV:MODE?", "WAV:POIN:MODE?", "WAV:BYT?", "WAV:XINC?",
    "WAV:XOR?", "WAV:YINC?", "WAV:YOR?", "WAV:COUN?",
    # timebase
    "TIM:SCAL?", "TIMEBASE:POS?", "TIM:RANG?", "TIM:REF?", "TIM:MODE?", "TIM:DEL?",
    # channels
    "CHANNEL1:SCALE?", "CHANNEL1:OFFSET?", "CHANNEL1:COUPLING?", "CHANNEL1:BWLIMIT?",
    "CHANNEL1:DISPLAY?", "CHANNEL1:RANGE?", "CHANNEL1:INVERT?", "CHANNEL1:IMPEDANCE?",
    "CHANNEL2:SCALE?", "CHANNEL2:DISPLAY?",
    # trigger
    "TRIGGER:MODE?", "TRIGGER:SWEEP?", "TRIGGER:EDGE:SOURCE?", "TRIG:EDGE:SLOPE?",
    "TRIGGER:EDGE:LEVEL?", "TRIGGER:EDGE:COUPLING?", "TRIGGER:HOLDOFF?", "TRIGGER:NREJECT?",
    "TRIG:STAT?", "TER?", ":TER?", "OPER:COND?", "AER?",
]


def connect(timeout_ms: int = 1500) -> UsbtmcDevice:
    dev = open_usbtmc_device(progress=lambda m: print(f"[usb] {m}", file=sys.stderr))
    return UsbtmcDevice(dev, timeout_ms=timeout_ms)


def safe_query(tmc: UsbtmcDevice, cmd: str, timeout_ms: int) -> tuple[str, str]:
    """Return (status, answer) where status in {ok, timeout, error}."""
    try:
        raw = tmc.query_raw(cmd, max_size=65536, timeout_ms=timeout_ms)
        if raw.startswith(b"#"):
            return "ok", f"<block {len(raw)} bytes> {raw[:24]!r}"
        return "ok", raw.decode("ascii", errors="replace").strip()
    except UsbtmcTimeout:
        tmc.clear()
        return "timeout", ""
    except UsbtmcError as e:
        tmc.clear()
        return "error", str(e)


def cmd_info(args) -> int:
    print("Attached:", list_scopes() or "none")
    tmc = connect()
    print("IDN:", tmc.query("*IDN?"))
    tmc.close()
    return 0


def cmd_query(args) -> int:
    tmc = connect()
    for c in args.cmd:
        st, ans = safe_query(tmc, c, args.timeout)
        print(f"{c:32s} {st:8s} {ans}")
    tmc.close()
    return 0


def cmd_write(args) -> int:
    tmc = connect()
    for c in args.cmd:
        tmc.write(c)
        t0 = time.monotonic()
        st, ans = safe_query(tmc, "*OPC?", max(args.timeout, 5000))
        print(f"{c:32s} -> *OPC? {st} {ans} ({(time.monotonic() - t0) * 1000:.0f} ms)")
    tmc.close()
    return 0


def cmd_sweep(args) -> int:
    cands = DEFAULT_CANDIDATES
    if args.file:
        with open(args.file) as fh:
            cands = [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
    tmc = connect()
    results = {}
    for c in cands:
        st, ans = safe_query(tmc, c, args.timeout)
        results[c] = {"status": st, "answer": ans}
        print(f"{c:32s} {st:8s} {ans}")
    tmc.close()
    if args.output:
        with open(args.output, "w") as fh:
            json.dump(results, fh, indent=2)
    return 0


def cmd_frames(args) -> int:
    import numpy as np

    tmc = connect()
    blocks, stamps, notready = [], [], 0
    t0 = time.monotonic()
    while len(blocks) < args.n and time.monotonic() - t0 < args.max_time:
        payload = tmc.query_block("WAV:DATA?", max_size=8192, timeout_ms=2000)
        if len(payload) <= 2:
            notready += 1
            time.sleep(0.003)
            continue
        blocks.append(np.frombuffer(payload, dtype=np.uint8).copy())
        stamps.append(time.monotonic() - t0)
    dt = time.monotonic() - t0
    tmc.close()
    print(f"{len(blocks)} blocks in {dt:.2f} s ({len(blocks) / dt:.1f}/s), {notready} not-ready polls")
    if not blocks:
        return 1
    lens = {len(b) for b in blocks}
    print("payload lengths:", lens)
    status = [int(b[0]) for b in blocks]
    print("status byte histogram:", {s: status.count(s) for s in sorted(set(status))})
    b = blocks[-1]
    a_half, b_half = b[2:1258], b[1258:2514]
    print(f"half A: min {a_half.min()} max {a_half.max()} mean {a_half.mean():.1f}")
    print(f"half B: min {b_half.min()} max {b_half.max()} mean {b_half.mean():.1f}")
    print(f"A==B: {np.mean(a_half == b_half) * 100:.1f}% identical samples")
    if args.output:
        width = max(lens)
        arr = np.zeros((len(blocks), width), dtype=np.uint8)
        for i, blk in enumerate(blocks):
            arr[i, : len(blk)] = blk
        np.savez_compressed(args.output, blocks=arr, t=np.array(stamps))
        print("saved", args.output)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="u2702a-probe", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("-t", "--timeout", type=int, default=800, help="query timeout in ms")
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("info").set_defaults(fn=cmd_info)
    q = sub.add_parser("q")
    q.add_argument("cmd", nargs="+")
    q.set_defaults(fn=cmd_query)
    w = sub.add_parser("w")
    w.add_argument("cmd", nargs="+")
    w.set_defaults(fn=cmd_write)
    s = sub.add_parser("sweep")
    s.add_argument("-f", "--file")
    s.add_argument("-o", "--output")
    s.set_defaults(fn=cmd_sweep)
    f = sub.add_parser("frames")
    f.add_argument("-n", type=int, default=30)
    f.add_argument("--max-time", type=float, default=20.0)
    f.add_argument("-o", "--output")
    f.set_defaults(fn=cmd_frames)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
