from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router as api_router
from app.api.ws import ws_router
from app.config import Settings, get_settings
from app.core.arch import create_default_arch_registry
from app.core.chip_registry import ChipRegistry
from app.core.pre_parser import FaultPreParser, FaultStore, PreParserWorker
from app.core.ring_buffer import LogRingBuffer
from app.core.serial_engine import SerialEngine, TransportFactory
from app.core.svd_parser import SvdCatalogStore
from app.debug.peripheral_inspector import PeripheralInspector
from app.debug.swd_reader import OpenOcdSwdReader
from app.debug.symbolizer import ElfSymbolizer
from app.debug.tools_config import CommandRunner, DebugToolsConfigStore
from app.llm.config_store import LlmConfigStore
from app.llm.diagnostician import ChatStreamer, RagDiagnostician
from app.rag.knowledge_store import HybridKnowledgeStore


def create_app(
    settings: Settings | None = None,
    transport_factory: TransportFactory | None = None,
    chat_streamer: ChatStreamer | None = None,
    debug_runner: CommandRunner | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    cfg = settings or get_settings()
    knowledge_dir = cfg.knowledge_dir or (cfg.project_root / "knowledge")
    ring_buffer = LogRingBuffer(capacity=cfg.ring_capacity)
    chip_registry = ChipRegistry(cfg.profiles_dir)
    arch_registry = create_default_arch_registry()
    debug_config_store = DebugToolsConfigStore(knowledge_dir / "debug_tools.json")
    symbolizer = ElfSymbolizer(debug_config_store, runner=debug_runner)
    swd_reader = OpenOcdSwdReader(debug_config_store, runner=debug_runner)
    svd_dir = cfg.svd_dir if cfg.svd_dir is not None else (cfg.project_root / "profiles" / "svd")
    svd_store = SvdCatalogStore(knowledge_dir / "svd", bundled_svd_dir=svd_dir)
    peripheral_inspector = PeripheralInspector(svd_store=svd_store, swd_reader=swd_reader, runner=debug_runner)
    serial_engine = SerialEngine(
        ring_buffer=ring_buffer,
        chip_registry=chip_registry,
        logs_dir=cfg.logs_dir,
        default_chip_id=cfg.default_chip_id,
        flush_timeout_ms=cfg.line_flush_timeout_ms,
        transport_factory=transport_factory,
    )
    fault_store = FaultStore()
    pre_parser = FaultPreParser(
        ring_buffer=ring_buffer,
        arch_registry=arch_registry,
        fault_store=fault_store,
        context_window_lines=cfg.fault_context_lines,
        collect_timeout_ms=cfg.fault_collect_timeout_ms,
        symbolizer=symbolizer.symbolize_decode_result,
    )
    pre_parser_worker = PreParserWorker(
        ring_buffer=ring_buffer,
        pre_parser=pre_parser,
        get_active_chip=serial_engine.active_chip_profile,
    )
    knowledge_store = HybridKnowledgeStore(knowledge_dir)
    llm_config_store = LlmConfigStore(knowledge_dir / "llm_config.json")
    diagnostician = RagDiagnostician(
        config_store=llm_config_store,
        knowledge_store=knowledge_store,
        fault_store=fault_store,
        ring_buffer=ring_buffer,
        streamer=chat_streamer,
        fault_enricher=pre_parser.ensure_symbolized,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        application.state.pre_parser_worker.start()
        try:
            yield
        finally:
            application.state.pre_parser_worker.stop()
            application.state.serial_engine.disconnect()

    application = FastAPI(
        title="MCU Log & Manual RAG Diagnostic Terminal",
        version="0.6.0",
        lifespan=lifespan,
    )
    application.state.settings = cfg
    application.state.ring_buffer = ring_buffer
    application.state.chip_registry = chip_registry
    application.state.arch_registry = arch_registry
    application.state.serial_engine = serial_engine
    application.state.fault_store = fault_store
    application.state.pre_parser = pre_parser
    application.state.pre_parser_worker = pre_parser_worker
    application.state.knowledge_store = knowledge_store
    application.state.llm_config_store = llm_config_store
    application.state.diagnostician = diagnostician
    application.state.debug_config_store = debug_config_store
    application.state.symbolizer = symbolizer
    application.state.swd_reader = swd_reader
    application.state.svd_store = svd_store
    application.state.peripheral_inspector = peripheral_inspector

    application.include_router(api_router)
    application.include_router(ws_router)
    application.mount("/static", StaticFiles(directory=str(cfg.static_dir)), name="static")

    @application.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(cfg.static_dir / "index.html")

    return application


app = create_app()
