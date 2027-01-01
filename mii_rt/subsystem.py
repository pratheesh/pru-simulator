"""MiiRt: ports, registers and RX paths for one ICSS instance."""

from __future__ import annotations

import logging
from fractions import Fraction

from mii_rt import constants as K
from mii_rt.intc import NullIntc
from mii_rt.l2 import RxL2Bank0, RxL2Bank1, RxL2Done
from mii_rt.port import MiiPort
from mii_rt.registers import MiiRtConfig
from mii_rt.rx_path import RxPath
from mii_rt.tx_l2 import TxL2
from mii_rt.tx_path import TxPath

logger = logging.getLogger(__name__)


class MiiRt:
    """MII_RT: two ports, two RX paths (PRU0 / PRU1), two TX paths (TX0 / TX1)."""

    def __init__(self, target_family: str = "icssg", intc=None,
                 rx_profile: str = K.RX_PROFILE_DEFAULT,
                 tx_profile: str = K.TX_PROFILE_DEFAULT) -> None:
        if target_family not in ("icssg", "icssm"):
            raise ValueError("target_family must be 'icssg' or 'icssm'")
        if rx_profile not in K.RX_PROFILES:
            raise ValueError(f"rx_profile must be one of {K.RX_PROFILES}")
        if tx_profile not in K.TX_PROFILES:
            raise ValueError(f"tx_profile must be one of {K.TX_PROFILES}")
        self.family = target_family
        self.rx_profile = rx_profile
        self.tx_profile = tx_profile
        self.intc = intc if intc is not None else NullIntc()
        self.core_clock_mhz = 200.0
        self.cores: list = []
        self.diagnostics: list[str] = []
        self.tx_sinks: list = []          # callables(TxFrame) run when a frame ends
        self.config = MiiRtConfig(target_family, rx_profile,
                                  rx_fifo_level=lambda pru: len(self.rx[pru].l1),
                                  on_change=self._cfg_changed,
                                  tx_profile=tx_profile)
        self.ports = (MiiPort(0), MiiPort(1))
        self.rx = (RxPath(0, self.config, self.ports, self.intc, device=target_family,
                          profile=rx_profile),
                   RxPath(1, self.config, self.ports, self.intc, device=target_family,
                          profile=rx_profile))
        for path in self.rx:
            for port in self.ports:
                port.sinks.append(path)
        self.tx = (TxPath(0, self), TxPath(1, self))
        # TX paths read the ports through their own cursors but are not sinks:
        # they are no receivers, so they do not move ``port.now_ns`` or ``idle``.
        for tx in self.tx:
            tx.reset()

    def set_intc(self, intc) -> None:
        self.intc = intc
        for path in self.rx:
            path.intc = intc
        for tx in self.tx:
            tx.intc = intc

    def port(self, index: int) -> MiiPort:
        return self.ports[index]

    def set_link_speed(self, port: int, mbps: int) -> None:
        if mbps == 1000 and self.family != "icssg":
            raise ValueError("1 Gbit/s needs RGMII, which ICSSM does not have")
        if mbps == 1000 and self.rx_profile != K.RX_PROFILE_DEFAULT:
            raise ValueError("the older PRU-ICSS has MII only (10/100 Mbit/s)")
        self.ports[port].set_speed(mbps)

    def attach(self, core, pru: int, clock_mhz=None) -> RxPath:
        """Wire PRU *pru*'s R31 and XFR IDs 20/21 on *core* to its RX path."""
        path = self.rx[pru]
        self.cores.append(core)
        self.core_clock_mhz = core.clock_mhz
        core.io_port.mii_rx = path
        core.io_port.mii_tx_r30 = lambda value, wstrb, _p=pru: self._r30_write(_p, value, wstrb)
        path.tx_command = lambda value, _p=pru: self._tx_command(_p, value)
        path.tx_eof_probe = lambda _p=pru: self._tx_eof(_p)
        path.advance_hook = lambda _p=pru: self._advance_tx(_p)
        path.tx_snapshot = lambda _p=pru: self._tx_snapshot(_p)
        path.tx_restore = self._tx_restore
        path.reset_hook = lambda _p=pru: self._reset_pru(_p)
        core.accelerators[K.TX_L2_ID] = TxL2(self, pru)
        core.accelerators[K.RX_L2_BANK0_ID] = RxL2Bank0(path)
        core.accelerators[K.RX_L2_BANK1_ID] = RxL2Bank1(path)
        if (self.rx_profile == K.RX_PROFILE_DEFAULT
                and K.RX_L2_DONE_ID in core.capabilities.broadside_ids):
            core.accelerators[K.RX_L2_DONE_ID] = RxL2Done(path)   # RX_L2_DONE
        path.cycle_time_ns = lambda cycles, _c=core: Fraction(cycles) * 1000 / Fraction(_c.clock_mhz)
        return path

    def regions(self):
        return self.config.regions()

    def reset_ports(self) -> None:
        for port in self.ports:
            port.rewind()


    # -- TX wiring -------------------------------------------------------
    def tx_for_pru(self, pru: int):
        """The TX port that PRU *pru* feeds (TXCFGn.TX_MUX_SEL == pru), skipping
        ports in direct-connection mode; None when no port selects it."""
        for tx in self.tx:
            if tx.source_pru == pru and not tx.auto_sequence:
                return tx
        return None

    def now_ns(self, pru: int) -> Fraction:
        return self.rx[pru].time_ns()

    def unsupported(self, text: str) -> None:
        """Record a feature the model does not reproduce; raise when any core
        runs with strict_unsupported_xfr (same switch as unsupported XFR IDs)."""
        first = text not in self.diagnostics
        self.diagnostics.append(text)
        if any(getattr(c, "strict_unsupported_xfr", False) for c in self.cores):
            from mii_rt.tx_path import MiiRtUnsupportedError
            raise MiiRtUnsupportedError(text)
        if first:
            logger.warning("MII_RT: %s", text)

    def _r30_write(self, pru: int, value: int, wstrb: int) -> None:
        if not self.rx[pru].enabled:
            return                      # R30 is plain GPIO unless GPCFG selects MII
        tx = self.tx_for_pru(pru)
        if tx is not None:
            tx.push_r30_write(value, wstrb, self.now_ns(pru))

    def _tx_command(self, pru: int, value: int) -> None:
        if not value & K.TX_CMD_MASK:
            return
        now = self.now_ns(pru)
        tx = self.tx_for_pru(pru)
        if tx is None:
            # Direct-connection ports ignore every R31 command except TX_RESET.
            for t in self.tx:
                if t.source_pru == pru and value & K.CMD_TX_RESET:
                    t.tx_reset(now)
            if value & ~K.CMD_TX_RESET & K.TX_CMD_MASK and not any(
                    t.source_pru == pru for t in self.tx):
                self.unsupported(f"PRU{pru} wrote a TX command (R31 0x{value:08X}) but no "
                                 "TX port selects it (TXCFG.TX_MUX_SEL); ignored")
            return
        r30 = self._core_r30(pru)
        rx_r31 = self.rx[pru].get_r31_status() & 0xFFFF
        tx.command(value, r30, now, rx_r31)

    def _core_of(self, pru: int):
        for core in self.cores:
            if core.io_port.mii_rx is self.rx[pru]:
                return core
        return None

    def _core_r30(self, pru: int) -> int:
        core = self._core_of(pru)
        return 0 if core is None else core.registers.read_full(30)

    def _stopped(self, pru: int) -> bool:
        core = self._core_of(pru)
        return core is None or core.halted or core.pc >= len(core.instructions)

    def _tx_eof(self, pru: int) -> bool:
        return any(t.tx_eof_flag for t in self.tx if t.source_pru == pru)

    def _advance_tx(self, pru: int) -> None:
        """PRU *pru* moved: run the TX wires it feeds up to its own time.  The
        wire of a stopped PRU follows the running one, so its queued bytes
        still leave."""
        for tx in self.tx:
            source = tx.source_pru
            if (source == pru or self._stopped(source)) and tx.active():
                tx.advance_to(self.now_ns(pru))

    def _tx_snapshot(self, pru: int) -> dict:
        return {tx.n: tx.snapshot() for tx in self.tx if tx.source_pru == pru}

    def _tx_restore(self, snaps: dict) -> None:
        for n, snap in snaps.items():
            self.tx[n].restore(snap)

    def _reset_pru(self, pru: int) -> None:
        for tx in self.tx:
            if tx.source_pru == pru:
                tx.reset()

    def _cfg_changed(self, off: int, old: int, new: int) -> None:
        tx_list = getattr(self, "tx", None)
        if tx_list is None:
            return
        for n, reg in enumerate(K.TXCFG_OFFSET):
            if off == reg:
                tx = tx_list[n]
                # An idle TX path is not advanced, so ask its PRU for the time.
                tx.on_config_change(old, new, max(tx.now_ns, self.now_ns(tx.source_pru)))
