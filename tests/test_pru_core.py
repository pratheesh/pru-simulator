"""Tests for core/pru_core.py — PRU Core execution engine."""

import logging

import pytest

from core.pru_core import PRUCore, UnsupportedXFRError
from mem.memory_bus import MemoryBus
from mem.regions import MemoryRegion
from xfr.xfr_bus import XFRBus
from pru_io.io_port import IOPort


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_core(asm: str) -> PRUCore:
    """Create a PRUCore loaded with *asm* and a small DRAM region."""
    mem = MemoryBus()
    mem.add_region(MemoryRegion("DRAM0", 0x0000, 0x2000, 2, 1, 0))
    xfr = XFRBus()
    io = IOPort()
    core = PRUCore("PRU0", mem, xfr, io)
    errors = core.load_asm(asm)
    assert errors == [], f"Assembly errors: {errors}"
    return core


def run_to_halt(core: PRUCore, max_steps: int = 1000) -> None:
    """Run the core until halted or max_steps exceeded."""
    core.run(max_steps)


def reg(core: PRUCore, n: int) -> int:
    """Return the full 32-bit value of register Rn."""
    return core.registers.read_full(n)


def core_warnings(caplog) -> list[str]:
    """Warnings emitted by the core itself, excluding lower-level bus logging."""
    return [r.getMessage() for r in caplog.records if r.name == "core.pru_core"]


def test_unmodelled_xfr_keeps_hardware_zero_semantics_and_is_recorded(caplog):
    """An unconnected broadside ID reads zeros on hardware; it must here too.

    The simulator's job is to make the event visible, not to invent a trap the
    silicon does not have -- so the run continues, and the record is what tells
    a caller the result came from an unmodelled widget rather than a real one.
    """
    core = make_core("ldi r2, 0x1234\nxin 199, &r2, 4\nxin 199, &r2, 4\nhalt\n")
    with caplog.at_level(logging.WARNING, logger="core.pru_core"):
        run_to_halt(core)
    assert reg(core, 2) == 0
    record = core.unsupported_xfr[199]
    assert record["core"] == "PRU0"
    assert record["opcodes"] == ["XIN"]
    assert record["count"] == 2
    assert record["first_pc"] == 1
    # Warned once per device ID, not once per transfer.
    assert len(core_warnings(caplog)) == 1


def test_unmodelled_xout_is_a_no_op_and_does_not_halt_the_run():
    """XOUT to an unconnected ID is ignored on hardware; the run must survive it."""
    core = make_core("ldi r2, 0x1234\nxout 199, &r2, 4\nhalt\n")
    run_to_halt(core)
    assert core.halted
    assert reg(core, 2) == 0x1234
    assert core.unsupported_xfr[199]["opcodes"] == ["XOUT"]


def test_registered_scratchpad_is_not_reported_as_unmodelled():
    """Guard against the diagnostic misclassifying a device the bus does model."""
    core = make_core("ldi r2, 0x1234\nxout 10, &r2, 4\n"
                     "ldi r2, 0\nxin 10, &r2, 4\nhalt\n")
    core.strict_unsupported_xfr = True   # a false positive would raise here
    run_to_halt(core)
    assert reg(core, 2) == 0x1234
    assert core.unsupported_xfr == {}


def test_reset_clears_the_unsupported_xfr_record():
    core = make_core("xin 199, &r2, 4\nhalt\n")
    run_to_halt(core)
    assert 199 in core.unsupported_xfr
    core.reset()
    assert core.unsupported_xfr == {}


@pytest.mark.parametrize("opcode", ["xin", "xout", "xchg"])
def test_strict_mode_fails_the_run_on_an_unmodelled_device(opcode: str):
    """Opt-in oracle check: a caller can demand a failure instead of zero data.

    199 (not 96-99, now the XFR2VBUS RD_ID0/RD_ID1/WR_ID0/WR_ID1 range
    0x60-0x63) is picked to stay genuinely unmodelled.
    """
    core = make_core(f"{opcode} 199, &r2, 4\nhalt\n")
    core.strict_unsupported_xfr = True
    with pytest.raises(UnsupportedXFRError,
                       match=rf"{opcode.upper()} XFR device ID 199 \(0xC7\)"
                             rf".*4 byte\(s\).*R2\.b0"):
        core.run(4)
    assert core.unsupported_xfr[199]["opcodes"] == [opcode.upper()]


# ---------------------------------------------------------------------------
# LDI — load immediate
# ---------------------------------------------------------------------------

class TestLDI:
    def test_ldi_basic(self):
        core = make_core("ldi r0, 42\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 42

    def test_ldi_hex(self):
        core = make_core("ldi r3, 0xFF\nhalt\n")
        run_to_halt(core)
        assert reg(core, 3) == 255

    def test_ldi_zero(self):
        core = make_core("ldi r5, 0\nhalt\n")
        run_to_halt(core)
        assert reg(core, 5) == 0

    def test_ldi_large(self):
        core = make_core("ldi r1, 65535\nhalt\n")
        run_to_halt(core)
        assert reg(core, 1) == 65535


# ---------------------------------------------------------------------------
# MOV
# ---------------------------------------------------------------------------

class TestMOV:
    def test_mov_register_to_register(self):
        core = make_core("ldi r1, 77\nmov r0, r1\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 77

    def test_mov_immediate(self):
        core = make_core("mov r2, 99\nhalt\n")
        run_to_halt(core)
        assert reg(core, 2) == 99


# ---------------------------------------------------------------------------
# ADD
# ---------------------------------------------------------------------------

class TestADD:
    def test_add_immediate(self):
        core = make_core("ldi r1, 10\nadd r0, r1, 5\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 15

    def test_add_register(self):
        core = make_core("ldi r1, 10\nldi r2, 20\nadd r0, r1, r2\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 30

    def test_add_carry_set(self):
        core = make_core("ldi32 r1, 0xFFFFFFFF\nadd r0, r1, 1\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 0
        assert core.registers.carry is True

    def test_ldi32_malformed_hex_rejected(self):
        mem = MemoryBus()
        mem.add_region(MemoryRegion("DRAM0", 0x0000, 0x2000, 2, 1, 0))
        core = PRUCore("PRU0", mem, XFRBus(), IOPort())
        errors = core.load_asm("ldi32 r2, 0xabcv1234\nhalt\n")
        assert errors != []

    def test_add_no_carry(self):
        core = make_core("ldi r1, 10\nadd r0, r1, 5\nhalt\n")
        run_to_halt(core)
        assert core.registers.carry is False


# ---------------------------------------------------------------------------
# SUB
# ---------------------------------------------------------------------------

class TestSUB:
    def test_sub_basic(self):
        core = make_core("ldi r1, 50\nsub r0, r1, 20\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 30

    def test_sub_underflow(self):
        core = make_core("ldi r1, 5\nsub r0, r1, 10\nhalt\n")
        run_to_halt(core)
        # 5 - 10 wraps around to 0xFFFFFFFB
        assert reg(core, 0) == (5 - 10) & 0xFFFFFFFF
        assert core.registers.carry is False  # borrow → carry clear


# ---------------------------------------------------------------------------
# ADC / SUC / RSB / RSC
# ---------------------------------------------------------------------------

class TestArithWithCarry:
    def test_adc(self):
        # Set carry by overflow, then use ADC
        core = make_core(
            "ldi32 r1, 0xFFFFFFFF\n"
            "add r0, r1, 1\n"   # sets carry
            "ldi r2, 5\n"
            "adc r3, r2, 0\n"   # r3 = 5 + 0 + carry(1) = 6
            "halt\n"
        )
        run_to_halt(core)
        assert reg(core, 3) == 6

    def test_rsb(self):
        core = make_core("ldi r1, 10\nldi r2, 30\nrsb r0, r1, r2\nhalt\n")
        run_to_halt(core)
        # rsb: src2 - src1 = 30 - 10 = 20
        assert reg(core, 0) == 20


# ---------------------------------------------------------------------------
# AND / OR / XOR / NOT
# ---------------------------------------------------------------------------

class TestLogic:
    def test_and(self):
        core = make_core("ldi r1, 0xFF\nldi r2, 0x0F\nand r0, r1, r2\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 0x0F

    def test_or(self):
        core = make_core("ldi r1, 0xF0\nldi r2, 0x0F\nor r0, r1, r2\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 0xFF

    def test_xor(self):
        core = make_core("ldi r1, 0xFF\nldi r2, 0x0F\nxor r0, r1, r2\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 0xF0

    def test_not(self):
        core = make_core("ldi r1, 0\nnot r0, r1\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 0xFFFFFFFF


# ---------------------------------------------------------------------------
# LSL / LSR
# ---------------------------------------------------------------------------

class TestShift:
    def test_lsl(self):
        core = make_core("ldi r1, 1\nlsl r0, r1, 4\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 16

    def test_lsr(self):
        core = make_core("ldi r1, 256\nlsr r0, r1, 4\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 16

    def test_lsl_overflow_masked(self):
        core = make_core("ldi32 r1, 0x80000000\nlsl r0, r1, 1\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 0


# ---------------------------------------------------------------------------
# SET / CLR bit operations
# ---------------------------------------------------------------------------

class TestBitOps:
    def test_set_bit(self):
        core = make_core("ldi r1, 0\nset r0, r1, 3\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 8

    def test_clr_bit(self):
        core = make_core("ldi r1, 0xFF\nclr r0, r1, 3\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 0xFF & ~8

    def test_lmbd_finds_bit(self):
        core = make_core("ldi r1, 0x10\nlmbd r0, r1, 1\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 4  # bit 4 is the leftmost 1

    def test_min(self):
        core = make_core("ldi r1, 10\nldi r2, 20\nmin r0, r1, r2\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 10

    def test_max(self):
        core = make_core("ldi r1, 10\nldi r2, 20\nmax r0, r1, r2\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 20


# ---------------------------------------------------------------------------
# QBA — unconditional branch
# ---------------------------------------------------------------------------

class TestQBA:
    def test_qba_jumps_over_instruction(self):
        asm = (
            "qba skip\n"
            "ldi r0, 99\n"  # should be skipped
            "skip:\n"
            "ldi r1, 42\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) == 0    # skipped
        assert reg(core, 1) == 42

    def test_qba_loops(self):
        asm = (
            "ldi r0, 0\n"
            "ldi r1, 0\n"
            "top:\n"
            "add r0, r0, 1\n"
            "qbeq done, r0, 3\n"
            "qba top\n"
            "done:\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) == 3


# ---------------------------------------------------------------------------
# QBEQ — conditional branch equal
# ---------------------------------------------------------------------------

class TestQBEQ:
    def test_qbeq_taken(self):
        asm = (
            "ldi r1, 5\n"
            "qbeq done, r1, 5\n"
            "ldi r0, 99\n"   # should be skipped
            "done:\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) == 0

    def test_qbeq_not_taken(self):
        asm = (
            "ldi r1, 5\n"
            "qbeq done, r1, 6\n"
            "ldi r0, 99\n"   # should execute
            "done:\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) == 99

    def test_qbne_taken(self):
        asm = (
            "ldi r1, 5\n"
            "qbne done, r1, 6\n"   # 6 != 5, taken
            "ldi r0, 99\n"
            "done:\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) == 0

    def test_qbgt_taken(self):
        asm = (
            "ldi r1, 3\n"
            "qbgt done, r1, 1\n"   # op_val=1 > reg_val=3? No; but qbgt: op_val > reg_val
            "ldi r0, 77\n"
            "done:\n"
            "halt\n"
        )
        # qbgt: op_val(1) > reg_val(3)? No → not taken → r0=77
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) == 77

    def test_qbgt_taken_correct(self):
        asm = (
            "ldi r1, 3\n"
            "qbgt done, r1, 5\n"   # op_val=5 > reg_val=3? Yes → taken
            "ldi r0, 77\n"
            "done:\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) == 0

    def test_qbbs_bit_set(self):
        asm = (
            "ldi r1, 0x08\n"   # bit 3 set
            "qbbs done, r1, 3\n"
            "ldi r0, 55\n"
            "done:\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) == 0  # branch taken

    def test_qbbc_bit_clear(self):
        asm = (
            "ldi r1, 0\n"   # bit 3 clear
            "qbbc done, r1, 3\n"
            "ldi r0, 55\n"
            "done:\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) == 0  # branch taken


# ---------------------------------------------------------------------------
# HALT
# ---------------------------------------------------------------------------

class TestHALT:
    def test_halt_stops_execution(self):
        asm = "ldi r0, 10\nhalt\nldi r0, 99\n"
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) == 10
        assert core.halted is True

    def test_step_after_halt_does_nothing(self):
        core = make_core("halt\n")
        core.step()
        assert core.halted is True
        cycles_after_halt = core.counters.cycles
        core.step()
        assert core.counters.cycles == cycles_after_halt


# ---------------------------------------------------------------------------
# Cycle counter
# ---------------------------------------------------------------------------

class TestCycleCounter:
    def test_counter_increments_per_step(self):
        core = make_core("ldi r0, 1\nldi r1, 2\nhalt\n")
        run_to_halt(core)
        # 3 instructions: ldi r0, ldi r1, halt
        assert core.counters.instruction_count == 3

    def test_counter_starts_at_zero(self):
        core = make_core("halt\n")
        assert core.counters.cycles == 0

    def test_counter_after_one_step(self):
        core = make_core("ldi r0, 5\nhalt\n")
        core.step()
        assert core.counters.cycles == 1


# ---------------------------------------------------------------------------
# Memory stall cycles
# ---------------------------------------------------------------------------

class TestMemoryStalls:
    def test_memory_stalls_added(self):
        asm = (
            "ldi r1, 0x100\n"     # base address
            "sbbo &r2, r1, 0, 4\n"  # write 4 bytes
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        # stall_cycles should be > 0 because region has write_latency=1
        assert core.counters.stall_cycles > 0

    def test_sbbo_lbbo_roundtrip(self):
        asm = (
            "ldi32 r2, 0xABCD1234\n"  # data to store
            "ldi r1, 0x100\n"          # address
            "sbbo &r2, r1, 0, 4\n"     # store r2 to mem[0x100]
            "ldi r2, 0\n"              # clear r2
            "lbbo &r3, r1, 0, 4\n"     # load from mem[0x100] into r3
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 3) == 0xABCD1234

    def test_sbbo_lbbo_multiple_regs(self):
        asm = (
            "ldi32 r2, 0x11223344\n"
            "ldi32 r3, 0x55667788\n"
            "ldi r1, 0x200\n"
            "sbbo &r2, r1, 0, 8\n"    # store 8 bytes: r2 and r3
            "ldi r2, 0\n"
            "ldi r3, 0\n"
            "lbbo &r4, r1, 0, 8\n"    # load 8 bytes into r4, r5
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 4) == 0x11223344
        assert reg(core, 5) == 0x55667788


# ---------------------------------------------------------------------------
# XFR operations
# ---------------------------------------------------------------------------

class TestXFR:
    def test_xout_xin_roundtrip(self):
        asm = (
            "ldi32 r2, 0xDEADBEEF\n"
            "xout 10, &r2, 4\n"        # write r2 to scratchpad bank0
            "ldi r2, 0\n"
            "xin 10, &r2, 4\n"         # read back into r2
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 2) == 0xDEADBEEF

    def test_xchg(self):
        asm = (
            "ldi32 r2, 0xAAAAAAAA\n"
            "xout 11, &r2, 4\n"         # write to bank1
            "ldi32 r2, 0xBBBBBBBB\n"
            "xchg 11, &r2, 4\n"         # exchange: old(0xAAAA) → r2, new(0xBBBB) → pad
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 2) == 0xAAAAAAAA


# ---------------------------------------------------------------------------
# R30 / R31 I/O port
# ---------------------------------------------------------------------------

class TestIOPort:
    def test_write_r30_updates_gpo(self):
        core = make_core("ldi r30, 0xAB\nhalt\n")
        run_to_halt(core)
        assert core.io_port.gpo == 0xAB

    def test_ldi_r30_all_pins(self):
        core = make_core("ldi32 r30, 0xFFFFF\nhalt\n")
        run_to_halt(core)
        assert core.io_port.gpo == 0xFFFFF

    def test_read_r31_gets_gpi(self):
        asm = "mov r0, r31\nhalt\n"
        core = make_core(asm)
        core.io_port.set_gpi_pin(5, True)   # set GPI pin 5
        run_to_halt(core)
        assert reg(core, 0) == (1 << 5)

    def test_r31_reads_current_gpi(self):
        asm = "mov r0, r31\nhalt\n"
        core = make_core(asm)
        core.io_port.set_gpi_word(0x3FF)
        run_to_halt(core)
        assert reg(core, 0) == 0x3FF


# ---------------------------------------------------------------------------
# ZERO / FILL
# ---------------------------------------------------------------------------

class TestZeroFill:
    def test_zero_register(self):
        asm = (
            "ldi32 r2, 0xFFFFFFFF\n"
            "zero &r2, 4\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 2) == 0

    def test_fill_register(self):
        asm = (
            "ldi r2, 0\n"
            "fill &r2, 4\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 2) == 0xFFFFFFFF

    def test_zero_multiple_regs(self):
        asm = (
            "ldi32 r2, 0x12345678\n"
            "ldi32 r3, 0xABCDEF01\n"
            "zero &r2, 8\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 2) == 0
        assert reg(core, 3) == 0


# ---------------------------------------------------------------------------
# LOOP instruction
# ---------------------------------------------------------------------------

class TestLOOP:
    def test_loop_executes_count_times(self):
        asm = (
            "ldi r0, 0\n"
            "ldi r1, 3\n"
            "loop end, r1\n"
            "add r0, r0, 1\n"
            "end:\n"
            "halt\n"
        )
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) == 3

    # TI pru-simulator issue #133. PRU Assembly Instruction User Guide
    # (SPRUIJ2), Hardware Loop Assist (LOOP): "When the loop count is set
    # from a register, only the 16 LS bits are used (regardless of the field
    # size). If this 16-bit value is zero, the instruction jumps directly to
    # the end of loop." Expected
    # values are hand-derived from that rule, not read from the model: body
    # "add r0,r0,1" runs N times for count N. The 1-cycle cost of a skipped
    # LOOP is an assumption, not checked on silicon.
    def test_loop_immediate_zero_skips_body(self):
        # An immediate 0 is accepted by the simulator but is not assemblable
        # on silicon (immediate range 1-256).
        core = make_core(
            "ldi r0, 0\n"
            "loop end, 0\n"
            "add r0, r0, 1\n"
            "end:\n"
            "halt\n"
        )
        run_to_halt(core)
        assert reg(core, 0) == 0

    def test_loop_register_zero_skips_body(self):
        core = make_core(
            "ldi r0, 0\n"
            "ldi r1, 0\n"
            "loop end, r1\n"
            "add r0, r0, 1\n"
            "end:\n"
            "halt\n"
        )
        run_to_halt(core)
        assert reg(core, 0) == 0

    def test_loop_register_one_runs_body_once(self):
        core = make_core(
            "ldi r0, 0\n"
            "ldi r1, 1\n"
            "loop end, r1\n"
            "add r0, r0, 1\n"
            "end:\n"
            "halt\n"
        )
        run_to_halt(core)
        assert reg(core, 0) == 1

    def test_loop_register_0x10000_skips_body(self):
        # Only the 16 low bits of a register count are used: 0x10000 -> 0.
        core = make_core(
            "ldi r0, 0\n"
            "ldi32 r1, 0x10000\n"
            "loop end, r1\n"
            "add r0, r0, 1\n"
            "end:\n"
            "halt\n"
        )
        run_to_halt(core)
        assert reg(core, 0) == 0

    def test_loop_register_0x10001_runs_body_once(self):
        # 0x10001 -> low 16 bits = 1.
        core = make_core(
            "ldi r0, 0\n"
            "ldi32 r1, 0x10001\n"
            "loop end, r1\n"
            "add r0, r0, 1\n"
            "end:\n"
            "halt\n"
        )
        run_to_halt(core)
        assert reg(core, 0) == 1

    def test_loop_register_count_uses_all_16_low_bits(self):
        # Counts between 0x100 and 0xFFFF run the body exactly that many
        # times, so a mask narrower than 16 bits (0xFF, 0x7FFF) is caught.
        # The helper's default step budget is too small for these loops.
        for count in (0x100, 0x1234, 0x8001, 0xFFFF):
            core = make_core(
                "ldi r0, 0\n"
                f"ldi32 r1, {count:#x}\n"
                "loop end, r1\n"
                "add r0, r0, 1\n"
                "end:\n"
                "halt\n"
            )
            core.run(count * 2 + 100)
            assert reg(core, 0) == count, hex(count)

    def test_loop_register_count_high_half_is_ignored(self):
        # The upper 16 bits are dropped before use: 0xABCD0100 -> 0x100.
        core = make_core(
            "ldi r0, 0\n"
            "ldi32 r1, 0xABCD0100\n"
            "loop end, r1\n"
            "add r0, r0, 1\n"
            "end:\n"
            "halt\n"
        )
        core.run(1000)
        assert reg(core, 0) == 0x100

    def test_loop_zero_costs_one_cycle_for_the_loop_instruction(self):
        # ldi, ldi, loop, halt = 4 instructions; the skipped body adds none.
        core = make_core(
            "ldi r0, 0\n"
            "ldi r1, 0\n"
            "loop end, r1\n"
            "add r0, r0, 1\n"
            "add r0, r0, 1\n"
            "end:\n"
            "halt\n"
        )
        run_to_halt(core)
        assert core.counters.cycles == 4

    def test_loop_nested_inner_zero(self):
        # Outer runs 3 times; inner count 0 each time, so its body never
        # runs (r2 stays 0) while the outer body tail runs 3 times (r0 == 3).
        core = make_core(
            "ldi r0, 0\n"
            "ldi r2, 0\n"
            "ldi r3, 3\n"
            "ldi r4, 0\n"
            "loop outer_end, r3\n"
            "loop inner_end, r4\n"
            "add r2, r2, 1\n"
            "inner_end:\n"
            "add r0, r0, 1\n"
            "outer_end:\n"
            "halt\n"
        )
        run_to_halt(core)
        assert reg(core, 2) == 0
        assert reg(core, 0) == 3

    def test_loop_inner_and_outer_share_end_label(self):
        # Both LOOPs name the same end label. The inner count is 0, so it
        # jumps to the shared end; the end-of-loop check then counts the
        # outer loop, which re-enters the inner LOOP, 3 passes in all. The
        # body never runs (r0 stays 0). Cycles, counted by hand: 3 ldi +
        # outer loop + 3 inner loop passes + halt = 8. Must terminate.
        core = make_core(
            "ldi r0, 0\n"
            "ldi r3, 3\n"
            "ldi r4, 0\n"
            "loop end, r3\n"
            "loop end, r4\n"
            "add r0, r0, 1\n"
            "end:\n"
            "halt\n"
        )
        run_to_halt(core)
        assert reg(core, 0) == 0
        assert core.counters.cycles == 8


# ---------------------------------------------------------------------------
# Reset
# ---------------------------------------------------------------------------

class TestReset:
    def test_reset_clears_registers(self):
        core = make_core("ldi r0, 42\nhalt\n")
        run_to_halt(core)
        assert reg(core, 0) == 42
        core.reset()
        assert reg(core, 0) == 0

    def test_reset_clears_pc(self):
        core = make_core("ldi r0, 42\nhalt\n")
        run_to_halt(core)
        assert core.pc > 0
        core.reset()
        assert core.pc == 0

    def test_reset_clears_halted(self):
        core = make_core("halt\n")
        run_to_halt(core)
        assert core.halted is True
        core.reset()
        assert core.halted is False

    def test_reset_clears_counters(self):
        core = make_core("ldi r0, 1\nhalt\n")
        run_to_halt(core)
        assert core.counters.cycles > 0
        core.reset()
        assert core.counters.cycles == 0


@pytest.mark.parametrize(
    ("opcode", "instruction", "constant_base"),
    [
        ("LBBO", "ldi r1, 0x3000\nlbbo &r0, r1, 0, 4", False),
        ("LBCO", "lbco &r0, c3, 0, 4", True),
        ("SBCO", "sbco &r0, c3, 0, 4", True),
        ("SBBO", "ldi r1, 0x3000\nsbbo &r0, r1, 0, 4", False),
    ],
)
def test_memory_faults_are_recorded_and_reset_clears_them(
    opcode, instruction, constant_base
):
    core = make_core(f"{instruction}\nhalt")
    if constant_base:
        core.constant_table.set(3, 0x3000)

    run_to_halt(core)

    assert core.fault == {
        "type": "memory",
        "opcode": opcode,
        "address": 0x3000,
        "pc": 0 if constant_base else 1,
        "error": "No memory region mapped at address 0x00003000",
    }
    assert core.halted

    core.reset()
    assert core.fault is None


@pytest.mark.parametrize(
    "load",
    [
        lambda core: core.load_asm("nop\nhalt"),
        lambda core: core.load_binary([], b"", 0),
    ],
    ids=["load_asm", "load_binary"],
)
def test_loading_a_program_clears_the_previous_programs_fault(load):
    """A fault belongs to the program that raised it, so a load drops it.

    Only `fault` is cleared. `halted` and `pc` are deliberately left alone:
    a halted core staying halted across a load predates the fault field, and
    changing it is a separate decision.
    """
    core = make_core("ldi r1, 0x3000\nlbbo &r0, r1, 0, 4\nhalt")
    run_to_halt(core)
    assert core.fault is not None

    assert load(core) == []

    assert core.fault is None


@pytest.mark.parametrize(
    "load",
    [
        lambda core: core.load_asm("ldi r1\n"),
        lambda core: core.load_binary(["not a word"], b"", 0),
        lambda core: core.load_binary([], b"x", 0xF0000000),
    ],
    ids=["load_asm", "bad_disassembly", "unmapped_data"],
)
def test_a_failed_load_keeps_the_faulting_program_and_its_fault(load):
    """A load that fails installs nothing, so the fault still explains the halt."""
    core = make_core("ldi r1, 0x3000\nlbbo &r0, r1, 0, 4\nhalt")
    run_to_halt(core)
    fault = core.fault
    program = core.instructions
    labels = core._parser.labels.copy()
    assert fault is not None

    assert load(core) != []

    assert core.fault == fault
    assert core.instructions is program
    assert core._parser.labels == labels
    assert core.halted


@pytest.mark.parametrize(
    "load",
    [
        lambda core: core.load_asm("ldi r0, 10\nldi r1, 20\nhalt"),
        lambda core: core.load_binary([0x24000080, 0x2A000000], b"", 0),
    ],
    ids=["load_asm", "load_binary"],
)
def test_loading_a_different_program_clears_the_previous_programs_breakpoints(load):
    """Breakpoints belong to the loaded program's addresses, so a different load clears them."""
    core = make_core("ldi r0, 1\nldi r1, 2\nhalt")
    core.breakpoints.update({1, 2})

    assert load(core) == []
    assert core.breakpoints == set()

    # Running the newly loaded program must not stop at the old breakpoint address.
    core.reset()
    core.run()
    assert core.halted


@pytest.mark.parametrize(
    ("initial_load", "reload_same"),
    [
        (
            lambda core: core.load_asm("ldi r0, 1\nldi r1, 2\nhalt"),
            lambda core: core.load_asm("ldi r0, 1\nldi r1, 2\nhalt"),
        ),
        (
            lambda core: core.load_binary([0x24000080, 0x2A000000], b"", 0),
            lambda core: core.load_binary([0x24000080, 0x2A000000], b"", 0),
        ),
    ],
    ids=["load_asm", "load_binary"],
)
def test_reloading_the_same_program_keeps_breakpoints(initial_load, reload_same):
    """Reloading the same instruction list preserves the core's breakpoints."""
    mem = MemoryBus()
    mem.add_region(MemoryRegion("DRAM0", 0x0000, 0x2000, 2, 1, 0))
    core = PRUCore("PRU0", mem, XFRBus(), IOPort())
    assert initial_load(core) == []
    core.breakpoints.add(1)

    assert reload_same(core) == []
    assert core.breakpoints == {1}

    core.reset()
    core.run()
    assert core.pc == 1 and not core.halted


@pytest.mark.parametrize(
    ("initial_asm", "reload"),
    [
        (
            "ldi r0, 1\nagain:\njmp again\n",
            lambda core: core.load_asm("ldi r0, 1\nrenamed:\njmp renamed\n"),
        ),
        (
            "ldi r0, 1\nagain:\njmp again\n",
            # Binary encoding of `ldi r0, 1` (0x240001E0) and `jmp 1` (0x21000100).
            lambda core: core.load_binary([0x240001E0, 0x21000100], b"", 0),
        ),
        (
            "lbco &r1, c24, 0, 4\nhalt\n",
            # Binary encoding of `lbco &r1, c24, 0, 4` (0x91003881) and `halt` (0x2A000000).
            lambda core: core.load_binary([0x91003881, 0x2A000000], b"", 0),
        ),
    ],
    ids=["renamed_label", "equivalent_binary_jump", "equivalent_binary_lbco"],
)
def test_renaming_label_or_loading_equivalent_binary_keeps_breakpoints(initial_asm, reload):
    """Label spelling alone does not change program identity when execution matches."""
    core = make_core(initial_asm)
    core.breakpoints.add(1)

    assert reload(core) == []
    assert core.breakpoints == {1}


@pytest.mark.parametrize(
    ("initial_asm", "updated_asm"),
    [
        (
            "ldi r0, 1\nagain:\njmp again\n",
            "again:\nldi r0, 1\njmp again\n",
        ),
        (
            "target:\njmp target\nhalt\n",
            "target:\njmp r0\nhalt\n",
        ),
        (
            "lbco &r1, c24, 0, 4\nhalt\n",
            "lbco &r1, c25, 0, 4\nhalt\n",
        ),
        (
            "c24:\nc25:\nlbco &r1, c24, 0, 4\nhalt\n",
            "c24:\nc25:\nlbco &r1, c25, 0, 4\nhalt\n",
        ),
        (
            "foo:\nlbco &r1, foo, 0, 4\nhalt\n",
            "lbco &r1, 0, 0, 4\nhalt\n",
        ),
    ],
    ids=[
        "moved_label_target",
        "label_to_register_target",
        "different_constant_table",
        "constant_table_shadows_label",
        "label_to_constant_table_index",
    ],
)
def test_changing_label_target_register_target_or_constant_table_clears_breakpoints(
    initial_asm, updated_asm
):
    """Changing the resolved target, operand kind, or constant-table entry clears breakpoints."""
    core = make_core(initial_asm)
    core.breakpoints.add(1)

    assert core.load_asm(updated_asm) == []
    assert core.breakpoints == set()


@pytest.mark.parametrize(
    "first_load",
    [
        lambda core: core.load_asm("ldi r0, 1\nldi r1, 2\nhalt"),
        lambda core: core.load_binary([0x24000080, 0x2A000000], b"", 0),
        lambda core: core.load_binary([], b"", 0),
    ],
    ids=["load_asm", "load_binary", "empty_binary"],
)
def test_first_load_clears_breakpoints_set_before_any_program(first_load):
    """Breakpoints set on an empty core are discarded when the first program loads."""
    mem = MemoryBus()
    mem.add_region(MemoryRegion("DRAM0", 0x0000, 0x2000, 2, 1, 0))
    core = PRUCore("PRU0", mem, XFRBus(), IOPort())
    core.breakpoints.update({0, 1})

    assert first_load(core) == []
    assert core.breakpoints == set()


@pytest.mark.parametrize(
    "load",
    [
        lambda core: core.load_asm("ldi r1\n"),
        lambda core: core.load_binary(["not a word"], b"", 0),
        lambda core: core.load_binary([], b"x", 0xF0000000),
    ],
    ids=["load_asm", "bad_disassembly", "unmapped_data"],
)
def test_a_failed_load_keeps_the_previous_programs_breakpoints(load):
    """A load that fails installs nothing, so existing breakpoints stay in place."""
    core = make_core("ldi r0, 1\nldi r1, 2\nhalt")
    core.breakpoints.update({1, 2})

    assert load(core) != []
    assert core.breakpoints == {1, 2}


def test_reset_preserves_breakpoints_for_the_loaded_program():
    """Resetting execution keeps breakpoints on the currently loaded program."""
    core = make_core("ldi r0, 1\nldi r1, 2\nhalt")
    core.breakpoints.add(1)

    core.run()
    assert core.pc == 1 and not core.halted

    core.reset()
    assert core.breakpoints == {1}
    core.run()
    assert core.pc == 1 and not core.halted


# ---------------------------------------------------------------------------
# load_asm error handling
# ---------------------------------------------------------------------------

class TestLoadAsm:
    def test_load_asm_returns_empty_errors_on_success(self):
        mem = MemoryBus()
        mem.add_region(MemoryRegion("DRAM0", 0x0000, 0x2000, 2, 1, 0))
        core = PRUCore("PRU0", mem, XFRBus(), IOPort())
        errors = core.load_asm("ldi r0, 1\nhalt\n")
        assert errors == []

    def test_load_asm_populates_instructions(self):
        core = make_core("ldi r0, 1\nldi r1, 2\nhalt\n")
        assert len(core.instructions) == 3


# ---------------------------------------------------------------------------
# Sub-register operations
# ---------------------------------------------------------------------------

class TestSubRegisters:
    def test_ldi_byte_field(self):
        asm = "ldi r0.b1, 0xAB\nhalt\n"
        core = make_core(asm)
        run_to_halt(core)
        # b1 is bits 8-15
        assert (reg(core, 0) >> 8) & 0xFF == 0xAB

    def test_add_word_field(self):
        asm = "ldi r1.w0, 100\nadd r0.w0, r1.w0, 50\nhalt\n"
        core = make_core(asm)
        run_to_halt(core)
        assert reg(core, 0) & 0xFFFF == 150


# ---------------------------------------------------------------------------
# R31 byte / half-word selection
# ---------------------------------------------------------------------------

class TestR31SubRegisterSelection:
    """R31 is read live and written to hardware, but the operand's byte or
    half-word selection still applies.

    R31.b3 is the standard idiom for the Peripheral Interface valid/overflow
    flags (bits [31:24]); R30 in the same function already derives its write
    strobe from offset/width, so the two paths disagreed.
    """

    @staticmethod
    def _reg(offset, width):
        from core.operands import Register
        return Register(index=31, offset=offset, width=width)

    def _core(self):
        mem = MemoryBus()
        mem.add_region(MemoryRegion("DRAM0", 0x0000, 0x2000, 2, 1, 0))
        return PRUCore("PRU0", mem, XFRBus(), IOPort())

    def test_read_honours_byte_selection(self):
        core = self._core()
        core.io_port.read_r31 = lambda: 0xAABBCCDD
        b3, b0, full = self._reg(24, 8), self._reg(0, 8), self._reg(0, 32)
        assert core._read_operand(b3) == 0xAA
        assert core._read_operand(b0) == 0xDD
        assert core._read_operand(full) == 0xAABBCCDD

    def test_write_honours_byte_selection(self):
        core = self._core()
        seen = []
        core.io_port.write_r31 = seen.append
        core._write_operand(self._reg(24, 8), 0x01)
        core._write_operand(self._reg(0, 8), 0x01)
        core._write_operand(self._reg(0, 32), 0x12345678)
        assert seen == [0x01000000, 0x00000001, 0x12345678]
# WBS / WBC — wait until bit set / clear
# ---------------------------------------------------------------------------

class TestWaitBitInstructions:
    """WBS/WBC must STALL the core, not fall through.

    In the ISA they are QBBS/QBBC with a zero branch offset - branch-to-self -
    so holding the PC is the encoding's own semantics. A no-op implementation
    lets peripheral-driven firmware race past its own status polls: it never
    yields the simulated time the peripheral needs to produce data, so the bit
    it is waiting for never gets a chance to change.
    """

    @staticmethod
    def _wait_word(rs1_num: int, bit: int, wbc: bool) -> int:
        """Encode format-5 with a zero branch offset, which decodes to WBS/WBC."""
        word = 0b110 << 29                 # format 5
        word |= (1 if wbc else 0) << 28    # bs: set -> WBC, clear -> WBS
        word |= 1 << 24                    # io = 1: immediate bit number
        word |= (bit & 0x1F) << 16         # bit number
        word |= (0 & 7) << 13              # rs1_sel: byte 0
        word |= (rs1_num & 0x1F) << 8
        return word                        # br_hi/br_lo left 0 -> offset 0

    def _core_with(self, words):
        mem = MemoryBus()
        mem.add_region(MemoryRegion("DRAM0", 0x0000, 0x2000, 2, 1, 0))
        core = PRUCore("PRU0", mem, XFRBus(), IOPort())
        core.load_binary(words, b"", 0)
        return core

    def test_wbs_decodes_from_a_zero_offset_branch(self):
        core = self._core_with([self._wait_word(2, 4, wbc=False)])
        assert core.instructions[0].opcode == "WBS"

    def test_wbs_holds_pc_until_bit_is_set(self):
        core = self._core_with([self._wait_word(2, 4, wbc=False)])
        core.registers.write_full(2, 0)
        for _ in range(20):
            core.step()
        assert core.pc == 0, "WBS fell through with the bit clear"

        core.registers.write_full(2, 1 << 4)
        core.step()
        assert core.pc == 1, "WBS did not release once the bit was set"

    def test_wbc_holds_pc_until_bit_is_clear(self):
        core = self._core_with([self._wait_word(2, 4, wbc=True)])
        core.registers.write_full(2, 1 << 4)
        for _ in range(20):
            core.step()
        assert core.pc == 0, "WBC fell through with the bit set"

        core.registers.write_full(2, 0)
        core.step()
        assert core.pc == 1

    def test_waiting_accumulates_stall_cycles(self):
        core = self._core_with([self._wait_word(2, 4, wbc=False)])
        core.registers.write_full(2, 0)
        for _ in range(10):
            core.step()
        assert core.counters.stall_cycles > 0

    @pytest.mark.parametrize(
        ("instruction", "wait_value", "release_value", "io_source"),
        [
            ("wbs 0", 0, 1, True),
            ("wbs r3, 0", 0, 1, False),
            ("wbc 0", 1, 0, True),
            ("wbc r3, 0", 1, 0, False),
        ],
    )
    def test_assembler_wait_forms_stall_then_release(
        self, instruction, wait_value, release_value, io_source
    ):
        core = make_core(f"{instruction}\nhalt")
        if io_source:
            core.io_port.set_gpi_pin(0, bool(wait_value))
        else:
            core.registers.write_full(3, wait_value)

        core.step()
        assert core.pc == 0
        assert not core.halted

        if io_source:
            core.io_port.set_gpi_pin(0, bool(release_value))
        else:
            core.registers.write_full(3, release_value)
        core.step()

        assert core.pc == 1
