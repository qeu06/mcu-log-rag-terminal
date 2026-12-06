from __future__ import annotations

import time
from pathlib import Path

from app.core.chip_registry import ChipRegistry
from app.core.models import SerialConnectRequest
from app.core.ring_buffer import LogRingBuffer
from app.core.serial_engine import SerialEngine


class BurstChunkTransport:
    """In-memory high-speed transport emitting split byte chunks."""

    def __init__(self, total_lines: int) -> None:
        lines = [
            f"[{idx:06d}][INFO] STM32F103 ADC=2048 DMA_CNT=64 SEQ={idx}\r\n".encode("utf-8")
            for idx in range(total_lines)
        ]
        payload = b"".join(lines)
        self.total_bytes = len(payload)
        # Slice into 1KB chunks to mimic high-rate UART ISR reads
        self._chunks = [payload[i : i + 1024] for i in range(0, len(payload), 1024)]
        self._idx = 0
        self._closed = False

    def read_chunk(self) -> bytes:
        if self._closed or self._idx >= len(self._chunks):
            time.sleep(0.005)
            return b""
        chunk = self._chunks[self._idx]
        self._idx += 1
        return chunk

    def write_bytes(self, data: bytes) -> int:
        return len(data)

    def close(self) -> None:
        self._closed = True


def test_high_speed_ingestion_zero_line_loss_and_disk_capture(tmp_path: Path) -> None:
    profiles_dir = Path(__file__).resolve().parent.parent / "profiles" / "chips"
    registry = ChipRegistry(profiles_dir)
    ring = LogRingBuffer(capacity=50_000)
    total_lines = 12_000
    transport = BurstChunkTransport(total_lines=total_lines)

    engine = SerialEngine(
        ring_buffer=ring,
        chip_registry=registry,
        logs_dir=tmp_path / "logs",
        transport_factory=lambda _req: transport,
    )

    engine.connect(
        SerialConnectRequest(
            mode="serial",
            port="COM_TEST",
            baudrate=921600,
            chip_id="stm32f103",
        )
    )

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        t = engine.telemetry()
        if t.rx_lines_total >= total_lines:
            break
        time.sleep(0.02)

    telemetry = engine.telemetry()
    assert telemetry.rx_lines_total == total_lines
    assert telemetry.rx_bytes_total == transport.total_bytes
    assert telemetry.ingest_dropped == 0
    log_path = Path(telemetry.log_file_path)
    bin_path = log_path.with_suffix(".bin")

    engine.disconnect()

    # After clean disconnect, async file logger must have flushed all raw bytes and lines
    assert bin_path.exists()
    assert bin_path.stat().st_size == transport.total_bytes
    assert log_path.exists()
    rx_entries = [e for e in ring.tail(20_000) if e.direction == "RX"]
    assert len(rx_entries) == total_lines
    assert rx_entries[0].text.endswith("SEQ=0")
    assert rx_entries[-1].text.endswith(f"SEQ={total_lines - 1}")


def test_serial_auto_reconnect_and_hex_tx(tmp_path: Path) -> None:
    profiles_dir = Path(__file__).resolve().parent.parent / "profiles" / "chips"
    registry = ChipRegistry(profiles_dir)
    ring = LogRingBuffer(capacity=1000)

    attempts = {"count": 0}
    tx_captured: list[bytes] = []

    class FlakyTransport:
        def __init__(self, attempt_idx: int) -> None:
            self._attempt = attempt_idx
            self._emitted = False

        def read_chunk(self) -> bytes:
            if self._attempt == 1 and not self._emitted:
                self._emitted = True
                raise OSError("Simulated USB-UART unplug")
            if self._attempt >= 2 and not self._emitted:
                self._emitted = True
                return b"RECOVERED_OK\r\n"
            time.sleep(0.01)
            return b""

        def write_bytes(self, data: bytes) -> int:
            tx_captured.append(data)
            return len(data)

        def close(self) -> None:
            return

    def factory(_req: SerialConnectRequest):
        attempts["count"] += 1
        return FlakyTransport(attempts["count"])

    engine = SerialEngine(
        ring_buffer=ring,
        chip_registry=registry,
        logs_dir=tmp_path / "logs",
        transport_factory=factory,
    )
    engine.connect(SerialConnectRequest(mode="serial", port="COM_FLAKY", baudrate=115200))

    deadline = time.monotonic() + 3.5
    while time.monotonic() < deadline:
        if any(e.text == "RECOVERED_OK" for e in ring.tail(100)):
            break
        time.sleep(0.05)

    assert engine.telemetry().reconnect_count >= 1
    written = engine.send("AA 55 01", encoding="hex", line_ending="none")
    assert written == 3
    assert tx_captured == [b"\xaa\x55\x01"]
    engine.disconnect()
