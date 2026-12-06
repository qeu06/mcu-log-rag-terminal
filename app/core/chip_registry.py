from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from app.core.models import ChipProfileSchema, ChipSummary


@dataclass(frozen=True)
class CompiledFaultPattern:
    name: str
    severity: str
    regex: re.Pattern[str]
    description: str


@dataclass(frozen=True)
class MemoryRegion:
    name: str
    start_addr: int
    end_addr: int
    bus: str
    description: str

    def contains(self, address: int) -> bool:
        return self.start_addr <= address <= self.end_addr


@dataclass(frozen=True)
class ChipProfile:
    schema: ChipProfileSchema
    fault_patterns: tuple[CompiledFaultPattern, ...]
    memory_regions: tuple[MemoryRegion, ...]

    @property
    def chip_id(self) -> str:
        return self.schema.chip_id

    def resolve_address(self, address: int) -> MemoryRegion | None:
        """Map a 32-bit peripheral/memory address to a chip memory region."""
        for region in self.memory_regions:
            if region.contains(address):
                return region
        return None

    def to_summary(self) -> ChipSummary:
        return ChipSummary(
            chip_id=self.schema.chip_id,
            display_name=self.schema.display_name,
            vendor=self.schema.vendor,
            family=self.schema.family,
            arch=self.schema.arch,
            manual_document_id=self.schema.manual.document_id,
            fault_pattern_count=len(self.fault_patterns),
            memory_region_count=len(self.memory_regions),
        )


def _compile_profile(schema: ChipProfileSchema) -> ChipProfile:
    patterns = tuple(
        CompiledFaultPattern(
            name=item.name,
            severity=item.severity,
            regex=re.compile(item.pattern, re.IGNORECASE),
            description=item.description,
        )
        for item in schema.fault_patterns
    )
    regions = tuple(
        MemoryRegion(
            name=item.name,
            start_addr=int(item.start, 16),
            end_addr=int(item.end, 16),
            bus=item.bus,
            description=item.description,
        )
        for item in schema.memory_map
    )
    return ChipProfile(schema=schema, fault_patterns=patterns, memory_regions=regions)


class ChipRegistry:
    """Dynamic plugin registry for declarative chip profiles under profiles/chips/*.json."""

    def __init__(self, profiles_dir: Path) -> None:
        self._profiles_dir = profiles_dir
        self._lock = threading.RLock()
        self._profiles: dict[str, ChipProfile] = {}
        self.reload()

    def reload(self) -> int:
        """Reload all JSON chip definitions from the profiles directory."""
        loaded: dict[str, ChipProfile] = {}
        if self._profiles_dir.exists():
            for path in sorted(self._profiles_dir.glob("*.json")):
                raw = json.loads(path.read_text(encoding="utf-8"))
                schema = ChipProfileSchema.model_validate(raw)
                loaded[schema.chip_id] = _compile_profile(schema)
        with self._lock:
            self._profiles = loaded
            return len(self._profiles)

    def register_profile(self, schema: ChipProfileSchema, persist: bool = True) -> ChipProfile:
        """Validate, compile, and optionally persist a new chip profile at runtime."""
        compiled = _compile_profile(schema)
        if persist:
            self._profiles_dir.mkdir(parents=True, exist_ok=True)
            target = self._profiles_dir / f"{schema.chip_id}.json"
            target.write_text(
                json.dumps(schema.model_dump(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        with self._lock:
            self._profiles[schema.chip_id] = compiled
        return compiled

    def list_summaries(self) -> list[ChipSummary]:
        with self._lock:
            return [profile.to_summary() for profile in self._profiles.values()]

    def get(self, chip_id: str) -> ChipProfile | None:
        with self._lock:
            return self._profiles.get(chip_id)
