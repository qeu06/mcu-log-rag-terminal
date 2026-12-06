from __future__ import annotations

from dataclasses import dataclass

from app.rag.knowledge_store import HybridKnowledgeStore, SearchHit


@dataclass(frozen=True)
class RecallCase:
    case_id: str
    query: str
    expected_keywords: tuple[str, ...]
    peripheral: str | None = None
    expected_chapter_substr: str | None = None


@dataclass(frozen=True)
class RecallCaseResult:
    case_id: str
    query: str
    hit_rank: int | None  # 1-based rank if found in top_k, else None
    top_sections: tuple[str, ...]


@dataclass(frozen=True)
class RecallReport:
    chip_id: str
    total_cases: int
    top1_recall: float
    top3_recall: float
    top5_recall: float
    mrr: float
    results: tuple[RecallCaseResult, ...]


def _matches_case(hit: SearchHit, case: RecallCase) -> bool:
    if case.expected_chapter_substr and case.expected_chapter_substr not in hit.chapter:
        return False
    haystack = f"{hit.section} {hit.register_name} {hit.content_markdown}".upper()
    return all(kw.upper() in haystack for kw in case.expected_keywords)


def evaluate_recall(
    store: HybridKnowledgeStore,
    chip_id: str,
    cases: list[RecallCase],
    top_k: int = 5,
) -> RecallReport:
    """Measure Top-1, Top-3, Top-5 Recall and MRR across a benchmark suite."""
    results: list[RecallCaseResult] = []
    top1_hits = 0
    top3_hits = 0
    top5_hits = 0
    rr_sum = 0.0

    for case in cases:
        hits = store.search(
            chip_id=chip_id,
            query=case.query,
            peripheral=case.peripheral,
            top_k=top_k,
        )
        matched_rank: int | None = None
        for idx, hit in enumerate(hits, start=1):
            if _matches_case(hit, case):
                matched_rank = idx
                break

        if matched_rank is not None:
            if matched_rank <= 1:
                top1_hits += 1
            if matched_rank <= 3:
                top3_hits += 1
            if matched_rank <= 5:
                top5_hits += 1
            rr_sum += 1.0 / matched_rank

        results.append(
            RecallCaseResult(
                case_id=case.case_id,
                query=case.query,
                hit_rank=matched_rank,
                top_sections=tuple(f"{h.section} (P.{h.page_start})" for h in hits[:3]),
            )
        )

    n = max(1, len(cases))
    return RecallReport(
        chip_id=chip_id,
        total_cases=len(cases),
        top1_recall=top1_hits / n,
        top3_recall=top3_hits / n,
        top5_recall=top5_hits / n,
        mrr=rr_sum / n,
        results=tuple(results),
    )


STM32F103_BENCHMARK_CASES: list[RecallCase] = [
    RecallCase("Q01", "RCC_APB2ENR USART1EN 外设时钟使能", ("RCC_APB2ENR", "USART1EN")),
    RecallCase("Q02", "RCC_APB1ENR I2C1EN 时钟开启", ("RCC_APB1ENR", "I2C1EN")),
    RecallCase("Q03", "RCC_AHBENR DMA1EN SRAMEN", ("RCC_AHBENR", "DMA1EN")),
    RecallCase("Q04", "RCC_CSR IWDGRSTF 独立看门狗复位标志", ("RCC_CSR", "IWDGRSTF")),
    RecallCase("Q05", "USART_SR ORE 过载错误 RXNE", ("USART_SR", "ORE")),
    RecallCase("Q06", "USART_BRR 波特率 分数除数", ("USART_BRR",)),
    RecallCase("Q07", "USART_CR1 UE TE RE 串口使能", ("USART_CR1", "TE")),
    RecallCase("Q08", "TIM1 高级定时器 TIMx_CR1 ARPE", ("TIMx_CR1", "ARPE"), peripheral="TIM1", expected_chapter_substr="高级控制定时器"),
    RecallCase("Q09", "TIM2 通用定时器 TIMx_CR1 计数器使能 CEN", ("TIMx_CR1", "CEN"), peripheral="TIM2", expected_chapter_substr="通用定时器"),
    RecallCase("Q10", "TIMx_PSC 预分频器 分频系数", ("TIMx_PSC",), peripheral="TIM2"),
    RecallCase("Q11", "TIMx_DIER UIE 更新中断使能", ("TIMx_DIER", "UIE"), peripheral="TIM2"),
    RecallCase("Q12", "GPIOx_CRL CNF MODE 推挽输出 50MHz", ("GPIOx_CRL", "MODE")),
    RecallCase("Q13", "GPIOx_BSRR 端口位设置清除寄存器", ("GPIOx_BSRR",)),
    RecallCase("Q14", "AFIO_MAPR SWJ_CFG JTAG 复用重映射", ("AFIO_MAPR", "SWJ_CFG")),
    RecallCase("Q15", "EXTI_IMR 中断屏蔽寄存器", ("EXTI_IMR",)),
    RecallCase("Q16", "DMA_CCRx CIRC 循环模式 MINC 存储器增量", ("DMA_CCRx", "CIRC")),
    RecallCase("Q17", "ADC_CR2 ADON SWSTART 连续转换 CONT", ("ADC_CR2", "ADON")),
    RecallCase("Q18", "ADC_SMPR2 通道采样时间", ("ADC_SMPR2",)),
    RecallCase("Q19", "IWDG_KR 0xAAAA 0xCCCC 独立看门狗键值", ("IWDG_KR", "AAAA")),
    RecallCase("Q20", "WWDG_CR WDGA T6 窗口看门狗递减计数器", ("WWDG_CR", "WDGA")),
    RecallCase("Q21", "SPI_SR BSY TXE RXNE OVR", ("SPI_SR", "BSY")),
    RecallCase("Q22", "I2C_CR1 ACK START STOP SWRST", ("I2C_CR1", "SWRST")),
    RecallCase("Q23", "I2C_SR1 AF BERR ARLO 应答失败", ("I2C_SR1", "AF")),
    RecallCase("Q24", "BusFault PRECISERR RCC 0x40021000 外设时钟使能", ("RCC", "APB2"), peripheral="RCC"),
]
