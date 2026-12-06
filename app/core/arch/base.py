from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from app.core.chip_registry import ChipProfile


@dataclass(frozen=True)
class DecodedBitfield:
    """Single active bit or bitfield inside a hardware status register."""

    bit: int
    name: str
    group: str
    meaning: str


@dataclass(frozen=True)
class DecodedRegister:
    """Parsed register value with bitfield expansion."""

    name: str
    raw_hex: str
    value: int
    active_bits: tuple[DecodedBitfield, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class PeripheralHit:
    """Hardware address resolved against a chip's peripheral memory map."""

    source_register: str
    address_hex: str
    region_name: str
    bus: str
    description: str


@dataclass(frozen=True)
class FaultDecodeResult:
    """Structured deterministic output from an architecture fault decoder."""

    arch: str
    fault_kind: str
    severity: str
    registers: tuple[DecodedRegister, ...] = ()
    peripheral_hits: tuple[PeripheralHit, ...] = ()
    summary_hints: tuple[str, ...] = ()
    rag_query: str = ""
    metadata: dict[str, str] = field(default_factory=dict)


class BaseArchDecoder(ABC):
    """Contract for architecture-specific fault register parsers (ARM, Xtensa, RISC-V, etc.)."""

    @abstractmethod
    def decode(
        self,
        lines: list[str],
        chip: ChipProfile,
        matched_fault_name: str | None = None,
    ) -> FaultDecodeResult:
        """Deterministically parse registers and addresses from a captured fault dump."""


class ArchDecoderRegistry:
    """Maps chip `arch` identifiers to deterministic decoder plugins."""

    def __init__(self) -> None:
        self._decoders: dict[str, BaseArchDecoder] = {}

    def register(self, arch: str, decoder: BaseArchDecoder) -> None:
        self._decoders[arch.lower()] = decoder

    def get(self, arch: str) -> BaseArchDecoder | None:
        return self._decoders.get(arch.lower())

    def supported_arches(self) -> list[str]:
        return sorted(self._decoders.keys())
