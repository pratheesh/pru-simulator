"""Drivers for the MII_RT TX tests.

Expected values in the tests are typed from the TRM (SPRUIM2J 6.4.11.2.4,
Tables 6-138 .. 6-144, 14-11299 .. 14-11350; SPRUJB6 7.3.10.2.4) and IEEE 802.3
(preamble 7 x 0x55 + SFD 0xD5, CRC-32 via an independent zlib computation),
never read back from the model's constants.
"""

import zlib

from tests.mii_rt_helpers import *   # noqa: F401,F403
from tests import mii_rt_helpers as H
from mii_rt import MiiRtUnsupportedError

# MII_RT_CFG TX registers (offsets: SPRUIM2J summary table / Tables 14-11299..)
TXCFG = (0x10, 0x14)
TX_IPG = (0x30, 0x34)
TX_CRC = (0x20, 0x24)
TX_FIFO_LEVEL = (0x68, 0x6C)
# TXCFG bits (Table 14-11301)
TX_ENABLE, AUTO_PRE, EN_MODE, TX_BYTE_SWAP = 1, 2, 4, 8
MUX_SEL, AUTO_SEQ, ESC_ERR, MODE32, IPG_WIRE = 1 << 8, 1 << 9, 1 << 10, 1 << 11, 1 << 12
# R31 commands (Table 6-144)
PUSH8, PUSH16, CRC_LOW, CRC_HIGH = 1 << 24, 1 << 25, 1 << 26, 1 << 27
ERR_NIBBLE, TX_EOF, TX_RESET, CRC_ERR = 1 << 28, 1 << 29, 1 << 30, 1 << 31
G_CFG_TX_L2_EN = 2
# system events (Table 6-113): PORT0 underflow/overflow 39/40, PORT1 51/52
UNDERFLOW = {0: 39, 1: 51}
OVERFLOW = {0: 40, 1: 52}

PRE = bytes([0x55] * 7 + [0xD5])


def fcs(data: bytes) -> bytes:
    """IEEE 802.3 FCS of *data* as sent on the wire (independent of the model)."""
    return (zlib.crc32(data) & 0xFFFFFFFF).to_bytes(4, "little")


def tx_of(pru: int) -> int:
    """Default TX_MUX_SEL (Table 14-11301 bit 8): PRU0 -> TX1, PRU1 -> TX0."""
    return 1 - pru


def make_tx(sim_config, target="am243x", pru=0, txcfg=None, l2=False, delay=0x40,
            ipg=None, rxcfg=H.RX_ENABLE | H.CUT_PRE, clock=200):
    """Simulator + core with the TX port fed by *pru* enabled."""
    sim, core = H.make(sim_config, target, pru=pru, rxcfg=rxcfg, clock=clock)
    port = tx_of(pru)
    if txcfg is None:
        txcfg = TX_ENABLE | AUTO_PRE
    H.write_word(sim, H.MII_RT_CFG + TXCFG[port],
                 txcfg | (delay << 16) | (MUX_SEL if pru == 1 else 0))
    if ipg is not None:
        H.write_word(sim, H.MII_RT_CFG + TX_IPG[port], ipg)
    if l2:
        H.write_word(sim, H.G_CFG, H.read_word(sim, H.G_CFG) | G_CFG_TX_L2_EN)
    return sim, core


def set_r30(core, value):
    core.registers.write_full(30, value)


def wait_while(core, cond, step=4, limit=300_000):
    """Run the core while *cond()* holds; fail instead of spinning forever."""
    start = core.counters.cycles
    while cond():
        H.run(core, step)
        if core.counters.cycles - start > limit:
            raise AssertionError("condition did not clear (FIFO never drained)")


def fifo_bytes(sim, port) -> int:
    """MII_RT_TX_FIFO_LEVELn in bytes (the register counts nibbles)."""
    return H.read_word(sim, H.MII_RT_CFG + TX_FIFO_LEVEL[port]) // 2


def push(core, data: bytes, mask=0xFFFF, sim=None, port=None, limit=39):
    """Firmware-style R30 push: two bytes with PUSH16, one with PUSH8.  With
    *sim* the push waits on TX_FIFO_LEVEL so the L1 does not overflow (39 bytes
    on an ICSSG part as measured, 40 on the others; 39 is safe on both)."""
    i = 0
    while i < len(data):
        chunk = data[i:i + 2]
        if sim is not None:
            wait_while(core, lambda: fifo_bytes(sim, port) + len(chunk) > limit)
        word = chunk[0] | (chunk[1] << 8 if len(chunk) > 1 else 0) | (mask << 16)
        set_r30(core, word)
        H.cmd(core, PUSH16 if len(chunk) == 2 else PUSH8)
        H.run(core, 1)
        i += len(chunk)


def l2_push(core, data: bytes):
    """XOUT 40 of up to 64 bytes starting at R2.b0 (Table 6-138)."""
    core.accelerators[40].xout(2, data, 0)


def l2_level(core) -> int:
    """TX L2 fill level: XIN R19, byte 2."""
    return core.accelerators[40].xin(19, 4, 0)[2]


def finish(core, cmdbits=CRC_HIGH | CRC_LOW | TX_EOF):
    H.cmd(core, cmdbits)


def settle(core, cycles=40000):
    H.run(core, cycles)


def tx_frames(sim, pru):
    return sim.mii_rt.tx[tx_of(pru)].frames


def l2_send(core, data: bytes, sim=None, port=None):
    """Firmware-style TX L2 send: wait for room using the R19 fill level
    (byte 2), push up to 32 bytes at a time."""
    i = 0
    while i < len(data):
        chunk = data[i:i + 32]
        wait_while(core, lambda: l2_level(core) + len(chunk) > 64, step=8)
        l2_push(core, chunk)
        i += len(chunk)
        H.run(core, 1)


def l2_finish(core, bits=CRC_HIGH | CRC_LOW | TX_EOF):
    wait_while(core, lambda: l2_level(core) > 60, step=8)   # the FCS bytes need four L2 slots
    H.cmd(core, bits)


def make_fwd(sim_config, target, rx_port, tx_port, tx_mux=None, delay=0x40,
             auto_fwd_pre=True, auto_pre=False, extra_tx=0, rxcfg_extra=0, clock=200):
    """Direct connection RX port *rx_port* -> TX port *tx_port* (SPRUIM2J
    6.4.11.2.4.1.2 configurations 1-4).  The PRU snooping the RX port is PRU
    *rx_port*; TX_MUX_SEL of the TX port selects that PRU."""
    pru = rx_port
    rxcfg = (H.RX_ENABLE | H.CUT_PRE | (H.MUX_SEL if rx_port == 1 else 0)
             | (0x40 if auto_fwd_pre else 0) | rxcfg_extra)
    sim, core = H.make(sim_config, target, pru=pru, rxcfg=rxcfg, clock=clock)
    mux = pru if tx_mux is None else tx_mux
    txcfg = (TX_ENABLE | AUTO_SEQ | (AUTO_PRE if auto_pre else 0) | extra_tx
             | (MUX_SEL if mux == 1 else 0) | (delay << 16))
    H.write_word(sim, H.MII_RT_CFG + TXCFG[tx_port], txcfg)
    return sim, core


FWD_CONFIGS = [   # (rx_port, tx_port): SPRUIM2J configurations 2, 1, 3, 4
    (0, 1), (1, 0), (1, 1), (0, 0)]
