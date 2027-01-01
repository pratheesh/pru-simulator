"""RX path of one PRU: R31 interface, RX L1 FIFO and RX L2 buffer.

Modelling decisions the TRM leaves open (all unverified on silicon unless a
note says otherwise):

* Time resolution is one received byte.  A nibble-level error (RX_ERR on the
  first or second nibble of a byte) discards that whole byte and all later
  ones (6.4.11.2.3.4: "All nibbles are discarded post RX_ERR event, including
  the nibble which had RX_ERR asserted").
* R31 flags are *early status* (Table 6-129): with the RX L2 disabled they
  are set when the event reaches the receiver.  With the L2 enabled they are
  set when the byte they belong to moves from L1 into L2, so backpressure
  (L2 EOF .. RX_L2_DONE) freezes them as the table notes require.
* RX_EOF_SCLR_DIS is stored but has no effect: with the L2 backpressured after
  EOF no further entry is written until RX_L2_DONE, which clears RX_EOF, so
  the "self-clear on next entry" and "stay until RX_EOF_CLR" behaviours differ
  only in a case the model cannot reach.
* ERROR_NIBBLE / RX_ERR32 / RX_SFD_RAW / RX_ERR_RAW / auto-forward are not
  modelled.
* RX_L2_DONE clears the R31 flags Table 6-129 lists (CRC, EOF, MIN/MAX frame)
  and the IET meta data, and releases backpressure.  It does not reset the L2
  write pointer R18 on the older parts: SPRUIM2J Table 6-137 says "IF Packet
  less than 64B you also need to issue RX_RESET", so a frame that ends
  mid-buffer leaves the next frame starting mid-buffer.  On the LP-AM243
  (ICSSG) and the LP-AM261 (ICSSM) the silicon differs from the manual (see
  rule_l2_done_needs_g_en below): with RX_L2_G_EN at 1 it also rewinds the
  pointer and clears the meta data words R10:R13; with the bit at 0 it does
  nothing.
* RX_BYTE_SWAP0/1 (Table 6-145) swaps the two bytes of every 16-bit pair both in
  R31[15:0] and in the RX L2 data banks.  For the L2 banks the TRM gives only
  the halfword notation RXL2[15:8]/[7:0]; the model maps that onto the two
  bytes at buffer offsets 2k and 2k+1 (an assumption, not checked on silicon).
* A frame takes bytes and its EOF only from the port that gave its SOF.  After
  an RX_MUX_SEL change the new port is ignored until its next SOF.  A frame
  whose EOF passes while its port is deselected is dropped with no EOF; one
  reselected before its EOF resumes with the missed bytes absent.

Behaviours measured on an LP-AM261 (ICSSM, RX L2 enabled, 100 Mbit/s) and on
an LP-AM243 (ICSSG, 100 Mbit/s) that the TRM text does not cover.  Each is an
attribute of the receive path so it can be switched off; docs/device_capabilities.md
lists what each board case covered and what is open.  AM64x (same ICSSG) is
INFERRED from the LP-AM243; AM263x and AM62x (the ICSSM path) are INFERRED from
the LP-AM261.

* rule_reset_keeps_rx_eof: RX_RESET (R31 command bit 18) alone does NOT clear
  R31 status flags.  ICSSM: RX_EOF (bit 20); RX_EOF_ERROR (bit 27) is tied to
  RX_EOF in this model, so it is kept as well, an ASSUMPTION; RX_EOF_CLR
  (bit 22) in the same write clears RX_EOF with the reset, and the other flags
  are cleared by the reset (unverified).  ICSSG: the flags of
  _reset_keep_mask (L2 off: RX_ERROR, RX_EOF, RX_SFD, RX_SOF, RX_EOF_ERROR,
  RX_MIN_FRM_CNT_ERR; L2 on: RX_EOF, RX_EOF_ERROR); the *_CLR bits of the same
  write clear what they name.
* rule_clear_bits_are_delayed (ICSSG only): a flag clear from a *_CLR bit takes
  effect CLEAR_LATENCY_CYCLES_ICSSG cycles after the write: the next two
  instructions still read the old flags.  It is kept in pending_clears, which
  is part of the snapshot and is dropped by a core reset.  The flags named are
  those set at the time of the write.
* rule_late_eof_clr_crc: RX_EOF_CLR written while a frame is being received
  (no RX_RESET in the same write) raises the RX_CRC event when that frame ends
  although its FCS is good.  ICSSM: from the SOF, with the ERROR_CRC flag too
  (rule_late_eof_clr_sets_flag).  ICSSG: from the SFD on (not in the preamble,
  rule_late_eof_clr_needs_sfd), L2 off only (rule_late_eof_clr_l2_off_only), the
  event only: the frame is received whole with the flags of a good frame.  Not
  known: where exactly in a frame the false error stops; ICSSG with L2 on.
* MII_RT_RX_ERR0/1 (every family; write 1 to clear, SPRUIM2J Table 14-11337,
  SPRUIV7D ICSSM register): the too-short and too-long frame errors set bits 2
  and 3 (MEASURED on an LP-AM243, ICSSG only), the too-short and too-long
  preamble errors set bits 0 and 1 (READ in the manuals, not measured; set on
  every family because the same conditions raise the R31 flags).  The bits
  survive RX_RESET, the *_CLR bits and later good frames.  K.RX_ERR_SETTABLE
  names the bits the receiver sets.
* backpressure_applies(): the one condition under which the RX L2 holds back
  the L1 FIFO after RX_L2_EOF until RX_L2_DONE (or RX_RESET): ICSS_G_CFG bit 2
  RX_L2_G_EN is 1.  With the bit at 0 (its reset value) a second frame is taken
  at once and there is no hold, as on the older parts.  MEASURED on an LP-AM243
  (ICSSG) and on an LP-AM261 (ICSSM), one port each, MII loopback in the PHY,
  100 Mbit/s, frames of 44, 40 and 100 bytes after the SFD, two power-ups each.
  AM64x is INFERRED from the LP-AM243; AM263x and AM62x from the LP-AM261.  SPRUJB6B 7.3.10.2.3.7 and SPRUIM2J 6.4.11.2.3.7 describe the
  hold without the condition.  Open item 10 of docs/mii_rt_rx_families.md.
* rule_l2_r31_flags (ICSSG and ICSSM, MEASURED on one LP-AM243 and one LP-AM261,
  44 and 40 byte frames; ERROR_CRC with RX_L2_G_EN at 0 was measured only on the
  LP-AM243, on a 49 byte bad-FCS runt, and is INFERRED for ICSSM): with RX L2 on,
  RX_SOF and RX_SFD are never in R31; with RX_L2_G_EN at 0 RX_ERROR,
  RX_MIN_FRM_CNT_ERR and ERROR_CRC are not either, so a frame leaves RX_EOF and
  RX_EOF_ERROR; with the bit at 1 the two error flags are there (0x28180000 after
  a runt).  Flags nobody measured with RX L2 on stay as before.
* rule_l2_done_needs_g_en (ICSSG and ICSSM, MEASURED on one LP-AM243 and one
  LP-AM261): RX_L2_DONE (XOUT to ID 22, R11 bit 31) does nothing with RX_L2_G_EN
  at 0 (pointer, R31 and the words R10:R13 stay); with the bit at 1 it clears the
  flags of L2_DONE_CLEARS, sets the L2 write pointer to 0 and zeroes the words
  R10:R13 (which hold the meta data with the bit at 1); the data bytes stay.
  SPRUIM2J does not say either.  The manual does not list XFR ID 22 for ICSSM;
  the LP-AM261 answers it (MEASURED), nothing more is claimed.  What the status
  array would hold after the command is not observable with the bit at 1 (R10:R13
  show the meta data then) and is not claimed.
* rule_reset_does_l2_done (ICSSG and ICSSM, MEASURED): with RX_L2_G_EN at 1 RX_RESET
  also does what RX_L2_DONE does to the flags (the R31 word after a reset-only
  write equals the one after RX_L2_DONE); with the bit at 0 it keeps them.
* rule_eof_clr_keeps_eof_error (ICSSG and ICSSM, RX L2 on only, MEASURED once per chip: bit at 1): RX_EOF_ERROR
  is "set when an RX_EOF or RX_ERROR event occurs" (Table 6-129), so RX_EOF_CLR
  clears it only when RX_ERROR is not set any more.

The too-short and too-long error bits of R31 (bits 29 and 28) are sticky R31
flags cleared by RX_ERROR_CLR or RX_L2_DONE (AM261x Table 7-91); that was
already modelled.
"""

from __future__ import annotations

import zlib
from collections import deque
from fractions import Fraction

from mii_rt import constants as K

# SPRUIM2J 6.4.11.2.3.4: RX_ERR sampled only when RX_DV is asserted - the
# injector only asserts it inside a frame, so the "raw" mode is moot.



class RxPath:
    """Receive path attached to PRU *pru* (0 or 1)."""

    def __init__(self, pru: int, config, ports, intc, *, device: str = "icssg",
                 profile: str = K.RX_PROFILE_DEFAULT) -> None:
        self.pru = pru
        self.profile = profile          # "default" or an older PRU-ICSS
        self.config = config
        self.ports = ports
        self.intc = intc
        self.device = device            # "icssg" or "icssm"
        # Rules measured on an LP-AM261 (ICSSM) and on an LP-AM243 (ICSSG), see
        # the module doc.  AM64x has the same ICSSG by the documents: inferred.
        icssg = device == "icssg"
        # Older PRU-ICSS (AM335x, AM437x): no board measurement exists, so none
        # of the measured rules below applies; the documented behaviour is used
        # (docs/mii_rt_rx_families.md, "What the older profile does").
        older = profile != K.RX_PROFILE_DEFAULT
        self.older = older
        self.rule_reset_keeps_rx_eof = not older
        self.rule_late_eof_clr_crc = not older
        # ICSSG only (LP-AM243): a reset-only write keeps the status flags that
        # were set (see reset_keep_mask), the *_CLR bits clear them three
        # cycles after the write, and a late EOF clear raises the RX_CRC event
        # only, not the ERROR_CRC flag, from the SFD on, with L2 off.
        self.rule_clear_bits_are_delayed = icssg and not older
        self.rule_late_eof_clr_sets_flag = not icssg
        self.rule_late_eof_clr_needs_sfd = icssg
        self.rule_late_eof_clr_l2_off_only = icssg
        # ICSSG and ICSSM alike (LP-AM243 and LP-AM261, RX L2 on, ICSS_G_CFG
        # bit 2 at 0 and at 1): see the module doc.  One code path for both;
        # only the older PRU-ICSS is left out.
        self.rule_l2_r31_flags = not older
        self.rule_l2_done_needs_g_en = not older
        self.rule_reset_does_l2_done = not older
        self.rule_eof_clr_keeps_eof_error = not older
        # MII_RT_RX_ERR0/1 bits the receiver sets (all four documented ones, on
        # every family; bits 3 and 2 are the measured ones).
        self.rx_err_settable = K.RX_ERR_SETTABLE
        self.enabled = False            # GPI mode == MII_G_RT (R31 routed here)
        self.cycle_time_ns = None       # cycles -> ns, set by the owner
        self.events: list[tuple[str, int]] = []   # (name, event number) log
        # Hooks set by MiiRt.attach (TX half): R31 TX commands, the TX_EOF
        # flag shown on R31 bit 16, time advance and core reset fan-out.
        self.tx_command = None
        self.tx_eof_probe = None
        self.advance_hook = None
        self.reset_hook = None
        self.tx_snapshot = None
        self.tx_restore = None
        self.reset()

    # -- configuration views ------------------------------------------------
    @property
    def rxcfg(self) -> int:
        return self.config.rxcfg(self.pru)

    @property
    def port(self):
        return self.ports[1 if self.rxcfg & K.RXCFG_RX_MUX_SEL else 0]

    @property
    def l2_enabled(self) -> bool:
        return bool(self.rxcfg & K.RXCFG_RX_L2_EN)

    @property
    def iet_mode(self) -> bool:
        if self.older:                  # no ICSS_G_CFG on the older parts
            return False
        return bool(self.config.g_cfg() & K.G_CFG_RX_L2_G_EN)

    # -- state --------------------------------------------------------------
    def reset(self) -> None:
        """Power-on state of the receive datapath (configuration is kept)."""
        self.flags = 0
        self.l1: deque = deque()        # (byte, ev) or (None, ev, where)
        self.overflow = False
        self.pending_pops: list[tuple[int, int]] = []   # (effective cycle, bytes)
        self.pending_clears: list[tuple[int, int]] = []   # (effective cycle, flags)
        self.now_cycles = 0
        self.bank = [bytearray(K.L2_BANK_BYTES), bytearray(K.L2_BANK_BYTES)]
        self.status = bytearray(2 * K.L2_STATUS_ENTRIES_PER_BANK)
        self.meta = bytearray(16)       # IET meta data R10..R13
        self.ptr = 0
        self.blocked = False
        self._idle_frame_state()
        self.frames_seen = 0
        self.l2_done_count = 0
        # The wire is outside the core: queued frames stay, for this path and the
        # other one.  What passed while this core was behind is not replayed.
        now = self.time_ns()
        for port in self.ports:
            port.skip_to(now, self)
        if self.reset_hook is not None:
            self.reset_hook()

    def _idle_frame_state(self) -> None:
        self.state = "idle"             # idle | pre | data
        self.seen_frame = False
        self.frame_port = None          # port whose SOF started this frame
        self.pre_bytes = 0
        self.count = 0                  # bytes after SFD so far, FCS included
        self.frame_bytes = bytearray()
        self.truncated = False          # RX_ERR / max frame: no CRC check
        self.discard = False            # swallow the rest of this frame
        self.killed = False             # RX_RESET terminated this frame
        self.pending_ev = 0
        self.pre_capture = b""
        self.late_eof_clr = False       # frame marked by a late RX_EOF_CLR

    # -- events to the INTC ---------------------------------------------------
    def _publish(self, name: str, base_event: int) -> None:
        number = K.event_number(base_event, self.pru)
        self.events.append((name, number))
        self.intc.raise_event(number)

    # -- port side ------------------------------------------------------------
    def on_port_event(self, port, ev) -> None:
        if port is not self.port:
            if ev.kind == "eof" and port.index == self.frame_port:
                self._idle_frame_state()    # ended while deselected
            return
        if ev.kind == "sof":
            if self.rxcfg & K.RXCFG_RX_ENABLE:
                self._sof()
                self.frame_port = port.index
            else:
                self._idle_frame_state()   # RX disabled: this frame is not seen
        elif port.index != self.frame_port:
            return                          # no SOF taken from this port
        elif ev.kind == "byte":
            self._byte(ev.value, ev.err)
        else:
            self._eof()

    def _sof(self) -> None:
        self._idle_frame_state()
        self.seen_frame = True
        self.state = "pre"
        self.frames_seen += 1
        self.pending_ev = K.R31_RX_SOF
        self._publish("RX_SOF", K.EVENT_RX_SOF)
        if not self.l2_enabled:
            self._emit(None, K.R31_RX_SOF, where="last")
            self.pending_ev = 0

    def _byte(self, b: int, err: bool) -> None:
        if self.discard:
            return
        cfg = self.rxcfg
        if self.state == "pre":
            self.pre_capture = (self.pre_capture + bytes([b]))[-8:]
            max_pcnt = (self.config.rx_pcnt(self.pru) >> 4) & 0x1F
            min_pcnt = self.config.rx_pcnt(self.pru) & 0xF
            is_sfd = b == 0xD5
            if not is_sfd:
                self.pre_bytes += 1
            forced = (not is_sfd and max_pcnt and 2 * self.pre_bytes > max_pcnt)
            ev = 0
            if is_sfd or forced:
                # Nibbles before the 0xD5 (its own low nibble 5 included) must
                # be >= RX_MIN_PCNT; the D nibble must be within RX_MAX_PCNT+2
                # (reset Eh: the 16th nibble builds 0xD5, i.e. 7 preamble
                # bytes).  "If > max then, hardware will issue a SFD and set
                # error flags" (RX_PCNT register text) is the forced case.
                if is_sfd and min_pcnt and (2 * self.pre_bytes + 1) < min_pcnt:
                    ev |= K.R31_RX_ERROR
                    self._set_rx_err(K.RX_ERR_MIN_PRE)
                if max_pcnt and 2 * self.pre_bytes > max_pcnt:
                    ev |= K.R31_RX_MAX_PRE_CNT_ERR | K.R31_RX_ERROR
                    self._set_rx_err(K.RX_ERR_MAX_PRE)
                    if forced:
                        self.truncated = True
                ev |= K.R31_RX_SFD
                self.state = "data"
                self._publish("RX_SFD", K.EVENT_RX_SFD)
                if self.iet_mode:
                    self.meta[0] = K.IET_SMD_DEFAULT
                    self.meta[8:16] = self.pre_capture.rjust(8, b"\x00")
            if cfg & K.RXCFG_RX_CUT_PREAMBLE:
                # RX_CUT_PREAMBLE=1: preamble and SFD suppressed, the first
                # byte seen by the PRU is DA.  Their flags travel with it.
                if self.l2_enabled:
                    self.pending_ev |= ev
                else:
                    self._emit(None, ev)
            else:
                self._emit(b, self.pending_ev | ev)
                self.pending_ev = 0
            return

        # data state
        self.count += 1
        max_frm = (self.config.rx_frms(self.pru) >> 16) & 0xFFFF
        if err:
            self.truncated = True
            self.discard = True
            self._publish("RX_ERR", K.EVENT_RX_ERR)
            self._emit(None, K.R31_RX_ERR | K.R31_RX_ERROR, where="next")
            return
        if self.count > max_frm + 1:
            self.truncated = True
            self.discard = True
            self._set_rx_err(K.RX_ERR_MAX_FRM)
            self._emit(None, K.R31_RX_MAX_FRM_CNT_ERR | K.R31_RX_ERROR, where="next")
            return
        self.frame_bytes.append(b)
        ev, self.pending_ev = self.pending_ev, 0
        self._emit(b, ev)

    def _eof(self) -> None:
        if self.killed:                 # terminated by RX_RESET: nothing more
            self._idle_frame_state()
            return
        ev = K.R31_RX_EOF
        min_frm = self.config.rx_frms(self.pru) & 0xFFFF
        if not self.truncated and (self.state == "pre" or self.count < min_frm + 1):
            ev |= K.R31_RX_MIN_FRM_CNT_ERR | K.R31_RX_ERROR
            self._set_rx_err(K.RX_ERR_MIN_FRM)
        data = bytes(self.frame_bytes)
        if not self.truncated and self.state == "data":
            good = (len(data) >= 4
                    and zlib.crc32(data[:-4]) & 0xFFFFFFFF
                    == int.from_bytes(data[-4:], "little"))
            if not good or (self.late_eof_clr and self.rule_late_eof_clr_sets_flag):
                ev |= K.R31_ERROR_CRC
                self._publish("RX_CRC", K.EVENT_RX_CRC)
            elif self.late_eof_clr:
                # ICSSG: the false error is the event alone, the frame is
                # received whole and its R31 flags are those of a good frame.
                self._publish("RX_CRC", K.EVENT_RX_CRC)
        self._publish("RX_EOF", K.EVENT_RX_EOF)
        if self.pending_ev:             # frame ended before any data byte
            ev |= self.pending_ev
        self._emit(None, ev, where="last")
        self._idle_frame_state()

    def _set_rx_err(self, bits: int) -> None:
        """MII_RT_RX_ERR0/1 status bit (write 1 to clear).  Reset and the *_CLR
        commands leave it alone (measured on an LP-AM243)."""
        self.config.set_rx_err(self.pru, bits & self.rx_err_settable)

    # -- L1 / L2 --------------------------------------------------------------
    def _emit(self, byte, ev: int, where: str = "last") -> None:
        """Hand a byte and/or event flags to the L1 FIFO / R31 flags."""
        if ev & (K.R31_RX_EOF | K.R31_RX_ERROR):
            ev |= K.R31_RX_EOF_ERROR
        if self.l2_enabled:
            if byte is not None and len(self.l1) >= K.L1_FIFO_BYTES:
                self._set_overflow()
                return
            self.l1.append((byte, ev, where))
            self._service_l2()
            return
        self.flags |= ev
        if byte is not None:
            if len(self.l1) >= K.L1_FIFO_BYTES:
                self._set_overflow()
            else:
                self.l1.append((byte, 0, where))

    def _set_overflow(self) -> None:
        if not self.overflow:
            self.overflow = True
            self._publish("RX_OVERFLOW", K.EVENT_RX_OVERFLOW)

    def _service_l2(self) -> None:
        while self.l1 and not self.blocked:
            byte, ev, where = self.l1.popleft()
            self.flags |= self._l2_r31_flags(ev)
            if byte is not None:
                self._l2_write(byte, ev)
                continue
            if where == "next":
                idx = (self.ptr // 2) % (2 * K.L2_STATUS_ENTRIES_PER_BANK)
            else:
                idx = ((self.ptr - 1) % K.L2_TOTAL_BYTES) // 2
            if not self.iet_mode:
                self.status[idx] |= self._status_bits(ev) | (
                    K.ST_STATUS_RDY if ev & K.R31_RX_EOF else 0)
            if ev & K.R31_RX_EOF and self.backpressure_applies():
                self.blocked = True     # backpressure until RX_L2_DONE

    def backpressure_applies(self) -> bool:
        """The single condition for RX L2 backpressure after RX_L2_EOF.

        True while ICSS_G_CFG bit 2 RX_L2_G_EN is 1 (and never on the older
        PRU-ICSS, which has no such bit).  At the reset value 0 there is no
        hold: a second frame is taken (MEASURED on an LP-AM243 and an LP-AM261 in
        MII loopback at 100 Mbit/s).  SPRUJB6B
        7.3.10.2.3.7 and SPRUIM2J 6.4.11.2.3.7 state the hold without this
        condition, and SPRUH73Q 4.4.6.2.3.1.2.2 says the oldest part has none.
        """
        return self.iet_mode

    def _l2_r31_flags(self, ev: int) -> int:
        """The part of the event flags *ev* that R31 shows for an RX L2 entry.

        ICSSG and ICSSM (rule_l2_r31_flags, MEASURED on an LP-AM243 and an
        LP-AM261): RX_SOF and RX_SFD
        are not shown; with RX_L2_G_EN at 0 neither are RX_ERROR,
        RX_MIN_FRM_CNT_ERR and ERROR_CRC (the status array carries them).  The
        flags nobody measured with RX L2 on (RX_ERR, RX_MAX_FRM_CNT_ERR,
        RX_MAX_PRE_CNT_ERR, ERROR_NIBBLE) are shown as before.  Other parts:
        all of them."""
        if not self.rule_l2_r31_flags:
            return ev
        hidden = K.R31_RX_SOF | K.R31_RX_SFD
        if not self.iet_mode:
            hidden |= K.R31_RX_ERROR | K.R31_RX_MIN_FRM_CNT_ERR | K.R31_ERROR_CRC
        return ev & ~hidden

    @staticmethod
    def _status_bits(ev: int) -> int:
        out = 0
        for r31_bit, st_bit in K.R31_TO_STATUS:
            if ev & r31_bit:
                out |= st_bit
        return out

    def _l2_write(self, byte: int, ev: int) -> None:
        p = self.ptr
        q = p ^ 1 if self.rxcfg & K.RXCFG_RX_BYTE_SWAP else p   # Table 6-145
        self.bank[q // K.L2_BANK_BYTES][q % K.L2_BANK_BYTES] = byte
        idx = p // 2
        if not self.iet_mode:
            if p % 2 == 0:
                self.status[idx] = 0
            self.status[idx] |= self._status_bits(ev)
        self.ptr = (p + 1) % K.L2_TOTAL_BYTES
        if self.ptr % 2 == 0 and not self.iet_mode:
            self.status[idx] |= K.ST_STATUS_RDY
            self.status[(idx + 1) % len(self.status)] = 0

    # -- R31 --------------------------------------------------------------------
    def get_r31_status(self) -> int:
        """R31 as the PRU reads it (Table 6-129)."""
        cfg = self.rxcfg
        vis = list(self.l1)[:2] if not self.l2_enabled else []
        value = self.flags
        b0 = vis[0][0] if len(vis) > 0 else 0
        b1 = vis[1][0] if len(vis) > 1 else 0
        if cfg & K.RXCFG_RX_BYTE_SWAP:           # Table 6-145
            b0, b1 = b1, b0
        value |= b0 | (b1 << 8)
        if not (cfg & K.RXCFG_RX_DATA_RDY_MODE_DIS) and len(vis) >= 1:
            value |= K.R31_DATA_RDY
        elif (cfg & K.RXCFG_RX_DATA_RDY_MODE_DIS and self.tx_eof_probe is not None
              and self.tx_eof_probe()):
            value |= K.R31_DATA_RDY     # TX_EOF: Table 6-129 bit 16 (mode DIS = 1)
        if len(vis) >= 1:
            value |= K.R31_BYTE_RDY
        if len(vis) >= 2:
            value |= K.R31_WORD_RDY
        return value & 0xFFFFFFFF

    def process_r31_command(self, value: int) -> None:
        """R31 write: Table 6-144 command bits (31:16)."""
        if self.tx_command is not None:
            self.tx_command(value)          # bits 31:24 belong to the TX path
        clr = 0
        if value & K.CMD_RX_SOF_CLR:
            clr |= K.R31_RX_SOF
        if value & K.CMD_RX_SFD_CLR:
            clr |= K.R31_RX_SFD
        if value & K.CMD_RX_EOF_CLR:
            clr |= K.R31_RX_EOF | K.R31_RX_EOF_ERROR
        if value & K.CMD_RX_ERROR_CLR:
            clr |= K.ERROR_CLR_CLEARS
        if value & K.CMD_RX_RESET:
            # RX_EOF_CLR in the same write clears RX_EOF with the reset
            # (rule_reset_keeps_rx_eof, measured on an LP-AM261 and an
            # LP-AM243); on ICSSG every *_CLR bit of the write counts.
            self.rx_reset(clear_eof=bool(value & K.CMD_RX_EOF_CLR), clr_mask=clr)
            return
        self._clear_flags(clr)
        if value & K.CMD_RX_EOF_CLR:
            if self._late_clear_marks():
                self.late_eof_clr = True
        n = 2 if value & K.CMD_RX_POP16 else (1 if value & K.CMD_RX_POP8 else 0)
        if n and not self.l2_enabled:   # pops serve the R31 data path only
            self.pending_pops.append((self.now_cycles + K.POP_LATENCY_CYCLES, n))

    def _late_clear_marks(self) -> bool:
        """Does an RX_EOF_CLR written now mark the frame in progress?

        ICSSM (LP-AM261): any time from the SOF.  ICSSG (LP-AM243): from the
        SFD on, L2 off only; in the preamble or with L2 on nothing was seen
        (L2 on: open)."""
        if not (self.rule_late_eof_clr_crc and self.seen_frame):
            return False
        if self.rule_late_eof_clr_needs_sfd and self.state != "data":
            return False
        if self.rule_late_eof_clr_l2_off_only and self.l2_enabled:
            return False
        return True

    def _clear_flags(self, mask: int) -> None:
        """Clear R31 flags named by a *_CLR command.  ICSSG: the flags that are
        set now read as cleared from the third cycle after the write, flags set
        later are not touched."""
        if not mask:
            return
        if self.rule_clear_bits_are_delayed:
            mask &= self.flags
            if mask:
                self.pending_clears.append(
                    (self.now_cycles + K.CLEAR_LATENCY_CYCLES_ICSSG, mask))
            return
        self._drop_flags(mask)

    def _drop_flags(self, mask: int) -> None:
        """Remove *mask* from the R31 flags.  RX_EOF_ERROR is "set when an RX_EOF
        or RX_ERROR event occurs" (Table 6-129): with RX_L2 on and RX_ERROR still
        set an RX_EOF_CLR does not take it (rule_eof_clr_keeps_eof_error; the L1
        path with a single RX_EOF_CLR on a runt is not measured and stays as it was)."""
        had = self.flags & K.R31_RX_EOF_ERROR
        self.flags &= ~mask
        if (self.rule_eof_clr_keeps_eof_error and self.l2_enabled and had
                and not (mask & K.R31_RX_ERROR) and self.flags & K.R31_RX_ERROR):
            self.flags |= K.R31_RX_EOF_ERROR

    def _reset_keep_mask(self) -> int:
        """R31 flags a reset-only write leaves set.

        ICSSM (LP-AM261), L2 off: RX_EOF, and RX_EOF_ERROR with it (assumed).
        ICSSG (LP-AM243), L2 off: RX_ERROR, RX_EOF, RX_SFD, RX_SOF,
        RX_EOF_ERROR and RX_MIN_FRM_CNT_ERR (every flag a runt frame sets and
        that the *_CLR bits cleared).  L2 on: the same mask; what R31 shows
        there is decided by rule_l2_r31_flags, and with RX_L2_G_EN at 1 the
        reset first does the RX_L2_DONE clears (rule_reset_does_l2_done), so
        RX_EOF and RX_MIN_FRM_CNT_ERR go and RX_ERROR and RX_EOF_ERROR stay
        (MEASURED, LP-AM243 and LP-AM261: the same R31 word).  With RX L2 on the
        mask is the same for ICSSM; with RX L2 off ICSSM keeps the smaller one.
        The other flags are cleared by the reset as before (not covered)."""
        eof = K.R31_RX_EOF | K.R31_RX_EOF_ERROR
        if self.device != "icssg" and not self.l2_enabled:
            return eof
        return (eof | K.R31_RX_ERROR | K.R31_RX_SFD | K.R31_RX_SOF
                | K.R31_RX_MIN_FRM_CNT_ERR)

    def rx_reset(self, clear_eof: bool = False, clr_mask: int = 0) -> None:
        """RX_RESET (Table 6-144 bit 18): flush FIFOs and status, R18 = 0.

        A frame in progress is terminated and its remaining bytes dropped; it
        still produces an EOF event (Table 6-144 action list).  The minimum
        frame error that list mentions for an early abort is not modelled.

        Measured (rule_reset_keeps_rx_eof): RX_RESET alone leaves RX_EOF set
        on an LP-AM261 and the flags of _reset_keep_mask on an LP-AM243.
        *clear_eof* (bit 22 in the same write) clears RX_EOF on ICSSM; on
        ICSSG the *_CLR bits of the write (*clr_mask*) clear what they name,
        delayed as in _clear_flags.  ASSUMPTIONS: on ICSSM the kept
        RX_EOF_ERROR and the clearing of the other flags are not measured; on
        both, a reset-only write in the middle of a frame is not measured.
        """
        in_frame = self.seen_frame
        keep = 0
        if self.rule_reset_does_l2_done and self.iet_mode:
            self.flags &= ~K.L2_DONE_CLEARS      # the RX_L2_DONE part of the reset
        if self.rule_reset_keeps_rx_eof:
            keep = self.flags & self._reset_keep_mask()
            if clear_eof and not self.rule_clear_bits_are_delayed:
                keep &= ~(K.R31_RX_EOF | K.R31_RX_EOF_ERROR)
        self.flags = keep
        if self.rule_clear_bits_are_delayed:
            self._clear_flags(clr_mask)
        self.l1.clear()
        self.pending_pops.clear()
        self.overflow = False
        for b in self.bank:
            b[:] = bytes(len(b))
        self.status[:] = bytes(len(self.status))
        self.meta[:] = bytes(len(self.meta))
        self.ptr = 0
        self.blocked = False
        if in_frame:
            self.discard = True
            self.killed = True
            self.pending_ev = 0
            self._publish("RX_EOF", K.EVENT_RX_EOF)

    def l2_done(self) -> None:
        """RX_L2_DONE (Table 6-137, ID 22 R11 bit 31).

        ICSSG and ICSSM (rule_l2_done_needs_g_en, MEASURED on an LP-AM243 and an
        LP-AM261 in MII loopback at 100 Mbit/s): with ICSS_G_CFG bit 2 at 0 it
        changes neither the L2 write pointer nor the R31 flags; with the bit at 1
        it clears the flags of L2_DONE_CLEARS, sets the write pointer to 0 and
        zeroes the meta data words R10:R13 (the data bytes stay), and releases
        the hold.  SPRUIM2J describes the flag clears without the condition and
        says nothing about the pointer.  The status array is not touched: with
        the bit at 1 it cannot be read, so no claim is made about it."""
        if self.older:                  # the command belongs to the backpressure
            raise RuntimeError(
                "RX_L2_DONE does not exist on the older PRU-ICSS: its RX L2 has "
                "no backpressure (SPRUH73Q 4.4.6.2.3.1.2.2)")
        self.l2_done_count += 1
        if not self.rule_l2_done_needs_g_en or self.iet_mode:
            self.flags &= ~K.L2_DONE_CLEARS
            self.meta[:] = bytes(len(self.meta))
            if self.rule_l2_done_needs_g_en:
                self.ptr = 0
        self.blocked = False            # nothing is held at bit 0; unmeasured 1 -> 0
        if self.l2_enabled:
            self._service_l2()

    # -- time ---------------------------------------------------------------------
    def advance_cycles(self, cycles: int) -> None:
        """Called after each executed instruction with the core cycle count."""
        self.now_cycles = cycles
        if self.pending_clears:
            due = [c for c in self.pending_clears if c[0] <= cycles]
            if due:
                self.pending_clears = [c for c in self.pending_clears if c[0] > cycles]
                for _, mask in due:
                    self._drop_flags(mask)
        if self.pending_pops:
            due = [p for p in self.pending_pops if p[0] <= cycles]
            if due:
                self.pending_pops = [p for p in self.pending_pops if p[0] > cycles]
                for _, n in due:
                    for _ in range(n):
                        if self.l1:
                            self.l1.popleft()
        # This runs after every instruction: no time conversion on an idle wire.
        port0, port1 = self.ports
        if port0.has_pending(self) or port1.has_pending(self):
            # Both ports: what passes on the unselected one is gone, so a later
            # RX_MUX_SEL change cannot replay it (on_port_event drops it here).
            now = self.time_ns()
            for port in self.ports:
                port.advance_to(now, self)
        if self.advance_hook is not None:
            self.advance_hook()

    def time_ns(self) -> Fraction:
        """This receiver's present, from its core's cycle count."""
        if self.cycle_time_ns is None:
            return Fraction(self.now_cycles) * 1000 / 200
        return Fraction(self.cycle_time_ns(self.now_cycles))

    # -- snapshots ------------------------------------------------------------------
    def snapshot(self) -> dict:
        import copy
        keys = ("flags", "l1", "overflow", "pending_pops", "pending_clears", "now_cycles", "bank",
                "status", "meta", "ptr", "blocked", "state", "seen_frame",
                "frame_port", "pre_bytes", "count", "frame_bytes", "truncated", "discard",
                "killed", "pending_ev", "pre_capture", "late_eof_clr",
                "frames_seen", "l2_done_count")
        snap = copy.deepcopy({k: getattr(self, k) for k in keys})
        # How far this path has read each port: the queued frames stay on the
        # wire, so rewinding the cursors delivers the same bytes again.
        snap["cursors"] = [port.cursor(self) for port in self.ports]
        if self.tx_snapshot is not None:
            snap["tx"] = self.tx_snapshot()
        return snap

    def restore(self, snap: dict) -> None:
        import copy
        snap = copy.deepcopy(snap)
        if self.tx_restore is not None:
            self.tx_restore(snap.pop("tx"))
        for port, index in zip(self.ports, snap.pop("cursors")):
            port.set_cursor(self, index)
        for k, v in snap.items():
            setattr(self, k, v)
