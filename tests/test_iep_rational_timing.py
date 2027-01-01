from fractions import Fraction

import pytest

from perif.iep import (
    CAP_CFG,
    CAPR0_REG0,
    CMP0_REG0,
    CMP_CFG,
    COUNT_REG0,
    COUNT_REG1,
    IepTimer,
)
from simulator import Simulator


IEP_BASE = 0x0002E000
IEP_CLOCK_SELECT = 0x00026030
GLOBAL_CFG = 0x00
CMP_STATUS = 0x74


def _write32(sim, addr, value):
    sim.memory.write(addr, (value & 0xFFFFFFFF).to_bytes(4, "little"))


def _read32(sim, addr):
    return int.from_bytes(sim.memory_read(addr, 4), "little")


def _clocked_sim(tmp_path, *, pru="200", iep="300"):
    config = tmp_path / "clock.cfg"
    config.write_text(
        "[device]\n"
        f"pru_clock_mhz = {pru}\n"
        f"iep_clock_mhz = {iep}\n"
        "\n[DRAM0]\nbase = 0x00000000\nsize = 0x2000\n"
        "read_latency = 2\nwrite_latency = 1\njitter = 0\n"
        "\n[DRAM1]\nbase = 0x00002000\nsize = 0x2000\n"
        "read_latency = 2\nwrite_latency = 1\njitter = 0\n",
        encoding="utf-8",
    )
    return Simulator(str(config))


def _load_loop(sim, core):
    assert sim.load(core, "nop\njmp 0\n") == []


def test_cmp0_resets_counter_through_the_shared_simulator_timer(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="200")
    _load_loop(sim, "pru0")
    _write32(sim, IEP_BASE + GLOBAL_CFG, 0x11)
    _write32(sim, IEP_BASE + CMP0_REG0, 50)
    _write32(sim, IEP_BASE + CMP_CFG, 0x3)

    sim.step("pru0", 300)

    # memory.cfg runs PRU0 at 250 MHz and the external IEP at 200 MHz:
    # 300 core cycles produce 240 IEP ticks. CMP0 = 50 hits on tick 50 and the
    # counter resets on tick 51 (period N+1, measured on silicon): resets at
    # ticks 51, 102, 153, 204, then 36 more ticks.
    assert sim.iep.count == 36
    assert _read32(sim, IEP_BASE + CMP_STATUS) & 1


def test_capture_and_64_bit_register_pairs_stay_memory_mapped():
    sim = Simulator()
    sim.iep.write32(COUNT_REG0, 0x89ABCDEF)
    sim.iep.write32(COUNT_REG1, 0x01234567)
    sim.iep.write32(CMP0_REG0 + 8, 0x76543210)
    sim.iep.write32(CMP0_REG0 + 12, 0xFEDCBA98)
    sim.iep.write32(CAP_CFG, 1)

    assert sim.iep.capture_event(0)

    assert sim.memory_read(IEP_BASE + COUNT_REG0, 8) == bytes.fromhex(
        "efcdab8967452301"
    )
    assert sim.memory_read(IEP_BASE + CMP0_REG0 + 8, 8) == bytes.fromhex(
        "1032547698badcfe"
    )
    assert sim.memory_read(IEP_BASE + CAPR0_REG0, 8) == bytes.fromhex(
        "efcdab8967452301"
    )
    assert {"global_cfg", "count", "cmp_cfg", "cmp_status", "compare"} <= (
        sim.iep.snapshot().keys()
    )


def test_peer_cores_advance_one_exact_shared_timeline_and_clock_can_switch(tmp_path):
    sim = _clocked_sim(tmp_path, pru="200", iep="300")
    for core in ("pru0", "pru1", "rtu0"):
        _load_loop(sim, core)
    _write32(sim, IEP_BASE + GLOBAL_CFG, 0x11)

    sim.step("pru0", 100)   # 500 ns -> 150 external-clock ticks
    sim.step("pru1", 100)   # same 500 ns; peer time is not counted twice
    assert sim.iep.count == 150
    assert sim.iep.now_ns == Fraction(500)

    sim.step("rtu0", 102)   # reaches 510 ns -> 3 more ticks at 300 MHz
    assert sim.iep.count == 153
    assert sim.iep.now_ns == Fraction(510)

    _write32(sim, IEP_CLOCK_SELECT, 1)  # select the 200 MHz OCP/core clock
    sim.iep.write32(COUNT_REG0, 0)
    sim.step("rtu0", 2)
    assert sim.iep.active_clock_hz == 200_000_000
    assert sim.iep.count == 2


def test_rational_core_clock_preserves_exact_iep_cadence(tmp_path):
    sim = _clocked_sim(tmp_path, pru="200.1", iep="250")
    _load_loop(sim, "pru1")
    _write32(sim, IEP_BASE + GLOBAL_CFG, 0x11)

    sim.step("pru1", 2001)  # exactly 10 us at 200.1 MHz

    assert sim.iep.now_ns == Fraction(10_000)
    assert sim.iep.count == 2500


def test_repeated_global_cfg_firmware_writes_preserve_rational_tick_phase(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="200")
    sim.iep.set_clock_mhz("200")
    sim.iep.global_cfg = 0x11
    assert sim.load(
        "pru0",
        "ldi32 r0, 0x2E000\n"
        "ldi r1, 0x11\n"
        "loop: sbbo &r1, r0, 0, 4\n"
        "qba loop\n",
    ) == []

    result = sim.step("pru0", 302)

    # The 302 instruction steps take 452 core cycles because the IEP writes
    # incur memory stalls. At 200 MHz IEP / 250 MHz PRU, that is 361 ticks.
    assert result["cycles"] == 452
    assert sim.iep.count == 361


def test_global_cfg_noop_and_non_timing_writes_preserve_tick_phase():
    iep = IepTimer(clock_mhz="200", ocp_clock_mhz="250")
    iep.write32(GLOBAL_CFG, 0x11)
    iep.observe_core_cycles("pru0", 1)
    assert iep._tick_remainder == 4

    iep.write32(GLOBAL_CFG, 0x11)  # exact same configuration
    iep.write32(GLOBAL_CFG, 0x111)  # bit 8 does not affect modeled timing
    assert iep._tick_remainder == 4

    iep.observe_core_cycles("pru0", 2)
    assert iep.count == 1
    assert iep._tick_remainder == 3


def test_global_cfg_enable_and_increment_transitions_reset_tick_phase():
    iep = IepTimer(clock_mhz="200", ocp_clock_mhz="250")
    iep.write32(GLOBAL_CFG, 0x11)
    iep.observe_core_cycles("pru0", 1)
    assert iep._tick_remainder == 4

    iep.write32(GLOBAL_CFG, 0x21)  # DEFAULT_INC changes from 1 to 2
    assert iep._tick_remainder == 0
    iep.observe_core_cycles("pru0", 2)
    assert iep.count == 0
    assert iep._tick_remainder == 4

    iep.write32(GLOBAL_CFG, 0x20)  # disable the counter
    assert iep._tick_remainder == 0
    iep.observe_core_cycles("pru0", 3)
    assert iep.count == 0
    assert iep._tick_remainder == 0

    iep.write32(GLOBAL_CFG, 0x21)  # enable it again
    iep.observe_core_cycles("pru0", 4)
    assert iep.count == 0
    assert iep._tick_remainder == 4
    iep.observe_core_cycles("pru0", 5)
    assert iep.count == 2
    assert iep._tick_remainder == 3


def test_iep_clock_source_and_rate_transitions_reset_tick_phase():
    iep = IepTimer(clock_mhz="200", ocp_clock_mhz="250")
    iep.write32(GLOBAL_CFG, 0x11)
    iep.observe_core_cycles("pru0", 1)
    assert iep._tick_remainder == 4

    iep.write_iepclk(1)  # select the 250 MHz OCP/core clock
    assert iep._tick_remainder == 0
    iep.observe_core_cycles("pru0", 2)
    assert iep.count == 1

    iep.write_iepclk(0)  # return to the 200 MHz external clock
    iep.observe_core_cycles("pru0", 3)
    assert iep._tick_remainder == 4
    iep.set_clock_mhz("100")
    assert iep._tick_remainder == 0
    iep.observe_core_cycles("pru0", 4)
    assert iep.count == 1
    assert iep._tick_remainder == 2


def test_repeated_iepclk_firmware_writes_preserve_tick_phase(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="200")
    sim.iep.set_clock_mhz("200")
    sim.iep.global_cfg = 0x11
    assert sim.load("pru0", "ldi32 r0, 0x26030\nldi r1, 0\n"
                    "loop: sbbo &r1, r0, 0, 4\nqba loop\n") == []
    result = sim.step("pru0", 302)
    assert result["cycles"] == 452
    assert sim.iep.count == 361


def test_unchanged_effective_clock_preserves_tick_phase():
    iep = IepTimer(clock_mhz="200", ocp_clock_mhz="250")
    iep.global_cfg = 0x11
    iep.observe_core_cycles("pru0", 1)
    iep.write_iepclk(0)
    iep.write_iepclk(2)  # unmodeled bit, still the external clock
    iep.set_clock_mhz("200")
    assert iep._tick_remainder == 4
    iep.observe_core_cycles("pru0", 2)
    assert iep.count == 1


def test_inactive_external_clock_change_preserves_ocp_phase():
    iep = IepTimer(ocp_clock_mhz="200", core_clocks_mhz={"pru0": "250"})
    iep.global_cfg = 0x11
    iep.write_iepclk(1)
    iep.observe_core_cycles("pru0", 1)
    iep.set_clock_mhz("100")
    assert iep._tick_remainder == 4
    iep.observe_core_cycles("pru0", 2)
    assert iep.count == 1


def test_lbbo_and_wait_stalls_reach_the_cycle_observer(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="200")
    assert sim.load(
        "pru0",
        "ldi r0, 0\n"
        "lbbo &r1, r0, 0, 4\n"
        "wbs 0\n"
        "halt\n",
    ) == []
    _write32(sim, IEP_BASE + GLOBAL_CFG, 0x11)

    core = sim.cores["pru0"]
    observe = core.cycle_observer
    elapsed = []
    core.cycle_observer = lambda cycles: (elapsed.append(cycles), observe(cycles))
    sim.step("pru0", 3)
    assert core.pc == 2
    assert core.counters.stall_cycles == 3  # two DRAM stalls and one WBS cycle
    sim.set_input("pru0", 0, True)
    sim.step("pru0", 2)

    assert elapsed == [1, 3, 1, 1, 1]
    # 7 core cycles at 250 MHz are 28 ns, which is 5 ticks of the 200 MHz IEP.
    assert sim.iep.count == 5


def test_rtu1_uses_slice_one_local_dram_mapping():
    sim = Simulator()
    sim.memory.write(0x00000000, b"\x11\x22\x33\x44")
    sim.memory.write(0x00002000, b"\xAA\xBB\xCC\xDD")
    assert sim.load("rtu1", "ldi r0, 0\nlbbo &r1, r0, 0, 4\nhalt\n") == []

    sim.step("rtu1", 3)

    assert sim.registers("rtu1")[1] == 0xDDCCBBAA


def test_step_paced_many_tracks_time_and_applies_perif_guard_only_when_enabled(
    tmp_path,
):
    sim = _clocked_sim(tmp_path, pru="250", iep="300")
    for core in ("pru0", "pru1", "rtu1"):
        _load_loop(sim, core)
    _write32(sim, IEP_BASE + GLOBAL_CFG, 0x11)

    sim.step_paced_many("pru0", ["pru1", "rtu1"], 10)

    assert sim.cores["pru0"].counters.cycles == 10
    assert sim.cores["pru1"].counters.cycles == 10
    assert sim.cores["rtu1"].counters.cycles == 10
    assert sim.iep.count == 12
    assert sim._perif["pru0"]._now_ns > 0  # clock runs with mux disabled

    guarded = _clocked_sim(tmp_path, pru="250", iep="300")
    for core in ("pru0", "pru1"):
        _load_loop(guarded, core)
        guarded.gpcfg_write(core, 1)
    guarded.step_paced_many("pru0", ["pru1"], 10, guard_ns=20)

    assert guarded.iep.core_time_units("pru0", 10) - guarded.iep.core_time_units(
        "pru1", guarded.cores["pru1"].counters.cycles
    ) == guarded.iep.nanoseconds_to_units(20)


def test_step_paced_many_catches_up_after_lead_memory_stalls(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="300")
    assert sim.load("pru0", "ldi r0, 0\nlbbo &r1, r0, 0, 4\nnop\njmp 1\n") == []
    _load_loop(sim, "pru1")

    sim.step_paced_many("pru0", ["pru1"], 2)

    lead = sim.iep.time_units_to_ns(
        sim.iep.core_time_units("pru0", sim.cores["pru0"].counters.cycles)
    )
    follow = sim.iep.time_units_to_ns(
        sim.iep.core_time_units("pru1", sim.cores["pru1"].counters.cycles)
    )
    assert sim.cores["pru0"].counters.stall_cycles == 2
    assert lead == Fraction(16)
    assert follow == Fraction(16)
    assert lead <= follow <= lead + Fraction(4)  # at most one 250 MHz cycle


def test_step_paced_many_counts_follower_wbs_stalls_as_elapsed_time(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="300")
    _load_loop(sim, "pru0")
    assert sim.load("pru1", "wbs 0\nnop\njmp 1\n") == []
    sim.set_input("pru1", 0, False)

    sim.step_paced_many("pru0", ["pru1"], 10)

    lead = sim.iep.time_units_to_ns(
        sim.iep.core_time_units("pru0", sim.cores["pru0"].counters.cycles)
    )
    follow = sim.iep.time_units_to_ns(
        sim.iep.core_time_units("pru1", sim.cores["pru1"].counters.cycles)
    )
    assert lead == follow == Fraction(40)
    assert sim.cores["pru1"].pc == 0
    assert sim.cores["pru1"].counters.stall_cycles == 10

    sim.set_input("pru1", 0, True)
    sim.step_paced_many("pru0", ["pru1"], 1)

    lead = sim.iep.time_units_to_ns(
        sim.iep.core_time_units("pru0", sim.cores["pru0"].counters.cycles)
    )
    follow = sim.iep.time_units_to_ns(
        sim.iep.core_time_units("pru1", sim.cores["pru1"].counters.cycles)
    )
    assert sim.cores["pru1"].pc == 1
    assert lead == Fraction(44)
    assert lead <= follow <= lead + Fraction(4)


def test_single_core_reset_rejoins_global_time_and_hardware_reset_restarts_it(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="200")
    _load_loop(sim, "pru0")
    _write32(sim, IEP_BASE + GLOBAL_CFG, 0x11)
    sim.step("pru0", 10)
    assert sim.iep.now_ns == Fraction(40)

    sim.reset("pru0")
    assert sim.iep.now_ns == Fraction(40)
    snapshot = sim.iep.snapshot()
    cycles = sim.cores["pru0"].counters.cycles
    sim.step("pru0", 2)
    assert sim.iep.now_ns == Fraction(48)
    assert sim.iep.count == 9

    sim.cores["pru0"].counters.cycles = cycles
    sim.iep.restore(snapshot)
    sim.step("pru0")
    assert sim.iep.now_ns == Fraction(44)
    assert sim.iep.count == 8

    sim.hard_reset()
    assert sim.iep.now_ns == 0
    assert sim.iep.count == 0
    assert sim.iep.read32(GLOBAL_CFG) & 0xffff1 == 0x550  # SPRUIM2J Table 14-10907
    assert sim.iep.iepclk == 0


def test_ui_step_back_restores_the_shared_timer_timeline(monkeypatch):
    import ui.server as server

    sim = Simulator()
    monkeypatch.setattr(server, "sim", sim)
    _load_loop(sim, "pru0")
    _write32(sim, IEP_BASE + GLOBAL_CFG, 0x11)
    sim.step("pru0", 10)
    snapshot = server._snapshot("pru0")
    saved_time = sim.iep.now_ns
    saved_count = sim.iep.count

    sim.step("pru0", 10)
    server._restore("pru0", snapshot)

    assert sim.iep.now_ns == saved_time
    assert sim.iep.count == saved_count
    assert sim.cores["pru0"].counters.cycles == 10


@pytest.mark.parametrize("peer", ["pru1", "rtu1"])
def test_ui_step_back_restores_peer_execution_with_the_shared_timer(monkeypatch, peer):
    import ui.server as server

    sim = Simulator()
    monkeypatch.setattr(server, "sim", sim)
    for core in ("pru0", peer):
        _load_loop(sim, core)
    sim.iep.global_cfg = 0x11
    snapshot = server._snapshot("pru0")
    before_time = sim.iep.snapshot()
    before_cores = sim.status()
    sim.step("pru0", 10)
    sim.step(peer, 20)

    server._restore("pru0", snapshot)

    assert sim.iep.snapshot() == before_time
    assert sim.status() == before_cores


@pytest.mark.parametrize("offset,data,expected", [
    (COUNT_REG0, (100).to_bytes(4, "little"), 101),
    (COUNT_REG1, (1).to_bytes(4, "little"), (1 << 32) + 1),
    (COUNT_REG0 + 1, b"\x01", 257),
    (COUNT_REG0, (100).to_bytes(8, "little"), 101),
])
def test_count_writes_preserve_the_running_clock_phase(offset, data, expected):
    iep = IepTimer(clock_mhz="200", ocp_clock_mhz="250")
    iep.global_cfg = 0x11
    iep.observe_core_cycles("pru0", 1)  # 4 ns, before the first 5 ns IEP edge

    iep.write(offset, data)
    iep.observe_core_cycles("pru0", 2)  # 8 ns: one IEP edge has elapsed

    assert iep.count == expected


@pytest.mark.parametrize("guard", [float("nan"), float("inf"), -float("inf")])
def test_simulator_rejects_nonfinite_guards_before_execution(guard):
    sim = Simulator()
    _load_loop(sim, "pru0")
    _load_loop(sim, "pru1")

    with pytest.raises(ValueError, match="finite"):
        sim.step_paced("pru0", "pru1", guard_ns=guard)

    assert sim.iep.now_ns == 0
    assert sim.cores["pru0"].counters.cycles == 0


def test_direct_core_reset_notifies_shared_timeline(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="200")
    _load_loop(sim, "pru0")
    sim.step("pru0")
    assert sim.iep.now_ns == 4
    sim.cores["pru0"].reset()
    sim.step("pru0")
    assert sim.iep.now_ns == 8


def test_backward_cycle_jump_is_absorbed_not_added_to_shared_time(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="200")
    _load_loop(sim, "pru0")
    sim.step("pru0", 20)
    assert sim.iep.now_ns == 80

    sim.cores["pru0"].counters.cycles = 10    # e.g. UI step-back
    sim.iep.observe_core_cycles("pru0", 10)
    assert sim.iep.now_ns == 80               # absorbed, not 80 + 10 cycles

    sim.iep.observe_core_cycles("pru0", 11)
    assert sim.iep.now_ns == 84               # one 4 ns cycle past the rewind


@pytest.mark.parametrize("target", [None, "AM243x", "AM64x", "AM263x"])
def test_omitted_core_rates_preserve_200_mhz_elapsed_time(tmp_path, target):
    config = tmp_path / "default.cfg"
    config.write_text("[device]\n" + (f"target = {target}\n" if target else ""))
    sim = Simulator(str(config))
    sim.iep.global_cfg = 0x11

    for core in sim.cores:
        _load_loop(sim, core)
        sim.step(core, 1000)
        # 1,000 one-cycle instructions at 200 MHz take 5 us on every core.
        assert sim.iep.core_time_ns(core, 1000) == 5000
        assert sim.iep.count == 1000


def test_standalone_iep_default_core_and_ocp_clock_preserve_200_mhz_timing():
    iep = IepTimer()
    iep.global_cfg = 0x11
    iep.observe_core_cycles("pru0", 1000)
    assert iep.now_ns == 5000
    assert iep.count == 1000

    iep.write_iepclk(1)
    iep.observe_core_cycles("pru0", 2000)
    assert iep.now_ns == 10000
    assert iep.count == 2000


def test_omitted_external_clock_defaults_to_the_trm_200_mhz_for_any_core_rate(tmp_path):
    # SPRUIM2J 6.4.13.2.4: ICSSG_IEP_CLK has a default rate of 200 MHz.
    for rate, ticks in (("250", 800), ("300", 666), ("333.333", 600)):
        config = tmp_path / "default.cfg"
        config.write_text(f"[device]\npru_clock_mhz = {rate}\n")
        sim = Simulator(str(config))
        _load_loop(sim, "pru0")
        sim.iep.global_cfg = 0x11
        sim.step("pru0", 1000)
        assert sim.iep.external_clock_hz == 200_000_000
        assert sim.iep.count == ticks
    assert IepTimer(ocp_clock_mhz="333.333").external_clock_hz == 200_000_000
    assert Simulator("missing.cfg").iep.external_clock_hz == 200_000_000


def test_reset_default_inc_counts_nanoseconds_at_250mhz_core_200mhz_iep(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="200")
    _load_loop(sim, "pru0")
    # Read-modify-write of the 0x550 reset value, as firmware does: DEFAULT_INC stays 5.
    _write32(sim, IEP_BASE + GLOBAL_CFG, _read32(sim, IEP_BASE + GLOBAL_CFG) | 1)
    sim.step("pru0", 100)
    assert sim.iep.now_ns == Fraction(400)
    assert sim.iep.count == 400


def test_rtu1_is_only_available_on_icssg_targets(tmp_path):
    config = tmp_path / "target.cfg"
    for target in ("AM243x", "AM64x", "am64x"):
        config.write_text(f"[device]\ntarget = {target}\n")
        sim = Simulator(str(config))
        assert "rtu1" in sim.cores
        sim.iep.core_time_units("rtu1", 0)

    config.write_text("[device]\ntarget = AM263x\n")
    sim = Simulator(str(config))
    assert "rtu1" not in sim.cores
    with pytest.raises(KeyError):   # no orphan RTU1 timeline in the shared IEP
        sim.iep.core_time_units("rtu1", 0)
    for core in sim.cores:
        sim.iep.core_time_units(core, 0)


def test_unknown_device_target_is_rejected_instead_of_dropping_rtu1(tmp_path):
    config = tmp_path / "typo.cfg"
    for target in ("am234x", "AM2634"):
        config.write_text(f"[device]\ntarget = {target}\n")
        with pytest.raises(ValueError) as excinfo:
            Simulator(str(config))
        assert repr(target) in str(excinfo.value)
        assert "AM243x, AM64x, AM261x, AM263x" in str(excinfo.value)

    # An inline comment, as the design spec writes `target = AM243x    # V4: ...`,
    # is not part of the target name.
    config.write_text("[device]\ntarget = am234x    # V4: core=V4, shared_ram=64KB\n")
    with pytest.raises(ValueError) as excinfo:
        Simulator(str(config))
    assert repr("am234x") in str(excinfo.value)

    config.write_text(
        "[device]\n"
        "target = AM243x    # V4: core=V4, shared_ram=64KB\n"
        "# target = AM263x  # V3: core=V3, shared_ram=32KB\n")
    assert "rtu1" in Simulator(str(config)).cores

    config.write_text("[device]\ntarget = AM263x    # V3: core=V3, shared_ram=32KB\n")
    assert "rtu1" not in Simulator(str(config)).cores


def test_configured_constants_are_independent_per_core():
    sim = Simulator()
    assert sim.cores["rtu1"].constant_table is not sim.cores["pru0"].constant_table
    assert sim.cores["pru1"].constant_table is not sim.cores["pru0"].constant_table


def test_bulk_compare_matches_independent_single_tick_execution():
    for inc in (0, 1, 2, 3, 15):
        for start in (0, 1, 7, (1 << 64) - 4):
            for reset in (False, True):
                for ticks in (1, 2, 17, 81):
                    bulk = IepTimer()
                    bulk.global_cfg = 1 | inc << 4
                    bulk.count = start
                    bulk.cmp_cfg = 0b1110 | reset
                    bulk.compare[:3] = [6, 3, 6]
                    serial = IepTimer()
                    serial.restore(bulk.snapshot())
                    bulk._advance_ticks(ticks)
                    for _ in range(ticks):
                        serial.tick()
                    assert bulk.snapshot() == serial.snapshot()


def test_bulk_compare_reset_every_tick_is_bounded(monkeypatch):
    iep = IepTimer()
    iep.global_cfg = 0x11
    iep.cmp_cfg = 7
    iep.compare[:2] = [1, 1]
    calls = []
    original = iep.tick
    def counted():
        calls.append(1)
        assert len(calls) < 100
        original()
    monkeypatch.setattr(iep, 'tick', counted)
    iep._advance_ticks(10**9)
    assert iep.count == 0
    assert iep.cmp_status == 3


def test_250mhz_core_200mhz_iep_stalled_firmware_and_cmp0(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="200")
    sim.iep.global_cfg = 0x11
    assert sim.load("pru0", "ldi32 r0, 0x2E000\nldi r1, 0x11\nloop: sbbo &r1, r0, 0, 4\nqba loop\n") == []
    assert sim.step("pru0", 302)["cycles"] == 452
    # 452 cycles at 250 MHz are 1808 ns, which is 361 ticks of the 200 MHz IEP.
    assert sim.iep.count == 361
    sim = _clocked_sim(tmp_path, pru="250", iep="200")
    _load_loop(sim, "pru0")
    sim.iep.global_cfg = 0x11
    sim.iep.compare[0] = 50
    sim.iep.cmp_cfg = 3
    sim.step("pru0", 250)
    # 200 IEP ticks with period 51: resets at ticks 51, 102, 153, then 47 more.
    assert sim.iep.count == 47
    assert sim.iep.cmp_status == 1


def test_direct_reset_stalled_instruction_preserves_peer_time(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="250")
    _load_loop(sim, "pru1")
    assert sim.load("pru0", "lbbo &r1, r0, 0, 4\njmp 0") == []
    sim.step("pru1", 10)
    sim.cores["pru0"].reset()
    sim.step("pru0")
    assert sim.iep.now_ns == 52
    assert sim.iep.core_time_units("pru1", 10) == sim.iep.nanoseconds_to_units(40)


def test_rtu1_constants_write_and_clock_are_slice_local(tmp_path):
    sim = _clocked_sim(tmp_path, pru="200", iep="250")
    baseline = sim.cores["pru0"].constant_table.resolve(26)
    sim.cores["rtu1"].constant_table.set(26, 0x1234)
    assert sim.cores["pru0"].constant_table.resolve(26) == baseline
    assert sim.cores["pru1"].constant_table.resolve(26) == baseline
    assert sim.load("rtu1", "ldi r1, 0xA5\nsbbo &r1, r0, 0, 4\nhalt") == []
    sim.step("rtu1", 3)
    assert sim.memory_read(0x2000, 4) == bytes.fromhex("a5000000")
    assert sim.iep.now_ns == sim.cores["rtu1"].counters.cycles * 5


def test_batched_pacing_reports_actual_lead_steps_on_capped_catchup(tmp_path):
    sim = _clocked_sim(tmp_path, pru="250", iep="200")
    for core in ("pru0", "pru1"):
        _load_loop(sim, core)
    sim.step("pru0", 10000)
    before = sim.cores["pru0"].counters.instruction_count
    result = sim.step_paced("pru0", "pru1", 500)
    assert result["complete"] is False
    assert result["reason"] == "pacing_incomplete"
    assert sim.cores["pru0"].counters.instruction_count - before == 1
    assert result["lead_steps"] == 1


@pytest.mark.parametrize("count,source,executed", [
    (0, "nop\njmp 0", 0), (5, "nop\njmp 0", 5), (5, "nop\nhalt", 2),
])
def test_batched_pacing_reports_actual_lead_steps_on_completion(tmp_path, count, source, executed):
    sim = _clocked_sim(tmp_path)
    assert sim.load("pru0", source) == []
    _load_loop(sim, "pru1")
    result = sim.step_paced("pru0", "pru1", count)
    assert result["complete"] is True
    assert result["lead_steps"] == executed
    assert sim.cores["pru0"].counters.instruction_count == executed


def test_batched_pacing_reports_lead_steps_on_stuck_follower(tmp_path, monkeypatch):
    sim = _clocked_sim(tmp_path)
    for core in ("pru0", "pru1"):
        _load_loop(sim, core)
    monkeypatch.setattr(sim.cores["pru1"], "step", lambda: None)
    result = sim.step_paced("pru0", "pru1", 500)
    assert result["reason"] == "pacing_catchup_failed"
    assert result["lead_steps"] == 1


def test_paced_retry_finishes_the_old_target_before_advancing_lead(tmp_path):
    sim = _clocked_sim(tmp_path, pru="200", iep="200")
    sim.memory.regions[0].read_latency = 2500
    assert sim.load("pru0", "lbbo &r2, r0, 0, 4\nqba 0") == []
    assert sim.load("pru1", "qba 0") == []
    first = sim.step_paced("pru0", "pru1")
    assert first["reason"] == "pacing_incomplete"
    assert sim.cores["pru0"].counters.cycles == 2501
    retry = sim.step_paced("pru0", "pru1")
    assert retry["reason"] == "pacing_incomplete"
    assert retry["lead_steps"] == 0
    assert retry["targets"] == first["targets"]
    assert sim.cores["pru0"].counters.cycles == 2501
    assert sim.cores["pru1"].counters.cycles == 2000
    complete = sim.step_paced("pru0", "pru1")
    assert complete["complete"] is True
    assert complete["lead_steps"] == 1
    assert sim.cores["pru0"].counters.cycles == 2502
    assert sim.cores["pru1"].counters.cycles == 2502


def test_paced_retry_keeps_all_follower_targets_when_mux_changes(tmp_path):
    sim = _clocked_sim(tmp_path, pru="200", iep="200")
    sim.memory.regions[0].read_latency = 2500
    assert sim.load("pru0", "lbbo &r2, r0, 0, 4\nqba 0") == []
    for core in ("pru1", "rtu0"):
        assert sim.load(core, "qba 0") == []
    _write32(sim, 0x26008, 1 << 26)
    _write32(sim, 0x2600C, 1 << 26)
    first = sim.step_paced_many("pru0", ["pru1", "rtu0"])
    assert first["reason"] == "pacing_incomplete"
    # The pending guarded target must survive even when the route changes.
    _write32(sim, 0x26008, 0)
    retry = sim.step_paced_many("pru0", ["pru1", "rtu0"])
    assert retry["lead_steps"] == 0
    assert retry["targets"] == first["targets"]
    assert set(retry["targets"]) == {"pru1", "rtu0"}
    # Once the first follower is done, the second must not starve on each retry.
    for _ in range(5):
        result = sim.step_paced_many("pru0", ["pru1", "rtu0"])
        if result["complete"]:
            break
    assert result["complete"] is True
    assert sim.cores["rtu0"].counters.cycles >= 2501


@pytest.mark.parametrize("reset", ["lead", "follower", "hardware"])
def test_reset_discards_unfinished_pacing_targets(tmp_path, reset):
    sim = _clocked_sim(tmp_path, pru="200", iep="200")
    for core in ("pru0", "pru1"):
        assert sim.load(core, "qba 0") == []
    sim.step("pru0", 5000)
    assert sim.step_paced("pru0", "pru1")["complete"] is False
    if reset == "hardware":
        sim.hard_reset()
    else:
        sim.cores["pru0" if reset == "lead" else "pru1"].reset()
    # Reset rebases to the shared time. The next call is a new lead step.
    assert sim.step_paced("pru0", "pru1")["lead_steps"] == 1


def test_step_back_restores_an_unfinished_pacing_target(tmp_path, monkeypatch):
    from ui import server
    sim = _clocked_sim(tmp_path, pru="200", iep="200")
    sim.memory.regions[0].read_latency = 2500
    assert sim.load("pru0", "lbbo &r2, r0, 0, 4\nqba 0") == []
    assert sim.load("pru1", "qba 0") == []
    monkeypatch.setattr(server, "sim", sim)
    first = sim.step_paced("pru0", "pru1")
    snap = server._snapshot("pru1")
    sim.step("pru1", 2000)  # finish the gap without advancing the lead
    assert sim.step_paced("pru0", "pru1", count=0)["complete"] is True
    server._restore("pru1", snap)
    replay = sim.step_paced("pru0", "pru1")
    assert replay["lead_steps"] == 0
    assert replay["targets"] == first["targets"]


def test_other_follower_selection_does_not_discard_a_pending_retry(tmp_path):
    sim = _clocked_sim(tmp_path, pru="200", iep="200")
    sim.memory.regions[0].read_latency = 2500
    assert sim.load("pru0", "lbbo &r2, r0, 0, 4\nqba 0") == []
    for core in ("pru1", "rtu0"):
        assert sim.load(core, "qba 0") == []
    first = sim.step_paced_many("pru0", ["pru1", "rtu0"])
    assert first["reason"] == "pacing_incomplete"
    before = sim.status()
    assert sim.step_paced_many("pru0", [], count=0)["complete"]
    assert sim.status() == before  # unselected cores must not execute
    # Reordering the same followers is still a retry of the original targets.
    retry = sim.step_paced_many("pru0", ["rtu0", "pru1"])
    assert retry["lead_steps"] == 0
    assert retry["targets"] == first["targets"]
