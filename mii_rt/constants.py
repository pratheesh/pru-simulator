"""MII_RT RX constants.  Every value cites its TRM source.

SPRUIM2J = AM64x/AM243x TRM (ICSSG).  SPRUJB6 = AM261x TRM (ICSSM).
SPRUIV7D = AM62x TRM, whose register chapter 14.3.4.1.16 describes the ICSSM
MII_RT_CFG and MII_G_RT_CFG_REGS_G blocks; the AM261x and AM263x manuals have no
such chapter.  Using that chapter for AM261x / AM263x is INFERRED (same kind of
PRU subsystem), see docs/mii_rt_rx_families.md.
"""

# ---- Address map -------------------------------------------------------
# MII_RT_CFG: SPRUIM2J 14.x register map, PRU_ICSSG0 0x3003_2000 (offset
# 0x32000 in the ICSSG local map); SPRUJB6 memory map, ICSSM0 0x4803_2000 -
# 0x4803_20FF.  MII_G_RT_CFG_REGS_G: 0x3003_3000 / ICSSM0 0x4803_3000-0x3FFF.
MII_RT_CFG_BASE = 0x32000
MII_RT_CFG_SIZE = 0x100
MII_G_CFG_BASE = 0x33000
MII_G_CFG_SIZE = 0x1000

# MII_RT_CFG register offsets (SPRUIM2J summary table, 14.x MII_RT_*; the same
# offsets in SPRUIV7D 14.3.4.1.16 for the ICSSM block).
RXCFG_OFFSET = (0x00, 0x04)        # MII_RT_RXCFG0/1
RX_FRMS_OFFSET = (0x40, 0x44)      # MII_RT_RX_FRMS0/1
RX_PCNT_OFFSET = (0x48, 0x4C)      # MII_RT_RX_PCNT0/1
RX_ERR_OFFSET = (0x50, 0x54)       # MII_RT_RX_ERR0/1 (SPRUIM2J Table 14-11337)
ICSS_G_CFG_OFFSET = 0x00           # MII_G_RT_ICSS_G_CFG (in the G_CFG block)
# MII_RT_RX_FIFO_LEVEL0/1 (SPRUIM2J Tables 14-11343/11346, SPRUIV7D ICSSM
# RX_FIFO_LEVEL0/1, SPRUHL7I 30.5.7.17/18): read-only, [7:0] = bytes in the RX
# L1 FIFO.  Not in SPRUH73Q Table 4-248 (AM335x).
RX_FIFO_LEVEL_OFFSET = (0x60, 0x64)

# MII_RT_RXCFGn fields (SPRUIM2J Table 14-11295).
RXCFG_RX_ENABLE = 1 << 0
RXCFG_RX_DATA_RDY_MODE_DIS = 1 << 1
RXCFG_RX_CUT_PREAMBLE = 1 << 2
RXCFG_RX_MUX_SEL = 1 << 3
RXCFG_RX_L2_EN = 1 << 4
RXCFG_RX_BYTE_SWAP = 1 << 5
RXCFG_RX_AUTO_FWD_PRE = 1 << 6
RXCFG_RX_SFD_RAW = 1 << 7          # stored only, not modelled
RXCFG_RX_ERR_RAW = 1 << 8          # stored only, not modelled
RXCFG_RX_EOF_SCLR_DIS = 1 << 9     # stored only, see rx_path module doc
RXCFG_MASK = 0x3FF
RXCFG_RESET = 0x0                  # RXCFG0: all fields reset 0h
# RXCFG1 resets with RX_MUX_SEL = 1 (port 1): SPRUIM2J Table 14-11298 names the
# reset value of that field, SPRUH73Q Table 4-250 and the SPRUIV7D ICSSM register
# (RXCFG1, offset 4h) list the register as reset 8h, SPRUJB6 7.3.10.2.6.3 says
# PRU1 is mapped to RX1 by default.
RXCFG1_RESET = RXCFG_RX_MUX_SEL

# MII_RT_RX_FRMS0/1 (Table 14-11325): RX_MAX_FRM [31:16] reset 5F1h,
# RX_MIN_FRM [15:0] reset 3Fh; a limit of N means N+1 bytes after SFD
# including the CRC.
RX_FRMS_RESET = 0x05F1003F

# MII_RT_RX_PCNT0/1 (Table 14-11331): RX_MAX_PCNT [8:4] reset Eh,
# RX_MIN_PCNT [3:0] reset 1h.
RX_PCNT_RESET = (0xE << 4) | 0x1
RX_PCNT_MASK = 0x1FF

# MII_RT_RX_ERR0/1 (SPRUIM2J Table 14-11337; ICSSM: SPRUIV7D RX_ERR0/1), four
# bits, write 1 to clear.  Bits 3 and 2 were MEASURED on an LP-AM243 (ICSSG).
# Bits 1 and 0 (preamble count errors) are READ in the manuals and not
# measured: the receiver sets them on every family, because the same two
# conditions already raise the R31 flags (RX_MAX_PRE_CNT_ERR, RX_ERROR) on every
# family and a register named for them that stayed 0 would contradict those.
# RX_ERR_SETTABLE is the one place that decides which bits the receiver sets.
RX_ERR_MAX_FRM = 1 << 3
RX_ERR_MIN_FRM = 1 << 2
RX_ERR_MAX_PRE = 1 << 1
RX_ERR_MIN_PRE = 1 << 0
RX_ERR_MEASURED_MASK = RX_ERR_MAX_FRM | RX_ERR_MIN_FRM
RX_ERR_MASK = 0xF
RX_ERR_SETTABLE = RX_ERR_MASK

# MII_G_RT_ICSS_G_CFG (Table 14-11357): bit 2 RX_L2_G_EN (new RX L2 mode /
# IET meta data), bit 1 TX_L2_EN, bit 0 TX_L1_EN (reset 1h).  SPRUJB6
# 7.3.10.2.3.7.1 names the same bit ICSS_M_CFG[2] RX_L2_G_EN.  ICSSM (SPRUIV7D,
# INFERRED for AM261x / AM263x): offset 0 of the window, reset 1h, fields [0]
# TX_L1_EN, [1] TX_L2_EN, [2] RX_L2_G_EN, [4:3] MII0_MODE, [6:5] MII1_MODE,
# [10] RX_SFD_TX_SOF_EN; every other bit reserved.  The queues of that block
# start at offset D00h, so offset 0 is not part of them.
G_CFG_RX_L2_G_EN = 1 << 2
G_CFG_RESET = 0x1
G_CFG_RESET_ICSSG = 0x1 | (1 << 16)   # SGMII_MODE resets to 1h (ICSSG only)
G_CFG_MASK_ICSSM = 0x7F | (1 << 10)
# ICSSG (SPRUIM2J Table 14-11357): the ICSSM fields plus SGMII_MODE [16] and the
# four bits 11..8 (TX_PRU_EN, RX_SFD_TX_SOF_EN, RTU_PRU_PSI_SHARE_EN,
# IEP1_TX_EN).  The extracted field table of that register is shifted against
# its figure; the positions follow the figure and the ICSSM register, where
# RX_SFD_TX_SOF_EN is bit 10 (INFERRED).
G_CFG_MASK_ICSSG = G_CFG_MASK_ICSSM | (0xF << 8) | (1 << 16)

# ---- R31 read mode (SPRUIM2J Table 6-129) ------------------------------
R31_BYTE0_MASK = 0x00FF
R31_BYTE1_MASK = 0xFF00
R31_DATA_RDY = 1 << 16        # DATA_RDY / TX_EOF
R31_BYTE_RDY = 1 << 17
R31_WORD_RDY = 1 << 18
R31_RX_ERROR = 1 << 19
R31_RX_EOF = 1 << 20
R31_RX_SFD = 1 << 21
R31_RX_SOF = 1 << 22
R31_ERROR_NIBBLE = 1 << 23
R31_ERROR_CRC = 1 << 24
R31_RX_ERR = 1 << 25
R31_RX_MAX_PRE_CNT_ERR = 1 << 26
R31_RX_EOF_ERROR = 1 << 27
R31_RX_MAX_FRM_CNT_ERR = 1 << 28
R31_RX_MIN_FRM_CNT_ERR = 1 << 29

# ---- R31 command write mode (SPRUIM2J Table 6-144) ---------------------
CMD_RX_POP8 = 1 << 16
CMD_RX_POP16 = 1 << 17
CMD_RX_RESET = 1 << 18
CMD_RX_SOF_CLR = 1 << 20
CMD_RX_SFD_CLR = 1 << 21
CMD_RX_EOF_CLR = 1 << 22
CMD_RX_ERROR_CLR = 1 << 23

# Flags that RX_L2_DONE clears (Table 6-129: "Cleared by RX_ERROR_CLR or
# RX_L2_DONE" on bits 29, 28, 24 and 20).
L2_DONE_CLEARS = (R31_RX_MIN_FRM_CNT_ERR | R31_RX_MAX_FRM_CNT_ERR
                  | R31_ERROR_CRC | R31_RX_EOF)
# Flags RX_ERROR_CLR clears (Table 6-129 bits 29, 28, 26, 25, 24, 23, 19).
ERROR_CLR_CLEARS = (R31_RX_MIN_FRM_CNT_ERR | R31_RX_MAX_FRM_CNT_ERR
                    | R31_RX_MAX_PRE_CNT_ERR | R31_RX_ERR | R31_ERROR_CRC
                    | R31_ERROR_NIBBLE | R31_RX_ERROR | R31_RX_EOF_ERROR)

# Table 6-129 bit 19: RX_ERROR is set by MAX/MIN frame, MAX/MIN preamble, RX_ERR.
RX_ERROR_SOURCES = (R31_RX_MIN_FRM_CNT_ERR | R31_RX_MAX_FRM_CNT_ERR
                    | R31_RX_MAX_PRE_CNT_ERR | R31_RX_ERR)

# ---- RX L2 status byte, mode 0 (SPRUIM2J Table 6-130) ------------------
ST_RX_ERR = 1 << 0
ST_STATUS_RDY = 1 << 1
ST_RX_ERROR = 1 << 2
ST_RX_EOF = 1 << 3
ST_RX_SFD = 1 << 4
ST_RX_SOF = 1 << 5
ST_ERROR_NIBBLE = 1 << 6
ST_ERROR_CRC = 1 << 7
# R31 flag bit -> status bit
R31_TO_STATUS = (
    (R31_RX_ERR, ST_RX_ERR),
    (R31_RX_ERROR, ST_RX_ERROR),
    (R31_RX_EOF, ST_RX_EOF),
    (R31_RX_SFD, ST_RX_SFD),
    (R31_RX_SOF, ST_RX_SOF),
    (R31_ERROR_NIBBLE, ST_ERROR_NIBBLE),
    (R31_ERROR_CRC, ST_ERROR_CRC),
)

# ---- RX L2 broadside (Tables 6-131/6-132, SPRUJB6 Table 7-93) ----------
RX_L2_BANK0_ID = 20
RX_L2_BANK1_ID = 21
RX_L2_DONE_ID = 22             # ICSSG: R11 bit 31 = RX_L2_DONE (Table 6-137)
L2_BANK_BYTES = 32            # two 32-byte banks, 64-byte cyclic buffer
L2_TOTAL_BYTES = 64
L2_STATUS_ENTRIES_PER_BANK = 16   # one status byte per 16 data bits
L2_DATA_REG = 2               # R2:R9 data packed array
L2_STATUS_REG = 10            # R10:R13 status / IET meta data
L2_PTR_REG = 18               # R18[5:0] byte write pointer
L1_FIFO_BYTES = 32            # RX L1 FIFO depth (6.4.11.1.1)

# IET mode (RX_L2_G_EN=1) meta data, Table 6-133: R10.b0 SMD, R12/R13 hold the
# eight bytes preceding the data (0x55 x7 + SMD/SFD).
IET_SMD_DEFAULT = 0xD5

# ---- Timing -------------------------------------------------------------
# 6.4.11.2.3.6 note 2: R31 data is available a finite delay (120 ns) after it
# appears on the MII interface.
SYNC_DELAY_NS = 120
# 6.4.11.2.3.6: POP to WORD_RDY/BYTE_RDY update has a 2 clock cycle latency.
POP_LATENCY_CYCLES = 2
# Measured on an LP-AM243 (ICSSG, PRU at 200 MHz): the R31 flags named by a
# clear command read as before for the next two instructions and as cleared
# from the third instruction after the write.
CLEAR_LATENCY_CYCLES_ICSSG = 3
# Inter-frame gap: 96 bit times = 12 bytes at any speed (IEEE 802.3 22.2.2.x).
MIN_IFG_BYTES = 12

# ---- INTC system events (SPRUIM2J PRU_ICSSG Internal Interrupts table 6-113;
# SPRUJB6 Table 7-67): PRU0_RX_ERR=32 ... PRU1_RX_ERR=44 (+12 for PRU1).
EVENT_RX_ERR = 32
EVENT_RX_ERR32 = 33
EVENT_RX_SFD = 34
EVENT_RX_SOF = 35
EVENT_RX_CRC = 36
EVENT_RX_NIBBLE_ODD = 37
EVENT_RX_OVERFLOW = 38
EVENT_RX_EOF = 42
EVENT_PRU_STRIDE = 12


def event_number(base_event: int, pru: int) -> int:
    """System event for PRU *pru* (0 or 1): PRU1's block is 12 events higher."""
    return base_event + EVENT_PRU_STRIDE * pru


# =========================================================================
# TX half (TI pru-simulator #125, part 2)
# =========================================================================

# ---- MII_RT_CFG TX registers (SPRUIM2J 14.3.6.1.27 register summary) --------
# MII_RT_TXCFG0 offset 10h (Table 14-11299), TXCFG1 14h (Table 14-11302),
# MII_RT_TX_CRC0 20h (Table 14-11305), TX_CRC1 24h (Table 14-11308),
# MII_RT_TX_IPG0 30h (Table 14-11311), TX_IPG1 34h (Table 14-11314),
# MII_RT_TX_FIFO_LEVEL0 68h (Tables 14-11347, 14-11349), LEVEL1 6Ch (Table 14-11350).
TXCFG_OFFSET = (0x10, 0x14)
TX_CRC_OFFSET = (0x20, 0x24)
TX_IPG_OFFSET = (0x30, 0x34)
TX_FIFO_LEVEL_OFFSET = (0x68, 0x6C)

# MII_RT_TXCFGn fields (Table 14-11301 / 14-11304).
TXCFG_TX_ENABLE = 1 << 0           # frame starts once IPG + start delay expired
TXCFG_TX_AUTO_PREAMBLE = 1 << 1    # TX FIFO inserts the preamble on first write
TXCFG_TX_EN_MODE = 1 << 2          # TX_ENABLE self-clear + IEP CMP gating (not modelled)
TXCFG_TX_BYTE_SWAP = 1 << 3
TXCFG_TX_MUX_SEL = 1 << 8          # 0: PRU0 feeds this TX port, 1: PRU1
TXCFG_PRE_TX_AUTO_SEQUENCE = 1 << 9    # RX L1 -> TX L1 direct connection
TXCFG_PRE_TX_AUTO_ESC_ERR = 1 << 10    # ESC error handling table (not modelled)
TXCFG_TX_32_MODE_EN = 1 << 11
TXCFG_TX_IPG_WIRE_CLK_EN = 1 << 12
TXCFG_START_DELAY_SHIFT = 16       # TX_START_DELAY [25:16], reset 40h
TXCFG_START_DELAY_MASK = 0x3FF
TXCFG_CLK_DELAY_SHIFT = 28         # TX_CLK_DELAY [30:28], reset 0h (analog skew only)
TXCFG_MASK = (0xF | (0x1F << 8) | (0x3FF << 16) | (0x7 << 28))
# Reset: TX_START_DELAY 40h; TX_MUX_SEL0 resets 1h (PRU1 -> TX0), TX_MUX_SEL1
# resets 0h (PRU0 -> TX1) (Table 14-11301 bit 8 text).
TXCFG_RESET = (0x40 << 16 | TXCFG_TX_MUX_SEL, 0x40 << 16)

# MII_RT_TX_IPGn [15:0], reset 28h (Table 14-11313 / 14-11316).
TX_IPG_RESET = 0x28
TX_IPG_MASK = 0xFFFF

# MII_G_RT_ICSS_G_CFG (Table 14-11357): bit 1 TX_L2_EN, bit 0 TX_L1_EN.
G_CFG_TX_L1_EN = 1 << 0
G_CFG_TX_L2_EN = 1 << 1

# ---- R31 command write mode, TX bits (SPRUIM2J Table 6-144) ----------------
CMD_TX_PUSH8 = 1 << 24
CMD_TX_PUSH16 = 1 << 25
CMD_TX_CRC_LOW = 1 << 26
CMD_TX_CRC_HIGH = 1 << 27
CMD_TX_ERROR_NIBBLE = 1 << 28
CMD_TX_EOF = 1 << 29
CMD_TX_RESET = 1 << 30
CMD_TX_CRC_ERR = 1 << 31
TX_CMD_MASK = 0xFF000000

# ---- TX L2 FIFO (XFR ID 40), Tables 6-138 .. 6-140 ---------------------------
TX_L2_ID = 40
TX_L2_DATA_REG = 2                 # R2..R17: 1..64 bytes, LSB packed, XOUT only
TX_L2_DATA_MAX = 64
TX_L2_CTRL_REG = 18                # Table 6-139 (write only)
TX_L2_STATUS_REG = 19              # Table 6-140
TX_L2_CTRL_TAG_MODE = 0x3          # R18[1:0]
TX_L2_CTRL_VLAN_REMOVAL = 1 << 2   # R18[2]
TX_L2_CTRL_EXP_FRAME = 1 << 4      # R18[4]
TX_L2_CTRL_EOF_MCRC_REQ = 1 << 7   # R18[7]
TX_L2_STATUS_COUNT_MASK = 0xFFF    # R19[11:0] TXL2ByteSentCount
TX_L2_STATUS_OCC_SHIFT = 16        # R19[22:16] TXL2Occ, 64h = full
TX_L2_FIFO_BYTES = 64              # 6.4.11.2.4 / 6.4.11.2.4.1.1.1
TX_L1_FIFO_BYTES = 40              # 6.4.11.2.4: 40 bytes including preamble (ICSSM)
# Measured on an LP-AM243 (ICSSG), TX L2 off, R30/R31 pushes, TX_ENABLE off: the
# overflow event comes on the 40th byte pushed (preamble included) and TX_FIFO_LEVEL
# then reads 78 nibbles, so 39 bytes are held.  The TRM says 40.
# docs/device_capabilities.md.
TX_L1_FIFO_BYTES_ICSSG = 39

# ---- INTC system events (SPRUIM2J Table 6-113, SPRUJB6 Table 7-67) -----------
# PORT0_TX_UNDERFLOW 39, PORT0_TX_OVERFLOW 40, PORT1_TX_UNDERFLOW 51,
# PORT1_TX_OVERFLOW 52.
EVENT_TX_UNDERFLOW = (39, 51)
EVENT_TX_OVERFLOW = (40, 52)

# ---- Wire format -------------------------------------------------------------
PREAMBLE_BYTE = 0x55               # IEEE 802.3 22.2.2.x preamble octet
SFD_BYTE = 0xD5
PREAMBLE_COUNT = 7
TX_CRC_ERR_BYTE = 0xA5             # Table 6-144 bit 31: byte added to break a valid FCS
# TX_CRC0/1 are only valid 6 clocks after TX_CRC_HIGH (Table 14-11307).
TX_CRC_VALID_CYCLES = 6

# ---- Older PRU-ICSS transmit profile ("am335x") -------------------------------
# Evidence and open questions: docs/mii_rt_tx_older_pru_icss.md.
TX_PROFILE_DEFAULT = "default"
TX_PROFILE_AM335X = "am335x"
TX_PROFILES = (TX_PROFILE_DEFAULT, TX_PROFILE_AM335X)
TX_L1_FIFO_BYTES_AM335X = 64       # SPRUH73Q 4.4.6.2.4: "stores up to 64 bytes"
# SPRUH73Q Table 4-251: bits 10-15 (ESC_ERR, 32_MODE_EN, IPG_WIRE_CLK_EN) reserved.
TXCFG_MASK_AM335X = (0xF | (0x3 << 8) | (0x3FF << 16) | (0x7 << 28))

# ---- Receive profiles of the older PRU-ICSS ("am335x", "am437x") ----------
# Evidence and open questions: docs/mii_rt_rx_families.md.  "default" is the
# model of the ICSSG / ICSSM parts and is unchanged.
RX_PROFILE_DEFAULT = "default"
RX_PROFILE_AM335X = "am335x"
RX_PROFILE_AM437X = "am437x"
RX_PROFILES = (RX_PROFILE_DEFAULT, RX_PROFILE_AM335X, RX_PROFILE_AM437X)
# SPRUH73Q Table 4-249 / SPRUHL7I: RXCFG bits 1 and 7..9 (DATA_RDY_MODE_DIS,
# SFD_RAW, ERR_RAW, EOF_SCLR_DIS) are reserved on the older parts.
RXCFG_MASK_OLDER = (RXCFG_RX_ENABLE | RXCFG_RX_CUT_PREAMBLE | RXCFG_RX_MUX_SEL
                    | RXCFG_RX_L2_EN | RXCFG_RX_BYTE_SWAP | RXCFG_RX_AUTO_FWD_PRE)
