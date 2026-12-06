from __future__ import annotations

import shutil
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_test_app(tmp_path: Path):
    repo_root = Path(__file__).resolve().parent.parent
    profiles_dir = tmp_path / "chips"
    shutil.copytree(repo_root / "profiles" / "chips", profiles_dir)
    settings = Settings(
        project_root=repo_root,
        profiles_dir=profiles_dir,
        logs_dir=tmp_path / "logs",
        static_dir=repo_root / "app" / "static",
        knowledge_dir=tmp_path / "knowledge",
        ws_batch_interval_ms=20,
    )
    return create_app(settings=settings)


def test_rest_and_websocket_virtual_session(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        assert client.get("/").status_code == 200
        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200

        chips = client.get("/api/chips").json()
        assert any(c["chip_id"] == "stm32f103" for c in chips)

        # Register a second chip dynamically via API
        new_chip = {
            "chip_id": "stm32f407",
            "display_name": "STM32F407xx (ARM Cortex-M4)",
            "vendor": "STMicroelectronics",
            "family": "STM32F4",
            "arch": "arm-cortex-m4",
            "manual": {"document_id": "RM0090", "title": "STM32F407 Reference Manual"},
            "fault_patterns": [],
            "memory_map": [],
        }
        reg_resp = client.post("/api/chips", json=new_chip)
        assert reg_resp.status_code == 201

        with client.websocket_connect("/ws/terminal") as ws:
            snap = ws.receive_json()
            assert snap["type"] == "snapshot"

            conn = client.post(
                "/api/serial/connect",
                json={
                    "mode": "virtual",
                    "port": "VIRTUAL_STM32F103",
                    "baudrate": 921600,
                    "chip_id": "stm32f103",
                    "sim_lines_per_sec": 200,
                    "sim_fault_interval_sec": 0.0,
                },
            )
            assert conn.status_code == 200
            assert conn.json()["connected"] is True

            send_resp = client.post(
                "/api/serial/send",
                json={"payload": "PING", "encoding": "ascii", "line_ending": "crlf"},
            )
            assert send_resp.status_code == 200

            burst_resp = client.post(
                "/api/serial/simulator/burst",
                json={"line_count": 500, "include_fault": True},
            )
            assert burst_resp.status_code == 200

            collected_texts: list[str] = []
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not any(
                "HardFault_Handler" in line for line in collected_texts
            ):
                msg = ws.receive_json()
                for line in msg.get("lines", []):
                    collected_texts.append(line["text"])

            assert len(collected_texts) >= 500
            assert any("PONG" in line for line in collected_texts)
            assert any("HardFault_Handler" in line for line in collected_texts)

            disc = client.post("/api/serial/disconnect")
            assert disc.status_code == 200
            assert disc.json()["connected"] is False

        export_resp = client.get("/api/logs/export")
        assert export_resp.status_code == 200
        assert "HardFault_Handler" in export_resp.text

        # Wait briefly for PreParserWorker stale timeout to finalize live virtual fault
        faults_list: list[dict] = []
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            faults_list = client.get("/api/faults").json()
            if faults_list:
                break
            time.sleep(0.05)

        assert len(faults_list) >= 1
        latest_fault = faults_list[0]
        assert latest_fault["fault_kind"] == "BusFault"
        assert latest_fault["peripheral_hits"][0]["region_name"] == "RCC"

        detail = client.get(f"/api/faults/{latest_fault['fault_id']}")
        assert detail.status_code == 200
        assert len(detail.json()["context_lines"]) >= 10

        # Standalone manual dump analysis endpoint
        manual = client.post(
            "/api/faults/analyze",
            json={
                "chip_id": "stm32f103",
                "raw_log": "UsageFault\nSCB->CFSR = 0x02000000\nLR=0xFFFFFFFD",
            },
        )
        assert manual.status_code == 200
        assert manual.json()["fault_kind"] == "UsageFault"
        assert manual.json()["registers"][0]["active_bits"][0]["name"] == "DIVBYZERO"

        # Stage 3 RAG upload/ingest/search/page render endpoint verification
        import pymupdf

        pdf_file = tmp_path / "mini_rm.pdf"
        doc = pymupdf.open()
        p = doc.new_page()
        p.insert_text((50, 80), "7.3.7 APB2外设时钟使能寄存器(RCC_APB2ENR)")
        p.insert_text((50, 110), "偏移地址：0x18 复位值：0x0000 0000 位14 USART1EN: USART1时钟使能")
        doc.set_toc([[1, "7 复位和时钟控制(RCC)", 1, 60], [2, "7.3.7 APB2外设时钟使能寄存器(RCC_APB2ENR)", 1, 70]])
        doc.save(pdf_file)
        doc.close()

        ingest_resp = client.post(
            "/api/rag/ingest",
            json={"chip_id": "stm32f103", "pdf_path": str(pdf_file), "document_id": "MINI-RM"},
        )
        assert ingest_resp.status_code == 200
        assert ingest_resp.json()["chunk_count"] >= 1

        manuals = client.get("/api/rag/manuals").json()
        assert manuals[0]["document_id"] == "MINI-RM"

        search_resp = client.post(
            "/api/rag/search",
            json={"chip_id": "stm32f103", "query": "RCC_APB2ENR USART1EN", "top_k": 3},
        )
        assert search_resp.status_code == 200
        assert len(search_resp.json()["hits"]) >= 1
        assert search_resp.json()["hits"][0]["page_start"] == 1

        page_png = client.get("/api/rag/manuals/stm32f103/page/1.png")
        assert page_png.status_code == 200
        assert page_png.content.startswith(b"\x89PNG")
