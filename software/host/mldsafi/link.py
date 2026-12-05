"""The UART link to firmware v3: framing, CRC, text lines between frames, request/response with timeouts.

Frame (both directions): SOF 0x7E | cmd u8 | len u16 LE | payload | crc16 u16 LE, CRC-16/CCITT-FALSE over cmd|len|payload
(firmware proto.h). The firmware prints plain text only at boot (no '~' = 0x7E in it); bytes outside frames are collected
into text lines, which `boot` parsing in board.py reads.

A frame can be garbled when the host stops the fabric clock while the firmware transmits (a frozen 16550 holds the line).
The link never guesses: a CRC error or a timeout is reported, and the caller re-asks (GET_REPORT).
"""
from __future__ import annotations

import collections
import time
from typing import Callable, Optional

SOF = 0x7E
MAX_PAYLOAD = 3840
RSP_CODES = {0x81, 0x82, 0x85, 0x86, 0x88, 0x89, 0x90, 0x91, 0x92, 0xEE}
RSP_NAK = 0xEE

NAK_REASONS = {1: "bad_crc", 2: "bad_len", 3: "unknown_cmd", 4: "not_ready", 5: "bad_arg", 6: "busy"}


class LinkError(Exception):
    """The board did not answer as the protocol says (timeout, unexpected frame, CRC)."""


class LinkTimeout(LinkError):
    pass


class Nak(LinkError):
    def __init__(self, reason: int, cmd: int):
        self.reason, self.cmd = reason, cmd
        super().__init__(f"NAK {NAK_REASONS.get(reason, reason)} for command 0x{cmd:02x}")


def crc16_ccitt(data: bytes, crc: int = 0xFFFF) -> int:
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def encode(cmd: int, payload: bytes = b"") -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payload {len(payload)} > {MAX_PAYLOAD}")
    body = bytes([cmd, len(payload) & 0xFF, len(payload) >> 8]) + payload
    c = crc16_ccitt(body)
    return bytes([SOF]) + body + bytes([c & 0xFF, c >> 8])


class FrameParser:
    """Incremental parser: feed bytes, get frames and text lines."""

    def __init__(self, on_line: Optional[Callable[[str], None]] = None):
        self.buf = bytearray()
        self.text = bytearray()
        self.lines: collections.deque[str] = collections.deque(maxlen=200)
        self.on_line = on_line
        self.crc_errors = 0
        self.n_lines = 0  # lines ever received (self.lines keeps the last 200)

    def _text(self, data: bytes) -> None:
        for b in data:
            if b == 0x0A:
                line = self.text.decode("ascii", "replace").strip("\r")
                self.text.clear()
                if line:
                    self.lines.append(line)
                    self.n_lines += 1
                    if self.on_line:
                        self.on_line(line)
            elif b != 0x0D or self.text:
                self.text.append(b)
                if len(self.text) > 512:
                    self.text.clear()

    def feed(self, data: bytes) -> None:
        self.buf += data

    def next_frame(self) -> Optional[tuple[int, bytes]]:
        buf = self.buf
        while True:
            i = buf.find(SOF)
            if i < 0:
                self._text(bytes(buf))
                buf.clear()
                return None
            if i > 0:
                self._text(bytes(buf[:i]))
                del buf[:i]
            if len(buf) < 4:
                return None
            cmd, ln = buf[1], buf[2] | (buf[3] << 8)
            if cmd not in RSP_CODES or ln > MAX_PAYLOAD:
                del buf[0]          # a stray 0x7E, not a frame start
                continue
            need = 4 + ln + 2
            if len(buf) < need:
                return None
            frame = bytes(buf[:need])
            if crc16_ccitt(frame[1:-2]) != (frame[-2] | (frame[-1] << 8)):
                self.crc_errors += 1
                del buf[0]
                continue
            del buf[:need]
            return cmd, frame[4:-2]


class Link:
    """One serial port. `serial_obj` lets tests pass a fake with read/write/in_waiting/reset_input_buffer."""

    def __init__(self, port: str = "COM3", baud: int = 1_250_000, timeout: float = 2.0,
                 on_line: Optional[Callable[[str], None]] = None, serial_obj=None):
        if serial_obj is None:
            import serial  # pyserial
            serial_obj = serial.Serial(port, baud, timeout=0.002, write_timeout=2.0)
            try:
                serial_obj.set_buffer_size(rx_size=1 << 16, tx_size=1 << 14)
            except (AttributeError, ValueError):
                pass
        self.ser = serial_obj
        self.timeout = timeout
        self.parser = FrameParser(on_line)
        self.frames_sent = 0

    def close(self) -> None:
        try:
            self.ser.close()
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self) -> "Link":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- raw ------------------------------------------------------------------------------------------------------
    def pending(self) -> int:
        """Bytes waiting in the OS buffer plus unparsed bytes."""
        return (self.ser.in_waiting or 0) + len(self.parser.buf)

    def flush_input(self) -> None:
        self.ser.reset_input_buffer()
        self.parser.buf.clear()

    def send(self, cmd: int, payload: bytes = b"") -> None:
        self.ser.write(encode(cmd, payload))
        self.frames_sent += 1

    def _pump(self) -> None:
        n = self.ser.in_waiting
        data = self.ser.read(n if n else 1)
        if data:
            self.parser.feed(data)

    def recv(self, timeout: Optional[float] = None) -> tuple[int, bytes]:
        deadline = time.perf_counter() + (self.timeout if timeout is None else timeout)
        while True:
            f = self.parser.next_frame()
            if f is not None:
                return f
            if time.perf_counter() > deadline:
                raise LinkTimeout("no frame within the timeout")
            self._pump()

    def request(self, cmd: int, payload: bytes = b"", expect: Optional[int] = None,
                timeout: Optional[float] = None) -> bytes:
        self.send(cmd, payload)
        rsp, data = self.recv(timeout)
        if rsp == RSP_NAK:
            raise Nak(data[0] if data else 0, data[1] if len(data) > 1 else cmd)
        if expect is not None and rsp != expect:
            raise LinkError(f"expected response 0x{expect:02x}, got 0x{rsp:02x}")
        return data

    def wait_line(self, predicate: Callable[[str], bool], timeout: float, since: int = 0) -> Optional[str]:
        """Wait for a text line for which predicate is true, among the lines numbered >= since (parser.n_lines)."""
        deadline = time.perf_counter() + timeout
        while True:
            self.parser.next_frame()  # moves bytes into text; frames during boot are not expected and are dropped
            p = self.parser
            first_kept = p.n_lines - len(p.lines)
            for k, ln in enumerate(p.lines):
                if first_kept + k >= since and predicate(ln):
                    return ln
            since = max(since, p.n_lines)
            if time.perf_counter() > deadline:
                return None
            self._pump()
