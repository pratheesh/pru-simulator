"""ICSSG Industrial Ethernet Peripheral (IEP) timer model.

Implements the counter and compare subset of IEP0 that PRU firmware polls
through the constant table (typically C26). Written from the AM243x TRM
(SPRUIM2J §6.4.13, PRU_ICSSG IEP), NOT ported from any other simulator.

Register map (offsets from the IEP base), per the TRM:

    0x00  IEP_GLOBAL_CFG_REG   [0] CNT_ENABLE, [7:4] DEFAULT_INC
    0x04  IEP_GLOBAL_STATUS_REG
    0x0C  IEP_SLOW_COMPEN_REG  (NOT the counter - see below)
    0x10  IEP_COUNT_REG0       counter, lower 32 bits
    0x14  IEP_COUNT_REG1       counter, upper 32 bits
    0x18  IEP_CAP_CFG_REG
    0x1C  IEP_CAP_STATUS_REG
    0x20  IEP_CAPR0_REG0       capture registers 0x20..0x6C
    0x70  IEP_CMP_CFG_REG      [0] CMP0_RST_CNT_EN, [16:1] CMP_EN (bit 1 -> CMP0)
    0x74  IEP_CMP_STATUS_REG   [15:0] CMP_STATUS, write 1 to clear
    0x78  IEP_CMP0_REG0        compare 0, lower 32 bits
    0x7C  IEP_CMP0_REG1        compare 0, upper 32 bits
    0x80  IEP_CMP1_REG0        ... CMPj_REG0 at 0x78 + 8*j for j = 0..7
    0xB0  IEP_CMP7_REG0        compare 7, lower 32 bits (CMP7_REG1 at 0xB4)
    0xB8  IEP_RXIPG0_REG       [31:16] RX_MIN_IPG0 R/W, reset 0xFFFF; [15:0] RX_IPG0 R
    0xBC  IEP_RXIPG1_REG       [31:16] RX_MIN_IPG1 R/W, reset 0xFFFF; [15:0] RX_IPG1 R
    0xC0  IEP_CMP8_REG0        compare 8, lower 32 bits; CMPj_REG0 at
                               0xC0 + 8*(j - 8) for j = 8..15 (CMP15_REG1 at 0xFC)
    0x100 IEP_COUNT_RESET_VAL_REG0  (not modelled; beyond IEP_SIZE)

Offsets are from Table 14-10902, TRM pages 6902/6905; the register descriptions
for CMP7_REG1 (B4h), RXIPG0 (B8h), CMP8_REG0 (C0h), CMP15_REG1 (FCh) and
COUNT_RESET_VAL_REG0 (100h) are on pages 6953-6972. The compare block is NOT
contiguous: IEP_RXIPG0/1 sit between CMP7 and CMP8, so CMP8..CMP15 start at 0xC0.
RXIPG0/1 are stored only (RX_MIN_IPG is R/W, RX_IPG is read-only and the model
has no RX port, so it reads zero); nothing updates them. An earlier revision of this
file used 0x0C for the counter and 0x40/0x44/0x48 for the compare block - the
AM335x-era PRU-ICSS layout, not ICSSG. 0x0C is SLOW_COMPEN and 0x40-0x6C are
capture registers, so that firmware polls the wrong registers entirely.

Two TRM details are easy to get wrong and are called out because at least one
other PRU simulator gets them wrong:

  * The compare registers are **64-bit pairs** - "16x 64-bit compare registers:
    IEP_CMPj_REG0/ IEP_CMPj_REG1 (where j = 0 to 15)". So 0x4C is the UPPER
    half of CMP0, not CMP1. CMP1_REG0 lives at 0x50.
  * A CMP0 hit resets the counter only when **IEP_CMP_CFG_REG[0]
    CMP0_RST_CNT_EN** is set, and a compare only fires when its CMP_EN bit is
    set - and CMP_EN starts at bit **1**, so CMP0's enable is bit 1, not bit 0.
    Auto-reset is configuration, not implicit behaviour.

CAPTURE

  0x18  IEP_CAP_CFG_REG      [9:0]   CAP_EN, capture enables
                             [17:10] CAP_ASYNC_EN, input synchronization
                             [23:18] EXT_CAP_EN, external source selection
  0x1C  IEP_CAP_STATUS_REG   [n]    capture valid, write 1 to clear
  0x20  capture registers    ten 64-bit pairs through 0x6C

SPRUIM2J Table 14-10925 defines these fields; CAP_CFG has no per-slot
first/last selector. Bits 7..9 enable captures and bits 10..17 configure
synchronization, so none of them may select timestamp overwrite behavior.

`capture_event(n)` is a harness-level latch: an enabled slot retains the first
counter value until software clears its valid bit. Input synchronization,
external-source routing and continuous overwrite behavior are not modelled.
The ten slots follow register order: CAPR0..CAPR6, CAPF6, CAPR7, CAPF7.

TIMING

The IEP is shared by every configured core and advances to the furthest exact
core time seen. All cores run at the single [device] `pru_clock_mhz` rate (200 MHz
when omitted). The
IEP uses `iep_clock_mhz` (200 MHz when omitted, the TRM default ICSSG_IEP_CLK rate) while ICSS CFG IEPCLK bit 0 is
clear, and the PRU0 OCP/core clock while it is set. Rational clock periods are
represented with integer time units, so fractional MHz values and mixed core
rates do not accumulate float drift. Memory and wait stalls count as elapsed
core cycles. Resetting one core rebases it at the current shared time; a full
hardware reset clears the timer registers and timeline.

SHADOW MODE AND PWM EFFICIENCY (see docs/iep_shadow_compare.md)

IEP_CMP_CFG_REG[17] SHADOW_EN selects a 32-bit controller counter. In that mode
CMPj_REG0 is the read-only ACTIVE compare and CMPj_REG1 is the read/write
SHADOW copy (SPRUIM2J 6.4.13.2.3, PDF pp731-732); it is not a write buffer on
REG0. Shadow values are copied into the active registers when the counter is
reset by CMP0 and when the 32-bit counter rolls over, and also at once while
the counter is stopped with COUNT == 0. Enabling shadow mode keeps the active
values already programmed in 64-bit mode; REG1 keeps its previous contents (the
old upper word of the 64-bit compare) and is not seeded from the active value.
A write to CMPj_REG0 discards its data, copies REG1 into REG0 and clears
CMP_STATUS[j]. Measured on LP-AM243 / LP-AM261 (register level).

64-bit mode, same measurements: a CMP0 reset takes N+1 clocks (the counter
resets on the clock after the hit), the compare is >= when CMP_EN is set and
when CMPj_REG0 is written below a running count, a CMPj_REG0 write clears
CMP_STATUS[j], and IEP_GLOBAL_CFG_REG resets to 0x551 on AM261x (0x550 on AM243x).
Not measured, so kept as before: rollover and the CMP0-reset interaction with
the >= compare, shadow-mode enable, DEFAULT_INC > 1, IEPCLK = 1.

ICSSG_SA_MX_REG[16] PWM_EFC_EN (ICSS CFG + 0x40, SPRUIM2J Table 14-10186)
makes the model clear CMP_STATUS on the IEP clock after a hit set it (the
CMP_STATUS description: "hardware will auto clear the bit on next clock
cycle"). Every compare hit is also delivered to listeners registered with
`add_compare_listener()`, so a consumer such as a PWM state machine still sees
hits that the status auto-clear has already removed.

Not modelled: slow compensation,
sync/EHRPWM counter reset, interrupt routing, and the pin/event routing that
decides WHICH external signal drives capture event n - here the event is raised
by the harness or by another model calling `capture_event()`. Reads of
unimplemented offsets return zero and writes are ignored, so firmware touching
them does not fault - it simply sees a counter that ignores those features.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import gcd, lcm

GLOBAL_CFG = 0x00
GLOBAL_STATUS = 0x04
COUNT_REG0 = 0x10
COUNT_REG1 = 0x14
CMP_CFG = 0x70
CMP_STATUS = 0x74
CAP_CFG = 0x18
CAP_STATUS = 0x1C
CAPR0_REG0 = 0x20
CMP0_REG0 = 0x78
RXIPG0 = 0xB8
RXIPG1 = 0xBC
CMP8_REG0 = 0xC0

CMP_CFG_SHADOW_EN = 1 << 17
# ICSSG_SA_MX_REG lives in ICSS CFG at +0x40. Only the fields the TRM marks R/W
# are stored: [16] PWM_EFC_EN, [11:8] PWM3/PWM0_REMAP_EN, [7:0] G_MUX_EN and
# the R/W reserved bits. [31:17] and [15:12] are read-only reserved.
SA_MX_PWM_EFC_EN = 1 << 16
SA_MX_WRITABLE = 0x00010FFF

# IEP_GLOBAL_CFG_REG reset value: CMP_INC = DEFAULT_INC = 5. Measured on LP-AM243
# (ICSSG0 IEP0) 0x550 and on LP-AM261 (ICSS-M0 IEP0) 0x551, i.e. CNT_ENABLE set.
GLOBAL_CFG_RESET = 0x550
GLOBAL_CFG_RESET_AM261X = 0x551

NUM_COMPARE = 16
# CMP0..CMP7 are contiguous from 0x78; RXIPG0/1 occupy 0xB8/0xBC; CMP8..CMP15
# resume at 0xC0.
_NUM_LOW_COMPARE = 8
_RXIPG_RESET = 0xFFFF0000
_RXIPG_MASK = 0xFFFF0000       # RX_MIN_IPG is R/W, RX_IPG is read-only
# 0x20..0x6C is 0x50 bytes = ten 64-bit pairs.
NUM_CAPTURE = 10
IEP_SIZE = 0x100
# TRM SPRUIM2J §6.4.13.2.4: the IEP counter counts every ICSSG_IEP_CLK cycle at a
# "default rate of 200 MHz". This is the rate used when `iep_clock_mhz` is not set.
IEP_DEFAULT_CLOCK_MHZ = 200

_MASK32 = 0xFFFFFFFF
_MASK64 = 0xFFFFFFFFFFFFFFFF


def _compare_slot(offset: int) -> tuple[int, int] | None:
    """Map a register offset to (compare index, 0=REG0 / 1=REG1), or None."""
    if CMP0_REG0 <= offset < CMP0_REG0 + _NUM_LOW_COMPARE * 8:
        j, half = divmod(offset - CMP0_REG0, 8)
    elif CMP8_REG0 <= offset < CMP8_REG0 + (NUM_COMPARE - _NUM_LOW_COMPARE) * 8:
        j, half = divmod(offset - CMP8_REG0, 8)
        j += _NUM_LOW_COMPARE
    else:
        return None
    return j, half // 4


def _mhz_to_hz(clock_mhz: float | str) -> Fraction:
    """Convert a configured MHz value without introducing float drift."""
    return Fraction(str(clock_mhz)) * 1_000_000


@dataclass(frozen=True)
class CompareEvent:
    """One compare hit: compare *index* matched *count* on IEP clock *tick*.

    *tick* numbers the IEP clocks processed with the counter enabled since the
    last hardware reset, so events from different compares can be ordered.
    """

    index: int
    count: int
    tick: int


@dataclass
class _CoreTimeline:
    cycle_units: int
    base_cycles: int = 0
    base_time_units: int = 0
    last_cycles: int = 0


class IepTimer:
    """Counter + compare subset of the ICSSG IEP.

    `tick()` advances the counter by DEFAULT_INC when CNT_ENABLE is set, then
    evaluates the enabled compares against the new count.
    """

    IEPCLK_OCP_EN = 1 << 0

    def __init__(self, clock_mhz: float | str | None = None,
                 ocp_clock_mhz: float | str = 200.0,
                 core_clocks_mhz: dict[str, float | str] | None = None,
                 global_cfg_reset: int = GLOBAL_CFG_RESET):
        self._global_cfg_reset = global_cfg_reset & _MASK32
        core_clocks_mhz = core_clocks_mhz or {"pru0": ocp_clock_mhz}
        core_clocks_hz = {
            name: _mhz_to_hz(rate) for name, rate in core_clocks_mhz.items()
        }
        if any(rate <= 0 for rate in core_clocks_hz.values()):
            raise ValueError("PRU core clocks must be positive")
        self._time_units_per_second = lcm(
            *(rate.numerator for rate in core_clocks_hz.values())
        )
        self._core_timelines = {
            name: _CoreTimeline(
                rate.denominator * (self._time_units_per_second // rate.numerator)
            )
            for name, rate in core_clocks_hz.items()
        }
        self._global_time_units = 0
        self._tick_remainder = 0
        self._tick_numerator = 0
        self._tick_denominator = 1
        self._ticks_per_time_unit = 0
        self.external_clock_hz = _mhz_to_hz(IEP_DEFAULT_CLOCK_MHZ if clock_mhz is None else clock_mhz)
        self.ocp_clock_hz = _mhz_to_hz(ocp_clock_mhz)
        if self.external_clock_hz <= 0:
            raise ValueError(f"IEP clock must be positive, got {clock_mhz}")
        if self.ocp_clock_hz <= 0:
            raise ValueError(f"OCP clock must be positive, got {ocp_clock_mhz}")
        self.iepclk = 0
        self.sa_mx = 0
        self._global_cfg = 0
        self._cmp_cfg = 0
        self._compare_listeners: list = []
        self._cmp_cfg_listeners: list = []
        self._reset_listeners: list = []
        self._clock_ticks = 0
        self._pending_cmp0_reset = False
        self._counter_reset = False
        self.reset()

    def reset(self) -> None:
        # SPRUIM2J Table 14-10907: CMP_INC=5, DEFAULT_INC=5, disabled (0x550).
        # LP-AM261 resets with CNT_ENABLE already set (0x551); see GLOBAL_CFG_RESET_AM261X.
        self._global_cfg = self._global_cfg_reset
        self.global_status = 0
        self.count = 0                       # 64-bit
        self._cmp_cfg = 0
        self.cmp_status = 0                  # 16 bits, write-1-to-clear
        # In 64-bit mode each compare is the whole 64-bit value. In shadow mode
        # it is the 32-bit ACTIVE value (CMPj_REG0) and `shadow` is CMPj_REG1.
        self.compare = [0] * NUM_COMPARE
        self.shadow = [0] * NUM_COMPARE      # each 32-bit, shadow mode only
        self._pending_cmp0_reset = False
        self.rxipg = [_RXIPG_RESET, _RXIPG_RESET]   # IEP_RXIPG0/1_REG
        # SPRUIM2J Table 14-10925: CAP_ASYNC_EN=0x7f, captures disabled.
        self.cap_cfg = 0x1FC00
        self.cap_status = 0                  # valid bits, write-1-to-clear
        self.capture = [0] * NUM_CAPTURE     # each 64-bit
        self._tick_remainder = 0
        self._refresh_tick_rate()

    def hardware_reset(self) -> None:
        """Reset both IEP registers and the shared hardware timeline."""
        self.reset()
        self.iepclk = 0
        self.sa_mx = 0
        self._clock_ticks = 0
        self._global_time_units = 0
        self._tick_remainder = 0
        self._refresh_tick_rate()
        for timeline in self._core_timelines.values():
            timeline.base_cycles = 0
            timeline.last_cycles = 0
            timeline.base_time_units = 0
        for listener in list(self._reset_listeners):
            listener()

    def add_reset_listener(self, listener) -> None:
        """Call *listener*() at the end of every `hardware_reset()`."""
        self._reset_listeners.append(listener)

    @property
    def clock_ticks(self) -> int:
        """IEP clocks processed with the counter enabled since hardware reset."""
        return self._clock_ticks

    @property
    def clock_mhz(self) -> Fraction:
        return self.active_clock_mhz

    @property
    def active_clock_hz(self) -> Fraction:
        return self.ocp_clock_hz if self.iepclk & self.IEPCLK_OCP_EN else self.external_clock_hz

    @property
    def active_clock_mhz(self) -> Fraction:
        return self.active_clock_hz / 1_000_000

    def set_clock_mhz(self, clock_mhz: float | str) -> None:
        """Set the external IEP clock rate while preserving elapsed time."""
        rate = _mhz_to_hz(clock_mhz)
        if rate <= 0:
            raise ValueError(f"IEP clock must be positive, got {clock_mhz}")
        previous_rate = self.active_clock_hz
        self.external_clock_hz = rate
        if self.active_clock_hz != previous_rate:
            self._tick_remainder = 0
            self._refresh_tick_rate()

    def write_iepclk(self, value: int) -> None:
        previous_rate = self.active_clock_hz
        self.iepclk = value & _MASK32
        if self.active_clock_hz != previous_rate:
            self._tick_remainder = 0
            self._refresh_tick_rate()

    def write_sa_mx(self, value: int) -> None:
        """Store ICSSG_SA_MX_REG (ICSS CFG + 0x40); read-only bits stay zero."""
        self.sa_mx = value & SA_MX_WRITABLE

    @property
    def pwm_efc_en(self) -> bool:
        """ICSSG_SA_MX_REG[16] PWM_EFC_EN: auto-clear CMP_STATUS."""
        return bool(self.sa_mx & SA_MX_PWM_EFC_EN)

    @property
    def global_time_units(self) -> int:
        return self._global_time_units

    @property
    def time_units_per_second(self) -> int:
        return self._time_units_per_second

    @property
    def now_ns(self) -> Fraction:
        return Fraction(self._global_time_units * 1_000_000_000,
                        self._time_units_per_second)

    def core_clock_hz(self, core: str) -> Fraction:
        timeline = self._core_timelines[core]
        return Fraction(self._time_units_per_second, timeline.cycle_units)

    def core_time_units(self, core: str, cycles: int) -> int:
        """Return *core*'s absolute virtual time for its cumulative cycle count."""
        timeline = self._core_timelines[core]
        return timeline.base_time_units + (
            cycles - timeline.base_cycles
        ) * timeline.cycle_units

    def core_time_ns(self, core: str, cycles: int) -> Fraction:
        """Return *core*'s absolute virtual time in nanoseconds."""
        return Fraction(
            self.core_time_units(core, cycles) * 1_000_000_000,
            self._time_units_per_second,
        )

    def nanoseconds_to_units(self, nanoseconds: float | str) -> Fraction:
        return Fraction(str(nanoseconds)) * self._time_units_per_second / 1_000_000_000

    def time_units_to_ns(self, units: int | Fraction) -> Fraction:
        return Fraction(units) * 1_000_000_000 / self._time_units_per_second

    def rebase_core(self, core: str, cycles: int = 0) -> None:
        """Place a reset core at the current shared time without rewinding it."""
        timeline = self._core_timelines[core]
        timeline.base_cycles = cycles
        timeline.last_cycles = cycles
        timeline.base_time_units = self._global_time_units

    def observe_core_cycles(self, core: str, cycles: int) -> None:
        """Advance the shared IEP to the furthest core time seen so far."""
        if cycles < 0:
            raise ValueError("PRU cycle counters cannot be negative")
        timeline = self._core_timelines[core]
        if cycles < timeline.last_cycles:
            self.rebase_core(core, cycles)
        timeline.last_cycles = cycles
        core_time_units = self.core_time_units(core, cycles)
        if core_time_units <= self._global_time_units:
            return

        elapsed_units = core_time_units - self._global_time_units
        self._global_time_units = core_time_units
        if self._tick_numerator == 0:
            return
        if self._ticks_per_time_unit:
            whole_ticks = elapsed_units * self._ticks_per_time_unit
        else:
            whole_ticks, self._tick_remainder = divmod(
                self._tick_remainder + elapsed_units * self._tick_numerator,
                self._tick_denominator,
            )
        self._advance_ticks(whole_ticks)

    @property
    def global_cfg(self) -> int:
        return self._global_cfg

    @global_cfg.setter
    def global_cfg(self, value: int) -> None:
        value &= _MASK32
        # CNT_ENABLE and DEFAULT_INC are the modeled timing fields. Same-value
        # writes and changes to other bits must not disturb fractional phase.
        timing_changed = bool((self._global_cfg ^ value) & 0xF1)
        self._global_cfg = value
        if timing_changed:
            self._tick_remainder = 0
            self._refresh_tick_rate()
        # Stopping the counter at COUNT == 0 enters the transparent copy.
        if self._shadow_copy_is_transparent():
            self._load_shadow()

    @property
    def cmp_cfg(self) -> int:
        return self._cmp_cfg

    @cmp_cfg.setter
    def cmp_cfg(self, value: int) -> None:
        value &= _MASK32
        was_shadow = self.shadow_en
        newly_enabled = value & ~self._cmp_cfg & 0x1FFFE
        self._cmp_cfg = value
        if self.shadow_en != was_shadow:
            self._shadow_mode_changed()
        if newly_enabled and not self.shadow_en:
            # Measured: the compare is >=. Enabling CMPj with COUNT >= CMPj sets
            # CMP_STATUS[j] at once, also with the counter stopped.
            for j in range(NUM_COMPARE):
                if newly_enabled & (1 << (j + 1)) and self.count >= self.compare[j]:
                    self.cmp_status |= 1 << j
        self._notify_cmp_cfg()

    def add_cmp_cfg_listener(self, listener) -> None:
        """Call *listener*() after every IEP_CMP_CFG write or snapshot restore."""
        self._cmp_cfg_listeners.append(listener)

    def _notify_cmp_cfg(self) -> None:
        for listener in list(self._cmp_cfg_listeners):
            listener()


    @property
    def shadow_en(self) -> bool:
        """IEP_CMP_CFG_REG[17] SHADOW_EN: 32-bit counter, shadowed compares."""
        return bool(self._cmp_cfg & CMP_CFG_SHADOW_EN)

    def _shadow_mode_changed(self) -> None:
        self._pending_cmp0_reset = False
        if not self.shadow_en:
            return
        # Measured on LP-AM243 ICSSG0 and LP-AM261 ICSSM0 (register level):
        # entering shadow mode keeps the active low word and does NOT seed the
        # shadow from it. CMPj_REG1 keeps its previous contents, the old upper
        # word of the 64-bit compare (normally 0), so the next shadow->active
        # copy loads that word.
        for j in range(NUM_COMPARE):
            self.shadow[j] = (self.compare[j] >> 32) & _MASK32
            self.compare[j] &= _MASK32
        self.count &= _MASK32
        if self._shadow_copy_is_transparent():
            self._load_shadow()

    def _shadow_copy_is_transparent(self) -> bool:
        """True while the shadow->active copy also runs between resets.

        Measured: with the counter stopped and COUNT == 0 the active register
        follows the shadow at once. With COUNT != 0 stopped there is no copy
        until the first reset or rollover after the counter is enabled.
        """
        return self.shadow_en and not self.count_enabled and self.count == 0

    def _load_shadow(self) -> None:
        """Copy every shadow compare into its active register (shadow mode only)."""
        if not self.shadow_en:
            return
        for j in range(NUM_COMPARE):
            self.compare[j] = self.shadow[j] & _MASK32

    def add_compare_listener(self, listener) -> None:
        """Call *listener*(CompareEvent) on every compare hit."""
        self._compare_listeners.append(listener)

    def remove_compare_listener(self, listener) -> None:
        self._compare_listeners.remove(listener)

    def _emit_compare_event(self, index: int) -> None:
        if self._compare_listeners:
            event = CompareEvent(index, self.count, self._clock_ticks)
            for listener in list(self._compare_listeners):
                listener(event)

    @property
    def _event_mode(self) -> bool:
        """True when behaviour needs event-by-event evaluation."""
        return bool(self.shadow_en or self.pwm_efc_en or self._compare_listeners
                    or self._pending_cmp0_reset
                    or (self.cmp0_rst_cnt_en and self.cmp_enabled(0)))

    def _refresh_tick_rate(self) -> None:
        if not self.count_enabled:
            self._tick_numerator = 0
            self._tick_denominator = 1
            self._ticks_per_time_unit = 0
            return
        active_clock = self.active_clock_hz
        numerator = active_clock.numerator
        denominator = active_clock.denominator * self._time_units_per_second
        divisor = gcd(numerator, denominator)
        numerator //= divisor
        denominator //= divisor
        self._tick_numerator = numerator
        self._tick_denominator = denominator
        self._ticks_per_time_unit = (
            numerator // denominator if numerator % denominator == 0 else 0
        )

    def _advance_ticks(self, ticks: int) -> None:
        if ticks <= 0 or not self.count_enabled:
            return
        if self._event_mode:
            self._advance_events(ticks)
            return
        self._clock_ticks += ticks
        increment = self.default_inc
        if not (self.cmp_cfg & 0x1FFFE):
            self.count = (self.count + ticks * increment) & _MASK64
            return
        modulus = 1 << 64
        divisor = gcd(increment, modulus)
        period = modulus // divisor
        inverse = pow(increment // divisor, -1, period) if increment else 0

        def hit_distance(start: int, value: int) -> int | None:
            delta = (value - start) & _MASK64
            if not increment:
                return 1 if delta == 0 else None
            if delta % divisor:
                return None
            distance = ((delta // divisor) * inverse) % period
            return distance or period

        def record_hits(start: int, length: int) -> None:
            for j in range(NUM_COMPARE):
                if self.cmp_enabled(j):
                    distance = hit_distance(start, self.compare[j])
                    if distance is not None and distance <= length:
                        self.cmp_status |= 1 << j

        record_hits(self.count, ticks)
        self.count = (self.count + ticks * increment) & _MASK64

    def _step_one(self) -> None:
        """Advance exactly one IEP clock in shadow/efficiency/listener mode.

        This is the reference for the mode; `_advance_events` only skips clocks
        on which nothing observable happens and then calls this one.
        """
        shadow = self.shadow_en
        mask = _MASK32 if shadow else _MASK64
        self._clock_ticks += 1
        if self.pwm_efc_en:
            # SPRUIM2J CMP_STATUS: "If PWM_EFC_EN is set, hardware will auto
            # clear the bit on next clock cycle." Done before this clock's
            # compares so a hit on this clock is still visible afterwards.
            self.cmp_status = 0
        if self._pending_cmp0_reset:
            # CMP0_RST_CNT_EN resets the counter on the clock after the hit, in
            # 32-bit shadow and 64-bit mode alike (period N+1; measured on
            # LP-AM243 and LP-AM261). The reset clock loads the shadow copies
            # in shadow mode and is not itself compared (a compare of 0 never
            # fires; upstream #73).
            self._pending_cmp0_reset = False
            self.count = 0
            self._load_shadow()
            self._counter_reset = True
            return
        total = self.count + self.default_inc
        self.count = total & mask
        if shadow and total > mask:
            # 32-bit rollover also loads the shadow copies.
            self._load_shadow()
        hit0 = False
        for j in range(NUM_COMPARE):
            if self.cmp_enabled(j) and self.count == self.compare[j]:
                self.cmp_status |= 1 << j
                self._emit_compare_event(j)
                if j == 0:
                    hit0 = True
        if hit0 and self.cmp0_rst_cnt_en:
            self._pending_cmp0_reset = True

    def _clocks_to_next_event(self, increment: int, mask: int) -> int | None:
        """Clocks until the next one that changes more than the count."""
        if self._pending_cmp0_reset or (self.pwm_efc_en and self.cmp_status):
            return 1
        modulus = mask + 1
        best = None
        if self.shadow_en and increment:
            best = (modulus - self.count + increment - 1) // increment
        divisor = gcd(increment, modulus)
        period = modulus // divisor
        inverse = pow(increment // divisor, -1, period) if increment else 0
        for j in range(NUM_COMPARE):
            if not self.cmp_enabled(j):
                continue
            delta = (self.compare[j] - self.count) & mask
            if not increment:
                distance = 1 if delta == 0 else None
            elif delta % divisor:
                distance = None
            else:
                distance = (((delta // divisor) * inverse) % period) or period
            if distance is not None and (best is None or distance < best):
                best = distance
        return best

    def _advance_events(self, ticks: int) -> None:
        increment = self.default_inc
        mask = _MASK32 if self.shadow_en else _MASK64
        last_key = None
        last_remaining = 0
        while ticks > 0:
            distance = self._clocks_to_next_event(increment, mask)
            if distance is None or distance > ticks:
                self.count = (self.count + ticks * increment) & mask
                self._clock_ticks += ticks
                return
            quiet = distance - 1
            if quiet:
                self.count = (self.count + quiet * increment) & mask
                self._clock_ticks += quiet
            self._counter_reset = False
            self._step_one()
            ticks -= distance
            if self._counter_reset and not self._compare_listeners:
                # Two consecutive resets that leave identical state mean the
                # sequence repeats every `period` clocks; skip whole periods.
                key = (tuple(self.compare), self.cmp_status,
                       self._pending_cmp0_reset)
                if key == last_key:
                    period = last_remaining - ticks
                    skipped = (ticks // period) * period
                    ticks -= skipped
                    self._clock_ticks += skipped
                    last_key = None
                else:
                    last_key = key
                    last_remaining = ticks

    # -- configuration views --------------------------------------------
    @property
    def count_enabled(self) -> bool:
        return bool(self.global_cfg & 0x1)

    @property
    def default_inc(self) -> int:
        """IEP_GLOBAL_CFG_REG[7:4]. A DEFAULT_INC of 0 does not advance."""
        return (self.global_cfg >> 4) & 0xF

    @property
    def cmp0_rst_cnt_en(self) -> bool:
        return bool(self.cmp_cfg & 0x1)

    def cmp_enabled(self, j: int) -> bool:
        """IEP_CMP_CFG_REG[16:1]: CMP_EN bit 1 maps to CMP0."""
        return bool(self.cmp_cfg & (1 << (j + 1)))

    def cap_enabled(self, n: int) -> bool:
        return bool(self.cap_cfg & (1 << n))

    def cap_valid(self, n: int) -> bool:
        return bool(self.cap_status & (1 << n))

    # -- capture ---------------------------------------------------------
    def capture_event(self, n: int) -> bool:
        """Latch the current counter into capture slot *n*.

        Returns True if a value was stored. A disabled slot stores nothing, and
        an already-valid slot is left alone until software clears its valid
        bit. CAP_CFG synchronization/source bits do not change this latch policy.
        """
        if not 0 <= n < NUM_CAPTURE:
            raise ValueError(f"capture slot {n} out of range")
        if not self.cap_enabled(n):
            return False
        if self.cap_valid(n):
            return False
        self.capture[n] = self.count
        self.cap_status |= 1 << n
        return True

    # -- timeline --------------------------------------------------------
    def tick(self) -> None:
        """Advance one ICSSG_IEP_CLK cycle."""
        if not self.count_enabled:
            return
        if self._event_mode:
            self._step_one()
            return
        self._clock_ticks += 1
        self.count = (self.count + self.default_inc) & _MASK64

        for j in range(NUM_COMPARE):
            if self.cmp_enabled(j) and self.count == self.compare[j]:
                self.cmp_status |= 1 << j

    # -- register access -------------------------------------------------
    def read32(self, offset: int) -> int:
        if offset == GLOBAL_CFG:
            return self.global_cfg
        if offset == GLOBAL_STATUS:
            return self.global_status
        if offset == COUNT_REG0:
            return self.count & _MASK32
        if offset == COUNT_REG1:
            if self.shadow_en:
                return 0                      # 32-bit counter: no upper word
            return (self.count >> 32) & _MASK32
        if offset == CMP_CFG:
            return self.cmp_cfg
        if offset == CMP_STATUS:
            return self.cmp_status
        if offset == CAP_CFG:
            return self.cap_cfg
        if offset == CAP_STATUS:
            return self.cap_status
        if CAPR0_REG0 <= offset < CAPR0_REG0 + NUM_CAPTURE * 8:
            n, half = divmod(offset - CAPR0_REG0, 8)
            v = self.capture[n]
            return v & _MASK32 if half == 0 else (v >> 32) & _MASK32
        if offset in (RXIPG0, RXIPG1):
            return self.rxipg[(offset - RXIPG0) >> 2]
        slot = _compare_slot(offset)
        if slot is not None:
            j, half = slot
            if self.shadow_en:
                # REG0 = read-only active value, REG1 = read/write shadow.
                return (self.compare[j] & _MASK32 if half == 0
                        else self.shadow[j])
            v = self.compare[j]
            return v & _MASK32 if half == 0 else (v >> 32) & _MASK32
        return 0

    def write32(self, offset: int, value: int) -> None:
        value &= _MASK32
        if offset == GLOBAL_CFG:
            self.global_cfg = value
        elif offset == GLOBAL_STATUS:
            self.global_status = value
        elif offset == COUNT_REG0:
            self.count = (self.count & ~_MASK32) | value
            # Writing 0 to a stopped counter enters the transparent copy.
            if self._shadow_copy_is_transparent():
                self._load_shadow()
        elif offset == COUNT_REG1:
            if not self.shadow_en:            # 32-bit counter: no upper word
                self.count = (self.count & _MASK32) | (value << 32)
        elif offset == CMP_CFG:
            self.cmp_cfg = value
        elif offset == CMP_STATUS:
            # 16 status bits, write 1h to clear.
            self.cmp_status &= ~(value & 0xFFFF)
        elif offset == CAP_CFG:
            self.cap_cfg = value
        elif offset == CAP_STATUS:
            # Valid bits, write 1 to clear - the same convention as CMP_STATUS.
            self.cap_status &= ~value
        elif CAPR0_REG0 <= offset < CAPR0_REG0 + NUM_CAPTURE * 8:
            # Capture registers are read-only in hardware; a write is ignored
            # rather than silently corrupting a timestamp.
            pass
        elif offset in (RXIPG0, RXIPG1):
            self.rxipg[(offset - RXIPG0) >> 2] = value & _RXIPG_MASK
        elif (slot := _compare_slot(offset)) is not None:
            j, half = slot
            if self.shadow_en:
                if half != 0:
                    self.shadow[j] = value
                    if self._shadow_copy_is_transparent():
                        self.compare[j] = value
                else:
                    # Measured: the data is discarded, the shadow is copied
                    # into the active register and CMP_STATUS[j] is cleared.
                    self.compare[j] = self.shadow[j]
                    self.cmp_status &= ~(1 << j)
            elif half == 0:
                self.compare[j] = (self.compare[j] & ~_MASK32) | value
                # Measured: a REG0 write clears CMP_STATUS[j]; with the counter
                # running and COUNT >= the new compare, the (>=) compare sets it
                # again. A stopped counter does not (nothing clocks the compare).
                self.cmp_status &= ~(1 << j)
                if (self.cmp_enabled(j) and self.count_enabled
                        and self.count >= self.compare[j]):
                    self.cmp_status |= 1 << j
            else:
                self.compare[j] = (self.compare[j] & _MASK32) | (value << 32)
        # Unimplemented offsets are ignored rather than faulting.

    # -- byte-addressed access used by the memory bus --------------------
    def read(self, offset: int, length: int) -> bytes:
        out = bytearray()
        for i in range(length):
            byte_off = offset + i
            word = self.read32(byte_off & ~0x3)
            out.append((word >> ((byte_off & 0x3) * 8)) & 0xFF)
        return bytes(out)

    def write(self, offset: int, data: bytes) -> None:
        # Group by 32-bit word so write-1-to-clear and the 64-bit halves see a
        # whole word, which is how firmware always accesses these registers.
        words: dict[int, list[int | None]] = {}
        for i, b in enumerate(data):
            byte_off = offset + i
            w = byte_off & ~0x3
            words.setdefault(w, [None, None, None, None])[byte_off & 0x3] = b
        for w, parts in words.items():
            if any(p is None for p in parts):
                cur = self.read32(w)
                parts = [p if p is not None else (cur >> (k * 8)) & 0xFF
                         for k, p in enumerate(parts)]
            self.write32(w, parts[0] | (parts[1] << 8) | (parts[2] << 16) | (parts[3] << 24))

    def snapshot(self) -> dict:
        return {
            "global_cfg": self.global_cfg,
            "global_status": self.global_status,
            "count": self.count,
            "cmp_cfg": self.cmp_cfg,
            "cmp_status": self.cmp_status,
            "compare": list(self.compare),
            "shadow": list(self.shadow),
            "pending_cmp0_reset": self._pending_cmp0_reset,
            "sa_mx": self.sa_mx,
            "clock_ticks": self._clock_ticks,
            "cap_cfg": self.cap_cfg,
            "cap_status": self.cap_status,
            "capture": list(self.capture),
            "rxipg": list(self.rxipg),
            "iepclk": self.iepclk,
            "external_clock_hz": self.external_clock_hz,
            "ocp_clock_hz": self.ocp_clock_hz,
            "active_clock_hz": self.active_clock_hz,
            "global_time_units": self._global_time_units,
            "tick_remainder": self._tick_remainder,
            "core_timelines": {
                name: {
                    "base_cycles": timeline.base_cycles,
                    "base_time_units": timeline.base_time_units,
                    "last_cycles": timeline.last_cycles,
                }
                for name, timeline in self._core_timelines.items()
            },
        }

    def restore(self, snapshot: dict) -> None:
        """Restore IEP registers and shared-time bookkeeping from a snapshot."""
        self._global_cfg = snapshot["global_cfg"] & _MASK32
        self.global_status = snapshot.get("global_status", 0) & _MASK32
        self.count = snapshot["count"] & _MASK64
        self._cmp_cfg = snapshot["cmp_cfg"] & _MASK32
        self._notify_cmp_cfg()
        self.cmp_status = snapshot["cmp_status"] & 0xFFFF
        self.compare = list(snapshot["compare"])
        self.shadow = list(snapshot.get("shadow", [0] * NUM_COMPARE))
        self._pending_cmp0_reset = snapshot.get("pending_cmp0_reset", False)
        self.sa_mx = snapshot.get("sa_mx", 0) & SA_MX_WRITABLE
        self._clock_ticks = snapshot.get("clock_ticks", 0)
        self.cap_cfg = snapshot.get("cap_cfg", 0) & _MASK32
        self.cap_status = snapshot.get("cap_status", 0) & _MASK32
        self.capture = list(snapshot.get("capture", [0] * NUM_CAPTURE))
        self.rxipg = list(snapshot.get("rxipg", [_RXIPG_RESET, _RXIPG_RESET]))
        self.iepclk = snapshot.get("iepclk", self.iepclk) & _MASK32
        self.external_clock_hz = snapshot.get("external_clock_hz", self.external_clock_hz)
        self.ocp_clock_hz = snapshot.get("ocp_clock_hz", self.ocp_clock_hz)
        self._global_time_units = snapshot.get("global_time_units", 0)
        self._tick_remainder = snapshot.get("tick_remainder", 0)
        for name, state in snapshot.get("core_timelines", {}).items():
            timeline = self._core_timelines.get(name)
            if timeline is None:
                continue
            timeline.base_cycles = state["base_cycles"]
            timeline.base_time_units = state["base_time_units"]
            timeline.last_cycles = state["last_cycles"]
        self._refresh_tick_rate()
