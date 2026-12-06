from __future__ import annotations

import time
from pathlib import Path

from app.core.arch import CortexMDecoder, create_default_arch_registry
from app.core.chip_registry import ChipRegistry
from app.core.models import ChipProfileSchema
from app.core.pre_parser import FaultPreParser, FaultStore, PreParserWorker
from app.core.ring_buffer import LogRingBuffer


def _load_f103():
    profiles_dir = Path(__file__).resolve().parent.parent / "profiles" / "chips"
    registry = ChipRegistry(profiles_dir)
    profile = registry.get("stm32f103")
    assert profile is not None
    return profile


def test_cortex_m_decoder_busfault_preciserr_and_rcc_mapping() -> None:
    chip = _load_f103()
    decoder = CortexMDecoder()
    lines = [
        "!!! HardFault_Handler triggered !!!",
        "SCB->HFSR = 0x40000000",
        "SCB->CFSR = 0x00008200",
        "SCB->BFAR = 0x40021000",
        "LR=0x08001A45 PC=0x08001B12 PSR=0x61000000",
    ]
    res = decoder.decode(lines, chip, matched_fault_name="HardFault")

    assert res.fault_kind == "BusFault"
    assert res.severity == "critical"

    regs = {r.name: r for r in res.registers}
    assert [b.name for b in regs["CFSR"].active_bits] == ["PRECISERR", "BFARVALID"]
    assert [b.name for b in regs["HFSR"].active_bits] == ["FORCED"]
    assert len(res.peripheral_hits) == 1
    assert res.peripheral_hits[0].region_name == "RCC"
    assert res.peripheral_hits[0].bus == "AHB"
    assert "RCC" in res.rag_query
    assert "PRECISERR" in res.rag_query
    assert "0x40021000" in res.rag_query


def test_cortex_m_decoder_respects_bfarvalid_zero_and_exc_return() -> None:
    chip = _load_f103()
    decoder = CortexMDecoder()
    lines = [
        "SCB->CFSR = 0x02000400",  # IMPRECISERR (bit 10) + DIVBYZERO (bit 25), BFARVALID=0
        "SCB->BFAR = 0x40021000",
        "LR=0xFFFFFFFD PC=0x08002498",
    ]
    res = decoder.decode(lines, chip)
    regs = {r.name: r for r in res.registers}

    assert "BFARVALID" not in [b.name for b in regs["CFSR"].active_bits]
    assert "DIVBYZERO" in [b.name for b in regs["CFSR"].active_bits]
    assert "IMPRECISERR" in [b.name for b in regs["CFSR"].active_bits]
    # Unvalidated BFAR must not emit false peripheral hit
    assert res.peripheral_hits == ()
    assert "VALID=0" in regs["BFAR"].note
    assert "EXC_RETURN" in regs["LR"].note and "PSP" in regs["LR"].note


def test_cortex_m_decoder_parses_hal_assert() -> None:
    chip = _load_f103()
    decoder = CortexMDecoder()
    lines = [
        "[ERR][HAL] assert_failed triggered",
        "Wrong parameters value: file Core/Src/stm32f1xx_hal_gpio.c on line 218",
    ]
    res = decoder.decode(lines, chip, matched_fault_name="AssertFailed")
    assert res.fault_kind == "AssertFailed"
    assert res.metadata["assert_file"] == "Core/Src/stm32f1xx_hal_gpio.c"
    assert res.metadata["assert_line"] == "218"


def test_preparser_worker_captures_50_line_context_and_stale_halt() -> None:
    chip = _load_f103()
    ring = LogRingBuffer(capacity=1000)
    store = FaultStore()
    parser = FaultPreParser(
        ring_buffer=ring,
        arch_registry=create_default_arch_registry(),
        fault_store=store,
        context_window_lines=50,
        collect_timeout_ms=10,
    )
    worker = PreParserWorker(ring_buffer=ring, pre_parser=parser, get_active_chip=lambda: chip)

    for idx in range(70):
        ring.append("RX", f"[INFO] normal tick {idx}")

    ring.append("RX", "!!! HardFault_Handler triggered !!!")
    ring.append("RX", "SCB->CFSR = 0x00008200")
    ring.append("RX", "SCB->BFAR = 0x40013804")  # USART1

    # Not finalized yet until either unrelated line or stale timeout
    assert worker.process_once(force_flush=False) == []
    time.sleep(0.02)
    events = worker.process_once(force_flush=False)

    assert len(events) == 1
    ev = events[0]
    assert ev.decode_result.fault_kind == "BusFault"
    assert ev.decode_result.peripheral_hits[0].region_name == "USART1"
    assert len(ev.context_lines) == 50
    assert ev.context_lines[-1].text == "!!! HardFault_Handler triggered !!!"
    assert ev.context_lines[0].text == "[INFO] normal tick 21"
    assert ev.decode_latency_ms < 50.0


def test_preparser_graceful_fallback_for_custom_unregistered_arch(tmp_path: Path) -> None:
    registry = ChipRegistry(tmp_path / "chips")
    esp_chip = registry.register_profile(
        ChipProfileSchema.model_validate(
            {
                "chip_id": "esp32s3",
                "display_name": "ESP32-S3",
                "arch": "xtensa-lx7",
                "fault_patterns": [
                    {
                        "name": "GuruMeditation",
                        "severity": "critical",
                        "pattern": "Guru Meditation Error",
                    }
                ],
                "memory_map": [
                    {
                        "name": "UART0",
                        "start": "0x60000000",
                        "end": "0x60000FFF",
                        "bus": "APB",
                    }
                ],
            }
        ),
        persist=False,
    )
    ring = LogRingBuffer(capacity=100)
    store = FaultStore()
    parser = FaultPreParser(
        ring_buffer=ring,
        arch_registry=create_default_arch_registry(),
        fault_store=store,
    )
    event = parser.analyze_standalone(
        "Guru Meditation Error: Core 0 panic'ed (LoadProhibited) EXCVADDR=0x60000020",
        esp_chip,
    )
    assert event.decode_result.fault_kind == "GuruMeditation"
    assert event.decode_result.peripheral_hits[0].region_name == "UART0"


def test_boot_banner_with_test_busfault_command_does_not_false_trigger() -> None:
    chip = _load_f103()
    ring = LogRingBuffer(capacity=100)
    store = FaultStore()
    parser = FaultPreParser(
        ring_buffer=ring,
        arch_registry=create_default_arch_registry(),
        fault_store=store,
        collect_timeout_ms=10,
    )
    worker = PreParserWorker(ring_buffer=ring, pre_parser=parser, get_active_chip=lambda: chip)
    ring.append(
        "RX",
        "[INFO][BOOT] STM32F103 FaultProbe ready. Commands: PING | TEST_BUSFAULT | TEST_DIV0 | TEST_I2C_HANG",
    )
    assert worker.process_once(force_flush=True) == []
    assert store.list_recent() == []
