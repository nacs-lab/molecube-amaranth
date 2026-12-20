#

from molecube_amaranth.config import Config
from molecube_amaranth.io import sma_pin, ttl_bd_pin
import dataclasses

ttl_pins = []
for bank in range(2):
    for idx in range(28):
        if idx != 24:
            ttl_pins.append(ttl_bd_pin(0 if bank == 1 else 1, idx))
        elif bank == 0:
            ttl_pins.append(sma_pin(1, 3))
        else:
            ttl_pins.append(sma_pin(0, 4))

ttlin_pins = [ttl_bd_pin(1, 24), ttl_bd_pin(0, 24), sma_pin(1, 2), sma_pin(0, 0)]
ttlin_test_pins = [ttl_bd_pin(1, 24), ttl_bd_pin(0, 24), sma_pin(1, 2), sma_pin(0, 0),
                   sma_pin(0, 1),
                   sma_pin(0, 2),
                   sma_pin(0, 3),
                   sma_pin(0, 5),
                   sma_pin(1, 1),
                   sma_pin(1, 4),
                   sma_pin(1, 5)]

config = Config(TTLIN=' '.join(ttlin_pins), TTLOUT=' '.join(ttl_pins))
config100 = dataclasses.replace(config, CLOCK_HZ=100e6, CLOCK_SHIFT=0)
config_test = dataclasses.replace(config, TTLIN=' '.join(ttlin_test_pins))

# External clock on FPGA pins M19/M20, LED DS19
config_extclk = dataclasses.replace(config, EXTCLK_P=sma_pin(0, 2),
                                    EXTCLK_N=sma_pin(0, 3), EXTCLK_LED='E15')
# Bench test: the ZC702's own 200 MHz oscillator stands in for the external clock.
config_extclk_test = dataclasses.replace(config, EXTCLK_P='D18', EXTCLK_N='C19',
                                         EXTCLK_LED='E15', EXTCLK_KILL='low',
                                         EXTCLK_QUALIFY_WINDOWS=16)
