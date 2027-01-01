"""MII_RT receive path model (TI pru-simulator issue #125, RX half).

Models the receive half of the MII_G_RT (ICSSG, SPRUIM2J 6.4.11) / MII_RT
(ICSSM, SPRUJB6 7.3.10) block: a per-port frame injector, the 32-byte RX L1
FIFO behind the R31 RX interface, the two-bank RX L2 buffer behind XFR IDs
20/21, CRC32 and RX_ERR handling, and the RXCFG/RX_FRMS/RX_PCNT/RX_ERR/
RX_FIFO_LEVEL/ICSS_G_CFG registers the RX path reads or sets.  The TX half (TX
L2/L1 FIFOs, CRC insertion, direct RX-to-TX connection, port multiplexers, wire
capture) is in tx_path.py and tx_l2.py.  The hardware queue manager is not
modelled.
"""

from mii_rt.subsystem import MiiRt
from mii_rt.port import MiiPort, InjectedFrame
from mii_rt.rx_path import RxPath
from mii_rt.intc import NullIntc
from mii_rt.tx_path import MiiRtUnsupportedError, TxFrame, TxPath

__all__ = ["MiiRt", "MiiPort", "InjectedFrame", "RxPath", "NullIntc",
           "MiiRtUnsupportedError", "TxFrame", "TxPath"]
