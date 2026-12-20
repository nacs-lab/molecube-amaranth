#

from dataclasses import dataclass

from . import io

# Change this version when making backward incompatible changes.
MAJOR_VERSION = 5
# Change this version when adding new features
MINOR_VERSION = 6

@dataclass(kw_only=True)
class Config:
    TTLIN: str = ''
    TTLOUT: str = ' '.join(io.ttl_bd_pin(fmc, idx) for fmc in range(2) for idx in range(28))
    CLOCKOUT: str = io.sma_pin(1, 0)

    SPI_MISO: str = ''
    SPI_MOSI: str = ''
    SPI_SCLK: str = ''
    SPI_CS: str = ''

    CLOCK_HZ: float = 200e6
    CLOCK_SHIFT: int = 1

    # External clock at CLOCK_HZ.  Disabled if EXTCLK_P is empty,
    # single-ended if EXTCLK_N is empty.
    EXTCLK_P: str = ''
    EXTCLK_N: str = ''
    EXTCLK_LED: str = ''
    # Accept 2**WINDOW_BITS +- TOLERANCE cycles per 2**WINDOW_BITS PS clock cycles.
    EXTCLK_WINDOW_BITS: int = 14
    EXTCLK_TOLERANCE: int = 8
    # Good windows in a row needed before switching over
    EXTCLK_QUALIFY_WINDOWS: int = 1 << 14
    # Test only: 'low' or 'high' adds a switch that stops the external clock.
    EXTCLK_KILL: str = ''

    # These numbers are in unit of half cycle, i.e. nominally 5ns
    DDS_WRITE_ADSU_2: int = 8 # Address/Data SetUp cycles
    DDS_WRITE_WRLOW_2: int = 8 # WRite enable LOW (assert) cycles
    DDS_WRITE_ADHD_2: int = 8 # Address/Data HolD cycles
    DDS_WRITE_FUDDL_2: int = 8 # FUD DeLay cycles
    DDS_WRITE_FUDHD_2: int = 8 # FUD HolD cycle

    DDS_READ_ASU_2: int = 23 # Address SetUp cycle
    DDS_READ_RDL_2: int = 16 # Read re-init DeLay cycle
    DDS_READ_RDHOZ_2: int = 21 # ReaD enable High to Output high-Z cycle

    DDS_RESET_RSHD_2: int = 32 # ReSet HolD cycle
