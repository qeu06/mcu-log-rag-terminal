from __future__ import annotations

from app.core.line_framer import FramedLine, StreamLineFramer


def test_framer_splits_crlf_and_lf_across_chunks() -> None:
    framer = StreamLineFramer(flush_timeout_ms=80)

    lines1 = framer.feed(b"first-line\r")
    assert lines1 == [FramedLine(text="first-line", raw_bytes_len=11)]

    # Leading LF from previous trailing CR must not produce an empty phantom line
    lines2 = framer.feed(b"\nsecond-line\nthird")
    assert lines2 == [FramedLine(text="second-line", raw_bytes_len=12)]

    tail = framer.flush_all()
    assert tail == FramedLine(text="third", raw_bytes_len=5)


def test_framer_handles_split_utf8_multibyte_characters() -> None:
    framer = StreamLineFramer(flush_timeout_ms=80)
    raw = "调试日志: ADC正常\r\n".encode("utf-8")
    # Split right inside a 3-byte Chinese UTF-8 sequence
    part_a = raw[:4]
    part_b = raw[4:]

    assert framer.feed(part_a) == []
    lines = framer.feed(part_b)
    assert len(lines) == 1
    assert lines[0].text == "调试日志: ADC正常"
    assert lines[0].raw_bytes_len == len(raw)


def test_framer_flushes_stale_prompt_without_newline() -> None:
    framer = StreamLineFramer(flush_timeout_ms=50)
    assert framer.feed(b"bootloader> ", now_ns=1_000_000_000) == []
    assert framer.flush_if_stale(now_ns=1_020_000_000) is None

    flushed = framer.flush_if_stale(now_ns=1_060_000_000)
    assert flushed is not None
    assert flushed.text == "bootloader> "
