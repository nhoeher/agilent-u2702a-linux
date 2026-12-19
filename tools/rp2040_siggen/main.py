"""Test-signal generator for the U2702A GUI (MicroPython, any RP2040 board).

Flash MicroPython (RPI_PICO build), then copy this file as ``main.py``::

    mpremote cp tools/rp2040_siggen/main.py :main.py && mpremote reset

Outputs (3.3 V logic, all hardware PWM, so timing is crystal-accurate):

    GP14 main test signal, default 1 kHz square, 50 % duty  (reconfigurable)
    GP2  1 kHz, 25 % duty  -> rising and falling edges look different
    GP4  100 kHz square    -> for fast time bases
    GP6  10 µs pulse every 100 ms -> Normal-mode / single-shot trigger tests
    GP16 on-board WS2812 LED (RP2040-Zero) shows green while running

Reconfigure GP14 live without resetting the board, e.g.::

    mpremote resume exec "import main; main.sig(2000, 25)"   # 2 kHz, 25 %
"""

from machine import PWM, Pin

_pwms = {}


def _pwm(pin, freq, duty_percent=None, duty_ns=None):
    p = _pwms.get(pin)
    if p is None:
        p = PWM(Pin(pin))
        _pwms[pin] = p
    p.freq(int(freq))
    if duty_ns is not None:
        p.duty_ns(int(duty_ns))
    else:
        p.duty_u16(int(65535 * duty_percent / 100))
    return p


MAIN_PIN = 14  # PWM slice 7A, independent of the other outputs


def sig(freq=1000, duty_percent=50):
    """Set the main test signal on GP14."""
    _pwm(MAIN_PIN, freq, duty_percent)
    return (freq, duty_percent)


def off(pin=MAIN_PIN):
    p = _pwms.pop(pin, None)
    if p is not None:
        p.deinit()
    Pin(pin, Pin.OUT, value=0)


def setup():
    sig(1000, 50)  # GP14 (PWM slice 7)
    _pwm(2, 1000, 25)  # GP2 (slice 1)
    _pwm(4, 100_000, 50)  # GP4 (slice 2)
    _pwm(6, 10, duty_ns=10_000)  # GP6 (slice 3): 10 µs every 100 ms
    try:
        import neopixel

        led = neopixel.NeoPixel(Pin(16), 1)
        led[0] = (0, 16, 0)
        led.write()
    except Exception:
        pass


setup()
