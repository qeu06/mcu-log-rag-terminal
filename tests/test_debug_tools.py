from __future__ import annotations

import json
import shutil
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.core.arch.base import DecodedRegister, FaultDecodeResult
from app.debug.swd_reader import (
    OpenOcdSwdReader,
    locate_exception_frame,
    parse_openocd_memory,
    parse_openocd_registers,
)
from app.debug.symbolizer import ElfSymbolizer, parse_addr2line_output
from app.debug.tools_config import DebugToolsConfigStore
from app.llm.client import StreamDelta
from app.main import create_app


def _make_fake_elf_and_tools(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    src = tmp_path / "stm32f103_fault_probe.c"
    src.write_text(
        "\n".join(
            [
                '#include "stm32f103_fault_probe.h"',
                "void FaultProbe_TriggerBusFault(void) {",
                "  volatile uint32_t *bad_reg = (volatile uint32_t *)0x40021000UL;",
                "  *bad_reg = 0x12345678UL;",
                "}",
                "void FaultProbe_TriggerDivZero(void) {",
                "  volatile int b = 0;",
                "  (void)(100 / b);",
                "}",
            ]
        ),
        encoding="utf-8",
    )
    elf = tmp_path / "Demotest.elf"
    elf.write_bytes(b"\x7fELFdummy")
    addr2line = tmp_path / "arm-none-eabi-addr2line.exe"
    addr2line.write_bytes(b"stub")
    openocd = tmp_path / "openocd.exe"
    openocd.write_bytes(b"stub")
    return src, elf, addr2line, openocd


def test_parse_addr2line_output_and_symbolizer(tmp_path: Path) -> None:
    src, elf, addr2line, _ = _make_fake_elf_and_tools(tmp_path)
    raw = "\n".join(
        [
            "0x08001b50",
            "FaultProbe_TriggerBusFault",
            f"{src}:4 (discriminator 2)",
            "main",
            f"{src}:1 (inlined by)",
            "0x08001a0e",
            "CLI_DispatchCommand",
            f"{src}:7",
        ]
    )
    blocks = parse_addr2line_output(raw)
    assert len(blocks) == 2
    assert blocks[0][0][0] == "FaultProbe_TriggerBusFault"
    assert blocks[0][1][0] == "main"

    captured_cmds: list[list[str]] = []

    def fake_runner(cmd: list[str], timeout_sec: float) -> tuple[int, str]:
        captured_cmds.append(cmd)
        return 0, raw

    store = DebugToolsConfigStore(tmp_path / "debug_tools.json")
    store.update(elf_path=str(elf), addr2line_path=str(addr2line))
    symbolizer = ElfSymbolizer(store, runner=fake_runner, snippet_radius=2)
    assert symbolizer.is_ready() is True

    result = FaultDecodeResult(
        arch="arm-cortex-m",
        fault_kind="BusFault",
        severity="critical",
        registers=(
            DecodedRegister(name="PC", raw_hex="0x08001B50", value=0x08001B50),
            DecodedRegister(name="LR", raw_hex="0x08001A11", value=0x08001A11),
        ),
    )
    locs = symbolizer.symbolize_decode_result(result)
    assert len(locs) == 2
    assert captured_cmds[0][-2:] == ["0x08001b50", "0x08001a0e"]

    pc_loc = locs[0]
    assert pc_loc.role == "PC 崩溃指令"
    assert pc_loc.function == "FaultProbe_TriggerBusFault"
    assert pc_loc.short_file == "stm32f103_fault_probe.c"
    assert pc_loc.line == 4
    assert pc_loc.inlined_by == ("main @ stm32f103_fault_probe.c:1",)
    target_lines = [s for s in pc_loc.snippet if s.is_target]
    assert len(target_lines) == 1
    assert target_lines[0].line_no == 4
    assert "*bad_reg = 0x12345678UL;" in target_lines[0].text


def test_swd_parsers_and_frame_recovery() -> None:
    reg_out = "\n".join(
        [
            "pc (/32): 0x08000512",
            "lr (/32): 0xfffffff9",
            "msp (/32): 0x20004fc0",
            "psp (/32): 0x20004000",
            "xPSR (/32): 0x01000003",
        ]
    )
    regs = parse_openocd_registers(reg_out)
    assert regs["pc"] == 0x08000512
    assert regs["lr"] == 0xFFFFFFF9
    assert regs["xpsr"] == 0x01000003

    mem_out = (
        "0x20004fc0: 00000001 00000002 00000003 00000004 \n"
        "0x20004fd0: 00000005 08001a11 08001b50 01000000 \n"
    )
    mem = parse_openocd_memory(mem_out)
    frame, method = locate_exception_frame(mem, lr=0xFFFFFFF9, msp=0x20004FC0, psp=0x20004000)
    assert frame is not None
    assert "exact" in method
    assert frame[5] == 0x08001A11
    assert frame[6] == 0x08001B50

    # Stack-scan fallback when handler prologue overwrote LR and pushed EXC_RETURN -> PSP
    mem_psp = parse_openocd_memory(
        "0x20004fc0: 20004ff0 fffffffd \n"
        "0x20004000: 11111111 22222222 33333333 44444444 \n"
        "0x20004010: 55555555 08001201 08001b50 61000000 \n"
    )
    frame2, method2 = locate_exception_frame(mem_psp, lr=0x08000501, msp=0x20004FC0, psp=0x20004000)
    assert frame2 is not None
    assert "stack-scan" in method2
    assert "PSP" in method2
    assert frame2[6] == 0x08001B50


def test_debug_api_swd_symbolize_and_diagnosis(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    profiles_dir = tmp_path / "chips"
    shutil.copytree(repo_root / "profiles" / "chips", profiles_dir)
    src, elf, addr2line, openocd = _make_fake_elf_and_tools(tmp_path)

    captured_messages: list[list[dict[str, str]]] = []

    async def fake_streamer(settings, messages: list[dict[str, str]]) -> AsyncIterator[StreamDelta]:
        captured_messages.append(messages)
        yield StreamDelta(kind="token", text="## 诊断完成\n已命中 FaultProbe_TriggerBusFault")

    def fake_runner(cmd: list[str], timeout_sec: float) -> tuple[int, str]:
        exe_name = Path(cmd[0]).name.lower()
        if "addr2line" in exe_name:
            out_lines: list[str] = []
            for arg in cmd:
                if arg.startswith("0x"):
                    addr_val = int(arg, 16)
                    if addr_val == 0x08001B50:
                        out_lines += [arg, "FaultProbe_TriggerBusFault", f"{src}:4"]
                    elif addr_val == 0x08001BAC:
                        out_lines += [arg, "FaultProbe_TriggerDivZero", f"{src}:8"]
                    else:
                        out_lines += [arg, "??", "??:0"]
            return 0, "\n".join(out_lines)

        joined = " ".join(cmd)
        if "0xE000ED24" in joined:
            # OpenOCD Pass 1: halted in HardFault with PRECISERR + BFAR=0x40021000 (RCC)
            return 0, "\n".join(
                [
                    "pc (/32): 0x08000420",
                    "lr (/32): 0xfffffff9",
                    "sp (/32): 0x20004fc0",
                    "msp (/32): 0x20004fc0",
                    "psp (/32): 0x20004000",
                    "xPSR (/32): 0x01000003",
                    "0xe000ed24: 00000000 00008200 40000000 00000000 00000000 40021000 00000000",
                ]
            )
        # OpenOCD Pass 2: MSP frame dump
        return 0, "\n".join(
            [
                "0x20004fc0: 00000001 00000002 00000003 00000004",
                "0x20004fd0: 00000005 08001bad 08001b50 01000000",
            ]
        )

    settings = Settings(
        project_root=repo_root,
        profiles_dir=profiles_dir,
        logs_dir=tmp_path / "logs",
        static_dir=repo_root / "app" / "static",
        knowledge_dir=tmp_path / "knowledge",
        ws_batch_interval_ms=20,
    )
    app = create_app(settings=settings, chat_streamer=fake_streamer, debug_runner=fake_runner)

    with TestClient(app) as client:
        # 1. Invalid ELF rejected with 404
        bad_cfg = client.post("/api/debug/config", json={"elf_path": str(tmp_path / "missing.elf")})
        assert bad_cfg.status_code == 404

        # 2. Configure valid ELF + tool stubs
        cfg_resp = client.post(
            "/api/debug/config",
            json={
                "elf_path": str(elf),
                "addr2line_path": str(addr2line),
                "openocd_path": str(openocd),
                "openocd_interface": "interface/stlink.cfg",
            },
        )
        assert cfg_resp.status_code == 200
        cfg_data = cfg_resp.json()
        assert cfg_data["elf_exists"] is True
        assert cfg_data["addr2line_resolved"] == str(addr2line)
        assert cfg_data["openocd_resolved"] == str(openocd)

        # 3. Direct address symbolization endpoint
        sym_resp = client.post("/api/debug/symbolize", json={"addresses": ["0x08001b50"]})
        assert sym_resp.status_code == 200
        sym_list = sym_resp.json()
        assert len(sym_list) == 1
        assert sym_list[0]["function"] == "FaultProbe_TriggerBusFault"
        assert sym_list[0]["line"] == 4
        assert any(s["is_target"] for s in sym_list[0]["snippet"])

        # 4. Zero-intrusion SWD readout creates decoded fault + auto source locations
        swd_resp = client.post("/api/debug/swd/read", json={"chip_id": "stm32f103", "resume_after": True})
        assert swd_resp.status_code == 200
        swd = swd_resp.json()
        assert swd["ok"] is True
        assert swd["fault_detected"] is True
        assert swd["exception_name"] == "HardFault"
        assert swd["fault"]["fault_kind"] == "BusFault"
        assert swd["fault"]["peripheral_hits"][0]["region_name"] == "RCC"
        assert len(swd["fault"]["source_locations"]) >= 1
        assert swd["fault"]["source_locations"][0]["function"] == "FaultProbe_TriggerBusFault"
        assert swd["fault"]["source_locations"][0]["line"] == 4

        swd_fault_id = swd["fault"]["fault_id"]

        # 5. Fault manual symbolize endpoint on an unsymbolized pasted fault (clear ELF temporarily or analyze)
        manual_fault = client.post(
            "/api/faults/analyze",
            json={
                "chip_id": "stm32f103",
                "raw_log": "UsageFault\nSCB->CFSR = 0x02000000\nPC=0x08001BAC\n",
            },
        ).json()
        assert manual_fault["source_locations"][0]["function"] == "FaultProbe_TriggerDivZero"

        sym_fault = client.post(f"/api/faults/{manual_fault['fault_id']}/symbolize")
        assert sym_fault.status_code == 200
        assert sym_fault.json()["source_locations"][0]["line"] == 8

        # 6. Offline diagnosis report includes resolved C source snippet
        client.post("/api/llm/config", json={"provider": "offline"})
        offline_sse = client.post(
            "/api/diagnose/stream",
            json={"chip_id": "stm32f103", "fault_id": swd_fault_id},
        )
        assert offline_sse.status_code == 200
        assert "FaultProbe_TriggerBusFault" in offline_sse.text
        assert "*bad_reg = 0x12345678UL;" in offline_sse.text

        # 7. Online DeepSeek prompt builder injects ELF source locations & snippet
        client.post("/api/llm/config", json={"provider": "deepseek", "api_key": "sk-test-123"})
        online_sse = client.post(
            "/api/diagnose/stream",
            json={"chip_id": "stm32f103", "fault_id": swd_fault_id},
        )
        assert online_sse.status_code == 200
        assert len(captured_messages) == 1
        user_prompt = captured_messages[0][1]["content"]
        assert "FaultProbe_TriggerBusFault" in user_prompt
        assert "stm32f103_fault_probe.c:4" in user_prompt
        assert "*bad_reg = 0x12345678UL;" in user_prompt
