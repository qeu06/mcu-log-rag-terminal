from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from app.core.pre_parser import FaultEvent, FaultStore
from app.core.ring_buffer import LogRingBuffer
from app.llm.client import StreamDelta, stream_chat_completion
from app.llm.config_store import LlmConfigStore, LlmSettings
from app.llm.prompts import build_diagnosis_messages
from app.rag.knowledge_store import HybridKnowledgeStore, SearchHit


@dataclass(frozen=True)
class DiagnosisRequestSpec:
    chip_id: str
    fault_id: str | None = None
    question: str = ""
    selected_log: str = ""
    project_macros: str = ""
    peripheral_hint: str | None = None
    peripheral_snapshot: str = ""
    top_k: int = 4


ChatStreamer = Callable[[LlmSettings, list[dict[str, str]]], AsyncIterator[StreamDelta]]


def _hit_to_citation(hit: SearchHit) -> dict[str, object]:
    return {
        "chunk_id": hit.chunk_id,
        "chip_id": hit.chip_id,
        "section": hit.section,
        "peripheral": hit.peripheral,
        "register_name": hit.register_name,
        "page_start": hit.page_start,
        "page_end": hit.page_end,
        "rrf_score": hit.rrf_score,
        "bm25_rank": hit.bm25_rank,
        "vector_rank": hit.vector_rank,
    }


def _synthesize_offline_report(
    chip_id: str,
    question: str,
    fault: FaultEvent | None,
    hits: list[SearchHit],
    peripheral_snapshot: str = "",
) -> str:
    """
    Deterministic zero-API-key diagnostic synthesis grounded in Pre-Parser + Manual RAG.

    Allows offline testing and instant demos before configuring a DeepSeek API key.
    """
    parts: list[str] = []
    parts.append(
        "> 当前运行于 **离线确定性诊断兜底模式**（尚未填写 DeepSeek API Key 或主动选择了离线模式）。"
        "以下结论完全基于本地寄存器位域解码与芯片手册混合检索证据生成：\n"
    )

    # 1. Root cause
    parts.append("## 1. 根因分析")
    if fault is not None:
        res = fault.decode_result
        if res.summary_hints:
            for h in res.summary_hints:
                parts.append(f"- {h}")
        else:
            parts.append(f"- 检测到 `{res.fault_kind}` 异常事件，请结合外设状态寄存器与故障前日志检查。")
        if res.peripheral_hits:
            hit = res.peripheral_hits[0]
            page_ref = f" [P.{hits[0].page_start}]" if hits else ""
            parts.append(
                f"- 地址 `{hit.address_hex}` 落在 **{hit.region_name}** (`{hit.bus}` 总线, {hit.description})；"
                f"若访问该外设前未使能 RCC 时钟门控或发生了非法总线操作，Cortex-M3 将触发精确总线错误{page_ref}。"
            )
        for loc in fault.source_locations:
            target_line = next((s.text.strip() for s in loc.snippet if s.is_target), "")
            code_part = f"，该行代码为 `{target_line}`" if target_line else ""
            parts.append(
                f"- **源码定位（{loc.role}）**：`{loc.address_hex}` → `{loc.function}()` @ "
                f"`{loc.short_file}:{loc.line}`{code_part}。"
            )
        if fault.source_locations and fault.source_locations[0].snippet:
            loc = fault.source_locations[0]
            snippet = "\n".join(
                f"{'>>' if s.is_target else '  '} {s.line_no:4d} | {s.text}" for s in loc.snippet
            )
            parts.append(f"```c\n// {loc.short_file}\n{snippet}\n```")
    elif peripheral_snapshot.strip():
        parts.append("- 基于 **SWD 外设寄存器实时快照（CMSIS-SVD 解码）** 检出以下关键状态与告警：")
        for line in peripheral_snapshot.splitlines():
            stripped = line.strip()
            if stripped.startswith("- [CRITICAL]") or stripped.startswith("- [WARNING]"):
                parts.append(f"  {stripped}")
    else:
        parts.append(f"- 针对问题“{question or '选中串口日志排查'}”，已从 `{chip_id.upper()}` 参考手册召回相关寄存器说明。")

    # 2. Register bit analysis
    parts.append("\n## 2. 寄存器位域与外设偏差分析")
    if fault is not None and fault.decode_result.registers:
        for reg in fault.decode_result.registers:
            if reg.active_bits:
                bits_desc = "；".join(f"`{b.group}.{b.name}`(位{b.bit}): {b.meaning}" for b in reg.active_bits)
                parts.append(f"- **{reg.name} = `{reg.raw_hex}`**：{bits_desc}")
            elif reg.note:
                parts.append(f"- **{reg.name} = `{reg.raw_hex}`**：{reg.note}")
    else:
        if peripheral_snapshot.strip():
            parts.append("```text\n" + peripheral_snapshot.strip()[:1400] + "\n```")
        else:
            parts.append("- 当前请求未附带 Cortex-M 异常寄存器快照，请参考下方召回的芯片手册寄存器定义。")

    if hits:
        for h in hits[:2]:
            reg_label = f"`{h.register_name}`" if h.register_name else h.section
            offset_note = f"（偏移 `{h.offset_hex}`，复位值 `{h.reset_value}`）" if h.offset_hex else ""
            parts.append(f"- 关联手册小节：**{h.section}** {reg_label}{offset_note} `[P.{h.page_start}]`")

    # 3. Fix code
    parts.append("\n## 3. 建议排查与修复代码 (C/HAL)")
    periph = (
        fault.decode_result.peripheral_hits[0].region_name
        if fault and fault.decode_result.peripheral_hits
        else (hits[0].peripheral if hits else "RCC")
    )
    if periph == "RCC" or (fault and "PRECISERR" in fault.decode_result.rag_query):
        parts.append(
            "```c\n"
            "// 1. 访问任何外设寄存器前，务必先在 RCC_APB2ENR / RCC_APB1ENR / RCC_AHBENR 中开启对应时钟\n"
            "__HAL_RCC_USART1_CLK_ENABLE();  // 示例：开启 APB2 外设时钟\n"
            "__DSB();                        // 数据同步屏障，确保时钟稳定后再读写外设寄存器\n"
            "```"
        )
    elif fault and fault.decode_result.fault_kind == "UsageFault":
        parts.append(
            "```c\n"
            "// 在除法或状态机参数运算前增加防零与边界保护\n"
            "if (divisor == 0U) {\n"
            "    Error_Handler();\n"
            "}\n"
            "int32_t result = numerator / divisor;\n"
            "```"
        )
    else:
        parts.append(
            "```c\n"
            "// 建议检查外设初始化顺序、指针有效性及 assert_param 参数合法性\n"
            "assert_param(IS_FUNCTIONAL_STATE(NewState));\n"
            "```"
        )

    # 4. Page citations
    parts.append("\n## 4. 参考手册出处页码")
    if hits:
        for h in hits:
            page_txt = f"[P.{h.page_start}]" if h.page_start == h.page_end else f"[P.{h.page_start}] - [P.{h.page_end}]"
            parts.append(f"- **{h.section}**（外设 `{h.peripheral}`）：{page_txt}")
    else:
        parts.append("- 当前芯片尚未索引参考手册 PDF，请先在“手册 RAG”页导入手册。")

    return "\n".join(parts)


class RagDiagnostician:
    """Orchestrates Fault/Log context + Hybrid RAG retrieval + constrained DeepSeek streaming."""

    def __init__(
        self,
        config_store: LlmConfigStore,
        knowledge_store: HybridKnowledgeStore,
        fault_store: FaultStore,
        ring_buffer: LogRingBuffer,
        streamer: ChatStreamer | None = None,
        fault_enricher: Callable[[FaultEvent], FaultEvent] | None = None,
    ) -> None:
        self._config = config_store
        self._knowledge = knowledge_store
        self._faults = fault_store
        self._ring = ring_buffer
        self._streamer = streamer or stream_chat_completion
        self._enrich = fault_enricher

    def retrieve_evidence(self, spec: DiagnosisRequestSpec, fault: FaultEvent | None) -> tuple[list[SearchHit], str]:
        """Assemble targeted hybrid search query and merge deduplicated manual hits."""
        queries: list[tuple[str, str | None]] = []
        periph = spec.peripheral_hint

        if fault is not None:
            if not periph and fault.decode_result.peripheral_hits:
                periph = fault.decode_result.peripheral_hits[0].region_name
            if fault.decode_result.rag_query:
                queries.append((fault.decode_result.rag_query, periph))
            if periph == "RCC":
                queries.append(("RCC_APB2ENR RCC_APB1ENR 外设时钟使能", "RCC"))
            elif periph:
                queries.append((f"{periph} 控制寄存器 状态寄存器 时钟使能", periph))

        if spec.peripheral_snapshot.strip():
            snap_head = " ".join(spec.peripheral_snapshot.splitlines()[:6])[:240]
            queries.append((snap_head, periph))
            if periph:
                queries.append((f"{periph} 时钟使能 控制寄存器 状态寄存器", periph))
            if "RCC_" in spec.peripheral_snapshot:
                queries.append(("RCC_APB2ENR RCC_APB1ENR 外设时钟使能", "RCC"))

        user_q = " ".join(part for part in (spec.question.strip(), spec.selected_log.strip()[:160]) if part)
        if user_q:
            queries.append((user_q, spec.peripheral_hint))

        if not queries:
            queries.append((f"{spec.chip_id} 寄存器 复位", periph))

        merged: dict[str, SearchHit] = {}
        for q_text, q_periph in queries:
            for hit in self._knowledge.search(
                chip_id=spec.chip_id,
                query=q_text,
                peripheral=q_periph,
                top_k=spec.top_k,
            ):
                prev = merged.get(hit.chunk_id)
                if prev is None or hit.rrf_score > prev.rrf_score:
                    merged[hit.chunk_id] = hit

        ranked = sorted(merged.values(), key=lambda h: h.rrf_score, reverse=True)[: spec.top_k]
        return ranked, queries[0][0]

    async def stream_diagnosis(self, spec: DiagnosisRequestSpec) -> AsyncIterator[dict[str, object]]:
        """Yield structured streaming events: meta -> reasoning/token* -> done (or error)."""
        t0 = time.perf_counter()
        fault = self._faults.get(spec.fault_id) if spec.fault_id else None
        if fault is not None and self._enrich is not None:
            fault = await asyncio.to_thread(self._enrich, fault)
        raw_logs = [e.text for e in self._ring.tail(50)] if fault is None else []

        hits, primary_query = self.retrieve_evidence(spec, fault)
        mode = self._config.resolve_effective_mode()
        settings = self._config.get()

        yield {
            "type": "meta",
            "mode": mode,
            "model": settings.model if mode != "offline" else "deterministic-offline",
            "chip_id": spec.chip_id,
            "fault_id": fault.fault_id if fault else None,
            "query": primary_query,
            "citations": [_hit_to_citation(h) for h in hits],
        }

        ttft_ms: float | None = None
        if mode == "offline":
            report = _synthesize_offline_report(
                spec.chip_id,
                spec.question or spec.selected_log,
                fault,
                hits,
                peripheral_snapshot=spec.peripheral_snapshot,
            )
            ttft_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            # Emit in clean chunked lines so UI renders progressive streaming smoothly
            for line in report.splitlines(keepends=True):
                yield {"type": "token", "text": line}
                await asyncio.sleep(0.008)
        else:
            messages = build_diagnosis_messages(
                chip_id=spec.chip_id,
                question=spec.question or f"请诊断当前{'故障 ' + fault.fault_id if fault else '串口/外设状态'}",
                hits=hits,
                fault=fault,
                raw_logs=raw_logs if not spec.selected_log else [*raw_logs[-20:], spec.selected_log],
                project_macros=spec.project_macros,
                peripheral_snapshot=spec.peripheral_snapshot,
            )
            try:
                async for delta in self._streamer(settings, messages):
                    if ttft_ms is None:
                        ttft_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    yield {"type": delta.kind, "text": delta.text}
            except Exception as exc:
                yield {"type": "error", "message": str(exc)}
                return

        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        yield {
            "type": "done",
            "ttft_ms": ttft_ms if ttft_ms is not None else total_ms,
            "total_ms": total_ms,
        }
