"""MII_RT_CFG and MII_G_RT_CFG_REGS_G register blocks.

Interpreted registers: RXCFG0/1, RX_FRMS0/1, RX_PCNT0/1, RX_ERR0/1,
RX_FIFO_LEVEL0/1, ICSS_G_CFG (RX) and TXCFG0/1, TX_CRC0/1, TX_IPG0/1,
TX_FIFO_LEVEL0/1 (TX).  Every other offset in the two windows is plain
read/write storage.  SPRUJB6 (ICSSM) has no register chapter of its own; the
AM62x TRM (SPRUIV7D 14.3.4.1.16) describes the same kind of ICSSM block, and
that chapter gives the offsets, fields, access types and resets used for ICSSM
here (INFERRED for AM261x / AM263x).  The registers follow each family's own
documented bits: RXCFG bits per profile, RX_ERR0/1 write 1 to clear,
RX_FIFO_LEVEL0/1 read-only (not on AM335x), and ICSS_G_CFG masked to its
documented fields (docs/mii_rt_rx_families.md).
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
    def __init__(self, name, base, size, regs, on_write=None, w1c=None, live=None,
                 on_change=None):
        super().__init__(name, base, size, 2, 1, 0)
        self._regs = regs
        self._live = live or {}         # offset -> callable giving a read-only word
        self._w1c = w1c or {}           # offset -> write-1-to-clear bits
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
        old = {off: self.word(off) for off in self._w1c
               if local < off + 4 and off < local + len(data)}
        self._data[local:local + len(data)] = data
        for off, was in old.items():
            # Write 1 to clear: only the bytes written take part, and a 1
            # clears the bit, a 0 leaves it.
            written = 0
            for i in range(4):
                if local <= off + i < local + len(data):
                    written |= 0xFF << (8 * i)
            stored = self.word(off)
            struct.pack_into("<I", self._data, off,
                             was & ~(stored & written & self._w1c[off]))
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

    def read(self, addr, length):
        for off, source in self._live.items():
            struct.pack_into("<I", self._data, off, source() & 0xFFFFFFFF)
        return super().read(addr, length)

    def word(self, off: int) -> int:
        return struct.unpack_from("<I", self._data, off)[0]

    def poke(self, off: int, value: int) -> None:
        """Model-side update of a read-only register (bypasses the mask)."""
        struct.pack_into("<I", self._data, off, value & 0xFFFFFFFF)

    def or_word(self, off: int, bits: int) -> None:
        """Set status bits from the receiver (not a bus write)."""
        struct.pack_into("<I", self._data, off, self.word(off) | bits)

    def set_word(self, off: int, value: int) -> None:
        self.write(self.base_addr + off, struct.pack("<I", value & 0xFFFFFFFF))


class MiiRtConfig:
    """The two register windows plus typed accessors for the RX path."""

    def __init__(self, device: str, rx_profile: str = K.RX_PROFILE_DEFAULT,
                 rx_fifo_level=None, on_change=None,
                 tx_profile: str = K.TX_PROFILE_DEFAULT) -> None:
        g_reset = K.G_CFG_RESET_ICSSG if device == "icssg" else K.G_CFG_RESET
        g_mask = K.G_CFG_MASK_ICSSG if device == "icssg" else K.G_CFG_MASK_ICSSM
        regs = dict(_CFG_REGS)
        # RXCFG1 resets with RX_MUX_SEL = 1 on every family (see constants).
        regs[K.RXCFG_OFFSET[1]] = (K.RXCFG_MASK, K.RXCFG1_RESET)
        w1c = {}
        live = {}
        older = rx_profile != K.RX_PROFILE_DEFAULT
        if older:
            # Older PRU-ICSS: four RXCFG bits are reserved (SPRUH73Q Table
            # 4-249) and the ICSS_G_CFG window does not exist.
            for off in K.RXCFG_OFFSET:
                regs[off] = (K.RXCFG_MASK_OLDER, regs[off][1])
        # MII_RT_RX_ERR0/1, every family: four status bits, write 1 to clear
        # (SPRUIM2J Table 14-11337 and the SPRUIV7D ICSSM register say R/W1C;
        # SPRUH73Q says R but the TI firmware and ICSSG say write 1 clears:
        # docs/mii_rt_rx_families.md open item 2).  Bits 3 and 2 measured on an
        # LP-AM243.
        for off in K.RX_ERR_OFFSET:
            regs[off] = (K.RX_ERR_MASK, 0)
            w1c[off] = K.RX_ERR_MASK
        if rx_profile != K.RX_PROFILE_AM335X and rx_fifo_level is not None:
            # MII_RT_RX_FIFO_LEVEL0/1, read-only: SPRUHL7I 30.5.7.17/18 (AM437x),
            # SPRUIM2J Tables 14-11343/11346 (AM64x/AM243x), SPRUIV7D (ICSSM,
            # INFERRED for AM261x / AM263x).  AM335x has none (SPRUH73Q 4-248).
            for pru, off in enumerate(K.RX_FIFO_LEVEL_OFFSET):
                regs[off] = (0, 0)
                live[off] = (lambda _p=pru: rx_fifo_level(_p))
        if tx_profile == K.TX_PROFILE_AM335X:
            # Older part: three TXCFG bits are reserved (SPRUH73Q Table 4-251).
            for off in K.TXCFG_OFFSET:
                regs[off] = (K.TXCFG_MASK_AM335X, regs[off][1])
        self.device = device
        self.rx_profile = rx_profile
        self.cfg = _Block("MII_RT_CFG", K.MII_RT_CFG_BASE, K.MII_RT_CFG_SIZE, regs,
                          w1c=w1c, live=live, on_change=on_change)
        self.gcfg = _Block("MII_G_RT_CFG", K.MII_G_CFG_BASE, K.MII_G_CFG_SIZE,
                           {K.ICSS_G_CFG_OFFSET: (g_mask, g_reset)})

    def regions(self):
        if self.rx_profile != K.RX_PROFILE_DEFAULT:
            return (self.cfg,)          # no MII_G_RT window on the older parts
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

    def rx_err(self, pru: int) -> int:
        return self.cfg.word(K.RX_ERR_OFFSET[pru])

    def set_rx_err(self, pru: int, bits: int) -> None:
        """Receiver side: set error bits (every family)."""
        self.cfg.or_word(K.RX_ERR_OFFSET[pru], bits & K.RX_ERR_MASK)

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
