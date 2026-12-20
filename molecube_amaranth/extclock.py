#

"""External clock input.

Domains: ``mon`` runs on the PS clock and holds the detector, ``ext`` runs on
the external clock and holds an edge counter, ``sync`` runs on the mux output.
"""

from amaranth import *
from amaranth.lib import io
from amaranth.lib.cdc import FFSynchronizer, ResetSynchronizer

from .io import get_extclk_ports, get_extclk_led_port

EXTCLK_NAME = "extclk_in"
# Marks the clock buffers whose control inputs are asynchronous.
MUX_ATTR = "molecube.extclk.mux"
GATE_ATTR = "molecube.extclk.gate"


class ExtClockMonitor(Elaboratable):
    """Decides whether the external clock may be used.  All ports are in ``mon``."""
    # Max routing delay of the Gray code bits, in seconds.
    GRAY_MAX_DELAY = 3e-9

    def __init__(self, *, window_bits=14, tolerance=8, stop_cycles=8,
                 readout_bits=24, qualify_windows=1 << 14, counter_bits=8):
        assert counter_bits >= 4
        assert tolerance >= 2
        assert stop_cycles >= 2
        assert qualify_windows >= 1
        self.window_bits = window_bits
        self.tolerance = tolerance
        self.stop_cycles = stop_cycles
        self.readout_bits = readout_bits
        self.qualify_windows = qualify_windows
        self.counter_bits = counter_bits

        self.idle = Signal()
        self.force_internal = Signal()
        self.clear = Signal() # rising edge

        self.sel_ext = Signal()
        self.ignore_ext = Signal()
        self.present = Signal()
        self.freq_ok = Signal()
        self.waiting = Signal()
        self.lost = Signal()
        self.suspect = Signal()
        self.fallback_count = Signal(16)
        self.readout = Signal(signed(32))

    def elaborate(self, plat):
        m = Module()

        cb = self.counter_bits

        # Gray coded so that a sample is off by at most one count.
        ext_cnt = Signal(cb, reset_less=True)
        ext_gray = Signal(cb, reset_less=True)
        ext_next = Signal(cb)
        m.d.comb += ext_next.eq(ext_cnt + 1)
        m.d.ext += [ext_cnt.eq(ext_next),
                    ext_gray.eq(ext_next ^ (ext_next >> 1))]

        gray_mon = Signal(cb)
        m.submodules.gray_sync = FFSynchronizer(
            ext_gray, gray_mon, o_domain="mon", reset_less=True, stages=2,
            max_input_delay=None if plat is None else self.GRAY_MAX_DELAY)
        bin_mon = Signal(cb)
        for i in range(cb):
            m.d.comb += bin_mon[i].eq(gray_mon[i:].xor())
        bin_reg = Signal(cb)
        # External clock edges per cycle, nominally 1.
        delta = Signal(cb)
        m.d.mon += [bin_reg.eq(bin_mon),
                    delta.eq(bin_mon - bin_reg)]

        stop_cnt = Signal(range(self.stop_cycles + 1), init=self.stop_cycles)
        stopped = Signal()
        m.d.comb += [stopped.eq(stop_cnt == self.stop_cycles),
                     self.present.eq(~stopped)]
        with m.If(delta != 0):
            m.d.mon += stop_cnt.eq(0)
        with m.Elif(~stopped):
            m.d.mon += stop_cnt.eq(stop_cnt + 1)

        win_cnt = Signal(self.window_bits)
        win_end = Signal()
        m.d.comb += win_end.eq(win_cnt == (1 << self.window_bits) - 1)
        m.d.mon += win_cnt.eq(win_cnt + 1)

        # Running sum of delta - 1 within the window.
        err = Signal(signed(self.window_bits + cb + 2))
        bad = Signal()
        m.d.mon += bad.eq((err > self.tolerance) | (err < -self.tolerance))
        win_bad = Signal(init=1)
        win_good = Signal()
        m.d.comb += win_good.eq(win_end & ~win_bad & ~bad)
        with m.If(win_end):
            m.d.mon += [err.eq(0),
                        win_bad.eq(0),
                        self.freq_ok.eq(win_good)]
        with m.Else():
            m.d.mon += [err.eq(err + delta - 1),
                        win_bad.eq(win_bad | bad)]
            with m.If(bad):
                m.d.mon += self.freq_ok.eq(0)

        fail = Signal()
        m.d.comb += fail.eq(bad | stopped)

        good = Signal(range(self.qualify_windows + 1))
        qualified = Signal()
        m.d.comb += qualified.eq(good == self.qualify_windows)
        with m.If(fail):
            m.d.mon += good.eq(0)
        with m.Elif(win_good & ~qualified):
            m.d.mon += good.eq(good + 1)

        clear_last = Signal()
        m.d.mon += clear_last.eq(self.clear)
        with m.If(self.clear & ~clear_last):
            m.d.mon += [self.lost.eq(0),
                        self.suspect.eq(0),
                        self.fallback_count.eq(0)]

        # A stopping clock can trip the frequency check first,
        # so decide the cause a few cycles after the fall back.
        classify_cycles = self.stop_cycles + 2
        classify = Signal(range(classify_cycles + 1))
        stop_seen = Signal()
        with m.If(self.sel_ext):
            with m.If(fail):
                m.d.mon += [self.sel_ext.eq(0),
                            classify.eq(classify_cycles),
                            stop_seen.eq(stopped)]
                with m.If(~self.fallback_count.all()):
                    m.d.mon += self.fallback_count.eq(self.fallback_count + 1)
            with m.Elif(self.force_internal):
                m.d.mon += self.sel_ext.eq(0)
        with m.Elif(qualified & self.idle & ~self.force_internal & ~fail &
                    (classify == 0)):
            m.d.mon += self.sel_ext.eq(1)

        with m.If(~self.sel_ext & (classify != 0)):
            m.d.mon += [classify.eq(classify - 1),
                        stop_seen.eq(stop_seen | stopped)]
            with m.If(classify == 1):
                with m.If(stop_seen | stopped):
                    m.d.mon += self.lost.eq(1)
                with m.Else():
                    m.d.mon += self.suspect.eq(1)

        m.d.comb += self.waiting.eq(~self.sel_ext & qualified & ~self.idle &
                                    ~self.force_internal)
        m.d.mon += self.ignore_ext.eq(stopped & ~self.sel_ext)

        ro_cnt = Signal(self.readout_bits)
        ro_acc = Signal(signed(32))
        ro_next = Signal(signed(32))
        m.d.comb += ro_next.eq(ro_acc + delta - 1)
        m.d.mon += ro_cnt.eq(ro_cnt + 1)
        with m.If(ro_cnt == (1 << self.readout_bits) - 1):
            m.d.mon += [self.readout.eq(ro_next),
                        ro_acc.eq(0)]
        with m.Else():
            m.d.mon += ro_acc.eq(ro_next)

        return m


class ExtClockBridge(Elaboratable):
    """Control and status crossing between ``sync`` and ``mon``."""
    FLAG_SEL_EXT = 0
    FLAG_PRESENT = 1
    FLAG_FREQ_OK = 2
    FLAG_WAITING = 3
    FLAG_LOST = 4
    FLAG_SUSPECT = 5
    FLAG_FORCED = 6

    def __init__(self, monitor, *, snapshot_bits=8):
        self.monitor = monitor
        self.snapshot_bits = snapshot_bits

        self.idle = Signal()
        self.ctrl = Signal(2) # force internal, clear
        self.status = Signal(32) # flags in 0-6, fall back count in 16-31
        self.readout = Signal(32)

    def elaborate(self, plat):
        m = Module()

        mon = self.monitor

        idle_reg = Signal()
        m.d.sync += idle_reg.eq(self.idle)
        m.submodules.idle_sync = FFSynchronizer(idle_reg, mon.idle, o_domain="mon")
        m.submodules.force_sync = FFSynchronizer(self.ctrl[0], mon.force_internal,
                                                 o_domain="mon")
        m.submodules.clear_sync = FFSynchronizer(self.ctrl[1], mon.clear,
                                                 o_domain="mon")

        flags_mon = Signal(6)
        m.d.mon += flags_mon.eq(Cat(mon.sel_ext, mon.present, mon.freq_ok,
                                    mon.waiting, mon.lost, mon.suspect))
        flags = Signal(6)
        m.submodules.flags_sync = FFSynchronizer(flags_mon, flags, o_domain="sync")

        # Held still between toggles, captured a few cycles after one.
        snap_cnt = Signal(self.snapshot_bits)
        snap = Signal(48, reset_less=True)
        snap_toggle = Signal()
        m.d.mon += snap_cnt.eq(snap_cnt + 1)
        with m.If(snap_cnt == 0):
            m.d.mon += [snap.eq(Cat(mon.readout, mon.fallback_count)),
                        snap_toggle.eq(~snap_toggle)]
        toggle = Signal()
        toggle_last = Signal()
        m.submodules.toggle_sync = FFSynchronizer(snap_toggle, toggle, o_domain="sync")
        captured = Signal(48, reset_less=True)
        captured.attrs["molecube.vivado.false_path_to"] = "TRUE"
        m.d.sync += toggle_last.eq(toggle)
        with m.If(toggle != toggle_last):
            m.d.sync += captured.eq(snap)

        m.d.sync += [self.status.eq(Cat(flags, self.ctrl[0], C(0, 9), captured[32:])),
                     self.readout.eq(captured[:32])]

        return m


class ExtClock(Elaboratable):
    """Input buffer, clock mux, detector and LED.  Real platforms only."""
    def __init__(self, config, *, fclk, mon_clk, reset):
        self.config = config
        self.fclk = fclk # PS clock, unbuffered
        self.mon_clk = mon_clk # PS clock, buffered
        self.reset = reset

        self.fabric_clk = Signal()

        self.idle = Signal()
        self.ctrl = Signal(3)
        self.status = Signal(32)
        self.readout = Signal(32)

    def elaborate(self, plat):
        m = Module()

        config = self.config
        assert config.EXTCLK_KILL in ('', 'low', 'high')

        m.domains += ClockDomain("mon")
        m.domains += ClockDomain("ext", reset_less=True)
        m.d.comb += ClockSignal("mon").eq(self.mon_clk)
        m.submodules.mon_reset = ResetSynchronizer(self.reset, domain="mon")

        port = get_extclk_ports(plat, config.EXTCLK_P, config.EXTCLK_N)
        m.submodules.in_buf = in_buf = io.Buffer("i", port)
        ext_in = Signal(name=EXTCLK_NAME)
        m.d.comb += ext_in.eq(in_buf.i)
        plat.add_clock_constraint(ext_in, config.CLOCK_HZ)

        m.submodules.monitor = monitor = ExtClockMonitor(
            window_bits=config.EXTCLK_WINDOW_BITS,
            tolerance=config.EXTCLK_TOLERANCE,
            qualify_windows=config.EXTCLK_QUALIFY_WINDOWS)
        m.submodules.bridge = bridge = ExtClockBridge(monitor)
        m.d.comb += [bridge.idle.eq(self.idle),
                     bridge.ctrl.eq(self.ctrl[:2]),
                     self.status.eq(bridge.status),
                     self.readout.eq(bridge.readout)]

        ext_clk = Signal(name="extclk")
        m.d.comb += ClockSignal("ext").eq(ext_clk)
        if config.EXTCLK_KILL == '':
            ext_src = ext_in
            m.submodules.ext_buffer = Instance("BUFG", i_I=ext_in, o_O=ext_clk)
        else:
            # A clock buffer as a gate: it stops the clock without a short pulse.
            kill = Signal()
            m.d.sync += kill.eq(self.ctrl[2])
            ext_src = ext_clk
            m.submodules.kill_gate = Instance(
                "BUFGCTRL",
                p_INIT_OUT=1 if config.EXTCLK_KILL == 'high' else 0,
                p_PRESELECT_I0="TRUE",
                p_PRESELECT_I1="FALSE",
                p_IS_S0_INVERTED=C(1, 1),
                i_I0=ext_in, i_S0=kill, i_CE0=C(1, 1), i_IGNORE0=C(0, 1),
                i_I1=C(0, 1), i_S1=C(0, 1), i_CE1=C(0, 1), i_IGNORE1=C(0, 1),
                o_O=ext_clk,
                **{"a_" + GATE_ATTR: "TRUE"})

        # An input is only switched in or out while it is low.
        # IGNORE1 drops that rule for the external clock once it has stopped.
        m.submodules.mux = Instance(
            "BUFGCTRL",
            p_INIT_OUT=0,
            p_PRESELECT_I0="TRUE",
            p_PRESELECT_I1="FALSE",
            p_IS_S0_INVERTED=C(1, 1),
            i_I0=self.fclk, i_S0=monitor.sel_ext, i_CE0=C(1, 1),
            i_IGNORE0=C(0, 1),
            i_I1=ext_src, i_S1=monitor.sel_ext, i_CE1=C(1, 1),
            i_IGNORE1=monitor.ignore_ext,
            o_O=self.fabric_clk,
            **{"a_" + MUX_ATTR: "TRUE"})

        if config.EXTCLK_LED != '':
            led_port = get_extclk_led_port(plat, config.EXTCLK_LED)
            m.submodules.led_buf = led_buf = io.Buffer("o", led_port)
            blink = Signal(26)
            led = Signal()
            m.d.mon += [blink.eq(blink + 1),
                        led.eq(monitor.sel_ext |
                               (blink[-1] & (monitor.lost | monitor.suspect)))]
            m.d.comb += [led_buf.o.eq(led),
                         led_buf.oe.eq(1)]

        return m
