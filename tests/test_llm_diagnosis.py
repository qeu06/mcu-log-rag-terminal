from __future__ import annotations

import json
import shutil
from collections.abc import AsyncIterator
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.arch import create_default_arch_registry
from app.core.chip_registry import ChipRegistry
from app.core.pre_parser import FaultPreParser, FaultStore
from app.core.ring_buffer import LogRingBuffer
from app.llm.client import StreamDelta
from app.llm.config_store import LlmConfigStore, LlmSettings, mask_api_key
from app.llm.diagnostician import DiagnosisRequestSpec, RagDiagnostician
from app.main import create_app
from app.rag.knowledge_store import HybridKnowledgeStore


def _create_mini_manual(pdf_path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 70), "7.3.7 APB2外设时钟使能寄存器(RCC_APB2ENR)")
    page.insert_text(
        (50, 100),
        "偏移地址：0x18 复位值：0x0000 0000 位14 USART1EN: 1=USART1时钟开启 0=关闭",
    )
    doc.set_toc(
        [
            [1, "7 复位和时钟控制(RCC)", 1, 60],
            [2, "7.3.7 APB2外设时钟使能寄存器(RCC_APB2ENR)", 1, 68],
        ]
    )
    doc.save(pdf_path)
    doc.close()


def test_llm_config_masking_and_modes(tmp_path: Path) -> None:
    assert mask_api_key("sk-1234567890abcd") == "sk-1****abcd"
    store = LlmConfigStore(tmp_path / "llm_config.json")
    assert store.resolve_effective_mode() == "offline"

    updated = store.update(
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
        api_key="sk-testsecret9988",
    )
    assert updated.model == "deepseek-chat"
    assert store.resolve_effective_mode() == "deepseek"

    # Masked sentinel must not overwrite saved key
    store.update(api_key="sk-t****9988")
    assert store.get().api_key == "sk-testsecret9988"


def test_offline_fallback_and_deepseek_stream_api(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    profiles_dir = tmp_path / "chips"
    shutil.copytree(repo_root / "profiles" / "chips", profiles_dir)

    pdf_path = tmp_path / "mini_rm.pdf"
    _create_mini_manual(pdf_path)

    settings = Settings(
        project_root=repo_root,
        profiles_dir=profiles_dir,
        logs_dir=tmp_path / "logs",
        static_dir=repo_root / "app" / "static",
        knowledge_dir=tmp_path / "knowledge",
    )

    # 1. Test offline deterministic synthesis via HTTP SSE
    app_offline = create_app(settings=settings)
    with TestClient(app_offline) as client:
        client.post(
            "/api/rag/ingest",
            json={"chip_id": "stm32f103", "pdf_path": str(pdf_path), "document_id": "RM-MINI"},
        )
        fault_resp = client.post(
            "/api/faults/analyze",
            json={
                "chip_id": "stm32f103",
                "raw_log": "HardFault_Handler\nSCB->HFSR=0x40000000\nSCB->CFSR=0x00008200\nSCB->BFAR=0x40021000",
            },
        )
        fault_id = fault_resp.json()["fault_id"]

        with client.stream(
            "POST",
            "/api/diagnose/stream",
            json={"chip_id": "stm32f103", "fault_id": fault_id},
        ) as resp:
            assert resp.status_code == 200
            events = [
                json.loads(line[5:].strip())
                for line in resp.iter_lines()
                if line.startswith("data:")
            ]

        meta = next(e for e in events if e["type"] == "meta")
        assert meta["mode"] == "offline"
        assert meta["citations"][0]["page_start"] == 1
        full_text = "".join(e["text"] for e in events if e["type"] == "token")
        assert "PRECISERR" in full_text
        assert "[P.1]" in full_text
        assert any(e["type"] == "done" for e in events)

    # 2. Test DeepSeek streaming path with mocked SSE token & reasoning streamer
    async def fake_deepseek_streamer(
        _llm_cfg: LlmSettings, messages: list[dict[str, str]]
    ) -> AsyncIterator[StreamDelta]:
        assert "RCC" in messages[1]["content"]
        assert "[P.1]" in messages[1]["content"]
        yield StreamDelta(kind="reasoning", text="Checking CFSR bit 9 and bit 15...")
        yield StreamDelta(kind="token", text="## 1. 根因分析\nRCC时钟未使能 [P.1]")

    app_ds = create_app(settings=settings, chat_streamer=fake_deepseek_streamer)
    with TestClient(app_ds) as client:
        cfg_resp = client.post(
            "/api/llm/config",
            json={
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-reasoner",
                "api_key": "sk-deepseek-demo-1234",
            },
        )
        assert cfg_resp.status_code == 200
        assert cfg_resp.json()["effective_mode"] == "deepseek"
        assert "****" in cfg_resp.json()["api_key_masked"]

        with client.stream(
            "POST",
            "/api/diagnose/stream",
            json={
                "chip_id": "stm32f103",
                "selected_log": "SCB->CFSR=0x00008200 SCB->BFAR=0x40021000",
                "project_macros": "#define USE_FULL_ASSERT 1",
            },
        ) as resp:
            events = [
                json.loads(line[5:].strip())
                for line in resp.iter_lines()
                if line.startswith("data:")
            ]

        assert any(e["type"] == "reasoning" for e in events)
        tokens = "".join(e["text"] for e in events if e["type"] == "token")
        assert "[P.1]" in tokens
        done_evt = next(e for e in events if e["type"] == "done")
        assert done_evt["ttft_ms"] >= 0.0
