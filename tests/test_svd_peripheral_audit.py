from __future__ import annotations

import shutil
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.core.svd_parser import SvdCatalogStore, parse_svd_bytes
from app.llm.client import StreamDelta
from app.main import create_app

_SAMPLE_F4_SVD = b"""<?xml version="1.0" encoding="utf-8"?>
<device schemaVersion="1.1">
  <vendor>STMicroelectronics</vendor>
  <name>STM32F407VG</name>
  <description>STM32F407 Cortex-M4 Test SVD</description>
  <cpu>
    <name>CM4</name>
    <endian>little</endian>
  </cpu>
  <size>32</size>
  <resetValue>0x00000000</resetValue>
  <peripherals>
    <peripheral>
      <name>RCC</name>
      <groupName>RCC</groupName>
      <baseAddress>0x40023800</baseAddress>
      <addressBlock><offset>0</offset><size>0x400</size></addressBlock>
      <registers>
        <register>
          <name>APB2ENR</name>
          <addressOffset>0x44</addressOffset>
          <resetValue>0x00000000</resetValue>
          <fields>
            <field>
              <name>USART1EN</name>
              <description>USART1 clock enable</description>
              <bitRange>[4:4]</bitRange>
            </field>
          </fields>
        </register>
      </registers>
    </peripheral>
    <peripheral>
      <name>USART1</name>
      <groupName>USART</groupName>
      <baseAddress>0x40011000</baseAddress>
      <addressBlock><offset>0</offset><size>0x400</size></addressBlock>
      <registers>
        <register>
          <name>SR</name>
          <addressOffset>0x00</addressOffset>
          <resetValue>0x000000C0</resetValue>
          <fields>
            <field><name>ORE</name><description>Overrun error</description><lsb>3</lsb><msb>3</msb></field>
            <field>
              <name>MODE</name>
              <description>Sample enum field</description>
              <bitOffset>4</bitOffset>
              <bitWidth>2</bitWidth>
              <enumeratedValues>
                <enumeratedValue><name>FAST</name><description>Fast mode</description><value>2</value></enumeratedValue>
              </enumeratedValues>
            </field>
          </fields>
        </register>
        <register>
          <name>CR1</name>
          <addressOffset>0x0C</addressOffset>
          <resetValue>0x00000000</resetValue>
          <fields>
            <field><name>UE</name><description>USART enable</description><bitOffset>13</bitOffset><bitWidth>1</bitWidth></field>
          </fields>
        </register>
      </registers>
    </peripheral>
    <peripheral derivedFrom="USART1">
      <name>USART2</name>
      <baseAddress>0x40004400</baseAddress>
    </peripheral>
  </peripherals>
</device>
"""


def test_svd_parser_handles_derived_from_and_all_bit_ranges() -> None:
    schema, catalog = parse_svd_bytes(_SAMPLE_F4_SVD, source_name="STM32F407VG.svd")
    assert schema.chip_id == "stm32f407vg"
    assert schema.arch == "arm-cortex-m4"
    assert schema.debug.openocd_target == "target/stm32f4x.cfg"
    assert "USART2" in catalog.peripherals
    assert catalog.peripherals["USART2"].base_address == 0x40004400
    assert len(catalog.peripherals["USART2"].registers) == 2

    sr = catalog.peripherals["USART1"].registers[0]
    assert sr.name == "SR"
    fields_by_name = {f.name: f for f in sr.fields}
    assert fields_by_name["ORE"].bit_offset == 3
    assert fields_by_name["ORE"].bit_width == 1
    assert fields_by_name["MODE"].bit_offset == 4
    assert fields_by_name["MODE"].bit_width == 2
    assert fields_by_name["MODE"].enumerated_values["2"] == "FAST: Fast mode"

    rcc_en = catalog.peripherals["RCC"].registers[0].fields[0]
    assert rcc_en.name == "USART1EN"
    assert rcc_en.bit_offset == 4
    assert rcc_en.bit_width == 1


def test_bundled_stm32f103_svd_and_simulated_audits(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    profiles_dir = tmp_path / "chips"
    shutil.copytree(repo_root / "profiles" / "chips", profiles_dir)

    svd_store = SvdCatalogStore(tmp_path / "svd_out", bundled_svd_dir=repo_root / "profiles" / "svd")
    cat = svd_store.get("stm32f103")
    assert cat is not None
    for name in ("RCC", "USART1", "USART2", "I2C1", "I2C2", "SPI1", "GPIOA", "GPIOB", "TIM1", "TIM2", "ADC1"):
        assert name in cat.peripherals
        assert len(cat.peripherals[name].registers) >= 3

    settings = Settings(
        project_root=repo_root,
        profiles_dir=profiles_dir,
        logs_dir=tmp_path / "logs",
        static_dir=repo_root / "app" / "static",
        knowledge_dir=tmp_path / "knowledge",
        svd_dir=repo_root / "profiles" / "svd",
        ws_batch_interval_ms=20,
    )
    app = create_app(settings=settings)

    with TestClient(app) as client:
        # 1. Inspectable peripheral listing
        periphs = client.get("/api/chips/stm32f103/peripherals/inspectable").json()
        assert any(p["name"] == "I2C1" and p["register_count"] == 7 for p in periphs)

        # 2. Simulated scenario: forgot RCC USART1 clock
        res_noclk = client.post(
            "/api/debug/swd/peripheral",
            json={"chip_id": "stm32f103", "peripheral": "USART1", "simulate_scenario": "usart1_no_clk"},
        ).json()
        assert res_noclk["ok"] is True
        assert res_noclk["mode"] == "simulated"
        assert any(a["field"] == "USART1EN" and a["severity"] == "critical" for a in res_noclk["health_alerts"])
        assert any(a["field"] == "UE" for a in res_noclk["health_alerts"])

        # 3. Simulated scenario: I2C1 BUSY hang
        res_i2c = client.post(
            "/api/debug/swd/peripheral",
            json={"chip_id": "stm32f103", "peripheral": "I2C1", "simulate_scenario": "i2c1_busy_hang"},
        ).json()
        assert res_i2c["ok"] is True
        assert any(a["field"] == "BUSY" and a["severity"] == "critical" for a in res_i2c["health_alerts"])
        assert any(a["field"] == "AF" for a in res_i2c["health_alerts"])

        # 4. Simulated scenario: USART1 ORE error
        res_ore = client.post(
            "/api/debug/swd/peripheral",
            json={"chip_id": "stm32f103", "peripheral": "USART1", "simulate_scenario": "usart1_ore_error"},
        ).json()
        assert res_ore["ok"] is True
        assert any(a["field"] == "ORE" and a["severity"] == "critical" for a in res_ore["health_alerts"])


def test_svd_import_swd_peripheral_api_and_ai_diagnosis(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    profiles_dir = tmp_path / "chips"
    shutil.copytree(repo_root / "profiles" / "chips", profiles_dir)

    openocd_stub = tmp_path / "openocd.exe"
    openocd_stub.write_bytes(b"stub")

    captured_cmds: list[list[str]] = []
    captured_messages: list[list[dict[str, str]]] = []

    def fake_runner(cmd: list[str], timeout_sec: float) -> tuple[int, str]:
        captured_cmds.append(cmd)
        # Return OpenOCD mdw output for STM32F407 RCC_APB2ENR (USART1EN=1) + USART1 (ORE=1, UE=1)
        return 0, "\n".join(
            [
                "0x40023844: 00000010",
                "0x40011000: 000000e8 00000000 00000000 0000200c",
            ]
        )

    async def fake_streamer(settings, messages: list[dict[str, str]]) -> AsyncIterator[StreamDelta]:
        captured_messages.append(messages)
        yield StreamDelta(kind="token", text="## 1. 根因分析\n检测到 USART1_SR.ORE=1 接收溢出。")

    settings = Settings(
        project_root=repo_root,
        profiles_dir=profiles_dir,
        logs_dir=tmp_path / "logs",
        static_dir=repo_root / "app" / "static",
        knowledge_dir=tmp_path / "knowledge",
        svd_dir=repo_root / "profiles" / "svd",
        ws_batch_interval_ms=20,
    )
    app = create_app(settings=settings, chat_streamer=fake_streamer, debug_runner=fake_runner)

    with TestClient(app) as client:
        # 1. Upload STM32F407 CMSIS-SVD file dynamically
        imp = client.post(
            "/api/chips/import-svd",
            data={"chip_id": "stm32f407"},
            files={"file": ("STM32F407VG.svd", _SAMPLE_F4_SVD, "application/xml")},
        )
        assert imp.status_code == 201
        imp_data = imp.json()
        assert imp_data["chip_id"] == "stm32f407"
        assert imp_data["arch"] == "arm-cortex-m4"
        assert imp_data["openocd_target"] == "target/stm32f4x.cfg"
        assert imp_data["peripheral_count"] == 3

        # 2. Configure OpenOCD stub and run real SWD peripheral audit on imported chip
        cfg = client.post("/api/debug/config", json={"openocd_path": str(openocd_stub)})
        assert cfg.status_code == 200

        audit = client.post(
            "/api/debug/swd/peripheral",
            json={"chip_id": "stm32f407", "peripheral": "USART1", "include_rcc": True},
        )
        assert audit.status_code == 200
        audit_data = audit.json()
        assert audit_data["ok"] is True
        assert audit_data["mode"] == "swd"
        assert len(captured_cmds) == 1
        assert "target/stm32f4x.cfg" in captured_cmds[0]
        assert any(a["field"] == "ORE" and a["severity"] == "critical" for a in audit_data["health_alerts"])
        assert any(a["field"] == "USART1EN" and a["severity"] == "info" for a in audit_data["health_alerts"])

        # 3. Feed snapshot into Offline diagnosis
        client.post("/api/llm/config", json={"provider": "offline"})
        off_resp = client.post(
            "/api/diagnose/stream",
            json={
                "chip_id": "stm32f407",
                "peripheral_hint": "USART1",
                "peripheral_snapshot": audit_data["summary_text"],
            },
        )
        assert off_resp.status_code == 200
        assert "USART1_SR" in off_resp.text

        # 4. Feed snapshot into Online DeepSeek diagnosis and verify prompt injection
        client.post("/api/llm/config", json={"provider": "deepseek", "api_key": "sk-test-svd"})
        on_resp = client.post(
            "/api/diagnose/stream",
            json={
                "chip_id": "stm32f407",
                "peripheral_hint": "USART1",
                "peripheral_snapshot": audit_data["summary_text"],
            },
        )
        assert on_resp.status_code == 200
        assert len(captured_messages) == 1
        user_msg = captured_messages[0][1]["content"]
        assert "SWD 外设寄存器实时快照" in user_msg
        assert "USART1_SR" in user_msg
        assert "ORE" in user_msg
