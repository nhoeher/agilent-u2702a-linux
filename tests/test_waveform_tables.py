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
    assert t[tables.TRIGGER_INDEX] == 0
    assert t[1] - t[0] == pytest.approx(0.8e-6)
    t2 = time_axis(100e-6, 50e-6)
    assert t2[tables.TRIGGER_INDEX] == pytest.approx(50e-6)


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
