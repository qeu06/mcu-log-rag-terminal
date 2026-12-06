from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePath


@dataclass(frozen=True)
class SnippetLine:
    line_no: int
    text: str
    is_target: bool


@dataclass(frozen=True)
class SourceLocation:
    """A firmware code address resolved to C source via ELF debug info (addr2line)."""

    role: str
    address_hex: str
    function: str
    file: str
    line: int
    snippet: tuple[SnippetLine, ...] = ()
    inlined_by: tuple[str, ...] = ()

    @property
    def short_file(self) -> str:
        return PurePath(self.file.replace("\\", "/")).name or self.file
