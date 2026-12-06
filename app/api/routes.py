from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse

from app.core.models import (
    ChipProfileSchema,
    ChipSummary,
    DebugToolsConfigDTO,
    DebugToolsConfigUpdateRequest,
    DiagnosisStreamRequest,
    FaultAnalyzeRequest,
    FaultEventDTO,
    InspectablePeripheralDTO,
    LlmConfigDTO,
    LlmConfigUpdateRequest,
    LogEntryDTO,
    ManualIngestRequest,
    ManualSummaryDTO,
    PeripheralFieldValueDTO,
    PeripheralHealthAlertDTO,
    PeripheralInspectRequest,
    PeripheralInspectResponse,
    PeripheralRegisterReadingDTO,
    RagSearchHitDTO,
    RagSearchRequest,
    RagSearchResponse,
    SerialConnectRequest,
    SerialPortInfo,
    SerialSendRequest,
    SerialTelemetry,
    SimulatorBurstRequest,
    SourceLocationDTO,
    SvdImportPathRequest,
    SvdImportResponse,
    SwdReadRequest,
    SwdReadResponse,
    SymbolizeRequest,
)
from app.core.ring_buffer import LogEntry
from app.core.svd_parser import parse_svd_bytes
from app.llm.config_store import LlmSettings, mask_api_key
from app.llm.diagnostician import DiagnosisRequestSpec
from app.rag.knowledge_store import ManualSummary, SearchHit

router = APIRouter(prefix="/api", tags=["terminal"])


def _to_dto(entry: LogEntry) -> LogEntryDTO:
    return LogEntryDTO(
        seq_id=entry.seq_id,
        timestamp_ms=entry.timestamp_ms,
        direction=entry.direction,
        text=entry.text,
        raw_bytes_len=entry.raw_bytes_len,
    )


def _manual_to_dto(summary: ManualSummary) -> ManualSummaryDTO:
    return ManualSummaryDTO(
        chip_id=summary.chip_id,
        document_id=summary.document_id,
        pdf_path=summary.pdf_path,
        page_count=summary.page_count,
        chunk_count=summary.chunk_count,
        embedder_kind=summary.embedder_kind,
        indexed_at_ms=summary.indexed_at_ms,
    )


def _hit_to_dto(hit: SearchHit) -> RagSearchHitDTO:
    return RagSearchHitDTO(
        chunk_id=hit.chunk_id,
        chip_id=hit.chip_id,
        document_id=hit.document_id,
        chapter=hit.chapter,
        section=hit.section,
        peripheral=hit.peripheral,
        register_name=hit.register_name,
        chunk_type=hit.chunk_type,
        page_start=hit.page_start,
        page_end=hit.page_end,
        offset_hex=hit.offset_hex,
        reset_value=hit.reset_value,
        content_markdown=hit.content_markdown,
        rrf_score=hit.rrf_score,
        bm25_rank=hit.bm25_rank,
        vector_rank=hit.vector_rank,
    )


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "stage": "stage-6-svd-peripheral-audit"}


@router.get("/chips", response_model=list[ChipSummary])
def list_chips(request: Request) -> list[ChipSummary]:
    return request.app.state.chip_registry.list_summaries()


@router.get("/chips/{chip_id}", response_model=ChipProfileSchema)
def get_chip_detail(chip_id: str, request: Request) -> ChipProfileSchema:
    profile = request.app.state.chip_registry.get(chip_id)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"Chip profile '{chip_id}' not found")
    return profile.schema


@router.post("/chips", response_model=ChipSummary, status_code=201)
def register_chip(schema: ChipProfileSchema, request: Request) -> ChipSummary:
    profile = request.app.state.chip_registry.register_profile(schema, persist=True)
    return profile.to_summary()


@router.post("/chips/{chip_id}/activate", response_model=SerialTelemetry)
def activate_chip(chip_id: str, request: Request) -> SerialTelemetry:
    try:
        request.app.state.serial_engine.set_active_chip(chip_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return request.app.state.serial_engine.telemetry()


@router.get("/chips/{chip_id}/peripherals/inspectable", response_model=list[InspectablePeripheralDTO])
def list_inspectable_peripherals(chip_id: str, request: Request) -> list[InspectablePeripheralDTO]:
    if request.app.state.chip_registry.get(chip_id) is None:
        raise HTTPException(status_code=404, detail=f"Chip profile '{chip_id}' not found")
    items = request.app.state.peripheral_inspector.list_inspectable_peripherals(chip_id)
    return [InspectablePeripheralDTO(**item) for item in items]


def _register_svd_payload(request: Request, xml_bytes: bytes, source_name: str, chip_id_override: str = "") -> SvdImportResponse:
    try:
        schema, catalog = parse_svd_bytes(xml_bytes, source_name=source_name, chip_id_override=chip_id_override)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Preserve existing manual/fault_patterns metadata if updating an existing chip profile
    existing = request.app.state.chip_registry.get(schema.chip_id)
    if existing is not None:
        schema = schema.model_copy(
            update={
                "manual": existing.schema.manual,
                "debug": schema.debug if schema.debug.openocd_target else existing.schema.debug,
            }
        )
    request.app.state.chip_registry.register_profile(schema, persist=True)
    request.app.state.svd_store.save(catalog)
    return SvdImportResponse(
        chip_id=schema.chip_id,
        display_name=schema.display_name,
        vendor=schema.vendor,
        arch=schema.arch,
        openocd_target=schema.debug.openocd_target,
        peripheral_count=len(catalog.peripherals),
        register_count=catalog.register_count,
        field_count=catalog.field_count,
    )


@router.post("/chips/import-svd", response_model=SvdImportResponse, status_code=201)
async def import_svd_upload(
    request: Request,
    chip_id: str = Form(""),
    file: UploadFile = File(...),
) -> SvdImportResponse:
    safe_name = Path(file.filename or "device.svd").name
    if not safe_name.lower().endswith((".svd", ".xml")):
        raise HTTPException(status_code=400, detail="Only .svd / .xml CMSIS-SVD files are supported")
    xml_bytes = await file.read()
    return await run_in_threadpool(_register_svd_payload, request, xml_bytes, safe_name, chip_id)


@router.post("/chips/import-svd/path", response_model=SvdImportResponse, status_code=201)
async def import_svd_from_path(req: SvdImportPathRequest, request: Request) -> SvdImportResponse:
    path = Path(req.svd_path.strip().strip('"'))
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"SVD 文件不存在: {path}")
    xml_bytes = await run_in_threadpool(path.read_bytes)
    return await run_in_threadpool(_register_svd_payload, request, xml_bytes, path.name, req.chip_id)


@router.get("/serial/ports", response_model=list[SerialPortInfo])
def list_serial_ports(request: Request) -> list[SerialPortInfo]:
    return request.app.state.serial_engine.list_ports()


@router.get("/serial/status", response_model=SerialTelemetry)
def serial_status(request: Request) -> SerialTelemetry:
    return request.app.state.serial_engine.telemetry()


@router.post("/serial/connect", response_model=SerialTelemetry)
def serial_connect(req: SerialConnectRequest, request: Request) -> SerialTelemetry:
    try:
        return request.app.state.serial_engine.connect(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to open port: {exc}") from exc


@router.post("/serial/disconnect", response_model=SerialTelemetry)
def serial_disconnect(request: Request) -> SerialTelemetry:
    return request.app.state.serial_engine.disconnect()


@router.post("/serial/send")
def serial_send(req: SerialSendRequest, request: Request) -> dict[str, int]:
    try:
        written = request.app.state.serial_engine.send(
            payload=req.payload,
            encoding=req.encoding,
            line_ending=req.line_ending,
        )
        return {"bytes_written": written}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/serial/simulator/burst")
def simulator_burst(req: SimulatorBurstRequest, request: Request) -> dict[str, object]:
    accepted = request.app.state.serial_engine.trigger_virtual_burst(
        line_count=req.line_count,
        include_fault=req.include_fault,
    )
    if not accepted:
        raise HTTPException(
            status_code=409,
            detail="Connect in 'virtual' simulator mode before triggering a burst",
        )
    return {"queued_lines": req.line_count, "include_fault": req.include_fault}


@router.get("/faults", response_model=list[FaultEventDTO])
def list_faults(request: Request, limit: int = 50, include_context: bool = True) -> list[FaultEventDTO]:
    clamped = max(1, min(limit, 200))
    events = request.app.state.fault_store.list_recent(limit=clamped)
    return [item.to_dto(include_context=include_context) for item in events]


@router.get("/faults/{fault_id}", response_model=FaultEventDTO)
def get_fault(fault_id: str, request: Request) -> FaultEventDTO:
    event = request.app.state.fault_store.get(fault_id)
    if event is None:
        raise HTTPException(status_code=404, detail=f"Fault '{fault_id}' not found")
    return event.to_dto(include_context=True)


@router.post("/faults/analyze", response_model=FaultEventDTO)
def analyze_fault_dump(req: FaultAnalyzeRequest, request: Request) -> FaultEventDTO:
    chip = request.app.state.chip_registry.get(req.chip_id)
    if chip is None:
        raise HTTPException(status_code=404, detail=f"Chip profile '{req.chip_id}' not found")
    event = request.app.state.pre_parser.analyze_standalone(req.raw_log, chip)
    return event.to_dto(include_context=False)


@router.post("/faults/clear")
def clear_faults(request: Request) -> dict[str, str]:
    request.app.state.fault_store.clear()
    return {"status": "cleared"}


@router.post("/faults/{fault_id}/symbolize", response_model=FaultEventDTO)
async def symbolize_fault(fault_id: str, request: Request) -> FaultEventDTO:
    event = request.app.state.fault_store.get(fault_id)
    if event is None:
        raise HTTPException(status_code=404, detail=f"Fault '{fault_id}' not found")
    if not request.app.state.symbolizer.is_ready():
        raise HTTPException(status_code=409, detail="请先配置有效的 ELF 文件与 arm-none-eabi-addr2line 路径")
    updated = await run_in_threadpool(request.app.state.pre_parser.ensure_symbolized, event)
    return updated.to_dto(include_context=True)


def _debug_cfg_to_dto(request: Request) -> DebugToolsConfigDTO:
    store = request.app.state.debug_config_store
    cfg = store.get()
    elf = Path(cfg.elf_path) if cfg.elf_path else None
    elf_exists = bool(elf and elf.is_file())
    return DebugToolsConfigDTO(
        elf_path=cfg.elf_path,
        elf_exists=elf_exists,
        elf_mtime_ms=int(elf.stat().st_mtime * 1000) if elf_exists and elf else None,
        addr2line_path=cfg.addr2line_path,
        addr2line_resolved=store.resolve_addr2line(),
        openocd_path=cfg.openocd_path,
        openocd_resolved=store.resolve_openocd(),
        openocd_interface=cfg.openocd_interface,
        openocd_target=cfg.openocd_target,
        openocd_extra_args=cfg.openocd_extra_args,
    )


@router.get("/debug/config", response_model=DebugToolsConfigDTO)
async def get_debug_config(request: Request) -> DebugToolsConfigDTO:
    return await run_in_threadpool(_debug_cfg_to_dto, request)


@router.post("/debug/config", response_model=DebugToolsConfigDTO)
async def update_debug_config(req: DebugToolsConfigUpdateRequest, request: Request) -> DebugToolsConfigDTO:
    if req.elf_path:
        elf = Path(req.elf_path.strip().strip('"'))
        if not elf.is_file():
            raise HTTPException(status_code=404, detail=f"ELF 文件不存在: {elf}")
    request.app.state.debug_config_store.update(**req.model_dump())
    return await run_in_threadpool(_debug_cfg_to_dto, request)


@router.post("/debug/symbolize", response_model=list[SourceLocationDTO])
async def symbolize_addresses(req: SymbolizeRequest, request: Request) -> list[SourceLocationDTO]:
    symbolizer = request.app.state.symbolizer
    if not symbolizer.is_ready():
        raise HTTPException(status_code=409, detail="请先配置有效的 ELF 文件与 arm-none-eabi-addr2line 路径")
    targets: list[tuple[str, int]] = []
    for raw in req.addresses:
        try:
            targets.append(("ADDR", int(raw.strip(), 16)))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"非法地址: {raw}") from exc
    locations = await run_in_threadpool(symbolizer.symbolize, targets)
    return [
        SourceLocationDTO(
            role=loc.role,
            address_hex=loc.address_hex,
            function=loc.function,
            file=loc.file,
            short_file=loc.short_file,
            line=loc.line,
            snippet=[{"line_no": s.line_no, "text": s.text, "is_target": s.is_target} for s in loc.snippet],
            inlined_by=list(loc.inlined_by),
        )
        for loc in locations
    ]


@router.post("/debug/swd/read", response_model=SwdReadResponse)
async def swd_read_fault(req: SwdReadRequest, request: Request) -> SwdReadResponse:
    chip = request.app.state.chip_registry.get(req.chip_id)
    if chip is None:
        raise HTTPException(status_code=404, detail=f"Chip profile '{req.chip_id}' not found")

    snap = await run_in_threadpool(request.app.state.swd_reader.read, chip, req.resume_after)
    if not snap.ok:
        return SwdReadResponse(ok=False, error=snap.error, elapsed_ms=snap.elapsed_ms)

    ring = request.app.state.ring_buffer
    for line in snap.dump_lines:
        ring.append("SYS", line)

    fault_dto: FaultEventDTO | None = None
    if snap.fault_detected:
        event = await run_in_threadpool(
            request.app.state.pre_parser.analyze_standalone,
            "\n".join(snap.dump_lines),
            chip,
        )
        fault_dto = event.to_dto(include_context=False)

    return SwdReadResponse(
        ok=True,
        fault_detected=snap.fault_detected,
        ipsr=snap.ipsr,
        exception_name=snap.exception_name,
        frame_method=snap.frame_method,
        halt_pc_hex=f"0x{snap.halt_pc:08X}" if snap.halt_pc is not None else "",
        dump_lines=snap.dump_lines,
        elapsed_ms=snap.elapsed_ms,
        fault=fault_dto,
    )


@router.post("/debug/swd/peripheral", response_model=PeripheralInspectResponse)
async def swd_inspect_peripheral(req: PeripheralInspectRequest, request: Request) -> PeripheralInspectResponse:
    chip = request.app.state.chip_registry.get(req.chip_id)
    if chip is None:
        raise HTTPException(status_code=404, detail=f"Chip profile '{req.chip_id}' not found")

    snap = await run_in_threadpool(
        request.app.state.peripheral_inspector.inspect,
        chip,
        req.peripheral,
        req.include_rcc,
        req.resume_after,
        req.simulate_scenario,
    )
    if not snap.ok:
        return PeripheralInspectResponse(
            ok=False,
            chip_id=snap.chip_id,
            peripheral=snap.peripheral,
            mode=snap.mode,
            elapsed_ms=snap.elapsed_ms,
            error=snap.error,
        )

    ring = request.app.state.ring_buffer
    ring.append("SYS", f"[SWD AUDIT] {snap.chip_id.upper()} {snap.peripheral} ({snap.mode}, {snap.elapsed_ms}ms)")
    for alert in snap.health_alerts:
        ring.append("SYS", f"  [{alert.severity.upper()}] {alert.register_name}.{alert.field}: {alert.message}")

    return PeripheralInspectResponse(
        ok=True,
        chip_id=snap.chip_id,
        peripheral=snap.peripheral,
        mode=snap.mode,
        elapsed_ms=snap.elapsed_ms,
        registers=[
            PeripheralRegisterReadingDTO(
                peripheral=r.peripheral,
                name=r.name,
                address_hex=r.address_hex,
                raw_hex=r.raw_hex,
                raw_value=r.raw_value,
                reset_hex=r.reset_hex,
                differs_from_reset=r.differs_from_reset,
                description=r.description,
                fields=[
                    PeripheralFieldValueDTO(
                        name=f.name,
                        bit_range=f.bit_range,
                        value=f.value,
                        value_hex=f.value_hex,
                        meaning=f.meaning,
                        is_nonzero=f.is_nonzero,
                    )
                    for f in r.fields
                ],
            )
            for r in snap.registers
        ],
        health_alerts=[
            PeripheralHealthAlertDTO(
                severity=a.severity,
                register_name=a.register_name,
                field=a.field,
                message=a.message,
            )
            for a in snap.health_alerts
        ],
        summary_text=snap.summary_text,
    )


@router.get("/rag/manuals", response_model=list[ManualSummaryDTO])
def list_manuals(request: Request) -> list[ManualSummaryDTO]:
    summaries = request.app.state.knowledge_store.list_manuals()
    return [_manual_to_dto(s) for s in summaries]


@router.get("/rag/manuals/{chip_id}/peripherals", response_model=list[str])
def list_manual_peripherals(chip_id: str, request: Request) -> list[str]:
    return request.app.state.knowledge_store.list_peripherals(chip_id)


@router.post("/rag/ingest", response_model=ManualSummaryDTO)
async def ingest_manual_from_path(req: ManualIngestRequest, request: Request) -> ManualSummaryDTO:
    if request.app.state.chip_registry.get(req.chip_id) is None:
        raise HTTPException(status_code=404, detail=f"Chip profile '{req.chip_id}' not found")
    pdf_path = Path(req.pdf_path)
    try:
        summary = await run_in_threadpool(
            request.app.state.knowledge_store.ingest_pdf,
            req.chip_id,
            pdf_path,
            req.document_id,
        )
        return _manual_to_dto(summary)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/rag/ingest/upload", response_model=ManualSummaryDTO)
async def ingest_manual_upload(
    request: Request,
    chip_id: str = Form(...),
    document_id: str = Form(""),
    file: UploadFile = File(...),
) -> ManualSummaryDTO:
    if request.app.state.chip_registry.get(chip_id) is None:
        raise HTTPException(status_code=404, detail=f"Chip profile '{chip_id}' not found")
    safe_name = Path(file.filename or "manual.pdf").name
    if not safe_name.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only .pdf files are supported")

    cfg = request.app.state.settings
    knowledge_dir = cfg.knowledge_dir or (cfg.project_root / "knowledge")
    pdfs_dir = knowledge_dir / "pdfs"
    pdfs_dir.mkdir(parents=True, exist_ok=True)
    dest = pdfs_dir / f"{chip_id}_{safe_name}"
    dest.write_bytes(await file.read())

    summary = await run_in_threadpool(
        request.app.state.knowledge_store.ingest_pdf,
        chip_id,
        dest,
        document_id,
    )
    return _manual_to_dto(summary)


@router.post("/rag/search", response_model=RagSearchResponse)
def rag_search(req: RagSearchRequest, request: Request) -> RagSearchResponse:
    t0 = time.perf_counter()
    hits = request.app.state.knowledge_store.search(
        chip_id=req.chip_id,
        query=req.query,
        peripheral=req.peripheral,
        top_k=req.top_k,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return RagSearchResponse(
        chip_id=req.chip_id,
        query=req.query,
        peripheral=req.peripheral,
        elapsed_ms=elapsed_ms,
        hits=[_hit_to_dto(h) for h in hits],
    )


@router.get("/rag/manuals/{chip_id}/page/{page_num}.png")
def render_manual_page(chip_id: str, page_num: int, request: Request) -> Response:
    try:
        png = request.app.state.knowledge_store.render_page_png(chip_id, page_num)
        return Response(content=png, media_type="image/png")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/rag/manuals/{chip_id}/pdf")
def serve_manual_pdf(chip_id: str, request: Request) -> FileResponse:
    manual = request.app.state.knowledge_store.get_manual(chip_id)
    if manual is None or not Path(manual.pdf_path).exists():
        raise HTTPException(status_code=404, detail=f"No PDF file found for '{chip_id}'")
    return FileResponse(manual.pdf_path, media_type="application/pdf")


def _llm_to_dto(settings: LlmSettings, effective_mode: str) -> LlmConfigDTO:
    return LlmConfigDTO(
        provider=settings.provider,
        effective_mode=effective_mode,  # type: ignore[arg-type]
        base_url=settings.base_url,
        model=settings.model,
        has_api_key=bool(settings.api_key.strip()),
        api_key_masked=mask_api_key(settings.api_key),
        temperature=settings.temperature,
        max_tokens=settings.max_tokens,
    )


@router.get("/llm/config", response_model=LlmConfigDTO)
def get_llm_config(request: Request) -> LlmConfigDTO:
    store = request.app.state.llm_config_store
    return _llm_to_dto(store.get(), store.resolve_effective_mode())


@router.post("/llm/config", response_model=LlmConfigDTO)
def update_llm_config(req: LlmConfigUpdateRequest, request: Request) -> LlmConfigDTO:
    store = request.app.state.llm_config_store
    updated = store.update(
        provider=req.provider,
        base_url=req.base_url,
        model=req.model,
        api_key=req.api_key,
        temperature=req.temperature,
        max_tokens=req.max_tokens,
    )
    return _llm_to_dto(updated, store.resolve_effective_mode())


@router.post("/diagnose/stream")
async def stream_diagnosis(req: DiagnosisStreamRequest, request: Request) -> StreamingResponse:
    if request.app.state.chip_registry.get(req.chip_id) is None:
        raise HTTPException(status_code=404, detail=f"Chip profile '{req.chip_id}' not found")
    spec = DiagnosisRequestSpec(
        chip_id=req.chip_id,
        fault_id=req.fault_id,
        question=req.question,
        selected_log=req.selected_log,
        project_macros=req.project_macros,
        peripheral_hint=req.peripheral_hint,
        peripheral_snapshot=req.peripheral_snapshot,
        top_k=req.top_k,
    )

    async def event_generator():
        async for evt in request.app.state.diagnostician.stream_diagnosis(spec):
            yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/logs/tail", response_model=list[LogEntryDTO])
def logs_tail(request: Request, limit: int = 200) -> list[LogEntryDTO]:
    clamped = max(1, min(limit, 5000))
    entries = request.app.state.ring_buffer.tail(clamped)
    return [_to_dto(item) for item in entries]


@router.post("/logs/clear")
def logs_clear(request: Request) -> dict[str, str]:
    request.app.state.ring_buffer.clear()
    return {"status": "cleared"}


@router.get("/logs/export", response_class=PlainTextResponse)
def logs_export(request: Request) -> PlainTextResponse:
    entries = request.app.state.ring_buffer.tail(50_000)
    body = "\n".join(f"#{e.seq_id} [{e.direction}] {e.text}" for e in entries)
    return PlainTextResponse(
        content=body,
        headers={"Content-Disposition": 'attachment; filename="serial_capture.log"'},
    )
