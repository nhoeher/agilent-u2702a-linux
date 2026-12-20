import numpy as np
import pytest

from u2702a.instrument import tables
from u2702a.instrument.model import ScopeConfig
from u2702a.instrument.scope import config_commands
from u2702a.instrument.waveform import (
    FULL_PAYLOAD,
    NotReady,
    build_frame,
    codes_to_volts,
    make_payload,
    split_payload,
    time_axis,
    volts_to_codes,
)

N = tables.RECORD_POINTS


def test_tables_sequences():
    assert tables.VDIV_BNC[0] == 2e-3 and tables.VDIV_BNC[-1] == 5.0
    assert tables.VDIV_BNC[:4] == [2e-3, 5e-3, 10e-3, 20e-3]
    assert tables.TDIV[0] == 1e-9 and tables.TDIV[-1] == 50.0
    assert 1e-3 in tables.TDIV and 2e-3 in tables.TDIV and 5e-3 in tables.TDIV


def test_rate_mapping():
    assert tables.nominal_rate(1e-3) == pytest.approx(125e3)
    assert tables.sample_interval(100e-6) == pytest.approx(0.8e-6)
    assert not tables.is_interpolated(1e-3, 2)
    assert tables.is_interpolated(1e-9, 2)
    choices = tables.rate_choices(2)
    rates = [r for r, _ in choices]
    assert rates == sorted(rates, reverse=True) and len(set(rates)) == len(rates)
    assert rates[0] == tables.MAX_RATE_TWO_CHANNELS
    # picking the max rate gives the slowest timebase still reaching it
    td_max = dict(choices)[rates[0]]
    assert tables.effective_rate(td_max, 2) == tables.MAX_RATE_TWO_CHANNELS
    faster_than = [td for td in tables.TDIV if td > td_max]
    assert tables.effective_rate(faster_than[0], 2) < tables.MAX_RATE_TWO_CHANNELS
    for td in tables.TDIV:
        assert dict(choices)[tables.rate_for_tdiv(td, 2)] >= td


@pytest.mark.parametrize(
    "value,unit,text",
    [(0.0025, "V", "2.5 mV"), (1e-9, "s", "1 ns"), (125e3, "Sa/s", "125 kSa/s"), (0, "V", "0 V"),
     (-0.2, "V", "-200 mV"), (1.0, "V", "1 V"), (0.9999, "V", "1 V")],
)
def test_eng(value, unit, text):
    assert tables.eng(value, unit) == text


@pytest.mark.parametrize("text,val", [("2.5m", 2.5e-3), ("2.5 mV", 2.5e-3), ("100u", 100e-6), ("-0.2 V", -0.2),
                                      ("1e-3", 1e-3), ("3 µs", 3e-6), ("1,5", 1.5), ("2k", 2000)])
def test_parse_eng(text, val):
    assert tables.parse_eng(text) == pytest.approx(val)


def test_parse_eng_rejects_garbage():
    with pytest.raises(ValueError):
        tables.parse_eng("abc")
    with pytest.raises(ValueError):
        tables.parse_eng("")


def test_split_payload():
    a = np.arange(N, dtype=np.uint8)
    b = (255 - np.arange(N) % 256).astype(np.uint8)
    p = make_payload(5, a, b)
    assert len(p) == FULL_PAYLOAD == 2514
    st, ha, hb = split_payload(p)
    assert st == 5 and np.array_equal(ha, a) and np.array_equal(hb, b)
    with pytest.raises(NotReady):
        split_payload(b"00")
    with pytest.raises(ValueError):
        split_payload(b"\x00" * 100)


def test_code_volt_conversion_matches_capture_analysis():
    # 32 codes per division, 128 = screen centre
    assert codes_to_volts(np.array([128]), 1.0, 0.0)[0] == 0
    assert codes_to_volts(np.array([160]), 1.0, 0.0)[0] == pytest.approx(1.0)
    assert codes_to_volts(np.array([0]), 0.5, 0.1)[0] == pytest.approx(-4 * 0.5 + 0.1)
    v = np.linspace(-3.9, 3.9, 50)
    assert np.allclose(codes_to_volts(volts_to_codes(v, 1.0, 0.0), 1.0, 0.0), v, atol=1 / 64)


def test_time_axis():
    t = time_axis(100e-6, 0.0)
    assert len(t) == N
    assert np.interp(tables.TRIGGER_INDEX, np.arange(N), t) == pytest.approx(0, abs=1e-12)
    assert t[1] - t[0] == pytest.approx(0.8e-6)
    t2 = time_axis(100e-6, 50e-6)
    assert np.interp(tables.TRIGGER_INDEX, np.arange(N), t2) == pytest.approx(50e-6)
    # interleaved single-channel record: twice the points, half the interval, same trigger time
    ti = time_axis(100e-9, 0.0, n_enabled=1)
    assert len(ti) == 2 * N and ti[1] - ti[0] == pytest.approx(0.4e-9)
    assert np.interp(tables.trigger_index(100e-9, 1), np.arange(2 * N), ti) == pytest.approx(0, abs=1e-15)


def test_rate_model_matches_vendor_driver():
    # two channels: min(125/tdiv, 500 MSa/s)
    assert tables.effective_rate(200e-9, 2) == 500e6
    assert tables.effective_rate(500e-9, 2) == pytest.approx(250e6)
    assert tables.effective_rate(1e-3, 2) == pytest.approx(125e3)
    # one channel below 500 ns/div: interleaved, x2
    assert tables.interleaved(200e-9, 1) and not tables.interleaved(500e-9, 1) and not tables.interleaved(200e-9, 2)
    assert tables.effective_rate(200e-9, 1) == 1e9
    assert tables.record_points(200e-9, 1) == 2512 and tables.record_points(200e-9, 2) == 1256


def test_deep_sample_rate_rule():
    n16, n32 = tables.DEEP_POINTS_STOP, tables.DEEP_POINTS_SINGLE
    for td in (1e-9, 1e-6, 100e-6, 1e-3):
        assert tables.deep_sample_rate(td, n16) == 500e6  # verified on hardware
    assert tables.deep_sample_rate(5e-3, n16) == 250e6  # verified
    assert tables.deep_sample_rate(5e-3, n32) == 500e6  # verified (single shot)
    for td in tables.TDIV:
        r = tables.deep_sample_rate(td, n16)
        assert n16 / r >= 10 * td * 0.999 and (r == 500e6 or n16 / (2 * r) < 10 * td)


def test_channel_halves_and_interleave():
    a = np.full(N, 100, np.uint8)
    b = np.full(N, 200, np.uint8)
    cfg = ScopeConfig()
    cfg.ch(1).enabled, cfg.ch(2).enabled = False, True
    cfg.timebase.scale = 1e-6
    f = build_frame(make_payload(0, a, b), cfg)
    assert f.channels == [2] and np.all(f.raw[2] == 200)  # CH2 alone lives in half B
    cfg.ch(1).enabled, cfg.ch(2).enabled = True, False
    cfg.timebase.scale = 100e-9
    f = build_frame(make_payload(0, a, b), cfg)
    assert len(f.raw[1]) == 2 * N and f.raw[1][0] == 200 and f.raw[1][1] == 100  # B0, A0, B1, A1, ...
    assert f.real_sample_rate == 1e9


def test_build_frame_two_and_one_channel():
    cfg = ScopeConfig()
    cfg.ch(1).enabled = cfg.ch(2).enabled = True
    cfg.ch(1).scale, cfg.ch(1).probe = 10.0, 10.0  # 1 V/div at the BNC, ×10 probe
    a = np.full(N, 160, np.uint8)
    b = np.full(N, 96, np.uint8)
    f = build_frame(make_payload(1, a, b), cfg, 123.0)
    assert f.channels == [1, 2] and f.auto_triggered and f.timestamp == 123.0
    assert np.allclose(f.volts[1], 10.0)  # +1 div at 10 V/div
    assert np.allclose(f.volts[2], -1.0)
    cfg.ch(2).enabled = False
    f = build_frame(make_payload(0, a, b), cfg)
    assert f.channels == [1] and not f.auto_triggered


def test_config_commands_full_and_diff():
    cfg = ScopeConfig()
    full = config_commands(None, cfg)
    assert "TRIGGER:MODE EDGE" in full
    assert any(c.startswith("TIM:SCAL ") for c in full)
    assert "CHANNEL2:DISPLAY OFF" in full
    new = cfg.copy()
    assert config_commands(cfg, new) == []
    new.ch(1).probe = 10.0
    new.ch(1).scale = 10.0  # same BNC scale -> nothing to send for scale
    assert config_commands(cfg, new) == []
    new.trigger.level = 1.0  # CH1 ×10 -> 0.1 V at the BNC
    cmds = config_commands(cfg, new)
    assert cmds == ["TRIGGER:EDGE:LEVEL 1.000000E-01"]
    new.timebase.scale = 2e-3
    cmds = config_commands(cfg, new)
    assert "TIM:SCAL 2.000000E-03" in cmds and "TIMEBASE:POS 0.000000E+00" in cmds
    new2 = new.copy()
    new2.trigger.coupling, new2.trigger.noise_reject = "HFR", True
    assert config_commands(new, new2) == ["TRIGGER:EDGE:COUPLING HFR", "TRIGGER:NREJECT 1"]
    assert "TRIGGER:EDGE:COUPLING DC" in full and "TRIGGER:NREJECT 0" in full


def test_align_deep_to_display_finds_offset():
    from u2702a.instrument.waveform import align_deep_to_display, find_crossing_near

    rng = np.random.default_rng(0)
    fs, period = 500e6, 1e-3  # 1 kHz square at 500 MSa/s
    n = 4_000_000
    t = np.arange(n) / fs
    deep = np.where(np.mod(t + 0.3e-3, period) < period / 2, 185, 82).astype(np.uint8)
    deep = np.clip(deep + rng.normal(0, 1, n), 0, 255).astype(np.uint8)
    true_trig = n // 2 + 2281  # the trigger edge lies 2281 samples after the centre
    # make sure a rising edge sits exactly at true_trig
    shift = true_trig - int(np.nonzero(np.diff(deep[n // 2 - 300000:n // 2 + 300000].astype(int)) > 50)[0][0] + n // 2 - 300000 + 1)
    deep = np.roll(deep, shift)
    factor = 800.0  # 200 µs/div display record: 1.6 µs per point
    ti = 629.3
    k = np.arange(1256)
    disp = deep[np.rint(true_trig + (k - ti) * factor).astype(int)]
    est = align_deep_to_display(deep, disp, factor, ti, expected=n // 2)
    assert est is not None and abs(est - true_trig) < factor
    x = find_crossing_near(deep, est, 2.5 * factor, 133, rising=True)
    assert x is not None and abs(x - true_trig) < 2
    assert align_deep_to_display(deep, disp, 1.0, ti, n // 2) is None  # not oversampled


def test_find_crossing_near():
    from u2702a.instrument.waveform import find_crossing_near

    codes = np.full(20000, 90, np.uint8)
    codes[11024:] = 200
    x = find_crossing_near(codes, 10000, 2000, 150, rising=True)
    assert x is not None and abs(x - (11023 + 60 / 110)) < 1e-9
    assert find_crossing_near(codes, 10000, 500, 150, rising=True) is None
    assert find_crossing_near(codes, 11000, 2000, 150, rising=False) is None


def test_driver_implements_the_scope_interface():
    """Guard against methods accidentally ending up outside the class body."""
    from u2702a.instrument.scope import U2702A, ScopeBase
    from u2702a.instrument.simulator import SimulatedScope

    for cls in (U2702A, SimulatedScope):
        for name in ("connect", "close", "apply", "run", "stop", "single", "fetch", "fetch_deep"):
            assert getattr(cls, name) is not getattr(ScopeBase, name, None), f"{cls.__name__}.{name} missing"


def _square_at(n, period, edge, rng):
    """Square wave (codes 82/185 + noise) with a rising edge exactly at index ``edge``."""
    i = np.arange(n)
    x = np.where(np.mod((i - edge) / period, 1.0) < 0.5, 185, 82).astype(float)
    return np.clip(x + rng.normal(0, 1, n), 0, 255).astype(np.uint8)


@pytest.mark.parametrize("factor,offset", [(40.0, 2281), (40.0, -1024), (800.0, 2281), (800.0, 0), (80.0, 1024)])
def test_align_deep_handles_known_offsets(factor, offset):
    from u2702a.instrument.waveform import align_deep_to_display

    rng = np.random.default_rng(1)
    n = 2_000_000
    nominal = n // 2
    true = nominal + offset
    deep = _square_at(n, 500_000, true, rng)  # 1 kHz at 500 MSa/s
    k = np.arange(1256) - 629.3
    disp = deep[np.rint(true + k * factor).astype(int)]
    est = align_deep_to_display(deep, disp, factor, 629.3, nominal)
    # coarse resolution is about one display sample; the crossing snap refines it
    assert est is not None and abs(est - true) <= factor
    from u2702a.instrument.waveform import find_crossing_near

    x = find_crossing_near(deep, est, 2.5 * factor, 133, rising=True)
    assert x is not None and abs(x - true) < 1.5


def test_align_deep_refuses_periodic_ambiguity():
    from u2702a.instrument.waveform import align_deep_to_display

    rng = np.random.default_rng(2)
    n, factor = 2_000_000, 800.0
    true = n // 2 + 2281
    deep = _square_at(n, 5000, true, rng)  # 100 kHz: period << search window
    disp = deep[np.rint(true + (np.arange(1256) - 629.3) * factor).astype(int)]
    assert align_deep_to_display(deep, disp, factor, 629.3, n // 2) is None


def test_locate_deep_trigger_falls_back_to_nominal():
    from u2702a.instrument.model import ScopeConfig
    from u2702a.instrument.scope import locate_deep_trigger

    cfg = ScopeConfig()  # CH1 source, rising, level 0 V at 1 V/div -> code 128
    n = 200_000
    codes = np.full(n, 100, np.uint8)
    codes[n // 2:] = 160  # edge exactly at the nominal centre
    idx, ok = locate_deep_trigger({1: codes}, cfg, 500e6, n // 2 - 0.5, None, 0)
    assert ok and abs(idx - (n // 2 - 1 + 28 / 60)) < 1e-9
    flat = np.full(n, 100, np.uint8)
    assert locate_deep_trigger({1: flat}, cfg, 500e6, n // 2, None, 0) == (None, False)
    # auto-triggered record without display match: not aligned
    assert locate_deep_trigger({1: codes}, cfg, 500e6, n // 2, None, 1) == (None, False)
