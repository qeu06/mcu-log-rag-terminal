from __future__ import annotations

import queue
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Literal, Protocol

import serial
import serial.tools.list_ports

from app.core.chip_registry import ChipProfile, ChipRegistry
from app.core.file_logger import AsyncFileLogger
from app.core.line_framer import StreamLineFramer
from app.core.models import SerialConnectRequest, SerialPortInfo, SerialTelemetry
from app.core.ring_buffer import LogEntry, LogRingBuffer


class ByteTransport(Protocol):
    """Abstract byte stream transport for physical serial or virtual simulation."""

    def read_chunk(self) -> bytes: ...
    def write_bytes(self, data: bytes) -> int: ...
    def close(self) -> None: ...


class PySerialTransport:
    """Physical UART/USB-CDC transport backed by pyserial."""

    def __init__(self, port: str, baudrate: int) -> None:
        self._ser = serial.Serial(
            port=port,
            baudrate=baudrate,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=0.02,
            write_timeout=1.0,
        )
        self._write_lock = threading.Lock()

    def read_chunk(self) -> bytes:
        waiting = self._ser.in_waiting
        # Read all buffered bytes in one syscall under high baudrates.
        return self._ser.read(waiting if waiting > 0 else 1)

    def write_bytes(self, data: bytes) -> int:
        with self._write_lock:
            written = self._ser.write(data)
            return int(written or 0)

    def close(self) -> None:
        if self._ser.is_open:
            self._ser.close()


class VirtualSerialTransport:
    """
    Deterministic high-rate MCU UART simulator for offline testing and load benchmarks.

    Emits raw UTF-8 byte chunks (including split CRLF boundaries during bursts)
    so the exact same StreamLineFramer + RingBuffer + AsyncFileLogger pipeline
    is exercised as with a physical STM32 board.
    """

    def __init__(
        self,
        chip_id: str,
        lines_per_sec: int = 120,
        fault_interval_sec: float = 8.0,
    ) -> None:
        self._chip_id = chip_id
        self._lines_per_sec = max(1, lines_per_sec)
        self._fault_interval_sec = fault_interval_sec
        self._tx_responses: queue.Queue[bytes] = queue.Queue()
        self._closed = False
        self._tick = 0
        self._start_ns = time.monotonic_ns()
        self._last_emit_ns = self._start_ns
        self._last_fault_ns = self._start_ns
        self._line_budget = 0.0

    def enqueue_burst(self, line_count: int, include_fault: bool = True) -> None:
        chunks: list[bytes] = []
        for idx in range(line_count):
            self._tick += 1
            if include_fault and idx == line_count - 1:
                chunks.append(self._build_fault_dump())
            else:
                chunks.append(self._build_telemetry_line(self._tick))
        # Split into 2KB frames so framer handles mid-line boundaries realistically.
        payload = b"".join(chunks)
        for offset in range(0, len(payload), 2048):
            self._tx_responses.put(payload[offset : offset + 2048])

    def read_chunk(self) -> bytes:
        if self._closed:
            return b""
        try:
            return self._tx_responses.get_nowait()
        except queue.Empty:
            pass

        now_ns = time.monotonic_ns()
        elapsed_sec = (now_ns - self._last_emit_ns) / 1_000_000_000.0
        self._last_emit_ns = now_ns
        self._line_budget += elapsed_sec * self._lines_per_sec

        if self._line_budget < 1.0:
            time.sleep(min(0.015, 1.0 / self._lines_per_sec))
            return b""

        emit_count = min(int(self._line_budget), 512)
        self._line_budget -= emit_count

        out = bytearray()
        for _ in range(emit_count):
            self._tick += 1
            out.extend(self._build_telemetry_line(self._tick))

        if (
            self._fault_interval_sec > 0
            and (now_ns - self._last_fault_ns) >= self._fault_interval_sec * 1_000_000_000
        ):
            self._last_fault_ns = now_ns
            out.extend(self._build_fault_dump())
        return bytes(out)

    def write_bytes(self, data: bytes) -> int:
        cmd = data.decode("utf-8", errors="replace").strip().upper()
        if cmd == "PING":
            self._tx_responses.put(f"[MCU:{self._chip_id}] PONG\r\n".encode("utf-8"))
        elif cmd == "HELP":
            self._tx_responses.put(
                b"[MCU] Commands: PING | STATUS | FAULT | FAULT_USAGE | FAULT_ASSERT | HELP\r\n"
            )
        elif cmd in ("FAULT", "TEST_BUSFAULT"):
            self._tx_responses.put(self._build_fault_dump())
        elif cmd in ("FAULT_USAGE", "TEST_DIV0"):
            self._tx_responses.put(self._build_usage_fault_dump())
        elif cmd in ("FAULT_ASSERT", "TEST_I2C_HANG"):
            self._tx_responses.put(self._build_assert_fault_dump())
        elif cmd == "STATUS":
            self._tx_responses.put(
                f"[MCU:{self._chip_id}] SYSCLK=72MHz VBAT=3.30V TICK={self._tick}\r\n".encode(
                    "utf-8"
                )
            )
        else:
            self._tx_responses.put(f"[MCU:ECHO] {cmd}\r\n".encode("utf-8"))
        return len(data)

    def close(self) -> None:
        self._closed = True

    def _build_telemetry_line(self, tick: int) -> bytes:
        adc_raw = 2048 + (tick % 120)
        pwm = 45 + (tick % 15)
        temp_c = 36.2 + (tick % 9) * 0.1
        return (
            f"[{tick * 5:08d}ms][INFO][CTRL] ADC1_CH0={adc_raw} PWM_DUTY={pwm}% "
            f"TEMP={temp_c:.1f}C DMA1_CNDTR=64\r\n"
        ).encode("utf-8")

    def _build_fault_dump(self) -> bytes:
        return (
            b"[ERR][IRQ] Attempting write to unclocked RCC/TIM peripheral...\r\n"
            b"!!! HardFault_Handler triggered !!!\r\n"
            b"SCB->HFSR = 0x40000000\r\n"
            b"SCB->CFSR = 0x00008200\r\n"
            b"SCB->BFAR = 0x40021000\r\n"
            b"R0=0x40021000 R1=0x00000001 R2=0x20001020 R3=0x00000000\r\n"
            b"LR=0x08001A45 PC=0x08001B12 PSR=0x61000000\r\n"
        )

    def _build_usage_fault_dump(self) -> bytes:
        return (
            b"[ERR][PID] Sensor scaling divisor=0 detected!\r\n"
            b"!!! UsageFault_Handler triggered !!!\r\n"
            b"SCB->HFSR = 0x40000000\r\n"
            b"SCB->CFSR = 0x02000000\r\n"
            b"R0=0x000003E8 R1=0x00000000 R2=0x20000410 R3=0x00000000\r\n"
            b"LR=0xFFFFFFF9 PC=0x08002498 PSR=0x21000000\r\n"
        )

    def _build_assert_fault_dump(self) -> bytes:
        return (
            b"[ERR][HAL] assert_failed triggered\r\n"
            b"Wrong parameters value: file Core/Src/stm32f1xx_hal_gpio.c on line 218\r\n"
        )


TransportFactory = Callable[[SerialConnectRequest], ByteTransport]


def _default_transport_factory(req: SerialConnectRequest) -> ByteTransport:
    if req.mode == "virtual":
        return VirtualSerialTransport(
            chip_id=req.chip_id,
            lines_per_sec=req.sim_lines_per_sec,
            fault_interval_sec=req.sim_fault_interval_sec,
        )
    return PySerialTransport(port=req.port, baudrate=req.baudrate)


def encode_tx_payload(
    payload: str,
    encoding: Literal["ascii", "hex"],
    line_ending: Literal["none", "lf", "cr", "crlf"],
) -> bytes:
    """Encode user terminal command string to raw wire bytes."""
    if encoding == "hex":
        cleaned = payload.replace("0x", "").replace("0X", "").replace(",", " ").strip()
        try:
            raw = bytes.fromhex(cleaned)
        except ValueError as exc:
            raise ValueError(f"Invalid HEX payload: {exc}") from exc
    else:
        raw = payload.encode("utf-8")

    suffix_map = {
        "none": b"",
        "lf": b"\n",
        "cr": b"\r",
        "crlf": b"\r\n",
    }
    return raw + suffix_map[line_ending]


class SerialEngine:
    """
    Threaded serial acquisition coordinator decoupling I/O, framing, logging, and UI.
    """

    def __init__(
        self,
        ring_buffer: LogRingBuffer,
        chip_registry: ChipRegistry,
        logs_dir: Path,
        default_chip_id: str = "stm32f103",
        flush_timeout_ms: int = 80,
        transport_factory: TransportFactory | None = None,
    ) -> None:
        self._ring = ring_buffer
        self._chips = chip_registry
        self._logs_dir = logs_dir
        self._flush_timeout_ms = flush_timeout_ms
        self._transport_factory = transport_factory or _default_transport_factory

        self._state_lock = threading.RLock()
        self._stop_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._transport: ByteTransport | None = None
        self._file_logger: AsyncFileLogger | None = None

        self._connected = False
        self._connecting = False
        self._mode: Literal["serial", "virtual", "idle"] = "idle"
        self._port = ""
        self._baudrate = 921600
        self._active_chip_id = default_chip_id
        self._last_error: str | None = None

        self._rx_bytes_total = 0
        self._tx_bytes_total = 0
        self._rx_lines_total = 0
        self._ingest_dropped = 0
        self._reconnect_count = 0
        self._rate_samples: deque[tuple[int, int, int]] = deque(maxlen=256)

    @property
    def ring_buffer(self) -> LogRingBuffer:
        return self._ring

    @property
    def active_chip_id(self) -> str:
        with self._state_lock:
            return self._active_chip_id

    def active_chip_profile(self) -> ChipProfile | None:
        with self._state_lock:
            chip_id = self._active_chip_id
        return self._chips.get(chip_id)

    def list_ports(self) -> list[SerialPortInfo]:
        ports: list[SerialPortInfo] = []
        for p in serial.tools.list_ports.comports():
            ports.append(
                SerialPortInfo(
                    device=p.device,
                    description=p.description or p.device,
                    hwid=p.hwid or "",
                    is_virtual=False,
                )
            )
        for chip in self._chips.list_summaries():
            ports.append(
                SerialPortInfo(
                    device=f"VIRTUAL_{chip.chip_id.upper()}",
                    description=f"High-Speed Virtual Simulator ({chip.display_name})",
                    hwid="SIMULATED-UART",
                    is_virtual=True,
                )
            )
        return ports

    def set_active_chip(self, chip_id: str) -> None:
        if self._chips.get(chip_id) is None:
            raise ValueError(f"Unknown chip profile: {chip_id}")
        with self._state_lock:
            self._active_chip_id = chip_id
        self._append_sys_log(f"Switched active chip profile -> {chip_id}")

    def connect(self, req: SerialConnectRequest) -> SerialTelemetry:
        if self._chips.get(req.chip_id) is None:
            raise ValueError(f"Unknown chip profile: {req.chip_id}")

        self.disconnect()

        with self._state_lock:
            self._stop_event.clear()
            self._connecting = True
            self._connected = False
            self._mode = req.mode
            self._port = req.port
            self._baudrate = req.baudrate
            self._active_chip_id = req.chip_id
            self._last_error = None
            self._reconnect_count = 0
            self._rate_samples.clear()

        try:
            transport = self._transport_factory(req)
        except Exception as exc:
            with self._state_lock:
                self._connecting = False
                self._connected = False
                self._mode = "idle"
                self._last_error = str(exc)
            raise

        logger = AsyncFileLogger(self._logs_dir, session_prefix=req.chip_id)
        with self._state_lock:
            self._transport = transport
            self._file_logger = logger
            self._connected = True
            self._connecting = False
            self._worker_thread = threading.Thread(
                target=self._acquisition_loop,
                args=(req,),
                name="SerialAcquisitionWorker",
                daemon=True,
            )
            self._worker_thread.start()

        self._append_sys_log(
            f"Connected [{req.mode}] port={req.port} baud={req.baudrate} chip={req.chip_id}"
        )
        return self.telemetry()

    def disconnect(self) -> SerialTelemetry:
        with self._state_lock:
            thread = self._worker_thread
            transport = self._transport
            logger = self._file_logger
            was_active = thread is not None or transport is not None
            self._stop_event.set()
            self._worker_thread = None
            self._transport = None
            self._file_logger = None
            self._connected = False
            self._connecting = False
            self._mode = "idle"

        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        if logger is not None:
            logger.close()
        if was_active:
            self._append_sys_log("Serial session disconnected.")
        return self.telemetry()

    def send(self, payload: str, encoding: Literal["ascii", "hex"], line_ending: Literal["none", "lf", "cr", "crlf"]) -> int:
        raw = encode_tx_payload(payload, encoding, line_ending)
        with self._state_lock:
            transport = self._transport
            logger = self._file_logger
            if transport is None or not self._connected:
                raise RuntimeError("Serial transport is not connected")
            written = transport.write_bytes(raw)
            self._tx_bytes_total += written

        preview = payload if encoding == "ascii" else raw.hex(" ").upper()
        entry = self._ring.append("TX", preview, raw_bytes_len=written)
        if logger is not None:
            logger.write_line(entry)
        return written

    def trigger_virtual_burst(self, line_count: int = 5000, include_fault: bool = True) -> bool:
        """Inject a high-rate burst when running in virtual simulation mode."""
        with self._state_lock:
            transport = self._transport
            if not isinstance(transport, VirtualSerialTransport):
                return False
            transport.enqueue_burst(line_count=line_count, include_fault=include_fault)
            return True

    def telemetry(self) -> SerialTelemetry:
        now_ns = time.monotonic_ns()
        cutoff_ns = now_ns - 1_000_000_000
        with self._state_lock:
            while self._rate_samples and self._rate_samples[0][0] < cutoff_ns:
                self._rate_samples.popleft()
            rx_bps_window = sum(sample[1] for sample in self._rate_samples)
            rx_lps_window = sum(sample[2] for sample in self._rate_samples)
            ring_size, _, ring_overwrites = self._ring.stats()
            log_path = str(self._file_logger.log_path) if self._file_logger else None
            return SerialTelemetry(
                connected=self._connected,
                connecting=self._connecting,
                mode=self._mode,
                port=self._port,
                baudrate=self._baudrate,
                active_chip_id=self._active_chip_id,
                rx_bytes_total=self._rx_bytes_total,
                tx_bytes_total=self._tx_bytes_total,
                rx_lines_total=self._rx_lines_total,
                rx_bytes_per_sec=float(rx_bps_window),
                rx_lines_per_sec=float(rx_lps_window),
                equiv_bps=float(rx_bps_window) * 10.0,
                ring_size=ring_size,
                ring_capacity=self._ring.capacity,
                ring_overwrites=ring_overwrites,
                ingest_dropped=self._ingest_dropped,
                reconnect_count=self._reconnect_count,
                log_file_path=log_path,
                last_error=self._last_error,
            )

    def _append_sys_log(self, message: str) -> None:
        entry = self._ring.append("SYS", message, raw_bytes_len=0)
        with self._state_lock:
            logger = self._file_logger
        if logger is not None:
            logger.write_line(entry)

    def _acquisition_loop(self, req: SerialConnectRequest) -> None:
        framer = StreamLineFramer(flush_timeout_ms=self._flush_timeout_ms)
        while not self._stop_event.is_set():
            with self._state_lock:
                transport = self._transport
                logger = self._file_logger
            if transport is None:
                break

            try:
                chunk = transport.read_chunk()
            except Exception as exc:
                self._handle_read_error(req, exc, framer)
                continue

            now_ns = time.monotonic_ns()
            if chunk:
                if logger is not None:
                    logger.write_raw(chunk)
                lines = framer.feed(chunk, now_ns=now_ns)
                self._record_lines(lines, len(chunk), now_ns, logger)
            else:
                stale = framer.flush_if_stale(now_ns=now_ns)
                if stale is not None:
                    self._record_lines([stale], 0, now_ns, logger)

        self._flush_framer_tail(framer)

    def _flush_framer_tail(self, framer: StreamLineFramer) -> None:
        tail = framer.flush_all()
        if tail is not None:
            with self._state_lock:
                logger = self._file_logger
            self._record_lines([tail], 0, time.monotonic_ns(), logger)

    def _record_lines(
        self,
        lines: list,
        chunk_len: int,
        now_ns: int,
        logger: AsyncFileLogger | None,
    ) -> None:
        for line in lines:
            entry = self._ring.append("RX", line.text, raw_bytes_len=line.raw_bytes_len)
            if logger is not None:
                logger.write_line(entry)
        with self._state_lock:
            self._rx_bytes_total += chunk_len
            self._rx_lines_total += len(lines)
            if chunk_len > 0 or lines:
                self._rate_samples.append((now_ns, chunk_len, len(lines)))

    def _handle_read_error(
        self,
        req: SerialConnectRequest,
        exc: Exception,
        framer: StreamLineFramer,
    ) -> None:
        if self._stop_event.is_set():
            return
        self._flush_framer_tail(framer)

        with self._state_lock:
            self._connected = False
            self._last_error = str(exc)
            old_transport = self._transport
            self._transport = None
        if old_transport is not None:
            try:
                old_transport.close()
            except Exception:
                pass

        if req.mode != "serial":
            return

        self._append_sys_log(f"Serial link lost ({exc}); attempting auto-reconnect...")
        while not self._stop_event.wait(timeout=1.0):
            try:
                new_transport = self._transport_factory(req)
            except Exception as retry_exc:
                with self._state_lock:
                    self._last_error = str(retry_exc)
                continue
            with self._state_lock:
                self._transport = new_transport
                self._connected = True
                self._last_error = None
                self._reconnect_count += 1
            self._append_sys_log(f"Reconnected to {req.port} (attempt #{self._reconnect_count})")
            return
