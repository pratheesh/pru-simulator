"""MII_RT receive path by chip family (docs/mii_rt_rx_families.md).

Firmware-level tests: real PRU assembly receives a good frame, a short frame and
a bad-CRC frame through R31 and through the RX L2 banks, on every family the
model has and on the two older PRU-ICSS profiles.  Expected values come from the
manual tables cited in the evidence note (R31 Table 6-129 / 7-91 / 4-32, RX L2
status Table 6-130 / 7-92 / 4-33), not from reading the model back.

Tests that pin behaviour the model already had before this work are named
``test_pin_*``; they pass on the starting commit.  Every other test fails there.
"""

import importlib
import struct
import zlib

import pytest

from mii_rt import MiiRt
from tests import mii_rt_helpers as H
from tests.mii_rt_helpers import (
    BYTE_SWAP, CUT_PRE, EOF_CLR, ERROR_CLR, ERROR_CRC, EOF_ERROR, L2_EN,
    MAX_PRE, MIN_FRM, MII_RT_CFG, G_CFG, MUX_SEL, RESET, RX_EOF, RX_ENABLE,
    RX_ERR, RX_ERROR, RX_SFD, RX_SOF, SFD_CLR, SOF_CLR, cmd, read_word, run,
    write_word)

ICSSM_TARGETS = ["am261x", "am263x", "am62x"]
DEFAULT_TARGETS = ["am243x", "am64x"] + ICSSM_TARGETS
OLDER = ["am335x", "am437x"]

GOOD_N, SHORT_N_, = 64, 48      # bytes after the SFD, FCS included

# L2 status byte, SPRUIM2J Table 6-130 / SPRUH73Q Table 4-33
ST_RX_ERR, ST_RDY, ST_ERROR, ST_EOF = 1, 2, 4, 8
ST_SFD, ST_SOF, ST_NIB, ST_CRC = 16, 32, 64, 128

# R31 poll loop: data first (word, then byte), then EOF, like TI firmware.
FW_R31 = """
        ldi  r10, 0x100
        ldi  r11, 0
    poll:
        mov  r6, r31
        qbbs word, r6, 18
        qbbs byte, r6, 17
        qbbs done, r6, 20
        qba  poll
    word:
        sbbo r6.w0, r10, 0, 2
        add  r10, r10, 2
        or   r11, r11, r6
        ldi  r31.w2, 2
        add  r0, r0, 0
        add  r0, r0, 0
        qba  poll
    byte:
        sbbo r6.b0, r10, 0, 1
        add  r10, r10, 1
        or   r11, r11, r6
        ldi  r31.w2, 1
        add  r0, r0, 0
        add  r0, r0, 0
        qba  poll
    done:
        or   r11, r11, r6
        ldi  r12, 0x200
        sbbo r11, r12, 0, 4
        ldi  r13, 0x100
        sub  r10, r10, r13
        sbbo r10, r12, 4, 4
        halt
"""

# RX L2 receive: wait for RX_EOF in R31, then read both banks (R2:R13, 48 bytes
# each: data R2:R9, status R10:R13) and the write pointer R18.
FW_L2 = """
    poll:
        mov  r20, r31
        qbbc poll, r20, 20
        ldi  r25, 0x300
        xin  20, &r2, 48
        sbbo &r2, r25, 0, 48
        xin  20, &r18, 1
        sbbo &r18, r25, 48, 1
        xin  21, &r2, 48
        sbbo &r2, r25, 64, 48
        ldi  r25, 0x200
        sbbo &r20, r25, 0, 4
        halt
"""


def make(sim_config, target="am261x", profile="default", pru=0,
         rxcfg=RX_ENABLE | CUT_PRE, clock=200):
    extra = {} if profile == "default" else {"mii_rx_profile": profile}
    sim = H.Simulator(sim_config(target=target, pru_clock_mhz=clock), **extra)
    name = f"pru{pru}"
    core = sim.cores[name]
    spin(core)
    sim.gpcfg_write(name, H.GPCFG_MII)
    write_word(sim, MII_RT_CFG + 4 * pru, rxcfg)
    return sim, core


def spin(core):
    """Run the idle loop (no reset: a reset would drop what is already on the wire)."""
    assert core.load_asm(H.SPIN) == []
    core.pc = 0


def run_fw(core, asm):
    assert core.load_asm(asm) == []
    core.pc = 0
    core.run(max_steps=600_000)
    assert core.halted


def _base(core):
    return 0x2000 if core is not None and core.name == "PRU1" else 0   # PRU1 sees RAM1 at 0


def fw_r31(sim, core):
    run_fw(core, FW_R31)
    base = _base(core)
    flags, n = struct.unpack("<II", sim.memory.read(base + 0x200, 8)[0])
    return sim.memory.read(base + 0x100, n)[0], flags


def fw_l2(sim, core):
    run_fw(core, FW_L2)
    flags, = struct.unpack("<I", sim.memory.read(0x200, 4)[0])
    raw = sim.memory.read(0x300, 128)[0]
    b0, b1 = raw[0:48], raw[64:112]
    return {"flags": flags, "bank0": b0[:32], "status0": b0[32:48],
            "ptr": raw[48] & 0x3F, "bank1": b1[:32], "status1": b1[32:48]}


def frame(sim, n, *, fcs="good", port=0):
    body = H.payload(n - 4)
    sim.mii_rt.port(port).inject_frame(body, fcs=fcs)
    crc = zlib.crc32(body) & 0xFFFFFFFF
    if fcs == "bad":
        crc ^= 1                        # the injector flips the FCS low bit
    return body + crc.to_bytes(4, "little")


def last_status(img, n):
    """Status byte of the L2 entry holding byte n-1 of a frame that starts at 0."""
    idx = (n - 1) // 2
    bank = img["status0"] if idx < 16 else img["status1"]
    return bank[idx % 16]


# ---------------------------------------------------------------------------
# AM62x: same ICSSM as AM261x / AM263x, one shared code path
# ---------------------------------------------------------------------------

def _run_both_paths(sim_config, target, fcs, n):
    """The same two firmware programs on one target: R31 path and RX L2 path."""
    sim, core = make(sim_config, target)
    frame(sim, n, fcs=fcs)
    data, flags = fw_r31(sim, core)
    sim, core = make(sim_config, target)
    frame(sim, n, fcs=fcs)
    return data, flags, fw_l2(sim, core)


@pytest.mark.parametrize("fcs,n", [("good", GOOD_N), ("good", SHORT_N_), ("bad", GOOD_N)])
def test_am62x_gives_the_same_frame_results_as_am261x_and_am263x(sim_config, fcs, n):
    # Frame through L1 (R31) and L2 (XIN 20/21), with errors: identical results
    # from the same firmware on the three ICSSM targets.
    ref = _run_both_paths(sim_config, "am261x", fcs, n)
    assert ref[0]                       # a frame did come through
    for target in ("am263x", "am62x"):
        assert _run_both_paths(sim_config, target, fcs, n) == ref


@pytest.mark.parametrize("addr", [MII_RT_CFG, MII_RT_CFG + 0x40, MII_RT_CFG + 0x50, G_CFG])
def test_am62x_register_resets_equal_am261x(sim_config, addr):
    want = read_word(H.Simulator(sim_config(target="am261x")), addr)
    assert read_word(H.Simulator(sim_config(target="am62x")), addr) == want


def test_am62x_register_resets_are_the_documented_ones(sim_config):
    # SPRUIV7D 14.3.4.1.16: RXCFG0 0h, RXCFG1 8h, RX_FRMS 05F1003Fh, RX_PCNT E1h,
    # ICSS_G_CFG 1h.
    sim = H.Simulator(sim_config(target="am62x"))
    assert read_word(sim, MII_RT_CFG + 0x0) == 0x0
    assert read_word(sim, MII_RT_CFG + 0x4) == 0x8
    assert read_word(sim, MII_RT_CFG + 0x40) == 0x05F1003F
    assert read_word(sim, MII_RT_CFG + 0x48) == 0xE1
    assert read_word(sim, G_CFG) == 0x1


def test_am62x_binds_the_rx_l2_banks_like_am261x(sim_config):
    for core in H.Simulator(sim_config(target="am62x")).cores.values():
        assert {20, 21} <= set(core.accelerators)


def test_am62x_xin_id20_is_not_an_unsupported_transfer(sim_config):
    sim = H.Simulator(sim_config(target="am62x"))
    core = sim.cores["pru0"]
    assert core.load_asm("xin 20, &r2, 4\nhalt\n") == []
    core.pc = 0
    core.run(max_steps=100)
    assert sim.unsupported_xfr_report() == []


def test_am62x_r31_is_routed_to_the_receiver_in_mii_mode(sim_config):
    sim = H.Simulator(sim_config(target="am62x"))
    assert sim.cores["pru0"].io_port.mii_rx is sim.mii_rt.rx[0]
    assert not sim.mii_rt.rx[0].enabled
    sim.gpcfg_write("pru0", H.GPCFG_MII)
    assert sim.mii_rt.rx[0].enabled


def test_am62x_frame_injection_and_link_speed_work(sim_config):
    sim = H.Simulator(sim_config(target="am62x"))
    sim.mii_rt.set_link_speed(0, 100)
    sim.mii_rt.port(0).inject_frame(b"\0" * 60)
    with pytest.raises(ValueError, match="RGMII"):
        sim.mii_rt.set_link_speed(0, 1000)      # ICSSM has no RGMII, as on AM261x


def test_am62x_l1_overflow_matches_am261x(sim_config):
    # Unread data overflows the 32-byte L1 FIFO; the event is raised and
    # RX_RESET recovers, with the same held bytes on both targets.
    def overflow(target):
        sim, core = H.make(sim_config, target)
        sim.mii_rt.port(0).inject_frame(H.payload(60))
        H.run(core, 16 * 80)
        held = []
        while H.r31(core) & H.BYTE_RDY:
            held.append(H.r31(core) & 0xFF)
            H.cmd(core, H.POP8)
            H.run(core, 2)
        return held, 38 in sim.intc.raised
    held, raised = overflow("am62x")
    assert held == list(H.payload(32)) and raised
    assert (held, raised) == overflow("am261x")


def test_am62x_hard_reset_drops_queued_frames_like_am261x(sim_config):
    for target in ("am261x", "am62x"):
        sim, core = make(sim_config, target)
        frame(sim, GOOD_N)
        assert sim.mii_rt.port(0).injected
        sim.hard_reset()
        assert not sim.mii_rt.port(0).injected


def test_no_unsupported_mii_rt_is_left():
    import mii_rt
    from core.device_capabilities import DeviceCapabilities
    assert not hasattr(mii_rt, "UnsupportedMiiRt")
    # MiiRtUnsupportedError belongs to the transmit half (TX features that are not
    # modelled). No receive module may use it.
    for name in ("constants", "intc", "l2", "port", "registers", "rx_path"):
        module = importlib.import_module(f"mii_rt.{name}")
        assert not hasattr(module, "MiiRtUnsupportedError"), name
    assert "mii_rx" not in DeviceCapabilities.__dataclass_fields__


@pytest.mark.parametrize("target", DEFAULT_TARGETS)
def test_pin_other_targets_still_map_the_mii_window(sim_config, target):
    sim = H.Simulator(sim_config(target=target))
    assert read_word(sim, MII_RT_CFG + 0x40) == 0x05F1003F
    assert {20, 21} <= set(sim.cores["pru0"].accelerators)


# ---------------------------------------------------------------------------
# RXCFG reset values
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("profile", ["default"] + OLDER)
@pytest.mark.parametrize("target", DEFAULT_TARGETS)
def test_rxcfg1_resets_with_rx_mux_sel_set(sim_config, target, profile):
    # SPRUIM2J Table 14-11298 / SPRUH73Q Table 4-250: RXCFG1 resets to 8h;
    # SPRUJB6 7.3.10.2.6.3: PRU1 is mapped to RX1 by default.
    sim = H.Simulator(sim_config(target=target), mii_rx_profile=profile)
    assert read_word(sim, MII_RT_CFG + 0x00) == 0
    assert read_word(sim, MII_RT_CFG + 0x04) == 0x8


@pytest.mark.parametrize("target", ["am243x", "am261x", "am62x"])
def test_pru1_receives_from_port_1_out_of_the_box(sim_config, target):
    sim = H.Simulator(sim_config(target=target))
    core = sim.cores["pru1"]
    assert core.load_asm(H.SPIN) == []
    core.reset()
    sim.gpcfg_write("pru1", H.GPCFG_MII)
    write_word(sim, MII_RT_CFG + 4,
               read_word(sim, MII_RT_CFG + 4) | RX_ENABLE | CUT_PRE)
    want = frame(sim, GOOD_N, port=1)
    data, flags = fw_r31(sim, core)
    assert data == want
    assert flags & RX_EOF


# ---------------------------------------------------------------------------
# Firmware receive on each family: good, short and bad-CRC frame
# ---------------------------------------------------------------------------

def _r31_cases(sim_config, target, profile):
    out = {}
    for name, n, fcs in (("good", GOOD_N, "good"), ("short", SHORT_N_, "good"),
                         ("badcrc", GOOD_N, "bad")):
        sim, core = make(sim_config, target, profile)
        want = frame(sim, n, fcs=fcs)
        data, flags = fw_r31(sim, core)
        out[name] = (want, data, flags)
    return out


def _check_r31(sim_config, target, profile):
    # SPRUIM2J Table 6-129 = SPRUJB6 Table 7-91 = SPRUH73Q Table 4-32.
    cases = _r31_cases(sim_config, target, profile)
    want, data, f = cases["good"]
    assert data == want
    assert f & (RX_SOF | RX_SFD | RX_EOF | EOF_ERROR) == RX_SOF | RX_SFD | RX_EOF | EOF_ERROR
    assert not f & (ERROR_CRC | RX_ERROR | MIN_FRM | RX_ERR)
    want, data, f = cases["short"]
    assert data == want                    # the data still arrives
    assert f & MIN_FRM and f & RX_ERROR and f & RX_EOF
    assert not f & ERROR_CRC
    want, data, f = cases["badcrc"]
    assert data == want
    assert f & ERROR_CRC and f & RX_EOF
    assert not f & (RX_ERROR | MIN_FRM)


def _check_l2(sim_config, target, profile):
    # RX L2 status byte: SPRUIM2J Table 6-130 = SPRUJB6 Table 7-92 = SPRUH73Q 4-33.
    rxcfg = RX_ENABLE | CUT_PRE | L2_EN
    sim, core = make(sim_config, target, profile, rxcfg=rxcfg)
    want = frame(sim, GOOD_N)
    img = fw_l2(sim, core)
    assert img["bank0"] + img["bank1"] == want
    assert img["ptr"] == 0                     # 64 bytes: wrapped to bank 0
    st = last_status(img, GOOD_N)
    assert st & ST_EOF and st & ST_RDY
    assert not st & (ST_CRC | ST_ERROR)

    sim, core = make(sim_config, target, profile, rxcfg=rxcfg)
    want = frame(sim, SHORT_N_)
    img = fw_l2(sim, core)
    assert (img["bank0"] + img["bank1"])[:SHORT_N_] == want
    assert img["ptr"] == SHORT_N_
    st = last_status(img, SHORT_N_)
    assert st & ST_EOF and st & ST_ERROR
    assert not st & ST_CRC

    sim, core = make(sim_config, target, profile, rxcfg=rxcfg)
    want = frame(sim, GOOD_N, fcs="bad")
    img = fw_l2(sim, core)
    assert img["bank0"] + img["bank1"] == want
    st = last_status(img, GOOD_N)
    assert st & ST_EOF and st & ST_CRC
    assert not st & ST_ERROR


@pytest.mark.parametrize("target", DEFAULT_TARGETS)
def test_pin_r31_good_short_and_bad_crc_frames(sim_config, target):
    _check_r31(sim_config, target, "default")


@pytest.mark.parametrize("target", DEFAULT_TARGETS)
def test_pin_l2_good_short_and_bad_crc_frames(sim_config, target):
    _check_l2(sim_config, target, "default")


@pytest.mark.parametrize("profile", OLDER)
def test_older_r31_good_short_and_bad_crc_frames(sim_config, profile):
    _check_r31(sim_config, "am261x", profile)


@pytest.mark.parametrize("profile", OLDER)
def test_older_l2_good_short_and_bad_crc_frames(sim_config, profile):
    _check_l2(sim_config, "am261x", profile)


# ---------------------------------------------------------------------------
# Older PRU-ICSS profiles (AM335x, AM437x)
# ---------------------------------------------------------------------------

def test_profile_names_are_checked(sim_config):
    with pytest.raises(ValueError, match="rx_profile"):
        MiiRt("icssm", rx_profile="am999x")
    with pytest.raises(ValueError, match="rx_profile"):
        H.Simulator(sim_config(target="am261x"), mii_rx_profile="nope")


@pytest.mark.parametrize("profile", OLDER)
def test_older_rxcfg_reserved_bits(sim_config, profile):
    # SPRUH73Q Table 4-249 / SPRUHL7I: bit 1 and bits 7..31 are reserved.
    sim = H.Simulator(sim_config(target="am261x"), mii_rx_profile=profile)
    write_word(sim, MII_RT_CFG, 0xFFFFFFFF)
    assert read_word(sim, MII_RT_CFG) == 0x7D
    write_word(sim, MII_RT_CFG + 4, 0xFFFFFFFF)
    assert read_word(sim, MII_RT_CFG + 4) == 0x7D


def test_pin_default_rxcfg_keeps_bits_up_to_9(sim_config):
    sim = H.Simulator(sim_config(target="am261x"))
    write_word(sim, MII_RT_CFG, 0xFFFFFFFF)
    assert read_word(sim, MII_RT_CFG) == 0x3FF


@pytest.mark.parametrize("profile", OLDER)
def test_older_has_no_mii_g_rt_window(sim_config, profile):
    # SPRUH73Q memory map: 0x3_2400 MDIO, then reserved; no ICSS_G_CFG.
    sim = H.Simulator(sim_config(target="am261x"), mii_rx_profile=profile)
    with pytest.raises(ValueError, match="No memory region"):
        sim.memory.read(G_CFG, 4)
    assert read_word(sim, MII_RT_CFG + 0x40) == 0x05F1003F


@pytest.mark.parametrize("profile", OLDER)
def test_older_rx_l2_has_no_iet_mode(sim_config, profile):
    sim, core = make(sim_config, "am261x", profile, rxcfg=RX_ENABLE | CUT_PRE | L2_EN)
    sim.mii_rt.config.set_g_cfg(4)         # RX_L2_G_EN, if the part had the register
    frame(sim, SHORT_N_)
    img = fw_l2(sim, core)
    assert last_status(img, SHORT_N_) & ST_EOF     # mode 0 status byte, not meta data


@pytest.mark.parametrize("profile", OLDER)
def test_older_rx_l2_does_not_back_pressure_after_eof(sim_config, profile):
    # SPRUH73Q 4.4.6.2.3.1.2.2: the RX L2 "does not apply any backpressure".
    sim, core = make(sim_config, "am261x", profile, rxcfg=RX_ENABLE | CUT_PRE | L2_EN)
    frame(sim, SHORT_N_)
    frame(sim, SHORT_N_)
    spin(core)
    run(core, 6000)                        # both frames are over (about 2 x 5 us)
    assert H.bank_image(core, 0)[2] == (2 * SHORT_N_) % 64


@pytest.mark.parametrize("profile", OLDER)
def test_older_has_no_rx_l2_done(sim_config, profile):
    sim, core = make(sim_config, "am261x", profile, rxcfg=RX_ENABLE | CUT_PRE | L2_EN)
    with pytest.raises(RuntimeError, match="RX_L2_DONE"):
        sim.mii_rt.rx[0].l2_done()


@pytest.mark.parametrize("profile", OLDER)
def test_older_has_no_1_gbit(sim_config, profile):
    # am243x is the only target that has 1 Gbit/s by default.
    sim = H.Simulator(sim_config(target="am243x"), mii_rx_profile=profile)
    with pytest.raises(ValueError, match="10/100"):
        sim.mii_rt.set_link_speed(0, 1000)


def _rx_err_after(sim_config, target, profile, setup, inject):
    sim, core = make(sim_config, target, profile)
    setup(sim.mii_rt.config)
    inject(sim)
    spin(core)
    run(core, 20000)
    return sim, read_word(sim, MII_RT_CFG + 0x50)


CASES = {      # name -> (config setup, injection, RX_ERR bit)
    "max_frame": (lambda c: c.set_rx_frms(0, max_frm=80), lambda sim: frame(sim, 100), 3),
    "min_frame": (lambda c: None, lambda sim: frame(sim, 40), 2),
    "max_preamble": (lambda c: c.set_rx_pcnt(0, max_pcnt=4, min_pcnt=0),
                     lambda sim: sim.mii_rt.port(0).inject_frame(H.payload(60), preamble=12), 1),
    "min_preamble": (lambda c: c.set_rx_pcnt(0, min_pcnt=8),
                     lambda sim: sim.mii_rt.port(0).inject_frame(H.payload(60), preamble=2), 0),
}


@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.parametrize("profile", OLDER)
def test_older_rx_err_register_sets_its_four_bits(sim_config, profile, case):
    # SPRUH73Q Tables 4-263/264: bit 3 max frame, 2 min frame, 1 max preamble,
    # 0 min preamble.
    setup, inject, bit = CASES[case]
    _, err = _rx_err_after(sim_config, "am261x", profile, setup, inject)
    assert err == 1 << bit


@pytest.mark.parametrize("profile", OLDER)
def test_older_rx_err_register_clears_on_write_1(sim_config, profile):
    # Write 1 to clear follows the TI firmware and the ICSSG register; the
    # manual says read-only (open item 2 of the evidence note).
    setup, inject, _ = CASES["max_frame"]
    sim, err = _rx_err_after(sim_config, "am261x", profile, setup, inject)
    assert err == 0b1000
    write_word(sim, MII_RT_CFG + 0x50, 0b0100)       # a 1 in another bit
    assert read_word(sim, MII_RT_CFG + 0x50) == 0b1000
    write_word(sim, MII_RT_CFG + 0x50, 0)            # writing 0 leaves it
    assert read_word(sim, MII_RT_CFG + 0x50) == 0b1000
    write_word(sim, MII_RT_CFG + 0x50, 0b1000)
    assert read_word(sim, MII_RT_CFG + 0x50) == 0


@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.parametrize("target", ICSSM_TARGETS)
def test_icssm_rx_err_register_sets_its_four_bits(sim_config, target, case):
    # The SPRUIV7D ICSSM RX_ERR0 register (INFERRED for AM261x/AM263x): bit 3
    # max frame, 2 min frame, 1 max preamble, 0 min preamble.  The preamble bits
    # follow the same R31 conditions on every family (not measured).
    setup, inject, bit = CASES[case]
    _, err = _rx_err_after(sim_config, target, "default", setup, inject)
    assert err == 1 << bit


@pytest.mark.parametrize("case", ["max_preamble", "min_preamble"])
@pytest.mark.parametrize("target", ["am243x", "am64x"])
def test_icssg_rx_err_register_sets_the_preamble_bits(sim_config, target, case):
    # SPRUIM2J Table 14-11337 bits 1 and 0: documented, not measured.
    setup, inject, bit = CASES[case]
    _, err = _rx_err_after(sim_config, target, "default", setup, inject)
    assert err == 1 << bit


@pytest.mark.parametrize("case", ["max_frame", "min_frame"])
@pytest.mark.parametrize("target", ["am243x", "am64x"])
def test_pin_icssg_sets_the_measured_rx_err_bits(sim_config, target, case):
    # Bits 3 and 2 were measured on the LP-AM243 and keep their values.
    setup, inject, bit = CASES[case]
    _, err = _rx_err_after(sim_config, target, "default", setup, inject)
    assert err == 1 << bit


@pytest.mark.parametrize("target", ICSSM_TARGETS)
def test_icssm_rx_err_register_is_write_1_to_clear(sim_config, target):
    # SPRUIV7D ICSSM RX_ERR0: four bits R/W1C (INFERRED for AM261x/AM263x).
    setup, inject, _ = CASES["max_frame"]
    sim, err = _rx_err_after(sim_config, target, "default", setup, inject)
    assert err == 0b1000
    write_word(sim, MII_RT_CFG + 0x50, 0b0100)       # a 1 in another bit
    assert read_word(sim, MII_RT_CFG + 0x50) == 0b1000
    write_word(sim, MII_RT_CFG + 0x50, 0)            # writing 0 leaves it
    assert read_word(sim, MII_RT_CFG + 0x50) == 0b1000
    write_word(sim, MII_RT_CFG + 0x50, 0xFFFFFFF0)   # reserved bits: nothing
    assert read_word(sim, MII_RT_CFG + 0x50) == 0b1000
    write_word(sim, MII_RT_CFG + 0x50, 0b1000)
    assert read_word(sim, MII_RT_CFG + 0x50) == 0


FW_RX_ERR = """
    poll:
        mov  r20, r31
        qbbc poll, r20, 20
        ldi32 r1, 0x32050
        lbbo &r2, r1, 0, 4
        ldi  r6, 4
        sbbo &r6, r1, 0, 4
        lbbo &r3, r1, 0, 4
        ldi  r6, 8
        sbbo &r6, r1, 0, 4
        lbbo &r4, r1, 0, 4
        ldi  r12, 0x200
        sbbo &r2, r12, 0, 12
        halt
"""


@pytest.mark.parametrize("target", ICSSM_TARGETS)
def test_firmware_reads_and_clears_rx_err_on_icssm(sim_config, target):
    _firmware_rx_err(sim_config, target)


@pytest.mark.parametrize("target", ["am243x", "am64x"])
def test_pin_firmware_reads_and_clears_rx_err_on_icssg(sim_config, target):
    _firmware_rx_err(sim_config, target)


def _firmware_rx_err(sim_config, target):
    # A 40-byte frame is too short (bit 2) and, with max 80 set, not too long.
    sim, core = make(sim_config, target)
    frame(sim, 40)
    run_fw(core, FW_RX_ERR)
    got = struct.unpack("<III", sim.memory.read(0x200, 12)[0])
    assert got == (0b0100, 0, 0)           # set, then the write of 4 clears it


@pytest.mark.parametrize("target", DEFAULT_TARGETS)
def test_rx_err_preamble_bits_are_what_the_r31_flags_say(sim_config, target):
    # Too many preamble nibbles raises R31 bit 26 on every family; the
    # register bit 1 follows it (set by the same condition).
    setup, inject, _ = CASES["max_preamble"]
    sim, core = make(sim_config, target)
    setup(sim.mii_rt.config)
    inject(sim)
    seen = 0
    for _ in range(20000):
        core.step()
        seen |= H.r31(core)
    assert seen & MAX_PRE
    assert read_word(sim, MII_RT_CFG + 0x50) & 0b0010


def _level(sim, pru=0):
    return read_word(sim, MII_RT_CFG + 0x60 + 4 * pru)


def test_am437x_rx_fifo_level_register_follows_the_l1_fifo(sim_config):
    # SPRUHL7I 30.5.7.17: RX_FIFO_LEVEL = valid bytes in the RX FIFO.
    sim, core = make(sim_config, "am261x", "am437x")
    frame(sim, 20)
    spin(core)
    assert _level(sim) == 0
    H.run_until(core, lambda: H.r31(core) & RX_EOF)
    assert _level(sim) == 20
    cmd(core, H.POP8)
    run(core, 3)
    assert _level(sim) == 19
    write_word(sim, MII_RT_CFG + 0x60, 0xFFFFFFFF)        # read-only
    assert _level(sim) == 19


def test_am335x_has_no_rx_fifo_level_register(sim_config):
    # SPRUH73Q Table 4-248 ends at 54h: the address stays plain storage.
    sim, core = make(sim_config, "am261x", "am335x")
    frame(sim, 20)
    spin(core)
    H.run_until(core, lambda: H.r31(core) & RX_EOF)
    assert _level(sim) == 0


@pytest.mark.parametrize("target", DEFAULT_TARGETS)
def test_default_families_model_the_rx_fifo_level_register(sim_config, target):
    # SPRUIM2J Tables 14-11343/11346 (ICSSG), SPRUIV7D RX_FIFO_LEVEL0/1 (ICSSM,
    # INFERRED for AM261x/AM263x): read-only, bytes in the RX L1 FIFO.
    sim, core = make(sim_config, target)
    frame(sim, 20)
    spin(core)
    assert _level(sim) == 0
    H.run_until(core, lambda: H.r31(core) & RX_EOF)
    assert _level(sim) == 20
    cmd(core, H.POP8)
    run(core, 3)
    assert _level(sim) == 19
    write_word(sim, MII_RT_CFG + 0x60, 0xFFFFFFFF)        # read-only
    assert _level(sim) == 19


def test_rx_fifo_level1_belongs_to_pru1(sim_config):
    sim, core = make(sim_config, "am261x", pru=1,
                     rxcfg=RX_ENABLE | CUT_PRE | MUX_SEL)
    frame(sim, 20, port=1)
    spin(core)
    H.run_until(core, lambda: H.r31(core) & RX_EOF)
    assert _level(sim, 1) == 20
    assert _level(sim, 0) == 0


FW_LEVEL = """
    poll:
        mov  r20, r31
        qbbc poll, r20, 20
        ldi32 r1, 0x32060
        lbbo &r2, r1, 0, 4
        ldi  r6, 0xFF
        sbbo &r6, r1, 0, 4
        lbbo &r3, r1, 0, 4
        ldi  r12, 0x200
        sbbo &r2, r12, 0, 8
        halt
"""


@pytest.mark.parametrize("target,profile", [
    ("am243x", "default"), ("am261x", "default"), ("am263x", "default"),
    ("am62x", "default")])
def test_firmware_reads_the_rx_fifo_level(sim_config, target, profile):
    _firmware_level(sim_config, target, profile)


def test_pin_firmware_reads_the_am437x_rx_fifo_level(sim_config):
    _firmware_level(sim_config, "am261x", "am437x")


def _firmware_level(sim_config, target, profile):
    sim, core = make(sim_config, target, profile)
    frame(sim, 20)
    run_fw(core, FW_LEVEL)
    assert struct.unpack("<II", sim.memory.read(0x200, 8)[0]) == (20, 20)


# ---------------------------------------------------------------------------
# ICSS_G_CFG (0x33000): documented fields per family
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("target,reset,mask", [
    # SPRUIM2J Table 14-11357: SGMII_MODE [16] resets 1h; ICSSM (SPRUIV7D):
    # reset 1h, fields 0, 1, 2, 4:3, 6:5, 10.
    ("am243x", 0x10001, 0x10F7F), ("am64x", 0x10001, 0x10F7F),
    ("am261x", 0x1, 0x47F), ("am263x", 0x1, 0x47F), ("am62x", 0x1, 0x47F)])
def test_g_cfg_reset_and_writable_bits(sim_config, target, reset, mask):
    sim = H.Simulator(sim_config(target=target))
    assert read_word(sim, G_CFG) == reset
    write_word(sim, G_CFG, 0xFFFFFFFF)
    assert read_word(sim, G_CFG) == mask
    write_word(sim, G_CFG, 0)
    assert read_word(sim, G_CFG) == 0


@pytest.mark.parametrize("bit,name", [
    (0, "TX_L1_EN"), (1, "TX_L2_EN"), (2, "RX_L2_G_EN"), (3, "MII0_MODE"),
    (4, "MII0_MODE"), (5, "MII1_MODE"), (6, "MII1_MODE"),
    (10, "RX_SFD_TX_SOF_EN")])
def test_pin_icssm_g_cfg_documented_fields_are_writable(sim_config, bit, name):
    sim = H.Simulator(sim_config(target="am261x"))
    write_word(sim, G_CFG, 0)
    write_word(sim, G_CFG, 1 << bit)
    assert read_word(sim, G_CFG) == 1 << bit, name


@pytest.mark.parametrize("bit", [7, 8, 9, 11, 12, 16, 31])
def test_icssm_g_cfg_reserved_bits_read_zero(sim_config, bit):
    sim = H.Simulator(sim_config(target="am261x"))
    write_word(sim, G_CFG, 1 << bit)
    assert read_word(sim, G_CFG) == 0


def test_pin_icssg_sgmii_mode_bit_is_writable(sim_config):
    # SGMII is supported only for PRU_ICSSG (SPRUIM2J Table 14-11357).
    sim = H.Simulator(sim_config(target="am243x"))
    write_word(sim, G_CFG, 0)
    write_word(sim, G_CFG, 1 << 16)
    assert read_word(sim, G_CFG) == 1 << 16


FW_G_CFG = """
    ldi32 r1, 0x33000
    lbbo &r2, r1, 0, 4
    ldi32 r6, 0xFFFFFFFF
    sbbo &r6, r1, 0, 4
    lbbo &r3, r1, 0, 4
    ldi  r12, 0x200
    sbbo &r2, r12, 0, 8
    halt
"""


@pytest.mark.parametrize("target,want", [("am261x", (0x1, 0x47F)), ("am62x", (0x1, 0x47F)),
                                         ("am243x", (0x10001, 0x10F7F))])
def test_firmware_reads_and_writes_g_cfg(sim_config, target, want):
    sim, core = make(sim_config, target)
    run_fw(core, FW_G_CFG)
    assert struct.unpack("<II", sim.memory.read(0x200, 8)[0]) == want


@pytest.mark.parametrize("target", ["am261x", "am243x", "am62x"])
def test_pin_g_cfg_rx_l2_g_en_switches_iet_mode_through_the_bus(sim_config, target):
    sim, core = make(sim_config, target, rxcfg=RX_ENABLE | CUT_PRE | L2_EN)
    assert not sim.mii_rt.rx[0].iet_mode
    write_word(sim, G_CFG, read_word(sim, G_CFG) | 4)
    assert sim.mii_rt.rx[0].iet_mode


# ---------------------------------------------------------------------------
# Backpressure condition in one place (open item 10)
# ---------------------------------------------------------------------------

# Measured on an LP-AM243 (ICSSG) and on an LP-AM261 (ICSSM): one port each, MII
# loopback in the PHY, 100 Mbit/s, two power-ups, five passes each.  Frame A is
# 44 bytes after the SFD (FCS included), frame B 100, frame C 40 (all below or
# around the 64 byte minimum; A and C are runts).  The two chips gave the same
# snapshot words in every case.  The tests below state each row of the table of
# docs/mii_rt_rx_families.md open item 10 and run for every target that uses the
# default receive model: AM64x is INFERRED from the LP-AM243, AM263x and AM62x
# from the LP-AM261.

A_N, B_N, C_N = 44, 100, 40
R31_FLAGS = 0x3FF80000
G0_FLAGS = 0x08100000                  # RX_EOF_ERROR | RX_EOF
G1_FLAGS = 0x28180000                  # + RX_MIN_FRM_CNT_ERR | RX_ERROR (runt)
G1_AFTER_DONE = 0x08080000             # EOF and MIN_FRM cleared, RX_ERROR and RX_EOF_ERROR stay
XOUT22 = "    ldi32 r11, 0x80000000\n    xout 22, &r11, 4\n    nop\n    nop\n"
L2_T = DEFAULT_TARGETS              # ICSSG and ICSSM: one code path


def l2_sim(sim_config, target, g_en):
    sim, core = make(sim_config, target, rxcfg=RX_ENABLE | CUT_PRE | L2_EN)
    write_word(sim, G_CFG, (read_word(sim, G_CFG) & ~4) | (4 if g_en else 0))
    return sim, core


def settle_on(sim, core, n_bytes_frames):
    """Queue frames, let the core see them all."""
    for n in n_bytes_frames:
        frame(sim, n)
    spin(core)
    run(core, 9000 + 2000 * len(n_bytes_frames))


def r31_flags(core):
    return H.r31(core) & R31_FLAGS


def l2_state(core):
    b0, st0, ptr = H.bank_image(core, 0)
    b1, st1, _ = H.bank_image(core, 1)
    return ptr, bytes(b0) + bytes(b1), bytes(st0) + bytes(st1)


def events(sim):
    return [name for name, _ in sim.mii_rt.rx[0].events]


def fw_then_spin(core, asm):
    """Run a few instructions, then idle (a halted core would not let time pass)."""
    assert core.load_asm(asm + H.SPIN) == []
    core.pc = 0
    run(core, 60)


def do_xout22(core):
    fw_then_spin(core, XOUT22)


def cmd_and_spin(core, value):
    H.cmd(core, value)
    run(core, 40)


@pytest.mark.parametrize("target", L2_T)
def test_second_frame_is_taken_without_release_when_g_en_is_0(sim_config, target):
    # Row 1, bit 0: a second frame without any release is taken, no RX_OVERFLOW
    # event, the pointer moves on (no hold).  MEASURED on an LP-AM243 and an
    # LP-AM261.
    sim, core = l2_sim(sim_config, target, 0)
    settle_on(sim, core, [A_N, B_N])
    assert H.bank_image(core, 0)[2] == (A_N + B_N) % 64
    assert "RX_OVERFLOW" not in events(sim)


@pytest.mark.parametrize("target", L2_T)
def test_second_frame_is_refused_without_release_when_g_en_is_1(sim_config, target):
    # Row 1, bit 1: refused, RX_OVERFLOW event, L2 state unchanged (hold).
    sim, core = l2_sim(sim_config, target, 1)
    settle_on(sim, core, [A_N])
    before = l2_state(core)
    assert before[0] == A_N
    for n in [B_N]:
        frame(sim, n)
    run(core, 9000)
    assert l2_state(core) == before
    assert "RX_OVERFLOW" in events(sim)


@pytest.mark.parametrize("target", L2_T)
def test_backpressure_has_one_switch(sim_config, target, monkeypatch):
    # The hold hangs on RxPath.backpressure_applies() alone: unpatched it follows
    # the bit, forcing it on holds with the bit at 0, forcing it off does not
    # hold with the bit at 1.
    from mii_rt.rx_path import RxPath
    for g_en in (0, 1):                  # unpatched: the bit decides
        sim, core = l2_sim(sim_config, target, g_en)
        settle_on(sim, core, [A_N, B_N])
        assert (H.bank_image(core, 0)[2] == A_N) is bool(g_en)
    for forced, g_en, holds in ((True, 0, True), (False, 1, False)):
        with monkeypatch.context() as m:
            m.setattr(RxPath, "backpressure_applies", lambda self, _f=forced: _f)
            sim, core = l2_sim(sim_config, target, g_en)
            settle_on(sim, core, [A_N, B_N])
            assert (H.bank_image(core, 0)[2] == A_N) is holds


def test_backpressure_condition_is_the_bit_and_not_the_older_profile(sim_config):
    from mii_rt.rx_path import RxPath
    sim, _ = l2_sim(sim_config, "am243x", 0)
    path = sim.mii_rt.rx[0]
    assert not path.backpressure_applies()
    write_word(sim, G_CFG, read_word(sim, G_CFG) | 4)
    assert path.backpressure_applies()
    sim = H.Simulator(sim_config(target="am261x"), mii_rx_profile="am335x")
    assert not sim.mii_rt.rx[0].backpressure_applies()       # no such bit there


@pytest.mark.parametrize("target", L2_T)
def test_r31_flags_after_one_frame(sim_config, target):
    # Row 5: R31 after a frame (runt, 44 bytes): 0x08100000 with the bit at 0,
    # 0x28180000 with the bit at 1.  No RX_SOF, RX_SFD.
    for g_en, want in ((0, G0_FLAGS), (1, G1_FLAGS)):
        sim, core = l2_sim(sim_config, target, g_en)
        settle_on(sim, core, [A_N])
        assert r31_flags(core) == want


@pytest.mark.parametrize("target", L2_T)
def test_l2_pointer_after_frames_is_the_frame_length_with_the_bit_at_0(sim_config, target):
    # Row 6, bit 0: 44 after frame A, 40 after frame C from a reset pointer.
    sim, core = l2_sim(sim_config, target, 0)
    settle_on(sim, core, [A_N])
    assert H.bank_image(core, 0)[2] == A_N
    cmd_and_spin(core, H.RESET)
    settle_on(sim, core, [C_N])
    assert H.bank_image(core, 0)[2] == C_N


@pytest.mark.parametrize("target", L2_T)
def test_known_gap_l2_layout_with_the_bit_at_1_is_not_modelled(sim_config, target):
    # Row 6, bit 1: the chip's write pointer was 24 after frame A and 2 after
    # frame C (from a reset pointer), with the tail of the frame at the bottom of
    # the bank and R10 and up holding meta data.  No rule explains 24 and 2 from
    # 44 and 40 bytes; the model keeps the plain ring: 44 and 40.  Pins the
    # difference so that a change of it is noticed.
    sim, core = l2_sim(sim_config, target, 1)
    settle_on(sim, core, [A_N])
    assert H.bank_image(core, 0)[2] == A_N != 24
    cmd_and_spin(core, H.RESET)
    settle_on(sim, core, [C_N])
    assert H.bank_image(core, 0)[2] == C_N != 2


@pytest.mark.parametrize("target", L2_T)
def test_xout22_with_the_bit_at_1_rewinds_and_releases_and_keeps_the_data(sim_config, target):
    # Row 2, bit 1: pointer 0, R31 0x28180000 -> 0x08080000, old data bytes stay,
    # the words R10:R13 (meta data with the bit at 1) read zero afterwards, hold
    # released (frame C lands from 0).  Both chips: MEASURED.  What the status
    # array holds is not observable with the bit at 1 and is not claimed.
    sim, core = l2_sim(sim_config, target, 1)
    settle_on(sim, core, [A_N])
    data = l2_state(core)[1]
    assert r31_flags(core) == G1_FLAGS
    assert any(l2_state(core)[2])            # the words are not zero to start with
    do_xout22(core)
    ptr, data_after, status_after = l2_state(core)
    assert ptr == 0
    assert data_after == data
    assert status_after == bytes(len(status_after))
    assert r31_flags(core) == G1_AFTER_DONE
    frame(sim, C_N)
    run(core, 9000)
    assert H.bank_image(core, 0)[2] == C_N


@pytest.mark.parametrize("target", L2_T)
def test_xout22_with_the_bit_at_0_changes_nothing(sim_config, target):
    # Row 2, bit 0: pointer stays (44), R31 stays 0x08100000, the next frame
    # continues behind it.
    sim, core = l2_sim(sim_config, target, 0)
    settle_on(sim, core, [A_N])
    before = l2_state(core)
    do_xout22(core)
    assert l2_state(core) == before
    assert r31_flags(core) == G0_FLAGS
    frame(sim, C_N)
    run(core, 9000)
    assert H.bank_image(core, 0)[2] == (A_N + C_N) % 64


@pytest.mark.parametrize("target", L2_T)
def test_reset_with_the_bit_at_1_releases_the_hold_like_done(sim_config, target):
    # Row 3, bit 1: pointer 0, R31 -> 0x08080000 (the same word as after XOUT 22),
    # hold released; the reset also empties the data bytes.
    sim, core = l2_sim(sim_config, target, 1)
    settle_on(sim, core, [A_N])
    cmd_and_spin(core, H.RESET)
    assert H.bank_image(core, 0)[2] == 0
    assert r31_flags(core) == G1_AFTER_DONE
    assert l2_state(core)[1] == bytes(64)
    frame(sim, C_N)
    run(core, 9000)
    assert H.bank_image(core, 0)[2] == C_N


@pytest.mark.parametrize("target", L2_T)
def test_reset_with_the_bit_at_0_keeps_the_flags(sim_config, target):
    # Row 3, bit 0: pointer 0, R31 stays 0x08100000.
    sim, core = l2_sim(sim_config, target, 0)
    settle_on(sim, core, [A_N])
    cmd_and_spin(core, H.RESET)
    assert H.bank_image(core, 0)[2] == 0
    assert r31_flags(core) == G0_FLAGS


@pytest.mark.parametrize("target", L2_T)
def test_eof_clr_with_the_bit_at_0_clears_both_flags_and_keeps_the_pointer(sim_config, target):
    # Row 4, bit 0: R31 0x08100000 -> 0, pointer stays.
    sim, core = l2_sim(sim_config, target, 0)
    settle_on(sim, core, [A_N])
    cmd_and_spin(core, H.EOF_CLR)
    assert r31_flags(core) == 0
    assert H.bank_image(core, 0)[2] == A_N


@pytest.mark.parametrize("target", L2_T)
def test_eof_clr_with_the_bit_at_1_keeps_the_hold_and_rx_eof_error(sim_config, target):
    # Row 4, bit 1: R31 0x28180000 -> 0x28080000 (RX_EOF_ERROR stays while
    # RX_ERROR is set), the hold is NOT released: frame C is refused.
    sim, core = l2_sim(sim_config, target, 1)
    settle_on(sim, core, [A_N])
    cmd_and_spin(core, H.EOF_CLR)
    assert r31_flags(core) == 0x28080000
    before = l2_state(core)
    frame(sim, C_N)
    run(core, 9000)
    assert l2_state(core) == before
    assert "RX_OVERFLOW" in events(sim)


@pytest.mark.parametrize("target", L2_T)
def test_xout22_only_acts_on_bit_31_of_r11(sim_config, target):
    # ID 22 is the RX_L2_DONE register: R11 bit 31.  Other words do nothing; a
    # transfer that starts at R10 and covers R11 counts.
    sim, core = l2_sim(sim_config, target, 1)
    settle_on(sim, core, [A_N])
    fw_then_spin(core, "    ldi32 r11, 0x7FFFFFFF\n    xout 22, &r11, 4\n    ldi32 r10, 0xFFFFFFFF\n    xout 22, &r10, 4\n")
    assert H.bank_image(core, 0)[2] == A_N
    fw_then_spin(core, "    ldi32 r10, 0\n    ldi32 r11, 0x80000000\n    xout 22, &r10, 8\n")
    assert H.bank_image(core, 0)[2] == 0


@pytest.mark.parametrize("target", ICSSM_TARGETS)
def test_xout22_on_icssm_reaches_the_receiver(sim_config, target):
    # Changed: this test used to say that ICSSM has no ID 22, from SPRUJB6B
    # Table 7-35.  The LP-AM261 answers the transfer and acts on it (MEASURED);
    # the manual does not list the ID.  AM263x and AM62x: INFERRED.
    sim, core = l2_sim(sim_config, target, 1)
    settle_on(sim, core, [A_N])
    do_xout22(core)
    assert H.bank_image(core, 0)[2] == 0
    assert sim.mii_rt.rx[0].l2_done_count == 1


@pytest.mark.parametrize("target", ICSSM_TARGETS)
def test_icssm_reset_value_of_g_cfg_is_the_measured_one_and_the_hold_is_off(sim_config, target):
    # MEASURED on an LP-AM261 before any PRU ran: ICSS_G_CFG reads 1h, so RX_L2_G_EN
    # is 0 and there is no hold at reset.
    sim, core = make(sim_config, target, rxcfg=RX_ENABLE | CUT_PRE | L2_EN)
    assert read_word(sim, G_CFG) == 1
    assert not sim.mii_rt.rx[0].backpressure_applies()



# ---------------------------------------------------------------------------
# Profile and target must fit
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("profile", OLDER)
def test_older_profile_on_am62x_behaves_as_on_am261x(sim_config, profile):
    # The profile replaces the receive model only; AM62x takes it like AM261x.
    sim = H.Simulator(sim_config(target="am62x"), mii_rx_profile=profile)
    assert sim.mii_rt.rx_profile == profile
    assert sim.mii_rt.family == "icssm"
    _check_r31(sim_config, "am62x", profile)


def test_pin_profile_names_are_checked_on_am62x(sim_config):
    with pytest.raises(ValueError, match="rx_profile"):
        H.Simulator(sim_config(target="am62x"), mii_rx_profile="nope")


def test_pin_am62x_default_profile_is_still_accepted(sim_config):
    H.Simulator(sim_config(target="am62x"), mii_rx_profile="default")


def test_constructor_doc_says_the_profile_replaces_only_the_receive_model():
    doc = H.Simulator.__init__.__doc__
    assert "receive" in doc and "stay those of the chosen target" in doc
    assert "ValueError" not in doc and "AM62x" not in doc


@pytest.mark.parametrize("profile", OLDER)
def test_older_system_events_are_the_default_numbers(sim_config, profile):
    # SPRUHL7I Table 30-49 (index + 32), same numbers as SPRUIM2J Table 6-113.
    sim, core = make(sim_config, "am261x", profile)
    frame(sim, GOOD_N)
    spin(core)
    H.run_until(core, lambda: H.r31(core) & RX_EOF)
    assert {35, 34, 42} <= set(sim.intc.raised)
