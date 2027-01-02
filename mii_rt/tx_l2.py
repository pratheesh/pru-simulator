"""TX L2 FIFO broadside accelerator, XFR ID 40.

SPRUIM2J Tables 6-138 .. 6-140 (SPRUJB6 Tables 7-95 .. 7-97): R2..R17 data
(XOUT only, 1..64 bytes, LSB packed), R18 control (write only), R19 status
(TXL2ByteSentCount [11:0], TXL2Occ [22:16]).  Firmware convention:
XOUT delivers the bytes of
the frame, XIN of R19 returns the fill level in byte 2.
"""

from __future__ import annotations

from mii_rt import constants as K
from xfr.accelerator import Accelerator

_DATA_START = K.TX_L2_DATA_REG * 4                    # byte offset of R2.b0
_DATA_END = K.TX_L2_CTRL_REG * 4                      # byte offset of R18.b0
_STATUS_START = K.TX_L2_STATUS_REG * 4


class TxL2(Accelerator):
    DEVICE_ID = K.TX_L2_ID

    def __init__(self, mii, pru: int) -> None:
        self.mii = mii
        self.pru = pru

    def _tx(self):
        return self.mii.tx_for_pru(self.pru)

    def _now(self):
        return self.mii.now_ns(self.pru)

    def xout(self, start_reg: int, data: bytes, start_byte: int = 0) -> None:
        data = bytes(data)
        off = start_reg * 4 + start_byte
        tx = self._tx()
        if off < _DATA_START:
            self.mii.unsupported(f"XOUT to TX L2 (ID 40) starting at R{start_reg}: "
                                 "Table 6-138 starts the data at R2.b0; ignored")
            return
        if off < _DATA_END:
            n = min(len(data), _DATA_END - off)
            payload, data, off = data[:n], data[n:], off + n
            if tx is None:
                self.mii.unsupported("TX L2 push but no TX port selects this PRU "
                                     "(MII_RT_TXCFG0/1.TX_MUX_SEL); data dropped")
            elif not self.mii.config.g_cfg() & K.G_CFG_TX_L2_EN:
                tx.diagnostics.append("TX L2 push while ICSS_G_CFG.TX_L2_EN = 0; dropped")
                self.mii.unsupported("TX L2 (ID 40) push while ICSS_G_CFG.TX_L2_EN = 0 "
                                     "(Table 14-11357 bit 1); data dropped")
            else:
                tx.push_bytes(payload, self._now())
        if data and off < _STATUS_START and off >= _DATA_END:
            self._control(data[:4])

    def _control(self, ctrl: bytes) -> None:
        word = int.from_bytes(ctrl.ljust(4, b"\0")[:4], "little")
        if word & (K.TX_L2_CTRL_TAG_MODE | K.TX_L2_CTRL_VLAN_REMOVAL
                   | K.TX_L2_CTRL_EXP_FRAME | K.TX_L2_CTRL_EOF_MCRC_REQ):
            self.mii.unsupported(
                f"TX L2 control R18 = 0x{word:X}: TAG insertion, VLAN removal, EXP_FRAME and "
                "EOF_MCRC_REQ (Table 6-139, TX preemption/IET) are not modelled; ignored")

    def xin(self, start_reg: int, length: int, start_byte: int = 0) -> bytes:
        tx = self._tx()
        img = bytearray(32 * 4)
        if tx is not None:
            tx.advance_to(self._now())
            img[_STATUS_START:_STATUS_START + 4] = tx.status_word().to_bytes(4, "little")
        off = start_reg * 4 + start_byte
        out = bytes(img[off:off + length])
        return out + bytes(length - len(out))

    def xchg(self, start_reg: int, data: bytes, start_byte: int = 0) -> bytes:
        old = self.xin(start_reg, len(data), start_byte)
        self.xout(start_reg, data, start_byte)
        return old

    def reset(self) -> None:
        pass            # TX state is cleared by MiiRt when the core resets
