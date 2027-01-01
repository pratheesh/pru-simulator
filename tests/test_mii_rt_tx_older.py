"""MII_RT transmit path of the older PRU-ICSS (tx_profile="am335x").

Each property is checked for both profiles: the older one against SPRUH73Q
(AM335x TRM) and the TI Ethernet firmware sources, the default one against the
behaviour of the newer parts, so a test fails when the wrong profile is in
use.  Evidence, line references and open questions: docs/mii_rt_tx_older_pru_icss.md.
Expected values are typed from those sources and IEEE 802.3, not read from the model.
"""

import pytest

from simulator import Simulator
from tests.mii_rt_tx_helpers import *   # noqa: F401,F403
from tests import mii_rt_tx_helpers as T
from tests import mii_rt_helpers as H

OLD, NEW = "am335x", "default"
PORT_OF = {0: 1, 1: 0}          # PRU -> TX port (default TX_MUX_SEL)
# TX L1 capacity: SPRUH73Q 4.4.6.2.4 (64 B) / SPRUIM2J 6.4.11.2.4 (40 B incl. preamble)
CAPACITY = {OLD: 64, NEW: 40}


def body(n, seed=1):
    return bytes(((i * 7 + seed * 13) & 0xFF) for i in range(n))


def make(sim_config, profile, pru=0, txcfg=T.TX_ENABLE | T.AUTO_PRE, target="am261x"):
    cfg = sim_config(target=target, pru_clock_mhz=200)
    sim = Simulator(cfg, mii_tx_profile=profile)
    core = sim.cores[f"pru{pru}"]
    assert core.load_asm(H.SPIN) == []
    core.reset()
    sim.gpcfg_write(f"pru{pru}", H.GPCFG_MII)
    H.write_word(sim, H.MII_RT_CFG + 4 * pru, H.RX_ENABLE | H.CUT_PRE)
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[PORT_OF[pru]],
                 txcfg | (0x40 << 16) | (T.MUX_SEL if pru == 1 else 0))
    return sim, core


def run_until_frames(sim, core, port, n=1, limit=400_000):
    start = core.counters.cycles
    while len(sim.mii_rt.tx[port].frames) < n:
        H.run(core, 50)
        assert core.counters.cycles - start < limit, "TX did not finish"
    return sim.mii_rt.tx[port].frames


def test_unknown_profile_is_rejected():
    from mii_rt import MiiRt
    with pytest.raises(ValueError):
        MiiRt("icssm", tx_profile="am999")


@pytest.mark.parametrize("profile", [OLD, NEW])
def test_tx_fifo_capacity_and_overflow(sim_config, profile):
    # Port disabled so nothing drains.  The preamble takes 8 bytes of the FIFO
    # (SPRUH73Q l.15514), so capacity-8 payload bytes fit and one more overflows.
    sim, core = make(sim_config, profile, txcfg=T.AUTO_PRE)
    port = PORT_OF[0]
    fit = CAPACITY[profile] - 8
    T.push(core, body(fit))
    assert sim.intc.raised == []
    T.push(core, body(1))
    assert sim.intc.raised == [T.OVERFLOW[port]]
    assert sim.mii_rt.tx[port].l1_bytes == CAPACITY[profile]


def test_older_overflow_recovers_with_tx_reset(sim_config):
    # SPRUH73Q l.15213, l.15366: overflow needs TX_RESET; afterwards a frame goes out.
    sim, core = make(sim_config, OLD, txcfg=T.AUTO_PRE)
    port = PORT_OF[0]
    T.push(core, body(58))
    assert sim.intc.raised == [T.OVERFLOW[port]]
    H.cmd(core, T.TX_RESET)
    assert sim.mii_rt.tx[port].l1_bytes == 0
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[port], T.TX_ENABLE | T.AUTO_PRE | (0x40 << 16))
    data = body(40, 5)
    T.push(core, data)
    T.finish(core)
    f = run_until_frames(sim, core, port)[0]
    assert f.wire == T.PRE + data + T.fcs(data) and not f.underflow


@pytest.mark.parametrize("profile,nibbles", [(OLD, 0), (NEW, 2 * 28)])
def test_fill_level_register_exists_only_on_newer_parts(sim_config, profile, nibbles):
    # SPRUH73Q Table 4-248 has no register at 68h/6Ch and l.15227: "cannot be
    # accessed by PRU firmware".  Newer parts count nibbles of 8 + 20 bytes.
    sim, core = make(sim_config, profile, txcfg=T.AUTO_PRE)
    T.push(core, body(20))
    level = H.read_word(sim, H.MII_RT_CFG + T.TX_FIFO_LEVEL[PORT_OF[0]])
    assert level == nibbles


@pytest.mark.parametrize("profile,kept", [(OLD, 0x03), (NEW, 0x1C03)])
def test_txcfg_reserved_bits(sim_config, profile, kept):
    # SPRUH73Q Table 4-251: bits 10-15 reserved on the older part; newer parts
    # have ESC_ERR [10], 32_MODE_EN [11], IPG_WIRE_CLK_EN [12].
    sim, core = make(sim_config, profile, txcfg=0)
    reg = H.MII_RT_CFG + T.TXCFG[PORT_OF[0]]
    H.write_word(sim, reg, 0x1C03 | (0x40 << 16))
    assert H.read_word(sim, reg) & 0xFFFF == kept


@pytest.mark.parametrize("profile,sent", [(OLD, True), (NEW, False)])
def test_no_icss_g_cfg_gate_on_older_part(sim_config, profile, sent):
    # The older part has no ICSS_G_CFG (SPRUH73Q Table 4-248 and the manual
    # text): TX L1 is always on.  With TX_L1_EN cleared a newer part drops data.
    sim, core = make(sim_config, profile)
    H.write_word(sim, H.G_CFG, 0)
    data = body(30)
    T.push(core, data)
    T.finish(core)
    H.run(core, 6000)
    frames = sim.mii_rt.tx[PORT_OF[0]].frames
    assert bool(frames) is sent
    if sent:
        assert frames[0].wire == T.PRE + data + T.fcs(data)


@pytest.mark.parametrize("profile,l1,l2", [(OLD, 60, 0), (NEW, 40, 20)])
def test_tx_l2_stage_exists_only_on_newer_parts(sim_config, profile, l1, l2):
    # SPRUH73Q l.14444-14451 lists an RX L2 but no TX L2.  With the newer-part
    # bit TX_L2_EN set, 8 + 52 bytes on a disabled port fill the 40 B L1 and
    # put 20 B in L2; the older part keeps all 60 B in its one FIFO.
    sim, core = make(sim_config, profile, txcfg=T.AUTO_PRE)
    H.write_word(sim, H.G_CFG, 3)
    T.push(core, body(52))
    tx = sim.mii_rt.tx[PORT_OF[0]]
    assert (tx.l1_bytes, tx.l2_bytes) == (l1, l2)
    assert sim.intc.raised == []


@pytest.mark.parametrize("profile", [OLD, NEW])
def test_total_buffering_with_tx_l2_enabled(sim_config, profile):
    # 8 + 62 = 70 bytes: more than the older 64 B FIFO, less than 40 B L1 +
    # 64 B L2 of a newer part.
    sim, core = make(sim_config, profile, txcfg=T.AUTO_PRE)
    H.write_word(sim, H.G_CFG, 3)
    T.push(core, body(52))
    T.push(core, body(10))
    assert (sim.intc.raised != []) == (profile == OLD)


@pytest.mark.parametrize("profile", [OLD, NEW])
def test_frame_without_eof_marker(sim_config, profile):
    # Older firmware sends no TX_EOF and lets the FIFO run empty
    # (emac_MII_Xmt.asm l.976-977): the frame ends there, no underflow abort.
    # A newer part aborts it as an underflow and raises PORT1_TX_UNDERFLOW (51).
    sim, core = make(sim_config, profile)
    port = PORT_OF[0]
    data = body(30, 2)
    T.push(core, data)                                # 8 + 30 bytes, no CRC, no EOF
    H.run(core, 6000)
    f = sim.mii_rt.tx[port].frames[0]
    assert f.wire == T.PRE + data
    if profile == OLD:
        assert f.ended_empty and not f.underflow
        assert sim.intc.raised == []
    else:
        assert f.underflow and not f.ended_empty
        assert sim.intc.raised == [T.UNDERFLOW[port]]


@pytest.mark.parametrize("profile", [OLD, NEW])
def test_older_crc_by_two_commands_without_eof(sim_config, profile):
    # Older firmware pushes CRC high word, then low word (emac_MII_Xmt.h
    # l.258-263), no TX_EOF.  On the older part the wire frame is complete and
    # valid; a newer part would call the end an underflow.
    sim, core = make(sim_config, profile)
    data = body(28, 4)
    T.push(core, data)
    H.cmd(core, T.CRC_HIGH)
    H.run(core, 4)
    H.cmd(core, T.CRC_LOW)
    H.run(core, 6000)
    f = sim.mii_rt.tx[PORT_OF[0]].frames[0]
    assert f.wire == T.PRE + data + T.fcs(data)
    assert f.fcs_good
    assert f.ended_empty == (profile == OLD)
    assert f.underflow == (profile == NEW)


@pytest.mark.parametrize("profile", [OLD, NEW])
def test_tx_eof_marker_still_ends_the_frame(sim_config, profile):
    # SPRUH73Q l.24418, l.15368: a TX_EOF marker ends a frame on every part.
    sim, core = make(sim_config, profile)
    data = body(28, 3)
    T.push(core, data)
    T.finish(core)
    f = run_until_frames(sim, core, PORT_OF[0])[0]
    assert f.wire == T.PRE + data + T.fcs(data)
    assert not f.underflow and not f.ended_empty
    assert sim.intc.raised == []


def test_older_data_after_an_empty_end_starts_a_new_frame(sim_config):
    # After the FIFO ran empty (frame closed) later data is a new frame, not a
    # continuation (SPRUH73Q l.15213: "Any new data written ... results in a
    # new frame").
    sim, core = make(sim_config, OLD, txcfg=T.TX_ENABLE)
    port = PORT_OF[0]
    first = T.PRE + body(12, 1)
    T.push(core, first)
    H.run(core, 3000)
    assert sim.mii_rt.tx[port].frames[0].wire == first
    second = T.PRE + body(12, 2)
    T.push(core, second)
    H.run(core, 3000)
    frames = sim.mii_rt.tx[port].frames
    assert len(frames) == 2 and frames[1].wire == second


# --------------------------------------------------------------------------
# The ICSSG measurements (39-byte TX L1, underflow event of a TX_RESET that cuts a
# frame) must not leak into the older profile, also when the target is an ICSSG part.
# --------------------------------------------------------------------------

def test_older_profile_keeps_64_bytes_on_an_icssg_target(sim_config):
    sim, core = make(sim_config, OLD, txcfg=T.AUTO_PRE, target="am243x")
    T.push(core, body(56))
    assert sim.intc.raised == [] and sim.mii_rt.tx[PORT_OF[0]].l1_bytes == 64
    T.push(core, body(1))
    assert sim.intc.raised == [T.OVERFLOW[PORT_OF[0]]]


@pytest.mark.parametrize("profile,events", [(OLD, []), (NEW, [T.UNDERFLOW[PORT_OF[0]]])])
def test_tx_reset_on_a_live_frame_on_an_icssg_target(sim_config, profile, events):
    sim, core = make(sim_config, profile, txcfg=T.AUTO_PRE, target="am243x")
    port = PORT_OF[0]
    T.push(core, body(30))
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[port], T.TX_ENABLE | T.AUTO_PRE | (0x40 << 16))
    H.run(core, 280)
    tx = sim.mii_rt.tx[port]
    assert tx.cur is not None and tx.l1_bytes > 0 and sim.intc.raised == []
    H.cmd(core, T.TX_RESET)
    H.run(core, 100)
    assert sim.intc.raised == events
    assert tx.frames[0].aborted
