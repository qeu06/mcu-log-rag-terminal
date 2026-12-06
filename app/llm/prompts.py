from __future__ import annotations

from app.core.pre_parser import FaultEvent
from app.rag.knowledge_store import SearchHit

SYSTEM_PROMPT = """你是一名资深嵌入式系统故障诊断专家（专精 ARM Cortex-M / STM32 / RTOS 与硬件外设底层）。
你的任务是基于【确定性预处理解码结果】、【故障前串口日志窗口】和【检索到的芯片官方参考手册片段】，给出严谨、可落地的诊断报告。

严格约束（必须遵守）：
1. 事实依据约束：所有寄存器位定义、偏移地址、复位值及页码引用，必须严格来自下方提供的【确定性预处理结果】或【芯片参考手册片段】，严禁编造手册中不存在的寄存器名、位号或页码！
2. 数值边界约束：不要自行对十六进制寄存器做主观臆测，直接采信确定性解码器给出的位域展开结果；若手册片段未覆盖某些硬件细节，请明确指出“当前召回片段未包含该细节”。
3. 强制页码溯源格式：在引用手册结论时，必须使用半角方括号页码格式 `[P.页码]`（例如 `[P.70]`、`[P.95]`、`[P.540]`），以便终端自动渲染为可点击原页跳转链接。
4. 强制按以下 4 个二级标题结构输出 Markdown：
   ## 1. 根因分析
   ## 2. 寄存器位域与外设偏差分析
   ## 3. 建议排查与修复代码 (C/HAL)
   ## 4. 参考手册出处页码
5. 若提供了【崩溃源码定位】，必须在根因分析中点名崩溃函数与 `文件名:行号`，并结合该行代码解释为何触发异常；修复代码应直接针对该行给出改法。
6. 若提供了【SWD 外设寄存器实时快照】，必须优先依据其中的确定性体检告警与活跃位域，对照手册指出缺失的时钟使能、配置错误或异常状态位，并给出可直接执行的 C/HAL 修复步骤。
"""


def _format_fault_block(fault: FaultEvent) -> str:
    res = fault.decode_result
    lines = [
        f"- 故障ID: {fault.fault_id} | 芯片: {fault.chip_id} | 架构: {res.arch} | 类型: {res.fault_kind}",
        f"- 确定性解码耗时: {fault.decode_latency_ms:.3f} ms",
    ]
    if res.summary_hints:
        lines.append("- 本地规则诊断线索:")
        for hint in res.summary_hints:
            lines.append(f"  - {hint}")
    if res.registers:
        lines.append("- 解码寄存器状态:")
        for reg in res.registers:
            bits_str = ", ".join(f"[{b.bit}]{b.group}.{b.name}({b.meaning})" for b in reg.active_bits)
            note_str = f" | {reg.note}" if reg.note else ""
            lines.append(f"  - {reg.name} = {reg.raw_hex}{note_str}" + (f" -> 置位位域: {bits_str}" if bits_str else ""))
    if res.peripheral_hits:
        lines.append("- 命中外设区间:")
        for hit in res.peripheral_hits:
            lines.append(
                f"  - {hit.source_register}={hit.address_hex} -> {hit.region_name} ({hit.bus}) {hit.description}"
            )
    if fault.dump_lines:
        lines.append("- 原始崩溃转储行:")
        lines.extend(f"  {ln}" for ln in fault.dump_lines)
    return "\n".join(lines)


def format_source_locations(fault: FaultEvent) -> str:
    """Render addr2line-resolved crash sites with C code snippets for the LLM."""
    blocks: list[str] = []
    for loc in fault.source_locations:
        header = f"- {loc.role} {loc.address_hex} -> `{loc.function}()` @ {loc.short_file}:{loc.line}"
        if loc.inlined_by:
            header += f"（内联于: {'; '.join(loc.inlined_by)}）"
        blocks.append(header)
        if loc.snippet:
            code = "\n".join(
                f"{'>>' if s.is_target else '  '} {s.line_no:4d} | {s.text}" for s in loc.snippet
            )
            blocks.append(f"```c\n{code}\n```")
    return "\n".join(blocks)


def _format_context_logs(fault: FaultEvent | None, raw_logs: list[str]) -> str:
    if fault is not None and fault.context_lines:
        formatted = [f"#{item.seq_id} [{item.direction}] {item.text}" for item in fault.context_lines]
        return "\n".join(formatted)
    if raw_logs:
        return "\n".join(raw_logs[-50:])
    return "(无额外串口上下文日志)"


def _format_manual_hits(hits: list[SearchHit]) -> str:
    if not hits:
        return "(当前未检索到已入库的芯片手册片段)"
    blocks: list[str] = []
    for idx, hit in enumerate(hits, start=1):
        page_tag = f"P.{hit.page_start}" if hit.page_start == hit.page_end else f"P.{hit.page_start}-{hit.page_end}"
        snippet = hit.content_markdown[:1600]
        blocks.append(
            f"### 证据片段 #{idx} [{page_tag}] | 外设: {hit.peripheral} | 章节: {hit.section}\n"
            f"{snippet}"
        )
    return "\n\n".join(blocks)


def build_diagnosis_messages(
    chip_id: str,
    question: str,
    hits: list[SearchHit],
    fault: FaultEvent | None = None,
    raw_logs: list[str] | None = None,
    project_macros: str = "",
    peripheral_snapshot: str = "",
) -> list[dict[str, str]]:
    """Assemble constrained diagnostic system + user messages."""
    sections: list[str] = [f"目标芯片: {chip_id.upper()}"]

    if question.strip():
        sections.append(f"## 用户诊断问题 / 关注点\n{question.strip()}")

    if fault is not None:
        sections.append(f"## 确定性预处理解码结果\n{_format_fault_block(fault)}")
        if fault.source_locations:
            sections.append(
                "## 崩溃源码定位（ELF + addr2line 确定性解析，`>>` 为崩溃行）\n"
                + format_source_locations(fault)
            )

    if peripheral_snapshot.strip():
        sections.append(f"## SWD 外设寄存器实时快照（CMSIS-SVD 确定性位域展开）\n```text\n{peripheral_snapshot.strip()}\n```")

    ctx_block = _format_context_logs(fault, raw_logs or [])
    sections.append(f"## 故障前串口日志上下文窗口\n```text\n{ctx_block}\n```")

    if project_macros.strip():
        sections.append(f"## 工程外设配置/宏定义片段\n```c\n{project_macros.strip()}\n```")

    sections.append(f"## 检索到的芯片参考手册片段（唯一合法手册依据）\n{_format_manual_hits(hits)}")

    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
    ]
