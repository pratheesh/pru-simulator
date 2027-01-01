# Device capabilities

`core.device_capabilities.get_device_capabilities(target)` is the single query
for immutable silicon capabilities. `Simulator.capabilities` and each core's
`capabilities` expose its result. Targets are case insensitive and accept the
config's `#` inline comments. Missing targets default to AM243x; unknown names
raise `ValueError`. The target profile supplies the core version; the legacy
`core_version` config field does not select a different ISA.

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
PWM. No PWM peripheral is implemented by this change.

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
fallback on PRU0 and PRU1 of any target: they are the two RX L2 banks of the
MII_RT receive model (`mii_rt/`, SPRUIM2J 6.4.11.2.3.7, SPRUJB6 7.3.10.2.3.7).
They record nothing in `unsupported_xfr` and strict mode accepts them. RTU
cores on ICSSG do not get the banks. The RX classifier (ID 22) remains on the
fallback; TX L2 (ID 40) is modelled, see the TX section below.

The receive model covers the R31 RX interface and RX L1 FIFO, the RX L2 banks
with status / IET meta data, CRC32 and RX_ERR handling, frame-size and
preamble-count checks, and the `MII_RT_RXCFG0/1`, `MII_RT_RX_FRMS0/1`,
`MII_RT_RX_PCNT0/1` and `ICSS_G_CFG` registers at `0x32000` / `0x33000`. It is
driven from the host with `sim.mii_rt.port(n).inject_frame(...)` and publishes
RX_SOF / RX_SFD / RX_CRC / RX_EOF / RX_ERR / RX_OVERFLOW through
`sim.intc.raise_event`. Each receiver reads the wire up to its own core's time.
Resetting one core keeps the queued frames; `hard_reset` drops them.
Not modelled on the receive side: ERROR_NIBBLE,
RX_ERR32, the SFD/ERR raw modes and the RX classifier. R31 is routed to the
receiver only while `GPCFG` PRU_GP_MUX_SEL is 2h (MII). `RX_BYTE_SWAP0/1`
swaps the byte pair in R31 and in the RX L2 banks (Table 6-145); the L2 mapping
(buffer offsets 2k and 2k+1) is an assumption taken from the TRM's halfword
notation. ICSSM has no register chapter in the reference text, so the ICSSG
register layout is used for both families. That is unverified for `ICSS_G_CFG`
on ICSSM: offset 0 of the `0x33000` window sits in the ICSSM hardware queue
block, so treat `ICSS_G_CFG` (RX L2 IET mode and TX L1 enable) as ICSSG-only
until ICSSM silicon evidence exists.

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
