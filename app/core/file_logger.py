from __future__ import annotations

import queue
import threading
from datetime import datetime
from pathlib import Path

from app.core.ring_buffer import LogEntry


class AsyncFileLogger:
    """
    Non-blocking asynchronous logger writing both raw .bin bytes and formatted .log lines.

    The serial acquisition thread only performs O(1) queue puts; disk writes happen
    on a dedicated background thread so filesystem latency never causes serial drops.
    """

    def __init__(self, logs_dir: Path, session_prefix: str = "serial") -> None:
        self._logs_dir = logs_dir
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        self._bin_path = self._logs_dir / f"{session_prefix}_{stamp}.bin"
        self._log_path = self._logs_dir / f"{session_prefix}_{stamp}.log"
        self._queue: queue.Queue[tuple[str, object] | None] = queue.Queue()
        self._closed = False
        self._thread = threading.Thread(
            target=self._writer_loop,
            name="AsyncFileLogger",
            daemon=True,
        )
        self._thread.start()

    @property
    def log_path(self) -> Path:
        return self._log_path

    @property
    def bin_path(self) -> Path:
        return self._bin_path

    def write_raw(self, data: bytes) -> None:
        if not self._closed and data:
            self._queue.put(("raw", data))

    def write_line(self, entry: LogEntry) -> None:
        if not self._closed:
            self._queue.put(("line", entry))

    def close(self, timeout_sec: float = 3.0) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put(None)
        self._thread.join(timeout=timeout_sec)

    def _writer_loop(self) -> None:
        with (
            self._bin_path.open("ab", buffering=65_536) as bin_fp,
            self._log_path.open("a", encoding="utf-8", buffering=65_536) as log_fp,
        ):
            while True:
                item = self._queue.get()
                if item is None:
                    break
                self._write_item(item, bin_fp, log_fp)
                # Drain queued items in a batch before flushing to minimize syscalls.
                drained = 0
                while drained < 256:
                    try:
                        next_item = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if next_item is None:
                        bin_fp.flush()
                        log_fp.flush()
                        return
                    self._write_item(next_item, bin_fp, log_fp)
                    drained += 1
                bin_fp.flush()
                log_fp.flush()

    @staticmethod
    def _write_item(item: tuple[str, object], bin_fp, log_fp) -> None:
        kind, payload = item
        if kind == "raw":
            bin_fp.write(payload)  # type: ignore[arg-type]
        elif kind == "line":
            entry: LogEntry = payload  # type: ignore[assignment]
            ts = datetime.fromtimestamp(entry.timestamp_ms / 1000.0).strftime("%H:%M:%S.%f")[:-3]
            log_fp.write(f"[{ts}] #{entry.seq_id} [{entry.direction}] {entry.text}\n")
