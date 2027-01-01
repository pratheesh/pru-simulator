"""MII_RT transmit behaviour measured on an LP-AM243 (ICSSG, 100 Mbit/s PHY loopback).

Each test drives the model the way the firmware did on the board: R30 + R31
pushes, TXCFG and R31 commands, with the TX system events and TX_FIFO_LEVEL as the
only things read back.  Expected numbers are the measured ones, typed here and
not read from the model.  The measurement was made on an ICSSG part; AM64x is the
same ICSSG by the documents and is inferred, AM261x / AM263x (ICSSM) are not
measured and are pinned to the behaviour they had before.  See
docs/device_capabilities.md (what is measured, what is open).

Tests marked "pins" check behaviour that did not change with this measurement.
"""

import pytest

from tests.mii_rt_tx_helpers import *   # noqa: F401,F403
from tests import mii_rt_tx_helpers as T
from tests import mii_rt_helpers as H

ICSSG, ICSSM = "am243x", "am261x"
TX1_UNDERFLOW = T.UNDERFLOW[1]      # PRU0 feeds TX1 by default
TX1_OVERFLOW = T.OVERFLOW[1]


def pushes_until_overflow(sim, core, limit=128):
    """The measurement loop: one PUSH8 per step until the overflow event is there.
    Returns (pushes that raised no event, TX_FIFO_LEVEL in nibbles)."""
    for n in range(limit):
        T.set_r30(core, 0x5A | (0x1 << 16))
        H.cmd(core, T.PUSH8)
        H.run(core, 1)
        if TX1_OVERFLOW in sim.intc.raised:
            return n, 2 * T.fifo_bytes(sim, 1)
    return limit, 2 * T.fifo_bytes(sim, 1)


# --------------------------------------------------------------------------
# L1 depth (TX L2 off, TX_ENABLE off)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("txcfg,clean_pushes", [(T.AUTO_PRE, 31), (0, 39)])
def test_icssg_overflow_event_comes_on_the_40th_byte(sim_config, txcfg, clean_pushes):
    # Measured: 31 pushes with the automatic preamble (8 + 31 = 39 bytes) and 39
    # pushes without it raise no event; the next push raises PORT1_TX_OVERFLOW and
    # TX_FIFO_LEVEL reads 78 nibbles.
    sim, core = T.make_tx(sim_config, ICSSG, txcfg=txcfg)
    assert pushes_until_overflow(sim, core) == (clean_pushes, 78)


@pytest.mark.parametrize("txcfg,clean_pushes", [(T.AUTO_PRE, 32), (0, 40)])
def test_icssm_overflow_depth_unchanged(sim_config, txcfg, clean_pushes):
    # pins: the ICSSM parts were not measured and keep the 40 bytes of the TRM.
    sim, core = T.make_tx(sim_config, ICSSM, txcfg=txcfg)
    assert pushes_until_overflow(sim, core) == (clean_pushes, 80)


def test_icssg_overflow_latches_until_tx_reset(sim_config):
    # After the event the port refuses data until TX_RESET (TRM 6.4.11.2.4); that did
    # not change, the level it stays at (78 nibbles instead of 80) did.
    sim, core = T.make_tx(sim_config, ICSSG, txcfg=0)
    pushes_until_overflow(sim, core)
    T.push(core, bytes(4))
    assert 2 * T.fifo_bytes(sim, 1) == 78 and sim.intc.raised == [TX1_OVERFLOW]
    H.cmd(core, T.TX_RESET)
    assert T.fifo_bytes(sim, 1) == 0
    T.push(core, bytes(39))
    assert T.fifo_bytes(sim, 1) == 39 and sim.intc.raised == [TX1_OVERFLOW]


# --------------------------------------------------------------------------
# TX_RESET with a frame on the wire
# --------------------------------------------------------------------------

def start_live_frame(sim, sim_config_core, n=30):
    """Fill *n* bytes with TX_ENABLE off, enable TX and run into the frame."""
    core = sim_config_core
    T.push(core, bytes([0x44]) * n)
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], T.TX_ENABLE | T.AUTO_PRE | (0x40 << 16))
    H.run(core, 280)                    # a few hundred ns into the frame
    tx = sim.mii_rt.tx[1]
    assert tx.cur is not None and T.fifo_bytes(sim, 1) > 0     # on the wire, data left
    assert sim.intc.raised == []


def test_icssg_tx_reset_on_a_live_frame_raises_underflow(sim_config):
    # Measured: TX_RESET 1.1-1.3 us into a 38-byte frame raises
    # the TX underflow event although the FIFO still holds data.
    sim, core = T.make_tx(sim_config, ICSSG, txcfg=T.AUTO_PRE)
    start_live_frame(sim, core)
    H.cmd(core, T.TX_RESET)
    H.run(core, 100)
    assert sim.intc.raised == [TX1_UNDERFLOW]
    assert T.fifo_bytes(sim, 1) == 0
    assert sim.mii_rt.tx[1].frames[0].aborted


def test_icssg_tx_reset_on_a_live_frame_after_a_cleared_underflow(sim_config):
    # Measured: a first frame underflows, its event is
    # cleared (INTC status reads 0), a second frame is cut by TX_RESET, and the
    # event is raised again.
    sim, core = T.make_tx(sim_config, ICSSG, txcfg=T.TX_ENABLE | T.AUTO_PRE)
    T.push(core, bytes([0x77]) * 8)                     # no TX_EOF: runs dry
    H.run(core, 3000)
    assert sim.intc.raised == [TX1_UNDERFLOW]
    H.cmd(core, T.TX_RESET)
    sim.intc.raised.clear()                             # the firmware clears the event
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], T.AUTO_PRE | (0x40 << 16))
    start_live_frame(sim, core)
    H.cmd(core, T.TX_RESET)
    H.run(core, 100)
    assert sim.intc.raised == [TX1_UNDERFLOW]


def test_icssg_tx_reset_in_idle_raises_nothing(sim_config):
    # Measured; also the behaviour before the measurement.
    sim, core = T.make_tx(sim_config, ICSSG, txcfg=T.TX_ENABLE | T.AUTO_PRE)
    H.cmd(core, T.TX_RESET)
    H.run(core, 100)
    assert sim.intc.raised == []


def test_icssm_tx_reset_on_a_live_frame_unchanged(sim_config):
    # pins: not measured on ICSSM, so a reset that cuts a frame stays silent there.
    sim, core = T.make_tx(sim_config, ICSSM, txcfg=T.AUTO_PRE)
    start_live_frame(sim, core)
    H.cmd(core, T.TX_RESET)
    H.run(core, 100)
    assert sim.intc.raised == []
    assert sim.mii_rt.tx[1].frames[0].aborted


# --------------------------------------------------------------------------
# Unchanged behaviour the board confirmed (all pin)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("target", [ICSSG, ICSSM])
def test_underflow_fires_when_the_fifo_is_empty(sim_config, target):
    # pins: 24 bytes + 8 preamble, no TX_EOF, TX enabled: the
    # underflow event comes with TX_FIFO_LEVEL at 0, and the frame is marked underflow.
    sim, core = T.make_tx(sim_config, target, txcfg=T.AUTO_PRE)
    T.push(core, bytes([0x21]) * 24)
    assert 2 * T.fifo_bytes(sim, 1) == 64
    H.write_word(sim, H.MII_RT_CFG + T.TXCFG[1], T.TX_ENABLE | T.AUTO_PRE | (0x40 << 16))
    T.wait_while(core, lambda: not sim.intc.raised, step=1)
    assert sim.intc.raised == [TX1_UNDERFLOW]
    assert T.fifo_bytes(sim, 1) == 0
    f = sim.mii_rt.tx[1].frames[0]
    assert f.underflow and len(f.wire) == 32


def post_underflow_frame(sim_config, target, reset_between):
    sim, core = T.make_tx(sim_config, target, txcfg=T.TX_ENABLE | T.AUTO_PRE)
    T.push(core, bytes([0x21]) * 12)                    # phase 1: no TX_EOF
    H.run(core, 3000)
    assert sim.intc.raised == [TX1_UNDERFLOW]
    if reset_between:
        H.cmd(core, T.TX_RESET)
    data = bytes((i * 5 + 1) & 0xFF for i in range(60))
    T.push(core, data, sim=sim, port=1)                 # phase 2: a whole frame
    T.wait_while(core, lambda: T.fifo_bytes(sim, 1) > 34)
    T.finish(core)
    T.wait_while(core, lambda: len(sim.mii_rt.tx[1].frames) < 2, step=50)
    return sim, data


@pytest.mark.parametrize("reset_between", [False, True])
@pytest.mark.parametrize("target", [ICSSG, ICSSM])
def test_frame_after_an_underflow_starts_clean(sim_config, target, reset_between):
    # pins: data pushed after an underflow
    # makes a new frame with a fresh preamble, with or without a TX_RESET between.
    # The TX_RESET after the underflow cuts nothing, so it raises no second event.
    sim, data = post_underflow_frame(sim_config, target, reset_between)
    f = sim.mii_rt.tx[1].frames[1]
    assert f.wire == T.PRE + data + T.fcs(data) and f.fcs_good and not f.underflow
    assert sim.intc.raised == [TX1_UNDERFLOW]
