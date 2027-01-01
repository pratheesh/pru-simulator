"""MII_RT_CFG and MII_G_RT_CFG_REGS_G register blocks.

Interpreted registers: RXCFG0/1, RX_FRMS0/1, RX_PCNT0/1, ICSS_G_CFG (RX) and
TXCFG0/1, TX_CRC0/1, TX_IPG0/1, TX_FIFO_LEVEL0/1 (TX).  Every other offset in
the two windows is plain read/write storage.  SPRUJB6 (ICSSM) has no register
chapter in the reference text, so the ICSSG layout is used for both families.
That layout is unverified for ICSS_G_CFG on ICSSM (see
docs/device_capabilities.md).
"""

from __future__ import annotations

import struct

from mem.regions import MemoryRegion
from mii_rt import constants as K

# (offset, writable mask, reset) for the interpreted registers.
_CFG_REGS = {
    K.RXCFG_OFFSET[0]: (K.RXCFG_MASK, K.RXCFG_RESET),
    K.RXCFG_OFFSET[1]: (K.RXCFG_MASK, K.RXCFG_RESET),
    K.RX_FRMS_OFFSET[0]: (0xFFFFFFFF, K.RX_FRMS_RESET),
    K.RX_FRMS_OFFSET[1]: (0xFFFFFFFF, K.RX_FRMS_RESET),
    K.RX_PCNT_OFFSET[0]: (K.RX_PCNT_MASK, K.RX_PCNT_RESET),
    K.RX_PCNT_OFFSET[1]: (K.RX_PCNT_MASK, K.RX_PCNT_RESET),
    # TX half.  TX_CRCn and TX_FIFO_LEVELn are read-only (mask 0):
    # the model updates them through _Block.poke.
    K.TXCFG_OFFSET[0]: (K.TXCFG_MASK, K.TXCFG_RESET[0]),
    K.TXCFG_OFFSET[1]: (K.TXCFG_MASK, K.TXCFG_RESET[1]),
    K.TX_CRC_OFFSET[0]: (0, 0),
    K.TX_CRC_OFFSET[1]: (0, 0),
    K.TX_IPG_OFFSET[0]: (K.TX_IPG_MASK, K.TX_IPG_RESET),
    K.TX_IPG_OFFSET[1]: (K.TX_IPG_MASK, K.TX_IPG_RESET),
    K.TX_FIFO_LEVEL_OFFSET[0]: (0, 0),
    K.TX_FIFO_LEVEL_OFFSET[1]: (0, 0),
}


class _Block(MemoryRegion):
    def __init__(self, name, base, size, regs, on_write=None, on_change=None):
        super().__init__(name, base, size, 2, 1, 0)
        self._regs = regs
        self.on_write = on_write
        self.on_change = on_change      # (offset, old, new) for interpreted regs
        for off, (_, reset) in regs.items():
            struct.pack_into("<I", self._data, off, reset)

    def write(self, addr, data):
        data = bytes(data)
        self._check_bounds(addr, len(data))
        local = addr - self.base_addr
        before = {off: struct.unpack_from("<I", self._data, off)[0]
                  for off in self._regs
                  if local < off + 4 and off < local + len(data)}
        self._data[local:local + len(data)] = data
        for off, (mask, _) in self._regs.items():
            if local < off + 4 and off < local + len(data):
                word, = struct.unpack_from("<I", self._data, off)
                struct.pack_into("<I", self._data, off, word & mask)
        if self.on_change is not None:
            for off, old in before.items():
                new, = struct.unpack_from("<I", self._data, off)
                if new != old:
                    self.on_change(off, old, new)
        if self.on_write is not None:
            self.on_write(local, len(data))

    def word(self, off: int) -> int:
        return struct.unpack_from("<I", self._data, off)[0]

    def poke(self, off: int, value: int) -> None:
        """Model-side update of a read-only register (bypasses the mask)."""
        struct.pack_into("<I", self._data, off, value & 0xFFFFFFFF)

    def set_word(self, off: int, value: int) -> None:
        self.write(self.base_addr + off, struct.pack("<I", value & 0xFFFFFFFF))


class MiiRtConfig:
    """The two register windows plus typed accessors for the RX path."""

    def __init__(self, device: str, on_change=None, tx_profile: str = K.TX_PROFILE_DEFAULT) -> None:
        g_reset = K.G_CFG_RESET_ICSSG if device == "icssg" else K.G_CFG_RESET
        regs = dict(_CFG_REGS)
        if tx_profile == K.TX_PROFILE_AM335X:
            # Older part: three TXCFG bits are reserved (SPRUH73Q Table 4-251).
            for off in K.TXCFG_OFFSET:
                regs[off] = (K.TXCFG_MASK_AM335X, regs[off][1])
        self.cfg = _Block("MII_RT_CFG", K.MII_RT_CFG_BASE, K.MII_RT_CFG_SIZE, regs,
                         on_change=on_change)
        self.gcfg = _Block("MII_G_RT_CFG", K.MII_G_CFG_BASE, K.MII_G_CFG_SIZE,
                           {K.ICSS_G_CFG_OFFSET: (0xFFFFFFFF, g_reset)})

    def regions(self):
        return (self.cfg, self.gcfg)

    def rxcfg(self, pru: int) -> int:
        return self.cfg.word(K.RXCFG_OFFSET[pru])

    def rx_frms(self, pru: int) -> int:
        return self.cfg.word(K.RX_FRMS_OFFSET[pru])

    def rx_pcnt(self, pru: int) -> int:
        return self.cfg.word(K.RX_PCNT_OFFSET[pru])

    def txcfg(self, port: int) -> int:
        return self.cfg.word(K.TXCFG_OFFSET[port])

    def tx_ipg(self, port: int) -> int:
        return self.cfg.word(K.TX_IPG_OFFSET[port])

    def set_txcfg(self, port: int, value: int) -> None:
        self.cfg.set_word(K.TXCFG_OFFSET[port], value)

    def set_tx_ipg(self, port: int, value: int) -> None:
        self.cfg.set_word(K.TX_IPG_OFFSET[port], value)

    def g_cfg(self) -> int:
        return self.gcfg.word(K.ICSS_G_CFG_OFFSET)

    # test / host helpers
    def set_rxcfg(self, pru: int, value: int) -> None:
        self.cfg.set_word(K.RXCFG_OFFSET[pru], value)

    def set_rx_frms(self, pru: int, *, max_frm: int | None = None,
                    min_frm: int | None = None) -> None:
        word = self.rx_frms(pru)
        if max_frm is not None:
            word = (word & 0xFFFF) | (max_frm << 16)
        if min_frm is not None:
            word = (word & 0xFFFF0000) | min_frm
        self.cfg.set_word(K.RX_FRMS_OFFSET[pru], word)

    def set_rx_pcnt(self, pru: int, *, max_pcnt: int | None = None,
                    min_pcnt: int | None = None) -> None:
        word = self.rx_pcnt(pru)
        if max_pcnt is not None:
            word = (word & ~0x1F0) | (max_pcnt << 4)
        if min_pcnt is not None:
            word = (word & ~0xF) | min_pcnt
        self.cfg.set_word(K.RX_PCNT_OFFSET[pru], word)

    def set_g_cfg(self, value: int) -> None:
        self.gcfg.set_word(K.ICSS_G_CFG_OFFSET, value)
