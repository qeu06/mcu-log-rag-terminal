from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class FaultPatternSpec(BaseModel):
    name: str
    severity: Literal["critical", "error", "warning", "info"] = "error"
    pattern: str
    description: str = ""


class MemoryRegionSpec(BaseModel):
    name: str
    start: str
    end: str
    bus: str = ""
    description: str = ""


class ManualMetadataSpec(BaseModel):
    document_id: str = ""
    title: str = ""
    collection_name: str = ""


class DebugProbeSpec(BaseModel):
    openocd_target: str = ""


class ChipProfileSchema(BaseModel):
    chip_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9_-]*$")
    display_name: str
    vendor: str = ""
    family: str = ""
    arch: str
    endianness: Literal["little", "big"] = "little"
    manual: ManualMetadataSpec = Field(default_factory=ManualMetadataSpec)
    debug: DebugProbeSpec = Field(default_factory=DebugProbeSpec)
    fault_patterns: list[FaultPatternSpec] = Field(default_factory=list)
    memory_map: list[MemoryRegionSpec] = Field(default_factory=list)


class ChipSummary(BaseModel):
    chip_id: str
    display_name: str
    vendor: str
    family: str
    arch: str
    manual_document_id: str
    fault_pattern_count: int
    memory_region_count: int


class SerialPortInfo(BaseModel):
    device: str
    description: str
    hwid: str = ""
    is_virtual: bool = False


class SerialConnectRequest(BaseModel):
    mode: Literal["serial", "virtual"] = "virtual"
    port: str = "VIRTUAL_STM32F103"
    baudrate: int = Field(default=921600, ge=1200, le=4_000_000)
    chip_id: str = "stm32f103"
    sim_lines_per_sec: int = Field(default=120, ge=1, le=20_000)
    sim_fault_interval_sec: float = Field(default=8.0, ge=0.0, le=300.0)


class SerialSendRequest(BaseModel):
    payload: str = Field(..., min_length=1, max_length=16_384)
    encoding: Literal["ascii", "hex"] = "ascii"
    line_ending: Literal["none", "lf", "cr", "crlf"] = "crlf"


class SimulatorBurstRequest(BaseModel):
    line_count: int = Field(default=5000, ge=100, le=100_000)
    include_fault: bool = True


class LogEntryDTO(BaseModel):
    seq_id: int
    timestamp_ms: int
    direction: Literal["RX", "TX", "SYS"]
    text: str
    raw_bytes_len: int


class DecodedBitfieldDTO(BaseModel):
    bit: int
    name: str
    group: str
    meaning: str


class DecodedRegisterDTO(BaseModel):
    name: str
    raw_hex: str
    value: int
    active_bits: list[DecodedBitfieldDTO] = Field(default_factory=list)
    note: str = ""


class PeripheralHitDTO(BaseModel):
    source_register: str
    address_hex: str
    region_name: str
    bus: str
    description: str


class SnippetLineDTO(BaseModel):
    line_no: int
    text: str
    is_target: bool


class SourceLocationDTO(BaseModel):
    role: str
    address_hex: str
    function: str
    file: str
    short_file: str
    line: int
    snippet: list[SnippetLineDTO] = Field(default_factory=list)
    inlined_by: list[str] = Field(default_factory=list)


class FaultEventDTO(BaseModel):
    event_seq: int
    fault_id: str
    timestamp_ms: int
    chip_id: str
    arch: str
    fault_kind: str
    severity: str
    trigger_seq_id: int
    end_seq_id: int
    decode_latency_ms: float
    registers: list[DecodedRegisterDTO] = Field(default_factory=list)
    peripheral_hits: list[PeripheralHitDTO] = Field(default_factory=list)
    summary_hints: list[str] = Field(default_factory=list)
    rag_query: str = ""
    metadata: dict[str, str] = Field(default_factory=dict)
    dump_lines: list[str] = Field(default_factory=list)
    context_lines: list[LogEntryDTO] = Field(default_factory=list)
    source_locations: list[SourceLocationDTO] = Field(default_factory=list)


class DebugToolsConfigDTO(BaseModel):
    elf_path: str
    elf_exists: bool
    elf_mtime_ms: int | None = None
    addr2line_path: str
    addr2line_resolved: str
    openocd_path: str
    openocd_resolved: str
    openocd_interface: str
    openocd_target: str
    openocd_extra_args: str


class DebugToolsConfigUpdateRequest(BaseModel):
    elf_path: str | None = None
    addr2line_path: str | None = None
    openocd_path: str | None = None
    openocd_interface: str | None = None
    openocd_target: str | None = None
    openocd_extra_args: str | None = None


class SymbolizeRequest(BaseModel):
    addresses: list[str] = Field(..., min_length=1, max_length=32)


class SwdReadRequest(BaseModel):
    chip_id: str = "stm32f103"
    resume_after: bool = True


class SwdReadResponse(BaseModel):
    ok: bool
    fault_detected: bool = False
    ipsr: int | None = None
    exception_name: str = ""
    frame_method: str = ""
    halt_pc_hex: str = ""
    dump_lines: list[str] = Field(default_factory=list)
    elapsed_ms: float = 0.0
    error: str | None = None
    fault: FaultEventDTO | None = None


class SvdImportPathRequest(BaseModel):
    svd_path: str = Field(..., min_length=1)
    chip_id: str = ""


class SvdImportResponse(BaseModel):
    chip_id: str
    display_name: str
    vendor: str
    arch: str
    openocd_target: str
    peripheral_count: int
    register_count: int
    field_count: int


class InspectablePeripheralDTO(BaseModel):
    name: str
    base_address: str
    group_name: str
    description: str
    register_count: int


class PeripheralInspectRequest(BaseModel):
    chip_id: str = "stm32f103"
    peripheral: str = Field(default="USART1", min_length=1, max_length=64)
    include_rcc: bool = True
    resume_after: bool = True
    simulate_scenario: str = ""


class PeripheralFieldValueDTO(BaseModel):
    name: str
    bit_range: str
    value: int
    value_hex: str
    meaning: str
    is_nonzero: bool


class PeripheralRegisterReadingDTO(BaseModel):
    peripheral: str
    name: str
    address_hex: str
    raw_hex: str
    raw_value: int
    reset_hex: str
    differs_from_reset: bool
    description: str
    fields: list[PeripheralFieldValueDTO] = Field(default_factory=list)


class PeripheralHealthAlertDTO(BaseModel):
    severity: str
    register_name: str
    field: str
    message: str


class PeripheralInspectResponse(BaseModel):
    ok: bool
    chip_id: str
    peripheral: str
    mode: str = "swd"
    elapsed_ms: float = 0.0
    registers: list[PeripheralRegisterReadingDTO] = Field(default_factory=list)
    health_alerts: list[PeripheralHealthAlertDTO] = Field(default_factory=list)
    summary_text: str = ""
    error: str | None = None


class FaultAnalyzeRequest(BaseModel):
    chip_id: str = "stm32f103"
    raw_log: str = Field(..., min_length=1, max_length=32_768)


class ManualIngestRequest(BaseModel):
    chip_id: str = "stm32f103"
    pdf_path: str = Field(..., min_length=1)
    document_id: str = ""


class ManualSummaryDTO(BaseModel):
    chip_id: str
    document_id: str
    pdf_path: str
    page_count: int
    chunk_count: int
    embedder_kind: str
    indexed_at_ms: int


class RagSearchRequest(BaseModel):
    chip_id: str = "stm32f103"
    query: str = Field(..., min_length=1, max_length=2000)
    peripheral: str | None = None
    top_k: int = Field(default=5, ge=1, le=20)


class RagSearchHitDTO(BaseModel):
    chunk_id: str
    chip_id: str
    document_id: str
    chapter: str
    section: str
    peripheral: str
    register_name: str
    chunk_type: str
    page_start: int
    page_end: int
    offset_hex: str
    reset_value: str
    content_markdown: str
    rrf_score: float
    bm25_rank: int | None = None
    vector_rank: int | None = None


class RagSearchResponse(BaseModel):
    chip_id: str
    query: str
    peripheral: str | None = None
    elapsed_ms: float
    hits: list[RagSearchHitDTO]


class LlmConfigDTO(BaseModel):
    provider: Literal["auto", "deepseek", "openai-compatible", "offline"]
    effective_mode: Literal["deepseek", "openai-compatible", "offline"]
    base_url: str
    model: str
    has_api_key: bool
    api_key_masked: str
    temperature: float
    max_tokens: int


class LlmConfigUpdateRequest(BaseModel):
    provider: Literal["auto", "deepseek", "openai-compatible", "offline"] | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=128, le=8192)


class DiagnosisStreamRequest(BaseModel):
    chip_id: str = "stm32f103"
    fault_id: str | None = None
    question: str = ""
    selected_log: str = ""
    project_macros: str = ""
    peripheral_hint: str | None = None
    peripheral_snapshot: str = Field(default="", max_length=16_000)
    top_k: int = Field(default=4, ge=1, le=10)


class SerialTelemetry(BaseModel):
    connected: bool
    connecting: bool
    mode: Literal["serial", "virtual", "idle"]
    port: str
    baudrate: int
    active_chip_id: str
    rx_bytes_total: int
    tx_bytes_total: int
    rx_lines_total: int
    rx_bytes_per_sec: float
    rx_lines_per_sec: float
    equiv_bps: float
    ring_size: int
    ring_capacity: int
    ring_overwrites: int
    ingest_dropped: int
    reconnect_count: int
    log_file_path: str | None
    last_error: str | None = None
