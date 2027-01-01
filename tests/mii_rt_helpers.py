"""Drivers for the MII_RT RX tests.

Every expected value in the tests is typed from the TRM tables (bit numbers
below are SPRUIM2J Table 6-129 / 6-130 / 6-144), not read back from the model.
"""

import struct

from simulator import Simulator

# R31 read mode, Table 6-129
DATA_RDY, BYTE_RDY, WORD_RDY, RX_ERROR = 1 << 16, 1 << 17, 1 << 18, 1 << 19
RX_EOF, RX_SFD, RX_SOF, ERROR_CRC, RX_ERR = 1 << 20, 1 << 21, 1 << 22, 1 << 24, 1 << 25
MAX_PRE, EOF_ERROR, MAX_FRM, MIN_FRM = 1 << 26, 1 << 27, 1 << 28, 1 << 29
# R31 command mode, Table 6-144
POP8, POP16, RESET, SOF_CLR, SFD_CLR, EOF_CLR, ERROR_CLR = (
    1 << 16, 1 << 17, 1 << 18, 1 << 20, 1 << 21, 1 << 22, 1 << 23)
# RXCFG, Table 14-11295
RX_ENABLE, DATA_RDY_MODE_DIS, CUT_PRE, MUX_SEL, L2_EN, BYTE_SWAP = (
    1, 2, 4, 8, 0x10, 0x20)
MII_RT_CFG, G_CFG = 0x32000, 0x33000
GPCFG_MII = 2          # PRU_GP_MUX_SEL: 2h = MII (perif/gpcfg.py header, TRM 6.4.14.5.3)

TARGETS = ["am243x", "am261x"]   # one per device family (ICSSG / ICSSM)

SPIN = "spin: add r0, r0, 1\n qba spin\n"


def payload(n: int, seed: int = 3) -> bytes:
    return bytes((i * 7 + seed) & 0xFF for i in range(n))


def make(sim_config, target="am243x", pru=0, rxcfg=RX_ENABLE | CUT_PRE, clock=200):
    cfg = sim_config(target=target, pru_clock_mhz=clock)
    sim = Simulator(cfg)
    name = f"pru{pru}"
    core = sim.cores[name]
    assert core.load_asm(SPIN) == []
    core.reset()
    sim.gpcfg_write(name, GPCFG_MII)
    write_word(sim, MII_RT_CFG + 4 * pru, rxcfg)
    return sim, core


def write_word(sim, addr, value):
    sim.memory.write(addr, struct.pack("<I", value))


def read_word(sim, addr):
    return struct.unpack("<I", sim.memory.read(addr, 4)[0])[0]


def run(core, cycles):
    end = core.counters.cycles + cycles
    while core.counters.cycles < end:
        core.step()


def run_until(core, cond, limit=2_000_000):
    start = core.counters.cycles
    while not cond():
        core.step()
        if core.counters.cycles - start > limit:
            raise AssertionError("condition not reached")


def r31(core):
    return core.io_port.read_r31()


def cmd(core, value):
    core.io_port.write_r31(value)


def cmd_settled(core, value):
    """An R31 command, then the cycles a clear takes to show in R31 on ICSSG
    (measured on an LP-AM243: the third instruction after the write reads the
    flags cleared).  On ICSSM the clear is immediate and the wait is harmless."""
    cmd(core, value)
    run(core, 3)


def collect_r31(core, limit=3_000_000):
    """Firmware-style R31 receive: pop one or two bytes at a time until the
    frame has ended and the FIFO is empty.  Returns (bytes, OR of flag bits)."""
    out = bytearray()
    seen = 0
    start = core.counters.cycles
    while True:
        core.step()
        v = r31(core)
        seen |= v & 0x3FF80000
        if v & WORD_RDY:
            out += bytes([v & 0xFF, (v >> 8) & 0xFF])
            cmd(core, POP16)
            run(core, 2)
        elif v & BYTE_RDY:
            out.append(v & 0xFF)
            cmd(core, POP8)
            run(core, 2)
        elif v & RX_EOF:
            return bytes(out), seen
        if core.counters.cycles - start > limit:
            raise AssertionError("R31 receive did not finish")


def bank_image(core, bank):
    """XIN of R2..R18 from RX L2 bank *bank*: (data32, status16, ptr)."""
    img = core.accelerators[20 + bank].xin(2, 68, 0)
    return img[0:32], img[32:48], img[64] & 0x3F


def collect_l2(core, step_cycles=4, limit=3_000_000):
    """Firmware-style L2 receive: read each 32-byte bank as the write pointer
    leaves it, then the tail at EOF.  Returns (bytes, first_status, last_status,
    R31 flags seen)."""
    out = bytearray()
    unwrapped = 0
    prev = 0
    consumed = 0
    first_status = None
    seen = 0
    start = core.counters.cycles
    while True:
        run(core, step_cycles)
        seen |= r31(core) & 0x3FF80000
        ptr = bank_image(core, 0)[2]
        unwrapped += (ptr - prev) % 64
        prev = ptr
        while unwrapped // 32 > consumed:
            data, status, _ = bank_image(core, consumed % 2)
            if first_status is None:
                first_status = status[0]
            out += data
            consumed += 1
        if r31(core) & RX_EOF:
            run(core, step_cycles)
            ptr = bank_image(core, 0)[2]
            unwrapped += (ptr - prev) % 64
            prev = ptr
            while unwrapped // 32 > consumed:
                data, status, _ = bank_image(core, consumed % 2)
                if first_status is None:
                    first_status = status[0]
                out += data
                consumed += 1
            rem = unwrapped - consumed * 32
            tail_bank = consumed % 2
            data, status, _ = bank_image(core, tail_bank)
            if rem:
                if first_status is None:
                    first_status = status[0]
                out += data[:rem]
            last = (unwrapped - 1)
            lb, lstatus, _ = bank_image(core, (last // 32) % 2)
            last_status = lstatus[(last % 32) // 2]
            return bytes(out), first_status, last_status, seen
        if core.counters.cycles - start > limit:
            raise AssertionError("L2 receive did not finish")


def l2_next_frame(sim, core, pru=0):
    """What firmware does between frames: RX_L2_DONE, clear SOF/SFD/EOF, RX_RESET."""
    sim.mii_rt.rx[pru].l2_done()
    cmd(core, SOF_CLR | SFD_CLR | EOF_CLR)
    cmd(core, RESET)
