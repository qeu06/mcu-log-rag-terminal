from __future__ import annotations

import re

from app.core.arch.base import (
    BaseArchDecoder,
    DecodedBitfield,
    DecodedRegister,
    FaultDecodeResult,
    PeripheralHit,
)
from app.core.chip_registry import ChipProfile

# ARMv7-M Architecture Reference Manual (DDI 0403E) bit definitions.
_CFSR_BITS: tuple[tuple[int, str, str, str], ...] = (
    # MMFSR [7:0]
    (0, "IACCVIOL", "MMFSR", "指令访问违例（从禁止执行或非法地址取指）"),
    (1, "DACCVIOL", "MMFSR", "数据访问违例（非法内存读写，若 MMARVALID=1 则 MMFAR 有效）"),
    (3, "MUNSTKERR", "MMFSR", "异常退出出栈时发生 MemManage 故障"),
    (4, "MSTKERR", "MMFSR", "异常响应入栈时发生 MemManage 故障（常见于栈溢出）"),
    (5, "MLSPERR", "MMFSR", "浮点惰性压栈期间发生 MemManage 故障"),
    (7, "MMARVALID", "MMFSR", "MMFAR 寄存器保存了有效的故障地址"),
    # BFSR [15:8]
    (8, "IBUSERR", "BFSR", "指令预取总线错误（通常与非法跳转或 Flash/总线配置异常有关）"),
    (9, "PRECISERR", "BFSR", "精确数据总线错误（入栈 PC 与 BFAR 精准指向出错访问）"),
    (10, "IMPRECISERR", "BFSR", "非精确数据总线错误（写缓冲异步报错，实际错误发生在前几条指令）"),
    (11, "UNSTKERR", "BFSR", "异常退出出栈时发生总线错误"),
    (12, "STKERR", "BFSR", "异常入栈时发生总线错误（常见于 SP 损坏或栈越界到非法地址）"),
    (13, "LSPERR", "BFSR", "浮点惰性状态保存期间发生总线错误"),
    (15, "BFARVALID", "BFSR", "BFAR 寄存器保存了导致精确总线错误的实际内存地址"),
    # UFSR [31:16]
    (16, "UNDEFINSTR", "UFSR", "执行了未定义指令（常见于函数指针跑飞、栈破坏或指令集不匹配）"),
    (17, "INVSTATE", "UFSR", "非法处理器状态（如 Thumb 位清零后跳转到 ARM 指令模式）"),
    (18, "INVPC", "UFSR", "异常返回 EXC_RETURN / PC 加载非法"),
    (19, "NOCP", "UFSR", "试图访问未开启或不存在的协处理器（如 FPU 未使能）"),
    (24, "UNALIGNED", "UFSR", "发生非对齐内存访问（且开启了 UNALIGN_TRP 或使用 LDM/STM/LDRD）"),
    (25, "DIVBYZERO", "UFSR", "发生除零操作（且 CCR.DIV_0_TRP=1 已使能除零捕获）"),
)

_HFSR_BITS: tuple[tuple[int, str, str, str], ...] = (
    (1, "VECTBL", "HFSR", "异常向量表读取阶段发生总线错误"),
    (30, "FORCED", "HFSR", "由可配置故障（BusFault/MemManage/UsageFault）升级触发的强制 HardFault"),
    (31, "DEBUGEVT", "HFSR", "调试事件（如未连接调试器时触发硬断点）引发的 HardFault"),
)

_DFSR_BITS: tuple[tuple[int, str, str, str], ...] = (
    (0, "HALTED", "DFSR", "调试器请求或单步触发暂停"),
    (1, "BKPT", "DFSR", "执行 BKPT 指令或命中硬件断点"),
    (2, "DWTTRAP", "DFSR", "命中 DWT 数据观察点"),
    (3, "VCATCH", "DFSR", "命中向量捕获事件"),
    (4, "EXTERNAL", "DFSR", "外部调试请求信号触发"),
)

_EXC_RETURN_MAP: dict[int, str] = {
    0xFFFFFFF1: "EXC_RETURN: 返回 Handler 模式并使用 MSP",
    0xFFFFFFF9: "EXC_RETURN: 返回 Thread 模式并使用 MSP",
    0xFFFFFFFD: "EXC_RETURN: 返回 Thread 模式并使用 PSP（常见于 RTOS 任务栈）",
    0xFFFFFFE1: "EXC_RETURN: 返回 Handler 模式并使用 MSP（含浮点帧）",
    0xFFFFFFE9: "EXC_RETURN: 返回 Thread 模式并使用 MSP（含浮点帧）",
    0xFFFFFFED: "EXC_RETURN: 返回 Thread 模式并使用 PSP（含浮点帧）",
}

_REG_NAMES = (
    "CFSR",
    "HFSR",
    "DFSR",
    "AFSR",
    "MMFAR",
    "BFAR",
    "PC",
    "LR",
    "SP",
    "MSP",
    "PSP",
    "PSR",
    "XPSR",
    "R0",
    "R1",
    "R2",
    "R3",
    "R12",
)

_REG_PATTERN = re.compile(
    r"\b(?:SCB->)?(" + "|".join(_REG_NAMES) + r")\s*(?:[:=])\s*(?:0x)?([0-9a-fA-F]{1,8})\b",
    re.IGNORECASE,
)

_ASSERT_PATTERN = re.compile(
    r"(?:assert_failed|assert_param|Wrong parameters value).*?(?:file\s+|at\s+)([^\s:,]+)(?:\s+on\s+line\s+|:)(\d+)",
    re.IGNORECASE,
)


def _decode_bitfields(
    value: int,
    spec: tuple[tuple[int, str, str, str], ...],
) -> tuple[DecodedBitfield, ...]:
    hits: list[DecodedBitfield] = []
    for bit, name, group, meaning in spec:
        if (value >> bit) & 0x1:
            hits.append(DecodedBitfield(bit=bit, name=name, group=group, meaning=meaning))
    return tuple(hits)


def _infer_fault_kind(
    registers: dict[str, int],
    matched_fault_name: str | None,
    has_assert: bool,
) -> str:
    if has_assert and "CFSR" not in registers and "HFSR" not in registers:
        return "AssertFailed"
    cfsr = registers.get("CFSR", 0)
    if cfsr & 0x0000FF00:
        return "BusFault"
    if cfsr & 0x000000FF:
        return "MemManageFault"
    if cfsr & 0xFFFF0000:
        return "UsageFault"
    if "HFSR" in registers:
        return "HardFault"
    return matched_fault_name or "FaultEvent"


class CortexMDecoder(BaseArchDecoder):
    """Deterministic bitwise register decoder for ARM Cortex-M cores."""

    def decode(
        self,
        lines: list[str],
        chip: ChipProfile,
        matched_fault_name: str | None = None,
    ) -> FaultDecodeResult:
        joined = "\n".join(lines)
        reg_values: dict[str, int] = {}
        for match in _REG_PATTERN.finditer(joined):
            name = match.group(1).upper()
            reg_values[name] = int(match.group(2), 16)

        assert_match = _ASSERT_PATTERN.search(joined)
        fault_kind = _infer_fault_kind(reg_values, matched_fault_name, assert_match is not None)

        decoded_regs: list[DecodedRegister] = []
        peripheral_hits: list[PeripheralHit] = []
        hints: list[str] = []
        query_tokens: list[str] = [chip.chip_id.upper(), fault_kind]

        cfsr = reg_values.get("CFSR")
        if cfsr is not None:
            cfsr_bits = _decode_bitfields(cfsr, _CFSR_BITS)
            decoded_regs.append(
                DecodedRegister(
                    name="CFSR",
                    raw_hex=f"0x{cfsr:08X}",
                    value=cfsr,
                    active_bits=cfsr_bits,
                )
            )
            query_tokens.extend(b.name for b in cfsr_bits)

        hfsr = reg_values.get("HFSR")
        if hfsr is not None:
            hfsr_bits = _decode_bitfields(hfsr, _HFSR_BITS)
            decoded_regs.append(
                DecodedRegister(
                    name="HFSR",
                    raw_hex=f"0x{hfsr:08X}",
                    value=hfsr,
                    active_bits=hfsr_bits,
                )
            )

        dfsr = reg_values.get("DFSR")
        if dfsr is not None:
            decoded_regs.append(
                DecodedRegister(
                    name="DFSR",
                    raw_hex=f"0x{dfsr:08X}",
                    value=dfsr,
                    active_bits=_decode_bitfields(dfsr, _DFSR_BITS),
                )
            )

        # Resolve faulting peripheral addresses only when validity bit is confirmed (or register explicitly printed).
        bfar_valid = bool(cfsr is not None and ((cfsr >> 15) & 0x1))
        mmar_valid = bool(cfsr is not None and ((cfsr >> 7) & 0x1))

        for addr_reg, is_valid in (("BFAR", bfar_valid), ("MMFAR", mmar_valid)):
            val = reg_values.get(addr_reg)
            if val is None:
                continue
            region = chip.resolve_address(val) if (is_valid or cfsr is None) else None
            note = (
                f"有效地址 -> 命中 {region.name} ({region.bus})"
                if region is not None
                else ("VALID=1 但未命中已知外设区间" if is_valid else "VALID=0（寄存器地址可能为陈旧值）")
            )
            decoded_regs.append(
                DecodedRegister(
                    name=addr_reg,
                    raw_hex=f"0x{val:08X}",
                    value=val,
                    note=note,
                )
            )
            if region is not None:
                peripheral_hits.append(
                    PeripheralHit(
                        source_register=addr_reg,
                        address_hex=f"0x{val:08X}",
                        region_name=region.name,
                        bus=region.bus,
                        description=region.description,
                    )
                )
                query_tokens.extend([region.name, region.bus, f"0x{val:08X}"])

        for reg_name in ("PC", "LR", "SP", "MSP", "PSP", "PSR", "XPSR", "R0", "R1", "R2", "R3", "R12", "AFSR"):
            val = reg_values.get(reg_name)
            if val is None:
                continue
            note = ""
            if reg_name == "LR" and val in _EXC_RETURN_MAP:
                note = _EXC_RETURN_MAP[val]
            elif reg_name in ("PC", "LR"):
                region = chip.resolve_address(val)
                if region is not None:
                    note = f"位于 {region.name} ({region.bus})"
            decoded_regs.append(
                DecodedRegister(
                    name=reg_name,
                    raw_hex=f"0x{val:08X}",
                    value=val,
                    note=note,
                )
            )

        self._append_diagnostic_hints(hints, cfsr, hfsr, peripheral_hits, assert_match)
        if not hints and matched_fault_name:
            hints.append(f"捕获异常标记 '{matched_fault_name}'，建议结合故障前上下文日志与芯片手册排查。")

        metadata: dict[str, str] = {}
        if assert_match:
            metadata["assert_file"] = assert_match.group(1)
            metadata["assert_line"] = assert_match.group(2)
            query_tokens.append(assert_match.group(1))

        # Deduplicate tokens while preserving order
        seen: set[str] = set()
        dedup_tokens = [tok for tok in query_tokens if not (tok in seen or seen.add(tok))]

        severity = "error" if fault_kind in ("AssertFailed", "WatchdogReset") else "critical"
        return FaultDecodeResult(
            arch=chip.schema.arch,
            fault_kind=fault_kind,
            severity=severity,
            registers=tuple(decoded_regs),
            peripheral_hits=tuple(peripheral_hits),
            summary_hints=tuple(hints),
            rag_query=" ".join(dedup_tokens),
            metadata=metadata,
        )

    @staticmethod
    def _append_diagnostic_hints(
        hints: list[str],
        cfsr: int | None,
        hfsr: int | None,
        peripheral_hits: list[PeripheralHit],
        assert_match: re.Match[str] | None,
    ) -> None:
        if cfsr is not None:
            if ((cfsr >> 9) & 0x1) and ((cfsr >> 15) & 0x1):
                if peripheral_hits:
                    hit = peripheral_hits[0]
                    hints.append(
                        f"PRECISERR + BFARVALID 置位，精确总线错误指向 {hit.region_name} ({hit.address_hex}, {hit.bus})；"
                        f"STM32 常见根因：访问 {hit.region_name} 寄存器前未开启对应 {hit.bus} 时钟使能或访问越界。"
                    )
                else:
                    hints.append("PRECISERR + BFARVALID 置位，精确数据总线访问了非法或未响应地址。")
            if (cfsr >> 10) & 0x1:
                hints.append("IMPRECISERR 置位：异步写缓冲总线错误，出错指令位于入栈 PC 前数条指令，建议临时禁用写缓冲（SCnSCB->ACTLR.DISDEFWBUF）精确定位。")
            if ((cfsr >> 12) & 0x1) or ((cfsr >> 4) & 0x1):
                hints.append("STKERR/MSTKERR 置位：异常入栈失败，高度怀疑主栈/任务栈溢出或 SP 指针指向非法地址。")
            if (cfsr >> 25) & 0x1:
                hints.append("DIVBYZERO 置位：发生整数除零（DIV_0_TRP 已开启）。")
            if (cfsr >> 16) & 0x1:
                hints.append("UNDEFINSTR 置位：执行非法指令，常见原因包括空/野函数指针调用、中断向量表损坏或栈破坏返回地址。")
        if hfsr is not None and ((hfsr >> 30) & 0x1):
            hints.append("HFSR.FORCED 置位：可配置故障（Bus/MemManage/Usage）因未使能或优先级问题升级为 HardFault。")
        if assert_match:
            hints.append(f"HAL/标准库参数断言失败：{assert_match.group(1)} 第 {assert_match.group(2)} 行。")
