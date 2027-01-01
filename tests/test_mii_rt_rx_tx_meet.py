"""Where the MII_RT receive rules and the transmit path meet.

1. Direct forward (RX L1 -> TX L1, PRE_TX_AUTO_SEQUENCE) while the receiver has
   RX L2 on, with ICSS_G_CFG bit 2 RX_L2_G_EN at 0 and at 1 (RX L2 backpressure,
   SPRUIM2J 6.4.11.2.3.7; measured behaviour in docs/mii_rt_rx_families.md rows
   4 and 5).  The forwarded frames are read back from the TX wire capture.
2. The two profile settings: ``rx_profile`` (receive, "am335x" / "am437x") and
   ``tx_profile`` (transmit, "am335x"), used together and apart.

Expected values are typed from the tables cited in the docs and from IEEE 802.3,
not read back from the model.
"""

import zlib

import pytest

from simulator import Simulator
from tests import mii_rt_helpers as H
from tests import mii_rt_tx_helpers as T

RX_AUTO_FWD_PRE = 0x40
TARGETS = ["am243x", "am261x"]


def body(n, seed=1):
    return bytes(((i * 7 + seed * 13) & 0xFF) for i in range(n))


def set_g_en(sim, on):
    """ICSS_G_CFG bit 2 RX_L2_G_EN, as firmware writes it (other bits kept)."""
    word = H.read_word(sim, H.G_CFG)
    H.write_word(sim, H.G_CFG, word | 4 if on else word & ~4)


def make_l2_fwd(sim_config, target, g_en):
    """PRU0 receives on RX0 with RX L2 on and forwards RX0 -> TX1 (direct)."""
    sim, core = T.make_fwd(sim_config, target, 0, 1, rxcfg_extra=H.L2_EN)
    set_g_en(sim, g_en)
    return sim, core


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("g_en", [0, 1])
def test_direct_forward_carries_every_frame_whatever_the_rx_l2_hold_does(
        sim_config, target, g_en):
    sim, core = make_l2_fwd(sim_config, target, g_en)
    p = sim.mii_rt.port(0)
    first = p.inject_frame(body(76, 1))
    second = p.inject_frame(body(28, 2))
    H.run_until(core, lambda: H.r31(core) & H.RX_EOF)
    H.run(core, 20000)                                  # both frames are past on the wire
    frames = sim.mii_rt.tx[1].frames
    # The direct connection reads the wire (RX L1 side), not RX L2: both frames
    # are forwarded whole, in order, with the preamble passed through, and
    # neither TX FIFO event is raised.
    assert [f.wire for f in frames] == [first.wire, second.wire]
    assert all(f.source == "auto" and f.fcs_good for f in frames)
    assert sim.intc.raised.count(T.UNDERFLOW[1]) == 0
    assert sim.intc.raised.count(T.OVERFLOW[1]) == 0
    assert sim.mii_rt.tx[0].frames == []


@pytest.mark.parametrize("target", TARGETS)
def test_direct_forward_with_g_en_0_receiver_takes_both_frames_into_l2(sim_config, target):
    # RX_L2_G_EN = 0 (reset value): no RX L2 hold (MEASURED, see the rx_families
    # note), so the second frame follows the first into L2 while the same two
    # frames leave on the TX wire.
    sim, core = make_l2_fwd(sim_config, target, 0)
    p = sim.mii_rt.port(0)
    p.inject_frame(body(76, 1))
    p.inject_frame(body(28, 2))
    H.run_until(core, lambda: H.r31(core) & H.RX_EOF)
    H.run(core, 20000)
    assert H.bank_image(core, 0)[2] == 48               # 80 + 32 bytes, pointer mod 64
    assert len(sim.mii_rt.tx[1].frames) == 2


@pytest.mark.parametrize("target", TARGETS)
def test_direct_forward_with_g_en_1_l2_holds_the_second_frame_but_tx_sends_it(
        sim_config, target):
    # RX_L2_G_EN = 1: RX L2 holds after the first EOF until RX_L2_DONE; the second
    # frame is not written to L2 meanwhile, yet it goes out on the TX wire
    # (direct connection), and after RX_L2_DONE it is not forwarded a second time.
    sim, core = make_l2_fwd(sim_config, target, 1)
    p = sim.mii_rt.port(0)
    first = p.inject_frame(body(76, 1))
    second = p.inject_frame(body(28, 2))
    H.run_until(core, lambda: H.r31(core) & H.RX_EOF)
    H.run(core, 20000)
    assert H.bank_image(core, 0)[2] == 80 % 64          # pointer has not moved since EOF
    assert [f.wire for f in sim.mii_rt.tx[1].frames] == [first.wire, second.wire]
    H.cmd_settled(core, H.SOF_CLR | H.SFD_CLR | H.EOF_CLR)
    sim.mii_rt.rx[0].l2_done()
    H.run(core, 20000)
    want = body(28, 2) + zlib.crc32(body(28, 2)).to_bytes(4, "little")
    b0, _, ptr = H.bank_image(core, 0)
    assert ptr == len(want) and b0[:len(want)] == want   # the held frame flowed into L2
    assert [f.wire for f in sim.mii_rt.tx[1].frames] == [first.wire, second.wire]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("g_en", [0, 1])
def test_direct_forward_follows_rx_enable_at_sof_with_rx_l2_on(sim_config, target, g_en):
    # The receive rule "RX_ENABLE is looked at at SOF only" and the forward agree:
    # a frame that starts with RX_ENABLE = 0 is neither received nor forwarded,
    # the next one (RX_ENABLE = 1) is both.
    sim, core = make_l2_fwd(sim_config, target, g_en)
    cfg = H.read_word(sim, H.MII_RT_CFG)
    H.write_word(sim, H.MII_RT_CFG, cfg & ~H.RX_ENABLE)
    p = sim.mii_rt.port(0)
    p.inject_frame(body(60, 1))
    H.run(core, 12000)
    assert sim.mii_rt.tx[1].frames == []
    H.write_word(sim, H.MII_RT_CFG, cfg)
    seen = p.inject_frame(body(60, 2))
    H.run(core, 20000)
    assert [f.wire for f in sim.mii_rt.tx[1].frames] == [seen.wire]


# --------------------------------------------------------------------------
# Two profile settings
# --------------------------------------------------------------------------

RXCFG_OLDER_MASK = 0x1 | 0x4 | 0x8 | 0x10 | 0x20 | 0x40    # bits 0,2,3,4,5,6


def make_sim(sim_config, rx, tx, target="am261x"):
    kw = {}
    if rx:
        kw["mii_rx_profile"] = rx
    if tx:
        kw["mii_tx_profile"] = tx
    return Simulator(sim_config(target=target, pru_clock_mhz=200), **kw)


def masks(sim):
    """Bits that stick in RXCFG0 and TXCFG0 after writing all ones."""
    H.write_word(sim, H.MII_RT_CFG + 0x00, 0xFFFFFFFF)
    H.write_word(sim, H.MII_RT_CFG + 0x10, 0xFFFFFFFF)
    return H.read_word(sim, H.MII_RT_CFG + 0x00), H.read_word(sim, H.MII_RT_CFG + 0x10)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("rx,tx,rx_older,tx_older", [
    (None, None, False, False),
    ("am335x", None, True, False),
    ("am437x", None, True, False),
    (None, "am335x", False, True),
    ("am335x", "am335x", True, True),
    ("am437x", "am335x", True, True),
])
def test_rx_and_tx_profiles_act_together_and_apart(sim_config, target, rx, tx,
                                                   rx_older, tx_older):
    sim = make_sim(sim_config, rx, tx, target)
    rxcfg, txcfg = masks(sim)
    # SPRUH73Q Tables 4-249 / 4-251: RXCFG bits 1 and 7..9 and TXCFG bits 10..15
    # are reserved on the older part; the default keeps them.
    assert (rxcfg & 0x3FF) == (RXCFG_OLDER_MASK if rx_older else 0x3FF)
    assert (txcfg & (0xF | (0x1F << 8))) == (0xF | ((0x3 if tx_older else 0x1F) << 8))
    assert sim.mii_rt.rx_profile == (rx or "default")
    assert sim.mii_rt.tx_profile == (tx or "default")
    # ICSS_G_CFG (the MII_G_RT window) is a receive-side setting: it goes with rx_profile.
    names = {r.name for r in sim.mii_rt.regions()}
    assert ("MII_G_RT_CFG" in names) == (not rx_older)


def test_tx_profile_am437x_is_not_offered(sim_config):
    # Only "am335x" is known for the transmit half (docs/mii_rt_tx_older_pru_icss.md).
    with pytest.raises(ValueError):
        make_sim(sim_config, None, "am437x")
    with pytest.raises(ValueError):
        make_sim(sim_config, "am999x", None)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("rx,tx", [(None, None), ("am335x", None), (None, "am335x"),
                                   ("am335x", "am335x"), ("am437x", "am335x")])
def test_direct_forward_runs_under_every_profile_combination(sim_config, target, rx, tx):
    # The same frame goes RX0 -> TX1 whatever the profile pair.
    sim = make_sim(sim_config, rx, tx, target)
    core = sim.cores["pru0"]
    assert core.load_asm(H.SPIN) == []
    core.reset()
    sim.gpcfg_write("pru0", H.GPCFG_MII)
    H.write_word(sim, H.MII_RT_CFG, H.RX_ENABLE | H.CUT_PRE | RX_AUTO_FWD_PRE)
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1],
                 T.TX_ENABLE | T.AUTO_SEQ | (0x40 << 16))
    frame = sim.mii_rt.port(0).inject_frame(body(60, 5))
    H.run(core, 20000)
    frames = sim.mii_rt.tx[1].frames
    assert [f.wire for f in frames] == [frame.wire]
    assert frames[0].fcs_good


@pytest.mark.parametrize("target", TARGETS)
def test_tx_fifo_level_is_read_only_under_every_profile_pair(sim_config, target):
    # RX_FIFO_LEVEL sits at 60h/64h (absent on AM335x), TX_FIFO_LEVEL at 68h/6Ch:
    # the two do not overlap, and the TX one is read-only on every profile pair.
    for rx in (None, "am335x", "am437x"):
        for tx in (None, "am335x"):
            sim = make_sim(sim_config, rx, tx, target)
            for off in (0x68, 0x6C):
                H.write_word(sim, H.MII_RT_CFG + off, 0xFFFFFFFF)
                assert H.read_word(sim, H.MII_RT_CFG + off) == 0
