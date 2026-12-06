"""Pluggable CPU architecture register decoders."""

from app.core.arch.base import (
    ArchDecoderRegistry,
    BaseArchDecoder,
    DecodedBitfield,
    DecodedRegister,
    FaultDecodeResult,
    PeripheralHit,
)
from app.core.arch.cortex_m import CortexMDecoder


def create_default_arch_registry() -> ArchDecoderRegistry:
    """Instantiate the architecture decoder registry with built-in MCU decoders."""
    registry = ArchDecoderRegistry()
    cortex_m = CortexMDecoder()
    for arch_name in (
        "arm-cortex-m0",
        "arm-cortex-m0plus",
        "arm-cortex-m3",
        "arm-cortex-m4",
        "arm-cortex-m7",
        "arm-cortex-m33",
    ):
        registry.register(arch_name, cortex_m)
    return registry


__all__ = [
    "ArchDecoderRegistry",
    "BaseArchDecoder",
    "CortexMDecoder",
    "DecodedBitfield",
    "DecodedRegister",
    "FaultDecodeResult",
    "PeripheralHit",
    "create_default_arch_registry",
]
