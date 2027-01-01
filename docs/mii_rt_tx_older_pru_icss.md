# MII_RT transmit path of the older PRU-ICSS (AM335x class)

This note holds the evidence behind the `tx_profile="am335x"` setting of
`MiiRt`. The default profile (`"default"`) is the transmit model of the
ICSSG / ICSSM parts and is unchanged.

Sources
- **SPRUH73Q** (AM335x Technical Reference Manual, rev. Q, Dec 2019), section 4.4.6
  (MII_RT functional description) and 4.5.7 (PRU_ICSS_MII_RT registers). Line
  numbers below are lines of the `pdftotext` rendering of that PDF.
- **TI PRU-ICSS Ethernet firmware sources** from the TI RTOS SDK (`icss_dualemac`
  firmware, built either as `ICSS_REV1` = older part or `ICSS_REV2` = newer part):
  `emac_MII_Xmt.asm`, `emac_MII_Xmt.h`, `icss_macros.h`, `icss_miirt_regs.h`.
- Existing model text: SPRUIM2J 6.4.11.2.4 (ICSSG), SPRUJB6 7.3.10.2.4 (ICSSM).

Tags: **READ** = stated by the source, **MEASURED** = seen in a board capture,
**INFERRED** = follows from sources but is not stated.

No board capture was used for this note: everything below is READ or INFERRED.

## Evidence table

| # | Property | Older part (AM335x class) | Newer parts (model default) | Source | Tag |
|---|---|---|---|---|---|
| 1 | TX FIFO size | One TX L1 FIFO of 64 bytes | TX L1 40 bytes (incl. preamble; measured 39 for R30/R31 pushes with TX L2 off on an ICSSG part, see device_capabilities.md) + TX L2 64 bytes | SPRUH73 l.14448 "64-byte TX L1 FIFO", l.15207 "stores up to 64 bytes", l.15346 "FIFO 64 bytes" | READ |
| 2 | Preamble uses FIFO space | With TX_AUTO_PREAMBLE the FIFO is filled with the preamble length, "software must consider this to not overrun" | same | SPRUH73 l.15514-15516 | READ |
| 3 | TX L2 buffer | None: the feature list names an RX L2 (64 B) but only a TX L1 | TX L2 with XFR ID 40 | SPRUH73 l.14444-14451 | READ (absence in a feature list) |
| 4 | ICSS_G_CFG (TX_L1_EN / TX_L2_EN) | No such register in the MII_RT table; the word "ICSS_G_CFG" does not occur in the manual | present | SPRUH73 Table 4-248 (l.24119-24139), grep of whole text | READ (absence) |
| 5 | Fill level readable by firmware | No. "The current FIFO fill level cannot be accessed by PRU firmware"; firmware must track the level with a timer or the cycle counter | TX_FIFO_LEVEL0/1 at 68h/6Ch | SPRUH73 l.15227-15229; Table 4-248 ends at 54h (RXERR1) | READ |
| 6 | How the older-part firmware gets a level | Computed from the IEP time since the captured TX_SOF: `(time/16/5) ... ; level = BYTE_CNT + 8 - elapsed bytes`; free space = 64 - level | reads 68h/6Ch, free space = 96 - level | `emac_MII_Xmt.h` M_XMT_FILL_LEVEL_CALC_ICSS_REV1 (l.192-225) vs _REV2 (l.234-247) | READ |
| 7 | Overflow | Level above 64 is treated as overflow by firmware; hardware: "An overflow event will require a TX_RESET to recover" | same recovery | SPRUH73 l.15213, l.15366-15367 (TX_RESET "required to recover from a TX FIFO overrun"); `emac_MII_Xmt.h` l.276 | READ |
| 8 | Overflow event reaches the INTC | Firmware comment: "We cannot use INTC because of hardware issue" and counts overflow itself. The manual lists PORTn_TX_OVERFLOW as a system event | INTC event 40/52 | `emac_MII_Xmt.h` l.277-278; SPRUH73 l.12911-12925 | READ (comment) / question Q1 |
| 9 | Running empty before the first byte | TX does not start until the FIFO is non-empty | same | SPRUH73 l.24420-24422 | READ |
| 10 | Underflow signal | "an underflow error signal if there was no data loaded when TX_EN triggered", mapped to INTC (events 39 / 51) | same events | SPRUH73 l.15226-15227, l.12913-12927 | READ |
| 11 | Frame end on the older part | Firmware: "In rev1 soc's Tx EOF is based on Tx underflow. So, Tx EOF is not needed in rev1 soc's". The firmware pushes the CRC halves (no TX_EOF bit) and lets the FIFO run empty | Firmware sends CRC + TX_EOF in one write (`R31.w2 = 0x2C00`) | `emac_MII_Xmt.asm` l.976-984; `emac_MII_Xmt.h` l.258-273 (REV1 macro: CRC MS word, 4 cycle wait, CRC LS word; REV2: `LDI R31.w2, 0x2C00`); `icss_miirt_regs.h` l.193-194 | READ |
| 12 | A TX_EOF marker still ends a frame | Yes: "Transmit interface stops sending data when no more data is written ... along with TX_EOF marker bit set"; TX_EOF "indicate[s] that the data loaded is considered last" | same | SPRUH73 l.24418-24419, l.15368-15369; l.15230-15231 | READ |
| 13 | Frame bytes left in FIFO at empty are clean | The REV1 firmware relies on a CRC-terminated frame leaving the wire with no error, so an empty FIFO after the last byte closes the frame without cutting data | n/a | follows from rows 11 | INFERRED |
| 14 | Is the underflow event raised when a frame ends by empty FIFO | Not stated. The REV1 firmware checks and clears the underflow bit in the next fill-level check and calls it an error (`error_in_fill_level`) | n/a | `emac_MII_Xmt.h` l.284-310 | READ (firmware treats it as an error) / question Q2 |
| 15 | TXCFG fields on the older part | Writable: TX_ENABLE[0], TX_AUTO_PREAMBLE[1], TX_EN_MODE[2], TX_BYTE_SWAP[3], TX_MUX_SEL[8], TX_AUTO_SEQUENCE[9], TX_START_DELAY[25:16], TX_CLK_DELAY[30:28]. Bits 10-15 are RESERVED (no PRE_TX_AUTO_ESC_ERR, TX_32_MODE_EN, TX_IPG_WIRE_CLK_EN) | those three bits exist | SPRUH73 Table 4-251 / 4-252 (l.24385-24510, 24518-24660) | READ |
| 16 | TX_START_DELAY unit | MII_RT clock (ocp_clk, 200 MHz = 5 ns) cycles; no 1 Gbit/s mode | same at 10/100 | SPRUH73 l.24413-24415 | READ |
| 17 | TX_IPG | TXIPG0/1 at 30h/34h, reset 28h, in core clocks; no wire-clock option | same reset | SPRUH73 l.24721 | READ |
| 18 | Register map | MII_RT_CFG has 10h-14h TXCFG, 20h-24h TXCRC, 30h-34h TXIPG; no 68h/6Ch | adds 68h/6Ch | SPRUH73 Table 4-248 | READ |
| 19 | Auto padding | Not supported | n/a | SPRUH73 l.14460 | READ |
| 20 | Direct (RX->TX) path FIFO | RX L1 32 B into TX L1 64 B | RX L1 32 B into TX L1 40 B | SPRUH73 l.15346 | READ |
| 21 | Max TX_START_DELAY note | Whole delay "64-byte times (size of TX FIFO)"; 3F0h maximum with auto-forward (80 ns margin) | n/a | SPRUH73 l.24428-24434 | READ |

## What the model does with it

`MiiRt(..., tx_profile="am335x")` changes only these things:
- TX L1 FIFO depth 64 bytes, no TX L2 stage (rows 1, 3, 4). `ICSS_G_CFG` is not
  consulted: TX L1 is always enabled, TX L2 is never used (rows 3, 4).
- TX_FIFO_LEVELn is never updated; the register reads as the constant 0 (rows 5, 18).
- TXCFG bits 10, 11, 12 are not writable (row 15).
- A frame whose last byte has left the FIFO with no TX_EOF marker pending ends
  there, with TX_EN falling after that byte, instead of being aborted as an
  underflow (rows 11, 13). A TX_EOF marker still ends it as before (row 12).
  A frame that has not yet got its first byte still waits (row 9).

Everything else (IPG, start delay, CRC, auto-preamble, direct forward, overflow
latch and TX_RESET recovery) behaves as in the default profile.

## Left out, for a later board test

- **Q1: does PORTn_TX_OVERFLOW reach the INTC on the older part?** The firmware
  comment says no (hardware issue), the manual lists the event. The profile keeps
  raising it (as the default). Measure: overflow a port on purpose, read
  INTC SRSR2 / counters.
- **Q2: is PORTn_TX_UNDERFLOW raised when a frame ends because the FIFO ran
  empty?** Not modelled for the older profile (no event at that end). Measure:
  send one frame with no TX_EOF, read SRSR2 TX_UNDERFLOW afterwards.
- **Q3: reset values of TXCFG0.** The register table says 00020010h (start delay
  2h, TX_MUX_SEL reads 0) while the field text says default 320 ns (40h) and
  TX_MUX_SEL = 1 for port 0. Not changed. Measure: read TXCFG0/1 after reset.
- **Q4: wire timing when the FIFO runs empty at a byte boundary**: is the last
  nibble pair complete, and is there any extra TX_EN time? Measure with a
  capture of TX_EN and TXD against the byte count.
- **Q5: exact FIFO depth including the preamble on the wire**, and whether
  overflow happens at the 65th byte. Measure: push 64 and 65 bytes with the
  start delay at its maximum, count bytes on the wire.
- **Q6: TX_EN_MODE self-clear on TX_EOF** and the IEP compare gate remain
  unmodelled (as in the default profile).
