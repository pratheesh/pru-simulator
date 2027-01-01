"""RX L2 broadside accelerator, XFR IDs 20 (bank 0) and 21 (bank 1), and ID 22
(RX_L2_DONE, ICSSG).

SPRUIM2J Tables 6-131/6-132 (SPRUJB6 Table 7-93): R2:R9 data packed array,
R10:R13 status (mode 0) or IET meta data, R18[5:0] byte write pointer.
XFR reads are passive (6.4.11.2.3.7.4).  With RX_L2_EN=0 the banks are a
generic scratch pad addressed by register number (6.4.11.2.6.4).
"""

from __future__ import annotations

from mii_rt import constants as K
from xfr.accelerator import Accelerator

_IMAGE_BYTES = 32 * 4


class _RxL2Bank(Accelerator):
    DEVICE_ID = -1                      # subclasses bind 20 / 21
    BANK = 0

    def __init__(self, path) -> None:
        self.path = path
        self.scratch = bytearray(_IMAGE_BYTES)

    # -- image of the bank as the PRU registers see it (R0..R31) ------------
    def _image(self) -> bytes:
        p = self.path
        img = bytearray(_IMAGE_BYTES)
        if not p.l2_enabled:
            return bytes(self.scratch)
        img[K.L2_DATA_REG * 4:K.L2_DATA_REG * 4 + K.L2_BANK_BYTES] = p.bank[self.BANK]
        n = K.L2_STATUS_ENTRIES_PER_BANK
        base = K.L2_STATUS_REG * 4
        if p.iet_mode:
            img[base:base + 16] = p.meta
        else:
            img[base:base + n] = p.status[self.BANK * n:(self.BANK + 1) * n]
        img[K.L2_PTR_REG * 4] = p.ptr & 0x3F
        return bytes(img)

    def xin(self, start_reg: int, length: int, start_byte: int = 0) -> bytes:
        off = start_reg * 4 + start_byte
        img = self._image()
        out = img[off:off + length]
        return out + bytes(length - len(out))

    def xout(self, start_reg: int, data: bytes, start_byte: int = 0) -> None:
        if self.path.l2_enabled:
            return                      # the L2 is written by the receiver only
        off = start_reg * 4 + start_byte
        data = bytes(data)[:max(0, _IMAGE_BYTES - off)]
        self.scratch[off:off + len(data)] = data

    def xchg(self, start_reg: int, data: bytes, start_byte: int = 0) -> bytes:
        old = self.xin(start_reg, len(data), start_byte)
        self.xout(start_reg, data, start_byte)
        return old

    def reset(self) -> None:
        # Receiver state is cleared by RxPath.reset (via IOPort.reset); the
        # scratch pad is plain storage and survives a core reset.
        pass

    def snapshot(self) -> dict:
        return {"scratch": bytes(self.scratch),
                "path": self.path.snapshot() if self.BANK == 0 else None}

    def restore(self, snap: dict) -> None:
        self.scratch[:] = snap["scratch"]
        if snap.get("path") is not None:
            self.path.restore(snap["path"])


class RxL2Done(Accelerator):
    """XFR ID 22 on ICSSG: RX_L2_DONE is R11 bit 31 (SPRUIM2J Table 6-137).

    An XOUT whose data covers R11 with bit 31 set issues RX_L2_DONE to the
    receiver of this core (RxPath.l2_done; what it does depends on ICSS_G_CFG bit
    2, MEASURED on an LP-AM243).  The classifier flags of the table (R10, R11
    bits 16:8) are not modelled: XIN returns what was written, without bit 31
    (the bit is write-only, reset 0), as the generic transfer pad did before.
    """
    DEVICE_ID = K.RX_L2_DONE_ID
    DONE_REG = 11
    DONE_BIT = 31

    def __init__(self, path) -> None:
        self.path = path
        self.scratch = bytearray(_IMAGE_BYTES)

    def xout(self, start_reg: int, data: bytes, start_byte: int = 0) -> None:
        off = start_reg * 4 + start_byte
        data = bytes(data)[:max(0, _IMAGE_BYTES - off)]
        self.scratch[off:off + len(data)] = data
        done_byte = self.DONE_REG * 4 + self.DONE_BIT // 8
        hit = off <= done_byte < off + len(data)
        self.scratch[done_byte] &= ~(1 << (self.DONE_BIT % 8)) & 0xFF
        if hit and data[done_byte - off] & (1 << (self.DONE_BIT % 8)):
            self.path.l2_done()

    def xin(self, start_reg: int, length: int, start_byte: int = 0) -> bytes:
        off = start_reg * 4 + start_byte
        out = bytes(self.scratch[off:off + length])
        return out + bytes(length - len(out))

    def xchg(self, start_reg: int, data: bytes, start_byte: int = 0) -> bytes:
        old = self.xin(start_reg, len(data), start_byte)
        self.xout(start_reg, data, start_byte)
        return old

    def reset(self) -> None:
        self.scratch[:] = bytes(_IMAGE_BYTES)

    def snapshot(self) -> dict:
        return {"scratch": bytes(self.scratch)}

    def restore(self, snap: dict) -> None:
        self.scratch[:] = snap["scratch"]


class RxL2Bank0(_RxL2Bank):
    DEVICE_ID = K.RX_L2_BANK0_ID
    BANK = 0


class RxL2Bank1(_RxL2Bank):
    DEVICE_ID = K.RX_L2_BANK1_ID
    BANK = 1
