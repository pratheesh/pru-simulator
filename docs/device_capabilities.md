# Device capabilities

`core.device_capabilities.get_device_capabilities(target)` is the single query
for immutable silicon capabilities. `Simulator.capabilities` and each core's
`capabilities` expose its result. Targets are case insensitive and accept the
config's `#` inline comments. Missing targets default to AM243x; unknown names
raise `ValueError`. The target profile supplies the core version; the legacy
`core_version` config field does not select a different ISA.

Every target has the MII_RT Ethernet receive and transmit model, AM62x included;
there is no capability flag for it. See "MII_RT on AM62x" below.

Capabilities describe hardware presence, including hardware that is not yet
simulated. Broadside IDs are the union across the subsystem: existing core
restrictions still apply (for example, XFR2TR is RTU only). TX_PRU is present in
ICSSG silicon but is not simulated. All four supported targets use V4 ISA;
ICSSM is not a V3 instruction-set restriction.

| Target | Core version | Broadside ID set below | RTU | TX_PRU | `icssg_pwm` | Source |
|---|---|---|---|---|---|---|
| AM243x | V4 | ICSSG | true | true | true | SPRUIM2J §§6.4.1–6.4.4, Table 6-60, §6.4.10 (PWM) |
| AM64x | V4 | ICSSG | true | true | true | SPRUIM2J covers both AM64x and AM243x, same sections |
| AM261x | V4 | ICSSM | false | false | false | SPRUJB6B §§7.3.1–7.3.4, Table 7-35; §7.3.1.2 (integrated PWM module not supported); V4 clarification from TI hardware owners in [#32](https://github.com/TexasInstruments/pru-simulator/issues/32#issuecomment-6115296936) |
| AM263x | V4 | ICSSM | false | false | false | Inferred from the AM261x table (SPRUJB6B Table 7-35) plus the hardware-owner statement in [#32](https://github.com/TexasInstruments/pru-simulator/issues/32) that AM261x/AM263x ICSSM are equivalent; no AM263x TRM was reviewed |

The PWM flag means the **ICSSG PWM module**, not SoC ePWM or firmware-generated
PWM. With the flag false no PWM peripheral is instantiated. The PWM CFG words
(`0x130..0x16C`) are then an absent ICSSG-only block: reads return zero and writes
are dropped by default, and `[device] icssg_only_blocks = strict` raises instead.
On LP-AM261 ICSSM0 silicon those words read as zero without a fault (reads only,
measured through the PRU and JTAG; writes not measured). See `docs/icssg_pwm.md`
and `docs/icssm_absent_blocks.md`.

## Broadside IDs

TRM entries without `0x` are decimal. ICSSM's exact set (SPRUJB6B Table 7-35) is:

| Widget | IDs |
|---|---|
| MAC, CRC | 0, 1 |
| SPAD banks 0–2 | 10, 11, 12 |
| RX L2, TX L2 | 20, 21, 40 (RX L2 20/21 and TX L2 40 modelled on PRU0/1, see below) |
| XFR2VBUS | 0x60–0x63 |

ICSSG adds these IDs (SPRUIM2J Table 6-60, pp.572–573):

| Widget | IDs |
|---|---|
| SUM32, stitch FIFO, queue pointer | 2, 8, 9, 38, 39, 47, 49 |
| IPC SPAD, RX classifier | 15, 22 |
| FDB / broadside RAM / RX data, depending on core and mode | 30–35, 38, 48, 49 |
| XFR2PSI and shared access | 0x50–0x54, 0x58, 0x59 |
| TX_PRU XFR2VBUS read | 0x64 |
| XFR2TR | 0x70–0x72 |
| Spinlock, BSWAP, queue empty | 0x90, 0xA0–0xA2, 0xF0 |

The fourth PSI receive thread, 0x54, supplements Table 6-60's abbreviated
0x50–0x53 range: Table 6-108 (XFR STATUS has four `rx_ready`/`tx_ready` bits,
one per PSI-L thread) and the XFRDMA statement that XID N serves the N-th
thread, together with TI `icss_xfer_defines.inc` and the independent silicon
observations documented in `xfr/xfrdma_accelerator.py`, justify it.

## Absent and unmodelled transfers

AM261x/AM263x instantiate only MAC, CRC and XFR2VBUS accelerators. Shared SPAD
banks remain available. They have no BSWAP, PSI DMA, IPC SPAD or XFR2TR; the
simulator now exposes only PRU0 and PRU1 on those targets. ICSSG's existing
accelerators and four simulated PRU/RTU cores remain available.

The web UI follows this: on those targets the scratchpad state has no IPC
bank and the IPC toggle is hidden.

On LP-AM261 ICSSM0 PRU0, with R2–R9 preloaded, `XIN 161, &r2, 16` zeroed R2–R5
and left R6–R9 intact ([silicon report in #32](https://github.com/TexasInstruments/pru-simulator/issues/32)).
The simulator writes zero bytes only to the requested destination range.
This silicon observation applies to **AM261x BSWAP_4_8 XIN only**; it establishes
neither other absent IDs' behaviour nor AM263x silicon behaviour.

All absent/unmodelled IDs reuse `PRUCore.unsupported_xfr`: one warning per ID,
a record for every transfer, and the existing zero-read / discard-write
compatibility fallback. Warnings explicitly identify this fallback as unverified
for other absent IDs. Set `core.strict_unsupported_xfr = True` to raise
`UnsupportedXFRError` before the transfer changes registers or bus state.
Strict mode also rejects the measured BSWAP ID so firmware can be checked for
unsupported accelerator use. Reset clears the diagnostic record.
Explicit caller registrations in `core.accelerators` still take precedence,
allowing custom models and instrumentation; built-in construction is filtered.

No repository assembly example uses BSWAP on AM26x. The external OpenPRU
`examples/fft/split_radix_fft_4k_single_core` AM261x-LP build cited in #32 does:
`fft_windowed_4k.asm` uses `xin BSWAP_4_8_XID, &CC1, 16` without a device guard.
It now receives zero data with a diagnostic instead of reaching the ICSSG
BSWAP model (which previously rejected that transfer length).
The repository's `source/xfr_test.asm` also writes IPC SPAD 15; on ICSSM this
now warns and discards the write, while its R10 scratchpad result stays 0xCAFE.

Regression tests run CRC, CRC bit-mirror, scratchpad and the multiply-only
section of the MAC example on both ICSSM targets. The complete MAC example has
an inherited discrepancy: its dot-product section returns 23 instead of the
header's 32 on both the base and this change. That section lacks the operand
latency handling needed by the existing MAC model; it is outside this change.

AM263x reserved C10 (#79), constant-table fallback rules, V3 ISA enforcement,
new accelerator/peripheral implementations and hardware validation are outside
this change. In particular C10 is unchanged pending AM263x silicon evidence.

## RX L2 (IDs 20 and 21) is modelled

`XIN`/`XOUT`/`XCHG` to IDs 20 and 21 no longer reach the unsupported-transfer
fallback on PRU0 and PRU1 of every target: they are the two RX L2 banks of the
MII_RT receive model (`mii_rt/`, SPRUIM2J 6.4.11.2.3.7, SPRUJB6 7.3.10.2.3.7).
They record nothing in `unsupported_xfr` and strict mode accepts them, on every
target. RTU
cores on ICSSG do not get the banks. TX L2 (ID 40) is modelled, see the TX section
below. On
ICSSG ID 22 is the RX_L2_DONE register (R11 bit 31, SPRUIM2J Table 6-137); the
RX classifier flags of that table are not modelled and ID 22 reads back what was
written. On ICSSM the manual does not list XFR ID 22; an LP-AM261 answers it and
acts as an LP-AM243 does (MEASURED, one board). AM263x and AM62x use the ICSSM
path and have ID 22 INFERRED from the LP-AM261, not measured.

The receive model covers the R31 RX interface and RX L1 FIFO, the RX L2 banks
with status / IET meta data, CRC32 and RX_ERR handling, frame-size and
preamble-count checks, and the `MII_RT_RXCFG0/1`, `MII_RT_RX_FRMS0/1`,
`MII_RT_RX_PCNT0/1`, `MII_RT_RX_ERR0/1`, `MII_RT_RX_FIFO_LEVEL0/1` and
`ICSS_G_CFG` registers at `0x32000` / `0x33000`. It is
driven from the host with `sim.mii_rt.port(n).inject_frame(...)` and publishes
RX_SOF / RX_SFD / RX_CRC / RX_EOF / RX_ERR / RX_OVERFLOW through
`sim.intc.raise_event`. Each receiver reads the wire up to its own core's time.
Resetting one core keeps the queued frames; `hard_reset` drops them.
Not modelled on the receive side: ERROR_NIBBLE,
RX_ERR32, the SFD/ERR raw modes and the RX classifier. R31 is routed to the
receiver only while `GPCFG` PRU_GP_MUX_SEL is 2h (MII). `RX_BYTE_SWAP0/1`
swaps the byte pair in R31 and in the RX L2 banks (Table 6-145); the L2 mapping
(buffer offsets 2k and 2k+1) is an assumption taken from the TRM's halfword
notation. The AM261x and AM263x manuals have no register chapter for the ICSSM;
the AM62x manual (SPRUIV7D 14.3.4.1.16) describes the same kind of ICSSM block
and is the source of the ICSSM register layout here (INFERRED for AM261x and
AM263x; docs/mii_rt_rx_families.md rows 13, 14, 17, 19, 20, 21). Per family:

* `RXCFG0/1`: all of bits 0..9 writable on ICSSG and ICSSM; RXCFG1 resets to 8h.
* `RX_ERR0/1` (50h/54h): four status bits, write 1 to clear, on every family
  (ICSSM used to keep plain storage). Bit 3 and bit 2 are measured on an LP-AM243
  (ICSSG); bit 2 is also measured on an LP-AM261 (ICSSM: set by a short frame,
  write 1 to clear). Bits 1 and 0 (preamble count errors) are set on every family by
  the conditions that already raise R31 bit 26 and `RX_ERROR`; they are in the
  manuals and not measured.
* `RX_FIFO_LEVEL0/1` (60h/64h): read-only byte count of the RX L1 FIFO on ICSSG,
  ICSSM and the am437x profile; absent with the am335x profile.
* `ICSS_G_CFG` (offset 0 of the `0x33000` window, reset 1h; 10001h on ICSSG):
  only the documented fields are writable: TX_L1_EN, TX_L2_EN, RX_L2_G_EN, the
  two MII mode fields and RX_SFD_TX_SOF_EN (mask 47Fh on ICSSM), plus SGMII_MODE
  and four more bits on ICSSG (mask 10F7Fh). SPRUJB6 lists MII_G_RT_CFG in its
  local memory map (Table 7-37) and constant C16 = 0x3_3000 (Table 7-40) and
  calls the RX L2 bit `ICSS_M_CFG[2]` RX_L2_G_EN. The hardware queues of that
  block start at offset D00h, not at offset 0. On an LP-AM261 (ICSSM) the reset
  value 1h was read before any PRU ran (MEASURED); AM263x and AM62x INFERRED. What
  the bit does is in the next paragraph (evidence note items 8 and 10).

Backpressure after RX_L2_EOF holds the RX L1 FIFO only while ICSS_G_CFG[2]
RX_L2_G_EN is 1; with the bit at its reset value 0 a second frame is taken and
nothing is held. The condition is the one method `RxPath.backpressure_applies()`.
MEASURED on an LP-AM243 (ICSSG) and on an LP-AM261 (ICSSM): one board of each, one
port each, MII loopback in the PHY, 100 Mbit/s, frames of 44, 40 and 100 bytes after
the SFD, FCS included (44 and 40 are runts), RX_L2_EN, RX_EOF_SCLR_DIS and
RX_CUT_PREAMBLE set, two runs each from its own power-up. SPRUJB6B 7.3.10.2.3.7 and
SPRUIM2J 6.4.11.2.3.7 describe the hold without the condition; SPRUIV7D says the bit
enables "backpressure RX L2". AM64x is INFERRED from the LP-AM243; AM263x and AM62x
are INFERRED from the LP-AM261 (same ICSSM path, not measured on them). What the rules
say beyond these cases stays INFERRED. The measured rows
(second frame, RX_L2_DONE, RX_RESET, RX_EOF_CLR, R31 flags, write pointer) and the
gaps are in open items 8 and 10 of docs/mii_rt_rx_families.md.

## MII_RT on AM62x

The AM62x manual (SPRUIV7D) documents the same register block as the AM261x and
AM263x manuals (same offsets and IDs). The simulator therefore gives the AM62x the
same receive model through the same code path (that the silicon is the same block
is INFERRED, not measured; and, for the RX L2 rules measured on the LP-AM261, INFERRED from that board): the `0x32000` / `0x33000` windows, XIN/XOUT IDs 20/21, the R31 receive
bits, frame injection, RX_ERR, RX_FIFO_LEVEL, the ICSS_G_CFG masks and the
backpressure switch. SPRUIV7D documents the block: its own
register summaries (14.3.4.1.12 to .14, fields in 14.3.4.1.16), IDs 20/21 in
Table 7-29, the GPI mode 2h that routes R31 to the MII_RT, and MII receive
signals in the PRUSS I/O signal table (Table 7-28).

The same manual lists "Ethernet (MII, MDIO, Industrial Communication
Protocols)" as not supported on this family (4.3.4.1). Both statements are
true of the documents and the model keeps them visible: it is modelled from
the manual and shared with AM261x, not measured on an AM62x, and TI lists
Ethernet on the AM62x PRUSS as unsupported. How the silicon behaves when
firmware uses the block is not stated; open item 1 of
docs/mii_rt_rx_families.md names the test that would decide it. The simulator
does not model MDIO.

The transmit half is in the same block and attaches to every target that has it,
so the AM62x has the TX L2 (ID 40), the TX L1 FIFO, the direct connection and
the `MII_RT_TXCFG` / `TX_IPG` / `TX_CRC` / `TX_FIFO_LEVEL` registers too. That
is INFERRED, not measured: the transmit half brings no AM62x evidence of its own
(nothing was read or measured for the AM62x transmit path, and its TX L1 depth
is the ICSSM value of 40 bytes, not measured on any ICSSM part), and the same
caveat about Ethernet on the AM62x PRUSS applies. It is kept as the transmit
half had it; whether the AM62x should have transmit at all is open.

## Older PRU-ICSS receive profiles (AM335x, AM437x)

`Simulator(config, mii_rx_profile="am335x")` or `"am437x"` (and
`MiiRt(..., rx_profile=...)`) selects the receive behaviour of the older
PRU-ICSS. There is no AM335x or AM437x target: the profile replaces the MII
receive behaviour only, and the instruction set, memory map, constant table and
every other block stay those of the chosen target. On AM62x it works as on
AM261x. The profile
changes only what the evidence in docs/mii_rt_rx_families.md shows:

* `RXCFG0/1` bits 1 and 7..9 are reserved (writes to them are ignored).
* No `MII_G_RT` window (no `ICSS_G_CFG`): 0x33000 is not mapped and the RX L2
  never enters IET meta-data mode.
* The RX L2 does not back-pressure the RX L1 FIFO after an EOF; it is a
  cyclic 64-byte buffer the firmware must read in time. There is no
  `RX_L2_DONE`: the host call `RxPath.l2_done()` raises.
* `MII_RT_RX_ERR0/1` (50h/54h) carry all four status bits (max/min frame, max/min
  preamble) and clear on write 1, as on the default families. The manual calls
  the register read-only; the TI firmware and the ICSSG register say write 1
  clears (open item 2).
* Speed is 10/100 Mbit/s (1 Gbit/s raises).
* `am437x` only: `MII_RT_RXFLV0/1` at 60h/64h read the number of bytes in the RX
  L1 FIFO (SPRUHL7I 30.5.7.17/18). The register is absent on AM335x; ICSSG and
  ICSSM have it too (SPRUIM2J Table 14-11343, SPRUIV7D) and the default model
  implements it there.

None of the rules measured on an LP-AM261 or an LP-AM243 below applies to the older
parts: there is no board evidence for them, so the documented behaviour is used. A
reset-only write clears the R31 flags, the *_CLR bits act on the next instruction,
and a late `RX_EOF_CLR` does not mark the frame. Each of these is **not measured**
on an older part; whether the older silicon shares the quirks of the two measured
families is open. The evidence note lists the smallest board test for each.

What a full AM335x or AM437x target would need (not done here, and the older
core's instruction set was not compared with the V4 model at all): its PRU
instruction set and register file checked against the manual; its memory map
(AM335x has one PRU-ICSS; AM437x has two with different local maps, and
SPRUHL7I lists 8 KB of data memory for PRU-ICSS1 and 4 KB for PRU-ICSS0) and
its own constant table; one MII_RT instance per subsystem on AM437x (the model
has one); the PRU-ICSS INTC, which the older firmware uses to see RX_EOF (R31
bits 30/31); and the IEP, ECAP, UART and MDIO blocks. The receive model above is
only the MII_RT part.

The transmit half has a setting of its own: `Simulator(config,
mii_tx_profile="am335x")` or `MiiRt(..., tx_profile="am335x")` (evidence and open
questions: docs/mii_rt_tx_older_pru_icss.md). The two settings are independent:
an older PRU-ICSS takes both (`mii_rx_profile` "am335x" or "am437x" and
`mii_tx_profile` "am335x"), and either can be used alone. The receive setting
removes the `MII_G_RT` window, so with only `mii_rx_profile` set `ICSS_G_CFG` is
not mapped and the transmit half reads `TX_L1_EN` at its reset value (on) and
`TX_L2_EN` at 0. The transmit setting ignores `ICSS_G_CFG` on its own. There is
no `am437x` transmit profile; whether the AM437x transmit path differs from the
AM335x one was not looked at and is open.

## RXCFG1 resets with RX_MUX_SEL = 1

`MII_RT_RXCFG1` resets to 8h on every family: SPRUIM2J Table 14-11298 and
SPRUH73Q Table 4-250 state it for RX_MUX_SEL, and SPRUJB6 7.3.10.2.6.3 says PRU1
is mapped to RX1 by default. The model reset it to 0 before (PRU1 on port 0).
No board case depended on the reset value (the board runs write RXCFG before use).

## Receive rules measured on an LP-AM261 and an LP-AM243

Receive-path behaviours were measured on an LP-AM261 (ICSSM, RX L2 enabled,
100 Mbit/s) and on an LP-AM243 (ICSSG, ICSSG1 slice 1, PRU at 200 MHz,
100 Mbit/s PHY loopback) that the TRM text the model was built from does not
cover. The rules are attributes of each `RxPath` so they can be switched off.
A result counts only where two independent board runs gave the same answer.
AM64x has the same ICSSG by the documents, so the ICSSG rules are **inferred**
for it; AM263x and AM62x likewise follow AM261x (inferred, not measured). The RX L2
rules under "RX L2 backpressure and RX_L2_DONE" below were measured on both boards and
apply to ICSSG and ICSSM alike.

### LP-AM261 (ICSSM, AM261x/AM263x)

* `rule_reset_keeps_rx_eof`: `RX_RESET` (R31 command bit 18) alone does not
  clear the R31 `RX_EOF` read flag (bit 20). `RX_EOF_ERROR` (bit 27) is tied to
  `RX_EOF` in the model and is kept too (an **assumption**, not measured).
  `RX_EOF_CLR` (bit 22) in the same R31 write clears them; the usual split write
  (clear first, reset later) also works. All other read flags are still cleared
  by `RX_RESET` (unverified: only `RX_EOF` was measured). A reset-only write in
  the middle of a frame is not measured on a board either; the model leaves a
  stale `RX_EOF`/`RX_EOF_ERROR` set, raises the one EOF event of the killed
  frame and drops the rest of it.
* `rule_late_eof_clr_crc` with `rule_late_eof_clr_sets_flag`: `RX_EOF_CLR`
  written between the SOF and the EOF of a frame, without `RX_RESET` in the
  same write, marks that frame: its EOF raises the RX_CRC event and the
  ERROR_CRC flag even when the FCS is good. Whether the false error depends on
  where in the frame the clear lands is not known; only one LP-AM261 was
  measured.

### LP-AM243 (ICSSG, AM243x; AM64x inferred)

All of these are measured with RX L2 off unless a line says L2 on. Every frame
came back whole and intact.

**Reset and the clear bits (R31 command bits 18 and 20..23).**

* `RX_RESET` alone leaves the R31 status flags that were set, with L2 off and
  on. With L2 off the cases covered these flags: a good frame leaves bits 20
  (`RX_EOF`), 21 (`RX_SFD`), 22 (`RX_SOF`) and 27 (`RX_EOF_ERROR`); a 48-byte
  runt also bits 19 (`RX_ERROR`) and 29 (`RX_MIN_FRM_CNT_ERR`). All of them were
  still set at the 32nd instruction after the write. With L2 on the board's
  snapshot held only bits 20 and 27 (good frame and runt, ICSS_G_CFG[2] = 0), and
  both stayed; with ICSS_G_CFG[2] = 1 (runt) the word was bits 19, 20, 27, 29 and
  a reset-only write left 19 and 27. The model keeps these flags on a reset-only
  write (L2 off: 19, 20, 21, 22, 27, 29; L2 on: what R31 shows, see below) and the
  L2 write pointer is 0 after the reset.
* The four `*_CLR` bits (`RX_SOF_CLR`, `RX_SFD_CLR`, `RX_EOF_CLR`,
  `RX_ERROR_CLR`) written together, with or without `RX_RESET`, cleared all of
  bits 19, 20, 21, 22, 27 and 29 (runt frame, L2 off). Which single bit clears
  which flag was not measured separately; the model uses the per-bit meaning of
  Table 6-144 for that.
* Delay: the flags read as before on the first and second instruction after the
  write and as cleared from the third (the board read 24 consecutive `mov rN, r31`
  instructions, one PRU cycle each, so index 3 is three cycles after the write).
  `RX_RESET` adds no delay of its own. The model applies every flag clear
  coming from a `*_CLR` bit on ICSSG three cycles after the write
  (`CLEAR_LATENCY_CYCLES_ICSSG`), in the receiver's own core cycle count. It
  lives in a list of pending clears that is part of the snapshot, so step-back
  restores it; a core that does not run does not complete it; a core reset drops
  it. Model choices that were not measured: the delayed clear names the flags
  that were set when the command was written, so a flag set during the delay
  survives; a clear that is still pending also completes when a reset-only write
  follows it; the FIFO flush, the pointer reset and `RX_L2_DONE` are immediate.
  The delay was measured with L2 off; the model uses the same delay with L2 on
  (**assumption**).
* Not covered, so unchanged in the model: all other R31 flags (`ERROR_CRC`,
  `RX_ERR`, `RX_MAX_PRE_CNT_ERR`, `RX_MAX_FRM_CNT_ERR`, ERROR_NIBBLE and the
  data/ready bits) after a reset-only write (they are cleared by the reset, as
  before); L2-on flags other than 20 and 27; a single `*_CLR` bit; a reset-only
  write in the middle of a frame; how long a clear takes on a core at another
  clock. With L2 on, R31 shows no RX_SOF and no RX_SFD; with ICSS_G_CFG[2] = 0 it also
  shows no RX_ERROR, RX_MIN_FRM_CNT_ERR and ERROR_CRC (0x08100000 for a frame), with
  the bit at 1 it shows RX_ERROR and RX_MIN_FRM_CNT_ERR for a runt (0x28180000):
  modelled on ICSSG and, from the LP-AM261 runs, ICSSM (`rule_l2_r31_flags`); the other error flags with L2 on were
  not covered. A bad-FCS runt read without `ERROR_CRC` on the board; the model
  sets `ERROR_CRC` for a bad-FCS frame of any length: open.

**Late `RX_EOF_CLR` (L2 off).**

* A clear written in idle, or together with `RX_RESET` in idle or at the SOF of
  the next frame, raises no RX_CRC event. A clear in the preamble (after the SOF,
  before the SFD) does not either. A clear after the SFD (after 2, about 60 and
  about 120 of the 128 bytes had been read) raises the RX_CRC event.
* Unlike on the LP-AM261 the ERROR_CRC flag is **not** set: the R31 word read at
  the end of the frame is that of a good frame (bits 20, 21, 22 and 27), the
  frame is received whole, and the next frame is received normally. So the
  ICSSG effect is weaker: the event only, no flag, no lock-up. The model
  (`rule_late_eof_clr_needs_sfd`, `rule_late_eof_clr_sets_flag` off) marks the
  frame only from the SFD on and raises only the event. Not measured: a clear
  in the last 7 bytes or at the very end of the frame; the value of R31 bit 24
  during the frame (it read 1 just before the clear in the three landing cases,
  and no case read it without a clear); ICSSM behaviour is unchanged.
* With L2 on the repeats inside a run gave different answers, so there is no verdict and the
  model does not mark a frame on ICSSG with L2 on (`rule_late_eof_clr_l2_off_only`).
  A run that lands the clear by the L2 write pointer instead of R31 flags also
  gave no verdict. What would decide it: a probe that can tell the landing
  inside the frame with L2 on, for example one that samples the pointer and the
  event status in the same instruction, repeated until the landing is stable.

**Receive error register `MII_RT_RX_ERR0/1` (0x32050 / 0x32054).** The TRM
(SPRUIM2J, Table 14-11337) describes bits 3 to 0 (max and min frame, max and
min preamble count) as write 1 to clear. Bits 3 (too long) and 2 (too short)
were measured: they are set by the frame, stay set over a `RX_RESET` with all
`*_CLR` bits and over a following good frame, writing 0 leaves them, writing
the set bits clears them, and the good frame is not marked in R31 (bits 19, 28,
29 stay 0). The R31 min/max error flags were already sticky in the model; the
register was not modelled. The model sets bits 3 and 2 (measured) and bits 1
and 0 (documented, not measured) and implements write-1-to-clear for bits 3..0
(per byte written), on every family; ICSSM no longer keeps plain storage there.
Not measured: the register after a hard reset of the whole subsystem, PRU1's
word (0x32054) on a board (the model mirrors PRU0).

These results are on AM243x only; AM64x is inferred from the same ICSSG. Nothing
was measured on AM261x, AM263x, AM335x or other parts by these runs.

**RX L2 backpressure and RX_L2_DONE (RX L2 on; MEASURED on an LP-AM243 and an LP-AM261
in MII loopback at 100 Mbit/s: one board of each, one port each, frames of 44, 40 and 100
bytes after the SFD, FCS included, two of them runts; two runs each from its own power-up,
five passes each; the 560 snapshot values compared are identical on the two chips).**

* The hold (a second frame refused, RX_OVERFLOW event, L2 unchanged) exists only while
  ICSS_G_CFG[2] RX_L2_G_EN is 1. With the bit at 0 the second frame is taken with no
  event and the pointer moves on. SPRUIM2J describes the hold without the condition.
* XOUT to ID 22 with R11 bit 31 (RX_L2_DONE): at bit 0 it changes neither the pointer,
  R31 nor R10:R13; at bit 1 it releases the hold, sets the pointer to 0, zeroes R10:R13
  (meta data with the bit at 1), clears RX_EOF and RX_MIN_FRM_CNT_ERR and leaves the old
  data bytes. The status array is not claimed: with the bit at 1 it cannot be read. RX_RESET at bit 1 gives the
  same R31 word; at bit 0 it keeps the flags. RX_EOF_CLR does not release the hold; it leaves
  RX_EOF_ERROR while RX_ERROR is set. The manual (Table 6-129) says RX_L2_DONE clears
  bits 29, 28, 24 and 20 without a condition and does not mention the pointer.
* Not modelled (known gap): the L2 data and pointer layout with the bit at 1 (pointer 24
  after frame A, 2 after frame C; open item 8 of docs/mii_rt_rx_families.md); R31 with a
  refused frame read 0x281effff (L1 data showing through).
* ICSSM (LP-AM261): every row above was measured and is the same word for word. The
  manual does not list XFR ID 22 for ICSSM; the chip answers it (MEASURED), nothing more
  is claimed. ERROR_CRC with RX L2 on and the bit at 0 was measured on the LP-AM243 only
  (a 49 byte bad-FCS runt); for ICSSM it follows from the same rule (INFERRED).
  RX_RESET with the bit at 1 gives the R31 word 0x08080000 on both chips: two identical
  words, not a general rule for other frames. With RX L2 off the ICSSM reset rule keeps
  RX_EOF and RX_EOF_ERROR only. AM263x and AM62x: INFERRED from the LP-AM261.
* Reset values read on the LP-AM261 before any PRU ran: RXCFG0 0h, RXCFG1 8h,
  RX_FRMS0/1 05F1003Fh, RX_PCNT0/1 E1h, RX_ERR0/1 0h, RX and TX FIFO levels 0h,
  ICSS_G_CFG 1h. MII_RT_RX_ERR0 bit 2 is write 1 to clear on the LP-AM261.

## TX L2 (ID 40), TX L1 and the direct connection are modelled

`XOUT` to ID 40 on PRU0 and PRU1 of any target feeds the TX L2 FIFO of the MII
transmit port that `MII_RT_TXCFG0/1.TX_MUX_SEL` assigns to that PRU (reset:
PRU1 -> TX0, PRU0 -> TX1; SPRUIM2J 6.4.11.2.6.3.2). `XIN` of R19 returns the
TX L2 status (bytes sent, L2 occupancy in R19[22:16]; Tables 6-138 / 6-140). The
model is in `mii_rt/tx_path.py` and `mii_rt/tx_l2.py` (SPRUIM2J 6.4.11.2.4,
SPRUJB6 7.3.10.2.4):

* TX L2 (64 B, `ICSS_G_CFG.TX_L2_EN`) and TX L1 (40 B, preamble included; 39 B
  on ICSSG for R30/R31 pushes with TX L2 off, as measured, see below) FIFOs,
  R30 + R31 `TX_PUSH8/16` (with TX mask and `TX_BYTE_SWAP`) or 32-bit pushes on
  R30 writes (`TX_32_MODE_EN`), `TX_EOF`, `TX_CRC_HIGH/LOW` (CRC32 insertion),
  `TX_ERROR_NIBBLE`, `TX_CRC_ERR`, `TX_RESET`, `TX_AUTO_PREAMBLE`, the
  `MII_RT_TXCFG0/1`, `TX_IPG0/1`, `TX_CRC0/1` and `TX_FIFO_LEVEL0/1` registers,
  TX start delay (RX_DV to TX_EN) and IPG timing at 10/100/1000 Mbit/s, the
  R31 bit 16 `TX_EOF` flag (RX_DATA_RDY_MODE_DIS = 1).
* Direct connection (`PRE_TX_AUTO_SEQUENCE`): the four legal RX -> TX
  configurations, preamble pass-through (`RX_AUTO_FWD_PRE`) or generation
  (`TX_AUTO_PREAMBLE`), RX_ERR truncation, TX overflow/underflow.
* Events: PORT0/PORT1 TX underflow (39 / 51) and overflow (40 / 52) through
  `sim.intc.raise_event`.
* Wire capture: `sim.mii_rt.tx[n].frames` holds `TxFrame` objects (start/end
  time in ns, per-byte start times, preamble + SFD + data + FCS, `fcs_good`,
  `underflow`, `aborted`, `error_nibble`, `crc_err_byte`, `rx_err`);
  `sim.mii_rt.tx_sinks.append(callable)` is called for every finished frame.
* Time: a transmit wire runs up to the time of the PRU that feeds it (the other
  PRU drives it once that one has halted). A reset of that PRU clears the
  transmit state; UI step-back restores it (frame callbacks that already ran
  are not undone). The direct connection takes bytes and EOF only from the RX
  port that gave the SOF; if `RX_MUX_SEL` moves away mid-frame, the forwarded
  frame is truncated (it underflows once TX L1 is empty) and the connection
  closes at the unseen EOF, so the next frame is not joined to it.
* Interpretations of the TRM, none checked on silicon (the parts that were
  measured on an LP-AM243 are in the next subsection):
  * R31 `TX_EOF` also sets when a frame underflows or a `TX_ENABLE` clear cuts
    it. SPRUIM2J Table 6-129 ties the flag to TX_EN falling; it does not name
    these two cases.
  * Both cases drop what is left of that frame in TX L1 / L2, up to its
    `TX_EOF`, and close it, so the next data starts a new frame (the TRM says
    this for `TX_RESET` only, 6.4.11.2.4). Frames queued behind that `TX_EOF`
    stay. A forwarded frame is not taken up again.
  * With no frame open, `TX_CRC_HIGH/LOW`, `TX_ERROR_NIBBLE` and `TX_EOF` do
    nothing. Data pushed after an underflow starts a new frame, also when the
    firmware meant it as the rest of the old one.
  * A `TX_ENABLE` clear before TX_EN has risen cuts nothing: the queued bytes
    stay and are sent after the next enable. The direct connection also keeps
    filling TX L1 while `TX_ENABLE` is clear, so more than 40 bytes overflow.
  * The direct connection looks at `RX_ENABLE` at SOF only, like the receive
    path: a frame in progress is forwarded to its end.
  * After an `RX_MUX_SEL` change, if the new port's frame starts while the old
    port's truncated frame is still open in TX L1 (not underflowed, old EOF not
    reached), the two are joined into one bad frame.
* Not modelled (reported through `sim.mii_rt.diagnostics`, and as
  `MiiRtUnsupportedError` under `strict_unsupported_xfr`): TX L2 tag insertion,
  VLAN removal, `EXP_FRAME`, `EOF_MCRC_REQ` and TX preemption/IET (R18), the
  `TX_EN_MODE` IEP compare gate, `PRE_TX_AUTO_ESC_ERR`. Switching `TX_MUX_SEL`
  or `PRE_TX_AUTO_SEQUENCE` while a frame is being sent, forwarded or composed
  always raises `MiiRtUnsupportedError` (SPRUIM2J 6.4.11.2.6.3.2: the select
  lines are expected not to change during a frame).
* Divergences the TRM text does not settle: the `TX_CRC0/1` bit layout (the model
  stores the FCS as the little-endian word of its four wire bytes),
  `TX_FIFO_LEVEL0/1` (model: nibbles of L2 + L1; nibbles confirmed on an
  LP-AM243 with TX L2 off), the 32/64-byte L2 watermark
  events (task-manager sources, not routed), the partial-mask data source for
  `TX_BYTE_SWAP` = 1 with `PUSH8`.

### Transmit FIFO: what was measured on an LP-AM243

Measured on an LP-AM243 (ICSSG1 slice 1, 100 Mbit/s PHY loopback, PRU at 200 MHz),
firmware pushing through R30/R31 and reading the TX system events and
`TX_FIFO_LEVEL`. Every result below was confirmed by a second run on the same board.
AM64x has the same ICSSG by the documents; it is **inferred**, not measured.
AM261x / AM263x (ICSSM) are **not measured**: the model keeps its earlier
behaviour there. Tags: MEASURED = seen on the board, READ = from the TRM text,
INFERRED = our reading of the two.

| # | Property | Model now | Tag |
|---|---|---|---|
| 1 | TX L2 off, `TX_ENABLE` off, auto preamble: the overflow event comes on the 32nd data byte (after 31 pushes without event) and `TX_FIFO_LEVEL` then reads 78 nibbles | 39 bytes held, 32nd data byte raises the event and is not held | MEASURED (event, count, level) |
| 2 | Same without auto preamble: the event comes on the 40th byte (after 39 pushes), level 78 nibbles | same 39 bytes | MEASURED |
| 3 | The TRM says the TX L1 FIFO holds 40 bytes including the preamble | 40 stays for ICSSM, for the TX L2 stage and for the direct connection (not measured) | READ (6.4.11.2.4) |
| 4 | A `TX_RESET` while a frame is on the wire (level still above 0, no natural underflow possible in the time) raises the TX underflow event; with an earlier underflow event cleared first, it is raised again | ICSSG: event raised and counted, the frame is marked aborted (not `underflow`) | MEASURED |
| 5 | `TX_RESET` in idle raises no event | unchanged | MEASURED |
| 6 | Unchanged and confirmed: a frame that runs the FIFO empty raises the underflow event with `TX_FIFO_LEVEL` 0; data pushed after an underflow makes a new frame with a fresh preamble, with or without a `TX_RESET` in between | unchanged | MEASURED |

How the count in rows 1 and 2 is read: the firmware counts the pushes that came
back with no event in the TX_OVERFLOW status bit, so the count is the number of
pushes before the one that raised it. An event that arrives late could only
raise that count, never lower it. The level of 78 nibbles (39 bytes) was read
after the event with `TX_ENABLE` off, so nothing drained in between. Two
readings fit "event on the 40th byte": (a) 39 bytes fit and the 40th does not,
(b) 40 fit and the event comes one byte early. The level of 78 rather than 80
favours (a), and the model follows (a), so software sees the measured event,
count and level. The data do not show whether the 40th byte is lost or held
somewhere outside the counted FIFO: its content was never read back
(INFERRED from the level, not measured). For the L2-off, `TX_ENABLE`-off case
software sees the same thing in both readings.

`TX_ENABLE` on, pushes paced by the PRU loop (overflow while the wire drains):
the board gave 78 pushes before the event, with the level at 76 nibbles (38
bytes). The model gives 71 pushes and the same level of 76. That is 48 bytes
drained on the board and 41 in the model over the push loop. The loop time per
push (the INTC status read on silicon), the start delay from `TX_ENABLE` to the
first wire byte, and the drain rate all enter this number, and the data separate
none of them; nothing was tuned to reach 78. This stays a known difference.

Not measured (the model is unchanged; these are not claims about silicon):

* The L1 depth with TX L2 on, and on the direct RX -> TX connection (kept at 40).
* The L1 depth on ICSSM (AM261x / AM263x), and the effect of `TX_RESET` on a
  live frame there (no underflow event raised).
* A `TX_RESET` with data queued and `TX_ENABLE` off, and a `TX_ENABLE` clear
  that cuts a frame: neither raises an event in the model.
* The content of the byte that raises the overflow event.

### TX L2 enabled: open, not modelled

With `ICSS_G_CFG.TX_L2_EN` = 1 and `TX_L1_EN` = 1 the board showed this: 160 bytes
pushed through R30/R31 raised no overflow event, `TX_FIFO_LEVEL` stayed 0, and
with `TX_ENABLE` on and an unfinished frame no underflow event came either
(MEASURED). With `TX_L1_EN` = 0 and `TX_L2_EN` = 1 (the SDK MII setting) the
pushes were also not held and raised no event; the model already agrees there
(it drops them). For `TX_L1_EN` = 1 the model still predicts an overflow after
96 / 104 bytes and an underflow, so these three cases (L2 on, with and without
auto preamble, and the underflow fill with L2 on) **differ from the board and
are left open on purpose**.

What the TRM says (READ, SPRUIM2J 6.4.11.2.4.1.1 and Figure 6-95): the PRU feeds
the TX L1 FIFO with R30 and the R31 command interface; the TX L2 FIFO is filled
through `XOUT` to ID 40 (32 bytes per cycle, Tables 6-138 to 6-140); the CRC
options 2 and 3 of Table 6-128 are "only valid when TX L2 is disabled". The text
does not say where an R30/R31 push goes while `TX_L2_EN` is 1.

What it may mean (INFERRED, not decided): with TX L2 on, R30/R31 pushes do not
reach either FIFO (which would explain no event, level 0 and no frame), or they
reach a path that the level register and the events do not cover. The measurement firmware never
checked that a frame leaves the port in that mode.

Smallest test that would decide it: with `TX_L2_EN` = 1 and `TX_ENABLE` on, push
one complete frame (preamble, data, CRC, `TX_EOF`) through R30/R31 and look at
the PHY-loopback receive side. If a frame arrives, the pushes reach the wire and
the level/event readings need another explanation; if nothing arrives, the
pushes are discarded and the model should drop them in that mode. The same
frame through `XOUT` 40 is the control (the L2 stage must deliver it), and
reading `TXL2Occ` (R19[22:16]) after the `XOUT` pushes gives the L2 depth.
AM64x is inferred as above.

R30 and R31 belong to the MII_RT only while `GPCFG` PRU_GP_MUX_SEL is 2h (MII);
in that mode R30[25] is the TX mask, so it no longer enables the sigma-delta
filter.
