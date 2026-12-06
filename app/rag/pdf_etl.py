from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import pymupdf

_REG_TITLE_RE = re.compile(r"\(([A-Za-z][A-Za-z0-9_]{2,24})\)")
_OFFSET_RE = re.compile(r"(?:偏移地址|地址偏移|Address\s*offset)\s*[:：]\s*(0x[0-9a-fA-F]+)", re.IGNORECASE)
_RESET_RE = re.compile(r"(?:复位值|Reset\s*value)\s*[:：]\s*(0x[0-9a-fA-F ]+)", re.IGNORECASE)
_BIT_LINE_RE = re.compile(r"^(?:位\s*\d+(?:\s*[:：-]\s*\d+)?|Bits?\s+\d+(?:\s*[:：-]\s*\d+)?)\b", re.IGNORECASE)
_FOOTER_RE = re.compile(r"^(?:\d+/\d+|参照\d{4}年[^\n]*RM0008[^\n]*|本译文仅供参考[^\n]*)$")
_HEADING_FALLBACK_RE = re.compile(r"^(\d+(?:\.\d+){0,3})\s+(.+)$")

_BIT_GRID_TOKENS = frozenset({"rw", "r", "w", "rc_w0", "rc_w1", "rc_r", "rs", "保留"})


def _is_bit_grid_noise(raw: str) -> bool:
    """Fast O(N) check to filter out visual 32-bit register bit-box header cells."""
    if len(raw) >= 180 or "保留，始终" in raw:
        return False
    tokens = raw.lower().split()
    if not tokens:
        return True
    return all(tok in _BIT_GRID_TOKENS or (tok.isdigit() and len(tok) <= 2) for tok in tokens)

_PERIPHERAL_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("RCC", "RCC"),
    ("GPIO", "GPIO"),
    ("AFIO", "AFIO"),
    ("EXTI", "EXTI"),
    ("DMA", "DMA"),
    ("ADC", "ADC"),
    ("DAC", "DAC"),
    ("高级控制定时器", "TIM1"),
    ("TIM1", "TIM1"),
    ("TIM8", "TIM1"),
    ("基本定时器", "TIM6"),
    ("TIM6", "TIM6"),
    ("通用定时器", "TIM2"),
    ("TIM2", "TIM2"),
    ("TIM3", "TIM2"),
    ("TIM4", "TIM2"),
    ("TIM5", "TIM2"),
    ("RTC", "RTC"),
    ("IWDG", "IWDG"),
    ("WWDG", "WWDG"),
    ("FSMC", "FSMC"),
    ("SDIO", "SDIO"),
    ("OTG_FS", "USB_OTG"),
    ("USB", "USB"),
    ("CAN", "CAN"),
    ("SPI", "SPI"),
    ("I2C", "I2C"),
    ("USART", "USART"),
    ("UART", "USART"),
    ("ETH", "ETH"),
    ("CRC", "CRC"),
    ("PWR", "PWR"),
    ("BKP", "BKP"),
    ("DBG", "DBG"),
    ("存储器", "MEMORY"),
    ("中断", "NVIC"),
)


@dataclass(frozen=True)
class ManualChunk:
    chunk_id: str
    chip_id: str
    document_id: str
    chapter: str
    section: str
    peripheral: str
    register_name: str
    chunk_type: str  # "register" | "section"
    page_start: int  # 1-based PDF page
    page_end: int
    offset_hex: str
    reset_value: str
    content_markdown: str


@dataclass(frozen=True)
class _SectionSpan:
    level: int
    title: str
    chapter: str
    parent_section: str
    start_page_0: int
    start_y: float
    end_page_0: int
    end_y: float


def _infer_peripheral(chapter: str, section: str, register_name: str) -> str:
    if register_name:
        prefix = register_name.split("_", 1)[0].upper()
        if prefix.startswith("TIM"):
            if "高级" in chapter or "TIM1" in chapter or "TIM8" in chapter:
                return "TIM1"
            if "基本" in chapter or "TIM6" in chapter or "TIM7" in chapter:
                return "TIM6"
            return "TIM2"
        if prefix.startswith("GPIO"):
            return "GPIO"
        if prefix in {"RCC", "USART", "SPI", "I2C", "DMA", "ADC", "DAC", "RTC", "IWDG", "WWDG", "FSMC", "SDIO", "CAN", "CRC", "PWR", "BKP", "AFIO", "EXTI", "ETH", "DBG"}:
            return prefix

    combined = f"{chapter} {section}"
    for key, canonical in _PERIPHERAL_KEYWORDS:
        if key in combined:
            return canonical
    return "GENERAL"


def _extract_toc_spans(doc: pymupdf.Document) -> list[_SectionSpan]:
    toc = doc.get_toc(simple=False)
    if len(toc) < 5:
        return []

    raw_nodes: list[tuple[int, str, int, float, str, str]] = []
    current_chapter = ""
    current_l2 = ""

    for level, title, page_1, dest in toc:
        clean_title = " ".join(title.split())
        if level == 1:
            current_chapter = clean_title
            current_l2 = ""
        elif level == 2:
            current_l2 = clean_title

        # Skip cover/front-matter/printed TOC ("目录") before actual numbered chapters
        if clean_title in {"目录", "导言", "相关文档"}:
            continue
        to = dest.get("to") if isinstance(dest, dict) else None
        y = float(to.y) if to is not None else 0.0
        page_0 = max(0, min(len(doc) - 1, int(page_1) - 1))
        raw_nodes.append((level, clean_title, page_0, y, current_chapter, current_l2))

    spans: list[_SectionSpan] = []
    for idx, (level, title, p0, y0, ch, l2) in enumerate(raw_nodes):
        if idx + 1 < len(raw_nodes):
            _, _, end_p0, end_y, _, _ = raw_nodes[idx + 1]
        else:
            end_p0 = len(doc) - 1
            end_y = float(doc[end_p0].rect.height)
        spans.append(
            _SectionSpan(
                level=level,
                title=title,
                chapter=ch,
                parent_section=l2,
                start_page_0=p0,
                start_y=y0,
                end_page_0=end_p0,
                end_y=end_y,
            )
        )
    return spans


def _extract_fallback_spans(doc: pymupdf.Document) -> list[_SectionSpan]:
    """Fallback section detector for PDFs lacking embedded TOC bookmarks."""
    nodes: list[tuple[int, str, int, float, str, str]] = []
    current_chapter = ""
    current_l2 = ""
    for page_0 in range(len(doc)):
        page = doc[page_0]
        h = float(page.rect.height)
        for b in page.get_text("blocks"):
            x0, y0, x1, y1, text, _, btype = b
            if btype != 0 or y0 < 45 or y0 > h - 55:
                continue
            first_line = " ".join(text.strip().splitlines()[:1]).strip()
            m = _HEADING_FALLBACK_RE.match(first_line)
            if not m or len(first_line) > 80:
                continue
            depth = min(3, m.group(1).count(".") + 1)
            if depth == 1:
                current_chapter = first_line
                current_l2 = ""
            elif depth == 2:
                current_l2 = first_line
            nodes.append((depth, first_line, page_0, float(y0), current_chapter, current_l2))

    if not nodes:
        # Whole-page fallback if no headings exist at all
        return [
            _SectionSpan(
                level=1,
                title=f"Page {p0 + 1}",
                chapter="Manual",
                parent_section="",
                start_page_0=p0,
                start_y=0.0,
                end_page_0=p0,
                end_y=float(doc[p0].rect.height),
            )
            for p0 in range(len(doc))
        ]

    spans: list[_SectionSpan] = []
    for idx, (lvl, title, p0, y0, ch, l2) in enumerate(nodes):
        if idx + 1 < len(nodes):
            _, _, end_p0, end_y, _, _ = nodes[idx + 1]
        else:
            end_p0 = len(doc) - 1
            end_y = float(doc[end_p0].rect.height)
        spans.append(_SectionSpan(lvl, title, ch, l2, p0, y0, end_p0, end_y))
    return spans


def _collect_span_lines(
    doc: pymupdf.Document,
    span: _SectionSpan,
    page_cache: dict[int, tuple[float, list]],
) -> list[str]:
    lines: list[str] = []
    tol = 6.0
    for page_0 in range(span.start_page_0, span.end_page_0 + 1):
        cached = page_cache.get(page_0)
        if cached is None:
            page = doc[page_0]
            page_h = float(page.rect.height)
            raw_blocks = [b for b in page.get_text("blocks") if b[6] == 0]
            raw_blocks.sort(key=lambda item: (round(item[1], 1), round(item[0], 1)))
            cached = (page_h, raw_blocks)
            page_cache[page_0] = cached
        page_h, raw_blocks = cached

        min_y = span.start_y - tol if page_0 == span.start_page_0 else 52.0
        max_y = span.end_y - tol if page_0 == span.end_page_0 else page_h - 65.0
        min_y = max(min_y, 50.0)
        max_y = min(max_y, page_h - 55.0)
        if max_y <= min_y:
            continue

        for b in raw_blocks:
            y0 = b[1]
            if y0 < min_y or y0 >= max_y:
                continue
            raw = b[4].strip()
            if not raw or _is_bit_grid_noise(raw):
                continue
            for ln in raw.splitlines():
                cleaned = ln.strip()
                if not cleaned or _FOOTER_RE.match(cleaned):
                    continue
                lines.append(cleaned)
    return lines


def _format_register_body(lines: list[str]) -> str:
    """Group bit-field blocks into readable Markdown bullet items."""
    out: list[str] = []
    for line in lines:
        if _BIT_LINE_RE.match(line) or re.match(r"^[A-Z][A-Z0-9_]{1,18}[:：]\s*", line):
            out.append(f"- **{line}**")
        else:
            out.append(line)
    return "\n".join(out)


def _split_long_section(
    header_block: str,
    body_text: str,
    max_chars: int,
    overlap_chars: int,
    is_register: bool,
) -> list[str]:
    if len(header_block) + len(body_text) + 2 <= max_chars:
        return [f"{header_block}\n\n{body_text}".strip()]

    lines = body_text.splitlines()
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    budget = max(400, max_chars - len(header_block) - 20)

    for line in lines:
        # For registers, prefer breaking only right before a "- **位..." bullet item
        can_break = (not is_register) or line.startswith("- **")
        if cur and can_break and cur_len + len(line) + 1 > budget:
            chunks.append(f"{header_block}\n\n" + "\n".join(cur))
            # Retain brief tail overlap for narrative continuity
            if not is_register and overlap_chars > 0:
                tail: list[str] = []
                tail_len = 0
                for prev in reversed(cur):
                    if tail_len + len(prev) > overlap_chars:
                        break
                    tail.append(prev)
                    tail_len += len(prev) + 1
                cur = list(reversed(tail))
                cur_len = tail_len
            else:
                cur = []
                cur_len = 0
        cur.append(line)
        cur_len += len(line) + 1

    if cur:
        chunks.append(f"{header_block}\n\n" + "\n".join(cur))
    return chunks


def extract_manual_chunks(
    pdf_path: Path,
    chip_id: str,
    document_id: str = "",
    max_section_chars: int = 1800,
    max_register_chars: int = 4800,
) -> list[ManualChunk]:
    """
    Parse an MCU Reference Manual PDF into coordinate-bounded structured chunks.

    Preserves chapter hierarchy, peripheral tags, register names, offset/reset values,
    and exact 1-based page numbers without bisecting register bitfield descriptions.
    """
    doc_id = document_id or pdf_path.stem
    chunks: list[ManualChunk] = []

    with pymupdf.open(pdf_path) as doc:
        spans = _extract_toc_spans(doc) or _extract_fallback_spans(doc)
        page_cache: dict[int, tuple[float, list]] = {}

        for idx, span in enumerate(spans):
            lines = _collect_span_lines(doc, span, page_cache)
            raw_joined = "\n".join(lines).strip()
            if len(raw_joined) < 35:
                continue

            reg_match = _REG_TITLE_RE.search(span.title)
            reg_name = reg_match.group(1) if reg_match else ""
            offset_m = _OFFSET_RE.search(raw_joined)
            reset_m = _RESET_RE.search(raw_joined)
            offset_hex = offset_m.group(1) if offset_m else ""
            reset_value = reset_m.group(1).strip() if reset_m else ""

            is_register = bool(reg_name and (offset_hex or "寄存器" in span.title or "位" in raw_joined))
            peripheral = _infer_peripheral(span.chapter, span.title, reg_name)

            page_start = span.start_page_0 + 1
            page_end = max(page_start, span.end_page_0 + 1)
            page_label = f"P.{page_start}" if page_start == page_end else f"P.{page_start}-{page_end}"

            meta_parts = [
                f"芯片: {chip_id.upper()}",
                f"外设: {peripheral}",
                f"页码: {page_label}",
            ]
            if reg_name:
                meta_parts.append(f"寄存器: {reg_name}")
            if offset_hex:
                meta_parts.append(f"偏移: {offset_hex}")
            if reset_value:
                meta_parts.append(f"复位值: {reset_value}")

            breadcrumb = " > ".join(p for p in (span.chapter, span.parent_section, span.title) if p)
            header_block = f"### {span.title}\n- 章节路径: {breadcrumb}\n- 元数据: " + " | ".join(meta_parts)

            body = _format_register_body(lines) if is_register else raw_joined
            limit = max_register_chars if is_register else max_section_chars
            parts = _split_long_section(
                header_block=header_block,
                body_text=body,
                max_chars=limit,
                overlap_chars=200,
                is_register=is_register,
            )

            for part_idx, content_md in enumerate(parts):
                digest = hashlib.sha1(f"{chip_id}:{idx}:{part_idx}:{span.title}".encode("utf-8")).hexdigest()[:12]
                chunks.append(
                    ManualChunk(
                        chunk_id=f"{chip_id}_{digest}",
                        chip_id=chip_id,
                        document_id=doc_id,
                        chapter=span.chapter,
                        section=span.title,
                        peripheral=peripheral,
                        register_name=reg_name,
                        chunk_type="register" if is_register else "section",
                        page_start=page_start,
                        page_end=page_end,
                        offset_hex=offset_hex,
                        reset_value=reset_value,
                        content_markdown=content_md,
                    )
                )

    return chunks
