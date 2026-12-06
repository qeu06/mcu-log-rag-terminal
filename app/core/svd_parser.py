from __future__ import annotations

import json
import re
import threading
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.core.models import (
    ChipProfileSchema,
    DebugProbeSpec,
    FaultPatternSpec,
    ManualMetadataSpec,
    MemoryRegionSpec,
)

_BIT_RANGE_RE = re.compile(r"\[(\d+)\s*:\s*(\d+)\]")

_CPU_ARCH_MAP: dict[str, str] = {
    "CM0": "arm-cortex-m0",
    "CM0PLUS": "arm-cortex-m0+",
    "CM0+": "arm-cortex-m0+",
    "CM1": "arm-cortex-m1",
    "CM3": "arm-cortex-m3",
    "CM4": "arm-cortex-m4",
    "CM7": "arm-cortex-m7",
    "CM23": "arm-cortex-m23",
    "CM33": "arm-cortex-m33",
    "CM55": "arm-cortex-m55",
}

_OPENOCD_TARGET_RULES: tuple[tuple[str, str], ...] = (
    ("STM32F0", "target/stm32f0x.cfg"),
    ("STM32F1", "target/stm32f1x.cfg"),
    ("STM32F2", "target/stm32f2x.cfg"),
    ("STM32F3", "target/stm32f3x.cfg"),
    ("STM32F4", "target/stm32f4x.cfg"),
    ("STM32F7", "target/stm32f7x.cfg"),
    ("STM32G0", "target/stm32g0x.cfg"),
    ("STM32G4", "target/stm32g4x.cfg"),
    ("STM32H7", "target/stm32h7x.cfg"),
    ("STM32L0", "target/stm32l0.cfg"),
    ("STM32L1", "target/stm32l1.cfg"),
    ("STM32L4", "target/stm32l4x.cfg"),
    ("STM32WB", "target/stm32wbx.cfg"),
    ("STM32WL", "target/stm32wlx.cfg"),
    ("GD32F1", "target/stm32f1x.cfg"),
    ("GD32F3", "target/stm32f1x.cfg"),
    ("GD32F4", "target/stm32f4x.cfg"),
    ("NRF52", "target/nrf52.cfg"),
    ("RP2040", "target/rp2040.cfg"),
)

_DEFAULT_CORTEX_M_PATTERNS: tuple[FaultPatternSpec, ...] = (
    FaultPatternSpec(
        name="HardFault",
        severity="critical",
        pattern=r"(?<![A-Za-z0-9_])(HardFault(?:_Handler)?|Hard\s+Fault)",
        description="Cortex-M unrecoverable or escalated fault exception",
    ),
    FaultPatternSpec(
        name="BusFault",
        severity="critical",
        pattern=r"(?<![A-Za-z0-9_])(BusFault(?:_Handler)?|Bus\s+Fault)",
        description="Memory access or bus transaction fault (AHB/APB)",
    ),
    FaultPatternSpec(
        name="MemManageFault",
        severity="critical",
        pattern=r"(?<![A-Za-z0-9_])(MemManage(?:_Handler)?|MemFault|MPU\s+Fault)",
        description="Memory protection or illegal instruction/data fetch",
    ),
    FaultPatternSpec(
        name="UsageFault",
        severity="critical",
        pattern=r"(?<![A-Za-z0-9_])(UsageFault(?:_Handler)?|Usage\s+Fault)",
        description="Undefined instruction, unaligned access, or divide-by-zero",
    ),
    FaultPatternSpec(
        name="AssertFailed",
        severity="error",
        pattern=r"(?<![A-Za-z0-9_])(assert_failed|assert_param|Error_Handler|ASSERT\s+FAILED)",
        description="HAL/SPL parameter assertion or fatal error handler",
    ),
    FaultPatternSpec(
        name="WatchdogReset",
        severity="warning",
        pattern=r"(?<![A-Za-z0-9_])(Watchdog\s+Reset|IWDGRSTF|WWDGRSTF)",
        description="Independent or window watchdog timeout reset",
    ),
)


def _clean_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _parse_int(text: str | None, default: int = 0) -> int:
    if not text:
        return default
    raw = text.strip()
    if raw.startswith("#"):
        # SVD binary literal e.g. #1010
        return int(raw[1:].replace("x", "0").replace("X", "0"), 2)
    return int(raw, 0)


def _slugify_chip_id(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip().lower()).strip("_")
    return cleaned or "custom_mcu"


def infer_openocd_target(device_name: str) -> str:
    upper = device_name.upper()
    for prefix, target in _OPENOCD_TARGET_RULES:
        if upper.startswith(prefix):
            return target
    return ""


def _infer_bus(base_addr: int, group_name: str) -> str:
    if 0x40000000 <= base_addr < 0x40010000:
        return "APB1"
    if 0x40010000 <= base_addr < 0x40018000:
        return "APB2"
    if 0x40018000 <= base_addr < 0x60000000:
        return "AHB"
    if 0xE0000000 <= base_addr <= 0xE00FFFFF:
        return "PPB/Core"
    return group_name or "Peripheral"


def _infer_family(device_name: str) -> str:
    m = re.match(r"^([A-Za-z]+\d+[A-Za-z]\d)", device_name)
    if m:
        return m.group(1).upper()
    return device_name[:8].upper()


@dataclass(frozen=True)
class SvdFieldDef:
    name: str
    bit_offset: int
    bit_width: int
    description: str = ""
    enumerated_values: dict[str, str] = field(default_factory=dict)

    @property
    def mask(self) -> int:
        return ((1 << self.bit_width) - 1) << self.bit_offset

    def extract(self, reg_value: int) -> int:
        return (reg_value >> self.bit_offset) & ((1 << self.bit_width) - 1)


@dataclass(frozen=True)
class SvdRegisterDef:
    name: str
    address_offset: int
    size: int = 32
    reset_value: int = 0
    access: str = "read-write"
    description: str = ""
    fields: tuple[SvdFieldDef, ...] = ()


@dataclass(frozen=True)
class SvdPeripheralDef:
    name: str
    base_address: int
    size: int = 0x400
    group_name: str = ""
    description: str = ""
    registers: tuple[SvdRegisterDef, ...] = ()


@dataclass(frozen=True)
class ChipRegisterCatalog:
    chip_id: str
    device_name: str
    vendor: str
    arch: str
    source_file: str
    peripherals: dict[str, SvdPeripheralDef]

    @property
    def register_count(self) -> int:
        return sum(len(p.registers) for p in self.peripherals.values())

    @property
    def field_count(self) -> int:
        return sum(len(r.fields) for p in self.peripherals.values() for r in p.registers)

    def to_dict(self) -> dict[str, object]:
        return {
            "chip_id": self.chip_id,
            "device_name": self.device_name,
            "vendor": self.vendor,
            "arch": self.arch,
            "source_file": self.source_file,
            "peripherals": {
                name: {
                    "name": p.name,
                    "base_address": p.base_address,
                    "size": p.size,
                    "group_name": p.group_name,
                    "description": p.description,
                    "registers": [
                        {
                            "name": r.name,
                            "address_offset": r.address_offset,
                            "size": r.size,
                            "reset_value": r.reset_value,
                            "access": r.access,
                            "description": r.description,
                            "fields": [asdict(f) for f in r.fields],
                        }
                        for r in p.registers
                    ],
                }
                for name, p in self.peripherals.items()
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ChipRegisterCatalog:
        raw_periphs = data.get("peripherals", {})
        peripherals: dict[str, SvdPeripheralDef] = {}
        if isinstance(raw_periphs, dict):
            for name, pdata in raw_periphs.items():
                if not isinstance(pdata, dict):
                    continue
                regs: list[SvdRegisterDef] = []
                for rdata in pdata.get("registers", []):
                    fields = tuple(
                        SvdFieldDef(
                            name=str(f["name"]),
                            bit_offset=int(f["bit_offset"]),
                            bit_width=int(f["bit_width"]),
                            description=str(f.get("description", "")),
                            enumerated_values=dict(f.get("enumerated_values", {})),
                        )
                        for f in rdata.get("fields", [])
                    )
                    regs.append(
                        SvdRegisterDef(
                            name=str(rdata["name"]),
                            address_offset=int(rdata["address_offset"]),
                            size=int(rdata.get("size", 32)),
                            reset_value=int(rdata.get("reset_value", 0)),
                            access=str(rdata.get("access", "read-write")),
                            description=str(rdata.get("description", "")),
                            fields=fields,
                        )
                    )
                peripherals[str(name)] = SvdPeripheralDef(
                    name=str(pdata["name"]),
                    base_address=int(pdata["base_address"]),
                    size=int(pdata.get("size", 0x400)),
                    group_name=str(pdata.get("group_name", "")),
                    description=str(pdata.get("description", "")),
                    registers=tuple(regs),
                )
        return cls(
            chip_id=str(data["chip_id"]),
            device_name=str(data.get("device_name", data["chip_id"])),
            vendor=str(data.get("vendor", "Generic")),
            arch=str(data.get("arch", "arm-cortex-m3")),
            source_file=str(data.get("source_file", "")),
            peripherals=peripherals,
        )


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _find_child(elem: ET.Element, name: str) -> ET.Element | None:
    for child in elem:
        if _strip_ns(child.tag) == name:
            return child
    return None


def _child_text(elem: ET.Element, name: str, default: str = "") -> str:
    child = _find_child(elem, name)
    return _clean_text(child.text) if child is not None and child.text else default


def _parse_field(field_el: ET.Element) -> SvdFieldDef | None:
    name = _child_text(field_el, "name")
    if not name:
        return None
    bit_offset = 0
    bit_width = 1
    bit_range = _child_text(field_el, "bitRange")
    if bit_range:
        m = _BIT_RANGE_RE.search(bit_range)
        if m:
            msb, lsb = int(m.group(1)), int(m.group(2))
            bit_offset = min(msb, lsb)
            bit_width = abs(msb - lsb) + 1
    elif _find_child(field_el, "lsb") is not None and _find_child(field_el, "msb") is not None:
        lsb = _parse_int(_child_text(field_el, "lsb"), 0)
        msb = _parse_int(_child_text(field_el, "msb"), lsb)
        bit_offset = min(lsb, msb)
        bit_width = abs(msb - lsb) + 1
    else:
        bit_offset = _parse_int(_child_text(field_el, "bitOffset"), 0)
        bit_width = max(1, _parse_int(_child_text(field_el, "bitWidth"), 1))

    enums: dict[str, str] = {}
    enum_parent = _find_child(field_el, "enumeratedValues")
    if enum_parent is not None:
        for ev in enum_parent:
            if _strip_ns(ev.tag) != "enumeratedValue":
                continue
            val_txt = _child_text(ev, "value")
            ev_name = _child_text(ev, "name")
            ev_desc = _child_text(ev, "description")
            if val_txt and not val_txt.lower().startswith("x"):
                try:
                    val_int = _parse_int(val_txt)
                    enums[str(val_int)] = f"{ev_name}: {ev_desc}" if ev_name and ev_desc else (ev_name or ev_desc)
                except ValueError:
                    pass

    return SvdFieldDef(
        name=name,
        bit_offset=bit_offset,
        bit_width=bit_width,
        description=_child_text(field_el, "description"),
        enumerated_values=enums,
    )


def _parse_registers_container(container: ET.Element, default_size: int, default_reset: int, prefix: str = "", base_offset: int = 0) -> list[SvdRegisterDef]:
    regs: list[SvdRegisterDef] = []
    for child in container:
        tag = _strip_ns(child.tag)
        if tag == "cluster":
            cname = _child_text(child, "name")
            coff = _parse_int(_child_text(child, "addressOffset"), 0)
            regs.extend(
                _parse_registers_container(
                    child,
                    default_size=default_size,
                    default_reset=default_reset,
                    prefix=f"{prefix}{cname}_" if cname else prefix,
                    base_offset=base_offset + coff,
                )
            )
            continue
        if tag != "register":
            continue
        rname = _child_text(child, "name")
        if not rname:
            continue
        # Normalize array placeholders like CH[%s] -> CH0
        rname = rname.replace("[%s]", "0").replace("%s", "0")
        offset = base_offset + _parse_int(_child_text(child, "addressOffset"), 0)
        size = _parse_int(_child_text(child, "size"), default_size)
        reset_val = _parse_int(_child_text(child, "resetValue"), default_reset)
        access = _child_text(child, "access", "read-write")
        desc = _child_text(child, "description")

        fields_list: list[SvdFieldDef] = []
        fields_el = _find_child(child, "fields")
        if fields_el is not None:
            for fel in fields_el:
                if _strip_ns(fel.tag) == "field":
                    parsed = _parse_field(fel)
                    if parsed is not None:
                        fields_list.append(parsed)
        fields_list.sort(key=lambda f: f.bit_offset)
        regs.append(
            SvdRegisterDef(
                name=f"{prefix}{rname}",
                address_offset=offset,
                size=size,
                reset_value=reset_val,
                access=access,
                description=desc,
                fields=tuple(fields_list),
            )
        )
    regs.sort(key=lambda r: r.address_offset)
    return regs


def parse_svd_bytes(
    xml_bytes: bytes,
    source_name: str = "uploaded.svd",
    chip_id_override: str = "",
) -> tuple[ChipProfileSchema, ChipRegisterCatalog]:
    """Parse an ARM CMSIS-SVD XML file into a ChipProfileSchema and ChipRegisterCatalog."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ValueError(f"SVD XML 解析失败: {exc}") from exc

    if _strip_ns(root.tag) != "device":
        raise ValueError("不是有效的 CMSIS-SVD 文件：根节点必须为 <device>")

    device_name = _child_text(root, "name") or Path(source_name).stem
    vendor = _child_text(root, "vendor") or "Generic"
    device_desc = _child_text(root, "description")
    default_size = _parse_int(_child_text(root, "size"), 32)
    default_reset = _parse_int(_child_text(root, "resetValue"), 0)

    cpu_el = _find_child(root, "cpu")
    cpu_name = _child_text(cpu_el, "name").upper() if cpu_el is not None else "CM3"
    endian = _child_text(cpu_el, "endian", "little").lower() if cpu_el is not None else "little"
    arch = _CPU_ARCH_MAP.get(cpu_name, "arm-cortex-m3")

    chip_id = _slugify_chip_id(chip_id_override or device_name)

    periphs_el = _find_child(root, "peripherals")
    if periphs_el is None:
        raise ValueError("SVD 文件缺少 <peripherals> 节点")

    # Pass 1: parse all concrete definitions and retain derivedFrom references
    raw_defs: dict[str, SvdPeripheralDef] = {}
    derived_refs: list[tuple[ET.Element, str]] = []

    for pel in periphs_el:
        if _strip_ns(pel.tag) != "peripheral":
            continue
        derived_from = pel.attrib.get("derivedFrom", "").strip()
        if derived_from:
            derived_refs.append((pel, derived_from))
            continue
        pname = _child_text(pel, "name")
        if not pname:
            continue
        base_addr = _parse_int(_child_text(pel, "baseAddress"), 0)
        group_name = _child_text(pel, "groupName")
        desc = _child_text(pel, "description")
        block_size = 0x400
        addr_block = _find_child(pel, "addressBlock")
        if addr_block is not None:
            block_size = max(4, _parse_int(_child_text(addr_block, "size"), 0x400))
        regs_el = _find_child(pel, "registers")
        regs = (
            _parse_registers_container(regs_el, default_size=default_size, default_reset=default_reset)
            if regs_el is not None
            else []
        )
        raw_defs[pname] = SvdPeripheralDef(
            name=pname,
            base_address=base_addr,
            size=block_size,
            group_name=group_name or pname,
            description=desc,
            registers=tuple(regs),
        )

    # Pass 2: resolve derivedFrom peripherals (e.g. USART2 derivedFrom="USART1")
    for pel, parent_name in derived_refs:
        parent = raw_defs.get(parent_name)
        pname = _child_text(pel, "name")
        if not pname:
            continue
        base_addr = _parse_int(_child_text(pel, "baseAddress"), parent.base_address if parent else 0)
        group_name = _child_text(pel, "groupName") or (parent.group_name if parent else pname)
        desc = _child_text(pel, "description") or (parent.description if parent else "")
        addr_block = _find_child(pel, "addressBlock")
        block_size = (
            max(4, _parse_int(_child_text(addr_block, "size"), parent.size if parent else 0x400))
            if addr_block is not None
            else (parent.size if parent else 0x400)
        )
        regs_el = _find_child(pel, "registers")
        regs = (
            tuple(_parse_registers_container(regs_el, default_size=default_size, default_reset=default_reset))
            if regs_el is not None
            else (parent.registers if parent else ())
        )
        raw_defs[pname] = SvdPeripheralDef(
            name=pname,
            base_address=base_addr,
            size=block_size,
            group_name=group_name,
            description=desc,
            registers=regs,
        )

    if not raw_defs:
        raise ValueError("SVD 文件中未解析到任何外设定义")

    # Build ChipProfileSchema memory_map (Flash/SRAM defaults + sorted SVD peripherals)
    memory_map: list[MemoryRegionSpec] = [
        MemoryRegionSpec(
            name="FLASH_MEM",
            start="0x08000000",
            end="0x081FFFFF",
            bus="ICode/DCode",
            description="Main Flash memory (CMSIS-SVD default range)",
        ),
        MemoryRegionSpec(
            name="SRAM",
            start="0x20000000",
            end="0x2007FFFF",
            bus="System",
            description="Internal SRAM (CMSIS-SVD default range)",
        ),
    ]
    for p in sorted(raw_defs.values(), key=lambda item: item.base_address):
        end_addr = p.base_address + max(4, p.size) - 1
        memory_map.append(
            MemoryRegionSpec(
                name=p.name,
                start=f"0x{p.base_address:08X}",
                end=f"0x{end_addr:08X}",
                bus=_infer_bus(p.base_address, p.group_name),
                description=p.description or f"{p.name} peripheral ({p.group_name})",
            )
        )

    openocd_target = infer_openocd_target(device_name)
    display_arch = arch.replace("arm-", "ARM ").replace("cortex-", "Cortex-").upper()
    profile_schema = ChipProfileSchema(
        chip_id=chip_id,
        display_name=f"{device_name} ({display_arch})",
        vendor=vendor,
        family=_infer_family(device_name),
        arch=arch,
        endianness="big" if endian == "big" else "little",
        manual=ManualMetadataSpec(
            document_id=f"{device_name.upper()}-RM",
            title=device_desc or f"{device_name} Reference Manual (Imported via CMSIS-SVD)",
            collection_name=f"manual_{chip_id}",
        ),
        debug=DebugProbeSpec(openocd_target=openocd_target),
        fault_patterns=list(_DEFAULT_CORTEX_M_PATTERNS),
        memory_map=memory_map,
    )
    catalog = ChipRegisterCatalog(
        chip_id=chip_id,
        device_name=device_name,
        vendor=vendor,
        arch=arch,
        source_file=source_name,
        peripherals=raw_defs,
    )
    return profile_schema, catalog


class SvdCatalogStore:
    """Persists and serves per-chip CMSIS-SVD peripheral/register bitfield catalogs."""

    def __init__(self, writable_dir: Path, bundled_svd_dir: Path | None = None) -> None:
        self._writable_dir = writable_dir
        self._bundled_svd_dir = bundled_svd_dir
        self._lock = threading.RLock()
        self._cache: dict[str, ChipRegisterCatalog] = {}
        self._load_all()

    def _load_all(self) -> None:
        # 1. Load bundled .svd files first as defaults (e.g. profiles/svd/STM32F103xx_core.svd -> stm32f103)
        if self._bundled_svd_dir and self._bundled_svd_dir.is_dir():
            for svd_file in sorted(self._bundled_svd_dir.glob("*.svd")):
                try:
                    override_id = "stm32f103" if svd_file.stem.lower().startswith("stm32f103") else ""
                    _, catalog = parse_svd_bytes(
                        svd_file.read_bytes(),
                        source_name=svd_file.name,
                        chip_id_override=override_id,
                    )
                    self._cache[catalog.chip_id] = catalog
                except Exception:
                    continue

        # 2. Load user-imported persisted JSON catalogs (override defaults if same chip_id)
        if self._writable_dir.is_dir():
            for json_file in sorted(self._writable_dir.glob("*.svd.json")):
                try:
                    raw = json.loads(json_file.read_text(encoding="utf-8"))
                    catalog = ChipRegisterCatalog.from_dict(raw)
                    self._cache[catalog.chip_id] = catalog
                except Exception:
                    continue

    def save(self, catalog: ChipRegisterCatalog) -> None:
        self._writable_dir.mkdir(parents=True, exist_ok=True)
        out_path = self._writable_dir / f"{catalog.chip_id}.svd.json"
        out_path.write_text(
            json.dumps(catalog.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        with self._lock:
            self._cache[catalog.chip_id] = catalog

    def get(self, chip_id: str) -> ChipRegisterCatalog | None:
        with self._lock:
            return self._cache.get(chip_id)

    def list_chip_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._cache.keys())
