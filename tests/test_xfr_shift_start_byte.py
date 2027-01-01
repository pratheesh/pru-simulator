"""Shifted scratchpad transfers (XFR_SHIFT_EN) with a byte-offset operand.

Every expected word below was measured on an AM335x PRU0 (BeagleBone Black,
scratchpad bank 10, shift R0 = 4, 3 runs, identical): a byte keeps its
position within the word, a transfer that runs past a register continues at
byte 0 of the next register's slot and wraps from slot 29 to slot 0, and the
shift is read from R0 once, before the transfer. The shifted path is shared
by every target, so the same words are asserted on each. XCHG could not be
measured there (AM335x XCHG on a bank does not write it); its mapping is
assumed to be the XIN/XOUT one. TI issue #144.
"""
from pathlib import Path

import pytest

from simulator import Simulator

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = [str(ROOT / "config" / f"memory_{t}.cfg") for t in ("am243x", "am261x", "am62x")]
IDS = ["am243x", "am261x", "am62x"]
BANK = 10


def _pattern(k):
    # slot k holds bytes k, k+0x40, k+0x80, k+0xC0, low byte first
    return bytes((k, k + 0x40, k + 0x80, k + 0xC0))


def _run(config, body, bank=None):
    sim = Simulator(config)
    sim.xfr.xout(BANK, 0, bank if bank is not None else bytes(120))
    sim.xfr.xfr_shift_en = True
    assert sim.load("pru0", "\n".join(["ldi r0, 4", *body, "halt"])) == []
    sim.step("pru0", 200)
    assert sim.cores["pru0"].halted and sim.cores["pru0"].fault is None
    return sim


def _slots(sim):
    raw = sim.xfr.xin(BANK, 0, 120)
    return {k: int.from_bytes(raw[4 * k:4 * k + 4], "little")
            for k in range(30) if raw[4 * k:4 * k + 4] != bytes(4)}


PATTERN = b"".join(_pattern(k) for k in range(30))


@pytest.mark.parametrize("config", CONFIGS, ids=IDS)
@pytest.mark.parametrize("op,slots", [
    ("xout 10, &r5.b1, 1", {9: 0x00002200}),
    ("xout 10, &r5.b2, 4", {9: 0x44330000, 10: 0x00006655}),
    ("xout 10, &r25.b2, 4", {29: 0x44330000, 0: 0x00006655}),   # wraps 29 -> 0
])
def test_shifted_xout_keeps_the_start_byte(config, op, slots):
    sim = _run(config, ["ldi32 r5, 0x44332211", "ldi32 r6, 0x88776655",
                        "ldi32 r25, 0x44332211", "ldi32 r26, 0x88776655", op])
    assert _slots(sim) == slots


@pytest.mark.parametrize("config", CONFIGS, ids=IDS)
@pytest.mark.parametrize("op,first,words", [
    ("xin 10, &r5.b1, 1", 5, [0x00004900, 0]),
    ("xin 10, &r5.b2, 4", 5, [0xC9890000, 0x00004A0A]),
    ("xin 10, &r25.b2, 4", 25, [0xDD9D0000, 0x00004000]),       # wraps 29 -> 0
])
def test_shifted_xin_keeps_the_start_byte(config, op, first, words):
    sim = _run(config, [f"zero &r{first}, 8", op], PATTERN)
    regs = sim.registers("pru0")
    assert [regs[first], regs[first + 1]] == words
    assert sim.xfr.xin(BANK, 0, 120) == PATTERN


@pytest.mark.parametrize("config", CONFIGS, ids=IDS)
def test_shifted_xin_into_r0_takes_the_shift_once(config):
    bank = bytearray(PATTERN)
    bank[16:20] = (0x0A).to_bytes(4, "little")        # slot 4: would shift by 10
    sim = _run(config, ["zero &r1, 8", "xin 10, &r0, 12"], bytes(bank))
    regs = sim.registers("pru0")
    assert [regs[0], regs[1], regs[2]] == [0x0000000A, 0xC5854505, 0xC6864606]


# XCHG: assumed to follow the measured XIN/XOUT mapping (see the docstring).
@pytest.mark.parametrize("config", CONFIGS, ids=IDS)
def test_shifted_xchg_keeps_the_start_byte(config):
    sim = _run(config, ["ldi32 r25, 0x44332211", "ldi32 r26, 0x88776655",
                        "xchg 10, &r25.b2, 4"], PATTERN)
    regs = sim.registers("pru0")
    assert [regs[25], regs[26]] == [0xDD9D2211, 0x88774000]
    slots = _slots(sim)
    assert slots[29] == 0x44335D1D and slots[0] == 0xC0806655
    assert all(slots[k] == int.from_bytes(_pattern(k), "little") for k in range(1, 29))


@pytest.mark.parametrize("config", CONFIGS, ids=IDS)
@pytest.mark.parametrize("op,word,slot", [
    ("xchg 10, &r25.b1, 1", 0x44335D11, 0xDD9D221D),
    ("xchg 10, &r25.b1, 2", 0x449D5D11, 0xDD33221D),
])
def test_shifted_xchg_inside_one_word_keeps_the_start_byte(config, op, word, slot):
    sim = _run(config, ["ldi32 r25, 0x44332211", op], PATTERN)
    assert sim.registers("pru0")[25] == word
    expected = {k: int.from_bytes(_pattern(k), "little") for k in range(30)}
    expected[29] = slot
    assert _slots(sim) == expected

@pytest.mark.parametrize("config", CONFIGS, ids=IDS)
def test_shifted_xchg_into_r0_takes_the_shift_once(config):
    bank = bytearray(PATTERN)
    bank[16:20] = (0x0A).to_bytes(4, "little")
    sim = _run(config, ["ldi32 r1, 0x11111111", "ldi32 r2, 0x22222222",
                        "xchg 10, &r0, 12"], bytes(bank))
    regs = sim.registers("pru0")
    assert [regs[0], regs[1], regs[2]] == [0x0000000A, 0xC5854505, 0xC6864606]
    slots = _slots(sim)
    assert (slots[4], slots[5], slots[6]) == (4, 0x11111111, 0x22222222)


# Without the shift, byte-offset transfers were already right and stay so.
@pytest.mark.parametrize("config", CONFIGS, ids=IDS)
def test_unshifted_byte_offset_is_unchanged(config):
    sim = Simulator(config)
    assert sim.load("pru0", "ldi32 r5, 0x44332211\nxout 10, &r5.b1, 2\nhalt") == []
    sim.step("pru0", 50)
    assert _slots(sim) == {5: 0x00332200}


# A length past the register file (a register can supply one) stops at R31.
def test_shifted_chunks_stop_at_the_register_file():
    sim = Simulator(CONFIGS[0])
    chunks = sim.cores["pru0"]._shifted_chunks(28, 2, 1 << 32)
    assert chunks[0][:2] == (28, 2)
    assert chunks[-1][0] == 31 and len(chunks) == 4
