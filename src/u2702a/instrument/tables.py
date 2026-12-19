"""Value tables (1-2-5 sequences), sample-rate mapping and engineering formatting."""

from __future__ import annotations

import math

# Record geometry (display record of WAV:DATA?): 1256 points, 125 points/div.
RECORD_POINTS = 1256
POINTS_PER_DIV = 125
TRIGGER_INDEX = 628  # sample index of the trigger point when position == 0

# Real ADC rate limits (TODO verify on hardware: single-channel interleaving)
MAX_RATE_ONE_CHANNEL = 1e9
MAX_RATE_TWO_CHANNELS = 500e6


def _seq125(lo_exp: int, hi_exp: int, start: float, stop: float) -> list[float]:
    out = []
    for e in range(lo_exp, hi_exp + 1):
        for m in (1, 2, 5):
            v = round(m * 10.0**e, 15)
            if start * 0.999 <= v <= stop * 1.001:
                out.append(float(f"{v:.3g}"))
    return out


# V/div at the BNC input (multiply by probe factor for display)
VDIV_BNC = _seq125(-3, 1, 2e-3, 5.0)  # 2 mV ... 5 V
# s/div
TDIV = _seq125(-9, 1, 1e-9, 50.0)  # 1 ns ... 50 s

VDIV_MIN, VDIV_MAX = VDIV_BNC[0], VDIV_BNC[-1]
TDIV_MIN, TDIV_MAX = TDIV[0], TDIV[-1]


def max_real_rate(n_enabled: int) -> float:
    return MAX_RATE_ONE_CHANNEL if n_enabled <= 1 else MAX_RATE_TWO_CHANNELS


def nominal_rate(tdiv: float) -> float:
    """Point rate of the display record (points / second)."""
    return POINTS_PER_DIV / tdiv


def effective_rate(tdiv: float, n_enabled: int = 1) -> float:
    """Rate at which the ADC actually samples for this timebase."""
    return min(nominal_rate(tdiv), max_real_rate(n_enabled))


def is_interpolated(tdiv: float, n_enabled: int = 1) -> bool:
    return nominal_rate(tdiv) > max_real_rate(n_enabled) * 1.0001


def sample_interval(tdiv: float) -> float:
    return tdiv / POINTS_PER_DIV


def rate_choices(n_enabled: int = 1) -> list[tuple[float, float]]:
    """Unique effective sample rates (descending) for the linked rate selector.

    Returns [(rate, tdiv)] where tdiv is the *slowest* timebase giving that
    rate, i.e. picking a rate maximises the captured time window.
    """
    best: dict[float, float] = {}
    for td in TDIV:
        r = round(effective_rate(td, n_enabled), 6)
        if r not in best or td > best[r]:
            best[r] = td
    return sorted(best.items(), key=lambda kv: -kv[0])


def rate_for_tdiv(tdiv: float, n_enabled: int = 1) -> float:
    return round(effective_rate(tdiv, n_enabled), 6)


def nearest(table: list[float], value: float) -> float:
    """Nearest table entry (in log space)."""
    if value <= 0:
        return table[0]
    return min(table, key=lambda v: abs(math.log(v) - math.log(value)))


def step(table: list[float], value: float, delta: int) -> float:
    """Move ``delta`` steps through ``table`` from the entry nearest ``value``."""
    i = table.index(nearest(table, value))
    return table[max(0, min(len(table) - 1, i + delta))]


# --- engineering notation ---------------------------------------------------

_PREFIXES = {-15: "f", -12: "p", -9: "n", -6: "µ", -3: "m", 0: "", 3: "k", 6: "M", 9: "G", 12: "T"}
_PARSE_PREFIX = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6,
                 "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}


def eng(value: float, unit: str = "", digits: int = 3, sign: bool = False) -> str:
    """Format ``value`` with an SI prefix, e.g. eng(0.0025, 'V') -> '2.5 mV'."""
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "—"
    if value == 0:
        return f"{'+' if sign else ''}0 {unit}".rstrip()
    exp = int(math.floor(math.log10(abs(value)) / 3) * 3)
    exp = max(-15, min(12, exp))
    mant = value / 10.0**exp
    # avoid "1000 mV" after rounding
    if abs(float(f"{mant:.{digits}g}")) >= 1000 and exp < 12:
        exp += 3
        mant = value / 10.0**exp
    s = f"{mant:{'+' if sign else ''}.{digits}g}"
    return f"{s} {_PREFIXES[exp]}{unit}".rstrip()


def parse_eng(text: str, unit: str = "") -> float:
    """Parse '2.5m', '2.5 mV', '100u', '1e-3', '-0.2 V' -> float. Raises ValueError."""
    t = text.strip().replace(",", ".")
    if unit and t.lower().endswith(unit.lower()):
        t = t[: -len(unit)].strip()
    for suffix in ("Sa/s", "S/s", "Hz", "V", "s"):
        if t.endswith(suffix):
            t = t[: -len(suffix)].strip()
            break
    if not t:
        raise ValueError("empty")
    mult = 1.0
    if t[-1] in _PARSE_PREFIX and not t[-1].isdigit():
        # 'm' could be milli; 'M' mega
        mult = _PARSE_PREFIX[t[-1]]
        t = t[:-1].strip()
    return float(t) * mult
