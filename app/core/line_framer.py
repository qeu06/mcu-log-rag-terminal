from __future__ import annotations

import codecs
import time
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FramedLine:
    text: str
    raw_bytes_len: int


class StreamLineFramer:
    """
    Incremental byte-stream to line framer.

    Handles chunk boundaries splitting CRLF or multi-byte UTF-8 sequences,
    and flushes incomplete prompt lines after an idle timeout.
    """

    def __init__(self, flush_timeout_ms: int = 80) -> None:
        self._flush_timeout_ns = flush_timeout_ms * 1_000_000
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buf = bytearray()
        self._pending_cr = False
        self._last_byte_ns = 0

    def feed(self, data: bytes, now_ns: int | None = None) -> list[FramedLine]:
        """Feed a chunk of raw bytes and emit any completed lines."""
        if not data:
            return []

        ts_ns = now_ns if now_ns is not None else time.monotonic_ns()
        self._last_byte_ns = ts_ns
        lines: list[FramedLine] = []

        idx = 0
        n = len(data)
        if self._pending_cr:
            self._pending_cr = False
            if data[0] == 0x0A:  # Consume LF following a trailing CR from previous chunk
                idx = 1

        while idx < n:
            b = data[idx]
            if b == 0x0A:  # LF
                lines.append(self._emit_buffer(extra_raw_bytes=1))
                idx += 1
            elif b == 0x0D:  # CR
                if idx + 1 < n:
                    if data[idx + 1] == 0x0A:
                        lines.append(self._emit_buffer(extra_raw_bytes=2))
                        idx += 2
                    else:
                        lines.append(self._emit_buffer(extra_raw_bytes=1))
                        idx += 1
                else:
                    lines.append(self._emit_buffer(extra_raw_bytes=1))
                    self._pending_cr = True
                    idx += 1
            else:
                self._buf.append(b)
                idx += 1

        return lines

    def flush_if_stale(self, now_ns: int | None = None) -> FramedLine | None:
        """Emit an incomplete line if no trailing newline arrived within timeout."""
        if not self._buf:
            return None
        ts_ns = now_ns if now_ns is not None else time.monotonic_ns()
        if ts_ns - self._last_byte_ns >= self._flush_timeout_ns:
            return self._emit_buffer(extra_raw_bytes=0)
        return None

    def flush_all(self) -> FramedLine | None:
        """Force-flush remaining buffered bytes on stream disconnect."""
        if not self._buf:
            self._decoder.reset()
            return None
        return self._emit_buffer(extra_raw_bytes=0, final=True)

    def _emit_buffer(self, extra_raw_bytes: int, final: bool = False) -> FramedLine:
        raw_len = len(self._buf) + extra_raw_bytes
        text = self._decoder.decode(bytes(self._buf), final=True)
        self._decoder.reset()
        self._buf.clear()
        return FramedLine(text=text, raw_bytes_len=raw_len)
