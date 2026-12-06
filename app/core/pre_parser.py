from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import Callable

from app.core.arch import ArchDecoderRegistry, FaultDecodeResult, PeripheralHit
from app.core.chip_registry import ChipProfile
from app.core.models import (
    DecodedBitfieldDTO,
    DecodedRegisterDTO,
    FaultEventDTO,
    LogEntryDTO,
    PeripheralHitDTO,
    SnippetLineDTO,
    SourceLocationDTO,
)
from app.core.ring_buffer import LogEntry, LogRingBuffer
from app.core.source_location import SourceLocation

Symbolizer = Callable[[FaultDecodeResult], tuple[SourceLocation, ...]]

_DUMP_CONTINUATION_RE = re.compile(
    r"(?:SCB->|CFSR|HFSR|DFSR|AFSR|MMFAR|BFAR|R0=|R1=|R2=|R3=|R12=|SP=|MSP=|PSP=|LR=|PC=|PSR=|XPSR=|"
    r"Backtrace|assert_failed|Wrong parameters value|Call trace|Stack frame|\[ERR\])",
    re.IGNORECASE,
)

_HEX_ADDR_RE = re.compile(r"\b0x([0-9a-fA-F]{8})\b")


@dataclass(frozen=True)
class FaultEvent:
    """Captured and deterministically decoded MCU fault record."""

    event_seq: int
    fault_id: str
    timestamp_ms: int
    chip_id: str
    trigger_seq_id: int
    end_seq_id: int
    decode_latency_ms: float
    decode_result: FaultDecodeResult
    dump_lines: tuple[str, ...]
    context_lines: tuple[LogEntry, ...]
    source_locations: tuple[SourceLocation, ...] = ()

    def to_dto(self, include_context: bool = True) -> FaultEventDTO:
        res = self.decode_result
        return FaultEventDTO(
            event_seq=self.event_seq,
            fault_id=self.fault_id,
            timestamp_ms=self.timestamp_ms,
            chip_id=self.chip_id,
            arch=res.arch,
            fault_kind=res.fault_kind,
            severity=res.severity,
            trigger_seq_id=self.trigger_seq_id,
            end_seq_id=self.end_seq_id,
            decode_latency_ms=round(self.decode_latency_ms, 3),
            registers=[
                DecodedRegisterDTO(
                    name=reg.name,
                    raw_hex=reg.raw_hex,
                    value=reg.value,
                    active_bits=[
                        DecodedBitfieldDTO(
                            bit=b.bit,
                            name=b.name,
                            group=b.group,
                            meaning=b.meaning,
                        )
                        for b in reg.active_bits
                    ],
                    note=reg.note,
                )
                for reg in res.registers
            ],
            peripheral_hits=[
                PeripheralHitDTO(
                    source_register=hit.source_register,
                    address_hex=hit.address_hex,
                    region_name=hit.region_name,
                    bus=hit.bus,
                    description=hit.description,
                )
                for hit in res.peripheral_hits
            ],
            summary_hints=list(res.summary_hints),
            rag_query=res.rag_query,
            metadata=dict(res.metadata),
            dump_lines=list(self.dump_lines),
            context_lines=[
                LogEntryDTO(
                    seq_id=item.seq_id,
                    timestamp_ms=item.timestamp_ms,
                    direction=item.direction,
                    text=item.text,
                    raw_bytes_len=item.raw_bytes_len,
                )
                for item in self.context_lines
            ]
            if include_context
            else [],
            source_locations=[
                SourceLocationDTO(
                    role=loc.role,
                    address_hex=loc.address_hex,
                    function=loc.function,
                    file=loc.file,
                    short_file=loc.short_file,
                    line=loc.line,
                    snippet=[
                        SnippetLineDTO(line_no=s.line_no, text=s.text, is_target=s.is_target)
                        for s in loc.snippet
                    ],
                    inlined_by=list(loc.inlined_by),
                )
                for loc in self.source_locations
            ],
        )


class FaultStore:
    """Thread-safe circular repository of captured FaultEvent instances."""

    def __init__(self, max_events: int = 200) -> None:
        self._events: deque[FaultEvent] = deque(maxlen=max_events)
        self._lock = threading.Lock()
        self._seq_counter = 0

    def next_seq_and_id(self) -> tuple[int, str]:
        with self._lock:
            self._seq_counter += 1
            return self._seq_counter, f"FLT-{self._seq_counter:04d}"

    def add(self, event: FaultEvent) -> None:
        with self._lock:
            self._events.append(event)

    def update(self, event: FaultEvent) -> None:
        """Replace an existing event (same fault_id) in place, e.g. after late symbolization."""
        with self._lock:
            for idx, item in enumerate(self._events):
                if item.fault_id == event.fault_id:
                    self._events[idx] = event
                    return

    def list_recent(self, limit: int = 50) -> list[FaultEvent]:
        if limit <= 0:
            return []
        with self._lock:
            items = list(self._events)
            return list(reversed(items[-limit:]))

    def read_since(self, last_event_seq: int, limit: int = 50) -> list[FaultEvent]:
        with self._lock:
            return [e for e in self._events if e.event_seq > last_event_seq][:limit]

    def get(self, fault_id: str) -> FaultEvent | None:
        with self._lock:
            for item in self._events:
                if item.fault_id == fault_id:
                    return item
            return None

    def latest_seq(self) -> int:
        with self._lock:
            return self._seq_counter

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


def _generic_decode(
    lines: list[str],
    chip: ChipProfile,
    matched_fault_name: str | None,
) -> FaultDecodeResult:
    """Fallback decoder when an architecture-specific plugin is not registered yet."""
    joined = "\n".join(lines)
    hits: list[PeripheralHit] = []
    seen_addrs: set[str] = set()
    query_tokens = [chip.chip_id.upper(), matched_fault_name or "Fault"]
    for match in _HEX_ADDR_RE.finditer(joined):
        addr_hex = f"0x{match.group(1).upper()}"
        if addr_hex in seen_addrs:
            continue
        region = chip.resolve_address(int(match.group(1), 16))
        if region is not None:
            seen_addrs.add(addr_hex)
            hits.append(
                PeripheralHit(
                    source_register="ADDR",
                    address_hex=addr_hex,
                    region_name=region.name,
                    bus=region.bus,
                    description=region.description,
                )
            )
            query_tokens.extend([region.name, addr_hex])
    return FaultDecodeResult(
        arch=chip.schema.arch,
        fault_kind=matched_fault_name or "FaultEvent",
        severity="critical",
        peripheral_hits=tuple(hits),
        summary_hints=(
            f"未注册架构 '{chip.schema.arch}' 专用位域解码器，已使用通用芯片特征与外设地址映射解析。",
        ),
        rag_query=" ".join(query_tokens),
    )


class FaultPreParser:
    """
    Streaming deterministic fault capture state machine.

    Groups multi-line register dumps into a single FaultEvent, freezes the
    pre-fault sliding context window from LogRingBuffer, and invokes the
    chip's architecture decoder plugin.
    """

    def __init__(
        self,
        ring_buffer: LogRingBuffer,
        arch_registry: ArchDecoderRegistry,
        fault_store: FaultStore,
        context_window_lines: int = 50,
        collect_timeout_ms: int = 200,
        max_dump_lines: int = 16,
        symbolizer: Symbolizer | None = None,
    ) -> None:
        self._ring = ring_buffer
        self._arches = arch_registry
        self._store = fault_store
        self._context_window_lines = context_window_lines
        self._collect_timeout_ns = collect_timeout_ms * 1_000_000
        self._max_dump_lines = max_dump_lines
        self._symbolizer = symbolizer

        self._collecting = False
        self._pending_chip: ChipProfile | None = None
        self._pending_trigger: LogEntry | None = None
        self._pending_fault_name: str | None = None
        self._pending_entries: list[LogEntry] = []
        self._pending_context: tuple[LogEntry, ...] = ()
        self._last_dump_ns = 0

    def feed(self, entry: LogEntry, chip: ChipProfile, now_ns: int | None = None) -> FaultEvent | None:
        """Process one LogEntry; return a finalized FaultEvent if one just closed."""
        if entry.direction != "RX":
            return None

        ts_ns = now_ns if now_ns is not None else time.monotonic_ns()
        finalized: FaultEvent | None = None

        if self._collecting:
            if self._is_dump_continuation(entry.text, chip) and len(self._pending_entries) < self._max_dump_lines:
                self._pending_entries.append(entry)
                self._last_dump_ns = ts_ns
                if len(self._pending_entries) >= self._max_dump_lines:
                    return self._finalize()
                return None
            # Unrelated line arrived: finalize the active crash dump before inspecting this line.
            finalized = self._finalize()

        matched_name = self._match_trigger(entry.text, chip)
        if matched_name is not None:
            self._start_collection(entry, chip, matched_name, ts_ns)

        return finalized

    def finalize_if_stale(self, now_ns: int | None = None) -> FaultEvent | None:
        """Finalize pending dump if MCU halted after printing and no further lines arrived."""
        if not self._collecting:
            return None
        ts_ns = now_ns if now_ns is not None else time.monotonic_ns()
        if ts_ns - self._last_dump_ns >= self._collect_timeout_ns:
            return self._finalize()
        return None

    def flush(self) -> FaultEvent | None:
        """Force-finalize any active dump collection."""
        if not self._collecting:
            return None
        return self._finalize()

    def analyze_standalone(self, raw_log: str, chip: ChipProfile) -> FaultEvent:
        """Deterministically decode a pasted raw crash log without modifying the live ring."""
        lines = [line.rstrip("\r") for line in raw_log.splitlines() if line.strip()]
        if not lines:
            lines = [raw_log]
        matched_name = None
        for line in lines:
            matched_name = self._match_trigger(line, chip)
            if matched_name is not None:
                break

        t0 = time.perf_counter()
        result = self._decode_lines(lines, chip, matched_name)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        event_seq, fault_id = self._store.next_seq_and_id()
        event = FaultEvent(
            event_seq=event_seq,
            fault_id=fault_id,
            timestamp_ms=time.time_ns() // 1_000_000,
            chip_id=chip.chip_id,
            trigger_seq_id=0,
            end_seq_id=0,
            decode_latency_ms=latency_ms,
            decode_result=result,
            dump_lines=tuple(lines),
            context_lines=(),
            source_locations=self._symbolize(result),
        )
        self._store.add(event)
        return event

    def ensure_symbolized(self, event: FaultEvent) -> FaultEvent:
        """Late-bind source locations (e.g. ELF configured after the fault was captured)."""
        if event.source_locations:
            return event
        locations = self._symbolize(event.decode_result)
        if not locations:
            return event
        updated = replace(event, source_locations=locations)
        self._store.update(updated)
        return updated

    def _symbolize(self, result: FaultDecodeResult) -> tuple[SourceLocation, ...]:
        if self._symbolizer is None:
            return ()
        try:
            return self._symbolizer(result)
        except Exception:
            return ()

    def _match_trigger(self, text: str, chip: ChipProfile) -> str | None:
        for pat in chip.fault_patterns:
            if pat.regex.search(text):
                return pat.name
        if re.search(r"\b(?:SCB->)?(?:CFSR|HFSR)\s*[:=]", text, re.IGNORECASE):
            return "RegisterFaultDump"
        return None

    @staticmethod
    def _is_dump_continuation(text: str, chip: ChipProfile) -> bool:
        if _DUMP_CONTINUATION_RE.search(text):
            return True
        return any(pat.regex.search(text) for pat in chip.fault_patterns)

    def _start_collection(
        self,
        trigger: LogEntry,
        chip: ChipProfile,
        matched_name: str,
        ts_ns: int,
    ) -> None:
        self._collecting = True
        self._pending_chip = chip
        self._pending_trigger = trigger
        self._pending_fault_name = matched_name
        self._pending_entries = [trigger]
        self._pending_context = tuple(
            self._ring.window_ending_at(trigger.seq_id, count=self._context_window_lines)
        )
        self._last_dump_ns = ts_ns

    def _finalize(self) -> FaultEvent:
        assert self._pending_chip is not None and self._pending_trigger is not None
        chip = self._pending_chip
        trigger = self._pending_trigger
        entries = self._pending_entries
        context = self._pending_context
        matched_name = self._pending_fault_name

        self._collecting = False
        self._pending_chip = None
        self._pending_trigger = None
        self._pending_fault_name = None
        self._pending_entries = []
        self._pending_context = ()

        dump_texts = [e.text for e in entries]
        t0 = time.perf_counter()
        result = self._decode_lines(dump_texts, chip, matched_name)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        event_seq, fault_id = self._store.next_seq_and_id()
        event = FaultEvent(
            event_seq=event_seq,
            fault_id=fault_id,
            timestamp_ms=trigger.timestamp_ms,
            chip_id=chip.chip_id,
            trigger_seq_id=trigger.seq_id,
            end_seq_id=entries[-1].seq_id,
            decode_latency_ms=latency_ms,
            decode_result=result,
            dump_lines=tuple(dump_texts),
            context_lines=context,
            source_locations=self._symbolize(result),
        )
        self._store.add(event)
        return event

    def _decode_lines(
        self,
        lines: list[str],
        chip: ChipProfile,
        matched_name: str | None,
    ) -> FaultDecodeResult:
        decoder = self._arches.get(chip.schema.arch)
        if decoder is None:
            return _generic_decode(lines, chip, matched_name)
        return decoder.decode(lines, chip, matched_fault_name=matched_name)


class PreParserWorker:
    """Background RingBuffer consumer running FaultPreParser off the serial thread."""

    def __init__(
        self,
        ring_buffer: LogRingBuffer,
        pre_parser: FaultPreParser,
        get_active_chip: Callable[[], ChipProfile | None],
        poll_interval_ms: int = 25,
    ) -> None:
        self._ring = ring_buffer
        self._parser = pre_parser
        self._get_active_chip = get_active_chip
        self._poll_interval_sec = poll_interval_ms / 1000.0
        self._last_seq_id = 0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="PreParserWorker",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._parser.flush()

    def process_once(self, force_flush: bool = False) -> list[FaultEvent]:
        """Synchronously drain pending ring entries (useful for deterministic testing)."""
        chip = self._get_active_chip()
        if chip is None:
            return []
        produced: list[FaultEvent] = []
        while True:
            batch, _ = self._ring.read_since(self._last_seq_id, limit=500)
            if not batch:
                break
            self._last_seq_id = batch[-1].seq_id
            for entry in batch:
                event = self._parser.feed(entry, chip)
                if event is not None:
                    produced.append(event)
        stale = self._parser.flush() if force_flush else self._parser.finalize_if_stale()
        if stale is not None:
            produced.append(stale)
        return produced

    def _run_loop(self) -> None:
        while not self._stop_event.wait(timeout=self._poll_interval_sec):
            self.process_once(force_flush=False)
