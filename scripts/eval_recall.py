from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.rag.evaluator import STM32F103_BENCHMARK_CASES, evaluate_recall
from app.rag.knowledge_store import HybridKnowledgeStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate STM32F103 manual hybrid RAG recall.")
    parser.add_argument(
        "--pdf",
        type=Path,
        default=Path("knowledge/pdfs/STM32F10xxx_RM0008.pdf"),
        help="Path to STM32F10xxx Reference Manual PDF (only needed if --reingest is passed)",
    )
    parser.add_argument("--reingest", action="store_true", help="Force re-parsing the PDF before evaluating")
    args = parser.parse_args()

    store = HybridKnowledgeStore(Path(__file__).resolve().parent.parent / "knowledge")
    if args.reingest or store.get_manual("stm32f103") is None:
        t0 = time.perf_counter()
        summary = store.ingest_pdf("stm32f103", args.pdf, document_id="RM0008-ZH")
        print(
            f"Ingested {summary.page_count} pages -> {summary.chunk_count} chunks "
            f"in {(time.perf_counter() - t0):.2f}s"
        )

    t0 = time.perf_counter()
    report = evaluate_recall(store, "stm32f103", STM32F103_BENCHMARK_CASES, top_k=5)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    print(
        f"\nBenchmark: {report.total_cases} queries in {elapsed_ms:.1f}ms | "
        f"Top-1={report.top1_recall:.1%} | Top-3={report.top3_recall:.1%} | "
        f"Top-5={report.top5_recall:.1%} | MRR={report.mrr:.3f}\n"
    )
    for res in report.results:
        badge = f"#{res.hit_rank}" if res.hit_rank else "MISS"
        print(f"  [{badge:4s}] {res.case_id}: {res.query} -> {res.top_sections[:2]}")


if __name__ == "__main__":
    main()
