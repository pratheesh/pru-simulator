"""One MII receive port: a frame injector on the simulator's time base.

A port owns a timeline of byte arrivals built by ``inject_frame``.  Each RX
path reads that timeline in time order up to its own core's time and keeps the
bytes only while its RX_MUX_SEL selects the port (SPRUIM2J 6.4.11.2.6.3.1,
receive multiplexer).  Time is kept in nanoseconds as exact Fractions; the
cores' cycle counters are converted by the caller.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass, field
from fractions import Fraction

from mii_rt.constants import MIN_IFG_BYTES, SYNC_DELAY_NS

# Nanoseconds per received byte.  MII at 100 Mbit/s moves a 4-bit nibble every
# 40 ns (two per byte); RGMII at 1 Gbit/s moves a byte per 8 ns; 10 Mbit/s MII
# is ten times slower than 100.
BYTE_NS = {10: Fraction(800), 100: Fraction(80), 1000: Fraction(8)}

SFD = 0xD5
PREAMBLE_BYTE = 0x55
DEFAULT_PREAMBLE_BYTES = 7


def fcs_of(data: bytes) -> bytes:
    """IEEE 802.3 FCS of *data*, as transmitted (least significant byte first)."""
    return (zlib.crc32(data) & 0xFFFFFFFF).to_bytes(4, "little")


@dataclass
class InjectedFrame:
    """What the injector put on the wire, for tests to compare against."""
    port: int
    start_ns: Fraction            # rx_dv rises (SOF)
    end_ns: Fraction              # rx_dv falls (EOF)
    wire: bytes                   # preamble + SFD + data + FCS as sent
    data: bytes                   # bytes after the SFD, FCS included
    fcs_good: bool
    rx_err_at: int | None
    rx_err_nibbles: int
    speed: int

    @property
    def payload_without_fcs(self) -> bytes:
        return self.data[:-4]


@dataclass
class _Event:
    time_ns: Fraction
    kind: str                     # "sof" | "byte" | "eof"
    value: int = 0
    err: bool = False
    frame: InjectedFrame | None = None


class MiiPort:
    """Receive side of one MII port (port 0 or 1)."""

    def __init__(self, index: int, *, speed: int = 100) -> None:
        self.index = index
        self.speed = speed
        self.sinks: list = []
        self.clock = None                  # () -> ns, set by an owner with one
        self.injected: list[InjectedFrame] = []
        self._events: list[_Event] = []
        self._cursors: dict = {}           # sink -> events already delivered to it
        self._busy_until = Fraction(0)     # end of the last scheduled frame

    # -- configuration ------------------------------------------------------
    def set_speed(self, mbps: int) -> None:
        """Link speed for frames injected from now on: 10, 100 or 1000 Mbit/s."""
        if mbps not in BYTE_NS:
            raise ValueError(f"unsupported link speed {mbps}; use 10, 100 or 1000")
        self.speed = mbps

    @property
    def now_ns(self) -> Fraction:
        """The present, for scheduling injections; computed only when asked.

        The furthest time any sink has reached, or the owner's ``clock`` if
        that is later: a core with no receiver (an RTU) can be ahead of both.
        """
        now = max((s.time_ns() for s in self.sinks), default=Fraction(0))
        return now if self.clock is None else max(now, self.clock())

    @property
    def byte_ns(self) -> Fraction:
        return BYTE_NS[self.speed]

    # -- injection ----------------------------------------------------------
    def inject_frame(self, data: bytes, *, fcs: str = "good",
                     preamble: int | bytes | None = None,
                     data_has_preamble: bool = False,
                     rx_err_at: int | None = None, rx_err_nibbles: int = 1,
                     ifg_bytes: int = MIN_IFG_BYTES,
                     start_ns: int | Fraction | None = None) -> InjectedFrame:
        """Queue one frame on the wire behind anything already queued.

        *data* is DA..payload.  ``fcs`` selects what follows it: ``"good"``
        appends the correct FCS, ``"bad"`` appends the correct FCS with its low
        bit flipped, ``"included"`` sends *data* as given (its last four bytes
        are the FCS).  The preamble is seven 0x55 bytes plus the 0xD5 SFD
        unless ``preamble`` gives a different count (int) or the raw bytes
        including the SFD; with ``data_has_preamble`` *data* already starts
        with preamble and SFD (the first 0xD5 ends it).

        ``rx_err_at`` asserts RX_ERR from that byte offset after the SFD
        (0 = first DA byte) for ``rx_err_nibbles`` nibbles.  ``ifg_bytes`` is
        the idle time after the previous frame in byte times (minimum 12);
        ``start_ns`` delays the start to an absolute time if later.
        """
        data = bytes(data)
        if data_has_preamble:
            sfd_at = data.find(bytes([SFD]))
            if sfd_at < 0:
                raise ValueError("data_has_preamble but no 0xD5 SFD found")
            pre, body = data[:sfd_at + 1], data[sfd_at + 1:]
        else:
            body = data
            if preamble is None:
                pre = bytes([PREAMBLE_BYTE]) * DEFAULT_PREAMBLE_BYTES + bytes([SFD])
            elif isinstance(preamble, int):
                pre = bytes([PREAMBLE_BYTE]) * preamble + bytes([SFD])
            else:
                pre = bytes(preamble)
        if fcs == "good":
            body = body + fcs_of(body)
        elif fcs == "bad":
            good = bytearray(fcs_of(body))
            good[0] ^= 0x01
            body = body + bytes(good)
        elif fcs != "included":
            raise ValueError("fcs must be 'good', 'bad' or 'included'")
        if ifg_bytes < MIN_IFG_BYTES:
            raise ValueError(f"inter-frame gap below the {MIN_IFG_BYTES}-byte minimum")
        if rx_err_nibbles < 1:
            raise ValueError("rx_err_nibbles must be at least 1")
        if rx_err_at is not None and not 0 <= rx_err_at < len(body):
            raise ValueError("rx_err_at lies outside the frame")

        byte_ns = self.byte_ns
        start = max(self._busy_until + ifg_bytes * byte_ns if self.injected
                    else Fraction(0), self.now_ns)
        if start_ns is not None:
            start = max(start, Fraction(start_ns))
        wire = pre + body
        end = start + len(wire) * byte_ns
        fcs_good = (len(body) >= 4
                    and zlib.crc32(body[:-4]) & 0xFFFFFFFF
                    == int.from_bytes(body[-4:], "little"))
        frame = InjectedFrame(self.index, start, end, wire, body, fcs_good,
                              rx_err_at, rx_err_nibbles, self.speed)
        self._events.append(_Event(start, "sof", frame=frame))
        err_first = len(pre) + rx_err_at if rx_err_at is not None else None
        err_last_byte = (err_first + (rx_err_nibbles + 1) // 2 - 1
                         if err_first is not None else None)
        for i, b in enumerate(wire):
            err = (err_first is not None and err_first <= i <= err_last_byte)
            self._events.append(_Event(start + (i + 1) * byte_ns, "byte", b, err))
        self._events.append(_Event(end, "eof", frame=frame))
        self._busy_until = end
        self.injected.append(frame)
        return frame

    # -- time ---------------------------------------------------------------
    def advance_to(self, now_ns: Fraction, sink) -> None:
        """Deliver to *sink* every event whose time (plus the 120 ns R31 sync
        delay) *sink* has reached at its time *now_ns*.  Other sinks are not
        touched: their cores may be behind."""
        limit = now_ns - SYNC_DELAY_NS
        events = self._events
        i = self._cursors.get(sink, 0)
        while i < len(events) and events[i].time_ns <= limit:
            ev = events[i]
            i += 1
            self._cursors[sink] = i
            sink.on_port_event(self, ev)

    def cursor(self, sink) -> int:
        """How many events *sink* has consumed (for step-back snapshots)."""
        return self._cursors.get(sink, 0)

    def set_cursor(self, sink, index: int) -> None:
        self._cursors[sink] = index

    def has_pending(self, sink) -> bool:
        """True when some queued event has not reached *sink* yet."""
        return self._cursors.get(sink, 0) < len(self._events)

    def skip_to(self, now_ns: Fraction, sink) -> None:
        """Let *sink* miss everything that had reached it by *now_ns*."""
        limit = now_ns - SYNC_DELAY_NS
        events = self._events
        i = self._cursors.get(sink, 0)
        while i < len(events) and events[i].time_ns <= limit:
            i += 1
        self._cursors[sink] = i

    def pending_sof_ns(self, now_ns: Fraction, sink):
        """Start time of the latest frame whose RX_DV has risen by *now_ns* but
        whose events have not yet reached *sink* (120 ns sync delay), or None."""
        found = None
        i = self._cursors.get(sink, 0)
        events = self._events
        while i < len(events) and events[i].time_ns <= now_ns:
            if events[i].kind == "sof":
                found = events[i].time_ns
            i += 1
        return found

    def rewind(self) -> None:
        """Forget queued frames and return to time zero (hardware reset)."""
        self._events.clear()
        self._cursors.clear()
        self.injected.clear()
        self._busy_until = Fraction(0)

    @property
    def idle(self) -> bool:
        """True when the wire has gone quiet: the receiver furthest along has
        been given every queued event.

        A receiver whose core is behind, or is not being run at all, does not
        hold this False; it still gets those events on its own time (see
        ``has_pending``).  A port with no sinks is idle.
        """
        return not self.sinks or any(not self.has_pending(s) for s in self.sinks)
