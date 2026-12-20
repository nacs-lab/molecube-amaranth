#

from amaranth import *
from amaranth.lib.cdc import ResetSynchronizer
from amaranth_zynq.ps7 import PsZynq

from .controllers import IOController
from .csr import Registers
from .dma import DMAController
from .dma_inst import DMAInstParser, DMAInstRunner
from .extclock import ExtClock
from .fifo import Fifos
from .inst_runner import InstRunner, InstDispatcher, InstConsumer
from .interface import ControlInterface
from .io import PulseIO

from transactron.lib import ConnectTrans

class TopLevel(Elaboratable):
    def __init__(self, config):
        self.config = config

    def elaborate(self, plat):
        m = Module()

        m.submodules.ps = ps = PsZynq()

        # Clock
        m.domains += ClockDomain('sync')
        clk = ps.get_clock_signal(0, self.config.CLOCK_HZ)
        reset = ps.get_reset_signal(0)
        if self.config.EXTCLK_P != '':
            m.submodules.extclk = extclk = ExtClock(self.config, fclk=ps.FCLKCLK[0],
                                                    mon_clk=clk, reset=reset)
            clk = extclk.fabric_clk
        else:
            extclk = None
        m.d.comb += ClockSignal().eq(clk)
        m.d.comb += ps.MAXIGP0ACLK.eq(clk)
        m.d.comb += ps.SAXIHP0ACLK.eq(clk)

        # Reset
        reset_sync = ResetSynchronizer(reset, domain="sync")
        m.submodules.reset_sync = reset_sync

        m.submodules.regs = regs = Registers(self.config)
        if extclk is not None:
            m.d.comb += [extclk.idle.eq(regs.timing_status1.pulses_finished &
                                        ~regs.dma_status.running),
                         extclk.ctrl.eq(regs.clock_ctrl),
                         regs.clock_status.eq(extclk.status),
                         regs.clock_readout.eq(extclk.readout)]
        m.submodules.fifos = fifos = Fifos(32)

        m.submodules.pulseio = pulseio = PulseIO.from_config(plat, self.config)
        m.submodules.ioctrl = ioctrl = IOController(pulseio, regs, fifos,
                                                    clock_shift=self.config.CLOCK_SHIFT)
        m.submodules.inst_runner = inst_runner = InstRunner(
            pulseio, regs, fifos, ioctrl, clock_shift=self.config.CLOCK_SHIFT)
        m.submodules.inst_dispatcher = inst_dispatcher = InstDispatcher(
            regs, fifos)

        m.submodules.dma_ctrl = dma_ctrl = DMAController(ps.SAXIHP0, regs, fifos)

        m.submodules.dma_parser = dma_parser = DMAInstParser(regs, len(pulseio.ttlout.o))
        m.submodules.dma_parser_input = ConnectTrans.create(dma_ctrl.read_inst,
                                                            dma_parser.write)

        m.submodules.dma_runner = dma_runner = DMAInstRunner(pulseio, regs,
                                                             ioctrl, dma_ctrl)
        m.submodules.dma_runner_input = ConnectTrans.create(dma_parser.read,
                                                            dma_runner.write)
        m.submodules.inst_consumer = InstConsumer(dma_runner.long_wait, ioctrl, fifos,
                                                  clock_shift=self.config.CLOCK_SHIFT)

        # The software interface, instantiated last since no other hardware
        # module talks to it directly
        m.submodules.controller = controller = ControlInterface(ps.MAXIGP0, regs, fifos,
                                                                ioctrl, dma_parser.set_dds_mask,
                                                                prefix=0x7300_0000,
                                                                valid_width=9)

        return m
