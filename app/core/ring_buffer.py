from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Literal

LogDirection = Literal["RX", "TX", "SYS"]


@dataclass(frozen=True, slots=True)
class LogEntry:
    """Immutable single line entry stored in the circular acquisition buffer."""

    seq_id: int
    timestamp_ms: int
    monotonic_ns: int
    direction: LogDirection
    text: str
    raw_bytes_len: int


class LogRingBuffer:
    """Thread-safe fixed-capacity circular buffer with monotonic sequence tracking."""

    def __init__(self, capacity: int = 50_000) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self._capacity = capacity
        self._buffer: deque[LogEntry] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._seq_counter = 0
        self._overwrite_count = 0

    @property
    def capacity(self) -> int:
        return self._capacity

    def append(
        self,
        direction: LogDirection,
        text: str,
        raw_bytes_len: int = 0,
        timestamp_ms: int | None = None,
    ) -> LogEntry:
        """Append a single framed log line in O(1) time."""
        ts_ms = timestamp_ms if timestamp_ms is not None else time.time_ns() // 1_000_000
        mono_ns = time.monotonic_ns()
        with self._lock:
            if len(self._buffer) == self._capacity:
                self._overwrite_count += 1
            self._seq_counter += 1
            entry = LogEntry(
                seq_id=self._seq_counter,
                timestamp_ms=ts_ms,
                monotonic_ns=mono_ns,
                direction=direction,
                text=text,
                raw_bytes_len=raw_bytes_len,
            )
            self._buffer.append(entry)
            return entry

    def read_since(self, last_seq_id: int, limit: int = 500) -> tuple[list[LogEntry], int]:
        """
        Return up to `limit` entries strictly after `last_seq_id`.

        Also returns `evicted_gap`, which is non-zero only if the consumer fell
        further behind than `capacity` and missed circularly overwritten records.
        """
        if limit <= 0:
            return [], 0
        with self._lock:
            if not self._buffer:
                return [], 0
            oldest_seq = self._buffer[0].seq_id
            evicted_gap = 0
            if last_seq_id > 0 and last_seq_id + 1 < oldest_seq:
                evicted_gap = oldest_seq - (last_seq_id + 1)

            newest_seq = self._buffer[-1].seq_id
            if last_seq_id >= newest_seq:
                return [], 0

            # Compute start index in O(1) because seq_ids inside _buffer are contiguous.
            start_seq = max(last_seq_id + 1, oldest_seq)
            start_idx = start_seq - oldest_seq
            end_idx = min(len(self._buffer), start_idx + limit)
            result = [self._buffer[idx] for idx in range(start_idx, end_idx)]
            return result, evicted_gap

    def tail(self, count: int = 200) -> list[LogEntry]:
        """Return up to the latest `count` entries."""
        if count <= 0:
            return []
        with self._lock:
            total = len(self._buffer)
            if total == 0:
                return []
            start = max(0, total - count)
            return [self._buffer[idx] for idx in range(start, total)]

    def window_ending_at(self, seq_id: int, count: int = 50) -> list[LogEntry]:
        """Return up to `count` entries ending at (and including) `seq_id`."""
        if count <= 0 or seq_id <= 0:
            return []
        with self._lock:
            if not self._buffer:
                return []
            oldest_seq = self._buffer[0].seq_id
            end_idx = min(len(self._buffer), (seq_id - oldest_seq) + 1)
            if end_idx <= 0:
                return []
            start_idx = max(0, end_idx - count)
            return [self._buffer[idx] for idx in range(start_idx, end_idx)]

    def stats(self) -> tuple[int, int, int]:
        """Return (current_size, latest_seq_id, overwrite_count)."""
        with self._lock:
            return len(self._buffer), self._seq_counter, self._overwrite_count

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()
