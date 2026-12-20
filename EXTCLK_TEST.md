# External clock input: bench test on a spare ZC702

Branch `ext-clock` lets the fabric run from an external 200 MHz clock (later: an
SRS CG792 locked to the Rb reference) instead of the PS clock. A detector on the
PS clock watches the external clock, switches to it when the sequencer is idle,
and falls back to the PS clock if it stops or drifts. The sequencer is never
reset by a switch.

This test uses the ZC702's own 200 MHz oscillator (U43, pins D18/C19) as the
"external" clock, so no cable or signal generator is needed. A test-only
control bit can stop that clock to imitate pulling the cable.

Use the spare board only. Do not load this on the experiment board.

## What is verified so far

- Simulation: the full suite passes (1065 tests, 45 of them new in
  `tests/test_extclock.py`).
- Vivado 2025.2: all three configs meet timing (see "Build status" at the end).
- Nothing has run on hardware yet. That is this test.

## Files

| File | What |
|---|---|
| `molecube_amaranth/extclock.py` | detector, clock mux, status crossing, LED |
| `config/yb_config.py` | `config_extclk_test` (this test), `config_extclk` (real input on M19/M20) |
| `scripts/extclk_test.py` | test script that runs on the board |
| `bitstreams/extclk_test/system.bit.bin` | prebuilt bitstream for this test |
| `tests/test_extclock.py` | simulation tests |

## 1. Get the bitstream

```
git fetch origin
git switch ext-clock
```

The prebuilt `bitstreams/extclk_test/system.bit.bin` was built from commit
a8892c2 with `--var config_extclk_test`. sha256:
`e0442971d66489bfa3c537586fd048676fbb41ea351af2e8b2e6be9a5cc8add6`

To rebuild it (Amaranth 0.5, transactron 0.6, amaranth-zynq, Vivado 2025.2):

```
python scripts/build_plan.py config/yb_config.py --var config_extclk_test \
    --build --build_dir build_extclk_test
```

The output is `build_extclk_test/top.bin`. Use it only if
`build_extclk_test/top_timing.rpt` says "All user specified timing
constraints are met".

## 2. Board setup

- SD card cloned from the experiment board (same boot files, Linux and molecube2).
- SW16 positions 1-5 = 0 0 1 1 0 (SD boot).
- Connect: 12 V to J60 (the ZC702 supply, never an ATX plug), Ethernet to P2,
  USB serial console to J17. Nothing on the FMC connectors.
- Boot once with the original bitstream and back it up:
  `cp /boot/system.bit.bin /boot/system.bit.bin.orig`
- Copy the new bitstream to `/boot/system.bit.bin` and reboot.
- Rollback: copy `system.bit.bin.orig` back and reboot.

## 3. Registers (firmware 5.6)

| Address | Access | Content |
|---|---|---|
| 0x08 | read | bit 0 on external clock, 1 present, 2 frequency ok, 3 waiting for idle, 4 lost (sticky), 5 suspect (sticky), 6 forced internal, 16-31 fall back count |
| 0x09 | read | (external - PS) cycles per 2^24 PS cycles, signed; /16.78 gives ppm |
| 0x08 | write | bit 0 force PS clock, bit 1 clear sticky flags and count (rising edge), bit 2 stop the test clock |
| 0x0a | read | last value written to 0x08 |

"lost" means the clock stopped. "suspect" means its frequency left
+-488 ppm while in use; logic state may be corrupt.
LED DS19: on while on the external clock, blinks after a fall back.

## 4. Tests

Copy `scripts/extclk_test.py` to the board and run it as a normal user. It maps
the registers through `/dev/knacs`. `--simulate` runs it against a software model.

| Command | Server | Pass |
|---|---|---|
| `status` | may run | firmware 5.6, present and frequency ok set |
| `basic` | may run | switches to the external clock, force-internal works, offset within +-150 ppm |
| `seq 1000` | stop it | each sequence returns its 3 loopback values while the clock is stopped mid-sequence |
| `kill 10000` | may run, idle | count reads 10000, every stop reported as lost, none as suspect |
| `soak 43200` | may run, idle | 12 h on the external clock with no fall back; start it under `nohup` or `tmux` |

Also check by hand:

- the molecube2 server starts and accepts the firmware (it needs minor version >= its own);
- DS19 follows `status`;
- a normal sequence from the control PC runs while on the external clock.

## 5. Report back

The output of each command, the offset in ppm, and anything the server logged.
A failure prints the status flags at the moment it failed.

## Build status

Worst setup slack, Vivado 2025.2, commit a8892c2:

- `config` (default, no external clock): +0.002 ns
- `config_extclk_test`: +0.154 ns
- `config_extclk`: +0.104 ns

All three log a synthesis warning (Synth 8-3321) that a clock constraint
names an unknown net: synthesis renames the hierarchy of this design. The
constraints do apply after synthesis, and the slack above includes them.

`report_cdc` lists only the expected crossings: the clock buffer select inputs
(asynchronous by design), the Gray coded edge counter, and the synchronised
status and control bits. No unconstrained internal endpoints.
