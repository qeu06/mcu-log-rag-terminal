from __future__ import annotations

import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.core.chip_registry import ChipProfile
from app.debug.tools_config import CommandRunner, DebugToolsConfigStore, default_runner

_REG_LINE_RE = re.compile(r"^\s*(\w+)\s+\(/\d+\):\s*0x([0-9a-fA-F]+)", re.MULTILINE)
_MDW_LINE_RE = re.compile(r"^\s*0x([0-9a-fA-F]{8}):((?:\s+[0-9a-fA-F]{8})+)", re.MULTILINE)

_SCB_BASE = 0xE000ED24  # SHCSR, CFSR, HFSR, DFSR, MMFAR, BFAR, AFSR
_SCB_NAMES = ("SHCSR", "CFSR", "HFSR", "DFSR", "MMFAR", "BFAR", "AFSR")

_EXC_NAMES = {
    0: "Thread",
    1: "Reset",
    2: "NMI",
    3: "HardFault",
    4: "MemManage",
    5: "BusFault",
    6: "UsageFault",
    11: "SVCall",
    12: "DebugMon",
    14: "PendSV",
    15: "SysTick",
}
_FAULT_IPSR = {3, 4, 5, 6}


def _exception_name(ipsr: int) -> str:
    if ipsr in _EXC_NAMES:
        return _EXC_NAMES[ipsr]
    if ipsr >= 16:
        return f"IRQ{ipsr - 16}"
    return f"Exception{ipsr}"


def _is_exc_return(value: int) -> bool:
    return (value & 0xFFFFFF00) == 0xFFFFFF00


def _in_ram(addr: int) -> bool:
    return 0x20000000 <= addr < 0x40000000


def _is_code_addr(addr: int) -> bool:
    return 0 < addr < 0x20000000


def parse_openocd_registers(output: str) -> dict[str, int]:
    return {m.group(1).lower(): int(m.group(2), 16) for m in _REG_LINE_RE.finditer(output)}


def parse_openocd_memory(output: str) -> dict[int, int]:
    memory: dict[int, int] = {}
    for match in _MDW_LINE_RE.finditer(output):
        base = int(match.group(1), 16)
        for idx, word in enumerate(match.group(2).split()):
            memory[base + idx * 4] = int(word, 16)
    return memory


def _read_words(memory: dict[int, int], start: int, count: int) -> list[int] | None:
    words = [memory.get(start + i * 4) for i in range(count)]
    return None if any(w is None for w in words) else words  # type: ignore[return-value]


def _valid_frame(frame: list[int]) -> bool:
    stacked_pc, stacked_psr = frame[6], frame[7]
    return _is_code_addr(stacked_pc) and (stacked_pc & 1) == 0 and bool(stacked_psr & (1 << 24))


def locate_exception_frame(
    memory: dict[int, int],
    lr: int,
    msp: int,
    psp: int,
) -> tuple[list[int] | None, str]:
    """
    Find the hardware-stacked {R0,R1,R2,R3,R12,LR,PC,xPSR} frame.

    1. If live LR is still EXC_RETURN (e.g. CubeMX `while(1)` handler), choose MSP/PSP by bit 2.
    2. Otherwise the handler pushed EXC_RETURN with its prologue: scan MSP for it, frame follows.
    3. Fallback: first plausible frame on MSP.
    """
    def scan(sp: int, max_offset_words: int) -> list[int] | None:
        for off in range(max_offset_words):
            frame = _read_words(memory, sp + off * 4, 8)
            if frame and _valid_frame(frame):
                return frame
        return None

    if _is_exc_return(lr):
        use_psp = bool(lr & 0x4)
        frame = scan(psp, 3) if use_psp else scan(msp, 8)
        if frame:
            return frame, f"exact (LR=EXC_RETURN 0x{lr:08X}, {'PSP' if use_psp else 'MSP'})"

    for off in range(48):
        word = memory.get(msp + off * 4)
        if word is None or not _is_exc_return(word):
            continue
        if word & 0x4:
            frame = scan(psp, 3)
            if frame:
                return frame, f"stack-scan (EXC_RETURN 0x{word:08X} @MSP+{off * 4}, PSP)"
        else:
            for pad in (1, 2):
                frame = _read_words(memory, msp + (off + pad) * 4, 8)
                if frame and _valid_frame(frame):
                    return frame, f"stack-scan (EXC_RETURN 0x{word:08X} @MSP+{off * 4}, MSP)"

    frame = scan(msp, 40)
    if frame:
        return frame, "heuristic (first plausible frame on MSP)"
    return None, "none"


@dataclass
class SwdSnapshot:
    ok: bool
    fault_detected: bool = False
    ipsr: int | None = None
    exception_name: str = ""
    frame_method: str = ""
    halt_pc: int | None = None
    scb: dict[str, int] = field(default_factory=dict)
    dump_lines: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0
    error: str | None = None


class OpenOcdSwdReader:
    """Zero-intrusion fault-state readout over SWD (ST-Link/J-Link/CMSIS-DAP via OpenOCD)."""

    def __init__(self, config_store: DebugToolsConfigStore, runner: CommandRunner | None = None) -> None:
        self._config = config_store
        self._runner = runner or default_runner

    def build_base_command(self, chip: ChipProfile) -> tuple[list[str] | None, str | None]:
        return self._base_command(chip)

    def _base_command(self, chip: ChipProfile) -> tuple[list[str] | None, str | None]:
        cfg = self._config.get()
        tool = self._config.resolve_openocd()
        if not tool:
            return None, "未找到 openocd 可执行文件，请在“调试器设置”中填写 OpenOCD 路径。"
        target = cfg.openocd_target or chip.schema.debug.openocd_target
        if not target:
            return None, f"芯片 {chip.chip_id} 未配置 OpenOCD target 脚本（如 target/stm32f1x.cfg）。"

        cmd = [tool]
        tool_dir = Path(tool).resolve().parent
        for scripts in (tool_dir.parent / "share" / "openocd" / "scripts", tool_dir.parent / "scripts"):
            if scripts.is_dir():
                cmd += ["-s", str(scripts)]
                break
        cmd += ["-f", cfg.openocd_interface or "interface/stlink.cfg", "-f", target]
        if cfg.openocd_extra_args.strip():
            cmd += shlex.split(cfg.openocd_extra_args, posix=False)
        return cmd, None

    def read(self, chip: ChipProfile, resume_after: bool = True) -> SwdSnapshot:
        t0 = time.perf_counter()
        base, err = self._base_command(chip)
        if base is None:
            return SwdSnapshot(ok=False, error=err)

        # Pass 1: halt core, read core registers + SCB fault status block.
        pass1 = base + ["-c", "init", "-c", "halt"]
        for reg in ("pc", "lr", "sp", "msp", "psp", "xPSR"):
            pass1 += ["-c", f"reg {reg}"]
        pass1 += ["-c", f"mdw 0x{_SCB_BASE:08X} {len(_SCB_NAMES)}", "-c", "shutdown"]

        try:
            _, out1 = self._runner(pass1, 25.0)
        except Exception as exc:
            return SwdSnapshot(ok=False, error=f"OpenOCD 启动失败: {exc}")

        regs = parse_openocd_registers(out1)
        memory = parse_openocd_memory(out1)
        scb_words = _read_words(memory, _SCB_BASE, len(_SCB_NAMES))
        if "pc" not in regs or scb_words is None:
            tail = "\n".join(out1.strip().splitlines()[-8:])
            return SwdSnapshot(
                ok=False,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                error=f"SWD 读取失败（请检查 ST-Link 连接 / 是否被其他调试会话占用）:\n{tail}",
            )
        scb = dict(zip(_SCB_NAMES, scb_words))

        # Pass 2: dump stack windows to recover the exception frame, then resume.
        msp, psp, lr = regs.get("msp", 0), regs.get("psp", 0), regs.get("lr", 0)
        pass2 = base + ["-c", "init", "-c", "halt"]
        if _in_ram(msp):
            pass2 += ["-c", f"mdw 0x{msp:08X} 64"]
        if _in_ram(psp):
            pass2 += ["-c", f"mdw 0x{psp:08X} 16"]
        if resume_after:
            pass2 += ["-c", "resume"]
        pass2 += ["-c", "shutdown"]
        try:
            _, out2 = self._runner(pass2, 25.0)
            memory.update(parse_openocd_memory(out2))
        except Exception:
            pass

        xpsr = regs.get("xpsr", 0)
        ipsr = xpsr & 0x1FF
        exc_name = _exception_name(ipsr)
        frame, method = locate_exception_frame(memory, lr, msp, psp)
        fault_detected = ipsr in _FAULT_IPSR or scb["CFSR"] != 0 or (scb["HFSR"] & 0x40000002) != 0

        lines = [f"[SWD] OpenOCD halt snapshot: IPSR={ipsr} ({exc_name}) HaltPC 0x{regs['pc']:08X} frame: {method}"]
        if fault_detected:
            header = f"{exc_name}_Handler" if ipsr in _FAULT_IPSR else "HardFault status latched"
            lines.append(f"!!! {header} triggered !!! (SWD zero-intrusion readout)")
        lines += [
            f"SCB->HFSR = 0x{scb['HFSR']:08X}",
            f"SCB->CFSR = 0x{scb['CFSR']:08X}",
            f"SCB->BFAR = 0x{scb['BFAR']:08X}",
            f"SCB->MMFAR = 0x{scb['MMFAR']:08X}",
            f"SCB->SHCSR 0x{scb['SHCSR']:08X} DFSR 0x{scb['DFSR']:08X}",
        ]
        if frame:
            lines.append(f"R0=0x{frame[0]:08X} R1=0x{frame[1]:08X} R2=0x{frame[2]:08X} R3=0x{frame[3]:08X}")
            lines.append(f"R12=0x{frame[4]:08X} LR=0x{frame[5]:08X} PC=0x{frame[6]:08X} PSR=0x{frame[7]:08X}")
        lines.append(f"MSP=0x{msp:08X} PSP=0x{psp:08X}")

        return SwdSnapshot(
            ok=True,
            fault_detected=fault_detected,
            ipsr=ipsr,
            exception_name=exc_name,
            frame_method=method,
            halt_pc=regs["pc"],
            scb=scb,
            dump_lines=lines,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )
