"""TX path of one MII port: TX L2 / TX L1 FIFOs, preamble, CRC32, wire capture.

SPRUIM2J 6.4.11.2.4 (TX MII interface), SPRUJB6 7.3.10.2.4 (ICSSM).  One
``TxPath`` models one MII transmit port (TX0 / TX1).  Which PRU feeds it is
MII_RT_TXCFGn.TX_MUX_SEL (6.4.11.2.6.3.2); with PRE_TX_AUTO_SEQUENCE the RX
L1 FIFO of that PRU is connected straight to the TX L1 FIFO (6.4.11.2.4.1.2).

Time is kept in nanoseconds as exact Fractions, like ``MiiPort``.  Data enters
with an *availability time* (the push time for PRU data, the arrival time plus
the 120 ns sync delay for forwarded data); the wire clock then drains one L1
byte per byte time and records frames.

Modelling decisions the TRM leaves open (all unverified on silicon, except the
ICSSG points listed in docs/device_capabilities.md, measured on an LP-AM243: the
39-byte L1 depth for R30/R31 pushes with TX L2 off, and the underflow event of a
TX_RESET that cuts a frame on the wire):

* TX_EN rises at max(L1 non-empty, TX_ENABLE, IPG expiry, RX_DV + TX_START_DELAY)
  (the four dependencies of 6.4.11.2.4).  The RX_DV reference is the start of
  the latest frame seen on the RX port of the PRU that feeds this TX port.
  The fourth dependency, TX_EN_MODE (IEP CMP3/4 compare), is not modelled.
* The L2 -> L1 move is instantaneous (the TRM gives 32 B/cycle).  Bytes wait in
  L2 while L1 (40 B, preamble included) is full.
* TX underflow = the wire needs the next byte and L1 holds none (or its data
  arrived after the slot).  The frame is aborted and the TX error event
  raised.  An underflow, and a TX_ENABLE clear that cuts a frame on the wire,
  drop the rest of that frame and close its composition, so the next data
  starts a new frame.  Frames queued behind its TX_EOF stay.
  TX overflow = a byte does not fit; it is dropped, the event raised,
  and the port refuses data until TX_RESET (6.4.11.2.4: "An overflow event will
  require a TX_RESET to recover").
* TX_CRC0/1 hold the FCS as the little-endian word of the four wire bytes; the
  TRM text does not give the bit layout of the register.
* TX_FIFO_LEVEL0/1 counts the nibbles of L2 + L1 (the register text says
  128 = 64 Bytes, which only fits one FIFO; the sum is the only reading that
  covers both).
* RX_ERR on a forwarded frame truncates it at the error byte (the ESC error
  handling table behind PRE_TX_AUTO_ESC_ERR is not in the reference text).
* TX tag insertion / VLAN removal, EXP_FRAME, EOF_MCRC_REQ (preemption) are
  out of scope: using them is reported through ``MiiRt.unsupported``.
"""

from __future__ import annotations

import copy
import zlib
from collections import deque
from dataclasses import dataclass, field
from fractions import Fraction

from mii_rt import constants as K
from mii_rt.port import BYTE_NS


class MiiRtUnsupportedError(RuntimeError):
    """A MII_RT feature the model cannot reproduce was used in a way that
    would silently corrupt the result (for example switching the TX
    multiplexer in the middle of a frame, 6.4.11.2.6.3.2)."""


@dataclass
class TxFrame:
    """One frame as it appeared on the TX MII wire."""
    port: int
    source: str                         # "pru" or "auto" (direct connection)
    start_ns: Fraction                  # TX_EN rises
    end_ns: Fraction | None = None      # TX_EN falls
    wire: bytes = b""                   # every byte clocked out, preamble first
    byte_ns_list: list = field(default_factory=list)   # start time of each byte
    speed: int = 100
    underflow: bool = False             # aborted: L1 ran dry mid-frame
    aborted: bool = False               # TX_RESET / TX_ENABLE cleared mid-frame
    error_nibble: bool = False          # TX_ERROR_NIBBLE: extra 0x0 nibble sent
    crc_err_byte: bool = False          # TX_CRC_ERR appended 0xA5
    rx_err: bool = False                # forwarded frame cut at an RX_ERR byte
    ended_empty: bool = False           # older part: FIFO ran empty, frame closed there

    @property
    def preamble_len(self) -> int:
        """Bytes up to and including the SFD, 0 when the frame has none."""
        w = self.wire
        if not w or w[0] not in (K.PREAMBLE_BYTE, K.SFD_BYTE):
            return 0
        i = 0
        while i < len(w) and w[i] == K.PREAMBLE_BYTE:
            i += 1
        return i + 1 if i < len(w) and w[i] == K.SFD_BYTE else 0

    @property
    def has_standard_preamble(self) -> bool:
        return self.wire[:8] == bytes([K.PREAMBLE_BYTE]) * 7 + bytes([K.SFD_BYTE])

    @property
    def data(self) -> bytes:
        """DA .. FCS (and anything after it), without preamble and SFD."""
        return self.wire[self.preamble_len:]

    @property
    def payload_without_fcs(self) -> bytes:
        return self.data[:-4]

    @property
    def fcs_good(self) -> bool:
        d = self.data
        return (len(d) >= 4 and not self.crc_err_byte
                and zlib.crc32(d[:-4]) & 0xFFFFFFFF == int.from_bytes(d[-4:], "little"))

    @property
    def duration_ns(self) -> Fraction | None:
        return None if self.end_ns is None else self.end_ns - self.start_ns


class TxPath:
    """Transmit port *n* (0 or 1)."""

    def __init__(self, n: int, mii) -> None:
        self.n = n
        self.mii = mii
        self.config = mii.config
        self.port = mii.ports[n]
        self.intc = mii.intc
        self.diagnostics: list[str] = []
        self.frames: list[TxFrame] = []
        self.first_byte = False
        self.reset()

    # -- configuration views ------------------------------------------------
    @property
    def txcfg(self) -> int:
        return self.config.txcfg(self.n)

    @property
    def source_pru(self) -> int:
        return 1 if self.txcfg & K.TXCFG_TX_MUX_SEL else 0

    @property
    def auto_sequence(self) -> bool:
        return bool(self.txcfg & K.TXCFG_PRE_TX_AUTO_SEQUENCE)

    @property
    def older_part(self) -> bool:
        """Older PRU-ICSS profile (docs/mii_rt_tx_older_pru_icss.md)."""
        return self.mii.tx_profile == K.TX_PROFILE_AM335X

    @property
    def l1_capacity(self) -> int:
        return K.TX_L1_FIFO_BYTES_AM335X if self.older_part else K.TX_L1_FIFO_BYTES

    @property
    def l1_push_capacity(self) -> int:
        """Bytes TX L1 takes from R30/R31 pushes while TX L2 is off.  Measured on
        an LP-AM243 (ICSSG): 39, not the 40 of the TRM.  The L2 stage, the direct
        connection and the ICSSM parts keep ``l1_capacity`` (not measured)."""
        if self.mii.family == "icssg" and not self.older_part:
            return K.TX_L1_FIFO_BYTES_ICSSG
        return self.l1_capacity

    @property
    def l2_enabled(self) -> bool:
        if self.older_part:
            return False                  # no TX L2 stage, no ICSS_G_CFG
        return bool(self.config.g_cfg() & K.G_CFG_TX_L2_EN)

    @property
    def l1_enabled(self) -> bool:
        if self.older_part:
            return True
        return bool(self.config.g_cfg() & K.G_CFG_TX_L1_EN)

    @property
    def byte_ns(self) -> Fraction:
        return BYTE_NS[self.port.speed]

    @property
    def core_ns(self) -> Fraction:
        return Fraction(1000) / Fraction(self.mii.core_clock_mhz)

    def _clock_ns(self) -> Fraction:
        """TX interface clock period: a byte takes two MII clocks at 10/100
        Mbit/s and one RGMII clock at 1 Gbit/s."""
        return self.byte_ns if self.port.speed == 1000 else self.byte_ns / 2

    def start_delay_ns(self) -> Fraction:
        """TX_START_DELAY: core clock cycles, x4 ns at 1 Gbit/s (Table 14-11301)."""
        count = (self.txcfg >> K.TXCFG_START_DELAY_SHIFT) & K.TXCFG_START_DELAY_MASK
        unit = Fraction(4) if self.port.speed == 1000 else self.core_ns
        return count * unit

    def ipg_ns(self) -> Fraction:
        """TX_IPG: core clock cycles, or TX interface clocks + 1 with
        TX_IPG_WIRE_CLK_EN (Table 14-11313).  SGMII 100M (+5) is not modelled."""
        n = self.config.tx_ipg(self.n) & K.TX_IPG_MASK
        if self.txcfg & K.TXCFG_TX_IPG_WIRE_CLK_EN:
            return (n + 1) * self._clock_ns()
        return n * self.core_ns

    # -- state ------------------------------------------------------------------
    def reset(self) -> None:
        """Power-on state of the transmit datapath (configuration is kept)."""
        self.l2: deque = deque()          # ("b", byte, avail) | ("eof", flags, avail)
        self.l2_bytes = 0
        self.l1: deque = deque()
        self.l1_bytes = 0
        self.overflow_latched = False
        self.tx_eof_flag = False          # R31 bit 16 in TX_EOF mode
        self.now_ns = Fraction(0)
        self.cur: TxFrame | None = None
        self.cur_flags: dict = {}
        self.next_slot = Fraction(0)
        self.last_end: Fraction | None = None
        self.enable_ns: Fraction | None = None
        self.rxdv_ns: Fraction | None = None
        self._new_frame_state()
        self.sent_count = 0               # R19[11:0] TXL2ByteSentCount
        self.crc_reg_due: tuple | None = None
        self.fwd_state = "idle"           # direct connection: idle|pre|data|done
        self.fwd_port = None              # RX port whose SOF is being forwarded
        self.auto_pre_done_by_fwd = False
        self._wire = bytearray()
        # What passed on the wire before the reset is not replayed.
        now = self.mii.rx[self.source_pru].time_ns()
        for port in self.mii.ports:
            port.skip_to(now, self)
        self.frames.clear()
        self.overflow_events = 0
        self.underflow_events = 0
        self._level = 0
        self.config.cfg.poke(K.TX_FIFO_LEVEL_OFFSET[self.n], 0)

    def _new_frame_state(self) -> None:
        self.frame_open = False
        self.crc = 0                      # zlib running CRC of the data bytes
        self.in_preamble = False
        self.frame_data = bytearray()     # bytes after the SFD, for CRC_ERR
        self.pending_error_nibble = False

    # -- diagnostics ---------------------------------------------------------------
    def _diag(self, text: str) -> None:
        self.diagnostics.append(text)
        self.mii.unsupported(f"TX{self.n}: {text}")

    def _event(self, base) -> None:
        self.intc.raise_event(base[self.n])

    # -- queueing ---------------------------------------------------------------------
    def _begin_frame(self, avail: Fraction, direct: bool) -> None:
        self.frame_open = True
        self.sent_count = 0
        self.crc = 0
        self.frame_data = bytearray()
        self.in_preamble = False
        self.first_byte = True
        if (self.txcfg & K.TXCFG_TX_AUTO_PREAMBLE) and not self.auto_pre_done_by_fwd:
            pre = bytes([K.PREAMBLE_BYTE]) * K.PREAMBLE_COUNT + bytes([K.SFD_BYTE])
            for b in pre:
                self._put(("b", b, avail), direct)

    def _put(self, item, direct: bool) -> bool:
        """Place an item in L2 (PRU, TX_L2_EN) or L1; False when it overflowed."""
        is_byte = item[0] == "b"
        if self.overflow_latched:
            return False
        if is_byte:
            self.tx_eof_flag = False      # cleared "when new data is first loaded"
        if direct or not self.l2_enabled:
            cap = self.l1_capacity if direct else self.l1_push_capacity
            if is_byte and self.l1_bytes >= cap:
                self._overflow()
                return False
            self.l1.append(item)
            self.l1_bytes += is_byte
        else:
            if is_byte and self.l2_bytes >= K.TX_L2_FIFO_BYTES:
                self._overflow()
                return False
            self.l2.append(item)
            self.l2_bytes += is_byte
            self._drain_l2()
        return True

    def _overflow(self) -> None:
        self.overflow_latched = True
        self.overflow_events += 1
        self._event(K.EVENT_TX_OVERFLOW)

    def _drain_l2(self) -> None:
        while self.l2 and (self.l2[0][0] != "b" or self.l1_bytes < self.l1_capacity):
            item = self.l2.popleft()
            if item[0] == "b":
                self.l2_bytes -= 1
                self.l1_bytes += 1
            self.l1.append(item)

    def _data_byte(self, b: int, avail: Fraction, direct: bool = False,
                   track: bool = True) -> None:
        if not self.frame_open:
            self._begin_frame(avail, direct)
        if not self._put(("b", b, avail), direct):
            return
        if not track:
            return
        # The CRC starts after the SFD; a frame whose first byte is not a
        # preamble octet has no preamble at all.
        if self.first_byte:
            self.first_byte = False
            self.in_preamble = (not (self.txcfg & K.TXCFG_TX_AUTO_PREAMBLE)
                                and b in (K.PREAMBLE_BYTE, K.SFD_BYTE))
            if self.in_preamble:
                if b == K.SFD_BYTE:
                    self.in_preamble = False
                return
        elif self.in_preamble:
            if b == K.SFD_BYTE:
                self.in_preamble = False
            return
        self.crc = zlib.crc32(bytes([b]), self.crc) & 0xFFFFFFFF
        self.frame_data.append(b)
        self.sent_count += 1

    # -- PRU side ---------------------------------------------------------------------------
    def push_bytes(self, data: bytes, now: Fraction) -> None:
        """Bytes written by the PRU (R30 push or XOUT 40) at time *now*.

        The PRU has no access to a port in direct-connection mode
        (6.4.11.2.4.1.2: "R31 command is ignored in Direct mode"): MiiRt routes
        PRU data only to ports where PRE_TX_AUTO_SEQUENCE is clear
        (``MiiRt.tx_for_pru``), which is the single gate for that rule."""
        self.advance_to(now)
        if not self.l1_enabled:
            self._diag("push while ICSS_G_CFG.TX_L1_EN = 0 (TX L1 FIFO disabled); data dropped")
            return
        for b in data:
            self._data_byte(b, now)
        self.advance_to(now)

    def command(self, value: int, r30: int, now: Fraction, rx_r31: int) -> None:
        """R31 TX command bits (Table 6-144).  *r30* is the register as the PRU
        left it, *rx_r31* the RX data bytes used by the TX mask (R31[15:0])."""
        self.advance_to(now)
        if value & K.CMD_TX_RESET:
            self.tx_reset(now)
            return
        crc_err = bool(value & K.CMD_TX_CRC_ERR)
        if crc_err and not value & K.CMD_TX_EOF:
            self._diag("TX_CRC_ERR written without TX_EOF; Table 6-144 only allows it "
                       "with TX_EOF (and TX_ERROR_NIBBLE); command ignored")
            crc_err = False
        if not self.l1_enabled:
            return
        if value & (K.CMD_TX_PUSH8 | K.CMD_TX_PUSH16):
            self._push_from_r30(value, r30, now, rx_r31)
        if value & (K.CMD_TX_CRC_HIGH | K.CMD_TX_CRC_LOW):
            self._push_crc(value, now)
        if value & K.CMD_TX_ERROR_NIBBLE and self.frame_open:
            self.pending_error_nibble = True
        if value & K.CMD_TX_EOF:
            self._end_of_frame(crc_err, now)
        self.advance_to(now)

    def _push_from_r30(self, value: int, r30: int, now: Fraction, rx_r31: int) -> None:
        cfg = self.txcfg
        if cfg & K.TXCFG_TX_32_MODE_EN:
            return                        # 32-bit mode pushes on R30 writes, not R31 commands
        n = 2 if value & K.CMD_TX_PUSH16 else 1
        swap = bool(cfg & K.TXCFG_TX_BYTE_SWAP)
        # Table 6-146: swap=0: R30[7:0]=Byte0, R30[15:8]=Byte1, R30[23:16]=MASK[7:0],
        # R30[31:24]=MASK[15:8]; swap=1 exchanges the byte pair and the mask pair.
        if not swap:
            data = [r30 & 0xFF, (r30 >> 8) & 0xFF]
            mask = [(r30 >> 16) & 0xFF, (r30 >> 24) & 0xFF]
        else:
            data = [(r30 >> 8) & 0xFF, r30 & 0xFF]
            mask = [(r30 >> 24) & 0xFF, (r30 >> 16) & 0xFF]
        rx = [rx_r31 & 0xFF, (rx_r31 >> 8) & 0xFF]
        out = bytes((data[i] & mask[i]) | (rx[i] & ~mask[i] & 0xFF) for i in range(n))
        self.push_bytes(out, now)

    def push_r30_write(self, r30: int, wstrb: int, now: Fraction) -> None:
        """TX_32_MODE_EN = 1: any R30 update pushes (Table 14-11301 bit 11,
        Table 7-100): strobes 0x1 / 0x3 / 0xF push 1 / 2 / 4 bytes."""
        if not (self.txcfg & K.TXCFG_TX_32_MODE_EN):
            return
        n = {0x1: 1, 0x3: 2, 0xF: 4}.get(wstrb)
        if n is None:
            self._diag(f"R30 write strobe 0x{wstrb:X} in 32-bit mode is reserved "
                       "(Table 7-100); nothing pushed")
            return
        word = r30 & 0xFFFFFFFF
        if self.txcfg & K.TXCFG_TX_BYTE_SWAP:
            if n != 4:
                self._diag("TX_BYTE_SWAP = 1 supports only 32-bit pushes (Table 6-146)")
                return
            raw = word.to_bytes(4, "big")      # R30[31:24] = Byte0
        else:
            raw = word.to_bytes(4, "little")   # R30[7:0] = Byte0
        self.push_bytes(raw[:n] if not (self.txcfg & K.TXCFG_TX_BYTE_SWAP) else raw, now)

    def _push_crc(self, value: int, now: Fraction) -> None:
        if not self.frame_open:
            return                       # no frame: a late CRC must not start one
        fcs = self.crc.to_bytes(4, "little")
        out = b""
        if value & K.CMD_TX_CRC_HIGH:
            out += fcs[0:2]            # first two wire bytes (see module note)
        if value & K.CMD_TX_CRC_LOW:
            out += fcs[2:4]
        if value & K.CMD_TX_CRC_HIGH:
            self.crc_reg_due = (now + K.TX_CRC_VALID_CYCLES * self.core_ns,
                                int.from_bytes(fcs, "little"))
        for b in out:
            if self._put(("b", b, now), False):
                self.frame_data.append(b)

    def _end_of_frame(self, crc_err: bool, now: Fraction) -> None:
        if not self.frame_open:
            return
        flags = {"error_nibble": self.pending_error_nibble, "crc_err": False}
        if crc_err:
            d = bytes(self.frame_data)
            valid = (len(d) >= 4 and zlib.crc32(d[:-4]) & 0xFFFFFFFF
                     == int.from_bytes(d[-4:], "little"))
            if valid:
                if self._put(("b", K.TX_CRC_ERR_BYTE, now), False):
                    flags["crc_err"] = True
        self._put(("eof", flags, now), False)
        self._new_frame_state()

    def tx_reset(self, now: Fraction) -> None:
        """TX_RESET (Table 6-144 bit 30): purge both FIFOs, clear overflow."""
        if self.cur is not None:
            self._finish(now, aborted=True)
            if self.mii.family == "icssg" and not self.older_part:
                # Measured on an LP-AM243: a TX_RESET that cuts a frame on the
                # wire raises the TX underflow event; in idle it does not.
                self.underflow_events += 1
                self._event(K.EVENT_TX_UNDERFLOW)
        self.l1.clear()
        self.l2.clear()
        self.l1_bytes = self.l2_bytes = 0
        self.overflow_latched = False
        self.tx_eof_flag = False
        self._close_composition()
        self._update_level()

    def _close_composition(self) -> None:
        """Forget the frame being composed or forwarded: the next data starts a
        new one, and the rest of a forwarded frame is not taken."""
        if self.fwd_state in ("pre", "data"):
            self.fwd_state = "done"
        self.auto_pre_done_by_fwd = False
        self._new_frame_state()

    def _drop_cut_frame(self) -> None:
        """Purge what is left of a frame cut short on the wire (L1, then L2),
        up to and including its end marker.  Without a marker the frame is
        still being composed, so close it."""
        while self.l1 or self.l2:
            queue = self.l1 or self.l2
            kind = queue.popleft()[0]
            if kind == "eof":
                return
            if queue is self.l1:
                self.l1_bytes -= 1
            else:
                self.l2_bytes -= 1
        self._close_composition()

    # -- direct connection (RX L1 -> TX L1) ------------------------------------------------------
    def on_port_event(self, port, ev) -> None:
        rx = self.mii.rx[self.source_pru]
        if port is not rx.port:
            # RX_MUX_SEL moved away and the forwarded frame ended unseen: close
            # it here rather than join it to a later frame.
            if (ev.kind == "eof" and port.index == self.fwd_port
                    and self.fwd_state in ("pre", "data")):
                self._forward_end(ev.time_ns + K.SYNC_DELAY_NS)
            return
        if ev.kind == "sof":
            self.rxdv_ns = ev.time_ns              # RX_DV rises: start-delay reference
        if not self.auto_sequence:
            return
        if not self.l1_enabled:
            return
        avail = ev.time_ns + K.SYNC_DELAY_NS
        if ev.kind == "sof":
            # RX_ENABLE is looked at here only, as in ``RxPath``: a frame taken
            # at its SOF is forwarded to its end, one that was not is not seen.
            if not rx.rxcfg & K.RXCFG_RX_ENABLE:
                if self.fwd_state in ("pre", "data"):
                    self._forward_end(avail)
                self.fwd_state = "idle"
                self.fwd_port = None
                return
            self.fwd_state = "pre"
            self.fwd_port = port.index
            self.auto_pre_done_by_fwd = bool(rx.rxcfg & K.RXCFG_RX_AUTO_FWD_PRE)
            return
        if self.fwd_state in ("idle", "done") or port.index != self.fwd_port:
            return                             # no SOF taken from this port
        if ev.kind == "byte":
            if ev.err:
                self._forward_end(avail, rx_err=True)
                return
            if self.fwd_state == "pre":
                is_sfd = ev.value == K.SFD_BYTE
                if rx.rxcfg & K.RXCFG_RX_AUTO_FWD_PRE:
                    self._data_byte(ev.value, avail, direct=True, track=False)
                if is_sfd:
                    self.fwd_state = "data"
                return
            self._data_byte(ev.value, avail, direct=True, track=False)
            return
        self._forward_end(avail)

    def _forward_end(self, avail: Fraction, rx_err: bool = False) -> None:
        self.fwd_state = "done"
        self.auto_pre_done_by_fwd = False
        if self.frame_open:
            self._put(("eof", {"error_nibble": False, "crc_err": False,
                               "rx_err": rx_err}, avail), True)
        self._new_frame_state()

    # -- wire ----------------------------------------------------------------------------------------
    def on_config_change(self, old: int, new: int, now: Fraction) -> None:
        """TXCFGn write.  Enabling records the time; disabling stops at once;
        changing the mux or the direct-connection bit in a frame is unsupported."""
        changed = old ^ new
        if changed & new & K.TXCFG_PRE_TX_AUTO_SEQUENCE:
            # Frames that passed before the connection was made are not forwarded.
            for port in self.mii.ports:
                port.skip_to(now, self)
        if changed & (K.TXCFG_TX_MUX_SEL | K.TXCFG_PRE_TX_AUTO_SEQUENCE):
            if self.frame_in_progress():
                raise MiiRtUnsupportedError(
                    f"TX{self.n}: TXCFG{self.n} changed TX_MUX_SEL / PRE_TX_AUTO_SEQUENCE "
                    "while a frame is being transmitted, forwarded or composed; dynamic TX "
                    "multiplexer switching mid-packet is not supported (SPRUIM2J "
                    "6.4.11.2.6.3.2: the select lines are expected not to change during a "
                    "frame). Change them only while the port is idle.")
        if changed & K.TXCFG_TX_ENABLE and new & K.TXCFG_TX_ENABLE:
            self.enable_ns = now         # a frame may start no earlier than this
        self.advance_to(now)
        if changed & K.TXCFG_TX_ENABLE and not new & K.TXCFG_TX_ENABLE and self.cur is not None:
            self._finish(now, aborted=True)    # "disabled/stopped immediately"
            self._update_level()
        if (new & K.TXCFG_TX_EN_MODE) and not old & K.TXCFG_TX_EN_MODE:
            self._diag("TX_EN_MODE = 1 gates TX start on iep_cmp[3]/[4]; the IEP compare "
                       "dependency is not modelled, frames start without it")
        if (new & K.TXCFG_PRE_TX_AUTO_ESC_ERR) and not old & K.TXCFG_PRE_TX_AUTO_ESC_ERR:
            self._diag("PRE_TX_AUTO_ESC_ERR: the ESC error handling table is not in "
                       "the reference text and is not modelled")

    def frame_in_progress(self) -> bool:
        rx_active = self.fwd_state in ("pre", "data")
        return (self.cur is not None or self.frame_open or rx_active
                or any(i[0] == "b" for i in self.l1) or bool(self.l2))

    def _finish(self, end: Fraction, aborted=False, underflow=False, eof_flags=None,
                ended_empty=False) -> None:
        fr = self.cur
        fr.end_ns = end
        fr.wire = bytes(self._wire)
        fr.aborted = aborted
        fr.underflow = underflow
        fr.ended_empty = ended_empty
        if eof_flags:
            fr.error_nibble = bool(eof_flags.get("error_nibble"))
            fr.crc_err_byte = bool(eof_flags.get("crc_err"))
            fr.rx_err = bool(eof_flags.get("rx_err"))
            if fr.error_nibble:
                fr.end_ns = end + self.byte_ns / 2     # the extra 0x0 nibble
        self.frames.append(fr)
        self.last_end = fr.end_ns
        self.cur = None
        self._wire = bytearray()
        # TX_EN fell, however the frame ended (Table 6-129); TX_RESET clears the
        # flag again in ``tx_reset``.
        self.tx_eof_flag = True
        if aborted or underflow:
            self._drop_cut_frame()
        for sink in self.mii.tx_sinks:
            sink(fr)
        if underflow:
            self.underflow_events += 1
            self._event(K.EVENT_TX_UNDERFLOW)

    def _try_start(self, now: Fraction) -> bool:
        if not self.l1:
            return False
        if not (self.txcfg & K.TXCFG_TX_ENABLE):
            return False
        t = self.l1[0][2]
        if self.enable_ns is not None:
            t = max(t, self.enable_ns)
        if self.last_end is not None:
            t = max(t, self.last_end + self.ipg_ns())
        sof = self.rxdv_ns
        pending = self.mii.rx[self.source_pru].port.pending_sof_ns(now, self)
        if pending is not None and (sof is None or pending > sof):
            sof = pending                          # RX_DV risen but not yet synchronised
        if sof is not None:
            t = max(t, sof + self.start_delay_ns())
        if t > now:
            return False
        speed = self.port.speed
        self.cur = TxFrame(self.n, "auto" if self.auto_sequence else "pru", t, speed=speed)
        self._wire = bytearray()
        self.next_slot = t
        self.rxdv_ns = None
        return True

    def advance_to(self, now: Fraction) -> None:
        """Run the wire up to *now* (monotonic)."""
        if now > self.now_ns:
            self.now_ns = now
        now = self.now_ns
        # Both ports, in every mode: RX_DV is tracked for the start delay, and
        # what passed cannot be forwarded later.
        for port in self.mii.ports:
            if port.has_pending(self):
                port.advance_to(now, self)
        if (self.cur is None and not self.l1 and not self.l2
                and self.crc_reg_due is None and not self.auto_sequence):
            self._update_level()
            return                       # idle: nothing to run
        if self.crc_reg_due is not None and self.crc_reg_due[0] <= now:
            self.config.cfg.poke(K.TX_CRC_OFFSET[self.n], self.crc_reg_due[1])
            self.crc_reg_due = None
        guard = 0
        while True:
            guard += 1
            if guard > 100000:
                break
            self._drain_l2()
            if self.cur is None:
                if not self._try_start(now):
                    break
                continue
            slot = self.next_slot
            if slot > now:
                break
            head = self.l1[0] if self.l1 else None
            if head is None or head[2] > slot:
                if self.older_part:
                    # Older part: the frame ends when the FIFO runs empty; the
                    # firmware sends no TX_EOF (docs/mii_rt_tx_older_pru_icss.md
                    # rows 11, 13).  Data that comes later starts a new frame.
                    self._finish(slot, ended_empty=True)
                else:
                    self._finish(slot, underflow=True)
                continue
            if head[0] == "eof":
                self.l1.popleft()
                self._finish(slot, eof_flags=head[1])
                continue
            self.l1.popleft()
            self.l1_bytes -= 1
            self._wire.append(head[1])
            self.cur.byte_ns_list.append(slot)
            self.next_slot = slot + self.byte_ns
        self._update_level()

    def _update_level(self) -> None:
        if self.older_part:
            return                        # no TX_FIFO_LEVEL register on this part
        nibbles = min(2 * (self.l1_bytes + self.l2_bytes), 0xFF)
        if nibbles != self._level:
            self._level = nibbles
            self.config.cfg.poke(K.TX_FIFO_LEVEL_OFFSET[self.n], nibbles)

    def active(self) -> bool:
        """True when time can change something here.  Cheap: it is asked after
        every instruction."""
        return bool(self.cur is not None or self.l1 or self.l2
                    or self.crc_reg_due is not None
                    or self.mii.ports[0].has_pending(self)
                    or self.mii.ports[1].has_pending(self))

    # -- snapshots (UI step-back) -----------------------------------------------
    _SNAPSHOT_KEYS = (
        "l2", "l2_bytes", "l1", "l1_bytes", "overflow_latched", "tx_eof_flag",
        "now_ns", "cur", "cur_flags", "next_slot", "last_end", "enable_ns",
        "rxdv_ns", "frame_open", "crc", "in_preamble", "frame_data",
        "pending_error_nibble", "first_byte", "auto_pre_done_by_fwd",
        "sent_count", "crc_reg_due", "fwd_state", "fwd_port", "frames",
        "overflow_events", "underflow_events", "_level", "_wire", "diagnostics")

    def snapshot(self) -> dict:
        snap = copy.deepcopy({k: getattr(self, k) for k in self._SNAPSHOT_KEYS})
        snap["cursors"] = [port.cursor(self) for port in self.mii.ports]
        return snap

    def restore(self, snap: dict) -> None:
        """Frame callbacks (``MiiRt.tx_sinks``) already run cannot be undone."""
        snap = copy.deepcopy(snap)
        for port, index in zip(self.mii.ports, snap.pop("cursors")):
            port.set_cursor(self, index)
        for k, v in snap.items():
            setattr(self, k, v)

    # -- status ----------------------------------------------------------------------------------
    @property
    def l2_occupancy(self) -> int:
        return self.l2_bytes

    def status_word(self) -> int:
        """TX L2 status, XFR ID 40 R19 (Table 6-140)."""
        return ((self.sent_count & K.TX_L2_STATUS_COUNT_MASK)
                | (self.l2_bytes << K.TX_L2_STATUS_OCC_SHIFT))
