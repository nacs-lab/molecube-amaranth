#

from amaranth import *
from amaranth.sim import Simulator

from molecube_amaranth.extclock import ExtClockMonitor, ExtClockBridge

import pytest

MON_PERIOD = 5e-9


class ExtDriver:
    def __init__(self, clk, period):
        self.clk = clk
        self.period = period
        self.running = True
        self.stop_level = 0
        self.level = 0
        self.last_edge_cycle = None

    def set_ppm(self, ppm):
        # Positive is faster than the monitor clock.
        self.period = MON_PERIOD / (1 + ppm * 1e-6)

    async def process(self, ctx):
        while True:
            await ctx.delay(self.period / 2)
            if self.running or self.level != self.stop_level:
                self.level ^= 1
                ctx.set(self.clk, self.level)


class Harness(Elaboratable):
    def __init__(self, *, with_bridge=False, **kws):
        self.cd_mon = ClockDomain("mon")
        self.cd_ext = ClockDomain("ext", reset_less=True)
        self.monitor = ExtClockMonitor(**kws)
        self.bridge = None
        if with_bridge:
            self.cd_sync = ClockDomain("sync")
            self.bridge = ExtClockBridge(self.monitor)

    def elaborate(self, plat):
        m = Module()
        m.domains += [self.cd_mon, self.cd_ext]
        m.submodules.monitor = self.monitor
        if self.bridge is not None:
            m.domains += self.cd_sync
            m.submodules.bridge = self.bridge
        return m


def run(harness, testbench, *, ext_ppm=0.0, ext_phase=0.3, sync_period=None):
    sim = Simulator(harness)
    sim.add_clock(MON_PERIOD, domain="mon")
    if sync_period is not None:
        sim.add_clock(sync_period, domain="sync")
    driver = ExtDriver(harness.cd_ext.clk, MON_PERIOD)
    driver.set_ppm(ext_ppm)

    async def ext_process(ctx):
        await ctx.delay(MON_PERIOD * ext_phase)
        await driver.process(ctx)

    async def main(ctx):
        await testbench(ctx, harness.monitor, driver)

    sim.add_testbench(ext_process, background=True)
    sim.add_testbench(main)
    sim.run()


async def cycles(ctx, n):
    await ctx.tick("mon").repeat(n)


async def wait_for(ctx, signal, value, limit):
    for i in range(limit):
        if ctx.get(signal) == value:
            return i
        await ctx.tick("mon")
    raise AssertionError(f"{signal.name} did not become {value} in {limit} cycles")


def small(**kws):
    # +-8 in 256 cycles is +-3.1 %.
    args = dict(window_bits=8, qualify_windows=3, readout_bits=10)
    args.update(kws)
    return Harness(**args)


def test_no_clock():
    h = small()

    async def tb(ctx, mon, drv):
        drv.running = False
        await cycles(ctx, 3000)
        assert ctx.get(mon.present) == 0
        assert ctx.get(mon.freq_ok) == 0
        assert ctx.get(mon.sel_ext) == 0
        assert ctx.get(mon.ignore_ext) == 1
        assert ctx.get(mon.lost) == 0
        assert ctx.get(mon.suspect) == 0
        assert ctx.get(mon.fallback_count) == 0

    run(h, tb)


@pytest.mark.parametrize("ppm", [0, 100, -100, 300, -300])
@pytest.mark.parametrize("phase", [0.0, 0.25, 0.5, 0.75])
def test_select_production_window(ppm, phase):
    # +-8 in 16384 cycles is +-488 ppm.
    h = Harness(window_bits=14, tolerance=8, qualify_windows=2, readout_bits=15)

    async def tb(ctx, mon, drv):
        ctx.set(mon.idle, 1)
        n = await wait_for(ctx, mon.sel_ext, 1, 4 * 16384 + 100)
        assert n > 2 * 16384
        assert ctx.get(mon.present) == 1
        assert ctx.get(mon.freq_ok) == 1
        assert ctx.get(mon.ignore_ext) == 0
        for _ in range(3 * 16384):
            await ctx.tick("mon")
            assert ctx.get(mon.sel_ext) == 1
        assert ctx.get(mon.lost) == 0
        assert ctx.get(mon.suspect) == 0
        assert ctx.get(mon.fallback_count) == 0
        assert abs(ctx.get(mon.readout) - ppm * 1e-6 * 32768) <= 2

    run(h, tb, ext_ppm=ppm, ext_phase=phase)


@pytest.mark.parametrize("ppm", [600, -600, 2000, -2000])
def test_reject_production_window(ppm):
    h = Harness(window_bits=14, tolerance=8, qualify_windows=2, readout_bits=15)

    async def tb(ctx, mon, drv):
        ctx.set(mon.idle, 1)
        for _ in range(6 * 16384):
            await ctx.tick("mon")
            assert ctx.get(mon.sel_ext) == 0
        assert ctx.get(mon.present) == 1
        assert ctx.get(mon.freq_ok) == 0
        assert ctx.get(mon.fallback_count) == 0

    run(h, tb, ext_ppm=ppm)


@pytest.mark.parametrize("stop_level", [0, 1])
@pytest.mark.parametrize("phase", [0.1, 0.6])
def test_stop_while_selected(stop_level, phase):
    h = small()

    async def tb(ctx, mon, drv):
        ctx.set(mon.idle, 1)
        await wait_for(ctx, mon.sel_ext, 1, 3000)
        await cycles(ctx, 37)
        drv.stop_level = stop_level
        drv.running = False
        n = await wait_for(ctx, mon.sel_ext, 0, 40)
        assert n <= h.monitor.stop_cycles + 8
        n = await wait_for(ctx, mon.ignore_ext, 1, 4)
        await cycles(ctx, h.monitor.stop_cycles + 4)
        assert ctx.get(mon.lost) == 1
        assert ctx.get(mon.suspect) == 0
        assert ctx.get(mon.fallback_count) == 1
        assert ctx.get(mon.present) == 0

        drv.running = True
        n_ignore = await wait_for(ctx, mon.ignore_ext, 0, 20)
        n_sel = await wait_for(ctx, mon.sel_ext, 1, 3000)
        assert n_sel >= 3 * 256 - 20
        assert ctx.get(mon.ignore_ext) == 0
        assert ctx.get(mon.lost) == 1
        assert ctx.get(mon.fallback_count) == 1

    run(h, tb, ext_phase=phase)


@pytest.mark.parametrize("stop_at", [150, 200, 250])
def test_stop_with_negative_error(stop_at):
    # The frequency check trips before the stop check here.
    h = small()

    async def tb(ctx, mon, drv):
        ctx.set(mon.idle, 1)
        await wait_for(ctx, mon.sel_ext, 1, 3000)
        await cycles(ctx, stop_at)
        drv.running = False
        await wait_for(ctx, mon.sel_ext, 0, 40)
        await wait_for(ctx, mon.ignore_ext, 1, h.monitor.stop_cycles + 4)
        await cycles(ctx, h.monitor.stop_cycles + 4)
        assert ctx.get(mon.lost) == 1
        assert ctx.get(mon.suspect) == 0
        assert ctx.get(mon.fallback_count) == 1

    run(h, tb, ext_ppm=-20000)


@pytest.mark.parametrize("ppm", [50000, -50000, 250000, -250000])
def test_drift_while_selected(ppm):
    h = small()

    async def tb(ctx, mon, drv):
        ctx.set(mon.idle, 1)
        await wait_for(ctx, mon.sel_ext, 1, 3000)
        await cycles(ctx, 5)
        drv.set_ppm(ppm)
        limit = int(8 / abs(ppm * 1e-6)) + 256 + 20
        n = await wait_for(ctx, mon.sel_ext, 0, limit)
        await cycles(ctx, h.monitor.stop_cycles + 4)
        assert ctx.get(mon.suspect) == 1
        assert ctx.get(mon.lost) == 0
        assert ctx.get(mon.fallback_count) == 1
        assert ctx.get(mon.ignore_ext) == 0
        assert ctx.get(mon.present) == 1
        for _ in range(2000):
            await ctx.tick("mon")
            assert ctx.get(mon.sel_ext) == 0

    run(h, tb)


def test_drift_production_window():
    h = Harness(window_bits=14, tolerance=8, qualify_windows=2, readout_bits=15)

    async def tb(ctx, mon, drv):
        ctx.set(mon.idle, 1)
        await wait_for(ctx, mon.sel_ext, 1, 4 * 16384 + 100)
        await cycles(ctx, 1000)
        drv.set_ppm(1000)
        # 16.4 counts per window
        n = await wait_for(ctx, mon.sel_ext, 0, 2 * 16384)
        await cycles(ctx, 20)
        assert ctx.get(mon.suspect) == 1
        assert ctx.get(mon.lost) == 0

    run(h, tb)


def test_waits_for_idle():
    h = small()

    async def tb(ctx, mon, drv):
        await cycles(ctx, 3000)
        assert ctx.get(mon.sel_ext) == 0
        assert ctx.get(mon.waiting) == 1
        ctx.set(mon.idle, 1)
        n = await wait_for(ctx, mon.sel_ext, 1, 4)
        assert ctx.get(mon.waiting) == 0
        ctx.set(mon.idle, 0)
        for _ in range(1000):
            await ctx.tick("mon")
            assert ctx.get(mon.sel_ext) == 1

    run(h, tb)


def test_force_internal():
    h = small()

    async def tb(ctx, mon, drv):
        ctx.set(mon.idle, 1)
        ctx.set(mon.force_internal, 1)
        await cycles(ctx, 3000)
        assert ctx.get(mon.sel_ext) == 0
        assert ctx.get(mon.waiting) == 0
        ctx.set(mon.force_internal, 0)
        await wait_for(ctx, mon.sel_ext, 1, 4)
        await cycles(ctx, 100)
        ctx.set(mon.force_internal, 1)
        await wait_for(ctx, mon.sel_ext, 0, 4)
        await cycles(ctx, 100)
        assert ctx.get(mon.lost) == 0
        assert ctx.get(mon.suspect) == 0
        assert ctx.get(mon.fallback_count) == 0
        assert ctx.get(mon.ignore_ext) == 0
        ctx.set(mon.force_internal, 0)
        await wait_for(ctx, mon.sel_ext, 1, 4)

    run(h, tb)


def test_clear():
    h = small()

    async def tb(ctx, mon, drv):
        ctx.set(mon.idle, 1)
        for i in range(3):
            await wait_for(ctx, mon.sel_ext, 1, 3000)
            drv.running = False
            await wait_for(ctx, mon.sel_ext, 0, 40)
            await cycles(ctx, 20)
            drv.running = True
        assert ctx.get(mon.fallback_count) == 3
        assert ctx.get(mon.lost) == 1
        ctx.set(mon.clear, 1)
        await cycles(ctx, 3)
        assert ctx.get(mon.fallback_count) == 0
        assert ctx.get(mon.lost) == 0
        await wait_for(ctx, mon.sel_ext, 1, 3000)
        drv.running = False
        await wait_for(ctx, mon.sel_ext, 0, 40)
        await cycles(ctx, 20)
        assert ctx.get(mon.fallback_count) == 1
        assert ctx.get(mon.lost) == 1

    run(h, tb)


def test_readout():
    h = small(readout_bits=12)

    async def tb(ctx, mon, drv):
        await cycles(ctx, 3 * 4096 + 10)
        assert abs(ctx.get(mon.readout) - 41) <= 2

    run(h, tb, ext_ppm=10000)


def test_slow_clock_is_not_selected():
    # 20 MHz reads as stopped.
    h = small()

    async def tb(ctx, mon, drv):
        ctx.set(mon.idle, 1)
        for _ in range(3000):
            await ctx.tick("mon")
            assert ctx.get(mon.sel_ext) == 0
        assert ctx.get(mon.freq_ok) == 0

    run(h, tb, ext_ppm=-900000)


@pytest.mark.parametrize("sync_ppm", [0, 137, -80])
def test_bridge(sync_ppm):
    h = small(with_bridge=True)
    sync_period = MON_PERIOD / (1 + sync_ppm * 1e-6)
    FLAGS = ExtClockBridge

    async def tb(ctx, mon, drv):
        br = h.bridge

        async def sync_cycles(n):
            await ctx.tick("sync").repeat(n)

        def flag(n):
            return (ctx.get(br.status) >> n) & 1

        def count():
            return ctx.get(br.status) >> 16

        await sync_cycles(3000)
        assert flag(FLAGS.FLAG_PRESENT) == 1
        assert flag(FLAGS.FLAG_FREQ_OK) == 1
        assert flag(FLAGS.FLAG_WAITING) == 1
        assert flag(FLAGS.FLAG_SEL_EXT) == 0

        ctx.set(br.idle, 1)
        await sync_cycles(20)
        assert flag(FLAGS.FLAG_SEL_EXT) == 1
        assert flag(FLAGS.FLAG_WAITING) == 0
        assert ctx.get(mon.sel_ext) == 1

        ctx.set(br.ctrl, 0b01)
        await sync_cycles(20)
        assert flag(FLAGS.FLAG_FORCED) == 1
        assert flag(FLAGS.FLAG_SEL_EXT) == 0
        ctx.set(br.ctrl, 0)
        await sync_cycles(20)
        assert flag(FLAGS.FLAG_SEL_EXT) == 1

        for i in range(5):
            drv.running = False
            await sync_cycles(40)
            assert flag(FLAGS.FLAG_SEL_EXT) == 0
            assert flag(FLAGS.FLAG_LOST) == 1
            assert flag(FLAGS.FLAG_PRESENT) == 0
            drv.running = True
            await sync_cycles(3000)
            assert flag(FLAGS.FLAG_SEL_EXT) == 1
            assert count() == i + 1
        assert flag(FLAGS.FLAG_SUSPECT) == 0

        ctx.set(br.ctrl, 0b10)
        await sync_cycles(600)
        assert count() == 0
        assert flag(FLAGS.FLAG_LOST) == 0
        ctx.set(br.ctrl, 0)

        await sync_cycles(3000)
        readout = ctx.get(br.readout)
        if readout & (1 << 31):
            readout -= 1 << 32
        assert abs(readout - 5000e-6 * 1024) <= 2

    run(h, tb, ext_ppm=5000, sync_period=sync_period)
