#!/usr/bin/env python3

# Bench test for the external clock input.  Run on the board; it maps the
# registers through /dev/knacs.

import argparse
import ctypes
import mmap
import os
import sys
import time

REG_TIMING = 2
REG_TIMING_CTRL = 3
REG_MAJOR = 6
REG_MINOR = 7
REG_CLOCK = 8
REG_READOUT = 9
REG_CLOCK_CTRL = 10
REG_FIFO = 31

FLAGS = ['on_external', 'present', 'freq_ok', 'waiting_for_idle', 'lost',
         'suspect', 'forced_internal']
CTRL_FORCE = 1
CTRL_CLEAR = 2
CTRL_KILL = 4

READOUT_CYCLES = 1 << 24

class Board:
    def __init__(self):
        # Offset 0 of the knacs device maps the pulse controller registers.
        self.fd = os.open('/dev/knacs', os.O_RDWR | os.O_SYNC)
        self.mem = mmap.mmap(self.fd, 32 * 4, offset=0)
        # Must be single 32-bit accesses: struct with '<' packs byte by byte,
        # which the FIFO register takes as four separate writes.
        self.regs = (ctypes.c_uint32 * 32).from_buffer(self.mem)

    def read(self, reg):
        return self.regs[reg]

    def write(self, reg, val):
        self.regs[reg] = val & 0xffffffff

class FakeBoard:
    # Just enough behaviour to exercise this script without hardware.
    def __init__(self):
        self.ctrl = 0
        self.lost = 0
        self.count = 0
        self.on_ext = True
        self.back_at = 0
        self.timing_ctrl = 0
        self.cmds = []
        self.results = []

    def read(self, reg):
        if reg == REG_MAJOR:
            return 5
        if reg == REG_MINOR:
            return 6
        if reg == REG_CLOCK:
            killed = bool(self.ctrl & CTRL_KILL)
            forced = bool(self.ctrl & CTRL_FORCE)
            if not killed and not forced and time.time() >= self.back_at:
                self.on_ext = True
            return (self.on_ext | (not killed) << 1 | (not killed) << 2 |
                    self.lost << 4 | forced << 6 | self.count << 16)
        if reg == REG_READOUT:
            return (-420) & 0xffffffff
        if reg == REG_CLOCK_CTRL:
            return self.ctrl
        if reg == REG_TIMING:
            return 0x4 | (min(len(self.results), 31) << 4)
        if reg == REG_TIMING_CTRL:
            return self.timing_ctrl
        if reg == REG_FIFO:
            return self.results.pop(0)
        return 0

    def write(self, reg, val):
        if reg == REG_CLOCK:
            if val & CTRL_CLEAR and not self.ctrl & CTRL_CLEAR:
                self.lost = 0
                self.count = 0
            if val & CTRL_KILL and not self.ctrl & CTRL_KILL and self.on_ext:
                self.on_ext = False
                self.lost = 1
                self.count += 1
            if val & CTRL_FORCE:
                self.on_ext = False
            if self.ctrl & (CTRL_KILL | CTRL_FORCE) and not val & (CTRL_KILL | CTRL_FORCE):
                self.back_at = time.time() + 0.002
            self.ctrl = val & 7
        elif reg == REG_TIMING_CTRL:
            self.timing_ctrl = val
        elif reg == REG_FIFO:
            self.cmds.append(val)
            if len(self.cmds) == 2:
                op, ctrl = self.cmds
                self.cmds = []
                if ctrl >> 28 == 4:
                    self.results.append(op)

class Failed(Exception):
    pass

def check(cond, msg):
    if not cond:
        raise Failed(msg)

def status(b):
    v = b.read(REG_CLOCK)
    st = {name: bool(v >> i & 1) for i, name in enumerate(FLAGS)}
    st['count'] = v >> 16
    return st

def offset_ppm(b):
    v = b.read(REG_READOUT)
    if v & 0x80000000:
        v -= 1 << 32
    return v / READOUT_CYCLES * 1e6

def wait_flag(b, name, value, timeout):
    end = time.time() + timeout
    while True:
        if status(b)[name] == value:
            return
        check(time.time() < end, f"{name} did not become {value} within {timeout} s")
        time.sleep(0.0005)

def clear(b):
    ctrl = b.read(REG_CLOCK_CTRL) & ~CTRL_CLEAR
    b.write(REG_CLOCK, ctrl | CTRL_CLEAR)
    b.write(REG_CLOCK, ctrl)

def cmd_status(b, args):
    print(f"firmware {b.read(REG_MAJOR)}.{b.read(REG_MINOR)}")
    for name, value in status(b).items():
        print(f"  {name}: {value}")
    print(f"  control: {b.read(REG_CLOCK_CTRL):#x}")
    print(f"  external - PS clock: {offset_ppm(b):+.2f} ppm")

def cmd_basic(b, args):
    major, minor = b.read(REG_MAJOR), b.read(REG_MINOR)
    check((major, minor) >= (5, 6), f"firmware {major}.{minor} has no external clock support")
    b.write(REG_CLOCK, 0)
    clear(b)
    wait_flag(b, 'present', True, 1)
    wait_flag(b, 'freq_ok', True, 1)
    wait_flag(b, 'on_external', True, 5)
    st = status(b)
    check(not st['lost'] and not st['suspect'] and st['count'] == 0,
          f"flags set after clear: {st}")

    b.write(REG_CLOCK, CTRL_FORCE)
    wait_flag(b, 'on_external', False, 1)
    st = status(b)
    check(st['forced_internal'], "forced_internal not reported")
    check(not st['lost'] and not st['suspect'] and st['count'] == 0,
          f"forcing the PS clock counted as a fall back: {st}")
    b.write(REG_CLOCK, 0)
    wait_flag(b, 'on_external', True, 5)

    # The readout updates every 84 ms.
    time.sleep(0.2)
    ppm = offset_ppm(b)
    check(abs(ppm) < 150, f"offset {ppm:+.1f} ppm, expected two 50 ppm oscillators")
    print(f"basic: ok, offset {ppm:+.2f} ppm")

def kill_once(b):
    b.write(REG_CLOCK, CTRL_KILL)
    wait_flag(b, 'on_external', False, 1)
    wait_flag(b, 'lost', True, 1)
    st = status(b)
    check(not st['present'], f"clock still present after kill: {st}")
    check(not st['suspect'], f"a stopped clock was reported as suspect: {st}")
    b.write(REG_CLOCK, 0)
    wait_flag(b, 'on_external', True, 5)

def cmd_kill(b, args):
    b.write(REG_CLOCK, 0)
    wait_flag(b, 'on_external', True, 5)
    clear(b)
    for i in range(args.n):
        kill_once(b)
        count = status(b)['count']
        check(count == i + 1, f"fall back count {count} after {i + 1} kills")
    print(f"kill: ok, {args.n} fall backs")

def cmd_soak(b, args):
    b.write(REG_CLOCK, 0)
    wait_flag(b, 'on_external', True, 5)
    clear(b)
    lo = hi = offset_ppm(b)
    end = time.time() + args.seconds
    while time.time() < end:
        st = status(b)
        check(st['on_external'] and st['count'] == 0 and not st['lost'] and not st['suspect'],
              f"unexpected fall back: {st}")
        ppm = offset_ppm(b)
        lo, hi = min(lo, ppm), max(hi, ppm)
        time.sleep(0.1)
    print(f"soak: ok, {args.seconds} s, offset {lo:+.2f} to {hi:+.2f} ppm")

def pulse(b, ctrl, op):
    b.write(REG_FIFO, op)
    b.write(REG_FIFO, ctrl)

def cmd_seq(b, args):
    # The molecube server must not be running: this uses the sequence FIFO.
    b.write(REG_CLOCK, 0)
    wait_flag(b, 'on_external', True, 5)
    clear(b)
    wait = 2000000 # 20 ms
    for i in range(args.n):
        while b.read(REG_TIMING) >> 4 & 0x1f:
            b.read(REG_FIFO)
        vals = [(0x5a000000 + i * 3 + j) & 0xffffffff for j in range(3)]
        b.write(REG_TIMING_CTRL, b.read(REG_TIMING_CTRL) | 1 << 7)
        pulse(b, 0x30000000, 0)
        pulse(b, 0x40000000, vals[0])
        pulse(b, 0x20000000 | wait, 0)
        pulse(b, 0x40000000, vals[1])
        pulse(b, 0x20000000 | wait, 0)
        pulse(b, 0x40000000, vals[2])
        b.write(REG_TIMING_CTRL, b.read(REG_TIMING_CTRL) & ~(1 << 7))
        time.sleep(0.005)
        b.write(REG_CLOCK, CTRL_KILL)
        time.sleep(0.002)
        check(not status(b)['on_external'], "no fall back during the sequence")
        end = time.time() + 2
        while not b.read(REG_TIMING) & 0x4:
            check(time.time() < end, "sequence did not finish")
            time.sleep(0.001)
        check(not b.read(REG_TIMING) & 0x1, "timing error flagged")
        n = b.read(REG_TIMING) >> 4 & 0x1f
        got = [b.read(REG_FIFO) for _ in range(n)]
        check(got == vals, f"results {[hex(v) for v in got]}, expected {[hex(v) for v in vals]}")
        b.write(REG_CLOCK, 0)
        wait_flag(b, 'on_external', True, 5)
    count = status(b)['count']
    check(count == args.n, f"fall back count {count} after {args.n} sequences")
    print(f"seq: ok, {args.n} sequences survived a stopped clock")

def main():
    parser = argparse.ArgumentParser(description='External clock bench test')
    parser.add_argument('--simulate', action='store_true',
                        help='Run against a software model, no hardware access')
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('status').set_defaults(func=cmd_status)
    sub.add_parser('basic').set_defaults(func=cmd_basic)
    p = sub.add_parser('kill')
    p.add_argument('n', type=int, nargs='?', default=10000)
    p.set_defaults(func=cmd_kill)
    p = sub.add_parser('soak')
    p.add_argument('seconds', type=float, nargs='?', default=12 * 3600)
    p.set_defaults(func=cmd_soak)
    p = sub.add_parser('seq')
    p.add_argument('n', type=int, nargs='?', default=1000)
    p.set_defaults(func=cmd_seq)
    args = parser.parse_args()

    b = FakeBoard() if args.simulate else Board()
    try:
        args.func(b, args)
    except Failed as e:
        print(f"FAILED: {e}")
        print(f"  status: {status(b)}")
        b.write(REG_CLOCK, 0)
        return 1
    return 0

if __name__ == '__main__':
    sys.exit(main())
