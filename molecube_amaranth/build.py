#

from .toplevel import TopLevel
from .extclock import EXTCLK_NAME, MUX_ATTR, GATE_ATTR

from amaranth_zynq.platform import ZC702Platform

from transactron import TransactronContextElaboratable
from transactron.utils.gen_hacks import fixup_vivado_transparent_memories

import importlib.util
from pathlib import Path
import os
import shutil
import subprocess

class BuildPlatform(ZC702Platform):
    def __init__(self, *args, **kws):
        super().__init__(*args, **kws)
        self._molecube_vivado_fixedup = False

    def toolchain_prepare(self, design, *args, **kws):
        self._molecube_vivado_fixedup = True
        fixup_vivado_transparent_memories(design)
        return super().toolchain_prepare(design, *args, **kws)

# Fraction of the period, same as what the Vivado PS7 IP declares for FCLK.
PS_CLOCK_JITTER = 0.03
EXTCLK_JITTER_NS = 0.05

def clock_constraints(config):
    period_ns = 1e9 / config.CLOCK_HZ
    cons = [f"set_input_jitter [get_clocks pl_clk0_unbuf] {PS_CLOCK_JITTER * period_ns:.3f}"]
    if config.EXTCLK_P != '':
        cons.append(f"set_input_jitter [get_clocks {EXTCLK_NAME}] {EXTCLK_JITTER_NS:.3f}")
    return "\n".join(cons)

def extclk_script(config):
    if config.EXTCLK_P == '':
        return ""
    # Only the two clocks behind the mux exclude each other.
    return f"""
set extclk_mux [get_cells -hier -filter {{{MUX_ATTR} == "TRUE"}}]
if {{[llength $extclk_mux] != 1}} {{
    error "Expected one external clock mux, found [llength $extclk_mux]"
}}
create_generated_clock -name fabric_int -divide_by 1 \\
    -source [get_pins -of $extclk_mux -filter {{REF_PIN_NAME == I0}}] \\
    [get_pins -of $extclk_mux -filter {{REF_PIN_NAME == O}}]
create_generated_clock -name fabric_ext -divide_by 1 -add \\
    -source [get_pins -of $extclk_mux -filter {{REF_PIN_NAME == I1}}] \\
    -master_clock [get_clocks {EXTCLK_NAME}] \\
    [get_pins -of $extclk_mux -filter {{REF_PIN_NAME == O}}]
set_clock_groups -physically_exclusive \\
    -group [get_clocks fabric_int] -group [get_clocks fabric_ext]
# The S and IGNORE inputs have no setup or hold requirement.
set extclk_bufs [get_cells -hier -filter {{{MUX_ATTR} == "TRUE" || {GATE_ATTR} == "TRUE"}}]
set_false_path -to [get_pins -of $extclk_bufs -filter {{REF_PIN_NAME == S0 || REF_PIN_NAME == S1 || REF_PIN_NAME == IGNORE1}}]
"""

def build_zc702(config, do_build=True, build_dir="build"):
    top = TopLevel(config)
    core = TransactronContextElaboratable(top)
    plat = BuildPlatform()
    plan = plat.build(core, do_build=do_build, build_dir=build_dir,
                      synth_design_opts="-directive PerformanceOptimized",
                      add_constraints=clock_constraints(config),
                      script_after_synth="""
foreach cell [get_cells -quiet -hier -filter {molecube.vivado.false_path_from == "TRUE"}] {
    puts "Set false path from $cell"
    set_false_path -from $cell
}
foreach cell [get_cells -quiet -hier -filter {molecube.vivado.false_path_to == "TRUE"}] {
    puts "Set false path to $cell"
    set_false_path -to $cell
}
""" + extclk_script(config),
                      # Supposed to be more useful to do optimization
                      # before routing after placing
                      script_after_place="""
phys_opt_design -directive AggressiveExplore
phys_opt_design -directive AggressiveFanoutOpt
phys_opt_design -directive AlternateReplication
""",
                      # Run an extra physical optimization pass
                      # for fan-out and hold fixing
                      # before the phys_opt_design already present in the template
                      script_after_route="""
phys_opt_design -directive AggressiveExplore
phys_opt_design -directive AggressiveFanoutOpt
phys_opt_design -directive AlternateReplication
""")
    assert plat._molecube_vivado_fixedup
    if not do_build:
        plan.extract(build_dir)

boot_dir = Path(__file__).resolve().parent.parent / "boot"

def build_fsbl(config, *, build_dir='build_boot'):
    from xilinx_ps_config.zynq_config import ZynqConfig
    from xilinx_ps_config.zynq_fsbl import gen_board_files

    build_dir = Path(build_dir)

    zynq_config = ZynqConfig.from_preset("zc702")
    zynq_config.FCLK[0].enable(config.CLOCK_HZ / 1e6)

    build_fsbl_dir = build_dir / "fsbl"
    if build_fsbl_dir.exists() and build_fsbl_dir.is_dir():
        shutil.rmtree(build_fsbl_dir)

    proj_path = boot_dir / "embeddedsw"
    shutil.copytree(proj_path, build_fsbl_dir, ignore=shutil.ignore_patterns('.git*'))
    fsbl_dir = build_fsbl_dir / "lib" / "sw_apps" / "zynq_fsbl"
    gen_board_files(fsbl_dir / "misc" / "molecube", zynq_config)
    subprocess.run(["make", "-j", "1", "BOARD=molecube",
                    "-C", fsbl_dir / "src"])

    (fsbl_dir / "src" / "fsbl.elf").copy_into(build_dir)

def build_uboot(*, build_dir='build_boot'):
    build_dir = Path(build_dir)

    build_uboot_dir = build_dir / "u-boot"
    if build_uboot_dir.exists() and build_uboot_dir.is_dir():
        shutil.rmtree(build_uboot_dir)

    proj_path = boot_dir / "u-boot"
    shutil.copytree(proj_path, build_uboot_dir, ignore=shutil.ignore_patterns('.git*'))

    subprocess.run(["make", "xilinx_zynq_virt_defconfig", "DEVICE_TREE=zynq-zc702",
                    "ARCH=arm", "CROSS_COMPILE=armv7l-linux-gnueabihf-",
                    "-C", build_uboot_dir])

    with (build_uboot_dir / ".config").open('a') as io:
        print("\nCONFIG_ENV_OVERWRITE=y", file=io)

    subprocess.run(["make", "DEVICE_TREE=zynq-zc702",
                    "ARCH=arm", "CROSS_COMPILE=armv7l-linux-gnueabihf-",
                    "-C", build_uboot_dir])

    (build_uboot_dir / "u-boot.elf").copy_into(build_dir)
    subprocess.run(["armv7l-linux-gnueabihf-strip", build_dir / "u-boot.elf"])

    subprocess.run([build_uboot_dir / "tools" / "mkimage", "-A", "arm",
                    "-T", "script", "-d", boot_dir / "boot.cmd",
                    build_dir / "boot.scr"])

def build_boot(config, *, build_dir='build_boot'):
    build_dir = Path(build_dir)

    build_fsbl(config, build_dir=build_dir)
    build_uboot(build_dir=build_dir)
    (boot_dir / "boot.bif").copy_into(build_dir)
    bootgen_path = ensure_bootgen(build_dir=build_dir)
    subprocess.run([bootgen_path, "-image", "boot.bif",
                    "-w", "-o", "boot.bin"], cwd=build_dir)

def build_bootgen(*, build_dir='build_boot'):
    build_dir = Path(build_dir)

    build_bootgen_dir = build_dir / "bootgen-build"
    if build_bootgen_dir.exists() and build_bootgen_dir.is_dir():
        shutil.rmtree(build_bootgen_dir)

    proj_path = boot_dir / "bootgen"
    shutil.copytree(proj_path, build_bootgen_dir, ignore=shutil.ignore_patterns('.git*'))

    subprocess.run(["make", "CFLAGS=-Wno-incompatible-pointer-types",
                    "CXXFLAGS=", "LDFLAGS=", "-C", build_bootgen_dir])
    shutil.copy2(build_bootgen_dir / "build" / "bin" / "bootgen",
                 build_dir / "bootgen")

def ensure_bootgen(*, build_dir='build_boot'):
    bootgen_path = shutil.which("bootgen")
    if bootgen_path is not None:
        return Path(bootgen_path)
    build_dir = Path(build_dir)
    bootgen_path = (build_dir / "bootgen").absolute()
    if os.access(bootgen_path, os.X_OK):
        return bootgen_path
    build_bootgen(build_dir=build_dir)
    return bootgen_path

def load_var(path, var):
    spec = importlib.util.spec_from_file_location("tmp_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, var)
