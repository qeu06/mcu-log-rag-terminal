from __future__ import annotations

import time
from dataclasses import dataclass, field

from app.core.chip_registry import ChipProfile
from app.core.svd_parser import (
    ChipRegisterCatalog,
    SvdCatalogStore,
    SvdPeripheralDef,
    SvdRegisterDef,
)
from app.debug.swd_reader import OpenOcdSwdReader, parse_openocd_memory
from app.debug.tools_config import CommandRunner, default_runner

# Map GPIO port names to STM32F1/F4 RCC clock-enable bit prefixes
_RCC_CLOCK_BIT_ALIASES: dict[str, tuple[str, ...]] = {
    "GPIOA": ("IOPAEN", "GPIOAEN"),
    "GPIOB": ("IOPBEN", "GPIOBEN"),
    "GPIOC": ("IOPCEN", "GPIOCEN"),
    "GPIOD": ("IOPDEN", "GPIODEN"),
    "GPIOE": ("IOPEEN", "GPIOEEN"),
}


@dataclass(frozen=True)
class PeripheralFieldValue:
    name: str
    bit_range: str
    value: int
    value_hex: str
    meaning: str
    is_nonzero: bool


@dataclass(frozen=True)
class PeripheralRegisterReading:
    peripheral: str
    name: str
    address_hex: str
    raw_hex: str
    raw_value: int
    reset_hex: str
    differs_from_reset: bool
    description: str
    fields: tuple[PeripheralFieldValue, ...] = ()


@dataclass(frozen=True)
class PeripheralHealthAlert:
    severity: str  # "critical" | "warning" | "info"
    register_name: str
    field: str
    message: str


@dataclass
class PeripheralSnapshot:
    ok: bool
    chip_id: str
    peripheral: str
    mode: str = "swd"  # "swd" | "simulated"
    elapsed_ms: float = 0.0
    registers: list[PeripheralRegisterReading] = field(default_factory=list)
    health_alerts: list[PeripheralHealthAlert] = field(default_factory=list)
    summary_text: str = ""
    error: str | None = None


def _group_contiguous_words(addresses: list[int], max_gap_words: int = 4) -> list[tuple[int, int]]:
    """Coalesce nearby 32-bit register addresses into batched `mdw <start> <count>` runs."""
    if not addresses:
        return []
    uniq = sorted({addr & ~0x3 for addr in addresses})
    runs: list[tuple[int, int]] = []
    run_start = uniq[0]
    run_end = uniq[0]
    for addr in uniq[1:]:
        gap_words = (addr - run_end) // 4
        if gap_words <= max_gap_words and ((addr - run_start) // 4 + 1) <= 32:
            run_end = addr
        else:
            runs.append((run_start, (run_end - run_start) // 4 + 1))
            run_start = addr
            run_end = addr
    runs.append((run_start, (run_end - run_start) // 4 + 1))
    return runs


def _decode_register(
    periph: SvdPeripheralDef,
    reg: SvdRegisterDef,
    raw_value: int,
) -> PeripheralRegisterReading:
    decoded_fields: list[PeripheralFieldValue] = []
    for f in reg.fields:
        val = f.extract(raw_value)
        bit_range = (
            f"[{f.bit_offset}]"
            if f.bit_width == 1
            else f"[{f.bit_offset + f.bit_width - 1}:{f.bit_offset}]"
        )
        enum_label = f.enumerated_values.get(str(val), "")
        meaning = enum_label if enum_label else f.description
        decoded_fields.append(
            PeripheralFieldValue(
                name=f.name,
                bit_range=bit_range,
                value=val,
                value_hex=f"0x{val:X}",
                meaning=meaning,
                is_nonzero=(val != 0),
            )
        )
    abs_addr = periph.base_address + reg.address_offset
    return PeripheralRegisterReading(
        peripheral=periph.name,
        name=reg.name,
        address_hex=f"0x{abs_addr:08X}",
        raw_hex=f"0x{raw_value:08X}",
        raw_value=raw_value,
        reset_hex=f"0x{reg.reset_value:08X}",
        differs_from_reset=(raw_value != reg.reset_value),
        description=reg.description,
        fields=tuple(decoded_fields),
    )


def _field_map(reading: PeripheralRegisterReading | None) -> dict[str, int]:
    if reading is None:
        return {}
    return {f.name.upper(): f.value for f in reading.fields}


def _audit_peripheral_health(
    target_periph: str,
    readings: list[PeripheralRegisterReading],
) -> list[PeripheralHealthAlert]:
    """Deterministic hardware configuration & error-flag audit rules."""
    alerts: list[PeripheralHealthAlert] = []
    by_key: dict[tuple[str, str], PeripheralRegisterReading] = {
        (r.peripheral.upper(), r.name.upper()): r for r in readings
    }
    target_upper = target_periph.upper()

    # 1. RCC Clock-Gate Check (the #1 cause of silent STM32 peripheral failures)
    if target_upper != "RCC":
        candidate_bits = list(_RCC_CLOCK_BIT_ALIASES.get(target_upper, (f"{target_upper}EN",)))
        for r in readings:
            if r.peripheral.upper() != "RCC":
                continue
            if not r.name.upper().endswith("ENR"):
                continue
            for f in r.fields:
                if f.name.upper() in candidate_bits:
                    if f.value == 0:
                        alerts.append(
                            PeripheralHealthAlert(
                                severity="critical",
                                register_name=f"RCC_{r.name}",
                                field=f.name,
                                message=(
                                    f"外设时钟门控未开启：RCC_{r.name}.{f.name}=0，"
                                    f"未使能时钟前写入 {target_upper} 寄存器会被忽略或触发总线异常。"
                                ),
                            )
                        )
                    else:
                        alerts.append(
                            PeripheralHealthAlert(
                                severity="info",
                                register_name=f"RCC_{r.name}",
                                field=f.name,
                                message=f"RCC 时钟已开启（RCC_{r.name}.{f.name}=1）。",
                            )
                        )

    # 2. USART / UART rules
    if target_upper.startswith(("USART", "UART")):
        sr = _field_map(by_key.get((target_upper, "SR")))
        cr1 = _field_map(by_key.get((target_upper, "CR1")))
        brr_reg = by_key.get((target_upper, "BRR"))
        if cr1 and cr1.get("UE", 1) == 0:
            alerts.append(
                PeripheralHealthAlert(
                    severity="warning",
                    register_name=f"{target_upper}_CR1",
                    field="UE",
                    message=f"{target_upper}_CR1.UE=0，串口外设处于关闭状态，无法收发数据。",
                )
            )
        if brr_reg is not None and brr_reg.raw_value == 0:
            alerts.append(
                PeripheralHealthAlert(
                    severity="warning",
                    register_name=f"{target_upper}_BRR",
                    field="BRR",
                    message=f"{target_upper}_BRR=0x00000000，波特率分频未初始化。",
                )
            )
        if sr.get("ORE"):
            alerts.append(
                PeripheralHealthAlert(
                    severity="critical",
                    register_name=f"{target_upper}_SR",
                    field="ORE",
                    message=f"{target_upper}_SR.ORE=1（接收溢出错误），RXNE 未及时读取导致后续中断/DMA 接收可能停滞。",
                )
            )
        if sr.get("FE"):
            alerts.append(
                PeripheralHealthAlert(
                    severity="warning",
                    register_name=f"{target_upper}_SR",
                    field="FE",
                    message=f"{target_upper}_SR.FE=1（帧错误），请核对波特率、时钟树配置或线路噪声。",
                )
            )
        if sr.get("NE"):
            alerts.append(
                PeripheralHealthAlert(
                    severity="warning",
                    register_name=f"{target_upper}_SR",
                    field="NE",
                    message=f"{target_upper}_SR.NE=1（噪声错误），RX 引脚检测到干扰脉冲。",
                )
            )
        if sr.get("PE"):
            alerts.append(
                PeripheralHealthAlert(
                    severity="warning",
                    register_name=f"{target_upper}_SR",
                    field="PE",
                    message=f"{target_upper}_SR.PE=1（奇偶校验错误），请核对双方校验位与字长设置。",
                )
            )

    # 3. I2C rules
    if target_upper.startswith("I2C"):
        cr1 = _field_map(by_key.get((target_upper, "CR1")))
        sr1 = _field_map(by_key.get((target_upper, "SR1")))
        sr2 = _field_map(by_key.get((target_upper, "SR2")))
        if cr1 and cr1.get("PE", 1) == 0:
            alerts.append(
                PeripheralHealthAlert(
                    severity="warning",
                    register_name=f"{target_upper}_CR1",
                    field="PE",
                    message=f"{target_upper}_CR1.PE=0，I2C 外设未使能。",
                )
            )
        if sr2.get("BUSY"):
            alerts.append(
                PeripheralHealthAlert(
                    severity="critical",
                    register_name=f"{target_upper}_SR2",
                    field="BUSY",
                    message=f"{target_upper}_SR2.BUSY=1（总线忙/疑似 SDA 死锁），常见于从机拉低 SDA 或缺少上拉，建议执行 9 个 SCL 脉冲释放总线并置位 CR1.SWRST 复位外设。",
                )
            )
        if sr1.get("AF"):
            alerts.append(
                PeripheralHealthAlert(
                    severity="critical",
                    register_name=f"{target_upper}_SR1",
                    field="AF",
                    message=f"{target_upper}_SR1.AF=1（NACK 应答失败），请检查从机 7 位地址左移、供电及上拉电阻。",
                )
            )
        if sr1.get("BERR"):
            alerts.append(
                PeripheralHealthAlert(
                    severity="critical",
                    register_name=f"{target_upper}_SR1",
                    field="BERR",
                    message=f"{target_upper}_SR1.BERR=1（I2C 总线错误），检测到非法 START/STOP 条件。",
                )
            )
        if sr1.get("ARLO"):
            alerts.append(
                PeripheralHealthAlert(
                    severity="warning",
                    register_name=f"{target_upper}_SR1",
                    field="ARLO",
                    message=f"{target_upper}_SR1.ARLO=1（仲裁丢失），可能存在总线冲突或 SDA 短路到地。",
                )
            )

    # 4. SPI rules
    if target_upper.startswith("SPI"):
        cr1 = _field_map(by_key.get((target_upper, "CR1")))
        sr = _field_map(by_key.get((target_upper, "SR")))
        if cr1 and cr1.get("SPE", 1) == 0:
            alerts.append(
                PeripheralHealthAlert(
                    severity="warning",
                    register_name=f"{target_upper}_CR1",
                    field="SPE",
                    message=f"{target_upper}_CR1.SPE=0，SPI 外设未使能。",
                )
            )
        if sr.get("OVR"):
            alerts.append(
                PeripheralHealthAlert(
                    severity="critical",
                    register_name=f"{target_upper}_SR",
                    field="OVR",
                    message=f"{target_upper}_SR.OVR=1（SPI 接收溢出），DR 数据未在下一帧到来前读走。",
                )
            )
        if sr.get("MODF"):
            alerts.append(
                PeripheralHealthAlert(
                    severity="critical",
                    register_name=f"{target_upper}_SR",
                    field="MODF",
                    message=f"{target_upper}_SR.MODF=1（主模式 NSS 冲突），主模式使用软件管理片选时需同时置位 SSM=1 与 SSI=1。",
                )
            )

    # 5. TIM rules
    if target_upper.startswith("TIM"):
        cr1 = _field_map(by_key.get((target_upper, "CR1")))
        arr_reg = by_key.get((target_upper, "ARR"))
        if cr1 and cr1.get("CEN", 1) == 0:
            alerts.append(
                PeripheralHealthAlert(
                    severity="warning",
                    register_name=f"{target_upper}_CR1",
                    field="CEN",
                    message=f"{target_upper}_CR1.CEN=0，定时器计数器未启动。",
                )
            )
        if arr_reg is not None and arr_reg.raw_value == 0:
            alerts.append(
                PeripheralHealthAlert(
                    severity="warning",
                    register_name=f"{target_upper}_ARR",
                    field="ARR",
                    message=f"{target_upper}_ARR=0，自动重装载值为 0 会导致计数器无法正常递增或输出 PWM。",
                )
            )

    # 6. ADC rules
    if target_upper.startswith("ADC"):
        cr2 = _field_map(by_key.get((target_upper, "CR2")))
        if cr2 and cr2.get("ADON", 1) == 0:
            alerts.append(
                PeripheralHealthAlert(
                    severity="warning",
                    register_name=f"{target_upper}_CR2",
                    field="ADON",
                    message=f"{target_upper}_CR2.ADON=0，ADC 处于断电关闭状态。",
                )
            )

    return alerts


def format_peripheral_snapshot_text(snapshot: PeripheralSnapshot) -> str:
    """Format a live peripheral register readout as structured evidence for LLM & offline diagnosis."""
    lines = [
        f"芯片: {snapshot.chip_id.upper()} | 目标外设: {snapshot.peripheral} | 采集模式: {snapshot.mode.upper()} ({snapshot.elapsed_ms} ms)"
    ]
    if snapshot.health_alerts:
        lines.append("【确定性体检告警】")
        for alert in snapshot.health_alerts:
            lines.append(f"- [{alert.severity.upper()}] {alert.register_name}.{alert.field}: {alert.message}")
    lines.append("【实测寄存器与活跃位域】")
    for reg in snapshot.registers:
        active = [
            f"{f.name}{f.bit_range}={f.value_hex}" + (f"({f.meaning})" if f.meaning and len(f.meaning) <= 32 else "")
            for f in reg.fields
            if f.is_nonzero
        ]
        diff_tag = " [!=RESET]" if reg.differs_from_reset else ""
        bits_str = ", ".join(active) if active else "(全零)"
        lines.append(
            f"- {reg.peripheral}_{reg.name} @ {reg.address_hex} = {reg.raw_hex} (复位 {reg.reset_hex}){diff_tag}: {bits_str}"
        )
    return "\n".join(lines)


# Built-in hardware-accurate demo scenarios so users without ST-Link can test the full workflow
_SIMULATED_SCENARIOS: dict[str, tuple[str, dict[int, int]]] = {
    "i2c1_busy_hang": (
        "I2C1",
        {
            0x40021000: 0x03035383,  # RCC_CR: HSE+PLL ready
            0x40021004: 0x001D040A,  # RCC_CFGR: PLL 72MHz
            0x40021014: 0x00000014,  # RCC_AHBENR
            0x40021018: 0x0000000D,  # RCC_APB2ENR: AFIO + IOPA + IOPB
            0x4002101C: 0x00200000,  # RCC_APB1ENR: I2C1EN=1
            0x40021024: 0x0C000000,  # RCC_CSR
            0x40005400: 0x00000401,  # I2C1_CR1: PE=1, ACK=1
            0x40005404: 0x00000024,  # I2C1_CR2: FREQ=36MHz
            0x40005408: 0x00000000,  # I2C1_OAR1
            0x40005414: 0x00000500,  # I2C1_SR1: BERR=1 + AF=1
            0x40005418: 0x00000002,  # I2C1_SR2: BUSY=1 (SDA stuck low!)
            0x4000541C: 0x000000B4,  # I2C1_CCR: 100kHz
            0x40005420: 0x00000025,  # I2C1_TRISE
        },
    ),
    "usart1_no_clk": (
        "USART1",
        {
            0x40021000: 0x03035383,  # RCC_CR
            0x40021004: 0x001D040A,  # RCC_CFGR
            0x40021014: 0x00000014,  # RCC_AHBENR
            0x40021018: 0x00000005,  # RCC_APB2ENR: IOPAEN=1, AFIOEN=1, USART1EN=0 (FORGOT!)
            0x4002101C: 0x00000000,  # RCC_APB1ENR
            0x40021024: 0x0C000000,  # RCC_CSR
            0x40013800: 0x00000000,  # USART1_SR (reads 0 while clock gated)
            0x40013804: 0x00000000,  # USART1_DR
            0x40013808: 0x00000000,  # USART1_BRR = 0
            0x4001380C: 0x00000000,  # USART1_CR1: UE=0
            0x40013810: 0x00000000,  # USART1_CR2
            0x40013814: 0x00000000,  # USART1_CR3
        },
    ),
    "usart1_ore_error": (
        "USART1",
        {
            0x40021000: 0x03035383,
            0x40021004: 0x001D040A,
            0x40021014: 0x00000014,
            0x40021018: 0x00004005,  # RCC_APB2ENR: USART1EN=1, IOPAEN=1
            0x4002101C: 0x00000000,
            0x40021024: 0x0C000000,
            0x40013800: 0x000000EA,  # USART1_SR: TXE=1, TC=1, RXNE=1, ORE=1, FE=1
            0x40013804: 0x00000055,  # USART1_DR
            0x40013808: 0x00000271,  # USART1_BRR (115200 @ 72MHz)
            0x4001380C: 0x0000202C,  # USART1_CR1: UE=1, RXNEIE=1, TE=1, RE=1
            0x40013810: 0x00000000,
            0x40013814: 0x00000000,
        },
    ),
}


class PeripheralInspector:
    """Reads live MCU peripheral registers over OpenOCD SWD and audits them using CMSIS-SVD definitions."""

    def __init__(
        self,
        svd_store: SvdCatalogStore,
        swd_reader: OpenOcdSwdReader,
        runner: CommandRunner | None = None,
    ) -> None:
        self._svd = svd_store
        self._swd = swd_reader
        self._runner = runner or default_runner

    def list_inspectable_peripherals(self, chip_id: str) -> list[dict[str, object]]:
        catalog = self._svd.get(chip_id)
        if catalog is None:
            return []
        return [
            {
                "name": p.name,
                "base_address": f"0x{p.base_address:08X}",
                "group_name": p.group_name,
                "description": p.description,
                "register_count": len(p.registers),
            }
            for p in sorted(catalog.peripherals.values(), key=lambda x: x.base_address)
            if p.registers
        ]

    def inspect(
        self,
        chip: ChipProfile,
        peripheral_name: str,
        include_rcc: bool = True,
        resume_after: bool = True,
        simulate_scenario: str = "",
    ) -> PeripheralSnapshot:
        t0 = time.perf_counter()
        catalog = self._svd.get(chip.chip_id)
        if catalog is None:
            return PeripheralSnapshot(
                ok=False,
                chip_id=chip.chip_id,
                peripheral=peripheral_name,
                error=f"芯片 {chip.chip_id} 尚未导入 CMSIS-SVD 寄存器定义，请先在“芯片档案”导入 .svd 文件。",
            )

        scenario_key = simulate_scenario.strip().lower()
        mode = "swd"
        memory: dict[int, int] = {}

        if scenario_key:
            if scenario_key not in _SIMULATED_SCENARIOS:
                return PeripheralSnapshot(
                    ok=False,
                    chip_id=chip.chip_id,
                    peripheral=peripheral_name,
                    error=f"未知仿真体检场景: {simulate_scenario}",
                )
            sim_periph, sim_mem = _SIMULATED_SCENARIOS[scenario_key]
            peripheral_name = peripheral_name or sim_periph
            memory = dict(sim_mem)
            mode = "simulated"

        periph_lookup = {k.upper(): v for k, v in catalog.peripherals.items()}
        target = periph_lookup.get(peripheral_name.strip().upper())
        if target is None or not target.registers:
            return PeripheralSnapshot(
                ok=False,
                chip_id=chip.chip_id,
                peripheral=peripheral_name,
                error=f"芯片 {chip.chip_id} 的 SVD 目录中未找到外设 '{peripheral_name}' 的寄存器定义。",
            )

        targets: list[SvdPeripheralDef] = []
        if include_rcc and target.name.upper() != "RCC" and "RCC" in periph_lookup:
            targets.append(periph_lookup["RCC"])
        targets.append(target)

        if mode == "swd":
            base, err = self._swd.build_base_command(chip)
            if base is None:
                return PeripheralSnapshot(
                    ok=False,
                    chip_id=chip.chip_id,
                    peripheral=target.name,
                    error=err,
                )
            addrs = [p.base_address + r.address_offset for p in targets for r in p.registers]
            runs = _group_contiguous_words(addrs)
            cmd = base + ["-c", "init", "-c", "halt"]
            for start_addr, word_cnt in runs:
                cmd += ["-c", f"mdw 0x{start_addr:08X} {word_cnt}"]
            if resume_after:
                cmd += ["-c", "resume"]
            cmd += ["-c", "shutdown"]

            try:
                _, output = self._runner(cmd, 25.0)
            except Exception as exc:
                return PeripheralSnapshot(
                    ok=False,
                    chip_id=chip.chip_id,
                    peripheral=target.name,
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                    error=f"OpenOCD 启动失败: {exc}",
                )
            memory = parse_openocd_memory(output)
            if not memory:
                tail = "\n".join(output.strip().splitlines()[-8:])
                return PeripheralSnapshot(
                    ok=False,
                    chip_id=chip.chip_id,
                    peripheral=target.name,
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                    error=f"SWD 外设读取失败（请检查 ST-Link 接线或是否被 IDE 调试会话占用）:\n{tail}",
                )

        readings: list[PeripheralRegisterReading] = []
        for pdef in targets:
            for rdef in pdef.registers:
                abs_addr = pdef.base_address + rdef.address_offset
                raw_val = memory.get(abs_addr, rdef.reset_value if mode == "simulated" else None)
                if raw_val is None:
                    continue
                readings.append(_decode_register(pdef, rdef, raw_val))

        alerts = _audit_peripheral_health(target.name, readings)
        snapshot = PeripheralSnapshot(
            ok=True,
            chip_id=chip.chip_id,
            peripheral=target.name,
            mode=mode,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            registers=readings,
            health_alerts=alerts,
        )
        snapshot.summary_text = format_peripheral_snapshot_text(snapshot)
        return snapshot
