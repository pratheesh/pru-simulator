"""MII_RT transmit path (TI pru-simulator issue #125, TX half).

Expected values are typed from SPRUIM2J 6.4.11.2.4 / SPRUJB6 7.3.10.2.4 (cited
per test), typical switch-firmware usage (frame lengths 60..1518, TX L2
device 40 convention, TX FIFO underflow / partial-space cases) and an
independent zlib CRC-32.  Nothing is read back from the model's constants.
"""

import pytest
from fractions import Fraction

from tests.mii_rt_tx_helpers import *   # noqa: F401,F403
from tests import mii_rt_tx_helpers as T

FRAME_LENGTHS = [60, 61, 63, 64, 90, 97, 127, 128, 129, 400, 1514, 1518]  # t_tx.py


def body(n, seed=1):
    return bytes(((i * 7 + seed * 13 + (i >> 8)) & 0xFF) for i in range(n))


def send_r30(sim, core, data, port, bits=T.CRC_HIGH | T.CRC_LOW | T.TX_EOF):
    T.push(core, data, sim=sim, port=port)
    T.wait_while(core, lambda: T.fifo_bytes(sim, port) > 34)
    T.finish(core, bits)


def run_asm(core, asm, cycles):
    assert core.load_asm(asm) == []
    core.pc = 0
    H.run(core, cycles)


def wait_idle(sim, core, port, n=1, limit=400_000):
    start = core.counters.cycles
    while len(sim.mii_rt.tx[port].frames) < n:
        H.run(core, 50)
        if core.counters.cycles - start > limit:
            raise AssertionError("TX did not finish")
    return sim.mii_rt.tx[port].frames


# --------------------------------------------------------------------------
# Registers (SPRUIM2J Tables 14-11299 .. 14-11350)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("target", H.TARGETS)
def test_tx_register_reset_values(sim_config, target):
    sim = H.Simulator(sim_config(target=target))
    assert H.read_word(sim, H.MII_RT_CFG + 0x10) == 0x00400100   # TXCFG0: delay 40h, TX_MUX_SEL0 = 1
    assert H.read_word(sim, H.MII_RT_CFG + 0x14) == 0x00400000   # TXCFG1: delay 40h, mux 0
    assert H.read_word(sim, H.MII_RT_CFG + 0x30) == 0x28         # TX_IPG0
    assert H.read_word(sim, H.MII_RT_CFG + 0x34) == 0x28         # TX_IPG1
    assert H.read_word(sim, H.MII_RT_CFG + 0x20) == 0            # TX_CRC0
    assert H.read_word(sim, H.MII_RT_CFG + 0x68) == 0            # TX_FIFO_LEVEL0


def test_tx_register_masks_and_read_only(sim_config):
    sim = H.Simulator(sim_config(target="am243x"))
    H.write_word(sim, H.MII_RT_CFG + 0x10, 0xFFFFFFFF)
    # bits 31, 27-26, 15-13, 7-4 are RESERVED (Table 14-11301)
    assert H.read_word(sim, H.MII_RT_CFG + 0x10) == 0x73FF1F0F
    H.write_word(sim, H.MII_RT_CFG + 0x30, 0xFFFFFFFF)
    assert H.read_word(sim, H.MII_RT_CFG + 0x30) == 0xFFFF       # bits 31-16 RESERVED
    for off in (0x20, 0x24, 0x68, 0x6C):                          # R-only registers
        H.write_word(sim, H.MII_RT_CFG + off, 0xFFFFFFFF)
        assert H.read_word(sim, H.MII_RT_CFG + off) == 0


# --------------------------------------------------------------------------
# R30 / R31 push path: preamble, CRC, wire timing (6.4.11.2.4.1.1, Table 6-144)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("pru", [0, 1])
@pytest.mark.parametrize("n", FRAME_LENGTHS)
def test_r30_frame_on_the_wire(sim_config, target, pru, n):
    sim, core = T.make_tx(sim_config, target, pru=pru)
    port = T.tx_of(pru)
    data = body(n)
    send_r30(sim, core, data, port)
    frames = wait_idle(sim, core, port)
    f = frames[0]
    assert len(frames) == 1
    assert f.wire == T.PRE + data + T.fcs(data)           # preamble, SFD, data, FCS
    assert f.preamble_len == 8 and f.has_standard_preamble
    assert f.fcs_good and not f.underflow and not f.aborted
    assert f.payload_without_fcs == data
    # 100 Mbit/s MII: 80 ns per byte, TX_EN high for the whole wire image
    assert f.end_ns - f.start_ns == (8 + n + 4) * 80
    assert all(b - a == 80 for a, b in zip(f.byte_ns_list, f.byte_ns_list[1:]))
    assert sim.intc.raised == []                           # no TX error events


@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("n", [60, 64, 97, 400, 1518])
def test_tx_l2_frame_on_the_wire(sim_config, target, n):
    sim, core = T.make_tx(sim_config, target, l2=True)
    data = body(n, 2)
    T.l2_send(core, data)
    T.l2_finish(core)
    f = wait_idle(sim, core, 1)[0]
    assert f.wire == T.PRE + data + T.fcs(data)
    assert f.fcs_good and sim.intc.raised == []


@pytest.mark.parametrize("size", [1, 4, 7, 16, 32, 64])
def test_tx_l2_push_sizes_are_lsb_packed(sim_config, size):
    # Table 6-138: 1..64 bytes, LSB packed with no gaps (R2.b0 first).
    sim, core = T.make_tx(sim_config, l2=True)
    data = body(size, 5)
    T.l2_push(core, data)
    T.l2_finish(core)
    f = wait_idle(sim, core, 1)[0]
    assert f.payload_without_fcs == data


def test_tx_l2_xout_through_pru_instructions(sim_config):
    # Real firmware: 7-byte XOUT R3(b2:b0):R2 and a 1-byte push (Table 6-138).
    sim, core = T.make_tx(sim_config, l2=True)
    asm = """
        ldi32 r2, 0x44332211
        ldi32 r3, 0x00776655
        xout 40, &r2, 7
        ldi r4, 0x99
        xout 40, &r4, 1
        ldi32 r31, 0x2C000000
    fin: qba fin
    """
    run_asm(core, asm, 100)
    settle(core)
    f = sim.mii_rt.tx[1].frames[0]
    assert f.payload_without_fcs == bytes([0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x99])
    assert f.fcs_good


@pytest.mark.parametrize("target", H.TARGETS)
def test_tx_l2_of_pru1_feeds_tx0_and_follows_tx_mux_sel(sim_config, target):
    # Default TX_MUX_SEL: PRU1 -> TX0.  Re-pointing TX0 at PRU0 (TXCFG0 bit 8 = 0)
    # while idle moves PRU0's XOUT 40 stream to TX0 (6.4.11.2.6.3.2).
    sim, core = T.make_tx(sim_config, target, pru=1, l2=True)
    data = body(50, 4)
    T.l2_send(core, data)
    T.l2_finish(core)
    f = wait_idle(sim, core, 0)[0]
    assert f.wire == T.PRE + data + T.fcs(data) and sim.mii_rt.tx[1].frames == []
    sim2, core2 = T.make_tx(sim_config, target, pru=0, l2=True)
    H.write_word(sim2, H.MII_RT_CFG + T.TXCFG[1], 0)                     # TX1 off
    H.write_word(sim2, H.MII_RT_CFG + T.TXCFG[0], T.TX_ENABLE | T.AUTO_PRE | (0x40 << 16))
    T.l2_send(core2, data)
    T.l2_finish(core2)
    f = wait_idle(sim2, core2, 0)[0]
    assert f.wire == T.PRE + data + T.fcs(data) and sim2.mii_rt.tx[1].frames == []


def test_tx_l2_level_visible_to_firmware(sim_config):
    # TX disabled: 8 preamble bytes + 32 data fill the 40-byte L1, the rest of a
    # 64-byte push waits in L2 (64 B L2 + 40 B L1, 6.4.11.2.4).  R19[22:16] is
    # the L2 occupancy in bytes (Table 6-140).
    sim, core = T.make_tx(sim_config, txcfg=T.AUTO_PRE, l2=True)    # TX_ENABLE = 0
    assert T.l2_level(core) == 0
    T.l2_push(core, body(64))
    assert T.l2_level(core) == 32
    assert T.fifo_bytes(sim, 1) == 72              # 40 + 32 bytes, register counts nibbles
    assert sim.intc.raised == []
    T.l2_push(core, body(32))
    assert T.l2_level(core) == 64                  # full FIFO reads 64h
    assert sim.intc.raised == []


def test_tx_l2_byte_sent_count_persists_until_next_frame(sim_config):
    # R19[11:0] TXL2ByteSentCount: pushed data bytes, FCS and preamble excluded.
    sim, core = T.make_tx(sim_config, l2=True)
    data = body(100)
    T.l2_send(core, data)
    T.l2_finish(core)
    wait_idle(sim, core, 1)
    st = int.from_bytes(core.accelerators[40].xin(19, 4, 0), "little")
    assert st & 0xFFF == 100 and st >> 16 == 0
    T.l2_push(core, body(5))                       # next frame starts: count restarts
    assert int.from_bytes(core.accelerators[40].xin(19, 4, 0), "little") & 0xFFF == 5


def test_tx_l2_disabled_discards_and_reports(sim_config, caplog):
    sim, core = T.make_tx(sim_config, l2=False)
    T.l2_push(core, body(10))
    H.run(core, 100)
    assert sim.mii_rt.tx[1].frames == [] and T.fifo_bytes(sim, 1) == 0
    assert any("TX_L2_EN" in d for d in sim.mii_rt.diagnostics)


def test_tx_l2_disabled_raises_under_strict_unsupported(sim_config):
    sim, core = T.make_tx(sim_config, l2=False)
    sim.set_strict_unsupported_xfr(True)
    with pytest.raises(RuntimeError, match="TX_L2_EN"):
        T.l2_push(core, body(10))


# --------------------------------------------------------------------------
# Preamble source (Table 6-147, TX_AUTO_PREAMBLE)
# --------------------------------------------------------------------------

def test_firmware_supplied_preamble_and_crc_starts_after_sfd(sim_config):
    sim, core = T.make_tx(sim_config, txcfg=T.TX_ENABLE)       # TX_AUTO_PREAMBLE = 0
    data = body(70, 3)
    pre = bytes([0x55] * 5 + [0xD5])                           # a 5-byte preamble is legal to send
    send_r30(sim, core, pre + data, 1)
    f = wait_idle(sim, core, 1)[0]
    assert f.wire == pre + data + T.fcs(data)                  # FCS excludes preamble and SFD
    assert f.preamble_len == 6 and not f.has_standard_preamble
    assert f.fcs_good


# L1 depth with TX L2 off and TX_ENABLE off.  The TRM says 40 bytes, preamble
# included.  Measured on an LP-AM243 (ICSSG): the overflow event comes on the 40th
# byte pushed and TX_FIFO_LEVEL then reads 78 nibbles, so 39 bytes are held.  The
# ICSSM parts (AM261x) are not measured and keep the 40 bytes of the TRM.
L1_PUSH_CAPACITY = {"am243x": 39, "am261x": 40}


@pytest.mark.parametrize("target", H.TARGETS)
def test_auto_preamble_uses_l1_space(sim_config, target):
    # "enabling this option does fill the TX FIFO with the preamble length":
    # the 8 preamble bytes count against the L1 depth, and the push that does not
    # fit raises PORT1_TX_OVERFLOW = 52.
    cap = L1_PUSH_CAPACITY[target]
    sim, core = T.make_tx(sim_config, target, txcfg=T.AUTO_PRE)
    T.push(core, body(cap - 8))
    assert T.fifo_bytes(sim, 1) == cap and sim.intc.raised == []
    T.push(core, body(1))
    assert sim.intc.raised == [52]
    assert T.fifo_bytes(sim, 1) == cap        # the byte that did not fit is not held


@pytest.mark.parametrize("target", H.TARGETS)
def test_no_auto_preamble_fills_the_l1_depth(sim_config, target):
    cap = L1_PUSH_CAPACITY[target]
    sim, core = T.make_tx(sim_config, target, txcfg=0)         # nothing auto, TX disabled
    T.push(core, body(cap))
    assert T.fifo_bytes(sim, 1) == cap and sim.intc.raised == []
    T.push(core, body(1))
    assert sim.intc.raised == [52]


# --------------------------------------------------------------------------
# R30 push forms (Tables 6-146, 14-11301 bit 11 TX_32_MODE_EN)
# --------------------------------------------------------------------------

def test_push8_sends_r30_low_byte_post_mask(sim_config):
    sim, core = T.make_tx(sim_config)
    T.set_r30(core, 0xFFFFA5C3)
    H.cmd(core, T.PUSH8)
    T.set_r30(core, 0xFFFF0000 | 0x7E)
    H.cmd(core, T.PUSH8)
    T.finish(core, T.CRC_HIGH | T.CRC_LOW | T.TX_EOF)
    f = wait_idle(sim, core, 1)[0]
    assert f.payload_without_fcs == bytes([0xC3, 0x7E])


def test_push16_byte_swap_orders_the_pair(sim_config):
    # Table 6-146: TX_BYTE_SWAP = 1 -> R30[15:8] = Byte0, R30[7:0] = Byte1.
    sim, core = T.make_tx(sim_config, txcfg=T.TX_ENABLE | T.AUTO_PRE | T.TX_BYTE_SWAP)
    T.set_r30(core, 0xFFFF1122)
    H.cmd(core, T.PUSH16)
    T.finish(core)
    f = wait_idle(sim, core, 1)[0]
    assert f.payload_without_fcs == bytes([0x11, 0x22])
    sim2, core2 = T.make_tx(sim_config)
    T.set_r30(core2, 0xFFFF1122)
    H.cmd(core2, T.PUSH16)
    T.finish(core2)
    assert wait_idle(sim2, core2, 1)[0].payload_without_fcs == bytes([0x22, 0x11])


def test_push16_byte_swap_orders_the_mask_pair(sim_config):
    # Table 14-11301 bit 3: TX_BYTE_SWAP = 1 puts MASK[7:0] in R30[31:24] and
    # MASK[15:8] in R30[23:16]. Mask 0x00FF here keeps byte0 (R30[15:8]) from
    # R30 and takes byte1 from the received R31 byte 1.
    sim, core = T.make_tx(sim_config, txcfg=T.TX_ENABLE | T.AUTO_PRE | T.TX_BYTE_SWAP,
                          rxcfg=H.RX_ENABLE | H.CUT_PRE)
    sim.mii_rt.port(0).inject_frame(bytes([0xA1, 0xB2] * 20))
    H.run(core, 3000)
    assert H.r31(core) & 0xFFFF == 0xB2A1
    T.set_r30(core, 0xFF001234)       # MASK[7:0]=0xFF (R30[31:24]), MASK[15:8]=0x00
    H.cmd(core, T.PUSH16)
    T.finish(core)
    f = wait_idle(sim, core, 1)[0]
    assert f.payload_without_fcs == bytes([0x12, 0xB2])


def test_tx_mask_merges_rx_data(sim_config):
    # TXDATA = (R30 & MASK) | (RXDATA & ~MASK) (SPRUJB6 7.3.10.2.4.1.1): the
    # low byte comes from R30, the high byte from the received R31 byte 1.
    sim, core = T.make_tx(sim_config, rxcfg=H.RX_ENABLE | H.CUT_PRE)
    sim.mii_rt.port(0).inject_frame(bytes([0xA1, 0xB2] * 20))
    H.run(core, 3000)                                   # DA bytes now at the R31 FIFO head
    r31 = H.r31(core)
    assert r31 & H.WORD_RDY and r31 & 0xFFFF == 0xB2A1
    T.set_r30(core, 0x00FF0000 | 0x1234)               # mask 0x00FF: byte0 from R30
    H.cmd(core, T.PUSH16)
    T.finish(core)
    f = wait_idle(sim, core, 1)[0]
    assert f.payload_without_fcs == bytes([0x34, 0xB2])  # (0x34&FF)|(0xA1&0), (0x12&0)|0xB2


def test_32_bit_mode_pushes_on_r30_write_strobes(sim_config):
    # TX_32_MODE_EN = 1: "Any update to R30 will trigger an TX PUSH"; strobes
    # 0x1 / 0x3 / 0xF push 1 / 2 / 4 bytes (Table 7-100).
    sim, core = T.make_tx(sim_config, txcfg=T.TX_ENABLE | T.AUTO_PRE | T.MODE32)
    asm = """
        ldi32 r2, 0xDDCCBBAA
        mov r30, r2
        ldi r30.b0, 0x11
        ldi r30.w0, 0x3322
        ldi32 r31, 0x2C000000
    fin: qba fin
    """
    run_asm(core, asm, 100)
    settle(core)
    f = sim.mii_rt.tx[1].frames[0]
    assert f.payload_without_fcs == bytes([0xAA, 0xBB, 0xCC, 0xDD, 0x11, 0x22, 0x33])


def test_32_bit_mode_byte_swap_pushes_big_end_first(sim_config):
    # Table 6-146: with swap R30[31:24] = Byte0 (32-bit pushes only).
    sim, core = T.make_tx(sim_config, txcfg=T.TX_ENABLE | T.AUTO_PRE | T.MODE32 | T.TX_BYTE_SWAP)
    run_asm(core, "ldi32 r2, 0xDDCCBBAA\nmov r30, r2\nldi32 r31, 0x2C000000\nfin: qba fin", 50)
    settle(core)
    assert sim.mii_rt.tx[1].frames[0].payload_without_fcs == bytes([0xDD, 0xCC, 0xBB, 0xAA])


def test_r30_is_gpio_when_not_in_mii_mode(sim_config):
    sim, core = T.make_tx(sim_config, txcfg=T.TX_ENABLE | T.AUTO_PRE | T.MODE32)
    sim.gpcfg_write("pru0", 0)
    run_asm(core, "ldi32 r2, 0x12345678\nmov r30, r2\nfin: qba fin", 30)
    assert T.fifo_bytes(sim, 1) == 0


# --------------------------------------------------------------------------
# CRC command programming models (SPRUJB6 Table 7-90, SPRUIM2J Table 6-144)
# --------------------------------------------------------------------------

def test_crc_option2_high_wait_then_low_and_eof(sim_config):
    sim, core = T.make_tx(sim_config)
    data = body(80, 4)
    T.push(core, data, sim=sim, port=1)
    T.wait_while(core, lambda: T.fifo_bytes(sim, 1) > 34)
    H.cmd(core, T.CRC_HIGH)
    H.run(core, 8)                                       # wait > 6 clocks
    H.cmd(core, T.CRC_LOW | T.TX_EOF)
    f = wait_idle(sim, core, 1)[0]
    assert f.wire == T.PRE + data + T.fcs(data)


def test_crc_option3_read_crc_registers_then_push_modified(sim_config):
    # HIGH, wait > 6 clocks, read TX_CRC, push the remaining 16 bits by hand.
    sim, core = T.make_tx(sim_config)
    data = body(60, 6)
    T.push(core, data, sim=sim, port=1)
    T.wait_while(core, lambda: T.fifo_bytes(sim, 1) > 34)
    H.cmd(core, T.CRC_HIGH)
    assert H.read_word(sim, H.MII_RT_CFG + T.TX_CRC[1]) == 0   # not valid before 6 clocks
    H.run(core, 8)
    crc = H.read_word(sim, H.MII_RT_CFG + T.TX_CRC[1])
    want = T.fcs(data)
    assert crc == int.from_bytes(want, "little")
    T.set_r30(core, 0xFFFF0000 | (crc >> 16))                 # the 16 bits CRC_HIGH did not send
    H.cmd(core, T.PUSH16 | T.TX_EOF)
    f = wait_idle(sim, core, 1)[0]
    assert f.wire == T.PRE + data + want and f.fcs_good


def test_tx_error_nibble_adds_zero_nibble_and_flags_frame(sim_config):
    sim, core = T.make_tx(sim_config)
    data = body(64, 7)
    send_r30(sim, core, data, 1, bits=T.CRC_HIGH | T.CRC_LOW | T.TX_EOF | T.ERR_NIBBLE)
    f = wait_idle(sim, core, 1)[0]
    assert f.error_nibble and f.wire == T.PRE + data + T.fcs(data)
    assert f.end_ns - f.start_ns == (8 + 64 + 4) * 80 + 40     # one extra 0x0 nibble (40 ns)


def test_tx_crc_err_corrupts_a_valid_fcs(sim_config):
    # Table 6-144 bit 31: 0xA5 is added when the current FCS is valid.
    sim, core = T.make_tx(sim_config)
    data = body(64, 8)
    send_r30(sim, core, data, 1, bits=T.CRC_HIGH | T.CRC_LOW | T.TX_EOF | T.CRC_ERR)
    f = wait_idle(sim, core, 1)[0]
    assert f.wire == T.PRE + data + T.fcs(data) + b"\xA5"
    assert f.crc_err_byte and not f.fcs_good
    # CRC_ERR with an already invalid FCS adds nothing
    sim, core = T.make_tx(sim_config)
    T.push(core, data + b"\x00\x00\x00\x00", sim=sim, port=1)
    T.wait_while(core, lambda: T.fifo_bytes(sim, 1) > 38)
    H.cmd(core, T.TX_EOF | T.CRC_ERR)
    f = wait_idle(sim, core, 1)[0]
    assert f.payload_without_fcs == data and not f.crc_err_byte and f.wire[-1] == 0


def test_tx_crc_err_alone_is_rejected(sim_config):
    # Table 6-144: "can only be set with the TX_EOF command".
    sim, core = T.make_tx(sim_config)
    T.push(core, body(10))
    H.cmd(core, T.CRC_ERR | T.CRC_HIGH | T.CRC_LOW)
    assert any("TX_CRC_ERR" in d for d in sim.mii_rt.diagnostics)
    sim.set_strict_unsupported_xfr(True)
    with pytest.raises(RuntimeError, match="TX_CRC_ERR"):
        H.cmd(core, T.CRC_ERR)


# --------------------------------------------------------------------------
# FIFO errors, TX_RESET, events (6.4.11.2.4)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("pru", [0, 1])
def test_underflow_aborts_frame_and_raises_event(sim_config, target, pru):
    # PORT1_TX_UNDERFLOW = 51 (PRU0 -> TX1), PORT0_TX_UNDERFLOW = 39 (PRU1 -> TX0).
    sim, core = T.make_tx(sim_config, target, pru=pru)
    port = T.tx_of(pru)
    T.push(core, body(10))                                # 8 + 10 bytes, no EOF
    H.run(core, 3000)                                     # the wire runs dry at 18 bytes
    f = sim.mii_rt.tx[port].frames[0]
    assert f.underflow and len(f.wire) == 18
    assert sim.intc.raised == [T.UNDERFLOW[port]]
    assert T.UNDERFLOW == {0: 39, 1: 51}


@pytest.mark.parametrize("pru", [0, 1])
def test_overflow_event_numbers_and_tx_reset_recovery(sim_config, pru):
    # Overflow: PORT1 = 52 / PORT0 = 40; recovery needs TX_RESET (6.4.11.2.4).
    sim, core = T.make_tx(sim_config, pru=pru, txcfg=T.AUTO_PRE)    # disabled: nothing drains
    port = T.tx_of(pru)
    T.push(core, body(34))                                # 8 + 34 > 39 (LP-AM243 depth)
    assert sim.intc.raised == [{0: 40, 1: 52}[port]]
    T.push(core, body(2))
    assert T.fifo_bytes(sim, port) == 39                  # refuses data until TX_RESET
    H.cmd(core, T.TX_RESET)
    assert T.fifo_bytes(sim, port) == 0
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[port],
                 T.TX_ENABLE | T.AUTO_PRE | (0x40 << 16) | (T.MUX_SEL if pru == 1 else 0))
    data = body(30, 9)
    send_r30(sim, core, data, port)
    f = wait_idle(sim, core, port)[0]
    assert f.wire == T.PRE + data + T.fcs(data)


def test_l2_overflow_when_push_does_not_fit(sim_config):
    sim, core = T.make_tx(sim_config, txcfg=T.AUTO_PRE, l2=True)
    T.l2_push(core, body(64))             # 32 into L1 (after the preamble), 32 stay in L2
    T.l2_push(core, body(32))             # L2 full at 64
    assert sim.intc.raised == []
    T.l2_push(core, body(1))
    assert sim.intc.raised == [52]


def test_tx_reset_aborts_a_frame_in_progress(sim_config):
    sim, core = T.make_tx(sim_config)
    T.push(core, body(20))
    H.run(core, 400)                                      # a few bytes are on the wire
    H.cmd(core, T.TX_RESET)
    assert T.fifo_bytes(sim, 1) == 0
    H.run(core, 100)
    f = sim.mii_rt.tx[1].frames[0]
    assert f.aborted and not f.underflow and 0 < len(f.wire) < 28
    # Measured on an LP-AM243 (ICSSG): a TX_RESET that cuts a frame on the wire
    # raises the TX underflow event (PORT1 = 51); the frame is marked aborted only.
    assert sim.intc.raised == [T.UNDERFLOW[1]]
    assert sim.mii_rt.tx[1].underflow_events == 1
    # new data after the reset composes a new frame
    data = body(30, 11)
    send_r30(sim, core, data, 1)
    f2 = wait_idle(sim, core, 1, 2)[1]
    assert f2.wire == T.PRE + data + T.fcs(data)


def test_tx_enable_clear_stops_the_port_at_once(sim_config):
    sim, core = T.make_tx(sim_config)
    T.push(core, body(20))
    H.run(core, 400)
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], T.AUTO_PRE | (0x40 << 16))   # TX_ENABLE = 0
    H.run(core, 100)
    f = sim.mii_rt.tx[1].frames[0]
    assert f.aborted and len(f.wire) < 28


def test_tx_waits_for_tx_enable(sim_config):
    # "SW can use this to pre-fill the TX FIFO and then start the TX Frame".
    sim, core = T.make_tx(sim_config, txcfg=T.AUTO_PRE)
    T.push(core, body(12))
    H.cmd(core, T.CRC_HIGH | T.CRC_LOW | T.TX_EOF)
    H.run(core, 2000)
    assert sim.mii_rt.tx[1].frames == []
    t_enable = sim.mii_rt.now_ns(0)
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], T.TX_ENABLE | T.AUTO_PRE | (0x40 << 16))
    wait_idle(sim, core, 1)
    assert sim.mii_rt.tx[1].frames[0].start_ns >= t_enable


def test_tx_l1_disabled_drops_data(sim_config):
    # ICSS_G_CFG.TX_L1_EN = 0 disables the TX L1 FIFO (Table 14-11357 bit 0):
    # R30/R31 pushes, 32-bit R30 pushes and TX L2 pushes are all dropped.
    sim, core = T.make_tx(sim_config, txcfg=T.TX_ENABLE | T.AUTO_PRE | T.MODE32, l2=False)
    H.write_word(sim, H.G_CFG, 0)
    T.push(core, body(10))
    T.set_r30(core, 0x12345678)
    core.io_port.write_r30(0xFFFF1234, 0x3)                   # 32-bit mode push, strobe 0x3
    H.run(core, 100)
    assert T.fifo_bytes(sim, 1) == 0 and sim.mii_rt.tx[1].frames == []
    H.write_word(sim, H.G_CFG, T.G_CFG_TX_L2_EN)              # L2 on, L1 still off
    T.l2_push(core, body(10))
    H.run(core, 100)
    assert T.fifo_bytes(sim, 1) == 0 and sim.mii_rt.tx[1].frames == []
    H.write_word(sim, H.G_CFG, 1)                             # L1 back on: data flows again
    core.io_port.write_r30(0xFFFF1234, 0x3)
    assert T.fifo_bytes(sim, 1) > 0


# --------------------------------------------------------------------------
# TX_EOF flag on R31 bit 16 (Table 6-129)
# --------------------------------------------------------------------------

def test_tx_eof_flag_in_data_rdy_mode_dis(sim_config):
    sim, core = T.make_tx(sim_config, rxcfg=H.RX_ENABLE | H.CUT_PRE | H.DATA_RDY_MODE_DIS)
    assert not H.r31(core) & H.DATA_RDY                   # no frame sent yet
    data = body(30)
    send_r30(sim, core, data, 1)
    H.run(core, 100)
    assert not H.r31(core) & H.DATA_RDY                   # TX_EN still high
    wait_idle(sim, core, 1)
    H.run(core, 1)
    assert H.r31(core) & H.DATA_RDY                       # 1 -> 0 transition on TX_EN
    T.push(core, body(1))                                 # "clears ... when new data is first loaded"
    assert not H.r31(core) & H.DATA_RDY
    send_r30(sim, core, data, 1)
    wait_idle(sim, core, 1, 2)
    H.run(core, 1)
    assert H.r31(core) & H.DATA_RDY
    H.cmd(core, T.TX_RESET)                               # "or when TX_RESET is set"
    assert not H.r31(core) & H.DATA_RDY


# Table 6-129: TX_EOF marks "a 1 --> 0 transition on TX_EN" and clears "when
# TX_RESET is set or when new data is first loaded".  An aborted or underflowed
# frame drops TX_EN too, so firmware waiting on the flag must not hang there.

def make_eof(sim_config, target):
    return T.make_tx(sim_config, target,
                     rxcfg=H.RX_ENABLE | H.CUT_PRE | H.DATA_RDY_MODE_DIS)


@pytest.mark.parametrize("target", H.TARGETS)
def test_tx_eof_flag_sets_on_underflow_and_clears_on_new_data(sim_config, target):
    sim, core = make_eof(sim_config, target)
    T.push(core, body(10))                                # no TX_EOF command
    assert not H.r31(core) & H.DATA_RDY
    H.run(core, 3000)                                     # the wire runs dry
    assert sim.mii_rt.tx[1].frames[0].underflow
    assert H.r31(core) & H.DATA_RDY
    T.push(core, body(1))
    assert not H.r31(core) & H.DATA_RDY


@pytest.mark.parametrize("target", H.TARGETS)
def test_late_tx_eof_after_underflow_does_not_block_the_next_frame(sim_config, target):
    sim, core = make_eof(sim_config, target)
    T.push(core, body(10))
    H.run(core, 3000)
    H.cmd(core, T.TX_EOF)                                 # too late for that frame
    data = body(30, 5)
    send_r30(sim, core, data, 1)
    assert wait_idle(sim, core, 1, 2)[1].wire == T.PRE + data + T.fcs(data)
    H.run(core, 1)
    assert H.r31(core) & H.DATA_RDY


@pytest.mark.parametrize("target", H.TARGETS)
def test_tx_eof_flag_sets_when_tx_enable_clear_aborts_a_frame(sim_config, target):
    sim, core = make_eof(sim_config, target)
    T.push(core, body(20))
    H.run(core, 400)                                      # on the wire
    assert not H.r31(core) & H.DATA_RDY
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], T.AUTO_PRE | (0x40 << 16))
    assert sim.mii_rt.tx[1].frames[0].aborted
    assert H.r31(core) & H.DATA_RDY


@pytest.mark.parametrize("target", H.TARGETS)
def test_tx_eof_flag_stays_clear_when_tx_reset_aborts_a_frame(sim_config, target):
    sim, core = make_eof(sim_config, target)
    T.push(core, body(20))
    H.run(core, 400)
    H.cmd(core, T.TX_RESET)
    assert sim.mii_rt.tx[1].frames[0].aborted
    assert not H.r31(core) & H.DATA_RDY
    H.run(core, 3000)
    assert not H.r31(core) & H.DATA_RDY


# 6.4.11.2.4: "Any new data written in the transmit FIFO results in a new frame
# being composed".  Table 6-129 lets firmware load it once TX_EOF = 1.  The
# model applies the same after an underflow and a TX_ENABLE-clear abort.

def cut_frame(sim, core, cause, n=20):
    """Start an *n*-byte frame on TX1 and cut it by *cause* before its TX_EOF."""
    T.push(core, body(n))
    if cause == "underflow":
        H.run(core, 3000)
        assert sim.mii_rt.tx[1].frames[0].underflow
    else:
        H.run(core, 400)                                  # on the wire
        txcfg = H.read_word(sim, H.MII_RT_CFG + T.TXCFG[1])
        H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], txcfg & ~T.TX_ENABLE)
        assert sim.mii_rt.tx[1].frames[0].aborted
        assert T.fifo_bytes(sim, 1) == 0                  # leftovers dropped
        H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], txcfg)
    assert H.r31(core) & H.DATA_RDY


@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("cause", ["underflow", "disable"])
def test_frame_loaded_after_a_cut_frame_is_whole(sim_config, target, cause):
    sim, core = make_eof(sim_config, target)
    cut_frame(sim, core, cause)
    data = body(30, 5)
    send_r30(sim, core, data, 1)
    f = wait_idle(sim, core, 1, 2)[1]
    assert f.wire == T.PRE + data + T.fcs(data) and f.fcs_good


@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("cause", ["underflow", "disable"])
def test_late_eof_commands_after_a_cut_frame_send_nothing(sim_config, target, cause):
    sim, core = make_eof(sim_config, target)
    cut_frame(sim, core, cause)
    T.finish(core, T.CRC_HIGH | T.CRC_LOW | T.ERR_NIBBLE | T.TX_EOF)
    H.run(core, 3000)
    assert len(sim.mii_rt.tx[1].frames) == 1 and T.fifo_bytes(sim, 1) == 0
    assert H.r31(core) & H.DATA_RDY
    data = body(30, 5)
    send_r30(sim, core, data, 1)
    f = wait_idle(sim, core, 1, 2)[1]
    assert f.wire == T.PRE + data + T.fcs(data) and not f.error_nibble


@pytest.mark.parametrize("l2", [False, True])
def test_frame_queued_behind_a_disabled_one_is_kept(sim_config, l2):
    # Only the cut frame's bytes go, up to its TX_EOF, wherever they wait.
    sim, core = T.make_tx(sim_config, l2=l2)
    first, second = body(60), body(20, 5)
    if l2:
        for data in (first, second):
            T.l2_push(core, data)
            T.finish(core)
    else:
        T.push(core, first[:12])
        T.finish(core, T.TX_EOF)
        T.push(core, second[:8])
        T.finish(core, T.TX_EOF)
    H.run(core, 200)                                      # inside the first frame
    txcfg = H.read_word(sim, H.MII_RT_CFG + T.TXCFG[1])
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], txcfg & ~T.TX_ENABLE)
    assert sim.mii_rt.tx[1].frames[0].aborted
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], txcfg)
    f = wait_idle(sim, core, 1, 2)[1]
    if l2:
        assert f.wire == T.PRE + second + T.fcs(second)
    else:
        assert f.wire == T.PRE + second[:8]
    assert T.fifo_bytes(sim, 1) == 0


@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("cause", ["underflow", "disable"])
def test_cut_forwarded_frame_is_not_taken_up_again(sim_config, target, cause):
    sim, core = T.make_fwd(sim_config, target, 0, 1)
    sim.mii_rt.port(0).inject_frame(body(100))
    H.run(core, 600)
    txcfg = H.read_word(sim, H.MII_RT_CFG + T.TXCFG[1])
    if cause == "underflow":
        sim.mii_rt.tx[1].l1.clear()                        # starve the wire
        sim.mii_rt.tx[1].l1_bytes = 0
        H.run(core, 100)
        assert sim.mii_rt.tx[1].frames[0].underflow
    else:
        H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], txcfg & ~T.TX_ENABLE)
        H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], txcfg)
        assert sim.mii_rt.tx[1].frames[0].aborted
    H.run(core, 20000)                                     # the rest arrives
    assert len(sim.mii_rt.tx[1].frames) == 1 and not sim.mii_rt.tx[1].frame_in_progress()
    rx = sim.mii_rt.port(0).inject_frame(body(60, 4))
    f = wait_idle(sim, core, 1, 2)[1]
    assert f.wire == T.PRE + rx.data and f.fcs_good


def test_pru_frame_after_a_cut_forwarded_one_has_its_preamble(sim_config):
    # The forwarded preamble belonged to the cut frame; a later PRU frame on
    # the same port gets TX_AUTO_PREAMBLE's.
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1)
    sim.mii_rt.port(0).inject_frame(body(100))
    H.run(core, 600)
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], T.AUTO_SEQ)   # disable: cut
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], T.TX_ENABLE | T.AUTO_PRE)
    data = body(30, 5)
    send_r30(sim, core, data, 1)
    assert wait_idle(sim, core, 1, 2)[1].wire == T.PRE + data + T.fcs(data)


# RX_ENABLE and the direct connection: looked at on SOF, as the RX path does.

def set_rx_enable(sim, on):
    H.write_word(sim, H.MII_RT_CFG, H.CUT_PRE | 0x40 | (H.RX_ENABLE if on else 0))


@pytest.mark.parametrize("target", H.TARGETS)
def test_rx_disable_mid_frame_does_not_leave_the_connection_busy(sim_config, target):
    sim, core = T.make_fwd(sim_config, target, 0, 1)
    rx = sim.mii_rt.port(0).inject_frame(body(100))
    H.run(core, 600)
    set_rx_enable(sim, False)
    H.run(core, 20000)
    frames = sim.mii_rt.tx[1].frames
    assert [f.wire for f in frames] == [T.PRE + rx.data] and not frames[0].underflow
    assert not sim.mii_rt.tx[1].frame_in_progress()
    sim.mii_rt.port(0).inject_frame(body(60, 4))           # not seen: RX is off
    H.run(core, 20000)
    assert len(frames) == 1
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], T.TX_ENABLE)   # drops AUTO_SEQ


@pytest.mark.parametrize("target", H.TARGETS)
def test_rx_re_enable_mid_frame_sends_no_tail(sim_config, target):
    sim, core = T.make_fwd(sim_config, target, 0, 1)
    sim.mii_rt.port(0).inject_frame(body(100))
    H.run(core, 600)
    set_rx_enable(sim, False)
    sim.mii_rt.port(0).inject_frame(body(100, 3))          # SOF passes while off
    while len(sim.mii_rt.tx[1].frames) < 1:
        H.run(core, 50)
    H.run(core, 800)                                       # inside the second frame
    set_rx_enable(sim, True)
    H.run(core, 20000)
    assert len(sim.mii_rt.tx[1].frames) == 1
    assert not sim.mii_rt.tx[1].frame_in_progress()
    rx = sim.mii_rt.port(0).inject_frame(body(60, 4))
    assert wait_idle(sim, core, 1, 2)[1].wire == T.PRE + rx.data


def test_sof_with_rx_disabled_closes_a_frame_left_open_by_a_mux_change(sim_config):
    # TX has not started yet (long start delay), so no underflow closes the
    # truncated frame: the SOF that is not seen has to.
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1, delay=0x3F0,
                           auto_fwd_pre=False, auto_pre=True)
    sim.mii_rt.port(0).inject_frame(body(600))
    H.run(core, 250)
    H.write_word(sim, H.MII_RT_CFG, H.CUT_PRE | H.MUX_SEL)  # port 1, RX off
    unseen = sim.mii_rt.port(1).inject_frame(body(10, 3))
    H.run(core, 150)
    H.write_word(sim, H.MII_RT_CFG, H.RX_ENABLE | H.CUT_PRE | H.MUX_SEL)
    assert sim.mii_rt.tx[1].frames == []
    H.run(core, 400)                                        # past the unseen frame
    rx = sim.mii_rt.port(1).inject_frame(body(10, 4))
    frames = wait_idle(sim, core, 1, 2)
    assert 0 < len(frames[0].data) < 16 and not frames[0].underflow
    assert frames[1].wire == T.PRE + rx.data != T.PRE + unseen.data


# --------------------------------------------------------------------------
# Timing: IPG, start delay, link speed (Tables 14-11301, 14-11313)
# --------------------------------------------------------------------------

def test_ipg_core_clock_cycles_between_frames(sim_config):
    # TX_IPG counts core clock cycles (5 ns at 200 MHz) from TX_EN fall to rise.
    sim, core = T.make_tx(sim_config, ipg=0x100)          # 256 cycles = 1280 ns
    data = body(60)
    send_r30(sim, core, data, 1)
    send_r30(sim, core, data, 1)
    f1, f2 = wait_idle(sim, core, 1, 2)
    assert f2.start_ns - f1.end_ns >= 1280
    assert f2.start_ns - f1.end_ns < 1280 + 400           # not delayed by more than firmware pacing


def test_ipg_register_value_changes_the_gap(sim_config):
    gaps = []
    for ipg in (0x28, 0x200):
        sim, core = T.make_tx(sim_config, ipg=ipg)
        data = body(60)
        send_r30(sim, core, data, 1)
        # second frame is already queued while the first is on the wire
        T.push(core, data, sim=sim, port=1)
        T.finish(core)
        f1, f2 = wait_idle(sim, core, 1, 2)
        gaps.append(f2.start_ns - f1.end_ns)
    assert gaps[0] == 200                                 # 0x28 = 40 cycles * 5 ns
    assert gaps[1] == 0x200 * 5


def test_ipg_wire_clock_mode(sim_config):
    # TX_IPG_WIRE_CLK_EN = 1: (n + 1) TX interface clocks; MII 100M clock = 40 ns.
    sim, core = T.make_tx(sim_config, txcfg=T.TX_ENABLE | T.AUTO_PRE | T.IPG_WIRE, ipg=30)
    data = body(60)
    send_r30(sim, core, data, 1)
    T.push(core, data, sim=sim, port=1)
    T.finish(core)
    f1, f2 = wait_idle(sim, core, 1, 2)
    assert f2.start_ns - f1.end_ns == 31 * 40


@pytest.mark.parametrize("delay,expect", [(0x40, 320), (0x80, 640), (0x100, 1280)])
def test_tx_start_delay_from_rx_dv(sim_config, delay, expect):
    # Forwarded RX frame, preamble passed through: TX_EN rises TX_START_DELAY
    # core clocks (5 ns each) after RX_DV (default 40h = 320 ns, Table 14-11301).
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1, delay=delay)
    sim.mii_rt.port(0).inject_frame(body(60))
    f = wait_idle(sim, core, 1)[0]
    assert f.start_ns == expect


def test_tx_start_delay_gates_a_pru_frame_after_rx_dv(sim_config):
    # PRU-fed TX: the RX_DV -> TX_EN timer also holds the PRU's first byte.
    sim, core = T.make_tx(sim_config, delay=0x100)
    sim.mii_rt.port(0).inject_frame(body(60))
    H.run(core, 10)
    T.push(core, body(5))
    T.finish(core)
    f = wait_idle(sim, core, 1)[0]
    assert f.start_ns == 1280                             # RX_DV at 0 + 100h * 5 ns


def test_gigabit_byte_time_and_start_delay_unit(sim_config):
    # 1 Gbit/s: 8 ns per byte, TX_START_DELAY counts 4 ns units (ICSSG only).
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1, delay=0x40)
    sim.mii_rt.set_link_speed(0, 1000)
    sim.mii_rt.set_link_speed(1, 1000)
    sim.mii_rt.port(0).inject_frame(body(100))
    f = wait_idle(sim, core, 1)[0]
    assert f.speed == 1000
    assert f.start_ns == 0x40 * 4                         # 256 ns
    assert f.end_ns - f.start_ns == (8 + 100 + 4) * 8


def test_ten_megabit_byte_time(sim_config):
    sim, core = T.make_tx(sim_config)
    sim.mii_rt.set_link_speed(1, 10)
    data = body(60)
    send_r30(sim, core, data, 1)
    f = wait_idle(sim, core, 1, limit=20_000_000)[0]
    assert f.end_ns - f.start_ns == (8 + 60 + 4) * 800


# --------------------------------------------------------------------------
# TX multiplexer (6.4.11.2.6.3.2) and its documented limit
# --------------------------------------------------------------------------

def test_tx_mux_select_routes_a_pru_to_either_port(sim_config):
    # TX_MUX_SEL: any PRU can feed any TX port.  PRU0 -> TX0 (TXCFG0 mux 0).
    sim, core = T.make_tx(sim_config, pru=0)
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], 0)                    # TX1 disabled
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[0], T.TX_ENABLE | T.AUTO_PRE | (0x40 << 16))
    data = body(40)
    T.push(core, data, sim=sim, port=0)
    T.wait_while(core, lambda: T.fifo_bytes(sim, 0) > 34)
    T.finish(core)
    H.run(core, 20000)
    assert sim.mii_rt.tx[1].frames == []
    assert sim.mii_rt.tx[0].frames[0].wire == T.PRE + data + T.fcs(data)


def test_dynamic_tx_mux_switch_mid_packet_is_a_clear_error(sim_config):
    sim, core = T.make_tx(sim_config)
    T.push(core, body(20))
    H.run(core, 300)                                      # frame is on the wire
    with pytest.raises(T.MiiRtUnsupportedError) as exc:
        H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1],
                     T.TX_ENABLE | T.AUTO_PRE | T.MUX_SEL | (0x40 << 16))
    msg = str(exc.value)
    assert "TX_MUX_SEL" in msg and "mid-packet" in msg and "6.4.11.2.6.3.2" in msg


def test_mux_switch_while_idle_is_fine(sim_config):
    sim, core = T.make_tx(sim_config)
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1],
                 T.TX_ENABLE | T.AUTO_PRE | T.MUX_SEL | (0x40 << 16))
    assert H.read_word(sim, H.MII_RT_CFG + T.TXCFG[1]) & T.MUX_SEL


def test_mux_switch_during_forwarded_frame_is_a_clear_error(sim_config):
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1)
    sim.mii_rt.port(0).inject_frame(body(200))
    H.run(core, 400)                                      # RX frame in progress
    with pytest.raises(T.MiiRtUnsupportedError, match="mid-packet"):
        H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1],
                     T.TX_ENABLE | T.AUTO_SEQ | T.MUX_SEL | (0x40 << 16))


# --------------------------------------------------------------------------
# Direct connection RX L1 -> TX L1 (6.4.11.2.4.1.2)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("rx_port,tx_port", T.FWD_CONFIGS)
@pytest.mark.parametrize("n", [60, 64, 100, 1514])
def test_auto_forward_all_four_legal_configurations(sim_config, target, rx_port, tx_port, n):
    sim, core = T.make_fwd(sim_config, target, rx_port, tx_port)
    rx = sim.mii_rt.port(rx_port).inject_frame(body(n - 4, 3))
    f = wait_idle(sim, core, tx_port)[0]
    assert len(sim.mii_rt.tx[tx_port].frames) == 1
    assert f.wire == rx.wire                              # RX_AUTO_FWD_PRE: preamble passed through
    assert f.source == "auto" and f.fcs_good
    assert f.start_ns - rx.start_ns == 320                # default TX_START_DELAY 40h
    other = 1 - tx_port
    assert sim.mii_rt.tx[other].frames == []
    assert sim.intc.raised.count(T.UNDERFLOW[tx_port]) == 0


@pytest.mark.parametrize("rx_port,tx_port", T.FWD_CONFIGS)
def test_auto_forward_follows_only_the_selected_rx_port(sim_config, rx_port, tx_port):
    # Traffic on the other RX port must not leak into the direct connection
    # (the RX multiplexer RXCFG.RX_MUX_SEL picks the source, 6.4.11.2.6.3.1).
    sim, core = T.make_fwd(sim_config, "am243x", rx_port, tx_port)
    mine = sim.mii_rt.port(rx_port).inject_frame(body(60, 1))
    other = sim.mii_rt.port(1 - rx_port).inject_frame(body(80, 2))
    wait_idle(sim, core, tx_port)
    # the other port's events are delivered too (as when the other PRU runs)
    sim.mii_rt.port(1 - rx_port).advance_to(Fraction(1_000_000),
                                            sim.mii_rt.rx[1 - rx_port])
    H.run(core, 20000)
    frames = sim.mii_rt.tx[tx_port].frames
    assert [f.wire for f in frames] == [mine.wire]
    assert other.wire not in [f.wire for f in frames]


def test_auto_forward_without_auto_fwd_pre_generates_the_preamble(sim_config):
    # Table 6-147: RX_AUTO_FWD_PRE = 0, TX_AUTO_PREAMBLE = 1: TX FIFO inserts a
    # fresh preamble, the received one (here 5 bytes) is not forwarded.
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1, auto_fwd_pre=False, auto_pre=True)
    rx = sim.mii_rt.port(0).inject_frame(body(60), preamble=5)
    f = wait_idle(sim, core, 1)[0]
    assert rx.wire[:6] == bytes([0x55] * 5 + [0xD5])
    assert f.wire == T.PRE + rx.data
    assert f.start_ns > 320                               # preamble is loaded with the first data byte


def test_auto_forward_without_any_preamble_source_sends_none(sim_config):
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1, auto_fwd_pre=False, auto_pre=False)
    rx = sim.mii_rt.port(0).inject_frame(body(60))
    f = wait_idle(sim, core, 1)[0]
    assert f.wire == rx.data and f.preamble_len == 0


def test_auto_forward_passes_a_bad_fcs_unchanged(sim_config):
    # Direct mode moves RX bytes only: no CRC is generated or checked.
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1)
    rx = sim.mii_rt.port(0).inject_frame(body(60), fcs="bad")
    f = wait_idle(sim, core, 1)[0]
    assert f.wire == rx.wire and not f.fcs_good


def test_auto_forward_back_to_back_frames_respect_ipg(sim_config):
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1)
    a = sim.mii_rt.port(0).inject_frame(body(64, 1))
    b = sim.mii_rt.port(0).inject_frame(body(64, 2))      # 12-byte (960 ns) IFG
    H.run(core, 20000)
    frames = sim.mii_rt.tx[1].frames
    assert [x.wire for x in frames] == [a.wire, b.wire]
    assert frames[1].start_ns - frames[0].end_ns >= 200   # default TX_IPG 28h cycles


def test_auto_forward_underflows_when_rx_is_slower_than_tx(sim_config):
    # RX at 10 Mbit/s (800 ns per byte) forwarded to a 100 Mbit/s TX port (80 ns
    # per byte): the TX L1 FIFO runs dry mid-frame -> PORT1_TX_UNDERFLOW (51).
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1)
    sim.mii_rt.set_link_speed(0, 10)
    sim.mii_rt.port(0).inject_frame(body(60))
    H.run(core, 8000)
    f = sim.mii_rt.tx[1].frames[0]
    assert f.underflow and len(f.wire) < 8 + 60 + 4
    assert 51 in sim.intc.raised


def test_auto_forward_same_speed_never_underflows_at_minimum_start(sim_config):
    # Start can be no earlier than the first byte (200 ns after RX_DV with the
    # 120 ns sync delay), so even a tiny TX_START_DELAY keeps pace at equal speed.
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1, delay=0x01)
    rx = sim.mii_rt.port(0).inject_frame(body(60))
    f = wait_idle(sim, core, 1)[0]
    assert f.wire == rx.wire and not f.underflow and f.start_ns == 200


def test_auto_forward_data_is_available_120ns_after_it_arrives(sim_config):
    # With the smallest TX_START_DELAY the port starts as soon as the first
    # forwarded byte is available: its arrival plus the 120 ns synchroniser delay.
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1, delay=0x01)
    rx = sim.mii_rt.port(0).inject_frame(body(60))
    f = wait_idle(sim, core, 1)[0]
    assert f.start_ns - rx.start_ns == 80 + 120


def test_sigma_delta_enable_is_ignored_while_mii_rx_owns_r30(sim_config):
    # R30[31:16] is the TX mask in MII_G_RT mode (GPCFG 2h): bit 25 must not
    # switch the sigma-delta filter on. Without MII it still does.
    sim, core = T.make_tx(sim_config)
    sd = core.io_port.sd_filter
    assert core.io_port.mii_rx.enabled
    core.io_port.write_r30(1 << 25)
    assert not sd.sd_en
    sim.gpcfg_write("pru0", 0)
    assert not core.io_port.mii_rx.enabled
    core.io_port.write_r30(1 << 25)
    assert sd.sd_en


def test_auto_forward_max_delay_overflows_the_tx_fifo(sim_config):
    # TX_START_DELAY: "It is possible to overflow the TX FIFO with the max
    # delay setting when auto forwarding" -> overflow event, TX_RESET recovers.
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1, delay=0x3F0)
    sim.mii_rt.port(0).inject_frame(body(200))
    H.run(core, 8000)                                     # 40 us: ~500 bytes arrived
    assert 52 in sim.intc.raised                          # PORT1_TX_OVERFLOW
    H.cmd(core, T.TX_RESET)
    assert T.fifo_bytes(sim, 1) == 0


def test_auto_forward_rx_err_truncates_the_forwarded_frame(sim_config):
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1)
    rx = sim.mii_rt.port(0).inject_frame(body(100), rx_err_at=40)
    f = wait_idle(sim, core, 1)[0]
    assert f.rx_err and f.wire == rx.wire[:8 + 40] and not f.fcs_good


def test_direct_mode_ignores_pru_pushes_and_commands(sim_config):
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1)
    T.set_r30(core, 0xFFFF1234)
    H.cmd(core, T.PUSH16 | T.TX_EOF | T.CRC_HIGH | T.CRC_LOW)
    H.run(core, 1000)
    assert sim.mii_rt.tx[1].frames == [] and T.fifo_bytes(sim, 1) == 0


def test_direct_mode_still_honours_tx_reset(sim_config):
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1, delay=0x3F0)
    sim.mii_rt.port(0).inject_frame(body(100))
    H.run(core, 1000)
    assert T.fifo_bytes(sim, 1) > 0
    H.cmd(core, T.TX_RESET)
    assert T.fifo_bytes(sim, 1) == 0


def test_direct_mode_pru_snoops_the_same_frame_on_r31(sim_config):
    # "The PRU core can read the passing through frame by polling R31."
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1)
    rx = sim.mii_rt.port(0).inject_frame(body(60))
    seen, flags = H.collect_r31(core)
    assert seen == rx.data
    f = wait_idle(sim, core, 1)[0]
    assert f.wire == rx.wire


def test_tx_error_events_use_the_intc_event_interface(sim_config):
    sim, core = T.make_tx(sim_config)
    assert sim.mii_rt.intc is sim.intc
    T.push(core, body(5))
    H.run(core, 2000)
    assert sim.intc.raised == [51]


# --------------------------------------------------------------------------
# Unsupported features are reported, not silently ignored
# --------------------------------------------------------------------------

@pytest.mark.parametrize("ctrl", [1, 2, 3, 1 << 2, 1 << 4, 1 << 7])
def test_tx_l2_tag_vlan_preemption_controls_are_reported(sim_config, ctrl):
    sim, core = T.make_tx(sim_config, l2=True)
    core.accelerators[40].xout(18, ctrl.to_bytes(4, "little"), 0)
    assert any("R18" in d for d in sim.mii_rt.diagnostics)
    sim.set_strict_unsupported_xfr(True)
    with pytest.raises(RuntimeError, match="R18"):
        core.accelerators[40].xout(18, ctrl.to_bytes(4, "little"), 0)


def test_tx_en_mode_and_esc_err_are_reported(sim_config):
    sim, core = T.make_tx(sim_config)
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], T.TX_ENABLE | T.EN_MODE | (0x40 << 16))
    assert any("TX_EN_MODE" in d for d in sim.mii_rt.diagnostics)
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], T.TX_ENABLE | T.ESC_ERR | (0x40 << 16))
    assert any("ESC" in d for d in sim.mii_rt.diagnostics)


def test_core_reset_clears_tx_state(sim_config):
    sim, core = T.make_tx(sim_config, txcfg=T.AUTO_PRE)
    T.push(core, body(10))
    assert T.fifo_bytes(sim, 1) > 0
    core.reset()
    assert sim.mii_rt.tx[1].l1_bytes == 0 and sim.mii_rt.tx[1].frames == []


# --------------------------------------------------------------------------
# End to end: a forwarder firmware (port 0 RX -> PRU -> port 1 TX)
# --------------------------------------------------------------------------

FORWARDER = """
    ldi32 r20, 0x02020000            ; TX_PUSH16 | RX_POP16
    ldi32 r21, 0x01010000            ; TX_PUSH8  | RX_POP8
    ldi32 r22, 0x20700000            ; TX_EOF | RX_EOF_CLR | RX_SFD_CLR | RX_SOF_CLR
    ldi   r30.w2, 0xFFFF             ; TX mask: all R30 data
poll:
    mov   r1, r31
    qbbs  w16, r1, 18                ; WORD_RDY
    qbbs  w8, r1, 17                 ; BYTE_RDY
    qbbs  done, r1, 20               ; RX_EOF and FIFO drained
    qba   poll
w16:
    mov   r30.w0, r1.w0
    mov   r31, r20
    nop
    nop
    qba   poll
w8:
    mov   r30.w0, r1.w0
    mov   r31, r21
    nop
    nop
    qba   poll
done:
    mov   r31, r22
fin:
    qba   fin
"""


@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("n", [64, 65, 128, 513])
def test_forwarder_firmware_port0_to_port1(sim_config, target, n):
    # PRU0 receives on port 0 (R31) and transmits on port 1 (R30/R31 push):
    # the frame leaves port 1 byte-identical, with a fresh preamble and the
    # received FCS (no CRC command: the FCS is part of the forwarded data).
    sim, core = T.make_tx(sim_config, target, pru=0, rxcfg=H.RX_ENABLE | H.CUT_PRE)
    rx = sim.mii_rt.port(0).inject_frame(body(n - 4, 5))
    assert core.load_asm(FORWARDER) == []
    core.pc = 0
    wait_idle(sim, core, 1)
    f = sim.mii_rt.tx[1].frames[0]
    assert f.wire == T.PRE + rx.data
    assert f.fcs_good and not f.underflow
    assert sim.intc.raised.count(51) == 0 and sim.intc.raised.count(52) == 0


def test_forwarder_firmware_pru1_to_port0(sim_config):
    # PRU1: RX_MUX_SEL = 1 (port 1), TX_MUX_SEL0 = 1 (default): port 1 -> port 0.
    sim, core = T.make_tx(sim_config, "am261x", pru=1, rxcfg=H.RX_ENABLE | H.CUT_PRE | H.MUX_SEL)
    rx = sim.mii_rt.port(1).inject_frame(body(80, 2))
    assert core.load_asm(FORWARDER) == []
    core.pc = 0
    wait_idle(sim, core, 0)
    f = sim.mii_rt.tx[0].frames[0]
    assert f.wire == T.PRE + rx.data and f.fcs_good


# --------------------------------------------------------------------------
# Per-core time, step-back and RX_MUX_SEL changes on the transmit side
# --------------------------------------------------------------------------

def start_pru1(sim):
    """PRU1 spinning in MII mode on the same simulator."""
    core = sim.cores["pru1"]
    assert core.load_asm(H.SPIN) == []
    core.reset()
    sim.gpcfg_write("pru1", H.GPCFG_MII)
    return core


@pytest.mark.parametrize("target", H.TARGETS)
def test_tx_wire_runs_on_the_time_of_the_pru_that_feeds_it(sim_config, target):
    # PRU1 far ahead must not run PRU0's wire dry before PRU0 gets there.
    sim, core = T.make_tx(sim_config, target)
    pru1 = start_pru1(sim)
    T.push(core, body(20))
    H.run(pru1, 20000)
    assert sim.mii_rt.tx[1].frames == [] and sim.intc.raised == []
    send_r30(sim, core, body(10, 2), 1)
    data = body(20) + body(10, 2)
    assert wait_idle(sim, core, 1)[0].wire == T.PRE + data + T.fcs(data)


def test_frame_of_a_halted_pru_leaves_while_the_other_one_runs(sim_config):
    sim, core = T.make_tx(sim_config)
    pru1 = start_pru1(sim)
    data = body(20)
    send_r30(sim, core, data, 1)
    core.halted = True
    frames = wait_idle(sim, pru1, 1)
    assert frames[0].wire == T.PRE + data + T.fcs(data)


@pytest.mark.parametrize("rx_port,tx_port", T.FWD_CONFIGS)
def test_step_back_transmits_the_same_forwarded_frame(sim_config, monkeypatch,
                                                      rx_port, tx_port):
    from ui import server
    sim, core = T.make_fwd(sim_config, "am243x", rx_port, tx_port)
    monkeypatch.setattr(server, "sim", sim)
    rx = sim.mii_rt.port(rx_port).inject_frame(body(60))
    H.run(core, 600)                                  # forwarding in progress
    snap = server._snapshot(f"pru{rx_port}")
    first = wait_idle(sim, core, tx_port)[0]
    server._restore(f"pru{rx_port}", snap)
    assert sim.mii_rt.tx[tx_port].frames == []
    again = wait_idle(sim, core, tx_port)[0]
    assert again.wire == first.wire == T.PRE + rx.data
    assert again.byte_ns_list == first.byte_ns_list
    assert sim.mii_rt.tx[tx_port].underflow_events == 0


def test_forwarded_frame_is_not_joined_across_an_rx_mux_change(sim_config):
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1,
                           auto_fwd_pre=False, auto_pre=True)
    sim.mii_rt.port(0).inject_frame(b"\x02" * 60)
    sim.mii_rt.port(1).inject_frame(b"\x03" * 60)      # overlaps port 0
    H.run(core, 600)
    H.write_word(sim, H.MII_RT_CFG, H.RX_ENABLE | H.CUT_PRE | H.MUX_SEL)
    H.run(core, 20000)
    frames = sim.mii_rt.tx[1].frames
    assert len(frames) == 1
    assert 0x03 not in frames[0].data and not frames[0].fcs_good
    assert 0 < len(frames[0].data) < 64
    # The connection was closed with that frame: the next one starts clean.
    rx = sim.mii_rt.port(1).inject_frame(body(60, 4))
    assert wait_idle(sim, core, 1, 2)[1].wire == T.PRE + rx.data


def test_core_reset_does_not_replay_a_passed_frame_into_the_connection(sim_config):
    sim, core = T.make_fwd(sim_config, "am243x", 0, 1)
    pru1 = start_pru1(sim)
    sim.mii_rt.port(0).inject_frame(body(60))
    H.run(pru1, 20000)                       # the frame passes while PRU0 lags
    core.reset()
    H.run(core, 20000)
    assert sim.mii_rt.tx[1].frames == []
