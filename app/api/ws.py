from __future__ import annotations

import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.ring_buffer import LogEntry

ws_router = APIRouter(tags=["websocket"])


def _serialize_entry(item: LogEntry) -> dict[str, object]:
    return {
        "seq_id": item.seq_id,
        "timestamp_ms": item.timestamp_ms,
        "direction": item.direction,
        "text": item.text,
        "raw_bytes_len": item.raw_bytes_len,
    }


@ws_router.websocket("/ws/terminal")
async def terminal_stream(websocket: WebSocket) -> None:
    """
    Push batched log deltas, decoded fault events, and telemetry frames to clients.

    Batching at ~25Hz isolates browser rendering from 921600bps+ burst line rates
    while preserving exact monotonic sequence IDs with zero loss.
    """
    await websocket.accept()
    settings = websocket.app.state.settings
    ring = websocket.app.state.ring_buffer
    engine = websocket.app.state.serial_engine
    fault_store = websocket.app.state.fault_store

    initial = ring.tail(250)
    last_seq_id = initial[-1].seq_id if initial else 0
    recent_faults = fault_store.list_recent(limit=25)
    last_fault_seq = max((f.event_seq for f in recent_faults), default=fault_store.latest_seq())

    await websocket.send_json(
        {
            "type": "snapshot",
            "lines": [_serialize_entry(item) for item in initial],
            "faults": [item.to_dto(include_context=True).model_dump() for item in recent_faults],
            "telemetry": engine.telemetry().model_dump(),
        }
    )

    interval_sec = settings.ws_batch_interval_ms / 1000.0
    max_batch = settings.ws_max_batch_lines
    tick = 0
    try:
        while True:
            await asyncio.sleep(interval_sec)
            batch, evicted_gap = ring.read_since(last_seq_id, limit=max_batch)
            new_faults = fault_store.read_since(last_fault_seq, limit=20)
            tick += 1
            if batch or new_faults or evicted_gap > 0 or (tick % 5 == 0):
                if batch:
                    last_seq_id = batch[-1].seq_id
                if new_faults:
                    last_fault_seq = new_faults[-1].event_seq
                await websocket.send_json(
                    {
                        "type": "delta",
                        "evicted_gap": evicted_gap,
                        "lines": [_serialize_entry(item) for item in batch],
                        "faults": [item.to_dto(include_context=True).model_dump() for item in new_faults],
                        "telemetry": engine.telemetry().model_dump(),
                    }
                )
    except WebSocketDisconnect:
        return
