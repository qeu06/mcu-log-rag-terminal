from __future__ import annotations

import threading

from app.core.ring_buffer import LogRingBuffer


def test_ring_buffer_wrap_and_sequence_tracking() -> None:
    ring = LogRingBuffer(capacity=5)
    for i in range(8):
        entry = ring.append("RX", f"line-{i}", raw_bytes_len=6)
        assert entry.seq_id == i + 1

    size, latest_seq, overwrites = ring.stats()
    assert size == 5
    assert latest_seq == 8
    assert overwrites == 3

    tail = ring.tail(3)
    assert [item.text for item in tail] == ["line-5", "line-6", "line-7"]

    delta, evicted = ring.read_since(last_seq_id=4, limit=10)
    assert evicted == 0
    assert [item.seq_id for item in delta] == [5, 6, 7, 8]

    # Falling behind older than capacity reports exact evicted gap
    delta_late, evicted_late = ring.read_since(last_seq_id=1, limit=10)
    assert evicted_late == 2
    assert [item.seq_id for item in delta_late] == [4, 5, 6, 7, 8]


def test_ring_buffer_concurrent_append_zero_loss() -> None:
    ring = LogRingBuffer(capacity=20_000)
    errors: list[Exception] = []

    def writer(worker_id: int) -> None:
        try:
            for i in range(1000):
                ring.append("RX", f"w{worker_id}-{i}", raw_bytes_len=8)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(idx,)) for idx in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    size, latest_seq, overwrites = ring.stats()
    assert size == 4000
    assert latest_seq == 4000
    assert overwrites == 0
