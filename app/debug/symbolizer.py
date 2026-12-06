from __future__ import annotations

import re
import threading
from pathlib import Path

from app.core.arch.base import FaultDecodeResult
from app.core.source_location import SnippetLine, SourceLocation
from app.debug.tools_config import CommandRunner, DebugToolsConfigStore, default_runner

_HEX_LINE_RE = re.compile(r"^0x[0-9a-fA-F]+$")
_LINE_DIGITS_RE = re.compile(r"^(\d+)")


def _is_exc_return(value: int) -> bool:
    return (value & 0xFFFFFF00) == 0xFFFFFF00


def _parse_file_line(text: str) -> tuple[str, int]:
    file_part, _, line_part = text.strip().rpartition(":")
    if not file_part:
        return text.strip(), 0
    m = _LINE_DIGITS_RE.match(line_part.strip())
    return (file_part, int(m.group(1))) if m else (file_part, 0)


def parse_addr2line_output(output: str) -> list[list[tuple[str, str]]]:
    """
    Parse `addr2line -a -f -C -i` output into per-address frame lists.

    Each address block = [(function, file:line), (inlined_by_function, file:line), ...].
    """
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    blocks: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] | None = None
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if _HEX_LINE_RE.match(line):
            current = []
            blocks.append(current)
            idx += 1
            continue
        if current is not None and idx + 1 < len(lines) and not _HEX_LINE_RE.match(lines[idx + 1]):
            current.append((line, lines[idx + 1]))
            idx += 2
        else:
            idx += 1
    return blocks


class ElfSymbolizer:
    """Translate PC/LR addresses into function + C source line + code snippet via addr2line."""

    def __init__(
        self,
        config_store: DebugToolsConfigStore,
        runner: CommandRunner | None = None,
        snippet_radius: int = 4,
    ) -> None:
        self._config = config_store
        self._runner = runner or default_runner
        self._radius = snippet_radius
        self._file_cache: dict[tuple[str, float], list[str]] = {}
        self._lock = threading.Lock()

    def is_ready(self) -> bool:
        elf = self._config.get().elf_path
        return bool(elf and Path(elf).is_file() and self._config.resolve_addr2line())

    def symbolize(self, targets: list[tuple[str, int]]) -> tuple[SourceLocation, ...]:
        """Resolve [(role, address), ...]; returns only addresses that map to real source."""
        if not targets:
            return ()
        elf = self._config.get().elf_path
        tool = self._config.resolve_addr2line()
        if not elf or not Path(elf).is_file() or not tool:
            return ()

        cmd = [tool, "-e", elf, "-a", "-f", "-C", "-i", *[f"0x{addr:08x}" for _, addr in targets]]
        code, output = self._runner(cmd, 10.0)
        if code != 0:
            return ()

        results: list[SourceLocation] = []
        for (role, addr), frames in zip(targets, parse_addr2line_output(output)):
            if not frames:
                continue
            function, file_line = frames[0]
            file_path, line_no = _parse_file_line(file_line)
            if file_path.startswith("??") or line_no <= 0:
                continue
            inlined = tuple(
                f"{fn} @ {Path(_parse_file_line(fl)[0]).name}:{_parse_file_line(fl)[1]}"
                for fn, fl in frames[1:]
            )
            results.append(
                SourceLocation(
                    role=role,
                    address_hex=f"0x{addr:08X}",
                    function=function if function != "??" else "(unknown)",
                    file=file_path,
                    line=line_no,
                    snippet=self._read_snippet(file_path, line_no),
                    inlined_by=inlined,
                )
            )
        return tuple(results)

    def symbolize_decode_result(self, result: FaultDecodeResult) -> tuple[SourceLocation, ...]:
        """Pick crash PC and caller LR from a decoded fault and symbolize them."""
        regs = {reg.name: reg.value for reg in result.registers}
        targets: list[tuple[str, int]] = []
        pc = regs.get("PC")
        if pc is not None and 0 < pc < 0xE0000000 and not _is_exc_return(pc):
            targets.append(("PC 崩溃指令", pc & ~1))
        lr = regs.get("LR")
        if lr is not None and 0 < lr < 0xE0000000 and not _is_exc_return(lr):
            # LR holds the return address (Thumb bit set); step back into the BL to get the call site.
            targets.append(("LR 调用位置", max(0, (lr & ~1) - 2)))
        try:
            return self.symbolize(targets)
        except Exception:
            return ()

    def _read_snippet(self, file_path: str, line_no: int) -> tuple[SnippetLine, ...]:
        path = Path(file_path)
        if not path.is_file():
            return ()
        try:
            key = (str(path), path.stat().st_mtime)
            with self._lock:
                lines = self._file_cache.get(key)
            if lines is None:
                raw = path.read_bytes()
                for encoding in ("utf-8", "gbk"):
                    try:
                        text = raw.decode(encoding)
                        break
                    except UnicodeDecodeError:
                        continue
                else:
                    text = raw.decode("utf-8", errors="replace")
                lines = text.splitlines()
                with self._lock:
                    self._file_cache[key] = lines
        except OSError:
            return ()

        start = max(1, line_no - self._radius)
        end = min(len(lines), line_no + self._radius)
        return tuple(
            SnippetLine(line_no=n, text=lines[n - 1].rstrip(), is_target=(n == line_no))
            for n in range(start, end + 1)
        )
