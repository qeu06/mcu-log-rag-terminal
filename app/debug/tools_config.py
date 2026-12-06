from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

# (cmd, timeout_sec) -> (return_code, merged stdout+stderr text)
CommandRunner = Callable[[list[str], float], tuple[int, str]]


def default_runner(cmd: list[str], timeout_sec: float) -> tuple[int, str]:
    """Run an external tool without flashing a console window in windowed/frozen mode."""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout_sec,
        creationflags=creationflags,
    )
    return proc.returncode, proc.stdout.decode("utf-8", errors="replace")


def _candidate_roots() -> list[Path]:
    home = Path.home()
    roots = [home / ".eide" / "tools"]
    appdata = os.getenv("APPDATA")
    if appdata:
        roots.append(Path(appdata) / "xPacks" / "@xpack-dev-tools")
    for drive in "CDEFGH":
        roots.append(Path(f"{drive}:/toolchain"))
    return roots


def _glob_first(patterns: list[str]) -> str:
    for pattern in patterns:
        matches = sorted(glob.glob(pattern), reverse=True)
        for match in matches:
            if Path(match).is_file():
                return match
    return ""


def autodetect_addr2line() -> str:
    found = shutil.which("arm-none-eabi-addr2line")
    if found:
        return found
    exe = "arm-none-eabi-addr2line.exe" if os.name == "nt" else "arm-none-eabi-addr2line"
    patterns: list[str] = []
    for root in _candidate_roots():
        patterns.append(str(root / "*" / "bin" / exe))
        patterns.append(str(root / "*" / "*" / ".content" / "bin" / exe))
    for pf in ("C:/Program Files (x86)", "C:/Program Files"):
        patterns.append(f"{pf}/Arm GNU Toolchain arm-none-eabi/*/bin/{exe}")
        patterns.append(f"{pf}/GNU Arm Embedded Toolchain/*/bin/{exe}")
    patterns.append(f"C:/ST/STM32CubeIDE*/STM32CubeIDE/plugins/*gnu-tools-for-stm32*/tools/bin/{exe}")
    return _glob_first(patterns)


def autodetect_openocd() -> str:
    found = shutil.which("openocd")
    if found:
        return found
    exe = "openocd.exe" if os.name == "nt" else "openocd"
    patterns: list[str] = []
    for root in _candidate_roots():
        patterns.append(str(root / "openocd*" / "bin" / exe))
        patterns.append(str(root / "openocd" / "*" / ".content" / "bin" / exe))
    patterns.append(f"C:/ST/STM32CubeIDE*/STM32CubeIDE/plugins/*openocd*/tools/bin/{exe}")
    return _glob_first(patterns)


@dataclass
class DebugToolsConfig:
    elf_path: str = ""
    addr2line_path: str = ""
    openocd_path: str = ""
    openocd_interface: str = "interface/stlink.cfg"
    openocd_target: str = ""
    openocd_extra_args: str = ""


class DebugToolsConfigStore:
    """Persisted ELF / toolchain / probe settings with toolchain auto-detection."""

    def __init__(self, config_path: Path) -> None:
        self._path = config_path
        self._lock = threading.RLock()
        self._cfg = DebugToolsConfig()
        self._auto_cache: dict[str, str] = {}
        if self._path.exists():
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                for key in asdict(self._cfg):
                    if isinstance(raw.get(key), str):
                        setattr(self._cfg, key, raw[key])
            except Exception:
                pass

    def get(self) -> DebugToolsConfig:
        with self._lock:
            return DebugToolsConfig(**asdict(self._cfg))

    def update(self, **changes: str | None) -> DebugToolsConfig:
        with self._lock:
            for key, value in changes.items():
                if value is not None and hasattr(self._cfg, key):
                    setattr(self._cfg, key, value.strip().strip('"'))
            self._auto_cache.clear()
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(asdict(self._cfg), ensure_ascii=False, indent=2), encoding="utf-8")
            return DebugToolsConfig(**asdict(self._cfg))

    def _resolve(self, key: str, configured: str, detector: Callable[[], str]) -> str:
        if configured and Path(configured).is_file():
            return configured
        with self._lock:
            if key not in self._auto_cache:
                self._auto_cache[key] = detector()
            return self._auto_cache[key]

    def resolve_addr2line(self) -> str:
        return self._resolve("addr2line", self.get().addr2line_path, autodetect_addr2line)

    def resolve_openocd(self) -> str:
        return self._resolve("openocd", self.get().openocd_path, autodetect_openocd)
