from __future__ import annotations

from pathlib import Path

import pymupdf

from app.rag.evaluator import RecallCase, evaluate_recall
from app.rag.knowledge_store import HybridKnowledgeStore
from app.rag.tokenizer import build_fts_match_query, tokenize_for_fts


def _create_sample_manual_pdf(pdf_path: Path) -> Path:
    """Create a realistic multi-page PDF manual with TOC bookmarks and split register sections."""
    doc = pymupdf.open()

    p1 = doc.new_page()
    p1.insert_text((50, 70), "6 Reset and clock control (RCC)")
    p1.insert_text((50, 120), "6.3.7 APB2 peripheral clock enable register (RCC_APB2ENR)")
    p1.insert_text((50, 145), "Offset: 0x18  Reset value: 0x0000 0000")
    p1.insert_text((50, 170), "Bit 14 USART1EN: USART1 clock enable")

    p2 = doc.new_page()
    p2.insert_text((50, 70), "Bit 11 TIM1EN: TIM1 timer clock enable")
    p2.insert_text((50, 100), "Bit 2 IOPAEN: IO port A clock enable")
    p2.insert_text((50, 220), "13 Advanced-control timers (TIM1 and TIM8)")
    p2.insert_text((50, 250), "13.4.1 Control register 1 (TIMx_CR1)")
    p2.insert_text((50, 275), "Offset: 0x00  Reset value: 0x0000  Bit 7 ARPE: Auto-reload preload enable")

    p3 = doc.new_page()
    p3.insert_text((50, 70), "14 General-purpose timers (TIMx)")
    p3.insert_text((50, 100), "14.4.1 Control register 1 (TIMx_CR1)")
    p3.insert_text((50, 125), "Offset: 0x00  Reset value: 0x0000  Bit 0 CEN: Counter enable")

    p4 = doc.new_page()
    p4.insert_text((50, 70), "25 Universal synchronous asynchronous receiver transmitter (USART)")
    p4.insert_text((50, 100), "25.6.1 Status register (USART_SR)")
    p4.insert_text((50, 125), "Offset: 0x00  Reset value: 0x00C0  Bit 3 ORE: Overrun error")

    doc.set_toc(
        [
            [1, "6 Reset and clock control (RCC)", 1, 60],
            [2, "6.3.7 APB2 peripheral clock enable register (RCC_APB2ENR)", 1, 110],
            [1, "13 Advanced-control timers (TIM1)", 2, 210],
            [2, "13.4.1 Control register 1 (TIMx_CR1)", 2, 240],
            [1, "14 General-purpose timers (TIMx)", 3, 60],
            [2, "14.4.1 Control register 1 (TIMx_CR1)", 3, 90],
            [1, "25 USART", 4, 60],
            [2, "25.6.1 Status register (USART_SR)", 4, 90],
        ]
    )
    doc.save(pdf_path)
    doc.close()
    return pdf_path


def test_mixed_tokenizer_preserves_registers_and_cjk_bigrams() -> None:
    toks = tokenize_for_fts("RCC_APB2ENR 外设时钟使能 USART_SR_ORE")
    assert "rcc_apb2enr" in toks
    assert "apb2enr" in toks
    assert "usart_sr_ore" in toks
    assert "外设" in toks
    assert "使能" in toks

    fts_expr = build_fts_match_query("USART_SR ORE 时钟")
    assert '"usart_sr"' in fts_expr
    assert '"ore"' in fts_expr


def test_hybrid_rag_ingest_disambiguation_page_render_and_eval(tmp_path: Path) -> None:
    pdf_path = _create_sample_manual_pdf(tmp_path / "sample_rm.pdf")
    store = HybridKnowledgeStore(tmp_path / "knowledge")

    summary = store.ingest_pdf(chip_id="stm32f103", pdf_path=pdf_path, document_id="RM-TEST")
    assert summary.page_count == 4
    assert summary.chunk_count >= 4

    # Cross-page stitching: RCC_APB2ENR spans page 1 -> page 2 before TIM1 starts
    rcc_hits = store.search(chip_id="stm32f103", query="RCC_APB2ENR IOPAEN", top_k=3)
    assert len(rcc_hits) >= 1
    assert rcc_hits[0].register_name == "RCC_APB2ENR"
    assert rcc_hits[0].page_start == 1
    assert rcc_hits[0].page_end == 2
    assert "IOPAEN" in rcc_hits[0].content_markdown

    # Peripheral filter disambiguates TIM1 vs TIM2 for identical TIMx_CR1 register name
    tim1_hits = store.search(chip_id="stm32f103", query="TIMx_CR1", peripheral="TIM1", top_k=3)
    assert tim1_hits[0].peripheral == "TIM1"
    assert "ARPE" in tim1_hits[0].content_markdown

    tim2_hits = store.search(chip_id="stm32f103", query="TIMx_CR1", peripheral="TIM2", top_k=3)
    assert tim2_hits[0].peripheral == "TIM2"
    assert "CEN" in tim2_hits[0].content_markdown

    # Render PNG page preview
    png_bytes = store.render_page_png("stm32f103", page_num=4)
    assert png_bytes.startswith(b"\x89PNG")

    # Recall evaluation harness
    report = evaluate_recall(
        store=store,
        chip_id="stm32f103",
        cases=[
            RecallCase("T1", "RCC_APB2ENR USART1EN", ("RCC_APB2ENR", "USART1EN")),
            RecallCase("T2", "USART_SR ORE Overrun", ("USART_SR", "ORE")),
            RecallCase("T3", "TIMx_CR1 ARPE", ("ARPE",), peripheral="TIM1"),
        ],
        top_k=3,
    )
    assert report.top1_recall == 1.0
    assert report.top3_recall == 1.0
