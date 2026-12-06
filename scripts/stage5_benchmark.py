from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.arch import create_default_arch_registry
from app.core.chip_registry import ChipRegistry
from app.core.models import SerialConnectRequest
from app.core.pre_parser import FaultPreParser, FaultStore
from app.core.ring_buffer import LogRingBuffer
from app.core.serial_engine import SerialEngine
from app.rag.evaluator import STM32F103_BENCHMARK_CASES, evaluate_recall
from app.rag.knowledge_store import HybridKnowledgeStore


class _MemoryBurstTransport:
    def __init__(self, line_count: int) -> None:
        lines = [
            f"[{i:06d}][INFO][CTRL] ADC1_CH0=2048 PWM=50% DMA=64 SEQ={i}\r\n".encode("utf-8")
            for i in range(line_count)
        ]
        payload = b"".join(lines)
        self.total_bytes = len(payload)
        self._chunks = [payload[i : i + 2048] for i in range(0, len(payload), 2048)]
        self._idx = 0
        self._closed = False

    def read_chunk(self) -> bytes:
        if self._closed or self._idx >= len(self._chunks):
            time.sleep(0.002)
            return b""
        chunk = self._chunks[self._idx]
        self._idx += 1
        return chunk

    def write_bytes(self, data: bytes) -> int:
        return len(data)

    def close(self) -> None:
        self._closed = True


def benchmark_serial_pipeline(line_count: int = 20_000) -> dict[str, float]:
    root = Path(__file__).resolve().parent.parent
    registry = ChipRegistry(root / "profiles" / "chips")
    ring = LogRingBuffer(capacity=50_000)
    transport = _MemoryBurstTransport(line_count=line_count)

    with tempfile.TemporaryDirectory() as tmp:
        engine = SerialEngine(
            ring_buffer=ring,
            chip_registry=registry,
            logs_dir=Path(tmp) / "logs",
            transport_factory=lambda _req: transport,
        )
        t0 = time.perf_counter()
        engine.connect(SerialConnectRequest(mode="serial", port="BENCH_COM", baudrate=921600))
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if engine.telemetry().rx_lines_total >= line_count:
                break
            time.sleep(0.005)
        elapsed = time.perf_counter() - t0
        tele = engine.telemetry()
        engine.disconnect()

    bytes_per_sec = tele.rx_bytes_total / max(elapsed, 1e-6)
    return {
        "lines": float(tele.rx_lines_total),
        "bytes": float(tele.rx_bytes_total),
        "elapsed_sec": elapsed,
        "throughput_kbps": bytes_per_sec / 1024.0,
        "equiv_bps": bytes_per_sec * 10.0,
        "ingest_dropped": float(tele.ingest_dropped),
    }


def benchmark_preparser(iterations: int = 100) -> float:
    root = Path(__file__).resolve().parent.parent
    registry = ChipRegistry(root / "profiles" / "chips")
    chip = registry.get("stm32f103")
    assert chip is not None
    ring = LogRingBuffer(capacity=1000)
    store = FaultStore()
    parser = FaultPreParser(ring, create_default_arch_registry(), store)

    raw_dump = (
        "!!! HardFault_Handler triggered !!!\n"
        "SCB->HFSR = 0x40000000\n"
        "SCB->CFSR = 0x00008200\n"
        "SCB->BFAR = 0x40021000\n"
        "LR=0x08001A45 PC=0x08001B12 PSR=0x61000000"
    )
    latencies: list[float] = []
    for _ in range(iterations):
        evt = parser.analyze_standalone(raw_dump, chip)
        latencies.append(evt.decode_latency_ms)
    return sum(latencies) / len(latencies)


def main() -> None:
    print("=== Stage 5 System Benchmark ===")
    serial_stats = benchmark_serial_pipeline()
    print(
        f"[1] Serial Acquisition (20k lines): {serial_stats['lines']:.0f} lines / "
        f"{serial_stats['bytes']/1024:.1f} KB in {serial_stats['elapsed_sec']:.3f}s | "
        f"Sustained={serial_stats['throughput_kbps']:.1f} KB/s "
        f"(equiv {serial_stats['equiv_bps']:,.0f} bps) | Drops={serial_stats['ingest_dropped']:.0f}"
    )

    avg_decode_ms = benchmark_preparser()
    print(f"[2] Cortex-M Pre-Parser Avg Decode Latency: {avg_decode_ms:.3f} ms")

    root = Path(__file__).resolve().parent.parent
    store = HybridKnowledgeStore(root / "knowledge")
    if store.get_manual("stm32f103") is None:
        print("[3] Hybrid RAG: stm32f103 manual not indexed yet (run eval_recall.py --reingest).")
        return

    t0 = time.perf_counter()
    report = evaluate_recall(store, "stm32f103", STM32F103_BENCHMARK_CASES, top_k=5)
    rag_ms = (time.perf_counter() - t0) * 1000.0
    print(
        f"[3] Hybrid RAG (24 queries on 755p manual): total={rag_ms:.1f}ms "
        f"({rag_ms/report.total_cases:.1f}ms/query) | "
        f"Top-1={report.top1_recall:.1%} Top-3={report.top3_recall:.1%} "
        f"Top-5={report.top5_recall:.1%} MRR={report.mrr:.3f}"
    )


if __name__ == "__main__":
    main()
