from __future__ import annotations

import shutil
from pathlib import Path

from app.core.chip_registry import ChipRegistry
from app.core.models import ChipProfileSchema


def test_stm32f103_profile_loads_and_maps_peripherals() -> None:
    profiles_dir = Path(__file__).resolve().parent.parent / "profiles" / "chips"
    registry = ChipRegistry(profiles_dir)

    profile = registry.get("stm32f103")
    assert profile is not None
    assert profile.schema.arch == "arm-cortex-m3"

    rcc = profile.resolve_address(0x40021000)
    assert rcc is not None
    assert rcc.name == "RCC"
    assert rcc.bus == "AHB"

    usart1 = profile.resolve_address(0x40013804)
    assert usart1 is not None
    assert usart1.name == "USART1"


def test_runtime_extensibility_for_other_chips(tmp_path: Path) -> None:
    src_dir = Path(__file__).resolve().parent.parent / "profiles" / "chips"
    tmp_profiles = tmp_path / "chips"
    shutil.copytree(src_dir, tmp_profiles)

    registry = ChipRegistry(tmp_profiles)
    assert registry.get("esp32s3") is None

    esp_schema = ChipProfileSchema.model_validate(
        {
            "chip_id": "esp32s3",
            "display_name": "ESP32-S3 (Xtensa LX7)",
            "vendor": "Espressif",
            "family": "ESP32-S3",
            "arch": "xtensa-lx7",
            "manual": {"document_id": "ESP32-S3-TRM", "title": "ESP32-S3 TRM"},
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
    )
    registry.register_profile(esp_schema, persist=True)

    reloaded = ChipRegistry(tmp_profiles)
    esp = reloaded.get("esp32s3")
    assert esp is not None
    assert esp.schema.arch == "xtensa-lx7"
    assert esp.resolve_address(0x60000020).name == "UART0"
